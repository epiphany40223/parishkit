"""The job: reads every calendar, decides, and answers what waits.

All calendars are read before anything is answered, as the limit on declined
reservations counts over all of them. A calendar that can't be used is left
alone and the others go on; the run then fails at its end, with the reason.

Who booked and an event's title stand in two places: a Preview's list, and the
log line of an answer. Nothing else that the job says may hold them.
"""

import hashlib
import time
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from itertools import islice

from django.utils import timezone

from parishkit.sync.jobs.context import Context, MissingReference, StepFailed
from parishkit.sync.modules import missing, names
from parishkit.sync.modules.lookups import Failed
from parishkit.sync.modules.references import Use
from parishkit.sync.modules.table import plural

from . import trial
from .decide import Answer, Decision, Plan, decide, declined
from .events import WAITING, Event, shown
from .google import Gone, Google, Sent, Unusable

READING = 5 * 60  # seconds for reading all calendars
RUN = 10 * 60  # seconds for the whole run, below the job's own limit
# The most invitations of one calendar that are remembered as logged, so that
# each run doesn't log them again. More are only counted.
MOST_LEFT = 500
# These begin the keys under which marks of a calendar's events are kept: those
# left for a person, and those of which Google said that they had changed.
LEFT, CHANGED = "left ", "changed "

NO_DOMAIN = "Enter at least one domain under Who may book. Nothing was answered."
NOTHING = "Nothing was answered."
LATER = "The next run decides on them."


@dataclass
class Room:
    """One calendar of the settings, by what people call it. ``plan`` is None
    until it was read."""

    record: str
    calendar: str
    name: str
    conflicts: bool
    plan: Plan | None = None


@dataclass
class Tally:
    """What became of the invitations. ``later`` are those that changed while
    the job ran, or that wait for one that did. ``faults`` say what was wrong
    with a calendar, a sentence or two for each."""

    accepted: int = 0
    declined: int = 0
    later: int = 0
    refused: int = 0
    faults: list[str] = field(default_factory=list)


def run(ctx: Context) -> str:
    """Answer what waits on the calendars, or in a Preview list what would be
    answered. Returns the run's summary."""
    began = time.monotonic()
    rooms = rooms_of(ctx)
    if not ctx.preview:
        forget(ctx, rooms)
    if not rooms:
        return "There are no calendars yet."
    if not ctx.config.domains:
        raise StepFailed(NO_DOMAIN)
    used = trial.used(ctx)
    if used and not ctx.preview:
        return f"{NOTHING} {used}"  # no failure, which each run would repeat
    calendars = len(ctx.config.calendars)  # all, also in a Preview of one
    if not ctx.preview and (held := trial.too_much(calendars)):
        raise StepFailed(f"{NOTHING} {held}")
    google = Google(ctx.credentials["google"], alive=ctx.heartbeat)
    tally = Tally()
    any_gone = read(ctx, google, rooms, tally, began + READING)
    plans = [room.plan for room in rooms if room.plan]
    most, many = ctx.config.most_declines, declined(plans)
    over = many > most
    answers = sum(1 for _ in of(rooms, Answer.ACCEPT, Answer.DECLINE))
    held = trial.too_much(calendars, answers) or used
    if ctx.preview:
        would(ctx, rooms, tally)
    elif over:
        told = (
            f"{NOTHING} {plural(many, 'reservation')} would be declined, and the "
            f"limit is {most}. Look at the Preview. If it is right, raise the limit."
        )
        raise StepFailed(" ".join([told, *some(tally.faults)]))
    elif held:
        # The settings have one calendar then, and it can be used.
        raise StepFailed(f"{NOTHING} {held}")
    else:
        answer(ctx, google, rooms, tally, began + RUN)
        note_left(ctx, rooms)
    first, *more = summary(ctx, rooms, tally, many if over else 0, held)
    faults = [*some(tally.faults)]
    # A long reason is cut at its end.
    said = [first, *faults] if first == NOTHING else [*faults, first]
    said = " ".join([*said, *more])
    if not ctx.preview and (tally.faults or tally.refused or any_gone):
        # What is gone is named before this (``jobs.missing.reported``).
        raise StepFailed(said)
    return said  # a Preview that fails would show no list


