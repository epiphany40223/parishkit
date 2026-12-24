"""The shared host package's import rules (tier S).

``parishkit.hosttools`` (#3521) runs on a host with nothing of ParishKit
installed, inside each product's zipapps. It imports only the standard
library and itself, never a product: what is a product's own reaches it
as an argument. Nothing in ParishKit imports it but the products' host
packages and the host tests (``HOST_PACKAGES``), which run under the tier
L and S guard and the tier gate, and the whole-update test
(``WHOLE_UPDATE``), which runs only in its own container. A product whose
host tools come to use it adds its host package and host tests there; that
package's own import rules are its own host tests' (Sync's,
``tests/sync/host/test_imports.py``).
"""

import tomllib

import pytest

from .imports import (
    ROOT,
    SHARED,
    SHARED_NAME,
    SHARED_TESTS,
    TOP,
    bound,
    foreign,
    imports,
    users,
    within,
)

# Each product whose host tools are built from the shared package: its
# host package and its host tests, by their paths under the repository.
HOST_PACKAGES = {
    "sync": ("src/parishkit/sync/host", "tests/sync/host"),
    "stewardship": ("src/parishkit/stewardship/host", "tests/stewardship/host"),
}
# The test of one whole update with the real updater (#3830). It needs
# Stewardship's own test helpers, so it can't be one of the host tests; the
# root conftest's ``container_only`` gate keeps it off a developer's machine.
WHOLE_UPDATE = "tests/stewardship/test_whole_update.py"
# A product's host package, for the examples: no real product's, built
# rather than written out (see imports.TOP).
PRODUCT = f"{TOP}.product.host"


@pytest.mark.parametrize("path", sorted(SHARED.rglob("*.py")), ids=lambda p: p.name)
def test_the_shared_package_imports_only_the_standard_library_and_itself(path):
    # Never a product: what is a product's own reaches it as an argument.
    assert foreign(imports(path), own=(SHARED_NAME,)) == set()


@pytest.mark.parametrize("path", sorted(SHARED.rglob("*.py")), ids=lambda p: p.name)
def test_a_shared_module_binds_no_package_by_its_absolute_name(path):
    assert bound(path) == set()


def test_each_host_package_listed_is_there():
    for product, directories in HOST_PACKAGES.items():
        for directory in directories:
            assert (ROOT / directory).is_dir(), (product, directory)


def test_nothing_but_the_host_packages_and_their_tests_imports_the_shared(request):
    # The shared package's tests and each product's host tests (which test
    # it with the product's layout and checks) run under the guard and the
    # gate too.
    allowed = [ROOT / name for names in HOST_PACKAGES.values() for name in names]
    assert users(SHARED_NAME, SHARED, SHARED_TESTS, *allowed) == [WHOLE_UPDATE]
    # That one file is allowed only while the gate holds it.
    gate = request.config.pluginmanager.get_plugin("container_only")
    assert WHOLE_UPDATE.removeprefix("tests/") in gate.FILES


def test_no_entry_point_names_the_shared_package():
    # It is carried in each product's zipapps, never a console script or
    # plugin.
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    project = project.get("project", {})
    targets = [*project.get("scripts", {}).values()]
    targets += [*project.get("gui-scripts", {}).values()]
    for group in project.get("entry-points", {}).values():
        targets += [*group.values()]
    assert [t for t in targets if within(t.split(":")[0], (SHARED_NAME,))] == []


def example(tmp_path, source):
    """A file at the shared package's place, so relative imports resolve
    as there."""
    path = tmp_path / "src" / "parishkit" / "hosttools" / "example.py"
    path.parent.mkdir(parents=True)
    path.write_text(source, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    ("source", "names"),
    [
        ("import yaml\n", {"yaml"}),
        ("from django.conf import settings\n", {"django.conf", "django.conf.settings"}),
        (f"from {TOP} import cli\n", {TOP, f"{TOP}.cli"}),
        ("from .. import config\n", {TOP, f"{TOP}.config"}),
        ("import json\nfrom . import output\n", set()),
        ("import tkinter\n", {"tkinter"}),
        ("import dbm.gnu\n", {"dbm.gnu"}),
    ],
)
def test_a_foreign_import_fails(tmp_path, source, names):
    path = example(tmp_path, source)
    assert foreign(imports(path, tmp_path / "src"), own=(SHARED_NAME,)) == names


@pytest.mark.parametrize(
    ("source", "found"),
    [
        # A product's module, absolutely or relatively.
        (f"from {PRODUCT} import paths\n", {PRODUCT, f"{PRODUCT}.paths"}),
        ("from ..product.host import paths\n", {PRODUCT, f"{PRODUCT}.paths"}),
        ("from ..product import host\n", {f"{TOP}.product", PRODUCT}),
        # The package by its absolute name: every module already imported,
        # a product's among them, is an attribute of what that binds.
        (f"import {SHARED_NAME}.layout\n", {f"{SHARED_NAME}.layout"}),
        (f"import {SHARED_NAME} as shared\n", {SHARED_NAME}),
        ("from .layout import ROOT\nfrom . import output, supervise\n", set()),
    ],
)
def test_a_shared_module_that_reaches_a_product_fails(tmp_path, source, found):
    path = example(tmp_path, source)
    seen = foreign(imports(path, tmp_path / "src"), own=(SHARED_NAME,)) | bound(path)
    assert seen == found
