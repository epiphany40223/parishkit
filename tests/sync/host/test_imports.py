"""The host packages' import rules, in both directions.

Sync's host package and the shared one every product's host tools use
(``parishkit.hosttools``, #3521) run on a host with nothing of ParishKit
installed. The shared package imports only the standard library and
itself, never a product; Sync's imports only the standard library, itself
and the shared package; and so do the parent packages every zipapp
carries. Nothing else in ParishKit imports either: they are reached only
through their zipapps and their tests (and the shared one through the
host packages of the products that use it).
"""

import ast
import os
import sys
import tomllib
from pathlib import Path

import pytest

from parishkit.hosttools import build
from parishkit.sync.host import paths, tools

from . import words
from .neutral import EXAMPLE

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "src"
PACKAGE = SOURCE / "parishkit" / "sync" / "host"
NAME = "parishkit.sync.host"
HOST_TESTS = ROOT / "tests" / "sync" / "host"
SHARED = SOURCE / "parishkit" / "hosttools"
SHARED_NAME = "parishkit.hosttools"
SHARED_TESTS = ROOT / "tests" / "hosttools"


def imports(path, source=SOURCE):
    """Return the absolute module names one file imports.

    A relative import is resolved from the file's own package under
    ``source`` (a file elsewhere has none).
    """
    package = ()
    if path.is_relative_to(source):
        package = path.relative_to(source).with_suffix("").parts[:-1]
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else ()
            module = ".".join([*base, *([node.module] if node.module else [])])
            # ``from a import b`` may import module ``a.b``.
            found.add(module)
            found.update(f"{module}.{alias.name}" for alias in node.names)
    return found


# Standard modules Ubuntu 24.04's python3 (3.12) lacks: those Debian
# splits into packages of their own, and those newer Pythons added. The
# rest is judged by the running interpreter's list, which is 3.12's in CI.
NOT_ON_THE_HOST = frozenset(
    words(
        "ensurepip idlelib lib2to3 test tkinter turtle turtledemo venv "
        "dbm.gnu dbm.sqlite3 annotationlib compression _colorize _pyrepl"
    )
)


def within(name, packages):
    """Whether a dotted name is one of ``packages`` or inside one."""
    return any(name == m or name.startswith(f"{m}.") for m in packages)


def foreign(names, own=(NAME, SHARED_NAME)):
    """Return the names that are neither standard nor in the ``own``
    packages (by default Sync's host package and the shared one).

    A standard module the host's python3 may lack counts as foreign.
    """
    return {
        name
        for name in names
        if (
            name.split(".")[0] not in sys.stdlib_module_names
            or name.split(".")[0] in NOT_ON_THE_HOST
            or within(name, NOT_ON_THE_HOST)
        )
        and not within(name, own)
    }


@pytest.mark.parametrize("path", sorted(PACKAGE.rglob("*.py")), ids=lambda p: p.name)
def test_the_package_imports_only_the_standard_library_itself_and_the_shared(path):
    assert foreign(imports(path)) == set()


@pytest.mark.parametrize("path", sorted(SHARED.rglob("*.py")), ids=lambda p: p.name)
def test_the_shared_package_imports_only_the_standard_library_and_itself(path):
    # Never a product: what is a product's own reaches it as an argument.
    assert foreign(imports(path), own=(SHARED_NAME,)) == set()


PARENTS = sorted(
    {name for tool in tools.TOOLS.values() for name in build.parents(tool)}
)


def test_the_parents_are_the_packages_of_both():
    assert PARENTS == [
        "parishkit/__init__.py",
        "parishkit/hosttools/__init__.py",
        "parishkit/sync/__init__.py",
        "parishkit/sync/host/__init__.py",
    ]


@pytest.mark.parametrize("parent", PARENTS)
def test_the_parents_each_zipapp_carries_import_only_the_standard_library(parent):
    names = imports(SOURCE / parent)
    assert foreign(names, own=()) == set()
    assert not {name for name in names if name.startswith("parishkit")}


# Directories that hold no code of this repository's.
NOT_CODE = frozenset(words(".git .venv venv node_modules __pycache__ build dist"))


def python_files(*allowed):
    """Every Python file of the repository but those under ``allowed``."""
    for directory, subdirectories, names in os.walk(ROOT):
        subdirectories[:] = sorted(
            name
            for name in subdirectories
            if name not in NOT_CODE and not name.startswith(".")
        )
        here = Path(directory)
        if any(here.is_relative_to(directory) for directory in allowed):
            continue
        yield from (here / name for name in sorted(names) if name.endswith(".py"))


def users(name, *allowed):
    """The repository's Python files outside ``allowed`` that import the
    package ``name`` or a module of it. Every directory is scanned, so a
    new one is covered by default."""
    return [
        str(path.relative_to(ROOT))
        for path in python_files(*allowed)
        if any(within(found, (name,)) for found in imports(path))
    ]


def test_nothing_outside_the_package_and_the_tests_imports_it():
    # Only the package's own tests may import it: they run under the tier
    # L and S guard and the tier gate; nothing else does.
    assert users(NAME, PACKAGE, HOST_TESTS) == []


