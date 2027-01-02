"""What runs next, and why the rest waits (jobs spec, Scheduling, Datasets
and Concurrency).

Plain functions over the database and a given time. The scheduler will call
them: ``settle`` once, for what the last container left, ``tick`` for what is
due, ``start_next`` for the next step to start, ``finish`` when a step has
ended, or ``stick`` when it could not be stopped. A person's Run now is
``run_now``, and their Cancel is ``cancel``. None of them starts or stops
anything.

Each change is one transaction, which takes SQLite's write lock as it begins,
so two callers can't decide on the same rows. What is logged or sent about it
waits for the commit, and can't undo it.

A job never runs twice at once, Previews aside, and the queue stays bounded:

* As a run is made, a job that is due or asked for is skipped while an
  earlier run of it waits or runs. So each has at most one such step active.
  If a Preview is in its way, or just was, the job isn't skipped: it keeps
  its place in line, once (``keeps_its_place``).
* A producer is added to a run for its data. That it waits or runs elsewhere
  is no reason to skip it: each run makes its own data, so there is at most
  one more step of it per run above.
* A step whose turn comes while a job of its module runs in another run, a
  Preview's included, waits for it, and the steps behind may go ahead. So
  does one that makes data while there may be no room for it (``no_room``).
* A job that may have brought Sync down beside others runs alone the next time
  (``count_sync_crash``). It waits until nothing runs, and as it does, no step
  behind it goes ahead, or its turn might never come.

A job is also skipped when a producer it needs is off or ended badly in this
run, or when a job of its module or of such a producer's could not be stopped
(stuck), as waiting would have no end.

A job that missed a time, or was interrupted, runs once more only if its next
time is far off (``take_turn``). Then its step is a catch-up, and one that is
cut off is not caught up again (``note_interruption``). So no job that brings
Sync or the server down can do it over and over.

A job that crashes three times in a row is paused (``count_crash``): nothing
but a person's Run now or Preview runs it, until one turns it back on
(``turn_on``).
"""

import contextlib
import logging
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from django.db import DatabaseError, connection, transaction
from django.db.models import QuerySet

from parishkit.sync import audit, logbook, notify
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.modules import registry, storage
from parishkit.sync.modules.storage import Refused

from . import catalog, datasets, graph, schedule
from .catalog import Entry
from .graph import JobKey
from .models import (
    ACTIVE,
    ENDS,
    Cut,
    JobClock,
    JobCrashes,
    Kind,
    PreviewDocument,
    PreviewResult,
    Run,
    SharedCrash,
    State,
    Step,
)

LOGGER = logging.getLogger(__name__)

# So many skips in a row raise an alert (jobs spec, Datasets).
SKIPS_ALERT = 3
# But at most one such alert for a job in this time.
ALERT_EVERY = timedelta(hours=24)
# So many crashes in a row pause a job (jobs spec, Paused after three crashes).
PAUSE_AFTER = 3
PAUSED = "is paused, as it crashed three times in a row."
# So many crashes of Sync in this time, each while several steps ran, and it
# runs one at a time again (jobs spec, Crashed beside others).
SHARED_CRASHES, SHARED_WITHIN = 3, timedelta(days=7)
OR_REBOOT = (
    "Or the server itself went down, in a power cut or a restart: Sync can't tell "
    "that here. "
)
ALONE = "runs alone this time, as Sync went down while it ran beside other jobs."
# Who the audit trail names for what the scheduler does by itself.
SCHEDULE = "schedule"
# A job settled later than this from now was settled by a clock since put
# back. A smaller step back only delays a job by as much.
CLOCK_SLACK = timedelta(hours=1)
# A time seen later than this is missed. Every tick comes a little late.
ON_TIME = timedelta(minutes=5)
# A job that missed a time runs at once only if its next is further off.
FAR_OFF = timedelta(hours=2)
# What the log has in place of a Preview's own words, which go after a day.
PRIVATE = "See this Preview's page."
# Why a step ended that was running as Sync did (``settle``).
LEFT_RUNNING = (
    "Sync ended while it was running. It may have finished: check what it did "
    "before you run it again."
)
# The same for a Preview, which changes nothing.
PREVIEW_LEFT = "Sync ended while it was running. Ask for it again if you still need it."
# Why a Preview that waited through an update doesn't run (``is_outdated``).
OUTDATED = (
    "Sync was updated while it waited, and reads these settings another way now. "
    "Preview them again."
)
# Why a step waits while the scheduler can't use the database (``line``).
NO_DATABASE = "Waits until Sync can use its database again."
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
    """Why a queued step can't start now. ``final`` if it never can,
    ``by_preview`` if a Preview is in its way, and ``alone`` if it waits until
    nothing runs, and the steps behind it wait for that too."""

    reason: str
    final: bool = False
    by_preview: bool = False
    alone: bool = False


@dataclass(frozen=True)
class Turn:
    """What becomes of a job that is due, missed a time or was interrupted:
    it runs, as a catch-up or not, or it waits, for the reason in
    ``let_go``."""

    catch_up: bool = False
    let_go: str = ""


