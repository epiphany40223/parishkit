"""The AES-256-GCM step that the products' key stores share (#2470).

Everything a product may do in its own way stays with the product: its ring
of keys, the stored form, the rules for key IDs, limits and error types. The
caller has checked that a key is 256 bits, since AES-GCM also takes less.
Values already stored depend on every byte made here: a change of ``pack`` or
of the nonce makes them unreadable, and Stewardship's link and code digests
useless; each product's ``test_crypt*_golden.py`` pins those bytes.

Nothing here logs, and no error says more than that a value did not open.
``cryptography`` is an optional dependency, so only product code that has it
may import this module, never ``parishkit/__init__.py``, the shared
command-line tools or a host tool.
"""

import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

NONCE_BYTES = 12


class Unavailable(Exception):
    """A sealed value did not open; deliberately says nothing about why."""


def pack(*parts: bytes) -> bytes:
    """Join parts with 4-byte length prefixes, so no two packs collide."""
    return b"".join(len(part).to_bytes(4, "big") + part for part in parts)


def seal(key: bytes, plaintext: bytes, associated: bytes) -> tuple[bytes, bytes]:
    """Seal under ``key``; return the nonce, and the ciphertext with its tag.

    The nonce is always fresh, never a parameter: using one twice under a key
    would break the encryption.
    """
    nonce = secrets.token_bytes(NONCE_BYTES)
    return nonce, AESGCM(key).encrypt(nonce, plaintext, associated)


def unseal(key: bytes, nonce: bytes, ciphertext: bytes, associated: bytes) -> bytes:
    """Open what ``seal`` made with the same ``associated``, or raise
    ``Unavailable``."""
    if len(nonce) != NONCE_BYTES:
        raise Unavailable
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, associated)
    except (InvalidTag, ValueError):
        raise Unavailable from None
