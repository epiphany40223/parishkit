"""A sealed backup opens only with its key, whole and unchanged (#2548).

The admitted-key parser, the fingerprint, sealing format 3 and its strict
reader, the proof challenge and its code and the manifest's key check, each
against the operations specification's "Backup encryption key" and "Sealed
backup files". Every key here is a throwaway one (``backup_keys``), and the
fixtures were made by the real ``openssl``. The Backup encryption key page's
link to the runbook those commands are compared with is here too.
"""

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tomllib
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import (
    ec,
    ed448,
    ed25519,
    mldsa,
    mlkem,
    rsa,
    x448,
    x25519,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from parishkit import __version__
from parishkit.stewardship import backup_sealing as sealing
from parishkit.stewardship.accounts import backup_key

from .backup_keys import (
    FIXTURES,
    OLD_STORED_KEY,
    PASSPHRASE,
    code_of,
    der,
    fingerprint,
    private_key,
    private_pem,
    proof_code,
    public_pem,
    stored,
)

ROOT = Path(__file__).resolve().parents[2]
OPERATIONS = ROOT / "docs/specs/stewardship/operations/spec.md"
RUNBOOK = ROOT / "docs/guides/stewardship-backup-runbook.md"


def fixture(name):
    """One committed throwaway ``openssl`` file's bytes."""
    return (FIXTURES / name).read_bytes()


@pytest.fixture
def keys():
    """The throwaway private key and its admitted recipient."""
    private = private_key()
    return private, sealing.parse_public_key(public_pem(private))


def refusal(text):
    """The refusal code the parser gives ``text``, with its message checked."""
    with pytest.raises(sealing.KeyRefused) as caught:
        sealing.parse_public_key(text)
    messages = [
        *sealing.KEY_REFUSALS.values(),
        sealing.KEY_ALGORITHM_REFUSAL.split("{name}")[1],
    ]
    assert any(message in str(caught.value) for message in messages)
    return caught.value.code


def pem_of(raw_der, label="PUBLIC KEY"):
    """One PEM block holding ``raw_der``."""
    text = base64.b64encode(raw_der).decode()
    lines = [text[i : i + 64] for i in range(0, len(text), 64)]
    return "\n".join([f"-----BEGIN {label}-----", *lines, f"-----END {label}-----"])


def subject_public_key(key):
    """A key's SubjectPublicKeyInfo PEM."""
    return (
        key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )


# Admitted public keys.


def test_the_making_commands_public_key_is_admitted_as_it_is(keys):
    """The PEM openssl writes is admitted; its fingerprint is the DER's."""
    private, recipient = keys
    pem = public_pem(private)
    assert len(pem) == 2206 and len(pem.splitlines()) == 36
    raw = der(private)
    assert recipient.der == raw and len(raw) == 1590
    assert recipient.fingerprint == fingerprint(private)
    assert re.fullmatch(r"[0-9a-f]{16}", recipient.fingerprint)
    assert sealing.pem_text(recipient) == pem


def test_the_openssl_public_key_fixture_is_admitted():
    """The key ``openssl pkey -pubout`` wrote, and the fingerprint it prints."""
    text = fixture("throwaway-seed.pub").decode("ascii")
    assert len(text) == 2206
    recipient = sealing.parse_public_key(text)
    assert (
        recipient.fingerprint
        == fixture("throwaway-fingerprint.txt").decode("ascii").strip()
    )
    assert sealing.pem_text(recipient) == text
    private = sealing.load_private(FIXTURES / "throwaway-seed.key")
    assert sealing.private_fingerprint(private) == recipient.fingerprint


@pytest.mark.parametrize(
    "change",
    [
        # A browser text area sends CR LF; a terminal copy may add spaces.
        lambda pem: pem.replace("\n", "\r\n"),
        lambda pem: "  \n" + pem + "\n\n\t",
        lambda pem: "\n".join(line + " \t" for line in pem.splitlines()),
        # Any line width.
        lambda pem: "\n".join(
            [
                sealing.PEM_BEGIN,
                "".join(pem.splitlines()[1:-1]),
                sealing.PEM_END,
            ]
        ),
    ],
    ids=["crlf", "outside", "line-ends", "one-line"],
)
def test_line_endings_and_surrounding_whitespace_are_admitted(keys, change):
    """Every admitted variant has the same key and fingerprint."""
    private, recipient = keys
    assert (
        sealing.parse_public_key(change(public_pem(private))).fingerprint
        == recipient.fingerprint
    )


def test_a_private_key_is_refused_first_whatever_its_length(keys):
    """Rule 1: a PRIVATE KEY label anywhere, before the length (key_private)."""
    private, _ = keys
    assert refusal(private_pem(private)) == "key_private"
    assert refusal(private_pem(private, PASSPHRASE)) == "key_private"
    assert refusal(fixture("throwaway-seed.key").decode()) == "key_private"
    assert refusal(fixture("throwaway-passphrase.key").decode()) == "key_private"
    assert refusal(fixture("throwaway-default-form.key").decode()) == "key_private"
    assert refusal(public_pem(private) + "x" * 5000 + "PRIVATE KEY") == "key_private"
    assert refusal("not my private key\n" + public_pem(private)) == "key_private"
    # Text longer than the length limit is still named as a private key.
    assert refusal("x" * 5000 + "PRIVATE KEY") == "key_private"
    # Any white space between the label's words, whatever the rest holds.
    for between in ("  ", "\t", "\u00a0", "\u2003 "):
        assert refusal("junk! private" + between + "key") == "key_private"


def bare(raw, wrap=None):
    """Bare base64 of DER bytes, optionally wrapped as a terminal would."""
    text = base64.b64encode(raw).decode()
    if wrap is None:
        return text
    return "\r\n".join(text[i : i + wrap] for i in range(0, len(text), wrap))


def private_ders():
    """DER private keys of several kinds, by test id."""
    private = private_key()
    pkcs8 = private.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    encrypted = private.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.BestAvailableEncryption(PASSPHRASE),
    )

    def body(name):
        """The DER inside one fixture's PEM lines."""
        lines = fixture(name).decode("ascii").splitlines()[1:-1]
        return base64.b64decode("".join(lines))

    ec_key = ec.generate_private_key(ec.SECP256R1())
    return {
        "seed": pkcs8,
        "encrypted": encrypted,
        "openssl-seed": body("throwaway-seed.key"),
        "openssl-passphrase": body("throwaway-passphrase.key"),
        "openssl-default": body("throwaway-default-form.key"),
        "openssl-default-encrypted": body("throwaway-default-form-encrypted.key"),
        "openssl-expanded-only": body("throwaway-expanded-only.key"),
        "rsa": rsa.generate_private_key(65537, 2048).private_bytes(
            serialization.Encoding.DER,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ),
        "ec": ec_key.private_bytes(
            serialization.Encoding.DER,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    }


@pytest.mark.parametrize("wrap", [None, 64, 76], ids=["one-line", "64", "76"])
@pytest.mark.parametrize("kind", list(private_ders()))
def test_a_bare_base64_private_key_is_refused_before_the_length(kind, wrap):
    """Rule 2: a private key's base64 without PEM lines is key_private.

    OpenSSL's default ML-KEM form (about 4,300 characters or more) is over
    the length limit and cryptography cannot read it, and still gets
    key_private, never key_too_long.
    """
    text = bare(private_ders()[kind], wrap)
    if kind.startswith("openssl-default") or kind == "openssl-expanded-only":
        assert len(text) > sealing.MAX_PUBLIC_KEY
    assert refusal(text) == "key_private"


def lines_of(text):
    """Base64 in the 64-character lines of a PEM body."""
    return "\n".join(text[i : i + 64] for i in range(0, len(text), 64))


@pytest.mark.parametrize("kind", ["seed", "encrypted", "openssl-default", "ec"])
@pytest.mark.parametrize(
    "damage",
    [
        lambda raw: bare(raw).rstrip("="),
        lambda raw: base64.urlsafe_b64encode(raw).decode(),
        lambda raw: base64.urlsafe_b64encode(raw).decode().rstrip("="),
        lambda raw: bare(raw)[:20] + " " + bare(raw)[20:],
        lambda raw: "\u00a0" + bare(raw)[:20] + "\n\n  " + bare(raw)[20:],
        lambda raw: "me@desk ~ % cat stewardship-backup.key\n" + lines_of(bare(raw)),
        lambda raw: lines_of(bare(raw)) + "\nme@desk ~ % ",
        lambda raw: pem_of(raw),
        lambda raw: pem_of(raw).replace("\n", " "),
        lambda raw: pem_of(raw).replace("\n", ""),
        lambda raw: pem_of(raw, "PRIVATE\u00a0KEY"),
        lambda raw: pem_of(raw, "PRIVATE  KEY"),
        lambda raw: pem_of(raw, "Encrypted Private\tKey"),
    ],
    ids=[
        "no-padding",
        "url-safe",
        "url-safe-no-padding",
        "inner-space",
        "no-break-space-and-blank-line",
        "prompt-before",
        "prompt-after",
        "public-labels",
        "public-labels-spaces",
        "public-labels-one-line",
        "no-break-space-label",
        "two-space-label",
        "tab-label",
    ],
)
def test_a_damaged_private_key_copy_is_still_named_as_one(kind, damage):
    """Rules 1 and 2: a near miss gets the words that say to treat it as exposed."""
    assert refusal(damage(private_ders()[kind])) == "key_private"


def test_the_raw_private_seed_is_a_private_key():
    """Rule 2: 64 bytes without PEM lines are the seed; inside them, no key."""
    seed = bytes(range(64))
    assert refusal(bare(seed)) == "key_private"
    assert refusal(bare(seed).rstrip("=")) == "key_private"
    assert refusal("$ xxd -p -r seed.hex | base64\n" + bare(seed)) == "key_private"
    assert refusal(bare(bytes(63))) == "key_incomplete"
    assert refusal(bare(bytes(65))) == "key_incomplete"
    assert refusal(pem_of(seed)) == "key_incomplete"


def test_a_public_key_is_never_taken_for_a_private_one(keys):
    """The near-miss reading refuses no public key, in any admitted layout."""
    private, _ = keys
    pem = public_pem(private)
    for text in (pem, pem.replace("\n", "\r\n"), "\n" + pem + " "):
        assert not sealing._holds_private_key(text)
    # A line end between the words is no label: a public key's base64 could
    # hold both, at the end and start of two lines.
    assert refusal("PRIVATE\nKEY") == "key_incomplete"
    body = "".join(pem.splitlines()[1:-1])
    assert refusal(body) == "key_incomplete"


def test_the_ordered_refusals(keys):
    """Rules 2 to 8, each with its stable code, in the specification's order."""
    private, _ = keys
    pem = public_pem(private)
    body = pem.splitlines()[1:-1]
    x = x25519.X25519PrivateKey.generate()
    old_public = base64.b64encode(
        x.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
    ).decode()
    old_private = base64.b64encode(
        x.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
    ).decode()
    rsa_key = rsa.generate_private_key(65537, 2048)
    rsa_public = rsa_key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.PKCS1
    )
    ssh = rsa_key.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    )
    cases = {
        # 3: one character over the limit, even of a valid-looking key.
        pem + " " * (sealing.MAX_PUBLIC_KEY - len(pem) + 1): "key_too_long",
        # Bare base64 over the limit that is no private key.
        "A" * (sealing.MAX_PUBLIC_KEY + 4): "key_too_long",
        # 4: a one-line X25519 key, public or private.
        old_public: "key_old_format",
        old_private: "key_old_format",
        OLD_STORED_KEY: "key_old_format",
        # 5: two blocks.
        pem + pem_of(b"x" * 30): "key_several",
        # Two whole keys are over the length, which is checked first.
        pem + pem: "key_too_long",
        # 6: another label, or an OpenSSH line.
        rsa_public.decode(): "key_other_format",
        "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----": (
            "key_other_format"
        ),
        ssh.decode(): "key_other_format",
        # 7: anything else that is not one whole public key.
        "": "key_incomplete",
        "hello": "key_incomplete",
        "\n".join(pem.splitlines()[:-1]): "key_incomplete",
        "\n".join([sealing.PEM_BEGIN, *body[:-1], sealing.PEM_END]): "key_incomplete",
        "\n".join([sealing.PEM_BEGIN, *body, "", sealing.PEM_END]): "key_incomplete",
        "\n".join([sealing.PEM_BEGIN, body[0] + "!", *body[1:], sealing.PEM_END]): (
            "key_incomplete"
        ),
        "text before\n" + pem: "key_incomplete",
        pem + "$ cat stewardship-backup.pub\n": "key_incomplete",
        # Bare base64 of the public key: no PEM lines.
        "".join(body): "key_incomplete",
    }
    for text, code in cases.items():
        assert refusal(text) == code, (code, text[:40])


