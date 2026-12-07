"""The ``container_only`` gate (#2743): its skip, and where it is lifted.

``ContainerOnlyGate`` lives in the root conftest. Nothing here starts a
process or sends a signal: the gate's own runs are in-process ``pytester``
runs of a synthetic test that only appends to a file, and the workflows, the
Compose file and the marked test modules are only read (the modules as
text, never imported).
"""

import ast
from pathlib import Path

import pytest
import yaml

pytest_plugins = ("pytester",)

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
COMPOSE = ROOT / "deploy" / "stewardship" / "compose.development.yaml"
VARIABLE = "PARISHKIT_CONTAINER_TESTS"

# Modules that exist to run a real script (its kill paths included), marked
# whole with ``pytestmark``.
MODULES = (
    "tests/stewardship/test_ops_scripts.py",
    "tests/stewardship/test_local_script.py",
    "tests/stewardship/test_upgrade_script.py",
    "tests/stewardship/test_prune_images_script.py",
    "tests/stewardship/test_pk_admin.py",
    "tests/stewardship/test_pk_restore.py",
    "tests/stewardship/test_dev_deploy_guard.py",
    # smoke.sh runs the real timeout with a kill after it (#2838).
    "tests/sync/test_smoke_script.py",
)
# Single tests that signal a real process other than through an unreaped
# Popen the code started, run a program that does, or are named
# container-only by their author or the maintainers' standing rules.
TESTS = {
    "tests/stewardship/test_quality_select.py": (
        "test_tool_failures_are_logged_not_raised",
    ),
    "tests/stewardship/test_quality_ci.py": (
        "test_timed_out_child_writes_its_stacks",
        "test_relayed_timed_out_child_still_shows_its_stacks",
        "test_busy_child_dumps_safely_on_timer_and_deadline",
    ),
    "tests/stewardship/test_web_supervisor.py": (
        "test_a_drain_kill_is_recorded_before_the_workers_are_killed",
        "test_a_quick_shutdown_names_its_own_limit",
        "test_a_thread_that_cannot_start_still_kills_the_worker",
        "test_a_silent_worker_is_recorded_at_its_abort",
        "test_a_real_idle_stop_is_fast_and_writes_nothing",
        "test_a_real_master_records_a_worker_still_serving_at_the_grace",
    ),
    "tests/stewardship/test_worker_fatal_exit.py": (
        "test_a_real_solo_worker_stops_after_a_fatal_failure",
    ),
}

# A synthetic module for the gate's runs: every place pytest could run code
# for the marked test appends to a log, so an empty log proves none ran.
SYNTHETIC = """
import os
import pytest

LOG = os.environ["GATE_LOG"]


def note(what):
    with open(LOG, "a") as log:
        log.write(what + "\\n")


def setup_module(module):
    note("setup_module")


@pytest.fixture(scope="session")
def session_resource():
    note("session fixture")


@pytest.fixture(autouse=True)
def autouse_resource():
    note("autouse fixture")


@pytest.mark.container_only
def test_marked(session_resource):
    note("marked body")


def test_plain():
    pass
"""

# The two skip-refusing options are the root conftest's; the synthetic
# tree needs stand-ins of its own.
OPTIONS = """
def pytest_addoption(parser):
    parser.addoption("--require-no-skips", action="store_true")
    parser.addoption("--require-postgresql-tests", action="store_true")
"""


@pytest.fixture
def gate_class(request):
    """The root conftest's gate class, from the plugin this run registered."""
    return type(request.config.pluginmanager.get_plugin("container_only"))


def gate_run(pytester, monkeypatch, gate, *args):
    """Run the synthetic module in-process under ``gate``; return the run's
    result and what its log recorded."""
    log = pytester.path / "gate.log"
    log.write_text("")
    monkeypatch.setenv("GATE_LOG", str(log))
    pytester.makeconftest(OPTIONS)
    pytester.makepyfile(test_synthetic=SYNTHETIC)
    pytester.makeini(
        "[pytest]\nmarkers =\n    container_only: synthetic registration\n"
    )
    result = pytester.runpytest_inprocess(
        "-p", "no:cacheprovider", "-p", "no:django", *args, plugins=[gate]
    )
    return result, log.read_text().splitlines()


@pytest.mark.parametrize(
    ("platform", "value", "expected"),
    [
        ("linux", "1", True),
        ("linux", None, False),
        ("linux", "0", False),
        ("linux", "true", False),
        ("linux", " 1", False),
        # A Mac never runs them, even with the variable copied onto it.
        ("darwin", "1", False),
        ("darwin", None, False),
        ("win32", "1", False),
    ],
)
def test_only_linux_with_the_variable_exactly_1_is_isolated(
    gate_class, platform, value, expected
):
    """Both conditions are needed, and the value must be exactly ``1``."""
    environ = {} if value is None else {VARIABLE: value}
    assert gate_class(platform, environ).isolated() is expected


@pytest.mark.parametrize(
    ("platform", "environ"),
    [
        ("linux", {}),
        ("darwin", {VARIABLE: "1"}),
        # CI alone is not enough: the variable is the deliberate switch.
        ("linux", {"CI": "true"}),
    ],
)
def test_a_marked_test_is_skipped_before_anything_runs(
    pytester, monkeypatch, gate_class, platform, environ
):
    """No setup_module, fixture or body runs for it; the reason says why."""
    gate = gate_class(platform, environ)
    result, log = gate_run(pytester, monkeypatch, gate, "-rs")
    result.assert_outcomes(passed=1, skipped=1)
    assert log == ["setup_module", "autouse fixture"]  # test_plain's only
    result.stdout.fnmatch_lines([f"*{VARIABLE}=1*"])


