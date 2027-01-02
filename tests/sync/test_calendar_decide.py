"""Who gets the room (#2223), by itself and beside today's tool.

Everything is made up. ``test_the_same_as_todays_tool`` is the proof that the
checks are unchanged: it goes when ``pk-validate-gcalendar-reservations``
does. What differs is listed in the module's spec, "Differences", and each
entry has its number here.
"""

import random
from collections import Counter
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from parishkit.sync.calendar_reservations import decide as rules
from parishkit.sync.calendar_reservations import events as event_times
from parishkit.sync.calendar_reservations.decide import Answer, Why, decide, declined
from parishkit.sync.calendar_reservations.events import read
from parishkit.sync.jobs import schedule

from . import calendar_tool
from .calendar_tool import ReservationCalendar, ReservationConfig, reservation_decisions

ROOM = "room@example.org"
ZONE = ZoneInfo("America/New_York")
NOW = datetime(2027, 3, 1, 15, 0, tzinfo=UTC)
DOMAINS = frozenset({"example.org", "school.example.org"})
CALENDARS = 6000


def raw(
    name="one",
    start="2027-03-04T19:00:00-05:00",
    end="2027-03-04T20:00:00-05:00",
    *,
    status="needsAction",
    booker="pat@example.org",
    **more,
):
    """One event as Google sends it."""
    return {
        "id": name,
        "summary": f"Title of {name}",
        "created": "2027-02-01T00:00:00Z",
        "creator": {"email": booker},
        "attendees": [
            {"email": "guest@example.org", "responseStatus": "accepted"},
            {"email": ROOM, "responseStatus": status, "self": True},
        ],
        "start": {"dateTime": start},
        "end": {"dateTime": end},
        **more,
    }


def plan(*events, conflicts=True, domains=DOMAINS, now=NOW):
    """What is decided of these events."""
    kept = [read(event, ROOM, ZONE) for event in events]
    return decide(kept, domains=domains, conflicts=conflicts, now=now)


def answers(*events, **more):
    """Each decision in short."""
    return [(d.event.id, d.answer, d.why) for d in plan(*events, **more).decisions]


def one(event, **more):
    """The only decision's answer and reason."""
    [(_, answer, why)] = answers(event, **more)
    return answer, why


# ---- Each rule ------------------------------------------------------------


def test_an_open_room_is_accepted():
    assert one(raw()) == (Answer.ACCEPT, Why.OPEN)


@pytest.mark.parametrize("status", ["accepted", "tentative", "declined"])
def test_what_was_answered_is_never_answered_again(status):
    assert answers(raw(status=status)) == []


def test_an_event_that_didnt_invite_the_room_is_never_answered():
    """The calendar's own event takes the room, and nobody waits for it."""
    own = raw("own", attendees=[])
    assert answers(own) == []
    assert answers(own, raw("late")) == [("late", Answer.DECLINE, Why.TAKEN)]


@pytest.mark.parametrize(
    "booker",
    [
        "pat@elsewhere.example",
        "pat@staff.example.org",  # a domain under one that may book
        "pat@example.org.elsewhere.example",
    ],
)
def test_only_the_listed_domains_may_book(booker):
    assert one(raw(booker=booker)) == (Answer.DECLINE, Why.MAY_NOT_BOOK)


@pytest.mark.parametrize(
    "booker,listed",
    [
        ("Pat@School.Example.ORG", "school.example.org"),
        ("pat@xn--bcher-kva.example", "bücher.example"),  # as mail servers write it
        ("pat@Bücher.example", "xn--bcher-kva.example"),
        ("pat@bücher.example", "bu\u0308cher.example"),  # as some keyboards send it
        ('"pat@elsewhere.example"@example.org', "example.org"),  # after the last @
    ],
)
def test_a_domain_matches_however_it_is_written(booker, listed):
    found = one(raw(booker=booker), domains={listed})
    assert found == (Answer.ACCEPT, Why.OPEN)