def test_trailing_or_non_canonical_der_is_incomplete(keys):
    """Bytes after the key, or another encoding, are no whole key (rule 7)."""
    private, recipient = keys
    assert refusal(pem_of(recipient.der + b"\0")) == "key_incomplete"
    # An RSA key in PKCS#1 under the SPKI label: openssl's fingerprint of it
    # would differ, so it is not admitted as a whole key.
    pkcs1 = (
        rsa.generate_private_key(65537, 2048)
        .public_key()
        .public_bytes(serialization.Encoding.DER, serialization.PublicFormat.PKCS1)
    )
    assert refusal(pem_of(pkcs1)) == "key_incomplete"
    # The same SPKI with explicit NULL parameters is another encoding.
    body = recipient.der[4:]
    assert body[:13] == bytes.fromhex("300b0609608648016503040403")
    with_null = bytes.fromhex("300d0609608648016503040403" + "0500") + body[13:]
    tail = len(with_null)
    spki = b"\x30\x82" + tail.to_bytes(2, "big") + with_null
    assert refusal(pem_of(spki)) == "key_incomplete"


def test_a_key_with_a_bad_coefficient_is_incomplete(keys):
    """A coefficient of 4,095 (>= q) fails FIPS 203's encapsulation-key check."""
    _, recipient = keys
    start = len(recipient.der) - 1568
    damaged = bytearray(recipient.der)
    # Coefficients are 12 bits each, little-endian: the first byte and the
    # low half of the second hold the first one, set to 4,095 (0xFFF).
    damaged[start] = 0xFF
    damaged[start + 1] |= 0x0F
    assert refusal(pem_of(bytes(damaged))) == "key_incomplete"


