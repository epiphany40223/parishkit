"""Reads the names of calendars from Google Calendar, for ``lookups``.

It asks for the account's own list of calendars, hidden ones included, and
then for each wanted calendar that isn't on it alone. So nothing is taken
for missing because of a list: a calendar need not be on the account's list
to be shared with it, and only Google's own "not found" for that one
calendar says that it is gone (or no longer shared, which looks the same).

Only ``lookups`` imports this module, once the first lookup needs it, as it
loads google-auth. It uses google-auth for the token and ``requests`` for the
two reads, not the Google API client, which is large and retries by itself.

Nothing that Google says reaches a caller, a log or an error but the names of
the wanted calendars: each failure is one of the sentences here
(``lookups.Failed``), raised without the error that caused it.
"""

import contextlib
import json
import socket
import threading
import time
from collections.abc import Collection, Iterator
from types import SimpleNamespace
from typing import NamedTuple
from urllib.parse import quote

import requests
from google.auth import exceptions as google_errors
from google.oauth2 import service_account
from requests.adapters import HTTPAdapter
from urllib3.util.connection import create_connection

from .lookups import Answer, Failed, TimedOut
from .names import Found
from .references import KINDS

# The narrowest scopes that the two reads need (calendar-reservations spec).
# They are to be granted to the service account as they stand: Google doesn't
# document whether a wider scope that is granted covers a narrower one.
SCOPES = (
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
    "https://www.googleapis.com/auth/calendar.calendars.readonly",
)
# The only two addresses asked. A key file names a token address of its own,
# which is not used: a signed request must go to nobody but Google.
TOKEN = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/calendar/v3"
PAGE = 250  # the most calendars that Google lists at once
MOST_PAGES = 20
MOST_BYTES = 2 * 1024 * 1024  # of one answer
CONNECT = 10  # seconds
BUSY_CODES = (408, 429)
# The reasons Google gives with a 403 that only means "too much for now".
TOO_MUCH = {
    "rateLimitExceeded",
    "userRateLimitExceeded",
    "quotaExceeded",
    "dailyLimitExceeded",
    "calendarUsageLimitsExceeded",
}

BAD_KEY = "This credential's key can't be used. Replace it with a new one."
REFUSED = "Google refused this credential. Its key or its account may be gone."
NO_GRANT = (
    "Google doesn't let this credential read calendars. Grant it the two "
    "read-only calendar scopes."
)
API_OFF = (
    "The Google Calendar API is off in this credential's Google Cloud project. "
    "Turn it on there."
)
NO_CALENDARS = (
    "The account that this credential acts as doesn't use Google Calendar. "
    "Choose another account for it."
)
BUSY = "Google Calendar can't answer now. Try again in a few minutes."
UNREACHABLE = "Sync couldn't reach Google Calendar. Check this server's connection."
UNCLEAR = "Google Calendar gave an answer that Sync can't read. Try again later."


class Reply(NamedTuple):
    """An answer, read whole."""

    status_code: int
    headers: dict
    content: bytes


class Watched:
    """What makes a pool's connections ones that their ``session`` can end."""

    session: "Session"

    def _new_conn(self) -> socket.socket:
        """Connect, before any TLS or proxy is spoken, to the first of the
        name's addresses that answers. urllib3 would give each of them the
        whole timeout; here they share the time that is left."""
        failed = OSError("The name has no address.")
        for *_, address in socket.getaddrinfo(
            self._dns_host, self.port, type=socket.SOCK_STREAM
        ):
            try:
                made = create_connection(
                    address[:2],
                    min(self.timeout, self.session.left()),
                    socket_options=self.socket_options,
                )
            except OSError as error:
                failed = error
            else:
                self.session.watch(made)
                return made
        raise failed


class Adapter(HTTPAdapter):
    """Shows a ``Session`` every connection that is made for it."""

    def __init__(self, session: "Session"):
        super().__init__()
        self.session = session

    def get_connection_with_tls_context(self, *args, **kwargs):
        """The pool a request takes its connection from."""
        pool = super().get_connection_with_tls_context(*args, **kwargs)
        made = pool.ConnectionCls
        if not issubclass(made, Watched):  # the pool serves several requests
            pool.ConnectionCls = type(
                made.__name__, (Watched, made), {"session": self.session}
            )
        return pool


