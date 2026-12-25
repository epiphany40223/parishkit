"""Pin the stored form of Sync's encrypted credentials (#2470).

Real installs hold records in this form, so a failure here means that stored
credentials would become unreadable. Never edit a literal to make a change
pass: such a change needs a migration that re-encrypts. ``test_credentials.py``
covers tampering, fresh nonces, a missing key and what never leaks.

Every key is a made-up test vector (bytes 0 to 31, and 32 to 63), never a real
one. The values were made once by the code of December 25, 2026.
"""

import secrets

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from parishkit.sync.accounts.models import IdentityProvider
from parishkit.sync.secrets.crypto import (
    CredentialUnavailable,
    Key,
    Keyring,
    Sealed,
    associated_data,
)

OLD = Key("sync-20261130T071500Z", bytes(range(32)))
NEW = Key("sync-20261201T071500Z", bytes(range(32, 64)))
NONCE = bytes(range(12))
NAME = "identity_provider.client_secret"
VALUE = b"example-value"
STORED_OLD = Sealed(
    OLD.id,
    NONCE,
    bytes.fromhex("227ab776b589a736fb20fbfed4ad07061a26121c3902dee148ad31fd40"),
)
STORED_NEW = Sealed(
    NEW.id,
    NONCE,
    bytes.fromhex("392a3cca3a598ec1ca98a5b3434e44209bd7222baabea828053520fc48"),
)
# The version tag and the key ID, each after its length.
PREFIX = (
    b"\x00\x00\x00\x1cparishkit-sync-credential-v1\x00\x00\x00\x15sync-20261130T071500Z"
)


def test_stored_records_open_and_new_ones_have_the_same_form(monkeypatch):
    """The exact bytes, before and after a rotation; key order is no matter."""
    rotated = Keyring([NEW, OLD])
    assert Keyring([OLD]).decrypt(NAME, STORED_OLD) == VALUE
    assert rotated.decrypt(NAME, STORED_OLD) == VALUE
    assert rotated.decrypt(NAME, STORED_NEW) == VALUE
    # On the standard module, so that this still works once the code moves.
    monkeypatch.setattr(secrets, "token_bytes", lambda size: NONCE[:size])
    assert Keyring([OLD]).encrypt(NAME, VALUE) == STORED_OLD
    assert rotated.encrypt(NAME, VALUE) == STORED_NEW


def test_a_record_is_plain_aes_gcm_with_packed_associated_data():
    """Opened without our code; the 16-byte tag ends the ciphertext."""
    assert len(STORED_OLD.ciphertext) == len(VALUE) + 16
    associated = PREFIX + b"\x00\x00\x00\x1f" + NAME.encode()
    opened = AESGCM(OLD.material).decrypt(NONCE, STORED_OLD.ciphertext, associated)
    assert opened == VALUE


def test_every_stored_name_is_bound_unchanged():
    """The sign-in secret's name is a key into the store; the rest are examples."""
    assert IdentityProvider.CLIENT_SECRET == NAME
    ring = Keyring([OLD])
    for name in (NAME, "google-service-account.0123456789ab", "a_b.c", "a" * 100):
        packed = PREFIX + bytes([0, 0, 0, len(name)]) + name.encode()
        assert associated_data(OLD.id, name) == packed
        assert ring.decrypt(name, ring.encrypt(name, VALUE)) == VALUE


def test_the_size_limit_is_64_kib():
    """As a number: a lower limit would stop a stored value's re-encryption."""
    ring, largest = Keyring([OLD]), b"x" * (64 * 1024)
    assert ring.decrypt(NAME, ring.encrypt(NAME, largest)) == largest
    for value in (b"", "text", largest + b"x"):
        with pytest.raises(ValueError):
            ring.encrypt(NAME, value)


def test_records_that_do_not_open():
    """The generic error is not a ValueError, and shows no cause."""
    sealed = STORED_OLD.ciphertext
    for keys, name, record in (
        ([Key(OLD.id, NEW.material)], NAME, STORED_OLD),
        ([OLD], "Not A Slug", STORED_OLD),
        ([OLD], NAME, Sealed(OLD.id, NONCE[:-1], sealed)),
        ([OLD], NAME, Sealed(OLD.id, NONCE + b"\x00", sealed)),
        ([OLD], NAME, Sealed(OLD.id, NONCE, b"")),
        ([OLD], NAME, Sealed("k1", NONCE, sealed)),
    ):
        with pytest.raises(CredentialUnavailable) as raised:
            Keyring(keys).decrypt(name, record)
        error = raised.value
        assert type(error) is CredentialUnavailable
        assert not isinstance(error, ValueError)
        assert error.__cause__ is None
        assert error.__suppress_context__ or error.__context__ is None


def test_refusals_operators_read_keep_their_words():
    """``KeyringError`` passes the key and keyring texts on to forms."""
    same_id, same_key = Key(OLD.id, NEW.material), Key(NEW.id, OLD.material)
    for message, call, *args in (
        ("A key ID must look like sync-20261130T071500Z.", Key, "k1", b""),
        ("A master key must be exactly 256 bits.", Key, OLD.id, b""),
        ("A keyring needs at least one key.", Keyring, []),
        ("A keyring holds only Key objects.", Keyring, ["key"]),
        ("Two keys in the keyring share an ID.", Keyring, [OLD, same_id]),
        ("Two keys in the keyring are the same key.", Keyring, [OLD, same_key]),
    ):
        with pytest.raises(ValueError) as raised:
            call(*args)
        assert type(raised.value) is ValueError and str(raised.value) == message


def test_key_fingerprints():
    """Operators match these with their password manager's copy."""
    assert OLD.fingerprint == "630d cd29 66c4 3366"
