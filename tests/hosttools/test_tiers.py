"""This directory's tier lists, its one gated directory (tier P), and
the shared gate with no gated directories (tier S).

The gate's own rules, gated directories included, are tested through
a product's gate, which is the shared one with the product's settings
(Sync's, ``tests/sync/host/test_tiers.py``); here, this directory's
lists and its wiring.
"""

import ast
import sys
import types
from pathlib import Path

import pytest

from . import nested, tiers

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


def test_a_gate_without_gated_directories_leaves_out_only_the_unlisted(
    tmp_path, monkeypatch, capsys
):
    files = {
        "test_listed.py": "def test_listed():\n    pass\n",
        "test_unlisted.py": "raise RuntimeError('imported')\n",
        "process/test_p.py": "def test_p():\n    pass\n",
    }
    gate = tiers.Gate(tmp_path, {"test_listed.py", "process/test_p.py"}, "darwin", {})
    status, reports = nested.run(tmp_path, monkeypatch, files, plugins=[gate])
    assert status == pytest.ExitCode.OK
    assert set(reports.tests) == {"test_listed", "test_p"}
    assert "Shared host tests left out here: " in capsys.readouterr().out
    # On Linux, everything is collected: no directory here is gated.
    assert tiers.Gate(tmp_path, set(), "linux", {}).left_out(tmp_path / "x.py") is None


def test_a_nested_run_leaves_the_loaded_modules_as_they_were(
    tmp_path, monkeypatch, capsys
):
    # pytest drops a loaded "conftest" before it imports a tree's own, so
    # a nested run would lose this repository's for every later test.
    ours = types.ModuleType("conftest")
    monkeypatch.setitem(sys.modules, "conftest", ours)
    files = {
        "conftest.py": "SEEN = True\n",
        "test_it.py": "def test_it():\n    pass\n",
    }
    status, reports = nested.run(tmp_path, monkeypatch, files)
    assert status == pytest.ExitCode.OK
    assert set(reports.tests) == {"test_it"}
    assert sys.modules["conftest"] is ours
    assert not [
        name
        for name, module in list(sys.modules.items())
        if str(getattr(module, "__file__", "")).startswith(str(tmp_path))
    ]


def test_this_directory_is_gated(request):
    # conftest.py wires the gate for this directory, with its lists.
    conftest = next(
        plugin
        for plugin in request.config.pluginmanager.get_plugins()
        if getattr(plugin, "__file__", None)
        and Path(plugin.__file__).resolve() == (HERE / "conftest.py").resolve()
    )
    gate = conftest.GATE
    assert gate.root == HERE and gate.gated == tiers.GATED
    assert gate.eligible == tiers.LOGIC | tiers.STRUCTURAL | tiers.HELPERS


def test_tier_p_is_gated_by_its_own_variable_and_left_alone_by_the_guard(request):
    # Only the sync-process CI job sets the variable (test_ci_affected.py).
    assert tiers.PROCESS == "PARISHKIT_RUN_HOST_PROCESS_TESTS"
    assert [(str(d), v) for d, v, _ in tiers.GATED] == [("process", tiers.PROCESS)]
    gate = tiers.Gate(HERE, platform="linux", environ={}, gated=tiers.GATED)
    assert "PARISHKIT_RUN_HOST_PROCESS_TESTS=1" in gate.left_out(HERE / "process")
    on = {tiers.PROCESS: "1"}
    assert (
        tiers.Gate(HERE, platform="linux", environ=on, gated=tiers.GATED).left_out(
            HERE / "process" / "test_x.py"
        )
        is None
    )
    assert tiers.Gate(HERE, platform="darwin", environ=on, gated=tiers.GATED).left_out(
        HERE / "process" / "test_x.py"
    )
    conftest = next(
        plugin
        for plugin in request.config.pluginmanager.get_plugins()
        if getattr(plugin, "__file__", None)
        and Path(plugin.__file__).resolve() == (HERE / "conftest.py").resolve()
    )
    assert conftest.GUARD.exclude == (HERE / "process",)


def requires_first(source):
    """Whether a module's first statement after its docstring and its
    import of ``require`` is ``require`` with tier P's variable."""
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
            and ast.unparse(call.func) == "require"
            and [ast.unparse(arg) for arg in call.args[:1]] == [repr(tiers.PROCESS)]
        )
    return False


def test_every_module_of_tier_p_requires_its_variable_first():
    found = sorted((HERE / "process").rglob("*.py"))
    assert found
    for path in found:
        assert requires_first(path.read_text(encoding="utf-8")), path
    assert not requires_first(
        "import os\nrequire('PARISHKIT_RUN_HOST_PROCESS_TESTS')\n"
    )
