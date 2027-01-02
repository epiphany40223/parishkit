"""The job of the calendar reservations module, as a whole step (#2223).

Nothing here reaches Google: ``rooms`` is the small server of
``test_calendar_google``, with a list of events for each calendar. It takes
over the answers that it gets, as Google does.
"""

import json
import logging
from types import SimpleNamespace

import pytest

from parishkit.sync.calendar_reservations import job
from parishkit.sync.calendar_reservations.google import Google
from parishkit.sync.core.models import CoreSettings
from parishkit.sync.jobs import queue
from parishkit.sync.jobs.context import Outbox, context_for
from parishkit.sync.jobs.errors import Stopped
from parishkit.sync.jobs.graph import JobKey
from parishkit.sync.jobs.models import Kind, PreviewDocument, State
from parishkit.sync.jobs.protocol import Change, Counts, Log
from parishkit.sync.modules import names, references, storage
from parishkit.sync.modules.models import ConfigRevision, ModuleState
from parishkit.sync.modules.names import Found
from parishkit.sync.modules.references import Use
from parishkit.sync.secrets import credentials, slots

from .references_gone import perform
from .revisions import plant_revision
from .test_calendar_decide import ROOM
from .test_calendar_google import (  # noqa: F401
    CUT,
    NOW,
    event,
    made_up,
    waits,
)
from .test_google_calendar import PRIVATE, credential, error  # noqa: F401

NAME = "calendar-reservations"
ANSWER = JobKey(NAME, "answer")
ACTOR = "admin@example.org"
HALL, LIBRARY = ROOM, "library@example.org"
WHEN = "Mar 4, 2027, 7:00 PM"
OPEN = "The calendar is open then."
TAKEN = "The calendar already has something then."
MAY_NOT = "Who booked isn't among those who may."

pytestmark = pytest.mark.django_db


class Rooms:
    """What Google holds, by calendar, and what it was asked to change."""

    def __init__(self, server):
        self.server, self.held = server, {HALL: [], LIBRARY: []}
        self.before = server.reply
        server.reply = self.reply

    def reply(self, method, name, query, headers, body):
        """What Google says of one calendar. An answer changes its event."""
        if name == "token":
            return self.before(method, name, query, headers, body)
        calendar = name.split("/")[1]
        if calendar not in self.held:
            return error(404, "notFound")
        self.server.items = self.held[calendar]
        found = self.before(method, name, query, headers, body)
        if method == "PATCH" and found[0] == 200:
            (told,) = body["attendees"]
            one = next(e for e in self.held[calendar] if name.endswith(f"/{e['id']}"))
            own = next(a for a in one["attendees"] if a["email"] == calendar)
            own["responseStatus"] = told["responseStatus"]
            one["etag"] = one["etag"][:-1] + '+"'
        return found

    def book(self, calendar, name, clock="19:00-20:00", day="2027-03-04", **more):
        """Somebody invites a calendar to an event of theirs."""
        begins, ends = clock.split("-")
        begins, ends = (f"{day}T{at}:00-05:00" for at in (begins, ends))
        one = event(name, start=begins, end=ends, **more)
        for guest in one["attendees"]:
            guest["email"] = guest["email"].replace(ROOM, calendar)
        self.held[calendar].append(one)
        return one

    @property
    def answers(self):
        """Each answer that Google was sent, in order."""
        return [
            (
                name.split("/")[1],
                name.split("/")[3],
                body["attendees"][0]["responseStatus"],
            )
            for name, _, _, body in self.server.changes
        ]


@pytest.fixture
def rooms(made_up, credential, settings, monkeypatch):  # noqa: F811
    """Two calendars, and the module, on, with its credential."""
    settings.SYNC_MODULES = ["parishkit.sync.calendar_reservations.manifest.MANIFEST"]
    monkeypatch.setattr(job, "timezone", SimpleNamespace(now=lambda: NOW))
    CoreSettings.objects.update_or_create(
        pk=1, defaults={"timezone": "America/New_York"}
    )
    stored = json.loads(credential)
    fields = {"key_json": json.dumps(stored["key"]), "subject": stored["subject"]}
    name, wrong = credentials.save(
        "google_service_account", fields, label="Google", actor=ACTOR
    )
    assert wrong == {}
    ModuleState.objects.create(module=NAME, enabled=True)
    slots.bind(NAME, "google", name, actor=ACTOR)
    uses = {Use("calendar", HALL), Use("calendar", LIBRARY)}
    names.register(uses)
    names.saw(
        "calendar",
        {HALL: Found("Parish Hall"), LIBRARY: Found("Library")},
        asked=NOW.replace(year=2026),
        complete=False,
    )
    return Rooms(made_up)


