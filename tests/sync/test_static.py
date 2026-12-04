"""Static assets: the adopted family and Sync layers, served by staticfiles."""

import re
from pathlib import Path

import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.staticfiles import finders

import parishkit.sync as sync
import parishkit.ui as ui
from parishkit.sync import cli

# Where each half of the assets ships: the shared family layer, and Sync's.
FAMILY = Path(ui.__file__).parent / "static" / "parishkit"
SYNC = Path(sync.__file__).parent

ASSETS = (
    "parishkit/parishkit.css",
    "parishkit/icons.svg",
    "parishkit/theme.js",
    "parishkit/shell.css",
    "parishkit/shell.js",
    "sync/sync.css",
    "sync/sync.js",
    "sync/components/shell.css",
    "sync/components/states.css",
    "sync/components/wizard.css",
    "sync/components/wizard.js",
    "sync/components/settings.css",
    "sync/components/settings.js",
    "sync/components/credentials.css",
    "sync/components/config-form.css",
    "sync/components/config-form.js",
    "sync/components/collection-table.css",
    "sync/components/collection-table.js",
    "sync/components/module-requests.js",
)


def test_staticfiles_is_installed_and_every_asset_is_found():
    """The finders locate each asset the shell links."""
    assert "django.contrib.staticfiles" in settings.INSTALLED_APPS
    assert settings.STATIC_URL == "/static/"
    for name in ASSETS:
        assert finders.find(name), name


def test_every_static_reference_in_a_template_is_found():
    """Each literal ``{% static %}`` in Sync's templates names a file the
    finders find, so a template left with a moved file's old path fails."""
    stale = []
    count = 0
    for template in sorted(SYNC.rglob("templates/**/*.html")):
        text = template.read_text()
        names = re.findall(r"""\{%\s*static\s+(?:"([^"]+)"|'([^']+)')\s*%\}""", text)
        # A computed name could not be checked, so none may slip past.
        assert len(names) == len(re.findall(r"\{%\s*static\s", text)), template
        count += len(names)
        for name in map("".join, names):
            if finders.find(name) is None:
                stale.append((template.name, name))
    assert stale == []
    assert count >= 100


def test_sync_layer_imports_the_shared_family_layer():
    """sync.css imports the shared app's parishkit.css and then its shell.css
    by relative addresses, and only those copies ship: Sync keeps none of the
    family files (#2600) and no shell of its own (#2627, UI-R-007)."""
    text = Path(finders.find("sync/sync.css")).read_text()
    family = text.index('@import url("../parishkit/parishkit.css");')
    assert family < text.index('@import url("../parishkit/shell.css");')
    for name in ("parishkit.css", "icons.svg", "theme.js", "shell.css", "shell.js"):
        (found,) = finders.find(f"parishkit/{name}", find_all=True)
        assert Path(found).parent == FAMILY, name
        # sync/components/shell.css is the Dashboard's own sheet, not a copy
        # (tests/test_ui_shell.py checks that no Sync sheet copies the shell).
        dashboard = SYNC / "core/static/sync/components/shell.css"
        copies = [p for p in SYNC.rglob(name) if p != dashboard]
        assert copies == [], name


def test_the_shared_app_holds_only_the_family_layer():
    """The family layer's app is neither product's: static files only, with
    no models, templates or migrations, under a label of its own (#2600)."""
    config = apps.get_app_config("parishkit_ui")
    assert config.name == "parishkit.ui"
    assert list(config.get_models()) == []
    package = Path(config.path)
    for name in ("models.py", "migrations", "templates"):
        assert not (package / name).exists(), name


def test_the_family_layer_declares_no_accent():
    """Product layer contract: the accent tokens live only in sync.css."""
    family = Path(finders.find("parishkit/parishkit.css")).read_text()
    product = Path(finders.find("sync/sync.css")).read_text()
    for token in ("--accent:", "--accent-hover:", "--focus:", "--selection:"):
        assert token not in family, token
        assert token in product, token


def test_no_prototype_only_code_shipped():
    """The demo frames and prototype-only classes stay in the prototypes."""
    for name in ASSETS:
        text = Path(finders.find(name)).read_text()
        for marker in (".proto-", ".shell-demo-", ".states-frame", "#menu-open"):
            assert marker not in text, (name, marker)


@pytest.mark.django_db
def test_pages_link_the_assets_by_static_url(signed_in):
    """Every page loads the layers and the script from STATIC_URL only."""
    body = signed_in.get("/").content.decode()
    for name in (
        "parishkit/theme.js",
        "parishkit/shell.js",
        "sync/sync.css",
        "sync/sync.js",
    ):
        assert f"/static/{name}" in body, name
    assert "/static/sync/components/shell.css" in body
    assert "/static/sync/components/states.css" in body


def test_static_root_is_a_bootstrap_path_with_a_cli_override():
    """STATIC_ROOT follows the data directory and can be overridden."""
    parser = cli.build_parser()
    options = parser.parse_args(["--static-root", "/srv/static", "check"])
    assert options.static_root == "/srv/static"
    from parishkit.sync.settings import base

    assert base.STATIC_ROOT is None
    from parishkit.sync import settings as settings_package

    source = (Path(settings_package.__file__).parent / "production.py").read_text()
    assert "STATIC_ROOT = _BOOTSTRAP.static_root" in source


def test_production_collects_hashed_names_and_rewrites_the_import(tmp_path):
    """Hashed, cache-safe names (production's storage, pinned in
    test_process; serving them is #2225's), and the manifest rewrites
    sync.css's @imports, which climb out of sync/, to the hashed family
    layer and shell, so production never loads the unhashed files."""
    from django.contrib.staticfiles.storage import ManifestStaticFilesStorage
    from django.core.management import call_command
    from django.test import override_settings

    backend = "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
    storages = {**settings.STORAGES, "staticfiles": {"BACKEND": backend}}
    with override_settings(STATIC_ROOT=tmp_path, STORAGES=storages):
        call_command("collectstatic", interactive=False, verbosity=0)
        storage = ManifestStaticFilesStorage()
        hashed = storage.stored_name("sync/sync.css")
        imported = [
            storage.stored_name(f"parishkit/{name}")
            for name in ("parishkit.css", "shell.css")
        ]
    assert hashed != "sync/sync.css"
    text = (tmp_path / hashed).read_text()
    for name, stored in zip(("parishkit.css", "shell.css"), imported, strict=True):
        assert stored != f"parishkit/{name}"
        # The rewritten import is the hashed file's address from sync/.
        assert f'@import url("../{stored}");' in text
        assert f'@import url("../parishkit/{name}")' not in text
        assert (tmp_path / stored).is_file()
