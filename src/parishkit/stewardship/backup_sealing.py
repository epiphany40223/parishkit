"""Seal a backup stream to the parish's ML-KEM-1024 key, and open it again.

Every backup leaves the host encrypted to an ML-KEM-1024 public key (FIPS
203, post-quantum) whose private key the parish keeps on its own computer,
made and proved there with the standard ``openssl`` command (#2548;
operations specification, "Backup encryption key" and "Sealed backup
files"). ML-KEM is a key-encapsulation mechanism: each file carries a fresh
encapsulation to the recipient, and HKDF-SHA-384 derives the file's AES-256
key from its shared secret and the whole header. AES-256-GCM protects the
stream in fixed-size chunks whose nonces are their positions, so a chunk
cannot be dropped, reordered or replayed without detection, and a header
changed in any way gives another key. Decapsulation never fails (FIPS 203's
implicit rejection): a wrong key gives an unrelated secret, so nothing
relies on it to notice one. The header names the key the file is for, and
chunk 0 confirms the key before any data is read.

The same module holds the one parser that admits a public key everywhere
(the Admin page, ``pk-admin``, the ``backup_data`` file, ``backup-key-check``,
the switch's upgrade check and the configuration schema), the key's
fingerprint, the proof challenge and its code, the manifest's key check and
the fixed ``openssl`` commands an Administrator runs next to the private
key. Nothing here reads configuration or the database: the callers own what
is sealed and where it goes. Formats this release does not open (the X25519
``PKBK1`` of earlier releases and the unreleased RSA design's ``PKBK2``)
are refused: there is no backward compatibility (#2548).
"""

import base64
import binascii
import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import mlkem
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from parishkit.config import ConfigError

MAGIC = b"PKBK3\n"
# The X25519 sealed-box format every release before the switch wrote.
OLD_MAGIC = b"PKBK1\n"
VERSION = 3
KINDS = frozenset({"database", "files"})
CHUNK = 8 * 1024 * 1024
# A header is about 2,200 bytes; anything larger is not one of ours.
MAX_HEADER = 4096
HEADER_MEMBERS = frozenset({"version", "kind", "recipient", "chunk", "encapsulation"})
FINGERPRINT = re.compile(r"[0-9a-f]{16}")
# Each chunk is framed as its 12-byte position nonce, then the ciphertext and
# its 16-byte GCM tag.
NONCE = 12
TAG = 16
FRAME = NONCE + CHUNK + TAG
# Chunk 0 is the header line's SHA-384 digest; data chunks follow it.
HEADER_FRAME = NONCE + 48 + TAG
# An ML-KEM-1024 encapsulation (ciphertext) and its shared secret (FIPS 203).
ENCAPSULATION = 1568
SHARED_SECRET = 32
# An AES-256 key, for AES-GCM.
DATA_KEY = 32
# The file key's HKDF label (the whole header follows it as its info); the
# proof code's HMAC label keeps that use of a shared secret apart.
FILE_KEY_LABEL = b"pk-stewardship-backup-file-v3"
CODE_LABEL = b"pk-stewardship-backup-key-code-v3"
# What the fixed commands print when openssl failed: the code of nothing.
FAILED_CODE = hmac.new(CODE_LABEL, b"", hashlib.sha384).hexdigest()[:16]

# The admitted public key (operations specification, "Admitted public keys").
# An ML-KEM-1024 PEM public key is 2,206 bytes (2,242 with CR LF).
MAX_PUBLIC_KEY = 4096
# Reading a key file stops here: far above any public key, and above any
# private key, so a private key file is named as one rather than as too long.
MAX_KEY_FILE = 64 * 1024
# The stored form is base64 of the 1,590-byte DER SubjectPublicKeyInfo: its
# own limit is its exact length (other text settings stay at 254).
MAX_STORED_KEY = 2120
PEM_BEGIN = "-----BEGIN PUBLIC KEY-----"
PEM_END = "-----END PUBLIC KEY-----"

