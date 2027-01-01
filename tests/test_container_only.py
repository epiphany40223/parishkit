"""The ``container_only`` gate (#2743, #2890): what it keeps off a developer's
machine, and where it is lifted (PS-R-018).

``ContainerOnlyGate`` lives in the root conftest. Nothing here starts a
process or sends a signal: the gate's own runs are in-process ``pytester``
runs of synthetic test files that only append to a log, and the workflows,
the Compose file and the real container-only files are only read (the
files as text, never imported).
"""

import ast
import sys
from pathlib import Path

import pytest
import yaml

pytest_plugins = ("pytester",)

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
WORKFLOWS = ROOT / ".github" / "workflows"
COMPOSE = ROOT / "deploy" / "stewardship" / "compose.development.yaml"
VARIABLE = "PARISHKIT_CONTAINER_TESTS"

# A synthetic module for the per-test gate's runs: every place pytest could
# run code for the marked test appends to a log, so an empty log proves none
# ran. The mark is built so the file scan cannot see it (the per-test gate is
# the third line of defence, for exactly such a mark).
SYNTHETIC = """
import os
import pytest

LOG = os.environ["GATE_LOG"]
HIDDEN = getattr(pytest.mark, "container" + "_only")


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


@HIDDEN
def test_marked(session_resource):
    note("marked body")


def test_plain():
    pass
"""

# Synthetic files for the file gate: importing either one logs it.
NOTE = """
import os

with open(os.environ["GATE_LOG"], "a") as log:
    log.write({what!r} + "\\n")
"""
# Listed (the run's gate is given its path) but not marked.
LISTED = NOTE.format(what="imported listed") + "\n\ndef test_listed():\n    pass\n"
# Marked but not listed: the list fails closed.
MARKED = (
    NOTE.format(what="imported marked")
    + "\nimport pytest\n\npytestmark = pytest.mark.container_only\n\n\n"
    + "def test_marked():\n    pass\n"
)
PLAIN = "def test_plain():\n    pass\n"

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


@pytest.fixture
def conftest_module(gate_class):
    """The root conftest module itself, for its module-level helpers."""
    return sys.modules[gate_class.__module__]


def synthetic_tree(pytester, monkeypatch, **files):
    """Write the stand-in conftest, the marker registration and ``files``;
    return the log every synthetic import and test appends to."""
    log = pytester.path / "gate.log"
    log.write_text("")
    monkeypatch.setenv("GATE_LOG", str(log))
    pytester.makeconftest(OPTIONS)
    pytester.makeini(
        "[pytest]\nmarkers =\n    container_only: synthetic registration\n"
    )
    pytester.makepyfile(**files)
    return log


def run(pytester, gate, *args):
    """Run pytest in-process in the synthetic tree under ``gate``."""
    return pytester.runpytest_inprocess(
        "-p", "no:cacheprovider", "-p", "no:django", *args, plugins=[gate]
    )


def gate_run(pytester, monkeypatch, gate, *args):
    """Run the per-test synthetic module under ``gate``; return the run's
    result and what its log recorded."""
    log = synthetic_tree(pytester, monkeypatch, test_synthetic=SYNTHETIC)
    result = run(pytester, gate, *args)
    return result, log.read_text().splitlines()


def file_gate(pytester, monkeypatch, gate_class, platform, environ):
    """The three synthetic files and a gate that lists ``test_listed.py``;
    return the gate and the log."""
    log = synthetic_tree(
        pytester,
        monkeypatch,
        test_listed=LISTED,
        test_marked=MARKED,
        test_plain=PLAIN,
    )
    gate = gate_class(platform, environ, files=[pytester.path / "test_listed.py"])
    return gate, log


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


# --- The file gate (PS-R-018) ---


