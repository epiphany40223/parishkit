"""Throwaway backup key pairs for tests (#2548), never a real key.

Each numbered ML-KEM-1024 pair is made once per test process and reused;
``other`` keys (another algorithm) make a refusal. Keys live only in memory
and in the test's own temporary files, except the fixtures in
``fixtures/throwaway_backup_keys``: keys made with the real ``openssl``
(Homebrew 4.1.1) for these tests alone, never used for anything else, so
the server's own reading of ``openssl``'s files is tested everywhere
(``throwaway-openssl-version.txt`` names the build). The fixtures are:

- ``throwaway-seed.key`` and ``throwaway-seed.pub``: the making command's
  files, the seed form, without a passphrase (172 and 2,206 bytes), and
  ``throwaway-fingerprint.txt``, the fingerprint the documented command
  prints;
- ``throwaway-passphrase.key``: the passphrase form (347 bytes), its
  passphrase is ``PASSPHRASE``;
- ``throwaway-default-form.key`` and ``throwaway-default-form-encrypted.key``:
  what ``openssl genpkey`` writes without ``-provparam``, which
  ``cryptography`` cannot read (the second has ``PASSPHRASE`` too);
- ``throwaway-expanded-only.key``: a key with no seed at all;
- ``throwaway-challenge.txt`` and ``throwaway-code.txt``: an encapsulation
  ``openssl`` made to the seed key, as a challenge line, and the code the
  fixed commands print for it.
"""

import base64
import hashlib
import hmac
from functools import cache
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import mlkem

FIXTURES = Path(__file__).parent / "fixtures" / "throwaway_backup_keys"
# The passphrase of the encrypted fixtures, and of any pair a test asks for
# with one: never a real one.
PASSPHRASE = b"throwaway-test-passphrase"


@cache
def private_key(number=0):
    """The ``number``th throwaway ML-KEM-1024 private key, made once."""
    return mlkem.MLKEM1024PrivateKey.generate()


def public_pem(private):
    """The public key as ``openssl pkey -pubout`` writes it."""
    return (
        private.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode("ascii")
    )


def private_pem(private, passphrase=None):
    """The private key as the making command writes it: PKCS#8, the seed form."""
    encryption = (
        serialization.NoEncryption()
        if passphrase is None
        else serialization.BestAvailableEncryption(passphrase)
    )
    return private.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, encryption
    ).decode("ascii")


def der(private):
    """The public key's DER SubjectPublicKeyInfo."""
    return private.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )


def stored(private):
    """The stored form: base64 of the DER SubjectPublicKeyInfo."""
    return base64.b64encode(der(private)).decode("ascii")


def fingerprint(private):
    """The fingerprint, computed independently of the server's code."""
    return hashlib.sha256(der(private)).hexdigest()[:16]


def pair(tmp_path, number=0, *, passphrase=None):
    """Write a pair as the operator's files; return (private path, public text)."""
    private = private_key(number)
    key = tmp_path / f"stewardship-backup-{number}.key"
    key.write_text(private_pem(private, passphrase))
    key.chmod(0o600)
    return key, public_pem(private)


def code_of(secret):
    """The code the fixed commands print for a shared secret."""
    return hmac.new(
        b"pk-stewardship-backup-key-code-v3", secret, hashlib.sha384
    ).hexdigest()[:16]


def proof_code(challenge, private):
    """The code an Administrator pastes back: what ``openssl`` prints."""
    ciphertext = base64.b64decode(challenge.strip(), validate=True)
    return code_of(private.decapsulate(ciphertext))


# A public key as an Admin page stored one before the switch: 32 canonical
# bytes below 2^255 - 19, as one base64 line of 44 characters. No longer
# admitted anywhere (there is no backward compatibility, #2548).
OLD_STORED_KEY = base64.b64encode(bytes(range(1, 33))).decode("ascii")