def test_other_algorithms_are_named():
    """Rule 8: a whole public key of another algorithm, named from the list."""
    expected = {
        "RSA": subject_public_key(rsa.generate_private_key(65537, 2048)),
        "X25519": subject_public_key(x25519.X25519PrivateKey.generate()),
        "X448": subject_public_key(x448.X448PrivateKey.generate()),
        "EC": subject_public_key(ec.generate_private_key(ec.SECP256R1())),
        "Ed25519": subject_public_key(ed25519.Ed25519PrivateKey.generate()),
        "Ed448": subject_public_key(ed448.Ed448PrivateKey.generate()),
        "ML-KEM-768": subject_public_key(mlkem.MLKEM768PrivateKey.generate()),
        "ML-DSA": subject_public_key(mldsa.MLDSA65PrivateKey.generate()),
    }
    for name, pem in expected.items():
        with pytest.raises(sealing.KeyRefused) as caught:
            sealing.parse_public_key(pem)
        assert caught.value.code == "key_not_mlkem"
        assert str(caught.value) == sealing.KEY_ALGORITHM_REFUSAL.format(name=name)
        assert str(caught.value).startswith(f"This is an {name} key.")


def test_an_unknown_algorithm_is_not_ml_kem():
    """A well-formed SPKI of an unlisted algorithm gets the plain message."""
    # An enterprise OID no library knows: whole in shape, of no algorithm
    # the list names.
    algorithm = bytes.fromhex("300b" + "06092b060104018f5a0101")
    bits = bytes.fromhex("0303" + "000102")
    inner = algorithm + bits
    spki = b"\x30" + bytes([len(inner)]) + inner
    with pytest.raises(sealing.KeyRefused) as caught:
        sealing.parse_public_key(pem_of(spki))
    assert caught.value.code == "key_not_mlkem"
    assert str(caught.value) == sealing.KEY_REFUSALS["key_not_mlkem"]


def test_the_refusal_messages_are_the_specifications():
    """Each message appears in the operations specification word for word."""
    text = " ".join(OPERATIONS.read_text(encoding="utf-8").split())
    messages = dict(sealing.KEY_REFUSALS)
    # The closed list of algorithms follows the specification's order.
    messages["algorithm"] = sealing.KEY_ALGORITHM_REFUSAL.split("{name}")[1]
    for message in messages.values():
        assert message.strip() in text, message
    for name in (
        "RSA",
        "X25519",
        "X448",
        "EC",
        "Ed25519",
        "Ed448",
        "ML-KEM-512",
        "ML-KEM-768",
        "ML-DSA",
    ):
        assert name in sealing._OID.values()
    assert sealing.MAX_PUBLIC_KEY == 4096


def test_the_stored_form_round_trips_and_nothing_else(keys):
    """The stored form is the parser's own output, 2,120 characters."""
    private, recipient = keys
    text = sealing.public_text(recipient)
    assert text == stored(private)
    assert len(text) == sealing.MAX_STORED_KEY == 2120 and "\n" not in text
    assert sealing.parse_stored_key(text).fingerprint == recipient.fingerprint
    for damaged in (
        text + "=",
        text[:-4],
        " " + text,
        text.lower(),
        public_pem(private),
        "x" * (sealing.MAX_STORED_KEY + 1),
        "",
        # No older form: an X25519 line, or RSA's shorter one.
        OLD_STORED_KEY,
        base64.b64encode(
            rsa.generate_private_key(65537, 2048)
            .public_key()
            .public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        ).decode(),
    ):
        with pytest.raises(sealing.KeyRefused):
            sealing.parse_stored_key(damaged)


def test_key_files_are_read_with_the_same_parser(tmp_path, keys):
    """The backup_data file is admitted by the one parser, bounded."""
    private, recipient = keys
    (tmp_path / "public").write_text(public_pem(private))
    assert sealing.Recipient.load(tmp_path / "public").der == recipient.der
    (tmp_path / "private").write_text(private_pem(private))
    (tmp_path / "old").write_text(OLD_STORED_KEY + "\n")
    (tmp_path / "binary").write_bytes(b"\xff\xfe")
    codes = {"private": "key_private", "old": "key_old_format"}
    codes["binary"] = "key_incomplete"
    for name, code in codes.items():
        with pytest.raises(sealing.KeyRefused) as caught:
            sealing.Recipient.load(tmp_path / name)
        assert caught.value.code == code
    with pytest.raises(sealing.SealError, match="cannot be read"):
        sealing.Recipient.load(tmp_path / "missing")


# Private keys.


def test_private_keys_are_read_with_or_without_a_passphrase(tmp_path, keys):
    """PKCS#8 and encrypted PKCS#8; the passphrase is asked for only when needed."""
    private, recipient = keys
    asked = []

    def passphrase():
        """Record each request for the passphrase."""
        asked.append(True)
        return b"correct horse battery staple"

    plain = tmp_path / "plain"
    plain.write_text(private_pem(private))
    assert sealing.private_fingerprint(sealing.load_private(plain, passphrase)) == (
        recipient.fingerprint
    )
    assert asked == []
    locked = tmp_path / "locked"
    locked.write_text(private_pem(private, b"correct horse battery staple"))
    assert sealing.load_private(locked, passphrase)
    assert asked == [True]
    with pytest.raises(sealing.SealError, match="has a passphrase: run with -it"):
        sealing.load_private(locked)
    with pytest.raises(sealing.SealError, match="has a passphrase"):
        sealing.load_private(locked, lambda: None)
    for wrong in (b"wrong", b"", b"x" * 40):
        with pytest.raises(sealing.SealError) as caught:
            sealing.load_private(locked, lambda wrong=wrong: wrong)
        assert str(caught.value) == sealing.WRONG_PASSPHRASE


def test_openssls_private_keys_are_read():
    """The making command's files: 172 bytes, or 347 with the passphrase."""
    seed = FIXTURES / "throwaway-seed.key"
    assert seed.stat().st_size == sealing.KEY_FORM_SIZE == 172
    locked = FIXTURES / "throwaway-passphrase.key"
    assert locked.stat().st_size == sealing.KEY_FORM_SIZE_PASSPHRASE == 347
    recipient = sealing.parse_public_key(fixture("throwaway-seed.pub").decode("ascii"))
    assert sealing.private_fingerprint(sealing.load_private(seed)) == (
        recipient.fingerprint
    )
    private = sealing.load_private(locked, lambda: PASSPHRASE)
    assert isinstance(private, mlkem.MLKEM1024PrivateKey)


@pytest.mark.parametrize(
    "name",
    [
        "throwaway-default-form.key",
        "throwaway-default-form-encrypted.key",
        "throwaway-expanded-only.key",
    ],
)
def test_openssls_other_private_key_forms_are_refused_with_the_rewrite(name):
    """The default form is unreadable: the refusal gives the rewriting command."""
    with pytest.raises(sealing.SealError) as caught:
        sealing.load_private(FIXTURES / name, lambda: PASSPHRASE)
    assert str(caught.value) == sealing.UNREADABLE_KEY
    assert "-provparam ml-kem.output_formats=seed-only" in sealing.UNREADABLE_KEY
    assert "172 bytes, 347 with a passphrase" in sealing.UNREADABLE_KEY
    with pytest.raises(sealing.SealError) as caught:
        sealing.load_private(
            FIXTURES / "throwaway-default-form-encrypted.key", lambda: b"wrong"
        )
    assert str(caught.value) == sealing.WRONG_PASSPHRASE


