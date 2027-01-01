"""What runs next, and why the rest waits (jobs spec, Scheduling, Datasets
and Concurrency).

Plain functions over the database and a given time. The scheduler will call
them: ``tick`` for what is due, ``start_next`` for the next step to start,
``finish`` when a step has ended, or ``stick`` when it could not be stopped. A
person's Run now is ``run_now``, and their Cancel is ``cancel``. None of them
starts or stops anything.

Each change is one transaction, which takes SQLite's write lock as it begins,
so two callers can't decide on the same rows. What is logged or sent about it
waits for the commit, and can't undo it.

A job never runs twice at once, Previews aside, and the queue stays bounded:

* As a run is made, a job that is due or asked for is skipped while an
  earlier run of it waits or runs. So each has at most one such step active.
* A producer is added to a run for its data. That it waits or runs elsewhere
  is no reason to skip it: each run makes its own data, so there is at most
  one more step of it per run above.
* A step whose turn comes while its job runs in another run waits for it,
  and the steps behind may go ahead.

A job is also skipped when a producer it needs is off, ended badly in this
run, or could not be stopped (stuck), as waiting would have no end.
"""

import logging
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.db import transaction

from parishkit.sync import logbook, notify
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.modules import storage
from parishkit.sync.modules.storage import Refused

from . import catalog, graph
from .catalog import Entry
from .graph import JobKey
from .models import ACTIVE, ENDS, JobClock, Kind, PreviewDocument, Run, State, Step

LOGGER = logging.getLogger(__name__)

# So many skips in a row raise an alert (jobs spec, Datasets).
SKIPS_ALERT = 3
# But at most one such alert for a job in this time.
ALERT_EVERY = timedelta(hours=24)
# A job settled later than this from now was settled by a clock since put
# back. A smaller step back only delays a job by as much.
CLOCK_SLACK = timedelta(hours=1)
# Why a step that reported success counts as failed (``stick``).
LEFT_BEHIND = "Something it started could not be stopped."
# A run's outcome is the first of these that a step of it has.
WORST_FIRST = (
    State.FAILED,
    State.TIMED_OUT,
    State.STALLED,
    State.INTERRUPTED,
    State.CANCELLED,
    State.SUCCEEDED,
    State.SKIPPED,
)
# How a producer ended, in the reason its consumers are skipped.
ENDED = {
    State.FAILED: "failed",
    State.TIMED_OUT: "timed out",
    State.STALLED: "stalled",
    State.SKIPPED: "was skipped",
    State.CANCELLED: "was cancelled",
    State.INTERRUPTED: "was interrupted",
    # Only a stuck step is asked about while it still counts as running.
    State.RUNNING: "could not be stopped and may still be running",
}

# The unknown time zone last reported, so that it is said once, not at every
# tick (``parish_zone``).
_reported_zone: str | None = None


@dataclass(frozen=True)
class Hold:
    """Why a queued step can't start now. ``final`` if it never can."""

    reason: str
    final: bool = False


@dataclass(frozen=True)
class Line:
    """Where a run stands: its place among the runs that have not started,
    from 1 (None once it has), and why each queued step waits, by its id."""

    place: int | None
    reasons: dict[int, str]


def key_of(step: Step) -> JobKey:
    """A step's job."""
    return JobKey(step.module, step.job)


def title(key: JobKey, entries: dict[JobKey, Entry]) -> str:
    """A job's title, or its name once it is no longer installed."""
    return entries[key].title if key in entries else f"{key.module} {key.job}"


# ---- Making a run ------------------------------------------------------------


def tick(now: datetime) -> Run | None:
    """Queue one run of every job that is due, with the producers they need;
    None when none is. The caller makes sure no update is in progress."""
    zone = parish_zone()
    with transaction.atomic():
        entries = catalog.entries()
        due = due_jobs(entries, zone, now)
        if not due:
            return None
        order, skips = weigh(due, entries)
        return add(Kind.SCHEDULE, due, order, now, skips=skips)


