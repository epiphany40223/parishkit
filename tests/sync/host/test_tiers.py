"""Sync's explicit tier lists, and the shared collection gate as Sync's
host tests use it, gated directories included; and the shared guard's
rules for the files it guards here."""

import ast
from pathlib import Path

import pytest
from hosttools import guard, nested
from hosttools.guarded import conftest_imports, ffi_users, wide_fixtures

from . import tiers

HERE = tiers.HERE


def test_every_python_file_here_is_on_exactly_one_list():
    files = {
        path.relative_to(HERE).as_posix()
        for path in HERE.rglob("*.py")
        if "__pycache__" not in path.parts
        and not any(path.relative_to(HERE).is_relative_to(d) for d, _, _ in tiers.GATED)
    }
    lists = (tiers.LOGIC, tiers.STRUCTURAL, tiers.HELPERS)
    assert files == set().union(*lists)
    assert sum(len(names) for names in lists) == len(files)


def test_the_tier_lists_name_only_test_modules():
    for name in tiers.LOGIC | tiers.STRUCTURAL:
        assert name.rsplit("/", 1)[-1].startswith("test_"), name
    for name in tiers.HELPERS:
        assert not name.rsplit("/", 1)[-1].startswith("test_"), name


ON = {
    "PARISHKIT_RUN_SYNC_PROCESS_TESTS": "1",
    "PARISHKIT_RUN_SYNC_E2E_TESTS": "1",
    "PARISHKIT_RUN_SYNC_PODMAN_TESTS": "1",
    "GITHUB_ACTIONS": "true",
}
LISTED = tiers.LOGIC | tiers.STRUCTURAL | tiers.HELPERS


@pytest.mark.parametrize(
    ("path", "platform", "environ", "out"),
    [
        # The process and end-to-end tests: Linux with their variable only.
        ("process/test_x.py", "linux", ON, False),
        ("process", "linux", ON, False),
        ("process/test_x.py", "linux", {}, True),
        ("process", "linux", {}, True),
        (
            "process/test_x.py",
            "linux",
            {"PARISHKIT_RUN_SYNC_PROCESS_TESTS": "true"},
            True,
        ),
        ("process/test_x.py", "darwin", ON, True),
        ("e2e/test_x.py", "linux", ON, False),
        ("e2e/test_x.py", "linux", {"PARISHKIT_RUN_SYNC_PROCESS_TESTS": "1"}, True),
        ("e2e/test_x.py", "darwin", ON, True),
        # The Podman fact has a gate of its own: tier P's variable does not
        # collect it, nor its variable tier P.
        ("podman/test_x.py", "linux", ON, False),
        ("podman", "linux", ON, False),
        ("podman/test_x.py", "linux", {"PARISHKIT_RUN_SYNC_PROCESS_TESTS": "1"}, True),
        ("process/test_x.py", "linux", {"PARISHKIT_RUN_SYNC_PODMAN_TESTS": "1"}, True),
        ("podman/test_x.py", "darwin", ON, True),
        # ... and only in GitHub Actions: not on a developer's Linux machine
        # with the variable copied.
        (
            "podman/test_x.py",
            "linux",
            {"PARISHKIT_RUN_SYNC_PODMAN_TESTS": "1"},
            True,
        ),
        (
            "podman/test_x.py",
            "linux",
            {"PARISHKIT_RUN_SYNC_PODMAN_TESTS": "1", "GITHUB_ACTIONS": "1"},
            True,
        ),
        # Tier P needs no CI: its container recipe runs it too.
        (
            "process/test_x.py",
            "linux",
            {"PARISHKIT_RUN_SYNC_PROCESS_TESTS": "1"},
            False,
        ),
        # Off Linux, only listed Python files; anything else fails closed,
        # whatever its name.
        ("test_command.py", "darwin", {}, False),
        ("structure.py", "darwin", {}, False),
        ("test_unlisted.py", "darwin", {}, True),
        ("unlisted_test.py", "darwin", {}, True),
        ("helper.py", "darwin", {}, True),
        ("sub/test_command.py", "darwin", {}, True),
        ("test_unlisted.py", "linux", {}, False),
        ("sub", "darwin", {}, True),
        ("sub/conftest.py", "darwin", {}, True),
        ("notes.txt", "darwin", {}, True),
        ("__pycache__", "darwin", {}, False),
        (".", "darwin", {}, False),
    ],
)
def test_the_gate_leaves_out_what_may_not_run_here(path, platform, environ, out):
    gate = tiers.Gate(HERE, LISTED, platform, environ)
    assert (gate.left_out(HERE / path) is not None) == out


