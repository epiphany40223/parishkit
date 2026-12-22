"""Credential-free contracts for matching host, CI, and image build tools."""

import ast
import functools
import os
import re
import shutil
import subprocess
import sys
import tomllib
from importlib import metadata
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[2]
INSTALL_COMMANDS = [
    "python -m pip install -r requirements/stewardship-build.txt",
    "python -m pip install --no-build-isolation -r requirements.txt",
]
# CI runs the same ordered installs through a bounded retry wrapper, so a
# transient index or network fault on one runner does not fail the job.
CI_INSTALL_COMMANDS = [
    command.replace("python -m pip install ", "tools/ci-pip-install.sh ")
    for command in INSTALL_COMMANDS
]
BUILD_INPUTS = (
    "README.md",
    "pyproject.toml",
    "requirements/stewardship.txt",
    "requirements/stewardship-build.txt",
    "requirements/dev.txt",
    ".dockerignore",
    "deploy/stewardship/Dockerfile",
    "deploy/stewardship/Dockerfile.dockerignore",
)


def assert_build_inputs_match(image_root, checkout_root):
    """Require baked build inputs to match read-only checkout reference copies.

    Compare bytes, not timestamps, and report only known fixture names rather
    than contents. Missing or unreadable inputs cannot masquerade as freshness.
    The image's metadata and installed dependencies are never modified.
    """
    stale = []
    for name in BUILD_INPUTS:
        try:
            matches = (image_root / name).read_bytes() == (
                checkout_root / name
            ).read_bytes()
        except OSError:
            matches = False
        if not matches:
            stale.append(name)
    if stale:
        pytest.fail(
            "Build inputs differ or are unreadable: "
            + ", ".join(stale)
            + ". Rebuild the development image.",
            pytrace=False,
        )


def test_image_build_inputs_match_checkout():
    """Compose supplies separate reference mounts; a host run has no image."""
    checkout = os.environ.get("PARISHKIT_TEST_CHECKOUT_ROOT")
    if checkout is not None:
        assert checkout, "PARISHKIT_TEST_CHECKOUT_ROOT must not be empty"
        assert_build_inputs_match(ROOT / "baked-build-inputs", Path(checkout))


@pytest.fixture
def build_input_copies(tmp_path):
    """Create independent synthetic trees with every required build input."""
    roots = (tmp_path / "image", tmp_path / "checkout")
    for root in roots:
        for name in BUILD_INPUTS:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic-original\n")
    return roots


def test_build_input_freshness_accepts_identical_copies(build_input_copies):
    """Matching bytes pass without rewriting either input tree."""
    assert_build_inputs_match(*build_input_copies)


@pytest.mark.parametrize("name", BUILD_INPUTS)
@pytest.mark.parametrize("fault", ["changed", "missing_checkout", "missing_image"])
def test_build_input_freshness_rejects_stale_or_missing_copies(
    build_input_copies, name, fault
):
    """Any missing or stale file fails without printing compared file contents."""
    image, checkout = build_input_copies
    if fault == "changed":
        (checkout / name).write_bytes(b"synthetic-private-new-content\n")
    else:
        root = image if fault == "missing_image" else checkout
        (root / name).unlink()
    with pytest.raises(
        pytest.fail.Exception, match="Rebuild the development image"
    ) as exc:
        assert_build_inputs_match(image, checkout)
    assert name in str(exc.value)
    assert "synthetic-private" not in str(exc.value)


def test_build_input_freshness_wiring(monkeypatch, tmp_path):
    """The real test activates only when Compose supplies reference inputs."""
    monkeypatch.delenv("PARISHKIT_TEST_CHECKOUT_ROOT", raising=False)
    test_image_build_inputs_match_checkout()
    monkeypatch.setenv("PARISHKIT_TEST_CHECKOUT_ROOT", str(tmp_path))
    with pytest.raises(pytest.fail.Exception, match="Rebuild the development image"):
        test_image_build_inputs_match_checkout()


def locked_requirements(name):
    """Read generated requirement pins, ignoring only comments and blank lines."""
    requirements = {}
    for line in (ROOT / "requirements" / name).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            requirement = Requirement(line)
            requirements[canonicalize_name(requirement.name)] = requirement
    return requirements


def test_shared_http_dependency_requires_bounded_streaming():
    """Unpinned package installs require the patched streaming implementation too."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    dependency = next(
        Requirement(value)
        for value in project["dependencies"]
        if Requirement(value).name == "urllib3"
    )
    assert "2.6.3" not in dependency.specifier
    assert "2.7.0" in dependency.specifier
    assert "3.0.0" not in dependency.specifier


def test_ci_runs_real_broker_acl_tests():
    """The opt-in Valkey/Kombu tests are mandatory in the runtime CI profile."""
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    step = next(
        step
        for step in workflow["jobs"]["stewardship-compose-core"]["steps"]
        if step.get("name") == "Validate operational runtime and provisioning"
    )
    assert "tests/stewardship/test_broker_valkey_container.py" in step["run"]
    assert "--require-no-skips" in step["run"]
    assert step["env"]["PARISHKIT_RUN_RUNTIME_TESTS"] == "1"


def test_dev_extra_includes_runtime_extras_without_duplicating_dependencies():
    """The dev extra supplies Django and Google libraries through owned extras."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    extras = project["optional-dependencies"]
    dev = [Requirement(value) for value in extras["dev"]]
    links = [
        requirement
        for requirement in dev
        if canonicalize_name(requirement.name) == canonicalize_name(project["name"])
    ]
    assert len(links) == 1
    link = links[0]
    assert link.extras == {"stewardship", "google"}
    assert not link.specifier and link.marker is None and link.url is None
    runtime_names = {
        canonicalize_name(Requirement(value).name)
        for extra in link.extras
        for value in extras[extra]
    }
    assert {"django", "google-api-python-client"} <= runtime_names
    assert not runtime_names & {canonicalize_name(value.name) for value in dev}


@pytest.mark.parametrize(
    ("workflow", "job"),
    [
        ("ci.yml", "validate"),
        ("ci.yml", "stewardship-compose-core"),
        ("ci.yml", "stewardship-operational"),
        ("release.yml", "validate"),
    ],
)
def test_ci_installs_locked_backend_before_editable_project(workflow, job):
    """Each host job uses the locked backend rather than fresh isolated resolution."""
    definition = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
    install = next(
        step
        for step in definition["jobs"][job]["steps"]
        if step.get("name") == "Install dependencies"
    )
    assert install["run"].strip().splitlines() == CI_INSTALL_COMMANDS


def test_ci_pip_wrapper_retries_the_same_install():
    """The wrapper only retries pip install with the caller's arguments."""
    script = ROOT / "tools/ci-pip-install.sh"
    text = script.read_text()
    assert os.access(script, os.X_OK)
    assert 'python -m pip install --retries 5 --timeout 60 "$@"' in text
    assert "attempts=3" in text
    for workflow in ("ci.yml", "release.yml"):
        assert (
            "python -m pip install"
            not in (ROOT / ".github/workflows" / workflow).read_text()
        )


def test_a_release_attaches_no_python_distribution():
    """A server runs the image, and nothing ever used the wheel and sdist
    (#3241), so the release builds neither. Ordinary CI still builds the
    wheel: test_configuration_schema.py's
    test_wheel_includes_frozen_schema_catalog, in the non-database suite,
    with the locked frontend. Its only assets are the release record's
    (#3216) and the installer (#3689); tests/test_release_please.py runs the
    step that uploads them."""
    text = (ROOT / ".github/workflows/release.yml").read_text()
    for gone in ("python -m build", "dist/", "wheel", "sdist"):
        assert gone not in text, gone
    uploads = re.findall(r"gh release upload .*", text)
    assert uploads == [
        'gh release upload "${GITHUB_REF_NAME}" "release-record/${asset}" ||'
    ]
    assert "build" in locked_requirements("dev.txt")


def release_step(job, name):
    """One named step of a release.yml job."""
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    (step,) = [s for s in release["jobs"][job]["steps"] if s.get("name") == name]
    return step


