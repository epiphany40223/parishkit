#!/usr/bin/env python3
"""Load from ParishSoft once what Sync's download will load, and say whether the
answers are as Sync expects (#2219).

It loads only the organization whose number it is given. Without one it asks only
which ones the key opens, and shows their names and numbers.

It only reads. It writes no file, and prints counts, sizes and seconds, the
parish's name, and ParishSoft's names of fields: no person, ministry or
workgroup, and no word of an error that ParishSoft sends.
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
from collections import Counter, defaultdict
from pathlib import Path
from types import SimpleNamespace

import django
import requests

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
# Each row names its organization here, where ParishSoft gives that.
OWNER = {name: field for name, (field, _) in ORGANIZATION_FIELDS.items()} | {
    "members/contact/list": "ownerOrganizationID"
}


class Refused(Exception):
    """A request that isn't on the list of what may be asked. None was sent."""


@dataclasses.dataclass
class Seen:
    """What one list answered, in numbers. A list is many: all the rosters of
    ministries are one here."""

    requests: int = 0
    rows: int = 0
    size: int = 0
    largest: int = 0
    seconds: float = 0.0
    owners: Counter = dataclasses.field(default_factory=Counter)
    filled: Counter = dataclasses.field(default_factory=Counter)
    empty: Counter = dataclasses.field(default_factory=Counter)
    nobody: int = 0
    no_rows: Counter = dataclasses.field(default_factory=Counter)


class Watched(requests.Session):
    """A connection that sends only ``READS``, and counts what comes back."""

    def __init__(self, base: str) -> None:
        """Ask nothing outside ``base``."""
        super().__init__()
        self.base = base.rstrip("/") + "/"
        self.seen: dict[str, Seen] = defaultdict(Seen)
        self.failed: Counter = Counter()
        self.names: dict[int, str] = {}  # of the organizations

    def request(self, method, url, **options):
        """Send one request, if it is one of ``READS``."""
        name = re.sub(r"/\d+/", "/{}/", url.removeprefix(self.base))
        if (method.upper(), name) not in READS:
            raise Refused(f"{method.upper()} {name}")
        options["allow_redirects"] = False  # the key goes nowhere else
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
        if answer.status_code == 200:
            asked = {**(options.get("params") or {}), **(options.get("json") or {})}
            self.count(name, seen, answer.json() if answer.content else [], asked)
        else:
            self.failed[f"HTTP {answer.status_code}"] += 1
        return answer

    def count(self, name: str, seen: Seen, answer, asked: dict) -> None:
        """Count one page's rows."""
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
        if name in PERSON and not rows and asked.get("PageNumber") == 1:
            total = (answer.get("pagingInfo") or {}) if envelope else {}
            seen.no_rows[total.get("totalRecords") if envelope else "a bare list"] += 1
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


def report(session: Watched, organization: int | None) -> list[str]:
    """Print what came, and return what isn't as Sync expects."""
    wrong = []
    print("\nList, requests, rows, size, largest answer, seconds:")
    for name, seen in session.seen.items():
        print(
            f"  {name}: {seen.requests}, {seen.rows}, {megabytes(seen.size)}, "
            f"{megabytes(seen.largest)}, {seen.seconds:.1f}"
        )
    each = session.seen.values()
    print(
        f"  All: {sum(s.requests for s in each)}, {sum(s.rows for s in each)}, "
        f"{megabytes(sum(s.size for s in each))}"
    )
    print(f"  Requests that failed: {dict(session.failed) or 'none'}")

    print("\nRows that name this organization, another, none:")
    for name, field in OWNER.items():
        owners = session.seen[name].owners if name in session.seen else Counter()
        if owners and organization is not None:
            own, none = owners[str(organization)], owners["None"]
            other = owners.total() - own - none
            print(f"  {name} ({field}): {own}, {other}, {none}")
            if other or none:
                wrong.append(f"{name}: not every row names this organization")

    print("\nFields that Sync needs: filled, empty, left out:")
    for name, fields in FIELDS.items():
        if name not in session.seen or not (seen := session.seen[name]).rows:
            continue
        for field in sorted(fields):
            full, empty = seen.filled[field], seen.empty[field]
            print(f"  {name} {field}: {full}, {empty}, {seen.rows - full - empty}")
            if not full + empty:
                wrong.append(f"{name}: no row has {field}")

    print("\nRosters without a row, by the total that ParishSoft gives:")
    for name in PERSON:
        if name in session.seen:
            seen = session.seen[name]
            print(f"  {name}: {dict(seen.no_rows) or 'none'}")
            print(f"  {name}, rows that name nobody: {seen.nobody}")
            if set(seen.no_rows) - {0}:
                wrong.append(f"{name}: an empty roster without a total of 0")
            if seen.nobody:
                wrong.append(f"{name}: rows that name nobody")
    return wrong