@dataclass(frozen=True)
class Line:
    """Where a run stands: its place among the runs that have not started,
    from 1 (None once it has), and why each queued step waits, by its id."""

    place: int | None
    reasons: dict[int, str]


def key_of(step: Step) -> JobKey:
    """A step's job."""
    return JobKey(step.module, step.job)


def told(step: Step, words: str) -> str:
    """What a log or a notification says of a step in the words of its job. A
    Preview's own may name people, and are kept for a day only (``previews``).
    A test finds every place that says such words without this."""
    return PRIVATE if step.preview and words else words


def title(key: JobKey, entries: dict[JobKey, Entry]) -> str:
    """A job's title, or its name once it is no longer installed."""
    return entries[key].title if key in entries else f"{key.module} {key.job}"


@contextlib.contextmanager
def flushed() -> Iterator[None]:
    """A transaction that no power cut can undo once it has committed, nor
    any commit before it. The settings' ``synchronous=NORMAL`` lets the last
    commits be lost, and a job that brought the server down could then start
    again and again: nothing would say that it had.

    SQLite takes the setting only outside a transaction, so this is never
    inside another (``durable``), but for the one a test is wrapped in. What
    changes nothing costs no write.
    """
    wrapped = connection.in_atomic_block
    if not wrapped:
        synchronous("FULL")
    try:
        with transaction.atomic(durable=True):
            yield
    finally:
        if not wrapped:
            # It has committed, or has not: a failure here must not say
            # otherwise. Left as it is, the connection is only slower.
            with contextlib.suppress(DatabaseError):
                synchronous("NORMAL")


def synchronous(level: str) -> None:
    """How far this connection's commits wait for the disk."""
    with connection.cursor() as cursor:
        cursor.execute(f"PRAGMA synchronous={level}")


# ---- Making a run ------------------------------------------------------------


def tick(now: datetime, limit: int = 1) -> Run | None:
    """Queue one run of every job that is due, with the producers they need;
    None when none is. The caller makes sure no update is in progress.
    ``limit`` is how many steps run at a time.

    The jobs whose missed time is let go are skipped steps of the same run,
    for the history, or of one that only says so. The run and the clocks
    change together, so after a power cut there are both or neither.
    """
    zone = parish_zone()
    with flushed():
        entries = catalog.entries()
        turns = due_jobs(entries, zone, now, limit)
        if not turns:
            return None
        due = [key for key, turn in turns.items() if not turn.let_go]
        order, skips = weigh(due, entries)
        return add(Kind.SCHEDULE, due, order, now, skips=skips, turns=turns)


def parish_zone() -> ZoneInfo | None:
    """The parish's time zone, or None if this server doesn't know the one
    saved, as when an update's zone data dropped its name.

    Nothing is due then. Another zone would run jobs at the wrong times, and
    an exception at every tick would restart Sync for ever. No job's turn is
    settled meanwhile, so once a zone is chosen each job has missed its
    times, as if Sync had been down. Run now needs no zone and goes on.
    """
    global _reported_zone
    name = CoreSettings.load().zone
    try:
        zone = schedule.zone(name)
    except schedule.UnknownZone as unknown:
        if name != _reported_zone:
            _reported_zone = name
            alert(
                logging.ERROR,
                "No scheduled job can run",
                str(unknown),
            )
        return None
    _reported_zone = None
    return zone


def alert(level: int, subject: str, body: str) -> None:
    """Tell the administrators, after the commit. A failure to do so is
    logged, never raised: what it is about has been stored."""
    transaction.on_commit(lambda: notify.send(level, subject, body), robust=True)


def due_jobs(
    entries: dict[JobKey, Entry], zone: ZoneInfo | None, now: datetime, limit: int
) -> dict[JobKey, Turn]:
    """The jobs whose schedule had a time since they were last settled, or
    that were interrupted, in the fixed order, and what becomes of each
    (``take_turn``). All are settled up to now. None is without a zone, but
    jobs turned on or off are still noted.

    However many times a job missed, it has one turn. A changed parish time
    zone counts from the last one: no day is lost, though the day of the
    change can have two.

    A job without a schedule is never due: it makes data for others. Nor is
    one that is paused, and as one that is off it loses its clock.

    A job that is new, was turned on, or has another schedule starts from
    now. It missed nothing, since it was not to run before.

    One with a step that waits in the queue, such as in a run that had not
    started when Sync ended, missed nothing either: that step stands for the
    times that passed. A time that comes just now is skipped as any is
    (``weigh``), unless a Preview is in that step's way, or just was: then it
    stands for this one too, and nothing is wrong with the job.
    """
    clocks = {JobKey(c.module, c.job): c for c in JobClock.objects.all()}
    waiting: dict[JobKey, Step] = {}
    for step in queued_steps():
        if not step.preview:
            waiting.setdefault(key_of(step), step)
    turns = {}
    for key, entry in entries.items():
        if not entry.on or entry.paused or entry.schedule is None:
            continue
        clock = clocks.pop(key, None)
        text = entry.schedule.text
        if clock is None or clock.schedule != text:
            fresh = {
                "schedule": text,
                "settled_at": now,
                "skips": 0,
                "interrupted": Cut.NO,
            }
            JobClock.objects.update_or_create(
                module=key.module, job=key.job, defaults=fresh
            )
            continue
        if clock.settled_at > now + CLOCK_SLACK:
            clock.settled_at, clock.skips = now, 0
            clock.save(update_fields=["settled_at", "skips"])
        if zone is None:
            continue
        last = entry.schedule.last_due(now, zone)
        if last <= clock.settled_at and clock.interrupted == Cut.NO:
            continue
        turn = take_turn(entry.schedule, clock, last, zone, now)
        if key not in waiting or (
            turn == Turn() and not keeps_its_place(waiting[key], entries, limit)
        ):
            turns[key] = turn
        # Never back, or the times that a clock put back shows again would run.
        clock.settled_at = max(now, clock.settled_at)
        clock.interrupted = Cut.NO
        clock.save(update_fields=["settled_at", "interrupted"])
    # What is left is off, paused, no longer installed, or has no schedule now.
    JobClock.objects.filter(pk__in=[clock.pk for clock in clocks.values()]).delete()
    return turns