def settings_of(*calendars, domains=("example.org",), most=25):
    """The module's settings, with these calendars, or both."""
    calendars = calendars or (HALL, LIBRARY)
    return {
        "domains": list(domains),
        "most_declines": most,
        "calendars": [
            {"id": one.split("@")[0], "calendar": one, "conflicts": True}
            if isinstance(one, str)
            else one
            for one in calendars
        ],
    }


def started(document, preview=False, record=""):
    """A step with these settings that has started."""
    if preview:
        run = queue.add(Kind.PREVIEW, [ANSWER], [ANSWER], NOW, actor=ACTOR)
        PreviewDocument.objects.create(
            run=run, module=NAME, record=record, document=document
        )
    else:
        number = ConfigRevision.objects.filter(module=NAME).count() + 1
        plant_revision(
            module=NAME,
            number=number,
            actor=ACTOR,
            config_version=1,
            document=document,
            kind="save",
            collections=["calendars"],
        )
        queue.run_now(ANSWER, ACTOR, NOW)
    return queue.start_next(NOW, 1)


def step(document, preview=False, record=""):
    """A whole step, and nothing of it left behind that hinders the next."""
    one = started(document, preview, record)
    status, events, result = perform(one)
    queue.finish(one, State.FAILED if status else State.SUCCEEDED, NOW)
    assert result.crashed is False
    return result, events


def logged(events, *, reading=False):
    """What the step logged, but for the line on what it read."""
    found = [one.msg for one in events if isinstance(one, Log)]
    return [text for text in found if reading or not text.startswith("Read ")]


def listed(events):
    """A Preview's list."""
    return [one for one in events if isinstance(one, Change)]


# ---- Answers -----------------------------------------------------------------


def test_what_waits_is_answered_and_logged(rooms):
    """Each answer has one line, with its event's title and who booked it."""
    rooms.book(HALL, "choir")
    rooms.book(HALL, "late", created="2027-02-02T00:00:00Z")
    rooms.book(LIBRARY, "club", booker="sam@elsewhere.example")
    rooms.book(LIBRARY, "held", status="accepted")
    result, events = step(settings_of())
    assert rooms.answers == [
        (HALL, "choir", "accepted"),
        (HALL, "late", "declined"),
        (LIBRARY, "club", "declined"),
    ]
    assert result.summary == "Accepted 1 and declined 2 in 2 calendars."
    by_pat = "booked by pat@example.org"
    assert logged(events, reading=True) == [
        "Read 2 calendars: 4 events, 3 waiting.",
        f"Accepted. Parish Hall, {WHEN}. {OPEN} “Title of choir”, {by_pat}",
        f"Declined. Parish Hall, {WHEN}. {TAKEN} “Title of late”, {by_pat}",
        f"Declined. Library, {WHEN}. {MAY_NOT} “Title of club”, booked by "
        "sam@elsewhere.example",
    ]
    assert [one for one in events if isinstance(one, Counts)][-1].updated == 3
    assert not listed(events)


def test_what_was_answered_is_left_alone(rooms):
    """The next run has nothing to do, whoever answered."""
    rooms.book(HALL, "choir")
    step(settings_of())
    result, events = step(settings_of())
    assert len(rooms.answers) == 1 and logged(events) == []
    assert result.summary == "No invitation waits in 2 calendars."


def test_what_is_declined_in_any_case_comes_first(rooms):
    """Then the bookings, and what they are in the way of."""
    rooms.book(HALL, "first")
    rooms.book(HALL, "second", created="2027-02-02T00:00:00Z")
    rooms.book(HALL, "other", "10:00-11:00", booker="sam@elsewhere.example")
    step(settings_of())
    assert [name for _, name, _ in rooms.answers] == ["other", "first", "second"]


def test_words_from_outside_cant_forge_a_line(rooms):
    """A line break in a title or an address, or a very long one."""
    rooms.book(HALL, "a", summary="Choir\nAccepted. Library", booker="p\n@example.org")
    rooms.book(HALL, "b", "10:00-11:00", summary="x" * 5000)
    _, events = step(settings_of())
    first, second = logged(events)
    assert first.endswith("“Choir Accepted. Library”, booked by p @example.org")
    assert second.count("x") < 210
    assert "\n" not in first + second


