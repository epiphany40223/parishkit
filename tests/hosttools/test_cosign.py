"""cosign, every product's (tier L, #3526): its pinned download and
kept-check, a release's identity, the three calls that verify a
release's image and the one that checks a release asset against its
bundle, given a product's ``Pinned`` and ``Signer``.

Each runs here with a product that is not Sync (``neutral.EXAMPLE``), so
a test that passes only on Sync's paths, words or workflow fails. Sync's
own tests (``tests/sync/host/test_installer_cosign.py`` and
``test_synchost.py``) hold every failure's words with Sync's values.
Nothing here starts a program: the guard holds every test to that.
"""

import hashlib
import re
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import cosign
from parishkit.hosttools.supervise import Call

from .fakecurl import scripted
from .fakehost import FakeHost
from .neutral import EXAMPLE

BINARY = b"\x7fELF an example's cosign"
PIN = ("amd64", hashlib.sha256(BINARY).hexdigest())
PINNED = cosign.Pinned(
    layout=EXAMPLE,
    home=EXAMPLE.work_dir / "home",
    version="v3.1.6",
    rerun="the updater",
    report="https://github.com/epiphany40223/parishkit/issues",
)
URL = "https://github.com/sigstore/cosign/releases/download/v3.1.6/cosign-linux-amd64"
WORKFLOW = "https://github.com/epiphany40223/parishkit/.github/workflows/release.yml"
SIGNER = cosign.Signer(
    workflow=WORKFLOW,
    tag="example-v",
    release=re.compile(
        r"example-v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})"
    ),
    image=re.compile(r"ghcr\.io/epiphany40223/parishkit/example@sha256:[0-9a-f]{64}"),
)
IMAGE = "ghcr.io/epiphany40223/parishkit/example@sha256:" + "c" * 64
WHO = f"{WORKFLOW}@refs/tags/example-v1.2.3"


def installed(host, pin=PIN):
    """``cosign.install`` on ``host`` with ``pin``: what it said, logged
    and did, and what it refused with (None)."""
    said, logged, done = [], [], []
    try:
        cosign.install(
            PINNED,
            pin,
            host.run,
            host.durable(),
            said.append,
            logged.append,
            done.append,
        )
    except cosign.Refused as refusal:
        return said, logged, done, str(refusal)
    return said, logged, done, None


def test_the_identity_is_the_workflow_at_the_releases_tag():
    assert SIGNER.identity("1.2.3") == WHO
    assert SIGNER.is_identity(WHO)
    for other in (
        f"{WORKFLOW}@refs/heads/main",
        f"{WORKFLOW}@refs/tags/sync-v1.2.3",
        f"{WORKFLOW}@refs/tags/example-v1.2",
        f"{WORKFLOW}@refs/tags/example-v1.2.3 ",
        WHO.replace("release.yml", "sync-release.yml"),
        WHO.replace("epiphany40223/parishkit", "someone/parishkit"),
        None,
    ):
        assert not SIGNER.is_identity(other), other


def test_the_three_checks_are_the_workflows_own_through_cosigns_descriptor():
    calls = cosign.verify_calls(PINNED, SIGNER, IMAGE, WHO, 7)
    rest = ("--certificate-identity", WHO)
    rest += ("--certificate-oidc-issuer", "https://token.actions.githubusercontent.com")
    rest += (IMAGE,)
    program = "/usr/local/lib/parishkit-example/cosign"
    attest = ("verify-attestation", "--type")
    assert [call.argv for call in calls] == [
        (program, "verify", *rest),
        (program, *attest, "https://slsa.dev/provenance/v1", *rest),
        (program, *attest, "https://spdx.dev/Document/v2.3", *rest),
    ]
    home = (("HOME", "/run/parishkit-example-update/home"),)
    for call in calls:
        assert isinstance(call, Call)
        assert (call.limit, call.grace, call.env) == (300, 10.0, home)
        assert call.quiet and call.program_fd == 7