def parish_zone() -> ZoneInfo | None:
    """The parish's time zone, or None if this server doesn't know the one
    saved, as when an update's zone data dropped its name.

    Nothing is due then. Another zone would run jobs at the wrong times, and
    an exception at every tick would restart Sync for ever. No job's turn is
    settled meanwhile, so once a zone is chosen each job that missed a time
    runs once. Run now needs no zone and goes on.
    """
    global _reported_zone
    name = CoreSettings.load().zone
    try:
        zone = ZoneInfo(name)
    # An OSError is a name the system can't open, such as one that is too long.
    except (ZoneInfoNotFoundError, ValueError, OSError):
        if name != _reported_zone:
            _reported_zone = name
            alert(
                logging.ERROR,
                "No scheduled job can run",
                f"Sync doesn't know the saved time zone {name!r}. Choose the "
                "parish's time zone again in Settings.",
            )
        return None
    _reported_zone = None
    return zone


def alert(level: int, subject: str, body: str) -> None:
    """Tell the administrators, after the commit. A failure to do so is
    logged, never raised: what it is about has been stored."""
    transaction.on_commit(lambda: notify.send(level, subject, body), robust=True)


def due_jobs(
    entries: dict[JobKey, Entry], zone: ZoneInfo | None, now: datetime
) -> list[JobKey]:
    """The jobs that are due, in the fixed order, each settled up to now. None
    is without a zone, but jobs turned on or off are still noted.

    A job is due when its schedule had a time since it was last settled. So
    one that missed any number of times while Sync was down is due once (the
    spec's open question Q2), and a changed parish time zone counts from the
    last run on: no day is lost, though the day of the change can have two.

    A job without a schedule is never due: it makes data for others.

    A job that is new, was turned on, or has another schedule starts from
    now. It missed nothing, since it was not to run before.
    """
    clocks = {JobKey(c.module, c.job): c for c in JobClock.objects.all()}
    due = []
    for key, entry in entries.items():
        if not entry.on or entry.schedule is None:
            continue
        clock = clocks.pop(key, None)
        text = entry.schedule.text
        if (
            clock is None
            or clock.schedule != text
            or clock.settled_at > now + CLOCK_SLACK
        ):
            JobClock.objects.update_or_create(
                module=key.module,
                job=key.job,
                defaults={"schedule": text, "settled_at": now, "skips": 0},
            )
        elif zone and entry.schedule.next_due(clock.settled_at, zone) <= now:
            clock.settled_at = now
            clock.save(update_fields=["settled_at"])
            due.append(key)
    # What is left is off, no longer installed, or has no schedule now.
    JobClock.objects.filter(pk__in=[clock.pk for clock in clocks.values()]).delete()
    return due


def run_now(key: JobKey, actor: str, now: datetime) -> Run:
    """Queue a run of one job for a person, with the producers it needs.

    Refused, rather than recorded as skipped, when it can't run: the person
    is there to be told.
    """
    with transaction.atomic():
        entries = catalog.entries()
        if key not in entries:
            raise Refused("unknown", "Sync has no such job.")
        if not entries[key].on:
            raise Refused("off", f"{entries[key].title} is off.")
        order, skips = weigh([key], entries)
        if key in skips:
            raise Refused("blocked", skips[key])
        return add(Kind.MANUAL, [key], order, now, actor=actor)


def weigh(
    asked: Collection[JobKey], entries: dict[JobKey, Entry]
) -> tuple[list[JobKey], dict[JobKey, str]]:
    """The jobs of a run that is not a Preview, in order, and why each that
    has to be skipped is (the module's rules above)."""
    active: dict[JobKey, Step] = {}
    for step in Step.objects.filter(state__in=ACTIVE, preview=False).order_by("id"):
        # Its running step says more than one that waits.
        if step.state == State.RUNNING or key_of(step) not in active:
            active[key_of(step)] = step
    order = graph.plan(asked)
    skips: dict[JobKey, str] = {}
    for key in order:
        name, step = entries[key].title, active.get(key)
        if not entries[key].on:
            skips[key] = f"{name} is off."
        elif step is not None and (key in asked or step.stuck):
            skips[key] = still_active(name, step)
        else:
            for producer in graph.producers(key):
                if producer in skips:
                    skips[key] = lacks(
                        producer, State.SKIPPED, skips[producer], entries
                    )
                    break
    # Backwards, as a producer comes before the jobs that want its data: one
    # that nobody wants any more is left out.
    wanted: set[JobKey] = set()
    kept = []
    for key in reversed(order):
        if key in asked or key in skips or key in wanted:
            kept.append(key)
            if key not in skips:
                wanted.update(graph.producers(key))
    return kept[::-1], skips