@pytest.mark.parametrize(
    "options",
    [
        [],
        # A run that refuses skips still passes: nothing was skipped.
        ["--require-no-skips"],
        # Collect-only runs honour the same gate.
        ["--collect-only", "-q"],
    ],
)
def test_a_directory_run_leaves_container_only_files_out_before_import(
    pytester, monkeypatch, gate_class, options
):
    """Neither the listed file nor the marked, unlisted one is imported; the
    summary says how many were left out, and nothing is skipped."""
    gate, log = file_gate(pytester, monkeypatch, gate_class, "darwin", {})
    result = run(pytester, gate, *options)
    assert result.ret == pytest.ExitCode.OK
    assert log.read_text() == ""
    if "--collect-only" in options:
        result.stdout.fnmatch_lines(["test_plain.py::test_plain"])
        result.stdout.no_fnmatch_line("*test_listed.py::*")
        result.stdout.no_fnmatch_line("*test_marked.py::*")
    else:
        result.assert_outcomes(passed=1)
    result.stdout.fnmatch_lines(
        [f"2 container_only test files left out before import: *{VARIABLE}=1*"]
    )
    result.stdout.no_fnmatch_line("*skipped*")
    assert gate.left_out == {
        pytester.path / "test_listed.py",
        pytester.path / "test_marked.py",
    }


def test_a_named_file_run_counts_no_container_only_siblings(
    pytester, monkeypatch, gate_class
):
    """Pytest walks past a named file's siblings without collecting them, so
    the summary says nothing was left out."""
    gate, log = file_gate(pytester, monkeypatch, gate_class, "darwin", {})
    result = run(pytester, gate, "test_plain.py")
    result.assert_outcomes(passed=1)
    assert log.read_text() == "" and gate.left_out == set()
    result.stdout.no_fnmatch_line("*left out*")


@pytest.mark.parametrize(
    "named",
    [
        "test_listed.py",
        "test_listed.py::test_listed",
        "test_marked.py",
        "test_marked.py::test_marked",
        # Another spelling of the listed file is still the listed file.
        "alias_listed.py",
    ],
)
def test_a_container_only_file_named_outside_is_refused_before_import(
    pytester, monkeypatch, gate_class, named
):
    """A usage error that names the file, and nothing imported or run, even
    alongside a file that may run."""
    gate, log = file_gate(pytester, monkeypatch, gate_class, "darwin", {})
    (pytester.path / "alias_listed.py").symlink_to(pytester.path / "test_listed.py")
    result = run(pytester, gate, "test_plain.py", named)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines([f"*.py is container_only*{VARIABLE}=1*PS-R-018*"])
    assert log.read_text() == ""
    result.stdout.no_fnmatch_line("*passed*")


def test_a_container_only_module_named_by_pyargs_is_refused(
    pytester, monkeypatch, gate_class
):
    """``--pyargs`` names a module, not a path: the collect-file hook still
    refuses it before the Python plugin imports it."""
    gate, log = file_gate(pytester, monkeypatch, gate_class, "darwin", {})
    pytester.syspathinsert()
    result = run(pytester, gate, "--pyargs", "test_listed")
    assert result.ret != pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["*test_listed.py is container_only*PS-R-018*"])
    assert log.read_text() == ""


def test_container_only_files_run_when_isolated(pytester, monkeypatch, gate_class):
    """On Linux with the variable set, directory and named runs collect them
    as usual."""
    gate, log = file_gate(pytester, monkeypatch, gate_class, "linux", {VARIABLE: "1"})
    result = run(pytester, gate)
    result.assert_outcomes(passed=3)
    assert set(log.read_text().splitlines()) == {"imported listed", "imported marked"}
    result.stdout.no_fnmatch_line("*left out*")
    result = run(pytester, gate, "test_listed.py")
    result.assert_outcomes(passed=1)


