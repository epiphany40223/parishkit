"""AES-256-GCM for stored credentials: keys, the keyring and sealing.

Modelled on Stewardship's ``GeneralKeyring`` (which Sync may not import;
#2470 tracks extracting one shared helper). Every encryption uses a fresh
random 96-bit nonce from the operating system. The associated data packs a
version tag, the key ID and the credential's immutable internal name with
length prefixes, so a ciphertext copied to another credential, or relabelled
with another key ID, fails to decrypt instead of yielding the wrong secret.

Nothing here logs, and no error, ``repr`` or ``str`` carries key material,
plaintext, ciphertext or a credential's name: every failure to decrypt is
one generic ``CredentialUnavailable``.
"""

import hashlib
import re
import secrets
from dataclasses import dataclass, field

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# Bumping this tag makes every existing record undecryptable, so it changes
# only with a migration that re-encrypts.
VERSION = b"parishkit-sync-credential-v1"
NONCE_BYTES = 12
KEY_BYTES = 32
# "sync-" and a UTC timestamp, so the newest key sorts last (see keyring.py).
KEY_ID = re.compile(r"sync-[0-9]{8}T[0-9]{6}Z\Z")
# Internal names are slugs such as "identity_provider.client_secret".
NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,99}\Z")
# A credential is a password, token or service-account file: far below this.
MAX_PLAINTEXT = 64 * 1024


class CredentialUnavailable(Exception):
    """A stored credential could not be decrypted.

    Deliberately says nothing more: not which key, which credential, or why
    (tampering, a copied record and a missing key all look the same).
    """

    def __init__(self):
        super().__init__("A stored credential could not be decrypted.")


def fingerprint_of(material: bytes) -> str:
    """Return a short fingerprint of a key: 64 bits of its SHA-256, grouped.

    Enough to tell keys apart and to match a password-manager copy; it
    reveals nothing usable about the key.
    """
    digest = hashlib.sha256(material).hexdigest()[:16]
    return " ".join(digest[i : i + 4] for i in range(0, 16, 4))


@dataclass(frozen=True)
class Key:
    """One master key. Its material never appears in ``repr`` or ``str``."""

    id: str
    material: bytes = field(repr=False)

    def __post_init__(self):
        """Refuse a malformed ID or anything but 256 bits of material."""
        if not isinstance(self.id, str) or not KEY_ID.match(self.id):
            raise ValueError("A key ID must look like sync-20261130T071500Z.")
        if not isinstance(self.material, bytes) or len(self.material) != KEY_BYTES:
            raise ValueError("A master key must be exactly 256 bits.")

    @property
    def fingerprint(self) -> str:
        """The key's fingerprint (``fingerprint_of``)."""
        return fingerprint_of(self.material)


@dataclass(frozen=True)
class Sealed:
    """An encrypted value as stored: the key ID, the nonce and the ciphertext."""

    key_id: str
    nonce: bytes = field(repr=False)
    ciphertext: bytes = field(repr=False)


def _pack(*parts: bytes) -> bytes:
    """Join parts with 4-byte length prefixes, so no two packs collide."""
    return b"".join(len(part).to_bytes(4, "big") + part for part in parts)


def associated_data(key_id: str, name: str) -> bytes:
    """The associated data that binds a ciphertext to its key and credential."""
    return _pack(VERSION, key_id.encode("ascii"), name.encode("ascii"))


def check_name(name: str) -> str:
    """Return ``name`` if it is a valid internal credential name, else raise."""
    if not isinstance(name, str) or not NAME.match(name):
        raise ValueError(
            "A credential's internal name is a lowercase slug of letters, "
            "digits, dots, dashes and underscores."
        )
    return name


class Keyring:
    """Every master key Sync holds: the newest encrypts, any of them decrypts."""

    def __init__(self, keys):
        """Hold ``keys``: at least one, with distinct IDs and distinct material."""
        keys = tuple(keys)
        if not keys:
            raise ValueError("A keyring needs at least one key.")
        if not all(isinstance(key, Key) for key in keys):
            raise ValueError("A keyring holds only Key objects.")
        if len({key.id for key in keys}) != len(keys):
            raise ValueError("Two keys in the keyring share an ID.")
        if len({key.material for key in keys}) != len(keys):
            raise ValueError("Two keys in the keyring are the same key.")
        self.keys = {key.id: key for key in sorted(keys, key=lambda key: key.id)}
        # Key IDs are timestamps, so the last in order is the newest.
        self.newest = self.keys[max(self.keys)]

    def __repr__(self) -> str:
        """Key IDs only."""
        return f"Keyring({', '.join(self.keys)})"

    def encrypt(self, name: str, plaintext: bytes) -> Sealed:
        """Encrypt ``plaintext`` for the credential ``name`` with the newest key."""
        check_name(name)
        if not isinstance(plaintext, bytes) or not 0 < len(plaintext) <= MAX_PLAINTEXT:
            raise ValueError("A credential value must be 1 byte to 64 KiB.")
        key = self.newest
        nonce = secrets.token_bytes(NONCE_BYTES)
        ciphertext = AESGCM(key.material).encrypt(
            nonce, plaintext, associated_data(key.id, name)
        )
        return Sealed(key.id, nonce, ciphertext)

    def decrypt(self, name: str, sealed: Sealed) -> bytes:
        """Decrypt ``sealed`` for the credential ``name``, or raise the generic error.

        A key that is no longer in the keyring, a record moved from another
        credential, a changed key ID and any altered byte all fail the same
        way.
        """
        key = self.keys.get(sealed.key_id)
        if key is None or len(sealed.nonce) != NONCE_BYTES:
            raise CredentialUnavailable()
        try:
            return AESGCM(key.material).decrypt(
                bytes(sealed.nonce),
                bytes(sealed.ciphertext),
                associated_data(key.id, check_name(name)),
            )
        except (InvalidTag, ValueError):
            raise CredentialUnavailable() from None
