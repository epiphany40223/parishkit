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
import os
import re
import subprocess
import sys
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


def value(given, facts):
    """What GitHub makes of an expression of ``==``, ``!``, ``&&`` and ``||`` alone."""
    if not isinstance(given, str) or not given.startswith("${{"):
        return given
    text = given.removeprefix("${{").removesuffix("}}").strip()
    for name, fact in facts.items():
        text = text.replace(name, repr(fact))
    text = re.sub(r"!(?!=)", " not ", text).replace("&&", " and ")
    return eval(text.replace("||", " or "), {"__builtins__": {}})


def built(workflow, event, mode, fails=()):
    """Go through the build job, where the steps ``fails`` fail. Return the steps that
    run, whether the job is green, and what it uploads, by name, with the days."""
    facts = {"github.event_name": event, "inputs.mode": mode, "cancelled()": False}
    ran, green, kept = [], True, {}
    for step in workflow["jobs"]["build"]["steps"]:
        if not (value(step["if"], facts) if "if" in step else green):
            continue
        ran.append(step["name"])
        bad = step["name"] in fails or "exit 1" in step.get("run", "")
        if "id" in step:
            facts[f"steps.{step['id']}.outcome"] = "failure" if bad else "success"
        if bad and value(step.get("continue-on-error", False), facts) is not True:
            green = False
        if "upload-artifact" in step.get("uses", ""):
            name, days = (step["with"][key] for key in ("name", "retention-days"))
            kept[value(name, facts)] = value(days, facts)
    return ran, green, kept


SCAN = "Refuse fixable High or Critical findings"
LAST = "Fail if the vulnerability scan did not pass"
DISPATCH = "workflow_dispatch"


@pytest.mark.parametrize(
    ("event", "mode"),
    [
        ("push", ""),
        ("push", "dry-run"),
        (DISPATCH, "rehearsal"),
        (DISPATCH, ""),
        (DISPATCH, None),
        (DISPATCH, "release"),
        ("schedule", "dry-run"),
    ],
)
def test_the_scan_stops_every_run_but_a_dry_run(workflow, event, mode):
    """Nothing is saved or uploaded for a later job, and none of them runs."""
    ran, green, kept = built(workflow, event, mode, {SCAN})
    assert ran[-2:] == [SCAN, LAST] and not green and kept == {}


def test_a_dry_run_shows_every_step_though_the_scan_refuses(workflow):
    """It is red at its end, with the scan as its reason; and what it uploads has a
    name that no job downloads."""
    names = [step["name"] for step in workflow["jobs"]["build"]["steps"]]
    ran, green, kept = built(workflow, DISPATCH, "dry-run", {SCAN})
    assert ran == names and names[-1] == LAST and not green
    assert kept == {"refused-sync-image": 1, "refused-sync-sbom": 1}
    for job in workflow["jobs"].values():
        for step in job["steps"]:
            if "download-artifact" in step.get("uses", ""):
                assert step["with"]["name"] not in kept
                assert set(step["with"]) == {"name", "path"}  # Of this run, by name.
    last = steps(workflow["jobs"]["build"])[LAST]["run"]
    assert "::error::The vulnerability scan refused" in last and SCAN in last


@pytest.mark.parametrize("mode", ["dry-run", "rehearsal", ""])
def test_a_build_that_the_scan_passes_is_green(workflow, mode):
    event = DISPATCH if mode else "push"
    ran, green, kept = built(workflow, event, mode)
    assert green and LAST not in ran
    assert kept == {"sync-image": 35, "sync-sbom": 35}


def test_another_failure_ends_a_dry_run_at_once(workflow):
    smoke = "Smoke-test the built image under Podman"
    ran, green, kept = built(workflow, DISPATCH, "dry-run", {smoke})
    assert ran[-1] == smoke and not green and kept == {}
    ran, green, kept = built(workflow, DISPATCH, "dry-run", {SCAN, smoke})
    assert ran[-2:] == [smoke, LAST] and not green and kept == {}


def test_what_publishes_needs_a_green_build(workflow):
    """The gate by GitHub's own rule for a job whose ``if`` asks no status."""
    jobs = workflow["jobs"]
    gate = jobs["publish-gate"]
    assert gate["needs"] == "build"
    assert not re.search(r"(always|cancelled|failure)\(\)", gate["if"])
    for name in ("publish", "sign"):
        assert "needs.build.result == 'success' &&" in jobs[name]["if"]
        assert "build" in jobs[name]["needs"]
    assert "needs.sign.result == 'success' &&" in jobs["release"]["if"]
    assert not any("continue-on-error" in job for job in jobs.values())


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
        "deploy/sync/release_check.py",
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
        assert found["env"]["COMMIT"] == "${{ github.sha }}"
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
    passed = {"steps.scan.outcome": "success"}
    for each in kept:
        assert value(each["retention-days"], passed) == 35
        assert each["overwrite"] is True


def test_a_release_that_nobody_can_pull_is_not_published(workflow):
    """GitHub may make a new package private. That job asks without a login."""
    job = workflow["jobs"]["release"]
    first = job["steps"][0]
    assert "docker manifest inspect" in first["run"] and "exit 1" in first["run"]
    assert "docker login" not in str(job)


# ---------------------------------------------------------------------------
# What is built, pushed and signed, and of which commit: the steps held whole, or run
# against fakes.

