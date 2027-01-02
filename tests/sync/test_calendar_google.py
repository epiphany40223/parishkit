"""Reading a calendar's events and answering one (#2223).

Nothing here reaches Google. ``made_up`` is a small server on this computer
that stands in its place: it keeps events, gives them in pages, and records
every change that it is asked for. Any other address fails the test.
"""

import base64
import json
import logging
import os
import subprocess
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit
from zoneinfo import ZoneInfo

import pytest
import requests
from django.apps import apps

from parishkit.sync.calendar_reservations import google as client
from parishkit.sync.calendar_reservations.google import Gone, Google, Sent, Unusable
from parishkit.sync.modules import bounded, google_calendar
from parishkit.sync.modules.lookups import Failed
from parishkit.sync.secrets import kinds

from .test_calendar_decide import ROOM, raw
from .test_google_calendar import PRIVATE, credential, error  # noqa: F401

ZONE = ZoneInfo("America/New_York")
NOW = datetime(2027, 3, 1, 15, 0, tzinfo=UTC)
EVENTS = f"calendars/{ROOM}/events"
ONE = f"{EVENTS}/one"
CUT = object()  # the connection ends without an answer


class MadeUp(ThreadingHTTPServer):
    """Google's stand-in. ``first`` holds answers to give, by address, before
    the ones that follow from its events: a status and a JSON object or text,
    with headers if there are three, or ``CUT``."""

    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self.server_address[1]}"
        self.items, self.role, self.page = [], "writer", 250
        self.first, self.asked, self.changes = {}, [], []

    def reply(self, method, name, query, headers, body):
        """What Google would answer."""
        if name == "token":
            return 200, {"access_token": "made-up-token", "expires_in": 3600}
        if method == "PATCH":
            self.changes.append((name, query, headers, body))
            event = next(e for e in self.items if name.endswith(f"/{e['id']}"))
            if headers.get("If-Match") != event["etag"]:
                return error(412, "conditionNotMet")
            return 200, {"id": event["id"]}
        if not name.endswith("/events"):  # one event, as it is now
            found = [e for e in self.items if name.endswith(f"/{e['id']}")]
            return (200, found[0]) if found else error(404, "notFound")
        at = int(query.get("pageToken", ["0"])[0])
        following = at + self.page
        more = {"nextPageToken": str(following)} if following < len(self.items) else {}
        return 200, {
            "accessRole": self.role,
            "items": self.items[at:following],
            **more,
        }


class Handler(BaseHTTPRequestHandler):
    """One request to ``MadeUp``."""

    def answer(self):
        """Note what was asked, and answer it."""
        parts = urlsplit(self.path)
        name = unquote(parts.path).removeprefix("/calendar/").strip("/")
        query = parse_qs(parts.query)
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.loads(data) if self.command == "PATCH" else data.decode()
        made_up = self.server
        made_up.asked.append((self.command, name, query, body))
        queue = made_up.first.get(name)
        found = (
            queue.pop(0)
            if queue
            else made_up.reply(self.command, name, query, self.headers, body)
        )
        if found is CUT:
            self.close_connection = True
            return
        status, content, *more = found
        text = content if isinstance(content, str) else json.dumps(content)
        self.send_response(status)
        for key, value in (more[0] if more else {}).items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(text.encode())))
        self.end_headers()
        self.wfile.write(text.encode())

    do_GET = do_POST = do_PATCH = answer

    def log_message(self, *_):
        """Say nothing."""


@pytest.fixture(autouse=True)
def made_up():
    """Google's stand-in, for the whole test."""
    with in_googles_place() as server:
        yield server


@contextmanager
def in_googles_place():
    """Run a ``MadeUp`` that everything asks instead of Google."""
    with MadeUp() as server, pytest.MonkeyPatch.context() as patch:
        thread = threading.Thread(target=server.serve_forever, args=(0.01,))
        thread.start()
        patch.setenv("NO_PROXY", "127.0.0.1")
        patch.setattr(bounded, "SCHEMES", ("https", "http"))
        patch.setattr(google_calendar, "TOKEN", f"{server.address}/token")
        patch.setattr(google_calendar, "API", f"{server.address}/calendar")
        try:
            yield server
        finally:
            server.shutdown()
            thread.join(5)