# Object identifiers, as the DER body bytes of an SPKI AlgorithmIdentifier
# (RFC 5280). ML-KEM-1024 is the one a backup uses; the others are named in
# a refusal, from a closed list, by the key they belong to.
_OID = {
    bytes.fromhex("0609608648016503040403"): "ML-KEM-1024",
    bytes.fromhex("06092a864886f70d010101"): "RSA",
    bytes.fromhex("06092a864886f70d01010a"): "RSA",
    bytes.fromhex("06032b656e"): "X25519",
    bytes.fromhex("06032b656f"): "X448",
    bytes.fromhex("06032b6570"): "Ed25519",
    bytes.fromhex("06032b6571"): "Ed448",
    bytes.fromhex("06072a8648ce3d0201"): "EC",
    bytes.fromhex("0609608648016503040401"): "ML-KEM-512",
    bytes.fromhex("0609608648016503040402"): "ML-KEM-768",
    bytes.fromhex("0609608648016503040311"): "ML-DSA",
    bytes.fromhex("0609608648016503040312"): "ML-DSA",
    bytes.fromhex("0609608648016503040313"): "ML-DSA",
}
MLKEM_1024_OID = bytes.fromhex("0609608648016503040403")


class SealError(ConfigError):
    """A sealed backup or key could not be used; the message quotes no data."""


class KeyRefused(SealError):
    """A text that is not an admitted backup public key.

    ``code`` is the stable error code the Admin page and ``pk-admin`` show
    with the message, in the order "Admitted public keys" lists them.
    """

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


# The refusal messages, by code (operations specification, "Admitted public
# keys"). ``key_not_mlkem`` names what was found, and ``key_in_use`` belongs
# to the page and ``pk-admin`` alone.
KEY_REFUSALS = {
    "key_private": (
        "This is a PRIVATE key. Never paste a private key into any web page. "
        "It was not saved, but treat it as exposed: make a new key pair with "
        "the commands above and paste only its public key."
    ),
    "key_too_long": (
        "This is too long to be a backup public key. Paste only the lines "
        "from -----BEGIN PUBLIC KEY----- to -----END PUBLIC KEY-----."
    ),
    "key_old_format": (
        "This is a key in the old format (one line of 44 characters), which "
        "backups no longer use. If it is a private key, treat it as exposed. "
        "Make a new key pair with the commands above and paste its public key."
    ),
    "key_several": "Paste one public key only.",
    "key_other_format": (
        "This public key is in another format. Paste what cat "
        "stewardship-backup.pub prints: the lines from -----BEGIN PUBLIC "
        "KEY----- to -----END PUBLIC KEY-----."
    ),
    "key_incomplete": (
        "This is not one whole public key. Paste only the lines from "
        "-----BEGIN PUBLIC KEY----- to -----END PUBLIC KEY-----, those two "
        "lines included, and nothing before or after them (not the cat "
        "command or the terminal prompt)."
    ),
    "key_not_mlkem": (
        "This is not an ML-KEM-1024 key. Backups need one, which the commands "
        "above make."
    ),
    "key_in_use": "This key is already the backup encryption key.",
}
KEY_ALGORITHM_REFUSAL = (
    "This is an {name} key. Backups need an ML-KEM-1024 key, which the "
    "commands above make."
)


def _refuse(code):
    """The ``KeyRefused`` for one fixed-message code."""
    return KeyRefused(code, KEY_REFUSALS[code])


def fingerprint(der):
    """A key's only name: 16 hex digits of the SHA-256 of its DER SPKI.

    It is what ``openssl pkey -pubin -in stewardship-backup.pub -outform
    DER | openssl dgst -sha256 -r | cut -c1-16`` prints.
    """
    if not isinstance(der, bytes):
        raise TypeError("The key's DER bytes are required.")
    return hashlib.sha256(der).hexdigest()[:16]


@dataclass(frozen=True)
class Recipient:
    """An admitted backup public key: ML-KEM-1024."""

    public: mlkem.MLKEM1024PublicKey
    der: bytes

    @property
    def fingerprint(self):
        return fingerprint(self.der)

    @classmethod
    def load(cls, path):
        """Read and admit a public key file, such as the ``backup_data`` file.

        Raises ``KeyRefused`` with the admitted-key message, or ``SealError``
        when the file cannot be read at all.
        """
        try:
            with Path(path).open("rb") as stream:
                data = stream.read(MAX_KEY_FILE + 1)
        except OSError:
            raise SealError("The backup public key file cannot be read.") from None
        return parse_public_key(_key_text(data))


def _key_text(data):
    """Bytes read from a key file as text; non-UTF-8 bytes are no key."""
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise _refuse("key_incomplete") from None


_BASE64_LINE = re.compile(r"[A-Za-z0-9+/=]+")
_SSH_LINE = re.compile(r"(ssh-[a-z0-9-]+|ecdsa-sha2-[a-z0-9-]+|sk-[a-z0-9@.-]+) ")


def _base64(text):
    """Strictly decode canonical standard base64, or None."""
    try:
        raw = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        return None
    return raw if base64.b64encode(raw).decode("ascii") == text else None