NEEDS = "${{ needs.%s.outputs.%s }}"
VERSION = NEEDS % ("validate", "version")
TEMP = "${{ runner.temp }}/"
RECORD = TEMP + "release-record/"
SCRIPT = f"parishkit-sync-install-{VERSION}"
ATTEST = "actions/attest-build-provenance"
# Each step of the sign job: what it uses, or the commands that its shell may start.
SIGN = {
    "Check out the release commit": "actions/checkout",
    "Refuse a published release": {"tools/ci/release-unpublished.sh"},
    "Check the version and the release before it again": {"python3"},
    "Download the SBOM": "actions/download-artifact",
    "Check that the SBOM is the one the build job made": {"echo", "sha256sum"},
    "Make the release's files": {"python3", "bash", "printf", "sha256sum", "cat"},
    "Log in to GHCR": {"printf", "docker"},
    "Install cosign": "sigstore/cosign-installer",
    "Sign the image": {"cosign"},
    "Attest the image's build provenance": ATTEST,
    "Attest the image's SBOM": "actions/attest",
    "Attest the release record's build provenance": ATTEST,
    "Attest the installer's build provenance": ATTEST,
    "Attest the one-command script's build provenance": ATTEST,
    "Attest the checksums' build provenance": ATTEST,
    "Keep each bundle beside what it attests": {"cd", "cp"},
    "Verify as the installer will": {"test", "cd", "cosign", "python3", "echo", "exit"},
    "Note each file's checksum": {"cd", "export", "echo", "sha256sum"},
    "Upload the release's files": "actions/upload-artifact",
    "See whether anybody can pull the rehearsal's image": {
        *("mkdir", "timeout", "docker", "echo"),
    },
}
# The files that are attested, by the step that does it.
ATTESTED = {
    "attest-record": "release.json",
    "attest-installer": f"{SCRIPT}.pyz",
    "attest-script": f"{SCRIPT}.sh",
    "attest-sums": "SHA256SUMS",
}
# The shell's own words, which come before a command.
WORDS = {"if", "then", "else", "elif", "fi", "do", "done", "{", "}", "!", "time"}


def started(script):
    """The commands that a script of these workflows starts, by their first words."""
    script = script.replace("\\\n", " ")
    script = re.sub(r"(?m)(?:^|\s)#.*$", "", script)
    # Each command in another's words, the innermost first, then all quoted text,
    # which starts nothing.
    inner = []
    while within := re.search(r"[$<>]\(([^()]*)\)|`([^`]*)`", script):
        inner.append(within[1] or within[2] or "")
        script = script.replace(within[0], "''", 1)
    script = re.sub(r"\"[^\"]*\"|'[^']*'", "''", script)
    found = set()
    for part in re.split(r"\n|;|\|\|?|&&", script):
        words = part.split()
        while words and (words[0] in WORDS or re.match(r"\w+=", words[0])):
            words.pop(0)
        if words and words[0] == "timeout":  # It starts what follows its time.
            found |= {"timeout"} | started(" ".join(words[2:]))
            continue
        if words and words[0] not in ("for", "''", ">>"):
            found.add(words[0])
    return found.union(*map(started, inner))


@pytest.mark.parametrize(
    ("script", "commands"),
    [
        ("echo `wget x`", {"echo", "wget"}),
        ("echo <(wget x)", {"echo", "wget"}),
        ('echo "$(sh "$(cat x)")"', {"echo", "sh", "cat"}),
        ('A="b" timeout 9 sh "${FILE}"', {"timeout", "sh"}),
        (
            "if ! timeout 9 timeout 8 sh x; then\n  exit 1\nfi",
            {"timeout", "sh", "exit"},
        ),
        ("# sh x\necho 'sh; sh' | cat", {"echo", "cat"}),
    ],
)
def test_every_command_that_a_script_starts_is_seen(script, commands):
    assert started(script) == commands


def test_the_sign_job_has_these_steps_and_starts_these_commands(workflow):
    """Whoever runs something there can sign as Sync's release."""
    sign = workflow["jobs"]["sign"]
    assert not {"container", "services", "strategy", "uses", "env"} & set(sign)
    found = {
        step["name"]: step["uses"].partition("@")[0]
        if "uses" in step
        else started(step["run"])
        for step in sign["steps"]
    }
    assert found == SIGN and list(found) == list(SIGN)
    assert len(sign["steps"]) == len(SIGN)
    # Of what bash is given, nothing runs; and no path is added to where commands are.
    script = "\n".join(step.get("run", "") for step in sign["steps"])
    assert re.findall(r"\bbash .*", script) == ['bash -n "${record}/${name}.sh"']
    assert "GITHUB_PATH" not in script and "GITHUB_ENV" not in script


ON_A_TAG = "${{ github.event_name == 'push' }}"
EVIDENCE_DIFFERS = "${{ steps.evidence.outputs.docs != '0' }}"


def test_no_other_step_is_ever_passed_over(workflow):
    """A step with an ``if:`` that is false is skipped, and the job goes on."""
    found = {
        (job, step["name"]): step["if"]
        for job in workflow["jobs"]
        for step in workflow["jobs"][job]["steps"]
        if "if" in step
    }
    assert found == {
        ("validate", "Refuse a published release"): ON_A_TAG,
        (
            "validate",
            "Check the documentation the evidence run did not see",
        ): EVIDENCE_DIFFERS,
        (
            "validate",
            "Re-check the tree for another product's changes",
        ): EVIDENCE_DIFFERS,
        (
            "build",
            "Fail if the vulnerability scan did not pass",
        ): "${{ !cancelled() && steps.scan.outcome == 'failure' }}",
        ("publish", "Refuse a published release"): ON_A_TAG,
        ("sign", "Refuse a published release"): ON_A_TAG,
        (
            "sign",
            "See whether anybody can pull the rehearsal's image",
        ): "${{ github.event_name != 'push' }}",
    }