@pytest.mark.parametrize(
    "booker",
    [
        '"pat@example.org"@elsewhere.example',
        "pat@\uff45xample.org",  # a full-width e
        "pat@" + "ü" * 70 + ".example.org",  # has no form for mail
    ],
)
def test_a_domain_that_only_looks_like_it_isnt_it(booker):
    assert one(raw(booker=booker)) == (Answer.DECLINE, Why.MAY_NOT_BOOK)


@pytest.mark.parametrize("creator", [None, {}, {"email": None}, {"email": "pat"}])
def test_an_unknown_booker_is_left_for_a_person(creator):
    assert one(raw(creator=creator)) == (Answer.LEAVE, Why.NOBODY_BOOKED)


UNREADABLE = [
    None,
    {},
    {"date": "soon"},
    {"dateTime": None},
    {"dateTime": "2027-03-04T19:00:00", "timeZone": "Nowhere/At_All"},
]
FOLDER = {"dateTime": "2027-03-04T19:00:00", "timeZone": "America"}


@pytest.mark.parametrize("start", [*UNREADABLE, FOLDER])
@pytest.mark.parametrize("conflicts", [True, False])
def test_an_unreadable_time_is_left_for_a_person(start, conflicts):
    event = raw(start=None) | {"start": start}
    assert one(event, conflicts=conflicts) == (Answer.LEAVE, Why.NO_TIME)


@pytest.mark.parametrize("start", UNREADABLE)
def test_a_blocking_event_that_cant_be_read_leaves_its_calendar_alone(start):
    """While an invitation waits that so can't be decided, no other is
    answered, not even one from a stranger."""
    bad = raw("bad", status="accepted") | {"start": start}
    found = plan(raw(), raw("two", booker="pat@elsewhere.example"), bad)
    assert found.decisions == () and found.blocked
    assert found.unreadable.id == "bad"


@pytest.mark.parametrize(
    "waiting,answer",
    [
        (None, None),
        ({"booker": "pat@elsewhere.example"}, Answer.DECLINE),
        ({"creator": {}}, Answer.LEAVE),
        ({"end": None}, Answer.LEAVE),
    ],
)
def test_it_blocks_nobody_while_nobody_needs_the_room(waiting, answer):
    """Then the calendar isn't left alone, and the run can name the event
    without failing. An invitation with a clear answer gets it."""
    bad = raw("bad", status="accepted") | {"start": None}
    events = [] if waiting is None else [raw() | waiting_event(waiting)]
    found = plan(bad, *events)
    assert found.unreadable.id == "bad" and not found.blocked
    assert [d.answer for d in found.decisions] == ([answer] if answer else [])


def waiting_event(fields):
    """These fields, with who booked as Google sends it."""
    booker = fields.get("booker")
    return {"creator": {"email": booker}} if booker else fields


NEWER = "2027-02-10T08:00:00.000Z"


@pytest.mark.parametrize("newer_first", [False, True])
def test_an_event_that_comes_twice_isnt_in_its_own_way(newer_first):
    """It changed while the list was sent. The newest counts alone."""
    old = raw(updated="2027-02-01T08:00:00.000Z", status="accepted")
    new = raw(updated=NEWER)
    events = [new, old] if newer_first else [old, new]
    assert answers(*events) == [("one", Answer.ACCEPT, Why.OPEN)]
    found = plan(*events).decisions
    assert found[0].event.updated == NEWER


def test_one_that_was_answered_meanwhile_isnt_answered_again():
    assert answers(raw(updated=""), raw(updated=NEWER, status="accepted")) == []
    assert answers(raw(), raw(status="declined")) == []  # the later one counts