def test_a_ci_run_that_would_leave_files_out_is_refused(
    pytester, monkeypatch, gate_class
):
    """In GitHub Actions without the variable, a run that left files out
    fails before any test starts; a collect-only run is allowed."""
    environ = {"GITHUB_ACTIONS": "true"}
    gate, log = file_gate(pytester, monkeypatch, gate_class, "linux", environ)
    result = run(pytester, gate)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(
        ["*2 container_only test files and 0 container_only tests would not run*"]
    )
    assert log.read_text() == ""
    gate, _ = file_gate(pytester, monkeypatch, gate_class, "linux", environ)
    assert run(pytester, gate, "--collect-only", "-q").ret == pytest.ExitCode.OK


@pytest.mark.parametrize(
    ("source", "marked"),
    [
        ("def test_x():\n    pass\n", False),
        # Mentions in a string or a comment are not the marker.
        ('"""Not container_only."""\n# container_only\nX = "container_only"\n', False),
        ("import pytest\npytestmark = pytest.mark.container_only\n", True),
        ("import pytest\npytestmark = [pytest.mark.container_only]\n", True),
        ("from pytest import mark\n\n@mark.container_only\ndef test_x(): pass\n", True),
        (
            "import pytest\n@pytest.mark.parametrize('x', "
            "[pytest.param(1, marks=pytest.mark.container_only)])\n"
            "def test_x(x): pass\n",
            True,
        ),
        # Fails closed: it names the marker but cannot be parsed.
        ("pytestmark = pytest.mark.container_only(\n", True),
        # A file with no mention at all is not parsed, so a syntax error
        # there is pytest's to report.
        ("def broken(:\n", False),
    ],
)
def test_the_file_scan_finds_the_marker_in_code_only(
    tmp_path, conftest_module, source, marked
):
    """The scan reads text, never imports, and fails closed."""
    path = tmp_path / "test_scan.py"
    path.write_text(source)
    status = path.stat()
    assert (
        conftest_module.carries_marker(path, status.st_mtime_ns, status.st_size)
        is marked
    )


def test_an_unreadable_file_counts_as_marked(tmp_path, conftest_module):
    """Fails closed: what cannot be read cannot be ruled out."""
    path = tmp_path / "test_unreadable.py"
    path.write_bytes(b"\xff\xfe not UTF-8 \xff")
    status = path.stat()
    assert conftest_module.carries_marker(path, status.st_mtime_ns, status.st_size)
    missing = tmp_path / "test_missing.py"
    assert conftest_module.carries_marker(missing, 0, 0)


@pytest.mark.parametrize(
    ("platform", "value", "refused"),
    [
        ("linux", "1", False),
        ("linux", None, True),
        ("linux", "true", True),
        ("darwin", "1", True),
        ("darwin", None, True),
    ],
)
def test_the_guard_refuses_exactly_where_the_gate_would(
    monkeypatch, gate_class, platform, value, refused
):
    """GUARD's own test is ContainerOnlyGate.isolated()'s."""
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.delenv(VARIABLE, raising=False)
    if value is not None:
        monkeypatch.setenv(VARIABLE, value)
    environ = {} if value is None else {VARIABLE: value}
    assert gate_class(platform, environ).isolated() is not refused
    code = compile(gate_class.GUARD, "guard", "exec")
    if refused:
        with pytest.raises(RuntimeError, match=f"only on Linux with {VARIABLE}=1"):
            exec(code, {"__name__": "synthetic"})
    else:
        exec(code, {"__name__": "synthetic"})


def test_the_guard_stops_an_import_that_got_past_the_gate(
    pytester, monkeypatch, gate_class
):
    """With no gate at all (a run without the root conftest), a guarded file
    fails at import, before any of its own code or tests run."""
    monkeypatch.delenv(VARIABLE, raising=False)
    log = synthetic_tree(
        pytester,
        monkeypatch,
        test_guarded=gate_class.GUARD + NOTE.format(what="past the guard") + PLAIN,
    )
    result = pytester.runpytest_inprocess("-p", "no:cacheprovider", "-p", "no:django")
    assert result.ret == pytest.ExitCode.INTERRUPTED
    result.stdout.fnmatch_lines(["*RuntimeError: test_guarded runs only on Linux*"])
    assert log.read_text() == ""