def judge(loaded, today: dt.date) -> list[str]:
    """Do with the data what Sync's download does, print what it finds, and
    return what it refuses."""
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

    chosen = RosterChoice(
        ministries=kinds[data.MINISTRY].keys(),
        member_workgroups=kinds[data.MEMBER_WORKGROUP].keys(),
        family_workgroups=kinds[data.FAMILY_WORKGROUP].keys(),
    )
    out = Measured()
    try:
        data.store(
            SimpleNamespace(datasets=out),
            dataclasses.replace(loaded, rosters=chosen),
            today=today,
        )
    except StepFailed as error:
        # Sync's own words: counts, fields, and a roster's number.
        return [f"Sync's download would fail: {error.reason}"]
    print(f"\nSync's download would succeed, and keep {megabytes(out.size)}.")
    return []


def main(arguments: list[str] | None = None) -> int:
    """Load once, and report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-key-file", required=True, type=Path)
    parser.add_argument(
        "--organization-id", type=int, help="the parish's number; nothing else loads"
    )
    parser.add_argument("--send", action="store_true", help="really ask ParishSoft")
    args = parser.parse_args(arguments)
    if not args.send:
        print("Nothing was asked. Add --send to load from ParishSoft, read-only:")
        for method, name in sorted(READS):
            print(f"  {method} {name}")
        return 0

    logging.disable()  # the client's own lines
    config = ParishSoftConfig(
        api_key=args.api_key_file.read_text(encoding="utf-8").strip(),
        cache_dir=Path("."),
        cache_enabled=False,  # nothing is written
        organization_id=args.organization_id,
    )
    session = Watched(config.api_base_url)
    client = ParishSoftClient(config, session=session)
    today, before, began = dt.date.today(), memory(), time.monotonic()
    loaded, organization, failed = None, None, ""

    def progress(what: str, count: int) -> None:
        """Show that it goes on."""
        if what != "ministry_roster":
            print(f"  loaded {what}: {count}", flush=True)

    try:
        if args.organization_id is None:
            # The client would take "none" for "any", and so another parish's.
            client.post_uncached("organizations/search", {})
            print("The key opens:")
            for number, name in session.names.items():
                print(f"  {name}: --organization-id {number}")
            print("Nothing else was asked. Repeat it with your parish's number.")
            return 0
        organization = client.validate_organization()
        print(f"Parish: {session.names.get(organization)}")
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
    except ParishSoftAPIError as error:
        # An answer's text may hold anybody's data; only after a 200 it is the
        # client's own.
        own = f": {error.response_text}" if error.status_code == 200 else ""
        failed = f"The load failed with HTTP {error.status_code}{own}"
    except ConfigError as error:
        # Before the first list it says what is wrong with the organization.
        own = f": {error}" if organization is None else ""
        failed = f"The load failed with ConfigError{own}"
    except Refused as error:
        failed = f"The load wanted something that isn't a known read: {error}"
    except Exception as error:  # its words may hold a person's data
        failed = f"The load failed with {type(error).__name__}"
    print(f"\nSeconds: {time.monotonic() - began:.0f}")
    print(f"Memory: {megabytes(before)} before, at most {megabytes(memory())}")
    print(f"Lists that were read again: {client._rereads}")

    wrong = [failed] if failed else []
    wrong += report(session, organization)
    if loaded is not None:
        wrong += judge(loaded, today)
    print("\nNot as Sync expects:" if wrong else "\nAll is as Sync expects.")
    for each in wrong:
        print(f"  {each}")
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
