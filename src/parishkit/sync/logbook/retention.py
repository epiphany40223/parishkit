"""Log retention: keep the log, the audit trail and the database file in bounds.

``run_pass()`` makes one pass under the ``retention`` lease
(``logbook.lease``), so only one process runs a pass at a time:

1. converts an older database to ``auto_vacuum=INCREMENTAL`` once
   (``convert``), so that deleting rows can shrink the file, and returns
   any free pages left over (by an earlier pass that stopped, say);
2. deletes logs older than ``CoreSettings.log_max_age_days``, and the runs
   that ended before then;
3. deletes audit records older than ``audit_max_age_days``, through the
   audit table's gate (``audit.retention_gate``);
4. when the database is at ``EARLY`` (90%) of ``log_size_cap_bytes`` or
   more, deletes the oldest logs until it is under ``TARGET`` (80%) of
   the cap. Trimming to below the line that starts it is the hysteresis:
   the writer's early trigger (also at 90%) then stays quiet until about a
   tenth of the cap has filled again, instead of waking a pass every
   minute. When everything but the logs already takes ``TARGET`` of the
   cap, deleting logs cannot get there, so none are deleted for size:
   the ``non_log`` alert says so instead;
5. checkpoints the WAL and records its findings (``logbook.health``).

Deleting is done in batches of ``BATCH`` rows, each in its own short
``IMMEDIATE`` transaction that also merges a bounded part of the table's
full-text index (an FTS5 delete only adds a marker, so without merging
the index would grow as rows go). ``PRAGMA incremental_vacuum`` returns
the freed pages after each batch, at most ``VACUUM_PAGES`` per statement,
and every batch and vacuum step is followed by the limit check, the
lease's renewal and a short pause, so the log writer and the web process
always get the write lock in good time. A pass stops at
``LIMIT_SECONDS`` and logs what it was doing, the limit and the elapsed
time; the next pass carries on where it stopped. The full-text index
entries go with their rows (the tables' delete triggers).

Checkpoints never hold writers up (``_checkpoint``): a ``PASSIVE`` one
copies the WAL into the database, and only once it has all been copied
does a ``TRUNCATE`` one empty the file, with SQLite's lock wait cut to
``CHECKPOINT_WAIT_MS`` for that statement alone (a ``TRUNCATE`` holds the
write lock while it waits for readers).

The pass uses Django's connection (``using``): the audit gate works on it,
inside the same ``atomic()`` block as the delete, and Sync's
``transaction_mode=IMMEDIATE`` makes each such block an ``IMMEDIATE``
transaction. Passes run on their own thread, so that connection is the
thread's own and is never inside a request's transaction.

``start()``, from gunicorn's ``post_worker_init``, runs passes on a daemon
thread: one at start, then hourly, and sooner when the log writer sees the
database near its cap (``early_pass_due``, checked at most once a minute
on the writer thread, which then only calls ``wake()``). When a pass
could not bring the database back under that line (or empty a large WAL),
early passes wait ``EARLY_QUIET_SECONDS``, since another pass a minute
later could do no better; hourly passes go on. #2214 may move
the passes onto the scheduler; ``run_pass`` stays the entry point.
"""

import logging
import os
import shutil
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import timedelta

from django.db import connections, transaction
from django.db.models import BooleanField, ExpressionWrapper, Max, Q
from django.utils import timezone

from parishkit.sync import audit
from parishkit.sync.core.models import MAX_AGE_DAYS
from parishkit.sync.settings.base import JOURNAL_SIZE_LIMIT

from . import health, lease