@pytest.fixture(autouse=True)
def waits(monkeypatch):
    """The waits before another try, none of which takes real time."""
    waited = []
    monkeypatch.setattr(client.time, "sleep", waited.append)
    return waited


@pytest.fixture
def google(credential):  # noqa: F811
    """What a run asks through."""
    return Google(credential)


def event(name="one", **more):
    """One as Google keeps it, with its mark."""
    return raw(name, etag=f'"{name}-1"', **more)


def events(google, seconds=300, **more):
    """What the room holds."""
    return google.events(
        ROOM, now=NOW, zone=ZONE, ends=time.monotonic() + seconds, **more
    )


def answer(google, accept=True, seconds=300):
    """Answer the room's first event, as it was read."""
    one = events(google)[0]
    return send(google, one, accept, seconds)


def send(google, one, accept=True, seconds=300):
    """Answer this event, as it was read."""
    ends = time.monotonic() + seconds
    return google.answer(ROOM, one, accept, zone=ZONE, ends=ends)


def names(made_up, method="GET"):
    """The addresses asked with this method, in order."""
    return [name for how, name, *_ in made_up.asked if how == method]


# ---- The check of a credential -----------------------------------------------


@pytest.fixture
def checked(credential):  # noqa: F811
    """Checks the credential, as the module registers it when Sync starts."""
    apps.get_app_config("sync_calendar_reservations").ready()
    return lambda: kinds.run_check("google_service_account", credential)


def test_a_credential_is_checked_with_a_token_alone(checked, made_up):
    """For the account that it names. No calendar is asked for."""
    assert checked() is True
    ((how, name, _, body),) = made_up.asked
    assert (how, name) == ("POST", "token")
    claims = parse_qs(body)["assertion"][0].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(claims + "=="))
    assert claims["sub"] == "admin@example.org"


def test_a_scope_that_is_missing_is_no_fault_of_the_credential(checked, made_up):
    """Another module may need it for something else, or it is granted later."""
    made_up.first["token"] = [(401, {"error": "unauthorized_client"})]
    assert checked() is True


@pytest.mark.parametrize(
    "answer, words",
    [
        ((400, {"error": "invalid_grant"}), google_calendar.REFUSED),
        ((503, PRIVATE), google_calendar.BUSY),
        ((200, PRIVATE), google_calendar.UNCLEAR),
        (CUT, f"{google_calendar.UNREACHABLE} Try again later."),
    ],
)
def test_a_credential_that_fails_is_told_in_syncs_words(
    checked, made_up, caplog, answer, words
):
    """The form shows them, and nothing of what Google said or of the key."""
    made_up.first["token"] = [answer] * 5  # the client library asks again
    with caplog.at_level(logging.DEBUG), pytest.raises(kinds.CheckFailed) as caught:
        checked()
    assert str(caught.value) == words
    said = "".join(traceback.format_exception(caught.value)) + caplog.text
    assert PRIVATE not in said and "admin@example.org" not in said


def test_the_libraries_log_nothing_of_a_check(checked, made_up, caplog):
    """They would say what was asked, and of whom."""
    with caplog.at_level(logging.DEBUG):
        assert checked() is True
        assert caplog.records == []
        logging.getLogger("urllib3").debug("afterwards")
    assert "afterwards" in caplog.text


def test_the_check_ends_in_time(checked, made_up, monkeypatch):
    """A person waits for the page."""
    assert client.CHECKING == 20
    monkeypatch.setattr(client, "CHECKING", 0)
    with pytest.raises(kinds.CheckFailed, match="Try again in a few minutes"):
        checked()


def test_the_portal_starts_without_the_client_library():
    """google-auth comes with the first check, as the server is small."""
    code = (
        "import django, sys; django.setup(); "
        "print(any(name.startswith('google') for name in sys.modules))"
    )
    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "parishkit.sync.settings.test"}
    done = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True
    )
    assert done.stdout.strip() == "False", done.stderr


# ---- Reading -----------------------------------------------------------------


