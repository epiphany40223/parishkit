"""Pins the products' browser tests share (#2458).

Both products' runs collect this file (SYNC_SHARED_TESTS in
tests/conftest.py), so a change to either product's pin, which only that
product's run would otherwise see, is checked against the other's.
"""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def axe_pin(product):
    """The exact axe-core version a product's browser tests install.

    Each product keeps its own package.json under tests/<product>/browser,
    so no test crosses the product boundary; it must list axe-core alone,
    exactly, and its lock file must agree.
    """
    directory = ROOT / "tests" / product / "browser"
    package = json.loads((directory / "package.json").read_text())
    lock = json.loads((directory / "package-lock.json").read_text())
    assert package["private"] is True
    assert set(package["devDependencies"]) == {"axe-core"}
    pin = package["devDependencies"]["axe-core"]
    assert all(part.isdigit() for part in pin.split(".")), pin
    assert lock["packages"]["node_modules/axe-core"]["version"] == pin
    return pin


def test_sync_and_stewardship_pin_the_same_axe_core():
    """One axe-core version for both products, so an upgrade is one decision."""
    assert axe_pin("sync") == axe_pin("stewardship")