def keeps_its_place(step: Step, entries: dict[JobKey, Entry], limit: int) -> bool:
    """Whether a job whose step waits keeps its place in line as its next time
    comes, rather than being skipped: a Preview has taken a place that its run
    could have, or runs a job of the same module, or stands before it, or has
    ended and left it a place. Not if something else keeps its run back.

    Other jobs may stand before it as well. They wait for the Preview too, so
    this rather skips too little."""
    running = running_steps()
    busy = [other for other in running if not other.stuck]
    queued = list(queued_steps())
    first = next(other for other in queued if other.run_id == step.run_id)
    hold = hold_on(first, entries, running)
    if hold is not None:
        return hold.by_preview
    if len(busy) >= limit:
        return sum(not other.preview for other in busy) < limit
    if ahead := waits_alone(queued, entries, running, before=first):
        return ahead[1].by_preview
    before = [other for other in queued if other.run_id < step.run_id]
    # A Preview may be between two of its steps.
    if any(other.preview for other in before):
        return True
    # One may have ended in this very pass, whose starts come after its tick.
    over = Step.objects.filter(preview=True, ended_at__gte=step.run.queued_at)
    able = sum(hold_on(other, entries, running) is None for other in before)
    return able < limit - len(busy) and over.exists()


def take_turn(
    times: schedule.Schedule,
    clock: JobClock,
    last: datetime,
    zone: ZoneInfo,
    now: datetime,
) -> Turn:
    """What becomes of a job's turn (jobs spec, Missed times), where ``last``
    is the last time its schedule had.

    Seen on time, it simply runs, whatever was missed before. Otherwise it is
    caught up, unless its next time is near. A catch-up that was cut off is
    used up, and the job waits however far its next time is; but a time that
    it missed after that one counts by itself.
    """
    came = last > clock.settled_at
    if came and now - last <= ON_TIME:
        return Turn()
    following = times.next_due(max(now, clock.settled_at), zone)
    used_up = clock.interrupted == Cut.USED_UP and not came
    if following - now > FAR_OFF and not used_up:
        return Turn(catch_up=True)
    if used_up:
        why = "Its catch-up run was interrupted."
    elif clock.interrupted == Cut.YES:
        why = "It was interrupted."
    else:
        why = f"It was due {at(last, now, zone)}, but Sync couldn't start it then."
    return Turn(let_go=f"{why} It runs next {at(following, now, zone)}.")


def at(moment: datetime, now: datetime, zone: ZoneInfo) -> str:
    """A time on the parish's clocks, with its date unless that is today's."""
    local = moment.astimezone(zone)
    clock = f"at {schedule.clock_words(local.time())}"
    if local.date() == now.astimezone(zone).date():
        return clock
    return f"on {local:%A, %B} {local.day} {clock}"


def run_now(key: JobKey, actor: str, now: datetime) -> Run:
    """Queue a run of one job for a person, with the producers it needs.

    Refused, rather than recorded as skipped, when it can't run: the person
    is there to be told. A job that is paused does run, so that they can see
    whether what made it crash is gone.
    """
    with transaction.atomic():
        entries = catalog.entries()
        if refused := refusal(key, entries):
            raise refused
        order, _ = weigh([key], entries)
        run = add(Kind.MANUAL, [key], order, now, actor=actor)
        audit.record(
            "job.run_now",
            actor=actor,
            target=f"{key.module} {key.job}",
            module=key.module,
            details={"run": run.pk},
        )
    return run


def refusal(key: JobKey, entries: dict[JobKey, Entry]) -> Refused | None:
    """Why a person can't run a job now, or None if they can."""
    if key not in entries:
        return Refused("unknown", "Sync has no such job.")
    if not entries[key].on:
        return Refused("off", f"{entries[key].title} is off.")
    _, skips = weigh([key], entries, stored=False)
    return Refused("blocked", skips[key]) if key in skips else None


