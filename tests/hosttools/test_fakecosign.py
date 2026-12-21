"""The fake cosign's check of a release asset against its bundle (tier L).

Every product's updater verifies a release's ``release.json`` with
``cosign verify-blob-attestation`` before it reads anything in it
(``cosign.verify_blob_call``, #3526), and its tests rest on the fake
cosign answering that call as the real one would. Here the fake answers
the call ``verify_blob_call`` makes, run through the kept cosign's
descriptor on the fake host, with a product that is not Sync
(``neutral.EXAMPLE``): only the exact bytes the bundle attests, for the
identity and issuer asked for, pass. Nothing here starts a program.
"""

import hashlib

import pytest

from parishkit.hosttools import cosign
from parishkit.hosttools.supervise import said, status

from . import fakecosign
from .fakehost import FakeHost
from .neutral import EXAMPLE
from .test_cosign import PINNED, SIGNER, WHO

ASSET = EXAMPLE.work_dir / "release.json"
BUNDLE = EXAMPLE.work_dir / "release.json.sigstore.json"
RECORD = b'{"product": "example", "version": "1.2.3"}\n'


def checked(asset=RECORD, bundle=None):
    """Run the asset's check of release 1.2.3 on a fake host holding
    ``asset`` and ``bundle`` (by default one attesting ``RECORD`` for the
    release's own identity); return its status, what cosign said, and the
    fake's calls."""
    host = FakeHost()
    fake = fakecosign.FakeCosign(
        host.stat, host.place, host.place_dir, host.executed, host.read
    )
    host.programs[str(EXAMPLE.cosign)] = fake
    host.plant(EXAMPLE.cosign, fakecosign.BINARY, mode=0o755)
    host.plant_dir(EXAMPLE.work_dir, mode=0o700)
    host.plant_dir(PINNED.home, mode=0o700)
    host.plant(ASSET, asset)
    host.plant(BUNDLE, fakecosign.bundle(RECORD, WHO) if bundle is None else bundle)
    store = host.durable()
    fd = cosign.kept(PINNED, store, hashlib.sha256(fakecosign.BINARY).hexdigest())
    try:
        result = host.run(
            cosign.verify_blob_call(PINNED, SIGNER, ASSET, BUNDLE, "1.2.3", fd)
        )
    finally:
        store.close(fd)
    return status(result), said(result, "cosign"), fake.calls


def test_the_exact_bytes_attested_for_the_identity_asked_for_pass():
    found, words, calls = checked()
    assert found == 0, words
    assert [call[1] for call in calls] == ["verify-blob-attestation"]


@pytest.mark.parametrize(
    ("asset", "bundle", "why"),
    [
        # Bytes changed after they were attested.
        (RECORD + b" ", None, "matched the subject's digest"),
        # A good attestation of another release's tag.
        (
            RECORD,
            fakecosign.bundle(RECORD, WHO.replace("1.2.3", "1.2.4")),
            "identities",
        ),
        # ... or from another issuer.
        (
            RECORD,
            fakecosign.bundle(RECORD, WHO, "https://issuer.example"),
            "identities",
        ),
        # A bundle that is not one.
        (RECORD, b"not a bundle", "could not read the bundle"),
    ],
)
def test_anything_else_fails_in_cosigns_words(asset, bundle, why):
    found, words, _ = checked(asset, bundle)
    assert found == 1 and why in words


def test_an_asset_check_it_does_not_model_fails_the_test():
    # Another argument list of that command is not one cosign.verify_blob_call
    # makes, so the fake refuses to answer it rather than guess.
    with pytest.raises(AssertionError, match="does not model"):
        fakecosign.blob_of(("cosign", "verify-blob-attestation", "--bundle", "b"))
    argv = cosign.verify_blob_call(PINNED, SIGNER, ASSET, BUNDLE, "1.2.3", 9).argv
    swapped = (*argv[:3], "--type", fakecosign.TYPES[1], *argv[5:])
    with pytest.raises(AssertionError, match="does not model"):
        fakecosign.blob_of(swapped)
