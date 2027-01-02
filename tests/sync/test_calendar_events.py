"""What Sync keeps of one event that Google sent (#2223), all made up."""

import pytest

from parishkit.sync.calendar_reservations.decide import (
    Answer,
    Decision,
    Plan,
    Why,
    decide,
)
from parishkit.sync.calendar_reservations.events import read

from .test_calendar_decide import GUEST, NOW, ROOM, ZONE, raw


def test_an_answer_gets_what_it_needs():
    """The calendar's address stays just as Google writes it."""
    event = read(
        raw(
            "one_20270304",
            etag='"3400"',
            recurringEventId="one",
            attendees=[{"email": "Room@Example.ORG", "responseStatus": "needsAction"}],
        ),
        ROOM,
        ZONE,
    )
    assert (event.id, event.series, event.version) == ("one_20270304", "one", '"3400"')
    assert (event.address, event.status) == ("Room@Example.ORG", "needsAction")


@pytest.mark.parametrize(
    "title, kept",
    [
        ("Choir  practice ", "Choir practice"),
        ("Choir\nERROR parishkit: forged", "Choir ERROR parishkit: forged"),
        ("Choir\u2028\x1b[31m\u202eecitcarp", "Choir [31m ecitcarp"),
        ("x" * 200, "x" * 200),
        ("x" * 201, "x" * 199 + "…"),
        (None, ""),
        ("\u3164 \u2800\u115f", ""),  # characters that look blank
        ("Choir\u3164", "Choir"),
    ],
)
def test_a_title_is_one_short_line(title, kept):
    """Whoever books may write anything there, and the log will show it."""
    assert read(raw(summary=title), ROOM, ZONE).title == kept


@pytest.mark.parametrize(
    "more, unlisted",
    [
        ({"attendees": [GUEST]}, True),
        ({"attendees": [], "attendeesOmitted": True}, True),
        ({"attendees": [GUEST, {"email": ROOM}]}, False),
        ({"attendees": [GUEST], "organizer": {"self": True}}, False),
        ({"attendees": []}, False),  # nobody was invited
    ],
)
def test_an_event_without_the_rooms_own_entry(more, unlisted):
    """Somebody else's, with guests. The room may be waiting there, unseen."""
    event = read(raw(**more), ROOM, ZONE)
    assert event.unlisted is unlisted
    plan = decide([event], domains=["example.org"], conflicts=True, now=NOW)
    assert plan.unlisted == ((event,) if unlisted else ())
    assert plan.decisions == ()


def test_the_rooms_own_entry_is_the_one_that_google_marks():
    """Whatever its place in the list. Without a mark it is the one with the
    room's address. If these are two, nobody knows which one it is."""
    marked = {"email": "alias@example.org", "responseStatus": "declined", "self": True}
    named = {"email": ROOM, "responseStatus": "needsAction"}
    for entries in ([marked, GUEST], [GUEST, marked]):
        event = read(raw(attendees=entries), ROOM, ZONE)
        assert (event.address, event.status) == ("alias@example.org", "declined")
    for entries in ([marked, named], [named, marked]):
        event = read(raw(attendees=[GUEST, *entries]), ROOM, ZONE)
        assert event.unlisted and (event.address, event.status) == ("", "")
    for other in (False, None, "true", 1):
        event = read(raw(attendees=[marked | {"self": other}, named]), ROOM, ZONE)
        assert event.address == ROOM
    # It couldn't be answered without an address.
    event = read(raw(attendees=[{"self": True, "responseStatus": "x"}]), ROOM, ZONE)
    assert event.unlisted and event.status == ""


def test_little_is_kept_and_less_is_shown():
    """Guests, places and words are dropped. Who booked and the title are for
    a Preview's list and the log line of an answer, which ask for them by name:
    nothing else that prints an event shows them."""
    event = read(
        raw(
            attendees=[
                {"email": "guest@example.org", "displayName": "A Guest"},
                {"email": ROOM, "responseStatus": "needsAction", "comment": "Words"},
            ],
            description="A description",
            location="A place",
            hangoutLink="https://meet.example.org/abc",
        ),
        ROOM,
        ZONE,
    )
    assert (event.booker, event.title) == ("pat@example.org", "Title of one")
    kept = " ".join(str(getattr(event, name)) for name in event.__slots__)
    for secret in ("guest", "Guest", "Words", "description", "place", "meet."):
        assert secret not in kept
    decision = Decision(event, Answer.DECLINE, Why.TAKEN, event)
    shown = repr(Plan((decision,), event))
    assert "one" in shown
    assert "pat@" not in shown and "Title" not in shown


@pytest.mark.parametrize("event_id", [None, "", 7])
def test_an_event_without_an_id_is_refused(event_id):
    """Difference 4: nobody could answer it, or find it to mend it. The error
    says nothing of the event."""
    with pytest.raises(ValueError) as caught:
        read(raw() | {"id": event_id}, ROOM, ZONE)
    assert str(caught.value) == "An event has no ID."


@pytest.mark.parametrize("attendees", [None, [], ["room"], [{"email": None}], [{}]])
def test_one_that_didnt_invite_the_calendar_has_no_status(attendees):
    event = read(raw(attendees=attendees), ROOM, ZONE)
    assert (event.status, event.address) == ("", "")


@pytest.mark.parametrize(
    "start,end,words",
    [
        # As the parish's clocks show it, whatever offset Google sends.
        ({"dateTime": "2027-03-05T00:30:00Z"}, None, "Mar 4, 2027, 7:30 PM"),
        # A zone nobody knows: the event's own clock.
        (
            {"dateTime": "2027-03-04T19:00:00", "timeZone": "Nowhere/At_All"},
            None,
            "Mar 4, 2027, 7:00 PM",
        ),
        ({"date": "2027-03-04"}, {"date": "never"}, "Mar 4, 2027"),
        (None, {"dateTime": "2027-03-04T20:00:00-05:00"}, "ends Mar 4, 2027, 8:00 PM"),
        ({}, {"date": "soon"}, "added Jan 31, 2027, 7:00 PM"),
        ({"dateTime": "0001-01-01T00:00:00Z"}, None, "added Jan 31, 2027, 7:00 PM"),
    ],
)
def test_an_unreadable_event_can_be_found_by_a_person(start, end, words):
    """The run's reason names it by day and time, as far as it has them."""
    event = read(raw() | {"start": start, "end": end}, ROOM, ZONE)
    assert event.start is None and event.end is None
    assert event.near == words


def test_an_event_that_says_nothing_of_its_time():
    event = read(raw() | {"start": None, "end": None, "created": None}, ROOM, ZONE)
    assert event.near == "no day or time"