def weigh(
    asked: Collection[JobKey], entries: dict[JobKey, Entry], *, stored: bool = True
) -> tuple[list[JobKey], dict[JobKey, str]]:
    """The jobs of a run that is not a Preview, in order, and why each that
    has to be skipped is (the module's rules above), in words to be ``stored``
    or for a person who reads them at once."""
    active = active_steps()
    order = graph.plan(asked)
    skips: dict[JobKey, str] = {}
    for key in order:
        name, step = entries[key].title, active.get(key)
        stuck = stuck_in(key.module, active.values())
        if not entries[key].on:
            skips[key] = f"{name} is off."
        elif stuck is not None:
            skips[key] = still_active(title(key_of(stuck), entries), stuck)
        elif step is not None and key in asked:
            skips[key] = still_active(name, step, "was" if stored else "is")
        elif entries[key].paused and key not in asked:
            # Only a person asks for one that is paused (``due_jobs``).
            skips[key] = f"{name} {PAUSED}"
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


def active_steps() -> dict[JobKey, Step]:
    """Each job's step that runs, or else the first that waits. Previews don't
    count."""
    active: dict[JobKey, Step] = {}
    steps = Step.objects.filter(state__in=ACTIVE, preview=False).order_by("id")
    for step in steps.select_related("run"):
        # Its running step says more than one that waits.
        if step.state == State.RUNNING or key_of(step) not in active:
            active[key_of(step)] = step
    return active


def stuck_in(module: str, steps: Iterable[Step]) -> Step | None:
    """The step of a module's job that could not be stopped, if there is one.
    None of its jobs can start beside it, and it may never end. A Preview's
    holds nothing up: it writes nothing."""
    stuck = (each for each in steps if each.stuck and not each.preview)
    return next((each for each in stuck if each.module == module), None)


def held_up_by_stuck(module: str) -> str:
    """Which jobs can't run beside a stuck one of this module, as the start of a
    sentence that says until when."""
    readers = ", and none that needs its data," if datasets_made(module) else ""
    return f"No job of this module{readers} runs"


def still_active(name: str, step: Step, verb: str = "was") -> str:
    """Why a job can't be queued or started beside its own active step. What is
    stored is read after that step has ended, so it says "was"."""
    if step.stuck:
        return (
            f"{name} could not be stopped in run {step.run_id} and may still be "
            "running."
        )
    doing = "running" if step.state == State.RUNNING else "waiting to start"
    return f"{name} {verb} still {doing} in run {step.run_id}."


def lacks(
    producer: JobKey, state: str, reason: str, entries: dict[JobKey, Entry]
) -> str:
    """Why a job is skipped when one it needs the data of gave none: the first
    cause alone. A producer that was skipped has it from its own producer."""
    if state == State.SKIPPED and reason:
        return reason
    words = f"{title(producer, entries)} {ENDED[state]}"
    return f"{words}: {reason}" if reason else f"{words}."


def add(
    kind: Kind,
    asked: Collection[JobKey],
    order: Iterable[JobKey],
    now: datetime,
    *,
    actor: str = "",
    skips: dict[JobKey, str] | None = None,
    turns: dict[JobKey, Turn] | None = None,
) -> Run:
    """Store a run with a step for each job in ``order``, those in ``skips``
    already skipped. A Preview's order is ``graph.plan``'s, with no skips:
    it checks neither what is running nor what is on.

    ``turns`` are a tick's: which of the jobs are caught up, and those that
    are let go, whose skipped steps come last.
    """
    skips, turns = skips or {}, turns or {}
    let_go = {key: turn.let_go for key, turn in turns.items() if turn.let_go}
    with transaction.atomic():
        run = Run.objects.create(kind=kind, actor=actor, queued_at=now)
        steps = [
            Step.objects.create(
                run=run,
                position=position,
                module=key.module,
                job=key.job,
                asked=key in asked or key in let_go,
                catch_up=key in turns and turns[key].catch_up,
                preview=kind == Kind.PREVIEW,
                state=State.QUEUED,
            )
            for position, key in enumerate([*order, *let_go], 1)
        ]
        for step in steps:
            key = key_of(step)
            if key in skips:
                skip(step, skips[key], now)
            elif key in let_go:
                skip(step, let_go[key], now, counts=False)
        end_if_done(run, now)
    return run


# ---- The next step -----------------------------------------------------------


def start_next(now: datetime, limit: int, *, new_runs: bool = True) -> Step | None:
    """Mark the next step ``running`` and return it, or None if none can
    start: first in, first out, with at most ``limit`` steps running.

    Steps that can never start are skipped on the way, such as those of a
    module an update removed.

    Without ``new_runs``, as during an update, only a run that has started
    goes on.

    That a step is ``running`` is on the disk before it starts. Or a job that
    brings the server down would be found still queued, and start again at
    each boot.
    """
    with flushed():
        entries = catalog.entries()
        running = running_steps()
        if slots_taken(running) >= limit:
            return None
        # Skipping a step can end others, so the queue is read again.
        while True:
            for step in queued_steps(new_runs=new_runs):
                hold = hold_on(step, entries, running)
                if hold is None:
                    return start(step, now)
                if hold.final:
                    skip(step, hold.reason, now)
                    skip_consumers(step, entries, now)
                    end_if_done(step.run, now)
                    break
                if hold.alone:
                    return None
            else:
                return None


