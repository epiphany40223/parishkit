"""One step of a run, in a process of its own (jobs spec, Child processes).

``python -m parishkit.sync.worker STEP --parent PID --pipe FD PATHS...``

``jobs.supervise`` starts it with ``command`` and ``environment``, through
``pk_cron_runner.run_job``.

It ends with its parent, reads what to do from the database, runs the job's
function with a ``Context`` (``jobs.context``) and tells its parent how that
went through the pipe (``jobs.protocol``). Its exit status is 0 only after a
``result`` that says ``succeeded``; the parent needs both.

No secret is in its arguments, which every user of the machine can read, or
in its environment: the job's own process reads each credential from the
store when the job asks for it.

Of an exception that nobody caught, Sync sends only its type and the place in
its own code, by the pipe or to standard error: its text could hold a person's
name or a secret. What a job or a library other than Python's and Django's
prints or logs itself is theirs to keep clean, but for the credentials the job
was given: those are taken out of both.
"""

import argparse
import ctypes
import errno
import io
import logging
import os
import signal
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from pathlib import Path

from parishkit.sync import runtime
from parishkit.sync.jobs.traces import where

SETTINGS = "parishkit.sync.settings.production"
# linux/prctl.h
PR_SET_PDEATHSIG = 1
# Added to the step's score, out of 1000, when the kernel looks for a process
# to end for want of memory: a step, never the portal.
OOM_SCORE = 500
OOM_FILE = Path("/proc/self/oom_score_adj")
# How long a step waits for the database's lock, in seconds. TERM is seen only
# after such a wait, and when Sync itself stops, KILL follows 5 s after TERM.
# ``ctx.state`` waits again (``context.STATE_WAIT``).
LOCK_WAIT = 3
# A printed line is passed on in pieces once it is this much longer than the
# longest credential, in bytes.
LONGEST_LINE = 64 * 1024
FAILED = 1
# As a shell reports a process that TERM ended.
STOPPED = 128 + signal.SIGTERM


class Refused(Exception):
    """The step must not run here."""


class Stopped(BaseException):
    """TERM came. Not an ``Exception``, so a job that catches those to go on
    with its next record doesn't catch this."""


# ---- What the parent starts --------------------------------------------------


def command(
    step: int, paths: runtime.Bootstrap, *, parent: int, pipe: int
) -> list[str]:
    """The arguments that start a step: its number, where Sync's files are,
    the number of the process that starts it and that of the pipe's end."""
    # -P: the directory it starts in is no place to find code.
    found = [sys.executable, "-P", "-m", "parishkit.sync.worker"]
    found += [str(step), "--parent", str(parent), "--pipe", str(pipe)]
    for key in runtime.PATH_KEYS:
        found += [option(key), str(getattr(paths, key))]
    return found


def environment() -> dict[str, str]:
    """A step's whole environment, made from nothing (PS-R-002)."""
    return {
        "DJANGO_SETTINGS_MODULE": SETTINGS,
        "LANG": "C.UTF-8",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
        # What it prints is seen even if it is killed.
        "PYTHONUNBUFFERED": "1",
    }


def option(key: str) -> str:
    """A bootstrap path's option, spelled as ``parishkit-sync`` spells it."""
    return "--" + key.replace("_", "-")


def parse(argv: Sequence[str]) -> argparse.Namespace:
    """Read ``command``'s arguments."""
    parser = argparse.ArgumentParser(prog="parishkit.sync.worker", allow_abbrev=False)
    parser.add_argument("step", type=int)
    parser.add_argument("--parent", type=int, required=True)
    parser.add_argument("--pipe", type=int, required=True)
    for key in runtime.PATH_KEYS:
        parser.add_argument(option(key), dest=key, type=Path, required=True)
    return parser.parse_args(argv)


def bootstrap(options: argparse.Namespace) -> runtime.Bootstrap:
    """Sync's paths, from the arguments alone. A step serves no requests, so
    it needs no host names, proxies or address."""
    return runtime.Bootstrap(
        **{key: getattr(options, key) for key in runtime.PATH_KEYS},
        keyring_host_dir=str(options.keyring_dir),
        allowed_hosts=(),
        trusted_proxies=(),
        bind="",
    )


# ---- Before Django -----------------------------------------------------------