@pytest.mark.parametrize(
    "cancelled",
    [
        raw("gone") | {"status": "cancelled"},
        {"id": "gone", "status": "cancelled"},  # all that Google may send of it
    ],
)
def test_a_cancelled_event_is_passed_over(cancelled):
    """It waits for no answer and takes no room, also if it came before."""
    assert answers(cancelled) == []
    held = raw("gone", status="accepted", updated=NEWER)
    assert answers(held, cancelled, raw()) == [("one", Answer.ACCEPT, Why.OPEN)]
    taken = raw("gone", status="accepted") | {"status": "cancelled"}
    assert answers(taken, raw()) == [("one", Answer.ACCEPT, Why.OPEN)]


@pytest.mark.parametrize(
    "harmless",
    [{"status": "declined"}, {"transparency": "transparent"}],
)
def test_one_that_takes_no_room_blocks_nothing_unread(harmless):
    bad = raw("bad", **{"status": "accepted", **harmless}) | {"start": None}
    assert answers(raw(), bad) == [("one", Answer.ACCEPT, Why.OPEN)]


def test_without_a_check_for_conflicts_rooms_overlap():
    taken = raw("taken", status="accepted")
    assert answers(taken, raw(), conflicts=False) == [
        ("one", Answer.ACCEPT, Why.NOT_CHECKED)
    ]
    bad = taken | {"start": None}
    assert answers(bad, raw(), conflicts=False) == [
        ("one", Answer.ACCEPT, Why.NOT_CHECKED)
    ]


def test_the_booking_made_first_gets_the_room():
    """However the two are listed. The other names it as what is in the way."""
    first = raw("first", created="2027-02-01T08:00:00Z")
    second = raw("second", created="2027-02-02T08:00:00Z")
    for events in ((first, second), (second, first)):
        found = plan(*events).decisions
        assert [(d.event.id, d.answer) for d in found] == [
            ("first", Answer.ACCEPT),
            ("second", Answer.DECLINE),
        ]
        assert found[1].taken_by == found[0].event


def test_a_free_event_is_answered_and_blocks_nothing():
    free = raw("free", created="2027-01-01T00:00:00Z", transparency="transparent")
    assert [answer for _, answer, _ in answers(free, raw())] == [Answer.ACCEPT] * 2


@pytest.mark.parametrize(
    "start,end,answer",
    [
        ("18:00:00", "19:00:00", Answer.ACCEPT),  # ends as the other begins
        ("20:00:00", "21:00:00", Answer.ACCEPT),
        ("18:00:00", "19:00:01", Answer.ACCEPT),
        ("18:00:00", "19:00:02", Answer.DECLINE),
        ("19:15:00", "19:45:00", Answer.DECLINE),
        ("18:00:00", "21:00:00", Answer.DECLINE),
    ],
)
def test_events_that_only_touch_dont_conflict(start, end, answer):
    day = "2027-03-04T{}-05:00"
    taken = raw("taken", status="accepted")
    assert answers(taken, raw("x", day.format(start), day.format(end)))[0][1] is answer


@pytest.mark.parametrize(
    "start,answer",
    [("2027-03-04T23:30:00", Answer.DECLINE), ("2027-03-05T00:00:00", Answer.ACCEPT)],
)
def test_a_whole_day_is_the_parishs(start, answer):
    day = raw("day", status="accepted") | {
        "start": {"date": "2027-03-04"},
        "end": {"date": "2027-03-05"},
    }
    event = raw("x", f"{start}-05:00", "2027-03-05T01:00:00-05:00")
    assert answers(day, event)[0][1] is answer


def test_a_time_without_an_offset_is_in_its_own_zone_or_the_parishs():
    taken = raw("taken", status="accepted")
    west = raw("west", "2027-03-04T16:30:00", "2027-03-04T17:30:00")
    for key in ("start", "end"):
        west[key]["timeZone"] = "America/Los_Angeles"
    assert answers(taken, west)[0][1] is Answer.DECLINE
    plain = raw("plain", "2027-03-04T16:30:00", "2027-03-04T17:30:00")
    assert answers(taken, plain)[0][1] is Answer.ACCEPT


