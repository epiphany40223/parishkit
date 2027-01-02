"""The log handler, its writer, the log context and redaction (#2215, task 1.3).

Most tests use the tests' in-memory database, where rows wait in the queue
until ``logbook.flush()`` writes them through Django's connection (see
``parishkit.sync.logbook.writer``). The writer thread, on its own connection,
is tested against a migrated database file in a temporary directory.
"""

import logging
import sqlite3
import threading
import time
from dataclasses import dataclass

import pytest
from django.conf import settings
from django.db import connection, connections, transaction
from django.db.backends.sqlite3.base import DatabaseWrapper
from django.db.migrations.executor import MigrationExecutor

from parishkit.sync import cli, logbook, runtime
from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.logbook import handler, writer
from parishkit.sync.logbook.models import LogRecord
from parishkit.sync.settings.base import sqlite_database

from .leaks import index_terms, leaked, stored_texts

LOGGER = logging.getLogger("parishkit.sync.tests")
# The tables a log writer touches: its own, the audit trail, and the core
# settings that hold the size cap its early trigger reads.
FILE_MIGRATIONS = [
    ("sync_logs", "0002_lease_loghealth"),
    ("sync_audit", "0002_module_fts_gate"),
    ("sync_core", "0005_parishsoft_organization"),
    ("sync_jobs", "0005_crashed_beside_others"),
]


def stored() -> list[LogRecord]:
    """Flush the queue and return the log table's rows, oldest first."""
    assert logbook.flush()
    return list(LogRecord.objects.order_by("id"))


def row(message: str) -> tuple:
    """A minimal row for ``LogWriter.put``."""
    return writer.make_row(
        at=time.time(), level=20, logger="t", message=message, fields={}
    )


# Records, their context and source.


@pytest.mark.django_db
def test_records_land_with_their_context_and_source():
    """Context columns, extra fields and the source, from context or extra."""
    LOGGER.info("outside")
    with logbook.context(module="ministries", job="sync", run="7", step="fetch"):
        LOGGER.warning("inside %s", "fetch", extra={"fields": {"count": 3}})
        with logbook.context(step="write", source="scheduler"):
            LOGGER.info("nested")
        LOGGER.info("child event", extra={"source": "job"})
    LOGGER.debug("never stored")
    rows = stored()
    assert [
        (r.message, r.module, r.job, r.run, r.step, r.source, r.level, r.fields)
        for r in rows
    ] == [
        ("outside", "", "", "", "", "web", 20, {}),
        ("inside fetch", "ministries", "sync", "7", "fetch", "web", 30, {"count": 3}),
        ("nested", "ministries", "sync", "7", "write", "scheduler", 20, {}),
        ("child event", "ministries", "sync", "7", "fetch", "job", 20, {}),
    ]
    assert {r.logger for r in rows} == {LOGGER.name}
    assert abs(time.time() - rows[0].at.timestamp()) < 60


def test_context_refuses_unknown_names_and_sources():
    """A typo fails loudly rather than tagging nothing."""
    with pytest.raises(TypeError, match="modul"), logbook.context(modul="x"):
        pass
    with pytest.raises(ValueError, match="cron"), logbook.context(source="cron"):
        pass


@pytest.mark.django_db
def test_a_traceback_is_part_of_the_message():
    """``logger.exception`` keeps the traceback, as the console shows it."""
    try:
        raise LookupError("no such group")
    except LookupError:
        LOGGER.exception("Sync failed")
    (row,) = stored()
    assert row.level == logging.ERROR
    assert row.message.startswith("Sync failed\nTraceback")
    assert "LookupError: no such group" in row.message


@pytest.mark.django_db
def test_django_errors_are_stored_but_not_its_request_noise():
    """A 500 or a refused host is kept; a 404's warning is not."""
    logging.getLogger("django.request").warning("Not Found: /nothing")
    logging.getLogger("django.request").error("Internal Server Error: /x")
    logging.getLogger("django.security.DisallowedHost").error("Invalid host")
    assert [r.message for r in stored()] == [
        "Internal Server Error: /x",
        "Invalid host",
    ]