# One line of base64, standard or URL-safe, as a copy may have changed it.
_BASE64ISH_LINE = re.compile(r"[A-Za-z0-9+/_-]+=*")
_LABEL = re.compile(r"-----[^-\r\n]*-----")
_PRIVATE_LABEL = re.compile(r"PRIVATE[^\S\r\n]+KEY")
# ML-KEM-1024's raw private seed (FIPS 203's d and z).
PRIVATE_SEED = 64


def _damaged_base64(text):
    """Decode base64 a copy damaged, or None: to classify a text only.

    Accepts the URL-safe alphabet and lost padding, which the strict
    ``_base64`` refuses. Nothing decoded here is ever admitted.
    """
    value = text.rstrip("=").replace("-", "+").replace("_", "/")
    try:
        return base64.b64decode(value + "=" * (-len(value) % 4), validate=True)
    except (binascii.Error, ValueError):
        return None


def _holds_private_key(text):
    """True when a text is a private key's base64, even a damaged copy's.

    Rules 1 and 2's near misses: the base64 may sit inside PUBLIC KEY lines,
    hold white space anywhere, have lost its padding or be URL-safe, and
    lines that are not base64 (a terminal prompt) are skipped. Without PEM
    lines, 64 bytes are the raw seed. It only refuses a text more clearly:
    it runs on texts the parser may still admit, and a public key's
    SubjectPublicKeyInfo is never a private key's shape.
    """
    has_labels = "-----" in text
    body = _LABEL.sub("\n", text)
    lines = [line.strip() for line in body.splitlines()]
    for candidate in (
        "".join(body.split()),
        "".join(line for line in lines if _BASE64ISH_LINE.fullmatch(line)),
    ):
        raw = _damaged_base64(candidate)
        if raw and (_private_der(raw) or (not has_labels and len(raw) == PRIVATE_SEED)):
            return True
    return False


def _der_items(raw):
    """Split DER bytes into ``(tag, value)`` elements, or None when malformed."""
    items, index = [], 0
    while index < len(raw):
        if index + 2 > len(raw):
            return None
        tag, length = raw[index], raw[index + 1]
        index += 2
        if length & 0x80:
            count = length & 0x7F
            if not 0 < count <= 4 or index + count > len(raw):
                return None
            length = int.from_bytes(raw[index : index + count], "big")
            index += count
        if index + length > len(raw):
            return None
        items.append((tag, raw[index : index + length]))
        index += length
    return items


def _sequence(raw):
    """The elements of one DER SEQUENCE that is all of ``raw``, or None."""
    outer = _der_items(raw)
    if outer is None or len(outer) != 1 or outer[0][0] != 0x30:
        return None
    return _der_items(outer[0][1])


def _private_der(raw):
    """True when DER bytes are a private key, plain or encrypted.

    The key is only classified, never used, so an RSA key's consistency
    check (slow for a very large key) is skipped: this runs before the
    length limit, on whatever text the request carried. ``cryptography``
    cannot read every form (the ML-KEM-1024 key OpenSSL writes by default,
    with the expanded key, for one), so a PKCS#8 or encrypted PKCS#8 shape
    counts too: a SubjectPublicKeyInfo never has one (its key is a BIT
    STRING).
    """
    try:
        serialization.load_der_private_key(
            raw, password=None, unsafe_skip_rsa_key_validation=True
        )
    except TypeError:
        # "Password was not given but private key is encrypted".
        return True
    except Exception:  # any other parser complaint: perhaps a form it lacks
        pass
    else:
        return True
    items = _sequence(raw)
    if not items:
        return False
    tags = [tag for tag, _ in items]
    # PrivateKeyInfo: version, algorithm, key; EncryptedPrivateKeyInfo:
    # algorithm, encrypted key.
    return tags[:3] == [0x02, 0x30, 0x04] or tags == [0x30, 0x04]


def _spki_algorithm(der):
    """The algorithm OID (its DER) of a SubjectPublicKeyInfo, or None.

    None unless ``der`` is exactly ``SEQUENCE { AlgorithmIdentifier, BIT
    STRING }`` with nothing after it. The OID only names a key in a refusal;
    the key itself is read by ``cryptography``.
    """
    items = _sequence(der)
    if items is None or [tag for tag, _ in items] != [0x30, 0x03]:
        return None
    algorithm = _der_items(items[0][1])
    if not algorithm or algorithm[0][0] != 0x06:
        return None
    return bytes([0x06, len(algorithm[0][1])]) + algorithm[0][1]


