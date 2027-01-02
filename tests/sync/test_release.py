"""Sync's release (#2209): sync-release.yml, deploy/sync/release_check.py and
Sync's tag prefix.

The workflow cannot run here, so these tests pin what Stewardship and the
deployment spec require of it: separate from release.yml, a dry-run that
holds no publishing permission, publishing gated on a protected
environment, actions pinned by SHA,
only Sync image names built, pushed, signed or attested, the exact-identity
verification the installer runs, and GitHub Releases never marked Latest.
The release checks themselves run against fakes. Sync's run collects this
file (tests/sync), so a change to deploy/sync runs it.
"""

import datetime
import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "sync-release.yml"
SHA_PIN = re.compile(r"^[\w.-]+/[\w.-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+$")


def load(name, path):
    """A standalone script, loaded by its path."""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load("sync_release_check", ROOT / "deploy" / "sync" / "release_check.py")
tags = load("sync_release_tags", ROOT / "tools" / "release_tags.py")


@pytest.fixture(scope="module")
def workflow():
    """The parsed workflow (PyYAML reads the bare ``on:`` key as True)."""
    return yaml.safe_load(WORKFLOW.read_text())


def steps(job):
    """A job's steps by name."""
    return {step.get("name"): step for step in job["steps"]}


def test_releases_run_on_sync_tags_and_a_dispatch(workflow):
    """Only sync-v* tags release; a dispatch is a dry run by default."""
    on = workflow[True]
    assert on["push"] == {"tags": [f"{tags.SYNC_TAG_PREFIX}*"]}
    mode = on["workflow_dispatch"]["inputs"]["mode"]
    assert mode["options"] == ["dry-run", "rehearsal"]
    assert mode["default"] == "dry-run"
    assert workflow["concurrency"]["cancel-in-progress"] is False
    # bash (not the implicit bash -e) so every step's pipes use pipefail.
    assert workflow["defaults"] == {"run": {"shell": "bash"}}
    for job in workflow["jobs"].values():
        assert "defaults" not in job
        assert all("shell" not in step for step in job["steps"])


def test_each_job_has_only_the_permissions_it_needs(workflow):
    """Nothing by default. Only publish and sign can write packages, only sign
    can sign or attest, and only release can write contents; the jobs a dry
    run reaches hold none of these."""
    assert workflow["permissions"] == {}
    jobs = workflow["jobs"]
    assert list(jobs) == [
        *("validate", "build", "publish-gate", "publish", "sign", "release")
    ]
    assert jobs["validate"]["permissions"] == {"actions": "read", "contents": "read"}
    assert jobs["build"]["permissions"] == {"contents": "read"}
    assert jobs["publish-gate"]["permissions"] == {"actions": "read"}
    assert jobs["publish"]["permissions"] == {
        "contents": "read",
        "packages": "write",
    }
    assert jobs["sign"]["permissions"] == {
        "contents": "read",
        "packages": "write",
        "id-token": "write",
        "attestations": "write",
    }
    assert jobs["release"]["permissions"] == {"contents": "write"}
    for name, job in jobs.items():
        assert 0 < job["timeout-minutes"] <= 210, name


def test_a_dry_run_never_publishes(workflow):
    """publish runs for a sync-v tag push or a rehearsal on main, each only
    once its gate passed; sign for the same two, once publish passed; release
    for a tag push only, once sign passed. Each says !cancelled() and names
    each result that must have passed, so none depends on how a skip in the
    job graph propagates."""
    jobs = workflow["jobs"]
    tag = "github.event_name == 'push' && startsWith(github.ref, 'refs/tags/sync-v')"
    rehearsal = (
        "github.event_name == 'workflow_dispatch' && inputs.mode == 'rehearsal' && "
        "github.ref == 'refs/heads/main'"
    )
    publish = " ".join(jobs["publish"]["if"].split())
    assert publish.startswith(
        "${{ !cancelled() && needs.validate.result == 'success' && "
        "needs.build.result == 'success' && "
        "needs.publish-gate.result == 'success' && "
    )
    assert tag in publish and rehearsal in publish
    assert "dry-run" not in publish
    sign = " ".join(jobs["sign"]["if"].split())
    assert sign == publish.replace("needs.publish-gate.", "needs.publish.")
    assert jobs["sign"]["needs"] == ["validate", "build", "publish"]
    release = " ".join(jobs["release"]["if"].split())
    assert release == (
        "${{ !cancelled() && needs.validate.result == 'success' && "
        "needs.publish.result == 'success' && "
        f"needs.sign.result == 'success' && {tag} }}}}"
    )
    assert jobs["release"]["needs"] == ["validate", "publish", "sign"]
    gate = " ".join(jobs["publish-gate"]["if"].split())
    assert tag in gate and rehearsal in gate