def still_active(name: str, step: Step) -> str:
    """Why a job can't be queued or started beside its own active step."""
    if step.stuck:
        return (
            f"{name} could not be stopped in run {step.run_id} and may still be "
            "running."
        )
    doing = "running" if step.state == State.RUNNING else "waiting to start"
    return f"{name} was still {doing} in run {step.run_id}."


def lacks(
    producer: JobKey, state: str, reason: str, entries: dict[JobKey, Entry]
) -> str:
    """Why a job is skipped when one it needs the data of gave none."""
    words = f"It needs data from {title(producer, entries)}, which {ENDED[state]}"
    return f"{words}: {reason}" if reason else f"{words}."


def add(
    kind: Kind,
    asked: Collection[JobKey],
    order: Iterable[JobKey],
    now: datetime,
    *,
    actor: str = "",
    skips: dict[JobKey, str] | None = None,
) -> Run:
    """Store a run with a step for each job in ``order``, those in ``skips``
    already skipped. A Preview's order is ``graph.plan``'s, with no skips:
    it checks neither what is running nor what is on."""
    skips = skips or {}
    with transaction.atomic():
        run = Run.objects.create(kind=kind, actor=actor, queued_at=now)
        steps = [
            Step.objects.create(
                run=run,
                position=position,
                module=key.module,
                job=key.job,
                asked=key in asked,
                preview=kind == Kind.PREVIEW,
                state=State.QUEUED,
            )
            for position, key in enumerate(order, 1)
        ]
        for step in steps:
            if key_of(step) in skips:
                skip(step, skips[key_of(step)], now)
        end_if_done(run, now)
    return run


# ---- The next step -----------------------------------------------------------


def start_next(now: datetime, limit: int) -> Step | None:
    """Mark the next step ``running`` and return it, or None if none can
    start: first in, first out, with at most ``limit`` steps running.

    Steps that can never start are skipped on the way, such as those of a
    module an update removed.
    """
    with transaction.atomic():
        entries = catalog.entries()
        running = running_steps()
        if slots_taken(running) >= limit:
            return None
        # Skipping a step can end others, so the queue is read again.
        while True:
            for step in queued_steps():
                hold = hold_on(step, entries, running)
                if hold is None:
                    return start(step, now)
                if hold.final:
                    skip(step, hold.reason, now)
                    skip_consumers(step, entries, now)
                    end_if_done(step.run, now)
                    break
            else:
                return None


def running_steps() -> list[Step]:
    """Every step that is running, stuck ones and Previews included."""
    return list(Step.objects.filter(state=State.RUNNING).order_by("id"))


def slots_taken(running: list[Step]) -> int:
    """How many of them count toward the limit: a stuck one doesn't."""
    return sum(not step.stuck for step in running)


def queued_steps() -> Iterable[Step]:
    """The queue: runs in the order they came, each run's steps in theirs. A
    run that is being cancelled starts nothing more."""
    return (
        Step.objects.filter(state=State.QUEUED, run__cancel_at=None)
        .select_related("run")
        .order_by("run_id", "position")
    )


def hold_on(
    step: Step, entries: dict[JobKey, Entry], running: list[Step]
) -> Hold | None:
    """Why ``step`` can't start, apart from the limit, or None if it can."""
    key = key_of(step)
    if key not in entries:
        return Hold("This job is no longer part of Sync.", final=True)
    name = entries[key].title
    if not step.preview and not entries[key].on:
        return Hold(f"{name} was turned off before it started.", final=True)
    others = {key_of(other): other for other in step.run.steps.all()}
    for producer in graph.producers(key):
        other = others.get(producer)
        if other is None:
            # An update changed which job makes the data.
            return Hold(
                f"It needs data from {title(producer, entries)}, which this run "
                "doesn't have.",
                final=True,
            )
        if other.stuck:
            return Hold(lacks(producer, other.state, other.reason, entries), final=True)
        if other.state in ACTIVE:
            return Hold(f"Starts when {title(producer, entries)} in this run finishes.")
        if other.state != State.SUCCEEDED:
            return Hold(lacks(producer, other.state, other.reason, entries), final=True)
    if not step.preview:
        for other in running:
            if key_of(other) == key and not other.preview:
                if other.stuck:
                    return Hold(still_active(name, other), final=True)
                return Hold(f"Waits for {name} in run {other.run_id} to finish.")
    return None