def rooms_of(ctx: Context) -> list[Room]:
    """The calendars to look at: all, or the one that a Preview is of."""
    wanted = [
        one for one in ctx.config.calendars if ctx.preview_record in (None, one.id)
    ]
    uses = {one.id: Use("calendar", one.calendar) for one in wanted}
    known = names.current(uses.values())
    return [
        Room(
            one.id,
            one.calendar,
            missing.cut(known.get(uses[one.id], one.calendar)),
            one.conflicts,
        )
        for one in wanted
    ]


def some(faults: list[str]) -> Iterator[str]:
    """The first faults, as a reason has a limit, and how many more."""
    yield from faults[: missing.NAMED]
    if (more := len(faults) - missing.NAMED) > 0:
        yield f"And {more} more can't be used."


# ---- Reading -----------------------------------------------------------------


def read(
    ctx: Context, google: Google, rooms: list[Room], tally: Tally, ends: float
) -> bool:
    """Read each calendar and decide on it. Returns whether any is gone."""
    now, zone = timezone.now(), ctx.zone
    phase = ctx.phase("Reading the calendars", total=len(rooms), unit="calendars")
    any_gone, seen = False, 0
    for room in rooms:
        try:
            with looking_up(ctx, room):
                found = google.events(room.calendar, now=now, zone=zone, ends=ends)
        except MissingReference:
            any_gone = True
        except Unusable as error:
            name = room.name
            if isinstance(error, Gone) and name != missing.cut(room.calendar):
                name = f"{name} ({missing.cut(room.calendar)})"
            tally.faults.append(f"{name} was left alone. {error.words}")
        except Failed as error:
            said = [f"{NOTHING} {error.words}", *some(tally.faults)]
            raise StepFailed(" ".join(said)) from None
        else:
            seen += len(found)
            room.plan = decide(
                found,
                domains=ctx.config.domains,
                conflicts=room.conflicts,
                now=now,
            )
            if room.plan.blocked:
                tally.faults.append(
                    f"{room.name} was left alone, as {unreadable(room)}. Correct it "
                    "in the calendar."
                )
        phase.advance()
    ctx.log.info(
        "Read %s: %s, %s waiting.",
        plural(len(rooms), "calendar"),
        plural(seen, "event"),
        sum(len(room.plan.decisions) for room in rooms if room.plan),
    )
    return any_gone


def looking_up(ctx: Context, room: Room) -> AbstractContextManager:
    """What a calendar is read in. In a run, one that is gone goes the way of
    everything missing, which fails the step. A Preview would then show no list
    for the others, so there it is a fault like any other."""
    if ctx.preview:
        return nullcontext()
    return ctx.looking_up("calendar", room.calendar, gone=is_gone)


def is_gone(error: Exception) -> bool:
    """Whether Google says that it has no such calendar."""
    return isinstance(error, Gone)


def unreadable(room: Room) -> str:
    """The event that takes the room at a time that can't be read, for a person
    who looks for it: by its day and time alone."""
    return f"an event there has a time that can't be read ({room.plan.unreadable.near})"


def of(rooms: Iterable[Room], *answers: Answer) -> Iterator[tuple[Room, Decision]]:
    """The decisions with one of these answers."""
    for room in rooms:
        for one in room.plan.decisions if room.plan else ():
            if one.answer in answers:
                yield room, one


# ---- Answering ---------------------------------------------------------------


def in_turn(plan: Plan) -> list[Decision]:
    """What to answer on one calendar, in order. A decline that rests on a
    booking which this run accepts comes after that one."""
    return sorted(
        (one for one in plan.decisions if one.answer is not Answer.LEAVE),
        key=lambda one: (rests_on(one) is not None, one.answer is Answer.ACCEPT),
    )


def rests_on(one: Decision) -> str | None:
    """The booking that must be accepted before this one may be declined."""
    other = one.taken_by
    return other.id if other and other.status == WAITING else None