def test_publishing_waits_for_a_protected_environment(workflow):
    """A release needs the sync-release environment's approval and a
    rehearsal the sync-rehearsal environment's; the gate refuses, failing
    closed, when the one publish will use is missing or has no required
    reviewer (GitHub would otherwise create it unprotected)."""
    jobs = workflow["jobs"]
    chosen = "${{ github.event_name == 'push' && 'sync-release' || 'sync-rehearsal' }}"
    assert jobs["publish"]["environment"] == {"name": chosen}
    # One approval: sign can't start without publish.
    assert [name for name in jobs if "environment" in jobs[name]] == ["publish"]
    assert "publish" in jobs["sign"]["needs"]
    gate = jobs["publish-gate"]
    assert "publish-gate" in jobs["publish"]["needs"]
    (step,) = gate["steps"]
    assert step["env"]["ENVIRONMENT"] == chosen
    script = step["run"]
    assert 'environments/${ENVIRONMENT}"' in script
    assert 'select(.type == "required_reviewers")' in script
    assert "exit 1" in script and "timeout 60 gh api" in script
    what = steps(jobs["validate"])["Identify the release"]["run"]
    assert "A rehearsal runs on main only" in what


def test_every_action_is_pinned_by_commit(workflow):
    """Each uses: names a full commit SHA and the release it came from."""
    text = WORKFLOW.read_text()
    uses = re.findall(r"uses: (\S+(?: # \S+)?)", text)
    assert uses
    for use in uses:
        assert SHA_PIN.match(use), use


def test_only_sync_image_names_are_built_pushed_signed_or_attested(workflow):
    """The push targets come from SYNC_IMAGE and SYNC_REHEARSAL_IMAGE alone,
    and no reference the workflow builds, pushes, signs or attests names
    Stewardship."""
    env = workflow["env"]
    assert env["SYNC_IMAGE"] == "ghcr.io/epiphany40223/parishkit-sync"
    assert env["SYNC_REHEARSAL_IMAGE"] == (
        "ghcr.io/epiphany40223/parishkit-sync-rehearsal"
    )
    text = WORKFLOW.read_text()
    # ghcr.io appears only in those two names and the registry logins.
    for line in text.splitlines():
        if "ghcr.io" in line:
            assert "SYNC_" in line or "login ghcr.io" in line, line
    # Every line that names an image to build, tag, push, scan, sign or
    # attest leaves Stewardship out.
    image_lines = re.compile(
        r"docker (?:build|tag|push|save|pull)|podman pull|grype |cosign |"
        r"subject-name|image:|IMAGE:|REFERENCE:|--tag"
    )
    for line in text.splitlines():
        if image_lines.search(line):
            assert "stewardship" not in line.lower(), line
    name = steps(workflow["jobs"]["publish"])["Name the image"]["run"]
    assert 'image="${SYNC_IMAGE}"' in name
    assert 'image="${SYNC_REHEARSAL_IMAGE}"' in name


def test_release_yml_is_untouched_by_sync():
    """Stewardship's release workflow publishes nothing of Sync's."""
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert "parishkit-sync" not in text and "sync-v" not in text


def test_every_github_release_is_not_marked_latest(workflow):
    """Latest stays Stewardship's: the one call that publishes the draft
    passes --latest=false (tests/test_release_please.py runs the step)."""
    script = steps(workflow["jobs"]["release"])["Publish the GitHub Release"]["run"]
    (call,) = re.findall(r"gh release (?:create|edit)(?:.*\\\n)*.*", script)
    assert "--draft=false --latest=false" in call


def test_the_release_validates_tag_version_and_evidence(workflow):
    """A sync-v tag equal to version.py's VERSION on main; locks
    that match CI's; Sync's full-CI evidence through release_evidence.py
    wait; and the re-checks release.yml runs when the evidence tree
    differs."""
    validate = steps(workflow["jobs"]["validate"])
    what = validate["Identify the release"]["run"]
    # A tag moved after the push must not have later jobs ship other files.
    assert 'test "${commit}" != "${GITHUB_SHA}"' in what
    assert 'test "$(git rev-parse HEAD)" != "${GITHUB_SHA}"' in what
    assert '"${prefix}${version}"' in what and "SYNC_TAG_PREFIX" in what
    # version.py held 0.1.0 before any release, so the manifest must agree.
    assert '.release-please-manifest.json"))["src/parishkit"]' in what
    assert 'test "${released}" != "${version}"' in what
    assert "merge-base --is-ancestor" in what
    assert validate["Require Sync's locks to match what CI installed"]["run"] == (
        "python deploy/sync/release_check.py locks"
    )
    evidence = validate["Require Sync's full CI evidence"]
    assert "release_evidence.py wait" in evidence["run"]
    assert "--product sync" in evidence["run"]
    assert evidence["timeout-minutes"] == 95
    recheck = validate["Re-check the tree for another product's changes"]["run"]
    assert "--product sync" in recheck