def _reads_whole(der):
    """Whether ``cryptography`` reads one key that encodes back to ``der``.

    An algorithm it does not know counts as whole: its shape was checked,
    and the refusal names the algorithm (or not an ML-KEM-1024 key).
    """
    try:
        public = serialization.load_der_public_key(der)
        encoded = public.public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    except UnsupportedAlgorithm:
        return True
    except Exception:  # any parser complaint: not one whole public key
        return False
    return encoded == der


def parse_public_key(text):
    """Admit one public key text; return its ``Recipient``.

    The one parser (operations specification, "Admitted public keys"). Every
    refusal is a ``KeyRefused`` naming the first rule that applies, in the
    specification's order; the text is never stored, logged or shown back.
    A private key is refused before the length, whatever its size, so a
    pasted private key always gets that message: ``PRIVATE KEY`` anywhere,
    in any case (a public key's base64 can never contain a space, so this
    never refuses a public key), then base64 that decodes to one, damaged
    copies included (``_holds_private_key``; an ML-KEM-1024 seed key's is
    116 characters, OpenSSL's other forms' 4,300 to 6,500).
    """
    if not isinstance(text, str):
        raise _refuse("key_incomplete")
    if _PRIVATE_LABEL.search(text.upper()) or _holds_private_key(text):
        raise _refuse("key_private")
    # A browser sends a text area's lines with CR LF; a terminal copy may
    # leave spaces or tabs at a line's ends.
    value = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [line.strip(" \t") for line in value.split("\n")]
    if len(text) > MAX_PUBLIC_KEY:
        raise _refuse("key_too_long")
    raw = None if "-----" in value else _base64("".join(lines))
    if len(lines) == 1 and raw is not None and len(raw) == 32:
        raise _refuse("key_old_format")
    if value.count("-----BEGIN ") > 1:
        raise _refuse("key_several")
    begin = re.match(r"-----BEGIN ([^-\n]*)-----", value)
    if (begin is not None and begin[1] != "PUBLIC KEY") or _SSH_LINE.match(value):
        raise _refuse("key_other_format")
    body = lines[1:-1]
    if (
        len(lines) < 3
        or lines[0] != PEM_BEGIN
        or lines[-1] != PEM_END
        or not all(_BASE64_LINE.fullmatch(line) for line in body)
    ):
        raise _refuse("key_incomplete")
    der = _base64("".join(body))
    algorithm = None if der is None else _spki_algorithm(der)
    if algorithm is None or not _reads_whole(der):
        # Not a SubjectPublicKeyInfo, trailing bytes, a PKCS#1 key, another
        # encoding of the same key (the server's fingerprint would not be
        # the one openssl prints), or an ML-KEM-1024 key that fails FIPS
        # 203's encapsulation-key check, as a damaged copy may.
        raise _refuse("key_incomplete")
    if algorithm != MLKEM_1024_OID:
        name = _OID.get(algorithm)
        if name is None:
            raise _refuse("key_not_mlkem")
        raise KeyRefused("key_not_mlkem", KEY_ALGORITHM_REFUSAL.format(name=name))
    public = serialization.load_der_public_key(der)
    if not isinstance(public, mlkem.MLKEM1024PublicKey):
        raise _refuse("key_incomplete")
    return Recipient(public, der)


def public_text(recipient):
    """The stored form: standard base64 of the DER SPKI, one line (2,120 chars).

    The activation trigger's ``decode(…, 'base64')`` reads it unchanged, so
    the key IDs it records are the fingerprints.
    """
    return base64.b64encode(recipient.der).decode("ascii")


def pem_text(recipient):
    """The PEM the making command writes: 64-character lines, a final LF."""
    return recipient.public.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")


def parse_stored_key(text):
    """Admit the stored form only as the parser's own output.

    The configuration schema admits a ``backup_key`` setting in this form
    only, under every validation schema name: no older form (an X25519 line
    or the unreleased RSA design's form) is admitted, since there is no
    backward compatibility (#2548; operations specification, "No older
    configured key"). The text is turned back into PEM and admitted by
    ``parse_public_key``, and must then be exactly what ``public_text``
    writes.
    """
    if not isinstance(text, str) or len(text) != MAX_STORED_KEY:
        raise _refuse("key_incomplete")
    if not _BASE64_LINE.fullmatch(text):
        raise _refuse("key_incomplete")
    lines = [text[index : index + 64] for index in range(0, len(text), 64)]
    recipient = parse_public_key("\n".join([PEM_BEGIN, *lines, PEM_END]))
    if public_text(recipient) != text:
        raise _refuse("key_incomplete")
    return recipient