def test_what_starts_the_workflow_and_where_its_jobs_run(workflow):
    """Another event could be a stranger's, and another runner somebody else's."""
    assert set(workflow[True]) == {"push", "workflow_dispatch"}
    assert set(workflow[True]["workflow_dispatch"]["inputs"]) == {"mode"}
    assert {job["runs-on"] for job in workflow["jobs"].values()} == {"ubuntu-24.04"}


def test_each_action_and_cosign_is_the_one_that_every_workflow_uses(workflow):
    """One commit for each action in all workflows, as Dependabot moves them, so none
    is changed here alone; and the cosign that Sync's own tools use."""
    pins = {}
    for path in WORKFLOW.parent.glob("*.yml"):
        for action, pin in re.findall(r"uses: (\S+)@(\S+ # \S+)", path.read_text()):
            pins.setdefault(action, set()).add(pin)
    used = re.findall(r"uses: (\S+)@", WORKFLOW.read_text())
    assert used and {action: len(pins[action]) for action in used} == dict.fromkeys(
        used, 1
    )
    tool = (ROOT / "src/parishkit/sync/host/release.py").read_text()
    (version,) = re.findall(r'^COSIGN_VERSION = "(.+)"$', tool, re.M)
    assert workflow["env"]["COSIGN_VERSION"] == version
    cosign = steps(workflow["jobs"]["sign"])["Install cosign"]
    assert cosign["with"] == {"cosign-release": "${{ env.COSIGN_VERSION }}"}


def test_the_environment_of_what_signs_is_this_alone(workflow):
    """bash runs the file that BASH_ENV names before each step's own script."""
    assert set(workflow["env"]) == {
        "PARISHKIT_CONTAINER_TESTS",
        *("SYNC_IMAGE", "SYNC_REHEARSAL_IMAGE", "SIGNER", "OIDC_ISSUER"),
        *("COSIGN_VERSION", "GRYPE_VERSION", "GRYPE_SHA256"),
    }
    assert not any("env" in job for job in workflow["jobs"].values())
    token = {"GH_TOKEN": "${{ github.token }}"}
    version = {"VERSION": VERSION}
    pushed = {"REFERENCE": NEEDS % ("publish", "reference")}
    previous = {"PREVIOUS": NEEDS % ("validate", "previous")}
    image = {
        "DIGEST": NEEDS % ("publish", "digest"),
        "UPDATER_SHA256": NEEDS % ("publish", "updater_sha256"),
    }
    sign = workflow["jobs"]["sign"]["steps"]
    assert {step["name"]: step["env"] for step in sign if "env" in step} == {
        "Refuse a published release": token,
        "Check the version and the release before it again": token | version | previous,
        "Check that the SBOM is the one the build job made": {
            "SBOM_SHA256": NEEDS % ("build", "sbom")
        },
        "Make the release's files": image
        | version
        | previous
        | {
            "INSTALLER": NEEDS % ("build", "installer"),
            "SCRIPT": NEEDS % ("build", "script"),
        },
        "Log in to GHCR": token,
        "Sign the image": pushed,
        "Keep each bundle beside what it attests": version
        | {
            name: f"${{{{ steps.attest-{step}.outputs.bundle-path }}}}"
            for name, step in (
                ("RECORD", "record"),
                ("INSTALLER", "installer"),
                ("SCRIPT", "script"),
                ("SUMS", "sums"),
            )
        },
        "Verify as the installer will": pushed | image | version,
        "See whether anybody can pull the rehearsal's image": pushed,
    }


def test_each_output_and_the_releases_files_come_from_these_steps(workflow):
    """What the later jobs compare with is only as good as where it comes from."""
    jobs = workflow["jobs"]
    of = "${{{{ steps.{} }}}}".format
    assert jobs["build"]["outputs"] == {
        "image_id": of("build.outputs.image"),
        "sbom": of("sbom.outputs.sha256"),
        "installer": of("trial.outputs.installer"),
        "script": of("trial.outputs.script"),
    }
    assert jobs["sign"]["outputs"] == {"files": of("files.outputs.files")}
    assert jobs["validate"]["outputs"] == {
        "version": of("what.outputs.version"),
        "previous": of("previous.outputs.previous"),
        "evidence_run": of("evidence.outputs.run"),
        "evidence_commit": of("evidence.outputs.commit"),
        "evidence_docs": of("evidence.outputs.docs"),
        "evidence_attempt": of("evidence.outputs.attempt"),
        "docs_checks": of("docs.outputs.checks"),
        "rechecks": of("recheck.outputs.checks"),
        "recheck_warning": of("recheck.outputs.warning"),
    }
    assert not {"publish-gate", "release"} & {
        name for name in jobs if "outputs" in jobs[name]
    }
    assert steps(jobs["sign"])["Upload the release's files"]["with"] == {
        "name": "release-record",
        "path": RECORD,
        "retention-days": 35,
        "if-no-files-found": "error",
        "overwrite": True,
    }
    assert [step["name"] for step in jobs["release"]["steps"]] == [
        "Require that anybody can pull the image",
        "Download the release's files",
        "Refuse a release older than a published one",
        "Publish the GitHub Release",
    ]
    assert steps(jobs["release"])["Download the release's files"]["with"] == {
        "name": "release-record",
        "path": "release-record",
    }