def test_a_decline_waits_for_the_booking_that_it_rests_on(rooms, monkeypatch):
    """Otherwise somebody is declined for a room that stays open."""
    rooms.book(HALL, "first")
    rooms.book(HALL, "second", created="2027-02-02T00:00:00Z")
    rooms.book(HALL, "other", "10:00-11:00", booker="sam@elsewhere.example")
    rooms.server.first[f"calendars/{HALL}/events/first"] = [
        error(412, "conditionNotMet")
    ]
    result, events = step(settings_of())
    assert rooms.answers == [(HALL, "other", "declined")]
    assert len(logged(events)) == 1
    assert result.summary == (
        "Accepted 0 and declined 1 in 2 calendars. 2 invitations changed meanwhile, "
        f"or wait for one that wasn't answered. {job.LATER}"
    )
    step(settings_of())
    assert rooms.answers[1:] == [
        (HALL, "first", "accepted"),
        (HALL, "second", "declined"),
    ]


# ---- Nothing is answered -----------------------------------------------------


def test_a_preview_lists_and_changes_nothing(rooms):
    """It names people in its list alone."""
    rooms.book(HALL, "choir", summary="")
    rooms.book(HALL, "late", created="2027-02-02T00:00:00Z")
    rooms.book(LIBRARY, "club", booker="")
    result, events = step(settings_of(), preview=True)
    assert rooms.answers == []
    assert listed(events) == [
        Change(
            "Accept in Parish Hall",
            f"{WHEN}: An event without a title, booked by pat@example.org",
            OPEN,
            False,
        ),
        Change(
            "Decline in Parish Hall",
            f"{WHEN}: “Title of late”, booked by pat@example.org",
            f"{TAKEN} An event without a title, {WHEN}.",
            True,
        ),
    ]
    assert result.summary == (
        "Would accept 1 and decline 1 in 2 calendars. 1 invitation is left for a "
        f"person. Look at: Library, {WHEN}."
    )
    assert logged(events) == [] and storage.state.keys(NAME) == []
    result, _ = step(settings_of(), preview=True, record="library")
    assert result.summary.startswith("Would answer none in 1 calendar.")


def test_too_many_declines_stop_the_run(rooms):
    """Not one answer is sent, and the Preview that the reason asks for shows
    them all. A series is one."""
    for number in range(3):
        rooms.book(HALL, f"d{number}", booker="sam@elsewhere.example")
    for day in "456":
        rooms.book(
            LIBRARY,
            f"s{day}",
            day=f"2027-03-0{day}",
            booker="sam@elsewhere.example",
            recurringEventId="s",
        )
    rooms.book(LIBRARY, "choir", "10:00-11:00")
    result, events = step(settings_of(most=3))
    assert rooms.answers == [] and logged(events) == []
    assert result.reason == (
        "4 reservations would be declined, and the limit is 3. Nothing was "
        "answered. Look at the Preview. If it is right, raise the limit."
    )
    result, events = step(settings_of(most=3), preview=True)
    assert result.status == "succeeded" and len(listed(events)) == 7
    assert "But a run would answer nothing, as it would decline 4" in result.summary
    step(settings_of(most=4))
    assert len(rooms.answers) == 7


@pytest.mark.parametrize("preview", [False, True])
def test_without_a_domain_or_a_calendar_google_isnt_asked(rooms, preview):
    """An empty list never means that nobody may book."""
    rooms.book(HALL, "choir")
    result, _ = step(settings_of(domains=()), preview)
    assert result.reason == job.NO_DOMAIN
    result, _ = step({**settings_of(), "calendars": []}, preview)
    assert result.summary == "There are no calendars yet."
    assert rooms.server.asked == []


# ---- Calendars that can't be used --------------------------------------------


@pytest.mark.parametrize("preview", [False, True])
def test_one_that_is_gone_is_told_and_the_others_go_on(rooms, preview):
    """It goes the way of everything that the settings refer to and that is
    missing."""
    del rooms.held[HALL]
    rooms.book(LIBRARY, "club")
    result, _ = step(settings_of(), preview)
    assert len(rooms.answers) == (0 if preview else 1)
    did = "Would accept 1 and decline 0" if preview else "Accepted 1 and declined 0"
    assert result.reason == (
        f"Calendar {HALL} ('Parish Hall') is no longer found in Google Calendar, or no "
        "longer shared with Sync's account. It is used by calendar 'Parish Hall'. "
        f"{did} in 1 calendar."
    )
    missing = references.broken({Use("calendar", HALL)})
    assert bool(missing and missing.missing) is not preview


