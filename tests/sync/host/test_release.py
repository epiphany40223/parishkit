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
    assert commands[3].startswith("if ")
    return commands[:3]


def test_the_three_checks_are_the_workflows_own_commands_quiet_and_held():
    named = {
        "cosign": str(paths.COSIGN),
        "${IDENTITY}": WHO,
        "${OIDC_ISSUER}": cosign.OIDC_ISSUER,
        "${REFERENCE}": IMAGE,
    }
    calls = verify_calls(IMAGE, WHO, 7)
    expected = []
    for command in workflow_checks():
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
    # The push's identity, in "Name the image and its signer".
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


@pytest.mark.parametrize(
    ("installed", "record"),
    [
        # Nothing of this release yet, and the same image for it.
        (None, None),
        (FIELDS, None),
        (FIELDS, {"to_release": "sync-v1.2.3", "to_image": INSTALLED}),
        # Compared by release: another's image is its own.
        ({**FIELDS, "release": "sync-v1.1.0", "sync_image": OTHER}, None),
        ({**FIELDS, "release": "rehearsal", "sync_image": OTHER}, None),
        (FIELDS, {"to_release": "sync-v1.3.0", "to_image": OTHER}),
    ],
)
def test_an_image_the_host_has_nothing_against_passes(installed, record):
    release.compare(INSTALLED, "sync-v1.2.3", installed, record)


@pytest.mark.parametrize(
    ("installed", "record"),
    [
        ({**FIELDS, "sync_image": OTHER}, None),
        (None, {"to_release": "sync-v1.2.3", "to_image": OTHER}),
        (FIELDS, {"to_release": "sync-v1.2.3", "to_image": OTHER}),
    ],
)
def test_a_release_published_again_with_another_image_is_refused(installed, record):
    with pytest.raises(release.Refused) as refusal:
        release.compare(INSTALLED, "sync-v1.2.3", installed, record)
    said = str(refusal.value)
    # Both images named, no way past it offered: the release's side.
    assert "was published again with another image" in said
    assert INSTALLED in said and OTHER in said
    assert said.endswith(f"; the release's side of this is {release.REPUBLISHED}.")