def test_every_job_has_the_commit_that_the_run_was_started_for(workflow):
    """The validate job runs many packages, and a bad one could name another commit.
    What is compared later would agree, and be signed. No job keeps git's login."""
    found = {}
    for name, job in workflow["jobs"].items():
        for step in job["steps"]:
            if "actions/checkout" in step.get("uses", ""):
                assert name not in found
                found[name] = step["with"]
            if "COMMIT" in step.get("env", {}):
                assert step["env"]["COMMIT"] == "${{ github.sha }}", step["name"]
    ours = {"ref": "${{ github.sha }}", "persist-credentials": False}
    whole = {"fetch-depth": 0, "persist-credentials": False}
    assert found == {"validate": whole, "build": ours, "publish": ours, "sign": ours}
    assert "outputs.commit" not in WORKFLOW.read_text().replace(
        "steps.evidence.outputs.commit", ""
    ).replace("needs.validate.outputs.evidence_commit", "")
    # What comes before the release, and its version, each of them asks again.
    for name in ("build", "publish", "sign"):
        again = steps(workflow["jobs"][name])
        again = again["Check the version and the release before it again"]
        assert again == {
            "name": "Check the version and the release before it again",
            "env": {
                "GH_TOKEN": "${{ github.token }}",
                "VERSION": VERSION,
                "PREVIOUS": NEEDS % ("validate", "previous"),
            },
            "run": "python3 deploy/sync/release_check.py again "
            '--version "${VERSION}" --previous "${PREVIOUS}"',
        }


def test_no_failure_is_passed_over_and_no_shell_has_githubs_words(workflow):
    """``${{`` in a script is text that somebody else may have chosen, run as a
    command; an environment variable is not."""
    assert WORKFLOW.read_text().count("continue-on-error") == 1  # The scan's.
    assert workflow["concurrency"] == {
        "group": "sync-release-${{ github.ref }}",
        "cancel-in-progress": False,
    }
    for job in workflow["jobs"].values():
        for step in job["steps"]:
            run = step.get("run", "")
            assert "${{" not in run, step["name"]
            # Only for a line that may be missing.
            for line in run.splitlines():
                assert "|| true" not in line or "read -r" in line, line


def test_what_is_signed_and_attested_is_what_was_pushed(workflow):
    """The exact inputs of each step that signs."""
    sign = steps(workflow["jobs"]["sign"])
    reference = {"REFERENCE": NEEDS % ("publish", "reference")}
    assert sign["Sign the image"] == {
        "name": "Sign the image",
        "timeout-minutes": 10,
        "env": reference,
        "run": 'cosign sign --yes "${REFERENCE}"',
    }
    image = {
        "subject-name": NEEDS % ("publish", "image"),
        "subject-digest": NEEDS % ("publish", "digest"),
        "push-to-registry": True,
        "create-storage-record": False,
    }
    assert sign["Attest the image's build provenance"]["with"] == image
    sbom = {"sbom-path": TEMP + "sbom/sbom.spdx.json"}
    assert sign["Attest the image's SBOM"]["with"] == image | sbom
    assert sign["Download the SBOM"]["with"] == {
        "name": "sync-sbom",
        "path": TEMP + "sbom",
    }
    found = {
        step["id"]: step["with"]
        for step in sign.values()
        if step.get("id", "").startswith("attest-")
    }
    assert found == {
        step: {"subject-path": RECORD + name} for step, name in ATTESTED.items()
    }
    assert workflow["jobs"]["publish"]["outputs"] == {
        "image": "${{ steps.name.outputs.image }}",
        "reference": "${{ steps.push.outputs.reference }}",
        "digest": "${{ steps.push.outputs.digest }}",
        "updater_sha256": "${{ steps.compare.outputs.updater_sha256 }}",
    }


# A fake program: it notes each call, and refuses one that ${REFUSED} matches.
FAKE = """
fake() {
  printf '%s\\n' "$*" >> "${CALLS}"
  # shellcheck disable=SC2254
  case "$*" in ${REFUSED:-nothing}) return 1 ;; esac
}
"""


