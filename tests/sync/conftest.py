"""Shared fixtures for Sync's tests, and the browser tests' collection gate."""

import os
import sys
import time
from pathlib import Path

import pytest
from allauth.socialaccount.providers.openid_connect.views import (
    OpenIDConnectOAuth2Adapter,
)

from parishkit.sync.accounts import signin

from .oidc import FakeProvider

# Fixtures of the tests that run real steps.
from .worker_site import installed, site  # noqa: F401

BROWSER_TESTS = Path(__file__).parent / "browser"
IMAGE_TESTS = Path(__file__).parent / "image"


def pytest_ignore_collect(collection_path, config):
    """Collect ``tests/sync/browser`` only in the Sync browser job (#2458),
    and ``tests/sync/image`` only where a Sync image was built (#2209).

    The browser and axe tests need Playwright, an engine and the npm-installed
    axe-core, which the normal Sync run does not have. They cannot simply
    skip: both Sync runs use ``--require-no-skips``, which turns any skip into
    a failure, so the directory is left out of collection instead unless
    ``PARISHKIT_RUN_SYNC_BROWSER_TESTS=1`` is set (the job sets it; it is a
    Sync-only variable, distinct from Stewardship's). Once collected, nothing
    there may skip either: a missing browser, engine or scanner fails. The
    built-image tests likewise need an image and a container runtime, so
    they are collected only with ``PARISHKIT_RUN_SYNC_IMAGE_TESTS=1`` (the
    sync-image job sets it, with the image in ``SYNC_IMAGE``), and only on
    Linux (#2838): they start real containers, so a Mac with the variable
    exported (and a digest in ``SYNC_IMAGE``) still leaves them out, as the
    ``container_only`` gate does for its tests.
    """
    path = Path(collection_path)
    for tests, variable, linux_only in GATES:
        if not collects(variable, linux_only) and (
            path == tests or path.is_relative_to(tests)
        ):
            return True
    return None


# Each gated test directory, the variable that collects it, and whether it
# is collected on Linux only.
GATES = (
    (BROWSER_TESTS, "PARISHKIT_RUN_SYNC_BROWSER_TESTS", False),
    (IMAGE_TESTS, "PARISHKIT_RUN_SYNC_IMAGE_TESTS", True),
)


def collects(variable, linux_only, platform=None, environ=None):
    """Whether a gated directory is collected: its variable is exactly
    ``1``, and for a Linux-only directory the platform is Linux. The
    platform and environment are read when called (tests pass their own)."""
    platform = sys.platform if platform is None else platform
    environ = os.environ if environ is None else environ
    return environ.get(variable) == "1" and (not linux_only or platform == "linux")


def pytest_collection_modifyitems(config, items):
    """Refuse a run that mixes the browser tests with any other tests.

    The browser tests use a database file (``tests/sync/browser/conftest.py``,
    so each live-server request thread has its own connection); every other
    test uses an in-memory one. pytest sets the database up once for the
    whole run, from whichever test needs it first, so in a mixed run one
    kind would run on the other's database (and its log writer). Run
    ``tests/sync/browser`` in a pytest process of its own, as CI does.
    """
    browser = [i for i in items if Path(i.path).is_relative_to(BROWSER_TESTS)]
    if browser and len(browser) != len(items):
        raise pytest.UsageError(
            "Run tests/sync/browser in a pytest process of its own: the browser "
            "tests use a database file and the other tests an in-memory one."
        )


BACKEND = "parishkit.sync.accounts.backends.AllowlistBackend"


def pytest_configure(config):
    """Register the marker for tests that start before setup has finished."""
    config.addinivalue_line(
        "markers", "setup_unfinished: start before first-run setup has finished"
    )
    config.addinivalue_line(
        "markers",
        "escrow_unconfirmed: start with the master key's escrow not confirmed",
    )


def finish_setup(request) -> None:
    """Finish first-run setup as an administrator would, escrow included.

    A finished setup confirmed the master key's escrow, so pages show no
    escrow notice unless the test is marked ``escrow_unconfirmed``.
    """
    from parishkit.sync import secrets
    from parishkit.sync.core.models import CoreSettings

    CoreSettings.load().finish_setup()
    if not request.node.get_closest_marker("escrow_unconfirmed"):
        # The keyring fixture may not have run yet: it holds the key. The
        # rows are written directly, without confirm_escrow's audit record,
        # so tests that count audit records see only their own.
        from django.utils import timezone

        from parishkit.sync.secrets.models import EscrowConfirmation

        request.getfixturevalue("sync_keyring")
        for key in secrets.escrow_keys():
            EscrowConfirmation.objects.create(
                key_id=key.key_id,
                fingerprint=key.fingerprint,
                confirmed_by="tests",
                confirmed_at=timezone.now(),
            )


@pytest.fixture(autouse=True)
def sync_keyring(monkeypatch, tmp_path_factory):
    """Give every test its own keyring holding one fresh master key.

    Storing a secret needs a key, as in production. A test that needs no
    key sets ``settings.SYNC_KEYRING_DIR = None``. The key is random and
    lives under pytest's temporary directory: never a real one. This sets
    the real settings object rather than using pytest-django's ``settings``
    fixture, whose override would hide ``SETTINGS_MODULE`` from every test.
    """
    from django.conf import settings

    from parishkit.sync.secrets import keyring

    directory = tmp_path_factory.mktemp("sync-keys")
    keyring.create(directory)
    monkeypatch.setattr(settings, "SYNC_KEYRING_DIR", directory)
    return directory


@pytest.fixture(autouse=True)
def _no_provider_checks(monkeypatch):
    """Save credentials without asking anybody whether they work. The modules
    register checks that ask Google; a test of one calls it by itself."""
    from parishkit.sync.secrets import kinds

    monkeypatch.setattr(kinds, "CHECKS", {})


