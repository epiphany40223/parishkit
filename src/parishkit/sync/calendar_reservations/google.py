"""Asks Google Calendar for a calendar's events, and answers one of them.

``Google.events`` only reads. ``Google.answer`` is the one place that changes
anything in Google: it sets the calendar's own answer to one event, and Google
then tells the people concerned by mail. A Preview never calls it.

What can go wrong comes in three sizes:

* ``Failed``: Google can't be asked at all now. The run ends.
* ``Unusable``, or ``Gone`` if Google says that there is no such calendar: this
  calendar is left alone, and the others go on.
* ``Sent``: what became of one answer.

Each has one of Sync's own sentences, never a word of Google's, which could
name a person. What the client libraries log is kept out.

Reads are tried again when Google is busy or out of reach. **An answer is tried
again only when Google says "too many requests"**, as it then surely wasn't
taken. After any other failure it may have been, and the people would get the
same mail twice. The one other case is a version that Sync may have changed
itself (``Google.answer``), where Google has said that it took nothing.
"""

import re
import time
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime, timedelta, tzinfo
from enum import Enum
from typing import Any
from urllib.parse import quote

from parishkit.sync.modules import google_calendar
from parishkit.sync.modules.bounded import Reply
from parishkit.sync.modules.google_calendar import content, fault, reasons
from parishkit.sync.modules.lookups import Failed, TimedOut, quiet
from parishkit.sync.secrets.kinds import CheckFailed

from .decide import LOOK_BACK
from .events import WAITING, Event, read

# Reads events and answers them. It can't delete a calendar, or change who sees
# it, as the scope for all of Google Calendar could.
SCOPES = ("https://www.googleapis.com/auth/calendar.events",)
LOOK_AHEAD = timedelta(days=547)

REQUEST = 30  # seconds that one request may take in all
READ_WAITS = (2, 6, 18)  # seconds before a read is tried again
ANSWER_WAITS = (2, 4, 8, 16)  # the same for an answer that Google had no time for
LONGEST_WAIT = 60  # seconds: if Google asks for more, the next run tries again
PAGE = 250  # events
MOST_EVENTS = 20_000  # of one calendar
MOST_PAGES = 400  # of one calendar: a page may hold fewer events than asked for

# What is asked for of each event, and its title, which the first look does
# without. Guests, descriptions and places are never asked for.
FIELDS = (
    "id,etag,status,recurringEventId,creator/email,created,updated,start,end,"
    "transparency,organizer/self,attendeesOmitted,attendees(email,responseStatus,self)"
)
# The form of Google's mark of an event's state. Another, such as "*", could
# mean any state.
VERSION = re.compile(r'"[!#-~]+"')
# What must be the same for an answer that was decided to hold for an event whose
# version is another.
DECIDED_ON = (
    "start",
    "end",
    "near",
    "status",
    "booker",
    "free",
    "cancelled",
    "series",
)
# What the account may do with a calendar, where that isn't enough to answer.
TOO_LITTLE = {"none", "freeBusyReader", "reader"}
# Google's words for "too many requests", with which it has done nothing.
TOO_FAST = {"rateLimitExceeded", "userRateLimitExceeded"}

# No full stop after the scope, which would be copied with it.
NO_GRANT = (
    "Google doesn't let this credential read and answer events. In the Workspace "
    "Admin console, under Domain Wide Delegation, give the key's Client ID the "
    f"scope {SCOPES[0]} as well. Google can take up to a day."
)
BUSY = "Google Calendar can't answer now."
UNCLEAR = "Google Calendar gave an answer that Sync can't read."
# The words for a person who waits, as a run has them, which tries again itself.
IN_A_RUN = {google_calendar.BUSY: BUSY, google_calendar.UNCLEAR: UNCLEAR}
WORTH_ANOTHER_TRY = {BUSY, google_calendar.UNREACHABLE}