def die_with(parent: int) -> None:
    """See that this process ends when the one that started it does
    (``PR_SET_PDEATHSIG``), or refuse to run.

    The order matters, as the parent can end at any moment:

    1. First the kernel is asked for SIGKILL at the parent's end. A parent
       that ends after this takes the step along.
    2. Then the parent's number is compared. A parent that ended before (1)
       sends nothing, ever, but the step has another parent by now, so the
       numbers differ and the step exits.

    Compared first, a parent that ended between the two would be missed.

    The kernel's "parent" is the thread that started this process, and the
    number is its whole process's. So a thread that ended before (1) is not
    seen here: the thread that starts a step stays until it has ended.
    """
    if sys.platform != "linux":
        raise Refused("Sync runs jobs only on Linux")
    libc = ctypes.CDLL(None, use_errno=True)
    zero = ctypes.c_ulong(0)
    if libc.prctl(PR_SET_PDEATHSIG, ctypes.c_ulong(signal.SIGKILL), zero, zero, zero):
        raise Refused(f"no death signal: {os.strerror(ctypes.get_errno())}")
    # An orphan's new parent is often process 1, so that proves nothing.
    if parent <= 1 or os.getppid() != parent:
        raise Refused("the process that started this step has ended")


def volunteer_for_oom() -> None:
    """Have the kernel end this process before the portal when memory runs
    out. A step that may not say so still runs."""
    try:
        score = min(int(OOM_FILE.read_text()) + OOM_SCORE, 1000)
        OOM_FILE.write_text(str(score))
    except (OSError, ValueError) as error:
        print(f"worker: oom_score_adj: {type(error).__name__}", file=sys.stderr)


def say(kind: type[BaseException], error: BaseException | None) -> None:
    """Write an unexpected exception's type and place to standard error."""
    with suppress(Exception):
        place = where(error) if error is not None else ""
        print(f"worker: {kind.__name__} at [{place}]", file=sys.stderr)


def quiet() -> None:
    """Replace Python's own reports of an exception that nothing caught, here,
    in a thread or in a callback, as they print its text."""
    sys.excepthook = lambda kind, error, trace: say(kind, error)
    threading.excepthook = lambda args: say(args.exc_type, args.exc_value)
    sys.unraisablehook = lambda args: say(args.exc_type, args.exc_value)


class Term:
    """Raises ``Stopped`` in the main thread at the first TERM, so the job's
    ``finally`` blocks run. A later one is not raised again, as it would cut
    those short; the supervisor's KILL ends ones that take too long.

    Python discards an exception raised in some places, such as a callback or
    a ``__del__``, and a job may catch it and go on. So ``check``, which each
    use of ``ctx`` calls, raises it again unless it is being handled."""

    def __init__(self):
        self.came = False

    def __call__(self, signum, frame) -> None:
        """The signal handler."""
        if not self.came:
            self.came = True
            raise Stopped

    def check(self) -> None:
        """Refuse a use of ``ctx`` by another thread, or after a stop but for
        the job's clean-up."""
        if threading.current_thread() is not threading.main_thread():
            raise RuntimeError("Only the job's main thread may use ctx.")
        if not self.came:
            return
        # In a ``finally`` or an ``except`` block, what it handles. An error
        # of the clean-up's own has the stop as its context.
        error, seen = sys.exception(), set()
        while error is not None and id(error) not in seen:
            if isinstance(error, Stopped):
                return
            seen.add(id(error))
            error = error.__context__
        raise Stopped


class Pipe:
    """The pipe's end that the events go to, a whole line at a time."""

    def __init__(self, number: int):
        # Never a standard stream: what a job prints is no event.
        if number <= 2:
            raise Refused("the pipe has a standard stream's number")
        try:
            # Nothing a job's library might start may hold it open.
            os.set_inheritable(number, False)
        except OSError:
            raise Refused("the pipe isn't open") from None
        self._number = number
        # A ``__del__`` that logs can call ``write`` in the middle of a write.
        self._lock = threading.RLock()
        self._lines: list[bytes] = []
        self._writing = False
        self._cut = False

    def write(self, line: bytes) -> None:
        """Write one line, waiting for a slow reader. TERM can interrupt it
        anywhere, so a line after one that was cut starts on its own. One that
        comes in the middle of another is written after it."""
        with self._lock:
            self._lines.append(line)
            if self._writing:
                return
            self._writing = True
            try:
                while self._lines:
                    line = self._lines.pop(0)
                    left = memoryview(b"\n" + line if self._cut else line)
                    self._cut = True
                    while left:
                        left = left[os.write(self._number, left) :]
                    self._cut = False
            finally:
                self._writing = False