def run(step, where, fakes, **env):
    """Run a step's own script in the directory ``where``, as GitHub does, with the
    ``fakes`` before it; return how it ended, the calls of the fakes and its outputs."""
    (where / "calls").write_text("")
    (where / "outputs").write_text("")
    ended = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c"]
        + [FAKE + fakes + step["run"]],
        cwd=where,
        env={
            "PATH": os.environ["PATH"],
            "CALLS": str(where / "calls"),
            "GITHUB_OUTPUT": str(where / "outputs"),
            "RUNNER_TEMP": str(where),
            "GITHUB_WORKSPACE": "/checkout",
            **env,
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    calls = (where / "calls").read_text().splitlines()
    return ended, calls, (where / "outputs").read_text()


def test_each_bundle_is_kept_beside_the_file_that_it_attests(workflow, tmp_path):
    """Each bundle here holds the name of its step's file."""
    step = steps(workflow["jobs"]["sign"])["Keep each bundle beside what it attests"]
    (tmp_path / "release-record").mkdir()
    env = {"VERSION": "1.2.3"}
    for name, value in step["env"].items():
        if name == "VERSION":
            continue
        source = re.fullmatch(r"\$\{\{ steps\.(.+)\.outputs\.bundle-path \}\}", value)
        file = ATTESTED[source[1]].replace(VERSION, "1.2.3")
        (tmp_path / name).write_text(file)
        env[name] = str(tmp_path / name)
    ended, _, _ = run(step, tmp_path, "", **env)
    assert ended.returncode == 0, ended.stderr
    kept = {each.name: each.read_text() for each in tmp_path.glob("release-record/*")}
    names = [name.replace(VERSION, "1.2.3") for name in ATTESTED.values()]
    assert kept == {f"{name}.sigstore.json": name for name in names}


# gh, whose answer is the file ${ANSWER} through its own --jq.
GH = """
timeout() { shift; "$@"; }
gh() {
  fake gh "$@" || return 1
  while [ "$1" != --jq ]; do shift; done
  jq -r "$2" "${ANSWER}"
}
"""


def answered(step, where, answer, **env):
    """Run a step whose gh gets ``answer``; return how it ended."""
    (where / "answer").write_text(json.dumps(answer))
    given = {"ANSWER": str(where / "answer"), "GITHUB_REPOSITORY": "o/r"}
    return run(step, where, GH, **given, **env)


@pytest.mark.parametrize(
    ("rules", "reviewers"),
    [
        (None, 0),
        ([], 0),
        ([{"type": "wait_timer"}], 0),
        ([{"type": "required_reviewers", "reviewers": []}], 0),
        ([{"type": "required_reviewers", "reviewers": [{}]}], 1),
        (
            [{"type": "branch_policy"}]
            + [{"type": "required_reviewers", "reviewers": [{}, {}]}],
            2,
        ),
    ],
)
def test_the_gate_counts_the_environments_reviewers(
    workflow, tmp_path, rules, reviewers
):
    (step,) = workflow["jobs"]["publish-gate"]["steps"]
    answer = {} if rules is None else {"protection_rules": rules}
    given = {"ENVIRONMENT": "sync-release"}
    ended, calls, _ = answered(step, tmp_path, answer, **given)
    assert len(calls) == 1 and calls[0].startswith(
        "gh api repos/o/r/environments/sync-release --jq "
    )
    if reviewers:
        assert ended.returncode == 0
        assert ended.stdout == f"sync-release requires {reviewers} reviewer(s).\n"
    else:
        assert ended.returncode == 1 and "has no required reviewer" in ended.stdout
    ended, _, _ = answered(step, tmp_path, answer, **given, REFUSED="gh*")
    assert ended.returncode == 1 and "Cannot read the sync-release" in ended.stdout


@pytest.mark.parametrize(
    ("published", "tag", "newer"),
    [
        ([], "sync-v0.1.0", None),
        (["sync-v0.9.0"], "sync-v0.10.0", None),
        (["sync-v0.9.0", "sync-v0.10.0", "sync-v0.2.0"], "sync-v0.9.1", "sync-v0.10.0"),
        (["sync-v1.2.4"], "sync-v1.2.3", "sync-v1.2.4"),
        # Its own: the next step says that it is out already.
        (["sync-v1.2.3", "sync-v1.2.2"], "sync-v1.2.3", None),
        # No release of Sync's.
        (["sync-v9.0.0-rc1", "xsync-v9.0.0"], "sync-v1.2.3", None),
    ],
)
def test_no_release_comes_out_after_a_newer_one(
    workflow, tmp_path, published, tag, newer
):
    """The job may be re-run alone, when a newer release is out already."""
    step = steps(workflow["jobs"]["release"])[
        "Refuse a release older than a published one"
    ]
    assert step.keys() == {"name", "env", "run"}
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    answer = [
        {"tag_name": name, "draft": False}
        for name in ("stewardship-v99.0.0", *published)
    ]
    answer += [{"tag_name": name, "draft": True} for name in (tag, "sync-v98.0.0")]
    ended, calls, _ = answered(step, tmp_path, answer, GITHUB_REF_NAME=tag)
    assert len(calls) == 1 and calls[0].startswith(
        "gh api --paginate repos/o/r/releases?per_page=100 --jq "
    )
    if newer:
        assert ended.returncode == 1
        assert f"{newer} is published, and {tag} is older" in ended.stdout
    else:
        assert ended.returncode == 0 and ended.stdout == "", ended.stderr


@pytest.mark.parametrize(
    ("answer", "refused"), [([], ""), ({"message": "x"}, ""), ([], "gh*")]
)
def test_without_githubs_list_nothing_is_published(workflow, tmp_path, answer, refused):
    step = steps(workflow["jobs"]["release"])[
        "Refuse a release older than a published one"
    ]
    env = {"GITHUB_REF_NAME": "sync-v1.2.3", "REFUSED": refused or "nothing"}
    ended, _, _ = answered(step, tmp_path, answer, **env)
    assert ended.returncode == 1 and "did not list the published" in ended.stdout


def test_only_a_finished_upload_counts_as_the_drafts(workflow):
    script = steps(workflow["jobs"]["release"])["Publish the GitHub Release"]["run"]
    (wanted,) = re.findall(r"--json assets \\\n\s+--jq '(.+)'", script)
    states = {"assets": [{"name": name, "state": name} for name in ("new", "uploaded")]}
    said = subprocess.run(
        ["jq", "-r", wanted], input=json.dumps(states), capture_output=True, text=True
    )
    assert said.stdout == "uploaded\n"


def test_each_login_is_to_githubs_registry(workflow):
    login = (
        "printf '%s' \"${GH_TOKEN}\" | {} login ghcr.io "
        '--username "${GITHUB_ACTOR}" --password-stdin'
    )
    sign, publish = (
        steps(workflow["jobs"][job])["Log in to GHCR"] for job in ("sign", "publish")
    )
    assert sign["run"] == login.replace("{}", "docker")
    assert publish["run"].splitlines() == [
        login.replace("{}", program) for program in ("docker", "podman")
    ]


@pytest.mark.parametrize("other", [None, "pyz", "sh"])
def test_the_record_that_is_signed_names_syncs_own_package(workflow, tmp_path, other):
    """Also in a rehearsal, by the digest that was pushed; and the installer and the
    script must be the ones that the build job tried."""
    step = steps(workflow["jobs"]["sign"])["Make the release's files"]
    made = """
python3() {
  fake python3 "$@"
  mkdir "${RUNNER_TEMP}/release-record"
  cd "${RUNNER_TEMP}/release-record"
  echo : > parishkit-sync-install-1.2.3.pyz
  echo : > parishkit-sync-install-1.2.3.sh
  echo > release.json
  echo > SHA256SUMS
  cd ..
}
# A Mac's has no --strict.
sha256sum() { fake sha256sum "$@"; command sha256sum -c -; }
"""
    tried = hashlib.sha256(b":\n").hexdigest()
    given = {"VERSION": "1.2.3", "PREVIOUS": "none", "DIGEST": "sha256:abc"}
    given |= {"UPDATER_SHA256": "def", "INSTALLER": tried, "SCRIPT": tried}
    if other:
        given["INSTALLER" if other == "pyz" else "SCRIPT"] = "0" * 64
    for name in ("SYNC_IMAGE", "SYNC_REHEARSAL_IMAGE"):
        given[name] = workflow["env"][name]
    ended, calls, _ = run(step, tmp_path, made, **given)
    assert calls == [
        f"python3 deploy/sync/release_assets.py --version 1.2.3 --image {REFERENCE} "
        f"--updater-sha256 def --previous none --out {tmp_path}/release-record",
        "sha256sum --check --strict",
    ]
    assert (ended.returncode == 0) is (other is None), ended.stderr
    assert ended.stdout.count("FAILED") == (other is not None)


REFERENCE = "ghcr.io/epiphany40223/parishkit-sync@sha256:abc"
SIGNED_BY = "https://github.com/epiphany40223/parishkit/.github/workflows/sync-release.yml@refs/"
ISSUER = "https://token.actions.githubusercontent.com"
COSIGN = """
cosign() {
  fake cosign "$@" || return 1
  case "$*" in *"--certificate-identity ${RIGHT} "*) ;; *) return 1 ;; esac
}
python3() { fake python3 "$@"; }
"""


def verified(workflow, where, event="push", right="tags/sync-v1.2.3", **env):
    """Run the verification, where cosign takes the identity ``right`` alone."""
    step = steps(workflow["jobs"]["sign"])["Verify as the installer will"]
    assert step["env"] == {
        "REFERENCE": NEEDS % ("publish", "reference"),
        "DIGEST": NEEDS % ("publish", "digest"),
        "VERSION": VERSION,
        "UPDATER_SHA256": NEEDS % ("publish", "updater_sha256"),
    }
    (where / "release-record").mkdir(exist_ok=True)
    given = {"REFERENCE": REFERENCE, "DIGEST": "sha256:abc", "UPDATER_SHA256": "def"}
    given |= {"VERSION": "1.2.3", "GITHUB_REF_NAME": "sync-v1.2.3"}
    given |= {name: workflow["env"][name] for name in ("SIGNER", "OIDC_ISSUER")}
    given |= {"SYNC_IMAGE": workflow["env"]["SYNC_IMAGE"], "GITHUB_EVENT_NAME": event}
    ended, calls, _ = run(step, where, COSIGN, **given, RIGHT=SIGNED_BY + right, **env)
    return ended, calls


@pytest.mark.parametrize(
    ("event", "right", "wrong"),
    [
        ("push", "tags/sync-v1.2.3", "tags/sync-v0.0.0"),
        ("workflow_dispatch", "heads/main", "tags/sync-v1.2.3"),
    ],
)
def test_all_that_is_published_is_verified_as_an_installer_does(
    workflow, tmp_path, event, right, wrong
):
    """Each file with its own bundle, the record against what was pushed, and the
    image's signature and two attestations; and each only for this release."""
    ended, calls = verified(workflow, tmp_path, event, right)
    assert ended.returncode == 0, ended.stdout + ended.stderr
    by = f"--certificate-identity {SIGNED_BY}{{}} --certificate-oidc-issuer {ISSUER}"
    slsa = "https://slsa.dev/provenance/v1"
    blob = "cosign verify-blob-attestation --bundle {0}.sigstore.json --type " + slsa
    script = "parishkit-sync-install-1.2.3"
    files = ("SHA256SUMS", "release.json", f"{script}.pyz", f"{script}.sh")
    attested = "cosign verify-attestation --type {}"
    assert calls == [
        *(f"{blob.format(name)} {by.format(right)} {name}" for name in files),
        "python3 /checkout/tools/ci/release_record.py --product sync check --dir . "
        f"--tag sync-v1.2.3 --image {REFERENCE} --updater-sha256 def",
        f"cosign verify {by.format(right)} {REFERENCE}",
        f"{attested.format(slsa)} {by.format(right)} {REFERENCE}",
        f"{attested.format('https://spdx.dev/Document/v2.3')} {by.format(right)} "
        + REFERENCE,
        f"cosign verify {by.format(wrong)} {REFERENCE}",
        f"{blob.format('release.json')} {by.format(wrong)} release.json",
    ]


@pytest.mark.parametrize("number", range(8))
def test_what_does_not_verify_stops_the_release(workflow, tmp_path, number):
    _, calls = verified(workflow, tmp_path)
    # Quoted for the shell's pattern: a space would end it.
    refused = calls[number].replace(" ", "?")
    ended, again = verified(workflow, tmp_path, REFUSED=refused)
    assert ended.returncode != 0 and again == calls[: number + 1]


@pytest.mark.parametrize("what", ["the image", "release.json"])
def test_a_cosign_that_takes_any_signer_stops_the_release(workflow, tmp_path, what):
    """As one would that no longer compares the identity."""
    sort = "verify" if what == "the image" else "verify-blob-attestation"
    lax = f'[ "$1" = {sort} ] && return 0\n  case'
    step = steps(workflow["jobs"]["sign"])["Verify as the installer will"]
    fakes = COSIGN.replace("case", lax, 1)
    (tmp_path / "release-record").mkdir()
    given = {"REFERENCE": REFERENCE, "DIGEST": "sha256:abc", "UPDATER_SHA256": "def"}
    given |= {name: workflow["env"][name] for name in ("SIGNER", "OIDC_ISSUER")}
    given |= {"SYNC_IMAGE": "x", "GITHUB_EVENT_NAME": "push", "VERSION": "1.2.3"}
    given |= {"GITHUB_REF_NAME": "sync-v1.2.3", "RIGHT": f"{SIGNED_BY}tags/sync-v1.2.3"}
    ended, _, _ = run(step, tmp_path, fakes, **given)
    assert ended.returncode == 1
    assert f"another release's identity for {what}" in ended.stdout


DOCKER = """
docker() {
  fake docker "$@" || return 1
  case "$*" in
    "inspect --format {{index .RepoDigests 0}} "*) echo "${PUSHED}" ;;
    "image inspect "*) echo "${THERE}" ;;
  esac
}
podman() { fake podman "$@" || return 1; echo "${THERE#sha256:}"; }
timeout() { shift; "$@"; }
python3() { fake python3 "$@"; }
deploy/sync/smoke.sh() { fake smoke.sh "$@"; }
"""


@pytest.mark.parametrize(
    ("event", "image", "wanted"),
    [
        ("push", "parishkit-sync", ["1.2.3", "c0ffee"]),
        ("workflow_dispatch", "parishkit-sync-rehearsal", ["rehearsal-c0ffee"]),
    ],
)
def test_the_image_is_pushed_under_these_names_alone(
    workflow, tmp_path, event, image, wanted
):
    """Never as ``latest``, nor a rehearsal's as a release's."""
    publish = steps(workflow["jobs"]["publish"])
    names = {name: workflow["env"][name] for name in ("SYNC_IMAGE",)}
    names["SYNC_REHEARSAL_IMAGE"] = workflow["env"]["SYNC_REHEARSAL_IMAGE"]
    given = {"VERSION": "1.2.3", "COMMIT": "c0ffee", "GITHUB_EVENT_NAME": event}
    ended, _, said = run(publish["Name the image"], tmp_path, "", **names, **given)
    outputs = dict(line.split("=", 1) for line in said.splitlines())
    image = f"ghcr.io/epiphany40223/{image}"
    assert ended.returncode == 0 and set(outputs) == {"image", "tags"}
    assert outputs == {"image": image, "tags": " ".join(wanted)}
    push = publish["Push the image and record its digest"]
    assert push["env"] == {
        "IMAGE": "${{ steps.name.outputs.image }}",
        "TAGS": "${{ steps.name.outputs.tags }}",
        "IMAGE_ID": NEEDS % ("build", "image_id"),
    }
    given = {"IMAGE": image, "TAGS": outputs["tags"], "IMAGE_ID": "sha256:id"}
    pushed = f"{image}@sha256:abc"
    ended, calls, said = run(push, tmp_path, DOCKER, **given, PUSHED=pushed)
    assert ended.returncode == 0, ended.stderr
    assert calls[:-1] == [
        call
        for tag in wanted
        for call in (
            f"docker tag sha256:id {image}:{tag}",
            f"docker push {image}:{tag}",
        )
    ]
    assert said == f"reference={pushed}\ndigest=sha256:abc\n"
    for other in ("", "ghcr.io/o/r@sha256:abc", image):
        ended, _, said = run(push, tmp_path, DOCKER, **given, PUSHED=other)
        assert ended.returncode == 1 and said == "", other


@pytest.mark.parametrize(
    ("name", "compared"),
    [
        (
            "Compare the pushed image with the commit",
            "python3 deploy/sync/release_check.py image REF --version 1.2.3 "
            "--commit c0ffee --output OUTPUTS",
        ),
        (
            "Smoke-test the pushed image, pulled by digest under Podman",
            "smoke.sh REF 1.2.3",
        ),
    ],
)
def test_the_pushed_image_is_looked_at_by_its_digest(
    workflow, tmp_path, name, compared
):
    """It is fetched again, must be the one that was built, and is then compared with
    the commit and run."""
    step = steps(workflow["jobs"]["publish"])[name]
    env = {
        "REFERENCE": "${{ steps.push.outputs.reference }}",
        "IMAGE_ID": NEEDS % ("build", "image_id"),
        "VERSION": VERSION,
    }
    last = {"COMMIT": "${{ github.sha }}"}
    if name.startswith("Smoke"):
        last = {"SYNC_IMAGE_RUNTIME": "podman"}
    assert step["env"] == env | last
    assert step.keys() <= {"name", "id", "timeout-minutes", "env", "run"}
    given = {"REFERENCE": REFERENCE, "IMAGE_ID": "sha256:id", "VERSION": "1.2.3"}
    given["COMMIT"] = "c0ffee"
    ended, calls, _ = run(step, tmp_path, DOCKER, **given, THERE="sha256:id")
    assert ended.returncode == 0, ended.stderr
    compared = compared.replace("REF", REFERENCE)
    compared = compared.replace("OUTPUTS", str(tmp_path / "outputs"))
    assert len(calls) == 3 and calls[-1] == compared
    assert calls[0].endswith(f" pull --quiet {REFERENCE}")
    # Another image at that digest's name, and each call that fails.
    ended, again, _ = run(step, tmp_path, DOCKER, **given, THERE="sha256:other")
    assert ended.returncode != 0 and again == calls[:2]
    for number, call in enumerate(calls):
        refused = {"REFUSED": call.replace(" ", "?").replace("{", "?")}
        ended, again, _ = run(
            step, tmp_path, DOCKER, **given, THERE="sha256:id", **refused
        )
        assert ended.returncode != 0 and again == calls[: number + 1]


GIT = """
git() {
  fake git "$@" || return 1
  case "$*" in
    "rev-list -n 1 "*) echo "${TAGGED}" ;;
    "rev-parse HEAD") echo "${HEAD}" ;;
  esac
}
python() { "${PYTHON}" "$@"; }
"""


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        ({}, None),
        ({"TAGGED": "moved"}, "now names moved, not the pushed c0ffee"),
        ({"HEAD": "other"}, "a release tag never moves"),
        ({"GITHUB_REF_NAME": "sync-v1.2.4"}, "does not match"),
        ({"REFUSED": "git?merge-base*"}, "c0ffee is not on main"),
        ({"REFUSED": "git?fetch*"}, ""),
        ({"manifest": "1.2.2"}, "records Sync 1.2.2, not 1.2.3"),
        # A rehearsal is main's; a dry run may be of any commit.
        ({"MODE": "rehearsal", "GITHUB_REF": "refs/heads/main"}, None),
        ({"MODE": "rehearsal", "GITHUB_REF": "refs/heads/x"}, "runs on main only"),
        (
            {"MODE": "rehearsal", "GITHUB_REF": "refs/heads/main"}
            | {"REFUSED": "git?merge-base*"},
            "c0ffee is not on main",
        ),
        ({"MODE": "dry-run", "REFUSED": "git?merge-base*"}, None),
    ],
)
def test_only_a_commit_of_main_with_its_own_tag_is_released(
    workflow, tmp_path, change, refusal
):
    """The tag may have moved since the run began, and a tag can be put anywhere."""
    change = dict(change)
    manifest = {"src/parishkit": change.pop("manifest", "1.2.3")}
    (tmp_path / ".release-please-manifest.json").write_text(json.dumps(manifest))
    for name, text in (
        ("src/parishkit/sync/version.py", 'VERSION = "1.2.3"\n'),
        ("tools/release_tags.py", 'SYNC_TAG_PREFIX = "sync-v"\n'),
    ):
        (tmp_path / name).parent.mkdir(parents=True)
        (tmp_path / name).write_text(text)
    given = {"GITHUB_EVENT_NAME": "workflow_dispatch" if "MODE" in change else "push"}
    given |= {"GITHUB_REF": "refs/tags/sync-v1.2.3", "GITHUB_REF_NAME": "sync-v1.2.3"}
    given |= {"GITHUB_SHA": "c0ffee", "TAGGED": "c0ffee", "HEAD": "c0ffee"}
    step = steps(workflow["jobs"]["validate"])["Identify the release"]
    given |= {"PYTHON": sys.executable, **change}
    ended, calls, said = run(step, tmp_path, GIT, **given)
    if refusal is None:
        assert ended.returncode == 0 and said == "version=1.2.3\n", ended.stderr
        assert "git merge-base --is-ancestor c0ffee origin/main" in calls
        # The tag as it is now, not as it was fetched with the commit.
        tag = "refs/tags/sync-v1.2.3"
        fetched = f"git fetch --no-tags --force origin +{tag}:{tag}"
        assert (fetched in calls) is ("MODE" not in change)
    else:
        assert ended.returncode != 0 and said == ""
        assert refusal in ended.stdout


@pytest.mark.parametrize("event", ["push", "workflow_dispatch"])
def test_the_release_before_is_asked_for(workflow, tmp_path, event):
    step = steps(workflow["jobs"]["validate"])["Find the release before this one"]
    fakes = 'python() { fake python "$@" || return 1; echo sync-v1.2.2; }\n'
    given = {"VERSION": "1.2.3", "GITHUB_EVENT_NAME": event}
    ended, calls, said = run(step, tmp_path, fakes, **given)
    asked = "python deploy/sync/release_check.py previous --version 1.2.3"
    assert calls == [asked + (" --releasing" if event == "push" else "")]
    assert ended.returncode == 0 and said == "previous=sync-v1.2.2\n"
    ended, _, said = run(step, tmp_path, fakes, **given, REFUSED="python*")
    assert ended.returncode != 0 and said == ""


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
