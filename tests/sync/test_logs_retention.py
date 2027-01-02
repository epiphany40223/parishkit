"""Log retention, its lease, sizes and alerts (#2215, tasks 2.1–2.4).

Retention works on real database files: each test gets a migrated file in a
temporary directory, open to Django as ``retained`` in every thread (its
settings are added to ``connections.settings``, so a passing thread makes
its own connection to it, as the retention thread does in production).
Limits, pauses and intervals are patched small, so nothing waits long.
"""

import functools
import logging
import os
import sqlite3
import threading
import time
from collections import namedtuple
from datetime import UTC, datetime, timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import connections
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from parishkit.sync import notify, runtime
from parishkit.sync.core.models import MAX_AGE_DAYS, CoreSettings
from parishkit.sync.jobs.models import Run, Step
from parishkit.sync.logbook import health, lease, retention, writer
from parishkit.sync.secrets import reencrypt
from parishkit.sync.settings.base import JOURNAL_SIZE_LIMIT, sqlite_database

from .test_logs import FILE_MIGRATIONS, file_wrapper

ALIAS = "retained"
LOGS = "sync_logs_logrecord"
AUDIT = "sync_audit_auditrecord"
Usage = namedtuple("Usage", "total used free")
GB = 1024**3


def register(path) -> None:
    """Make ``path`` Django's ``retained`` database in every thread."""
    connections.settings[ALIAS] = file_wrapper(path, ALIAS).settings_dict


def forget() -> None:
    """Close this thread's ``retained`` connection and drop the alias."""
    connections[ALIAS].close()
    del connections[ALIAS]
    del connections.settings[ALIAS]


