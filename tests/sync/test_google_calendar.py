"""Reading calendars' names from Google (#2217; modules spec, "Lookups").

Nothing here reaches Google: ``google`` answers in its place, below
``requests``, and a request that it has no answer for fails the test. The
key is made for the run.
"""

import base64
import io
import json
import time
import traceback
from urllib.parse import parse_qs, unquote, urlsplit

import pytest
import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from parishkit.sync.modules import bounded, google_calendar, lookups
from parishkit.sync.modules.google_calendar import API, TOKEN, every, read
from parishkit.sync.modules.lookups import Failed, TimedOut
from parishkit.sync.modules.names import Found

HALL, ROOM, GONE = "hall@example.org", "Room-1@example.org", "gone@example.org"
LIST = "users/me/calendarList"
# What only Google said, or only the key holds: never in an error.
PRIVATE = "Jane Doe's hospital visits"
SIGNED_IN = {"access_token": "made-up-token", "expires_in": 3600}


@pytest.fixture(scope="module")
def credential():
    """One for the whole file, as a key takes a while to make."""
    return made_up_credential()


def made_up_credential():
    """A stored credential with a working key, whose file names another
    token address than Google's."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    return json.dumps(
        {
            "key": {
                "type": "service_account",
                "client_email": "sync@parish-project.iam.gserviceaccount.com",
                "private_key": private,
                "private_key_id": "abc123",
                "token_uri": "https://elsewhere.example.org/token",
            },
            "subject": "admin@example.org",
        }
    )


class Google:
    """Answers each address as told: a status and a JSON object (or text),
    or an exception to raise. Keeps what it was asked."""

    def __init__(self):
        self.answers = {TOKEN: (200, SIGNED_IN), LIST: (200, {"items": []})}
        self.asked = []
        self.timeouts, self.streamed = [], []

    def send(self, adapter, request, **options):
        """One request, in place of ``HTTPAdapter.send``."""
        self.timeouts.append(options["timeout"])
        self.streamed.append(options["stream"])
        parts = urlsplit(request.url)
        address = f"{parts.scheme}://{parts.netloc}{parts.path}"
        name = unquote(address.removeprefix(API + "/"))
        self.asked.append((request.method, name, parse_qs(parts.query), request))
        answer = self.answers[name]
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, content = answer
        response = requests.Response()
        response.status_code = status
        response.url = request.url
        response.request = request
        text = content if isinstance(content, str) else json.dumps(content)
        response.raw = io.BytesIO(text.encode())
        if status in (301, 302, 307):
            response.headers["Location"] = "https://elsewhere.example.org/"
        return response

    def names(self):
        """What was asked for, in order."""
        return [name for _, name, _, _ in self.asked]


@pytest.fixture(autouse=True)
def google(monkeypatch):
    """Google's stand-in. No wait between tries takes real time."""
    fake = Google()
    monkeypatch.setattr(
        requests.adapters.HTTPAdapter,
        "send",
        lambda adapter, request, **options: fake.send(adapter, request, **options),
    )
    monkeypatch.setattr("google.auth._exponential_backoff.time.sleep", lambda _: None)
    return fake


def error(status, reason, message=PRIVATE):
    """An error as Google writes it, its message naming someone."""
    return status, {
        "error": {
            "code": status,
            "message": message,
            "errors": [{"reason": reason, "message": message}],
        }
    }


def ask(credential, *ids, seconds=30):
    """Read the names of ``ids``."""
    return read(credential, ids, time.monotonic() + seconds)


def test_a_calendar_is_found_on_the_list_or_by_itself(google, credential):
    """Whatever its ID's letters; one that Google doesn't have is gone, and
    nothing of the rest of the list comes back."""
    google.answers[LIST] = [
        (
            200,
            {
                "nextPageToken": "two",
                "items": [
                    {"id": "private@example.org", "summary": PRIVATE},
                    "not a calendar",
                    {"id": 7},
                ],
            },
        ),
        (200, {"items": [{"id": "HALL@example.org", "summary": "Parish Hall"}]}),
    ]
    google.answers[f"calendars/{ROOM}"] = (200, {"id": ROOM, "summary": "Room 1"})
    google.answers[f"calendars/{GONE}"] = error(404, "notFound")
    answer = ask(credential, HALL, ROOM, GONE)
    assert answer.found == {HALL: Found("Parish Hall"), ROOM: Found("Room 1")}
    assert (answer.gone, answer.unsure) == ({GONE}, set())
    assert PRIVATE not in repr(answer)
    assert google.names() == [
        TOKEN,
        LIST,
        LIST,
        f"calendars/{GONE}",
        f"calendars/{ROOM}",
    ]
    assert google.asked[1][2]["showHidden"] == ["true"]
    assert google.asked[2][2]["pageToken"] == ["two"]


