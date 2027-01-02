"""One step's thread: it starts the step's process, watches it, stops it when
it must, and says how it ended (jobs spec, Supervision).

The scheduler (``loop``) makes one ``StepThread`` for each step it starts. They
share only memory. The scheduler leaves a request
(``cancel``, ``drain``) and reads ``live`` and, once it is there, ``outcome``.

This thread never uses the database, which could be locked for longer than a
stop may take. Nor does it signal anything itself: ``run_job`` starts, stops
and reaps the step, all on this thread, as only the one that started a process
may stop it (PS-R-006, PS-R-009).
"""

import logging
import os
import signal
import sys
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path

from parishkit.pk_cron_runner import (
    STOP_ERROR,
    STOP_LEFTOVERS,
    STOP_OUTPUT,
    STOP_TIMEOUT,
    JobConfig,
    JobResult,
    Stop,
    StopRecord,
    run_job,
)
from parishkit.sync import logbook, runtime, worker

from .models import State
from .protocol import (
    FAILED,
    SUCCEEDED,
    Change,
    Counts,
    Event,
    Heartbeat,
    Log,
    Progress,
    Reader,
)
from .queue import LEFT_BEHIND
from .traces import where

LOGGER = logging.getLogger(__name__)

# Seconds between TERM and KILL: as a rule, and once Sync itself is stopping.
GRACE = 30.0
SHUTDOWN_GRACE = 5.0
# Seconds for the group to end after KILL.
REAP_LIMIT = 5.0
# A step that prints more than this, in bytes, is stopped.
OUTPUT_LIMIT = 4 * 1024 * 1024
# How much of each printed stream goes to the log, in characters from its end.
PRINTED = 8000
# The most that is read from the progress pipe at a time, which is more than
# a pipe holds, so one look takes all that an ended step has sent.
LOOK = 256 * 1024
# Seconds between two looks at the step's memory and processor time.
SAMPLE_EVERY = 1.0
# What shows that a step is getting somewhere, for the stall timeout. Not its
# log messages: a library can log "trying again" for as long as a call hangs.
SIGNS = (Progress, Counts, Heartbeat, Change)
# Why a step is stuck that something else has reaped. It can't happen, as long
# as nothing in the portal waits for children that aren't its own.
TAKEN = (
    "Something else in Sync took its exit status, so Sync can't tell whether all "
    "of it has ended."
)
# Seconds for the last words of a worker that has to end.
LAST_WORDS = 2.0


@dataclass(frozen=True)
class Order:
    """What to run. Plain values: a model's could query the database."""

    step: int
    run: int
    module: str
    job: str
    preview: bool
    # Seconds.
    timeout: int
    stall_timeout: int
    paths: runtime.Bootstrap


@dataclass(frozen=True)
class Live:
    """How a running step is doing, for its run's page."""

    progress: Progress | None = None
    counts: Counts | None = None
    # Bytes now, and the most so far.
    memory: int | None = None
    peak: int | None = None
    # The share of one processor it used lately: 1.0 is all of it.
    cpu: float | None = None


@dataclass(frozen=True)
class Outcome:
    """How a step ended.

    ``stuck`` when nobody can say that all of it has: ``state`` is then why
    it was being stopped, for ``queue.stick``. ``where`` is for the log alone.
    ``crashed`` is for ``queue.finish``; a stuck step counts as one anyway.
    """

    state: State
    live: Live
    reason: str = ""
    summary: str = ""
    where: str = ""
    stuck: bool = False
    crashed: bool = False
    # False when no process ever ran.
    started: bool = True
    # A Preview's list, and how many more there were.
    changes: tuple[Change, ...] = ()
    changes_dropped: int = 0


@dataclass(frozen=True)
class Wish:
    """A reason to stop the step, and the grace it leaves."""

    state: State
    reason: str
    grace: float
    # The limit that was passed, if it is one, in seconds.
    limit: float | None = None


