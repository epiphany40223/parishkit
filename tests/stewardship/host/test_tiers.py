"""Stewardship's explicit tier lists, the shared collection gate as its
host tests use it, and the shared guard's rules for the files it guards
here (tier S)."""

import ast
from pathlib import Path

from hosttools.guarded import conftest_imports, ffi_users, wide_fixtures

from . import tiers

HERE = tiers.HERE


def test_every_python_file_here_is_on_exactly_one_list():
    files = {
        path.relative_to(HERE).as_posix()
        for path in HERE.rglob("*.py")
        if "__pycache__" not in path.parts
    }
    lists = (tiers.LOGIC, tiers.STRUCTURAL, tiers.HELPERS)
    assert files == set().union(*lists)
    assert sum(len(names) for names in lists) == len(files)


def test_the_tier_lists_name_only_test_modules():
    for name in tiers.LOGIC | tiers.STRUCTURAL:
        assert name.rsplit("/", 1)[-1].startswith("test_"), name
    for name in tiers.HELPERS:
        assert not name.rsplit("/", 1)[-1].startswith("test_"), name


def test_this_directory_is_gated_and_guarded(request):
    # conftest.py wires the gate and the guard for this directory.
    conftest = next(
        plugin
        for plugin in request.config.pluginmanager.get_plugins()
        if getattr(plugin, "__file__", None)
        and Path(plugin.__file__).resolve() == (HERE / "conftest.py").resolve()
    )
    gate = conftest.GATE
    assert gate.root == HERE and gate.gated == ()
    assert gate.eligible == tiers.LOGIC | tiers.STRUCTURAL | tiers.HELPERS
    assert gate.label == "Stewardship host tests"
    assert conftest.GUARD is not None


def test_off_linux_an_unlisted_file_here_is_left_out():
    gate = tiers.shared.Gate(HERE, tiers.LOGIC, "darwin", {})
    assert gate.left_out(HERE / "test_unlisted.py") is not None
    assert gate.left_out(HERE / "test_update.py") is None


def test_no_fixture_here_outlives_a_module():
    for path in HERE.rglob("*.py"):
        assert wide_fixtures(path.read_text(encoding="utf-8")) == [], path.name


def test_no_file_here_uses_a_foreign_function_interface():
    assert ffi_users(HERE.rglob("*.py")) == set()


def test_the_conftest_imports_only_the_guard_and_the_gate():
    # It runs, with all it imports, before anything can be armed; and so
    # do this package's __init__.py, which imports nothing and only
    # defines functions, and these tiers, which import only the shared
    # gate.
    assert conftest_imports(HERE / "conftest.py") == {
        *("hosttools", "guard", ".", "tiers")
    }
    assert conftest_imports(HERE / "tiers.py") == {
        *("pathlib", "Path", "hosttools", "tiers", ".", "words")
    }
    package = ast.parse((HERE / "__init__.py").read_text(encoding="utf-8"))
    for node in package.body:
        docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        assert docstring or isinstance(node, ast.FunctionDef), ast.dump(node)[:80]
