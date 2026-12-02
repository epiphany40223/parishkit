"""Static assets: the adopted family and Sync layers, served by staticfiles."""

from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.staticfiles import finders

from parishkit.sync import cli

ASSETS = (
    "sync/parishkit.css",
    "sync/sync.css",
    "sync/icons.svg",
    "sync/theme.js",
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


def test_sync_layer_imports_the_family_layer_beside_it():
    """sync.css imports parishkit.css by a relative address, and notes that
    the family layer moves to shared code with #2420."""
    text = Path(finders.find("sync/sync.css")).read_text()
    assert '@import url("parishkit.css");' in text
    assert "#2420" in text


def test_the_family_layer_declares_no_accent():
    """Product layer contract: the accent tokens live only in sync.css."""
    family = Path(finders.find("sync/parishkit.css")).read_text()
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
    for name in ("sync/theme.js", "sync/sync.css", "sync/sync.js"):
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
    sync.css's @import to the hashed family layer."""
    from django.contrib.staticfiles.storage import ManifestStaticFilesStorage
    from django.core.management import call_command
    from django.test import override_settings

    backend = "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
    storages = {**settings.STORAGES, "staticfiles": {"BACKEND": backend}}
    with override_settings(STATIC_ROOT=tmp_path, STORAGES=storages):
        call_command("collectstatic", interactive=False, verbosity=0)
        storage = ManifestStaticFilesStorage()
        hashed = storage.stored_name("sync/sync.css")
        family = storage.stored_name("sync/parishkit.css")
    assert hashed != "sync/sync.css"
    assert family.rsplit("/", 1)[1] in (tmp_path / hashed).read_text()