class StepThread:
    """Runs one step, from before its start until it has ended.

    ``alive`` says whether Sync's web worker goes on; it is asked about four
    times a second. ``ended`` is set once ``outcome`` is there. The last four
    arguments are for tests.
    """

    def __init__(
        self,
        order: Order,
        *,
        alive: Callable[[], bool],
        ended: threading.Event,
        runner: Callable[..., JobResult] = run_job,
        clock: Callable[[], float] = time.monotonic,
        proc: Path = Path("/proc"),
        give_up: Callable[[str], None] | None = None,
    ):
        # Held, not inherited from: ``Thread`` has private names of its own. A
        # daemon, so that it can't hold up the end of the process.
        self.thread = threading.Thread(
            target=self.run, name=f"sync-step-{order.step}", daemon=True
        )
        self.order = order
        self.live = Live()
        self.outcome: Outcome | None = None
        self._alive = alive
        self._ended = ended
        self._runner = runner
        self._clock = clock
        self._proc = proc
        self._give_up = give_up or end_worker
        self._cancelled = False
        self._drained: timedelta | None = None
        self._pipe: _Pipe | None = None
        self._reader = Reader(lambda problem: LOGGER.warning("%s", problem))
        self._changes: list[Change] = []
        self._dropped = 0
        self._pid: int | None = None
        # When it last showed a sign of life.
        self._sign = 0.0
        # When it was last measured, and the processor time it had used.
        self._measured: tuple[float, float | None] | None = None
        # The first stop that ``_watch`` asked for.
        self._wish: Wish | None = None

    # ---- For the scheduler's thread ------------------------------------------

    def start(self) -> None:
        """Start the thread. If this raises, nothing was started."""
        self.thread.start()

    def cancel(self) -> None:
        """Ask for the step to be stopped for a person. Also before it has
        started, and as often as one likes."""
        self._cancelled = True

    def drain(self, limit: timedelta) -> None:
        """Ask for the step to be stopped for an update, which has waited for
        ``limit``."""
        self._drained = limit

    # ---- The thread ----------------------------------------------------------

    def run(self) -> None:
        """Run the step and share its outcome. If not even that is possible,
        end the web worker: the job would stay locked for ever."""
        order = self.order
        try:
            with logbook.context(
                module=order.module,
                job=order.job,
                run=order.run,
                step=order.step,
                source="job",
            ):
                self.outcome = self._supervise()
            self._ended.set()
        except BaseException as error:
            # Without memory even the words can fail, and it must end all the same.
            try:
                why = f"step {order.step} can't be recorded: {describe(error)}"
            except BaseException:
                why = "a step can't be recorded"
            self._give_up(why)

    def _supervise(self) -> Outcome:
        """Run the step and say how it ended, whatever goes wrong here."""
        finished = True
        try:
            if wishes := self._wishes():
                return self._end(wishes[0].state, wishes[0].reason)
            self._pipe = _Pipe()
            try:
                result = self._run_job()
                finished = result.finished
                self._read()
                self._reader.close()
            finally:
                self._pipe.close()
            self._log(result)
            state, reason, crashed = self._judge(result)
            return self._end(state, reason, stuck=not finished, crashed=crashed)
        except BaseException as error:
            # ``run_job`` has stopped the step before it raised, and says so.
            finished = finished and getattr(error, "job_finished", True)
            LOGGER.error("The step's supervision failed: %s", describe(error))
            return self._end(
                State.FAILED,
                "Sync had a problem of its own, not in the job.",
                stuck=not finished,
                place=where(error),
            )

    def _run_job(self) -> JobResult:
        """Start the step and wait until it has ended."""
        order = self.order
        return self._runner(
            JobConfig(
                f"{order.module} {order.job}",
                worker.command(
                    order.step, order.paths, parent=os.getpid(), pipe=self._pipe.into
                ),
                timeout=order.timeout,
            ),
            base_env=worker.environment(),
            on_start=self._on_start,
            watch=self._watch,
            on_stop=self._record,
            stop_grace=GRACE,
            reap_limit=REAP_LIMIT,
            pass_fds=(self._pipe.into,),
            output_limit=OUTPUT_LIMIT,
            stop_leftovers=True,
        )

    def _on_start(self, pid: int) -> None:
        """The step runs."""
        self._pid = pid
        self._sign = self._clock()
        self._pipe.close_into()

    # ---- While it runs -------------------------------------------------------

    def _watch(self) -> Stop | None:
        """One look at the step, and a stop if there is a reason for one.

        It reads before it judges, so a step isn't called stalled because this
        thread was late. Of several reasons the first counts, with the shortest
        grace of all.
        """
        self._read()
        self._measure()
        wishes = self._wishes()
        if not wishes:
            return None
        if self._wish is None:
            self._wish = wishes[0]
        return Stop(wishes[0].state.value, min(wish.grace for wish in wishes))

    def _wishes(self) -> list[Wish]:
        """Every reason to stop now, what a person asked for first."""
        found = []
        if self._cancelled:
            found.append(Wish(State.CANCELLED, "It was cancelled.", GRACE))
        limit = self.order.stall_timeout
        if self._pid is not None and self._clock() - self._sign >= limit:
            reason = f"It showed no progress for {lasting(limit)}"
            reason += ", after it had reported its end." if self._reader.result else "."
            found.append(Wish(State.STALLED, reason, GRACE, limit))
        if self._drained is not None:
            limit = self._drained.total_seconds()
            reason = f"An update waited {lasting(limit)} for it, then stopped it."
            found.append(Wish(State.INTERRUPTED, reason, GRACE, limit))
        if not self._alive():
            found.append(Wish(State.INTERRUPTED, "Sync was stopped.", SHUTDOWN_GRACE))
        return found

    def _read(self) -> None:
        """Take in what the step has sent, without waiting for more."""
        for event in self._reader.feed(self._pipe.read(LOOK)):
            if isinstance(event, SIGNS):
                self._sign = self._clock()
            self._take(event)
        # A change past the limit isn't kept, but is a sign of life too.
        dropped = self._reader.dropped[Change]
        if dropped != self._dropped:
            self._dropped, self._sign = dropped, self._clock()

    def _take(self, event: Event) -> None:
        """Keep or pass on one event. The reader keeps the result."""
        match event:
            case Progress():
                self.live = replace(self.live, progress=event)
            case Counts():
                self.live = replace(self.live, counts=event)
            case Log():
                LOGGER.log(event.level, "%s", event.msg, extra={"fields": event.fields})
            # Nothing but a Preview may send one: it names people.
            case Change() if self.order.preview:
                self._changes.append(event)

    def _measure(self) -> None:
        """Note the step's memory and processor time, now and then. Its number
        is still its own, as ``run_job`` asks only before it has reaped it."""
        now = self._clock()
        before = self._measured
        if before is not None and now - before[0] < SAMPLE_EVERY:
            return
        memory, peak, used = measure(self._proc / str(self._pid))
        self._measured = (now, used)
        cpu = None
        if before is not None and used is not None and before[1] is not None:
            cpu = max(0.0, used - before[1]) / (now - before[0])
        peaks = [each for each in (self.live.peak, peak) if each is not None]
        self.live = replace(
            self.live, memory=memory, peak=max(peaks, default=None), cpu=cpu
        )

    def _record(self, record: StopRecord) -> None:
        """Say what is about to be stopped and why, before the first signal
        (PS-R-014). This queues the record for the log table, which never
        waits, and writes it to standard error, as every warning."""
        limit = record.limit
        if record.reason == STOP_OUTPUT:
            why, allowed = "it printed too much", f"{OUTPUT_LIMIT // 1024**2} MiB"
        else:
            if record.reason not in RUNNERS_REASONS and self._wish is not None:
                limit = self._wish.limit
            why = RUNNERS_REASONS.get(record.reason, record.reason)
            allowed = "none" if limit is None else seconds(limit)
        LOGGER.warning(
            "Stopping step %s (%s) of run %s: %s. Limit: %s. It ran for %.1f s. "
            "Its process group: %s.",
            self.order.step,
            record.job,
            self.order.run,
            why,
            allowed,
            record.elapsed,
            record.pgid,
            extra={
                "fields": {
                    "stopped": record.reason,
                    "limit": limit,
                    "elapsed": round(record.elapsed, 1),
                }
            },
        )

    # ---- Once it has ended ---------------------------------------------------

    def _judge(self, result: JobResult) -> tuple[State, str, bool]:
        """How the step ended, the reason shown for it, and whether it crashed:
        it ended otherwise than by its own word, or by Sync's or a person's
        wish.

        ``result`` decides whether and why it was stopped, never what
        ``_watch`` last saw: a cancel can come while only what a step left
        behind is being stopped, and the step itself had succeeded.
        """
        if not result.started:
            LOGGER.error("It could not be started: %s", result.stderr)
            return State.FAILED, "Sync could not start it on the server.", False
        said = self._reader.result
        # Of a step that isn't finished ``run_job`` gives 1 for a status it
        # doesn't know, and 1 is also how the worker says that the job failed.
        status = result.returncode if result.finished else unread(self._pid)[1]
        if result.stopped == STOP_TIMEOUT:
            # ``run_job`` doesn't tell a timed-out step's own exit status.
            limit = lasting(self.order.timeout)
            return State.TIMED_OUT, f"It ran longer than its limit, {limit}.", True
        if result.stopped == STOP_OUTPUT or (
            result.stopped is None and result.output_exceeded
        ):
            LOGGER.warning("It printed more than %s MiB.", OUTPUT_LIMIT // 1024**2)
            return State.FAILED, "It wrote too much text, so Sync stopped it.", True
        # What it said and its exit status agree, so it ended by itself, also
        # if a stop had just begun.
        if said is not None and not result.output_exceeded:
            if (said.status, status) == (SUCCEEDED, 0):
                return State.SUCCEEDED, "", False
            if (said.status, status) == (FAILED, worker.FAILED):
                reason = said.reason or "The job failed without a reason."
                return State.FAILED, reason, said.crashed
        if result.stopped is not None:
            state = State(result.stopped)
            return state, self._wish.reason, state == State.STALLED
        if status is None:
            return State.FAILED, "Nobody can tell how it ended.", True
        technical, ended = ending(status)
        LOGGER.warning("Its process %s.", technical)
        if said is None:
            return State.FAILED, f"It {ended}.", True
        if said.status == SUCCEEDED:
            return State.FAILED, f"It reported success, but then {ended}.", True
        return State.FAILED, f"{said.reason} It then {ended}.", True

    def _end(
        self,
        state: State,
        reason: str,
        *,
        stuck: bool = False,
        crashed: bool = False,
        place: str = "",
    ) -> Outcome:
        """The outcome, with all that the step has reported. The reason of a
        stuck one says so, whatever else went wrong."""
        if stuck:
            left = LEFT_BEHIND if unread(self._pid)[0] else TAKEN
            reason = f"{reason} {left}".lstrip()
        said = self._reader.result
        return Outcome(
            state=state,
            live=self.live,
            reason=reason,
            summary=said.summary if said is not None else "",
            where=place or (said.where if said is not None else ""),
            stuck=stuck,
            crashed=crashed,
            started=self._pid is not None,
            changes=self._listed(),
            changes_dropped=self._reader.dropped[Change],
        )

    def _listed(self) -> tuple[Change, ...]:
        """A Preview's changes in the order that they are kept and shown in:
        those that lose something first, and otherwise as they came. The last
        ones go that made room for such a one (``protocol.Reader``)."""
        found = sorted(self._changes, key=lambda change: not change.loses)
        return tuple(found[: len(found) - self._reader.displaced])

    def _log(self, result: JobResult) -> None:
        """Log what the runner reported and the end of what the step printed.
        The step itself has taken its credentials out (``worker.printing_to``).
        """
        for problem in result.problems:
            LOGGER.warning("%s", problem)
        if not result.started:
            return
        for name, text in (("output", result.stdout), ("error", result.stderr)):
            if text := text.strip():
                cut = " (only its end)" if len(text) > PRINTED else ""
                LOGGER.info("Its standard %s%s:\n%s", name, cut, text[-PRINTED:])


# Why ``run_job`` itself stops a step, in a record's words.
RUNNERS_REASONS = {
    STOP_TIMEOUT: "it ran too long",
    STOP_LEFTOVERS: "it ended but left processes running",
    STOP_ERROR: "Sync's own part of it failed",
}


class _Pipe:
    """The progress pipe. Each end is closed once: its number may already be
    another step's by the second time."""

    def __init__(self):
        self._out, self.into = os.pipe()
        self._open = {self._out, self.into}
        os.set_blocking(self._out, False)

    def read(self, most: int) -> bytes:
        """What is there now, up to about ``most`` bytes."""
        found = bytearray()
        while len(found) < most:
            try:
                data = os.read(self._out, 65_536)
            except BlockingIOError:
                break
            if not data:
                break
            found += data
        return bytes(found)

    def close_into(self) -> None:
        """Close this process's copy of the step's end."""
        self._close(self.into)

    def close(self) -> None:
        """Close what is still open."""
        for number in (self.into, self._out):
            self._close(number)

    def _close(self, number: int) -> None:
        """Close one end, unless it is closed."""
        if number in self._open:
            self._open.remove(number)
            os.close(number)


def measure(process: Path) -> tuple[int | None, int | None, float | None]:
    """A process's memory in bytes, the most it ever had, and the processor
    time it has used in seconds, from its directory in ``/proc``. The most is
    the kernel's own count, which misses nothing between two looks. None for
    what can't be read, as of one that is ending."""
    memory = peak = used = None
    with suppress(OSError, ValueError, IndexError):
        status = (process / "status").read_text(errors="replace")
        lines = dict(ln.split(":", 1) for ln in status.splitlines() if ":" in ln)
        if "VmRSS" in lines:
            memory = int(lines["VmRSS"].split()[0]) * 1024
        if "VmHWM" in lines:
            peak = int(lines["VmHWM"].split()[0]) * 1024
    with suppress(OSError, ValueError, IndexError):
        stat = (process / "stat").read_text(errors="replace")
        # Its name, in brackets, can hold anything. Then the 12th and 13th
        # fields are the ticks in its own code and in the kernel.
        fields = stat[stat.rindex(")") + 2 :].split()
        used = (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    return memory, peak, used


def unread(pid: int | None) -> tuple[bool, int | None]:
    """Whether a child is still there for its exit status to be read, and that
    status as ``JobResult`` gives it: None while the child runs, or when
    something else took it. Only looks: it takes and signals nothing."""
    if pid is None:
        return True, None
    try:
        ended = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    except ChildProcessError:
        return False, None
    if ended is None:
        return True, None
    exited = ended.si_code == os.CLD_EXITED
    return True, ended.si_status if exited else -ended.si_status


def ending(status: int) -> tuple[str, str]:
    """How a process that nobody stopped ended, in words that follow "It": for
    the log, and for the administrator, who can't use a number or a signal."""
    number = -status
    if number <= 0:
        return f"ended with status {status}", "ended without a proper result"
    try:
        name = signal.Signals(number).name
    except ValueError:
        name = f"signal {number}"
    if name == "SIGKILL":
        words = "was stopped by the server, perhaps because memory ran out"
    else:
        words = "broke off suddenly"
    return f"was ended by {name}", words


def seconds(number: float) -> str:
    """A limit in the log."""
    return "1 second" if number == 1 else f"{number:,.15g} seconds"


def lasting(number: float) -> str:
    """A limit for the administrator, such as "10 minutes"."""
    for size, unit in ((3600, "hour"), (60, "minute")):
        if number >= size and number % size == 0:
            count = number // size
            return f"1 {unit}" if count == 1 else f"{count:,.0f} {unit}s"
    return seconds(number)


def describe(error: BaseException) -> str:
    """An unexpected exception without its text, which could hold anything."""
    return f"{type(error).__name__} at [{where(error)}]"


def end_worker(why: str) -> None:
    """End the web worker, and so the container with every step in it: the last
    resort of a step's thread and of the scheduler's (jobs spec, What happens
    when).

    It says why in the log and on standard error first, for ``LAST_WORDS`` at
    most. Both are done by a thread of their own, as either can block: on a
    locked database, or on a full pipe. The log's record is queued first and
    past the console's handler, which writes to standard error too. The log
    has its own thread, so a blocked standard error doesn't cost the record.
    """

    def say() -> None:
        """The last words."""
        with suppress(Exception):
            words = ("Sync's web worker ends: %s", (why,))
            logbook.SyncLogHandler().handle(
                LOGGER.makeRecord(LOGGER.name, logging.CRITICAL, "", 0, *words, None)
            )
        with suppress(Exception):
            print(f"parishkit-sync: ending: {why}", file=sys.stderr, flush=True)
        with suppress(Exception):
            logbook.flush(LAST_WORDS)

    try:
        helper = threading.Thread(target=say, name="sync-last-words", daemon=True)
        helper.start()
        helper.join(LAST_WORDS)
    except BaseException as error:
        with suppress(BaseException):
            os.write(2, f"parishkit-sync: {type(error).__name__}\n".encode())
    finally:
        os._exit(1)