def test_paths_outside_the_root_are_not_the_gates():
    gate = tiers.Gate(HERE, LISTED, "darwin", {})
    assert gate.left_out(HERE.parent / "test_pages.py") is None


# A tree as a Mac would see it: listed and unlisted files, a process test.
# Each file that may not run there fails if it is ever imported.
IMPORTED = "raise RuntimeError('imported where it may not run')\n"
TREE = {
    "test_listed.py": "def test_listed():\n    pass\n",
    "test_unlisted.py": IMPORTED + "def test_unlisted():\n    pass\n",
    "unlisted_test.py": IMPORTED + "def test_unlisted_suffix():\n    pass\n",
    "process/test_p.py": IMPORTED + "def test_process():\n    pass\n",
}


def mac_gate(tmp_path):
    """A gate over ``tmp_path`` as it would decide on a Mac."""
    return tiers.Gate(tmp_path, {"test_listed.py"}, "darwin", {})


def test_a_directory_run_collects_only_what_may_run_here(tmp_path, monkeypatch, capsys):
    gate = mac_gate(tmp_path)
    status, reports = nested.run(tmp_path, monkeypatch, TREE, plugins=[gate])
    assert "Sync host tests left out here: " in capsys.readouterr().out
    assert status == pytest.ExitCode.OK
    assert set(reports.tests) == {"test_listed"}
    assert gate.reasons == {
        "tier P (process) tests need Linux and PARISHKIT_RUN_SYNC_PROCESS_TESTS=1",
        "files on no tier L or S list run only on Linux",
    }


@pytest.mark.parametrize(
    "named",
    [
        "process/test_p.py",
        "process/test_p.py::test_process",
        "test_unlisted.py",
        "unlisted_test.py",
    ],
)
def test_a_file_named_on_the_command_line_is_refused(tmp_path, monkeypatch, named):
    # pytest does not ask pytest_ignore_collect about a named file; the
    # gate refuses it before its module is imported.
    status, reports = nested.run(
        tmp_path, monkeypatch, TREE, args=[named], plugins=[mac_gate(tmp_path)]
    )
    assert status != pytest.ExitCode.OK
    assert reports.tests == {}
    refusals = [str(r.longrepr) for r in reports.collections if r.failed]
    assert any("is not collected here" in text for text in refusals)
    # Refused before its module was imported.
    assert not any("imported where it may not run" in text for text in refusals)


def test_a_named_directory_leaves_its_files_out(tmp_path, monkeypatch):
    gate = mac_gate(tmp_path)
    status, reports = nested.run(
        tmp_path, monkeypatch, TREE, args=["process"], plugins=[gate]
    )
    assert reports.tests == {}
    assert status == pytest.ExitCode.NO_TESTS_COLLECTED


def test_the_wiring_gates_its_directory_and_nothing_else(tmp_path, monkeypatch, capsys):
    # The layout conftest.py makes, as a Mac would see it: the gate leaves
    # out what is unlisted in its directory, and nothing outside it.
    files = {
        "sub/conftest.py": (
            "import sys\n"
            "from pathlib import Path\n"
            f"tiers = sys.modules[{tiers.__name__!r}]\n"
            "tiers.install_in(globals(), Path(__file__).parent,\n"
            "    eligible={'conftest.py', 'test_listed.py'},\n"
            "    platform='darwin', environ={})\n"
        ),
        "sub/test_listed.py": "def test_listed():\n    pass\n",
        "sub/test_unlisted.py": "def test_unlisted():\n    pass\n",
        "test_outside.py": "def test_outside():\n    pass\n",
    }
    status, reports = nested.run(tmp_path, monkeypatch, files)
    assert status == pytest.ExitCode.OK
    assert set(reports.tests) == {"test_listed", "test_outside"}
    assert "files on no tier L or S list run only on Linux" in capsys.readouterr().out