def test_the_built_image_is_gated_described_and_smoke_tested(workflow):
    """The build job scans both images with the security scan's grype and
    refuses unaccepted findings, writes the SBOM, and smoke-tests under
    Podman, before the publish job pushes those exact bytes."""
    scan = yaml.safe_load((ROOT / ".github/workflows/security-scan.yml").read_text())
    for key in ("GRYPE_VERSION", "GRYPE_SHA256"):
        assert workflow["env"][key] == scan["env"][key]
    build = steps(workflow["jobs"]["build"])
    gate = build["Refuse fixable High or Critical findings"]["run"]
    assert "release_check.py scan --image sync" in gate
    assert "release_check.py scan --image caddy" in gate
    assert gate.count("--only-fixed --output json") == 2
    # Every grype scan reads Sync's configuration, which ignores nothing, so
    # no .grype.yaml in the checkout root accepts a risk for Sync.
    scans = [
        line.strip()
        for line in WORKFLOW.read_text().splitlines()
        if line.strip().startswith("grype ") and line.strip() != "grype db update"
    ]
    assert len(scans) == 2
    for scan in scans:
        assert scan.split()[2:4] == ["--config", "deploy/sync/grype.yaml"]
    grype_config = yaml.safe_load((ROOT / "deploy/sync/grype.yaml").read_text())
    assert grype_config == {"ignore": []}
    smoke = build["Smoke-test the built image under Podman"]
    assert smoke["env"]["SYNC_IMAGE_RUNTIME"] == "podman"
    assert 'deploy/sync/smoke.sh "${IMAGE}" "${VERSION}"' in smoke["run"]
    names = list(build)
    assert names.index("Refuse fixable High or Critical findings") < names.index(
        "Upload the image"
    )


def test_the_pushed_image_is_smoked_from_the_registry_by_digest(workflow):
    """The release smoke test pulls the pushed digest into Podman (never a
    saved copy), checks it is the built image, and runs smoke.sh on it,
    before anything is signed."""
    publish = steps(workflow["jobs"]["publish"])
    smoke = publish["Smoke-test the pushed image, pulled by digest under Podman"]
    assert 'podman pull --quiet "${REFERENCE}"' in smoke["run"]
    assert "podman load" not in smoke["run"]
    assert 'deploy/sync/smoke.sh "${REFERENCE}" "${VERSION}"' in smoke["run"]
    assert smoke["env"]["SYNC_IMAGE_RUNTIME"] == "podman"
    # Another job signs, once this one passed.
    assert "cosign" not in str(workflow["jobs"]["publish"])


def test_signing_and_attestations_go_to_the_registry_and_are_verified(workflow):
    """Keyless signature, provenance and SBOM attestations pushed to the
    registry, then verified with the exact identity (never a regexp), and
    another release's identity refused."""
    sign = steps(workflow["jobs"]["sign"])
    for name in ("Attest the image's build provenance", "Attest the image's SBOM"):
        given = sign[name]["with"]
        assert given["push-to-registry"] is True
        # It needs a permission that the job doesn't have.
        assert given["create-storage-record"] is False
    assert sign["Sign the image"]["run"] == 'cosign sign --yes "${REFERENCE}"'
    verify = sign["Verify as the installer will"]["run"]
    assert "regexp" not in WORKFLOW.read_text()
    # The image's signature and two attestations, and each file's own.
    assert verify.count('--certificate-identity "${identity}"') == 4
    assert "https://slsa.dev/provenance/v1" in verify
    assert "https://spdx.dev/Document/v2.3" in verify
    assert verify.count('--certificate-identity "${wrong}"') == 2
    env = workflow["env"]
    assert env["SIGNER"] == (
        "https://github.com/epiphany40223/parishkit/.github/workflows/sync-release.yml"
    )
    assert env["OIDC_ISSUER"] == "https://token.actions.githubusercontent.com"
    assert 'identity="${SIGNER}@refs/tags/${GITHUB_REF_NAME}"' in verify
    assert 'identity="${SIGNER}@refs/heads/main"' in verify