def running_steps() -> list[Step]:
    """Every step that is running, stuck ones and Previews included."""
    return list(Step.objects.filter(state=State.RUNNING).order_by("id"))


def slots_taken(running: list[Step]) -> int:
    """How many of them count toward the limit: a stuck one doesn't."""
    return sum(not step.stuck for step in running)


def queued_steps(*, new_runs: bool = True) -> Iterable[Step]:
    """The queue: runs in the order they came, each run's steps in theirs. A
    run that is being cancelled starts nothing more."""
    found = Step.objects.filter(state=State.QUEUED, run__cancel_at=None)
    if not new_runs:
        found = found.filter(run__started_at__isnull=False)
    return found.select_related("run").order_by("run_id", "position")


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
    if step.preview and is_outdated(step):
        return Hold(OUTDATED, final=True)
    others = {key_of(other): other for other in step.run.steps.all()}
    for producer in graph.producers(key):
        other = others.get(producer)
        if other is None:
            # An update changed which job makes the data.
            return Hold(
                f"{name} needs data from {title(producer, entries)}, which this "
                "run doesn't have.",
                final=True,
            )
        if other.stuck:
            return Hold(lacks(producer, other.state, other.reason, entries), final=True)
        if other.state in ACTIVE:
            return Hold(f"Starts when {title(producer, entries)} in this run finishes.")
        if other.state != State.SUCCEEDED:
            return Hold(lacks(producer, other.state, other.reason, entries), final=True)
    if stuck := stuck_in(key.module, running):
        words = still_active(title(key_of(stuck), entries), stuck)
        return Hold(words, final=True)
    for other in running:
        if other.module == key.module and not other.stuck:
            where = f"run {other.run_id}{', a Preview,' if other.preview else ''}"
            return Hold(
                f"Waits for {title(key_of(other), entries)} in {where} to finish.",
                by_preview=other.preview,
            )
    return no_company(step, entries, running) or no_room(step, running)


def no_company(
    step: Step, entries: dict[JobKey, Entry], running: list[Step]
) -> Hold | None:
    """Why a step can't start beside those that run, as it or one of them has to
    run alone, or None. A stuck one doesn't count, as it may never end. Nor does
    a Preview have to run alone, but it keeps out of the way of one that has."""

    def alone(each: Step) -> bool:
        key = key_of(each)
        return not each.preview and key in entries and entries[key].alone

    going = [other for other in running if not other.stuck]
    for other in going:
        if alone(other):
            name = title(key_of(other), entries)
            return Hold(f"Waits for {name} in run {other.run_id}. It {ALONE}")
    if going and alone(step):
        return Hold(
            f"Waits for {names_of(going, entries)} to finish. It {ALONE}",
            by_preview=any(other.preview for other in going),
            alone=True,
        )
    return None


def waits_alone(
    queued: Iterable[Step],
    entries: dict[JobKey, Entry],
    running: list[Step],
    *,
    before: Step,
) -> tuple[Step, Hold] | None:
    """The step in line before this one that waits until nothing runs, so that
    this one waits too, or None."""
    if not any(entry.alone for entry in entries.values()):
        return None
    for step in queued:
        if step == before:
            break
        hold = hold_on(step, entries, running)
        if hold is not None and hold.alone:
            return step, hold
    return None


def no_room(step: Step, running: list[Step]) -> Hold | None:
    """Why a step that makes data waits until other runs' is gone, or None.

    It starts only if the most that it may write fits beside what there is and
    the most that the producers now running may write. So no job can fail
    because others' data takes the room. While nothing runs it starts in any
    case, as waiting could then have no end.
    """
    going = [other for other in running if not other.stuck]
    most = most_written(step)
    if not most or not going:
        return None
    kept = datasets.kept()
    taken = sum(kept.values()) + sum(map(most_written, going))
    # As ``datasets`` counts when it finds that there is no room.
    if taken + most <= datasets.MAX_IN_ALL - datasets.LOOK_EVERY:
        return None
    runs = [int(run) for run in kept if run.isdecimal()]
    previews = Run.objects.filter(pk__in=runs, kind=Kind.PREVIEW).exists()
    return Hold(
        "Waits until other runs have ended: their data takes the room that it needs.",
        by_preview=previews or any(o.preview for o in going if most_written(o)),
    )


def most_written(step: Step) -> int:
    """How many bytes of data for others a step may write at most."""
    return datasets_made(step.module) * datasets.MAX_DATASET


def datasets_made(module: str) -> int:
    """How many datasets a module makes for others."""
    try:
        return len(registry.get(module).produces)
    except registry.UnknownModule:
        return 0


def is_outdated(step: Step) -> bool:
    """Whether an update of Sync changed what a Preview's document means while
    it waited."""
    document = PreviewDocument.objects.filter(run=step.run_id).first()
    if document is None or document.config_version is None:
        return False
    try:
        installed = registry.get(document.module)
    except registry.UnknownModule:
        return True
    return installed.config_version != document.config_version


def start(step: Step, now: datetime) -> Step:
    """Mark a step ``running``, and its run if this is the first. A job that
    starts is no longer being skipped, and has nothing to catch up."""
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
        JobClock.objects.filter(module=step.module, job=step.job).update(
            skips=0, interrupted=Cut.NO
        )
    return step