def test_nothing_but_the_host_packages_and_their_tests_imports_the_shared():
    # The shared package's tests and Sync's host tests (which test it with
    # Sync's layout and checks) run under the guard and the gate too.
    assert users(SHARED_NAME, SHARED, PACKAGE, SHARED_TESTS, HOST_TESTS) == []


def test_no_entry_point_names_the_package():
    # The tools are zipapps, never console scripts or plugins.
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = project.get("project", {})
    targets = [*project.get("scripts", {}).values()]
    targets += [*project.get("gui-scripts", {}).values()]
    for group in project.get("entry-points", {}).values():
        targets += [*group.values()]
    assert [t for t in targets if within(t.split(":")[0], (NAME, SHARED_NAME))] == []


# The top-level package, built rather than written out: tools/ci/affected.py
# follows any literal dotted ``parishkit.…`` string in Sync's tests as an
# import, so "parishkit.cli" here would put cli and what it names into
# Sync's import closure, and Sync's CI would run for unrelated changes.
TOP = NAME.split(".")[0]


@pytest.mark.parametrize(
    ("source", "names"),
    [
        ("import yaml\n", {"yaml"}),
        ("from django.conf import settings\n", {"django.conf", "django.conf.settings"}),
        ("from parishkit import cli\n", {TOP, f"{TOP}.cli"}),
        ("from ... import config\n", {TOP, f"{TOP}.config"}),
        (
            "from ..accounts import signin\n",
            {"parishkit.sync.accounts", "parishkit.sync.accounts.signin"},
        ),
        ("import json\nfrom . import paths\n", set()),
        # Sync's host package may import the shared one.
        (f"from {SHARED_NAME} import output\n", set()),
        ("import tkinter\n", {"tkinter"}),
        ("import dbm.gnu\n", {"dbm.gnu"}),
    ],
)
def test_a_foreign_import_fails(tmp_path, source, names):
    # A file at the package's place, so relative imports resolve as there.
    path = tmp_path / "src" / "parishkit" / "sync" / "host" / "example.py"
    path.parent.mkdir(parents=True)
    path.write_text(source, encoding="utf-8")
    assert foreign(imports(path, tmp_path / "src")) == names


@pytest.mark.parametrize(
    "source",
    ["import parishkit.sync.host.paths\n", "from parishkit.sync import host\n"],
)
def test_an_outside_import_of_the_package_is_seen(tmp_path, source):
    path = tmp_path / "src" / "parishkit" / "sync" / "example.py"
    path.parent.mkdir(parents=True)
    path.write_text(source, encoding="utf-8")
    names = imports(path, tmp_path / "src")
    assert any(n == NAME or n.startswith(f"{NAME}.") for n in names)


def bound(path):
    """Return the ``parishkit`` modules one file imports by a plain
    ``import``. That binds ``parishkit``, through which every module
    already imported (in a zipapp, Sync's ``paths`` among them) is an
    attribute away, unseen by ``imports``; the shared modules import one
    another relatively instead."""
    return {
        alias.name
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Import)
        for alias in node.names
        if within(alias.name, (TOP,))
    }


@pytest.mark.parametrize("path", sorted(SHARED.rglob("*.py")), ids=lambda p: p.name)
def test_a_shared_module_binds_no_package_by_its_absolute_name(path):
    assert bound(path) == set()


@pytest.mark.parametrize(
    ("source", "found"),
    [
        # A product's module, absolutely or relatively.
        (
            "from parishkit.sync.host import paths\n",
            {"parishkit.sync.host", "parishkit.sync.host.paths"},
        ),
        (
            "from ..sync.host import paths\n",
            {"parishkit.sync.host", "parishkit.sync.host.paths"},
        ),
        ("from ..sync import host\n", {"parishkit.sync", "parishkit.sync.host"}),
        # The package by its absolute name: every module already imported,
        # a product's among them, is an attribute of what that binds.
        (f"import {SHARED_NAME}.layout\n", {f"{SHARED_NAME}.layout"}),
        (f"import {SHARED_NAME} as shared\n", {SHARED_NAME}),
        ("from .layout import ROOT\nfrom . import output, supervise\n", set()),
    ],
)
def test_a_shared_module_that_reaches_a_product_fails(tmp_path, source, found):
    # A file at the shared package's place, so relative imports resolve
    # as there.
    path = tmp_path / "src" / "parishkit" / "hosttools" / "example.py"
    path.parent.mkdir(parents=True)
    path.write_text(source, encoding="utf-8")
    seen = foreign(imports(path, tmp_path / "src"), own=(SHARED_NAME,)) | bound(path)
    assert seen == found


def test_the_shared_modules_tests_layout_shares_nothing_with_syncs():
    # The shared modules' own tests run on a product's layout that is not
    # Sync's (``neutral``), so a shared module that still read one of
    # Sync's paths or words would fail them.
    def values(layout):
        """Every path and word one layout holds, as text."""
        return {
            str(value)
            for value in (
                layout.product,
                layout.log,
                layout.log_label,
                *vars(layout.locks).values(),
                layout.work_dir,
                layout.lib_dir,
                layout.cosign,
            )
        }

    assert values(EXAMPLE) & values(paths.LAYOUT) == set()