def test_this_directory_is_gated(request, monkeypatch):
    # conftest.py wires the gate for this directory: the process tests' and
    # the Podman fact's directories are left out here without their
    # variables, on any platform.
    monkeypatch.delenv("PARISHKIT_RUN_SYNC_PROCESS_TESTS", raising=False)
    monkeypatch.delenv("PARISHKIT_RUN_SYNC_PODMAN_TESTS", raising=False)
    conftest = next(
        plugin
        for plugin in request.config.pluginmanager.get_plugins()
        if getattr(plugin, "__file__", None)
        and Path(plugin.__file__).resolve() == (HERE / "conftest.py").resolve()
    )
    gate = conftest.GATE
    before = set(gate.reasons)
    try:
        for directory in ("process", "podman"):
            assert request.config.hook.pytest_ignore_collect(
                collection_path=HERE / directory, config=request.config
            )
    finally:
        gate.reasons.intersection_update(before)  # this run left nothing out


def test_require_refuses_off_its_job():
    variable = "PARISHKIT_RUN_SYNC_PROCESS_TESTS"
    tiers.require(variable, "linux", {variable: "1"})
    for platform, environ in [
        ("darwin", {variable: "1"}),
        ("linux", {}),
        ("linux", {variable: "true"}),
    ]:
        with pytest.raises(pytest.UsageError, match=variable):
            tiers.require(variable, platform, environ)


def test_require_refuses_the_podman_fact_outside_github_actions():
    variable = "PARISHKIT_RUN_SYNC_PODMAN_TESTS"
    tiers.require(variable, "linux", {variable: "1", "GITHUB_ACTIONS": "true"})
    for environ in [
        {variable: "1"},
        {variable: "1", "GITHUB_ACTIONS": "false"},
        {"GITHUB_ACTIONS": "true"},
    ]:
        with pytest.raises(pytest.UsageError, match="GitHub Actions"):
            tiers.require(variable, "linux", environ)
    with pytest.raises(pytest.UsageError, match="GitHub Actions"):
        tiers.require(variable, "darwin", {variable: "1", "GITHUB_ACTIONS": "true"})


def requires_first(source, variable):
    """Whether a module's first statement (after its docstring and imports
    of ``require``) is ``require`` called with its tier's ``variable``."""
    for node in ast.parse(source).body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue
        if isinstance(node, ast.ImportFrom) and [a.name for a in node.names] == [
            "require"
        ]:
            continue
        call = node.value if isinstance(node, ast.Expr) else None
        return (
            isinstance(call, ast.Call)
            and ast.unparse(call.func).rsplit(".", 1)[-1] == "require"
            and [ast.unparse(arg) for arg in call.args[:1]] == [repr(variable)]
        )
    return False


def test_every_module_of_the_gated_directories_requires_its_job():
    assert {str(directory) for directory, _, _ in tiers.GATED} == {
        "process",
        "e2e",
        "podman",
    }
    for directory, variable, _ in tiers.GATED:
        for path in (HERE / directory).rglob("*.py"):
            assert requires_first(path.read_text(encoding="utf-8"), variable), path


P = "PARISHKIT_RUN_SYNC_PROCESS_TESTS"
E = "PARISHKIT_RUN_SYNC_E2E_TESTS"


@pytest.mark.parametrize(
    ("source", "ok"),
    [
        (f'"""Doc."""\nfrom ..tiers import require\nrequire({P!r})\nimport os\n', True),
        # Another tier's variable, or none, is not this directory's check.
        (f"from ..tiers import require\nrequire({E!r})\n", False),
        ("from ..tiers import require\nrequire()\n", False),
        (f"from ..tiers import require\nimport os\nrequire({P!r})\n", False),
        ("import os\n", False),
        ("", False),
    ],
)
def test_requires_first_reads_a_module(source, ok):
    assert requires_first(source, P) == ok


