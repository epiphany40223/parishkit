"""Real cosign checks a recorded release's record, offline (tier P, #3526).

Every product's updater verifies a release's ``release.json`` with the
call ``cosign.verify_blob_call`` makes before it reads anything in it
(Verification, step 3). Its tier L tests run that call against the fake
cosign; this runs it against the real one, the release the hosts pin,
on Stewardship 1.52.0's ``release.json`` and its build-provenance bundle
as its release published them, with Sigstore's public trusted root
recorded beside them (``tests/fixtures/hosttools/stewardship-v1.52.0``).
So nothing is fetched: ``--trusted-root`` and ``--offline`` are the only
arguments added to the call, and a proxy that refuses every connection
makes any attempt to reach a server fail the test. The call's arguments
are held to the release workflow's own "Verify as a host will".

The release's values are written here, not imported: the shared tests
import no product. Stewardship's own tests hold them to release.yml
(``tests/stewardship/host/test_release.py``).

Collected only on Linux with PARISHKIT_RUN_HOST_PROCESS_TESTS=1, which
only the sync-process CI job sets; that job installs the pinned cosign
on its PATH. It starts cosign and nothing else, and signals nothing.
"""

from ..tiers import require

require("PARISHKIT_RUN_HOST_PROCESS_TESTS", "tests/hosttools/tiers.py")

import dataclasses  # noqa: E402
import hashlib  # noqa: E402
import re  # noqa: E402
import shlex  # noqa: E402
import shutil  # noqa: E402
import subprocess  # noqa: E402
from pathlib import Path, PurePosixPath  # noqa: E402

import pytest  # noqa: E402
import yaml  # noqa: E402

from parishkit.hosttools import cosign  # noqa: E402

from ..neutral import EXAMPLE  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures" / "hosttools" / "stewardship-v1.52.0"
# The recorded files, by sha256, as the release published them.
RECORDED = {
    "release.json": "06ca9bccecd60ea8a20dc9476dde496a2eccf45a2ef2878a907265a0d834376c",
    "release.json.sigstore.json": (
        "59b8c5718dbf2e6b6bcfbd150393932840f8c7205f82962c89afae15ce947b8f"
    ),
    "trusted_root.json": (
        "6494e21ea73fa7ee769f85f57d5a3e6a08725eae1e38c755fc3517c9e6bc0b66"
    ),
}
VERSION = "1.52.0"
TAG = f"stewardship-v{VERSION}"
WORKFLOW = "https://github.com/epiphany40223/parishkit/.github/workflows/release.yml"
SIGNER = cosign.Signer(
    workflow=WORKFLOW,
    tag="stewardship-v",
    release=re.compile(
        r"stewardship-v(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})"
    ),
    image=re.compile(
        r"ghcr\.io/epiphany40223/parishkit/stewardship@sha256:[0-9a-f]{64}"
    ),
)
# The cosign the hosts pin (each product's host/release.py, which
# tests/test_host_cosign_pins.py holds equal): v3.1.6 for amd64.
PIN = "318a99ade4156a0c4113aa983b46c0a0830fa7896a096c63121ee47b610a94c6"
# A proxy nothing listens on: any connection cosign tried would fail.
NOWHERE = "http://127.0.0.1:9"


@pytest.fixture
def work(tmp_path):
    """A working directory holding the recorded record and bundle, and
    cosign's ``HOME`` in it, 0700."""
    for name in ("release.json", "release.json.sigstore.json"):
        shutil.copyfile(FIXTURES / name, tmp_path / name)
    (tmp_path / "home").mkdir(mode=0o700)
    return tmp_path


def real_cosign():
    """The pinned cosign on PATH, which the job installs, checked by its
    sha256."""
    found = shutil.which("cosign")
    assert found is not None, "the pinned cosign must be on PATH"
    assert hashlib.sha256(Path(found).read_bytes()).hexdigest() == PIN
    return found