LOGGER = logging.getLogger(__name__)
LOGS = "sync_logs_logrecord"
AUDIT = "sync_audit_auditrecord"
THREAD_NAME = "sync-log-retention"
LEASE = "retention"
BATCH = 500
# Runs in a batch: each has a few steps, which go with it.
RUNS = 100
PAUSE_SECONDS = 0.1
LIMIT_SECONDS = 300.0
# Twice the pass limit: a pass renews it after every batch, so it only
# expires when its holder died, and then blocks other passes for at most
# ten minutes.
LEASE_SECONDS = 600.0
INTERVAL_SECONDS = 3600.0
# A pass trims from EARLY of the cap down to TARGET (see the docstring).
EARLY = 0.9
TARGET = 0.8
# A WAL this large wakes a pass early too, which ends with a checkpoint.
WAL_CHECKPOINT_BYTES = JOURNAL_SIZE_LIMIT
# Pages held by everything but the log table, its indexes and its
# full-text index (whose tables' names all start with the log table's).
NON_LOG_SQL = (
    "SELECT COALESCE(SUM(d.pgsize), 0) FROM sqlite_schema AS s "
    "CROSS JOIN dbstat AS d ON d.name = s.name "
    r"WHERE s.tbl_name NOT LIKE 'sync\_logs\_logrecord%' ESCAPE '\'"
)
# How much full-text index merging each batch does, in index pages written.
MERGE_PAGES = 200
# The most pages one PRAGMA incremental_vacuum returns: each statement is
# a write transaction, so this bounds how long it holds the write lock.
VACUUM_PAGES = 2000
# How long a TRUNCATE checkpoint waits for readers (holding the write lock
# meanwhile) before it gives up, in milliseconds.
CHECKPOINT_WAIT_MS = 100
# How long early passes wait after a pass that left the database at the
# early line or its WAL over its threshold (the hourly passes go on).
EARLY_QUIET_SECONDS = 900.0
# PRAGMA auto_vacuum's value for INCREMENTAL.
INCREMENTAL = 2
# Free disk below ``low_disk_threshold`` raises the low disk alert: a tenth
# of the disk, but never less than 1 GB nor more than 5 GB.
LOW_DISK_FRACTION = 0.1
LOW_DISK_BYTES = 1024**3
LOW_DISK_CEILING_BYTES = 5 * 1024**3


@dataclass(frozen=True)
class Sizes:
    """The database's size as the cap counts it, and where its file is."""

    main: int
    wal: int
    path: str

    @property
    def total(self) -> int:
        """The main file plus its write-ahead log."""
        return self.main + self.wal


def _value(executor, sql: str):
    """The first column of the first row ``sql`` gives (a ``sqlite3``
    connection or a Django cursor runs it)."""
    return executor.execute(sql).fetchone()[0]


def sizes(executor) -> Sizes:
    """Measure the database: ``page_count × page_size``, plus the WAL
    file's size on disk (none while there is no WAL file)."""
    main = _value(executor, "PRAGMA page_count") * _value(executor, "PRAGMA page_size")
    rows = executor.execute("PRAGMA database_list").fetchall()
    path = next(row[2] for row in rows if row[1] == "main")
    try:
        wal = os.stat(f"{path}-wal").st_size
    except FileNotFoundError:
        wal = 0
    return Sizes(main, wal, path)


def early_pass_due(connection) -> bool:
    """Whether the database plus WAL has reached ``EARLY`` of its cap, or
    the WAL alone has passed ``WAL_CHECKPOINT_BYTES``.

    For the log writer's once-a-minute check, on its own ``sqlite3``
    connection: two pragmas, one small read and a ``stat``.
    """
    from parishkit.sync.core.models import DEFAULT_LOG_SIZE_CAP_BYTES

    measured = sizes(connection)
    row = connection.execute(
        "SELECT log_size_cap_bytes FROM sync_core_coresettings WHERE id = 1"
    ).fetchone()
    cap = row[0] if row else DEFAULT_LOG_SIZE_CAP_BYTES
    return measured.total >= EARLY * cap or measured.wal > WAL_CHECKPOINT_BYTES


def convert(using: str = "default") -> bool:
    """Make an older database ``auto_vacuum=INCREMENTAL``; say whether it did.

    SQLite honours a new ``auto_vacuum`` only when the file is rebuilt, so
    this runs ``VACUUM`` once, and logs it, when the database is not
    INCREMENTAL yet (databases ``parishkit-sync migrate`` creates already
    are). Sync is not deployed yet, so every older database is small.
    """
    with connections[using].cursor() as cursor:
        before = _value(cursor, "PRAGMA auto_vacuum")
        if before == INCREMENTAL:
            return False
        started = time.monotonic()
        cursor.execute(f"PRAGMA auto_vacuum={INCREMENTAL}")
        cursor.execute("VACUUM")
        after = _value(cursor, "PRAGMA auto_vacuum")
    elapsed = time.monotonic() - started
    LOGGER.info(
        "Converted the database to incremental vacuuming (auto_vacuum %s to %s) "
        "in %.1f seconds, so log retention can shrink it.",
        before,
        after,
        elapsed,
        extra={"fields": {"before": before, "after": after, "seconds": elapsed}},
    )
    return True


