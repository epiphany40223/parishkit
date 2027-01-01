"""The scheduler's thread: it queues what is due, starts each step in a thread
of its own (``supervise``) and records how it went (jobs spec, Supervision).

Nothing starts it yet: ``parishkit.sync.scheduler.start`` will, once what has
to hold around it is there (#2214, tasks 6.1 and 6.4). That only one runs is
its caller's part.

Only this thread writes what became of a step, as its own thread never uses
the database. While that is locked or can't be read or written, everything here
waits and is tried again: the steps run on, an end that can't be written is
kept, and its job stays locked meanwhile. Any other failure, also one of a
statement that the database refuses, ends the web worker, as a portal that
silently runs nothing is worse than a restart.

It works in **passes** (``look``): at once when a step has ended or somebody
calls ``wake``, and otherwise every few seconds.
"""

import logging
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import datetime

from django.db import DatabaseError, OperationalError, connection, transaction
from django.utils import timezone

from parishkit.sync import logbook, maintenance, notify, runtime

from . import catalog, datasets, queue
from .catalog import Entry
from .graph import JobKey
from .models import Kind, Run, State, Step
from .supervise import (
    GRACE,
    REAP_LIMIT,
    Live,
    Order,
    Outcome,
    StepThread,
    describe,
    end_worker,
)

LOGGER = logging.getLogger(__name__)

# How many steps run at a time, until there is a setting (task 11.2).
CONCURRENCY = 1
# Seconds between two looks at whether there is anything to do.
POLL = 0.25
# Seconds between two passes, and before the next one after the database failed.
EVERY = 5.0
AGAIN = 1.0
# Seconds between two times that a running step's progress is saved.
SAVE_EVERY = 2.0
# Seconds that this thread waits for the database's lock, not the portal's 20.
LOCK_WAIT = 2.0
# Seconds from when a stop of Sync is seen until the last end must have been
# recorded. It is seen ``LOCK_WAIT`` and ``POLL`` late at most.
STOP_LIMIT = 14.0
# Seconds after which trouble that lasts is said again.
REMIND = 600.0
# The ends that the administrators are told of, in a subject's words.
BAD = {
    State.FAILED: "failed",
    State.TIMED_OUT: "took too long and was stopped",
    State.STALLED: "stopped responding and was stopped",
    State.INTERRUPTED: "was interrupted",
}


@dataclass
class Active:
    """A step from before its thread starts until its end is recorded."""

    step: Step
    title: str
    thread: StepThread
    started: float
    # Its end, once this thread has seen it, and when that was.
    outcome: Outcome | None = None
    ended_at: datetime | None = None
    # What was saved of it last, and when.
    saved: Live = Live()
    saved_at: float = 0.0


