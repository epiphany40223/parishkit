"""The shared encryption step (``parishkit.aead``, #2470).

Both products' runs collect this file (SYNC_SHARED_TESTS in
tests/conftest.py). Each product pins its own stored form in its own tests.
Every key here is a published test vector or made up, never a real one.
"""

import secrets

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from parishkit.aead import Unavailable, pack, seal, unseal

KEY = bytes(range(32))


def test_a_published_vector(monkeypatch):
    """Test case 16 of the GCM specification (McGrew and Viega): AES-256 with
    associated data."""
    key = bytes.fromhex("feffe9928665731c6d6a8f9467308308" * 2)
    nonce = bytes.fromhex("cafebabefacedbaddecaf888")
    associated = bytes.fromhex("feedfacedeadbeeffeedfacedeadbeefabaddad2")
    plaintext = bytes.fromhex(
        "d9313225f88406e5a55909c5aff5269a86a7a9531534f7da2e4c303d8a318a72"
        "1c3c0c95956809532fcf0e2449a6b525b16aedf5aa0de657ba637b39"
    )
    ciphertext = bytes.fromhex(
        "522dc1f099567d07f47f37a32a84427d643a8cdcbfe5c0c97598a2bd2555d1aa"
        "8cb08e48590dbb3da7b08b1056828838c5f61e6393ba7a0abcc9f662"
        "76fc6ece0f4e1768cddf8853bb2d551b"
    )
    monkeypatch.setattr(secrets, "token_bytes", lambda size: nonce[:size])
    assert seal(key, plaintext, associated) == (nonce, ciphertext)
    assert unseal(key, nonce, ciphertext, associated) == plaintext


def test_pack_puts_a_length_before_each_part():
    """So parts that join to the same text still pack differently."""
    assert pack() == b""
    assert pack(b"ab", b"", b"c") == b"\0\0\0\2ab\0\0\0\0\0\0\0\1c"
    assert pack(b"x" * 258) == b"\0\0\1\2" + b"x" * 258
    assert pack(b"ab", b"c") != pack(b"a", b"bc")


def test_every_value_that_does_not_open_fails_alike():
    """One error, with no cause and no detail."""
    nonce, sealed = seal(KEY, b"value", b"r1")
    assert unseal(KEY, nonce, sealed, b"r1") == b"value"
    flipped = bytes([sealed[0] ^ 1]) + sealed[1:]
    for args in (
        (bytes(32), nonce, sealed, b"r1"),
        (KEY, nonce, sealed, b"r2"),
        (KEY, bytes(12), sealed, b"r1"),
        (KEY, nonce[:-1], sealed, b"r1"),
        (KEY, nonce + b"\0", sealed, b"r1"),
        (KEY, b"", sealed, b"r1"),
        (KEY, nonce, flipped, b"r1"),
        (KEY, nonce, sealed[:-1], b"r1"),
        (KEY, nonce, b"", b"r1"),
    ):
        with pytest.raises(Unavailable) as raised:
            unseal(*args)
        error = raised.value
        assert error.args == () and error.__cause__ is None
        assert error.__suppress_context__ or error.__context__ is None


def test_only_the_standard_nonce_length_opens():
    """AES-GCM itself takes other lengths, so ``unseal`` must refuse them."""
    for size in (8, 13, 16):
        sealed = AESGCM(KEY).encrypt(bytes(size), b"value", b"r1")
        with pytest.raises(Unavailable):
            unseal(KEY, bytes(size), sealed, b"r1")


def test_every_seal_draws_a_fresh_nonce():
    """The same value never seals to the same bytes."""
    nonces = [seal(KEY, b"value", b"r1")[0] for _ in range(500)]
    assert len(set(nonces)) == len(nonces)
    assert {len(nonce) for nonce in nonces} == {12}
