"""What Sync keeps of one event that Google sent.

An event as Google sends it can be large, and holds much that is nobody's
business here. ``read`` takes what the decision and the answer need, and the
rest can go. The guests are looked through for the calendar's own entry, and
never kept.

``title`` and ``booker`` are personal data, in words from outside. A Preview's
list and the log line of an answer may show them, as one short line each
(``shown``, which who booked still has to go through: it is kept as it came, for
the decision); never a reason, a summary or an alert. So ``repr`` leaves them out.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, time, tzinfo
from typing import Any

from parishkit.sync.jobs import schedule

WAITING = "needsAction"
DECLINED = "declined"
LONGEST = 200  # characters that are shown of a title or an address
# Letters and signs by their kind, which nobody can see: Hangul's fillers and
# Braille's empty cell.
BLANK = str.maketrans(dict.fromkeys("\u115f\u1160\u2800\u3164\uffa0", " "))


@dataclass(frozen=True, slots=True)
class Event:
    """One event, as one calendar sees it.

    ``status`` is the calendar's own answer, or "" when it isn't among those
    invited, as on an event of its own. ``address`` is the calendar's address
    just as Google writes it there, which an answer must repeat. ``series`` is
    the ID that all dates of a series share, or the event's own. ``version``
    is Google's mark of the event's state when it was read, and ``updated`` the
    time of its last change, in UTC, as Google writes it.

    ``unlisted`` is an event that has guests and comes from somebody else, while
    the calendar's own entry isn't there, or can't be told from another. So
    nobody knows whether it waits, or was declined.

    ``cancelled`` is an event that is no more. Google may send little else of it.

    ``start`` and ``end`` are both None when either can't be read. ``near`` is
    then still what the event says of its time, for a person who looks for it.
    """

    id: str
    version: str
    series: str
    status: str
    address: str
    free: bool
    cancelled: bool
    created: str
    updated: str
    start: datetime | None
    end: datetime | None
    near: str
    unlisted: bool = False
    booker: str = field(default="", repr=False)
    title: str = field(default="", repr=False)


def read(raw: Mapping[str, Any], calendar: str, zone: tzinfo) -> Event:
    """What Sync keeps of ``raw``, an event on the calendar with this ID.

    A time without an offset or a zone, and a whole day, are the parish's:
    ``zone``. Raises ``ValueError`` for an event without an ID, which nobody
    could answer or find.
    """
    event_id = raw.get("id")
    if not isinstance(event_id, str) or not event_id:
        raise ValueError("An event has no ID.")
    own = own_entry(raw, calendar)
    guests = bool(raw.get("attendees") or raw.get("attendeesOmitted"))
    creator = raw.get("creator")
    booker = creator.get("email") if isinstance(creator, Mapping) else None
    try:
        start, end = moment(raw["start"], zone), moment(raw["end"], zone)
    except (LookupError, TypeError, ValueError):  # an unknown zone is the first
        start = end = None
    return Event(
        id=event_id,
        version=str(raw.get("etag") or ""),
        series=str(raw.get("recurringEventId") or event_id),
        status=str(own.get("responseStatus") or ""),
        address=str(own.get("email") or ""),
        free=raw.get("transparency") == "transparent",
        cancelled=raw.get("status") == "cancelled",
        created=str(raw.get("created", "")),
        updated=str(raw.get("updated") or ""),
        start=start,
        end=end,
        near=near(raw, zone),
        unlisted=not own and guests and not organizes(raw),
        booker=booker if isinstance(booker, str) else "",
        title=shown(str(raw.get("summary") or "")),
    )


def shown(text: str) -> str:
    """A title or an address as one short line: whoever books may write
    anything there, such as a line break, which would forge a line of the log,
    or a mark that turns the text after it round."""
    kept = "".join(char if char.isprintable() else " " for char in text)
    line = " ".join(kept.translate(BLANK).split())
    return line if len(line) <= LONGEST else line[: LONGEST - 1] + "…"


def own_entry(raw: Mapping[str, Any], calendar: str) -> Mapping[str, Any]:
    """The calendar's own entry among those invited, or an empty one: the one
    that Google marks as such, else the one with the calendar's address. If
    these are two, either may be somebody else's, and there is none."""
    marked, addressed = own_entries(raw, calendar)
    if marked and addressed and marked is not addressed:
        return {}
    return marked or addressed


def own_entries(
    raw: Mapping[str, Any], calendar: str
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    """The entry that Google marks as the calendar's, and the one with its
    address, each empty if there is none. One without an address is none, as
    it couldn't be answered."""
    marked, addressed, wanted = {}, {}, calendar.casefold()
    for entry in raw.get("attendees") or ():
        email = entry.get("email") if isinstance(entry, Mapping) else None
        if not isinstance(email, str) or not email:
            continue
        if entry.get("self") is True:
            marked = marked or entry
        if email.casefold() == wanted:
            addressed = addressed or entry
    return marked, addressed


def organizes(raw: Mapping[str, Any]) -> bool:
    """Whether the event is the calendar's own. Then it isn't among those
    invited, and has nothing to answer."""
    organizer = raw.get("organizer")
    return isinstance(organizer, Mapping) and organizer.get("self") is True


def moment(value: Mapping[str, str], zone: tzinfo) -> datetime:
    """The moment that an event's start or end names."""
    if "dateTime" not in value:
        return datetime.combine(date.fromisoformat(value["date"]), time(), zone)
    at = datetime.fromisoformat(value["dateTime"])
    if at.tzinfo is not None:
        return at
    named = value.get("timeZone")
    return at.replace(tzinfo=schedule.zone(named) if named else zone)


def near(raw: Mapping[str, Any], zone: tzinfo) -> str:
    """When an event is, as far as it can be read: "Mar 4, 2027, 7:00 PM". If
    it says nothing of its time, when it was added. The time is the parish's,
    or the event's own where its zone can't be told.
    """
    for key, words in (("start", "{}"), ("end", "ends {}"), ("created", "added {}")):
        value = raw.get(key)
        parts = value.values() if isinstance(value, Mapping) else (value,)
        for part in parts:
            try:
                at = datetime.fromisoformat(part)
                at = at.astimezone(zone) if at.tzinfo else at
            except (TypeError, ValueError, OverflowError):
                continue
            # A whole day is a date alone.
            clock = f", {schedule.clock_words(at.time())}" if len(part) > 10 else ""
            return words.format(f"{at:%b} {at.day}, {at.year}{clock}")
    return "no day or time"
