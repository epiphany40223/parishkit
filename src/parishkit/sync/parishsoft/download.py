"""The download's job: one load from ParishSoft, for every job of the run that
reads it (#2219).

The command-line tools' client and loader do the work. Three things are added:

* ``Session`` is the connection: it only reads, each request has an end of its
  own and the whole has one, and each answer is a sign of life.
* ``Client`` looks at each list once it is whole, before the loader uses it, so
  that nothing passes for data that isn't the parish's or can't be read.
* **Whatever ends the load fails the step in Sync's own words** (``told``). It is
  no crash: after three of those, every job that reads the data would be paused.
"""

import logging
import re
import time
from collections.abc import Callable, Collection
from contextlib import suppress
from dataclasses import asdict
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, NamedTuple

import requests
from django.utils import timezone

from parishkit.config import ConfigError
from parishkit.parishsoft import (
    DEFAULT_API_BASE_URL,
    ORGANIZATION_FIELDS,
    ROW_TOTAL_FIELDS,
    UNIQUE_IDS,
    ParishSoftAPIError,
    ParishSoftClient,
    ParishSoftConfig,
    normalize_dates,
)
from parishkit.retry import RetryError, RetryPolicy
from parishkit.sync.jobs.context import Context, Phase, StepFailed
from parishkit.sync.jobs.traces import where
from parishkit.sync.modules import bounded
from parishkit.sync.modules.lookups import Failed, TimedOut

from . import data
from .words import NOT_WHOLE, not_opened, total, why

LOGGER = logging.getLogger(__name__)
API = DEFAULT_API_BASE_URL
TIME = 10 * 60  # seconds, for the whole load
SECONDS = 30  # for one request
# A request is sent up to four times, after 2, 6 and 18 seconds.
RETRIES = RetryPolicy(attempts=4, initial_delay=2, backoff=3)
MOST_OF_ONE = 8 * 1024 * 1024  # bytes of one answer
MOST_IN_ALL = 64 * 1024 * 1024
LONGEST_PAUSE = 60  # seconds, when ParishSoft says how long to wait
PART = 5  # seconds of such a pause between two signs of life

TOO_LONG = (
    f"ParishSoft's data didn't come within {TIME // 60} minutes. The next run tries "
    "again."
)
NO_ANSWER = (
    "ParishSoft didn't answer in time, also when asked again. The next run tries again."
)
TOO_MUCH = (
    "ParishSoft sent far more data than a parish has. Nothing was changed. Report "
    "this to the ParishKit project."
)
MISTAKE = (
    "Sync couldn't work with what ParishSoft sent. The log says where it stopped. "
    "Report this to the ParishKit project."
)

GROUPS = "families/group/lookup/list"
CONTACTS = "members/contact/list"
MINISTRIES = "ministry/type/list"
# ParishSoft's searches are POST requests, and change nothing. Everything else
# is a GET.
SEARCHES = {
    f"{API}/{each}"
    for each in ("organizations/search", "families/search", "members/search", CONTACTS)
}
ADDRESSES = (
    *sorted(SEARCHES),
    f"{API}/{GROUPS}",
    f"{API}/families/workgroup/",
    f"{API}/members/workgroup/",
    f"{API}/ministry/",
)
OWNERS = {name: field for name, (field, _) in ORGANIZATION_FIELDS.items()} | {
    CONTACTS: "ownerOrganizationID"
}


class List(NamedTuple):
    """What a list is called, the IDs that each of its rows must have, those it may
    lack, its dates, and the field with the name of what the row is. An ID has one
    of several fields. ``more`` is what else of a row is used, here or by the
    shared loader (``Row``)."""

    what: str
    ids: tuple[tuple[str, ...], ...]
    maybe: tuple[tuple[str, ...], ...] = ()
    dates: tuple[str, ...] = ()
    name: str = ""
    more: Collection[str] = ()