def test_only_what_is_over_is_let_go():
    """One that is under way is still answered."""
    over = raw("over", "2027-03-01T09:00:00-05:00", "2027-03-01T10:00:00-05:00")
    under_way = raw("now", "2027-03-01T09:00:00-05:00", "2027-03-01T10:01:00-05:00")
    assert answers(over, under_way) == [("now", Answer.ACCEPT, Why.OPEN)]


def test_nobody_is_declined_for_want_of_any_domain():
    with pytest.raises(ValueError, match="without a domain"):
        plan(raw(), domains=frozenset())


def test_a_series_counts_as_one_declined_reservation():
    """And so does each room that was asked for."""
    stranger = {"booker": "pat@elsewhere.example"}
    weekly = [raw(f"w_{n}", recurringEventId="w", **stranger) for n in range(78)]
    hall = plan(*weekly, raw("single", **stranger), raw("fine"))
    assert len([d for d in hall.decisions if d.answer is Answer.DECLINE]) == 79
    assert declined([hall]) == 2
    assert declined([hall, hall, plan(raw())]) == 4


def test_what_is_left_for_a_person_doesnt_count_towards_the_limit():
    found = plan(raw("unknown", creator={}), raw("when") | {"start": None})
    assert [d.answer for d in found.decisions] == [Answer.LEAVE] * 2
    assert declined([found]) == 0


# ---- Beside today's tool ---------------------------------------------------


class Made:
    """Made-up calendars: a few crowded days, so that much collides."""

    STATUS = ["needsAction"] * 6 + ["accepted"] * 2 + ["tentative", "declined", None]
    BOOKERS = ["pat@example.org"] * 6 + [
        "Lee@School.Example.org",
        "sam@elsewhere.example",
        "kim@staff.example.org",
    ]
    # The second is the night on which the clocks are put back.
    DAYS = [datetime(2027, 3, 4), datetime(2027, 11, 7)]
    OFFSETS = ["-05:00", "-08:00", "Z", "+01:00"]

    def __init__(self, seed):
        self.rng = random.Random(seed)

    def calendar(self, odd):
        """One calendar's events. Some of an ``odd`` one can't be read."""
        return [self.event(n, odd) for n in range(self.rng.randint(1, 12))]

    def event(self, number, odd):
        """One event of any kind."""
        rng = self.rng
        status = rng.choice(self.STATUS)
        made = raw(
            f"e{number}",
            booker=rng.choice(self.BOOKERS),
            created=f"2027-02-{rng.randint(1, 5):02}T08:00:00Z",
        )
        if status is None:
            # The calendar's own event. Another's would be difference 10.
            made["attendees"] = rng.choice([[], made["attendees"][:1]])
            made["organizer"] = {"self": True}
        else:
            made["attendees"][1]["responseStatus"] = status
            made["attendees"][1]["email"] = rng.choice([ROOM, "Room@Example.ORG"])
        if rng.random() < 0.15:
            made["transparency"] = rng.choice(["transparent", "opaque"])
        made["start"], made["end"] = self.times()
        if odd and rng.random() < 0.2:
            made[rng.choice(["start", "end"])] = rng.choice(UNREADABLE)
        if odd and rng.random() < 0.15:
            made["creator"] = rng.choice([{}, {"email": ""}, {"email": "pat"}])
        return made

    def times(self):
        """When it is: a whole day or more, or some hours in one zone."""
        rng = self.rng
        day = rng.choice(self.DAYS)
        if rng.random() < 0.15:
            last = day + timedelta(days=rng.randint(1, 2))
            return {"date": f"{day:%Y-%m-%d}"}, {"date": f"{last:%Y-%m-%d}"}
        begins = day + timedelta(minutes=30 * rng.randint(0, 47))
        ends = begins + timedelta(seconds=rng.choice([0, 1, 2, 1800, 3600, 7200]))
        form = rng.choice(["offset", "offset", "zone", "parish"])
        # That night, one without an offset would be difference 5.
        if form == "offset" or day.month == 11:
            offset = rng.choice(self.OFFSETS)
            return tuple({"dateTime": at.isoformat() + offset} for at in (begins, ends))
        zone = {"timeZone": "America/Los_Angeles"} if form == "zone" else {}
        return tuple({"dateTime": at.isoformat(), **zone} for at in (begins, ends))