def answer(
    ctx: Context, google: Google, rooms: list[Room], tally: Tally, ends: float
) -> None:
    """Send the answers, a calendar at a time. If Google can't be asked any
    more, the run fails there.

    Google may say that an event has changed since it was read. The next run
    reads it again. If it is the same then, and Google says so again, something
    else is wrong, and it would go on without an end and unseen: that answer
    counts as refused.
    """
    total = sum(1 for _ in of(rooms, Answer.ACCEPT, Answer.DECLINE))
    if not total:
        return
    phase = ctx.phase("Answering", total=total, unit="invitations")
    for room in rooms:
        if room.plan is None:
            continue
        key = CHANGED + room.record
        before, changed, accepted = set(ctx.state.get(key, [])), [], set()
        for one in in_turn(room.plan):
            needs = rests_on(one)
            if needs is not None and needs not in accepted:
                tally.later += 1
                phase.advance()
                continue
            sent = send(ctx, google, room, one, tally, ends, total)
            if sent is Sent.DONE and one.answer is Answer.ACCEPT:
                accepted.add(one.event.id)
            if sent is Sent.CHANGED:
                each = mark(one.event.id, one.event.version)
                changed.append(each)
                remember(ctx, key, changed[-MOST_LEFT:])  # the next may fail
                if each in before:
                    refused(ctx, room, one, tally, ", though the event is as it was")
                else:
                    tally.later += 1
            phase.advance()
        if before and not changed:
            remember(ctx, key, [])


def send(
    ctx: Context,
    google: Google,
    room: Room,
    one: Decision,
    tally: Tally,
    ends: float,
    total: int,
) -> Sent:
    """Send one answer, log it and count it. Everything that Google may say to
    an answer comes together here."""
    accept = one.answer is Answer.ACCEPT
    trial.use(ctx)
    sent = None
    try:
        sent = google.answer(room.calendar, one.event, accept, zone=ctx.zone, ends=ends)
        if sent is Sent.DONE:
            ctx.log.info("%s", line(one.answer.value.capitalize(), room, one))
            google.in_doubt = False  # only now does the log say what became of it
    except Failed as error:
        done = tally.accepted + tally.declined
        # An answer in doubt was the one, while there is only one.
        spent = trial.used(ctx) if google.in_doubt else ""
        told = (
            f"{error.words} {done} of {plural(total, 'invitation')} "
            f"{'was' if 1 in (done, total) else 'were'} answered. "
            f"{spent or 'The next run does the rest.'}"
        )
        raise StepFailed(" ".join([told, *some(tally.faults)])) from None
    finally:
        if google.in_doubt:  # also as the job is stopped
            ctx.log.warning(
                "%s",
                line(
                    f"Not known whether Google took this answer: {one.answer.value}",
                    room,
                    one,
                ),
            )
        elif sent is not Sent.DONE:
            trial.give_back(ctx)
    if sent is Sent.DONE:
        if accept:
            tally.accepted += 1
        else:
            tally.declined += 1
        ctx.count(updated=1)
    elif sent is Sent.REFUSED:
        refused(ctx, room, one, tally)
    return sent


def refused(
    ctx: Context, room: Room, one: Decision, tally: Tally, more: str = ""
) -> None:
    """Log and count an answer that Google doesn't take, which fails the run."""
    tally.refused += 1
    ctx.count(errors=1)
    what = f"Google refused this answer{more}: {one.answer.value}"
    ctx.log.warning("%s", line(what, room, one))


def line(what: str, room: Room, one: Decision) -> str:
    """An answer as its one line of the log has it. What comes from outside is
    at the end, so that it can't pass for the rest."""
    return f"{what}. {room.name}, {one.event.near}. {one.why} {booking(one.event)}"


def booking(event: Event) -> str:
    """Who booked an event, and its title, in words from outside. The title is
    last: anybody can write one that looks like a name here."""
    who = shown(event.booker)
    return f"Booked by {who}: {titled(event)}" if who else titled(event)


def titled(event: Event) -> str:
    """An event by its title."""
    return f"“{event.title}”" if event.title else "An event without a title"


# ---- What is left for a person -------------------------------------------------


def note_left(ctx: Context, rooms: list[Room]) -> None:
    """Log each invitation that is left for a person, once: it is there again in
    every run. It is another if its time, who booked it or the reason is, but
    not when a guest replies, though that makes a version of its own."""
    for room in rooms:
        if room.plan is None or room.plan.blocked:
            continue  # what it holds isn't known, so what was logged stands
        found = of([room], Answer.LEAVE)
        left = {}
        for _, one in islice(found, MOST_LEFT):
            event = one.event
            when = (event.start, event.end, event.near)
            left[mark(event.id, *when, event.booker, one.why)] = one
        before = set(ctx.state.get(LEFT + room.record, []))
        for each, one in left.items():
            if each not in before:
                ctx.log.info("%s", line("Left for a person", room, one))
        if left.keys() != before:
            remember(ctx, LEFT + room.record, sorted(left))