MEMBER, FAMILY = ("memberDUID", "memberId"), ("familyDUID", "familyId")
# What the shared loader reads of each: it takes an ID that is empty, or a date
# that is none, for a reason to end with an error that quotes the row.
LISTS = {
    "families/search": List(
        "families",
        (("familyDUID",),),
        dates=("dateModified",),
        more=data.Family.KEPT | {"eMailAddress", "famGroupID", "familyGroupID"},
    ),
    "members/search": List(
        "members",
        (("memberDUID",), ("familyDUID",)),
        dates=("birthdate", "dateModified", "dateOfDeath"),
        more=data.Member.KEPT,
    ),
    CONTACTS: List(
        "contact records",
        (("memberDUID",),),
        dates=("dateOfBirth", "dateOfDeath"),
        more=data.Contact.KEPT,
    ),
    GROUPS: List("family groups", (("famGroupID",),), name="famGroup"),
    "families/workgroup/list": List(
        "family workgroups",
        (("workgroupDUID",),),
        name="workgroupName",
        more={"workgroupID"},
    ),
    "members/workgroup/lookup/list": List("member workgroups", (("id",),), name="name"),
    MINISTRIES: List("ministries", (("id",),), name="name"),
    "families/workgroup/{}/list": List(
        "family workgroup rosters", (FAMILY,), more={"email"}
    ),
    "members/workgroup/{}/list": List(
        "member workgroup rosters", (MEMBER,), (FAMILY,), more={"emailAddress"}
    ),
    "ministry/{}/minister/list": List(
        "ministry rosters",
        (MEMBER,),
        (FAMILY,),
        ("startDate", "endDate"),
        more=data.TERM,
    ),
}


def used(endpoint: str) -> frozenset[str]:
    """The fields of a list's rows that are used."""
    about = LISTS[endpoint]
    given = {*about.dates, *about.more, about.name, OWNERS.get(endpoint, "")}
    given.add(ROW_TOTAL_FIELDS.get(endpoint, ""))
    for names in (*about.ids, *about.maybe):
        given.update(names)
    return frozenset(given - {""})


def cut(row: dict[str, Any], used: frozenset[str]) -> dict[str, Any]:
    """Only the fields of a row that are ``used``: whole rows take most of the
    memory of a load. By the names in ``used``, so that all rows share these
    texts."""
    return {name: row[name] for name in used if name in row}


class Row(dict):
    """A family's, a member's or another list's row, ``cut``. To ask it for a field
    that was left out raises, as it would read as empty: the shared loader may come
    to use one. What that adds begins with ``py``."""

    __slots__ = ("used",)

    def __init__(self, row: dict[str, Any], used: frozenset[str]):
        super().__init__(cut(row, used))
        self.used = used

    def check(self, name: str) -> None:
        """Refuse a field that was left out."""
        if name not in self.used and not name.startswith("py "):
            raise KeyError(f"Sync leaves {name!r} out of ParishSoft's lists.")

    def __getitem__(self, name: str) -> Any:
        """One value."""
        self.check(name)
        return super().__getitem__(name)

    def get(self, name: str, default: Any = None) -> Any:
        """One value, or ``default``."""
        self.check(name)
        return super().get(name, default)

    def __contains__(self, name: str) -> bool:
        """Whether ParishSoft gave it."""
        self.check(name)
        return super().__contains__(name)


class Page(bounded.Reply):
    """An answer to ``endpoint``, whose rows are ``cut`` to what is used. A
    roster's are no ``Row``: the shared loader goes through all of them for each
    person whom it drops, and for a large parish that would take a minute more."""

    endpoint = ""

    def json(self) -> Any:
        """The page, or whatever came in its place."""
        page = super().json()
        name = name_of(self.endpoint)
        rows = page.get("data") if isinstance(page, dict) else page
        if name in LISTS and isinstance(rows, list):
            fields, kind = used(name), cut if "{}" in name else Row
            rows[:] = [
                kind(each, fields) if isinstance(each, dict) else each for each in rows
            ]
        return page


class Session(bounded.Session):
    """The connection of one load. ``alive`` is called after each answer, and while
    ParishSoft's own pause is waited for: that wait has an end of its own.

    What may be over soon is raised as an error of ``requests``, after which the
    shared client asks again. Everything else ends the load."""

    def __init__(self, ends: float, alive: Callable[[], None]):
        super().__init__(
            ends, "ParishSoft", ADDRESSES, most=MOST_OF_ONE, seconds=SECONDS
        )
        self.alive = alive
        self.read = 0  # bytes so far
        self.requests = 0  # that were answered
        self.pause_until = 0.0
        self.asked = ""  # the newest address, for the log

    def request(self, method, url, **kwargs) -> bounded.Reply:
        """One request, once ParishSoft's pause is over."""
        if method.upper() != ("POST" if url in SEARCHES else "GET"):
            raise ValueError("Sync only reads from ParishSoft.")
        self.asked = url.removeprefix(f"{API}/")
        self.wait()
        try:
            reply = super().request(method, url, **kwargs)
        except TimedOut:
            if time.monotonic() >= self.ends:
                raise
            raise requests.Timeout("No answer in time.") from None
        except bounded.Unreachable:
            raise requests.ConnectionError("No answer.") from None
        self.alive()
        self.requests += 1
        self.read += len(reply.content)
        if self.read > MOST_IN_ALL:
            raise Failed(TOO_MUCH)
        if reply.status_code in (429, 503):
            self.pause_until = time.monotonic() + pause(reply)
        page = Page(*reply)
        page.endpoint = self.asked
        return page

    def wait(self) -> None:
        """Let ParishSoft's pause pass, but not past the end."""
        while (left := self.pause_until - time.monotonic()) > 0:
            if time.monotonic() >= self.ends:
                raise TimedOut()
            time.sleep(min(PART, left))
            self.alive()