def test_nothing_of_the_image_runs_where_it_is_signed(workflow):
    """The sign job has the signing identity. It runs cosign, GitHub's actions and
    this commit's own tools; it never has the image, and starts no container."""
    sign = workflow["jobs"]["sign"]
    used = {step["uses"].partition("@")[0] for step in sign["steps"] if "uses" in step}
    assert used == {
        "actions/checkout",
        "actions/download-artifact",
        "actions/upload-artifact",
        "sigstore/cosign-installer",
        "actions/attest-build-provenance",
        "actions/attest",
    }
    (loaded,) = [
        step["with"]["name"]
        for step in sign["steps"]
        if "download-artifact" in step.get("uses", "")
    ]
    assert loaded == "sync-sbom"
    script = "\n".join(step.get("run", "") for step in sign["steps"])
    assert "podman" not in script and "smoke.sh" not in script
    assert set(re.findall(r"\bdocker (\S+(?: inspect)?)", script)) == {
        "login",
        "manifest inspect",
    }
    assert set(re.findall(r"\bpython3? (\S+)", script)) == {
        "deploy/sync/release_assets.py",
        '"${GITHUB_WORKSPACE}/tools/ci/release_record.py"',
    }
    assert "pip" not in script and "curl" not in script
    # Nor does any other job sign.
    for name, job in workflow["jobs"].items():
        assert name == "sign" or not re.search(r"cosign (?:sign|attest)", str(job))
        assert name == "sign" or "actions/attest" not in str(job)


def test_what_goes_from_job_to_job_is_compared_with_an_output(workflow):
    """An artifact could be replaced, a job's output can't: the image by its ID, the
    SBOM and each file of the release by its sha256, each before it is used."""
    jobs = workflow["jobs"]
    publish, sign, last = (steps(jobs[name]) for name in ("publish", "sign", "release"))
    downloads = {
        (name, step["with"]["name"])
        for name, job in jobs.items()
        for step in job["steps"]
        if "download-artifact" in step.get("uses", "")
    }
    assert downloads == {
        ("publish", "sync-image"),
        ("sign", "sync-sbom"),
        ("release", "release-record"),
    }
    built = "${{ needs.build.outputs.image_id }}"
    for name in (
        "Load the built image",
        "Compare the pushed image with the commit",
        "Smoke-test the pushed image, pulled by digest under Podman",
    ):
        assert publish[name]["env"]["IMAGE_ID"] == built
        assert re.search(r'test "\$\(.*\)" = "\$\{IMAGE_ID', publish[name]["run"])
    names = list(publish)
    assert names.index("Load the built image") < names.index(
        "Push the image and record its digest"
    )
    sbom = sign["Check that the SBOM is the one the build job made"]
    assert sbom["env"] == {"SBOM_SHA256": "${{ needs.build.outputs.sbom }}"}
    assert sbom["run"] == (
        'echo "${SBOM_SHA256}  ${RUNNER_TEMP}/sbom/sbom.spdx.json" '
        "| sha256sum --check --strict"
    )
    made = sign["Make the release's files"]
    assert made["env"]["INSTALLER"] == "${{ needs.build.outputs.installer }}"
    assert made["env"]["SCRIPT"] == "${{ needs.build.outputs.script }}"
    assert "sha256sum --check --strict" in made["run"]
    names = list(sign)
    signed = names.index("Sign the image")
    assert names.index("Check that the SBOM is the one the build job made") < signed
    assert names.index("Make the release's files") < signed
    files = last["Publish the GitHub Release"]
    assert files["env"]["FILES"] == "${{ needs.sign.outputs.files }}"
    check_files = files["run"].index('test "${found}" != "${FILES}"')
    assert check_files < files["run"].index("gh release upload")


def test_the_image_is_compared_with_the_commit_before_it_is_signed(workflow):
    """Once as it was built, and once as the registry gives it back; the record names
    the updater of that one."""
    jobs = workflow["jobs"]
    for job, step, image in (
        ("build", "Compare the image with the commit", "IMAGE_ID"),
        ("publish", "Compare the pushed image with the commit", "REFERENCE"),
    ):
        found = steps(jobs[job])[step]
        assert f'release_check.py image "${{{image}}}"' in found["run"]
        assert '--commit "${COMMIT}"' in found["run"]
        assert found["env"]["COMMIT"] == "${{ needs.validate.outputs.commit }}"
    compared = steps(jobs["publish"])["Compare the pushed image with the commit"]["run"]
    assert 'docker pull --quiet "${REFERENCE}"' in compared
    made = steps(jobs["sign"])["Make the release's files"]["env"]
    assert made["UPDATER_SHA256"] == "${{ needs.publish.outputs.updater_sha256 }}"
    assert made["DIGEST"] == "${{ needs.publish.outputs.digest }}"


def test_a_dry_run_makes_the_releases_files_too(workflow):
    """A fault in them then stops it, and a release before anything is pushed."""
    trial = steps(workflow["jobs"]["build"])["Make the release's files for a trial"]
    real = steps(workflow["jobs"]["sign"])["Make the release's files"]
    for step in (trial, real):
        assert "deploy/sync/release_assets.py --version" in step["run"]
        assert step["env"]["PREVIOUS"] == "${{ needs.validate.outputs.previous }}"
        assert "bash -n" in step["run"]


