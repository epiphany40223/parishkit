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

    With ``unreadable`` the whole calendar is left alone, and ``decisions`` is
    empty: that event takes the room at a time that can't be read, so any
    booking might be on top of it.
    """

    decisions: tuple[Decision, ...] = ()
    unreadable: Event | None = None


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
    decisions: list[Decision] = []
    waiting: list[Event] = []
    taken: list[Event] = []
    for event in events:
        if event.end is not None and event.end <= now - LOOK_BACK:
            continue
        if event.status != WAITING:
            if event.status != DECLINED and not event.free:
                taken.append(event)
        elif not (domain := domain_of(event.booker)):
            decisions.append(Decision(event, UNKNOWN_BOOKER, Why.NOBODY_BOOKED))
        elif domain not in domains:
            decisions.append(Decision(event, Answer.DECLINE, Why.MAY_NOT_BOOK))
        else:
            waiting.append(event)
    if conflicts:
        for event in taken:
            if event.start is None:
                return Plan(unreadable=event)
        waiting.sort(key=lambda event: event.created)
    for event in waiting:
        if event.start is None:
            decision = Decision(event, UNREADABLE_TIME, Why.NO_TIME)
        elif not conflicts:
            decision = Decision(event, Answer.ACCEPT, Why.NOT_CHECKED)
        elif other := next((one for one in taken if overlap(event, one)), None):
            decision = Decision(event, Answer.DECLINE, Why.TAKEN, other)
        else:
            decision = Decision(event, Answer.ACCEPT, Why.OPEN)
            if not event.free:
                taken.append(event)
        decisions.append(decision)
    return Plan(tuple(decisions))


def domain_of(address: str) -> str:
    """The part after the @, or "" when there is none."""
    return address.rpartition("@")[2].casefold() if "@" in address else ""


def overlap(one: Event, other: Event) -> bool:
    """Whether two events, whose times can be read, want the room at once."""
    return other.end - one.start >= OVERLAP and one.end - other.start >= OVERLAP


def declined(plans: Iterable[Plan]) -> int:
    """How many reservations these calendars' plans decline. All dates of a
    series are one, and a booking of two rooms is two."""
    return sum(
        len({d.event.series for d in plan.decisions if d.answer is Answer.DECLINE})
        for plan in plans
    )