def pause(reply: bounded.Reply) -> float:
    """For how many seconds an answer asks to be left alone: a number or a time."""
    said = {name.lower(): value for name, value in reply.headers.items()}
    asked = said.get("retry-after", "").strip()
    seconds = 0.0
    if asked.isascii() and asked.isdigit():
        seconds = float(asked)
    else:
        with suppress(ValueError, TypeError):  # TypeError: one without a zone
            until: datetime = parsedate_to_datetime(asked)
            seconds = (until - timezone.now()).total_seconds()
    return min(max(seconds, 0), LONGEST_PAUSE)


class Client(ParishSoftClient):
    """The shared client, which looks at each list before the loader gets it.
    ``listed`` is which ministries there are, once they are read."""

    def __init__(self, session: Session, credential: str, number: int):
        super().__init__(
            ParishSoftConfig(
                api_key=credential,
                cache_dir=Path(),
                cache_enabled=False,
                organization_id=number,
            ),
            session=session,
            retry_policy=RETRIES,
        )
        self.listed: frozenset[int] = frozenset()

    def validate_organization(self) -> int:
        """The first request of a load: whether the key opens the parish's."""
        try:
            return super().validate_organization()
        except ConfigError:
            raise Failed(not_opened(self.session.last)) from None

    def get(self, endpoint: str, params: dict[str, Any] | None = None) -> Any:
        """A list without pages: that of the family groups."""
        rows = super().get(endpoint, params)
        self.check(endpoint, rows)
        return rows

    def _own_organization(self, endpoint, rows):
        """Every list with pages comes here, whole. The shared client leaves out
        another organization's rows if the key opens several."""
        about = about_list(endpoint)
        if endpoint in UNIQUE_IDS:
            numbers = {row[UNIQUE_IDS[endpoint]] for row in rows}
            if len(numbers) != len(rows):
                # One that came twice stands in the count for one that didn't.
                raise Failed(NOT_WHOLE)
        if self.organizations_reached == 1 and (field := OWNERS.get(endpoint)):
            number = str(self.config.organization_id)
            if any(str(row.get(field)) != number for row in rows):
                raise Failed(
                    f"ParishSoft's {about.what} have an entry that isn't this "
                    "parish's, although the key opens no other. Nothing was changed."
                )
        try:
            own = super()._own_organization(endpoint, rows)
        except ConfigError:  # a row that doesn't say whose it is, of a key for more
            raise Failed(
                f"ParishSoft's {about.what} have an entry that doesn't say whose it "
                "is. Nothing was changed."
            ) from None
        self.check(endpoint, own)
        if endpoint == MINISTRIES:
            self.listed = frozenset(int(row["id"]) for row in own)
        return own

    def check(self, endpoint: str, rows: list[dict[str, Any]]) -> None:
        """Refuse a list that is empty without being shown to be, and one that the
        loader couldn't read. Nothing of the row is told, only the field."""
        about = about_list(endpoint)
        if not rows:
            # Only a roster may be, and then ParishSoft says that it has 0 rows.
            if "{}" not in name_of(endpoint):
                raise Failed(
                    f"ParishSoft's list of {about.what} came empty. Nothing was "
                    "changed."
                )
            if total(self.session.last) != 0:
                raise Failed(
                    f"One of ParishSoft's {about.what} came empty without saying that "
                    "nobody is in it. Nothing was changed."
                )
            return
        for row in rows:
            for names in (*about.ids, *about.maybe):
                # The first that is there, as the loader takes it.
                name = next((each for each in names if each in row), None)
                if name is None and names in about.maybe:
                    continue
                if name is None or not is_number(row[name]):
                    raise Failed(unreadable(about.what, name or names[0]))
            if about.name and not isinstance(row.get(about.name), str):
                raise Failed(unreadable(about.what, about.name))
            for name in about.dates:
                try:
                    normalize_dates([{name: row.get(name)}], [name])
                except ConfigError:
                    raise Failed(unreadable(about.what, name)) from None


