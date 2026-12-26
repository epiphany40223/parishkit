"""Pin the stored form of everything Stewardship encrypts (#2470).

Real installs hold values in these forms, so a failure here means that
stored Family codes or links would become unreadable. Never edit a literal to
make a change pass: such a change needs a migration that re-encrypts.
``test_cryptography.py`` covers randomness, ring rules and round trips.

Every key is a made-up test vector (bytes 0 to 31, and 32 to 63), never a real
one. The values were made once by the code of December 25, 2026.
"""

import json
import re
import secrets
from pathlib import Path
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

import parishkit.stewardship
from parishkit.stewardship.accounts import credential_handoff
from parishkit.stewardship.accounts.cryptography import (
    CodeMacKeyring,
    CryptographicError,
    GeneralKeyring,
    Key,
    TokenPrivateKeyring,
    decode,
    encode,
    token_digest,
)
from parishkit.stewardship.campaigns.family_identity import code_context
from parishkit.stewardship.campaigns.link_tokens import token_context
from parishkit.stewardship.jobs.outbox_validation import (
    DeliveryIdentity,
    RenderInput,
    substitution_context,
)

KEY_1, KEY_2 = bytes(range(32)), bytes(range(32, 64))
NONCE = bytes(range(12))
# Four different identities, so that a changed order shows.
A, B, C, D = (UUID(bytes=bytes(range(n, n + 16))) for n in (0, 16, 32, 48))
CODE = b"ABCDEFGH"
CONTEXT = b"family-display-code-v1:" + A.bytes
BODY_1 = "AAECAwQFBgcICQoLBkCVX4CjhVN-hZrOT2Gx7ciQuVg1QHOs"
BODY_2 = "AAECAwQFBgcICQoLHRAe4w9zrKRaIfzjY_8toL88ApXI2n5C"
# Exact text: cipher_rotation finds rows by the substring '"kid":"g1"'.
STORED_1 = f'{{"alg":"aes256gcm-v1","body":"{BODY_1}","kid":"g1","v":1}}'
STORED_2 = f'{{"alg":"aes256gcm-v1","body":"{BODY_2}","kid":"g2","v":1}}'
STORED_TOKEN = (
    '{"alg":"sealedbox-v1","body":"UsKv0LJ11di6C5ekH-VL8AYGjWURsNsW4XuGY9DX_jCz'
    "LhdF9PQfgbe8akBlGxCNP0C2EcC37Y6aEJWKq8Uf3YrSg10FohRs2fCZbl0asDY1RqgyORc9fJ6b"
    '8tIJmb5zqFcKaBfAJQ724TtLXf6Pxw","kid":"t1","v":1}'
)

ORIGINAL = GeneralKeyring([Key("g1", "active", KEY_1)])
ROTATED = GeneralKeyring([Key("g1", "decrypt-only", KEY_1), Key("g2", "active", KEY_2)])


def refused(call, *args, **kwargs):
    """``call`` raises exactly CryptographicError, no cause shown; return its text."""
    with pytest.raises(CryptographicError) as raised:
        call(*args, **kwargs)
    error = raised.value
    assert type(error) is CryptographicError and error.__cause__ is None
    assert error.__suppress_context__ or error.__context__ is None
    return str(error)


def test_stored_family_codes_open_and_new_ones_have_the_same_form(monkeypatch):
    """The exact text of each value, before and after a key rotation."""
    assert ORIGINAL.decrypt(STORED_1, context=CONTEXT) == CODE
    assert ROTATED.decrypt(STORED_1, context=CONTEXT) == CODE
    assert ROTATED.decrypt(STORED_2, context=CONTEXT) == CODE
    # On the standard module, so that this still works once the code moves.
    monkeypatch.setattr(secrets, "token_bytes", lambda size: NONCE[:size])
    assert ORIGINAL.encrypt(CODE, context=CONTEXT) == STORED_1
    assert ROTATED.encrypt(CODE, context=CONTEXT) == STORED_2


def test_the_envelope_is_plain_aes_gcm_with_packed_associated_data():
    """Opened without our code: 12-byte nonce, ciphertext, 16-byte tag."""
    body = decode(json.loads(STORED_1)["body"])
    assert body[:12] == NONCE and len(body) == 12 + len(CODE) + 16
    associated = (
        b"\x00\x00\x00\x0caes256gcm-v1\x00\x00\x00\x02g1\x00\x00\x00\x27" + CONTEXT
    )
    assert AESGCM(KEY_1).decrypt(NONCE, body[12:], associated) == CODE


def test_stored_link_tokens_open():
    """A sealed box is random, so only its opening can be pinned."""
    retired = TokenPrivateKeyring(
        [Key("t1", "decrypt-only", KEY_1), Key("t2", "active", KEY_2)]
    )
    context = b"family-link-token-v1:" + A.bytes
    assert retired.decrypt(STORED_TOKEN, context=context) == b"made-up-token"
    other = TokenPrivateKeyring([Key("t2", "active", KEY_2)])
    refused(other.decrypt, STORED_TOKEN, context=context)
    refused(retired.decrypt, STORED_TOKEN, context=CONTEXT)


def test_stored_digests_and_fingerprints():
    """These use the same length-prefixed packing, or name the same keys."""
    assert token_digest(encode(KEY_1), A) == (
        "579e81111e3aa2c72c8f22a84014f25c8785b2c6d85ebc3e83959904e6bdcea4"
    )
    assert CodeMacKeyring([Key("m1", "active", KEY_1)]).digest("m1", A, "ABCDEFGH") == (
        "d5cbb14365739612a505c59c17a53ef4b9acf5edf956a728434c41d09f7dc524"
    )
    assert ORIGINAL.active.fingerprint == (
        "630dcd2966c4336691125448bbb25b4ff412a49c732db2c8abc1b8581bd710dd"
    )