NOT_FOUND = "Google says that it has no such calendar for Sync's account."
MAY_NOT_ANSWER = (
    "Sync's account may not answer for it. Give it the right to make changes to events."
)
TOO_MANY = f"It has more than {MOST_EVENTS:,} events in the time that Sync looks at."
BAD_LIST = "Google's list of its events can't be read."


CHECKING = 20  # seconds for the check of a credential, while a person waits


def check(credential: str) -> None:
    """Whether Google accepts the credential's key and account. Raises
    ``CheckFailed`` if not, with words for the person who saves it.

    A scope that isn't granted is no fault of it: modules that need others use
    this kind of credential too, and it may be granted later. A Preview and a
    run say when this module's is missing."""
    try:
        with quiet(), google_calendar.Session(time.monotonic() + CHECKING) as session:
            google_calendar.token(session, credential, SCOPES, NO_GRANT)
    except TimedOut:
        raise CheckFailed(google_calendar.BUSY) from None
    except Failed as error:
        if error.words == google_calendar.UNREACHABLE:
            raise CheckFailed(f"{error.words} Try again later.") from None
        if error.words != NO_GRANT:
            raise CheckFailed(error.words) from None


class Unusable(Exception):
    """A calendar that is left alone in this run. ``words`` say why."""

    def __init__(self, words: str):
        super().__init__(words)
        self.words = words


class Gone(Unusable):
    """Google's own word that it has no such calendar, for the account that
    asks: one that is no longer shared with it looks the same."""


class Sent(Enum):
    """What became of an answer."""

    DONE = "done"
    CHANGED = "the event was changed or removed meanwhile"
    REFUSED = "Google refused it"


