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
    "The parish's data in ParishSoft is larger than this version of Sync takes. "
    "Nothing was changed. Tell the ParishKit project."
)
ONE_TOO_LARGE = (
    "One of ParishSoft's answers is larger than this version of Sync takes. Nothing "
    "was changed. Tell the ParishKit project."
)
NO_GROUPS = (
    "None of ParishSoft's families says which family group it is in, so Sync can't "
    "tell which are inactive. Nothing was changed. Tell the ParishKit project."
)
AGAIN = "The next run tries again."
MISTAKE = (
    "Sync couldn't work with what ParishSoft sent. The log says where it stopped. "
    "Report this to the ParishKit project."
)

FAMILIES, GROUPS = "families/search", "families/group/lookup/list"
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
# A family's group: the first that isn't empty, as the shared loader takes it. 0 is
# none.
GROUP_OF = ("famGroupID", "familyGroupID")
# One that can't be read is no reason to stop, unless so many can't.
BIRTHDAYS, MOST_BIRTHDAYS = {"birthdate", "dateOfBirth"}, 10
OWNERS = {name: field for name, (field, _) in ORGANIZATION_FIELDS.items()} | {
    CONTACTS: "ownerOrganizationID"
}


class List(NamedTuple):
    """What a list is called, the IDs that each of its rows must have, those it may
    lack, its dates, and the field with the name of what the row is. An ID has one
    of several fields. ``must`` is another field that none may lack, and ``more``
    what else of a row is used, here or by the shared loader (``Row``)."""

    what: str
    ids: tuple[tuple[str, ...], ...]
    maybe: tuple[tuple[str, ...], ...] = ()
    dates: tuple[str, ...] = ()
    name: str = ""
    more: Collection[str] = ()
    must: str = ""