def test_values_that_do_not_open():
    """A well-formed envelope that fails says nothing about why."""

    def body(value):
        return STORED_1.replace(BODY_1, encode(value))

    raw, texts = decode(BODY_1), set()
    for ring, value, context in (
        (GeneralKeyring([Key("g2", "active", KEY_2)]), STORED_1, CONTEXT),  # retired
        (GeneralKeyring([Key("g1", "active", KEY_2)]), STORED_1, CONTEXT),
        # The right key under another ID: the ID is associated data too.
        (
            GeneralKeyring([Key("g3", "active", KEY_1)]),
            STORED_1.replace('"g1"', '"g3"'),
            CONTEXT,
        ),
        (ORIGINAL, STORED_1, CONTEXT[:-1] + b"\xff"),
        (ORIGINAL, STORED_1, b""),
        (ORIGINAL, STORED_1, b"x" * 513),
        (ORIGINAL, STORED_1, "text"),
        (ORIGINAL, body(raw[:-1]), CONTEXT),
        (ORIGINAL, body(b"\xff" + raw[1:]), CONTEXT),
        (ORIGINAL, body(NONCE), CONTEXT),
        (ORIGINAL, body(NONCE[:7]), CONTEXT),
    ):
        texts.add(refused(ring.decrypt, value, context=context))
    assert texts == {"Encrypted value is unavailable."}


def test_envelopes_in_any_other_form():
    """Only the canonical text is an envelope, whatever the key."""
    backwards = dict(reversed(json.loads(STORED_1).items()))
    for value in (
        STORED_1.replace('"v":1', '"v":2'),
        STORED_1.replace('"v":1', '"v":true'),
        STORED_1.replace("gcm-v1", "gcm-v2"),
        STORED_1.replace('"g1"', '"g.1"'),
        STORED_1.replace('"v":1', '"v":1,"x":1'),
        STORED_1.replace(":", ": "),
        json.dumps(backwards, separators=(",", ":")),
        STORED_1.replace(BODY_1, encode(NONCE + b"x") + "="),
        STORED_1.encode(),
        STORED_TOKEN,
    ):
        text = refused(ORIGINAL.decrypt, value, context=CONTEXT)
        assert text == "Invalid cryptographic envelope."


def test_the_largest_accepted_values_still_work():
    """The limits, as numbers: Sync's are smaller, so a merge could cut these."""
    ring = GeneralKeyring([Key("K_" + "z" * 46, "active", KEY_1)])
    value, context = b"x" * (2 * 1024 * 1024), b"c" * 512
    assert ring.decrypt(ring.encrypt(value, context=context), context=context) == value


def test_inputs_that_are_never_encrypted():
    """Empty, not bytes, or one byte over a limit."""
    message = "Invalid cryptographic input."
    for value in (b"", "text", b"x" * (2 * 1024 * 1024 + 1)):
        assert refused(ORIGINAL.encrypt, value, context=CONTEXT) == message
    for context in (b"", "text", b"x" * 513):
        assert refused(ORIGINAL.encrypt, CODE, context=context) == message


def test_a_key_is_exactly_256_bits():
    """The only check of it: AES-GCM would also take 128 or 192 bits."""
    for material in (*map(bytes, (0, 16, 24, 31, 33)), "x" * 32, bytearray(32)):
        assert refused(Key, "g1", "active", material) == "A 256-bit key is required."


def substitutions(template):
    """The context of one Family message's sealed code and link reference."""
    identity = DeliveryIdentity(
        A, B, "production", "production", "initial", campaign_id=A, family_id=C
    )
    sender = "a@example.org"
    render = RenderInput(
        D, template, sender, (sender,), (sender,), "S", "<p>H</p>", "T"
    )
    return substitution_context(identity, render)


# SHA-256 of that message's canonical JSON.
RENDER = bytes.fromhex(
    "de738e0d68eedb5efcb0181a7f32aedb365a1f38c4f304f152c360454495730d"
)
MESSAGE = A.bytes + B.bytes + b"production" + D.bytes
# Every context that callers bind a stored value to. Only the first is used with
# GeneralKeyring (the code #2470 merges); the others go into sealed boxes.
CONTEXTS = {
    "family-display-code-v1:": [(code_context(A), A.bytes)],
    "family-link-token-v1:": [(token_context(A), A.bytes)],
    "outbox-substitutions-v1:": [
        (substitutions(None), MESSAGE + b"\x00" + RENDER),
        (substitutions(C), MESSAGE + b"\x01" + C.bytes + RENDER),
    ],
    "credential-handoff-v1:": [
        (
            credential_handoff._context("slack", A, purpose),
            b"slack:" + A.bytes + b":" + purpose.encode(),
        )
        for purpose in ("candidate", "rollback")
    ],
}
# Setup seals these to a key that lives only in one worker's memory, so no
# stored value depends on their bytes, and they may change.
NEVER_STORED = {"setup-source-credential-v1:", "setup-mail-credential-v1:"}


@pytest.mark.parametrize("label", CONTEXTS)
def test_every_context_keeps_its_exact_bytes(label):
    """A change of any byte makes the values stored under it unreadable."""
    for context, rest in CONTEXTS[label]:
        assert context == label.encode() + rest


def test_every_context_label_in_the_code_is_known():
    """A reminder, not a proof: it sees only labels written as ``b"name-v1:``.

    The bytes of a new context for stored values belong in CONTEXTS.
    """
    package = Path(parishkit.stewardship.__file__).parent
    found = set()
    for path in package.rglob("*.py"):
        found.update(re.findall(r'b"([\w-]+-v\d+:)', path.read_text("utf-8")))
    assert found == set(CONTEXTS) | NEVER_STORED