class Google:
    """Google Calendar for one run, as the account that ``credential`` (a
    stored ``google_service_account``) acts as.

    ``alive`` is called after each request, as a job must show that it isn't
    stuck: one call may wait for several minutes in all. ``requests`` and
    ``bytes`` count what was asked and what came.

    ``in_doubt`` is whether an answer was sent of which nobody has said yet
    that Google took it or didn't. It holds however a call ends, also when the
    job is stopped within it. Whoever gets ``Sent.DONE`` and has told it
    clears it.
    """

    def __init__(self, credential: str, *, alive: Callable[[], None] = lambda: None):
        self.credential, self.alive = credential, alive
        self.token = ""
        # The series of what this run answered, or an event's own ID. An event has
        # the same in each room.
        self.answered: set[str] = set()
        self.in_doubt = False
        self.requests = self.bytes = 0

    def events(
        self, calendar: str, *, now: datetime, zone: tzinfo, ends: float
    ) -> list[Event]:
        """What the calendar with this ID holds from ``now`` on, a series as
        single dates, by ``ends`` (``time.monotonic``). Raises ``Failed``, or
        ``Unusable`` or ``Gone``: never a part of a list."""
        found: list[Event] = []
        since, until = now - LOOK_BACK, now + LOOK_AHEAD
        fields = f"{FIELDS},summary"
        for items in self.pages(calendar, since, until, ends, fields=fields):
            try:
                found += [read(item, calendar, zone) for item in items]
            except (AttributeError, TypeError, ValueError):
                raise Unusable(BAD_LIST) from None
            if len(found) > MOST_EVENTS:
                raise Unusable(TOO_MANY)
        if not all(map(answerable, found)):
            raise Unusable(BAD_LIST)
        return found

    def pages(
        self,
        calendar: str,
        since: datetime,
        until: datetime,
        ends: float,
        *,
        fields: str = FIELDS,
        guests: int | None = 1,
    ) -> Iterator[list[Any]]:
        """The calendar's events as Google sends them, a page at a time.

        With one of the ``guests`` asked for, Google names the calendar itself
        and leaves the others out.
        """
        query = {
            "singleEvents": "true",
            "orderBy": "startTime",
            "timeMin": since.isoformat(),
            "timeMax": until.isoformat(),
            "maxResults": PAGE,
            "maxAttendees": guests,
            "fields": f"nextPageToken,accessRole,items({fields})",
        }
        seen = set()
        for _ in range(MOST_PAGES):
            reply = self.reading(
                f"calendars/{quote(calendar, safe='')}/events", query, ends
            )
            page = self.list_in(reply)
            yield page.get("items", [])
            if "nextPageToken" not in page:  # that alone is the end
                return
            following = page["nextPageToken"]
            if not isinstance(following, str) or not following or following in seen:
                raise Unusable(BAD_LIST)
            seen.add(following)
            query["pageToken"] = following
        raise Unusable(TOO_MANY)

    def list_in(self, reply: Reply) -> dict:
        """The list of events in an answer, if it is one and may be used."""
        if reply.status_code == 404 and "notFound" in reasons(reply):
            raise Gone(NOT_FOUND)
        if reply.status_code == 403:
            raise Unusable(MAY_NOT_ANSWER)
        page = content(reply) if reply.status_code == 200 else None
        # Google always says what the account may do. Without that it isn't
        # Google's list, and mustn't be taken for an empty one.
        role = page.get("accessRole") if page is not None else None
        if not isinstance(role, str) or not isinstance(page.get("items", []), list):
            raise Unusable(BAD_LIST)
        if role in TOO_LITTLE:
            raise Unusable(MAY_NOT_ANSWER)
        return page

    def reading(self, path: str, query: Mapping[str, Any], ends: float) -> Reply:
        """One read, tried again while that can help. Raises ``Failed`` when
        the same would happen with anything that is asked."""
        for wait in (*READ_WAITS, None):
            last = None
            try:
                reply = self.once("GET", path, ends, params=query)
                last = reply
                if not (words := said(reply)):
                    return reply
            except TimedOut:
                words = BUSY
            except Failed as error:
                words = error.words
                if words == UNCLEAR and self.token:  # the page is too large
                    raise Unusable(BAD_LIST) from None
            if wait is None or words not in WORTH_ANOTHER_TRY:
                raise Failed(words)
            self.wait(wait, last, ends, words)
        raise AssertionError("The last try has no wait.")

    def answer(
        self, calendar: str, event: Event, accept: bool, *, zone: tzinfo, ends: float
    ) -> Sent:
        """Accept or decline one event for the calendar, if it still is as it
        was read. Nothing else of it is touched.

        It may be that an answer to one date of a series changes the version of
        the others, or an answer for one room that of the same event in another
        room. Only Google can show that. So if this run answered such a one, and
        this event is the same but for its version, the answer is sent once more.

        Raises ``Failed`` when Google can't be asked, when the time is over
        before this answer is sent, or when Google doesn't say what it did with
        it (``in_doubt``). No more answers are to be sent then.
        """
        sent = self.send(calendar, event, accept, ends)
        if sent is Sent.CHANGED and event.series in self.answered:
            now = self.again(calendar, event, zone, ends)
            if now and answerable(now) and same(event, now):
                sent = self.send(calendar, now, accept, ends)
        if sent is Sent.DONE:
            self.answered.add(event.series)
        return sent

    def again(
        self, calendar: str, event: Event, zone: tzinfo, ends: float
    ) -> Event | None:
        """One event as it is now, or ``None`` if Google doesn't show it."""
        query = {"maxAttendees": 1, "fields": FIELDS}
        try:
            reply = self.reading(address(calendar, event), query, ends)
            found = content(reply) if reply.status_code == 200 else None
            now = read(found, calendar, zone) if found else None
        except (AttributeError, TypeError, ValueError, Unusable):
            return None
        return now if now and now.id == event.id else None

    def send(self, calendar: str, event: Event, accept: bool, ends: float) -> Sent:
        """Send one answer to the version of the event that was read."""
        if event.status != WAITING or not answerable(event):
            raise ValueError("Only an invitation that waits is answered.")
        path = address(calendar, event)
        sent = {
            "params": {"sendUpdates": "all", "fields": "id"},
            "headers": {"If-Match": event.version},
            # Without attendeesOmitted, Google takes the list for the whole one
            # and removes every other guest from the event.
            "json": {
                "attendeesOmitted": True,
                "attendees": [
                    {
                        "email": event.address,
                        "responseStatus": "accepted" if accept else "declined",
                    }
                ],
            },
        }
        for wait in (*ANSWER_WAITS, None):
            try:
                reply = self.once("PATCH", path, ends, **sent)
            except TimedOut:
                raise Failed(BUSY) from None
            if wait is None or not too_fast(reply):
                break
            self.wait(wait, reply, ends, BUSY)
        if words := said(reply):
            raise Failed(words)
        if reply.status_code in (404, 410, 412):
            return Sent.CHANGED
        if 400 <= reply.status_code < 500:
            return Sent.REFUSED
        # Another's page, such as a proxy's, doesn't say that it was done.
        if reply.status_code != 200 or (content(reply) or {}).get("id") != event.id:
            raise Failed(UNCLEAR)
        return Sent.DONE

    def once(self, method: str, path: str, ends: float, **more: Any) -> Reply:
        """One request, with a token from before if there is one. It has a
        connection of its own, as that alone can end a request in time."""
        ends = min(ends, time.monotonic() + REQUEST)
        self.in_doubt = False
        try:
            with quiet(), google_calendar.Session(ends) as session:
                if not self.token:
                    self.token = google_calendar.token(
                        session, self.credential, SCOPES, NO_GRANT
                    )
                session.headers["Authorization"] = f"Bearer {self.token}"
                if time.monotonic() >= ends:
                    raise TimedOut
                self.in_doubt = method == "PATCH"
                self.requests += 1
                reply = session.request(method, f"{google_calendar.API}/{path}", **more)
                if 400 <= reply.status_code < 500:  # Google took nothing
                    self.in_doubt = False
                self.bytes += len(reply.content)
                return reply
        except TimedOut:
            raise
        except Failed as error:
            raise Failed(IN_A_RUN.get(error.words, error.words)) from None
        finally:
            self.alive()

    def wait(
        self, seconds: float, reply: Reply | None, ends: float, words: str
    ) -> None:
        """Wait before another try, for as long as Google asks for if it does.
        Raises ``Failed`` with these words when that would take too long."""
        seconds = max(seconds, asked_for(reply))
        if seconds > LONGEST_WAIT or time.monotonic() + seconds >= ends:
            raise Failed(words)
        time.sleep(seconds)