# ---- The step ----------------------------------------------------------------


def run(number: int, pipe: Pipe, term: Term) -> int:
    """Run step ``number`` and send its result; return the exit status."""
    from parishkit.sync.jobs.context import Outbox
    from parishkit.sync.jobs.protocol import FAILED as SAYS_FAILED
    from parishkit.sync.jobs.protocol import SUCCEEDED, Result

    outbox = Outbox(pipe.write, term.check)
    status, summary, reason, place = SAYS_FAILED, "", "", ""
    crashed = False
    with logging_to(outbox), printing_to(outbox):
        try:
            try:
                summary = perform(number, outbox)
                status = SUCCEEDED
            # Whatever it is: ``sys.exit``, a cancelled task, a group.
            except BaseException as error:
                failures = reported(error)
                if failures:
                    reason = " ".join(dict.fromkeys(each.reason for each in failures))
                    if cause := failures[0].__cause__:
                        place = where(cause)
                else:
                    reason = f"The job stopped with an error ({type(error).__name__})."
                    place, crashed = where(error), True
            if term.came:
                # Also when the job caught ``Stopped``, or ended meanwhile.
                raise Stopped
            outbox.flush()
            outbox.send(
                Result,
                status=status,
                summary=summary,
                reason=reason,
                where=place,
                crashed=crashed,
            )
        except Stopped:
            # The run's page shows how far it came.
            outbox.flush()
            raise
    return 0 if status == SUCCEEDED else FAILED


def reported(error: BaseException) -> list:
    """The ``StepFailed``s that ``error`` is, or a group of nothing else, as a
    job's task group makes of one; else nothing."""
    from parishkit.sync.jobs.context import StepFailed

    if isinstance(error, StepFailed):
        return [error]
    if not isinstance(error, BaseExceptionGroup):
        return []
    inside = [reported(each) for each in error.exceptions]
    return sum(inside, []) if all(inside) else []


@contextmanager
def own_work() -> Iterator[None]:
    """What Sync does in the step for itself, before and after the job. Its
    trouble there is no crash of the job's, so it is said as a failure."""
    from parishkit.sync.jobs.context import StepFailed

    try:
        yield
    except Exception as error:
        raise StepFailed(trouble(error)) from error


def trouble(error: Exception) -> str:
    """Why Sync's own work failed, in plain words."""
    from django.db import DatabaseError

    if isinstance(error, DatabaseError):
        code = getattr(error.__cause__, "sqlite_errorcode", 0) & 0xFF
        if code == sqlite3.SQLITE_BUSY:
            return "Sync's database was busy for too long."
        if code != sqlite3.SQLITE_FULL:
            return "Sync can't use its database."
    elif not isinstance(error, OSError):
        return f"Sync itself failed ({type(error).__name__}), not the job."
    elif error.errno not in (errno.ENOSPC, errno.EDQUOT):
        return f"Sync can't use its files: {error.strerror or type(error).__name__}."
    return "The server's disk is full."


def perform(number: int, outbox) -> str:
    """Run the function of step ``number``'s job and return its summary."""
    from django.utils.module_loading import import_string

    from parishkit.sync.jobs import catalog
    from parishkit.sync.jobs.context import StepFailed, context_for
    from parishkit.sync.jobs.missing import reported
    from parishkit.sync.jobs.models import State, Step

    with own_work():
        # The scheduler writes the row before it starts the process.
        running = Step.objects.filter(state=State.RUNNING, stuck=False)
        step = running.filter(pk=number).first()
        if step is None:
            raise StepFailed("There is no such step to run.")
        context = context_for(step, outbox)
        job = catalog.declared(step.module, step.job)
    if job is None:
        raise StepFailed("This job is no longer part of Sync.")
    # Before anything is published: a step that lacked something has failed.
    with reported(step.module, context.config, context.preview_record):
        summary = import_string(job.run)(context)
    if not (summary is None or isinstance(summary, str)):
        raise TypeError("a job returns its summary, or nothing")
    with own_work():
        context.datasets.publish()
    return summary or ""


