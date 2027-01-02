#!/usr/bin/env python3
"""Sync's first look at real calendars (#2223). It only reads.

It takes the configuration file of ``pk-validate-gcalendar-reservations`` and
asks Google for each of its calendars twice what Sync's job will ask, with and
without the guests. It changes nothing, answers nobody and keeps nothing. It
prints numbers alone: no name, address, title or ID. So what it prints can be
pasted into an issue.

    python tools/calendar_first_look.py CONFIG-FILE

It says what it will do and waits for a yes, unless it is given ``--yes``. It
answers what only Google can (docs/specs/sync/calendar-reservations/spec.md,
"The first real request"):

* whether Sync's own narrow permissions are enough;
* whether a calendar's own answer comes along when the guests are left out;
* whether Google marks the calendar's own entry, and if that is always the one
  with the calendar's address;
* whether Sync would do as today's tool does, but for the written differences;
* how long it takes, and how much memory.

It goes when that tool goes.
"""

import argparse
import json
import logging
import os
import re
import resource
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

SECONDS = 300  # for one calendar


INTRODUCTION = """\
This asks Google for the events of each calendar in the configuration and prints
numbers. It changes nothing and answers nobody. It asks for the permission that
Sync will need, which could also answer events, to prove that it was granted."""


def part(config, name: str) -> dict:
    """A section of the configuration, empty if it isn't there."""
    found = config.get(name) or {}
    if not isinstance(found, dict):
        sys.exit(f"The configuration can't be used: {name} must be a section.")
    return found


def settings_of(path: Path):
    """What today's tool makes of its configuration, and the file's content. A
    fault is told by the setting's place alone: today's tool puts the
    calendar's name beside it, and the file's path may have a name too."""
    from parishkit import pk_validate_gcalendar_reservations as tool
    from parishkit.cli_options import DEFAULT_TIMEZONE
    from parishkit.config import load_yaml_config

    try:
        loaded = load_yaml_config(path, required=True)
    except Exception:
        sys.exit("The configuration file is missing or can't be read.")
    zone = part(loaded, "common").get("timezone") or DEFAULT_TIMEZONE
    try:
        return tool.calendar_reservation_config(loaded, default_timezone=zone), loaded
    except Exception as error:
        place = re.match(r"calendars(\.[a-z_]+(\[[0-9]+\])?)*", str(error))
        sys.exit(
            "The configuration can't be used: look at "
            f"{place[0] if place else 'calendars.timezone'}."
        )


def credential_of(config, base: Path) -> str:
    """The configuration's service account, as Sync stores one."""
    from parishkit.config import resolve_path

    google = part(config, "google")
    name = "service_account_file"
    if not google.get(name) or not google.get("delegated_subject"):
        sys.exit(f"The configuration needs google.{name} and google.delegated_subject.")
    try:
        file = resolve_path(google[name], f"google.{name}", base_dir=base)
        key = json.loads(file.read_text())
    except Exception:
        key = None
    if not isinstance(key, dict):
        sys.exit(f"The key file that google.{name} names is missing or damaged.")
    return json.dumps({"key": key, "subject": google["delegated_subject"]})


def agreed() -> bool:
    """Whether the person says yes."""
    try:
        return input("Type yes to go on: ").strip().casefold() == "yes"
    except EOFError:
        return False


def own_answers(events, calendar: str) -> dict[str, str]:
    """The calendar's own answer to each event, by the event's ID."""
    from parishkit.sync.calendar_reservations.events import own_entry

    return {
        event["id"]: str(own_entry(event, calendar).get("responseStatus"))
        for event in events
    }


def marks(events, calendar: str) -> Counter:
    """How the two ways to know the calendar's own entry agree: Google's mark
    on it, and its address."""
    from parishkit.sync.calendar_reservations.events import own_entries

    found = Counter(
        dict.fromkeys(
            (
                "own entry by mark and address",
                "own entry by mark alone",
                "own entry by address alone",
                "own entry differs by mark and address",
            ),
            0,
        )
    )
    for event in events:
        marked, addressed = own_entries(event, calendar)
        if marked and addressed:
            how = "by" if marked is addressed else "differs by"
            found[f"own entry {how} mark and address"] += 1
        elif marked or addressed:
            found[f"own entry by {'mark' if marked else 'address'} alone"] += 1
    return found


def addressed(event, calendar: str):
    """The event as today's tool would know it, which goes by the address
    alone: with the calendar's own entry under that address."""
    from parishkit.sync.calendar_reservations.events import own_entry

    own = own_entry(event, calendar)
    if not own:
        return event
    return event | {"attendees": [own | {"email": calendar}, *event["attendees"]]}


