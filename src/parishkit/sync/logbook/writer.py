"""The log writer: a bounded queue drained by one thread into the log table.

A Django connection holds SQLite's write lock for its whole ``atomic()``
block, so writing a log record from the logging call itself would either
join the caller's transaction (and vanish with its rollback) or, on a
second connection in the same thread, wait on its own lock. So
``SyncLogHandler`` only queues a row, and one writer thread per process
drains the queue in batches, each in its own short ``IMMEDIATE``
transaction on its own ``sqlite3`` connection to the same file, with the
same pragmas and busy timeout as Django's.

The queue is only a buffer: what is not yet written when the process stops
is lost, which is why audit records never come this way (see
``parishkit.sync.audit``). ``flush()`` waits for what is queued; it runs at
exit and after every host command. A full queue drops records and counts
them, and the count is written as a record of its own once the queue
drains. A failed write goes to stderr, never into logging (no recursion)
and never into the caller.

One bad record must not cost its neighbours. ``make_row`` makes every row
storable (see ``storable``), and if a batch still fails on its rows, its
rows are written again one at a time, so only the bad one is lost.

Tests use an in-memory database, which no second connection can see. There
the writer has no thread and no connection of its own: rows wait in the
queue until ``flush()``, which writes them through Django's connection in
the calling thread, inside the test's transaction, where the test can read
them. The queueing, batching, dropping and row format are the same code;
the thread and its connection are tested against a temporary database
file. The gunicorn master uses the same thread-less writer (see
``without_thread``).
"""

import atexit
import json
import math
import os
import queue
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime

TABLE = "sync_logs_logrecord"
COLUMNS = (
    "at",
    "level",
    "logger",
    "module",
    "job",
    "run",
    "step",
    "source",
    "message",
    "fields",
)
THREAD_NAME = "sync-log-writer"
# The writer's own logger. It never logs (failures go to stderr), and the
# handler skips it anyway, so a future log call here could not recurse.
LOGGER_NAME = "parishkit.sync.logbook.writer"
QUEUE_SIZE = 10_000
BATCH = 500
FLUSH_SECONDS = 10.0
EXIT_FLUSH_SECONDS = 5.0
WARNING = 30
# How often, at most, the writer thread checks whether the database nears
# its size cap (``_watch_size``).
SIZE_CHECK_SECONDS = 60.0


def insert_sql(mark: str) -> str:
    """The INSERT for one row, with ``mark`` as the parameter placeholder."""
    marks = ", ".join([mark] * len(COLUMNS))
    return f"INSERT INTO {TABLE} ({', '.join(COLUMNS)}) VALUES ({marks})"


# JSON's own words for the floats it cannot write: SQLite's json_valid
# (the JSONField's CHECK) refuses the bare NaN and Infinity that
# json.dumps writes by default.
NON_FINITE = {math.inf: "Infinity", -math.inf: "-Infinity"}