def call(work, version=VERSION):
    """The asset check ``cosign.verify_blob_call`` makes for release
    ``version``, in a layout whose working directory is ``work``."""
    layout = dataclasses.replace(EXAMPLE, work_dir=PurePosixPath(work))
    pinned = cosign.Pinned(
        layout=layout,
        home=layout.work_dir / "home",
        version="v3.1.6",
        rerun="the updater",
        report="https://github.com/epiphany40223/parishkit/issues",
    )
    record = layout.work_dir / "release.json"
    bundle = layout.work_dir / "release.json.sigstore.json"
    # The descriptor is not used here: the test runs cosign by its path.
    return cosign.verify_blob_call(pinned, SIGNER, record, bundle, version, 9)


def verified(work, version=VERSION):
    """Run the real cosign on the call for ``version``, offline; return
    its exit status and what it said."""
    made = call(work, version)
    # No timeout of its own: on one, subprocess would kill cosign, and
    # the sync-process job's session arms Sync's process harness, which
    # refuses a signal to any child it did not record, so the run would
    # then wait on cosign for ever. The job's step bounds the whole run
    # instead, and offline, with nothing to wait for, cosign ends at once.
    argv = [
        real_cosign(),
        *made.argv[1:-1],
        *("--trusted-root", str(FIXTURES / "trusted_root.json"), "--offline"),
        made.argv[-1],
    ]
    environment = {
        **dict(made.env),
        "PATH": "/usr/bin:/bin",
        **{name: NOWHERE for name in ("HTTPS_PROXY", "https_proxy")},
        **{name: NOWHERE for name in ("HTTP_PROXY", "http_proxy")},
        "NO_PROXY": "",
        "no_proxy": "",
    }
    done = subprocess.run(  # noqa: S603 (a fixed argument list)
        argv,
        env=environment,
        capture_output=True,
        check=False,
        stdin=subprocess.DEVNULL,
    )
    return done.returncode, (done.stdout + done.stderr).decode(errors="replace")


def test_the_recorded_files_are_as_published():
    for name, sha256 in RECORDED.items():
        assert hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest() == sha256


def test_the_recorded_release_verifies_offline(work):
    status, said = verified(work)
    assert status == 0, said


def test_another_releases_identity_is_refused(work):
    # A good signature, but of another tag: the identity is exact.
    status, said = verified(work, "1.51.0")
    assert status != 0, said


def test_a_record_changed_after_signing_is_refused(work):
    record = work / "release.json"
    record.write_bytes(record.read_bytes().replace(b"1.51.0", b"1.50.0"))
    status, said = verified(work)
    assert status != 0, said


def release_yml_check(asset):
    """release.yml's "Verify as a host will" check of a release asset
    (its ``cosign verify-blob-attestation`` line), as the argument list
    it runs for ``asset``, its variables put in."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    job = workflow["jobs"]["sign-release"]
    (step,) = [s for s in job["steps"] if s.get("name") == "Verify as a host will"]
    text = step["run"].replace("\\\n", " ")
    # The loop over the assets, not the later check that another
    # release's identity is refused.
    (line,) = [
        line
        for line in text.splitlines()
        if line.strip().startswith("cosign verify-blob-attestation ")
    ]
    provenance = re.search(r"^\s*provenance=(\S+)$", text, re.MULTILINE).group(1)
    words = shlex.split(line.strip())
    values = {
        "${asset}.sigstore.json": f"{asset}.sigstore.json",
        "${asset}": str(asset),
        "${provenance}": provenance,
        "${identity}": f"{job['env']['SIGNER']}@refs/tags/{TAG}",
        "${OIDC_ISSUER}": job["env"]["OIDC_ISSUER"],
    }
    return [values.get(word, word) for word in words]


def test_the_call_is_the_release_workflows_own(work):
    made = call(work)
    # What release.yml runs, from the record's directory, but for the
    # paths: the updater names its files by their full paths.
    expected = release_yml_check(PurePosixPath(work) / "release.json")
    assert ["cosign", *made.argv[1:]] == expected