UNREADABLE_KEY = (
    "This private key could not be read. backup-open needs the ML-KEM-1024 "
    "private key in the seed form the making command writes (172 bytes, 347 "
    "with a passphrase). A key that openssl genpkey made without -provparam "
    "ml-kem.output_formats=seed-only still holds its seed and can be "
    "rewritten in that form with OpenSSL 3.5 or newer, in its folder: "
    "openssl pkey -in stewardship-backup.key -provparam "
    "ml-kem.output_formats=seed-only -out stewardship-backup-seed.key (add "
    "-aes-256-cbc to keep a passphrase). If that prints an error, the key "
    "holds no seed and cannot be rewritten: delete the empty "
    "stewardship-backup-seed.key it leaves."
)
WRONG_PASSPHRASE = "The passphrase does not open this private key."


def load_private(path, passphrase=None):
    """Read the parish's PEM private key: ML-KEM-1024, in the seed form.

    ``PRIVATE KEY`` (as the making command writes it) or ``ENCRYPTED
    PRIVATE KEY`` (with a passphrase). ``passphrase`` is a callable that
    returns the passphrase as bytes, or None when none can be had; it is
    called only for a key that has one, so a passphrase file or prompt is
    never read for a key without. The passphrase is never printed. A key
    ``cryptography`` cannot read, such as OpenSSL's default form with the
    expanded key, is refused with the rewriting command.
    """
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(MAX_KEY_FILE + 1)
    except OSError:
        raise SealError("The backup private key file cannot be read.") from None
    label = re.match(rb"\s*-----BEGIN ([A-Z ]+)-----", data)
    if (
        len(data) > MAX_KEY_FILE
        or label is None
        or label[1] not in {b"PRIVATE KEY", b"ENCRYPTED PRIVATE KEY"}
    ):
        raise SealError("The backup private key file is not a private key.")
    try:
        private = serialization.load_pem_private_key(data, password=None)
    except TypeError:
        private = _load_encrypted(data, passphrase)
    except Exception:  # any parser complaint: a form this library lacks
        raise SealError(UNREADABLE_KEY) from None
    if not isinstance(private, mlkem.MLKEM1024PrivateKey):
        raise SealError("This private key is not an ML-KEM-1024 key.")
    return private


# A seed-form key encrypted with a passphrase is a few hundred bytes; the
# default form's is several thousand.
_SMALL_ENCRYPTED = 1024


def _load_encrypted(data, passphrase):
    """Load a private key that has a passphrase, asking for it once.

    A wrong passphrase usually fails the decryption's padding check
    ("Incorrect password"); about once in 256 tries it passes and the
    garbage fails to parse instead. A small key (the seed form the making
    command writes) that fails to load was a wrong passphrase; a large one
    (OpenSSL's default form) whose passphrase worked is a form this library
    cannot read.
    """
    secret = passphrase() if passphrase is not None else None
    if secret is None:
        raise SealError(
            "This private key has a passphrase: run with -it to be asked "
            "for it, or give --passphrase-file."
        ) from None
    try:
        return serialization.load_pem_private_key(data, password=secret)
    except (ValueError, TypeError) as error:
        wrong = "password" in str(error).lower()
        if wrong or len(data) < _SMALL_ENCRYPTED:
            raise SealError(WRONG_PASSPHRASE) from None
        raise SealError(UNREADABLE_KEY) from None
    except Exception:  # an algorithm this library lacks
        raise SealError(UNREADABLE_KEY) from None