class Session(requests.Session):
    """Sends every request of a lookup, the one for its token too: to
    Google's two addresses only, following no redirect, and reading no more
    than ``MOST_BYTES`` or past the time at which the lookup ``ends``
    (``time.monotonic``).

    A timeout of ``requests`` starts anew with every byte that comes, so a
    peer that sends one now and then could hold the thread for ever. So a
    timer ends every connection when the time is over, whatever is waited
    for then: TLS, headers or the body. Connecting, which comes before, takes
    no more than the time left either, however many addresses a name has
    (``Watched``). Only finding those (DNS) has no limit of Sync's own.
    ``last`` is the newest answer."""

    def __init__(self, ends: float):
        super().__init__()
        self.ends = ends
        self.last: Reply | None = None
        self.lock = threading.Lock()
        self.connections: list[socket.socket] = []
        for scheme in list(self.adapters):
            self.mount(scheme, Adapter(self))
        self.timer = threading.Timer(max(0, ends - time.monotonic()), self.cut)
        self.timer.daemon = True
        self.timer.start()

    def watch(self, made: socket.socket) -> None:
        """Keep a second handle on a new connection: the first one becomes
        TLS's own, which only its thread may touch."""
        with self.lock:
            self.connections.append(made.dup())
        if time.monotonic() >= self.ends:
            self.cut()

    def cut(self) -> None:
        """End every connection, which wakes the thread that waits for one."""
        with self.lock:
            for connection in self.connections:
                with contextlib.suppress(OSError):  # the peer was first
                    connection.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        """Let everything go."""
        self.timer.cancel()
        super().close()
        with self.lock:
            for connection in self.connections:
                connection.close()
            self.connections.clear()

    def request(self, method, url, *, timeout=None, **kwargs) -> Reply:
        """One request, its errors told apart without their words, which
        hold the address and so a calendar's ID."""
        if url != TOKEN and not url.startswith(API + "/"):
            raise Failed(UNCLEAR)
        left = self.left()
        try:
            with super().request(
                method,
                url,
                timeout=(min(CONNECT, left), left),
                allow_redirects=False,
                stream=True,
                **kwargs,
            ) as response:
                self.last = Reply(
                    response.status_code, dict(response.headers), self.body(response)
                )
                return self.last
        except requests.RequestException:
            self.left()
            raise Failed(UNREACHABLE) from None

    def for_google_auth(self, url, method="GET", body=None, headers=None, **_):
        """One request as google-auth makes it (``google.auth.transport``).
        Its own wrapper of a session closes it once the token is there,
        which would end the timer before the calendars are asked for."""
        reply = self.request(method, url, data=body, headers=headers)
        return SimpleNamespace(
            status=reply.status_code, headers=reply.headers, data=reply.content
        )

    def body(self, response) -> bytes:
        """The answer's body, unless it is too large or comes too slowly."""
        found = bytearray()
        for part in response.iter_content(64 * 1024):
            found += part
            self.left()
            if len(found) > MOST_BYTES:
                raise Failed(UNCLEAR)
        self.left()  # one that was cut off can look like one that ended
        return bytes(found)

    def left(self) -> float:
        """The seconds left; raises ``TimedOut`` when there are none."""
        left = self.ends - time.monotonic()
        if left <= 0:
            raise TimedOut()
        return left


def read(credential: str, ids: Collection[str], ends: float) -> Answer:
    """What Google calls the calendars ``ids``, and which of them it says it
    doesn't have, as the account that ``credential`` (a stored
    ``google_service_account``) acts as. Raises ``Failed``."""
    wanted = {KINDS["calendar"].key(each): each for each in ids}
    with Session(ends) as session:
        session.headers["Authorization"] = f"Bearer {token(session, credential)}"
        found = listed(session, wanted)
        gone, unsure = set(), set()
        for key in sorted(wanted.keys() - found.keys()):
            reply = get(session, f"calendars/{quote(wanted[key], safe='')}")
            about = content(reply) if reply.status_code == 200 else None
            if key_in(about) == key:
                found[key] = named(about)
            elif reply.status_code == 404 and "notFound" in reasons(reply):
                gone.add(wanted[key])
            else:
                unsure.add(wanted[key])
    return Answer({wanted[key]: one for key, one in found.items()}, gone, unsure)


