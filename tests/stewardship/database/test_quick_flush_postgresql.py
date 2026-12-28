"""The flush after each test leaves what Django's TRUNCATE leaves (#4125)."""

import os

import pytest
from django.contrib.contenttypes.models import ContentType
from django.core.management import CommandError, call_command
from django.core.management.color import no_style
from django.core.management.sql import sql_flush
from django.db import connection

from parishkit.stewardship.audit.models import AuditEvent

from . import quick_flush

pytestmark = pytest.mark.django_db(transaction=True)

# One immutable table, whose trigger refuses a DELETE, and one with a sequence.
TABLES = ["stewardship_audit_event", "django_content_type"]


def flush():
    """The flush that pytest-django runs after a transactional test."""
    call_command("flush", interactive=False, verbosity=0, reset_sequences=False)


def files():
    """The file behind each of ``TABLES``; TRUNCATE gives a table a new one."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_relation_filenode(name::regclass) FROM unnest(%s::text[]) name",
            [TABLES],
        )
        return [number for (number,) in cursor.fetchall()]


def fill():
    """One row in each of ``TABLES``."""
    AuditEvent.objects.create(event_type="portal_session_created")
    ContentType.objects.create(app_label="quick", model="flush")


@pytest.fixture
def fresh(monkeypatch):
    """Tables as TRUNCATE leaves them, no recorded size, and the quick flush.

    The session may run with ``PARISHKIT_DB_QUICK_FLUSH=0``.
    """
    monkeypatch.setattr(quick_flush.flush, "sql_flush", quick_flush.statements)
    with connection.cursor() as cursor:
        for statement in sql_flush(no_style(), connection, reset_sequences=False):
            cursor.execute(statement)
    fill()


def test_a_few_rows_are_deleted_and_the_files_stay(fresh):
    """Triggers don't refuse the deletes and are on again; no sequence moves."""
    before, numbers = files(), quick_flush.sequences(connection)
    assert set(TABLES) <= {
        name.strip('"') for name in quick_flush.filled_tables(connection)
    }
    flush()
    assert quick_flush.filled_tables(connection) == []
    assert files() == before
    assert quick_flush.sequences(connection) == numbers
    with connection.cursor() as cursor:
        cursor.execute("SHOW session_replication_role")
        assert cursor.fetchone() == ("origin",)


def test_a_recorded_size_is_forgotten(fresh):
    """After ANALYZE the planner knows as little as after TRUNCATE."""
    sizes = (
        "SELECT relname, relpages, reltuples FROM pg_class c"
        " LEFT JOIN pg_index i ON i.indexrelid=c.oid"
        " WHERE coalesce(i.indrelid, c.oid)=%s::regclass AND reltuples<>-1"
    )
    before = files()
    with connection.cursor() as cursor:
        cursor.execute("ANALYZE stewardship_audit_event")
        cursor.execute(sizes, [TABLES[0]])
        assert len(cursor.fetchall()) > 1  # The table and its indexes.
        flush()
        cursor.execute(sizes, [TABLES[0]])
        assert cursor.fetchall() == []
    assert files() == before


def test_a_vacuumed_table_starts_anew(fresh):
    """VACUUM leaves gaps that new rows would fill, so the flush truncates."""
    before = files()
    with connection.cursor() as cursor:
        cursor.execute("VACUUM stewardship_audit_event")
    flush()
    assert quick_flush.filled_tables(connection) == []
    assert not set(files()) & set(before)


def test_above_the_limit_everything_is_truncated(fresh, monkeypatch):
    """Space that deleted rows still hold counts, so it can't pile up."""
    flush()
    before = files()
    monkeypatch.setattr(quick_flush, "LIMIT", 8192)
    flush()
    assert not set(files()) & set(before)


def test_an_open_write_makes_the_flush_wait(fresh):
    """A leaked connection's write is never left for the next test.

    Its table is one the flush sees as empty, so only the lock can stop it.
    """
    flush()
    other = connection.copy()
    try:
        other.set_autocommit(False)
        with other.cursor() as cursor:
            cursor.execute(
                "INSERT INTO django_content_type(app_label,model) VALUES('a','b')"
            )
        with connection.cursor() as cursor:
            cursor.execute("SET lock_timeout='200ms'")
        with pytest.raises(CommandError, match="couldn't be flushed") as refused:
            flush()
        assert refused.value.__cause__.__cause__.sqlstate == "55P03"
        other.commit()
        flush()
        assert quick_flush.filled_tables(connection) == []
    finally:
        other.close()
        with connection.cursor() as cursor:
            cursor.execute("RESET lock_timeout")