def test_anything_but_an_ml_kem_1024_private_key_is_refused(tmp_path, keys):
    """A public key, junk and keys of other algorithms are no private key."""
    private, _ = keys
    others = {
        "rsa": rsa.generate_private_key(65537, 2048),
        "ml-kem-768": mlkem.MLKEM768PrivateKey.generate(),
        "x25519": x25519.X25519PrivateKey.generate(),
    }
    for name, key in others.items():
        (tmp_path / name).write_text(private_pem(key))
        with pytest.raises(sealing.SealError) as caught:
            sealing.load_private(tmp_path / name)
        assert str(caught.value) == "This private key is not an ML-KEM-1024 key."
    for name, text in {
        "public": public_pem(private),
        "junk": "not a key\n",
        "old": OLD_STORED_KEY + "\n",
    }.items():
        (tmp_path / name).write_text(text)
        with pytest.raises(sealing.SealError, match="is not a private key"):
            sealing.load_private(tmp_path / name)
    (tmp_path / "broken").write_text(
        "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"
    )
    with pytest.raises(sealing.SealError) as caught:
        sealing.load_private(tmp_path / "broken")
    assert str(caught.value) == sealing.UNREADABLE_KEY
    with pytest.raises(sealing.SealError, match="cannot be read"):
        sealing.load_private(tmp_path / "missing")


def test_a_private_key_file_over_its_limit_is_refused(tmp_path, keys):
    """A whole key with more than 64 KiB after it is no private key file."""
    private, _ = keys
    path = tmp_path / "long"
    text = private_pem(private)
    path.write_text(text + "\n" * (sealing.MAX_KEY_FILE - len(text)))
    assert sealing.load_private(path)
    path.write_text(text + "\n" * (sealing.MAX_KEY_FILE - len(text) + 1))
    with pytest.raises(sealing.SealError, match="is not a private key"):
        sealing.load_private(path)


# Sealing format 3.


def seal_bytes(plaintext, recipient, *, kind="database"):
    """The sealed file of one plaintext."""
    sealed = io.BytesIO()
    count, digest = sealing.seal(
        io.BytesIO(plaintext), sealed, recipient=recipient, kind=kind
    )
    assert count == len(plaintext)
    assert digest == hashlib.sha256(plaintext).hexdigest()
    return bytes(sealed.getvalue())


def open_bytes(data, private):
    """Open a sealed file; return ((kind, count, digest), plaintext)."""
    opened = io.BytesIO()
    result = sealing.open_sealed(io.BytesIO(data), opened, private=private)
    return result, opened.getvalue()


def refused(data, private):
    """The one sentence ``backup-open`` refuses ``data`` with."""
    with pytest.raises(sealing.SealError) as caught:
        open_bytes(data, private)
    return str(caught.value)