class Loop:
    """The scheduler. ``alive`` says whether Sync's web worker goes on, and
    ``paths`` is where its files are, for the steps. The arguments after
    ``limit`` are for tests.

    The thread that runs ``run`` owns everything here. Others may call
    ``wake``, ``steps`` and ``join``.
    """

    def __init__(
        self,
        paths: runtime.Bootstrap,
        *,
        alive: Callable[[], bool],
        limit: int = CONCURRENCY,
        step_thread: Callable[..., StepThread] = StepThread,
        clock: Callable[[], float] = time.monotonic,
        now: Callable[[], datetime] = timezone.now,
        give_up: Callable[[str], None] = end_worker,
    ):
        # A daemon, so that it can't hold up the end of the process.
        self.thread = threading.Thread(
            target=self.run, name="sync-scheduler", daemon=True
        )
        self._paths = paths
        self._alive = alive
        self._limit = limit
        self._step_thread = step_thread
        self._clock = clock
        self._now = now
        self._give_up = give_up
        self._wake = threading.Event()
        # By the steps' ids: those not recorded yet, and the stuck ones.
        self._active: dict[int, Active] = {}
        self._stuck: set[int] = set()
        # Both numbers at once, for other threads.
        self._counts = (0, 0)
        # Whether what the last container left is settled, and the steps that
        # were running in it, until the administrators have been told.
        self._settled = False
        self._left: list[Step] = []
        # Whether there was a tick since, and the run it made.
        self._ticked = False
        self._first_run: Run | None = None
        self._next_pass = self._clock()
        # When the last end must have been recorded, once Sync stops.
        self._stop_by: float | None = None
        # What is in the way now, by where it is, and when that was last said.
        self._said: dict[str, tuple[str, float]] = {}

    # ---- For other threads ---------------------------------------------------

    def start(self) -> None:
        """Start the scheduler's thread."""
        self.thread.start()

    def wake(self) -> None:
        """There is something to do: have the next pass now."""
        self._wake.set()

    def steps(self) -> tuple[int, int]:
        """How many steps run, without the stuck ones, and how many are stuck.

        Whoever raises the maintenance barrier and then finds 0 knows that
        none starts any more, also of a run that had started. So a step counts
        until its end is in the database, and the first number is at least 1
        in two more cases, though nothing may run: in a pass, from before its
        look at the barrier, and after one that failed, as it may have been
        about to start the next step of a run, until one succeeds.
        """
        return self._counts

    def join(self, timeout: float) -> bool:
        """Wait for the thread to end, as it does by itself once Sync stops;
        whether it has."""
        self.thread.join(timeout)
        return not self.thread.is_alive()

    # ---- The thread ----------------------------------------------------------

    def run(self) -> None:
        """Look again and again until Sync stops. If this fails, end the web
        worker, and with it every step."""
        try:
            while self.look():
                self._wake.wait(POLL)
            self._say_what_is_lost()
        except BaseException as error:
            # Without memory even the words can fail, and it must end all the same.
            try:
                why = f"the scheduler failed: {describe(error)}"
            except BaseException:
                why = "the scheduler failed"
            self._give_up(why)
        finally:
            with suppress(Exception):
                connection.close()

    def look(self) -> bool:
        """Do what there is to do now. False once Sync stops and every end is
        recorded, or there is no more time for it."""
        self._see_a_stop()
        if self._stop_by is not None and self._clock() >= self._stop_by:
            return False
        if self._wake.is_set() or self._clock() >= self._next_pass:
            # Cleared first: what comes during the pass gets another.
            self._wake.clear()
            # Only a pass says how things are. Saving progress in between does
            # not: it mostly has nothing to write.
            if self._worked(self._pass):
                self._next_pass = self._clock() + EVERY
                self._said.pop("database", None)
                self._count()
            else:
                self._next_pass = self._clock() + AGAIN
                self._count(at_least=1)
        elif self._stop_by is None:
            self._worked(self._save_progress)
        return self._stop_by is None or bool(self._active)

    def _see_a_stop(self) -> None:
        """Note when Sync's web worker is told to stop."""
        if self._stop_by is None and not self._alive():
            self._stop_by = self._clock() + STOP_LIMIT

    def _worked(self, work: Callable[[], None]) -> bool:
        """Do some work with the database, and say whether it could be done.
        Only what may pass is caught: a lock, a failing or a full disk."""
        try:
            self._be_patient()
            work()
        except OperationalError as error:
            self._report("database", f"Sync's database can't be used now ({error}).")
            # A broken connection is replaced by the next use.
            with suppress(DatabaseError):
                connection.close_if_unusable_or_obsolete()
            return False
        return True

    def _be_patient(self) -> None:
        """Before each write: wait for the lock for ``LOCK_WAIT`` at most on
        this thread's connection, which may be a new one, and no longer than a
        stop allows, which may have come meanwhile."""
        self._see_a_stop()
        wait = LOCK_WAIT
        if self._stop_by is not None:
            wait = min(wait, max(0.0, self._stop_by - self._clock()))
        with connection.cursor() as cursor:
            cursor.execute(f"PRAGMA busy_timeout = {int(wait * 1000)}")

    def _report(self, place: str, trouble: str) -> None:
        """Say what is in the way, and again every ``REMIND`` while it lasts."""
        before, when = self._said.get(place, ("", 0.0))
        if trouble != before or self._clock() - when >= REMIND:
            self._said[place] = (trouble, self._clock())
            LOGGER.error("%s The scheduler tries again.", trouble)

    def _count(self, at_least: int = 0) -> None:
        """Share the numbers of steps."""
        self._counts = (max(len(self._active), at_least), len(self._stuck))

    def _pass(self) -> None:
        """All there is to do, in the one order that is safe. A database that
        fails ends the pass wherever it is, and the next one begins anew. But
        an end that can't be written doesn't keep the other jobs from theirs:
        its own job stays locked, and the pass fails once it is done."""
        if not self._settled:
            if self._stop_by is not None:
                return
            self._settle()
        failure = self._record_ends()
        if self._stop_by is None:
            self._go_on()
        if failure is not None:
            raise failure

    def _go_on(self) -> None:
        """The part of a pass that a stop leaves out."""
        # Before any start: then what an earlier container left is gone. If a
        # directory can't be deleted it says so, and Sync goes on all the same.
        datasets.sweep()
        # A step that starts below is counted before the barrier is looked at.
        self._count(at_least=1)
        # One look for the whole pass, and no new run without a tick that
        # succeeded. Or a queued run could start before the tick has seen that
        # it stands for the times its jobs missed.
        barrier = self._barrier()
        if not barrier:
            self._be_patient()
            run = queue.tick(self._now())
            if not self._ticked:
                self._ticked, self._first_run = True, run
        if self._left:
            self._tell_what_was_left()
        self._start_steps(new_runs=not barrier)
        self._save_progress()

    def _barrier(self) -> bool:
        """Whether an update is under way. One that can't be seen is up."""
        try:
            up = maintenance.active()
        except OSError as error:
            why = error.strerror or type(error).__name__
            self._report(
                "barrier",
                f"Sync can't tell whether an update is under way ({why}), so no new "
                "run starts.",
            )
            return True
        self._said.pop("barrier", None)
        return up

    # ---- After a restart -----------------------------------------------------

    def _settle(self) -> None:
        """End what the last container left, with a record for each step that
        was running. Those processes are gone, so nothing is signalled."""
        self._left = queue.settle(self._now())
        self._settled = True
        for step in self._left:
            with tagged(step):
                LOGGER.warning(
                    "Step %s of run %s was running as Sync ended, since %s. It is "
                    "interrupted.",
                    step.pk,
                    step.run_id,
                    step.started_at,
                )

    def _tell_what_was_left(self) -> None:
        """Tell the administrators of the steps that were running as Sync
        ended, and which jobs run again. The first tick has decided that, also
        if this is tried again after another, or will once an update has
        ended."""
        entries = catalog.entries()
        lines = [
            "Each of these may have finished. Check what it did before you run it "
            "again:"
        ]
        lines += [
            f"- {queue.title(queue.key_of(step), entries)} (run {step.run_id})"
            for step in self._left
        ]
        if not self._ticked:
            lines.append(
                "An update is under way. Once it has ended, Sync decides which jobs "
                "run again at once, and the run history shows it."
            )
        else:
            run = self._first_run
            steps = [] if run is None else run.steps.filter(asked=True)
            waits = [step for step in steps if step.state == State.SKIPPED]
            again = [step for step in steps if step.catch_up and step not in waits]
            names = [queue.title(queue.key_of(step), entries) for step in again]
            if names:
                lines.append(
                    "Sync now catches up on what was interrupted or missed: "
                    f"{', '.join(names)}."
                )
            else:
                lines.append("Sync runs no job again before its next time.")
            lines += [
                f"{queue.title(queue.key_of(step), entries)}: {step.reason}"
                for step in waits
            ]
        self._left = []
        tell(logging.WARNING, "Sync ended while jobs were running", "\n".join(lines))

    # ---- Starting ------------------------------------------------------------

    def _start_steps(self, *, new_runs: bool) -> None:
        """Start every step that can. The row that says so is written first,
        so without the database nothing starts."""
        entries = catalog.entries()
        while self._alive():
            self._be_patient()
            step = queue.start_next(self._now(), self._limit, new_runs=new_runs)
            if step is None:
                return
            self._launch(step, entries)

    def _launch(self, step: Step, entries: dict[JobKey, Entry]) -> None:
        """Start the thread of a step whose row says ``running``."""
        entry = entries[queue.key_of(step)]
        order = Order(
            step=step.pk,
            run=step.run_id,
            module=step.module,
            job=step.job,
            preview=step.preview,
            timeout=entry.timeout,
            stall_timeout=entry.stall_timeout,
            paths=self._paths,
        )
        thread = self._step_thread(order, alive=self._alive, ended=self._wake)
        active = Active(step, entry.title, thread, self._clock())
        self._active[step.pk] = active
        try:
            thread.start()
        except Exception as error:
            # Nothing was started. The end is recorded like any other.
            reason = f"Sync could not start it ({type(error).__name__})."
            self._ended(active, Outcome(State.FAILED, Live(), reason, started=False))
            self._wake.set()

    # ---- While a step runs, and its end --------------------------------------

    def _save_progress(self) -> None:
        """Save how far each running step is, now and then, if that changed."""
        for active in self._active.values():
            live = active.thread.live
            if active.outcome is not None or live == active.saved:
                continue
            if self._clock() - active.saved_at < SAVE_EVERY:
                continue
            # First, so that a try that fails isn't repeated at the next look.
            active.saved_at = self._clock()
            if values := kept(live):
                Step.objects.filter(pk=active.step.pk).update(**values)
            active.saved = live

    def _ended(self, active: Active, outcome: Outcome) -> None:
        """Note and log an end as soon as it is seen, whatever the database
        does meanwhile."""
        active.outcome, active.ended_at = outcome, self._now()
        good = outcome.state == State.SUCCEEDED and not outcome.stuck
        with tagged(active.step):
            LOGGER.log(
                logging.INFO if good else logging.WARNING,
                "Step %s of run %s: %s%s after %.1f s. %s%s",
                active.step.pk,
                active.step.run_id,
                outcome.state.label.lower(),
                ", and stuck" if outcome.stuck else "",
                self._clock() - active.started,
                outcome.reason or outcome.summary,
                f" [{outcome.where}]" if outcome.where else "",
            )

    def _record_ends(self) -> OperationalError | None:
        """Write every end that isn't yet. Each is tried, so that one that
        can't be written doesn't keep the others. Return the last failure."""
        failure = None
        for active in list(self._active.values()):
            if active.outcome is None:
                if active.thread.outcome is None:
                    continue
                self._ended(active, active.thread.outcome)
            try:
                self._be_patient()
                self._record(active)
            except OperationalError as error:
                failure = error
                continue
            del self._active[active.step.pk]
            if active.outcome.stuck:
                self._stuck.add(active.step.pk)
            self._tell_of(active)
        return failure

    def _record(self, active: Active) -> None:
        """Write one end, and what follows from it for its run."""
        outcome, step = active.outcome, active.step
        with transaction.atomic():
            values = kept(outcome.live) | {"summary": outcome.summary}
            Step.objects.filter(pk=step.pk).update(**values)
            write = queue.stick if outcome.stuck else queue.finish
            write(step, outcome.state, active.ended_at, reason=outcome.reason)

    def _tell_of(self, active: Active) -> None:
        """Tell the administrators of a bad end. Whoever asked for a Preview
        is there and sees it, but a stuck step concerns every job."""
        outcome, step = active.outcome, active.step
        if outcome.stuck:
            ran = self._clock() - active.started
            tell(
                logging.ERROR,
                f"{active.title} could not be stopped",
                f"Run {step.run_id}: {outcome.reason} It ran for {ran:.0f} seconds. "
                f"Sync gave it {GRACE:.0f} seconds to end by itself and "
                f"{REAP_LIMIT:.0f} more once it was killed. Other jobs go on, but this "
                "one can't run until Sync has been restarted, and the server may need "
                "a reboot for that.",
            )
        elif outcome.state in BAD and step.run.kind != Kind.PREVIEW:
            tell(
                logging.WARNING,
                f"{active.title} {BAD[outcome.state]}",
                f"Run {step.run_id}: {outcome.reason}",
            )

    def _say_what_is_lost(self) -> None:
        """Say on standard error how each step ended that could not be recorded
        in time. The next start marks it interrupted."""
        for active in self._active.values():
            outcome = active.outcome or active.thread.outcome
            with tagged(active.step):
                LOGGER.error(
                    "Sync stopped before it could record step %s of run %s: %s",
                    active.step.pk,
                    active.step.run_id,
                    "it had not ended."
                    if outcome is None
                    else f"{outcome.state.label.lower()}. {outcome.reason}",
                )


def tagged(step: Step):
    """The log context of what the scheduler says about a step."""
    return logbook.context(
        module=step.module,
        job=step.job,
        run=step.run_id,
        step=step.pk,
        source="scheduler",
    )


def kept(live: Live) -> dict:
    """What is kept of a step's reports, as its row's columns."""
    values = {}
    if live.progress is not None:
        values["progress"] = asdict(live.progress)
    if live.counts is not None:
        values["counts"] = asdict(live.counts)
    if live.peak is not None:
        values["peak_memory"] = live.peak
    return values


def tell(level: int, subject: str, body: str) -> None:
    """Tell the administrators of what has been stored. That this fails is
    logged, and changes nothing else."""
    try:
        notify.send(level, subject, body)
    except Exception as error:
        LOGGER.error("A notification could not be sent: %s", describe(error))