def both(events, conflicts):
    """What today's tool and Sync decide."""
    config = ReservationConfig(DOMAINS, (), ZONE)
    calendar = ReservationCalendar("Room", ROOM, conflicts)
    old = reservation_decisions(events, calendar, config)
    return old, plan(*events, conflicts=conflicts)


def blind(events):
    """Whether an event that takes the room has a time that can't be read."""
    kept = [read(event, ROOM, ZONE) for event in events]
    return any(
        event.start is None
        and not event.free
        and event.status not in ("needsAction", "declined")
        for event in kept
    )


@pytest.mark.parametrize("turned_round", [False, True])
def test_the_same_as_todays_tool(monkeypatch, turned_round):
    """Every answer, and their order, but for the listed differences. With
    both rules of difference 2 turned round, only difference 3 is left."""
    if turned_round:
        monkeypatch.setattr(rules, "UNKNOWN_BOOKER", Answer.DECLINE)
        monkeypatch.setattr(rules, "UNREADABLE_TIME", Answer.DECLINE)
    made, seen = Made(2223), Counter()
    for number in range(CALENDARS):
        events = made.calendar(odd=number % 2)
        conflicts = number % 5 != 0
        old, new = both(events, conflicts)
        unread = conflicts and blind(events)
        assert (new.unreadable is not None) == unread, events
        if new.blocked:  # difference 3
            assert unread and new.decisions == (), events
            seen["left alone"] += 1
            continue
        seen["nobody waits for it"] += unread
        assert len(old) == len(new.decisions)
        left = set()
        for theirs, decision in zip(old, new.decisions, strict=True):
            assert decision.event.id == theirs.event["id"], events
            assert decision.event.address == theirs.attendee_email
            if decision.answer is Answer.LEAVE:  # difference 2
                if decision.why is Why.UNSURE:  # as one before it is left
                    assert decision.taken_by.id in left, events
                else:
                    assert theirs.response == "declined", events
                    assert decision.why in (Why.NOBODY_BOOKED, Why.NO_TIME)
                left.add(decision.event.id)
            else:
                assert decision.answer.value == theirs.response, events
            if decision.why is Why.TAKEN:  # by the same event
                assert theirs.reason.endswith(f"(ID: {decision.taken_by.id})")
            seen[decision.answer, decision.why] += 1
    # Every rule was met many times, or this would prove nothing.
    wanted = {
        (Answer.ACCEPT, Why.OPEN),
        (Answer.ACCEPT, Why.NOT_CHECKED),
        (Answer.DECLINE, Why.TAKEN),
        (Answer.DECLINE, Why.MAY_NOT_BOOK),
        (rules.UNKNOWN_BOOKER, Why.NOBODY_BOOKED),
        (rules.UNREADABLE_TIME, Why.NO_TIME),
        "left alone",
        "nobody waits for it",
    }
    if not turned_round:  # rarer, as it takes two for one time
        assert seen.pop((Answer.LEAVE, Why.UNSURE)) > 30
    assert set(seen) == wanted
    assert min(seen.values()) > 100, seen