def said(reply: Reply) -> str | None:
    """Why Google can't be asked, in an answer that says so; else ``None``."""
    words = fault(reply, NO_GRANT)
    return IN_A_RUN.get(words, words)


def too_fast(reply: Reply) -> bool:
    """Whether Google says that it did nothing, for want of time."""
    if reply.status_code == 429:
        return True
    return reply.status_code == 403 and bool(reasons(reply) & TOO_FAST)


def asked_for(reply: Reply | None) -> float:
    """The seconds that Google asks to wait for, 0 if it asks for none."""
    for name, value in (reply.headers if reply else {}).items():
        if name.casefold() == "retry-after" and value.strip().isdecimal():
            return float(value)
    return 0


def answerable(event: Event) -> bool:
    """Whether an event that waits has what an answer needs: Google's mark of
    its state, as it can be sent back. One that doesn't wait needs none."""
    return event.status != WAITING or bool(VERSION.fullmatch(event.version))


def address(calendar: str, event: Event) -> str:
    """Where Google has one event."""
    return f"calendars/{quote(calendar, safe='')}/events/{quote(event.id, safe='')}"


def same(event: Event, now: Event) -> bool:
    """Whether all that an answer was decided on is as it was."""
    return all(getattr(event, name) == getattr(now, name) for name in DECIDED_ON)
