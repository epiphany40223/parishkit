"""Import rules every product obeys, run in both products' test runs.

No product imports another (Sync, Stewardship and Statements, #3413);
shared code imports none of them. Statements imports no shared code either:
CI runs nothing of Statements for a shared change (tools/ci/affected.py).

The products ship separately (docs/specs/sync/spec.md, "Product boundaries",
#2207), and CI skips one product's jobs for the other's changes only because
of this boundary (tools/ci/affected.py). The check is static, with no Django
and no imports of the code, so it runs in both products' test runs: every
Python file under ``src/parishkit`` and the product test trees is parsed, and
each import, relative import or dotted module string that names a product
package it may not use fails here. Repo-wide source rules that must also hold
for Sync live here too, because Sync's run collects this file
(SYNC_SHARED_TESTS in tests/conftest.py) and Stewardship's tests do not run
for a Sync-only change.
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
# harness, which may exercise either product; the shared host modules'
# tests (tests/hosttools) are shared code's, which imports no product.
CHECKED = (
    *("src/parishkit", "tests/hosttools", "tests/sync", "tests/stewardship"),
    "tests/statements",
)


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
                crosses = product is not None and product != owner
                # Statements alone also imports no shared code.
                if crosses or (owner == "statements" and shared_code(name)):
                    found.append((relative, name))
    return found


def shared_code(name):
    """Whether a dotted module name is ParishKit's shared code: the package
    itself, or a module of it outside every product."""
    parts = name.split(".")
    return parts[0] == "parishkit" and (
        len(parts) == 1 or parts[1] not in affected.PRODUCTS
    )


def test_no_product_imports_another_and_shared_code_imports_neither():
    """The real tree respects the boundary."""
    assert violations(ROOT) == []


def test_the_boundary_check_fires_for_every_kind_of_crossing(tmp_path):
    """A synthetic tree proves each forbidden edge trips the check.

    A known limit: outside tests/sync, only ``parishkit.…`` and
    ``tests.…`` strings count as module names, so a bare ``"sync.…"``
    string in tests/hosttools (a ``monkeypatch.setattr`` target, say) is
    not seen (affected.DOTTED; see the next test).
    """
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
        # The shared host modules' tests are shared code's: no product.
        "tests/hosttools/__init__.py": "",
        "tests/hosttools/test_x.py": (
            "import parishkit.sync.host.paths\nfrom stewardship import x\n"
            "from parishkit.hosttools import layout\nfrom . import fakehost\n"
        ),
        # Statements (#3413) is a product like the others.
        "src/parishkit/legacy.py": "import parishkit.statements.pdf\n",
        "src/parishkit/statements/__init__.py": "",
        "src/parishkit/statements/pdf.py": (
            "import parishkit.config\nfrom parishkit.stewardship import x\n"
            "from parishkit.statements import window\nfrom . import build\n"
        ),
        "tests/statements/__init__.py": "",
        "tests/statements/test_d.py": (
            "import sync.fake\nimport tests.statements\nfrom parishkit import retry\n"
            "from parishkit.statements import pdf\n"
        ),
        # Top-level shared tests are not checked.
        "tests/test_c.py": "import parishkit.stewardship\nimport parishkit.sync\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    assert sorted(violations(tmp_path)) == [
        ("src/parishkit/legacy.py", "parishkit.statements.pdf"),
        ("src/parishkit/shared.py", "parishkit.sync"),
        # Unlike the others, Statements imports no shared code.
        ("src/parishkit/statements/pdf.py", "parishkit.config"),
        ("src/parishkit/statements/pdf.py", "parishkit.stewardship"),
        ("src/parishkit/statements/pdf.py", "parishkit.stewardship.x"),
        ("src/parishkit/stewardship/cli.py", "parishkit.sync.views"),
        ("src/parishkit/stewardship/cli.py", "parishkit.sync.views.x"),
        ("src/parishkit/sync/settings.py", "parishkit.stewardship.accounts"),
        ("src/parishkit/sync/views.py", "parishkit.stewardship"),
        ("tests/hosttools/test_x.py", "parishkit.sync.host.paths"),
        ("tests/hosttools/test_x.py", "stewardship"),
        ("tests/hosttools/test_x.py", "stewardship.x"),
        ("tests/statements/test_d.py", "parishkit"),
        ("tests/statements/test_d.py", "parishkit.retry"),
        ("tests/statements/test_d.py", "sync.fake"),
        ("tests/stewardship/test_b.py", "tests.sync"),
        ("tests/stewardship/test_b.py", "tests.sync.fakes"),
        ("tests/sync/test_a.py", "stewardship.helpers"),
        ("tests/sync/test_a.py", "tests.stewardship"),
        ("tests/sync/test_a.py", "tests.stewardship.factory"),
    ]


def test_a_bare_sync_string_is_an_import_only_in_syncs_tests(tmp_path):
    """A "sync.…" string names a module only in tests/sync, where pytest
    puts tests/ on the path (#2665 review S2). In shared code it is no
    import: the legacy pk_sync_ps_to_* tools' config keys ("sync.lists")
    stay inside the boundary."""
    files = {
        "src/parishkit/legacy.py": 'KEYS = ["sync.lists", "sync.groups"]\n',
        "tests/sync/browser/test_page.py": 'PLUGINS = ["sync.fake_mod.shapes"]\n',
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    legacy, page = (tmp_path / name for name in files)
    assert affected.imported_names(legacy, tmp_path) == []
    assert affected.imported_names(page, tmp_path) == ["sync.fake_mod.shapes"]
    assert violations(tmp_path) == []


def test_no_oauth2client_imports():
    """No package source references the deprecated oauth2client library."""
    for path in (ROOT / "src" / "parishkit").rglob("*.py"):
        assert "oauth2client" not in path.read_text(encoding="utf-8"), path


def test_only_a_products_key_store_imports_the_encryption_core():
    """``parishkit.aead`` needs ``cryptography``, which the base package, the
    shared command-line tools and the host tools' zipapps do not have (#2470).
    The text is checked first, since parsing every file takes seconds."""
    package = ROOT / "src" / "parishkit"
    users = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if "node_modules" not in path.parts
        and "aead" in path.read_text(encoding="utf-8")
        and "parishkit.aead" in affected.imported_names(path, ROOT)
    }
    assert users == {
        "stewardship/accounts/cryptography.py",
        "sync/secrets/crypto.py",
    }


# ParishSoft's write entry points. Stewardship's publication worker is their
# only caller, which tests/stewardship/test_publication_worker.py pins over
# the whole source tree; Stewardship's tests do not run for a Sync-only
# change, so this repeats the rule for Sync's own trees in Sync's run.
# Change this list and that test's owner names together.
PARISHSOFT_WRITES = (
    "BoundedPublicationSession",
    "write_member_contact",
    "probe_member_record",
    "open_operator",
    "contact_smoke",
    "contact_writes",
)


def test_sync_never_names_a_parishsoft_write_entry_point():
    """Sync reads ParishSoft; only Stewardship's worker may write to it."""
    found = [
        (path.relative_to(ROOT).as_posix(), name)
        for tree in ("src/parishkit/sync", "tests/sync")
        for path in sorted((ROOT / tree).rglob("*.py"))
        for name in PARISHSOFT_WRITES
        if name in path.read_text(encoding="utf-8")
    ]
    assert found == []