@pytest.mark.django_db
def test_host_commands_are_tagged_and_flushed_before_exit(tmp_path, monkeypatch):
    """``parishkit-sync <command>`` records say ``host`` and are written by
    the time it returns, even when the command fails."""

    def command(name, args):
        """A management command that logs, then fails."""
        LOGGER.info("rotated", extra={"fields": {"key_id": "k2"}})
        raise SystemExit(1)

    monkeypatch.setattr(runtime, "_current", None)
    monkeypatch.setattr(cli, "run_command", command)
    with pytest.raises(SystemExit):
        cli.main(["--data-dir", str(tmp_path), "check"])
    # Read without flushing: cli.main flushed.
    (row,) = LogRecord.objects.all()
    assert (row.message, row.source, row.fields) == (
        "rotated",
        "host",
        {"key_id": "k2"},
    )


# The queue: never waiting, never raising, never recursing.


@pytest.mark.django_db
def test_a_full_queue_counts_what_it_drops():
    """Dropped records are counted, and the count is written once it drains."""
    small = writer.LogWriter(None, maxsize=2)
    for number in range(5):
        small.put(row(f"record {number}"))
    assert small.dropped == 3
    small.flush()
    rows = list(LogRecord.objects.order_by("id"))
    assert [r.message for r in rows[:2]] == ["record 0", "record 1"]
    assert rows[2].level == logging.WARNING
    assert rows[2].message == "3 log records were dropped: the log queue was full."
    assert rows[2].fields == {"dropped": 3}
    assert small.dropped == 0


@pytest.mark.django_db
def test_flush_writes_every_batch():
    """More rows than one batch all land."""
    small = writer.LogWriter(None, batch=3)
    for number in range(8):
        small.put(row(f"record {number}"))
    small.flush()
    assert LogRecord.objects.count() == 8


@pytest.mark.django_db
def test_unstorable_values_are_stored_as_text_beside_their_neighbours():
    """NaN and the infinities (which SQLite's JSON check refuses) and lone
    surrogates (which cannot be encoded), in the message and the fields at
    any depth, become text, so these records and those around them land."""
    LOGGER.info("before")
    LOGGER.info(
        "ratio",
        extra={"fields": {"ratio": float("nan"), "range": [float("-inf"), 1.5]}},
    )
    LOGGER.info(
        "file %s",
        "bad\udcff.csv",
        extra={"fields": {"name\udcfe": "x\udcfd", "deep": {"n": float("inf")}}},
    )
    LOGGER.info("after")
    rows = stored()
    assert [r.message for r in rows] == [
        "before",
        "ratio",
        "file bad\\udcff.csv",
        "after",
    ]
    assert rows[1].fields == {"ratio": "NaN", "range": ["-Infinity", 1.5]}
    assert rows[2].fields == {"name\\udcfe": "x\\udcfd", "deep": {"n": "Infinity"}}


def bad_rows() -> list[tuple]:
    """Rows that fail their insert, made without ``make_row``'s care: JSON
    that SQLite's check refuses, and a message that cannot be encoded."""
    good = row("unused")
    return [(*good[:-1], '{"r": NaN}'), (*good[:8], "lone \udcff", good[9])]


def put_between_good_rows(made: writer.LogWriter) -> None:
    """Queue good rows with each bad row between two of them."""
    first, second = bad_rows()
    for item in (row("first"), first, row("middle"), second, row("last")):
        made.put(item)


