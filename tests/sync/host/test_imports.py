"""The host package's import rules, in both directions.

The package runs on a host with nothing of ParishKit installed, so it
imports only the standard library and itself, and so do the two parent
packages every zipapp carries. Nothing else in ParishKit imports it: it is
reached only through its zipapps and its tests.
"""

import ast
import os
import sys
import tomllib
from pathlib import Path

import pytest

from parishkit.sync.host import build, paths

from . import words
from .neutral import EXAMPLE

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "src"
PACKAGE = SOURCE / "parishkit" / "sync" / "host"
NAME = "parishkit.sync.host"
HOST_TESTS = ROOT / "tests" / "sync" / "host"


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


def foreign(names):
    """Return the names that are neither standard nor this package's.

    A standard module the host's python3 may lack counts as foreign.
    """
    return {
        name
        for name in names
        if (
            name.split(".")[0] not in sys.stdlib_module_names
            or name.split(".")[0] in NOT_ON_THE_HOST
            or any(name == m or name.startswith(f"{m}.") for m in NOT_ON_THE_HOST)
        )
        and name != NAME
        and not name.startswith(f"{NAME}.")
    }


@pytest.mark.parametrize("path", sorted(PACKAGE.rglob("*.py")), ids=lambda p: p.name)
def test_the_package_imports_only_the_standard_library_and_itself(path):
    assert foreign(imports(path)) == set()


@pytest.mark.parametrize("parent", build.PARENTS)
def test_the_parents_each_zipapp_carries_import_only_the_standard_library(parent):
    names = imports(SOURCE / parent)
    assert foreign(names) == set()
    assert not {name for name in names if name.startswith("parishkit")}


# Directories that hold no code of this repository's.
NOT_CODE = frozenset(words(".git .venv venv node_modules __pycache__ build dist"))


def python_files():
    """Every Python file of the repository but the package and its tests."""
    for directory, subdirectories, names in os.walk(ROOT):
        subdirectories[:] = sorted(
            name
            for name in subdirectories
            if name not in NOT_CODE and not name.startswith(".")
        )
        here = Path(directory)
        # Only the package's own tests may import it: they run under the
        # tier L and S guard and the tier gate; nothing else does.
        if here.is_relative_to(PACKAGE) or here.is_relative_to(HOST_TESTS):
            continue
        yield from (here / name for name in sorted(names) if name.endswith(".py"))


def test_nothing_outside_the_package_and_the_tests_imports_it():
    # Every directory is scanned, so a new one is covered by default.
    users = []
    for path in python_files():
        if any(n == NAME or n.startswith(f"{NAME}.") for n in imports(path)):
            users.append(str(path.relative_to(ROOT)))
    assert users == []


def test_no_entry_point_names_the_package():
    # The tools are zipapps, never console scripts or plugins.
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = project.get("project", {})
    targets = [*project.get("scripts", {}).values()]
    targets += [*project.get("gui-scripts", {}).values()]
    for group in project.get("entry-points", {}).values():
        targets += [*group.values()]
    assert [t for t in targets if t.split(":")[0].startswith(NAME)] == []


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


# The modules every product's host tools will share (#3469, the shared
# updater's slice 4; ``layout``'s docstring): none reads Sync's paths,
# state or containers, which reach them as arguments instead (a
# ``layout.Layout``, Sync's ``oneoff.check``, its refusals), so each may
# import only the others here. A later change moves them to a package of
# their own; until then this keeps Sync out of them.
SHARED = frozenset(
    words(
        "build download durable flow host layout locks output runtime "
        "supervise syscalls"
    )
)


# What ``reached`` reports for an absolute ``import`` of the package or
# any module of it: never one of ``SHARED``, so always a violation.
WHOLE = "<the package by its absolute name>"


def own(names):
    """Return the package's own modules among ``names``, by short name."""
    start = f"{NAME}."
    return {
        name[len(start) :].split(".")[0] for name in names if name.startswith(start)
    }


def reached(path, source=SOURCE):
    """Return the package's own modules one file may reach, by short name:
    those it imports (``own``), and ``WHOLE`` if it imports the package,
    or any module of it, by its absolute name (a plain ``import``). That
    binds ``parishkit``, through which every module of the package
    already imported (Sync's ``paths`` included, in a zipapp) is an
    attribute away, unseen by ``own``; the shared modules import one
    another relatively instead."""
    absolute = {
        alias.name
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Import)
        for alias in node.names
    }
    whole = any(name == NAME or name.startswith(f"{NAME}.") for name in absolute)
    return own(imports(path, source)) | ({WHOLE} if whole else set())


@pytest.mark.parametrize("name", sorted(SHARED))
def test_a_shared_module_imports_no_module_of_syncs(name):
    path = PACKAGE / f"{name}.py"
    assert path.is_file(), f"{name} is listed as shared but is not in the package"
    assert reached(path) - SHARED == set()


@pytest.mark.parametrize(
    ("source", "sync"),
    [
        ("from . import paths\n", {"paths"}),
        ("from .state import Refused\n", {"state"}),
        ("from . import layout, oneoff\n", {"oneoff"}),
        (f"import {NAME}.release\n", {"release", WHOLE}),
        # The package by its absolute name: its modules, Sync's among
        # them, are attributes of what that binds.
        (f"import {NAME}\nX = {NAME}.paths.LIB_DIR\n", {WHOLE}),
        (f"import {NAME} as host\n", {WHOLE}),
        (f"import {NAME}.layout\n", {WHOLE}),
        ("from .layout import ROOT\nfrom . import output, supervise\n", set()),
    ],
)
def test_a_shared_module_that_imports_syncs_fails(tmp_path, source, sync):
    # A file at the package's place, so relative imports resolve as there.
    path = tmp_path / "src" / "parishkit" / "sync" / "host" / "example.py"
    path.parent.mkdir(parents=True)
    path.write_text(source, encoding="utf-8")
    assert reached(path, tmp_path / "src") - SHARED == sync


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