def batch_sql(table: str, *, by_age: bool) -> str:
    """The statement that deletes one batch of ``table``'s oldest rows:
    those from before a time (its one parameter) when ``by_age``.

    By age, the rows come in ``at, id`` order: the ``at`` index holds them
    in that order, so SQLite reads only the expired entries from it. In
    ``id`` order it would scan the whole table to find them (all of it
    when fewer than a batch have expired, the usual case), under the write
    lock. By size, ``id`` order reads just the first rows of the table.
    """
    if by_age:
        select = f"SELECT id FROM {table} WHERE at < %s ORDER BY at, id"
    else:
        select = f"SELECT id FROM {table} ORDER BY id"
    return f"DELETE FROM {table} WHERE id IN ({select} LIMIT {BATCH})"


def _delete(using: str, table: str, before: str | None = None) -> int:
    """Delete up to ``BATCH`` rows of ``table``, oldest first (only those
    from ``before``, when given), in one short transaction; return how many.

    Audit records go through the audit gate, opened and shut inside the
    same transaction.
    """
    sql = batch_sql(table, by_age=before is not None)
    with transaction.atomic(using=using):
        gate = audit.retention_gate(using) if table == AUDIT else nullcontext()
        with gate, connections[using].cursor() as cursor:
            cursor.execute(sql, [before] if before is not None else [])
            deleted = cursor.rowcount
            if deleted:
                # Deleting from an FTS5 index only adds "deleted" markers,
                # so the index grows; merging its segments (a bounded
                # amount of work, any segments) drops the deleted entries.
                cursor.execute(
                    f"INSERT INTO {table}_fts ({table}_fts, rank) VALUES ('merge', %s)",
                    [-MERGE_PAGES],
                )
            return deleted


def _vacuum_step(using: str) -> int:
    """Return up to ``VACUUM_PAGES`` free pages to the file system, in one
    statement; say how many it returned.

    ``incremental_vacuum`` frees one page per step, so its result is read
    to the end, or it would stop after the first.
    """
    with connections[using].cursor() as cursor:
        pages = min(_value(cursor, "PRAGMA freelist_count"), VACUUM_PAGES)
        if pages:
            cursor.execute(f"PRAGMA incremental_vacuum({pages})").fetchall()
        return pages


def _free_pages(using: str):
    """Return every free page to the file system, ``VACUUM_PAGES`` at a
    time. Every step that returned pages yields (deleting nothing), the
    last one too, so the pass checks its limit, renews its lease and
    pauses after each vacuum statement, never running it back to back
    with the next delete or checkpoint."""
    while True:
        returned = _vacuum_step(using)
        if not returned:
            return
        yield 0
        if returned < VACUUM_PAGES:
            return


def _vacuumed(using: str, batches):
    """``batches``' steps, each followed by returning the pages it freed."""
    for deleted in batches:
        yield deleted
        yield from _free_pages(using)


def _checkpoint(using: str) -> bool:
    """Copy the WAL into the database without holding writers up; say
    whether all of it is in.

    ``PASSIVE`` never waits and never blocks a writer, but it cannot copy
    what a reader's older snapshot still needs. Once it has copied
    everything, ``TRUNCATE`` empties the file. That one holds the write
    lock while it waits for readers, so its wait is cut to
    ``CHECKPOINT_WAIT_MS`` for that statement alone, the connection's own
    put back afterwards; if a reader is still busy it gives up, and the
    WAL is reused from its start (and cut to ``journal_size_limit``).
    """
    with connections[using].cursor() as cursor:
        busy, log, done = cursor.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        if busy or log != done:
            return False
        before = _value(cursor, "PRAGMA busy_timeout")
        cursor.execute(f"PRAGMA busy_timeout = {CHECKPOINT_WAIT_MS}")
        try:
            cursor.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
        finally:
            cursor.execute(f"PRAGMA busy_timeout = {before}")
        return True


