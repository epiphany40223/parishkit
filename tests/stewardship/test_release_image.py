"""The release tag publishes the immutable image the runtime admits, and only then."""

import functools
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

from parishkit import schema_fingerprint
from parishkit.stewardship.deployment import DeploymentProfile
from parishkit.stewardship.runtime_topology import _image

ROOT = Path(__file__).resolve().parents[2]


def release():
    """The release workflow as CI reads it."""
    return yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())


def steps_of(job):
    """The job's named steps."""
    return {step.get("name"): step for step in job["steps"]}


def test_image_job_runs_after_validation_with_only_package_scope():
    """No image leaves the workflow before the full validation of the tagged commit."""
    definition = release()
    # PyYAML reads the bare `on:` key as the boolean true.
    assert definition[True]["push"]["tags"] == ["stewardship-v*"]
    jobs = definition["jobs"]
    job = jobs["publish-image"]
    assert job["needs"] == "validate"
    assert definition["jobs"]["validate"]["needs"] == "check-tag"
    assert job["permissions"] == {"contents": "read", "packages": "write"}
    # Signing is sign-release's alone (#3216), and the SBOM tool's job holds
    # nothing but read access to the repository.
    assert jobs["sign-release"]["permissions"] == {
        "contents": "read",
        "packages": "write",
        "id-token": "write",
        "attestations": "write",
    }
    assert jobs["describe-image"]["permissions"] == {"contents": "read"}
    assert jobs["schema-fingerprint"]["permissions"] == {"contents": "read"}
    for name, other in jobs.items():
        scopes = other.get("permissions", {})
        if name not in ("publish-image", "sign-release"):
            assert "packages" not in scopes, name
        if name != "sign-release":
            for scope in ("id-token", "attestations"):
                assert scope not in scopes, (name, scope)
    checkout = job["steps"][0]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["persist-credentials"] is False
    steps = steps_of(job)
    naming = steps["Name the image"]["run"]
    assert "tr '[:upper:]' '[:lower:]'" in naming
    assert "image=ghcr.io/${repository}/stewardship" in naming
    assert "version=${GITHUB_REF_NAME#stewardship-v}" in naming
    # An annotated tag's GITHUB_SHA may be the tag object: the commit tag is
    # the commit the tag points to, resolved as the validation job does.
    assert 'commit=$(git rev-list -n 1 "${GITHUB_REF_NAME}")' in naming
    build = steps["Build the application image"]
    assert "--file deploy/stewardship/Dockerfile" in build["run"]
    push = steps["Push the image and record its digest"]
    for step in (build, push):
        assert step["env"]["COMMIT"] == "${{ steps.name.outputs.commit }}"
        assert '"${IMAGE}:${COMMIT}"' in step["run"]
        assert "GITHUB_SHA" not in step["run"]
    login = steps["Log in to GHCR"]
    assert login["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert "--password-stdin" in login["run"]
    assert "RepoDigests" in push["run"]
    # The publish job takes the digest from the job output, never from an
    # artifact a later job could replace (#3216 review).
    assert "image-digest.txt" not in push["run"]
    assert not any(
        step.get("uses", "").startswith("actions/upload-artifact@")
        for step in release()["jobs"]["publish-image"]["steps"]
    )


def test_pushed_digest_is_smoke_tested_and_attested_before_it_is_evidence():
    """The pushed image must start and carry provenance before any release names it.

    #392 L4 and M2: the smoke run and the attestation both act on the digest
    the push step recorded, and the publish job, which turns the digest
    artifact into the GitHub Release, runs only after both.
    """
    jobs = release()["jobs"]
    job = jobs["publish-image"]
    names = [step.get("name") for step in job["steps"]]
    steps = steps_of(job)
    assert job["outputs"] == {
        "image": "${{ steps.name.outputs.image }}",
        "reference": "${{ steps.push.outputs.reference }}",
        "digest": "${{ steps.push.outputs.digest }}",
        "services": "${{ steps.services.outputs.services }}",
        "updater-sha256": "${{ steps.host-files.outputs.updater_sha256 }}",
    }
    push = steps["Push the image and record its digest"]
    assert push["id"] == "push"
    # release.sh reads the digest from this line; keep it as it was.
    assert "printf '\\nApplication image: `%s`\\n' \"${digest}\"" in push["run"]
    assert 'echo "reference=${digest}" >> "$GITHUB_OUTPUT"' in push["run"]
    assert 'echo "digest=${digest#*@}" >> "$GITHUB_OUTPUT"' in push["run"]

    smoke = steps["Smoke-test the pushed image"]
    assert smoke["env"]["REFERENCE"] == "${{ steps.push.outputs.reference }}"
    assert 0 < smoke["timeout-minutes"] <= 5
    run = smoke["run"]
    # Pulled back by digest and run as the runbook runs offline commands.
    assert 'docker pull --quiet "${REFERENCE}"' in run
    for flag in (
        "--network none",
        "--user 10001:10001",
        "--read-only",
        "--cap-drop ALL",
        "no-new-privileges:true",
    ):
        assert flag in run
    assert 'test "${reported}" = "pk-stewardship ${VERSION}"' in run
    assert "collect-static --destination /smoke-static" in run
    assert "uid=10001,gid=10001" in run
    assert "--entrypoint pg_dump" in run and '"pg_dump (PostgreSQL) 18."*' in run
    assert "IMAGE" not in run and ":${VERSION}" not in run

    order = [
        names.index("Push the image and record its digest"),
        names.index("Smoke-test the pushed image"),
        names.index("Compare the image's host files with the checkout's"),
        names.index("Ask the image which service images it pins"),
    ]
    assert order == sorted(order)

    # sign-release (#3216) signs and attests the digest publish-image pushed.
    signing = jobs["sign-release"]
    assert signing["needs"] == [
        "check-tag",
        "publish-image",
        "describe-image",
        "schema-fingerprint",
    ]
    steps = steps_of(signing)
    attest = steps["Attest the image's build provenance"]
    assert attest["uses"].startswith("actions/attest-build-provenance@")
    assert 0 < attest["timeout-minutes"] <= 10
    assert attest["with"] == {
        "subject-name": "${{ needs.publish-image.outputs.image }}",
        "subject-digest": "${{ needs.publish-image.outputs.digest }}",
        # In GitHub's store, for gh attestation verify, and in GHCR, for a
        # host's cosign (HT-R-007, #3216). release.sh reads the digest from
        # the push step's line alone, so the attestation's own reference in
        # the log cannot be taken for it.
        "push-to-registry": True,
        "create-storage-record": False,
    }
    names = [step.get("name") for step in signing["steps"]]
    order = [
        names.index("Refuse a published release"),
        names.index("Log in to GHCR"),
        names.index("Sign the image"),
        names.index("Attest the image's build provenance"),
        names.index("Attest the image's SBOM"),
        names.index("Write the release record"),
        names.index("Verify as a host will"),
        names.index("Upload the release record"),
    ]
    assert order == sorted(order)
    upload = steps["Upload the release record"]["with"]
    assert upload["overwrite"] is True


def test_release_publication_carries_the_digest_the_runtime_admits():
    """The release notes name the exact reference the deployment YAML must use."""
    definition = release()
    publish = definition["jobs"]["publish"]
    assert set(publish["needs"]) == {"validate", "publish-image", "sign-release"}
    downloaded = {
        step["with"]["name"]
        for step in publish["steps"]
        if step.get("uses", "").startswith("actions/download-artifact@")
    }
    assert downloaded == {"release-notes", "release-record"}
    step = steps_of(publish)["Publish GitHub release"]
    # No checkout in this job: gh needs the repository named explicitly.
    assert step["env"]["GH_REPO"] == "${{ github.repository }}"
    # What the artifacts must match comes from job outputs, which no job
    # running third-party code can replace (#3216 review).
    assert step["env"]["REFERENCE"] == "${{ needs.publish-image.outputs.reference }}"
    assert step["env"]["NOTES_SHA256"] == "${{ needs.validate.outputs.notes-sha256 }}"
    validate = definition["jobs"]["validate"]
    assert validate["outputs"]["notes-sha256"] == "${{ steps.notes.outputs.sha256 }}"
    generate = steps_of(validate)["Generate release notes"]
    assert generate["id"] == "notes"
    assert (
        generate["run"]
        .rstrip()
        .endswith(
            "echo \"sha256=$(sha256sum release-notes.md | cut -d ' ' -f 1)\""
            ' >> "$GITHUB_OUTPUT"'
        )
    )
    notes = step["run"]
    # Below the changelog, in the notes the draft is published with;
    # tests/test_release_please.py runs the step.
    line = "printf '\\nApplication image: `%s`\\n' \"${REFERENCE}\" >> notes.md"
    assert line in notes
    assert notes.index(line) < notes.index("--notes-file notes.md")
    # The reference the workflow prints is the one the production renderer admits.
    example = "ghcr.io/epiphany40223/parishkit/stewardship@sha256:" + "a" * 64
    assert _image(example, DeploymentProfile.PRODUCTION) == example


# The host files of the pushed image (#3473). Stands in for docker: logs each
# call, serves ARCHIVE as docker cp does, and fails the command FAIL names.
PUSHED = "ghcr.io/epiphany40223/parishkit/stewardship@sha256:" + "a" * 64
FAKE_DOCKER = """\
#!/bin/sh
echo "$*" >>"$CALLS"
if [ "$1" = "${FAIL-}" ]; then echo "daemon: no $1" >&2; exit 125; fi
case "$1" in create) echo c0ffee ;; cp) cat "$ARCHIVE" ;; esac
"""
TOP = "parishkit-stewardship"
HOST_HALF = f"{TOP}/host/stewardship-upgrade-host.sh"
PRUNE = f"{TOP}/host/stewardship-prune-images.sh"
QUERY = f"{TOP}/host/predeploy.sql"
UPDATER = f"{TOP}/host/parishkit-stewardship-update"
READ_AND_REMOVED = [
    f"create {PUSHED}",
    f"cp c0ffee:/usr/local/share/{TOP} -",
    "rm c0ffee",
]


def host_files_tool():
    """tools/ci/release_host_files.py, loaded by its path."""
    spec = importlib.util.spec_from_file_location(
        "ci_release_host_files", ROOT / "tools" / "ci" / "release_host_files.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@functools.cache
def zipapp():
    """The updater's zipapp as the step rebuilds it (#3582), which
    tests/stewardship/host/test_tools.py holds to the Dockerfile's build."""
    return host_files_tool().rebuilt()


def image_files():
    """What docker cp gives for the image as the Dockerfile builds it: each
    path's type, mode, owner, group and content."""
    tools = ROOT / "tools"
    return {
        TOP: [tarfile.DIRTYPE, 0o755, 0, 0, b""],
        f"{TOP}/host": [tarfile.DIRTYPE, 0o755, 0, 0, b""],
        QUERY: [
            tarfile.REGTYPE,
            0o444,
            0,
            0,
            (tools / "stewardship-ops/predeploy.sql").read_bytes(),
        ],
        **{
            path: [tarfile.REGTYPE, 0o555, 0, 0, (tools / Path(path).name).read_bytes()]
            for path in (PRUNE, HOST_HALF)
        },
        UPDATER: [tarfile.REGTYPE, 0o555, 0, 0, zipapp()],
    }


def check_host_files(tmp_path, files, cut=None, **env):
    """Run release.yml's step on an image holding files (its archive cut to
    that many bytes), its outputs written to tmp_path/output; return the
    result and docker's calls."""
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path, (kind, mode, uid, gid, content) in files.items():
            entry = tarfile.TarInfo(path)
            entry.type, entry.mode, entry.uid, entry.gid = kind, mode, uid, gid
            entry.size = len(content)
            if kind == tarfile.SYMTYPE:
                entry.linkname = "/etc/passwd"
            tar.addfile(entry, io.BytesIO(content))
    (tmp_path / "archive").write_bytes(archive.getvalue()[:cut])
    docker = tmp_path / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    calls = tmp_path / "calls"
    (tmp_path / "output").touch()
    step = steps_of(release()["jobs"]["publish-image"])[
        "Compare the image's host files with the checkout's"
    ]
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=ROOT,
        env={
            # Its python3 rebuilds the updater, which needs a new one (#3582).
            "PATH": f"{tmp_path}{os.pathsep}{PYTHON_PATH}",
            "GITHUB_OUTPUT": str(tmp_path / "output"),
            "CALLS": str(calls),
            "ARCHIVE": str(tmp_path / "archive"),
            "REFERENCE": PUSHED,
            **env,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    return result, calls.read_text().splitlines()


def test_the_pushed_images_host_files_are_compared_before_anything_is_signed(tmp_path):
    """The step reads the pushed digest, in the job sign-release waits for and
    by the runner's own tools: the image's container is never started."""
    jobs = release()["jobs"]
    job = jobs["publish-image"]
    step = steps_of(job)["Compare the image's host files with the checkout's"]
    assert step["env"] == {"REFERENCE": "${{ steps.push.outputs.reference }}"}
    assert 0 < step["timeout-minutes"] <= 5
    assert not {"if", "continue-on-error"} & step.keys()
    assert "continue-on-error" not in job
    assert "publish-image" in jobs["sign-release"]["needs"]
    result, calls = check_host_files(tmp_path, image_files())
    assert result.returncode == 0, result.stdout + result.stderr
    assert "::" not in result.stdout
    assert calls == READ_AND_REMOVED
    # The sha256 the release record names (#3582), of the bytes compared,
    # handed to sign-release as a job output, which no other job can change.
    sha256 = hashlib.sha256(zipapp()).hexdigest()
    assert result.stdout.rstrip().endswith(f"the updater's sha256 is {sha256}.")
    assert (tmp_path / "output").read_text() == f"updater_sha256={sha256}\n"
    assert step["id"] == "host-files"
    assert job["outputs"]["updater-sha256"] == (
        "${{ steps.host-files.outputs.updater_sha256 }}"
    )
    taken = "${{ needs.publish-image.outputs.updater-sha256 }}"
    steps = steps_of(jobs["sign-release"])
    write, verified = steps["Write the release record"], steps["Verify as a host will"]
    assert write["env"]["UPDATER_SHA256"] == verified["env"]["UPDATER_SHA256"] == taken
    for step in (write, verified):
        assert '--updater-sha256 "${UPDATER_SHA256}"' in step["run"]


def test_the_file_types_bits_in_a_mode_are_no_difference(tmp_path):
    """Older Docker daemons write them into the archive; newer ones do not."""
    files = image_files()
    for entry in files.values():
        entry[1] |= 0o040000 if entry[0] == tarfile.DIRTYPE else 0o100000
    result, _ = check_host_files(tmp_path, files)
    assert result.returncode == 0, result.stdout + result.stderr


# Each case: the path, what it becomes (None: it is missing), and what the
# check says of it.
TYPE, MODE, UID, GID, CONTENT = range(5)
FOURTH = f"{TOP}/host/x\n::set-output::y"


@pytest.mark.parametrize(
    ("path", "change", "said"),
    [
        (QUERY, None, "host/predeploy.sql is missing"),
        (HOST_HALF, {CONTENT: b"#!/bin/sh\n"}, "does not have the checkout's content"),
        (FOURTH, {TYPE: tarfile.REGTYPE}, "x\\n::set-output::y' does not belong there"),
        (PRUNE, {UID: 10001}, "is owned by 10001:0, not 0:0"),
        (PRUNE, {GID: 50}, "is owned by 0:50, not 0:0"),
        (HOST_HALF, {MODE: 0o755}, "has mode 0755, not 0555"),
        (HOST_HALF, {MODE: 0o4555}, "has mode 4555, not 0555"),
        (f"{TOP}/host", {MODE: 0o777}, "host has mode 0777, not 0755"),
        (QUERY, {TYPE: tarfile.SYMTYPE, CONTENT: b""}, "predeploy.sql is not a file"),
        # The updater's zipapp (#3582): one byte changed is not the
        # rebuild's.
        (UPDATER, None, "host/parishkit-stewardship-update is missing"),
        (
            UPDATER,
            {CONTENT: lambda found: found[:-1] + bytes([found[-1] ^ 1])},
            "does not have the content of a rebuild from the checkout",
        ),
        (UPDATER, {MODE: 0o755}, "has mode 0755, not 0555"),
    ],
)
def test_a_host_file_that_differs_stops_the_release(tmp_path, path, change, said):
    """One error names the one difference, and the container is removed."""
    files = image_files()
    if change is None:
        del files[path]
    else:
        entry = files.setdefault(path, [tarfile.REGTYPE, 0o444, 0, 0, b""])
        for field, value in change.items():
            # A function changes what is there.
            entry[field] = value(entry[field]) if callable(value) else value
    result, calls = check_host_files(tmp_path, files)
    assert result.returncode == 1
    (error,) = [line for line in result.stdout.splitlines() if line.startswith("::")]
    assert error.startswith("::error::The image's host files are not this checkout's:")
    assert error.endswith(said)
    assert calls == READ_AND_REMOVED
    # No sha256 for a record that is never to be written.
    assert (tmp_path / "output").read_text() == ""


@pytest.mark.parametrize(
    ("env", "calls_made"),
    [
        ({"FAIL": "create"}, READ_AND_REMOVED[:1]),
        ({"FAIL": "cp"}, READ_AND_REMOVED),
        ({"cut": 5000}, READ_AND_REMOVED),
        ({"cut": 0}, READ_AND_REMOVED),
    ],
)
def test_a_docker_failure_is_not_blamed_on_the_image(tmp_path, env, calls_made):
    """It stops the release too, but says to re-run the job, which does not
    spend the version, and shows docker's own message."""
    result, calls = check_host_files(tmp_path, image_files(), **env)
    assert result.returncode == 1
    assert (
        "::error::The image's host files could not be read: docker c" in result.stdout
    )
    assert "re-run this run's failed jobs" in result.stdout
    assert "Traceback" not in result.stderr
    if "FAIL" in env:
        assert f"daemon: no {env['FAIL']}" in result.stderr
    assert calls == calls_made
    assert (tmp_path / "output").read_text() == ""


def test_a_container_left_behind_does_not_stop_the_release(tmp_path):
    """The runner is thrown away, and a failed release costs its version."""
    result, calls = check_host_files(tmp_path, image_files(), FAIL="rm")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning::docker rm failed (exit 125" in result.stdout
    assert calls == READ_AND_REMOVED


def test_an_updater_that_cannot_be_rebuilt_stops_the_release_first(
    tmp_path, monkeypatch, capsys
):
    """Before the image is asked anything (#3582), and not blamed on it: a
    version the build tool refuses stands for any failed rebuild."""
    check = host_files_tool()
    version = tmp_path / "version.py"
    version.write_text('VERSION = "1.2"\n')
    monkeypatch.setattr(check, "VERSION_FILE", version)
    monkeypatch.setattr(check, "docker", lambda *a: pytest.fail(f"docker {a}"))
    assert check.main([PUSHED]) == 1
    out = capsys.readouterr().out
    assert out.startswith("::error::The updater could not be rebuilt from this")
    assert "the build tool failed (exit 2;" in out
    assert "Nothing was asked of the image." in out


def test_the_sha256_handed_on_is_the_image_copys(tmp_path, monkeypatch, capsys):
    """The record names the bytes a host takes out of the image, not the
    rebuild's (#3582): the two are only equal while the comparison holds,
    so a looser comparison must not make the record name the rebuild."""
    check = host_files_tool()
    copy = b"PK the image's copy"
    found = {check.DIRECTORY / "host" / check.UPDATER: ("file", "0:0", "0555", copy)}
    monkeypatch.setattr(check, "rebuilt", lambda: b"PK the rebuild")
    monkeypatch.setattr(check, "shipped", lambda image: found)
    monkeypatch.setattr(check, "differences", lambda found, updater: iter(()))
    output = tmp_path / "output"
    assert check.main([PUSHED, "--output", str(output)]) == 0
    sha256 = hashlib.sha256(copy).hexdigest()
    assert output.read_text() == f"updater_sha256={sha256}\n"
    assert capsys.readouterr().out.rstrip().endswith(f"sha256 is {sha256}.")


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        # An option is never taken for the image.
        ["--output"],
        [PUSHED, "x"],
        [PUSHED, "--out", "x"],
        ["--output", "x", PUSHED],
        [PUSHED] * 3,
    ],
)
def test_the_host_files_check_takes_an_image_and_an_output_file_alone(
    arguments, capsys
):
    assert host_files_tool().main(arguments) == 2
    usage = "usage: release_host_files.py IMAGE [--output FILE]"
    assert usage in capsys.readouterr().err


# The signed release (#3216; host-tooling spec, HT-R-007, "The release record"
# and "Verification"): what release.yml adds after the smoke test.
SPEC = importlib.util.spec_from_file_location(
    "ci_release_record", ROOT / "tools" / "ci" / "release_record.py"
)
record_tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(record_tool)
IMAGE = "ghcr.io/epiphany40223/parishkit/stewardship@sha256:" + "a" * 64
# The release these tests make, one minor version above the committed floor,
# and the release before it, the floor itself: the record tool holds every
# record to the floor (HT-R-015, #3517), so they follow it as it rises.
PREVIOUS = record_tool.release_tags.tag_for(record_tool.release_tags.UPGRADE_FLOOR)
_MAJOR, _MINOR, _ = record_tool.parts(record_tool.release_tags.UPGRADE_FLOOR)
TAG = f"stewardship-v{_MAJOR}.{_MINOR + 1}.0"
UPDATER_SHA256 = "f" * 64
SIGNER = "https://github.com/epiphany40223/parishkit/.github/workflows/release.yml"
PINNED = re.compile(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}")
# The installer's name in that release (#3689), and what the signing job's
# step that builds it hands to the later ones.
INSTALLER = f"parishkit-stewardship-install-{TAG.removeprefix('stewardship-v')}.pyz"
INSTALLER_NAME = "${{ steps.installer.outputs.name }}"
# The same of the one-command script (#3215).
SCRIPT = INSTALLER.replace(".pyz", ".sh")
SCRIPT_NAME = "${{ steps.script.outputs.name }}"


def sync_release():
    """Sync's release workflow, whose signing release.yml follows."""
    return yaml.safe_load((ROOT / ".github/workflows/sync-release.yml").read_text())


def test_the_signer_and_cosign_are_sync_releases_own_for_this_workflow():
    """A host stamps one identity per product: this file at the exact tag,
    with the issuer and cosign release Sync's workflow and installer use."""
    job = release()["jobs"]["sign-release"]
    sync = sync_release()["env"]
    assert job["env"] == {
        "SIGNER": SIGNER,
        "OIDC_ISSUER": sync["OIDC_ISSUER"],
        "COSIGN_VERSION": sync["COSIGN_VERSION"],
    }
    assert sync["SIGNER"].replace("sync-release.yml", "release.yml") == SIGNER
    # The repository the record admits is the one publish-image pushes to.
    naming = steps_of(release()["jobs"]["publish-image"])["Name the image"]["run"]
    assert "image=ghcr.io/${repository}/stewardship" in naming
    assert record_tool.REPOSITORY == "ghcr.io/epiphany40223/parishkit/stewardship"


def test_every_action_of_the_image_jobs_is_pinned_as_sync_release_pins_it():
    """Every action in the jobs that push, describe, sign and publish the
    release is pinned by commit, to the same commit as in sync-release.yml
    (#3216 review: a mutable tag's code would run beside the signing
    identity)."""
    pins = {}
    for job in sync_release()["jobs"].values():
        for step in job["steps"]:
            if "uses" in step:
                name, _, ref = step["uses"].partition("@")
                pins[name] = ref
    added = (
        "sigstore/cosign-installer",
        "actions/attest-build-provenance",
        "anchore/sbom-action",
        "actions/attest",
    )
    jobs = release()["jobs"]
    used = [
        step["uses"]
        for name in (
            "publish-image",
            "describe-image",
            "schema-fingerprint",
            "sign-release",
            "publish",
        )
        for step in jobs[name]["steps"]
        if "uses" in step
    ]
    for uses in used:
        assert PINNED.fullmatch(uses), uses
        name, _, ref = uses.partition("@")
        assert ref == pins[name], uses
    assert {use.partition("@")[0] for use in used} >= set(added)


def test_the_sbom_is_made_where_nothing_can_sign_and_attested_where_it_can():
    """syft, which anchore/sbom-action downloads at run time, runs only in a
    job that can read the repository and nothing more, as in
    sync-release.yml; sign-release attests the file it hands over (#3216
    review)."""
    jobs = release()["jobs"]
    for name, job in jobs.items():
        for step in job["steps"]:
            if step.get("uses", "").startswith("anchore/sbom-action@"):
                assert name == "describe-image"
                assert job["permissions"] == {"contents": "read"}
    describe = steps_of(jobs["describe-image"])
    assert jobs["describe-image"]["needs"] == "publish-image"
    reference = "${{ needs.publish-image.outputs.reference }}"
    assert describe["Pull the pushed image"]["env"]["REFERENCE"] == reference
    sbom = describe["Describe the image (SBOM)"]["with"]
    assert sbom["image"] == reference
    # The SBOM action would otherwise attach the SBOM to the draft itself.
    assert sbom["upload-release-assets"] is False
    upload = describe["Upload the SBOM"]["with"]
    assert upload["path"] == sbom["output-file"]
    assert upload["overwrite"] is True
    signing = steps_of(jobs["sign-release"])
    download = signing["Download the SBOM"]["with"]
    assert download["name"] == upload["name"]
    attest = signing["Attest the image's SBOM"]["with"]
    # Into a directory of its own: the artifact is syft's to write, so it
    # must not land beside the record's files (#3216 review).
    assert download["path"] == "${{ runner.temp }}/sbom"
    assert attest["sbom-path"] == "${{ runner.temp }}/sbom/sbom.spdx.json"
    assert sbom["output-file"].endswith("/sbom.spdx.json")
    # actions/attest itself, not the deprecated actions/attest-sbom wrapper
    # (it warns on every run and cannot turn off the storage record, which
    # needs a permission sign-release does not hold; #3384 rehearsal).
    uses = signing["Attest the image's SBOM"]["uses"]
    assert uses.partition("@")[0] == "actions/attest"
    assert attest == {
        # Named explicitly: otherwise the action guesses the subject from
        # the runner's artifact list.
        "subject-name": "${{ needs.publish-image.outputs.image }}",
        "subject-digest": "${{ needs.publish-image.outputs.digest }}",
        # sbom-path makes it an SBOM attestation, typed by the file's
        # spdxVersion, as "Verify as a host will" checks.
        "sbom-path": "${{ runner.temp }}/sbom/sbom.spdx.json",
        "push-to-registry": True,
        "create-storage-record": False,
    }


def test_the_record_names_the_service_images_the_host_half_would_ask_for():
    """The image is asked exactly as the upgrade's host half asks it (#3126),
    offline, so the record's PostgreSQL, Valkey and Caddy are what that
    image will run."""
    step = steps_of(release()["jobs"]["publish-image"])[
        "Ask the image which service images it pins"
    ]
    host = (ROOT / "tools/stewardship-upgrade-host.sh").read_text()
    (asked,) = re.findall(r"--entrypoint python \S+ -c '([^']+)'", host)
    assert f"--entrypoint python \"${{REFERENCE}}\" -c '{asked}'" in step["run"]
    for flag in (
        "--network none",
        "--read-only",
        "--cap-drop ALL",
        "--user 10001:10001",
    ):
        assert flag in step["run"]
    assert step["env"]["REFERENCE"] == "${{ steps.push.outputs.reference }}"


def test_the_service_images_reach_the_signing_job_as_the_image_said(tmp_path):
    """Asked in publish-image, where only this repository's code runs, and
    handed to sign-release as a job output, which it writes back to the file
    the record is made from (#3216 review: never asked where syft ran)."""
    jobs = release()["jobs"]
    step = steps_of(jobs["publish-image"])["Ask the image which service images it pins"]
    assert step["id"] == "services"
    answer = '{"postgres": "p", "valkey": "v", "caddy": "c"}'
    output = tmp_path / "output"
    # Stands in for docker run: what the image would print.
    fake_docker = f"docker() {{ printf '%s\\n' '{answer}'; }}\n"
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", fake_docker + step["run"]],
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "GITHUB_OUTPUT": str(output),
            "REFERENCE": IMAGE,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text() == f"services={answer}\n"
    write = steps_of(jobs["sign-release"])["Write the release record"]
    assert write["env"]["SERVICES"] == "${{ needs.publish-image.outputs.services }}"
    assert write["run"].startswith(
        'printf \'%s\\n\' "${SERVICES}" > "${RUNNER_TEMP}/service-images.json"\n'
    )
    assert '--services "${RUNNER_TEMP}/service-images.json"' in write["run"]


def test_the_record_is_written_attested_and_kept_for_the_release():
    """check-tag names the predecessor; the record and its checksums each get
    their own provenance bundle, kept beside them for the publish job."""
    jobs = release()["jobs"]
    check = jobs["check-tag"]
    assert check["outputs"]["previous"] == "${{ steps.previous.outputs.previous }}"
    previous = steps_of(check)["Name the release this one upgrades from"]
    assert "release_evidence.py previous-release" in previous["run"]
    assert '--releasing "${GITHUB_REF_NAME}"' in previous["run"]
    names = [step.get("name") for step in check["steps"]]
    # After the order check, which compares with the same release, then the
    # floor (#3517), which needs it, and before the full CI run starts.
    assert (
        names.index("Check the release order")
        < names.index("Name the release this one upgrades from")
        < names.index("Check the floor and the manual prerequisites")
        < names.index("Start a full CI run unless one covers the release")
    )
    steps = steps_of(jobs["sign-release"])
    write = steps["Write the release record"]
    assert write["env"]["PREVIOUS"] == "${{ needs.check-tag.outputs.previous }}"
    assert "release_record.py write" in write["run"]
    for name, asset in (
        ("Attest the release record's build provenance", "release.json"),
        ("Attest the schema fingerprint's build provenance", "schema-fingerprint.json"),
        ("Attest the installer's build provenance", INSTALLER_NAME),
        ("Attest the one-command script's build provenance", SCRIPT_NAME),
        ("Attest the checksums' build provenance", "SHA256SUMS"),
    ):
        step = steps[name]
        assert step["uses"].startswith("actions/attest-build-provenance@")
        assert step["with"] == {
            "subject-path": f"${{{{ runner.temp }}}}/release-record/{asset}"
        }
        bundle = f"steps.{step['id']}.outputs.bundle-path"
        keep = steps["Keep each bundle beside what it attests"]
        (variable,) = [name for name, value in keep["env"].items() if bundle in value]
        kept = asset.replace(INSTALLER_NAME, "${INSTALLER}")
        kept = kept.replace(SCRIPT_NAME, "${SCRIPT}")
        copied = f"${{RUNNER_TEMP}}/release-record/{kept}.sigstore.json"
        assert f'cp "${{{variable}}}" "{copied}"\n' in keep["run"]
    for name in ("Keep each bundle beside what it attests", "Verify as a host will"):
        assert steps[name]["env"]["INSTALLER"] == INSTALLER_NAME
        assert steps[name]["env"]["SCRIPT"] == SCRIPT_NAME
    upload = steps["Upload the release record"]["with"]
    assert upload["name"] == "release-record"
    assert upload["if-no-files-found"] == "error"
    sign = steps["Sign the image"]
    assert 'cosign sign --yes "${REFERENCE}"' in sign["run"]
    assert sign["env"]["REFERENCE"] == "${{ needs.publish-image.outputs.reference }}"


# Stands in for release_evidence.py previous-release (PREVIOUS, or a failure
# when it is unset) and for gh release view (STATE, or a failure with
# GH_ERROR, by default gh's own "release not found", when it is unset),
# recording gh's calls.
FAKE_PREVIOUS = """
python3() { [ -n "${PREVIOUS-}" ] && echo "$PREVIOUS"; }
gh() {
    echo "$*" >>"$CALLS"
    [ -z "${STATE-}" ] || { echo "$STATE"; return 0; }
    echo "${GH_ERROR:-release not found}" >&2; return 1
}
"""


@pytest.mark.parametrize(
    ("env", "named"),
    [
        (
            {
                "PREVIOUS": "stewardship-v1.50.0",
                "STATE": "draft=false prerelease=false",
            },
            True,
        ),
        # Still a draft (its run not finished, or failed): no host runs it.
        (
            {"PREVIOUS": "stewardship-v1.50.0", "STATE": "draft=true prerelease=false"},
            False,
        ),
        # Withdrawn (host-tooling spec, P-5).
        (
            {"PREVIOUS": "stewardship-v1.50.0", "STATE": "draft=false prerelease=true"},
            False,
        ),
        # Not found, which is also how a draft looks to this job's token.
        ({"PREVIOUS": "stewardship-v1.50.0"}, False),
        # GitHub failed to answer: says so, not that the number is spent.
        (
            {"PREVIOUS": "stewardship-v1.50.0", "GH_ERROR": "HTTP 502: Bad Gateway"},
            False,
        ),
        # The tool found none, or no lower version.
        ({"STATE": "draft=false prerelease=false"}, False),
    ],
)
def test_the_release_it_upgrades_from_must_be_published(tmp_path, env, named):
    """The immutable record may name only a release a host can run: check-tag
    refuses anything else before anything is built, pushed or signed
    (#3216 review)."""
    check = release()["jobs"]["check-tag"]
    step = steps_of(check)["Name the release this one upgrades from"]
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    output = tmp_path / "output"
    output.touch()
    calls = tmp_path / "calls"
    calls.touch()
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", FAKE_PREVIOUS + step["run"]],
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "CALLS": str(calls),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_REF_NAME": TAG,
            "RELEASE_COMMIT": "c" * 40,
            **env,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    if named:
        assert result.returncode == 0, result.stdout + result.stderr
        assert output.read_text() == "previous=stewardship-v1.50.0\n"
        assert calls.read_text().startswith(
            "release view stewardship-v1.50.0 --json isDraft,isPrerelease"
        )
        return
    assert result.returncode != 0
    assert output.read_text() == ""
    if "GH_ERROR" in env:
        assert "HTTP 502: Bad Gateway" in result.stdout
        assert "GitHub did not say whether stewardship-v1.50.0" in result.stdout
        assert "the number is not spent" in result.stdout
        assert "UNPUBLISHED_TAGS" not in result.stdout
    elif "PREVIOUS" in env:
        assert "is not a published release" in result.stdout
        assert "UNPUBLISHED_TAGS" in result.stdout
        if "STATE" not in env:
            assert "(missing)" in result.stdout
    else:
        # Nothing is asked of GitHub without a previous release.
        assert calls.read_text() == ""


# Stands in for gh release view: STATE, or a failure with GH_ERROR (by
# default gh's own "release not found") when STATE is unset, recording the
# calls.
FAKE_GH = """
gh() {
    echo "$*" >>"$CALLS"
    [ -z "${STATE-}" ] || { echo "$STATE"; return 0; }
    echo "${GH_ERROR:-release not found}" >&2; return 1
}
"""
# A previous release above the floor, and the release after it.
LATER = f"stewardship-v{_MAJOR}.{_MINOR + 1}.0"
AFTER_LATER = f"stewardship-v{_MAJOR}.{_MINOR + 2}.0"
PUBLISHED = "draft=false prerelease=false"
WITHDRAWN = "draft=false prerelease=true"


@pytest.mark.parametrize(
    ("tag", "env", "outcome"),
    [
        # The usual minor release, with the floor at the previous release:
        # nothing more to ask of GitHub.
        (TAG, {"PREVIOUS": PREVIOUS}, "the release before it"),
        # The floor below the previous release: it must be a release, and a
        # withdrawn one (a prerelease, P-5) counts, since hosts run it.
        (AFTER_LATER, {"PREVIOUS": LATER, "STATE": PUBLISHED}, "or later"),
        (AFTER_LATER, {"PREVIOUS": LATER, "STATE": WITHDRAWN}, "or later"),
        (AFTER_LATER, {"PREVIOUS": LATER, "STATE": "draft=true"}, "is not a release"),
        (AFTER_LATER, {"PREVIOUS": LATER}, "(missing)"),
        (
            AFTER_LATER,
            {"PREVIOUS": LATER, "GH_ERROR": "HTTP 502: Bad Gateway"},
            "the number is not spent",
        ),
        # The floor newer than the previous release.
        (TAG, {"PREVIOUS": "stewardship-v1.0.0"}, "is newer than 1.0.0"),
        # A new major version with no table in the prerequisites file.
        (
            "stewardship-v99.0.0",
            {"PREVIOUS": "stewardship-v98.0.0"},
            "[major.99] table",
        ),
    ],
)
def test_check_tag_stops_a_release_that_breaks_the_floor_rules(
    tmp_path, tag, env, outcome
):
    """With the real record tool and the committed floor and prerequisites
    file (HT-R-015, P-16; #3517): refused before anything is built, and a
    minor release over the previous release still passes. Run as GitHub
    runs a step with no shell named: bash -e, without pipefail."""
    step = steps_of(release()["jobs"]["check-tag"])[
        "Check the floor and the manual prerequisites"
    ]
    assert step["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "PREVIOUS": "${{ steps.previous.outputs.previous }}",
    }
    calls = tmp_path / "calls"
    calls.touch()
    result = subprocess.run(
        ["bash", "-e", "-c", FAKE_GH + step["run"]],
        cwd=ROOT,
        env={
            "PATH": PYTHON_PATH,
            "CALLS": str(calls),
            "GITHUB_REF_NAME": tag,
            **env,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = result.stdout + result.stderr
    assert outcome in output
    asked = calls.read_text()
    if env["PREVIOUS"] == LATER:
        # Once, about the floor.
        assert asked.count("\n") == 1
        assert asked.startswith(f"release view {PREVIOUS} --json isDraft,isPrerelease")
    else:
        # GitHub is asked only about a floor below the previous release.
        assert asked == ""
    if outcome in ("the release before it", "or later"):
        assert result.returncode == 0, output
        assert "::error::" not in output
        return
    assert result.returncode == 1
    assert "::error::" in result.stdout


# Stands in for cosign: records each call, accepts every identity but the
# other release's unless ACCEPT_WRONG, and fails a call naming FAIL_ON.
FAKE_COSIGN = """
cosign() {
    echo "$*" >>"$CALLS"
    case "$*" in *stewardship-v0.0.0*) [ -n "${ACCEPT_WRONG-}" ]; return ;; esac
    if [ -n "${FAIL_ON-}" ]; then case "$*" in *"$FAIL_ON"*) return 1 ;; esac; fi
}
"""


# The steps' python3 is this one, as the runner's is new enough and a
# developer's system Python may not be.
PYTHON_PATH = os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]])


def fingerprint_file(tmp_path):
    """A schema fingerprint of TAG's version, as the schema job hands it over."""
    path = tmp_path / "fingerprint" / "schema-fingerprint.json"
    path.parent.mkdir()
    objects = {"migrations": {"a.0001": "d" * 64}, "relations": {"t": "e" * 64}}
    document = schema_fingerprint.build(
        product="stewardship",
        release=TAG.removeprefix("stewardship-v"),
        engine="postgresql",
        engine_version="18.7",
        objects=objects,
    )
    path.write_text(schema_fingerprint.render(document))
    return path


def build_installer(tmp_path, **env):
    """Run the signing job's own step that builds the installer (#3689) into
    tmp_path; return its result and its outputs."""
    step = steps_of(release()["jobs"]["sign-release"])["Build the installer"]
    output = tmp_path / "installer-output"
    output.write_text("")
    env = {**step["env"], "GITHUB_OUTPUT": str(output), **env}
    result = run_step(tmp_path, step, cwd=ROOT, **env)
    return result, dict(line.split("=") for line in output.read_text().splitlines())


def stamp_script(tmp_path, **env):
    """Run the signing job's own step that makes the one-command script
    (#3215) for the installer in tmp_path; return its result and outputs."""
    step = steps_of(release()["jobs"]["sign-release"])["Stamp the one-command script"]
    output = tmp_path / "script-output"
    output.write_text("")
    env = {**step["env"], "GITHUB_OUTPUT": str(output), "INSTALLER": INSTALLER, **env}
    result = run_step(tmp_path, step, cwd=ROOT, **env)
    return result, dict(line.split("=") for line in output.read_text().splitlines())


def test_the_signing_job_stamps_the_one_command_script_before_it_signs(tmp_path):
    """For the installer it has just built, with its own sha256 as a job
    output for the publish job (HT-R-008, #3215)."""
    assert build_installer(tmp_path)[0].returncode == 0
    result, outputs = stamp_script(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    data = (tmp_path / SCRIPT).read_bytes()
    assert outputs == {"name": SCRIPT, "sha256": hashlib.sha256(data).hexdigest()}
    built = hashlib.sha256((tmp_path / INSTALLER).read_bytes()).hexdigest()
    assert f"installer_sha256='{built}'" in data.decode("ascii")
    jobs = release()["jobs"]
    job = jobs["sign-release"]
    step = steps_of(job)["Stamp the one-command script"]
    assert (step["id"], step["env"]["INSTALLER"]) == ("script", INSTALLER_NAME)
    names = [each.get("name") for each in job["steps"]]
    assert (
        names.index("Build the installer")
        < names.index("Stamp the one-command script")
        < names.index("Sign the image")
    )
    publish = steps_of(jobs["publish"])["Publish GitHub release"]
    assert publish["env"]["SCRIPT_SHA256"] == (
        "${{ needs.sign-release.outputs.script-sha256 }}"
    )


def test_a_script_that_is_not_made_stops_the_release(tmp_path):
    """Before anything is signed: here no installer was built (#3215)."""
    result, outputs = stamp_script(tmp_path)
    assert result.returncode == 1 and outputs == {}
    assert "::error::The one-command script could not be made" in result.stdout
    assert "Nothing was signed" in result.stdout


def test_the_signing_job_builds_the_installer_before_it_signs(tmp_path):
    """From the tagged checkout, the same bytes each time, with its sha256 as
    a job output for the publish job (#3689)."""
    built = []
    for name in ("first", "second"):
        (tmp_path / name).mkdir()
        result, outputs = build_installer(tmp_path / name)
        assert result.returncode == 0, result.stdout + result.stderr
        data = (tmp_path / name / INSTALLER).read_bytes()
        assert outputs == {
            "name": INSTALLER,
            "sha256": hashlib.sha256(data).hexdigest(),
        }
        built.append(data)
    assert built[0] == built[1]
    jobs = release()["jobs"]
    job = jobs["sign-release"]
    assert steps_of(job)["Build the installer"]["id"] == "installer"
    assert job["outputs"] == {
        "installer-sha256": "${{ steps.installer.outputs.sha256 }}",
        "script-sha256": "${{ steps.script.outputs.sha256 }}",
    }
    names = [step.get("name") for step in job["steps"]]
    assert names.index("Build the installer") < names.index("Sign the image")
    publish = steps_of(jobs["publish"])["Publish GitHub release"]
    assert publish["env"]["INSTALLER_SHA256"] == (
        "${{ needs.sign-release.outputs.installer-sha256 }}"
    )


def test_an_installer_that_does_not_build_stops_the_release(tmp_path):
    """Before anything is signed, with words that say what to do (#3689)."""
    result, outputs = build_installer(tmp_path, SOURCE_DATE_EPOCH="")
    assert result.returncode == 1 and outputs == {}
    assert "::error::The installer could not be built" in result.stdout
    assert "Nothing was signed" in result.stdout


def verify(tmp_path, **env):
    """Run the "Verify as a host will" step on a record written for IMAGE;
    return its result and cosign's calls."""
    step = steps_of(release()["jobs"]["sign-release"])["Verify as a host will"]
    assert step["working-directory"] == "${{ runner.temp }}/release-record"
    folder = tmp_path / "release-record"
    folder.mkdir()
    built, _ = build_installer(tmp_path)
    assert built.returncode == 0, built.stdout + built.stderr
    assert stamp_script(tmp_path)[0].returncode == 0
    answer = tmp_path / "service-images.json"
    answer.write_text(
        json.dumps(dict.fromkeys(record_tool.SERVICES, "caddy@sha256:" + "c" * 64))
    )
    assert (
        record_tool.main(
            [
                "write",
                "--tag",
                TAG,
                "--image",
                IMAGE,
                "--services",
                str(answer),
                "--updater-sha256",
                UPDATER_SHA256,
                "--previous",
                PREVIOUS,
                "--fingerprint",
                str(fingerprint_file(tmp_path)),
                "--installer",
                str(tmp_path / INSTALLER),
                "--script",
                str(tmp_path / SCRIPT),
                "--out",
                str(folder),
            ]
        )
        == 0
    )
    calls = tmp_path / "calls"
    calls.touch()
    result = subprocess.run(
        ["bash", "-e", "-c", FAKE_COSIGN + step["run"]],
        cwd=folder,
        env={
            "PATH": PYTHON_PATH,
            "CALLS": str(calls),
            "SIGNER": SIGNER,
            "OIDC_ISSUER": "https://token.actions.githubusercontent.com",
            "GITHUB_REF_NAME": TAG,
            "GITHUB_WORKSPACE": str(ROOT),
            "RUNNER_TEMP": str(tmp_path),
            "REFERENCE": IMAGE,
            "UPDATER_SHA256": UPDATER_SHA256,
            "INSTALLER": INSTALLER,
            "SCRIPT": SCRIPT,
            **env,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )
    return result, [shlex.split(line) for line in calls.read_text().splitlines()]


def test_the_workflow_verifies_the_release_as_a_host_will(tmp_path, capsys):
    """Step 3 then step 4 of the spec's Verification, each for the exact
    identity of this workflow at this tag, never a pattern; then the other
    release's identity, which cosign must refuse."""
    capsys.readouterr()
    result, calls = verify(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    exact = [
        "--certificate-identity",
        f"{SIGNER}@refs/tags/{TAG}",
        "--certificate-oidc-issuer",
        "https://token.actions.githubusercontent.com",
    ]
    wrong = [exact[0], f"{SIGNER}@refs/tags/stewardship-v0.0.0", *exact[2:]]
    provenance = ["--type", "https://slsa.dev/provenance/v1"]
    blob = "verify-blob-attestation"
    assert calls == [
        [
            blob,
            "--bundle",
            "SHA256SUMS.sigstore.json",
            *provenance,
            *exact,
            "SHA256SUMS",
        ],
        [
            blob,
            "--bundle",
            "release.json.sigstore.json",
            *provenance,
            *exact,
            "release.json",
        ],
        [
            blob,
            "--bundle",
            "schema-fingerprint.json.sigstore.json",
            *provenance,
            *exact,
            "schema-fingerprint.json",
        ],
        [
            blob,
            "--bundle",
            f"{INSTALLER}.sigstore.json",
            *provenance,
            *exact,
            INSTALLER,
        ],
        [
            blob,
            "--bundle",
            f"{SCRIPT}.sigstore.json",
            *provenance,
            *exact,
            SCRIPT,
        ],
        ["verify", *exact, IMAGE],
        ["verify-attestation", *provenance, *exact, IMAGE],
        [
            "verify-attestation",
            "--type",
            "https://spdx.dev/Document/v2.3",
            *exact,
            IMAGE,
        ],
        ["verify", *wrong, IMAGE],
        [
            blob,
            "--bundle",
            "release.json.sigstore.json",
            *provenance,
            *wrong,
            "release.json",
        ],
    ]
    assert not any("regexp" in word for call in calls for word in call)


@pytest.mark.parametrize(
    ("env", "calls_made", "error"),
    [
        # A bundle that does not verify: nothing of the record is read.
        ({"FAIL_ON": "release.json.sigstore.json"}, 2, None),
        # The record names another image than the one pushed.
        ({"REFERENCE": IMAGE.replace("a" * 64, "b" * 64)}, 5, "not the pushed"),
        # Or another updater than the one taken out of it (#3582).
        ({"UPDATER_SHA256": "e" * 64}, 5, "but the pushed image's updater"),
        ({"FAIL_ON": "schema-fingerprint.json.sigstore.json"}, 3, None),
        ({"FAIL_ON": f"{INSTALLER}.sigstore.json"}, 4, None),
        ({"FAIL_ON": f"{SCRIPT}.sigstore.json"}, 5, None),
        ({"FAIL_ON": "spdx"}, 8, None),
        ({"ACCEPT_WRONG": "1"}, 9, "accepted another release's identity"),
    ],
)
def test_a_failed_check_stops_the_release(tmp_path, env, calls_made, error):
    """Before the release record is uploaded, so the publish job never runs
    and no GitHub Release names the image."""
    result, calls = verify(tmp_path, **env)
    assert result.returncode != 0
    assert len(calls) == calls_made
    if error:
        assert "::error::" in result.stdout and error in result.stdout


def test_the_schema_is_proved_before_anything_is_signed():
    """The pushed digest makes the fingerprint, and the published release that
    check-tag names is upgraded to it, beside the SBOM; signing and so the
    publication wait for both (#3496; host-tooling spec, HT-R-045)."""
    jobs = release()["jobs"]
    job = jobs["schema-fingerprint"]
    assert job["needs"] == ["check-tag", "publish-image"]
    assert "if" not in job and "continue-on-error" not in job
    assert 0 < job["timeout-minutes"] <= 30
    # The identity and the cosign that sign-release signs with.
    assert job["env"] == jobs["sign-release"]["env"]
    steps = steps_of(job)
    assert [name for name, step in steps.items() if "run" in step] == [
        "Pull Docker Hub images through a mirror",
        "Make the schema fingerprint and prove the upgrade",
    ]
    prove = steps["Make the schema fingerprint and prove the upgrade"]
    assert prove["env"] == {
        "REFERENCE": "${{ needs.publish-image.outputs.reference }}",
        "PREVIOUS": "${{ needs.check-tag.outputs.previous }}",
    }
    assert (
        'release_fingerprint.py --image "${REFERENCE}" \\\n'
        '  --previous-tag "${PREVIOUS}" --out schema-fingerprint.json\n'
    ) in prove["run"]
    # No step is given a token or a secret.
    assert "github.token" not in json.dumps(job) and "secrets." not in json.dumps(job)
    assert job["outputs"] == {"sha256": "${{ steps.prove.outputs.sha256 }}"}
    assert prove["id"] == "prove"
    upload = steps["Upload the schema fingerprint"]["with"]
    assert upload["path"] == "schema-fingerprint.json"
    assert upload["overwrite"] is True
    download = steps_of(jobs["sign-release"])["Download the schema fingerprint"]
    assert download["with"] == {
        "name": upload["name"],
        "path": "${{ runner.temp }}/fingerprint",
    }


def run_step(tmp_path, step, **env):
    """Run a step's script as the runner does, in a directory of its own."""
    return subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=env.pop("cwd", tmp_path),
        env={
            "PATH": PYTHON_PATH,
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_REF_NAME": TAG,
            **env,
        },
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("same", [True, False])
def test_only_the_fingerprint_that_was_proved_is_signed(tmp_path, same):
    """It comes through the artifact service, which describe-image's
    third-party code could write to; its checksum is a job output, checked
    before anything is signed."""
    jobs = release()["jobs"]
    content = fingerprint_file(tmp_path).read_bytes()
    # The proving step's own script, with a tool that writes just the file.
    proved = tmp_path / "proved"
    proved.mkdir()
    stand_in = proved / "python3"
    stand_in.write_text('#!/bin/sh\ncp "$MADE" schema-fingerprint.json\n')
    stand_in.chmod(0o755)
    output = tmp_path / "output"
    prove = steps_of(jobs["schema-fingerprint"])[
        "Make the schema fingerprint and prove the upgrade"
    ]
    made = tmp_path / "fingerprint" / "schema-fingerprint.json"
    result = run_step(
        tmp_path,
        prove,
        cwd=proved,
        PATH=f"{proved}:{PYTHON_PATH}",
        MADE=str(made),
        GITHUB_OUTPUT=str(output),
        REFERENCE=IMAGE,
        PREVIOUS=PREVIOUS,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    sha256 = output.read_text().removeprefix("sha256=").strip()
    assert sha256 == hashlib.sha256(content).hexdigest()

    signing = jobs["sign-release"]
    names = [step.get("name") for step in signing["steps"]]
    check = "Check that the schema fingerprint is the one that was proved"
    assert (
        names.index("Download the schema fingerprint")
        < names.index(check)
        < names.index("Sign the image")
    )
    step = steps_of(signing)[check]
    assert step["env"] == {
        "FINGERPRINT_SHA256": "${{ needs.schema-fingerprint.outputs.sha256 }}"
    }
    if not same:
        made.write_bytes(content + b"\n")
    result = run_step(tmp_path, step, FINGERPRINT_SHA256=sha256)
    if not same:
        assert result.returncode == 1
        assert "is not the one the schema-fingerprint job made" in result.stdout
        assert "re-run all of this run's jobs." in result.stdout
        return
    assert result.returncode == 0, result.stdout + result.stderr
    # The same file then goes into the release.
    answer = dict.fromkeys(record_tool.SERVICES, "caddy@sha256:" + "c" * 64)
    assert build_installer(tmp_path)[0].returncode == 0
    assert stamp_script(tmp_path)[0].returncode == 0
    writing = steps_of(signing)["Write the release record"]
    assert writing["env"]["INSTALLER"] == INSTALLER_NAME
    assert writing["env"]["SCRIPT"] == SCRIPT_NAME
    result = run_step(
        tmp_path,
        writing,
        cwd=ROOT,
        INSTALLER=INSTALLER,
        SCRIPT=SCRIPT,
        REFERENCE=IMAGE,
        SERVICES=json.dumps(answer),
        UPDATER_SHA256=UPDATER_SHA256,
        PREVIOUS=PREVIOUS,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    written = tmp_path / "release-record" / "schema-fingerprint.json"
    assert written.read_bytes() == content


# Stand in for gh and curl after a release (#3689): record each call, answer
# with ASSETS (none: as for a release that is not there), and "download" the
# installer, changed if CHANGED is set, with the checksums of a whole release,
# or the one-command script (#3215), which here has the same content.
FAKE_FETCH = """
gh() {
    echo "gh $*" >>"$CALLS"
    case "$1" in
        release) [ -n "$ASSETS" ] && echo "$ASSETS" ;;
        attestation) [ "${FORGED-}" != "$3" ] ;;
    esac
}
curl() {
    echo "curl $*" >>"$CALLS"
    case "$*" in
        *.sh) printf 'the installer%s' "${CHANGED_SCRIPT-}" >"$SCRIPT"; return ;;
    esac
    printf 'the installer%s' "${CHANGED-}" >"$INSTALLER"
    printf '%s  %s\\n' "$SHA256" "$INSTALLER" "$SHA256" "$SCRIPT" >SHA256SUMS
}
"""


def install_workflow():
    """The whole-install test's workflow (#3688) and its one job."""
    path = ROOT / ".github/workflows/stewardship-install.yml"
    workflow = yaml.safe_load(path.read_text())
    return workflow, workflow["jobs"]["install"]


def fetch_published(tmp_path, tag=TAG, **env):
    """Run the step that fetches a release's installer; return its result,
    the calls it made and its outputs."""
    step = steps_of(install_workflow()[1])[
        "Fetch the installer that the release published"
    ]
    assert "${{" not in step["run"]  # a typed tag comes only as RELEASE
    calls, output = tmp_path / "calls", tmp_path / "output"
    calls.touch()
    output.touch()
    result = run_step(
        tmp_path,
        {"run": FAKE_FETCH + step["run"]},
        RELEASE=tag,
        GITHUB_REPOSITORY="o/r",
        GITHUB_OUTPUT=str(output),
        CALLS=str(calls),
        INSTALLER=INSTALLER,
        SCRIPT=SCRIPT,
        SHA256=hashlib.sha256(b"the installer").hexdigest(),
        **{"ASSETS": f"release.json\n{INSTALLER}\n{SCRIPT}", **env},
    )
    return result, calls.read_text().splitlines(), output.read_text()


def test_the_published_installer_is_fetched_and_checked_as_the_guide_says(tmp_path):
    """With the guide's own commands, quotes aside, so that neither changes
    without the other (#3689)."""
    result, calls, output = fetch_published(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"{INSTALLER}: OK" in result.stdout
    assert (tmp_path / "install.pyz").read_text() == "the installer"
    assert output == f"tag={TAG}\n"
    assert [call.split()[:2] for call in calls] == [
        ["gh", "release"],
        ["curl", "-fsSL"],
        ["gh", "attestation"],
        # Then the one-command script (#3215).
        ["curl", "-fsSL"],
        ["gh", "attestation"],
    ]
    assert f"{SCRIPT}: OK" in result.stdout
    assert (tmp_path / "install.sh").read_text() == "the installer"
    guide = (ROOT / "docs/guides/stewardship-install.md").read_text()
    version = TAG.removeprefix("stewardship-v")
    typed = [line.strip().replace("X.Y.Z", version) for line in guide.splitlines()]
    url = f"https://github.com/epiphany40223/parishkit/releases/download/{TAG}"
    assert f"U={url.replace(version, '$V')}" in typed
    assert calls[1].replace(url, "$U").replace(version, "$V") in typed
    assert calls[2] in typed
    assert calls[4] in typed
    step = steps_of(install_workflow()[1])[
        "Fetch the installer that the release published"
    ]
    lines = step["run"].splitlines()
    (check,) = {line.strip() for line in lines if "sha256sum" in line}
    assert check in typed


@pytest.mark.parametrize(
    ("env", "calls_made", "said"),
    [
        ({"tag": ""}, 0, "must have the form stewardship-vX.Y.Z"),
        ({"tag": "sync-v1.2.3"}, 0, "must have the form"),
        ({"tag": f"{TAG}-rc1"}, 0, "must have the form"),
        ({"tag": f"{TAG}\n::notice::x"}, 0, "must have the form"),
        ({"tag": "stewardship-v1.2.3$(id)"}, 0, "must have the form"),
        ({"ASSETS": ""}, 1, "no published release"),
        ({"ASSETS": "withheld"}, 1, "is a prerelease"),
        ({"ASSETS": "release.json\nSHA256SUMS"}, 1, "before releases published one"),
        ({"CHANGED": "!"}, 2, f"{INSTALLER}: FAILED"),
        ({"FORGED": INSTALLER}, 3, f"{INSTALLER}: OK"),
    ],
)
def test_no_other_installer_is_tested(tmp_path, env, calls_made, said):
    """A tag of another form reaches no command and is not repeated; every
    other failure leaves nothing for the later steps."""
    result, calls, output = fetch_published(tmp_path, **env)
    assert result.returncode != 0 and output == ""
    assert said in result.stdout and "::notice::" not in result.stdout
    assert len(calls) == calls_made
    assert not (tmp_path / "install.pyz").exists()


def test_a_release_without_a_script_is_tested_without_one(tmp_path):
    """One from before #3215: its installer alone, and the log says so."""
    result, calls, output = fetch_published(tmp_path, ASSETS=f"x\n{INSTALLER}")
    assert result.returncode == 0 and output == f"tag={TAG}\n"
    assert len(calls) == 3 and "::notice::" in result.stdout
    assert not (tmp_path / "install.sh").exists()


@pytest.mark.parametrize(
    ("env", "calls_made"), [({"CHANGED_SCRIPT": "!"}, 4), ({"FORGED": SCRIPT}, 5)]
)
def test_a_changed_script_is_not_tested(tmp_path, env, calls_made):
    """Its checksum, then who made it; the step fails, so no other one runs."""
    result, calls, _ = fetch_published(tmp_path, **env)
    assert result.returncode != 0 and len(calls) == calls_made
    assert not (tmp_path / "install.sh").exists()


# Stand in for gh with the newest release's files, and for its python3.
FAKE_NEWEST = """
gh() {
    case "$2" in
        view) echo "$ASSETS" ;;
        download) mkdir -p "$7" && printf 'the installer' >"$7/$5" ;;
    esac
}
"""


def test_a_branchs_script_is_stamped_for_the_newest_release(tmp_path):
    """And for the installer that release published, which is signed (#3215);
    for a release without one, none is made."""
    step = steps_of(install_workflow()[1])[
        "Stamp the one-command script for the newest release"
    ]
    assert step["if"] == "${{ steps.published.outcome == 'skipped' }}"
    run = step["run"].replace("/usr/bin/python3", shlex.quote(sys.executable))
    for assets, made in (("release.json", False), (f"x\n{INSTALLER}", True)):
        result = run_step(
            tmp_path,
            {"run": FAKE_NEWEST + run},
            cwd=ROOT,
            PYTHONPATH="src",
            TAG=TAG,
            ASSETS=assets,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert (tmp_path / "install.sh").exists() == made
        assert ("::notice::" in result.stdout) != made
    text = (tmp_path / "install.sh").read_text()
    built = hashlib.sha256(b"the installer").hexdigest()
    assert f"installer_sha256='{built}'" in text and f"/{TAG}/" in text


def test_the_end_of_a_release_starts_the_whole_install_test():
    """GitHub starts nothing for a release that its own token published, so
    the end of release.yml's run does (#3689): a successful one that a push
    started. It has read-only rights, and runs the release's own cases. The
    event, not the name, chooses the published file, so that a lost name
    fails instead of testing a branch's installer."""
    workflow, job = install_workflow()
    after = workflow[True]["workflow_run"]
    assert after == {"workflows": [release()["name"]], "types": ["completed"]}
    names = [
        yaml.safe_load(path.read_text())["name"]
        for path in (ROOT / ".github/workflows").glob("*.yml")
    ]
    assert names.count(release()["name"]) == 1
    assert list(release()[True]) == ["push"]
    for fact in ("event == 'push'", "conclusion == 'success'"):
        assert f"github.event.workflow_run.{fact}" in job["if"]
    assert set(workflow["permissions"].values()) == {"read"}
    assert "permissions" not in job
    steps = steps_of(job)
    fetch = steps["Fetch the installer that the release published"]
    build = steps["Build the installer for the newest release"]
    assert (fetch["if"], build["if"]) == (
        "${{ github.event_name == 'workflow_run' || inputs.tag }}",
        "${{ steps.published.outcome == 'skipped' }}",
    )
    name = "${{ inputs.tag || github.event.workflow_run.head_branch }}"
    assert fetch["env"]["RELEASE"] == name
    order = list(steps)
    checkout = "Check out repository"
    assert order.index(fetch["name"]) < order.index(checkout)
    assert "steps.published.outputs.tag" in steps[checkout]["with"]["ref"]