def start(step: Step, now: datetime) -> Step:
    """Mark a step ``running``, and its run if this is the first. A job that
    starts is no longer being skipped."""
    own_document = PreviewDocument.objects.filter(run=step.run_id, module=step.module)
    # ``newest`` saves the defaults as revision 1 if there is none, so the
    # child always has a number to read.
    step.config_revision = (
        None if own_document.exists() else storage.newest(step.module).number
    )
    step.state = State.RUNNING
    step.started_at = now
    step.save(update_fields=["state", "started_at", "config_revision"])
    if step.run.started_at is None:
        step.run.started_at = now
        step.run.save(update_fields=["started_at"])
    if not step.preview:
        JobClock.objects.filter(module=step.module, job=step.job).update(skips=0)
    return step


def no_slot(running: list[Step], limit: int) -> str:
    """That the limit is reached, and by which runs."""
    most = "one job" if limit == 1 else f"{limit} jobs"
    runs = sorted({step.run_id for step in running if not step.stuck})
    names = " and ".join(f"run {number}" for number in runs)
    verb = "is" if len(runs) == 1 else "are"
    return (
        f"Waits for a free slot: Sync runs {most} at a time, and {names} {verb} "
        "running."
    )


def line(run: Run, limit: int) -> Line:
    """A queued run's place, and why each of its queued steps waits."""
    entries = catalog.entries()
    running = running_steps()
    full = slots_taken(running) >= limit
    place = None
    if run.started_at is None and run.ended_at is None:
        ahead = Run.objects.filter(
            started_at=None, ended_at=None, cancel_at=None, pk__lt=run.pk
        )
        place = ahead.count() + 1
    reasons = {}
    for step in run.steps.filter(state=State.QUEUED).order_by("position"):
        hold = hold_on(step, entries, running)
        if hold is not None:
            reasons[step.pk] = hold.reason
        elif full:
            reasons[step.pk] = no_slot(running, limit)
        else:
            reasons[step.pk] = "Starts next."
    return Line(place, reasons)


# ---- The end of a step -------------------------------------------------------


def finish(
    step: Step,
    state: State,
    now: datetime,
    *,
    reason: str | None = None,
    summary: str | None = None,
    counts: dict | None = None,
    peak_memory: int | None = None,
) -> None:
    """Record how a running step ended, and what follows for its run
    (``follow``). What isn't given stays as it was recorded before."""
    if state not in ENDS:
        raise ValueError(f"{state!r} is not an end")
    given = {
        "reason": reason,
        "summary": summary,
        "counts": counts,
        "peak_memory": peak_memory,
    }
    with transaction.atomic():
        changed = Step.objects.filter(pk=step.pk, state=State.RUNNING).update(
            state=state,
            ended_at=now,
            stuck=False,
            **{name: value for name, value in given.items() if value is not None},
        )
        if not changed:
            raise ValueError(f"step {step.pk} is not running")
        step.refresh_from_db()
        follow(step, state, now)


def stick(
    step: Step, state: State, now: datetime, *, reason: str = LEFT_BEHIND
) -> None:
    """Record that a running step could not be stopped.

    It stays ``running``, which locks its job, and gives up its slot. Its run
    goes on as if the step had ended in ``state``, which says why it was
    being stopped, so nothing waits for it. The run itself has no end and no
    outcome while the step is stuck: both come with ``finish``, which the
    next start of Sync calls.

    A step that reported success, but left something that could not be
    stopped, counts as failed, with that as its reason: what is left may
    still be changing the data that the next steps would read.
    """
    if state not in ENDS:
        raise ValueError(f"{state!r} is not an end")
    if state == State.SUCCEEDED:
        state, reason = State.FAILED, LEFT_BEHIND
    with transaction.atomic():
        changed = Step.objects.filter(pk=step.pk, state=State.RUNNING).update(
            stuck=True, reason=reason
        )
        if not changed:
            raise ValueError(f"step {step.pk} is not running")
        step.refresh_from_db()
        follow(step, state, now)