def test_difference_1_an_event_that_is_over(monkeypatch):
    """Today's tool answers it, and lets it block one that is under way."""
    over = raw("over", "2027-03-01T08:00:00-05:00", "2027-03-01T09:30:00-05:00")
    held = raw("held", "2027-03-01T09:00:00-05:00", "2027-03-01T11:00:00-05:00")
    old, new = both([over, held], True)
    old = [(d.event["id"], d.response) for d in old]
    assert old == [("over", "accepted"), ("held", "declined")]
    assert [(d.event.id, d.answer) for d in new.decisions] == [("held", Answer.ACCEPT)]
    monkeypatch.setattr(rules, "LOOK_BACK", timedelta(days=31))
    _, new = both([over, held], True)
    assert [(d.event.id, d.answer.value) for d in new.decisions] == old


def test_difference_5_the_night_the_clocks_are_put_back():
    """An event that ends at 2:00, with no offset, lasts through both hours
    that are called 1:00. Today's tool has it end an hour early."""
    taken = raw("taken", "2027-11-07T00:30:00", "2027-11-07T02:00:00")
    taken["attendees"][1]["responseStatus"] = "accepted"
    event = raw("x", "2027-11-07T01:15:00-05:00", "2027-11-07T01:45:00-05:00")
    old, new = both([taken, event], True)
    assert [d.response for d in old] == ["accepted"]
    assert [d.answer for d in new.decisions] == [Answer.DECLINE]


def test_difference_9_a_time_zone_that_is_a_folders_name(monkeypatch):
    """Where the zones are a Python package's files, as on many servers, this
    is another error than an unknown name's. Today's tool ends with it."""

    def packaged(name):
        """``ZoneInfo`` as it is there."""
        if name == "America":
            raise IsADirectoryError(21, "Is a directory")
        return ZoneInfo(name)

    for user in (event_times, schedule, calendar_tool):  # whichever opens zones
        monkeypatch.setattr(user, "ZoneInfo", packaged, raising=False)
    event = raw() | {"start": FOLDER}
    assert one(event) == (Answer.LEAVE, Why.NO_TIME)
    with pytest.raises(IsADirectoryError):
        both([event], True)


GUEST = {"email": "guest@example.org", "responseStatus": "accepted"}


def test_difference_10_an_event_that_may_not_be_in_the_way():
    """Its guests are there, and not the room's own answer: it may have been
    declined. Nobody is declined for it, and nobody gets the room."""
    unsure = raw("unsure", attendees=[GUEST])
    booking, late = raw("booking"), raw("late", created="2027-02-02T00:00:00Z")
    left = (Answer.LEAVE, Why.UNSURE)
    old, new = both([unsure, booking], True)
    assert [d.response for d in old] == ["declined"]
    assert [(d.answer, d.why) for d in new.decisions] == [left]
    assert new.decisions[0].taken_by is new.unlisted[0]
    assert declined([new]) == 0
    # Another that is surely there decides, before or after it in the list.
    held = raw("held", status="accepted")
    for events in ([unsure, held], [held, unsure]):
        assert answers(*events, booking) == [("booking", Answer.DECLINE, Why.TAKEN)]
    # One that is left was made before the next, which doesn't get its time.
    half = {"start": "2027-03-04T19:30:00-05:00", "end": "2027-03-04T21:00:00-05:00"}
    later = raw("later", created="2027-02-02T00:00:00Z", **half)
    early = raw("early", "2027-03-04T18:00:00-05:00", "2027-03-04T19:40:00-05:00")
    unsure |= {"end": {"dateTime": "2027-03-04T19:10:00-05:00"}}
    assert answers(unsure, early, later) == [("early", *left), ("later", *left)]
    free = early | {"transparency": "transparent"}
    assert answers(unsure, free, later)[1] == ("later", Answer.ACCEPT, Why.OPEN)
    # It may be at any time if its own can't be read.
    assert answers(unsure | {"start": None}, late) == [("late", *left)]
    # And it is in nobody's way when it is free, or nothing is checked.
    unsure |= {"transparency": "transparent"}
    assert answers(unsure, booking) == [("booking", Answer.ACCEPT, Why.OPEN)]
    del unsure["transparency"]
    assert answers(unsure, booking, conflicts=False)[0][1] is Answer.ACCEPT


