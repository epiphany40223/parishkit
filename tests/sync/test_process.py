"""Settings, the SQLite pragmas, gunicorn's configuration and the CLI."""

import sqlite3
from pathlib import Path

import pytest
from django.conf import settings
from django.db import OperationalError
from django.db.backends.sqlite3.base import DatabaseWrapper

from parishkit.sync import cli, runtime, scheduler, server
from parishkit.sync.settings.base import sqlite_database

ROOT = Path(__file__).resolve().parents[2]


def test_cookie_names_are_sync_specific():
    """Sync's cookies cannot collide with another portal's on the same host."""
    assert settings.SESSION_COOKIE_NAME == "pk_sync_session"
    assert settings.CSRF_COOKIE_NAME == "pk_sync_csrf"
    assert settings.LANGUAGE_COOKIE_NAME == "pk_sync_language"
    assert settings.SESSION_COOKIE_SECURE and settings.CSRF_COOKIE_SECURE
    assert settings.SESSION_COOKIE_HTTPONLY and settings.CSRF_COOKIE_HTTPONLY


def test_middleware_order():
    """Proxy trust runs first, then the CSP envelope (UI-S-001); the barrier
    runs after the sign-in check."""
    middleware = settings.MIDDLEWARE
    assert middleware[0] == "parishkit.sync.proxy.ProxyTrustMiddleware"
    assert middleware[1] == "parishkit.sync.csp.ContentSecurityPolicyMiddleware"
    assert "django.contrib.auth.middleware.LoginRequiredMiddleware" not in middleware
    assert middleware.index(
        "parishkit.sync.inplace.LoginRequiredMiddleware"
    ) < middleware.index("parishkit.sync.maintenance.MaintenanceMiddleware")


def test_no_password_backend():
    """The only backend is the session-only allowlist backend."""
    from parishkit.sync.settings import base

    assert base.AUTHENTICATION_BACKENDS == [
        "parishkit.sync.accounts.backends.AllowlistBackend"
    ]


def open_database(path, blocker):
    """Open ``path`` the way Django does with Sync's settings."""
    wrapper = DatabaseWrapper(
        {
            **sqlite_database(path)["default"],
            "TIME_ZONE": None,
            "CONN_MAX_AGE": 0,
            "CONN_HEALTH_CHECKS": False,
            "AUTOCOMMIT": True,
            "ATOMIC_REQUESTS": False,
            "TEST": {},
        },
        "probe",
    )
    with blocker.unblock():
        wrapper.ensure_connection()
    return wrapper


def test_new_database_gets_wal_and_incremental_vacuum(tmp_path, django_db_blocker):
    """migrate's initialization creates the file with WAL and incremental vacuum."""
    path = tmp_path / "data" / "sync.sqlite3"
    assert runtime.initialize_database(path) is True
    assert runtime.initialize_database(path) is False
    wrapper = open_database(path, django_db_blocker)
    try:
        with django_db_blocker.unblock(), wrapper.cursor() as cursor:
            cursor.execute("CREATE TABLE t (x)")
            values = {
                pragma: cursor.execute(f"PRAGMA {pragma}").fetchone()[0]
                for pragma in ("journal_mode", "auto_vacuum", "synchronous")
            }
    finally:
        wrapper.close()
    # auto_vacuum 2 = INCREMENTAL; synchronous 1 = NORMAL.
    assert values == {"journal_mode": "wal", "auto_vacuum": 2, "synchronous": 1}
    assert sqlite_database(path)["default"]["OPTIONS"]["transaction_mode"] == (
        "IMMEDIATE"
    )


def test_a_missing_database_is_never_created(tmp_path, django_db_blocker):
    """Outside migrate, a missing file is an error, not a new empty database."""
    path = tmp_path / "missing.sqlite3"
    with pytest.raises(OperationalError):
        open_database(path, django_db_blocker)
    assert not path.exists()