def test_no_plan_outlives_the_flush(fresh):
    """A statement planned in one test is planned anew in the next.

    A plan that is kept doesn't notice that sequential scans were turned off.
    """

    def scan():
        """How the prepared statement reads its table."""
        cursor.execute("EXPLAIN (COSTS OFF) EXECUTE quick")
        return " ".join(line for (line,) in cursor.fetchall())

    with connection.cursor() as cursor:
        cursor.execute("SET plan_cache_mode='force_generic_plan'")
        cursor.execute("PREPARE quick AS SELECT oid FROM pg_class ORDER BY relname")
        try:
            cursor.execute("SET enable_indexscan=off")
            assert "Seq Scan" in scan()
            cursor.execute("SET enable_seqscan=off")
            cursor.execute("SET enable_indexscan=on")
            assert "Seq Scan" in scan()
            flush()
            assert "Index" in scan()
        finally:
            cursor.execute("DEALLOCATE quick")
            for name in ("plan_cache_mode", "enable_seqscan", "enable_indexscan"):
                cursor.execute(f"RESET {name}")


def test_autovacuum_is_off_only_on_a_disposable_server(monkeypatch):
    """The session set it by the switch; any other server is left alone."""
    expected = "on" if os.environ.get(quick_flush.SWITCH_ENV) == "0" else "off"
    with connection.cursor() as cursor:
        cursor.execute("SHOW autovacuum")
        assert cursor.fetchone() == (expected,)
    ran = []

    def record(execute, sql, params, many, context):
        """Note each statement."""
        ran.append(sql)
        return execute(sql, params, many, context)

    # The server now holds a database, "postgres", that is not on the list.
    monkeypatch.setattr(
        quick_flush, "DISPOSABLE", "^(template[01]|(test_)?stewardship_tests)$"
    )
    with connection.execute_wrapper(record):
        assert "left as it is" in quick_flush.set_autovacuum(connection)
        monkeypatch.undo()
        monkeypatch.setitem(connection.settings_dict, "HOST", "192.0.2.1")
        assert "left as it is" in quick_flush.set_autovacuum(connection)
    assert not any("ALTER SYSTEM" in sql or "reload" in sql for sql in ran)


@pytest.mark.parametrize("quick, verb", [("0", "RESET"), ("1", "SET")])
def test_the_switch_sets_autovacuum_too(monkeypatch, quick, verb):
    """With "0" it undoes what an earlier session left on a server that was kept."""
    ran = []

    def hold(execute, sql, params, many, context):
        """Note a change of the server's setting instead of making it."""
        if "ALTER SYSTEM" in sql:
            ran.append(sql)
            return None
        return execute(sql, params, many, context)

    monkeypatch.setenv(quick_flush.SWITCH_ENV, quick)
    with connection.execute_wrapper(hold):
        assert quick_flush.set_autovacuum(connection) is None
    (statement,) = ran
    assert statement.startswith(f"ALTER SYSTEM {verb} autovacuum")


@pytest.mark.parametrize("option", ["reset_sequences", "allow_cascade"])
def test_other_flushes_stay_djangos(option):
    """Restarting sequences or cascading is left to Django's own statement."""
    options = {"reset_sequences": False, "allow_cascade": False, option: True}
    (statement,) = quick_flush.statements(no_style(), connection, **options)
    assert statement.startswith("TRUNCATE ")
    assert statement.endswith(
        " RESTART IDENTITY;" if option == "reset_sequences" else " CASCADE;"
    )


def test_the_proof_names_what_a_flush_left(fresh):
    """``PARISHKIT_DB_FLUSH_PROOF`` sees a row left and a sequence moved."""
    options = {"database": "default", "reset_sequences": False}

    def moves(self, **options):
        """Empty the tables, then use a number of a sequence."""
        flush()
        ContentType.objects.create(app_label="quick", model="moved")
        ContentType.objects.all().delete()

    with pytest.raises(AssertionError, match="left rows in .*audit_event"):
        quick_flush.proven(lambda self, **options: None)(None, **options)
    with pytest.raises(AssertionError, match="moved .*django_content_type_id_seq"):
        quick_flush.proven(moves)(None, **options)
    quick_flush.proven(lambda self, **options: flush())(None, **options)


@pytest.mark.parametrize("quick", ["0", "1"])
@pytest.mark.parametrize("proof", ["0", "1"])
def test_the_environment_chooses(monkeypatch, quick, proof):
    """Each variable turns its own part on or off, and leaving undoes both."""
    monkeypatch.setattr(quick_flush.flush, "sql_flush", sql_flush)
    handle = quick_flush.flush.Command.handle
    monkeypatch.setenv(quick_flush.SWITCH_ENV, quick)
    monkeypatch.setenv(quick_flush.PROOF_ENV, proof)
    with quick_flush.installed():
        chosen = quick_flush.flush.sql_flush
        assert chosen is (quick_flush.statements if quick == "1" else sql_flush)
        assert (quick_flush.flush.Command.handle is not handle) == (proof == "1")
    assert quick_flush.flush.sql_flush is sql_flush
    assert quick_flush.flush.Command.handle is handle
