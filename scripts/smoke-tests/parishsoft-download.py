#!/usr/bin/env python3
"""Load from ParishSoft once what Sync's download will load, and say whether the
answers are as Sync expects (#2219).

It loads only the organization whose number it is given. Without one it asks only
which ones the key opens, and shows their names and numbers.

It only reads. It writes no file, and prints counts, sizes and seconds, the
parish's name, and ParishSoft's names of fields: no person, ministry or
workgroup, and no word of an error that ParishSoft sends. However it ends, it
says so in a sentence of its own, without a path, the key, or a traceback.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import datetime as dt
import json
import logging
import os
import re
import resource
import sys
import time
import warnings
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace


def quietly(kind, error, trace) -> None:
    """What an end says that nothing else has told: its kind alone."""
    stopped = issubclass(kind, KeyboardInterrupt)
    print("\nStopped." if stopped else f"\nIt ended with {kind.__name__}.")


if __name__ == "__main__":
    # Also while the next lines are read. A warning shows a path.
    sys.excepthook = quietly
    warnings.simplefilter("ignore")

import django  # noqa: E402
import requests  # noqa: E402

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "parishkit.sync.settings.test")
django.setup()

from parishkit.config import ConfigError  # noqa: E402
from parishkit.parishsoft import (  # noqa: E402
    ORGANIZATION_FIELDS,
    ParishSoftAPIError,
    ParishSoftClient,
    ParishSoftConfig,
    RosterChoice,
    load_families_and_members,
)
from parishkit.sync.jobs.context import StepFailed  # noqa: E402
from parishkit.sync.parishsoft import data  # noqa: E402

MINISTRY = "ministry/{}/minister/list"
MEMBER_WORKGROUP = "members/workgroup/{}/list"
FAMILY_WORKGROUP = "families/workgroup/{}/list"
# All that may be asked. The POST requests are searches, and change nothing.
READS = {
    ("POST", "organizations/search"),
    ("POST", "families/search"),
    ("GET", "families/group/lookup/list"),
    ("POST", "members/search"),
    ("POST", "members/contact/list"),
    ("GET", "families/workgroup/list"),
    ("GET", FAMILY_WORKGROUP),
    ("GET", "members/workgroup/lookup/list"),
    ("GET", MEMBER_WORKGROUP),
    ("GET", "ministry/type/list"),
    ("GET", MINISTRY),
}
# What Sync needs of each list's rows, and by which names a roster's row may
# give its person.
FIELDS = {
    "families/search": data.Family.KEPT,
    "members/search": data.Member.KEPT,
    "members/contact/list": data.Contact.KEPT,
    MINISTRY: data.TERM,
}
PERSON = {
    MINISTRY: ("memberDUID", "memberId"),
    MEMBER_WORKGROUP: ("memberDUID", "memberId"),
    FAMILY_WORKGROUP: ("familyDUID", "familyId"),
}
# The client's words for a key that doesn't open the named organization.
NOT_OPENED = "the ParishSoft key does not reach organization {}"
PAGES = ("PageNumber", "startRowIndex", "Offset")  # each list's name for it
# Each row names its organization here, where ParishSoft gives that.
OWNER = {name: field for name, (field, _) in ORGANIZATION_FIELDS.items()} | {
    "members/contact/list": "ownerOrganizationID"
}


class Unusable(Exception):
    """Something given to this program that it can't use, in fixed words."""


class Refused(Exception):
    """A request that isn't on the list of what may be asked. None was sent."""


@dataclasses.dataclass
class Rows:
    """The rows of one list, or of several added up."""

    rows: int = 0
    owners: Counter = dataclasses.field(default_factory=Counter)
    filled: Counter = dataclasses.field(default_factory=Counter)
    empty: Counter = dataclasses.field(default_factory=Counter)
    nobody: int = 0
    no_rows: Counter = dataclasses.field(default_factory=Counter)


@dataclasses.dataclass
class Seen:
    """What the lists of one name answered: all the rosters of ministries are
    one here. ``lists`` has the rows of each by its address, of its last reading
    only, as the client reads a list again that changed meanwhile."""

    requests: int = 0
    size: int = 0
    largest: int = 0
    seconds: float = 0.0
    lists: dict[str, Rows] = dataclasses.field(default_factory=dict)

    def all(self) -> Rows:
        """The rows of every list."""
        whole = Rows()
        for each in self.lists.values():
            whole.rows += each.rows
            whole.nobody += each.nobody
            for name in ("owners", "filled", "empty", "no_rows"):
                getattr(whole, name).update(getattr(each, name))
        return whole