@pytest.mark.parametrize(
    ("image", "signed_by", "fd"),
    [
        ("ghcr.io/epiphany40223/parishkit-sync@sha256:" + "c" * 64, WHO, 7),
        ("ghcr.io/epiphany40223/parishkit/example:1.2.3", WHO, 7),
        ("--output-file=/x", WHO, 7),
        (IMAGE, f"{WORKFLOW}@refs/heads/main", 7),
        (IMAGE, f"{WORKFLOW}@refs/tags/sync-v1.2.3", 7),
        (IMAGE, WHO, None),
        (IMAGE, WHO, "7"),
    ],
)
def test_the_checks_refuse_another_image_identity_or_no_descriptor(
    image, signed_by, fd
):
    with pytest.raises(ValueError):
        cosign.verify_calls(PINNED, SIGNER, image, signed_by, fd)


def test_a_cosign_that_hashes_to_its_pin_is_kept_at_the_layouts_place():
    host = FakeHost()
    host.plant(EXAMPLE.cosign, BINARY, mode=0o755)
    said, logged, done, refused = installed(host)
    assert (said, done, refused) == ([], [], None)
    assert logged == [
        "Kept cosign v3.1.6 at /usr/local/lib/parishkit-example/cosign: its "
        "sha256 is its pin's."
    ]
    assert host.curl.calls == []


def test_a_missing_cosign_is_downloaded_into_the_layouts_directory():
    host = FakeHost()
    host.plant_dir(EXAMPLE.lib_dir.parent)
    host.curl.defaults[URL] = scripted(body=BINARY)
    said, _, done, refused = installed(host)
    assert refused is None
    assert said == [f"Downloading cosign v3.1.6 to {EXAMPLE.cosign}."]
    assert done == [
        f"made {EXAMPLE.lib_dir}",
        f"installed cosign v3.1.6 at {EXAMPLE.cosign}",
    ]
    assert host.read(EXAMPLE.cosign) == BINARY
    assert host.stat(EXAMPLE.cosign) == ("file", 0o755, 0, 0)
    assert host.names(EXAMPLE.lib_dir) == ["cosign"]


def test_a_download_that_is_not_its_pin_is_discarded_in_the_tools_words():
    host = FakeHost()
    host.plant_dir(EXAMPLE.lib_dir)
    host.curl.defaults[URL] = scripted(body=b"\x7fELF something else")
    refused = installed(host)[3]
    assert refused.startswith(f"The cosign v3.1.6 downloaded from {URL} does not ")
    assert refused.endswith(
        f"{EXAMPLE.cosign} is as it was. Something between this host and "
        "GitHub may have changed it: run the updater again, and if it happens "
        "again report it at https://github.com/epiphany40223/parishkit/issues."
    )
    assert host.names(EXAMPLE.lib_dir) == []


def test_a_directory_at_cosigns_name_refuses_in_the_tools_words():
    host = FakeHost()
    host.plant_dir(EXAMPLE.cosign)
    assert installed(host)[3] == (
        f"{EXAMPLE.cosign} is a directory, not cosign: look at what it holds "
        "and remove it yourself, then run the updater again."
    )


# cosign's check of a release asset against its bundle (#3526).

ASSET = EXAMPLE.work_dir / "release.json"
BUNDLE = EXAMPLE.work_dir / "release.json.sigstore.json"


def test_an_assets_check_is_the_release_workflows_own():
    call = cosign.verify_blob_call(PINNED, SIGNER, ASSET, BUNDLE, "1.2.3", 9)
    assert call.argv == (
        "/usr/local/lib/parishkit-example/cosign",
        *("verify-blob-attestation", "--bundle", str(BUNDLE)),
        *("--type", "https://slsa.dev/provenance/v1"),
        *("--certificate-identity", WHO),
        *("--certificate-oidc-issuer", "https://token.actions.githubusercontent.com"),
        str(ASSET),
    )
    home = (("HOME", "/run/parishkit-example-update/home"),)
    assert (call.limit, call.grace, call.env) == (300, 10.0, home)
    assert call.quiet and call.program_fd == 9


