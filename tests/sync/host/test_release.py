"""What Sync's tools know of its releases (tier L): ``release``'s data.

The cosign it pins is the release workflow's (R-OTH-5); the image and
the identity cosign checks a release by are the workflow's own, and its
three checks are the ones the workflow makes of each release (R-OTH-6);
and a release published again with another image is refused
(``compare``). The shared modules that use this data have their own
tests (``tests/hosttools``).
"""

import re
import shlex
from pathlib import Path

import pytest

from parishkit.hosttools import cosign
from parishkit.hosttools.hooks import HookFailed, Release
from parishkit.sync.host import paths, release, state

from .test_command import FIELDS
from .test_command import IMAGE as INSTALLED

REPO = Path(__file__).resolve().parents[3]


def test_the_pin_is_the_workflows_release():
    workflow = (REPO / ".github/workflows/sync-release.yml").read_text()
    assert (
        re.search(r"\n  COSIGN_VERSION: (\S+)\n", workflow)[1] == release.COSIGN_VERSION
    )
    # arm64's waits for #2958.
    assert release.COSIGN_PINS == {
        "x86_64": (
            "amd64",
            "318a99ade4156a0c4113aa983b46c0a0830fa7896a096c63121ee47b610a94c6",
        )
    }
    assert release.ARCHITECTURE == "amd64"
    assert str(paths.COSIGN) == "/usr/local/lib/parishkit-sync/cosign"


def test_the_image_and_the_tag_are_the_workflows():
    workflow = (REPO / ".github/workflows/sync-release.yml").read_text()
    assert re.search(r"\n  SYNC_IMAGE: (\S+)\n", workflow)[1] == release.SYNC_REPOSITORY
    # One definition of the tag (tools/release_tags.py, which the release
    # workflow's tags follow).
    tags = (REPO / "tools" / "release_tags.py").read_text(encoding="utf-8")
    (prefix,) = re.findall(r'^SYNC_TAG_PREFIX = "(.+)"$', tags, re.MULTILINE)
    assert prefix == state.TAG
    assert state.RELEASE.fullmatch(f"{prefix}1.2.3").group(1) == "1.2.3"


def test_the_shared_tools_read_syncs_records_by_its_own_data():
    # The record's fields are the release workflow's own.
    product = release.PRODUCT
    assert (product.name, product.tag) == ("sync", state.TAG)
    assert product.image is release.SYNC_IMAGE
    workflow = (REPO / ".github/workflows/sync-release.yml").read_text()
    for field in (product.image_field, *product.paired):
        assert field in workflow and field in state.STATE_FIELDS


@pytest.mark.parametrize(
    ("source", "log", "work", "rerun"),
    [
        (release.SOURCE, "sync-update.log", "parishkit-sync-update", "the updater"),
        (
            release.INSTALL_SOURCE,
            *("sync-install.log", "parishkit-sync-install", "the installer"),
        ),
    ],
)
def test_each_tool_has_its_own_log_and_working_directory(source, log, work, rerun):
    layout = source.pinned.layout
    assert str(layout.log) == f"/var/log/parishkit/{log}"
    assert str(layout.work_dir) == f"/run/{work}"
    # cosign's HOME goes with the working directory (7.2-Q6).
    assert source.pinned.home == layout.work_dir / "home"
    assert source.pinned.rerun == rerun and source.product is release.PRODUCT
    # And what every tool of Sync's shares is the host command's.
    for shared in ("product", "locks", "lib_dir", "cosign", "secrets"):
        assert getattr(layout, shared) == getattr(paths.LAYOUT, shared)
    assert paths.LAYOUT.log_name == "command log /var/log/parishkit/sync-command.log"


def test_a_machine_with_no_release_has_no_pin():
    assert release.pin("x86_64") == release.COSIGN_PINS["x86_64"]
    with pytest.raises(release.Refused, match=r"\(aarch64\): it runs on x86_64 only"):
        release.pin("aarch64")


# cosign's three checks: the release workflow's own.

IMAGE = f"{release.SYNC_REPOSITORY}@sha256:" + "b" * 64
WHO = release.SIGNED_BY.identity("1.2.3")


def verify_calls(image, signed_by, fd):
    """The shared calls of cosign, with Sync's own data."""
    return cosign.verify_calls(release.PINNED, release.SIGNED_BY, image, signed_by, fd)


def workflow_checks():
    """The release workflow's "Verify as the installer will" step's
    commands before its ``if``, continuations joined, read as text."""
    workflow = (REPO / ".github/workflows/sync-release.yml").read_text()
    step = workflow.split("- name: Verify as the installer will\n", 1)[1]
    body = []
    for line in step.split("run: |\n", 1)[1].splitlines():
        if not line.startswith(" " * 10):
            break
        body.append(line.strip())
    commands = "\n".join(body).replace("\\\n", " ").splitlines()
    # Not the two that must fail, which an `if` runs.
    return [each for each in commands if each.startswith("cosign ")]


