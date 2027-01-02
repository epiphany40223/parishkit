"""The scheduler's thread: it queues what is due, starts each step in a thread
of its own (``supervise``) and records how it went (jobs spec, Supervision).

``parishkit.sync.scheduler`` starts it as the web worker starts, and sees to it
that only one runs.

Only this thread writes what became of a step, as its own thread never uses
the database. While that is locked, damaged or can't be read or written,
everything here waits and is tried again: the steps run on, an end that can't
be written is kept, and its job stays locked meanwhile. Any other failure, also
one of a statement that the database refuses, ends the web worker, as a portal
that silently runs nothing is worse than a restart.

It works in **passes** (``look``): at once when a step has ended or somebody
calls ``wake``, and otherwise every few seconds.
"""

import logging
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from django.db import DatabaseError, OperationalError, connection, transaction
from django.utils import timezone

from parishkit.sync import audit, logbook, maintenance, notify, runtime
from parishkit.sync.core.models import DEFAULT_DRAIN_MINUTES, CoreSettings

from . import catalog, datasets, limits, previews, queue
from .catalog import Entry
from .graph import JobKey
from .models import Run, State, Step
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
# Seconds after which trouble that lasts is said again, and the administrators
# are told that the scheduler can't work.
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
    ``paths`` is where its files are, for the steps. ``after_a_crash`` if the
    last one did not end in the normal way. The arguments after ``limit`` are
    for tests.

    The thread that runs ``run`` owns everything here. Others may call
    ``wake``, ``cancel``, ``steps``, ``live``, ``failing``, ``unsure``,
    ``silent``, ``owes_a_crash``, ``drain_limit`` and ``join``.
    """

    def __init__(
        self,
        paths: runtime.Bootstrap,
        *,
        alive: Callable[[], bool],
        after_a_crash: bool = False,
        rebooted: bool | None = False,
        settled: Callable[[], None] = lambda: None,
        limit: Callable[[], int] = limits.in_force,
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
        self._after_a_crash = after_a_crash
        self._rebooted = rebooted  # the server, at that crash; None: unknown
        self._tell_settled = settled  # once that crash is counted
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
        self._several = False  # Previews included
        # Whether there was a tick since, and the run it made.
        self._ticked = False
        self._first_run: Run | None = None
        self._next_pass = self._clock()
        # When the last pass ended, whether or not it succeeded.
        self._passed = self._clock()
        # When the last end must have been recorded, once Sync stops.
        self._stop_by: float | None = None
        # What is in the way now, by where it is, and when that was last said.
        self._said: dict[str, tuple[str, float]] = {}
        # Since when no pass has succeeded, if the last one failed, and whether
        # the administrators have been told.
        self._failing_since: float | None = None
        self._told = False
        # While an update is under way: since when, how long it waits, and
        # whether that is the setting's answer.
        self._drain_from: float | None = None
        self._drain_limit: int | None = None
        self._drain_read = False

    # ---- For other threads ---------------------------------------------------

    def start(self) -> None:
        """Start the scheduler's thread."""
        self.thread.start()

    def wake(self) -> None:
        """There is something to do: have the next pass now."""
        self._wake.set()

    def cancel(self, run: Run, actor: str, *, unstarted: bool = False) -> bool:
        """Cancel a run for a person, with the audit record. False if it has
        ended, is being cancelled already, or has started though the person was
        asked about one that hadn't (``unstarted``).

        This uses the caller's own connection. Both are on the disk before
        this returns: undone by a power cut, the job would be caught up against
        the person's wish. The step that runs is stopped by the next pass,
        which reads the request, so no moment is too early or too late for it.

        Inside a transaction this raises ``RuntimeError``, as only the caller's
        commit would then put it on the disk (``queue.flushed``).
        """
        with queue.flushed():
            saved = queue.cancel(run, actor, self._now(), unstarted=unstarted)
            if saved:
                # Asked for: it may still succeed (UI spec, Runs).
                audit.record("run.cancel_requested", actor=actor, target=str(run.pk))
        self._wake.set()
        return saved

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

    def live(self, step_id: int) -> Live:
        """How a running step is doing now, newer than what its row says; with
        nothing in it for one that isn't running here."""
        active = self._active.get(step_id)
        return Live() if active is None else active.thread.live

    def failing(self) -> bool:
        """Whether the last pass failed, as the database can't be used. What the
        database says of the steps may be old then (``queue.line``)."""
        return self._failing_since is not None

    def unsure(self) -> int:
        """For how many seconds no pass has succeeded, so that ``steps`` can't
        say what runs: 0 while they do, and at least 1 otherwise."""
        since = self._failing_since
        return 0 if since is None else max(1, int(self._clock() - since))

    def silent(self) -> int:
        """For how many seconds no pass has ended, well or badly: a few at
        most, unless the thread hangs."""
        return int(self._clock() - self._passed)

    def owes_a_crash(self) -> bool:
        """Whether Sync crashed before this start, and what it left isn't
        settled, so that the crash doesn't count yet."""
        return self._after_a_crash and not self._settled

    def drain_limit(self) -> int | None:
        """How long the update under way waits for the steps that run, in
        seconds; None without an update, or until this has seen it."""
        return self._drain_limit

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
            if self._worked(self._pass, "database", "Sync's database can't be used"):
                self._next_pass = self._clock() + EVERY
                self._count()
                self._note_success()
            else:
                self._next_pass = self._clock() + AGAIN
                self._count(at_least=1)
                self._note_failure()
            self._passed = self._clock()
        elif self._stop_by is None:
            # Apart from the passes. On a full disk one that has nothing to
            # write succeeds, and that says nothing about this.
            self._worked(
                self._save_progress, "progress", "A step's progress can't be saved"
            )
        return self._stop_by is None or bool(self._active)

    def _see_a_stop(self) -> None:
        """Note when Sync's web worker is told to stop."""
        if self._stop_by is None and not self._alive():
            self._stop_by = self._clock() + STOP_LIMIT

    def _worked(self, work: Callable[[], None], place: str, trouble: str) -> bool:
        """Do some work with the database, and return whether it could be done.
        If not, report the ``trouble``. A fault of Sync's own isn't caught."""
        try:
            work()
        except DatabaseError as error:
            if not is_the_databases(error):
                raise
            self._report(place, f"{trouble} now ({error}).")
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

    def _note_success(self) -> None:
        """A pass has succeeded. Tell the administrators, if they were told
        that none did. Not as Sync stops, when a pass does next to nothing."""
        since, told = self._failing_since, self._told
        self._said.pop("database", None)
        self._failing_since, self._told = None, False
        if told and self._stop_by is None:
            tell(
                logging.WARNING,
                "Sync can run its jobs again",
                "Sync's database can be used again, after "
                f"{(self._clock() - since) / 60:.0f} minutes.",
            )

    def _note_failure(self) -> None:
        """A pass has failed. Tell the administrators once if that lasts."""
        if self._failing_since is None:
            self._failing_since = self._clock()
        if self._told or self._clock() - self._failing_since < REMIND:
            return
        self._told = True
        trouble, _ = self._said["database"]
        tell(
            logging.ERROR,
            "Sync can't run its jobs",
            f"{trouble} This has lasted for {REMIND / 60:.0f} minutes. Until it ends, "
            "jobs may not start, and how a job ended may not be recorded. Sync goes "
            "on trying, and tells you when it can again. Check first whether the "
            "server's disk is full. A damaged database has to be restored from a "
            "backup.",
        )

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
            self._be_patient()
            self._settle()
        failure = self._record_ends()
        if self._stop_by is None:
            self._go_on()
        if failure is not None:
            raise failure

    def _go_on(self) -> None:
        """The part of a pass that a stop leaves out."""
        # A step that starts below is counted before the barrier is looked at.
        self._count(at_least=1)
        # One look for the whole pass, and no new run without a tick that
        # succeeded. Or a queued run could start before the tick has seen that
        # it stands for the times its jobs missed. It comes first, so that the
        # drain's limit holds also while the database fails.
        barrier = self._barrier()
        self._be_patient()
        self._stop_cancelled()
        # Before any start: then what an earlier container left is gone. If a
        # directory can't be deleted it says so, and Sync goes on all the same.
        datasets.sweep()
        # In each pass, as a day is a day, and not until the nightly retention.
        self._be_patient()
        previews.forget_old(self._now())
        if not barrier:
            self._be_patient()
            run = queue.tick(self._now(), self._limit())
            if not self._ticked:
                self._ticked, self._first_run = True, run
        if self._left:
            self._tell_what_was_left()
        if self._overdue():
            self._be_patient()
            queue.cut_off(self._now())
        else:
            self._start_steps(new_runs=not barrier)

    def _barrier(self) -> bool:
        """Whether an update is under way. One that can't be seen is up, but
        neither begins nor ends a drain, as no update may be there. Whatever
        fails here, a drain that is overdue has its steps stopped."""
        try:
            up = maintenance.active()
        except OSError as error:
            up = None
            why = error.strerror or type(error).__name__
            self._report(
                "barrier",
                f"Sync can't tell whether an update is under way ({why}), so no new "
                "run starts.",
            )
        else:
            self._said.pop("barrier", None)
        try:
            if up is not None:
                self._drain(up)
        finally:
            if self._overdue():
                for active in self._active.values():
                    active.thread.drain(timedelta(seconds=self._drain_limit))
        return up is not False

    def _drain(self, up: bool) -> None:
        """Begin or end the time in which the runs under way may finish. It
        counts from when the barrier was first seen. How long it is, the
        setting says, or the default for as long as that can't be read."""
        if not up:
            self._drain_from = self._drain_limit = None
            return
        if self._drain_from is None:
            self._drain_from, self._drain_read = self._clock(), False
            self._drain_limit = 60 * DEFAULT_DRAIN_MINUTES
        if not self._drain_read:
            self._drain_limit = CoreSettings.drain_limit()
            self._drain_read = True
            if self._active:
                LOGGER.info(
                    "An update waits for the running steps (%s), for up to %s minutes.",
                    len(self._active),
                    self._drain_limit // 60,
                )

    def _overdue(self) -> bool:
        """Whether an update has waited as long as it may. Nothing starts then,
        not even the next step of a run that had started."""
        since = self._drain_from
        return since is not None and self._clock() - since >= self._drain_limit

    # ---- After a restart -----------------------------------------------------

    def _settle(self) -> None:
        """End what the last container left, with a record for each step that
        was running. Those processes are gone, so nothing is signalled. The
        administrators are told of them, but not of a Preview: it has changed
        nothing that anyone should check."""
        left = queue.settle(
            self._now(), crashed=self._after_a_crash, rebooted=self._rebooted
        )
        self._left = [step for step in left if not step.preview]
        self._several = len(left) > 1
        if self.owes_a_crash():
            self._tell_settled()  # before anything starts, or its crash is that one
        self._settled = True
        for step in left:
            with tagged(step):
                LOGGER.warning(
                    "Step %s of run %s, which started at %s, is interrupted. %s",
                    step.pk,
                    step.run_id,
                    step.started_at,
                    queue.told(step, step.reason),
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
        keys = dict.fromkeys(queue.key_of(step) for step in self._left)
        paused = [
            f"{entries[key].title} {queue.PAUSED}"
            for key in keys
            if key in entries and entries[key].paused
        ]
        lines += paused
        alone = [
            entries[key].title for key in keys if key in entries and entries[key].alone
        ]
        if alone and self._several:
            why = (
                "The server itself restarted, as in a power cut. In case one of these "
                "jobs was the cause, each"
                if self._rebooted
                else "Several were running, so Sync can't tell which of them brought "
                "it down. Each of these"
            )
            lines.append(f"{why} runs alone until it succeeds: {', '.join(alone)}.")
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
                other = "other " if paused else ""
                lines.append(f"Sync runs no {other}job again before its next time.")
            lines += [
                f"{queue.title(queue.key_of(step), entries)}: "
                f"{queue.told(step, step.reason)}"
                for step in waits
            ]
        self._left = []
        tell(logging.WARNING, "Sync ended while jobs were running", "\n".join(lines))

    # ---- Starting ------------------------------------------------------------

    def _start_steps(self, *, new_runs: bool) -> None:
        """Start every step that can. The row that says so is written first,
        so without the database nothing starts."""
        entries = catalog.entries()
        limit = self._limit()  # afresh in each pass: a person can change it
        while self._alive():
            self._be_patient()
            step = queue.start_next(self._now(), limit, new_runs=new_runs)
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

    def _stop_cancelled(self) -> None:
        """Ask for each step to be stopped whose run a person has cancelled.
        ``cancel`` wakes this thread once the request is stored. So one that
        comes before the step's thread is there is seen by the next pass."""
        runs = {active.step.run_id for active in self._active.values()}
        if not runs:
            return
        asked = Run.objects.filter(pk__in=runs, cancel_at__isnull=False)
        cancelled = set(asked.values_list("pk", flat=True))
        for active in self._active.values():
            if active.step.run_id in cancelled:
                active.thread.cancel()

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
                self._be_patient()
                Step.objects.filter(pk=active.step.pk).update(**values)
                # Only a save that has written something says that it can.
                self._said.pop("progress", None)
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
                queue.told(active.step, outcome.reason or outcome.summary),
                f" [{outcome.where}]" if outcome.where else "",
            )

    def _record_ends(self) -> DatabaseError | None:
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
                paused = self._record(active)
            except DatabaseError as error:
                if not is_the_databases(error):
                    raise
                failure = error
                continue
            del self._active[active.step.pk]
            if active.outcome.stuck:
                self._stuck.add(active.step.pk)
            # That a job is paused is told with its last end. What a stuck step
            # asks for is told as well.
            if active.outcome.stuck or not paused:
                self._tell_of(active)
        return failure

    def _record(self, active: Active) -> bool:
        """Write one end, and what follows from it for its run and its job.
        Whether the job is paused by it."""
        outcome, step = active.outcome, active.step
        with transaction.atomic():
            values = kept(outcome.live) | {"summary": outcome.summary}
            Step.objects.filter(pk=step.pk).update(**values)
            if step.preview and outcome.state == State.SUCCEEDED and not outcome.stuck:
                previews.keep(step, outcome.changes, outcome.changes_dropped)
            end = (step, outcome.state, active.ended_at)
            if outcome.stuck:
                return queue.stick(*end, reason=outcome.reason)
            return queue.finish(*end, reason=outcome.reason, crashed=outcome.crashed)

    def _tell_of(self, active: Active) -> None:
        """Tell the administrators of a bad end. Whoever asked for a Preview
        is there and sees it, but a stuck step concerns every job."""
        outcome, step = active.outcome, active.step
        if outcome.stuck:
            ran = self._clock() - active.started
            where, others = "", " Other jobs go on."
            held_up = queue.held_up_by_stuck(step.module)
            if step.preview:
                where, others = " in a Preview", ""
                held_up = (
                    "All jobs go on, this one as well, but it may still be running"
                )
            tell(
                logging.ERROR,
                f"{active.title} could not be stopped{where}",
                f"Run {step.run_id}: {queue.told(step, outcome.reason)} It ran for "
                f"{ran:.0f} seconds. "
                f"Sync gave it {GRACE:.0f} seconds to end by itself and "
                f"{REAP_LIMIT:.0f} more once it was killed. {held_up} until Sync has "
                f"been restarted, and the server may need a reboot for that.{others}",
            )
        elif outcome.state in BAD and not step.preview:
            tell(
                logging.WARNING,
                f"{active.title} {BAD[outcome.state]}",
                f"Run {step.run_id}: {queue.told(step, outcome.reason)}",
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
                    else f"{outcome.state.label.lower()}. "
                    f"{queue.told(active.step, outcome.reason)}",
                )


def is_the_databases(error: DatabaseError) -> bool:
    """Whether the database itself is in trouble: locked, full, failing, or
    damaged, for which SQLite has no class of its own. The other classes, all
    below ``DatabaseError``, speak of a fault in Sync's own code."""
    return type(error) in (OperationalError, DatabaseError)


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