@pytest.mark.parametrize(
    "size",
    [0, 1, sealing.CHUNK - 1, sealing.CHUNK, sealing.CHUNK + 1, 2 * sealing.CHUNK],
    ids=["empty", "one", "short", "exact", "over", "two"],
)
def test_every_chunk_boundary_roundtrips(keys, size):
    """Empty, short, exact and multi-chunk inputs come back byte for byte."""
    private, recipient = keys
    plaintext = bytes(range(256)) * (size // 256) + bytes(size % 256)
    data = seal_bytes(plaintext, recipient)
    (kind, count, digest), opened = open_bytes(data, private)
    assert opened == plaintext and kind == "database"
    assert count == size and digest == hashlib.sha256(plaintext).hexdigest()


class Trickle(io.RawIOBase):
    """A stream that returns at most a few bytes per read, as a pipe may."""

    def __init__(self, data, step):
        self.data, self.step = memoryview(data), step

    def readable(self):
        return True

    def read(self, size=-1):
        size = self.step if size < 0 else min(size, self.step)
        part, self.data = bytes(self.data[:size]), self.data[size:]
        return part

    def readline(self, limit=-1):
        end = bytes(self.data).find(b"\n")
        size = len(self.data) if end < 0 else end + 1
        if limit >= 0:
            size = min(size, limit)
        part, self.data = bytes(self.data[:size]), self.data[size:]
        return part


def test_short_reads_seal_and_open_the_same_file(keys):
    """Sealing fills whole chunks and the reader fills whole frames."""
    private, recipient = keys
    plaintext = b"z" * (sealing.CHUNK + 5)
    whole = seal_bytes(plaintext, recipient, kind="files")
    trickled = io.BytesIO()
    sealing.seal(
        Trickle(plaintext, 1 << 20), trickled, recipient=recipient, kind="files"
    )
    # Same layout: every chunk but the last is full whatever the reads.
    assert len(trickled.getvalue()) == len(whole)
    sink = io.BytesIO()
    result = sealing.open_sealed(
        Trickle(trickled.getvalue(), 4096), sink, private=private
    )
    assert result[:2] == ("files", len(plaintext)) and sink.getvalue() == plaintext


def header_of(data):
    """The header line's bytes, after the magic."""
    return data[len(sealing.MAGIC) : data.index(b"\n", len(sealing.MAGIC)) + 1]


def test_the_format_is_pinned(keys):
    """Magic, the five header members, the derivation and the frame sizes."""
    private, recipient = keys
    data = seal_bytes(b"x", recipient, kind="files")
    assert data.startswith(b"PKBK3\n") and sealing.MAGIC == b"PKBK3\n"
    line = header_of(data)
    assert len(line) <= 4096 and line.isascii() and b" " not in line
    header = json.loads(line)
    assert set(header) == {"version", "kind", "recipient", "chunk", "encapsulation"}
    assert header["version"] == 3 and header["chunk"] == 8_388_608
    assert header["kind"] == "files" and header["recipient"] == recipient.fingerprint
    ciphertext = base64.b64decode(header["encapsulation"], validate=True)
    assert len(ciphertext) == 1568
    assert (
        line
        == (json.dumps(header, sort_keys=True, separators=(",", ":")) + "\n").encode()
    )
    # The file key, recomputed from the specification's words.
    secret = private.decapsulate(ciphertext)
    info = b"pk-stewardship-backup-file-v3" + b"\0" + hashlib.sha384(line).digest()
    key = HKDF(algorithm=hashes.SHA384(), length=32, salt=None, info=info).derive(
        secret
    )
    body = data[len(sealing.MAGIC) + len(line) :]
    # Chunk 0 (76 bytes, nonce 0) then one short data chunk (nonce 1).
    assert sealing.HEADER_FRAME == 76 and sealing.FRAME == 8_388_636
    assert body[:12] == bytes(12) and body[76:88] == (1).to_bytes(12, "big")
    assert len(body) == 76 + 12 + 1 + 16
    assert AESGCM(key).decrypt(bytes(12), body[12:76], None) == (
        hashlib.sha384(line).digest()
    )
    assert AESGCM(key).decrypt((1).to_bytes(12, "big"), body[88:], None) == b"x"


def test_each_file_gets_its_own_encapsulation(keys):
    """Two seals of the same input share no key or ciphertext."""
    _, recipient = keys
    one, two = (seal_bytes(b"same", recipient) for _ in range(2))
    assert header_of(one) != header_of(two)


def body_start(data):
    """Where the first data frame begins: after the header line and chunk 0."""
    return len(sealing.MAGIC) + len(header_of(data)) + sealing.HEADER_FRAME


def rewrite_header(data, **changes):
    """The file with its header members changed and re-encoded canonically."""
    line = header_of(data)
    header = json.loads(line) | changes
    start = len(sealing.MAGIC)
    return data[:start] + sealing.header_line(header) + data[start + len(line) :]


def replace_line(data, line):
    """The file with its header line replaced by ``line`` exactly."""
    start = len(sealing.MAGIC)
    return data[:start] + line + data[start + len(header_of(data)) :]


def resealed_header(data, recipient):
    """The file with a fresh encapsulation in an otherwise unchanged header."""
    ciphertext, _secret = sealing._encapsulate(recipient)
    return rewrite_header(
        data, encapsulation=base64.b64encode(ciphertext).decode("ascii")
    )


@pytest.mark.parametrize(
    "tamper, message",
    [
        (lambda d, _: b"NOPE\n\n" + d[6:], "This is not a sealed backup."),
        (lambda d, _: b"", "This is not a sealed backup."),
        (lambda d, _: b"PKBK1\n" + d[6:], "sealed in the older format"),
        # The unreleased RSA design's format is not a sealed backup.
        (lambda d, _: b"PKBK2\n" + d[6:], "This is not a sealed backup."),
        # Header checks (step 2), none of which quotes a value.
        (lambda d, _: d[: len(sealing.MAGIC)] + b"x" * 5000, "header is malformed"),
        (lambda d, _: replace_line(d, b"{}\n"), "header is malformed"),
        (lambda d, _: replace_line(d, b"not json\n"), "header is malformed"),
        (lambda d, _: rewrite_header(d, version=2), "header is malformed"),
        (lambda d, _: rewrite_header(d, version=True), "header is malformed"),
        (lambda d, _: rewrite_header(d, kind="other"), "header is malformed"),
        # An unhashable kind is malformed too, never a TypeError.
        (lambda d, _: rewrite_header(d, kind=[]), "header is malformed"),
        (lambda d, _: rewrite_header(d, kind={}), "header is malformed"),
        (lambda d, _: rewrite_header(d, chunk=1024), "header is malformed"),
        (lambda d, _: rewrite_header(d, chunk=8388608.0), "header is malformed"),
        (lambda d, _: rewrite_header(d, recipient="ABCDEF0123456789"), "malformed"),
        (lambda d, _: rewrite_header(d, extra=1), "header is malformed"),
        (lambda d, _: rewrite_header(d, encapsulation="AAAA"), "malformed"),
        (
            lambda d, _: rewrite_header(
                d, encapsulation=base64.b64encode(bytes(1567)).decode()
            ),
            "header is malformed",
        ),
        # The header's own text, changed: a duplicate member, or spaces.
        (
            lambda d, _: replace_line(
                d, header_of(d).rstrip(b"}\n") + b',"version":3}\n'
            ),
            "header is malformed",
        ),
        (
            lambda d, _: replace_line(
                d,
                (json.dumps(json.loads(header_of(d)), sort_keys=True) + "\n").encode(),
            ),
            "header is malformed",
        ),
        # An encapsulation the reader would decode, but not canonical.
        (
            lambda d, _: rewrite_header(
                d, encapsulation=json.loads(header_of(d))["encapsulation"][:-2] + "\n=="
            ),
            "header is malformed",
        ),
        # Step 3: another key's fingerprint, quoted once admitted.
        (
            lambda d, _: rewrite_header(d, recipient="0123456789abcdef"),
            "for the key with fingerprint 0123456789abcdef, not this one",
        ),
        # Step 5: the header is bound to the key, and to chunk 0.
        (lambda d, r: resealed_header(d, r), "header is not the one sealed"),
        (lambda d, _: rewrite_header(d, kind="files"), "header is not the one sealed"),
        (
            lambda d, _: rewrite_header(
                d, encapsulation=base64.b64encode(bytes(1568)).decode("ascii")
            ),
            "header is not the one sealed",
        ),
        # Steps 6 and 7.
        (lambda d, _: d[: body_start(d) - 40], "truncated"),
        (lambda d, _: d[: body_start(d) - 76], "truncated"),
        (lambda d, _: d[: body_start(d)], "truncated"),
        (lambda d, _: d[: body_start(d) + 20], "truncated"),
        (lambda d, _: d[:-1], "authentication"),
        (lambda d, _: d + b"x", "authentication"),
        (lambda d, _: d[:-5] + bytes([d[-5] ^ 1]) + d[-4:], "authentication"),
        # A changed chunk 0: its nonce, its ciphertext, or its tag.
        (
            lambda d, _: d[: body_start(d) - 76] + bytes([1]) + d[body_start(d) - 75 :],
            "authentication",
        ),
        (
            lambda d, _: (
                d[: body_start(d) - 60]
                + bytes([d[body_start(d) - 60] ^ 1])
                + d[body_start(d) - 59 :]
            ),
            "header is not the one sealed",
        ),
        (
            lambda d, _: (
                d[: body_start(d) - 1]
                + bytes([d[body_start(d) - 1] ^ 1])
                + d[body_start(d) :]
            ),
            "header is not the one sealed",
        ),
    ],
)
def test_a_changed_sealed_backup_is_refused(keys, tamper, message):
    """Every reader check refuses with its one sentence."""
    private, recipient = keys
    data = seal_bytes(b"payload" * 1000, recipient)
    assert message in refused(tamper(data, recipient), private)


def test_malformed_headers_quote_nothing(keys):
    """A refused header's message names no value from the file."""
    private, recipient = keys
    data = rewrite_header(seal_bytes(b"x", recipient), recipient="SECRETVALUE12345")
    assert refused(data, private) == "The sealed backup header is malformed."


def test_the_older_format_says_so_and_nothing_more(keys):
    """A PKBK1 file is refused with one sentence: no backward compatibility."""
    private, recipient = keys
    data = b"PKBK1\n" + seal_bytes(b"x", recipient)[6:]
    assert refused(data, private) == (
        "This backup was sealed in the older format, which this release cannot open."
    )


def test_a_wrong_key_is_named_by_the_headers_fingerprint(keys):
    """Another private key is refused before any chunk is read."""
    _, recipient = keys
    data = seal_bytes(b"x", recipient, kind="files")
    assert refused(data, private_key(1)) == (
        f"The sealed backup is for the key with fingerprint {recipient.fingerprint},"
        " not this one."
    )


def test_a_wrong_key_never_relies_on_decapsulation(keys):
    """Implicit rejection: with the fingerprint check passed, chunk 0 refuses."""
    private, recipient = keys
    other = private_key(1)
    line = header_of(seal_bytes(b"x", recipient))
    # The header names the other key's fingerprint, but its encapsulation is
    # to the first key's, so decapsulation gives an unrelated secret.
    data = seal_bytes(b"x", recipient)
    data = rewrite_header(data, recipient=fingerprint(other))
    assert refused(data, other) == "The sealed backup header is not the one sealed."
    assert len(line) > 2000


def test_chunks_cannot_be_reordered_repeated_or_dropped(keys):
    """Positions are the nonces: moved, repeated and missing chunks refuse."""
    private, recipient = keys
    plaintext = b"a" * sealing.CHUNK + b"b" * sealing.CHUNK + b"c"
    data = seal_bytes(plaintext, recipient)
    start = body_start(data)
    first = data[start : start + sealing.FRAME]
    second = data[start + sealing.FRAME : start + 2 * sealing.FRAME]
    rest = data[start + 2 * sealing.FRAME :]
    for changed in (
        data[:start] + second + first + rest,
        data[:start] + first + first + rest,
        data[:start] + first + rest,
    ):
        assert refused(changed, private) == sealing.FAILED
    # A frame whose own nonce is changed to the expected one still fails its
    # tag; one that keeps its nonce is refused before it is opened.
    renumbered = data[:start] + (1).to_bytes(12, "big") + second[12:] + rest
    assert refused(renumbered, private) == sealing.FAILED
    # Dropping the last (short) chunk after a full frame is a truncation.
    assert refused(data[: start + 2 * sealing.FRAME], private) == sealing.TRUNCATED
    # A file cut right after chunk 0 is a truncation, never an empty backup.
    assert refused(data[:start], private) == sealing.TRUNCATED


@pytest.mark.parametrize("index", [0, 1, 2], ids=["chunk-0", "first", "last"])
@pytest.mark.parametrize("byte", [0, 11])
def test_a_changed_stored_nonce_is_refused(keys, index, byte):
    """Only a frame's 12 stored nonce bytes change: its ciphertext is intact.

    The reader decrypts with its own counter, so nothing but the comparison
    of the stored nonce can notice.
    """
    private, recipient = keys
    data = seal_bytes(b"a" * sealing.CHUNK + b"b", recipient)
    start = body_start(data) + (index - 1) * sealing.FRAME
    if index == 0:
        start = body_start(data) - sealing.HEADER_FRAME
    assert data[start : start + 12] == index.to_bytes(12, "big")
    changed = bytearray(data)
    changed[start + byte] ^= 1
    assert refused(bytes(changed), private) == sealing.FAILED


class Gap(io.RawIOBase):
    """A stream that reports its end once, then has more data."""

    def __init__(self, data, more):
        self.parts = [io.BytesIO(data), io.BytesIO(more)]

    def read(self, size=-1):
        part = self.parts[0].read(size)
        if not part and len(self.parts) > 1:
            self.parts.pop(0)
        return part

    def readline(self, limit=-1):
        return self.parts[0].readline(limit)


def test_data_after_an_end_of_file_is_refused(keys):
    """A source that goes on after its end holds more than was sealed."""
    private, recipient = keys
    data = seal_bytes(b"payload", recipient)
    sink = io.BytesIO()
    result = sealing.open_sealed(Gap(data, b""), sink, private=private)
    assert result[1] == 7 and sink.getvalue() == b"payload"
    with pytest.raises(sealing.SealError) as caught:
        sealing.open_sealed(Gap(data, b"x"), io.BytesIO(), private=private)
    assert str(caught.value) == sealing.FAILED


def test_a_crafted_chunk_0_of_another_digest_is_refused(keys):
    """Chunk 0 must hold this header's digest, even sealed under the file key.

    Anyone with the public key can make such a file: it opens under the
    right key, at nonce 0, and only the digest's comparison refuses it.
    """
    private, recipient = keys
    encapsulation, secret = sealing._encapsulate(recipient)
    line = sealing.header_line(
        {
            "version": sealing.VERSION,
            "kind": "files",
            "recipient": recipient.fingerprint,
            "chunk": sealing.CHUNK,
            "encapsulation": base64.b64encode(encapsulation).decode("ascii"),
        }
    )
    aes = AESGCM(sealing._file_key(secret, line))
    data_frame = bytes(11) + b"\1" + aes.encrypt(bytes(11) + b"\1", b"x", None)

    def crafted(digest):
        """The whole file with ``digest`` sealed as its chunk 0."""
        chunk = bytes(12) + aes.encrypt(bytes(12), digest, None)
        return sealing.MAGIC + line + chunk + data_frame

    assert open_bytes(crafted(hashlib.sha384(line).digest()), private)[1] == b"x"
    assert refused(crafted(bytes(48)), private) == sealing.CHANGED_HEADER


def test_the_header_line_is_read_bounded(keys):
    """A file with no line feed is read for at most 4,096 header bytes."""
    private, _ = keys
    asked = []

    class Endless(io.BytesIO):
        """Records the limit of each header read."""

        def readline(self, limit=-1):
            asked.append(limit)
            return super().readline(limit)

    source = Endless(sealing.MAGIC + b"x" * 10_000)
    with pytest.raises(sealing.SealError, match="header is malformed"):
        sealing.open_sealed(source, io.BytesIO(), private=private)
    assert asked == [sealing.MAX_HEADER] == [4096]
    assert source.tell() == len(sealing.MAGIC) + 4096


def test_a_header_too_deep_to_parse_is_malformed(keys, monkeypatch):
    """The JSON parser's recursion limit is malformed too, quoting nothing."""
    private, recipient = keys
    data = replace_line(seal_bytes(b"x", recipient), b"[" * 4000 + b"\n")
    assert refused(data, private) == sealing.MALFORMED

    def deep(_line):
        """A parser that meets its recursion limit."""
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(sealing.json, "loads", deep)
    assert refused(data, private) == sealing.MALFORMED


def test_truncation_everywhere_is_refused(keys):
    """Every prefix of a sealed file is refused, however it is cut."""
    private, recipient = keys
    data = seal_bytes(b"payload" * 10, recipient)
    for length in {0, 3, 6, 20, body_start(data) - 1, body_start(data), len(data) - 1}:
        with pytest.raises(sealing.SealError):
            open_bytes(data[:length], private)


def test_seal_refuses_an_unknown_kind_or_recipient(keys):
    """Only an admitted recipient and a known kind are sealed."""
    _, recipient = keys
    with pytest.raises(TypeError):
        sealing.seal(io.BytesIO(b""), io.BytesIO(), recipient=object(), kind="files")
    with pytest.raises(TypeError):
        sealing.seal(io.BytesIO(b""), io.BytesIO(), recipient=recipient, kind="other")
    with pytest.raises(TypeError):
        sealing.open_sealed(io.BytesIO(b""), io.BytesIO(), private=object())


# The proof and the key check.


def test_the_challenge_is_one_encapsulation_and_its_code(keys):
    """2,092 characters of base64; the code is the secret's HMAC, 16 digits."""
    private, recipient = keys
    challenge, code = sealing.seal_proof(recipient)
    assert len(challenge) == sealing.CHALLENGE_LENGTH == 2092
    assert re.fullmatch(r"[A-Za-z0-9+/=]+", challenge)
    assert len(base64.b64decode(challenge)) == 1568
    assert re.fullmatch(r"[0-9a-f]{16}", code)
    assert proof_code(challenge, private) == code
    # Another key's private key gives no error, only another code (implicit
    # rejection), so the code simply does not match.
    assert proof_code(challenge, private_key(1)) != code
    assert sealing.seal_proof(recipient)[1] != code
    assert len(sealing.seal_proof(recipient)[0]) == 2092


def test_the_codes_are_read_leniently():
    """Case, spaces and hyphens are dropped; anything else is refused."""
    assert sealing.read_code(" 3F9A-0c27 b1d4-5E88\n") == "3f9a0c27b1d45e88"
    for text in (
        "",
        "3f9a0c27b1d45e8",
        "3f9a0c27b1d45e880",
        "3g9a0c27b1d45e88",
        "0" * 200,
    ):
        with pytest.raises(sealing.CodeRefused) as caught:
            sealing.read_code(text)
        assert caught.value.code == "code_format", text
    with pytest.raises(sealing.CodeRefused) as caught:
        sealing.read_code("B8D9 8E8C-7A91 E8A1")
    assert caught.value.code == "code_openssl_failed"


def test_the_failure_code_is_the_code_of_nothing():
    """What the fixed commands print after an openssl error."""
    assert sealing.FAILED_CODE == code_of(b"") == "b8d98e8c7a91e8a1"
    text = OPERATIONS.read_text(encoding="utf-8")
    assert "`b8d98e8c7a91e8a1`" in text


def test_openssls_challenge_prints_its_code():
    """An encapsulation and code the real openssl made for the seed key."""
    challenge = fixture("throwaway-challenge.txt").decode("ascii").strip()
    private = sealing.load_private(FIXTURES / "throwaway-seed.key")
    expected = fixture("throwaway-code.txt").decode("ascii").strip()
    assert proof_code(challenge, private) == expected
    assert sealing.read_code(expected) == expected
    assert len(challenge) == 2092


def test_the_key_check_opens_to_its_code(keys):
    """The manifest's key check: a fresh encapsulation and its code."""
    private, recipient = keys
    check, code = sealing.key_check(recipient)
    assert re.fullmatch(r"[A-Za-z0-9+/=]{2092}", check)
    assert proof_code(check, private) == code and re.fullmatch(r"[0-9a-f]{16}", code)
    assert proof_code(check, private_key(1)) != code
    assert sealing.key_check(recipient)[0] != check


def test_the_manifest_key_check_command_reads_the_written_layout(tmp_path, keys):
    """The key check's sed stage reads one member per line, CR LF included.

    This pins the manifest's layout (``json.dumps(indent=2,
    sort_keys=True)``): a compact writer would turn the check into the
    failure code.
    """
    private, recipient = keys
    check, code = sealing.key_check(recipient)
    manifest = {"key_check": check, "key_check_code": code, "version": 1}
    text = json.dumps(manifest, indent=2, sort_keys=True)
    sed = sealing.KEY_CHECK_COMMAND.split(" | openssl", 1)[0]
    for name, content in (("lf", text), ("crlf", text.replace("\n", "\r\n"))):
        folder = tmp_path / name
        folder.mkdir()
        (folder / "manifest.json").write_text(content)
        printed = subprocess.run(
            ["bash", "-c", sed],
            cwd=folder,
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout.decode()
        assert printed.strip() == check


def command_blocks(document=OPERATIONS):
    """Every line inside a document's shell blocks (the specification's)."""
    text = document.read_text(encoding="utf-8")
    blocks = re.findall(r"```sh\n(.*?)\n\s*```", text, re.S)
    return {line.strip() for block in blocks for line in block.splitlines()}


def test_the_fixed_commands_are_the_specifications():
    """Every fixed command appears in the operations specification verbatim."""
    commands = command_blocks()
    for name in ("git_bash", "file"):
        assert sealing.PROOF_COMMANDS[name] in commands, name
    for name in ("make", "make_passphrase", "folder", "fingerprint", "show", "form"):
        assert sealing.KEY_COMMANDS[name] in commands, name
    assert sealing.KEY_CHECK_COMMAND in commands
    assert sealing.KEY_COMMANDS["version"] == "openssl version"
    # The Mac forms: every openssl named through Homebrew, nothing else.
    assert sealing.PROOF_COMMANDS["macos"] in commands
    assert sealing.PROOF_COMMANDS["macos"] == sealing.mac_form(
        "pbpaste | openssl base64 -d -A | openssl pkeyutl -decap -inkey "
        "stewardship-backup.key | openssl dgst -sha384 -hmac "
        "pk-stewardship-backup-key-code-v3 -r | cut -c1-16"
    )
    for name in ("macos", "macos_file"):
        command = sealing.PROOF_COMMANDS[name]
        assert "openssl " not in command
        assert command.count('"$(brew --prefix openssl)/bin/openssl"') == 3
    # Only these two parts of the commands vary: the folder's date and the
    # challenge, which is never inside a command.
    for command in sealing.KEY_COMMANDS.values():
        assert command.count(sealing.DATE_PLACEHOLDER) in (0, 1, 2)


def test_the_fixed_commands_are_the_backup_runbooks():
    """The runbook gives the same characters, in every form the page shows,
    so the page can be checked against it (operations specification, "Fixed
    commands")."""
    commands = command_blocks(RUNBOOK)
    for command in (
        *sealing.PROOF_COMMANDS.values(),
        *sealing.KEY_COMMANDS.values(),
        *(sealing.mac_form(command) for command in sealing.KEY_COMMANDS.values()),
        sealing.KEY_CHECK_COMMAND,
        sealing.KEY_CHECK_COMMAND_MAC,
    ):
        assert command in commands, command


RUNBOOK_LINK = (
    "https://github.com/epiphany40223/parishkit/blob/{}/docs/guides/"
    "stewardship-backup-runbook.md#replacing-the-key"
)


def test_production_links_the_runbook_at_its_release_tag(settings):
    """A production deployment links the runbook at its own release's tag,
    and the page's context carries that link (#2612)."""
    settings.STEWARDSHIP_DEPLOYMENT_PROFILE = "production"
    url = backup_key.runbook_url("1.38.0")
    assert url == RUNBOOK_LINK.format("stewardship-v1.38.0")
    assert backup_key.page_context()["runbook_url"] == RUNBOOK_LINK.format(
        "stewardship-v" + __version__
    )


@pytest.mark.parametrize(
    "profile, version",
    [
        ("local", "1.38.0"),
        ("development", "1.38.0"),
        ("test", "1.38.0"),
        (None, "1.38.0"),
        ("production", "1.39.0.dev0"),
        ("production", "1.38"),
    ],
)
def test_a_build_that_is_not_a_release_links_the_runbook_on_main(
    settings, profile, version
):
    """Any profile but production, no recorded profile, or a version that is
    not a release number links main, which has no tag to name (#2612)."""
    if profile is None:
        del settings.STEWARDSHIP_DEPLOYMENT_PROFILE
    else:
        settings.STEWARDSHIP_DEPLOYMENT_PROFILE = profile
    assert backup_key.runbook_url(version) == RUNBOOK_LINK.format("main")


def test_the_runbook_link_names_a_runbook_heading_and_a_release_tag():
    """The link's fragment is the runbook's "Replacing the key" heading,
    which holds the page's commands, and its tag prefix is the one release
    tags get (tools/release_tags.py), so the tagged link resolves."""
    assert "\n### Replacing the key\n" in RUNBOOK.read_text(encoding="utf-8")
    # Load the tool by path (it is not part of the package) and compare the
    # value itself, not the way the source happens to format it.
    spec = spec_from_file_location("release_tags", ROOT / "tools" / "release_tags.py")
    release_tags = module_from_spec(spec)
    spec.loader.exec_module(release_tags)
    assert release_tags.TAG_PREFIX == backup_key.RELEASE_TAG_PREFIX


def test_the_package_version_equals_the_pyproject_version():
    """``parishkit.__version__`` is a hand-edited copy of pyproject.toml's
    version, which the release workflow requires to equal the tag; the
    runbook link names a tag built from it, so a bump that misses one of
    them would link the previous release's runbook (#2612)."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert __version__ == project["project"]["version"]


def openssl_with_ml_kem():
    """An ``openssl`` of 3.5 or newer on this computer, or None.

    LibreSSL (macOS's own) and OpenSSL 3.0 (Ubuntu 24.04) have no ML-KEM;
    Homebrew's (or the release image's) has.
    """
    # Homebrew's on Apple silicon, then on Intel.
    candidates = [
        shutil.which("openssl"),
        "/opt/homebrew/bin/openssl",
        "/usr/local/bin/openssl",
    ]
    for path in candidates:
        if path is None or not os.access(path, os.X_OK):
            continue
        version = subprocess.run(
            [path, "version"], capture_output=True, text=True, timeout=30
        ).stdout
        match = re.match(r"OpenSSL (\d+)\.(\d+)", version)
        if match and (int(match[1]), int(match[2])) >= (3, 5):
            return path
    return None


OPENSSL = openssl_with_ml_kem()
# The release image keeps its build inputs here, and only it does: CI runs
# the interop test below inside it (test_compose.IMAGE_TESTS).
IN_IMAGE = (ROOT / "baked-build-inputs").is_dir()


def require_openssl(openssl, in_image):
    """Skip without a new enough ``openssl``, but fail inside the image.

    CI's interop evidence is the in-image run (which also passes
    ``--require-no-skips``), so an image that lost or downgraded ``openssl``
    must fail here rather than skip unnoticed.
    """
    if openssl is not None:
        return
    if in_image:
        pytest.fail("the image has no OpenSSL 3.5 or newer")
    pytest.skip("no OpenSSL 3.5 or newer on this computer")


def test_the_interop_test_fails_in_an_image_without_openssl():
    """Inside the image a missing or old openssl is a failure, never a skip."""
    with pytest.raises(pytest.fail.Exception, match="3.5 or newer"):
        require_openssl(None, True)
    with pytest.raises(pytest.skip.Exception):
        require_openssl(None, False)
    require_openssl("/usr/bin/openssl", True)


def test_the_images_marker_is_the_dockerfiles():
    """The marker of the image is the folder the Dockerfile bakes."""
    if IN_IMAGE:
        return
    dockerfile = (ROOT / "deploy/stewardship/Dockerfile").read_text(encoding="utf-8")
    assert " baked-build-inputs/\n" in dockerfile


def test_the_openssl_commands_agree_with_the_server(tmp_path):
    """openssl's pair is admitted with its own fingerprint, and opens our texts.

    The operations specification's making (with the passphrase's command
    too), fingerprint, proof, key check and decapsulation commands, run with
    this computer's openssl in throwaway folders.
    """
    require_openssl(OPENSSL, IN_IMAGE)
    environment = {**os.environ, "PATH": f"{Path(OPENSSL).parent}:{os.environ['PATH']}"}

    def run(command, folder, data=None):
        """Run one fixed command in ``folder`` and return what it prints."""
        return subprocess.run(
            ["bash", "-c", command],
            cwd=folder,
            input=data,
            capture_output=True,
            check=True,
            timeout=120,
            env={**environment, "HOME": str(folder)},
        ).stdout

    home = tmp_path / "home"
    home.mkdir()
    make = sealing.KEY_COMMANDS["make"].replace(sealing.DATE_PLACEHOLDER, "2026-01-01")
    run(make, home)
    folder = home / "stewardship-backup-key-2026-01-01"
    assert (folder / "stewardship-backup.key").stat().st_mode & 0o777 == 0o600
    assert run(sealing.KEY_COMMANDS["form"], folder).decode().split()[0] == str(
        sealing.KEY_FORM_SIZE
    )
    recipient = sealing.Recipient.load(folder / "stewardship-backup.pub")
    printed = run(sealing.KEY_COMMANDS["fingerprint"], folder)
    assert printed.decode().strip() == recipient.fingerprint
    # A second run stops at mkdir: it never makes a second pair.
    with pytest.raises(subprocess.CalledProcessError):
        run(make, home)
    challenge, code = sealing.seal_proof(recipient)
    for ending in ("", "\n", "\r\n"):
        (folder / "challenge.txt").write_bytes((challenge + ending).encode())
        assert run(sealing.PROOF_COMMANDS["file"], folder).decode().strip() == code
    # A wrong key, a changed challenge of the right length and a cut one.
    (folder / "challenge.txt").write_text(sealing.seal_proof(recipient)[0])
    assert run(sealing.PROOF_COMMANDS["file"], folder).decode().strip() != code
    (folder / "challenge.txt").write_text(challenge[:-100])
    result = subprocess.run(
        ["bash", "-c", sealing.PROOF_COMMANDS["file"]],
        cwd=folder,
        capture_output=True,
        timeout=60,
        env={**environment, "HOME": str(home)},
    )
    assert result.stdout.decode().strip() == sealing.FAILED_CODE
    manifest = {"key_check": sealing.key_check(recipient)[0], "version": 1}
    check = sealing.key_check(recipient)
    manifest = {
        "key_check": check[0],
        "key_check_code": check[1],
        "version": 1,
    }
    (folder / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True).replace("\n", "\r\n")
    )
    assert run(sealing.KEY_CHECK_COMMAND, folder).decode().strip() == check[1]
    # Our reader opens what we sealed with openssl's private key.
    private = sealing.load_private(folder / "stewardship-backup.key")
    data = seal_bytes(b"sealed by the server", recipient)
    assert open_bytes(data, private)[1] == b"sealed by the server"
    # The passphrase form: its own size, and it opens with the passphrase.
    secret = "throwaway passphrase"
    (home / "pass").write_text(secret + "\n")
    command = sealing.KEY_COMMANDS["make_passphrase"].replace(
        sealing.DATE_PLACEHOLDER, "2026-01-02"
    )
    # A test has no terminal, so the passphrase comes from a file here only.
    command = command.replace(
        " -topk8 ", f" -topk8 -passout file:{home / 'pass'} "
    ).replace(
        "pkey -in stewardship-backup.key -pubout",
        f"pkey -in stewardship-backup.key -passin file:{home / 'pass'} -pubout",
    )
    run(command, home)
    locked = home / "stewardship-backup-key-2026-01-02" / "stewardship-backup.key"
    assert locked.stat().st_size == sealing.KEY_FORM_SIZE_PASSPHRASE
    opened = sealing.load_private(locked, lambda: secret.encode())
    assert isinstance(opened, mlkem.MLKEM1024PrivateKey)