def token(session: Session, credential: str) -> str:
    """An access token for ``SCOPES``, as the account the credential names."""
    try:
        stored = json.loads(credential)
        key = {
            name: stored["key"][name]
            for name in ("client_email", "private_key", "private_key_id")
        }
        account = service_account.Credentials.from_service_account_info(
            {**key, "token_uri": TOKEN}, scopes=SCOPES, subject=stored["subject"]
        )
    except (ValueError, KeyError, TypeError, google_errors.GoogleAuthError):
        raise Failed(BAD_KEY) from None
    try:
        account.refresh(session.for_google_auth)
    except (google_errors.GoogleAuthError, ValueError, KeyError, TypeError):
        raise Failed(no_token(session.last)) from None
    return account.token


def no_token(reply: Reply | None) -> str:
    """Why the token address gave no token. Only Google's own word says that
    the credential is refused: a good key must not be replaced because of
    what a proxy answered."""
    if reply is None:
        return UNCLEAR
    if reply.status_code in BUSY_CODES or reply.status_code >= 500:
        return BUSY
    code = (content(reply) or {}).get("error")
    if code in ("invalid_grant", "invalid_client"):
        return REFUSED
    if code in ("unauthorized_client", "access_denied", "invalid_scope"):
        return NO_GRANT
    return UNCLEAR


def every(credential: str, ends: float) -> Answer:
    """All that is on the account's own list, hidden ones included, for the
    picker. Never the whole truth: a calendar can be shared with the account
    without being on its list. Raises ``Failed``."""
    with Session(ends) as session:
        session.headers["Authorization"] = f"Bearer {token(session, credential)}"
        return Answer({item["id"]: named(item) for item in entries(session)})


def listed(session: Session, wanted: Collection[str]) -> dict[str, Found]:
    """The ``wanted`` calendars (by key) that the account's own list has.
    The rest of the list is dropped as it is read."""
    return {
        key: named(item) for item in entries(session) if (key := key_in(item)) in wanted
    }


def entries(session: Session) -> Iterator[dict]:
    """The entries of the account's own list that bear an ID."""
    query = {
        "maxResults": PAGE,
        "showHidden": "true",
        "fields": "nextPageToken,items(id,summary)",
    }
    for _ in range(MOST_PAGES):
        reply = get(session, "users/me/calendarList", query)
        answer = content(reply) if reply.status_code == 200 else None
        # One without any does no harm: each calendar is then asked for alone.
        items = answer.get("items", []) if answer is not None else None
        if not isinstance(items, list):
            raise Failed(UNCLEAR)
        yield from (item for item in items if key_in(item))
        if not (following := answer.get("nextPageToken")):
            break
        query["pageToken"] = following


def get(session: Session, path: str, query: dict | None = None) -> Reply:
    """One read, its answer returned if it concerns what was asked; one that
    would be the same for anything asked raises ``Failed``."""
    query = query or {"fields": "id,summary"}
    reply = session.request("GET", f"{API}/{path}", params=query)
    why = reasons(reply) if reply.status_code >= 400 else set()
    if reply.status_code == 401:
        raise Failed(UNCLEAR)
    busy = reply.status_code in BUSY_CODES or reply.status_code >= 500
    if busy or why & TOO_MUCH:
        raise Failed(BUSY)
    if "notACalendarUser" in why:
        raise Failed(NO_CALENDARS)
    if why & {"accessNotConfigured", "SERVICE_DISABLED"}:
        raise Failed(API_OFF)
    if why & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
        raise Failed(NO_GRANT)
    return reply


def content(reply: Reply) -> dict | None:
    """The JSON object in an answer, ``None`` if it holds something else."""
    try:
        found = json.loads(reply.content)
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


def reasons(reply: Reply) -> set[str]:
    """The reasons that Google gives for an error, none for another's page."""
    error = (content(reply) or {}).get("error")
    try:
        told = [*error.get("errors", []), *error.get("details", [])]
        found = [one.get("reason") for one in told]
    except (TypeError, AttributeError):
        return set()
    return {reason for reason in found if isinstance(reason, str)}


def key_in(item) -> str | None:
    """The ID that Google's word about a calendar is for, as IDs compare."""
    one = item.get("id") if isinstance(item, dict) else None
    return KINDS["calendar"].key(one) if isinstance(one, str) else None


def named(item: dict) -> Found:
    """What Google calls a calendar: its own title, not the one that the
    account may have given it for itself."""
    title = item.get("summary")
    return Found(title if isinstance(title, str) else "")