def test_every_calendar_on_the_list_comes_for_the_picker(google, credential):
    """From each page, under the ID as Google writes it, and no other
    request: one that isn't on the list isn't asked for."""
    items = [{"id": "HALL@example.org", "summary": "Hall"}, {"id": 7}, "x"]
    google.answers[LIST] = [
        (200, {"nextPageToken": "two", "items": items}),
        (200, {"items": [{"id": ROOM}]}),
    ]
    answer = every(credential, time.monotonic() + 30)
    assert answer.found == {"HALL@example.org": Found("Hall"), ROOM: Found("")}
    assert (answer.gone, answer.unsure) == ((), ())
    assert google.names() == [TOKEN, LIST, LIST]


def test_it_only_reads_with_the_two_narrow_scopes(google, credential):
    """As the account the credential names, and never at the token address
    that the key file names."""
    ask(credential)
    (method, address, _, request), *reads = google.asked
    assert (method, address) == ("POST", TOKEN)
    body = request.body.decode() if isinstance(request.body, bytes) else request.body
    claims = parse_qs(body)["assertion"][0].split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(claims + "=="))
    assert claims["sub"] == "admin@example.org"
    assert claims["aud"] == TOKEN
    assert sorted(claims["scope"].split()) == [
        "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
        "https://www.googleapis.com/auth/calendar.calendars.readonly",
    ]
    assert [method for method, *_ in reads] == ["GET"]
    assert reads[0][3].headers["Authorization"] == "Bearer made-up-token"


@pytest.mark.parametrize(
    "answer",
    [
        error(403, "forbidden"),
        (404, "<html>A proxy's own page</html>"),
        (302, ""),
        (400, {"error": "odd"}),
        (200, {}),
        (200, PRIVATE),
        (200, {"id": HALL, "summary": PRIVATE}),
        (200, {"id": [ROOM], "summary": PRIVATE}),
    ],
)
def test_only_googles_own_not_found_says_that_a_calendar_is_gone(
    google, credential, answer
):
    """Anything else leaves it as it was, and so does a page that isn't
    about that calendar, which doesn't say that it is there."""
    google.answers[f"calendars/{ROOM}"] = answer
    found = ask(credential, ROOM)
    assert (found.found, found.gone, found.unsure) == ({}, set(), {ROOM})