def _trim_size(using: str) -> int | None:
    """Checkpoint, then measure the database for the size trim.

    Only the main file counts: once the WAL is all copied in, deleting
    logs cannot shrink it (checkpoints do). ``None`` while a reader keeps
    the WAL from being copied: then a batch's deletes would only grow it,
    so no logs are deleted until the next pass.
    """
    if not _checkpoint(using):
        return None
    with connections[using].cursor() as cursor:
        return sizes(cursor).main


def _by_age(using: str, table: str, before: str):
    """Delete ``table``'s rows from before ``before``, a batch per step."""
    while True:
        deleted = _delete(using, table, before)
        yield deleted
        if deleted < BATCH:
            return


def _runs_by_age(using: str, before):
    """Delete the runs that ended before ``before``, with their steps, a batch
    per step: the log of each has gone by then. A run without an end stays.

    So does, for each job, the last run with each of its results, those that
    started apart from those that didn't: how a job is doing is read from them
    (``jobs.alerts``, ``jobs.views``), and a failure doesn't end because it is
    old. They are few, as results are. Runs that end meanwhile can only make
    one of them needless, until the next pass.
    """
    from parishkit.sync.jobs.models import Run, Step

    begun = ExpressionWrapper(Q(started_at__isnull=False), BooleanField())
    lasts = Step.objects.using(using).filter(preview=False).annotate(begun=begun)
    lasts = lasts.order_by().values("module", "job", "state", "begun")
    lasts = lasts.annotate(last=Max("run"))
    kept = {each["last"] for each in lasts}
    while True:
        with transaction.atomic(using=using):
            old = Run.objects.using(using).filter(ended_at__lt=before)
            old = old.exclude(pk__in=kept)
            old = list(old.order_by("ended_at").values_list("pk", flat=True)[:RUNS])
            Run.objects.using(using).filter(pk__in=old).delete()
        yield len(old)
        if len(old) < RUNS:
            return


def _by_size(using: str, cap: int):
    """Delete the oldest logs, a batch per step, from ``EARLY`` of ``cap``
    down to ``TARGET`` of it (or until no log is left).

    Nothing is deleted when everything else already takes ``TARGET`` of
    the cap: deleting every log could not get there, so logs are kept
    (only their age removes them) and the ``non_log`` alert says why.
    """
    size = _trim_size(using)
    if size is None or size < EARLY * cap:
        return
    with connections[using].cursor() as cursor:
        non_log = _non_log_bytes(cursor)
    if non_log is None:
        # Without the measurement, deleting logs might never get under the
        # target and would empty the log for nothing: keep them.
        LOGGER.warning(
            "Log retention deleted no logs for size: it could not measure "
            "the data other than logs.",
            extra={"fields": {"cap": cap}},
        )
        return
    if non_log >= TARGET * cap:
        LOGGER.info(
            "Log retention deleted no logs for size: data other than logs "
            "alone takes %d of the %d-byte cap.",
            non_log,
            cap,
            extra={"fields": {"non_log": non_log, "cap": cap}},
        )
        return
    while size is not None and size >= TARGET * cap:
        deleted = _delete(using, LOGS)
        if not deleted:
            return
        yield deleted
        size = _trim_size(using)


@dataclass
class Pass:
    """What one pass deleted, whether it finished (not stopped early), and
    whether it left the early trigger's condition standing (``still_due``:
    the database at ``EARLY`` of its cap, or the WAL over its threshold)."""

    logs_by_age: int = 0
    audit_by_age: int = 0
    logs_by_size: int = 0
    runs_by_age: int = 0
    finished: bool = True
    still_due: bool = False