def test_events_come_from_every_page(google, made_up):
    """In Google's order, with one token for them all."""
    made_up.items = [event(f"e{number}") for number in range(5)]
    made_up.page = 2
    assert [one.id for one in events(google)] == ["e0", "e1", "e2", "e3", "e4"]
    assert names(made_up) == [EVENTS] * 3
    assert names(made_up, "POST") == ["token"]
    assert made_up.changes == []
    assert google.requests == 3 and google.bytes > 500


def test_an_empty_calendar_has_no_events(google, made_up):
    """Also where Google leaves the empty list out."""
    assert events(google) == []
    made_up.first[EVENTS] = [(200, {"accessRole": "owner"})]
    assert events(google) == []


def test_little_is_asked_for(google, made_up):
    """From now on, each date of a series, and no guest, description or
    place. The title is for the log line of its answer."""
    events(google)
    (query,) = [query for how, _, query, _ in made_up.asked if how == "GET"]
    assert query == {
        "singleEvents": ["true"],
        "orderBy": ["startTime"],
        "timeMin": ["2027-03-01T15:00:00+00:00"],
        "timeMax": [(NOW + timedelta(days=547)).isoformat()],
        "maxResults": ["250"],
        "maxAttendees": ["1"],
        "fields": [
            "nextPageToken,accessRole,items(id,etag,status,recurringEventId,"
            "creator/email,created,updated,start,end,transparency,"
            "organizer/self,attendeesOmitted,"
            "attendees(email,responseStatus,self),summary)"
        ],
    }


def test_the_token_is_for_events_alone(google, made_up):
    """Neither for all of Google Calendar nor for the lookups' lists."""
    from google.auth import jwt

    events(google)
    body = next(body for how, *_, body in made_up.asked if how == "POST")
    claims = jwt.decode(parse_qs(body)["assertion"][0], verify=False)
    assert claims["scope"] == "https://www.googleapis.com/auth/calendar.events"


@pytest.mark.parametrize("accept,word", [(True, "accepted"), (False, "declined")])
def test_an_answer_is_the_rooms_alone(google, made_up, accept, word):
    """The one form of change that is ever sent: no other guest and nothing of
    the event, and only if it is still as it was read."""
    made_up.items = [event()]
    assert answer(google, accept) is Sent.DONE
    ((name, query, headers, body),) = made_up.changes
    assert name == ONE
    assert query == {"sendUpdates": ["all"], "fields": ["id"]}
    assert headers["If-Match"] == '"one-1"'
    assert body == {
        "attendeesOmitted": True,
        "attendees": [{"email": ROOM, "responseStatus": word}],
    }


def test_ids_stay_inside_their_address(google, made_up):
    """Whatever characters they have."""
    made_up.items = [event("a/b?c#d")]
    assert answer(google) is Sent.DONE
    assert made_up.changes[0][0] == f"{EVENTS}/a/b?c#d"


def test_an_event_that_changed_meanwhile_isnt_answered(google, made_up):
    """Moved, or gone. The next run decides anew."""
    made_up.items = [event()]
    one = events(google)[0]
    made_up.items[0]["etag"] = '"one-2"'
    assert send(google, one) is Sent.CHANGED
    for gone in (error(404, "notFound"), error(410, "deleted")):
        made_up.first[ONE] = [gone]
        assert send(google, one) is Sent.CHANGED
    assert names(made_up) == [EVENTS]  # none was read again


@pytest.fixture
def series(google, made_up, monkeypatch):
    """Three dates of a series, as they were read, and another event. Each
    answer to one of them changes the version of all."""
    made_up.items = [
        event(
            f"s{day}",
            start=f"2027-03-0{day}T19:00:00-05:00",
            end=f"2027-03-0{day}T20:00:00-05:00",
            **more,
        )
        for day, more in ((4, SERIES), (5, SERIES), (6, SERIES), (7, {}))
    ]
    reply = made_up.reply

    def changing(method, *more):
        """As Google may do it."""
        found = reply(method, *more)
        if method == "PATCH" and found[0] == 200:
            for each in made_up.items:
                each["etag"] = each["etag"][:-1] + '+"'
        return found

    monkeypatch.setattr(made_up, "reply", changing)
    return events(google)


SERIES = {"recurringEventId": "s"}