def private_fingerprint(private):
    """The fingerprint of a private key's public key."""
    return fingerprint(
        private.public_key().public_bytes(
            serialization.Encoding.DER,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )


def _encapsulate(recipient):
    """A fresh encapsulation to a recipient: ``(ciphertext, shared secret)``."""
    # ``cryptography`` returns the shared secret first.
    secret, ciphertext = recipient.public.encapsulate()
    if len(secret) != SHARED_SECRET or len(ciphertext) != ENCAPSULATION:
        raise SealError("The backup encryption key could not be used.")
    return ciphertext, secret


def _code(secret):
    """The 16-digit code of a shared secret, as the fixed commands print it."""
    return hmac.new(CODE_LABEL, secret, hashlib.sha384).hexdigest()[:16]


def _file_key(secret, line):
    """The AES-256 key of a file: HKDF-SHA-384 over its secret and header."""
    info = FILE_KEY_LABEL + b"\x00" + hashlib.sha384(line).digest()
    return HKDF(
        algorithm=hashes.SHA384(), length=DATA_KEY, salt=None, info=info
    ).derive(secret)


def _nonce(index):
    """Chunk positions are the nonces: 12 bytes, big-endian, never repeated."""
    return index.to_bytes(NONCE, "big")


def _read_full(source, size):
    """Read until ``size`` bytes or the end of the stream, however split."""
    parts, remaining = [], size
    while remaining > 0:
        part = source.read(remaining)
        if not part:
            break
        parts.append(part)
        remaining -= len(part)
    return b"".join(parts)


def header_line(header):
    """One header's exact bytes: sorted keys, no spaces, ASCII, a line feed."""
    return (
        json.dumps(header, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        + "\n"
    ).encode("ascii")


def seal(source, sink, *, recipient, kind):
    """Encrypt everything read from source into sink; return (bytes, sha256).

    The count and digest describe the plaintext, so a manifest can name what
    was backed up without keeping it. Every chunk but the last holds exactly
    ``CHUNK`` bytes; the last is shorter, and empty when the length is a
    multiple of ``CHUNK`` (an empty input still writes one empty chunk), so
    the end of the data is authenticated. The encryption is anonymous:
    anyone holding the public key can produce a file that opens, so a set's
    origin is proved by the manifest digest the backup records.
    """
    if not isinstance(recipient, Recipient) or kind not in KINDS:
        raise TypeError("A recipient and a known backup kind are required.")
    # A fresh encapsulation per file gives each file its own key, so a
    # position nonce never repeats under a key.
    encapsulation, secret = _encapsulate(recipient)
    line = header_line(
        {
            "version": VERSION,
            "kind": kind,
            "recipient": recipient.fingerprint,
            "chunk": CHUNK,
            "encapsulation": base64.b64encode(encapsulation).decode("ascii"),
        }
    )
    sink.write(MAGIC + line)
    aes, digest, total = AESGCM(_file_key(secret, line)), hashlib.sha256(), 0
    # Chunk 0 binds the header to the key: a header rewritten around the
    # same chunks, or chunks moved under another header, fail to open.
    sink.write(_nonce(0) + aes.encrypt(_nonce(0), hashlib.sha384(line).digest(), None))
    index = 1
    while True:
        chunk = _read_full(source, CHUNK)
        digest.update(chunk)
        total += len(chunk)
        sink.write(_nonce(index) + aes.encrypt(_nonce(index), chunk, None))
        index += 1
        if len(chunk) < CHUNK:
            break
    return total, digest.hexdigest()


OLD_FORMAT = (
    "This backup was sealed in the older format, which this release cannot open."
)
MALFORMED = "The sealed backup header is malformed."
CHANGED_HEADER = "The sealed backup header is not the one sealed."
FAILED = "The sealed backup failed authentication."
TRUNCATED = "The sealed backup is truncated."


def _header(source):
    """Read and validate the magic and header line; return (header, line).

    No header value is quoted in any refusal here: the header is admitted
    only once it has exactly the five members, each matching its rule, and
    encodes back to exactly the bytes read.
    """
    magic = _read_full(source, len(MAGIC))
    if magic == OLD_MAGIC:
        raise SealError(OLD_FORMAT)
    if magic != MAGIC:
        raise SealError("This is not a sealed backup.")
    line = source.readline(MAX_HEADER)
    if not line.endswith(b"\n"):
        raise SealError(MALFORMED)
    try:
        header = json.loads(line)
    except (ValueError, UnicodeDecodeError, RecursionError):
        # RecursionError: deep nesting, whose limit varies by interpreter.
        raise SealError(MALFORMED) from None
    if (
        type(header) is not dict
        or set(header) != HEADER_MEMBERS
        or type(header["version"]) is not int
        or header["version"] != VERSION
        # The type first: a list or object kind is unhashable, and must be
        # "malformed" rather than a TypeError.
        or type(header["kind"]) is not str
        or header["kind"] not in KINDS
        or type(header["recipient"]) is not str
        or not FINGERPRINT.fullmatch(header["recipient"])
        or type(header["chunk"]) is not int
        or header["chunk"] != CHUNK
        or type(header["encapsulation"]) is not str
    ):
        raise SealError(MALFORMED)
    encapsulation = _base64(header["encapsulation"])
    if (
        encapsulation is None
        or len(encapsulation) != ENCAPSULATION
        or header_line(header) != line
    ):
        raise SealError(MALFORMED)
    return header, line, encapsulation


def _frame(source, aes, index, size):
    """Read and open one frame at its position; return (plaintext, full).

    A read of fewer than a nonce and tag, none at all included, is a
    truncated file: the writer always writes a data chunk after chunk 0 and
    a short last one, so the end of the data is authenticated.
    """
    frame = _read_full(source, NONCE + size + TAG)
    if len(frame) < NONCE + TAG:
        raise SealError(TRUNCATED)
    # The reader's own counter is the nonce; a frame that carries another
    # (a moved or repeated chunk) is refused before it is opened.
    if frame[:NONCE] != _nonce(index):
        raise SealError(FAILED)
    try:
        plaintext = aes.decrypt(_nonce(index), frame[NONCE:], None)
    except InvalidTag:
        raise SealError(FAILED) from None
    return plaintext, len(frame) == NONCE + size + TAG


def _open_header_frame(source, aes, line):
    """Read chunk 0: the header line's SHA-384 digest, sealed as a chunk.

    It confirms the key before any data is read; a wrong key, or a header or
    encapsulation changed in any way, gives another file key, so it fails to
    authenticate or is not the header's digest.
    """
    frame = _read_full(source, HEADER_FRAME)
    if len(frame) < HEADER_FRAME:
        raise SealError(TRUNCATED)
    if frame[:NONCE] != _nonce(0):
        raise SealError(FAILED)
    try:
        digest = aes.decrypt(_nonce(0), frame[NONCE:], None)
    except InvalidTag:
        raise SealError(CHANGED_HEADER) from None
    if not hmac.compare_digest(digest, hashlib.sha384(line).digest()):
        raise SealError(CHANGED_HEADER)


def open_sealed(source, sink, *, private):
    """Decrypt a sealed backup; return (kind, bytes, sha256) of the plaintext.

    The reader's checks run in the specification's order ("How a reader
    checks a file"), refusing at the first failure. A wrong key, a changed
    byte, a missing, repeated or reordered chunk, trailing data and a
    truncated file are all refused; the caller discards sink on failure.
    """
    if not isinstance(private, mlkem.MLKEM1024PrivateKey):
        raise TypeError("A private key is required.")
    header, line, encapsulation = _header(source)
    if header["recipient"] != private_fingerprint(private):
        # Quoted only because the header was admitted above.
        raise SealError(
            "The sealed backup is for the key with fingerprint "
            f"{header['recipient']}, not this one."
        )
    # Decapsulation never fails (implicit rejection): a wrong key or a
    # changed encapsulation gives an unrelated secret, so chunk 0 fails.
    aes = AESGCM(_file_key(private.decapsulate(encapsulation), line))
    _open_header_frame(source, aes, line)
    digest, total = hashlib.sha256(), 0
    index = 1
    while True:
        chunk, full = _frame(source, aes, index, CHUNK)
        digest.update(chunk)
        total += len(chunk)
        sink.write(chunk)
        index += 1
        if not full:
            break
    # No data may follow the last chunk unnoticed, however reads were split.
    if source.read(1):
        raise SealError(FAILED)
    return header["kind"], total, digest.hexdigest()


# A key-possession proof (operations specification, "Proving the private
# key"): the server encapsulates a fresh secret to a pasted public key, and
# only the matching private key, on the parish's own computer, recovers it.
# The fixed ``openssl`` commands below print a short code derived from it;
# the secret itself never leaves the server or the key computer.
# The challenge: a 1,568-byte encapsulation as one line of base64, no prefix.
CHALLENGE_LENGTH = 2092
CODE_LENGTH = 16
_CODE = re.compile(rf"[0-9a-f]{{{CODE_LENGTH}}}")

# The fixed commands, character for character as the operations
# specification, the Admin page, ``pk-admin`` and the backup runbook give
# them. The challenge is data, never part of a command. The Mac form names
# Homebrew's ``openssl`` (the one built into macOS cannot make these keys)
# through ``brew --prefix``, on either kind of Mac, with every ``openssl``
# replaced by this text and nothing else different.
MAC_OPENSSL = '"$(brew --prefix openssl)/bin/openssl"'


def mac_form(command):
    """The Mac form of a fixed command: Homebrew's ``openssl`` in every place."""
    return re.sub(r"\bopenssl\b", lambda _match: MAC_OPENSSL, command)


# The key folder's date, which the page fills in (the browser's own date):
# the only part of any fixed command that ever varies.
DATE_PLACEHOLDER = "YYYY-MM-DD"
_FOLDER = f"stewardship-backup-key-{DATE_PLACEHOLDER}"
_GENPKEY = (
    "openssl genpkey -algorithm ML-KEM-1024 -provparam ml-kem.output_formats=seed-only"
)
# The passphrase form encrypts the seed form with PBKDF2 at 600,000
# iterations (review finding F10): ``genpkey``'s own cipher uses 2,048.
_ENCRYPT = (
    " | openssl pkcs8 -topk8 -v2 aes-256-cbc -iter 600000 "
    "-provparam ml-kem.output_formats=seed-only"
)


def _make(passphrase):
    """The command that makes the key folder, the pair and its public file.

    ``passphrase`` pipes the seed form through ``openssl pkcs8``; nothing
    else differs (operations specification, "Making the pair").
    """
    encrypt = _ENCRYPT if passphrase else ""
    return (
        f"cd && (umask 077 && mkdir {_FOLDER}) && cd {_FOLDER} && "
        f"(umask 077 && set -C && {_GENPKEY}{encrypt} > stewardship-backup.key) && "
        "openssl pkey -in stewardship-backup.key -pubout -out "
        "stewardship-backup.pub"
    )


# The commands that make the pair and show what to keep and paste, in the
# page's order, with ``DATE_PLACEHOLDER`` where the date goes. ``form`` is
# the key form check: 172 bytes, or 347 with a passphrase.
KEY_COMMANDS = {
    "version": "openssl version",
    "make": _make(passphrase=False),
    "make_passphrase": _make(passphrase=True),
    "form": "wc -c stewardship-backup.key",
    "folder": f"cd ~/{_FOLDER}",
    "fingerprint": (
        "openssl pkey -pubin -in stewardship-backup.pub -outform DER | "
        "openssl dgst -sha256 -r | cut -c1-16"
    ),
    "show": "cat stewardship-backup.pub",
}
KEY_FORM_SIZE = 172
KEY_FORM_SIZE_PASSPHRASE = 347

_DECAP = (
    "openssl base64 -d -A | openssl pkeyutl -decap -inkey stewardship-backup.key | "
    "openssl dgst -sha384 -hmac pk-stewardship-backup-key-code-v3 -r | cut -c1-16"
)
_PROOF_FILE = "openssl base64 -d -A -in challenge.txt | " + _DECAP.split(" | ", 1)[1]
# ``macos`` and ``macos_file`` are the Mac forms, from the clipboard and
# from the challenge saved as ``challenge.txt``; ``git_bash`` reads Windows'
# clipboard in Git Bash; ``file`` is the Linux (and Git Bash) file form.
PROOF_COMMANDS = {
    "macos": mac_form(f"pbpaste | {_DECAP}"),
    "macos_file": mac_form(_PROOF_FILE),
    "git_bash": f"cat /dev/clipboard | {_DECAP}",
    "file": _PROOF_FILE,
}
KEY_CHECK_COMMAND = (
    "tr -d '\\r' < manifest.json | sed -n "
    '\'s/^ *"key_check": "\\([A-Za-z0-9+/=]*\\)",*$/\\1/p\' | ' + _DECAP
)
KEY_CHECK_COMMAND_MAC = mac_form(KEY_CHECK_COMMAND)


class CodeRefused(ValueError):
    """A pasted code that is not the challenge's; ``code`` names the refusal."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def read_code(text):
    """Read a pasted code leniently: any case, spaces and hyphens dropped.

    Raises ``CodeRefused`` for a code that is not 16 hexadecimal digits
    (``code_format``), and for the code the fixed commands print when
    ``openssl`` failed, the code of nothing (``code_openssl_failed``).
    """
    value = "".join(text.split()).replace("-", "").lower()
    if not _CODE.fullmatch(value):
        raise CodeRefused("code_format")
    if value == FAILED_CODE:
        raise CodeRefused("code_openssl_failed")
    return value


def seal_proof(recipient):
    """Return ``(challenge, code)``: an encapsulation and its secret's code."""
    encapsulation, secret = _encapsulate(recipient)
    return base64.b64encode(encapsulation).decode("ascii"), _code(secret)


def key_check(recipient):
    """The manifest's ``(key_check, key_check_code)``: a fresh encapsulation.

    Decapsulating ``key_check`` with a kept private key prints
    ``key_check_code`` (operations specification, "Manifest key check").
    Its secret is used for nothing else, so the code a manifest shows says
    nothing.
    """
    challenge, code = seal_proof(recipient)
    return challenge, code