# --- The real list ---


def test_the_list_names_real_files_and_reserves_missing_ones(gate_class):
    """Each listed file exists, sorted and unique; no reserved name does yet
    (one that does belongs in FILES, with the mark and the guard)."""
    assert list(gate_class.FILES) == sorted(set(gate_class.FILES))
    for name in gate_class.FILES:
        assert (TESTS / name).is_file(), name
    for name in gate_class.RESERVED:
        assert not (TESTS / name).exists(), name
    assert not set(gate_class.FILES) & set(gate_class.RESERVED)


def test_the_list_matches_the_files_that_carry_the_marker(gate_class, conftest_module):
    """Every test file under tests/ that carries the marker is listed, and
    every listed file carries it: read as text, never imported."""
    marked = set()
    for pattern in ("test_*.py", "*_test.py"):
        for path in TESTS.rglob(pattern):
            if "node_modules" in path.parts:
                continue
            status = path.stat()
            if conftest_module.carries_marker(path, status.st_mtime_ns, status.st_size):
                marked.add(path.relative_to(TESTS).as_posix())
    assert marked == set(gate_class.FILES)


def listed_files():
    """The real list, read from the conftest's text so it can parametrize
    tests before any plugin is available."""
    tree = ast.parse((TESTS / "conftest.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and [
            ast.unparse(target) for target in node.targets
        ] == ["FILES"]:
            return ast.literal_eval(node.value)
    raise AssertionError("tests/conftest.py has no FILES")


@pytest.mark.parametrize("name", listed_files())
def test_each_listed_file_starts_with_the_guard_and_is_marked_whole(gate_class, name):
    """Read as text, never imported: right after the docstring comes the
    guard, exactly, and the module carries the mark whole."""
    text = (TESTS / name).read_text()
    assert gate_class.GUARD in text, name
    body = ast.parse(text).body
    if isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
        body = body[1:]
    guard = ast.parse(gate_class.GUARD).body
    assert [ast.dump(node) for node in body[: len(guard)]] == [
        ast.dump(node) for node in guard
    ], name
    assert any(
        isinstance(node, ast.Assign)
        and [ast.unparse(target) for target in node.targets] == ["pytestmark"]
        and ast.unparse(node.value) == "pytest.mark.container_only"
        for node in body
    ), name


def test_the_manifest_names_this_runs_listed_files(gate_class):
    """``--collection-manifest`` names the listed files this product's run
    owns (Stewardship's and the shared ones here: not Sync's smoke tests),
    for CI's check that it collected them."""
    required = gate_class("linux", {VARIABLE: "1"}).required(ROOT)
    assert required == sorted(
        f"tests/{name}" for name in gate_class.FILES if not name.startswith("sync/")
    )


# --- The per-test gate, for a mark the file scan cannot see ---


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


# --- Where the gate is lifted ---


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


def collected(monkeypatch, files, nodes):
    """quality_ci.collection over a stand-in collector that prints ``nodes``
    and, unless ``files`` is None, the container_only file list."""
    import json
    import subprocess
    from unittest.mock import Mock

    from parishkit.stewardship import quality_ci

    output = f"PARISHKIT_TEST_NODEIDS={json.dumps(nodes)}\n"
    if files is not None:
        output += f"PARISHKIT_CONTAINER_ONLY_FILES={files}\n"
    done = subprocess.CompletedProcess([], 0, output, "")
    monkeypatch.setattr(quality_ci.quality_process, "run", Mock(return_value=done))
    return quality_ci.collection(ROOT, "tests", timeout=1)


def test_ci_checks_its_collection_held_every_container_only_file(monkeypatch):
    """PS-R-018: the CI job that runs them fails when they were not
    collected (as where the gate's variable was lost); files outside the
    collected target do not count."""
    listed = '["tests/stewardship/test_a.py", "other/test_b.py"]'
    nodes = ["tests/stewardship/test_a.py::test_one", "tests/test_c.py::test_two"]
    assert collected(monkeypatch, listed, nodes) == sorted(nodes)
    with pytest.raises(ValueError, match="left out container_only.*test_a.py"):
        collected(monkeypatch, listed, nodes[1:])
    for malformed in (None, "not-json", '{"a": 1}', "[1]"):
        with pytest.raises(ValueError):
            collected(monkeypatch, malformed, nodes)


def real_conftest_tree(pytester, monkeypatch):
    """A synthetic tree under the real root conftest, with one plain test."""
    monkeypatch.delenv("DJANGO_SETTINGS_MODULE", raising=False)
    pytester.makeconftest((TESTS / "conftest.py").read_text())
    pytester.makeini("[pytest]\n")
    pytester.makepyfile(test_plain=PLAIN)


def test_the_real_manifest_names_the_listed_files(pytester, monkeypatch, gate_class):
    """The root conftest's ``--collection-manifest`` prints the list line
    quality_ci reads, here empty: a synthetic tree has none of the listed
    files."""
    real_conftest_tree(pytester, monkeypatch)
    result = pytester.runpytest_inprocess(
        "--collect-only", "--collection-manifest", "-q", "-p", "no:cacheprovider"
    )
    assert result.ret == pytest.ExitCode.OK
    result.stdout.fnmatch_lines(["PARISHKIT_CONTAINER_ONLY_FILES=[[][]]"])


@pytest.mark.parametrize("where", ["argument", "PYTEST_ADDOPTS"])
def test_the_gate_cannot_be_disabled(pytester, monkeypatch, where):
    """``-p no:container_only`` would block the gate's registration and let
    every container-only file run, so it is a usage error, from the command
    line or the environment."""
    real_conftest_tree(pytester, monkeypatch)
    arguments = ["--collect-only", "-q", "-p", "no:cacheprovider"]
    if where == "argument":
        arguments += ["-p", "no:container_only"]
    else:
        monkeypatch.setenv("PYTEST_ADDOPTS", "-p no:container_only")
    result = pytester.runpytest_inprocess(*arguments)
    assert result.ret == pytest.ExitCode.USAGE_ERROR
    result.stderr.fnmatch_lines(["*container_only gate cannot be disabled*"])


def test_the_manifest_matches_a_rootdir_spelled_through_a_symlink(tmp_path, gate_class):
    """A rootdir reached through a symlink (macOS's /tmp, a linked
    checkout) still names the listed files, either way round; an empty
    list would let CI's check pass on nothing."""
    real = tmp_path / "real"
    listed = real / "tests" / "stewardship" / "test_listed.py"
    listed.parent.mkdir(parents=True)
    listed.write_text(PLAIN)
    alias = tmp_path / "alias"
    alias.symlink_to(real)
    expected = ["tests/stewardship/test_listed.py"]
    for root, files in ((alias, [listed]), (real, [alias / listed.relative_to(real)])):
        gate = gate_class("linux", {VARIABLE: "1"}, files=files)
        assert gate.required(root) == expected, root


def test_the_manifest_refuses_a_rootdir_without_the_listed_files(tmp_path, gate_class):
    """A listed file that exists outside the rootdir is a usage error, not
    an empty list CI's check would pass on; a tree with no listed files
    (a synthetic one) gets an empty list."""
    listed = tmp_path / "checkout" / "tests" / "test_listed.py"
    listed.parent.mkdir(parents=True)
    listed.write_text(PLAIN)
    other = tmp_path / "other"
    other.mkdir()
    gate = gate_class("linux", {VARIABLE: "1"}, files=[listed])
    with pytest.raises(pytest.UsageError, match="does not hold the container_only"):
        gate.required(other)
    missing = gate_class("linux", {VARIABLE: "1"}, files=[other / "test_gone.py"])
    assert missing.required(other) == []