@pytest.fixture(autouse=True)
def _fresh_log_writer(monkeypatch):
    """Give every test its own log writer, so no test sees another's records.

    Under the tests' in-memory database the writer holds rows until
    ``logbook.flush()`` (see ``parishkit.sync.logbook.writer``); a test that
    reads the log table flushes first.
    """
    from parishkit.sync.logbook import writer

    monkeypatch.setattr(writer, "_writer", None)


@pytest.fixture(autouse=True)
def _empty_audit_trail_before_flush(request):
    """After a transactional test, empty the audit table through its gate.

    pytest-django ends such a test (``transaction=True``, ``live_server``)
    with Django's flush, a ``DELETE`` on every table, and the audit table's
    append-only triggers refuse that while the gate is shut. Emptying it
    is retention's kind of deletion, so it goes the way retention does:
    through ``audit.retention_gate()`` inside one transaction. This is the
    only test code outside the gate's own tests that opens it.
    """
    marker = request.node.get_closest_marker("django_db")
    transactional = (marker is not None and marker.kwargs.get("transaction")) or (
        {"transactional_db", "live_server"} & set(request.fixturenames)
    )
    if not transactional:
        yield
        return
    # Set up the database first, so this teardown runs before its flush.
    request.getfixturevalue("transactional_db")
    yield
    from django.db import connection, transaction

    from parishkit.sync import audit

    with transaction.atomic(), audit.retention_gate(), connection.cursor() as cursor:
        cursor.execute("DELETE FROM sync_audit_auditrecord")


@pytest.fixture(autouse=True)
def _setup_finished(request):
    """Database tests run on a finished setup unless marked otherwise.

    Before setup every page says so (see ``setup.middleware``); most tests
    are about the portal after setup.
    """
    if request.node.get_closest_marker("django_db") is None:
        return
    if request.node.get_closest_marker("setup_unfinished"):
        return
    request.getfixturevalue("db")
    finish_setup(request)


@pytest.fixture
def signed_in(client, django_user_model):
    """Return a test client signed in as a bound allowlisted administrator."""
    from parishkit.sync.accounts.models import AllowlistEntry

    user = django_user_model.objects.create(username="sync-test")
    AllowlistEntry.objects.create(
        address="admin@example.org",
        issuer="https://accounts.google.com",
        subject="subject",
        user=user,
    )
    client.force_login(user, backend=BACKEND)
    # As sign-in does: start the session's idle and absolute clocks.
    session = client.session
    session["sync_signed_in_at"] = session["sync_active_at"] = time.time()
    session.save()
    return client


@pytest.fixture
def fixture_urls(settings):
    """Serve the test-only URLconf and templates (``sync.fixture_urls``)."""
    from pathlib import Path

    from sync import fixture_urls as module

    module.STATE.update(notes=[], late=False, pings=0, pings_started=0)
    module.STATE.update(live='<p id="value">one</p>', next="", polled=True)
    settings.ROOT_URLCONF = "sync.fixture_urls"
    templates = [dict(engine) for engine in settings.TEMPLATES]
    templates[0]["DIRS"] = [str(Path(__file__).parent / "templates")]
    settings.TEMPLATES = templates
    return module


# The fake identity provider the sign-in tests talk to, in place of Google
# or Entra: its discovery document, keys and token endpoint (``sync.oidc``).
DISCOVERY = {
    "issuer": "ignored-the-preset-pins-it",
    "authorization_endpoint": "https://idp.example/authorize",
    "token_endpoint": "https://idp.example/token",
    "jwks_uri": "https://idp.example/keys",
    "token_endpoint_auth_methods_supported": ["client_secret_post"],
}


@pytest.fixture(scope="module")
def idp():
    """One fake provider for the module."""
    return FakeProvider()


@pytest.fixture
def network(monkeypatch, idp):
    """Replace every provider network call with the fake provider.

    ``network.response`` is what the token endpoint returns; tests set its
    ``id_token``.
    """

    class Network:
        response: dict = {"access_token": "access"}
        fetched: list = []

    def fetch(url):
        Network.fetched.append(url)
        assert url == DISCOVERY["jwks_uri"]
        return idp.jwks()

    monkeypatch.setattr(
        OpenIDConnectOAuth2Adapter, "openid_config", property(lambda s: DISCOVERY)
    )
    monkeypatch.setattr(signin, "fetch_json", fetch)
    monkeypatch.setattr(
        signin.SyncOIDCAdapter,
        "get_access_token_data",
        lambda self, *a, **k: dict(Network.response),
    )
    return Network


@pytest.fixture
def fake_module(settings):
    """Install the made-up module (``sync.fake_module``) and return its
    manifest. Changing ``SYNC_MODULES`` makes the registry load again."""
    from parishkit.sync.modules import registry

    from .fake_module import MANIFEST, MANIFEST_PATH

    settings.SYNC_MODULES = [MANIFEST_PATH]
    assert registry.get(MANIFEST.name) is MANIFEST
    return MANIFEST


@pytest.fixture
def planned(settings, db):
    """Install the planned modules, in a New York parish: the job runner's
    tests use their jobs (``planned_jobs``)."""
    from parishkit.sync.core.models import CoreSettings

    from .fake_module.planned import PATHS

    settings.SYNC_MODULES = PATHS
    CoreSettings.objects.update_or_create(
        pk=1, defaults={"timezone": "America/New_York"}
    )


@pytest.fixture
def maintenance_flag(settings, tmp_path):
    """The barrier's flag file (absent until a test creates it)."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    return settings.SYNC_MAINTENANCE_FILE
