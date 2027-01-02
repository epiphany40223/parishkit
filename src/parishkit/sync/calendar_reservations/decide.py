"""Who gets the room.

``decide`` takes what one calendar holds and says what to answer. It asks
nothing and changes nothing, so a Preview and a real run decide the same.

The rules are those of ``pk-validate-gcalendar-reservations``, which a test
compares with these over thousands of made-up calendars. The module's spec
lists the few differences. Three of them stand here as one line each, to be
turned round if the Administrator decides so: ``LOOK_BACK``,
``UNKNOWN_BOOKER`` and ``UNREADABLE_TIME``.
"""

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum, StrEnum

from parishkit.sync.modules.domains import plain

from .events import DECLINED, WAITING, Event


class Answer(Enum):
    """What becomes of an invitation that waits."""

    ACCEPT = "accepted"
    DECLINE = "declined"
    LEAVE = "left for a person"


class Why(StrEnum):
    """The reason, in fixed words that name nobody and no event."""

    NOBODY_BOOKED = "It doesn't say who booked."
    MAY_NOT_BOOK = "Who booked isn't among those who may."
    NO_TIME = "Its time can't be read."
    TAKEN = "The calendar already has something then."
    UNSURE = "Sync can't tell whether the calendar already has something then."
    OPEN = "The calendar is open then."
    NOT_CHECKED = "This calendar isn't checked for conflicts."


# How far back an event may have ended and still be answered. The old tool's
# is 31 days; then the events must be read from that far back as well.
LOOK_BACK = timedelta(0)
# What to answer when an event doesn't say who booked, and when its time can't
# be read. The old tool declines both.
UNKNOWN_BOOKER = Answer.LEAVE
UNREADABLE_TIME = Answer.LEAVE

# Events that share less than this don't conflict, so one may begin as another
# ends.
OVERLAP = timedelta(seconds=2)


@dataclass(frozen=True, slots=True)
class Decision:
    """What to answer to one event. ``taken_by`` is the event that is in the
    way, which may be one that this run accepts first."""

    event: Event
    answer: Answer
    why: Why
    taken_by: Event | None = None


@dataclass(frozen=True, slots=True)
class Plan:
    """What to do on one calendar, in the order in which to do it.

    ``unreadable`` is an event that takes the room at a time that can't be read,
    so any booking might be on top of it. If an invitation waits that so can't
    be decided, the calendar is ``blocked``: it is left alone, and ``decisions``
    is empty.

    ``unlisted`` are the events of which it can't be told whether they wait, or
    were declined, as Google didn't show the calendar's own entry. A booking
    that only such an event is in the way of is left for a person.
    """

    decisions: tuple[Decision, ...] = ()
    unreadable: Event | None = None
    blocked: bool = False
    unlisted: tuple[Event, ...] = ()


def decide(
    events: Iterable[Event],
    *,
    domains: Collection[str],
    conflicts: bool,
    now: datetime,
) -> Plan:
    """What to answer on one calendar.

    ``domains`` are those of the people who may book. Without any this raises
    ``ValueError``, as everyone would be declined. ``conflicts`` says whether
    a booking is declined when the room is taken. Of two that want the same
    time, the one made first gets it.
    """
    if not domains:
        raise ValueError("Nobody may book without a domain.")
    domains = {plain(domain) for domain in domains}
    decisions: list[Decision] = []
    waiting: list[Event] = []
    taken: list[Event] = []
    unlisted: list[Event] = []
    unnamed: list[Event] = []
    for event in newest(events):
        over = event.end is not None and event.end <= now - LOOK_BACK
        if event.cancelled or over:
            continue
        if event.unlisted:
            unlisted.append(event)
        elif event.status != WAITING:
            if event.status != DECLINED and not event.free:
                taken.append(event)
        elif not (domain := domain_of(event.booker)):
            decisions.append(Decision(event, UNKNOWN_BOOKER, Why.NOBODY_BOOKED))
            if UNKNOWN_BOOKER is Answer.LEAVE and event.start and not event.free:
                unnamed.append(event)
        elif domain not in domains:
            decisions.append(Decision(event, Answer.DECLINE, Why.MAY_NOT_BOOK))
        else:
            waiting.append(event)
    unreadable = None
    if conflicts:
        unreadable = next((one for one in taken if one.start is None), None)
        if unreadable and any(one.start is not None for one in waiting):
            return Plan((), unreadable, True, tuple(unlisted))
        waiting.sort(key=lambda event: event.created)
    unsure = [one for one in unlisted if not one.free]
    for event in waiting:
        # A person may still accept what is left, and it was made before this one.
        before = [one for one in unnamed if one.created <= event.created]
        if event.start is None:
            decision = Decision(event, UNREADABLE_TIME, Why.NO_TIME)
        elif not conflicts:
            decision = Decision(event, Answer.ACCEPT, Why.NOT_CHECKED)
        elif other := next((one for one in taken if overlap(event, one)), None):
            decision = Decision(event, Answer.DECLINE, Why.TAKEN, other)
        elif other := next(
            (one for one in (*unsure, *before) if may_overlap(event, one)), None
        ):
            decision = Decision(event, Answer.LEAVE, Why.UNSURE, other)
            if not event.free:
                unsure.append(event)  # in the way of those that follow
        else:
            decision = Decision(event, Answer.ACCEPT, Why.OPEN)
            if not event.free:
                taken.append(event)
        decisions.append(decision)
    return Plan(tuple(decisions), unreadable, False, tuple(unlisted))


def newest(events: Iterable[Event]) -> Iterable[Event]:
    """One of each ID. An event that changes while Google sends the list, a
    page at a time, can come twice, and would be in its own way. Where the two
    don't say which is newer, the later one in the list is."""
    found: dict[str, Event] = {}
    for event in events:
        before = found.get(event.id)
        if not (before and event.updated and event.updated < before.updated):
            found[event.id] = event
    return found.values()


def domain_of(address: str) -> str:
    """The part after the last @, or "" when there is none."""
    return plain(address.rpartition("@")[2]) if "@" in address else ""


def overlap(one: Event, other: Event) -> bool:
    """Whether two events, whose times can be read, want the room at once."""
    return other.end - one.start >= OVERLAP and one.end - other.start >= OVERLAP


def may_overlap(one: Event, other: Event) -> bool:
    """The same, where the time of ``other`` may be one that can't be read."""
    return other.start is None or overlap(one, other)


def declined(plans: Iterable[Plan]) -> int:
    """How many reservations these calendars' plans decline. All dates of a
    series are one, and a booking of two rooms is two."""
    return sum(
        len({d.event.series for d in plan.decisions if d.answer is Answer.DECLINE})
        for plan in plans
    )