def name_of(endpoint: str) -> str:
    """A list's address without the number of an entity."""
    return re.sub(r"/\d+/", "/{}/", endpoint)


def about_list(endpoint: str) -> List:
    """What Sync knows of the list. One it doesn't know is a mistake in Sync."""
    return LISTS[name_of(endpoint)]


def is_number(value: Any) -> bool:
    """Whether an ID is a whole number, which may come as text."""
    return type(value) is int or (
        isinstance(value, str) and value.isascii() and value.isdigit()
    )


def unreadable(what: str, field: str) -> str:
    """The words for one row that can't be used."""
    return (
        f"ParishSoft's {what} have an entry whose {field} is missing or can't be "
        "read. Nothing was changed."
    )


def told(error: Exception, session: Session) -> str:
    """Why the load ended, for the person, after noting in the log what may help
    to find out more: nothing that ParishSoft said."""
    words = None
    if isinstance(error, TimedOut):
        words = TOO_LONG
    elif isinstance(error, Failed):
        words = error.words
    elif isinstance(error, RetryError):
        slow = isinstance(error.last_exception, requests.Timeout)
        words = NO_ANSWER if slow else bounded.unreachable("ParishSoft")
    elif isinstance(error, ParishSoftAPIError):
        words = why(session.last)
    LOGGER.log(
        logging.WARNING if words else logging.ERROR,
        "The load from ParishSoft ended early.",
        extra={
            "fields": {
                "exception": type(error).__name__,
                "where": where(error),
                "last_asked": session.asked,
                "status": session.last.status_code if session.last else None,
            }
        },
    )
    return words or MISTAKE


class Shown:
    """Puts on the run's page how far the load is. Only ministries are told one by
    one, so only they have a bar."""

    # What has been read when the loader names it. The other names of its are
    # lists that take no time.
    READ = {
        "families": "families",
        "members": "members",
        "family_workgroup_memberships": "family workgroups",
        "member_workgroup_memberships": "member workgroups",
    }

    def __init__(self, ctx: Context, client: Client):
        self.ctx, self.client = ctx, client
        self.phase: Phase = ctx.phase("Loading from ParishSoft")

    def __call__(self, collection: str, count: int) -> None:
        """One list, or one ministry, has been read."""
        if collection == "ministry_types":
            there = self.ctx.wanted.of(data.MINISTRY) & self.client.listed
            self.phase = self.ctx.phase("Loading ministries", len(there), "ministries")
        elif collection == "ministry_roster":
            self.phase.advance()
        elif what := self.READ.get(collection):
            self.phase.advance(0, f"{count:,} {what}")


def run(ctx: Context) -> str:
    """Load the parish's data and write the dataset."""
    began = time.monotonic()
    source = data.source()
    credential = ctx.credentials["parishsoft"]
    today = timezone.now().astimezone(ctx.zone).date()
    with Session(time.monotonic() + TIME, ctx.heartbeat) as session:
        client = Client(session, credential, source.organization)
        try:
            counts = data.make(
                ctx, client, source=source, today=today, progress=Shown(ctx, client)
            )
        except data.LoadFailed as failed:
            raise StepFailed(told(failed.error, session)) from failed.error
    numbers = asdict(counts) | {
        "requests": session.requests,
        "bytes": session.read,
        "seconds": round(time.monotonic() - began),
    }
    ctx.log.info("The ParishSoft data is loaded.", extra={"fields": numbers})
    return summary(counts)


def summary(counts: data.Counts) -> str:
    """What the run's page says of a load."""
    parts = [
        counted(counts.families, "family", "families"),
        counted(counts.members, "member"),
        counted(counts.rosters, "roster"),
    ]
    said = f"Loaded {parts[0]}, {parts[1]} and {parts[2]}."
    if counts.unusable:
        said += f" {counted(counts.unusable, 'roster')} can't be used: see the log."
    return said


def counted(number: int, one: str, more: str = "") -> str:
    """A number and what it counts."""
    return f"{number:,} {one if number == 1 else more or one + 's'}"
