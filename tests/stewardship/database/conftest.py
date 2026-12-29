"""Only run database tests with the explicit disposable PostgreSQL profile."""

import pytest
from django.conf import settings

from .auth_builders import auth_service, google, real_limiter  # noqa: F401
from .response_builders import (  # noqa: F401
    earlier_rule,
    earlier_submits,
    live_response_service,
    mailing_asked,
    response_service,
)
from .schema_leak_guard import SchemaGuard, schema_connection
from .schema_leak_guard import failure as schema_leak_failure
from .template_use import recording as template_recording


@pytest.fixture(params=["force_custom_plan", "force_generic_plan"])
def sql_plan_mode(request):
    """Exercise trigger guards under both plans and restore the caller's setting."""
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SHOW plan_cache_mode")
        previous = cursor.fetchone()[0]
        cursor.execute(
            "SELECT set_config('plan_cache_mode', %s, false)", [request.param]
        )
    try:
        yield request.param
    finally:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('plan_cache_mode', %s, false)", [previous]
            )


def _say(config, text):
    """Write one ``Test database:`` line to the session's terminal.

    Fixture setup runs with output captured; this puts the line in the job
    log, not in a discarded capture.
    """
    plugins = config.pluginmanager
    reporter = plugins.get_plugin("terminalreporter")
    if reporter is not None:
        with plugins.get_plugin("capturemanager").global_and_fixture_disabled():
            reporter.write_line(f"Test database: {text}")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_finish(session):
    """Hold every test until this CI job's PostgreSQL clusters are up (#2534).

    ``quality_ci job`` starts its partitions before their clusters, so
    collection overlaps the template migrate. Waiting here, after
    collection and before the first test, holds every test of the
    partition, whether or not it uses a database fixture, and keeps the
    wait outside every test's stack-dump timer. It runs first, before any
    other plugin reports the collection. Only database sessions
    wait (a baseline part beside a carrier partition collects this directory
    too), and only inside ``quality_ci job``. A wait that gives up ends the
    session, naming its limit and the elapsed time.
    """
    from parishkit.stewardship import quality_template

    if settings.SETTINGS_MODULE != quality_template.SETTINGS:
        return
    try:
        quality_template.wait_for_clusters(lambda text: _say(session.config, text))
    except RuntimeError as error:
        pytest.exit(str(error), returncode=1)


@pytest.fixture(scope="session")
def django_db_keepdb(request):
    """Keep the test database only when it is this tree's untouched template.

    pytest-django's own fixture returns ``--reuse-db``. In a CI job that
    migrated one template and copied it to every partition's cluster
    (``quality_template``, #2534), the session has already waited for this
    partition's cluster (``pytest_collection_finish``); this keeps the
    database only if its label matches the digest of every migration input
    and clears that label. Otherwise pytest-django drops any existing test
    database and migrates from scratch.
    """
    from parishkit.stewardship.quality_template import keep_database

    keep, reason = keep_database(
        request.config.getvalue("reuse_db"), settings.DATABASES["default"]
    )
    if reason:
        _say(request.config, reason)
    return keep


@pytest.fixture(scope="session")
def django_db_setup(request, django_db_setup, django_db_blocker):
    """Verify fresh-install sentinels before any test flush or repair fixture.

    Override pytest-django's setup fixture while depending on its parent setup;
    assertions therefore inspect the actual migration result, not get_or_create
    helpers that individual tests use after their disposable database flushes.
    When the session kept a copied template (``django_db_keepdb``), they
    inspect that template's fresh migration, copied byte for byte.
    """
    from django.db import connection

    from .quick_flush import set_autovacuum

    with django_db_blocker.unblock(), connection.cursor() as cursor:
        cursor.execute("SELECT id,capacity,version FROM stewardship_download_policy")
        assert cursor.fetchall() == [(1, 4, 1)]
        cursor.execute(
            "SELECT singleton,generation,organization_id,snapshot_id,version "
            "FROM stewardship_source_current"
        )
        assert cursor.fetchall() == [(True, 0, None, None, 1)]
        cursor.execute(
            "SELECT singleton,task_fence,worker_id,fence,phase,owner_id,acquired_at,"
            "heartbeat_at,expires_at,external_deadline,version "
            "FROM stewardship_source_lease"
        )
        assert cursor.fetchall() == [
            (True, 0, None, 0, "idle", None, None, None, None, None, 1)
        ]
    with django_db_blocker.unblock():
        reason = set_autovacuum(connection)
    if reason:
        _say(request.config, reason)


def pytest_collection_modifyitems(items):
    """Skip before pytest-django can create a database in the pure baseline."""
    if settings.SETTINGS_MODULE != "parishkit.stewardship.settings.database_test":
        from pathlib import Path

        directory = Path(__file__).parent
        for item in items:
            if item.path.is_relative_to(directory):
                item.add_marker(
                    pytest.mark.skip(
                        reason="Requires disposable PostgreSQL database_test profile"
                    )
                )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    """Explain a refusal that a step of the database's clock can cause (#4275)."""
    from .clock_steps import hint

    report = yield
    if call.excinfo and report.failed and (text := hint(call.excinfo.value)):
        report.sections.append(("Database clock", text))
    return report