def test_the_files_are_made_and_the_updater_built_as_the_workflow_does(tmp_path):
    """The scripts run this checkout's build tool as a program; what they make,
    tests/sync/host/test_release_assets.py reads with Sync's own tools."""
    assets = load("sync_release_assets", ROOT / "deploy/sync/release_assets.py")
    updater = hashlib.sha256(check.built(check.UPDATER, "0.1.0")).hexdigest()
    options = ["--version", "0.1.0", "--updater-sha256", updater, "--previous", "none"]
    options += ["--image", f"ghcr.io/epiphany40223/parishkit-sync@sha256:{'a' * 64}"]
    assert assets.main([*options, "--out", str(tmp_path / "out")]) == 0
    assert len(list((tmp_path / "out").iterdir())) == 4
    wrong = ["--version", "one", *options[2:], "--out", str(tmp_path / "other")]
    assert assets.main(wrong) == 1
    assert assets.EPOCH == check.EPOCH
    dockerfile = (ROOT / "deploy/sync/Dockerfile").read_text()
    assert f"SOURCE_DATE_EPOCH={check.EPOCH} " in dockerfile


def test_a_published_release_is_never_made_again(workflow):
    """A re-run of all jobs would else put another image under the same version,
    signed as the first. So each job that could asks first, and only for a tag: a dry
    run of main has the version of its last release."""
    for name in ("validate", "publish", "sign"):
        first, second = workflow["jobs"][name]["steps"][:2]
        assert first["uses"].startswith("actions/checkout@")
        assert second["run"] == "tools/ci/release-unpublished.sh", name
        assert second["if"] == "${{ github.event_name == 'push' }}"
        assert second["env"] == {"GH_TOKEN": "${{ github.token }}"}


def test_what_a_later_job_needs_is_kept_as_long_as_a_run_can_live(workflow):
    """An approval may take 30 days, and a run 35."""
    kept = [
        step["with"]
        for job in workflow["jobs"].values()
        for step in job["steps"]
        if "upload-artifact" in step.get("uses", "")
    ]
    assert len(kept) == 3
    for each in kept:
        assert each["retention-days"] == 35 and each["overwrite"] is True


def test_a_release_that_nobody_can_pull_is_not_published(workflow):
    """GitHub may make a new package private. That job asks without a login."""
    job = workflow["jobs"]["release"]
    first = job["steps"][0]
    assert "docker manifest inspect" in first["run"] and "exit 1" in first["run"]
    assert "docker login" not in str(job)


# ---------------------------------------------------------------------------
# Sync's tag prefix (tools/release_tags.py).


def test_stewardships_release_tools_ignore_sync_tags():
    """A sync-v tag is never a Stewardship release: not matched, not ranked,
    and not in the globs Stewardship's tools list tags with."""
    assert tags.SYNC_TAG_PREFIX == "sync-v"
    assert tags.SYNC_TAG_PREFIX not in tags.PREFIXES
    assert tags.tag_version("sync-v1.2.3") is None
    assert tags.newest_first(["sync-v9.0.0", "stewardship-v1.2.3"]) == [
        "stewardship-v1.2.3"
    ]
    assert not any(glob.startswith("sync") for glob in tags.GLOBS)


# ---------------------------------------------------------------------------
# deploy/sync/release_check.py locks.


def lock_tree(tmp_path, sync, build="hatchling==1.27.0\n", ci="", ci_build=None):
    """A checkout with requirements.txt's -c line and the four locks."""
    (tmp_path / "requirements").mkdir()
    (tmp_path / "requirements.txt").write_text("-c requirements/ci.txt\n-e .\n")
    header = (
        "#    uv pip compile pyproject.toml --extra sync -o requirements/sync.txt\n"
    )
    (tmp_path / check.SYNC_LOCK).write_text(header + sync)
    (tmp_path / check.SYNC_BUILD_LOCK).write_text(build)
    (tmp_path / "requirements/ci.txt").write_text(ci)
    (tmp_path / check.BUILD_CONSTRAINT).write_text(
        build if ci_build is None else ci_build
    )
    return tmp_path


def test_locks_follow_requirements_txts_constraint(tmp_path, capsys):
    """Equal pins pass, read from the lock the -c line names (#2494 moved
    it to requirements/dev.txt), with PEP 503 names and marker or hash suffixes."""
    sync = "Django==5.2.8 \\\n    --hash=sha256:aa\n"
    sync += "zope.interface==7.0 ; os_name == 'nt'\n"
    ci = "django==5.2.8\nzope-interface==7.0\nother==1.0\n"
    assert check.check_locks(lock_tree(tmp_path, sync, ci=ci)) == 0
    assert "matches requirements/ci.txt" in capsys.readouterr().err