def forget(ctx: Context, rooms: list[Room]) -> None:
    """Drop what is kept of calendars that are no longer in the settings. The
    mark of the one answer stays while it counts (``trial``)."""
    kept = {start + room.record for room in rooms for start in (LEFT, CHANGED)}
    if trial.TRIAL:
        kept.add(trial.KEY)
    for key in set(ctx.state.keys()) - kept:
        ctx.state.delete(key)


def remember(ctx: Context, key: str, marks: list[str]) -> None:
    """Keep these marks for the next run."""
    if marks:
        ctx.state.set(key, marks)
    else:
        ctx.state.delete(key)


def mark(*parts: object) -> str:
    """These parts of an event as a mark that says nothing of it."""
    whole = repr([str(part) for part in parts]).encode()
    return hashlib.sha256(whole).hexdigest()[:16]


# ---- What a run and a Preview say ----------------------------------------------


def would(ctx: Context, rooms: list[Room], tally: Tally) -> None:
    """List what a run would answer, for a Preview."""
    for room, one in of(rooms, Answer.ACCEPT, Answer.DECLINE):
        accept = one.answer is Answer.ACCEPT
        if accept:
            tally.accepted += 1
        else:
            tally.declined += 1
        why = str(one.why)
        if one.taken_by:
            why = f"{why} {titled(one.taken_by)}, {one.taken_by.near}."
        ctx.count(updated=1)
        ctx.change(
            f"{'Accept' if accept else 'Decline'} in {room.name}",
            f"{one.event.near}. {booking(one.event)}",
            why,
            loses=not accept,
        )


def summary(
    ctx: Context, rooms: list[Room], tally: Tally, over: int, held: str
) -> list[str]:
    """What the run did, or would do, in sentences, without a word of who
    booked. ``over`` is how many reservations it would decline, if that is over
    the limit, and ``held`` says why it may not answer so many yet (``trial``)."""
    left = list(of(rooms, Answer.LEAVE))
    used = [room for room in rooms if room.plan and not room.plan.blocked]
    where = f"in {plural(len(used), 'calendar')}"
    if not used:
        said = ["Nothing would be answered." if ctx.preview else NOTHING]
    elif tally.accepted or tally.declined:
        did = (
            f"Would accept {tally.accepted} and decline {tally.declined}"
            if ctx.preview
            else f"Accepted {tally.accepted} and declined {tally.declined}"
        )
        said = [f"{did} {where}."]
    elif left or tally.later or tally.refused:
        said = [f"{'Would answer' if ctx.preview else 'Answered'} none {where}."]
    else:
        said = [f"No invitation waits {where}."]
    if ctx.preview_record is not None:
        said.append(f"This Preview looked at {rooms[0].name} alone.")
    if over:
        said.append(
            f"But a run would answer nothing, as it would decline "
            f"{plural(over, 'reservation')} and the limit is "
            f"{ctx.config.most_declines}."
        )
    if held:
        said.append(f"But a run would answer nothing. {held}")
    if tally.refused:
        said.append(f"Google refused {plural(tally.refused, 'answer')}.")
    if tally.later:
        said.append(
            f"{plural(tally.later, 'invitation')} changed meanwhile, or "
            f"{'waits' if tally.later == 1 else 'wait'} for one that wasn't "
            f"answered. {LATER}"
        )
    if left:
        verb = "is" if len(left) == 1 else "are"
        said.append(f"{plural(len(left), 'invitation')} {verb} left for a person.")
        if ctx.preview:  # a run logs each
            places = [f"{room.name}, {one.event.near}" for room, one in left]
            said.append(f"Look at: {missing.listed(places, missing.NAMED)}.")
    unlisted = [
        f"{room.name}, {event.near}" for room in used for event in room.plan.unlisted
    ]
    if unlisted:
        many = len(unlisted)
        said.append(
            f"{plural(many, 'event')} {'has' if many == 1 else 'have'} guests, but "
            "Google doesn't show the calendar among them, so Sync can't tell whether "
            f"an invitation waits. Look at: {missing.listed(unlisted, missing.NAMED)}."
        )
    for room in used:
        if room.plan.unreadable:
            said.append(f"In {room.name}, {unreadable(room)}.")
    return said