def low_disk_threshold(total: int) -> int:
    """The free space below which a disk of ``total`` bytes is low.

    A tenth of the disk, between 1 GB and 5 GB. On the smallest supported
    VM (8.7 GB) that is 1 GB, the disk budget's margin. The 5 GB ceiling
    keeps a big disk from alarming while it still has plenty of room: an
    alert people learn to ignore is worse than none.
    """
    return int(
        max(LOW_DISK_BYTES, min(LOW_DISK_FRACTION * total, LOW_DISK_CEILING_BYTES))
    )


def run_pass(using: str = "default") -> Pass | None:
    """Make one retention pass; ``None`` when another process holds the lease.

    Converts an older database first, then deletes by age and by size,
    checkpoints the WAL and records the findings (see the module
    docstring). The lease is released at the end, even on an error.
    """
    from parishkit.sync.core.models import CoreSettings

    holder = lease.holder()
    if not lease.acquire(LEASE, holder, LEASE_SECONDS, using=using):
        return None
    try:
        convert(using)
        limits = CoreSettings.objects.using(using).filter(pk=1).first()
        limits = limits or CoreSettings()
        cap = limits.log_size_cap_bytes
        result = _trim(using, holder, limits)
        _checkpoint(using)
        measured = _check(using, result, cap)
        result.still_due = (
            measured.total >= EARLY * cap or measured.wal > WAL_CHECKPOINT_BYTES
        )
        logs = result.logs_by_age + result.logs_by_size
        if logs or result.audit_by_age or result.runs_by_age:
            LOGGER.info(
                "Log retention deleted %d log records, %d audit records and %d runs.",
                logs,
                result.audit_by_age,
                result.runs_by_age,
                extra={"fields": vars(result)},
            )
        return result
    finally:
        lease.release(LEASE, holder, using=using)


def _trim(using: str, holder: str, limits) -> Pass:
    """Return free pages, then delete by age and by size, step by step,
    within the limit.

    Each step is a batch or a bounded vacuum (``_vacuumed``). After each:
    the limit check, the lease's renewal and a pause. At ``LIMIT_SECONDS``,
    or if the lease was lost, it stops and logs why; the result says it
    did not finish.
    """
    now = timezone.now()
    ops = connections[using].ops
    oldest = now - timedelta(days=min(limits.log_max_age_days, MAX_AGE_DAYS))
    logs_before = ops.adapt_datetimefield_value(oldest)
    audit_before = ops.adapt_datetimefield_value(
        now - timedelta(days=min(limits.audit_max_age_days, MAX_AGE_DAYS))
    )
    steps = (
        ("returning free pages to the file system", None, _free_pages(using)),
        (
            "deleting logs past their age",
            "logs_by_age",
            _vacuumed(using, _by_age(using, LOGS, logs_before)),
        ),
        (
            "deleting runs past the logs' age",
            "runs_by_age",
            _vacuumed(using, _runs_by_age(using, oldest)),
        ),
        (
            "deleting audit records past their age",
            "audit_by_age",
            _vacuumed(using, _by_age(using, AUDIT, audit_before)),
        ),
        (
            "deleting the oldest logs to bring the database under its size cap",
            "logs_by_size",
            _vacuumed(using, _by_size(using, limits.log_size_cap_bytes)),
        ),
    )
    result = Pass()
    started = time.monotonic()
    for what, tally, batches in steps:
        for deleted in batches:
            if tally:
                setattr(result, tally, getattr(result, tally) + deleted)
            elapsed = time.monotonic() - started
            fields = {"doing": what, "limit_seconds": LIMIT_SECONDS, "seconds": elapsed}
            if elapsed >= LIMIT_SECONDS:
                LOGGER.warning(
                    "Log retention stopped at its %.0f-second limit while %s, "
                    "after %.1f seconds; the next pass carries on.",
                    LIMIT_SECONDS,
                    what,
                    elapsed,
                    extra={"fields": fields},
                )
                result.finished = False
                return result
            if not lease.renew(LEASE, holder, LEASE_SECONDS, using=using):
                LOGGER.warning(
                    "Log retention stopped while %s, after %.1f seconds: "
                    "another process took over its lease.",
                    what,
                    elapsed,
                    extra={"fields": fields},
                )
                result.finished = False
                return result
            time.sleep(PAUSE_SECONDS)
    return result