class Watched(requests.Session):
    """A connection that sends only ``READS``, and counts what comes back."""

    def __init__(self, base: str) -> None:
        """Ask nothing outside ``base``."""
        super().__init__()
        self.base = base.rstrip("/") + "/"
        self.seen: dict[str, Seen] = defaultdict(Seen)
        self.failed: Counter = Counter()
        self.names: dict[int, str] = {}  # of the organizations
        self.last = "nothing"  # the list that was asked last

    def request(self, method, url, **options):
        """Send one request, if it is one of ``READS``."""
        name = re.sub(r"/\d+/", "/{}/", url.removeprefix(self.base))
        if (method.upper(), name) not in READS:
            raise Refused(f"{method.upper()} {name}")
        options["allow_redirects"] = False  # the key goes nowhere else
        self.last = name
        began = time.monotonic()
        try:
            answer = super().request(method, url, **options)
        except requests.RequestException as error:
            self.failed[type(error).__name__] += 1
            raise
        seen = self.seen[name]
        seen.requests += 1
        seen.seconds += time.monotonic() - began
        seen.size += len(answer.content)
        seen.largest = max(seen.largest, len(answer.content))
        if answer.status_code != 200:
            self.failed[f"HTTP {answer.status_code}"] += 1
            return answer
        asked = {**(options.get("params") or {}), **(options.get("json") or {})}
        first = all(asked.get(page, 1) == 1 for page in PAGES)
        if first or url not in seen.lists:
            seen.lists[url] = Rows()
        with contextlib.suppress(ValueError):  # no JSON: the client says so
            given = answer.json() if answer.content else []
            self.count(name, seen.lists[url], given, first)
        return answer

    def count(self, name: str, seen: Rows, answer, first: bool) -> None:
        """Count one page's rows; ``first`` if it is the first one."""
        envelope = isinstance(answer, dict)
        rows = (answer.get("data") if envelope else answer) or []
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            return  # the load fails, and says so
        seen.rows += len(rows)
        if name == "organizations/search":
            self.names = {
                row.get("organizationID"): row.get("organizationReportName")
                for row in rows
            }
        if name in PERSON and not rows and first:
            seen.no_rows[total_of(answer) if envelope else "a bare list"] += 1
        for row in rows:
            if name in OWNER:
                seen.owners[str(row.get(OWNER[name]))] += 1
            if name in PERSON and all(row.get(each) is None for each in PERSON[name]):
                seen.nobody += 1
            for field in FIELDS.get(name, ()):
                if field in row:
                    seen.empty[field] += row[field] in (None, "")
                    seen.filled[field] += row[field] not in (None, "")


class Measured:
    """In the place of a run's dataset: takes what Sync would write, keeps its
    size, and forgets it."""

    size = 0

    @contextlib.contextmanager
    def write(self, *names):
        """One dataset."""
        yield self

    def add(self, collection: str, record: dict) -> None:
        """One record."""
        self.size += len(json.dumps(record))


def megabytes(size: float) -> str:
    """A size in words."""
    return f"{size / 1_000_000:.1f} MB"


def memory() -> int:
    """The most memory that this program has taken so far, in bytes."""
    most = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return most if sys.platform == "darwin" else most * 1024


def total_of(answer: dict) -> int | str:
    """The total that a page names. Anything but a whole number could be
    anybody's data, and isn't shown."""
    paging = answer.get("pagingInfo")
    total = paging.get("totalRecords") if isinstance(paging, dict) else None
    return total if type(total) is int else "something else"