def names_of(steps: list[Step], entries: dict[JobKey, Entry]) -> str:
    """Their jobs, in a sentence: "A", "A and B" or "A, B and C"."""
    names = [title(key_of(step), entries) for step in steps]
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


def no_slot(running: list[Step], limit: int, entries: dict[JobKey, Entry]) -> str:
    """That the limit is reached, and by which jobs."""
    most = "one job" if limit == 1 else f"{limit} jobs"
    going = [step for step in running if not step.stuck]
    verb = "is" if len(going) == 1 else "are"
    return (
        f"Waits for its turn: Sync runs {most} at a time, and "
        f"{names_of(going, entries)} {verb} running."
    )


def line(
    run: Run, limit: int, *, failing: bool = False, updating: bool = False
) -> Line:
    """A queued run's place, and why each of its queued steps waits.

    While the scheduler is ``failing`` (``Loop.failing``), a step that is still
    ``running`` here may have ended, so no reason may name it. While Sync is
    ``updating`` (``maintenance.active``), a run that hasn't started waits for
    that, whatever else is in its way."""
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
        if failing and not (hold is not None and hold.final):
            reasons[step.pk] = NO_DATABASE
        elif updating and run.started_at is None and not (hold and hold.final):
            reasons[step.pk] = "It waits until the update of Sync has ended."
        elif hold is not None:
            reasons[step.pk] = hold.reason
        elif full:
            reasons[step.pk] = no_slot(running, limit, entries)
        elif ahead := waits_alone(
            queued_steps(new_runs=not updating), entries, running, before=step
        ):
            other, _ = ahead
            name = title(key_of(other), entries)
            reasons[step.pk] = (
                f"Waits until {name} in run {other.run_id} has run. It {ALONE}"
            )
        else:
            reasons[step.pk] = "Starts next."
    return Line(place, reasons)


# ---- After a restart ---------------------------------------------------------


def settle(
    now: datetime, *, crashed: bool = False, rebooted: bool | None = False
) -> list[Step]:
    """End what the last container left, and return the steps that were
    running in it: nothing of them is left to stop.

    If Sync ``crashed``, or the server went down, each of them may be why
    (``count_sync_crash``). A stuck one has been counted already. ``rebooted``:
    whether the server went down, or None if nobody knows.

    The caller does this once, before the first ``tick`` and ``start_next``.
    Until then a step left ``running`` holds its job and a slot, or the later
    steps of its run could start, whose datasets are gone.

    The steps of a run that had started are ``interrupted``, also when none
    of them was running. A run that had not started stays in the queue, a
    Preview as well: whoever asked for it finds its result for a day.
    """
    with transaction.atomic():
        left = running_steps()
        if crashed and slots_taken(left) > 1 and not rebooted:
            count_shared_crash(now, sure=rebooted is not None)
        for step in left:
            # A stuck step's own reason says more: it was being stopped.
            reason = PREVIEW_LEFT if step.preview else LEFT_RUNNING
            reason = None if step.stuck else reason
            counts = crashed and not step.stuck and count_sync_crash(step, left)
            finish(step, State.INTERRUPTED, now, reason=reason, crashed=counts)
        for run in Run.objects.filter(started_at__isnull=False, ended_at=None):
            interrupt(run, now)
    return left


def cut_off(now: datetime) -> None:
    """End each run that had started and of which no step runs just now, as an
    update has waited as long as it may. A run with a step that runs ends with
    that step (``follow``), which is being stopped."""
    with transaction.atomic():
        busy = {step.run_id for step in running_steps() if not step.stuck}
        begun = Run.objects.filter(started_at__isnull=False, ended_at=None)
        for run in begun.exclude(pk__in=busy):
            interrupt(run, now)


def interrupt(run: Run, now: datetime) -> None:
    """End the steps of a run that wait, as nothing of it runs any more."""
    note_interruption(run)
    end_queued(run, State.INTERRUPTED, now)
    end_if_done(run, now)