def test_a_series_is_answered_though_each_answer_changes_the_rest(
    google, made_up, series
):
    """Each date alone, never the whole series, and once more at most."""
    first, second, third, other = series
    assert send(google, first) is Sent.DONE
    assert send(google, second) is Sent.DONE
    assert send(google, third, False) is Sent.DONE
    assert send(google, other) is Sent.CHANGED  # no date of the series
    sent = [name.rpartition("/")[2] for name in names(made_up, "PATCH")]
    assert sent == ["s4", "s5", "s5", "s6", "s6", "s7"]
    assert names(made_up)[1:] == [f"{EVENTS}/s5", f"{EVENTS}/s6"]
    query = [query for how, _, query, _ in made_up.asked if how == "GET"][1]
    assert query["maxAttendees"] == ["1"] and "summary" not in query["fields"][0]


def test_an_event_in_two_rooms_is_answered_in_both(google, made_up, series):
    """The first room's answer may change the version that the second has."""
    *_, other = series
    other_room = "library@example.org"
    for room in (ROOM, other_room):
        for each in made_up.items:
            each["attendees"][1]["email"] = room
        ends = time.monotonic() + 300
        one = replace(other, address=room)
        assert google.answer(room, one, True, zone=ZONE, ends=ends) is Sent.DONE
    rooms = [name.split("/")[1] for name in names(made_up, "PATCH")]
    assert rooms == [ROOM, other_room, other_room]


@pytest.mark.parametrize(
    "change",
    [
        {"start": {"dateTime": "2027-03-05T08:00:00-05:00"}},
        # By seconds, so that the words for its time stay the same.
        {"start": {"dateTime": "2027-03-05T19:00:30-05:00"}},
        {"end": {"dateTime": "2027-03-05T23:30:00-05:00"}},
        {"attendees": [{"email": ROOM, "responseStatus": "accepted"}]},
        {"creator": {"email": "sam@example.org"}},
        {"transparency": "transparent"},
        {"status": "cancelled"},
        {"recurringEventId": "another"},
        {"etag": "*"},
        {"id": "another"},
    ],
)
def test_a_date_of_which_more_has_changed_waits(google, made_up, series, change):
    """What was decided may not hold for it any more."""
    first, second, *_ = series
    assert send(google, first) is Sent.DONE
    made_up.first[f"{EVENTS}/s5"] = [
        error(412, "conditionNotMet"),
        (200, made_up.items[1] | change),
    ]
    assert send(google, second) is Sent.CHANGED
    assert names(made_up, "PATCH") == [f"{EVENTS}/s4", f"{EVENTS}/s5"]


def test_a_date_is_sent_once_more_and_not_again(google, made_up, series):
    """It is left to the next run. So is one that Google doesn't show."""
    first, second, third, _ = series
    assert send(google, first) is Sent.DONE
    refused = error(412, "conditionNotMet")
    made_up.first[f"{EVENTS}/s5"] = [refused, (200, made_up.items[1]), refused]
    assert send(google, second) is Sent.CHANGED
    for nothing in (error(404, "notFound"), (200, PRIVATE), (200, [])):
        made_up.first[f"{EVENTS}/s6"] = [refused, nothing]
        assert send(google, third) is Sent.CHANGED
    assert len(names(made_up, "PATCH")) == 6


def test_a_read_is_never_an_open_answer(google, made_up, monkeypatch):
    """Only a sent answer is, from the moment it leaves. A read that fails, or
    that comes after an answer, leaves nothing open."""
    seen, real = [], google_calendar.Session.request

    def request(session, method, *args, **more):
        """Note what a stop would find while the request is under way."""
        seen.append((method, google.in_doubt))
        return real(session, method, *args, **more)

    monkeypatch.setattr(google_calendar.Session, "request", request)
    made_up.items = [event()]
    assert answer(google) is Sent.DONE and google.in_doubt
    assert seen == [("POST", False), ("GET", False), ("PATCH", True)]
    events(google)
    assert seen[3:] == [("GET", False)] and not google.in_doubt
    made_up.first[EVENTS] = [(500, "")] * 4
    with pytest.raises(Failed):
        events(google)
    assert seen[4:] == [("GET", False)] * 4 and not google.in_doubt