def report(session: Watched, organization: int | None) -> list[str]:
    """Print what came, and return what isn't as Sync expects."""
    wrong = []
    lists = {name: seen.all() for name, seen in session.seen.items()}
    print("\nList, requests, rows, size, largest answer, seconds:")
    for name, seen in session.seen.items():
        print(
            f"  {name}: {seen.requests}, {lists[name].rows}, {megabytes(seen.size)}, "
            f"{megabytes(seen.largest)}, {seen.seconds:.1f}"
        )
    each = session.seen.values()
    print(
        f"  All: {sum(s.requests for s in each)}, "
        f"{sum(rows.rows for rows in lists.values())}, "
        f"{megabytes(sum(s.size for s in each))}"
    )
    print("  Of a list that was read again, the rows are those of the last time.")
    print(f"  Requests that failed: {dict(session.failed) or 'none'}")

    print("\nRows that name this organization, another, none:")
    for name, field in OWNER.items():
        owners = lists[name].owners if name in lists else Counter()
        if owners and organization is not None:
            own, none = owners[str(organization)], owners["None"]
            other = owners.total() - own - none
            print(f"  {name} ({field}): {own}, {other}, {none}")
            # A key that opens several brings the others' rows: they are dropped.
            if none or (other and len(session.names) < 2):
                wrong.append(f"{name}: not every row names this organization")
    print("  Families, family groups and the rosters name none.")
    if organization is not None and len(session.names) > 1:
        print(
            f"  The key opens {len(session.names)} organizations. Rows of others were "
            "dropped; the tables of sizes and fields still count them."
        )

    print("\nFields that Sync needs: filled, empty, left out:")
    for name, fields in FIELDS.items():
        if name not in lists or not (seen := lists[name]).rows:
            continue
        for field in sorted(fields):
            full, empty = seen.filled[field], seen.empty[field]
            print(f"  {name} {field}: {full}, {empty}, {seen.rows - full - empty}")
            if not full + empty:
                wrong.append(f"{name}: no row has {field}")

    print("\nRosters without a row, by the total that ParishSoft gives:")
    for name in PERSON:
        if name in lists:
            seen = lists[name]
            print(f"  {name}: {dict(seen.no_rows) or 'none'}")
            print(f"  {name}, rows that name nobody: {seen.nobody}")
            if set(seen.no_rows) - {0}:
                wrong.append(f"{name}: an empty roster without a total of 0")
            if seen.nobody:
                wrong.append(f"{name}: rows that name nobody")
    return wrong


def judge(loaded, today: dt.date) -> list[str]:
    """Do with the data what Sync's download does, print what it finds, and
    return what Sync would refuse or not use."""
    contacts = sum("py contactInfo" in each for each in loaded.members.values())
    print(f"\nActive: {len(loaded.families)} families, {len(loaded.members)} members")
    print(f"  Members without a contact row: {len(loaded.members) - contacts}")
    kinds = {
        data.MINISTRY: loaded.ministry_type_memberships,
        data.MEMBER_WORKGROUP: loaded.member_workgroup_memberships,
        data.FAMILY_WORKGROUP: loaded.family_workgroup_memberships,
    }
    print("\nRows of rosters that are left, and of them those with a stranger:")
    worst, unread, counts = [], 0, data.Counts()
    for kind, rosters in kinds.items():
        seen = data.Strangers(kind)
        for number, roster in rosters.items():
            before = (seen.rows, seen.unknown)
            try:
                data.add_roster(
                    Measured(), loaded, kind, number, roster, today, counts, seen
                )
            except StepFailed:
                unread += 1
            worst.append((seen.unknown - before[1], seen.rows - before[0]))
        print(f"  {kind}: {len(rosters)} rosters, {seen.rows} rows, {seen.unknown}")
    worst = sorted((pair for pair in worst if pair[0]), reverse=True)[:10]
    print(f"  Most in one roster: {', '.join(f'{a} of {b}' for a, b in worst) or 0}")
    print(f"  Rows that name a former family: {counts.former}")
    print(f"  Ministry terms without a date: {counts.undated}")
    print(f"  Rosters that Sync would not use: {counts.unusable}")
    print(f"  Rosters with a row that names nobody: {unread}")

    wrong = []
    if counts.unusable:
        wrong.append(f"{counts.unusable} rosters that Sync would not use")
    chosen = RosterChoice(
        ministries=kinds[data.MINISTRY].keys(),
        member_workgroups=kinds[data.MEMBER_WORKGROUP].keys(),
        family_workgroups=kinds[data.FAMILY_WORKGROUP].keys(),
    )
    out = Measured()
    try:
        data.store(
            # The data also says whose settings it went by: here nobody's.
            SimpleNamespace(datasets=out, wanted=SimpleNamespace(settings={})),
            dataclasses.replace(loaded, rosters=chosen),
            today=today,
        )
    except StepFailed as error:
        # Sync's own words: counts and fields, and a roster's number, which goes.
        reason = re.sub(
            r"is in \w[\w ]* \d+ has", "is in one of them has", error.reason
        )
        words = f"With every roster chosen, Sync's download would fail: {reason}"
        return [*wrong, words.removesuffix(".")]
    print(
        "\nWith every roster chosen, Sync's download would succeed, and keep "
        f"{megabytes(out.size)}."
    )
    return wrong


class Arguments(argparse.ArgumentParser):
    """Says what is wrong without repeating it: it may be the key."""

    def error(self, message: str):
        """End, in fixed words."""
        raise Unusable(
            "Give --api-key-file and the key's file, --organization-id and your "
            "parish's number once you know it, and --send."
        )