@pytest.mark.django_db
def test_a_bad_row_loses_only_itself(capsys):
    """A batch that fails on a row is written again row by row: the bad rows
    are lost and reported, never their neighbours."""
    made = writer.LogWriter(None)
    put_between_good_rows(made)
    assert made.flush()
    assert [r.message for r in LogRecord.objects.order_by("id")] == [
        "first",
        "middle",
        "last",
    ]
    assert "2 log record(s) could not be written" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("error", "retried"),
    [
        (sqlite3.IntegrityError("CHECK constraint failed"), True),
        (UnicodeEncodeError("utf-8", "\udcff", 0, 1, "surrogates"), True),
        (sqlite3.OperationalError("database is locked"), False),
    ],
)
def test_only_a_failure_on_the_rows_is_retried_row_by_row(error, retried):
    """A locked, full or read-only database would fail every row again,
    each after its busy timeout; Django's wrapped errors count by cause."""
    from django.db import OperationalError

    assert writer.about_rows(error) is retried
    wrapped = OperationalError("wrapped")
    wrapped.__cause__ = error
    assert writer.about_rows(wrapped) is retried


def test_a_failing_write_never_raises(capsys):
    """Outside a database test the write fails: stderr says so, nothing
    raises, and a record that cannot even be formatted only reports."""
    LOGGER.info("lost")
    assert logbook.flush()
    assert "1 log record(s) could not be written" in capsys.readouterr().err
    # Straight to the handler: pytest's own capture handler would re-raise.
    bad = logging.LogRecord(LOGGER.name, logging.INFO, "", 0, "%d", ("x",), None)
    logbook.SyncLogHandler().handle(bad)
    assert "TypeError" in capsys.readouterr().err


def test_the_writer_never_logs_into_itself():
    """Its own logger and anything on its thread are skipped (no recursion)."""
    logging.getLogger(writer.LOGGER_NAME).error("about the writer")
    thread = threading.Thread(
        target=LOGGER.error, args=("on the writer thread",), name=writer.THREAD_NAME
    )
    thread.start()
    thread.join()
    assert writer._writer is None  # nothing was ever queued


# Redaction and the console.


# Secret field names as callers spell them: each secret word; compounds;
# camelCase, including after an acronym; a secret word that is not the last
# word; and the OAuth authorization code's spellings.
SECRET_FIELDS = [
    *sorted(handler.SECRET_WORDS),
    "Password",
    "client_secret",
    "refresh_token",
    "access_token",
    "api_key",
    "privateKey",
    "X-Authorization",
    "set_cookie",
    "refreshToken",
    "APIKey",
    "APISecret",
    "APIToken",
    "PGPassword",
    "AWSSecret",
    "password_hash",
    "private_key_pem",
    "secret_value",
    "auth_code",
    "authCode",
    "authorization_code",
    "oauth_code",
    "OAuthCode",
    "password1",
    "password2",
    "token2",
    "key2",
    "oauth2_code",
    "api_keys",
    "APIKeys",
    "private_keys",
]
# Names about a secret, or with a secret-looking word that is not one.
KEPT_FIELDS = [
    "key_id",
    "keyIds",
    "private_key_id",
    "token_count",
    "token_type",
    "key_count",
    "token_url",
    "authorization_endpoint",
    "cookie_name",
    "credential_name",
    "keys",
    "keyring_dir",
    "monkey",
    "status_code",
    "auth_method",
    "label",
]


@pytest.mark.parametrize("name", SECRET_FIELDS)
def test_each_secret_name_is_redacted_at_any_depth(name):
    """Top level, inside a nested dict and inside a list of dicts."""
    fields = {
        name: "v",
        "outer": {name: "v", "items": [{name: "v", "kept": 1}]},
        "kept": "fine",
    }
    hidden = "[redacted]"
    assert logbook.redact(fields) == {
        name: hidden,
        "outer": {name: hidden, "items": [{name: hidden, "kept": 1}]},
        "kept": "fine",
    }


@pytest.mark.parametrize(
    ("name", "secret"),
    [(name, True) for name in SECRET_FIELDS] + [(name, False) for name in KEPT_FIELDS],
)
def test_secret_names_match_any_word_but_not_names_about_a_secret(name, secret):
    """``APIKey`` and ``password_hash`` are secrets; ``key_id`` is not."""
    assert handler.is_secret_name(name) is secret


@dataclass
class Login:
    """An object a caller might log as a field."""

    user: str
    password: str