def cancel(run: Run, actor: str, now: datetime) -> None:
    """Save a person's request to cancel a run.

    Nothing more of the run starts. While a step of it runs, ``finish`` or
    ``stick`` ends the rest. With none running, or only stuck ones, neither
    may ever come, so the rest ends here. The first request stays, and a run
    that has ended is left as it is.
    """
    with transaction.atomic():
        Run.objects.filter(pk=run.pk, ended_at=None, cancel_at=None).update(
            cancel_at=now, cancel_actor=actor
        )
        run.refresh_from_db()
        running = run.steps.filter(state=State.RUNNING, stuck=False)
        if run.ended_at is None and not running.exists():
            end_queued(run, State.CANCELLED, now)
            end_if_done(run, now)


def follow(step: Step, state: State, now: datetime) -> None:
    """What a step's end, in ``state``, means for its run.

    The steps that need its data are skipped unless it succeeded. When it was
    cancelled or interrupted, or the run is being cancelled, no later step of
    the run starts.
    """
    run = step.run
    if state in (State.CANCELLED, State.INTERRUPTED):
        end_queued(run, state, now)
    elif run.cancel_at is not None:
        end_queued(run, State.CANCELLED, now)
    elif state != State.SUCCEEDED:
        skip_consumers(step, catalog.entries(), now)
    end_if_done(run, now)


def end_queued(run: Run, state: State, now: datetime) -> None:
    """End every step of a run that has not started."""
    run.steps.filter(state=State.QUEUED).update(
        state=state, ended_at=now, reason="Not started."
    )


def skip_consumers(step: Step, entries: dict[JobKey, Entry], now: datetime) -> None:
    """Skip the queued steps of the same run that need this step's data, and
    those that need theirs."""
    for other in step.run.steps.filter(state=State.QUEUED).order_by("position"):
        key = key_of(other)
        if key in entries and key_of(step) in graph.producers(key):
            skip(other, lacks(key_of(step), step.state, step.reason, entries), now)
            skip_consumers(other, entries, now)


def skip(step: Step, reason: str, now: datetime) -> None:
    """Mark a queued step skipped, log it, and count it if it was due."""
    # A step already skipped through another producer is left as it is.
    if not Step.objects.filter(pk=step.pk, state=State.QUEUED).update(
        state=State.SKIPPED, ended_at=now, reason=reason
    ):
        return
    step.state, step.ended_at, step.reason = State.SKIPPED, now, reason
    transaction.on_commit(lambda: log_skip(step, reason), robust=True)
    if step.run.kind == Kind.SCHEDULE and step.asked:
        count_skip(step, reason, now)


def log_skip(step: Step, reason: str) -> None:
    """Log a skip under its step."""
    with logbook.context(
        module=step.module,
        job=step.job,
        run=step.run_id,
        step=step.pk,
        source="scheduler",
    ):
        LOGGER.warning("Skipped: %s", reason)


def count_skip(step: Step, reason: str, now: datetime) -> None:
    """Count a skipped turn. The third in a row raises an alert, unless the
    job raised one in the last day; a row that goes on raises the next."""
    clock = JobClock.objects.filter(module=step.module, job=step.job).first()
    if clock is None:
        return
    clock.skips += 1
    clock.unreported += 1
    # Either way round, so a clock put back can't hold alerts up for long.
    quiet = clock.alerted_at and abs(now - clock.alerted_at) < ALERT_EVERY
    if clock.skips >= SKIPS_ALERT and not quiet:
        body = reason
        if clock.alerted_at:
            body += f" It was skipped {clock.unreported} times since the last alert."
        name = title(key_of(step), catalog.entries())
        alert(logging.WARNING, f"{name} was skipped {clock.skips} times in a row", body)
        clock.alerted_at, clock.unreported = now, 0
    clock.save(update_fields=["skips", "unreported", "alerted_at"])


def end_if_done(run: Run, now: datetime) -> None:
    """End a run that has no step left to run, and delete the document a
    Preview was of."""
    states = set(run.steps.values_list("state", flat=True))
    if states & set(ACTIVE):
        return
    run.ended_at = now
    run.outcome = outcome(states)
    run.save(update_fields=["ended_at", "outcome"])
    PreviewDocument.objects.filter(run=run).delete()


def outcome(states: Collection[str]) -> State:
    """A run's outcome: the worst end among its steps. One that did some of
    its work succeeded, and one that did none was skipped."""
    return next(state for state in WORST_FIRST if state in states)
