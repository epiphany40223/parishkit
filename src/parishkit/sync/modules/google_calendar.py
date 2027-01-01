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

import json
import time
from collections.abc import Collection
from typing import NamedTuple
from urllib.parse import quote

import requests
from google.auth import exceptions as google_errors
from google.auth.transport.requests import Request
from google.oauth2 import service_account

from .lookups import Answer, Failed, TimedOut
from .names import Found
from .references import KINDS

# The narrowest scopes that the two reads need (calendar-reservations spec).
# They must be granted to the service account as they stand: a token for a
# scope is refused even where a wider one is granted.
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
# ``error`` codes of the token address that mean that the service account
# exists, but may not act for the parish's account with these scopes.
NOT_GRANTED = {"unauthorized_client", "access_denied", "invalid_scope"}
# The reasons Google gives with a 403 that only means "too fast".
TOO_FAST = {"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded"}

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
BUSY = "Google Calendar can't answer now. Try again in a few minutes."
UNREACHABLE = "Sync couldn't reach Google Calendar. Check this server's connection."
UNCLEAR = "Google Calendar gave an answer that Sync can't read. Try again later."


class Reply(NamedTuple):
    """An answer, read whole: what google-auth and the reads here use."""

    status_code: int
    headers: dict
    content: bytes


class Session(requests.Session):
    """Sends every request of a lookup, the one for its token too: to
    Google's two addresses only, following no redirect, and reading no more
    than ``MOST_BYTES`` or past the time at which the lookup ``ends``
    (``time.monotonic``)."""

    def __init__(self, ends: float):
        super().__init__()
        self.ends = ends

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
                return Reply(
                    response.status_code, dict(response.headers), self.body(response)
                )
        except requests.RequestException:
            self.left()
            raise Failed(UNREACHABLE) from None

    def body(self, response) -> bytes:
        """The answer's body, unless it is too large or comes too slowly."""
        found = bytearray()
        for part in response.iter_content(64 * 1024):
            found += part
            self.left()
            if len(found) > MOST_BYTES:
                raise Failed(UNCLEAR)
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
        gone, unsure = set(), 0
        for key in sorted(wanted.keys() - found.keys()):
            reply = get(session, f"calendars/{quote(wanted[key], safe='')}")
            if reply.status_code == 200:
                found[key] = named(fields(reply))
            elif reply.status_code == 404 and "notFound" in reasons(reply):
                gone.add(wanted[key])
            else:
                unsure += 1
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
        account.refresh(Request(session))
    except google_errors.RefreshError as error:
        if error.retryable:
            raise Failed(BUSY) from None
        answer = error.args[1] if len(error.args) > 1 else None
        code = answer.get("error") if isinstance(answer, dict) else None
        granted = code not in NOT_GRANTED if isinstance(code, str) else True
        raise Failed(REFUSED if granted else NO_GRANT) from None
    except google_errors.GoogleAuthError:
        raise Failed(UNREACHABLE) from None
    except (ValueError, KeyError, TypeError):  # not what google-auth expects
        raise Failed(UNCLEAR) from None
    return account.token


def listed(session: Session, wanted: Collection[str]) -> dict[str, Found]:
    """The ``wanted`` calendars (by key) that the account's own list has.
    The rest of the list is dropped as it is read."""
    found = {}
    query = {
        "maxResults": PAGE,
        "showHidden": "true",
        "fields": "nextPageToken,items(id,summary)",
    }
    for _ in range(MOST_PAGES):
        reply = get(session, "users/me/calendarList", query)
        if reply.status_code != 200:
            raise Failed(NO_GRANT if reply.status_code == 403 else UNCLEAR)
        answer = fields(reply)
        items = answer.get("items", [])
        if not isinstance(items, list):
            raise Failed(UNCLEAR)
        for item in items:
            one = item.get("id") if isinstance(item, dict) else None
            key = KINDS["calendar"].key(one)
            if isinstance(one, str) and key in wanted:
                found[key] = named(item)
        if not (following := answer.get("nextPageToken")):
            break
        query["pageToken"] = following
    return found


def get(session: Session, path: str, query: dict | None = None) -> Reply:
    """One read, its answer returned if it concerns what was asked; one that
    would be the same for anything asked raises ``Failed``."""
    query = query or {"fields": "id,summary"}
    reply = session.request("GET", f"{API}/{path}", params=query)
    why = reasons(reply) if reply.status_code >= 400 else set()
    if reply.status_code == 401:
        raise Failed(REFUSED)
    if reply.status_code in (408, 429) or reply.status_code >= 500 or why & TOO_FAST:
        raise Failed(BUSY)
    if why & {"accessNotConfigured", "SERVICE_DISABLED"}:
        raise Failed(API_OFF)
    if why & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
        raise Failed(NO_GRANT)
    return reply


def fields(reply: Reply) -> dict:
    """The JSON object in an answer."""
    try:
        found = json.loads(reply.content)
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise Failed(UNCLEAR)
    return found


def reasons(reply: Reply) -> set[str]:
    """The reasons that Google gives for an error, none for another's page."""
    try:
        errors = json.loads(reply.content)["error"]["errors"]
        return {one["reason"] for one in errors if isinstance(one["reason"], str)}
    except (ValueError, KeyError, TypeError):
        return set()


def named(item: dict) -> Found:
    """What Google calls a calendar: its own title, not the one that the
    account may have given it for itself."""
    title = item.get("summary")
    return Found(title if isinstance(title, str) else "")