def test_the_three_checks_are_the_workflows_own_commands_quiet_and_held():
    named = {
        "cosign": str(paths.COSIGN),
        "${identity}": WHO,
        "${provenance}": cosign.PROVENANCE,
        "${asset}": "/run/parishkit-sync-install/it",
        "${asset}.sigstore.json": "/run/parishkit-sync-install/its",
        "${OIDC_ISSUER}": cosign.OIDC_ISSUER,
        "${REFERENCE}": IMAGE,
    }
    calls = verify_calls(IMAGE, WHO, 7)
    file, *checks = workflow_checks()
    work = paths.WORK_DIR
    asset = cosign.verify_blob_call(
        release.PINNED, release.SIGNED_BY, work / "it", work / "its", "1.2.3", 7
    )
    assert asset.argv == tuple(named.get(word, word) for word in shlex.split(file))
    expected = []
    for command in checks:
        # Each drops its standard output, as each call is quiet.
        assert command.endswith(" > /dev/null")
        words = shlex.split(command.removesuffix(" > /dev/null"))
        expected.append(tuple(named.get(word, word) for word in words))
    assert [call.argv for call in calls] == expected
    assert [call.what for call in calls] == [
        f"cosign verify of {IMAGE}",
        f"cosign verify-attestation (build provenance) of {IMAGE}",
        f"cosign verify-attestation (SBOM) of {IMAGE}",
    ]
    home = (("HOME", "/run/parishkit-sync-install/home"),)
    for call in calls:
        assert (call.quiet, call.program_fd, call.env) == (True, 7, home)
        assert (call.limit, call.grace, call.locks) == (300, 10, ())
    assert paths.COSIGN_HOME == paths.WORK_DIR / "home"


def test_the_identity_is_the_workflows_run_of_the_releases_tag():
    workflow = (REPO / ".github/workflows/sync-release.yml").read_text()
    assert re.search(r"\n  SIGNER: (\S+)\n", workflow)[1] == release.SIGNER
    assert re.search(r"\n  OIDC_ISSUER: (\S+)\n", workflow)[1] == cosign.OIDC_ISSUER
    # The push's identity, in "Verify as the installer will".
    pushed = 'identity="${SIGNER}@refs/tags/${GITHUB_REF_NAME}"'
    assert f"\n            {pushed}\n" in workflow
    assert WHO == (
        "https://github.com/epiphany40223/parishkit/.github/workflows/"
        "sync-release.yml@refs/tags/sync-v1.2.3"
    )
    assert release.SIGNED_BY.identity("10.0.7").endswith("@refs/tags/sync-v10.0.7")
    assert cosign.OIDC_ISSUER == "https://token.actions.githubusercontent.com"


@pytest.mark.parametrize(
    ("image", "signed_by", "fd"),
    [
        (f"{release.SYNC_REPOSITORY}:1.2.3", WHO, 7),
        (f"{release.SYNC_REPOSITORY}-rehearsal@sha256:" + "b" * 64, WHO, 7),
        (f"{IMAGE}x", WHO, 7),
        ("--output-file=/etc/passwd", WHO, 7),
        (None, WHO, 7),
        (IMAGE, WHO.replace("/tags/", "/heads/"), 7),
        (IMAGE, f"{release.SIGNER}@refs/heads/main", 7),
        (IMAGE, WHO.replace("epiphany40223", "someone"), 7),
        (IMAGE, WHO.replace("sync-v", "v"), 7),
        (IMAGE, f"{WHO}.4", 7),
        (IMAGE, f"x{WHO}", 7),
        (IMAGE, None, 7),
        (IMAGE, WHO, None),
        (IMAGE, WHO, "7"),
        (IMAGE, WHO, 2),
        (IMAGE, WHO, True),
    ],
)
def test_the_checks_refuse_another_image_identity_or_descriptor(image, signed_by, fd):
    with pytest.raises(ValueError):
        verify_calls(image, signed_by, fd)


# A release published again with another image (#2959's host side).

OTHER = f"{release.SYNC_REPOSITORY}@sha256:" + "e" * 64


CADDY = f"{release.CADDY_REPOSITORY}:2.9@sha256:" + "f" * 64
TARGET = Release("sync-v1.2.3", "1.2.3", INSTALLED, {"caddy_image": CADDY})


@pytest.mark.parametrize(
    "installed",
    [
        # Nothing of this release yet, and the same images for it.
        {"install_id": "x"},
        {**FIELDS, "caddy_image": CADDY},
        # An older record, without Caddy's.
        {name: each for name, each in FIELDS.items() if name != "caddy_image"},
        # Compared by release: another's image is its own.
        {**FIELDS, "release": "sync-v1.1.0", "sync_image": OTHER},
    ],
)
def test_an_image_the_host_has_nothing_against_passes(installed):
    release.compare(TARGET, installed)


@pytest.mark.parametrize(
    ("field", "named"), [("sync_image", INSTALLED), ("caddy_image", CADDY)]
)
def test_a_release_published_again_with_another_image_is_refused(field, named):
    with pytest.raises(HookFailed) as refusal:
        release.compare(TARGET, {**FIELDS, "caddy_image": CADDY, field: OTHER})
    # Both images named, no way past it offered: the release's side.
    assert "was published again with another image" in refusal.value.reason
    assert named in refusal.value.reason and OTHER in refusal.value.reason
    assert refusal.value.advice.endswith(
        f"; the release's side of this is {release.REPUBLISHED}."
    )
