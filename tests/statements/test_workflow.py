"""Tests for Statements' workflow, .github/workflows/statements.yml: what
starts it, what it may do, and that it publishes what the build makes."""

import re
from pathlib import Path

import yaml

from parishkit.statements import build

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "statements.yml"


def workflow():
    return yaml.safe_load(WORKFLOW.read_text())


def steps(job):
    return workflow()["jobs"][job]["steps"]


def test_every_action_is_pinned_by_commit():
    for job in workflow()["jobs"].values():
        for step in job["steps"]:
            if "uses" in step:
                assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), step


def test_it_starts_for_its_own_paths_and_its_tags():
    on = workflow()[True]
    assert set(on) == {"pull_request", "push"}
    assert on["push"] == {"tags": ["statements-v*"]}
    assert build.TAG_PREFIX == "statements-v"
    paths = on["pull_request"]["paths"]
    for path in (
        ".github/workflows/statements.yml",
        "parishkit-logo.png",
        "requirements/statements.txt",
        "src/parishkit/statements/**",
        "tests/statements/**",
        "tools/ci-apt-install.sh",
    ):
        assert path in paths


def test_every_job_has_a_limit_and_least_privilege():
    """PS-R-012; nothing by default, and only the release writes."""
    assert workflow()["permissions"] == {}
    for name, job in workflow()["jobs"].items():
        assert job["timeout-minutes"] <= 30, name
        writes = {key for key, value in job["permissions"].items() if value == "write"}
        expected = (
            {"contents", "id-token", "attestations"} if name == "release" else set()
        )
        assert writes == expected, name


def test_the_container_tests_variable_is_set_for_every_job():
    """As every workflow that runs tests sets it (tests/test_container_only.py,
    which a change to Statements alone does not run)."""
    assert workflow()["env"]["PARISHKIT_CONTAINER_TESTS"] == "1"
    for job in workflow()["jobs"].values():
        assert "PARISHKIT_CONTAINER_TESTS" not in job.get("env", {})


def test_a_pull_request_run_is_replaced_but_a_release_never_cancelled():
    concurrency = workflow()["concurrency"]
    assert concurrency["cancel-in-progress"] == (
        "${{ github.event_name == 'pull_request' }}"
    )


def test_the_window_tests_must_run():
    (run,) = [step for step in steps("test") if step.get("name") == "Run the tests"]
    assert run["env"]["STATEMENTS_REQUIRE_GUI"] == "1"
    assert "xvfb-run" in run["run"]
    assert "--confcutdir tests/statements" in run["run"]


def test_it_builds_and_self_tests_each_app():
    matrix = workflow()["jobs"]["build"]["strategy"]["matrix"]["include"]
    runners = {entry["runner"] for entry in matrix}
    assert runners == {"macos-15", "macos-15-intel", "windows-2025"}
    (step,) = [
        step
        for step in steps("build")
        if "parishkit.statements.build" in step.get("run", "")
    ]
    assert "--self-test" in step["run"]


def test_the_release_publishes_exactly_the_apps_the_build_names():
    """The three file names the release checks are the build's."""
    text = WORKFLOW.read_text()
    for arch in build.MAC_ARCH_NAMES.values():
        assert f"{build.FILE_NAME}-${{VERSION}}-macOS-{arch}.zip" in text
    assert f"{build.FILE_NAME}-${{VERSION}}-Windows.exe" in text
    release = workflow()["jobs"]["release"]
    assert release["if"] == "github.event_name == 'push'"
    assert set(release["needs"]) == {"test", "build"}


def test_the_release_is_never_the_latest_and_never_replaces_an_asset():
    (publish,) = [
        step for step in steps("release") if step.get("name") == "Publish the release"
    ]
    assert "--latest=false" in publish["run"]
    assert "--draft=false" in publish["run"]
    assert "--clobber" not in publish["run"]
    assert "src/parishkit/statements/release-notes.md" in publish["run"]
    assert (ROOT / "src/parishkit/statements/release-notes.md").is_file()