@pytest.mark.parametrize(
    "status, old, new",
    [
        ("needsAction", ["declined"], ["accepted", "declined"]),
        ("declined", ["declined"], ["accepted"]),
        ("accepted", ["declined"], ["declined"]),
    ],
)
def test_difference_11_the_room_by_another_of_its_addresses(status, old, new):
    """Google marks the entry as the calendar's own. Today's tool goes by the
    address alone, so that it takes each such event to be in the way."""
    own = {"email": "alias@example.org", "responseStatus": status, "self": True}
    first = raw("first", attendees=[GUEST, own])
    second = raw("second", created="2027-02-02T00:00:00Z")
    theirs, ours = both([first, second], True)
    assert [d.response for d in theirs] == old
    assert [d.answer.value for d in ours.decisions] == new
    if status == "needsAction":  # an answer repeats the address that is there
        assert ours.decisions[0].event.address == "alias@example.org"


@pytest.mark.parametrize("status", ["needsAction", "accepted", "declined"])
def test_difference_11_a_mark_on_somebody_elses_entry(status):
    """Then the answer could go out in the booker's name. Nobody is answered,
    for this event or because of it."""
    booker = {"email": "pat@example.org", "responseStatus": status, "self": True}
    room = {"email": ROOM, "responseStatus": "needsAction"}
    late = raw("late", created="2027-02-02T00:00:00Z")
    for entries in ([booker, room], [room, booker]):
        found = plan(raw("odd", attendees=entries), late)
        assert [event.id for event in found.unlisted] == ["odd"]
        assert [(d.event.id, d.why) for d in found.decisions] == [("late", Why.UNSURE)]


def test_difference_2_a_booking_after_one_that_names_nobody():
    """The first is for a person to answer. Until then nobody else gets its
    time, but for one that asked before it, or that wants another time."""
    unnamed = raw("unnamed", booker=None, created="2027-02-02T00:00:00Z")
    left = ("unnamed", Answer.LEAVE, Why.NOBODY_BOOKED)
    late = raw("late", created="2027-02-03T00:00:00Z")
    last = raw("last", created="2027-02-04T00:00:00Z")
    unsure = (Answer.LEAVE, Why.UNSURE)
    for events in ([unnamed, late, last], [last, late, unnamed]):
        assert answers(*events) == [left, ("late", *unsure), ("last", *unsure)]
    assert plan(unnamed, late).decisions[1].taken_by.id == "unnamed"
    early = raw("early")
    found = [("early", Answer.ACCEPT, Why.OPEN), ("late", Answer.DECLINE, Why.TAKEN)]
    assert answers(unnamed, late, early) == [left, *found]
    other = raw("other", "2027-03-04T20:00:00-05:00", "2027-03-04T21:00:00-05:00")
    other |= {"created": late["created"]}
    accepted = ("other", Answer.ACCEPT, Why.OPEN)
    assert answers(unnamed, other) == [left, accepted]
    for more in ({"transparency": "transparent"}, {"start": None}):
        assert answers(unnamed | more, late)[1][1] is Answer.ACCEPT
    assert answers(unnamed, late, conflicts=False)[1][1] is Answer.ACCEPT


def test_difference_6_the_night_the_clocks_are_put_forward():
    """An event that ends at 3:00, with no offset, ends as the clocks jump
    from 2:00. Today's tool has it last until 4:00."""
    taken = raw("taken", "2027-03-14T01:00:00", "2027-03-14T03:00:00")
    taken["attendees"][1]["responseStatus"] = "accepted"
    event = raw("x", "2027-03-14T03:15:00-04:00", "2027-03-14T03:45:00-04:00")
    old, new = both([taken, event], True)
    assert [d.response for d in old] == ["declined"]
    assert [d.answer for d in new.decisions] == [Answer.ACCEPT]