def test_connecting_needs_no_write_lock(tmp_path, django_db_blocker):
    """Opening a connection succeeds while another process holds the write lock."""
    path = tmp_path / "sync.sqlite3"
    runtime.initialize_database(path)
    writer = sqlite3.connect(path, isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")
    try:
        wrapper = open_database(path, django_db_blocker)
        wrapper.close()
    finally:
        writer.execute("ROLLBACK")
        writer.close()


def test_production_settings_come_from_the_bootstrap(tmp_path, monkeypatch):
    """The production profile reads the installed bootstrap, not the process."""
    import importlib
    import sys

    monkeypatch.setenv("PARISHKIT_ROOT", "/parishkit")
    boot = runtime.load(
        overrides={"data_dir": tmp_path / "data"}, environ={"PARISHKIT_ROOT": "/x"}
    )
    monkeypatch.setattr(runtime, "_current", boot)
    monkeypatch.delitem(sys.modules, "parishkit.sync.settings.production", False)
    production = importlib.import_module("parishkit.sync.settings.production")
    assert production.DATABASES["default"]["NAME"] == (
        f"file:{tmp_path}/data/sync.sqlite3?mode=rw"
    )
    data = tmp_path / "data"
    key = runtime.secret_key(data / "secret_key")
    assert key == production.SECRET_KEY
    assert data / "maintenance" == production.SYNC_MAINTENANCE_FILE
    # Where Sync's unit mounts what the server's updater writes.
    unit = (ROOT / "deploy/sync/host/parishkit-sync.container").read_text()
    said = production.SYNC_UPDATE_STATUS
    assert said.name == "update-status.json"
    assert f"Volume=/var/lib/parishkit-sync/status:{said.parent}:ro\n" in unit
    assert production.ALLOWED_HOSTS == []
    assert production.STORAGES["staticfiles"]["BACKEND"] == (
        "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
    )
    sys.modules.pop("parishkit.sync.settings.production")


def test_fixture_urls_stay_out_of_production(tmp_path, monkeypatch, client, settings):
    """The test-only routes (``tests/sync/fixture_urls.py``: the in-place
    fixture page, the CSRF rotation and echo, the failing view) are not in
    the URLconf the production settings serve, and answer 404 there."""
    import importlib
    import sys

    from django.urls import Resolver404, URLPattern, resolve

    from sync import fixture_urls

    boot = runtime.load(
        overrides={"data_dir": tmp_path / "data"}, environ={"PARISHKIT_ROOT": "/x"}
    )
    monkeypatch.setattr(runtime, "_current", boot)
    monkeypatch.delitem(sys.modules, "parishkit.sync.settings.production", False)
    production = importlib.import_module("parishkit.sync.settings.production")
    sys.modules.pop("parishkit.sync.settings.production")
    settings.ROOT_URLCONF = production.ROOT_URLCONF
    paths = [
        "/" + str(route.pattern).replace("<slug:outcome>", "plain")
        for route in fixture_urls.urlpatterns
        if isinstance(route, URLPattern)
    ]
    assert "/fixture/rotate-csrf/" in paths and "/fixture/csrf-cookie/" in paths
    for path in paths:
        with pytest.raises(Resolver404):
            resolve(path, urlconf=production.ROOT_URLCONF)
        assert client.get(path).status_code == 404, path


@pytest.fixture
def boot(tmp_path, monkeypatch):
    """Install a bootstrap with a known bind address for gunicorn's config."""
    config = tmp_path / "sync.yaml"
    config.write_text("bind: 10.89.0.5:8000\n")
    value = runtime.load(config, environ={})
    monkeypatch.setattr(runtime, "_current", value)
    return value


def test_gunicorn_runs_one_worker(boot):
    """One worker (it hosts the scheduler), no preload, no control socket."""
    app = server.SyncApplication()
    assert app.cfg.workers == 1
    assert app.cfg.preload_app is False
    assert app.cfg.control_socket_disable is True
    assert app.cfg.bind == ["10.89.0.5:8000"]
    assert app.cfg.worker_class_str == "gthread"
    # parishkit.sync.proxy is the only authority on forwarded headers.
    assert app.cfg.forwarded_allow_ips == []
    assert app.cfg.secure_scheme_headers == {}
    assert app.cfg.forwarder_headers == []


def test_gunicorn_ignores_forwarded_scheme_from_loopback(boot, monkeypatch):
    """Even from loopback, gunicorn leaves X-Forwarded-Proto to Django."""
    from gunicorn.http.parser import RequestParser
    from gunicorn.http.wsgi import create

    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    cfg = server.SyncApplication().cfg
    raw = b"GET / HTTP/1.1\r\nHost: x\r\nX-Forwarded-Proto: https\r\n\r\n"
    request = next(iter(RequestParser(cfg, iter([raw]), ("127.0.0.1", 5000))))
    _, environ = create(request, None, ("127.0.0.1", 5000), ("127.0.0.1", 8000), cfg)
    assert environ["wsgi.url_scheme"] == "http"
    assert environ["HTTP_X_FORWARDED_PROTO"] == "https"


def test_worker_init_starts_the_scheduler(boot, monkeypatch):
    """The post_worker_init hook is the scheduler seam's single call site. It
    first puts SIGCHLD at its default, which the scheduler's threads, off the
    main thread, could not (PS-R-003)."""
    from parishkit import child_start
    from parishkit.sync.logbook import retention
    from parishkit.sync.secrets import reencrypt

    calls = []
    monkeypatch.setattr(child_start, "default_sigchld", lambda: calls.append("reset"))
    monkeypatch.setattr(scheduler, "start", lambda worker: calls.append("start"))
    # Their own tests cover them; here they would start real threads.
    monkeypatch.setattr(reencrypt, "start", lambda: None)
    monkeypatch.setattr(retention, "start", lambda: None)
    server.SyncApplication().cfg.post_worker_init(object())
    assert calls == ["reset", "start"]


def test_parse_applies_path_overrides(tmp_path):
    """Global options before the command override the bootstrap file."""
    config = tmp_path / "sync.yaml"
    config.write_text("data_dir: /from/file\n")
    boot, command, args = cli.parse(
        [
            "--config",
            str(config),
            "--database",
            str(tmp_path / "db"),
            "migrate",
            "--noinput",
        ]
    )
    assert boot.data_dir == runtime.Path("/from/file")
    assert boot.database == tmp_path / "db"
    assert (command, args) == ("migrate", ["--noinput"])


def test_only_migrate_creates_the_database(tmp_path, monkeypatch):
    """migrate initializes the file first; other commands never create it."""
    monkeypatch.setattr(runtime, "_current", None)
    monkeypatch.setattr(cli, "run_command", lambda command, args: 0)
    database = tmp_path / "sync.sqlite3"
    cli.main(["--data-dir", str(tmp_path), "check"])
    assert not database.exists()
    cli.main(["--data-dir", str(tmp_path), "migrate"])
    assert database.exists()


def test_version_needs_no_gunicorn(monkeypatch, capsys):
    """--version and management commands never import the server."""
    import sys

    monkeypatch.delitem(sys.modules, "parishkit.sync.server", raising=False)
    monkeypatch.setitem(sys.modules, "gunicorn", None)
    assert cli.main(["--version"]) == 0
    assert "parishkit.sync.server" not in sys.modules


def test_main_installs_then_runs_django(tmp_path, monkeypatch):
    """A non-serve command is a Django management command, run after install."""
    seen = {}
    monkeypatch.setattr(runtime, "_current", None)
    monkeypatch.setattr(
        cli,
        "run_command",
        lambda command, args: (
            seen.update(run=(command, args), boot=runtime._current) or 0
        ),
    )
    assert cli.main(["--data-dir", str(tmp_path), "check", "--deploy"]) == 0
    assert seen["run"] == ("check", ["--deploy"])
    assert seen["boot"].data_dir == tmp_path


def test_main_serve_runs_gunicorn(tmp_path, monkeypatch):
    """``serve`` runs gunicorn in-process."""
    calls = []
    monkeypatch.setattr(runtime, "_current", None)
    monkeypatch.setattr(cli, "serve", lambda: calls.append(runtime._current) or 0)
    assert cli.main(["--data-dir", str(tmp_path), "serve"]) == 0
    assert calls[0].data_dir == tmp_path


def manifest_storage(tmp_path):
    """Production's hashed storage, rooted at ``tmp_path``."""
    from django.test import override_settings

    backend = "django.contrib.staticfiles.storage.ManifestStaticFilesStorage"
    storages = {**settings.STORAGES, "staticfiles": {"BACKEND": backend}}
    return override_settings(STATIC_ROOT=tmp_path, STORAGES=storages)


def test_serve_refuses_to_start_without_the_static_manifest(
    tmp_path, monkeypatch, capsys
):
    """With hashed static names, a missing manifest would fail every page
    while health passed; serve refuses with a clear message instead."""
    from parishkit.sync import server

    monkeypatch.setattr(
        server.SyncApplication, "run", lambda self: pytest.fail("gunicorn ran")
    )
    with manifest_storage(tmp_path):
        assert cli.serve() == 2
    err = capsys.readouterr().err
    assert "static files manifest is missing" in err
    assert "collectstatic" in err


@pytest.mark.django_db
def test_serve_starts_once_static_files_are_collected(tmp_path, monkeypatch):
    """After collectstatic the manifest lists sync/sync.css and serve runs
    (on a migrated database, which serve checks for)."""
    from django.core.management import call_command

    from parishkit.sync import server

    ran = []
    monkeypatch.setattr(server.SyncApplication, "run", lambda self: ran.append(1))
    with manifest_storage(tmp_path):
        call_command("collectstatic", interactive=False, verbosity=0)
        assert cli.serve() == 0
    assert ran == [1]


def test_system_check_reports_a_missing_manifest(tmp_path):
    """``sync_core.E001`` fires for a missing manifest and is silent with the
    test settings' plain storage; it is a deployment check only, so migrate
    and collectstatic never need a manifest."""
    from django.core.checks import registry

    from parishkit.sync.core import checks

    assert checks.check_static_manifest(None) == []
    assert checks.check_static_manifest in registry.registry.get_checks(True)
    assert checks.check_static_manifest not in registry.registry.get_checks(False)
    with manifest_storage(tmp_path):
        (missing,) = checks.check_static_manifest(None)
        assert missing.id == "sync_core.E001" and "missing" in missing.msg
        assert "collectstatic" in missing.hint


def test_system_check_reports_a_damaged_manifest(tmp_path):
    """A manifest that is not valid JSON (or an unknown version) is a clear
    problem, not a traceback: serve prints it, check --deploy reports E001."""
    from parishkit.sync.core import checks

    with manifest_storage(tmp_path):
        (tmp_path / "staticfiles.json").write_text("{not json")
        (problem,) = checks.manifest_problems()
        assert problem == (
            f"The static files manifest in {tmp_path} cannot be read; it is damaged."
        )
        # Valid JSON of the wrong shape: an unknown version, not an object,
        # or paths that are not names. Each is damaged, never "no manifest".
        for text in (
            '{"version": "99", "paths": {}}',
            "[]",
            "null",
            '"x"',
            '{"version": "1.1", "paths": 7}',
            '{"version": "1.1", "paths": {"sync/sync.css": 7}}',
        ):
            (tmp_path / "staticfiles.json").write_text(text)
            (problem,) = checks.manifest_problems()
            assert problem.endswith("cannot be read; it is damaged."), text
        (error,) = checks.check_static_manifest(None)
        assert error.id == "sync_core.E001" and "damaged" in error.msg


def test_system_check_requires_every_asset_in_the_manifest(tmp_path):
    """A manifest from a release without a newer asset (here theme.js) is
    refused: every file the finders list must be present."""
    import json

    from django.core.management import call_command

    from parishkit.sync.core import checks

    with manifest_storage(tmp_path):
        call_command("collectstatic", interactive=False, verbosity=0)
        assert checks.manifest_problems() == []
        manifest = tmp_path / "staticfiles.json"
        data = json.loads(manifest.read_text())
        del data["paths"]["parishkit/theme.js"]
        manifest.write_text(json.dumps(data))
        assert checks.manifest_problems() == [
            "The static files manifest does not list parishkit/theme.js."
        ]


def test_system_check_ignores_what_collectstatic_ignores(tmp_path):
    """A .DS_Store or an editor backup beside the assets is not collected,
    so the check does not demand it of the manifest."""
    from django.core.management import call_command
    from django.test import override_settings

    from parishkit.sync.core import checks

    extra = tmp_path / "extra"
    extra.mkdir()
    (extra / ".DS_Store").write_bytes(b"\x00")
    (extra / "foo.css~").write_text("backup")
    (extra / "foo.css").write_text("body{}")
    with (
        manifest_storage(tmp_path / "collected"),
        override_settings(STATICFILES_DIRS=[str(extra)]),
    ):
        call_command("collectstatic", interactive=False, verbosity=0)
        assert checks.manifest_problems() == []
        assert (tmp_path / "collected" / "foo.css").exists()
        assert not (tmp_path / "collected" / "foo.css~").exists()


def test_system_check_detects_an_outdated_hash(tmp_path):
    """A manifest listing sync/sync.js under another release's hash is stale
    (the hash of files Django does not post-process must match the source)."""
    import json

    from django.core.management import call_command

    from parishkit.sync.core import checks

    with manifest_storage(tmp_path):
        call_command("collectstatic", interactive=False, verbosity=0)
        manifest = tmp_path / "staticfiles.json"
        data = json.loads(manifest.read_text())
        data["paths"]["sync/sync.js"] = "sync/sync.0123456789ab.js"
        manifest.write_text(json.dumps(data))
        (problem,) = checks.manifest_problems()
        assert problem.startswith(
            "The static files manifest's sync/sync.js is sync/sync.0123456789ab.js"
        )
        assert problem.endswith("the manifest is stale.")


def test_main_reports_a_bad_bootstrap(tmp_path, capsys):
    """A missing named file is a clear error, not a traceback, and not the
    status of a wrong call, for any command: the updater never repeats one."""
    assert cli.main(["--config", str(tmp_path / "missing.yaml"), "check"]) == 1
    assert "parishkit-sync:" in capsys.readouterr().err


@pytest.mark.parametrize(
    "argv", [["--version"], ["--config", "/missing/sync.yaml", "--version"]]
)
def test_version_reads_no_configuration(argv, capsys):
    """--version answers even when the named bootstrap file is missing, with
    Sync's own version (never the distribution's, which is Stewardship's)."""
    from parishkit.sync.version import VERSION

    assert cli.main(argv) == 0
    assert capsys.readouterr().out == f"parishkit-sync {VERSION}\n"


def test_the_version_is_a_release_version_read_without_importing():
    """A sync-vX.Y.Z tag must equal "sync-v" + VERSION, which the release
    workflow reads from the file alone (runpy), so the file stays a plain
    assignment of an X.Y.Z string with no imports."""
    import re
    import runpy

    import parishkit.sync.version as module

    found = runpy.run_path(module.__file__)["VERSION"]
    assert re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", found)
    assert "import" not in Path(module.__file__).read_text().split('"""')[-1]


def test_a_command_is_required(capsys):
    """With no command, usage is printed and the exit status is 2."""
    with pytest.raises(SystemExit) as exc:
        cli.main([])
    assert exc.value.code == 2


def test_foreign_settings_module_is_refused(tmp_path, monkeypatch, capsys):
    """An inherited non-Sync settings module stops the command before it runs."""
    ran = []
    monkeypatch.setattr(runtime, "_current", None)
    monkeypatch.setenv("DJANGO_SETTINGS_MODULE", "otherproject.settings")
    monkeypatch.setattr(cli, "run_command", lambda *call: ran.append(call))
    assert cli.main(["--data-dir", str(tmp_path), "migrate"]) == 1
    assert ran == []
    assert runtime._current is None
    assert not (tmp_path / "sync.sqlite3").exists()
    assert "DJANGO_SETTINGS_MODULE" in capsys.readouterr().err