def test_a_drifted_lock_is_refused_with_the_regenerate_command(tmp_path, capsys):
    """A version CI did not install refuses the release and names the
    command in the lock's header."""
    root = lock_tree(tmp_path, "django==5.2.9\n", ci="django==5.2.8\n")
    assert check.check_locks(root) == 1
    err = capsys.readouterr().err
    assert "django 5.2.9 but requirements/ci.txt pins 5.2.8" in err
    assert (
        "regenerate requirements/sync.txt with: uv pip compile pyproject.toml "
        "--extra sync -o requirements/sync.txt"
    ) in err


def test_a_package_missing_from_cis_lock_is_refused(tmp_path, capsys):
    """A Sync-only package CI never installed is refused too."""
    root = lock_tree(tmp_path, "django==5.2.8\nnew==1.0\n", ci="django==5.2.8\n")
    assert check.check_locks(root) == 1
    assert "new is not in requirements/ci.txt" in capsys.readouterr().err


def test_the_build_lock_is_checked_against_cis_build_lock(tmp_path, capsys):
    """sync-build.txt is held to BUILD_CONSTRAINT the same way."""
    root = lock_tree(
        tmp_path, "", build="hatchling==1.28.0\n", ci_build="hatchling==1.27.0\n"
    )
    assert check.check_locks(root) == 1
    assert "hatchling 1.28.0 but" in capsys.readouterr().err


def test_a_package_ci_pins_under_several_markers_must_match_exactly(tmp_path, capsys):
    """Where CI's lock pins a package once per marker, the version CI
    installed depends on the marker, so Sync's pin must be one of CI's
    (version, marker) pairs: a version CI pinned only for another platform
    is refused. A package CI pins once needs only the same version."""
    ci = "a==1 ; sys_platform == 'win32'\na==2 ; sys_platform != 'win32'\nb==3\n"
    sync = "a==1 ; sys_platform != 'win32' \\\n    --hash=sha256:aa\n"
    assert check.check_locks(lock_tree(tmp_path, sync, ci=ci)) == 1
    err = capsys.readouterr().err
    assert "a 1 ; sys_platform != 'win32' but requirements/ci.txt pins" in err
    other = tmp_path / "other"
    other.mkdir()
    sync = "a==2 ;  sys_platform != 'win32' \\\nb==3 ; os_name == 'posix'\n"
    assert check.check_locks(lock_tree(other, sync, ci=ci)) == 0


def test_requirements_txt_must_name_one_constraint(tmp_path, capsys):
    """No -c line (or two) is a refusal, not a guess."""
    root = lock_tree(tmp_path, "")
    (root / "requirements.txt").write_text("-e .\n")
    assert check.check_locks(root) == 1
    assert "exactly one -c lock" in capsys.readouterr().err


def test_the_committed_locks_are_readable():
    """requirements.txt names one -c lock, and every lock the check reads
    pins packages. Whether they agree is the release's question, not a pull
    request's: Stewardship's lock may move first (a CVE bump)."""
    constraint = check.ci_constraint(ROOT)
    assert constraint is not None
    for lock in (check.SYNC_LOCK, check.SYNC_BUILD_LOCK, constraint):
        assert check.pins((ROOT / lock).read_text())
    assert check.pins((ROOT / check.BUILD_CONSTRAINT).read_text())


# ---------------------------------------------------------------------------
# deploy/sync/release_check.py scan.

TODAY = datetime.date(2026, 12, 1)


def finding(vid, package, severity="High", state="fixed"):
    """One grype JSON match."""
    return {
        "vulnerability": {
            "id": vid,
            "severity": severity,
            "fix": {"state": state, "versions": ["9.9"]},
        },
        "artifact": {"name": package, "version": "1.0"},
    }


def scan(tmp_path, matches, accepted, image="caddy"):
    """check_scan over a fake report and acceptance file."""
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"matches": matches}))
    entries = tmp_path / "accepted.json"
    entries.write_text(json.dumps({"accepted": accepted}))
    return check.check_scan(image, report, entries, TODAY)


def accept(**changes):
    """A valid acceptance entry, with changes."""
    entry = {
        "image": "caddy",
        "vulnerability": "CVE-1",
        "package": "zlib",
        "version": "1.0",
        "accepted_on": "2026-12-01",
        "review_by": "2027-01-31",
        "reason": "no fixed Caddy image yet; tracked in #2450",
    }
    return {**entry, **changes}


def test_an_unaccepted_fixable_finding_refuses_the_release(tmp_path, capsys):
    """Each fixable High or Critical finding is named; any one refuses."""
    matches = [finding("CVE-1", "zlib", "Critical"), finding("GO-2", "x/net")]
    assert scan(tmp_path, matches, []) == 1
    err = capsys.readouterr().err
    assert "refused: caddy: zlib 1.0 CVE-1 Critical (fixed in 9.9)" in err
    assert "refused: caddy: x/net 1.0 GO-2 High" in err
    assert "2 unaccepted finding(s) in the caddy image" in err