MEMBER, FAMILY = ("memberDUID", "memberId"), ("familyDUID", "familyId")
# What the shared loader reads of each: it takes an ID that is empty, or a date
# that is none, for a reason to end with an error that quotes the row.
LISTS = {
    FAMILIES: List(
        "families",
        (("familyDUID",),),
        dates=("dateModified",),
        more=data.Family.KEPT | {"eMailAddress", *GROUP_OF},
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
        must="workgroupID",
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
    given = {*about.dates, *about.more, about.name, about.must}
    given |= {OWNERS.get(endpoint, ""), ROW_TOTAL_FIELDS.get(endpoint, "")}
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
    session: "Session | None" = None

    def json(self) -> Any:
        """The page, or whatever came in its place."""
        page = super().json()
        name = name_of(self.endpoint)
        rows = page.get("data") if isinstance(page, dict) else page
        if name in LISTS and isinstance(rows, list):
            count = count_of(page, name)
            if self.session and count is not None:
                self.session.count = count
            unique = UNIQUE_IDS.get(name)
            if unique and any(
                isinstance(each, dict) and each.get(unique) is None for each in rows
            ):
                # The shared client would say that the list isn't whole.
                raise Unread(
                    f"ParishSoft's {LISTS[name].what} have an entry without its "
                    f"{unique}. Nothing was changed."
                )
            fields, kind = used(name), cut if "{}" in name else Row
            rows[:] = [
                kind(each, fields) if isinstance(each, dict) else each for each in rows
            ]
        return page


def count_of(page: Any, endpoint: str) -> int | None:
    """How many rows the whole list has, as this page of it says."""
    if isinstance(page, dict):
        info = page.get("pagingInfo")
        count = info.get("totalRecords") if isinstance(info, dict) else None
    else:
        first = page[0] if page and isinstance(page[0], dict) else {}
        count = first.get(ROW_TOTAL_FIELDS.get(endpoint, ""))
    return count if type(count) is int and count >= 0 else None


class Unread(Failed):
    """A list with an entry that stops the download. ``entry`` is ParishSoft's
    number of it, if it has one, for the log alone."""

    def __init__(self, words: str, entry: int | None = None):
        super().__init__(words)
        self.entry = entry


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
        self.count: int | None = None  # of the list's rows, as its pages say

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
        page.endpoint, page.session = self.asked, self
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
    ``listed`` is which ministries there are, once they are read, and
    ``no_birthday`` the members with one that can't be read."""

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
        self.no_birthday: set[int] = set()
        self.groups: frozenset[int] = frozenset()  # those on ParishSoft's list
        self.in_groups: list[int] = []  # that of each family which has one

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

    def _scan(self, method, endpoint, parameters, send, offset_name):
        """One reading of a list with pages. The shared client compares the rows with
        ParishSoft's count, but takes them without one too."""
        self.session.count = None
        rows, repeats = super()._scan(method, endpoint, parameters, send, offset_name)
        # The contacts never have one. An empty list has words of its own.
        if rows and endpoint != CONTACTS and self.session.count != len(rows):
            raise Failed(
                f"ParishSoft's {about_list(endpoint).what} came without saying how "
                f"many there are, so some may be missing. Nothing was changed. {AGAIN}"
            )
        return rows, repeats

    def unlisted(self) -> list[int]:
        """The group of each family whose group isn't on ParishSoft's list: if that
        came short, it may be the one of the inactive families."""
        return [each for each in self.in_groups if each not in self.groups]

    def _own_organization(self, endpoint, rows):
        """Every list with pages comes here, whole. The shared client leaves out
        another organization's rows if the key opens several."""
        about = about_list(endpoint)
        if endpoint in UNIQUE_IDS:
            numbers = {number_of(row[UNIQUE_IDS[endpoint]]) for row in rows}
            if len(numbers) != len(rows):
                # One that came twice stands in the count for one that didn't.
                raise Failed(NOT_WHOLE)
        if self.organizations_reached == 1 and (field := OWNERS.get(endpoint)):
            number = str(self.config.organization_id)
            for row in rows:
                if str(row.get(field)) != number:
                    raise Unread(
                        f"ParishSoft's {about.what} have an entry that isn't marked as "
                        "this parish's. Nothing was changed.",
                        entry_of(row, about),
                    )
        try:
            own = super()._own_organization(endpoint, rows)
        except ConfigError:  # of a key that opens more
            raise self.nobodys(endpoint, rows) from None
        self.check(endpoint, own)
        if endpoint == MINISTRIES:
            self.listed = frozenset(int(row["id"]) for row in own)
        return own

    def nobodys(self, endpoint: str, rows: list[dict[str, Any]]) -> Unread:
        """The first row that doesn't say whose it is. Or else a contact record of
        one of the parish's members that names another organization."""
        about, field = about_list(endpoint), OWNERS[endpoint]
        if endpoint == CONTACTS:
            rows = [row for row in rows if row["memberDUID"] in self.kept_members]
        for row in rows:
            if type(row.get(field)) is not int or row[field] < 1:
                words = "an entry that doesn't say whose it is"
                break
        else:
            own = self.config.organization_id
            row = next((row for row in rows if row[field] != own), {})
            words = "an entry of another organization for one of the parish's members"
        return Unread(
            f"ParishSoft's {about.what} have {words}. Nothing was changed.",
            entry_of(row, about),
        )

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
                    raise unreadable(about, name or names[0], row)
            if about.name and not isinstance(row.get(about.name), str):
                raise unreadable(about, about.name, row)
            if about.must and row.get(about.must) is None:
                raise unreadable(about, about.must, row)
            for name in about.dates:
                try:
                    normalize_dates([{name: row.get(name)}], [name])
                except ConfigError:
                    if name not in BIRTHDAYS:
                        raise unreadable(about, name, row) from None
                    row[name] = None
                    self.no_birthday.add(int(row["memberDUID"]))
        if len(self.no_birthday) > MOST_BIRTHDAYS:
            raise Failed(
                f"More than {MOST_BIRTHDAYS} birthdays in ParishSoft can't be read. "
                "Nothing was changed. Tell the ParishKit project."
            )
        if endpoint == GROUPS:
            self.groups = frozenset(int(row["famGroupID"]) for row in rows)
        if endpoint == FAMILIES:
            self.look_at_groups(rows)

    def look_at_groups(self, rows: list[dict[str, Any]]) -> None:
        """Note the families' groups: one of them means that a family is inactive."""
        if not any(name in row for row in rows for name in GROUP_OF):
            raise Failed(NO_GROUPS)
        for row in rows:
            name = next((each for each in GROUP_OF if row.get(each)), None)
            if name is None:
                continue
            if not is_number(row[name]):
                raise unreadable(about_list(FAMILIES), name, row)
            if group := int(row[name]):
                self.in_groups.append(group)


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


def number_of(value: Any) -> Any:
    """An ID as a number, as the loader takes it, or whatever else it is."""
    return int(value) if is_number(value) else value


def entry_of(row: dict[str, Any], about: List) -> int | None:
    """ParishSoft's number of a row, or of whom it is about."""
    given = (row[name] for names in about.ids for name in names if name in row)
    return next((int(each) for each in given if is_number(each)), None)


def unreadable(about: List, field: str, row: dict[str, Any]) -> Unread:
    """What ends the load for one row that can't be used."""
    return Unread(
        f"ParishSoft's {about.what} have an entry whose {field} is missing or can't "
        "be read. Nothing was changed.",
        entry_of(row, about),
    )


def in_a_job(words: str) -> str:
    """The words that a lookup has too, for a job: nobody has to try again."""
    for each in ("Try again in a few minutes.", "Try again later."):
        words = words.replace(each, AGAIN)
    return words


def told(error: Exception, session: Session) -> str:
    """Why the load ended, for the person, after noting in the log what may help
    to find out more: nothing that ParishSoft said."""
    words = None
    if isinstance(error, TimedOut):
        words = TOO_LONG
    elif isinstance(error, bounded.TooLarge):
        words = ONE_TOO_LARGE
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
                "entry": getattr(error, "entry", None),
                "status": session.last.status_code if session.last else None,
            }
        },
    )
    return in_a_job(words) if words else MISTAKE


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
        finally:
            say_birthdays(client.no_birthday)
    unlisted = client.unlisted()
    if unlisted:
        LOGGER.warning(
            "ParishSoft's list of family groups doesn't have the group of some "
            "families. If it is that of the inactive ones, they count as active.",
            extra={"fields": {"families": len(unlisted), "groups": several(unlisted)}},
        )
    numbers = asdict(counts) | {
        "requests": session.requests,
        "bytes": session.read,
        "seconds": round(time.monotonic() - began),
    }
    ctx.log.info("The ParishSoft data is loaded.", extra={"fields": numbers})
    return summary(counts, len(unlisted))