@pytest.fixture
def db_file(tmp_path, django_db_blocker, monkeypatch):
    """A migrated database file made as ``parishkit-sync migrate`` makes one
    (incremental, WAL), with a roomy disk and no pause between batches."""
    path = tmp_path / "sync.sqlite3"
    runtime.initialize_database(path)
    register(path)
    monkeypatch.setattr(retention, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(
        retention.shutil, "disk_usage", lambda _: Usage(100 * GB, 50 * GB, 50 * GB)
    )
    try:
        with django_db_blocker.unblock():
            MigrationExecutor(connections[ALIAS]).migrate(FILE_MIGRATIONS)
            yield path
    finally:
        forget()


@pytest.fixture
def sent(monkeypatch):
    """Capture notifications as ``(subject, body)``."""
    messages = []
    monkeypatch.setattr(
        notify, "send", lambda level, subject, body="": messages.append((subject, body))
    )
    return messages


@pytest.fixture
def no_thread():
    """Stop any retention thread a test starts."""
    retention._wake.clear()
    yield
    retention.stop()
    retention._thread = None
    retention._wake.clear()


def execute(path, sql: str, params=()) -> list:
    """Run ``sql`` on ``path`` as another process would; return its rows."""
    connection = sqlite3.connect(path)
    try:
        rows = connection.execute(sql, params).fetchall()
        connection.commit()
        return rows
    finally:
        connection.close()


def count(path, table: str) -> int:
    """How many rows ``table`` holds."""
    return execute(path, f"SELECT count(*) FROM {table}")[0][0]


def stamp(days_old: float) -> str:
    """A time ``days_old`` days ago, stored as Django stores one."""
    when = datetime.now(UTC) - timedelta(days=days_old)
    return when.strftime("%Y-%m-%d %H:%M:%S.%f")


def fill_logs(path, number: int, *, days_old: float = 0, size: int = 40) -> None:
    """Write ``number`` log records ``days_old`` days old, ``size`` bytes each."""
    at = time.time() - days_old * 86400
    rows = [
        writer.make_row(
            at=at, level=20, logger="t", message=os.urandom(size // 2).hex(), fields={}
        )
        for _ in range(number)
    ]
    connection = sqlite3.connect(path)
    try:
        connection.executemany(writer.insert_sql("?"), rows)
        connection.commit()
    finally:
        connection.close()


def fill_audit(path, number: int, *, days_old: float) -> None:
    """Write ``number`` audit records ``days_old`` days old."""
    rows = [(stamp(days_old), "settings.set", "a@example.org", "", "ok", "{}", "")]
    execute_many = sqlite3.connect(path)
    try:
        execute_many.executemany(
            f"INSERT INTO {AUDIT} (at, action, actor, target, outcome, details, "
            "module) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows * number,
        )
        execute_many.commit()
    finally:
        execute_many.close()


def set_limits(path, **limits) -> None:
    """Store retention limits in the core settings row."""
    values = {
        "log_max_age_days": 90,
        "log_size_cap_bytes": GB,
        "audit_max_age_days": 730,
        **limits,
    }
    execute(
        path,
        "INSERT OR REPLACE INTO sync_core_coresettings (id, timezone, "
        "log_max_age_days, log_size_cap_bytes, audit_max_age_days, "
        "drain_limit_minutes, concurrent_runs, parishsoft_organization, "
        "parishsoft_checked_key, mail_sender_name) "
        "VALUES (1, '', ?, ?, ?, 60, 1, '', '', 'Sync')",
        tuple(values.values()),
    )


def total_size(path) -> int:
    """The database plus WAL, as retention measures it."""
    connection = sqlite3.connect(path)
    try:
        return retention.sizes(connection).total
    finally:
        connection.close()


# 2.1: settings and pragmas.


@pytest.mark.django_db
def test_core_settings_hold_the_limits_with_a_floor_on_the_cap():
    """90 days, 1 GB and two years by default; the cap refuses less than
    100 MB, and every limit refuses zero."""
    row = CoreSettings.load()
    assert (row.log_max_age_days, row.log_size_cap_bytes, row.audit_max_age_days) == (
        90,
        GB,
        730,
    )
    row.log_size_cap_bytes = 100 * 1024 * 1024
    row.full_clean()
    row.log_size_cap_bytes -= 1
    with pytest.raises(ValidationError, match="log_size_cap_bytes"):
        row.full_clean()
    row.log_size_cap_bytes = GB
    for field in ("log_max_age_days", "audit_max_age_days"):
        for refused in (0, MAX_AGE_DAYS + 1):
            setattr(row, field, refused)
            with pytest.raises(ValidationError, match=field):
                row.full_clean()
        setattr(row, field, MAX_AGE_DAYS)
        row.full_clean()
        setattr(row, field, 30)


def test_a_huge_stored_age_means_nothing_expires(db_file):
    """An age past any date (stored without validation) is clamped to the
    longest limit, so the pass still runs instead of overflowing."""
    fill_logs(db_file, 5, days_old=400)
    set_limits(db_file, log_max_age_days=2_000_000_000, audit_max_age_days=900_000)
    result = retention.run_pass(ALIAS)
    assert result.finished
    assert count(db_file, LOGS) == 5


def test_connections_limit_the_journal(db_file):
    """Every Sync connection truncates the WAL file to 64 MB after a reset."""
    assert (
        "journal_size_limit=67108864"
        in (sqlite_database(db_file)["default"]["OPTIONS"]["init_command"])
    )
    with connections[ALIAS].cursor() as cursor:
        cursor.execute("PRAGMA journal_size_limit")
        assert cursor.fetchone()[0] == JOURNAL_SIZE_LIMIT


def test_a_new_database_is_incremental_and_never_vacuumed(db_file, caplog):
    """``migrate`` creates the file INCREMENTAL, so nothing is converted."""
    assert execute(db_file, "PRAGMA auto_vacuum") == [(retention.INCREMENTAL,)]
    caplog.set_level(logging.INFO)
    assert retention.convert(ALIAS) is False
    assert "Converted" not in caplog.text


def test_an_older_database_is_converted_once_and_logged(
    tmp_path, caplog, django_db_blocker
):
    """A file made before INCREMENTAL is converted by one VACUUM, logged
    with the modes before and after and the time it took."""
    path = tmp_path / "old.sqlite3"
    execute(path, "PRAGMA journal_mode=WAL")
    execute(path, "CREATE TABLE t (x)")
    assert execute(path, "PRAGMA auto_vacuum") == [(0,)]
    register(path)
    caplog.set_level(logging.INFO)
    try:
        with django_db_blocker.unblock():
            assert retention.convert(ALIAS) is True
            assert retention.convert(ALIAS) is False
    finally:
        forget()
    assert execute(path, "PRAGMA auto_vacuum") == [(retention.INCREMENTAL,)]
    converted = [r for r in caplog.records if r.getMessage().startswith("Converted")]
    assert len(converted) == 1
    assert converted[0].fields["before"] == 0
    assert converted[0].fields["after"] == retention.INCREMENTAL
    assert converted[0].fields["seconds"] >= 0


# 2.2: a pass.


def test_sizes_count_the_wal(db_file):
    """The size is the pages plus the WAL file; no WAL file counts as none."""
    holder = sqlite3.connect(db_file)
    try:
        fill_logs(db_file, 200)  # not the last connection: the WAL stays
        measured = retention.sizes(holder)
        wal = os.stat(f"{db_file}-wal").st_size
        pages = holder.execute("PRAGMA page_count").fetchone()[0]
        page_size = holder.execute("PRAGMA page_size").fetchone()[0]
        assert measured.wal == wal > 0
        assert measured.total == pages * page_size + wal
    finally:
        holder.close()
    connections[ALIAS].close()  # the last connection to close removes it
    assert not os.path.exists(f"{db_file}-wal")
    connection = sqlite3.connect(db_file)
    try:
        assert retention.sizes(connection).wal == 0
    finally:
        connection.close()


def test_logs_go_at_their_age_and_audit_records_outlive_them(db_file):
    """Logs past 90 days go, with their index entries; audit records stay
    two years, and only expired ones go, through the gate, which is shut
    again afterwards."""
    fill_logs(db_file, 1100, days_old=91)
    fill_logs(db_file, 7)
    fill_audit(db_file, 4, days_old=91)
    fill_audit(db_file, 3, days_old=731)
    result = retention.run_pass(ALIAS)
    assert (result.logs_by_age, result.audit_by_age, result.logs_by_size) == (
        1100,
        3,
        0,
    )
    assert result.finished
    assert count(db_file, LOGS) == 7
    assert count(db_file, f"{LOGS}_fts_docsize") == 7
    assert count(db_file, AUDIT) == 4
    assert count(db_file, f"{AUDIT}_fts_docsize") == 4
    assert execute(db_file, "SELECT open FROM sync_audit_gate") == [(0,)]
    assert count(db_file, "sync_logs_lease") == 0


def test_runs_go_at_the_logs_age(db_file):
    """With their steps, by when they ended. One without an end stays, and
    none goes for the size of the database. Nor does a job's last run with
    each result, started or not, as a failure stands until one goes well: but
    a Preview says nothing of the job."""
    now = timezone.now()

    def run(days, state="succeeded", *, started=True, **values):
        """One that ended so long ago, if it has."""
        ended_at = None if days is None else now - timedelta(days=days)
        begun = now - timedelta(days=100)
        made = Run.objects.using(ALIAS).create(
            kind="schedule", queued_at=begun, ended_at=ended_at
        )
        about = {"module": "m", "job": "j", "asked": True, "preview": False}
        Step.objects.using(ALIAS).create(
            run_id=made.pk,
            position=1,
            state=state,
            started_at=begun if started else None,
            **about | values,
        )
        return made.pk

    run(99, "failed")
    kept = [run(98, "failed"), run(97, "failed", job="other"), run(96, "interrupted")]
    kept.append(run(95, "interrupted", started=False))
    run(94, "stalled", preview=True)
    for _ in range(retention.RUNS + 3):
        run(91)
    kept += [run(89), run(None, "running")]
    result = retention.run_pass(ALIAS)
    assert result.finished and result.runs_by_age == retention.RUNS + 5
    left = Run.objects.using(ALIAS).order_by("pk")
    assert [each.pk for each in left] == kept
    assert count(db_file, "sync_jobs_step") == len(kept)
    assert retention.run_pass(ALIAS).runs_by_age == 0


def test_the_size_cap_shrinks_the_file_and_keeps_audit_records(db_file):
    """Over 90% of the cap, the oldest logs go until the database is under
    80% of it, and the file on disk shrinks; audit records are not logs."""
    fill_audit(db_file, 50, days_old=1)
    fill_logs(db_file, 3000, size=400)
    fill_logs(db_file, 10, size=400)
    newest = execute(db_file, f"SELECT max(id) FROM {LOGS}")[0][0]
    connections[ALIAS].close()
    before = os.path.getsize(db_file)
    cap = total_size(db_file) // 2
    set_limits(db_file, log_size_cap_bytes=cap)
    result = retention.run_pass(ALIAS)
    assert result.finished and result.logs_by_size > 0
    assert total_size(db_file) < retention.TARGET * cap
    assert os.path.getsize(db_file) < before
    assert count(db_file, AUDIT) == 50
    # The oldest went first: the newest record is still there.
    assert execute(db_file, f"SELECT max(id) FROM {LOGS}")[0][0] == newest
    # Under the starting line, a pass deletes nothing by size.
    assert retention.run_pass(ALIAS).logs_by_size == 0


def test_a_pass_at_its_limit_logs_the_abort_and_the_next_carries_on(
    db_file, monkeypatch, caplog
):
    """The abort says what the pass was doing, the limit and the time it
    took; the next pass deletes the rest."""
    fill_logs(db_file, 1200, days_old=100)
    # No free pages left over, so the first step is the first batch (a
    # vacuum step that returns pages also stops at the limit).
    execute(db_file, "PRAGMA incremental_vacuum")
    assert execute(db_file, "PRAGMA freelist_count") == [(0,)]
    monkeypatch.setattr(retention, "LIMIT_SECONDS", 0.0)
    first = retention.run_pass(ALIAS)
    assert (first.finished, first.logs_by_age) == (False, retention.BATCH)
    stopped = [r for r in caplog.records if "limit" in r.getMessage()]
    assert len(stopped) == 1 and stopped[0].levelno == logging.WARNING
    assert stopped[0].fields["doing"] == "deleting logs past their age"
    assert stopped[0].fields["limit_seconds"] == 0.0
    assert stopped[0].fields["seconds"] >= 0
    monkeypatch.setattr(retention, "LIMIT_SECONDS", 300.0)
    second = retention.run_pass(ALIAS)
    assert second.finished and second.logs_by_age == 1200 - retention.BATCH
    assert count(db_file, LOGS) == 0


def pass_beside_a_writer(path) -> tuple:
    """Make a pass while another connection writes a record at a time, as
    the log writer does; return the pass and each write's wait.

    The writer gives up after 3 seconds' wait (its error is raised here),
    so a pass that holds the lock for long fails fast.
    """
    waits, errors = [], []
    done = threading.Event()

    def write():
        """Write a record at a time, timing each."""
        connection = sqlite3.connect(path, timeout=3, isolation_level=None)
        try:
            while not done.is_set():
                started = time.monotonic()
                connection.execute("BEGIN IMMEDIATE")
                connection.execute(
                    writer.insert_sql("?"),
                    writer.make_row(
                        at=time.time(), level=20, logger="t", message="x", fields={}
                    ),
                )
                connection.execute("COMMIT")
                waits.append(time.monotonic() - started)
                time.sleep(0.002)
        except sqlite3.Error as error:
            errors.append(error)
        finally:
            connection.close()

    thread = threading.Thread(target=write)
    thread.start()
    try:
        result = retention.run_pass(ALIAS)
    finally:
        done.set()
        thread.join(10)
    assert not errors
    return result, waits


def test_no_batch_keeps_a_writer_waiting(db_file, monkeypatch):
    """While a pass deletes thousands of rows, another connection's writes
    all go through, none waiting longer than a short bound."""
    fill_logs(db_file, 5000, days_old=100)
    monkeypatch.setattr(retention, "PAUSE_SECONDS", 0.01)
    result, waits = pass_beside_a_writer(db_file)
    assert result.logs_by_age == 5000
    assert len(waits) > 10 and max(waits) < 1.0
    assert count(db_file, LOGS) == len(waits)


def test_a_reader_never_lets_a_checkpoint_hold_writers_up(db_file, monkeypatch):
    """A checkpoint waiting for a reader would hold the write lock all the
    while; with a reader in a long read transaction, a pass due to trim by
    size keeps every write's wait short. (Its snapshot keeps the WAL from
    being copied in, so the trim waits for the next pass.)"""
    fill_logs(db_file, 3000, size=400)
    connections[ALIAS].close()
    cap = total_size(db_file) // 2
    set_limits(db_file, log_size_cap_bytes=cap)
    monkeypatch.setattr(retention, "PAUSE_SECONDS", 0.01)
    reader = sqlite3.connect(db_file, isolation_level=None)
    try:
        reader.execute("BEGIN")
        reader.execute(f"SELECT count(*) FROM {LOGS}").fetchall()  # its snapshot
        started = time.monotonic()
        result, waits = pass_beside_a_writer(db_file)
        took = time.monotonic() - started
    finally:
        reader.close()
    assert result.finished and result.logs_by_size == 0
    assert waits and max(waits) < 1.0
    assert took < 5


def test_a_truncating_checkpoint_waits_briefly_for_readers(db_file):
    """With the WAL all copied in but a reader still on it, the truncating
    checkpoint gives up after its short wait, holding the write lock only
    that long, and the connection's own wait (20 s) is put back."""
    assert retention.CHECKPOINT_WAIT_MS <= 100
    fill_logs(db_file, 200)
    reader = sqlite3.connect(db_file, isolation_level=None)
    try:
        reader.execute("BEGIN")
        reader.execute(f"SELECT count(*) FROM {LOGS}").fetchall()  # the latest
        started = time.monotonic()
        assert retention._checkpoint(ALIAS)
        assert time.monotonic() - started < 5
    finally:
        reader.close()
    with connections[ALIAS].cursor() as cursor:
        cursor.execute("PRAGMA busy_timeout")
        assert cursor.fetchone()[0] == 20000


def test_age_batches_read_the_time_index(db_file):
    """A batch by age reads the expired rows from the ``at`` index, never
    the whole table (it holds the write lock meanwhile)."""
    for table in (LOGS, AUDIT):
        with connections[ALIAS].cursor() as cursor:
            cursor.execute(
                "EXPLAIN QUERY PLAN " + retention.batch_sql(table, by_age=True),
                [stamp(90)],
            )
            plan = [row[-1] for row in cursor.fetchall()]
        assert not [step for step in plan if step.startswith(f"SCAN {table}")], plan
        assert any("INDEX" in step and "(at<?)" in step for step in plan), plan


def test_fresh_logs_are_kept_when_other_data_fills_the_cap(db_file, sent):
    """Deleting logs cannot bring the database under its cap when the other
    data alone fills it, so fresh logs stay and the alert says why."""
    fill_audit(db_file, 3000, days_old=1)
    fill_logs(db_file, 20)
    connections[ALIAS].close()
    set_limits(db_file, log_size_cap_bytes=total_size(db_file))
    result = retention.run_pass(ALIAS)
    assert result.finished and result.logs_by_size == 0
    assert count(db_file, LOGS) == 20
    assert health.NON_LOG in [alert.code for alert in health.alerts(using=ALIAS)]


def test_logs_are_kept_when_other_data_cannot_be_measured(db_file, monkeypatch, caplog):
    """Without a measurement of the other data, a size trim might empty the
    log for nothing, so it deletes no logs and says why."""
    fill_logs(db_file, 20)
    connections[ALIAS].close()
    set_limits(db_file, log_size_cap_bytes=total_size(db_file) // 2)
    monkeypatch.setattr(retention, "_non_log_bytes", lambda cursor: None)
    result = retention.run_pass(ALIAS)
    assert result.logs_by_size == 0
    assert count(db_file, LOGS) == 20
    assert any("could not measure" in r.getMessage() for r in caplog.records)


def test_the_last_vacuum_step_yields_too(db_file, monkeypatch):
    """The pass gets its limit check, lease renewal and pause after every
    vacuum statement that returned pages, the last one too, so a vacuum is
    never run back to back with the next delete or checkpoint."""
    fill_logs(db_file, 200, size=400)
    execute(db_file, f"DELETE FROM {LOGS}")
    free = execute(db_file, "PRAGMA freelist_count")[0][0]
    monkeypatch.setattr(retention, "VACUUM_PAGES", free + 5)
    assert list(retention._free_pages(ALIAS)) == [0]  # one step, then a yield
    assert execute(db_file, "PRAGMA freelist_count") == [(0,)]
    assert list(retention._free_pages(ALIAS)) == []  # nothing left: no step


def test_free_pages_go_back_in_bounded_steps_within_the_limit(
    db_file, monkeypatch, caplog
):
    """Free pages left over (here, from deletes that never vacuumed) go back
    a bounded number per statement, and a pass at its limit stops between
    two such statements, logging it."""
    fill_logs(db_file, 2000, size=400)
    execute(db_file, f"DELETE FROM {LOGS}")
    free = functools.partial(execute, db_file, "PRAGMA freelist_count")
    before = free()[0][0]
    monkeypatch.setattr(retention, "VACUUM_PAGES", 10)
    assert before > 5 * retention.VACUUM_PAGES
    steps = []
    step = retention._vacuum_step

    def counted(using):
        """Record how many pages each step returned."""
        was = free()[0][0]
        returned = step(using)
        steps.append(was - free()[0][0])
        assert returned == steps[-1]
        return returned

    monkeypatch.setattr(retention, "_vacuum_step", counted)
    monkeypatch.setattr(retention, "LIMIT_SECONDS", 0.0)
    assert not retention.run_pass(ALIAS).finished
    assert steps == [retention.VACUUM_PAGES]
    stopped = [r for r in caplog.records if "limit" in r.getMessage()]
    assert stopped[0].fields["doing"] == "returning free pages to the file system"
    monkeypatch.setattr(retention, "LIMIT_SECONDS", 300.0)
    assert retention.run_pass(ALIAS).finished
    assert free() == [(0,)]
    assert len(steps) > 5 and max(steps) <= retention.VACUUM_PAGES


# 2.3: the lease, the thread and the early trigger.


def test_the_lease_is_held_renewed_and_released(db_file):
    """One holder at a time; only the holder renews or releases it."""
    use = functools.partial
    acquire = use(lease.acquire, using=ALIAS)
    assert acquire("job", "a", 60)
    assert acquire("job", "a", 60)  # the holder renews by taking it again
    assert not acquire("job", "b", 60)
    assert not lease.renew("job", "b", 60, using=ALIAS)
    assert lease.renew("job", "a", 60, using=ALIAS)
    lease.release("job", "b", using=ALIAS)
    assert not acquire("job", "b", 60)
    lease.release("job", "a", using=ALIAS)
    assert acquire("job", "b", 60)
    assert acquire("other", "a", 60)  # each job has its own lease


@pytest.mark.parametrize("expired", [True, False])
def test_an_expired_lease_is_taken_over_and_a_live_one_is_not(db_file, expired):
    """A crashed holder's lease expires; until then, no other pass runs."""
    expires = time.time() + (-1 if expired else 600)
    execute(
        db_file,
        "INSERT INTO sync_logs_lease (name, holder, expires_at) VALUES (?, ?, ?)",
        (retention.LEASE, "gone:1:x", expires),
    )
    result = retention.run_pass(ALIAS)
    assert (result is not None) is expired
    held = execute(db_file, "SELECT holder FROM sync_logs_lease")
    assert held == ([] if expired else [("gone:1:x",)])


def test_two_runners_at_once_make_one_pass(db_file, monkeypatch):
    """Two processes' passes starting together: only one runs."""
    barrier = threading.Barrier(2)
    results = []

    def slow_trim(using, holder, limits):
        """A pass that takes a moment, so the two overlap."""
        time.sleep(0.3)
        return retention.Pass()

    def runner():
        """One process's pass, on its own connection."""
        barrier.wait()
        try:
            results.append(retention.run_pass(ALIAS))
        finally:
            connections.close_all()

    monkeypatch.setattr(retention, "_trim", slow_trim)
    threads = [threading.Thread(target=runner) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert sorted(r is None for r in results) == [False, True]


def test_the_lease_is_released_when_a_pass_fails(db_file, monkeypatch):
    """An error part-way still gives the lease up."""

    def broken(using, holder, limits):
        raise RuntimeError("boom")

    monkeypatch.setattr(retention, "_trim", broken)
    with pytest.raises(RuntimeError):
        retention.run_pass(ALIAS)
    assert count(db_file, "sync_logs_lease") == 0


def test_the_thread_passes_at_start_and_start_is_idempotent(
    db_file, monkeypatch, no_thread
):
    """``start`` runs a pass at once on one daemon thread; a second call
    returns the same thread."""
    passes = []
    passed = threading.Event()
    monkeypatch.setattr(
        retention, "run_pass", lambda using: (passes.append(using), passed.set())
    )
    thread = retention.start(ALIAS)
    assert retention.start(ALIAS) is thread
    assert thread.daemon and thread.name == retention.THREAD_NAME
    assert passed.wait(5)
    time.sleep(0.1)
    assert passes == [ALIAS]


def test_the_writer_wakes_a_pass_near_the_cap(db_file, monkeypatch, no_thread):
    """Past 90% of the cap, the log writer's check wakes the retention
    thread for a pass, on that thread; the writer checks at most once a
    minute."""
    passes = []
    passed = threading.Semaphore(0)

    def counted(using):
        """Record which thread ran the pass."""
        passes.append(threading.current_thread().name)
        passed.release()

    monkeypatch.setattr(retention, "run_pass", counted)
    retention.start(ALIAS)
    assert passed.acquire(timeout=5)
    checks = []
    due = retention.early_pass_due
    monkeypatch.setattr(
        retention, "early_pass_due", lambda c: checks.append(1) or due(c)
    )
    set_limits(db_file, log_size_cap_bytes=total_size(db_file))
    made = writer.for_database(file_wrapper(db_file, "probe"))
    made.put(
        writer.make_row(at=time.time(), level=20, logger="t", message="x", fields={})
    )
    assert made.flush(5)
    assert passed.acquire(timeout=5)
    made.put(
        writer.make_row(at=time.time(), level=20, logger="t", message="y", fields={})
    )
    assert made.flush(5)
    assert checks == [1]
    assert passes == [retention.THREAD_NAME] * 2


def test_a_pass_left_over_the_line_quiets_early_wakes(db_file, monkeypatch, no_thread):
    """After a pass that could not bring the database under the early line,
    the writer's early check wakes no pass until the quiet time has passed;
    then it does again."""
    now = [1000.0]
    monkeypatch.setattr(retention, "_clock", lambda: now[0])
    monkeypatch.setattr(writer, "SIZE_CHECK_SECONDS", 0)
    passed = threading.Semaphore(0)

    def stuck(using):
        """A pass that finished but left the database over the line."""
        passed.release()
        return retention.Pass(still_due=True)

    monkeypatch.setattr(retention, "run_pass", stuck)
    set_limits(db_file, log_size_cap_bytes=total_size(db_file))
    retention.start(ALIAS)
    assert passed.acquire(timeout=5)
    made = writer.for_database(file_wrapper(db_file, "probe"))

    def log_and_wait() -> bool:
        """Log a record (the writer checks the size); say whether a pass ran."""
        made.put(
            writer.make_row(
                at=time.time(), level=20, logger="t", message="x", fields={}
            )
        )
        assert made.flush(5)
        return passed.acquire(timeout=0.3)

    time.sleep(0.05)  # the thread is back waiting
    assert not log_and_wait()
    now[0] += retention.EARLY_QUIET_SECONDS - 1
    assert not log_and_wait()
    now[0] += 1
    assert log_and_wait()


def test_the_early_trigger_measures_against_the_cap(db_file, monkeypatch):
    """Due at 90% of the cap, or when the WAL alone is past its threshold."""
    connection = sqlite3.connect(db_file)
    try:
        assert not retention.early_pass_due(connection)  # the 1 GB default
        set_limits(db_file, log_size_cap_bytes=2 * total_size(db_file))
        assert not retention.early_pass_due(connection)
        set_limits(db_file, log_size_cap_bytes=total_size(db_file))
        assert retention.early_pass_due(connection)
        set_limits(db_file, log_size_cap_bytes=GB)
        assert not retention.early_pass_due(connection)
        monkeypatch.setattr(retention, "WAL_CHECKPOINT_BYTES", 0)
        assert retention.early_pass_due(connection)
    finally:
        connection.close()


def test_a_forked_child_starts_its_own_thread(monkeypatch):
    """The parent's retention thread does not survive a fork."""
    monkeypatch.setattr(retention, "_thread", threading.current_thread())
    old_wake = retention._wake
    retention._forget_after_fork()
    assert retention._thread is None and retention._wake is not old_wake


def test_reencryption_runs_once_across_processes(db_file, monkeypatch):
    """Two workers starting re-encryption at once: one run; the other
    finds the lease taken and says so."""
    runs = []
    barrier = threading.Barrier(2)
    acquire = functools.partial(lease.acquire, using=ALIAS)
    monkeypatch.setattr(
        reencrypt.lease,
        "acquire",
        lambda *args, **kwargs: barrier.wait() >= 0 and acquire(*args),
    )
    monkeypatch.setattr(
        reencrypt.lease, "release", functools.partial(lease.release, using=ALIAS)
    )
    monkeypatch.setattr(reencrypt, "run", lambda: (runs.append(1), time.sleep(0.3)))
    # The other finds nothing left to move once the first has run.
    monkeypatch.setattr(reencrypt, "_left", lambda: False)
    threads = [reencrypt.start(), reencrypt.start()]
    for thread in threads:
        thread.join(10)
    assert runs == [1]
    assert count(db_file, "sync_logs_lease") == 0


@pytest.fixture
def reencrypt_lease(db_file, monkeypatch):
    """Re-encryption's lease on the ``retained`` database, a dead run's
    lease already in it (ten minutes from expiry), and ``_sleep`` patched
    to take no time: each call is recorded, and ``state["expire"]`` says
    whether the wait lets the lease expire."""
    for name in ("acquire", "release", "expiry"):
        function = getattr(lease, name)
        monkeypatch.setattr(
            reencrypt.lease, name, functools.partial(function, using=ALIAS)
        )
    execute(
        db_file,
        "INSERT INTO sync_logs_lease (name, holder, expires_at) VALUES (?, ?, ?)",
        (reencrypt.LEASE, "gone:1:x", time.time() + 600),
    )
    state = {"slept": [], "runs": [], "expire": True}

    def sleep(seconds):
        """Record the wait; let the lease expire if the test says so."""
        state["slept"].append(seconds)
        if state["expire"]:
            execute(db_file, "UPDATE sync_logs_lease SET expires_at = 0")

    monkeypatch.setattr(reencrypt, "_sleep", sleep)
    monkeypatch.setattr(reencrypt, "_left", lambda: True)
    monkeypatch.setattr(reencrypt, "run", lambda: state["runs"].append(1))
    return state


def test_reencryption_takes_over_a_dead_runs_lease(db_file, reencrypt_lease, caplog):
    """A run that died holding the lease never releases it: the next start
    waits for it to expire, says the holder may have died, and runs."""
    caplog.set_level(logging.INFO)
    reencrypt.start().join(10)
    assert reencrypt_lease["runs"] == [1]
    [slept] = reencrypt_lease["slept"]
    assert 600 < slept <= 600 + reencrypt.RETRY_GRACE_SECONDS
    assert "may be a run that died" in caplog.text
    assert count(db_file, "sync_logs_lease") == 0


def test_reencryption_gives_up_after_its_tries(db_file, reencrypt_lease, caplog):
    """A lease that never comes free: a few tries, then a warning with the
    tries and the time, and no run."""
    reencrypt_lease["expire"] = False
    reencrypt.start().join(10)
    assert reencrypt_lease["runs"] == []
    assert len(reencrypt_lease["slept"]) == reencrypt.ATTEMPTS - 1
    [gave_up] = [r for r in caplog.records if "gave up" in r.getMessage()]
    assert gave_up.levelno == logging.WARNING
    assert gave_up.fields["attempts"] == reencrypt.ATTEMPTS
    assert gave_up.fields["seconds"] >= 0


def test_reencryption_stops_waiting_when_nothing_is_left(
    db_file, reencrypt_lease, monkeypatch
):
    """Another process moved every record meanwhile: no wait, no run."""
    monkeypatch.setattr(reencrypt, "_left", lambda: False)
    reencrypt.start().join(10)
    assert reencrypt_lease["runs"] == reencrypt_lease["slept"] == []


# 2.4: alerts.


@pytest.fixture
def conditions(db_file, monkeypatch):
    """Switches for each finding's condition, read by the next pass."""
    state = {"non_log": 0, "free": 50 * GB, "cap": GB}
    monkeypatch.setattr(retention, "_non_log_bytes", lambda cursor: state["non_log"])
    monkeypatch.setattr(
        retention.shutil,
        "disk_usage",
        lambda _: Usage(100 * GB, 100 * GB - state["free"], state["free"]),
    )

    def run() -> list[str]:
        """Make a pass with the current conditions; return the alerts' codes."""
        set_limits(db_file, log_size_cap_bytes=state["cap"])
        assert retention.run_pass(ALIAS).finished
        return [alert.code for alert in health.alerts(using=ALIAS)]

    state["run"] = run
    return state


# Each finding: the condition that raises it and the one that clears it.
FINDINGS = {
    health.NON_LOG: ("non_log", GB // 4 + 1, 0),
    health.LOW_DISK: ("free", GB - 1, 50 * GB),
    # A cap smaller than the database itself, even with no logs left.
    health.OVER_CAP: ("cap", 4096, GB),
}


@pytest.mark.parametrize("code", FINDINGS)
def test_each_finding_notifies_once_clears_and_can_recur(code, conditions, sent):
    """A finding notifies when it starts, not again while it stands; it
    clears when resolved, and notifies again if it comes back."""
    name, raised, cleared = FINDINGS[code]
    assert conditions["run"]() == []
    conditions[name] = raised
    assert conditions["run"]() == [code]
    assert conditions["run"]() == [code]
    assert len(sent) == 1 and sent[0][0] == health.SUBJECT
    conditions[name] = cleared
    assert conditions["run"]() == []
    conditions[name] = raised
    assert conditions["run"]() == [code]
    assert len(sent) == 2


@pytest.mark.parametrize(
    "total, threshold",
    [
        (int(8.7 * GB), GB),  # the smallest VM: 1 GB, the disk budget's margin
        (50 * GB, 5 * GB),  # a tenth
        (1024 * GB, 5 * GB),  # a big disk: never more than 5 GB
        (5 * GB, GB),  # a tiny disk: never less than 1 GB
        (30 * GB, 3 * GB),
    ],
)
def test_the_low_disk_threshold_is_a_tenth_between_1_and_5_gb(total, threshold):
    """A tenth of the disk, but at least 1 GB and at most 5 GB."""
    assert retention.low_disk_threshold(total) == threshold


def test_free_disk_below_the_threshold_is_low(conditions, monkeypatch):
    """A 100 GB disk is low under 5 GB free (the ceiling), not under 10 GB;
    a 5 GB disk is low under 1 GB (the floor)."""
    conditions["free"] = 5 * GB - 1
    assert conditions["run"]() == [health.LOW_DISK]
    conditions["free"] = 5 * GB
    assert conditions["run"]() == []
    monkeypatch.setattr(
        retention.shutil, "disk_usage", lambda _: Usage(5 * GB, 4 * GB, GB - 1)
    )
    assert conditions["run"]() == [health.LOW_DISK]  # under 1 GB of 5 GB


def test_a_pass_that_stopped_early_keeps_the_over_cap_finding(db_file, sent):
    """Only a full pass can say the database got under its cap."""
    health.update({health.OVER_CAP: {"size": 2, "cap": 1}}, using=ALIAS)
    health.update({}, (health.OVER_CAP,), using=ALIAS)
    assert [a.code for a in health.alerts(using=ALIAS)] == [health.OVER_CAP]
    assert len(sent) == 1
    health.update({}, using=ALIAS)
    assert health.alerts(using=ALIAS) == []


def test_alerts_are_plain_language(db_file, sent):
    """The Dashboard's text names sizes people read, never codes."""
    health.update(
        {
            health.NON_LOG: {"non_log": 300 * 1024 * 1024, "cap": GB},
            health.OVER_CAP: {"size": int(1.2 * GB), "cap": GB},
            health.LOW_DISK: {"free": 512 * 1024 * 1024, "threshold": GB},
        },
        using=ALIAS,
    )
    texts = {alert.code: alert.text for alert in health.alerts(using=ALIAS)}
    assert "300 MB" in texts[health.NON_LOG] and "1.0 GB" in texts[health.NON_LOG]
    assert "1.2 GB" in texts[health.OVER_CAP]
    assert "512 MB free" in texts[health.LOW_DISK]
    assert all("_" not in text for text in texts.values())
    assert [body for _, body in sent] == [texts[code] for code in sorted(texts)]


@pytest.mark.django_db
def test_health_warns_while_a_finding_stands_without_saying_which(client):
    """``/health`` stays 200 and says only ``warning``."""
    from parishkit.sync.logbook.models import LogHealth

    LogHealth.objects.create(
        pk=1, findings={health.LOW_DISK: {"free": 1, "threshold": 2}}
    )
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["storage"] == "warning"
    assert health.LOW_DISK not in response.content.decode()
    LogHealth.objects.update(findings={})
    assert client.get("/health").json()["storage"] == "ok"