def note_interruption(run: Run, ending: Step | None = None) -> None:
    """Note on the clock of each due job of a run that it is being cut off,
    so that the next tick can catch it up. This comes before any step of the
    run ends, as it goes by which were running. Those that end are the queued
    ones, and ``ending`` if it is a running one.

    A catch-up is used up if its own step was running, or that of a job whose
    data it needs. One whose turn had not come keeps it, or a job behind one
    that always crashes would never run. If nothing was running, every one is
    used up, or a run could be cut off for ever without any change.

    Run now and Previews don't count, as a person sees what became of them;
    nor does a run that a person cancelled, nor a stuck step, which a person
    was told to look at.
    """
    if run.kind != Kind.SCHEDULE or run.cancel_at is not None:
        return
    steps = list(run.steps.all())
    running = {key_of(step) for step in steps if step.state == State.RUNNING}
    for step in steps:
        ends = step == ending and not step.stuck
        if not (ends or step.state == State.QUEUED):
            continue
        # A job that is no longer installed has no plan, and soon no clock. One
        # that is there only for its data never has one.
        needs = {key_of(step), *graph.plan([key_of(step)])}
        used_up = step.catch_up and (not running or bool(needs & running))
        JobClock.objects.filter(module=step.module, job=step.job).update(
            interrupted=Cut.USED_UP if used_up else Cut.YES
        )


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
    crashed: bool = False,
) -> bool:
    """Record how a running step ended, and what follows for its run
    (``follow``) and its job: whether it is paused now, as this was one crash
    too many. What isn't given stays as it was recorded before."""
    if state not in ENDS:
        raise ValueError(f"{state!r} is not an end")
    given = {
        "reason": reason,
        "summary": summary,
        "counts": counts,
        "peak_memory": peak_memory,
    }
    with transaction.atomic():
        if state == State.INTERRUPTED:
            note_interruption(Run.objects.get(pk=step.run_id), step)
        changed = Step.objects.filter(pk=step.pk, state=State.RUNNING).update(
            state=state,
            ended_at=now,
            stuck=False,
            **{name: value for name, value in given.items() if value is not None},
        )
        if not changed:
            raise ValueError(f"step {step.pk} is not running")
        step.refresh_from_db()
        # Before its consumers are skipped, as those of a paused job don't count.
        paused = crashed and count_crash(step, now)
        if state == State.SUCCEEDED and not step.preview:
            crashes_of(key_of(step)).filter(paused_at=None).delete()
        follow(step, state, now)
    return paused


def stick(
    step: Step, state: State, now: datetime, *, reason: str = LEFT_BEHIND
) -> bool:
    """Record that a running step could not be stopped. It counts as a crash,
    whatever it was being stopped for; returned is as ``finish`` does.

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
        if state == State.INTERRUPTED:
            # The steps that wait end with it. It doesn't, and isn't noted.
            note_interruption(Run.objects.get(pk=step.run_id))
        changed = Step.objects.filter(pk=step.pk, state=State.RUNNING).update(
            stuck=True, reason=reason
        )
        if not changed:
            raise ValueError(f"step {step.pk} is not running")
        # Its run may have no end for long, and a Preview's words go by this.
        PreviewResult.objects.filter(run=step.run_id).update(stuck_at=now)
        step.refresh_from_db()
        paused = count_crash(step, now)
        follow(step, state, now)
    return paused


# ---- Crashes -----------------------------------------------------------------


def crashes_of(key: JobKey) -> QuerySet[JobCrashes]:
    """A job's crashes in a row, if it has any."""
    return JobCrashes.objects.filter(module=key.module, job=key.job)


def count_sync_crash(step: Step, left: list[Step]) -> bool:
    """Whether a crash of Sync counts as one of a step's job. ``left`` is all
    that was running.

    Beside others, a healthy job would be paused for its neighbour's fault. So
    the first time it doesn't count: each of them runs alone from then on,
    until it succeeds. One that brings Sync down alone is the cause, and that
    counts. A Preview counts neither way, but may be the cause as well.
    """
    if step.preview or len(left) == 1:
        return True
    key = key_of(step)
    row, _ = JobCrashes.objects.get_or_create(module=key.module, job=key.job)
    # It ran alone already, if perhaps beside one that couldn't be stopped.
    if row.alone:
        return True
    row.alone = True
    row.save(update_fields=["alone"])
    return False


def count_shared_crash(now: datetime, *, sure: bool) -> None:
    """Note a crash of Sync while several steps ran. After the third within a
    week Sync runs one at a time, with an alert and an audit record: jobs that
    are fine alone, but too much for the server together, would else bring it
    down again and again, and none would ever be paused. A restart of the server
    isn't counted here, as a power cut says nothing of the jobs. ``sure``: this
    was none."""
    if CoreSettings.run_limit() == 1:
        return  # It was lowered as they ran.
    SharedCrash.objects.filter(at__lt=now - SHARED_WITHIN).delete()
    SharedCrash.objects.create(at=now)
    if SharedCrash.objects.count() < SHARED_CRASHES:
        return
    SharedCrash.objects.all().delete()
    CoreSettings.objects.filter(pk=1).update(concurrent_runs=1)
    audit.record("settings.set", actor=SCHEDULE, details={"concurrent_runs": 1})
    alert(
        logging.ERROR,
        "Sync runs one job at a time again",
        "Sync went down three times within a week while several jobs were running. "
        "Together they may need more memory than this server has. "
        f"{'' if sure else OR_REBOOT}So from now on "
        "one job runs at a time. You can change that in Settings, under Jobs.",
    )