@contextmanager
def logging_to(outbox) -> Iterator[None]:
    """Send every log record to the supervisor, which alone writes the log
    table, in place of Django's ``LOGGING`` handlers."""
    from django.conf import settings

    from parishkit.sync.jobs.context import EventHandler

    root = logging.getLogger()
    loggers = [root, *map(logging.getLogger, settings.LOGGING["loggers"])]
    before = [logger.handlers[:] for logger in loggers]
    for logger in loggers:
        logger.handlers[:] = []
    root.addHandler(EventHandler(outbox))
    try:
        yield
    finally:
        for logger, handlers in zip(loggers, before, strict=True):
            logger.handlers[:] = handlers


class Cleaned(io.RawIOBase):
    """Takes what a job prints and passes it on without the credentials it was
    given. It works on whole lines, as one may be printed in pieces, and cuts a
    very long one only where no credential can be (``Outbox.cut``)."""

    def __init__(self, stream, outbox):
        self._stream = stream
        self._outbox = outbox
        self._line = bytearray()
        # A ``__del__`` that prints can come in the middle of a write.
        self._lock = threading.RLock()

    def writable(self) -> bool:
        """It is for writing."""
        return True

    def fileno(self) -> int:
        """The stream's own, which a library may ask for."""
        return self._stream.fileno()

    def isatty(self) -> bool:
        """Never a terminal."""
        return False

    def write(self, data) -> int:
        """Pass on the lines that ``data`` completes, and the start of one that
        gets too long."""
        data = bytes(data)
        with self._lock:
            self._line += data
            self._pass_first(self._line.rfind(b"\n") + 1)
            if len(self._line) > LONGEST_LINE:
                self._pass_first(self._outbox.cut(bytes(self._line), LONGEST_LINE))
        return len(data)

    def finish(self) -> None:
        """Pass on a last line without an end."""
        with self._lock:
            self._pass_first(len(self._line))

    def _pass_first(self, size: int) -> None:
        """Write so much of what is kept to the stream itself, at once."""
        if size:
            data = bytes(self._line[:size])
            del self._line[:size]
            self._stream.write(self._outbox.clean(data.decode("utf-8", "replace")))
            self._stream.flush()


@contextmanager
def printing_to(outbox) -> Iterator[None]:
    """Take the job's credentials out of what it prints, as out of its events.

    This covers Python's ``sys.stdout`` and ``sys.stderr``. What another program
    or a library in C writes to the process's output goes past it, and so does
    what is written to either stream as it was before, such as
    ``sys.__stdout__``.
    """
    before = sys.stdout, sys.stderr
    cleaned = [Cleaned(stream, outbox) for stream in before]
    sys.stdout, sys.stderr = (
        io.TextIOWrapper(each, "utf-8", "backslashreplace", "", write_through=True)
        for each in cleaned
    )
    try:
        yield
    finally:
        sys.stdout, sys.stderr = before
        for each in cleaned:
            each.finish()


def start_django(paths: runtime.Bootstrap) -> None:
    """Load Sync, with the files the arguments name."""
    import django

    runtime.install(paths)
    django.setup()
    shorten_lock_wait()


def shorten_lock_wait() -> None:
    """Have each connection made from now on wait ``LOCK_WAIT`` at most."""
    from django.db import connection

    connection.settings_dict["OPTIONS"]["timeout"] = LOCK_WAIT


def main(
    argv: Sequence[str] | None = None, *, bind: Callable[[int], None] = die_with
) -> int:
    """Run one step; return the process's exit status.

    ``bind`` is for tests alone, which can't run a step off Linux otherwise:
    no argument or variable reaches it, and a test shows that nothing in
    Sync passes it.
    """
    options = parse(sys.argv[1:] if argv is None else argv)
    term = Term()
    try:
        bind(options.parent)
        volunteer_for_oom()
        pipe = Pipe(options.pipe)
        signal.signal(signal.SIGTERM, term)
        start_django(bootstrap(options))
        return run(options.step, pipe, term)
    except Refused as refusal:
        print(f"worker: {refusal}", file=sys.stderr)
        return FAILED
    except Stopped:
        return STOPPED
    except BaseException as error:
        say(type(error), error)
        return FAILED


if __name__ == "__main__":
    quiet()
    sys.exit(main())