def test_lower_severities_and_unfixed_findings_pass(tmp_path):
    """Only fixed High and Critical findings are gated, as the weekly scan."""
    matches = [finding("A", "a", "Medium"), finding("B", "b", "Critical", "not-fixed")]
    assert scan(tmp_path, matches, []) == 0


def test_a_dated_justified_acceptance_lets_that_finding_pass(tmp_path, capsys):
    """An entry for that image, vulnerability and package is logged with its
    date and reason; the same finding in the other image is not covered."""
    matches = [finding("CVE-1", "zlib", "Critical")]
    assert scan(tmp_path, matches, [accept()]) == 0
    assert "accepted on 2026-12-01: caddy: zlib" in capsys.readouterr().err
    assert scan(tmp_path, matches, [accept()], image="sync") == 1


def test_an_acceptance_covers_only_its_installed_version(tmp_path, capsys):
    """A re-pin to a build that is still vulnerable, at another version, is
    refused until someone re-checks it; the old entry is then stale."""
    matches = [finding("CVE-1", "zlib", "Critical")]
    assert scan(tmp_path, matches, [accept(version="0.9")]) == 1
    err = capsys.readouterr().err
    assert "refused: caddy: zlib 1.0 CVE-1 Critical" in err
    assert "the acceptance of zlib 0.9 CVE-1 matches no fixable" in err


def test_an_acceptance_past_its_review_by_date_no_longer_accepts(tmp_path, capsys):
    """The review-by date is enforced, not advisory: on the day itself the
    finding is still accepted; from the day after, it is refused again."""
    matches = [finding("CVE-1", "zlib", "Critical")]
    due = accept(accepted_on="2026-11-01", review_by="2026-12-01")
    assert scan(tmp_path, matches, [due]) == 0
    past = accept(accepted_on="2026-11-01", review_by="2026-11-30")
    assert scan(tmp_path, matches, [past]) == 1
    assert "due for review by 2026-11-30" in capsys.readouterr().err


def test_the_acceptances_must_be_exactly_what_the_scan_gates(tmp_path, capsys):
    """An entry matching no gated finding (fixed by a re-pin, or never
    gated: Medium, or no fix) refuses, so no acceptance outlives its
    finding; another image's entries are not this scan's."""
    assert scan(tmp_path, [], [accept()]) == 1
    err = capsys.readouterr().err
    assert "the acceptance of zlib 1.0 CVE-1 matches no fixable" in err
    assert "1 stale acceptance(s) for the caddy image" in err
    assert "unaccepted" not in err
    medium = [finding("CVE-1", "zlib", "Medium")]
    assert scan(tmp_path, medium, [accept()]) == 1
    assert scan(tmp_path, [], [accept()], image="sync") == 0
    both = [finding("CVE-1", "zlib", "Critical"), finding("GO-2", "x/net")]
    entries = [accept(), accept(vulnerability="GO-2", package="x/net")]
    assert scan(tmp_path, both, entries) == 0


@pytest.mark.parametrize(
    "entry",
    [
        accept(reason=" "),
        accept(accepted_on="soon"),
        accept(accepted_on="2026-12-02"),
        accept(image="stewardship"),
        accept(version=""),
        accept(review_by="later"),
        accept(review_by="2026-12-01"),
        {k: v for k, v in accept().items() if k != "reason"},
        {k: v for k, v in accept().items() if k != "version"},
        {k: v for k, v in accept().items() if k != "review_by"},
        accept(expires="2027-01-01"),
    ],
)
def test_an_undated_or_unjustified_acceptance_refuses_everything(
    tmp_path, entry, capsys
):
    """An entry without a past date, a later review-by date, a version and a
    reason (or with unknown keys) makes the acceptance file unreadable,
    which refuses the release. The Sync image's scan is used: a valid Caddy
    entry passes it (see the control), so only the validation can refuse."""
    assert scan(tmp_path, [], [accept()], image="sync") == 0
    assert scan(tmp_path, [], [entry], image="sync") == 1
    assert "refused: cannot read the scan inputs" in capsys.readouterr().err


def test_two_entries_for_one_finding_refuse(tmp_path, capsys):
    """Order must never decide: a hidden expired copy refuses outright."""
    expired = accept(accepted_on="2026-11-01", review_by="2026-11-30")
    for entries in ([expired, accept()], [accept(), expired]):
        matches = [finding("CVE-1", "zlib", "Critical")]
        assert scan(tmp_path, matches, entries) == 1
        assert "entry 2 repeats entry 1" in capsys.readouterr().err


def test_one_finding_reported_twice_is_accepted_once(tmp_path, capsys):
    """grype may list the same vulnerability, package and version under two
    records (another fixed-in list): one acceptance covers both."""
    twice = [finding("CVE-1", "zlib", "Critical"), finding("CVE-1", "zlib")]
    assert scan(tmp_path, twice, [accept()]) == 0
    assert "refused" not in capsys.readouterr().err