@pytest.fixture(scope="session", autouse=True)
def _template_use(request, django_test_environment):
    """Record which templates each test renders, for the test map (#2844).

    Only a measured CI partition records (``template_use.usage_file``).
    Depending on pytest-django's ``django_test_environment`` makes Django's
    instrumented render, which sends ``template_rendered``, already live.
    """
    with template_recording(request.config):
        yield


@pytest.fixture(scope="session", autouse=True)
def _flush_without_post_migrate():
    """Skip the post_migrate signal when transactional tests flush.

    pytest-django flushes every table after each transactional test and, by
    default, re-emits post_migrate so contrib apps can recreate their content
    types and permissions. Nothing here reads those rows (the session setup
    already verified the migrated database), and re-creating them doubled the
    per-test teardown cost, so flushes leave them empty instead.
    """
    from unittest import mock

    from django.core.management.commands import flush

    with mock.patch.object(flush, "emit_post_migrate_signal", lambda *a, **k: None):
        yield


@pytest.fixture(scope="session", autouse=True)
def _quick_flush():
    """Empty only the tables a test filled (``quick_flush``, #4125)."""
    from .quick_flush import installed

    with installed():
        yield


@pytest.fixture
def jit_on(transactional_db):
    """Compile queries as an installed PostgreSQL does, on every connection.

    ``settings.database_test`` turns JIT off; a test that times a query at
    parish size, or checks that the product turns JIT off, needs it on.
    """
    from django.db import connection
    from django.db.backends.signals import connection_created

    def turn_on(sender, connection, **kwargs):
        """Set it for the session of a new connection."""
        with connection.cursor() as cursor:
            cursor.execute("SET jit = on")

    connection_created.connect(turn_on, weak=False)
    turn_on(None, connection)
    try:
        yield
    finally:
        connection_created.disconnect(turn_on)
        with connection.cursor() as cursor:
            cursor.execute("RESET jit")


@pytest.fixture
def before_0276(transactional_db):
    """The report functions 0276 (#3903) dropped or changed, as before it.

    For the tests of an earlier frozen file that names them. Afterwards 0276's own
    file runs again, which also proves that it installs over that state.
    """
    from django.db import connection, transaction

    from .earlier_guards import FILES, put_back_0276

    text = (FILES / "migrations/0276_one_report_function.sql").read_text("utf-8")
    with transaction.atomic(), connection.cursor() as cursor:
        put_back_0276(cursor)
    try:
        yield
    finally:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(text)


_SCHEMA_GUARD = SchemaGuard()


def _transactional(request):
    """Whether pytest-django runs this test without a wrapping rollback."""
    from pytest_django.fixtures import validate_django_db

    marker = request.node.get_closest_marker("django_db")
    if marker:
        transaction, reset_sequences, *_ = validate_django_db(marker)
        if transaction or reset_sequences:
            return True
    return bool(
        {"transactional_db", "live_server", "django_db_reset_sequences"}
        & set(request.fixturenames)
    )


@pytest.fixture(autouse=True)
def _clear_of_the_daily_refresh(request):
    """Don't let the daily refresh fall due during a test (``daily_refresh``).

    Autouse, so it runs before what the test itself asks for: its set-up counts
    too. It asks PostgreSQL for the time, since the scheduler and SQL's own
    guards go by that clock. Only a transactional test can wait:
    ``scheduler_session`` refuses to run inside another test's transaction.
    """
    if not _transactional(request):
        return
    request.getfixturevalue("transactional_db")
    from django.db import connection

    from .daily_refresh import wait_until_past

    def clock():
        """PostgreSQL's own time now."""
        with connection.cursor() as cursor:
            cursor.execute("SELECT clock_timestamp()")
            return cursor.fetchone()[0]

    wait_until_past(clock, lambda text: _say(request.config, text))


@pytest.fixture(autouse=True)
def _schema_leak_guard(request):
    """Fail the transactional test that commits a schema change (#1489).

    Only transactional tests can commit on the test connection; any other
    test's changes roll back with it. Requesting ``transactional_db`` here
    sets the database up before this fixture, so this teardown still has
    database access and runs after the test's own fixtures have restored
    whatever they changed.
    """
    if not _transactional(request):
        yield
        return
    request.getfixturevalue("transactional_db")
    from django.db import connection

    _SCHEMA_GUARD.start(connection)
    yield
    with schema_connection(connection) as checked:
        changes = _SCHEMA_GUARD.finish(checked)
    if changes:
        pytest.fail(schema_leak_failure(changes), pytrace=False)
