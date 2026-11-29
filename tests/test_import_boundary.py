"""Sync and Stewardship never import each other; shared code imports neither.

The products ship separately (docs/specs/sync/spec.md, "Product boundaries",
#2207), and CI skips one product's jobs for the other's changes only because
of this boundary (tools/ci/affected.py). The check is static, with no Django
and no imports of the code, so it runs in both products' test runs: every
Python file under ``src/parishkit`` and the product test trees is parsed, and
each import, relative import or dotted module string that names a product
package it may not use fails here.
"""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "ci_affected", ROOT / "tools" / "ci" / "affected.py"
)
affected = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(affected)

# The trees the boundary covers. Top-level tests/*.py are shared test
# harness, which may exercise either product.
CHECKED = ("src/parishkit", "tests/sync", "tests/stewardship")


def target_product(name):
    """Return the product a dotted module name belongs to, or None.

    ``parishkit.<product>`` and ``tests.<product>`` name a product, and so
    does a bare ``<product>``: pytest puts ``tests/`` on the import path, so
    ``import stewardship.x`` reaches Stewardship's test package.
    """
    parts = name.split(".")
    if parts[0] in ("parishkit", "tests") and len(parts) > 1:
        parts = parts[1:]
    return parts[0] if parts[0] in affected.PRODUCTS else None


def violations(root):
    """List ``(file, imported name)`` pairs that cross the product boundary."""
    found = []
    for tree in CHECKED:
        for path in sorted((root / tree).rglob("*.py")):
            if "node_modules" in path.parts:
                continue
            relative = path.relative_to(root).as_posix()
            owner = affected.product_of(relative)
            for name in affected.imported_names(path, root):
                product = target_product(name)
                if product is not None and product != owner:
                    found.append((relative, name))
    return found


def test_no_product_imports_another_and_shared_code_imports_neither():
    """The real tree respects the boundary."""
    assert violations(ROOT) == []


def test_the_boundary_check_fires_for_every_kind_of_crossing(tmp_path):
    """A synthetic tree proves each forbidden edge trips the check."""
    files = {
        "src/parishkit/__init__.py": "",
        "src/parishkit/config.py": "",
        # Shared code may import shared code only.
        "src/parishkit/shared.py": "import parishkit.config\nimport parishkit.sync\n",
        "src/parishkit/sync/__init__.py": "",
        "src/parishkit/sync/views.py": (
            "from parishkit import config\n"
            "from .. import stewardship\n"
            "from parishkit.sync import views\n"
        ),
        "src/parishkit/sync/settings.py": "APPS = ['parishkit.stewardship.accounts']\n",
        "src/parishkit/stewardship/__init__.py": "",
        "src/parishkit/stewardship/cli.py": (
            "import parishkit.config\nfrom parishkit.sync.views import x\n"
        ),
        "tests/sync/__init__.py": "",
        "tests/sync/test_a.py": (
            "from ..stewardship import factory\nimport stewardship.helpers\n"
        ),
        "tests/stewardship/__init__.py": "",
        "tests/stewardship/test_b.py": "from tests.sync import fakes\n",
        # Top-level shared tests are not checked.
        "tests/test_c.py": "import parishkit.stewardship\nimport parishkit.sync\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    assert sorted(violations(tmp_path)) == [
        ("src/parishkit/shared.py", "parishkit.sync"),
        ("src/parishkit/stewardship/cli.py", "parishkit.sync.views"),
        ("src/parishkit/stewardship/cli.py", "parishkit.sync.views.x"),
        ("src/parishkit/sync/settings.py", "parishkit.stewardship.accounts"),
        ("src/parishkit/sync/views.py", "parishkit.stewardship"),
        ("tests/stewardship/test_b.py", "tests.sync"),
        ("tests/stewardship/test_b.py", "tests.sync.fakes"),
        ("tests/sync/test_a.py", "stewardship.helpers"),
        ("tests/sync/test_a.py", "tests.stewardship"),
        ("tests/sync/test_a.py", "tests.stewardship.factory"),
    ]
