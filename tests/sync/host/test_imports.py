"""Sync's host package's import rules, in both directions.

Sync's host package runs on a host with nothing of ParishKit installed.
It imports only the standard library, itself and the shared package
every product's host tools use (``parishkit.hosttools``, #3521), and so
do the parent packages every zipapp carries. Nothing else in ParishKit
imports it: it is reached only through its zipapps and its tests. The
shared package's own rules, which name the products' host packages that
may import it, are the shared tests' (``tests/hosttools/test_imports.py``).
"""

import tomllib

import pytest
from hosttools.imports import (
    ROOT,
    SHARED_NAME,
    SOURCE,
    TOP,
    foreign,
    imports,
    users,
    within,
)
from hosttools.neutral import EXAMPLE

from parishkit.hosttools import build
from parishkit.sync.host import paths, tools

PACKAGE = SOURCE / "parishkit" / "sync" / "host"
NAME = "parishkit.sync.host"
HOST_TESTS = ROOT / "tests" / "sync" / "host"
# The one module of the application's own it may import too: the format of a schema
# fingerprint and its comparison, so that there is one of each (HT-R-044).
FINGERPRINT = "parishkit.schema_fingerprint"
# What Sync's host package may import beside the standard library.
OWN = (NAME, SHARED_NAME, FINGERPRINT)


@pytest.mark.parametrize("path", sorted(PACKAGE.rglob("*.py")), ids=lambda p: p.name)
def test_the_package_imports_only_the_standard_library_itself_and_the_shared(path):
    assert foreign(imports(path), OWN) == set()


def test_the_applications_one_module_imports_only_the_standard_library():
    assert tools.FINGERPRINT == (FINGERPRINT,)
    names = imports(SOURCE / f"{FINGERPRINT.replace('.', '/')}.py")
    assert foreign(names, own=()) == set()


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


def test_nothing_outside_the_package_and_the_tests_imports_it():
    # Only the package's own tests may import it: they run under the tier
    # L and S guard and the tier gate; nothing else does.
    assert users(NAME, PACKAGE, HOST_TESTS) == []


def test_no_entry_point_names_the_package():
    # The tools are zipapps, never console scripts or plugins.
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = project.get("project", {})
    targets = [*project.get("scripts", {}).values()]
    targets += [*project.get("gui-scripts", {}).values()]
    for group in project.get("entry-points", {}).values():
        targets += [*group.values()]
    assert [t for t in targets if within(t.split(":")[0], (NAME,))] == []


@pytest.mark.parametrize(
    ("source", "names"),
    [
        # What the shared tests' examples show for the shared package
        # (third-party and missing standard modules) holds here too; these
        # are Sync's own: relative imports from its place, and the shared
        # package, which it may import.
        ("from parishkit import cli\n", {TOP, f"{TOP}.cli"}),
        ("from ... import config\n", {TOP, f"{TOP}.config"}),
        (
            "from ..accounts import signin\n",
            {"parishkit.sync.accounts", "parishkit.sync.accounts.signin"},
        ),
        ("import json\nfrom . import paths\n", set()),
        # Sync's host package may import the shared one.
        (f"from {SHARED_NAME} import output\n", set()),
    ],
)
def test_a_foreign_import_fails(tmp_path, source, names):
    # A file at the package's place, so relative imports resolve as there.
    path = tmp_path / "src" / "parishkit" / "sync" / "host" / "example.py"
    path.parent.mkdir(parents=True)
    path.write_text(source, encoding="utf-8")
    assert foreign(imports(path, tmp_path / "src"), OWN) == names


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
