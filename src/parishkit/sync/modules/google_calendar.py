"""Reads the names of calendars from Google Calendar, for ``lookups``.

It asks for the account's own list of calendars, hidden ones included, and
then for each wanted calendar that isn't on it alone. So nothing is taken
for missing because of a list: a calendar need not be on the account's list
to be shared with it, and only Google's own "not found" for that one
calendar says that it is gone (or no longer shared, which looks the same).

Of the portal only ``lookups`` imports this module, once the first lookup
needs it, as it loads google-auth. A job that asks Google Calendar takes the
connection, the token and the reading of errors from here.

It uses google-auth for the token and ``requests`` for the two reads, not the
Google API client, which is large and retries by itself.

Nothing that Google says reaches a caller, a log or an error but the names of
the wanted calendars: each failure is one of the sentences here
(``lookups.Failed``), raised without the error that caused it.
"""

import json
import re
from collections.abc import Collection, Iterator
from types import SimpleNamespace
from urllib.parse import quote

from google.auth import exceptions as google_errors
from google.oauth2 import service_account

from . import bounded
from .bounded import Reply
from .lookups import Answer, Failed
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
BUSY_CODES = (408, 429)
# The reasons Google gives with a 403 that only means "too much for now".
TOO_MUCH = {
    "rateLimitExceeded",
    "userRateLimitExceeded",
    "quotaExceeded",
    "dailyLimitExceeded",
    "calendarUsageLimitsExceeded",
}
# The times in a signed request. Google names both when it refuses them, with
# the same code as for a key that is gone.
CLAIMS = {"iat", "exp"}

BAD_KEY = "This credential's key can't be used. Replace it with a new one."
REFUSED = "Google refused this credential. Its key or its account may be gone."
CLOCK = (
    "Google refused this credential because of the time it was sent. Check this "
    "server's clock."
)
# Short, as Check now keeps room for two lines. So the scopes stand without the
# beginning that all of Google's have; the guide has them whole.
NO_GRANT = (
    "Google doesn't allow this. In the Admin console, Domain Wide Delegation, add "
    + " and ".join(scope.rsplit("/", 1)[1] for scope in SCOPES)
    + "."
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
UNREACHABLE = bounded.unreachable("Google Calendar")
UNCLEAR = bounded.unclear("Google Calendar")


class Session(bounded.Session):
    """The connection to Google's two addresses, for its token too."""

    def __init__(self, ends: float):
        super().__init__(ends, "Google Calendar", (TOKEN, API + "/"))

    def for_google_auth(self, url, method="GET", body=None, headers=None, **_):
        """One request as google-auth makes it (``google.auth.transport``).
        Its own wrapper of a session closes it once the token is there,
        which would end the timer before the calendars are asked for."""
        reply = self.request(method, url, data=body, headers=headers)
        return SimpleNamespace(
            status=reply.status_code, headers=reply.headers, data=reply.content
        )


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


def token(
    session: Session,
    credential: str,
    scopes: Collection[str] = SCOPES,
    no_grant: str = NO_GRANT,
) -> str:
    """An access token for ``scopes``, as the account the credential names.
    ``no_grant`` are the words for an account that wasn't given those."""
    try:
        stored = json.loads(credential)
        key = {
            name: stored["key"][name]
            for name in ("client_email", "private_key", "private_key_id")
        }
        account = service_account.Credentials.from_service_account_info(
            {**key, "token_uri": TOKEN}, scopes=scopes, subject=stored["subject"]
        )
    except (ValueError, KeyError, TypeError, google_errors.GoogleAuthError):
        raise Failed(BAD_KEY) from None
    try:
        account.refresh(session.for_google_auth)
    except (google_errors.GoogleAuthError, ValueError, KeyError, TypeError):
        raise Failed(no_token(session.last, no_grant)) from None
    return account.token


def no_token(reply: Reply | None, no_grant: str = NO_GRANT) -> str:
    """Why the token address gave no token. Only Google's own word says that
    the credential is refused: a good key must not be replaced because of
    what a proxy answered, or because this server's clock is wrong."""
    if reply is None:
        return UNCLEAR
    if reply.status_code in BUSY_CODES or reply.status_code >= 500:
        return BUSY
    answer = content(reply) or {}
    code = answer.get("error")
    named = set(re.findall(r"\w+", str(answer.get("error_description"))))
    if code == "invalid_grant" and named >= CLAIMS:
        return CLOCK
    if code in ("invalid_grant", "invalid_client"):
        return REFUSED
    if code in ("unauthorized_client", "access_denied", "invalid_scope"):
        return no_grant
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
    if words := fault(reply):
        raise Failed(words)
    return reply


def fault(reply: Reply, no_grant: str = NO_GRANT) -> str | None:
    """Why nothing could be done, in an answer that would be the same for
    anything asked; ``None`` for one that concerns what was asked."""
    why = reasons(reply) if reply.status_code >= 400 else set()
    if reply.status_code == 401:
        return UNCLEAR
    busy = reply.status_code in BUSY_CODES or reply.status_code >= 500
    if busy or why & TOO_MUCH:
        return BUSY
    if "notACalendarUser" in why:
        return NO_CALENDARS
    if why & {"accessNotConfigured", "SERVICE_DISABLED"}:
        return API_OFF
    if why & {"insufficientPermissions", "ACCESS_TOKEN_SCOPE_INSUFFICIENT"}:
        return no_grant
    return None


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