def several(numbers: Collection[int]) -> str:
    """ParishSoft's numbers, each once and in order, for the log."""
    return ", ".join(map(str, sorted(set(numbers))))


def say_birthdays(members: Collection[int]) -> None:
    """Log whose birthday can't be read, by ParishSoft's number alone, so that
    somebody can put it right there."""
    if members:
        LOGGER.warning(
            "ParishSoft has birthdays that can't be read. These members count as "
            "without one.",
            extra={"fields": {"members": several(members)}},
        )


def summary(counts: data.Counts, unlisted: int = 0) -> str:
    """What the run's page says of a load."""
    parts = [
        counted(counts.families, "family", "families"),
        counted(counts.members, "member"),
        counted(counts.rosters, "roster"),
    ]
    said = f"Loaded {parts[0]}, {parts[1]} and {parts[2]}."
    if counts.unusable:
        said += f" {counted(counts.unusable, 'roster')} can't be used: see the log."
    if unlisted:
        have = "has a group" if unlisted == 1 else "have groups"
        said += (
            f" {counted(unlisted, 'family', 'families')} {have} that ParishSoft's list "
            "lacks: see the log."
        )
    return said


def counted(number: int, one: str, more: str = "") -> str:
    """A number and what it counts."""
    return f"{number:,} {one if number == 1 else more or one + 's'}"