def _non_log_bytes(cursor) -> int | None:
    """The bytes held by everything but the log table, its indexes and its
    full-text index; ``None`` where SQLite lacks the ``dbstat`` table.

    ``CROSS JOIN`` keeps ``sqlite_schema`` outside, so ``dbstat`` walks
    only the non-log tables' pages (small), never the whole file.
    """
    try:
        return _value(cursor, NON_LOG_SQL)
    except Exception:
        return None


def _check(using: str, result: Pass, cap: int) -> Sizes:
    """Measure and record this pass's findings (``logbook.health``);
    return the measured sizes.

    Whether the database is over its cap is only known after a pass that
    finished; a pass that stopped early leaves that finding as it was.
    """
    with connections[using].cursor() as cursor:
        measured = sizes(cursor)
        non_log = _non_log_bytes(cursor)
    disk = shutil.disk_usage(os.path.dirname(measured.path) or ".")
    threshold = low_disk_threshold(disk.total)
    found = {}
    if non_log is not None and non_log > cap / 4:
        found[health.NON_LOG] = {"non_log": non_log, "cap": cap}
    if result.finished and measured.total >= cap:
        found[health.OVER_CAP] = {"size": measured.total, "cap": cap}
    if disk.free < threshold:
        found[health.LOW_DISK] = {"free": disk.free, "threshold": threshold}
    unknown = () if result.finished else (health.OVER_CAP,)
    health.update(found, unknown, using=using)
    return measured


# The retention thread: one per process, started by ``start()``.
_lock = threading.Lock()
_wake = threading.Event()
_stop = threading.Event()
_thread: threading.Thread | None = None
# Until when (``_clock()``) early wakes are ignored (``wake``).
_quiet_until = 0.0
_clock = time.monotonic


def start(using: str = "default") -> threading.Thread:
    """Start the retention thread, once per process; return it.

    Called from gunicorn's ``post_worker_init``, never in the gunicorn
    master (a fork with a live thread can leave the child holding its
    locks). A second call returns the running thread.
    """
    global _thread, _stop
    with _lock:
        if _thread is None or not _thread.is_alive():
            _stop = threading.Event()
            _thread = threading.Thread(
                target=_run, args=(using, _stop), name=THREAD_NAME, daemon=True
            )
            _thread.start()
        return _thread


def wake() -> None:
    """Ask the retention thread for a pass now (the log writer's early
    trigger). Does nothing where no thread runs, or while early passes
    wait after one that could not clear the trigger (``_run``)."""
    if _clock() >= _quiet_until:
        _wake.set()


def stop(timeout: float = 5.0) -> None:
    """Stop the retention thread after its current pass (for tests)."""
    with _lock:
        thread = _thread
        _stop.set()
        _wake.set()
    if thread is not None:
        thread.join(timeout)


def _run(using: str, stopping: threading.Event) -> None:
    """The retention thread: a pass now, then one an hour or when woken.

    A pass that finished but left the early trigger's condition standing
    (non-log data near the cap, a WAL a reader keeps from emptying) quiets
    early wakes for ``EARLY_QUIET_SECONDS``: another pass a minute later
    could do no better, and each one checkpoints and measures. A pass that
    stopped at its limit does not, so the next one carries on soon.

    A failed pass is logged and the thread carries on; its database
    connection is closed after every pass, so it never holds one idle.
    """
    global _quiet_until
    while not stopping.is_set():
        try:
            result = run_pass(using)
            if result is not None:
                quiet = result.finished and result.still_due
                _quiet_until = _clock() + EARLY_QUIET_SECONDS if quiet else 0.0
        except Exception:
            LOGGER.exception("Log retention failed; it tries again within the hour.")
        finally:
            connections.close_all()
        _wake.wait(INTERVAL_SECONDS)
        _wake.clear()


def _forget_after_fork() -> None:
    """In a forked child, start afresh: the parent's thread did not come
    along, and its lock or events may have been copied mid-use."""
    global _thread, _lock, _wake, _stop, _quiet_until
    _thread = None
    _quiet_until = 0.0
    _lock = threading.Lock()
    _wake = threading.Event()
    _stop = threading.Event()


os.register_at_fork(after_in_child=_forget_after_fork)