def test_the_setup_skip_holds_without_the_skipping_plugin(
    pytester, monkeypatch, gate_class
):
    """``-p no:skipping`` ignores skip markers; the gate's setup hook still
    skips the marked test before its fixtures."""
    gate = gate_class("darwin", {})
    result, log = gate_run(pytester, monkeypatch, gate, "-p", "no:skipping")
    result.assert_outcomes(passed=1, skipped=1)
    assert "marked body" not in log and "session fixture" not in log


@pytest.mark.parametrize("option", ["--require-no-skips", "--require-postgresql-tests"])
def test_a_run_that_refuses_skips_leaves_them_out(
    pytester, monkeypatch, gate_class, option
):
    """PS-R-018: deselected, not skipped, and the summary says so."""
    gate = gate_class("darwin", {})
    result, log = gate_run(pytester, monkeypatch, gate, option)
    result.assert_outcomes(passed=1, deselected=1)
    assert "marked body" not in log
    result.stdout.fnmatch_lines(["*1 container_only tests left out (deselected)*"])


def test_a_ci_run_that_would_drop_them_is_refused(pytester, monkeypatch, gate_class):
    """In GitHub Actions without the variable, the run fails before any test
    starts; a collect-only run (the Compose parity check) is allowed."""
    gate = gate_class("linux", {"GITHUB_ACTIONS": "true"})
    result, log = gate_run(pytester, monkeypatch, gate)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([f"*container_only tests would not run*{VARIABLE}=1*"])
    assert log == []
    result, _ = gate_run(pytester, monkeypatch, gate, "--collect-only", "-q")
    assert result.ret == pytest.ExitCode.OK


def test_a_marked_test_runs_when_isolated(pytester, monkeypatch, gate_class):
    """On Linux with the variable set, the gate stays out of the way."""
    gate = gate_class("linux", {VARIABLE: "1", "GITHUB_ACTIONS": "true"})
    result, log = gate_run(pytester, monkeypatch, gate)
    result.assert_outcomes(passed=2)
    assert "marked body" in log


def test_this_run_registers_the_marker_and_the_gate(request, gate_class):
    """The root conftest registers both for every run."""
    assert gate_class.DESCRIPTION in request.config.getini("markers")
    assert gate_class.VARIABLE == VARIABLE


def starts_tests(workflow):
    """Whether any step of a parsed workflow runs pytest, directly or
    through the Stewardship CI runners."""
    return any(
        "pytest" in run or "parishkit.stewardship.quality" in run
        for job in workflow["jobs"].values()
        for step in job.get("steps", ())
        if (run := step.get("run", ""))
    )


def test_every_workflow_that_runs_tests_lifts_the_gate_for_every_job():
    """CI never drops them: a workflow that runs tests sets the variable for
    all its jobs, and no job, job container or step overrides it."""
    checked = []
    for path in sorted(WORKFLOWS.glob("*.yml")):
        workflow = yaml.safe_load(path.read_text())
        if not starts_tests(workflow):
            continue
        checked.append(path.name)
        assert workflow.get("env", {}).get(VARIABLE) == "1", path.name
        for name, job in workflow["jobs"].items():
            assert VARIABLE not in job.get("env", {}), (path.name, name)
            container = job.get("container") or {}
            if isinstance(container, dict):
                assert VARIABLE not in container.get("env", {}), (path.name, name)
            for step in job.get("steps", ()):
                where = (path.name, name, step.get("name"))
                assert VARIABLE not in step.get("env", {}), where
                assert VARIABLE not in step.get("run", ""), where
    # The Compose test image mounts only some workflows; these always.
    expected = {"ci.yml", "release.yml"}
    if (WORKFLOWS / "sync-release.yml").exists():
        expected.add("sync-release.yml")
    assert expected <= set(checked)


def test_the_compose_test_service_lifts_the_gate():
    """The in-image suite runs in a container, so it runs them too."""
    services = yaml.safe_load(COMPOSE.read_text())["services"]
    assert services["tests"]["environment"][VARIABLE] == "1"


def test_ci_shard_children_inherit_the_variable(monkeypatch):
    """quality_ci starts each shard's pytest with environment(), so the
    variable the workflow sets must pass through it."""
    from parishkit.stewardship import quality_ci

    monkeypatch.setenv(VARIABLE, "1")
    assert quality_ci.environment()[VARIABLE] == "1"


@pytest.mark.parametrize("relative", MODULES)
def test_script_modules_are_marked_whole(relative):
    """Read as text, never imported: the module-wide mark is in place."""
    tree = ast.parse((ROOT / relative).read_text())
    assert any(
        isinstance(node, ast.Assign)
        and [ast.unparse(target) for target in node.targets] == ["pytestmark"]
        and ast.unparse(node.value) == "pytest.mark.container_only"
        for node in tree.body
    ), relative


@pytest.mark.parametrize("relative", sorted(TESTS))
def test_signalling_tests_are_marked(relative):
    """Read as text, never imported: each listed test carries the mark."""
    tree = ast.parse((ROOT / relative).read_text())
    functions = {
        node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)
    }
    for name in TESTS[relative]:
        decorators = [ast.unparse(d) for d in functions[name].decorator_list]
        assert "pytest.mark.container_only" in decorators, f"{relative}::{name}"