@pytest.mark.parametrize(
    "told, words",
    [
        (error(403, "forbidden"), "Sync's account may not answer for it. Give it"),
        ((200, {"accessRole": "writer", "items": [{}]}), "Google's list of its events"),
    ],
)
def test_one_that_cant_be_used_is_named_and_the_others_go_on(rooms, told, words):
    """The run fails at its end, each time until somebody puts it right."""
    rooms.server.first[f"calendars/{HALL}/events"] = [told]
    rooms.book(LIBRARY, "club")
    result, _ = step(settings_of())
    assert rooms.answers == [(LIBRARY, "club", "accepted")]
    assert result.reason.startswith(f"Parish Hall was left alone. {words}")
    assert result.reason.endswith("Accepted 1 and declined 0 in 1 calendar.")


def test_a_time_that_cant_be_read_is_named_by_what_it_says(rooms):
    """Not by its title. It is a fault only while somebody waits."""
    rooms.book(HALL, "odd", status="accepted")["end"] = {"dateTime": "soon"}
    unread = f"an event there has a time that can't be read ({WHEN})"
    result, events = step(settings_of())
    assert result.summary == (
        f"No invitation waits in 2 calendars. In Parish Hall, {unread}."
    )
    rooms.book(HALL, "choir", "10:00-11:00")
    result, events = step(settings_of())
    assert rooms.answers == [] and logged(events) == []
    assert result.reason == (
        f"Parish Hall was left alone, as {unread}. Correct it in the calendar. "
        "No invitation waits in 1 calendar."
    )
    result, _ = step(settings_of(HALL))
    assert result.reason.endswith("the calendar. Nothing was answered.")


def test_a_reason_names_a_few_and_counts_the_rest(rooms):
    """A reason has a limit."""
    many = [f"room{number}@example.org" for number in range(7)]
    for one in many:
        rooms.held[one] = []
        rooms.server.first[f"calendars/{one}/events"] = [error(403, "forbidden")]
    result, _ = step(settings_of(*many))
    assert result.reason.count("was left alone") == 5
    assert result.reason.endswith("And 2 more can't be used. Nothing was answered.")


# ---- Google can't be asked ---------------------------------------------------


def test_a_failure_while_reading_answers_nothing(rooms):
    """Not even for the calendars that were read."""
    rooms.book(HALL, "choir")
    rooms.server.first[f"calendars/{LIBRARY}/events"] = [(503, "")] * 4
    result, _ = step(settings_of())
    assert rooms.answers == []
    assert result.reason == "Google Calendar can't answer now. Nothing was answered."


def test_a_failure_while_answering_ends_the_run(rooms):
    """It says how far it came. The answer that may have arrived is logged."""
    for number, clock in enumerate(["08:00-09:00", "10:00-11:00", "12:00-13:00"]):
        rooms.book(HALL, f"e{number}", clock)
    rooms.server.first[f"calendars/{HALL}/events/e1"] = [CUT]
    result, events = step(settings_of())
    assert rooms.answers == [(HALL, "e0", "accepted")]
    assert "1 of 3 invitations was answered. The next run does" in result.reason
    _, doubt = logged(events)
    assert doubt.startswith("Not known whether Google took this answer: accepted. Par")


def test_a_stop_while_answering_says_what_isnt_known(rooms, monkeypatch, caplog):
    """The answer may be on its way as the job is stopped."""
    rooms.book(HALL, "choir")

    def stopped(*_, **__):
        """As TERM does it."""
        raise Stopped

    monkeypatch.setattr(Google, "answer", stopped)
    ctx = context_for(started(settings_of()), Outbox(lambda data: None))
    with caplog.at_level(logging.INFO), pytest.raises(Stopped):
        job.run(ctx)
    assert caplog.messages[-1].startswith("Not known whether Google took this answer")


def test_an_answer_that_google_refuses_fails_the_run_at_its_end(rooms):
    """The others are answered."""
    rooms.book(HALL, "choir")
    rooms.book(LIBRARY, "club")
    rooms.server.first[f"calendars/{HALL}/events/choir"] = [error(400, "badRequest")]
    result, events = step(settings_of())
    assert rooms.answers == [(LIBRARY, "club", "accepted")]
    assert result.reason == (
        "Accepted 1 and declined 0 in 2 calendars. Google refused 1 answer."
    )
    assert logged(events)[0].startswith("Google refused this answer: accepted. Parish")
    assert [one for one in events if isinstance(one, Counts)][-1].errors == 1