def count_crash(step: Step, now: datetime) -> bool:
    """Count a crash of a step's job, in the transaction that records its end.
    The third in a row pauses the job, with an alert and an audit record, and
    this returns True. What waits of the job then is skipped at once, but for
    what a person asked for: it would hold up their Run now, or start late
    once they turn the job back on.

    Only a success ends the row: a failure that the job reports itself, a
    stop or a skip says nothing about it. Runs by hand count both ways, but
    while the job is paused nothing does; a Preview never does.
    """
    if step.preview:
        return False
    key = key_of(step)
    row, _ = JobCrashes.objects.get_or_create(module=key.module, job=key.job)
    if row.paused_at is not None:
        return False
    row.crashes += 1
    if row.crashes >= PAUSE_AFTER:
        row.paused_at = now
    row.save(update_fields=["crashes", "paused_at"])
    if row.paused_at is None:
        return False
    audit.record(
        "job.pause",
        actor=SCHEDULE,
        target=f"{key.module} {key.job}",
        module=key.module,
        details={"run": step.run_id, "crashes": row.crashes},
    )
    entries = catalog.entries()
    waits = Step.objects.filter(
        module=key.module, job=key.job, state=State.QUEUED, preview=False
    )
    for other in waits.exclude(asked=True, run__kind=Kind.MANUAL):
        skip(other, f"{title(key, entries)} {PAUSED}", now)
        skip_consumers(other, entries, now)
        end_if_done(other.run, now)
    body = (
        f"Run {step.run_id}: {told(step, step.reason)} It has now crashed, or Sync "
        "went down while it ran, three times in a row. Sync doesn't run it by "
        "itself any more, until you turn it back on, on the Runs page. You can still "
        "run it there by hand, to see whether it works again."
    )
    waiting = [
        entry.title
        for other, entry in entries.items()
        if other != key and entry.on and key in graph.plan([other])
    ]
    if waiting:
        body += (
            f" These need its data, and are skipped until then: {', '.join(waiting)}."
        )
    alert(logging.ERROR, f"{title(key, entries)} is paused", body)
    return True


def turn_on(key: JobKey, actor: str) -> bool:
    """Turn a paused job back on for a person, with the audit record. False if
    it isn't paused. It starts afresh, as one that was off: with no crashes,
    and it missed nothing."""
    with transaction.atomic():
        if not crashes_of(key).filter(paused_at__isnull=False).delete()[0]:
            return False
        # The next tick may not have come since the pause, to do this.
        JobClock.objects.filter(module=key.module, job=key.job).delete()
        audit.record(
            "job.turn_on",
            actor=actor,
            target=f"{key.module} {key.job}",
            module=key.module,
        )
    return True


# ---- The end of a run --------------------------------------------------------


def cancel(run: Run, actor: str, now: datetime, *, unstarted: bool = False) -> bool:
    """Save a person's request to cancel a run, and return whether there was
    anything to save. Pages use ``Loop.cancel``, which also stops the step.

    Nothing more of the run starts. While a step of it runs, ``finish`` or
    ``stick`` ends the rest. With none running, or only stuck ones, neither
    may ever come, so the rest ends here. The first request stays, and a run
    that has ended is left as it is, and so is one that has started if the
    person was asked about one that hadn't (``unstarted``).
    """
    with transaction.atomic():
        open_runs = Run.objects.filter(pk=run.pk, ended_at=None, cancel_at=None)
        if unstarted:
            open_runs = open_runs.filter(started_at=None)
            if not open_runs.exists():
                return False
        saved = open_runs.update(cancel_at=now, cancel_actor=actor)
        run.refresh_from_db()
        running = run.steps.filter(state=State.RUNNING, stuck=False)
        if run.ended_at is None and not running.exists():
            end_queued(run, State.CANCELLED, now)
            end_if_done(run, now)
    return bool(saved)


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


def skip(step: Step, reason: str, now: datetime, *, counts: bool = True) -> None:
    """Mark a queued step skipped, log it, and count it if it was due. A time
    that is let go doesn't count, as nothing is wrong with the job."""
    # A step already skipped through another producer is left as it is.
    if not Step.objects.filter(pk=step.pk, state=State.QUEUED).update(
        state=State.SKIPPED, ended_at=now, reason=reason
    ):
        return
    step.state, step.ended_at, step.reason = State.SKIPPED, now, reason
    transaction.on_commit(lambda: log_skip(step, reason), robust=True)
    if counts and step.run.kind == Kind.SCHEDULE and step.asked:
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
        LOGGER.warning("Skipped: %s", told(step, reason))


def waits_for_a_pause(key: JobKey, entries) -> bool:
    """Whether a job or one that it needs is paused and says so itself, so that
    skips for it need no alert. A paused job that was turned off says nothing
    any more."""
    return any(
        entries[needed].paused and entries[needed].on for needed in graph.plan([key])
    )


def count_skip(step: Step, reason: str, now: datetime) -> None:
    """Count a skipped turn. The third in a row raises an alert, unless the
    job raised one in the last day; a row that goes on raises the next.

    Not while the job or one it needs is paused (``waits_for_a_pause``)."""
    entries, key = catalog.entries(), key_of(step)
    if waits_for_a_pause(key, entries):
        return
    clock = JobClock.objects.filter(module=step.module, job=step.job).first()
    if clock is None:
        return
    clock.skips += 1
    clock.unreported += 1
    # Either way round, so a clock put back can't hold alerts up for long.
    quiet = clock.alerted_at and abs(now - clock.alerted_at) < ALERT_EVERY
    if clock.skips >= SKIPS_ALERT and not quiet:
        body = told(step, reason)
        if clock.alerted_at:
            body += f" It was skipped {clock.unreported} times since the last alert."
        name = title(key, entries)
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