def test_an_answer_that_stalls_is_never_sent_again(google, made_up, monkeypatch):
    """Google may have taken it before it fell silent."""
    monkeypatch.setattr(client, "REQUEST", 0.5)
    made_up.items = [event()]
    release = threading.Event()
    reply = made_up.reply

    def hang(method, *more):
        """No answer to an answer."""
        if method == "PATCH":
            release.wait(10)
        return reply(method, *more)

    monkeypatch.setattr(made_up, "reply", hang)
    one = events(google)[0]
    with pytest.raises(Failed) as raised:
        send(google, one)
    assert raised.value.words == client.BUSY
    assert names(made_up, "PATCH") == [ONE]
    release.set()


BAD_VERSIONS = ["", "*", "one-1", '"one 1"', '"öne"', '"one\n"', '"a", "b"', 'W/"one"']


@pytest.mark.parametrize("version", BAD_VERSIONS)
def test_a_version_has_googles_form(google, made_up, version):
    """Any other could stand for any state of the event. It is refused as the
    list is read, and again before an answer is sent."""
    made_up.items = [event()]
    one = events(google)[0]
    with pytest.raises(ValueError, match="waits"):
        send(google, replace(one, version=version))
    made_up.items[0]["etag"] = version
    with pytest.raises(Unusable) as raised:
        events(google)
    assert raised.value.words == client.BAD_LIST
    assert made_up.changes == []


@pytest.mark.parametrize("status", ["accepted", "declined", "tentative"])
def test_only_an_invitation_that_waits_can_be_answered(google, made_up, status):
    """Whoever calls it: what a person answered stands."""
    made_up.items = [event(status=status)]
    with pytest.raises(ValueError, match="waits"):
        answer(google)
    assert made_up.changes == []


def test_a_refused_answer_concerns_that_event_alone(google, made_up, waits):
    """It isn't sent again."""
    made_up.items = [event()]
    made_up.first[ONE] = [error(403, "forbiddenForNonOrganizer")]
    assert answer(google) is Sent.REFUSED
    assert names(made_up, "PATCH") == [ONE] and waits == []


@pytest.mark.parametrize(
    "busy",
    [
        (429, ""),
        error(403, "rateLimitExceeded"),
        error(403, "userRateLimitExceeded"),
    ],
)
def test_too_many_requests_is_tried_again(google, made_up, waits, busy):
    """Google then did nothing. After five times it has had enough."""
    made_up.items = [event()]
    made_up.first[ONE] = [busy] * 4
    assert answer(google) is Sent.DONE
    assert waits == [2, 4, 8, 16]
    made_up.first[ONE] = [busy] * 5
    with pytest.raises(Failed) as raised:
        answer(google)
    assert raised.value.words == client.BUSY
    assert len(names(made_up, "PATCH")) == 10


@pytest.mark.parametrize(
    "lost,words",
    [
        (CUT, google_calendar.UNREACHABLE),
        ((500, PRIVATE), client.BUSY),
        ((503, PRIVATE), client.BUSY),
        ((408, PRIVATE), client.BUSY),
        ((401, PRIVATE), client.UNCLEAR),
        ((302, PRIVATE), client.UNCLEAR),
        ((200, "<html>A proxy's page</html>"), client.UNCLEAR),
        ((200, {"id": "another"}), client.UNCLEAR),
        (error(403, "calendarUsageLimitsExceeded"), client.BUSY),
        (error(403, "quotaExceeded"), client.BUSY),
        (error(403, "insufficientPermissions"), client.NO_GRANT),
    ],
)
def test_an_answer_that_may_have_arrived_is_never_sent_again(
    google, made_up, waits, lost, words
):
    """The people would get the same mail twice. So the run ends there, and
    the next one reads what the room's answer is."""
    made_up.items = [event()]
    made_up.first[ONE] = [lost]
    with pytest.raises(Failed) as raised:
        answer(google)
    assert raised.value.words == words
    assert names(made_up, "PATCH") == [ONE] and waits == []