def compared(raw, calendar, config, now) -> Counter:
    """What today's tool and Sync would do with these events, as numbers.
    ``unexplained`` counts what none of the written differences covers."""
    from parishkit import pk_validate_gcalendar_reservations as tool
    from parishkit.sync.calendar_reservations import decide, events

    raw = list({event["id"]: event for event in raw}.values())  # one may come twice
    kept = {
        event["id"]: events.read(event, calendar.calendar_id, config.timezone)
        for event in raw
    }
    plan = decide.decide(
        kept.values(),
        domains=config.acceptable_domains,
        conflicts=calendar.check_conflicts,
        now=now,
    )
    sync = {decision.event.id: decision.answer for decision in plan.decisions}
    found = Counter(events=len(raw), left_alone=plan.blocked, unexplained=0)
    found.update(f"sync {answer.value}" for answer in sync.values())
    for event in kept.values():
        found["series"] += event.series != event.id
        found["waiting"] += event.status == events.WAITING
        found["own entry missing"] += event.unlisted
        found["no booker"] += not event.booker
        found["unreadable time"] += event.start is None
    for theirs in tool.reservation_decisions(raw, calendar, config):
        found[f"today's tool {theirs.response}"] += 1
    # What is over is no business of Sync's: answered or in another's way.
    ahead = [
        addressed(event, calendar.calendar_id)
        for event in raw
        if not (end := kept[event["id"]].end) or end > now - decide.LOOK_BACK
    ]
    found["over"] = len(raw) - len(ahead)
    for theirs in tool.reservation_decisions(ahead, calendar, config):
        name = theirs.event["id"]
        answer = sync.get(name)
        if kept[name].unlisted:  # the address alone is no proof for Sync
            continue
        if not plan.blocked and answer is not decide.Answer.LEAVE:
            found["unexplained"] += answer is None or answer.value != theirs.response
    return found


def look(calendar, config, google, now, say) -> Counter:
    """Ask for one calendar, with and without its guests, and compare."""
    from parishkit.sync.calendar_reservations.google import LOOK_AHEAD, Unusable
    from parishkit.sync.modules.lookups import Failed

    since = now - timedelta(days=config.lookback_days)
    try:
        few, many = (
            [
                event
                for page in google.pages(
                    calendar.calendar_id,
                    since,
                    now + LOOK_AHEAD,
                    time.monotonic() + SECONDS,
                    guests=guests,
                )
                for event in page
            ]
            for guests in (1, None)
        )
        found = compared(few, calendar, config, now)
    except (Failed, Unusable) as error:
        say(f"  can't be used: {error.words}")
        return Counter(unusable=1)
    except (KeyError, TypeError, ValueError, AttributeError):
        say("  can't be used: an event in it can't be read.")
        return Counter(unusable=1)
    with_guests = own_answers(many, calendar.calendar_id)
    found["own answer differs without guests"] = sum(
        with_guests.get(event) != answer
        for event, answer in own_answers(few, calendar.calendar_id).items()
    )
    found.update(marks(many, calendar.calendar_id))
    for name, number in found.items():
        say(f"  {name.replace('_', ' ')}: {number}")
    return found


def main(argv=None, say=print) -> int:
    """Look at each calendar of a configuration. Returns 1 if something is
    other than Sync's plan says."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("config", type=Path, help="today's tool's configuration file")
    parser.add_argument("--yes", action="store_true", help="don't ask before it starts")
    given = parser.parse_args(argv)
    path = given.config
    say(INTRODUCTION)
    if not given.yes and not agreed():
        sys.exit("Nothing was asked.")

    os.environ["DJANGO_SETTINGS_MODULE"] = "parishkit.sync.settings.test"
    import django

    django.setup()
    from parishkit.sync.calendar_reservations.google import Google
    from parishkit.sync.modules import google_calendar
    from parishkit.sync.modules.lookups import Failed, quiet

    logging.disable()  # today's tool logs who booked
    config, loaded = settings_of(path)
    credential = credential_of(loaded, path.parent)
    now = datetime.now(UTC)
    google = Google(credential)
    began = time.monotonic()
    total = Counter()
    ids = [calendar.calendar_id for calendar in config.calendars]
    try:
        with quiet():
            names = google_calendar.read(credential, ids, began + SECONDS)
        say(f"Names, for the picker: {len(names.found)} of {len(ids)} found.")
    except Failed as error:
        total["unusable"] += 1
        say(f"Names, for the picker: {error.words}")
    for number, calendar in enumerate(config.calendars, 1):
        say(f"Calendar {number}:")
        total += look(calendar, config, google, now, say)
    memory = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    memory //= 1024 * 1024 if sys.platform == "darwin" else 1024
    say("In all:")
    for name, count in total.items():
        say(f"  {name.replace('_', ' ')}: {count}")
    say(
        f"{google.requests} requests for events, {google.bytes:,} bytes, "
        f"{time.monotonic() - began:.0f} seconds, {memory} MB of memory."
    )
    if total["own entry by mark alone"]:
        say(
            "A person should look before the first real answer: Google marks an "
            "entry as the calendar's own that has another address."
        )
    wrong = (
        "unusable",
        "unexplained",
        "own answer differs without guests",
        "own entry differs by mark and address",
    )
    good = not any(total[name] for name in wrong)
    say("As planned." if good else "NOT as planned: see the lines above.")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