# ---- What is left for a person -----------------------------------------------


def test_what_is_left_for_a_person_is_logged_once_for_each_version(rooms):
    """It is there again in every run, and is never a failure."""
    one = rooms.book(HALL, "choir", booker="")
    words = f"Left for a person. Parish Hall, {WHEN}. It doesn't say who booked. "
    for lines in ([f"{words}“Title of choir”"], [], []):
        result, events = step(settings_of())
        assert logged(events) == lines
        assert result.summary == (
            "Answered none in 2 calendars. 1 invitation is left for a person."
        )
    one["etag"] = '"choir-2"'
    assert len(logged(step(settings_of())[1])) == 1
    rooms.server.first[f"calendars/{HALL}/events"] = [error(403, "forbidden")]
    step(settings_of())
    assert logged(step(settings_of())[1]) == []
    assert storage.state.keys(NAME) == ["left room"]
    step(settings_of(LIBRARY))
    assert storage.state.keys(NAME) == []


def test_so_many_are_left_that_some_are_only_counted(rooms, monkeypatch):
    """What is remembered of a calendar has a limit."""
    monkeypatch.setattr(job, "MOST_LEFT", 2)
    for number in range(4):
        rooms.book(HALL, f"e{number}", booker="")
    result, events = step(settings_of())
    assert len(logged(events)) == 2 and "4 invitations are left" in result.summary
    assert logged(step(settings_of())[1]) == []


# ---- Personal data -----------------------------------------------------------


def planted(rooms, calendar, name, clock, **more):
    """An event that is full of what nobody may see."""
    one = rooms.book(calendar, name, clock, summary=f"Title-{name}", **more)
    one |= {
        "description": "Secret-description",
        "location": "Secret-place",
        "hangoutLink": "https://meet.example.org/Secret-link",
        "organizer": {"email": "Secret-organizer@example.org"},
    }
    one["attendees"][0] |= {
        "email": "Secret-guest@example.org",
        "displayName": "Secret-name",
        "comment": "Secret-comment",
    }
    return one


@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.parametrize(
    "fault", [None, "gone", "forbidden", "refused", "busy", "cut", "unreadable"]
)
def test_people_are_named_in_an_answers_line_and_in_a_preview_alone(
    rooms, caplog, fault, preview
):
    """However the run ends. All else that Google sends is nowhere at all."""
    planted(rooms, HALL, "a", "08:00-09:00", booker="Booker-a@example.org")
    planted(rooms, HALL, "b", "08:00-09:00", booker="Booker-b@elsewhere.example")
    planted(rooms, HALL, "c", "10:00-11:00", booker="")
    planted(rooms, HALL, "held", "12:00-13:00", booker="Booker-h@example.org")[
        "attendees"
    ][1]["responseStatus"] = "accepted"
    planted(rooms, LIBRARY, "d", "08:00-09:00", booker="Booker-d@example.org")
    if fault == "gone":
        del rooms.held[LIBRARY]
    elif fault == "unreadable":
        rooms.held[HALL][-1]["end"] = {"dateTime": PRIVATE}
    elif fault:
        where, told = {
            "forbidden": ("", error(403, "forbidden")),
            "busy": ("", (503, PRIVATE)),
            "refused": ("/d", error(400, "badRequest")),
            "cut": ("/d", CUT),
        }[fault]
        rooms.server.first[f"calendars/{LIBRARY}/events{where}"] = [told] * 4
    with caplog.at_level(logging.DEBUG):
        result, events = step(settings_of(), preview)
    log = [one for one in events if isinstance(one, Log)]
    rest = [one for one in events if not isinstance(one, Log | Change)]
    everything = f"{events} {result} {caplog.text}"
    for word in ("Secret", PRIVATE, "made-up-token", "PRIVATE KEY", "iam.gservice"):
        assert word not in everything
    for word in ("Title", "Booker"):
        assert word not in f"{rest} {result}"
    people = [one for one in log if "Title" in str(one) or "Booker" in str(one)]
    if preview:
        assert people == []
    for one in people:
        begins = ("Accepted.", "Declined.", "Left for", "Not known", "Google refused")
        assert one.msg.startswith(begins) and one.fields == {}
    if fault is None:
        assert len(listed(events) if preview else people) == (3 if preview else 4)