@pytest.mark.django_db
def test_fields_are_redacted_before_they_are_queued():
    """Even an object's secret-named attribute, made JSON-ready first."""
    LOGGER.info("signed in", extra={"fields": {"login": Login("a", "hunter2")}})
    queued = writer._writer.queue.queue[0]
    assert "hunter2" not in repr(queued)
    (stored_row,) = stored()
    assert stored_row.fields == {"login": {"user": "a", "password": "[redacted]"}}


def test_the_console_gets_warnings_and_summaries_only():
    """WARNING and above, plus records marked ``console=True``."""
    console = logbook.ConsoleFilter()
    make = logging.LogRecord
    info = make("parishkit.sync", logging.INFO, "", 0, "detail", (), None)
    summary = make("parishkit.sync", logging.INFO, "", 0, "summary", (), None)
    summary.console = True
    warning = make("parishkit.sync", logging.WARNING, "", 0, "careful", (), None)
    assert [console.filter(r) for r in (info, summary, warning)] == [False, True, True]


def test_logging_routes_sync_to_sqlite_and_filters_the_console():
    """LOGGING as configured: SQLite at INFO for Sync, errors only for
    Django's request and security records, the filter on the console."""
    (console,) = [
        h for h in logging.getLogger().handlers if type(h) is logging.StreamHandler
    ]
    assert any(isinstance(f, logbook.ConsoleFilter) for f in console.filters)
    sync = logging.getLogger("parishkit.sync")
    assert sync.level == logging.INFO
    assert [(type(h), h.level) for h in sync.handlers] == [
        (logbook.SyncLogHandler, logging.INFO)
    ]
    for name in ("django.request", "django.security"):
        assert [(type(h), h.level) for h in logging.getLogger(name).handlers] == [
            (logbook.SyncLogHandler, logging.ERROR)
        ]
    assert settings.LOGGING["root"]["level"] == "WARNING"


# No secret in a row or the full-text index.

SECRET = b"zq7hunter2wombatq9"


@pytest.mark.django_db
def test_no_secret_reaches_a_row_or_the_index():
    """Every secret-named field, at any depth, in every encoding of the
    value: absent from the rows and from the full-text index, while a
    field that is not secret is indexed (so the check can see the index)."""
    value = SECRET.decode()
    fields = {name: value for name in SECRET_FIELDS}
    fields["nested"] = {"list": [dict(fields)], "canary": "visiblecanary"}
    LOGGER.warning("stored a credential", extra={"fields": fields})
    stored()
    fts = "sync_logs_logrecord_fts"
    with connection.cursor() as cursor:
        hits = cursor.execute(
            f"SELECT rowid FROM {fts} WHERE {fts} MATCH %s", [value]
        ).fetchall()
    assert "visiblecanary" in index_terms("sync_logs_logrecord")
    assert hits == []
    assert leaked(SECRET, *stored_texts("sync_logs_logrecord")) == []


# The writer thread, on its own connection to a database file.


@pytest.fixture
def database_file(tmp_path, django_db_blocker):
    """A database file made as ``parishkit-sync migrate`` makes one (WAL),
    with the log, audit and core tables, open to Django as ``logfile``."""
    path = tmp_path / "sync.sqlite3"
    runtime.initialize_database(path)
    connections["logfile"] = file_wrapper(path, "logfile")
    try:
        with django_db_blocker.unblock():
            # Only the log, audit and core tables: other apps' data
            # migrations read the default database.
            MigrationExecutor(connections["logfile"]).migrate(FILE_MIGRATIONS)
            yield path
    finally:
        connections["logfile"].close()
        del connections["logfile"]


def threaded(path) -> writer.LogWriter:
    """A writer thread for ``path``, set up as ``writer.writer()`` would."""
    return writer.for_database(file_wrapper(path, "logfile"))