@pytest.mark.parametrize(
    ("path", "bundle", "version", "fd"),
    [
        ("--output=x", BUNDLE, "1.2.3", 9),
        (ASSET, "release.json.sigstore.json", "1.2.3", 9),
        (EXAMPLE.work_dir, BUNDLE, "1.2.3", 9),
        (EXAMPLE.work_dir / "a" / "release.json", BUNDLE, "1.2.3", 9),
        (ASSET, str(BUNDLE), "1.2.3", 9),
        (ASSET, EXAMPLE.work_dir / "..", "1.2.3", 9),
        (ASSET, PurePosixPath(f"{EXAMPLE.work_dir}x") / "b", "1.2.3", 9),
        # The identity is built from the version, so only a version that
        # is not a whole one can make it wrong.
        (ASSET, BUNDLE, "1.2", 9),
        (ASSET, BUNDLE, "01.2.3", 9),
        (ASSET, BUNDLE, "1.2.3-rc1", 9),
        (ASSET, BUNDLE, "1.2.3\n", 9),
        (ASSET, BUNDLE, "\u0661.2.3", 9),
        (ASSET, BUNDLE, None, 9),
        (ASSET, BUNDLE, "1.2.3", None),
    ],
)
def test_an_assets_check_refuses_what_its_flow_should_never_give(
    path, bundle, version, fd
):
    with pytest.raises(ValueError):
        cosign.verify_blob_call(PINNED, SIGNER, path, bundle, version, fd)


# The kept cosign, open, to run each check through (#3526).


def test_the_kept_cosign_is_open_through_a_descriptor_the_checks_run_by():
    host = FakeHost()
    host.plant(EXAMPLE.cosign, BINARY, mode=0o755)
    store = host.durable()
    fd = cosign.kept(PINNED, store, PIN[1])
    call = cosign.verify_calls(PINNED, SIGNER, IMAGE, WHO, fd)[0]
    assert host.executed(call) == BINARY
    store.close(fd)
    assert not host._handles


@pytest.mark.parametrize(
    ("plant", "why"),
    [
        (lambda host: None, "could not be opened"),
        (lambda host: host.plant_link(EXAMPLE.cosign, "/bin/true"), "regular file"),
        (lambda host: host.plant(EXAMPLE.cosign, b"other", mode=0o755), "sha256"),
        (lambda host: host.plant(EXAMPLE.cosign, BINARY, mode=0o775), "others may"),
        (lambda host: host.plant(EXAMPLE.cosign, BINARY, uid=5, mode=0o755), "root"),
        (lambda host: host.plant(EXAMPLE.cosign, BINARY, mode=0o644), "executable"),
    ],
)
def test_a_cosign_not_as_kept_is_refused_with_nothing_left_open(plant, why):
    host = FakeHost()
    host.plant_dir(EXAMPLE.lib_dir)
    plant(host)
    with pytest.raises(cosign.Refused) as refused:
        cosign.kept(PINNED, host.durable(), PIN[1])
    assert why in str(refused.value) and str(EXAMPLE.cosign) in str(refused.value)
    assert "run the updater again" in str(refused.value).lower()
    assert not host._handles


# The installed cosign, whatever its version (#3551): a new updater that
# moves the pin starts the old one's once (HT-R-049).


@pytest.mark.parametrize(
    ("binary", "is_pin"), [(BINARY, True), (b"\x7fELF another version", False)]
)
def test_the_installed_cosign_is_open_and_told_from_its_pin(binary, is_pin):
    host = FakeHost()
    host.plant(EXAMPLE.cosign, binary, mode=0o755)
    store = host.durable()
    fd, found = cosign.installed(PINNED, store, PIN[1])
    assert found is is_pin
    call = cosign.start_call(PINNED, fd)
    assert call.argv == (str(EXAMPLE.cosign), "version")
    # Run through the descriptor that was checked, never by its name.
    assert call.program_fd == fd and host.executed(call) == binary
    # Nothing of it is kept, and it has no HOME to write to.
    assert (call.env, call.output, call.locks) == ((), None, ())
    store.close(fd)
    assert not host._handles


def test_an_installed_cosign_others_may_change_is_never_open():
    host = FakeHost()
    host.plant(EXAMPLE.cosign, b"\x7fELF another version", mode=0o775)
    with pytest.raises(cosign.Refused, match="others may write it"):
        cosign.installed(PINNED, host.durable(), PIN[1])
    assert not host._handles
