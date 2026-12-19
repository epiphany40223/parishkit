"""Each product's run never imports another product's test modules (#2207).

Sync's tests import Sync-only models at module level, which fails under
Stewardship's settings (those apps are not installed), and the reverse. A
skip applied after import would be too late, so tests/conftest.py keeps
pytest from collecting, and so importing, the other product's tests at all.
This runs a child pytest over a synthetic tree that uses the real conftest,
where each product's test module fails at import under the wrong settings.
Statements' tests belong to neither run (#3413): its module fails at any
import here.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Fails to import unless this run uses the named product's settings, like a
# module importing that product's models.
GUARD = (
    "from django.conf import settings\n"
    "if not settings.SETTINGS_MODULE.startswith('parishkit.{product}.'):\n"
    "    raise ImportError('{product} tests imported under other settings')\n"
    "def test_{product}():\n"
    "    pass\n"
)


@pytest.fixture
def tree(tmp_path):
    """A tests/ tree with the real conftest, product tests and shared tests."""
    tests = tmp_path / "tests"
    for product in ("sync", "stewardship"):
        (tests / product).mkdir(parents=True)
        (tests / product / "__init__.py").write_text("")
        (tests / product / "test_models.py").write_text(GUARD.format(product=product))
    # The shared host modules' tests run with Sync's (#3521), so they too
    # fail at import under Stewardship's settings.
    (tests / "hosttools").mkdir()
    (tests / "hosttools" / "__init__.py").write_text("")
    (tests / "hosttools" / "test_host.py").write_text(
        GUARD.format(product="sync").replace("def test_sync", "def test_host")
    )
    (tests / "statements").mkdir()
    (tests / "statements" / "__init__.py").write_text("")
    (tests / "statements" / "test_pdf.py").write_text(
        "raise ImportError('Statements tests run only in statements.yml')\n"
    )
    shutil.copy(ROOT / "tests" / "conftest.py", tests / "conftest.py")
    (tests / "test_import_boundary.py").write_text("def test_boundary():\n    pass\n")
    (tests / "test_shared.py").write_text("def test_shared():\n    pass\n")
    return tmp_path


def collect(root, settings):
    """Collect root's tests in a child pytest; return its exit code and IDs."""
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"DJANGO_SETTINGS_MODULE", "PYTHONPATH"}
    }
    # This checkout's package, not whatever another checkout installed.
    env["PYTHONPATH"] = str(ROOT / "src")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests",
            f"--ds={settings}",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    ids = [line for line in result.stdout.splitlines() if "::" in line]
    return result.returncode, ids, result.stdout + result.stderr


def test_stewardship_collection_never_imports_sync_tests(tree):
    """Stewardship's run collects everything except tests/sync,
    tests/hosttools and tests/statements."""
    code, ids, output = collect(tree, "parishkit.stewardship.settings.test")
    assert code == 0, output
    assert sorted(ids) == [
        "tests/stewardship/test_models.py::test_stewardship",
        "tests/test_import_boundary.py::test_boundary",
        "tests/test_shared.py::test_shared",
    ]


def test_sync_collection_never_imports_stewardship_tests(tree):
    """Sync's run collects tests/sync, tests/hosttools and the shared
    tests it names only."""
    code, ids, output = collect(tree, "parishkit.sync.settings.test")
    assert code == 0, output
    assert sorted(ids) == [
        "tests/hosttools/test_host.py::test_host",
        "tests/sync/test_models.py::test_sync",
        "tests/test_import_boundary.py::test_boundary",
    ]