@pytest.mark.parametrize(
    "where, answer, words",
    [
        (TOKEN, (400, {"error": "invalid_grant"}), google_calendar.REFUSED),
        (
            TOKEN,
            (
                400,
                {
                    "error": "invalid_grant",
                    "error_description": "Invalid JWT: Check your iat and exp values.",
                },
            ),
            google_calendar.CLOCK,
        ),
        (
            TOKEN,
            (400, {"error": "invalid_grant", "error_description": "It expired"}),
            google_calendar.REFUSED,
        ),
        (
            TOKEN,
            (400, {"error": "invalid_grant", "error_description": "The exp is old"}),
            google_calendar.REFUSED,
        ),
        (
            TOKEN,
            (400, {"error": "invalid_grant", "error_description": "No iat is set"}),
            google_calendar.REFUSED,
        ),
        (TOKEN, (401, {"error": "invalid_client"}), google_calendar.REFUSED),
        (TOKEN, (401, {"error": "unauthorized_client"}), google_calendar.NO_GRANT),
        (TOKEN, (400, {"error": "invalid_scope"}), google_calendar.NO_GRANT),
        (TOKEN, (403, {"error": "access_denied"}), google_calendar.NO_GRANT),
        (TOKEN, (400, {"error": "invalid_request"}), google_calendar.UNCLEAR),
        (TOKEN, (400, {"error": {"code": 1}}), google_calendar.UNCLEAR),
        (TOKEN, (403, "<html>A proxy's page</html>"), google_calendar.UNCLEAR),
        (TOKEN, (302, ""), google_calendar.UNCLEAR),
        (TOKEN, (200, {}), google_calendar.UNCLEAR),
        (TOKEN, (429, {}), google_calendar.BUSY),
        (TOKEN, (502, PRIVATE), google_calendar.BUSY),
        (TOKEN, (503, PRIVATE), google_calendar.BUSY),
        (TOKEN, (200, PRIVATE), google_calendar.UNCLEAR),
        (TOKEN, (200, [PRIVATE]), google_calendar.UNCLEAR),
        (TOKEN, requests.ConnectionError(PRIVATE), google_calendar.UNREACHABLE),
        (LIST, (401, PRIVATE), google_calendar.UNCLEAR),
        (LIST, error(403, "forbidden"), google_calendar.UNCLEAR),
        (LIST, error(403, "notACalendarUser"), google_calendar.NO_CALENDARS),
        (LIST, error(403, "calendarUsageLimitsExceeded"), google_calendar.BUSY),
        (
            LIST,
            (403, {"error": {"details": [{"reason": "SERVICE_DISABLED"}]}}),
            google_calendar.API_OFF,
        ),
        (
            LIST,
            (
                403,
                {"error": {"details": [{"reason": "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}]}},
            ),
            google_calendar.NO_GRANT,
        ),
        (LIST, error(403, "insufficientPermissions"), google_calendar.NO_GRANT),
        (LIST, error(403, "accessNotConfigured"), google_calendar.API_OFF),
        (LIST, error(403, "rateLimitExceeded"), google_calendar.BUSY),
        (LIST, (429, PRIVATE), google_calendar.BUSY),
        (LIST, (500, PRIVATE), google_calendar.BUSY),
        (LIST, (200, PRIVATE), google_calendar.UNCLEAR),
        (LIST, (200, {"items": PRIVATE}), google_calendar.UNCLEAR),
        (LIST, (302, ""), google_calendar.UNCLEAR),
        (LIST, requests.ConnectionError(PRIVATE), google_calendar.UNREACHABLE),
        (f"calendars/{ROOM}", (503, PRIVATE), google_calendar.BUSY),
    ],
)
def test_a_failure_is_told_in_syncs_own_words(google, credential, where, answer, words):
    """Never in Google's, which may name a person."""
    google.answers[where] = [answer] * 9
    with pytest.raises(Failed) as raised:
        ask(credential, ROOM)
    assert raised.value.words == words
    shown = "".join(traceback.format_exception(raised.value))
    assert PRIVATE not in shown and "direct cause" not in shown
    assert raised.value.__suppress_context__ or raised.value.__context__ is None


def test_a_key_that_cant_be_used_is_never_quoted(google):
    """Nothing is asked then."""
    bad = json.dumps(
        {
            "key": {
                "client_email": "a@example.org",
                "private_key": f"-----BEGIN PRIVATE KEY-----\n{PRIVATE}\n",
                "private_key_id": "1",
            },
            "subject": "admin@example.org",
        }
    )
    for credential in (bad, PRIVATE, "{}", "[]"):
        with pytest.raises(Failed) as raised:
            ask(credential, ROOM)
        assert raised.value.words == google_calendar.BAD_KEY
        assert raised.value.__suppress_context__
    assert google.asked == []


def test_a_calendars_id_stays_inside_its_address(google, credential):
    """Whatever characters it has."""
    odd = "a/b?c=d#e&f%2F@example.org"
    google.answers[f"calendars/{odd}"] = (200, {"id": odd, "summary": "Odd"})
    assert ask(credential, odd).found == {odd: Found("Odd")}
    address = google.asked[-1][3].url
    assert "/calendars/a%2Fb%3Fc%3Dd%23e%26f%252F%40example.org?" in address


def test_a_list_without_an_end_is_left(google, credential):
    """After many pages; what it lacked is then asked for alone."""
    google.answers[LIST] = (200, {"items": [], "nextPageToken": "again"})
    google.answers[f"calendars/{ROOM}"] = error(404, "notFound")
    assert ask(credential, ROOM).gone == {ROOM}
    assert google.names().count(LIST) == google_calendar.MOST_PAGES


def test_every_request_has_a_timeout(google, credential):
    """To connect, and to wait for a byte: never more than is left. Its
    answer is streamed: else it would be read whole, however large."""
    google.answers[f"calendars/{ROOM}"] = error(404, "notFound")
    ask(credential, ROOM, seconds=20)
    assert google.streamed == [True] * 3
    assert len(google.timeouts) == 3
    for connect, wait in google.timeouts:
        assert 0 < connect <= bounded.CONNECT and 0 < wait <= 20


def test_it_stops_at_the_end_of_its_time(google, credential):
    """Before a request and while an answer comes in."""
    with pytest.raises(TimedOut):
        ask(credential, ROOM, seconds=-1)
    assert google.asked == []


def test_an_answer_too_large_is_dropped(google, credential, monkeypatch):
    """Rather than held in the portal's memory."""
    monkeypatch.setattr(bounded, "MOST_BYTES", 1000)
    google.answers[LIST] = (200, {"items": [{"id": "x" * 2000}]})
    with pytest.raises(Failed, match="can't read"):
        ask(credential, ROOM)


def test_no_other_address_is_ever_asked(google):
    """Whatever a library under it wants: one that only begins as an allowed
    one does is another too."""
    with google_calendar.Session(time.monotonic() + 30) as session:
        for other in ("https://elsewhere.example.org/", TOKEN + "2", API + "2/x"):
            with pytest.raises(Failed):
                session.request("GET", other)
    assert google.asked == []


def test_a_bounded_session_asks_its_own_service_alone(google, monkeypatch):
    """And names that one when it fails. Without addresses it asks nobody."""
    under, alone = "https://one.example.org/v2/", "https://two.example.org/token"
    monkeypatch.setitem(google.answers, under + "list", (200, {"a": 1}))
    monkeypatch.setitem(google.answers, alone, requests.ConnectionError(PRIVATE))
    ends = time.monotonic() + 30
    with bounded.Session(ends, "Some Service", [under, alone]) as session:
        assert session.request("GET", under + "list").content == b'{"a": 1}'
        with pytest.raises(Failed, match="^Sync couldn't reach Some Service"):
            session.request("GET", alone)
        with pytest.raises(Failed, match="^Some Service gave an answer"):
            session.request("GET", TOKEN)
        monkeypatch.setattr(bounded, "MOST_BYTES", 3)
        with pytest.raises(Failed, match="^Some Service gave an answer"):
            session.request("GET", under + "list")
    with bounded.Session(ends, "Some Service", []) as session, pytest.raises(Failed):
        session.request("GET", under)
    assert google.names() == [under + "list", alone, under + "list"]


def test_an_answer_never_says_where_it_came_from(google, monkeypatch):
    """Clients put an answer's address in their errors, and it may hold a
    calendar's ID, which may be a person's address."""
    address = "https://one.example.org/v2/jane.doe@example.org"
    monkeypatch.setitem(google.answers, address, (200, {}))
    with bounded.Session(time.monotonic() + 30, "Some Service", [address]) as session:
        reply = session.request("GET", address)
    assert reply.url == "" and "jane.doe" not in repr(reply)


def test_an_answer_that_is_no_text_can_be_read():
    """As text, with a mark for what is no UTF-8. As JSON, it is none."""
    reply = bounded.Reply(200, {}, b'{"a": "caf\xe9"}')
    assert reply.text == '{"a": "caf\ufffd"}'
    with pytest.raises(ValueError):
        reply.json()


@pytest.mark.parametrize("part", ["..", ".", "%2e%2E", ".%2e", "a/../.."])
def test_no_address_leads_out_of_an_allowed_one(google, part):
    """The libraries resolve such a part, and would ask another address."""
    under = "https://one.example.org/v2/"
    with bounded.Session(time.monotonic() + 30, "Some Service", [under]) as session:
        for other in (
            f"{under}{part}/v1/all",
            f"{under}x/{part}",
            f"{under}{part}?a=b",
        ):
            with pytest.raises(Failed):
                session.request("GET", other)
    assert google.asked == []


@pytest.mark.parametrize(
    "addresses",
    [
        "https://one.example.org/v2/",
        ["http://one.example.org/v2/"],
        ["https://"],
        ["https:///v2/"],
        ["https://one.example.org"],
        ["one.example.org/v2/"],
        ["/"],
        [""],
        ["https://one.example.org/v2/", "https://one.example.org/v2/../"],
        ["https://one.example.org/%2e%2e/"],
    ],
)
def test_a_session_refuses_addresses_that_allow_too_much(addresses):
    """One text, whose every part would be allowed; no host, which allows
    any; and one in the clear, for the key goes along."""
    words = "not one text" if isinstance(addresses, str) else "^An address"
    with pytest.raises(ValueError, match=words):
        bounded.Session(time.monotonic() + 30, "Some Service", addresses)


def test_it_is_the_reader_of_calendars():
    """Named, not imported, until it is needed."""
    assert lookups.READERS["calendar"] == f"{read.__module__}.{read.__name__}"
    assert lookups.LISTERS["calendar"] == f"{every.__module__}.{every.__name__}"