def file_wrapper(path, alias: str) -> DatabaseWrapper:
    """A Django connection to ``path`` with Sync's production settings."""
    return DatabaseWrapper(
        {
            **sqlite_database(path)["default"],
            "TIME_ZONE": None,
            "CONN_MAX_AGE": 0,
            "CONN_HEALTH_CHECKS": False,
            "AUTOCOMMIT": True,
            "ATOMIC_REQUESTS": False,
            "TEST": {},
        },
        alias,
    )


def messages_in(path) -> list[str]:
    """The log messages committed to ``path``, read as another process would."""
    reader = sqlite3.connect(path)
    try:
        return [m for (m,) in reader.execute("SELECT message FROM sync_logs_logrecord")]
    finally:
        reader.close()


def test_the_writer_uses_the_django_database_settings():
    """In-memory: no thread; a file: a thread with Django's name and pragmas."""
    assert writer.for_database(connection).thread is None
    options = sqlite_database("/data/sync.sqlite3")["default"]["OPTIONS"]
    made = writer.for_database(file_wrapper("/data/sync.sqlite3", "probe"))
    assert made.database == "file:/data/sync.sqlite3?mode=rw"
    assert (made.init_command, made.timeout) == (
        options["init_command"],
        options["timeout"],
    )
    assert made.thread.daemon and made.thread.name == writer.THREAD_NAME


def test_a_record_logged_inside_atomic_is_written_after_it(database_file, monkeypatch):
    """The logging call returns at once while the caller's transaction holds
    the write lock; the record lands after the block, with no deadlock."""
    monkeypatch.setattr(writer, "_writer", threaded(database_file))
    with transaction.atomic(using="logfile"):
        AuditRecord.objects.using("logfile").create(action="settings.set")
        started = time.monotonic()
        LOGGER.info("inside the transaction")
        # Waiting for the lock would take the connection's 20 seconds.
        assert time.monotonic() - started < 5
        time.sleep(0.3)  # the writer is waiting for the lock meanwhile
        assert messages_in(database_file) == []
    started = time.monotonic()
    assert logbook.flush(5)
    assert time.monotonic() - started < 5
    assert messages_in(database_file) == ["inside the transaction"]


def test_request_writes_and_a_flushing_writer_never_hit_a_locked_database(
    database_file,
):
    """Production's concurrency, on a real file: request threads (each its
    own Django connection, as gunicorn's threads have) read then write in
    IMMEDIATE transactions, and a reader pages through short DEFERRED
    reads, while the writer thread flushes bursts of log rows on its own
    connection. Every write waits its turn for the lock (busy timeout);
    none sees "database is locked", and nothing is lost."""
    from parishkit.sync.logbook import query

    made = threaded(database_file)
    errors, done = [], threading.Event()

    def requests(number: int) -> None:
        """One request thread: 40 read-then-write transactions."""
        alias = f"request{number}"
        connections[alias] = file_wrapper(database_file, alias)
        try:
            for _ in range(40):
                with transaction.atomic(using=alias):
                    AuditRecord.objects.using(alias).count()
                    AuditRecord.objects.using(alias).create(action="settings.set")
        except Exception as error:  # noqa: BLE001 (any failure fails the test)
            errors.append(repr(error))
        finally:
            connections[alias].close()

    def reader() -> None:
        """Pages of the log, in short reads, until the writes are done."""
        alias = "reader"
        connections[alias] = file_wrapper(database_file, alias)
        try:
            while not done.is_set():
                query.page(query.Filters(range="all"), using=alias)
                # A pause, as between real requests: a loop that never
                # yields starves the other threads of Python's GIL (not of
                # SQLite's lock) and only slows the test.
                time.sleep(0.001)
        except Exception as error:  # noqa: BLE001
            errors.append(repr(error))
        finally:
            connections[alias].close()

    # Daemon threads, stopped in ``finally``: a failure here must fail the
    # test, never leave a thread that keeps pytest from exiting.
    workers = [
        threading.Thread(target=requests, args=(n,), daemon=True) for n in range(4)
    ]
    paging = threading.Thread(target=reader, daemon=True)
    for thread in [*workers, paging]:
        thread.start()
    try:
        for burst in range(10):
            for number in range(300):
                made.put(row(f"burst {burst} record {number}"))
            time.sleep(0.02)
        for thread in workers:
            thread.join(60)
        assert not any(thread.is_alive() for thread in workers)
        assert made.flush(30)
    finally:
        done.set()
        paging.join(30)
    assert not paging.is_alive()
    assert errors == []
    assert len(messages_in(database_file)) == 3000
    reader_db = sqlite3.connect(database_file)
    try:
        (audited,) = reader_db.execute(
            "SELECT count(*) FROM sync_audit_auditrecord"
        ).fetchone()
    finally:
        reader_db.close()
    assert audited == 160