def test_release_runs_only_for_scoped_stewardship_tags(tmp_path):
    """Release tags are stewardship-vX.Y.Z; the image tag stays bare (#2203).

    Only the scoped prefix triggers a release, so the old vX.Y.Z tags (and a
    second tag for one version) can never start a run; the tag must match
    the committed version under that prefix; the image gets the bare
    version. release.sh and tools/release_tags.py name the same prefix.
    """
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    # PyYAML reads the bare `on:` key as the boolean true.
    assert release[True] == {"push": {"tags": ["stewardship-v*"]}}
    # tests/test_release_please.py runs it.
    check = release_step("check-tag", "Validate release tag")["run"]
    assert 'test "stewardship-v${version}" != "${GITHUB_REF_NAME}"' in check
    assert 'run_path("src/parishkit/stewardship/version.py")["VERSION"]' in check
    assert 'merge-base --is-ancestor "${release_commit}" origin/main' in check
    name = release_step("publish-image", "Name the image")["run"]
    output = tmp_path / "output"
    result = subprocess.run(
        # A shell function stands in for git: the image's Compose services mount
        # /tmp noexec, so a stub script there would never execute and the
        # real git (no repository) would answer instead.
        ["bash", "-e", "-c", "git() { echo abc123; }\n" + name],
        env={
            "PATH": os.environ["PATH"],
            "GITHUB_REF_NAME": "stewardship-v1.24.0",
            "GITHUB_REPOSITORY": "Owner/Repository",
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text().splitlines() == [
        "image=ghcr.io/owner/repository/stewardship",
        "version=1.24.0",
        "commit=abc123",
    ]
    tags = (ROOT / "tools" / "release_tags.py").read_text()
    assert 'TAG_PREFIX = "stewardship-v"' in tags
    script = (ROOT / "tools" / "stewardship-ops" / "release.sh").read_text()
    assert "tag=stewardship-v$version old_tag=v$version" in script


GATE = "Require a successful full CI run of the release tree"


def release_gate():
    """The release workflow's evidence step."""
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    (gate,) = [
        step
        for step in release["jobs"]["validate"]["steps"]
        if step.get("name") == GATE
    ]
    return gate


def skipped_on_push(condition):
    """Whether a job's ``if`` (other than main's tree check) provably skips
    it on a push to main. A prefix proves it only when nothing later can
    OR the result back to true: ``&&`` binds tighter than ``||``."""
    return (
        condition == "${{ github.event_name != 'push' }}"
        # The commit message check (#3241) runs on pull requests only.
        or condition == "${{ github.event_name == 'pull_request' }}"
        or "github.event_name == 'workflow_dispatch' ||" in condition
        or condition == "${{ always() && github.event_name != 'push' }}"
        # validate, which runs after a failed decide to fail too (#3334).
        or condition == "${{ !cancelled() && github.event_name != 'push' }}"
        # A job that also follows a decide output (sync-tests), and the
        # aggregate that also runs after a failed decide (sync-browser).
        or (
            "||" not in condition
            and condition.startswith(
                (
                    "${{ github.event_name != 'push' && ",
                    "${{ always() && github.event_name != 'push' && ",
                    # The help check (#3017) and stop-heavy-jobs (#3334)
                    # run on pull requests only.
                    "${{ !cancelled() && github.event_name == 'pull_request' && ",
                )
            )
        )
    )


@pytest.mark.parametrize(
    "condition",
    [
        "${{ github.event_name != 'push' && x || y }}",
        "${{ always() && github.event_name != 'push' && x || y }}",
        "${{ !cancelled() && github.event_name == 'pull_request' && x || y }}",
        "${{ always() }}",
        "${{ needs.decide.outputs.sync != 'false' }}",
        "${{ !cancelled() }}",
    ],
)
def test_a_condition_that_can_run_on_push_is_refused(condition):
    """A prefix followed by ``||`` could run the job on push again."""
    assert not skipped_on_push(condition)


def test_release_requires_full_ci_of_the_release_tree_before_build():
    """Releases reuse a full CI run of the tagged tree, apart from docs (#662)."""
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    # PyYAML reads the bare `on:` key as the boolean true. Pushes to main run
    # only the tree-evidence check (#158); a manual dispatch must run every
    # job by default, or a tagged commit could lack complete evidence; the
    # release gate accepts only a run named "CI (jobs: all)"
    # (release_evidence.py and its tests).
    assert ci[True]["push"] == {"branches": ["main"]}
    assert ci[True]["workflow_dispatch"]["inputs"]["jobs"]["default"] == "all"
    for name, job in ci["jobs"].items():
        condition = job["if"]
        if name == MAIN_CHECK:
            assert condition == "${{ github.event_name == 'push' }}"
        else:
            # Every other job is skipped on a push to main.
            assert skipped_on_push(condition), name
    job = release["jobs"]["validate"]
    assert "services" not in job
    assert job["permissions"] == {"actions": "read", "contents": "read"}
    steps = job["steps"]
    names = [step.get("name") for step in steps]
    checkout = steps[names.index("Check out repository")]
    # The evidence commit is diffed against the tag, so history is needed.
    assert checkout["with"]["fetch-depth"] == 0
    # The tag was checked, and a full run started when none covered it, in a
    # job of its own first (tests/test_release_please.py runs its steps).
    assert job["needs"] == "check-tag"
    first = release["jobs"]["check-tag"]
    assert first["outputs"] == {
        "commit": "${{ steps.tag.outputs.commit }}",
        # The release this one upgrades from, for the release record (#3216).
        "previous": "${{ steps.previous.outputs.previous }}",
    }
    assert first["steps"][0]["with"]["fetch-depth"] == 0
    tag = release_step("check-tag", "Validate release tag")
    assert tag["id"] == "tag"
    assert 'echo "commit=${release_commit}" >> "$GITHUB_OUTPUT"' in tag["run"]
    gate = steps[names.index(GATE)]
    assert gate["id"] == "evidence"
    assert gate["env"]["RELEASE_COMMIT"] == "${{ needs.check-tag.outputs.commit }}"
    # The workflow asks the shared rule itself; release.sh is not trusted.
    assert "python tools/stewardship-ops/release_evidence.py select" in gate["run"]
    assert '--commit "${RELEASE_COMMIT}"' in gate["run"]
    # A docs-only difference reruns the documentation checks on the tagged
    # tree (#662): Markdown lint and every test file that reads guides or
    # specs, without a database.
    docs = steps[names.index("Check the documentation the evidence run did not see")]
    assert docs["id"] == "docs"
    assert docs["if"] == "${{ steps.evidence.outputs.docs != '0' }}"
    assert (
        "pymarkdown --config .pymarkdown.json scan $(git ls-files '*.md')"
        in (docs["run"])
    )
    assert "release_evidence.py docs-tests" in docs["run"]
    assert "python -m pytest ${docs_tests}" in docs["run"]
    assert names.index(GATE) < names.index(docs["name"])
    # Another product's changed paths are re-checked on the tagged tree
    # (#2208), after the documentation and before any image is built.
    again = steps[names.index("Re-check the tagged tree for another product's changes")]
    assert again["id"] == "recheck"
    assert again["if"] == docs["if"]
    # Both compare the evidence commit with the tagged one (#3334).
    assert docs["env"] == {
        "EVIDENCE_COMMIT": "${{ steps.evidence.outputs.commit }}",
        "RELEASE_COMMIT": "${{ needs.check-tag.outputs.commit }}",
    }
    # recheck may ask GitHub's API whether it serves the commit (#3445).
    assert again["env"] == docs["env"] | {"GH_TOKEN": "${{ github.token }}"}
    assert "python tools/stewardship-ops/release_evidence.py recheck" in again["run"]
    assert (
        names.index(docs["name"])
        < names.index(again["name"])
        < names.index("Generate release notes")
    )
    notes = steps[names.index("Generate release notes")]
    assert notes["env"]["DOCS_CHECKS"] == "${{ steps.docs.outputs.checks }}"
    assert notes["env"]["RECHECKS"] == "${{ steps.recheck.outputs.checks }}"
    assert notes["env"]["EVIDENCE_RUN"] == "${{ steps.evidence.outputs.run }}"
    assert notes["env"]["EVIDENCE_COMMIT"] == "${{ steps.evidence.outputs.commit }}"
    assert "Release evidence: full CI run" in notes["run"]
    assert names.index(GATE) < names.index("Generate release notes")


@pytest.mark.parametrize(
    "selection,code,message",
    [
        ("", 1, "No full CI run exists"),
        ("77\tcompleted\tsuccess\tabc000\t2", 0, "Full CI run 77 passed on abc000"),
        ("77\tcompleted\tsuccess\tabc000\t2\t1", 0, "Full CI run 77 passed on abc000"),
        # A pass after a re-run of failed jobs is still evidence, named (#158).
        ("77\tcompleted\tsuccess\tabc000\t2\t3", 0, "passed on attempt 3"),
        ("77\tcompleted\tfailure\tabc000\t0", 1, "did not pass (failure)"),
        ("77\tcompleted\tcancelled\tabc000\t0", 1, "did not pass (cancelled)"),
        ("77\tunreadable\tsuccess\tabc000\t0", 1, "cannot be fetched"),
        # The wait ended before a long run did: the version is still good.
        (
            "77\tin_progress\t-\tabc000\t0",
            1,
            "re-run this release's failed jobs (gh run rerun 99 --failed). "
            "The version is not spent.",
        ),
    ],
)
def test_release_gate_acts_on_the_deciding_run(tmp_path, selection, code, message):
    """The workflow passes only on a completed, successful deciding run.

    release_evidence.py (tested in test_release_evidence.py) names the
    deciding run; a shell function stands in for it here, and the real step
    text runs unchanged after it. The Compose test container mounts /tmp
    noexec, so a stand-in executable there could not run; sleep is stubbed
    so the empty case's retries are instant.
    """
    script = (
        'python() { printf "%b\\n" "$FAKE_SELECTION"; }\n'
        'gh() { echo "$*" >"$GH_CALL"; echo success; }\n'
        "sleep() { :; }\n" + release_gate()["run"]
    )
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-e", "-c", script],
        env={
            "PATH": os.environ["PATH"],
            "FAKE_SELECTION": selection,
            "GITHUB_RUN_ID": "99",
            "GH_CALL": str(tmp_path / "gh-call"),
            "RELEASE_COMMIT": "abc123",
            "GITHUB_REPOSITORY": "owner/repository",
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == code
    assert message in result.stdout
    if code == 0:
        attempt = "3" if "attempt 3" in message else "1"
        assert output.read_text().splitlines() == [
            "run=77",
            "commit=abc000",
            "docs=2",
            f"attempt={attempt}",
            "own=success",
        ]
        # The run's own conclusion, for the release notes (#2208).
        assert (tmp_path / "gh-call").read_text() == (
            "run view 77 --repo owner/repository --json conclusion -q .conclusion\n"
        )
    assert ("::warning::" in result.stdout) == ("attempt 3" in message)


def test_release_gate_survives_an_unreadable_own_conclusion(tmp_path):
    """A failed read of the run's own conclusion only drops a notes sentence."""
    script = (
        'python() { printf "77\\tcompleted\\tsuccess\\tabc000\\t0\\t1\\n"; }\n'
        "gh() { return 1; }\n"
        "sleep() { :; }\n" + release_gate()["run"]
    )
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-e", "-c", script],
        env={
            "PATH": os.environ["PATH"],
            "RELEASE_COMMIT": "abc123",
            "GITHUB_REPOSITORY": "owner/repository",
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert output.read_text().splitlines()[-1] == "own=unknown"


DOCS_STEP = "Check the documentation the evidence run did not see"
# What release_evidence.py docs-tests prints alone (a stand-in list).
WHOLE_TESTS = "tests/a.py\ntests/b.py\n"
WHOLE_RUN = [
    "pymarkdown --config .pymarkdown.json scan one.md two.md",
    "pytest tests/a.py tests/b.py --ds=parishkit.stewardship.settings.test "
    "-p no:cacheprovider -q",
]
WHOLE_CHECKS = (
    "checks=pymarkdown on every tracked Markdown file and pytest tests/a.py "
    "tests/b.py, "
)
# The whole check's reason in the release notes when the decision chose it.
OTHER_PATHS = "as paths besides the release files differ from the evidence run's tree"
RELEASE_ANSWER = (
    "release\ndocs/changelog/stewardship.md\ntests/test_release_please.py\n"
)


def run_docs_step(
    tmp_path,
    answer,
    status=0,
    tests=WHOLE_TESTS,
    pytest_status=0,
    commits=("abc000", "abc123"),
    real=False,
):
    """Run release.yml's documentation step, its text unchanged, with shell
    functions standing in for release_evidence.py (``answer`` and
    ``status`` for ``docs-tests --evidence``, ``tests`` for ``docs-tests``
    alone), pymarkdown, pytest and git ls-files. ``commits`` are the
    evidence and tagged commits; with ``real`` the decision is the real
    release_evidence.py's. Return the result, the commands run and the
    step's outputs."""
    calls, output = tmp_path / "calls", tmp_path / "output"
    script = (
        "python() {\n"
        '  case "$1 $2 $3" in\n'
        '    "tools/stewardship-ops/release_evidence.py docs-tests --evidence")\n'
        '      echo "$*" >>"$CALLS.decide"\n'
        '      if test -n "$REAL_PYTHON"; then "$REAL_PYTHON" "$@"; return; fi\n'
        '      printf "%b" "$FAKE_ANSWER"; return "$FAKE_STATUS" ;;\n'
        '    "tools/stewardship-ops/release_evidence.py docs-tests ")\n'
        '      printf "%b" "$FAKE_TESTS" ;;\n'
        '    "-m pymarkdown"*) shift; echo "$*" >>"$CALLS" ;;\n'
        '    "-m pytest"*) shift; echo "$*" >>"$CALLS"; return "$FAKE_PYTEST" ;;\n'
        '    *) echo "unexpected python $*" >&2; return 99 ;;\n'
        "  esac\n"
        "}\n"
        'git() { test "$*" = "ls-files *.md" && echo one.md two.md; }\n'
        + release_step("validate", DOCS_STEP)["run"]
    )
    result = subprocess.run(
        ["bash", "-e", "-c", script],
        # The real decision is run by its repository-relative path.
        cwd=ROOT,
        env={
            "PATH": os.environ["PATH"],
            "CALLS": str(calls),
            "FAKE_ANSWER": answer,
            "FAKE_STATUS": str(status),
            "FAKE_TESTS": tests,
            "FAKE_PYTEST": str(pytest_status),
            "REAL_PYTHON": sys.executable if real else "",
            "EVIDENCE_COMMIT": commits[0],
            "RELEASE_COMMIT": commits[1],
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    ran = calls.read_text().splitlines() if calls.exists() else []
    decide = (tmp_path / "calls.decide").read_text()
    # The decision is always asked about the evidence and tagged commits.
    assert decide == (
        "tools/stewardship-ops/release_evidence.py docs-tests "
        f"--evidence {commits[0]} --commit {commits[1]}\n"
    )
    outputs = output.read_text().splitlines() if output.exists() else []
    return result, ran, outputs


def test_release_docs_check_runs_only_the_release_files_readers(tmp_path):
    """Only the release files differ from the evidence tree: the step lints
    the changed changelogs and runs the tests that read them, says so, and
    names them for the release notes (#3334)."""
    result, ran, outputs = run_docs_step(tmp_path, RELEASE_ANSWER)
    assert result.returncode == 0, result.stdout + result.stderr
    assert ran == [
        "pymarkdown --config .pymarkdown.json scan docs/changelog/stewardship.md",
        "pytest tests/test_release_please.py --ds=parishkit.stewardship.settings.test "
        "-p no:cacheprovider -q",
    ]
    assert "only the release files differ from abc000's tree" in result.stdout
    assert outputs == [
        "checks=pymarkdown on docs/changelog/stewardship.md and pytest "
        "tests/test_release_please.py, as only the release files differ from "
        "the evidence run's tree"
    ]


@pytest.mark.parametrize("markdown", ["", "  "])
def test_release_docs_check_without_changed_markdown_says_so(tmp_path, markdown):
    """No changelog among the differing files (a blank line, spaces
    stripped): no lint, said in the log and in the release notes; the
    readers still run."""
    result, ran, outputs = run_docs_step(
        tmp_path, f"release\n{markdown}\ntests/test_release_please.py\n"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert [call.split()[0] for call in ran] == ["pytest"]
    assert "Markdown lint skipped" in result.stdout
    assert outputs[0].startswith("checks=no Markdown lint (no Markdown differs)")


def test_release_docs_check_runs_the_whole_check_when_other_paths_differ(tmp_path):
    """A "whole" answer (other paths differ) runs the whole check, as
    before, without a warning, and the release notes say why."""
    result, ran, outputs = run_docs_step(tmp_path, "whole\n\ntests/a.py tests/b.py\n")
    assert result.returncode == 0, result.stdout + result.stderr
    assert ran == WHOLE_RUN
    assert "Documentation check: the whole check, as paths besides" in result.stdout
    assert "::warning::" not in result.stdout
    assert outputs == [WHOLE_CHECKS + OTHER_PATHS]


@pytest.mark.parametrize(
    ("answer", "status", "why"),
    [
        # A failed or timed-out decision, even after a "release" line.
        ("", 1, "release_evidence.py docs-tests failed (status 1)"),
        (RELEASE_ANSWER, 1, "release_evidence.py docs-tests failed (status 1)"),
        (RELEASE_ANSWER, 3, "release_evidence.py docs-tests failed (status 3)"),
        # The decision found something off.
        (
            "doubt\n\ntests/a.py tests/b.py\n",
            0,
            "it found a doubt (its log line above says what)",
        ),
        # Unexpected answers, a blank test list among them.
        ("", 0, "an unexpected answer ('')"),
        ("release\n", 0, "its release answer listed no tests"),
        (
            "release\ndocs/changelog/stewardship.md\n\n",
            0,
            "its release answer listed no tests",
        ),
        (
            "release\ndocs/changelog/stewardship.md\n   \n",
            0,
            "its release answer listed no tests",
        ),
        (
            "Release\n\ntests/test_release_please.py\n",
            0,
            "an unexpected answer ('Release')",
        ),
        ("\n" + RELEASE_ANSWER, 0, "an unexpected answer ('')"),
    ],
)
def test_release_docs_check_runs_the_whole_check_on_any_doubt(
    tmp_path, answer, status, why
):
    """Anything but a well-formed "release" or "whole" answer runs the
    whole check, every tracked Markdown file and every documentation test,
    with a warning, and the release notes say the decision failed."""
    result, ran, outputs = run_docs_step(tmp_path, answer, status)
    assert result.returncode == 0, result.stdout + result.stderr
    assert ran == WHOLE_RUN
    assert (
        "::warning::Documentation check: the whole check, as the decision to "
        f"trim it failed: {why}\n"
    ) in result.stdout
    assert outputs == [WHOLE_CHECKS + f"as the decision to trim them failed: {why}"]


def test_release_docs_check_without_commits_is_no_decision(tmp_path):
    """Both commit variables empty: the real release_evidence.py answers
    nothing (status 2), not the plain list a "release" check would read,
    so the step runs the whole check with a warning."""
    result, ran, outputs = run_docs_step(tmp_path, "", commits=("", ""), real=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "needs both --evidence and --commit" in result.stderr
    assert ran == WHOLE_RUN
    why = "release_evidence.py docs-tests failed (status 2)"
    assert (
        "::warning::Documentation check: the whole check, as the decision to "
        f"trim it failed: {why}\n"
    ) in result.stdout
    assert outputs == [WHOLE_CHECKS + f"as the decision to trim them failed: {why}"]


@pytest.mark.parametrize("answer", [RELEASE_ANSWER, "whole\n\nx\n"])
def test_release_docs_check_fails_when_its_tests_fail(tmp_path, answer):
    """A failed documentation test fails the step, trimmed or whole."""
    result, ran, outputs = run_docs_step(tmp_path, answer, pytest_status=1)
    assert result.returncode == 1
    assert ran[-1].startswith("pytest")
    assert outputs == []


def test_release_docs_check_refuses_an_empty_test_list(tmp_path):
    """An empty list would make pytest run the whole tests tree: refused."""
    result, ran, outputs = run_docs_step(tmp_path, "", status=1, tests="")
    assert result.returncode == 1
    assert ran == []
    assert "::error::release_evidence.py docs-tests listed no tests" in result.stdout


def test_release_notes_name_a_re_run_evidence_attempt(tmp_path):
    """The release notes say when the evidence run passed after a re-run.

    They also say when its own conclusion is failure, counted as passed
    because only another product's jobs failed (#2208).
    """
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    (notes,) = [
        step
        for step in release["jobs"]["validate"]["steps"]
        if step.get("name") == "Generate release notes"
    ]
    assert notes["env"]["EVIDENCE_ATTEMPT"] == "${{ steps.evidence.outputs.attempt }}"
    assert notes["env"]["EVIDENCE_OWN"] == "${{ steps.evidence.outputs.own }}"
    for attempt, own, named in (
        ("1", "success", False),
        ("2", "success", True),
        ("1", "failure", False),
        ("1", "unknown", False),
    ):
        result = subprocess.run(
            ["bash", "-e", "-c", NO_MISSED + notes["run"]],
            cwd=tmp_path,
            env={
                "PATH": os.environ["PATH"],
                "GITHUB_REF_NAME": "stewardship-v1.2.3",
                "GITHUB_SERVER_URL": "https://github.com",
                "GITHUB_REPOSITORY": "owner/repository",
                "EVIDENCE_RUN": "77",
                "EVIDENCE_COMMIT": "abc000",
                "EVIDENCE_DOCS": "0",
                "EVIDENCE_ATTEMPT": attempt,
                "EVIDENCE_OWN": own,
                # The step records the notes' checksum (#3216).
                "GITHUB_OUTPUT": os.devnull,
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        text = (tmp_path / "release-notes.md").read_text()
        assert ("passed on attempt 2" in text) == named
        # A run forgiven for another product's jobs says so (#2208).
        assert ("jobs owned by another product failed" in text) == (own == "failure")


# The notes step asks release_please.py first what the changelog misses
# (tests/test_release_please.py); here, nothing.
NO_MISSED = "python() { :; }\n"
WARNING = (
    "Sync's fast tests failed on this tag; its code in parishkit.sync, which "
    "this release does not ship, may be broken"
)


@pytest.mark.parametrize(
    ("status", "printed", "checks", "warning"),
    [
        (0, "ruff check .; pytest tests\n\n", "ruff check .; pytest tests", ""),
        (0, "", "", ""),
        (
            0,
            f"ruff check .; pytest tests\n{WARNING}\n",
            "ruff check .; pytest tests",
            WARNING,
        ),
        (1, "", None, None),
        (3, "timed out: ruff check . (limit 600 s, elapsed 601 s)\n", None, None),
    ],
)
def test_release_recheck_step_records_what_ran_or_fails(
    tmp_path, status, printed, checks, warning
):
    """The re-check step passes the evidence and tagged commits (#2208).

    It records what release_evidence.py ran and its warning for the notes,
    and annotates the warning: another product's failed fast tests never
    fail a Stewardship release. A failed ruff or boundary check (exit 1)
    or a timeout (3) fails the step. Its own limit sits above recheck's
    inner ones (so a hung call is named first), and the job's covers it.
    """
    step = release_step(
        "validate", "Re-check the tagged tree for another product's changes"
    )
    assert step["timeout-minutes"] == 65
    calls = tmp_path / "calls"
    output = tmp_path / "output"
    (tmp_path / "printed").write_text(printed)
    script = (
        f'python() {{ echo "$*" >"{calls}"; cat "{tmp_path / "printed"}"; '
        f"return {status}; }}\n" + step["run"]
    )
    result = subprocess.run(
        ["bash", "-e", "-c", script],
        env={
            "PATH": os.environ["PATH"],
            "EVIDENCE_COMMIT": "aaa",
            "RELEASE_COMMIT": "bbb",
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == status, result.stderr
    assert calls.read_text().split() == [
        "tools/stewardship-ops/release_evidence.py",
        "recheck",
        "--evidence",
        "aaa",
        "--commit",
        "bbb",
    ]
    if status == 0:
        assert output.read_text() == f"checks={checks}\nwarning={warning}\n"
        assert ("::warning::" + WARNING in result.stdout) == bool(warning)
    else:
        assert not output.exists()


def test_release_long_steps_have_their_own_limits():
    """Each long step ends as a named step timeout, inside the job's limit.

    The evidence wait (160 polls with bounded calls, since a release starts
    its own full run, #3241), the documentation checks and the re-check each
    have one; the job's covers them all plus checkout and installation,
    within GitHub's six hours for a job.
    """
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    job = release["jobs"]["validate"]
    steps = {step.get("id"): step for step in job["steps"] if step.get("id")}
    limits = {
        name: steps[name]["timeout-minutes"] for name in ("evidence", "docs", "recheck")
    }
    assert limits == {"evidence": 210, "docs": 30, "recheck": 65}
    assert "for attempt in $(seq 1 160); do" in steps["evidence"]["run"]
    # About 15 minutes for checkout and installation.
    assert 360 > job["timeout-minutes"] >= sum(limits.values()) + 15


@pytest.mark.parametrize(("elapsed", "status"), [(0, 9), (200 * 60, 1)])
def test_the_evidence_wait_prints_its_advice_before_its_limit(elapsed, status):
    """Slow polls end the loop by itself, ten minutes before the step's limit,
    which would end it without a word (#3454)."""
    gate = release_gate()
    assert gate["timeout-minutes"] == 200 + 10
    stubs = f"""SECONDS={elapsed}
    python() {{ echo "77 in_progress - abc 0 1"; }}
    sleep() {{ exit 9; }}
    """
    ran = subprocess.run(
        ["bash", "-e", "-c", stubs + gate["run"]],
        env={"PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert ran.returncode == status, ran.stderr
    assert ("The version is not spent." in ran.stdout) == (status == 1)


def test_release_notes_name_rechecks_only_when_some_ran(tmp_path):
    """The notes name the re-check's checks only when some ran (#2208).

    A warning (another product's fast tests failed) gets its own line.
    """
    notes = release_step("validate", "Generate release notes")
    for checks, warning in (
        ("", ""),
        ("ruff check .; pytest tests", ""),
        ("ruff check .; pytest tests", WARNING),
    ):
        ran = subprocess.run(
            ["bash", "-e", "-c", NO_MISSED + notes["run"]],
            cwd=tmp_path,
            env={
                "PATH": os.environ["PATH"],
                "GITHUB_REF_NAME": "stewardship-v1.2.3",
                "GITHUB_SERVER_URL": "https://github.com",
                "GITHUB_REPOSITORY": "owner/repository",
                "EVIDENCE_RUN": "77",
                "EVIDENCE_COMMIT": "abc000",
                "EVIDENCE_DOCS": "1",
                "RECHECKS": checks,
                "RECHECK_WARNING": warning,
                # The step records the notes' checksum (#3216).
                "GITHUB_OUTPUT": os.devnull,
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert ran.returncode == 0, ran.stderr
        text = (tmp_path / "release-notes.md").read_text()
        named = f"paths owned by another product: {checks}." in text
        assert named == bool(checks)
        assert (f"Warning: {WARNING}." in text) == bool(warning)


def test_release_gate_waits_for_a_pending_run(tmp_path):
    """A queued or in-progress deciding run is polled until it completes."""
    counter = tmp_path / "count"
    script = (
        "python() {\n"
        f'  n=$(cat "{counter}" 2>/dev/null || echo 0); echo $((n + 1)) >"{counter}"\n'
        '  if [ "$n" -lt 2 ]; then printf "7\\tin_progress\\t-\\tabc\\t0\\n"; '
        'else printf "7\\tcompleted\\tsuccess\\tabc\\t0\\n"; fi\n'
        "}\ngh() { echo success; }\nsleep() { :; }\n" + release_gate()["run"]
    )
    result = subprocess.run(
        ["bash", "-e", "-c", script],
        env={
            "PATH": os.environ["PATH"],
            "RELEASE_COMMIT": "abc",
            "GITHUB_REPOSITORY": "owner/repository",
            "GITHUB_OUTPUT": str(tmp_path / "output"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.count("in_progress; waiting.") == 2


MAIN_CHECK = "main-tree-evidence"
MAIN_CHECK_STEP = "Report full CI evidence for main's tree"
MAIN_EVIDENCE = ROOT / "tools/ci/main-evidence.sh"
NIGHTLY = ROOT / ".github/workflows/nightly-evidence.yml"


def main_check():
    """ci.yml's main-tree-evidence job (#158)."""
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    return ci["jobs"][MAIN_CHECK]


def test_a_push_to_main_only_checks_for_full_run_evidence():
    """A push to main runs one cheap job that asks the release gate's rule.

    It needs no other job, installs nothing and never dispatches (#2787),
    so it needs no actions: write; the workflow's push concurrency group
    (pinned in test_browser_ci.py) cancels it when a newer push arrives.
    """
    job = main_check()
    assert "needs" not in job and "concurrency" not in job
    assert job["permissions"] == {"contents": "read", "actions": "read"}
    assert job["timeout-minutes"] == 15
    checkout, step = job["steps"]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {"fetch-depth": 0, "persist-credentials": False}
    assert step["name"] == MAIN_CHECK_STEP
    assert step["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "MAIN_COMMIT": "${{ github.sha }}",
    }
    assert step["run"] == 'tools/ci/main-evidence.sh report "${MAIN_COMMIT}"'
    assert os.access(MAIN_EVIDENCE, os.X_OK)
    text = MAIN_EVIDENCE.read_text()
    assert text.startswith("#!/usr/bin/env bash\n")
    assert 'python3 "${evidence}" select' in text
    assert '--commit "${commit}"' in text
    assert '--product "${product}"' in text


def test_ci_never_dispatches_after_a_merge():
    """No ci.yml job dispatches a run or may (#2787): no backfill per merge.

    The nightly evidence workflow dispatches main's full run instead.
    """
    text = (ROOT / ".github/workflows/ci.yml").read_text()
    code = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in code if "gh workflow run" in line]
    ci = yaml.safe_load(text)
    # The one job that may write to Actions stops a pull request's run whose
    # validate failed (#3334; test_quality_paths.py pins what it does).
    writers = {
        name: job["if"]
        for name, job in ci["jobs"].items()
        if job.get("permissions", {}).get("actions") == "write"
    }
    assert list(writers) == ["stop-heavy-jobs"]
    assert "github.event_name == 'pull_request' && " in writers["stop-heavy-jobs"]


def test_nightly_evidence_runs_once_a_night_before_the_release_cutoff():
    """One scheduled check a night, plus the coordinator's dispatch (#2787).

    06:23 UTC is at least an hour before the release cutoff (about 03:23 US
    Eastern) in both EST and EDT. The dispatched ci.yml run has a unique,
    never-cancelled group, so no push to main cancels it and withdraws its
    commit's evidence; the checks themselves share one uncancelled group, so
    a manual check during the scheduled one sees its dispatch.
    """
    from datetime import UTC, datetime
    from zoneinfo import ZoneInfo

    workflow = yaml.safe_load(NIGHTLY.read_text())
    # PyYAML's YAML 1.1 resolver treats the Actions `on` key as a boolean.
    assert workflow[True] == {
        "schedule": [{"cron": "23 6 * * *"}],
        "workflow_dispatch": None,
    }
    cron = workflow[True]["schedule"][0]["cron"]
    minute, hour = (int(field) for field in cron.split()[:2])
    cutoff = 3 * 60 + 23
    for month in (1, 7):
        local = datetime(2027, month, 15, hour, minute, tzinfo=UTC).astimezone(
            ZoneInfo("America/New_York")
        )
        assert 60 <= cutoff - (local.hour * 60 + local.minute) <= 120, local
    assert workflow["permissions"] == {"contents": "read"}
    assert workflow["concurrency"] == {
        "group": "nightly-evidence",
        "cancel-in-progress": False,
    }
    (job,) = workflow["jobs"].values()
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    checkout, step = job["steps"]
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"] == {
        "ref": "main",
        "fetch-depth": 0,
        "persist-credentials": False,
    }
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}
    assert step["run"] == "tools/ci/main-evidence.sh nightly"
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    assert ci["concurrency"]["group"].endswith("|| github.run_id }}")
    assert ci["concurrency"]["cancel-in-progress"] == (
        "${{ github.event_name != 'workflow_dispatch' }}"
    )


def dispatch_call(product):
    """The gh call that dispatches a full run of PRODUCT ("all" for every one)."""
    return (
        "gh workflow run ci.yml --repo owner/repository --ref main "
        f"-f jobs=all -f product={product}"
    )


SLEEP = "sleep 10"
LS_REMOTE = "git ls-remote origin refs/heads/main"
FETCH = "git fetch --quiet --no-tags origin +refs/heads/main:refs/remotes/origin/main"
NONE = ""
PASSED = "7\tcompleted\tsuccess\tabc\t0\t1"
FAILED = "7\tcompleted\tfailure\tabc\t0\t1"
PENDING = "7\tin_progress\t-\tabc\t0\t1"
GONE = "7\tunreadable\tsuccess\tgone\t0\t1"

# Shell functions standing in for python3, git and gh in main-evidence.sh.
# Each answers from a file, one line per call, the last line repeating:
# answers-PRODUCT for python3's select (FAIL is a failed call) and heads for
# git ls-remote (FAIL fails it; an empty line lists no main). Each call is
# logged; python3 logs "PRODUCT COMMIT" to asked, git and gh to events.
MAIN_EVIDENCE_STUBS = """
next_answer() {
  local answer
  answer=$(head -n 1 "$1")
  if [ "$(wc -l <"$1")" -gt 1 ]; then
    tail -n +2 "$1" >"$1.next"
    mv "$1.next" "$1"
  fi
  printf '%s\\n' "$answer"
}
python3() {
  local product="" commit="" previous="" answer
  for arg in "$@"; do
    if [ "$previous" = --product ]; then product=$arg; fi
    if [ "$previous" = --commit ]; then commit=$arg; fi
    previous=$arg
  done
  echo "$product $commit" >>"$STUB_DIR/asked"
  answer=$(next_answer "$STUB_DIR/answers-$product")
  if [ "$answer" = FAIL ]; then return 1; fi
  printf '%s\\n' "$answer"
}
git() {
  local head
  echo "git $*" >>"$STUB_DIR/events"
  if [ "$1" = fetch ]; then
    if [ "${FAKE_FETCH:-}" = FAIL ]; then return 1; fi
    return 0
  fi
  head=$(next_answer "$STUB_DIR/heads")
  if [ "$head" = FAIL ]; then return 128; fi
  if [ -n "$head" ]; then printf '%s\\trefs/heads/main\\n' "$head"; fi
}
gh() {
  echo "gh $*" >>"$STUB_DIR/events"
  if [ "${FAKE_GH:-}" = FAIL ]; then return 1; fi
}
sleep() { echo "sleep $*" >>"$STUB_DIR/events"; }
"""


def run_main_evidence(tmp_path, args, stewardship, sync, heads=("abc",), env=None):
    """Run tools/ci/main-evidence.sh with stubs; return (result, events, asked).

    The script is sourced after the stubs, so its calls reach them, and it
    keeps its own path for finding release_evidence.py.
    """
    for product, selections in (("stewardship", stewardship), ("sync", sync)):
        (tmp_path / f"answers-{product}").write_text(
            "".join(f"{line}\n" for line in selections)
        )
    (tmp_path / "heads").write_text("".join(f"{head}\n" for head in heads))
    stubs = tmp_path / "stubs.sh"
    stubs.write_text(MAIN_EVIDENCE_STUBS)
    result = subprocess.run(
        [
            "bash",
            "-c",
            '. "$STUBS"; . "$SCRIPT" "$@"',
            "main-evidence.sh",
            *args,
        ],
        env={
            "PATH": os.environ["PATH"],
            "STUBS": str(stubs),
            "SCRIPT": str(MAIN_EVIDENCE),
            "STUB_DIR": str(tmp_path),
            "GITHUB_REPOSITORY": "owner/repository",
            **(env or {}),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    events = tmp_path / "events"
    asked = tmp_path / "asked"
    return (
        result,
        events.read_text().splitlines() if events.exists() else [],
        asked.read_text().splitlines() if asked.exists() else [],
    )


@pytest.mark.parametrize(
    "selections,code,message",
    [
        ([PASSED], 0, "full CI run 7 passed"),
        (["7\tcompleted\tsuccess\ttrain\t2\t1"], 0, "(2 paths differ"),
        (["7\tcompleted\tsuccess\tabc\t0\t2"], 0, "passed on attempt 2"),
        ([FAILED], 1, "did not pass (failure)"),
        (["7\tcompleted\tcancelled\tabc\t0\t1"], 1, "did not pass (cancel"),
        # A pending run is noted, never waited for: its result is the signal.
        ([PENDING], 0, "::notice::stewardship: full"),
        (["7\tqueued\t-\ttrain\t0\t1"], 0, "is queued"),
        # No run: noted for the nightly run, never dispatched (#2787).
        ([NONE], 0, "for stewardship sync yet. The nightly evidence run"),
        ([GONE], 0, "cannot be fetched"),
    ],
)
def test_main_check_acts_on_the_deciding_run(tmp_path, selections, code, message):
    """Pass, note or fail by the deciding run; never wait or dispatch.

    Both products get the same answers here, as they do from one
    "CI (jobs: all)" run; the per-product cases follow.
    """
    result, events, asked = run_main_evidence(
        tmp_path, ["report", "abc"], selections, selections
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert message in result.stdout
    assert events == []
    assert asked == ["stewardship abc", "sync abc"]


@pytest.mark.parametrize(
    "stewardship,sync,code,message",
    [
        # A Sync-only push: Stewardship's run still covers main's tree.
        ([PASSED], [NONE], 0, "at abc for sync yet"),
        ([NONE], [PASSED], 0, "at abc for stewardship yet"),
        ([PENDING], [NONE], 0, "at abc for sync yet"),
        # The deciding run failed only for Sync: the job fails, naming Sync.
        ([PASSED], [FAILED], 1, "newest sync full CI run"),
        # A failure also names what no run covers.
        ([FAILED], [NONE], 1, "for sync either"),
        ([FAILED], [FAILED], 1, "newest stewardship full CI run"),
        # A failed lookup is never read as "no run".
        ([PASSED], ["FAIL"], 1, "Cannot look up the sync full CI run"),
        ([NONE], ["FAIL"], 1, "Cannot look up the sync full CI run"),
    ],
)
def test_main_check_covers_each_product(tmp_path, stewardship, sync, code, message):
    """Every product is asked; none is dispatched, whatever the answers."""
    result, events, asked = run_main_evidence(
        tmp_path, ["report", "abc"], stewardship, sync
    )
    assert result.returncode == code, result.stdout + result.stderr
    assert message in result.stdout
    assert events == []
    assert asked == ["stewardship abc", "sync abc"]


@pytest.mark.parametrize("name", ["main-evidence.sh", "release-unpublished.sh"])
def test_the_workflows_scripts_pass_shellcheck(name):
    """Each passes shellcheck at default severity, as ops scripts do."""
    script = MAIN_EVIDENCE.with_name(name)
    assert os.access(script, os.X_OK)
    assert subprocess.run(["bash", "-n", str(script)]).returncode == 0
    if shutil.which("shellcheck") is None:
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail("the CI runner lacks shellcheck")
        pytest.skip("shellcheck is not installed")
    result = subprocess.run(
        ["shellcheck", "-s", "bash", str(script)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(
    "args", [[], ["report"], ["report", "a", "b"], ["nightly", "x"], ["backfill"]]
)
def test_main_evidence_refuses_unknown_usage(tmp_path, args):
    """A wrong mode or argument count does nothing but print the usage."""
    result, events, asked = run_main_evidence(tmp_path, args, [PASSED], [PASSED])
    assert result.returncode == 2, result.stdout + result.stderr
    assert "usage:" in result.stderr
    assert (events, asked) == ([], [])


@pytest.mark.parametrize(
    "stewardship,sync",
    [
        # Every product covered, passed or pending: no second run, which as
        # the newest would decide and could withdraw the evidence.
        ([PASSED], [PASSED]),
        ([PENDING], [PASSED]),
        (["7\tqueued\t-\ttrain\t0\t1"], ["7\tqueued\t-\ttrain\t0\t1"]),
    ],
)
def test_nightly_skips_a_covered_head(tmp_path, stewardship, sync):
    """A head every product's evidence covers gets no nightly run."""
    result, events, asked = run_main_evidence(tmp_path, ["nightly"], stewardship, sync)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "no nightly run is needed" in result.stdout
    assert events == [LS_REMOTE, FETCH]
    assert asked == ["stewardship abc", "sync abc"]


@pytest.mark.parametrize(
    "stewardship,sync,product,title",
    [
        # The second answer is the dispatched run, listed at the first poll.
        ([NONE, PENDING], [NONE, PENDING], "all", "CI (jobs: all)"),
        ([GONE, PENDING], [GONE, PENDING], "all", "CI (jobs: all)"),
        # Only the uncovered product runs: a "CI (jobs: all)" run would also
        # become the covered product's deciding run and could withdraw or
        # delay its evidence mid-release.
        ([PASSED], [NONE, PENDING], "sync", "CI (sync: all)"),
        ([NONE, PENDING], [PENDING], "stewardship", "CI (stewardship: all)"),
    ],
)
def test_nightly_dispatches_only_the_uncovered_products(
    tmp_path, stewardship, sync, product, title
):
    """An uncovered head gets one dispatch on main, of what no run covers."""
    result, events, asked = run_main_evidence(tmp_path, ["nightly"], stewardship, sync)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"({title}) was dispatched on main" in result.stdout
    assert "not listed yet" not in result.stdout
    assert events == [LS_REMOTE, FETCH, LS_REMOTE, dispatch_call(product), SLEEP]
    assert asked == ["stewardship abc", "sync abc"] * 2


def test_nightly_warns_when_its_run_is_not_listed(tmp_path):
    """A dispatched run that never shows up is waited for, then warned about."""
    result, events, _ = run_main_evidence(tmp_path, ["nightly"], [NONE], [NONE])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning::The dispatched run is not listed yet" in result.stdout
    assert events == [LS_REMOTE, FETCH, LS_REMOTE, dispatch_call("all")] + [SLEEP] * 6


def test_nightly_fails_a_dispatch_gh_refuses(tmp_path):
    """A failed gh workflow run fails the check with an annotation."""
    result, events, _ = run_main_evidence(
        tmp_path, ["nightly"], [NONE], [NONE], env={"FAKE_GH": "FAIL"}
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "::error::Cannot dispatch the nightly full CI run (CI (jobs: all))" in (
        result.stdout
    )
    assert events == [LS_REMOTE, FETCH, LS_REMOTE, dispatch_call("all")]


@pytest.mark.parametrize(
    "stewardship,sync,message,dispatched",
    [
        ([FAILED], [PASSED], "newest stewardship full CI run", None),
        ([PASSED], [FAILED], "newest sync full CI run", None),
        # A failed product gets no run (a retry could hide a real failure),
        # but the other, uncovered product still gets its own.
        ([FAILED], [NONE, PENDING], "no nightly run was dispatched for it", "sync"),
        (
            [NONE, PENDING],
            ["FAIL"],
            "Cannot look up the sync full CI run",
            "stewardship",
        ),
    ],
)
def test_nightly_refuses_to_retest_a_failed_tree(
    tmp_path, stewardship, sync, message, dispatched
):
    """A failed deciding run or lookup fails the check and gets no run."""
    result, events, _ = run_main_evidence(tmp_path, ["nightly"], stewardship, sync)
    assert result.returncode == 1, result.stdout + result.stderr
    assert message in result.stdout
    after = [] if dispatched is None else [LS_REMOTE, dispatch_call(dispatched), SLEEP]
    assert events == [LS_REMOTE, FETCH, *after]


@pytest.mark.parametrize(
    "stewardship,sync,product",
    [
        ([PASSED], [NONE], "sync"),
        ([NONE], [PENDING], "stewardship"),
        ([NONE], [NONE], "all"),
    ],
)
def test_main_check_names_the_dispatch_that_would_cover(
    tmp_path, stewardship, sync, product
):
    """The report's notice names the one-product dispatch when one is missing."""
    result, _, _ = run_main_evidence(tmp_path, ["report", "abc"], stewardship, sync)
    assert result.returncode == 0, result.stdout + result.stderr
    command = f"gh workflow run ci.yml --ref main -f jobs=all -f product={product}"
    assert command in result.stdout


def test_nightly_checks_a_head_that_moved_during_the_check(tmp_path):
    """A dispatch tests main's head when it runs, so a moved head is re-checked.

    The new head is covered here, so nothing is dispatched for either.
    """
    result, events, asked = run_main_evidence(
        tmp_path, ["nightly"], [NONE, PASSED], [NONE, PASSED], heads=("abc", "new")
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "main moved from abc to new during the check" in result.stdout
    assert events == [LS_REMOTE, FETCH, LS_REMOTE, LS_REMOTE, FETCH]
    assert asked == ["stewardship abc", "sync abc", "stewardship new", "sync new"]


def test_nightly_gives_up_when_main_keeps_moving(tmp_path):
    """Three moved heads in a row fail the check without dispatching."""
    heads = ("a", "b", "c", "d", "e", "f")
    result, events, _ = run_main_evidence(
        tmp_path, ["nightly"], [NONE], [NONE], heads=heads
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "main kept moving" in result.stdout
    assert events == [LS_REMOTE, FETCH, LS_REMOTE] * 3


@pytest.mark.parametrize(
    "heads,env,message,events",
    [
        (("FAIL",), {}, "Cannot read main's head", [LS_REMOTE]),
        (("",), {}, "origin reports no main branch", [LS_REMOTE]),
        (("abc",), {"FAKE_FETCH": "FAIL"}, "Cannot fetch main", [LS_REMOTE, FETCH]),
        # The second read, just before the dispatch, fails: no dispatch.
        (("abc", "FAIL"), {}, "Cannot read main's head", [LS_REMOTE, FETCH, LS_REMOTE]),
    ],
)
def test_nightly_fails_when_main_cannot_be_read(tmp_path, heads, env, message, events):
    """An unreadable main fails the check; it never reads as moved or covered."""
    result, logged, _ = run_main_evidence(
        tmp_path, ["nightly"], [NONE], [NONE], heads=heads, env=env
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert message in result.stdout
    assert logged == events


@pytest.mark.parametrize("lock", ["stewardship.txt", "dev.txt"])
def test_build_lock_is_pinned_and_compatible_with_runtime_lock(lock):
    """Installing runtime tools cannot replace shared build dependencies with drift."""
    build = locked_requirements("stewardship-build.txt")
    runtime = locked_requirements(lock)
    assert {"hatchling", "editables"} <= build.keys()
    for name, requirement in build.items():
        pins = list(requirement.specifier)
        assert len(pins) == 1 and pins[0].operator == "=="
        assert "*" not in pins[0].version
        if name in runtime:
            assert requirement.specifier == runtime[name].specifier


def lock_command(name):
    """The ``uv pip compile`` arguments a lock's header records."""
    return (ROOT / "requirements" / name).read_text().splitlines()[1].split()


def test_image_lock_is_compiled_from_stewardships_extra_alone():
    """The image installs requirements/stewardship.txt, compiled from the base
    dependencies and the stewardship extra only, never --all-extras (#2494).
    It is constrained (-c) to the development lock, which has every extra
    and which requirements.txt constrains CI to (Sync's test_image.py checks
    that -c line), so the image's pins are versions CI tested."""
    command = lock_command("stewardship.txt")
    assert "--all-extras" not in command
    extras = [command[i + 1] for i, word in enumerate(command) if word == "--extra"]
    assert extras == ["stewardship"]
    assert command[command.index("-c") + 1] == "requirements/dev.txt"
    assert "--all-extras" in lock_command("dev.txt")


def test_image_lock_holds_no_package_only_another_extra_needs():
    """Packages the other extras name (pytest, ruff, pydantic, slack-sdk, the
    Google API client and so on) stay out of the image unless the base
    dependencies or the stewardship extra need them too."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]

    def names(requirements):
        """Normalized names of requirement strings, skipping parishkit itself."""
        found = {canonicalize_name(Requirement(text).name) for text in requirements}
        return found - {"parishkit"}

    extras = project["optional-dependencies"]
    wanted = names(project["dependencies"] + extras["stewardship"])
    others = set().union(*(names(extras[name]) for name in extras)) - wanted
    assert {"pytest", "ruff", "pydantic", "slack-sdk"} <= others
    assert wanted <= locked_requirements("stewardship.txt").keys()
    assert not others & locked_requirements("stewardship.txt").keys()


def test_image_and_development_locks_pin_shared_packages_alike():
    """CI tests the development lock's versions, so every package the image
    lock pins has the same version and marker there; the image lock is a
    subset of what CI ran."""
    image = locked_requirements("stewardship.txt")
    development = locked_requirements("dev.txt")
    assert image.keys() <= development.keys()
    for name, requirement in image.items():
        assert str(requirement) == str(development[name]), name


def test_google_auth_specifier_is_shared_with_the_google_extra():
    """Stewardship lists google-auth itself (Workspace mail and the Drive
    backup import it); it must not drift from the google extra's range."""
    extras = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"][
        "optional-dependencies"
    ]
    specifiers = {
        name: {
            str(Requirement(text))
            for text in extras[name]
            if canonicalize_name(Requirement(text).name) == "google-auth"
        }
        for name in ("stewardship", "google")
    }
    assert specifiers["stewardship"] == specifiers["google"] != set()


def test_docker_and_checkout_share_build_lock():
    """The Docker install remains the same locked, non-isolated build approach."""
    dockerfile = (ROOT / "deploy/stewardship/Dockerfile").read_text()
    backend = (
        "python -m pip install --no-cache-dir -r requirements/stewardship-build.txt"
    )
    editable = (
        "python -m pip install --no-cache-dir --no-deps --no-build-isolation -e ."
    )
    assert dockerfile.index(backend) < dockerfile.index(editable)


def test_builds_without_a_target_get_the_application_stage():
    """The shipped stage is the Dockerfile's last, so a build without
    --target is the application image (#2494), and no build that ships or
    checks that image passes one: release.yml's, the security scan's, CI's
    operational job's, and the dev-deploy and local VM tools'."""
    lines = (ROOT / "deploy/stewardship/Dockerfile").read_text().splitlines()
    stages = [line.split() for line in lines if line.startswith("FROM ")]
    assert stages[0][-2:] == ["AS", "application"]
    assert stages[-1] == ["FROM", "application"]
    workflows = {
        name: yaml.safe_load((ROOT / ".github/workflows" / name).read_text())
        for name in ("release.yml", "security-scan.yml", "ci.yml")
    }
    builds = {
        (name, job_name, step.get("name")): step["run"]
        for name, workflow in workflows.items()
        for job_name, job in workflow["jobs"].items()
        for step in job.get("steps", ())
        if "docker build" in step.get("run", "")
        and "deploy/stewardship/Dockerfile " in step["run"]
    }
    assert set(builds) == {
        ("release.yml", "publish-image", "Build the application image"),
        ("security-scan.yml", "images", "Build or pull the image"),
        ("ci.yml", "stewardship-operational", "Build development application image"),
    }
    for key, run in builds.items():
        assert "--target" not in run, key
    for tool in ("stewardship-dev-deploy.sh", "stewardship-local-vm.sh"):
        text = (ROOT / "tools" / tool).read_text()
        assert 'deploy/stewardship/Dockerfile" ' in text, tool
        assert "--target" not in text, tool


def test_postgresql_repository_fetches_retry_and_stay_verified():
    """Transient DNS/network errors retry; the signing key is still digest-checked."""
    dockerfile = (ROOT / "deploy/stewardship/Dockerfile").read_text()
    fetch = dockerfile.index("https://www.postgresql.org/media/keys/ACCC4CF8.asc")
    curl = dockerfile.rindex("curl ", 0, fetch)
    retries = "--retry 5 --retry-all-errors --retry-delay 3 --connect-timeout 20"
    assert retries in dockerfile[curl:fetch]
    assert fetch < dockerfile.index("sha256sum -c -")
    # The apt calls that reach the pgdg repository retry their downloads too.
    pgdg = dockerfile[dockerfile.index("/etc/apt/sources.list.d/pgdg.list") :]
    assert "apt-get -o Acquire::Retries=5 update" in pgdg
    assert "apt-get -o Acquire::Retries=5 install" in pgdg


def test_the_image_takes_debian_security_updates_before_pgdg():
    """The build upgrades the base's Debian packages (#2692).

    The pinned base digest lags Debian's security fixes, and the scan fails
    on a fixed High finding, so the first apt step upgrades what the base
    has. It runs before the pgdg repository is added, so it can only move
    Debian's own packages.
    """
    text = (ROOT / "deploy/stewardship/Dockerfile").read_text()
    # Whole instructions, comments dropped, continuation lines joined.
    joined = re.sub(r"\\\n", " ", text)
    runs = [
        " ".join(line.split())
        for line in joined.splitlines()
        if line.strip().startswith("RUN ") and "apt-get" in line
    ]
    assert len(runs) == 1, runs
    run = runs[0]
    assert run.startswith(
        "RUN apt-get -o Acquire::Retries=5 update"
        " && apt-get -o Acquire::Retries=5 upgrade -y --no-install-recommends && "
    ), run
    assert run.index("upgrade -y") < run.index("/etc/apt/sources.list.d/pgdg.list")
    assert run.endswith("&& rm -rf /var/lib/apt/lists/*"), run
    assert "dist-upgrade" not in text


def test_root_and_stewardship_build_exclusions_stay_synchronized():
    """Specialized ignore support cannot change the default-deny context policy."""
    fallback = (ROOT / ".dockerignore").read_text()
    specialized = (ROOT / "deploy/stewardship/Dockerfile.dockerignore").read_text()
    assert fallback == specialized
    rules = [
        line for line in fallback.splitlines() if line and not line.startswith("#")
    ]
    assert rules[0] == "**"
    # The two exclusions after the re-includes keep Statements, a desktop app
    # (#3413), and Sync, a separate product with its own image (#2208), out
    # of Stewardship's. They must stay last, or a later re-include could
    # readmit their files.
    assert rules[-2:] == ["src/parishkit/statements/**", "src/parishkit/sync/**"]
    rules = rules[:-2]
    assert all(line.startswith("!") for line in rules[1:])
    # Re-including a directory implicitly admits unlisted descendants, too.
    assert not any(line.endswith("/") for line in rules)
    assert "!**" not in rules and "!src/**" not in rules
    assert "!src/parishkit/stewardship/accounts/timezone_names_v1.txt" in rules
    assert "!src/**/*.txt" not in rules
    assets = tuple((ROOT / "src/parishkit/stewardship/schema").glob("*.sql"))
    assert {"functions.sql", "exports.sql"} <= {asset.name for asset in assets}
    for asset in assets:
        assert f"!{asset.relative_to(ROOT).as_posix()}" in rules
    assert "!src/**/*.sql" not in rules
    assert "!src/parishkit/stewardship/schema/*.sql" not in rules


@pytest.mark.parametrize("document", ["README.md", "docs/development/stewardship.md"])
def test_checkout_instructions_match_ci_installation(document):
    """Documented pip installs use the same ordered commands as the CI baseline."""
    text = (ROOT / document).read_text()
    assert "\n".join(INSTALL_COMMANDS) in text
    assert "python -m pip install -r requirements.txt" not in text


@pytest.mark.parametrize(
    "step_name", ["Scoped line and branch coverage", "Migration drift"]
)
def test_readme_documents_ci_validation_commands(step_name):
    """Local validation includes CI's coverage gates and test-settings drift check."""
    definition = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    step = next(
        step
        for job in definition["jobs"].values()
        for step in job["steps"]
        if step.get("name") == step_name
    )
    if step_name == "Scoped line and branch coverage":
        # CI shards and combines; locally the serial runner is the equivalent
        # full run through the same manifest and coverage floors.
        step = {
            "run": "python -m parishkit.stewardship.quality --postgresql "
            '--report "$RUNNER_TEMP/stewardship-coverage.json"'
        }
    readme = (ROOT / "README.md").read_text()
    validation = readme.split("### Local validation (matching CI)\n", 1)[1].split(
        "\n### ", 1
    )[0]
    # Each command of a multi-line step is one documented line.
    for command in step["run"].strip().splitlines():
        command = command.replace(
            '"$RUNNER_TEMP/stewardship-coverage.json"',
            "/absolute/temporary/path/coverage.json",
        )
        if step.get("env"):
            prefix = " ".join(f"{key}={value}" for key, value in step["env"].items())
            command = f"{prefix} {command}"
        assert command in validation
    assert "docs/development/stewardship-compose.md#validation" in validation


@pytest.mark.parametrize(
    ("workflow", "job"),
    [
        ("ci.yml", "stewardship-compose-core"),
        ("ci.yml", "stewardship-operational"),
        ("release.yml", "publish-image"),
    ],
)
def test_ci_docker_jobs_pull_docker_hub_through_the_mirror(workflow, job):
    """Jobs that pull or build images first point the daemon at the mirror.

    Anonymous Docker Hub pulls hit its rate limit (#892), so the mirror step
    must precede the first docker step in every job that runs docker.
    """
    steps = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())["jobs"][
        job
    ]["steps"]
    runs = [step.get("run", "") for step in steps]
    mirror = runs.index("tools/ci-docker-mirror.sh")
    first_docker = next(i for i, run in enumerate(runs) if "docker " in run)
    assert mirror < first_docker
    script = ROOT / "tools/ci-docker-mirror.sh"
    assert os.access(script, os.X_OK)
    text = script.read_text()
    assert '"registry-mirrors" = [$mirror]' in text
    # Mirrors apply only to the classic image store (#892).
    assert '.features."containerd-snapshotter" = false' in text
    # The runner's own Docker Hub login is dropped, and no other one (#3323).
    assert [line for line in text.splitlines() if line.startswith("docker log")] == [
        "docker logout"
    ]


def test_ci_service_images_use_the_mirror_with_the_runtime_digests():
    """Service containers name the mirror but pin the runtime's exact digests.

    Services start before any step can configure a daemon mirror, so they
    name mirror.gcr.io directly; the digest keeps the bytes identical.
    """
    from parishkit.stewardship.runtime_topology import POSTGRES_IMAGE, VALKEY_IMAGE

    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    expected = {
        "postgres": "mirror.gcr.io/library/" + POSTGRES_IMAGE,
        "valkey": "mirror.gcr.io/" + VALKEY_IMAGE,
    }
    images = [
        service["image"]
        for job in workflow["jobs"].values()
        for service in job.get("services", {}).values()
    ]
    assert images
    for image in images:
        assert image in expected.values(), image


PACKAGE = ROOT / "src/parishkit"
# A module the reach tests inject code as (see injected_units).
INJECTED = "stewardship/injected_reach.py"
# The unit (see package_units) for a module's import-time code.
MODULE_BODY = "<module>"
# Imports in the image's package code (src/parishkit minus Sync) whose
# distributions the image lock deliberately lacks (#2494), keyed by file, the
# top-level function or class that holds the import (MODULE_BODY for a
# module-level one) and the top-level package. Each is a CI-host tool or a
# lazy import in code Stewardship never reaches, which
# test_stewardship_never_reaches_a_package_the_image_lacks checks.
IMAGE_LOCK_EXEMPT_IMPORTS = {
    # CI's coverage runner and pytest plugin, run on the host with
    # requirements.txt installed (and in the tests stage), never in a service.
    ("stewardship/quality_ci.py", MODULE_BODY, "coverage"),
    ("stewardship/quality_pytest.py", MODULE_BODY, "pytest"),
    # Slack logging for the other tools; Stewardship posts to Slack over
    # HTTPS itself and never configures this handler.
    ("notify/slack.py", "SlackNotifier", "slack_sdk"),
    # The Google API client and installed-app OAuth flow, used only by the
    # other tools; Stewardship needs google-auth's service accounts alone.
    ("google/auth.py", "_import_google_build", "googleapiclient"),
    ("google/auth.py", "_import_google_http_error", "googleapiclient"),
    ("google/auth.py", "run_user_oauth_flow", "google_auth_oauthlib"),
    ("google/drive.py", "update_file_with_xlsx", "googleapiclient"),
}
# Whole modules Stewardship never imports: the other tools' Google Drive
# helpers, built on the Google API client.
IMAGE_UNUSED_MODULES = {"parishkit.google.drive", "parishkit.upload.google_drive"}
# The Stewardship modules that need a package only the development lock
# has. They run on the CI host, never in a service, and the built image's
# import sweep (test_compose.py) expects exactly these to fail there.
CI_HOST_MODULES = {
    "parishkit.stewardship.quality_browser",
    "parishkit.stewardship.quality_browser_hints",
    "parishkit.stewardship.quality_ci",
    "parishkit.stewardship.quality_database_hints",
    "parishkit.stewardship.quality_pytest",
}
# CI-host tools that still import in the image, because they reach a
# development-only package only through a lazy import inside a function: the
# migrated-template builder (#2534) imports quality_ci inside run_build, and
# only `quality_ci job` on the CI host ever runs it. Paths that end here are
# not service code; a service path through them is still refused, since the
# walk continues up to whatever calls them.
CI_HOST_LAZY_MODULES = {"parishkit.stewardship.quality_template"}
# Shared functions that need a missing package only for some arguments: each
# call is checked for keywords with this prefix instead. setup_logging builds
# its Slack handler, and so imports slack_sdk, only when given Slack settings.
ARGUMENT_GUARDED = {("parishkit.logging", "setup_logging"): "slack"}
DOTTED_PARISHKIT = re.compile(r"parishkit(?:\.[A-Za-z_][A-Za-z0-9_]*)+")


def is_type_checking(test):
    """Whether an ``if`` test is ``TYPE_CHECKING``, whose block never runs."""
    return getattr(test, "id", getattr(test, "attr", None)) == "TYPE_CHECKING"


def code_nodes(nodes):
    """Every node under ``nodes`` that can run: ast.walk minus annotations
    and ``if TYPE_CHECKING:`` blocks.

    A list, built without generators: the reach tests walk the whole
    package twice, and under CI's coverage tracer every generator step
    (ast.iter_fields, a generator expression, this function itself) is a
    traced call. Built with generators, the first reach test in each baseline part
    took about 35 s (#2794).
    """
    found = []
    stack = list(nodes)
    while stack:
        node = stack.pop()
        found.append(node)
        for field in node._fields:
            if field in ("annotation", "returns"):
                continue
            if field == "body" and is_type_checking(getattr(node, "test", None)):
                continue
            value = getattr(node, field, None)
            if isinstance(value, list):
                stack.extend([child for child in value if isinstance(child, ast.AST)])
            elif isinstance(value, ast.AST):
                stack.append(value)
    return found


def absolute_module(node, package):
    """The absolute module an ``ImportFrom`` names, resolving relative ones
    against the importing file's package."""
    if not node.level:
        return node.module
    parts = package.split(".")[: len(package.split(".")) - node.level + 1]
    return ".".join(parts + ([node.module] if node.module else []))


def module_facts(relative, text):
    """Parse one package file into (dotted module name, facts).

    The facts are the relative path, the package that relative imports
    resolve against, the tree, the top-level def and class names, and the
    dotted target of every name an import binds (module-level and lazy).
    """
    parts = ["parishkit", *relative.removesuffix(".py").split("/")]
    if parts[-1] == "__init__":
        parts.pop()
        package = ".".join(parts)
    else:
        package = ".".join(parts[:-1])
    tree = ast.parse(text, relative)
    bindings = {}
    for node in code_nodes(tree.body):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bindings[alias.asname] = alias.name
                else:
                    bindings[alias.name.split(".")[0]] = alias.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            base = absolute_module(node, package)
            for alias in node.names:
                bindings[alias.asname or alias.name] = f"{base}.{alias.name}"
    definitions = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    return ".".join(parts), {
        "relative": relative,
        "package": package,
        "tree": tree,
        "definitions": definitions,
        "bindings": bindings,
    }


@functools.cache
def repository_modules():
    """module_facts of every file of the package Stewardship's image ships,
    by module: neither Sync's nor Statements', which it leaves out (#3413)."""
    return dict(
        module_facts(path.relative_to(PACKAGE).as_posix(), path.read_text())
        for path in sorted(PACKAGE.rglob("*.py"))
        if path.relative_to(PACKAGE).parts[0] not in ("sync", "statements")
    )


@functools.cache
def repository_units():
    """package_units of the checkout's own package, scanned once."""
    modules = repository_modules()
    return package_units(modules, modules)


def injected_units(overlay):
    """repository_units with code injected, without touching the tree.

    ``overlay`` is (relative path, source) pairs, each appended to that file
    or added as a new one; only those files are scanned again. (Code already
    scanned cannot name what the injection adds, so its units stand.)
    """
    modules = dict(repository_modules())
    changed = {}
    for relative, text in overlay:
        path = PACKAGE / relative
        original = path.read_text() + "\n" if path.exists() else ""
        name, facts = module_facts(relative, original + text)
        modules[name] = changed[name] = facts
    units = {
        key: facts for key, facts in repository_units().items() if key[0] not in changed
    }
    units.update(package_units(changed, modules))
    return units


def resolve(dotted, modules, depth=0):
    """The unit a dotted parishkit name refers to, or None for other names.

    A unit is (module, top-level def or class name), or (module,
    MODULE_BODY) for the module's import-time code, which also stands in for
    its other attributes. Names a module re-exports by import are followed
    to the module that defines them.
    """
    parts = dotted.split(".")
    for end in range(len(parts), 0, -1):
        module = ".".join(parts[:end])
        if module in modules:
            break
    else:
        return None
    if end == len(parts):
        return (module, MODULE_BODY)
    name, rest = parts[end], parts[end + 1 :]
    if name in modules[module]["definitions"]:
        return (module, name)
    target = modules[module]["bindings"].get(name)
    if target and depth < 10:
        followed = resolve(".".join([target, *rest]), modules, depth + 1)
        if followed:
            return followed
    return (module, MODULE_BODY)


def dotted_name(node, bindings):
    """``a.b.c`` with ``a`` replaced by what its import bound, or None."""
    attributes = []
    while isinstance(node, ast.Attribute):
        attributes.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name) or node.id not in bindings:
        return None
    return ".".join([bindings[node.id], *reversed(attributes)])


def unit_roots(tree):
    """Pair each top-level def or class name with its body, the code that
    runs when it is used. Everything else (statements, decorators, default
    values, base classes) runs on import and belongs to MODULE_BODY."""
    for statement in tree.body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield statement.name, statement.body
            yield MODULE_BODY, [*statement.decorator_list, statement.args]
        elif isinstance(statement, ast.ClassDef):
            yield statement.name, statement.body
            keywords = [keyword.value for keyword in statement.keywords]
            yield MODULE_BODY, [*statement.decorator_list, *statement.bases, *keywords]
        else:
            yield MODULE_BODY, [statement]


def package_units(scanned, modules):
    """Map each unit of the ``scanned`` modules to what it imports and uses.

    For each (module, unit): ``imports``, the third-party dotted names it
    imports (``from google import auth`` counts as ``google.auth``);
    ``references``, the parishkit units it imports, names or spells out in
    a ``"parishkit...."`` string (Django settings name code that way); and
    ``guarded``, the ARGUMENT_GUARDED calls it makes with guarded arguments.
    ``modules`` is every module, for resolving names.
    """
    units = {}
    for name, module in scanned.items():
        bindings = module["bindings"]
        for unit, roots in unit_roots(module["tree"]):
            facts = units.setdefault(
                (name, unit), {"imports": set(), "references": set(), "guarded": []}
            )
            for node in code_nodes(roots):
                targets = []
                if isinstance(node, ast.Import):
                    targets = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    base = absolute_module(node, module["package"])
                    targets = [base]
                    if "." not in base:
                        # from top import X: for a namespace package such
                        # as google, only submodule X says which
                        # distribution provides it.
                        targets = [f"{base}.{alias.name}" for alias in node.names]
                    elif base.startswith("parishkit."):
                        targets += [f"{base}.{alias.name}" for alias in node.names]
                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                    if node.id in bindings:
                        targets = [bindings[node.id]]
                    elif node.id in module["definitions"]:
                        targets = [f"{name}.{node.id}"]
                elif isinstance(node, ast.Attribute):
                    targets = [dotted_name(node, bindings) or ""]
                elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if DOTTED_PARISHKIT.fullmatch(node.value):
                        targets = [node.value]
                elif isinstance(node, ast.Call):
                    called = dotted_name(node.func, bindings)
                    if getattr(node.func, "id", None) in module["definitions"]:
                        called = f"{name}.{node.func.id}"
                    guard = ARGUMENT_GUARDED.get(called and resolve(called, modules))
                    for keyword in node.keywords:
                        if guard and (keyword.arg or guard).startswith(guard):
                            facts["guarded"].append(
                                f"passes {keyword.arg or '**'} to {called}"
                            )
                is_import = isinstance(node, (ast.Import, ast.ImportFrom))
                for target in targets:
                    top = target.split(".")[0]
                    if top == "parishkit" and not is_import:
                        unit_key = resolve(target, modules)
                        if unit_key:
                            facts["references"].add(unit_key)
                    elif top == "parishkit":
                        # Importing a.b.c runs a, a.b and a.b.c's bodies.
                        # Binding a name only references its module's body;
                        # using the name is what references the function.
                        parts = target.split(".")
                        for end in range(1, len(parts) + 1):
                            unit_key = resolve(".".join(parts[:end]), modules)
                            if unit_key and unit_key[1] == MODULE_BODY:
                                facts["references"].add(unit_key)
                    elif is_import and top and top not in sys.stdlib_module_names:
                        facts["imports"].add(target)
    return units


def missing_package_paths(units):
    """Map each unit that can reach a package the image lacks to the next
    unit on that path, or to the reason for a unit that uses one itself.

    Starts from the units that import an exempt package, pass guarded
    arguments, or are an IMAGE_UNUSED_MODULES body, then walks back through
    every unit that references one. ARGUMENT_GUARDED functions never
    inherit: their callers' arguments are what decide.
    """
    removed = {top for _relative, _unit, top in IMAGE_LOCK_EXEMPT_IMPORTS}
    paths = {
        (module, MODULE_BODY): "a module the image must not use"
        for module in IMAGE_UNUSED_MODULES
    }
    callers = {}
    for key, facts in units.items():
        uses = sorted({target.split(".")[0] for target in facts["imports"]} & removed)
        if uses:
            paths[key] = f"imports {', '.join(uses)}"
        elif facts["guarded"]:
            paths[key] = facts["guarded"][0]
        for reference in facts["references"]:
            callers.setdefault(reference, set()).add(key)
    queue = list(paths)
    while queue:
        key = queue.pop(0)
        for caller in sorted(callers.get(key, ())):
            if caller not in paths and caller not in ARGUMENT_GUARDED:
                paths[caller] = key
                queue.append(caller)
    return paths


def describe_path(paths, key):
    """One unit's path to a missing package, as ``a:f -> b:g -> imports x``."""
    steps = []
    while isinstance(key, tuple):
        steps.append(key[0] if key[1] == MODULE_BODY else f"{key[0]}:{key[1]}")
        key = paths[key]
    return " -> ".join([*steps, key])


def is_stewardship(module):
    """Whether a dotted module name is Stewardship's own code."""
    return module == "parishkit.stewardship" or module.startswith(
        "parishkit.stewardship."
    )


def stewardship_reaches(paths):
    """Paths from Stewardship's service code to a package the image lacks."""
    return sorted(
        describe_path(paths, key)
        for key in paths
        if is_stewardship(key[0])
        and key[0] not in CI_HOST_MODULES | CI_HOST_LAZY_MODULES
    )


@functools.cache
def top_level_distributions():
    """``importlib.metadata.packages_distributions()``, read once: it scans
    every installed distribution's file list."""
    return metadata.packages_distributions()


@functools.cache
def distributions_of(top, below):
    """The installed distributions that provide module ``top.below``.

    A namespace package such as ``google`` spans several distributions, so
    those are narrowed to the ones holding the next name down
    (``google/auth``).
    """
    candidates = top_level_distributions().get(top, [])
    if len(candidates) > 1 and below:
        prefix = f"{top}/{below}"
        candidates = [
            name
            for name in candidates
            if any(
                str(file).startswith(prefix + "/") or str(file) == prefix + ".py"
                for file in metadata.distribution(name).files or ()
            )
        ]
    return {canonicalize_name(name) for name in candidates}


def test_namespace_imports_name_their_submodule():
    """``from google import X`` is judged by X's distribution, so an
    unknown google submodule is not taken for google-auth."""
    units = injected_units([(INJECTED, "from google import auth, no_such_module\n")])
    imports = units[("parishkit.stewardship.injected_reach", MODULE_BODY)]["imports"]
    assert imports == {"google.auth", "google.no_such_module"}
    assert distributions_of("google", "auth") == {"google-auth"}
    assert distributions_of("google", "no_such_module") == set()


def test_image_lock_covers_every_import_of_the_shipped_package():
    """Everything the image's package code imports is in the image lock, so
    no module fails to import in production for want of a package that only
    the development lock carried. Needs the development install (CI's), which
    has every extra and so can name each module's distribution."""
    image = locked_requirements("stewardship.txt").keys()
    modules = repository_modules()
    found = set()
    missing = {}
    for (module, unit), facts in repository_units().items():
        relative = modules[module]["relative"]
        for imported in sorted(facts["imports"]):
            top = imported.split(".")[0]
            found.add((relative, unit, top))
            if (relative, unit, top) in IMAGE_LOCK_EXEMPT_IMPORTS:
                continue
            provided = distributions_of(top, imported.partition(".")[2].split(".")[0])
            assert provided, f"{imported} (imported by {relative}) is not installed"
            if not provided & image:
                missing.setdefault(f"{relative}:{unit}", set()).add(imported)
    assert not missing, f"imported, but not in requirements/stewardship.txt: {missing}"
    # Every exemption still matches an import, so none outlives its reason.
    assert found >= IMAGE_LOCK_EXEMPT_IMPORTS


def test_stewardship_never_reaches_a_package_the_image_lacks():
    """No Stewardship code reaches an exempt import through shared helpers.

    The exemptions above hold only while Stewardship never calls the code
    around them, directly or through another parishkit function. Starting
    from each exempt import (and the Drive helper modules, and any Slack
    argument to setup_logging), this follows every reference back up, and
    refuses any path that ends in Stewardship code outside CI_HOST_MODULES.

    Known blind spots, all uncommon and none present today: a module
    aliased through a local variable (``google = parishkit.google``, then
    ``google.auth.build_service``), ``getattr`` with a string name, and
    names re-exported by ``from x import *``. The built image's import
    sweep (test_compose.py) still catches an import-time failure.
    """
    paths = missing_package_paths(repository_units())
    assert not stewardship_reaches(paths)
    stewardship_bodies = {
        module
        for module, unit in paths
        if unit == MODULE_BODY and is_stewardship(module)
    }
    assert stewardship_bodies == CI_HOST_MODULES
    # The helpers the image cannot run are found ...
    for key in [
        ("parishkit.google.auth", "build_service"),
        ("parishkit.google.auth", "execute_google_request"),
        ("parishkit.google.auth", "run_user_oauth_flow"),
        ("parishkit.google.drive", "search_files"),
        ("parishkit.upload.google_drive", "GoogleDriveUpload"),
        ("parishkit.logging", "SlackLogHandler"),
    ]:
        assert key in paths, key
    # ... and those Stewardship uses are not.
    for key in [
        ("parishkit.google.auth", MODULE_BODY),
        ("parishkit.google.auth", "load_service_account_info"),
        ("parishkit.google.auth", "load_service_account_credentials"),
        ("parishkit.logging", MODULE_BODY),
        ("parishkit.logging", "setup_logging"),
    ]:
        assert key not in paths, key


@pytest.mark.parametrize(
    ("overlay", "reached"),
    [
        (
            [(INJECTED, "from parishkit.google.drive import drive_query_literal\n")],
            "parishkit.google.drive -> a module the image must not use",
        ),
        (
            [
                (
                    INJECTED,
                    "def f():\n"
                    "    from parishkit.upload.google_drive import GoogleDriveUpload\n"
                    "    return GoogleDriveUpload\n",
                )
            ],
            "parishkit.upload.google_drive",
        ),
        (
            [
                (
                    INJECTED,
                    "from parishkit.google import auth\n"
                    "def f():\n    return auth.build_service('drive', 'v3', None)\n",
                )
            ],
            "parishkit.google.auth:build_service",
        ),
        (
            [
                (
                    INJECTED,
                    "import parishkit.google.auth\n"
                    "def f(request):\n"
                    "    call = parishkit.google.auth.execute_google_request\n"
                    "    return call(request)\n",
                )
            ],
            "parishkit.google.auth:execute_google_request",
        ),
        (
            [(INJECTED, "from . import quality_browser_hints\n")],
            "parishkit.stewardship.quality_browser_hints",
        ),
        (
            [(INJECTED, "PLUGIN = 'parishkit.stewardship.quality_pytest'\n")],
            "imports pytest",
        ),
        (
            [
                (
                    INJECTED,
                    "from parishkit.logging import setup_logging\n"
                    "def f():\n"
                    "    setup_logging(slack_token_file='t', slack_channel='c')\n",
                )
            ],
            "passes slack_token_file to parishkit.logging.setup_logging",
        ),
        (
            [
                (
                    INJECTED,
                    "from parishkit import logging\n"
                    "def f(options):\n    logging.setup_logging(**options)\n",
                )
            ],
            "passes ** to parishkit.logging.setup_logging",
        ),
        # Indirect: a shared helper Stewardship calls starts using the
        # Google API client.
        (
            [
                (
                    "files.py",
                    "def drive_helper(credentials):\n"
                    "    from parishkit.google.drive import build_drive_service\n"
                    "    return build_drive_service(credentials)\n",
                ),
                (
                    INJECTED,
                    "from parishkit.files import drive_helper\n"
                    "def f():\n    return drive_helper(None)\n",
                ),
            ],
            "parishkit.files:drive_helper -> parishkit.google.drive",
        ),
        (
            [
                (
                    "retry.py",
                    "def notify(token):\n"
                    "    from parishkit.logging import SlackLogHandler\n"
                    "    return SlackLogHandler(token=token, channel='c')\n",
                ),
                (INJECTED, "from parishkit import retry\nX = retry.notify\n"),
            ],
            "parishkit.notify.slack:SlackNotifier -> imports slack_sdk",
        ),
    ],
)
def test_reach_check_refuses_injected_uses(overlay, reached):
    """Code injected into Stewardship (or a shared helper it uses) that
    reaches a package the image lacks is refused, with the path."""
    paths = missing_package_paths(injected_units(overlay))
    found = [
        path
        for path in stewardship_reaches(paths)
        if path.startswith("parishkit.stewardship.injected_reach")
    ]
    assert found and all(reached in path for path in found), found


@pytest.mark.parametrize(
    "source",
    [
        "from parishkit.google.auth import load_service_account_info\n"
        "def f(path):\n    return load_service_account_info(path)\n",
        "from parishkit.logging import setup_logging\n"
        "def f():\n    setup_logging(verbose=True, debug=False)\n",
        "from parishkit.google.auth import GoogleAPIError\n",
    ],
)
def test_reach_check_accepts_what_stewardship_may_use(source):
    """google-auth's service accounts and Slack-free logging stay allowed."""
    paths = missing_package_paths(injected_units([(INJECTED, source)]))
    assert not stewardship_reaches(paths)