def key_of(path: Path) -> str:
    """The key in a file."""
    try:
        key = path.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError:
        raise Unusable("The key's file isn't a text file.") from None
    except (OSError, ValueError):
        raise Unusable(
            "The key's file can't be read. Is its path after --api-key-file right?"
        ) from None
    if not key:
        raise Unusable("The key's file is empty.")
    if not key.isascii() or not key.isprintable() or " " in key:
        raise Unusable("The key's file has more in it than a key.")
    return key


def number_of(text: str | None) -> int | None:
    """The organization's number, or None if none was given."""
    if text is None:
        return None
    if text.isascii() and text.isdigit() and len(text) <= 10 and 0 < int(text) < 2**31:
        return int(text)
    raise Unusable("After --organization-id stands your parish's number, above 0.")


def main(arguments: list[str] | None = None) -> int:
    """Look, and end in a fixed sentence whatever happens: a traceback, or what an
    error says, would show paths, the key or a person, and this is sent on."""
    logging.disable()  # the client's own lines
    try:
        return look(arguments)
    except Unusable as error:
        print(error)
        return 2
    except KeyboardInterrupt:
        print("\nStopped.")
    except Exception as error:
        print(f"\nIt ended with {type(error).__name__}.")
    return 1


def look(arguments: list[str] | None) -> int:
    """Load once, and report."""
    parser = Arguments(description=__doc__)
    parser.add_argument("--api-key-file", required=True, type=Path)
    parser.add_argument(
        "--organization-id", help="the parish's number; nothing else loads"
    )
    parser.add_argument("--send", action="store_true", help="really ask ParishSoft")
    args = parser.parse_args(arguments)
    number = number_of(args.organization_id)
    if not args.send:
        print("Nothing was asked. Add --send to load from ParishSoft, read-only:")
        for method, name in sorted(READS):
            print(f"  {method} {name}")
        return 0

    config = ParishSoftConfig(
        api_key=key_of(args.api_key_file),
        cache_dir=Path("."),
        cache_enabled=False,  # nothing is written
        organization_id=number,
    )
    session = Watched(config.api_base_url)
    client = ParishSoftClient(config, session=session)
    today, before, began = dt.date.today(), memory(), time.monotonic()
    loaded, failed = None, ""
    try:
        if number is None:
            # The client would take "none" for "any", and so another parish's.
            client.post_uncached("organizations/search", {})
            print("The key opens:")
            for each, name in session.names.items():
                print(f"  {name}: --organization-id {each}")
            print("Nothing else was asked. Repeat it with your parish's number.")
            return 0
        client.validate_organization()
        print(f"Parish: {session.names.get(number)}")
        print(f"Organizations that the key reaches: {client.organizations_reached}")
        print("Loading. This takes a minute or two.", flush=True)
        loaded = load_families_and_members(
            client,
            active_only=True,
            parishioners_only=False,
            today=today,
            rows_follow_member=True,
            progress=progress,
        )
    except KeyboardInterrupt:
        failed = "Stopped: the numbers are of what had come by then"
    except Exception as error:
        failed = f"The load failed: {words_of(error, number)}"
    if failed:
        failed += f". The last list asked was {session.last}"
    print(f"\nSeconds: {time.monotonic() - began:.0f}")
    print(f"Lists that were read again: {client._rereads}")

    after = memory()
    wrong = [failed] if failed else []
    wrong += report(session, number)
    if loaded is not None:
        wrong += judge(loaded, today)
    print(
        f"\nMemory: {megabytes(before)} before, at most {megabytes(after)} while "
        f"loading, {megabytes(memory())} in all."
    )
    print("\nNot as Sync expects:" if wrong else "\nAll is as Sync expects.")
    for each in wrong:
        print(f"  {each}.")
    return 1 if wrong else 0


def progress(what: str, count: int) -> None:
    """Show that it goes on."""
    if what != "ministry_roster":
        print(f"  loaded {what}: {count}", flush=True)


def words_of(error: Exception, number: int | None) -> str:
    """What ended the load, without a word that isn't this program's or the
    client's own: an answer, or what an error says of one, may hold anybody's
    data."""
    if isinstance(error, Refused):
        return f"it wanted {error}, which isn't a known read"
    if isinstance(error, ParishSoftAPIError):
        if error.endpoint == "pagination":  # the client calls it HTTP 500
            return "an answer had an unexpected shape"
        # After a 200 the words are the client's: counts, or that it isn't JSON.
        own = f", {error.response_text}" if error.status_code == 200 else ""
        return f"HTTP {error.status_code}{own}"
    if isinstance(error, ConfigError) and str(error) == NOT_OPENED.format(number):
        return f"the key doesn't open organization {number}"
    last = getattr(error, "last_exception", None) or error
    return type(last).__name__


if __name__ == "__main__":
    raise SystemExit(main())
