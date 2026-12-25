"""Stewardship's host package's import rules, in both directions (tier S).

Stewardship's host package runs on a host with nothing of ParishKit
installed. It imports only the standard library, itself and the shared
package every product's host tools use (``parishkit.hosttools``), and so
do the parent packages its zipapp carries: never Django or the rest of
Stewardship. Nothing else in ParishKit imports it: it is reached only
through its zipapp, its tests and the whole-update test
(``WHOLE_UPDATE``), which runs only in its own container. The shared
package's own rules, which name the products' host packages that may import
it, are the shared tests' (``tests/hosttools/test_imports.py``).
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
from parishkit.stewardship.host import paths, tools

PACKAGE = SOURCE / "parishkit" / "stewardship" / "host"
NAME = "parishkit.stewardship.host"
HOST_TESTS = ROOT / "tests" / "stewardship" / "host"
# The one module of the application's own it may import too: the format of a
# schema fingerprint and its comparison, so that there is one of each (#3591).
FINGERPRINT = "parishkit.schema_fingerprint"
# What Stewardship's host package may import beside the standard library.
OWN = (NAME, SHARED_NAME, FINGERPRINT)
# The test of one whole update with the real updater (#3830). It needs the
# other operator tests' stand-ins, so it can't be a host test; the root
# conftest's ``container_only`` gate keeps it off a developer's machine.
WHOLE_UPDATE = "tests/stewardship/test_whole_update.py"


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
        "parishkit/stewardship/__init__.py",
        "parishkit/stewardship/host/__init__.py",
    ]


@pytest.mark.parametrize("parent", PARENTS)
def test_the_parents_its_zipapp_carries_import_only_the_standard_library(parent):
    names = imports(SOURCE / parent)
    assert foreign(names, own=()) == set()
    assert not {name for name in names if name.startswith("parishkit")}


def test_nothing_outside_the_package_and_its_tests_imports_it(request):
    # Only the package's own tests may import it: they run under the tier
    # L and S guard and the tier gate; nothing else does. The one other file
    # is allowed only while the container-only gate holds it.
    assert users(NAME, PACKAGE, HOST_TESTS) == [WHOLE_UPDATE]
    gate = request.config.pluginmanager.get_plugin("container_only")
    assert WHOLE_UPDATE.removeprefix("tests/") in gate.FILES


def test_no_entry_point_names_the_package():
    # Its tools are zipapps, never console scripts or plugins.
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
        ("from parishkit import cli\n", {TOP, f"{TOP}.cli"}),
        ("from ... import config\n", {TOP, f"{TOP}.config"}),
        (
            "from ..campaigns import models\n",
            {
                "parishkit.stewardship.campaigns",
                "parishkit.stewardship.campaigns.models",
            },
        ),
        ("from django.conf import settings\n", {"django.conf", "django.conf.settings"}),
        ("import json\nfrom . import paths\n", set()),
        (f"from {SHARED_NAME} import output\n", set()),
    ],
)
def test_a_foreign_import_fails(tmp_path, source, names):
    # A file at the package's place, so relative imports resolve as there.
    path = tmp_path / "src" / "parishkit" / "stewardship" / "host" / "example.py"
    path.parent.mkdir(parents=True)
    path.write_text(source, encoding="utf-8")
    assert foreign(imports(path, tmp_path / "src"), OWN) == names


def test_the_shared_modules_tests_layout_shares_nothing_with_stewardships():
    # The shared modules' own tests run on a layout that is no product's
    # (``neutral``), so a shared module that read one of Stewardship's
    # paths or words would fail them.
    def values(layout):
        """Every path and word one layout holds, as text."""
        return {
            str(value)
            for value in (
                layout.product,
                layout.log,
                *vars(layout.locks).values(),
                layout.work_dir,
                layout.lib_dir,
                layout.cosign,
            )
        }

    assert values(EXAMPLE) & values(paths.LAYOUT) == set()