@pytest.mark.parametrize(
    "short",
    [CUT, (429, ""), (500, ""), (503, PRIVATE), error(403, "rateLimitExceeded")],
)
def test_a_read_is_tried_again(google, made_up, waits, short):
    """After 2, 6 and 18 seconds; then the run ends."""
    made_up.items = [event()]
    made_up.first[EVENTS] = [short] * 3
    assert len(events(google)) == 1
    assert waits == [2, 6, 18]
    made_up.first[EVENTS] = [short] * 4
    with pytest.raises(Failed) as raised:
        events(google)
    assert raised.value.words in (client.BUSY, google_calendar.UNREACHABLE)
    assert names(made_up) == [EVENTS] * 8


@pytest.mark.parametrize(
    "asked,waited", [("40", [40]), ("1", [2]), ("soon", [2]), ("61", [])]
)
def test_google_says_how_long_to_wait(google, made_up, waits, asked, waited):
    """Up to a minute. More than that is left to the next run."""
    made_up.first[EVENTS] = [(429, "", {"Retry-After": asked})]
    if waited:
        assert events(google) == []
    else:
        with pytest.raises(Failed, match="can't answer now"):
            events(google)
    assert waits == waited


def test_a_wait_never_outlasts_the_time(google, made_up, waits):
    """It ends at once instead, when the time for reading would be over."""
    made_up.first[EVENTS] = [(503, "")] * 3
    with pytest.raises(Failed, match="can't answer now"):
        events(google, seconds=5)
    assert waits == [2]
    with pytest.raises(Failed, match="can't answer now"):
        events(google, seconds=-1)
    assert names(made_up) == [EVENTS] * 2


def test_one_request_has_its_own_limit(google, made_up, monkeypatch, waits):
    """Google that hangs looks like a job that does. Then it is tried again."""
    monkeypatch.setattr(client, "REQUEST", 0.5)
    release = threading.Event()
    reply = made_up.reply

    def hang(method, name, *more):
        """No events for the first time."""
        if name == EVENTS and len(names(made_up)) == 1:
            release.wait(10)
        return reply(method, name, *more)

    monkeypatch.setattr(made_up, "reply", hang)
    began = time.monotonic()
    assert events(google) == []
    assert time.monotonic() - began < 5 and waits == [2]
    release.set()


@pytest.mark.parametrize(
    "told,words,kind",
    [
        (error(404, "notFound"), client.NOT_FOUND, Gone),
        ((404, "<html>A proxy's page</html>"), client.BAD_LIST, Unusable),
        (error(403, "forbidden"), client.MAY_NOT_ANSWER, Unusable),
        (error(400, "badRequest"), client.BAD_LIST, Unusable),
        ((302, ""), client.BAD_LIST, Unusable),
        ((200, PRIVATE), client.BAD_LIST, Unusable),
        ((200, {}), client.BAD_LIST, Unusable),
        ((200, {"items": []}), client.BAD_LIST, Unusable),
        ((200, {"accessRole": "writer", "items": PRIVATE}), client.BAD_LIST, Unusable),
        ((200, {"accessRole": "writer", "items": {}}), client.BAD_LIST, Unusable),
        ((200, {"accessRole": "writer", "items": ["x"]}), client.BAD_LIST, Unusable),
        ((200, {"accessRole": "writer", "items": [{}]}), client.BAD_LIST, Unusable),
        (
            (200, {"accessRole": "writer", "items": [raw()]}),  # without its mark
            client.BAD_LIST,
            Unusable,
        ),
    ],
)
def test_one_calendar_that_cant_be_used(google, made_up, told, words, kind):
    """It alone: no other words, and never a part of its list. Only Google's
    own "not found" says that there is none."""
    made_up.first[EVENTS] = [told]
    with pytest.raises(Unusable) as raised:
        events(google)
    assert type(raised.value) is kind and raised.value.words == words
    assert PRIVATE not in "".join(traceback.format_exception(raised.value))
    assert events(google) == []  # the next calendar


@pytest.mark.parametrize("role", ["none", "freeBusyReader", "reader"])
def test_a_calendar_that_may_only_be_read_is_left(google, made_up, role):
    """Its answers would all be refused."""
    made_up.items, made_up.role = [event()], role
    with pytest.raises(Unusable, match="Give it the right to make changes"):
        events(google)