def storable(value):
    """``value`` (JSON-ready) with nothing that would make its row fail.

    A non-finite float becomes a string (``"NaN"``, ``"Infinity"``), and a
    string holding a lone surrogate (a ``surrogateescape``-decoded file
    name, say), which cannot be encoded as UTF-8, gets it as a ``\\udcxx``
    escape. Dict keys too, at any depth.
    """
    if isinstance(value, float) and not math.isfinite(value):
        return "NaN" if math.isnan(value) else NON_FINITE[value]
    if isinstance(value, str):
        return value.encode("utf-8", "backslashreplace").decode("utf-8")
    if isinstance(value, dict):
        return {storable(key): storable(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [storable(item) for item in value]
    return value


def make_row(
    *,
    at: float,
    level: int,
    logger: str,
    message: str,
    fields,
    module: str = "",
    job: str = "",
    run: str = "",
    step: str = "",
    source: str = "web",
) -> tuple:
    """One row for ``insert_sql``, in ``COLUMNS`` order.

    ``at`` is a POSIX timestamp, stored as UTC text the way Django stores a
    ``DateTimeField`` on SQLite. ``fields`` must already be JSON-ready and
    redacted. Every text column and the fields go through ``storable``, so
    this one record cannot fail its batch; anything still not JSON raises
    here, in the logging call's handler, for this record alone. Non-ASCII
    text stays as itself, so the full-text index finds names as people
    type them.
    """
    when = datetime.fromtimestamp(at, UTC).strftime("%Y-%m-%d %H:%M:%S.%f")
    text = json.dumps(storable(fields), ensure_ascii=False, allow_nan=False)
    texts = [storable(t) for t in (logger, module, job, run, step, source, message)]
    return (when, level, *texts, text)


class LogWriter:
    """A bounded queue of rows and what drains it into the log table.

    With a ``database`` (a SQLite file name or ``file:`` URI) a daemon
    thread drains the queue on its own connection; with ``None`` rows wait
    for ``flush()``, which writes them through Django's connection (tests'
    in-memory database; see the module docstring).
    """

    def __init__(
        self,
        database: str | None,
        *,
        init_command: str = "",
        timeout: float = 20.0,
        maxsize: int = QUEUE_SIZE,
        batch: int = BATCH,
    ) -> None:
        """Make the queue and, with a database, start the writer thread."""
        self.database = database
        self.init_command = init_command
        self.timeout = timeout
        self.batch = batch
        self.queue: queue.Queue = queue.Queue(maxsize)
        self.dropped = 0
        self._dropped_lock = threading.Lock()
        self._next_size_check = 0.0
        self.thread: threading.Thread | None = None
        if database is not None:
            self.thread = threading.Thread(
                target=self._run, name=THREAD_NAME, daemon=True
            )
            self.thread.start()

    def put(self, row: tuple) -> None:
        """Queue ``row`` without waiting; a full queue drops it and counts it."""
        try:
            self.queue.put_nowait(row)
        except queue.Full:
            with self._dropped_lock:
                self.dropped += 1

    def flush(self, timeout: float = FLUSH_SECONDS) -> bool:
        """Write what was queued before this call; return whether it was.

        Waits at most about ``timeout`` seconds. Never call it inside an
        ``atomic()`` block on the same database: the writer would wait for
        that block's write lock.
        """
        if self.thread is None:
            while True:
                rows = self._take()
                self._write(rows, django=True)
                if len(rows) < self.batch:
                    return True
        done = threading.Event()
        try:
            self.queue.put(done, timeout=timeout)
        except queue.Full:
            return False
        return done.wait(timeout)

    def _take(self, first=None) -> list:
        """Up to ``batch`` items from the queue (after ``first``), without waiting."""
        items = [] if first is None else [first]
        while len(items) < self.batch:
            try:
                items.append(self.queue.get_nowait())
            except queue.Empty:
                break
        return items

    def _run(self) -> None:
        """The writer thread: write each batch, then wake any flush waiting."""
        while True:
            items = self._take(self.queue.get())
            self._write([item for item in items if isinstance(item, tuple)])
            for item in items:
                if isinstance(item, threading.Event):
                    item.set()
            self._watch_size()

    def _watch_size(self) -> None:
        """Retention's early trigger: at most every ``SIZE_CHECK_SECONDS``,
        wake the retention thread if the database nears its size cap.

        Only the check runs here (a couple of pragmas and a ``stat``, see
        ``retention.early_pass_due``), never a pass: that is the retention
        thread's. A failed check is reported on stderr, like a failed write.
        """
        now = time.monotonic()
        if now < self._next_size_check:
            return
        self._next_size_check = now + SIZE_CHECK_SECONDS
        from . import retention

        try:
            connection = sqlite3.connect(self.database, uri=True, timeout=self.timeout)
            try:
                due = retention.early_pass_due(connection)
            finally:
                connection.close()
        except Exception as error:
            print(
                f"parishkit-sync: could not check the database size: {error}",
                file=sys.stderr,
            )
            return
        if due:
            retention.wake()

    def _write(self, rows: list[tuple], *, django: bool = False) -> None:
        """Insert ``rows`` (plus the dropped count, if any) in one transaction.

        If that fails on the rows themselves, each row is tried again in
        its own transaction, so a bad row loses only itself. Every loss is
        reported on stderr: a log write must never raise into anyone, nor
        log (which could recurse).
        """
        with self._dropped_lock:
            dropped, self.dropped = self.dropped, 0
        if dropped:
            rows = rows + [self._dropped_row(dropped)]
        if not rows:
            return
        try:
            with self._django() if django else self._connection() as insert:
                try:
                    insert(rows)
                except Exception as error:
                    if len(rows) == 1 or not about_rows(error):
                        raise
                    lost = 0
                    for row in rows:
                        try:
                            insert([row])
                        except Exception as row_error:
                            lost, last = lost + 1, row_error
                    if lost:
                        report(lost, last)
        except Exception as error:
            report(len(rows), error)

    @contextmanager
    def _django(self) -> Iterator:
        """Yield an insert that writes rows through Django's connection.

        Each call is its own ``atomic()`` (a savepoint inside a test's
        transaction), so a failed batch leaves none of its rows behind.
        """
        from django.db import connection, transaction

        def insert(rows: list[tuple]) -> None:
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.executemany(insert_sql("%s"), rows)

        yield insert

    @contextmanager
    def _connection(self) -> Iterator:
        """Yield an insert on a fresh connection, one short transaction a call.

        A connection per batch costs little at this rate, never outlives a
        fork (gunicorn's worker is forked from the process that loaded
        Django), and needs no recovery after an error.
        """
        connection = sqlite3.connect(
            self.database, uri=True, timeout=self.timeout, isolation_level=None
        )

        def insert(rows: list[tuple]) -> None:
            connection.execute("BEGIN IMMEDIATE")
            try:
                connection.executemany(insert_sql("?"), rows)
                connection.execute("COMMIT")
            except BaseException:
                # executemany keeps the rows before a failing one: undo them.
                connection.execute("ROLLBACK")
                raise

        try:
            if self.init_command:
                connection.executescript(self.init_command)
            yield insert
        finally:
            connection.close()

    @staticmethod
    def _dropped_row(count: int) -> tuple:
        """The record that says how many records a full queue dropped."""
        return make_row(
            at=datetime.now(UTC).timestamp(),
            level=WARNING,
            logger=LOGGER_NAME,
            message=f"{count} log records were dropped: the log queue was full.",
            fields={"dropped": count},
        )


def about_rows(error: Exception) -> bool:
    """Whether a failed insert failed on its rows (a constraint, a value
    that cannot be encoded), so trying them one at a time can save the
    rest; not when the database itself failed (locked, full, read-only),
    where each row would only fail again, after its own busy timeout.
    Django's database errors carry SQLite's as their cause."""
    cause = error.__cause__ if error.__cause__ is not None else error
    return not isinstance(cause, sqlite3.OperationalError)


def report(count: int, error: Exception) -> None:
    """Say on stderr that ``count`` log records were lost, and why."""
    print(
        f"parishkit-sync: {count} log record(s) could not be written: {error}",
        file=sys.stderr,
    )


# One writer per process, made on first use.
_writer: LogWriter | None = None
_lock = threading.Lock()


def writer() -> LogWriter:
    """This process's writer, made for Django's default database on first use."""
    global _writer
    with _lock:
        if _writer is None:
            from django.db import connections

            _writer = for_database(connections["default"])
        return _writer


def for_database(database) -> LogWriter:
    """A writer for the Django connection ``database``.

    It opens the same file (Django's ``NAME``, a ``file:`` URI) with the
    same ``init_command`` pragmas and busy timeout, on a thread of its own;
    an in-memory database (the tests') gets the thread-less writer.
    """
    if database.is_in_memory_db():
        return LogWriter(None)
    settings = database.settings_dict
    options = settings.get("OPTIONS", {})
    return LogWriter(
        settings["NAME"],
        init_command=options.get("init_command", ""),
        timeout=options.get("timeout", 5),
    )


def without_thread() -> None:
    """Never start the writer thread in this process: the gunicorn master.

    The master forks the worker (and forks it again if it dies). Forking
    while another thread runs can leave the child holding a lock that
    thread held (SQLite's, the allocator's), and Python warns of it. So
    ``serve`` calls this before anything logs: the master's records (from
    ``prepare_modules``) wait in the queue until ``flush()`` writes them
    through Django's connection, which ``prepare_modules`` does before it
    closes the connections. The forked worker forgets this writer (see
    ``_forget_after_fork``) and starts a thread of its own.
    """
    global _writer
    with _lock:
        _writer = LogWriter(None)


def flush(timeout: float = FLUSH_SECONDS) -> bool:
    """Write what this process has queued so far; return whether it was.

    Host commands call it before they exit; it also runs at exit.
    """
    current = _writer
    return True if current is None else current.flush(timeout)


def _flush_at_exit() -> None:
    """At interpreter exit, give the writer thread a moment to finish."""
    current = _writer
    if current is not None and current.thread is not None:
        current.flush(EXIT_FLUSH_SECONDS)


def _forget_after_fork() -> None:
    """In a forked child, start afresh: the parent's thread did not come
    along, and its queue or lock may have been copied mid-use."""
    global _writer, _lock
    _writer = None
    _lock = threading.Lock()


atexit.register(_flush_at_exit)
os.register_at_fork(after_in_child=_forget_after_fork)