def test_the_thread_writes_in_batches_and_flushes_at_exit(database_file, monkeypatch):
    """Everything queued is written, batch by batch, by the exit flush."""
    made = threaded(database_file)
    made.batch = 50
    monkeypatch.setattr(writer, "_writer", made)
    for number in range(120):
        LOGGER.info("record %d", number)
    writer._flush_at_exit()
    assert messages_in(database_file) == [f"record {n}" for n in range(120)]


def test_a_bad_row_on_the_thread_loses_only_itself(database_file, capsys):
    """The thread's own connection retries row by row as well, and leaves
    none of a failed batch's rows behind (no duplicates)."""
    made = threaded(database_file)
    put_between_good_rows(made)
    assert made.flush(5)
    assert messages_in(database_file) == ["first", "middle", "last"]
    assert "2 log record(s) could not be written" in capsys.readouterr().err


def test_a_failing_thread_write_reports_and_carries_on(tmp_path, capsys):
    """A database that cannot be opened loses the batch, says so on stderr,
    and the thread lives on."""
    made = threaded(tmp_path / "missing.sqlite3")
    made.put(row("lost"))
    assert made.flush(5)
    assert "1 log record(s) could not be written" in capsys.readouterr().err
    assert made.thread.is_alive()
    assert not (tmp_path / "missing.sqlite3").exists()


@pytest.mark.django_db
def test_the_gunicorn_master_writes_its_records_without_a_thread(
    database_file, monkeypatch
):
    """``serve``'s startup records (a module's failed upgrade and its
    notice) are written before gunicorn forks the worker, and no writer
    thread is alive in the master when it does."""
    from parishkit.sync import notify, server
    from parishkit.sync.core import checks
    from parishkit.sync.modules import upgrades

    def upgrade_all():
        """A module's upgrade failing, as ``upgrades.fail`` reports it."""
        logging.getLogger(upgrades.__name__).error("Ministries: upgrade failed")
        notify.send(logging.WARNING, "Ministries: upgrade failed")
        return ["ministries"]

    def fork(self):
        """gunicorn's run, which forks the worker: what is alive then."""
        at_fork.update(writer=writer._writer, threads=set(threading.enumerate()))

    at_fork = {}
    # A writer thread, were one started, would write to the database file.
    for_file = writer.for_database
    monkeypatch.setattr(
        writer, "for_database", lambda _: for_file(file_wrapper(database_file, "w"))
    )
    monkeypatch.setattr(checks, "manifest_problems", lambda: [])
    monkeypatch.setattr(upgrades, "upgrade_all", upgrade_all)
    monkeypatch.setattr(connections, "close_all", lambda: None)
    monkeypatch.setattr(server.SyncApplication, "run", fork)
    before = set(threading.enumerate())
    assert cli.serve() == 0
    assert at_fork["threads"] == before
    assert at_fork["writer"].thread is None
    # Written by prepare_modules, through Django's connection: no flush here.
    assert [r.message for r in LogRecord.objects.order_by("id")] == [
        "Ministries: upgrade failed",
        "notification: Ministries: upgrade failed",
    ]
    assert messages_in(database_file) == []


def test_a_forked_child_starts_its_own_writer(monkeypatch):
    """The parent's thread does not survive a fork, so the child forgets it."""
    monkeypatch.setattr(writer, "_writer", writer.LogWriter(None))
    writer._forget_after_fork()
    assert writer._writer is None
