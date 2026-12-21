"""The release's upgrade proof on real images and databases (#3496).

release.yml's schema-fingerprint job is one run of
tools/ci/release_fingerprint.py. This runs the same script on the image that
compose-core builds, from the last published release, so a pull request finds
what would otherwise stop a release: a database upgraded on a server's path,
grants included, that isn't what a fresh install is (host-tooling spec,
HT-R-045). Only cosign's check of the previous release is left out, as it
isn't installed there; test_release_fingerprint.py holds that part.
"""

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest

from parishkit import schema_fingerprint
from parishkit.stewardship.version import VERSION

pytestmark = pytest.mark.skipif(
    os.environ.get("PARISHKIT_RUN_RUNTIME_TESTS") != "1",
    reason="Requires explicitly opted-in disposable Docker runtime validation",
)
ROOT = Path(__file__).resolve().parents[2]
IMAGE = os.environ.get(
    "PARISHKIT_RUNTIME_TEST_IMAGE", "parishkit-stewardship:development"
)
SPEC = importlib.util.spec_from_file_location(
    "release_tags", ROOT / "tools" / "release_tags.py"
)
release_tags = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_tags)
# The releases this tree follows. Its changelog names them without the history
# that a shallow checkout lacks, and never a newer one.
CHANGELOG = ROOT / "docs/changelog/stewardship.md"
DOWNLOADS = "https://github.com/epiphany40223/parishkit/releases/download"


# The script has a limit of its own for each command, and names it. This one
# ends before the CI lane's, after the six minutes of the lane's other files.
LIMIT, REMOVAL = 900, 200


def last_published(folder):
    """The image of the release that this tree's would upgrade from.

    As the release workflow's check-tag chooses it, so both prove the same
    upgrade: the newest that isn't taken out of the list (withdrawn, or failed
    for good). A release's tag comes an hour or so before its publication,
    and until then GitHub answers 404 for its record: the one before it counts.
    Any other answer says nothing about the release, so it fails the test.
    """
    versions = re.findall(r"^## \[(\d+\.\d+\.\d+)\]", CHANGELOG.read_text(), re.M)
    tags = release_tags.upgrade_starts(map(release_tags.tag_for, versions))[:5]
    record = folder / "release.json"
    for tag in tags:
        url = f"{DOWNLOADS}/{tag}/release.json"
        curl = ["curl", "-sSL", "--retry", "3", "--max-time", "60", "-o", str(record)]
        answer = subprocess.run(
            [*curl, "--write-out", "%{http_code}", url],
            capture_output=True,
            text=True,
            timeout=300,
        )
        if (answer.returncode, answer.stdout) == (0, "200"):
            print(f"Upgrading from {tag}")
            return json.loads(record.read_text())["stewardship_image"]
        if (answer.returncode, answer.stdout) != (0, "404"):
            pytest.fail(
                f"GitHub did not say whether {tag} is published (curl's exit "
                f"{answer.returncode}, HTTP {answer.stdout}): {answer.stderr.strip()}"
            )
        print(f"{tag} is not published")
    pytest.fail(f"None of {tags} is published with a release.json")


def test_the_last_release_upgrades_to_what_a_fresh_install_is(tmp_path):
    """The script's whole work, and a fingerprint that the record admits."""
    out = tmp_path / "schema-fingerprint.json"
    script = subprocess.Popen(
        [
            *(sys.executable, str(ROOT / "tools" / "ci" / "release_fingerprint.py")),
            *("--image", IMAGE, "--previous-image", last_published(tmp_path)),
            *("--out", str(out), "--name", f"parishkit-schema-{uuid4().hex}"),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        output = script.communicate(timeout=LIMIT)[0]
    except subprocess.TimeoutExpired:
        # TERM, at which it removes what it made.
        script.terminate()
        output = script.communicate(timeout=REMOVAL)[0]
        pytest.fail(f"The script was stopped at its limit of {LIMIT} s:\n{output}")
    finally:
        script.kill()  # Nothing when it has ended.
    print(output)
    assert script.returncode == 0, output
    assert "::warning::" not in output, "something was left behind"
    document = schema_fingerprint.parse(out.read_text())
    assert (document["product"], document["release"]) == ("stewardship", VERSION)
    assert document["objects"]["migrations"] and document["objects"]["relations"]