def test_a_second_page_that_fails_leaves_no_half_list(google, made_up, monkeypatch):
    """Half of the bookings would leave the room open to the others."""
    made_up.items, made_up.page = [event("a"), event("b")], 1
    made_up.first[EVENTS] = []
    reply = made_up.reply

    def broken(method, name, query, *more):
        """Nonsense after the first page."""
        if "pageToken" in query:
            return 200, {"accessRole": "writer", "items": None}
        return reply(method, name, query, *more)

    monkeypatch.setattr(made_up, "reply", broken)
    with pytest.raises(Unusable):
        events(google)


@pytest.mark.parametrize("token", [None, "", 2, ["2"], {}, "1"])
def test_a_page_token_that_cant_be_one_is_no_end(google, made_up, token):
    """Only a missing one is. One that was there before would never end."""
    made_up.first[EVENTS] = [
        (200, {"accessRole": "writer", "items": [event("a")], "nextPageToken": "1"}),
        (200, {"accessRole": "writer", "items": [event("b")], "nextPageToken": token}),
    ]
    with pytest.raises(Unusable) as raised:
        events(google)
    assert raised.value.words == client.BAD_LIST
    assert names(made_up) == [EVENTS] * 2


def test_a_calendar_without_an_end_is_left(google, made_up, monkeypatch):
    """By its events and by its pages, which may be empty; and a page that is
    too large for Sync's memory."""
    made_up.items = [event(f"e{number}") for number in range(4)]
    made_up.page = 1
    monkeypatch.setattr(client, "MOST_EVENTS", 3)
    with pytest.raises(Unusable, match="more than"):
        events(google)
    monkeypatch.setattr(client, "MOST_EVENTS", 4)
    assert len(events(google)) == 4
    monkeypatch.setattr(client, "MOST_PAGES", 3)
    with pytest.raises(Unusable, match="more than"):
        events(google)
    monkeypatch.setattr(bounded, "MOST_BYTES", 200)
    with pytest.raises(Unusable, match="can't be read"):
        events(google)


@pytest.mark.parametrize(
    "told,words",
    [
        ((400, {"error": "invalid_grant"}), google_calendar.REFUSED),
        ((401, {"error": "unauthorized_client"}), client.NO_GRANT),
        ((400, {"error": "odd"}), client.UNCLEAR),
    ],
)
def test_without_a_token_nothing_is_read(google, made_up, waits, told, words):
    """In the words for a run, and not tried again: it would be the same."""
    made_up.first["token"] = [told] * 4
    with pytest.raises(Failed) as raised:
        events(google)
    assert raised.value.words == words
    assert names(made_up) == [] and waits == []


def test_a_key_that_cant_be_used_asks_nobody(made_up):
    with pytest.raises(Failed) as raised:
        events(Google("{}"))
    assert raised.value.words == google_calendar.BAD_KEY
    assert made_up.asked == []


def test_it_shows_that_it_is_alive(credential, made_up):  # noqa: F811
    """After each request, one that failed too, but never from a timer."""
    seen = []
    made_up.items = [event()]
    made_up.first[EVENTS] = [(503, "")]
    google = Google(credential, alive=lambda: seen.append(len(made_up.asked)))
    assert answer(google) is Sent.DONE
    assert seen == [2, 3, 4]  # the token and a failure; a list; an answer


def test_no_word_of_google_or_the_libraries_is_kept(google, made_up, caplog):
    """Not in a log, an error or what an event shows of itself."""
    made_up.items = [event(summary=PRIVATE, booker="jane.doe@example.org")]
    with caplog.at_level(logging.DEBUG):
        requests.get(f"{made_up.address}/calendar/x", timeout=5)
        assert caplog.records  # the libraries do talk
        caplog.clear()
        found = events(google)
        made_up.first[ONE] = [error(500, "backendError")]
        with pytest.raises(Failed) as raised:
            answer(google)
    assert caplog.records == []
    shown = repr(found) + "".join(traceback.format_exception(raised.value))
    for secret in (PRIVATE, "jane.doe", "made-up-token"):
        assert secret not in shown


def test_every_sentence_is_one_for_a_run():
    """A run tries again by itself, so none asks a person to."""
    for name, words in vars(client).items():
        if name.isupper() and isinstance(words, str) and words.endswith("."):
            assert "Try again" not in words, name
    assert set(client.IN_A_RUN) == {google_calendar.BUSY, google_calendar.UNCLEAR}