def test_the_committed_acceptance_file_is_valid():
    """Each acceptance is the Administrator's, added in its own reviewed pull
    request; whatever it holds must read as the release will read it."""
    today = datetime.datetime.now(datetime.UTC).date()
    assert isinstance(check.accepted_entries(ROOT / check.ACCEPTED, today), list)


@pytest.mark.parametrize(
    "report",
    [
        {},
        [],
        {"matches": None},
        {"matches": [{"vulnerability": {"id": "A"}, "artifact": {"name": "a"}}]},
        {"matches": [{"vulnerability": {"id": "A", "severity": "High"}}]},
        {
            "matches": [
                {
                    "vulnerability": {"id": "A", "severity": "High", "fix": {}},
                    "artifact": {"name": "a"},
                }
            ]
        },
        {"matches": [finding("A", "a", None)]},
        {"matches": [finding("A", "a", "Critical", None)]},
        {"matches": [finding("A", "a", "Severe")]},
        {"matches": [finding("A", "a", "High", "patched")]},
        {"matches": [{**finding("A", "a"), "artifact": {"name": "a"}}]},
        {
            "matches": [
                {**finding("A", "a"), "artifact": {"name": "a", "version": None}}
            ]
        },
        {"matches": [{**finding("A", "a"), "artifact": {"name": "a", "version": 1}}]},
        {"matches": [{**finding("A", "a"), "artifact": {"name": "a", "version": ""}}]},
        {"matches": [finding(5, "a")]},
        {"matches": [finding("A", None)]},
    ],
)
def test_a_malformed_report_refuses_rather_than_passing(tmp_path, report, capsys):
    """A report that is not grype's shape, or a match missing what classifies
    it, is never read as a clean scan."""
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    entries = tmp_path / "accepted.json"
    entries.write_text(json.dumps({"accepted": []}))
    assert check.check_scan("sync", path, entries, TODAY) == 1
    assert "refused: cannot read the scan inputs" in capsys.readouterr().err


@pytest.mark.parametrize(
    "accepted",
    [
        # An expired review_by hidden behind a later copy of the key.
        '{"accepted": [{"image": "caddy", "vulnerability": "CVE-1", '
        '"package": "zlib", "version": "1.0", "accepted_on": "2026-11-01", '
        '"review_by": "2026-11-30", "review_by": "2027-01-31", '
        '"reason": "r"}]}',
        '{"accepted": [], "accepted": []}',
    ],
)
def test_a_repeated_key_in_the_acceptance_file_refuses(tmp_path, accepted, capsys):
    """json keeps the last copy of a key silently; the gate must not."""
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"matches": [finding("CVE-1", "zlib")]}))
    entries = tmp_path / "accepted.json"
    entries.write_text(accepted)
    assert check.check_scan("caddy", report, entries, TODAY) == 1
    assert "repeated key" in capsys.readouterr().err


def test_a_repeated_key_in_the_report_refuses(tmp_path, capsys):
    """A later empty matches list must not hide the findings."""
    report = tmp_path / "report.json"
    found = json.dumps([finding("CVE-1", "zlib", "Critical")])
    report.write_text(f'{{"matches": {found}, "matches": []}}')
    entries = tmp_path / "accepted.json"
    entries.write_text(json.dumps({"accepted": []}))
    assert check.check_scan("caddy", report, entries, TODAY) == 1
    assert "repeated key 'matches'" in capsys.readouterr().err


def test_main_runs_each_check_as_the_workflow_calls_it(tmp_path, capsys):
    """The command lines sync-release.yml runs, their exit statuses, and 2
    for a usage error."""
    root = lock_tree(tmp_path, "django==5.2.8\n", ci="django==5.2.8\n")
    assert check.main(["locks", "--root", str(root)]) == 0
    report = tmp_path / "report.json"
    report.write_text(json.dumps({"matches": [finding("CVE-1", "zlib")]}))
    empty = tmp_path / "accepted.json"
    empty.write_text(json.dumps({"accepted": []}))
    scan = ["scan", "--image", "caddy", "--report", str(report)]
    assert check.main([*scan, "--accepted", str(empty)]) == 1
    entries = tmp_path / "entries.json"
    entries.write_text(json.dumps({"accepted": [accept()]}))
    assert check.main([*scan, "--accepted", str(entries)]) == 0
    with pytest.raises(SystemExit) as usage:
        check.main(["scan", "--image", "stewardship", "--report", str(report)])
    assert usage.value.code == 2


def test_an_empty_report_passes(tmp_path):
    """grype's report of an image with no findings."""
    assert scan(tmp_path, [], []) == 0