def string_constants(tree):
    """A module's top-level names bound to a string literal."""
    return {
        node.targets[0].id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
        and isinstance(getattr(node.value, "value", None), str)
    }


def embedded_scripts(source, known):
    """The Python scripts a tier P file gives a child, by name: each
    string passed to ``tool()`` or as its ``wrapper``, and each after
    ``sys.executable, ..., "-c"`` in a tuple or list, read from the
    syntax tree, a name resolved through the file's own string constants
    and ``known`` (the harness's), a ``+`` of resolved parts joined. One
    built at run time (an f-string, an argument) is left out."""
    tree = ast.parse(source)
    strings = known | string_constants(tree)

    def resolved(node):
        """``node``'s text, or None if it is built at run time."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return strings.get(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = resolved(node.left), resolved(node.right)
            return None if None in (left, right) else left + right
        return None

    given = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "tool":
            given += node.args[:1]
            given += [k.value for k in node.keywords if k.arg == "wrapper"]
        elif isinstance(node, ast.Tuple | ast.List):
            texts = [ast.unparse(element) for element in node.elts]
            if "sys.executable" in texts and "'-c'" in texts[:-1]:
                given.append(node.elts[texts.index("'-c'") + 1])
    return {ast.unparse(node): resolved(node) for node in given}


def test_the_scripts_tier_p_runs_in_a_child_compile():
    # Tier P runs only in its container, so a script it gives a child
    # that does not even compile would fail there alone, before testing
    # anything (review round 2, C1). Each is read from the source, never
    # imported or run here.
    process = HERE / "process"
    harness = (process / "harness.py").read_text(encoding="utf-8")
    known = string_constants(ast.parse(harness))
    found = {}
    for path in sorted(process.glob("*.py")):
        scripts = embedded_scripts(path.read_text(encoding="utf-8"), known)
        found |= {f"{path.name}:{name}": script for name, script in scripts.items()}
    checked = {name for name, script in found.items() if script is not None}
    for name in checked:
        compile(found[name], name, "exec")
    expected = {
        "test_syscalls.py:LEAVES_DESCRIPTORS_OPEN",
        "test_syscalls.py:STARTED_IGNORING",
        "test_syscalls.py:MOVES_TO_ANOTHER_GROUP",
        "test_syscalls.py:TOOL_HOLDS_ITS_PROGRAM_AT_3",
        "test_syscalls.py:LOUD",
    }
    assert expected <= checked, sorted(checked)


# The guard over this directory: the shared guard's rules for the files it
# guards (tests/hosttools/test_guard.py checks its own directory).


def test_no_fixture_here_outlives_a_module():
    # The process and end-to-end tests' directories are not guarded.
    gated = [HERE / directory for directory, _, _ in tiers.GATED]
    for path in HERE.rglob("*.py"):
        if any(path.is_relative_to(directory) for directory in gated):
            continue
        assert wide_fixtures(path.read_text(encoding="utf-8")) == [], path.name


def test_no_file_here_uses_a_foreign_function_interface():
    # Only the guard's own files may (they are in tests/hosttools).
    assert ffi_users(HERE.rglob("*.py")) == set()


def test_the_conftest_imports_only_the_guard_and_the_gate():
    # It runs, with all it imports, before anything can be armed; and so
    # do this package's __init__.py, which imports nothing and only
    # defines functions, and Sync's tiers, which imports only the shared
    # gate.
    assert conftest_imports(HERE / "conftest.py") == {
        *("hosttools", "guard", ".", "tiers")
    }
    assert conftest_imports(HERE / "tiers.py") == {
        *("os", "sys", "pathlib", "Path", "PurePosixPath"),
        *("hosttools", "tiers", ".", "words"),
    }
    package = ast.parse((HERE / "__init__.py").read_text(encoding="utf-8"))
    for node in package.body:
        docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        assert docstring or isinstance(node, ast.FunctionDef), ast.dump(node)[:80]


def test_this_test_is_armed():
    # conftest.py wires the guard for this directory: its run's frame.
    assert len(guard._armed) == 1
