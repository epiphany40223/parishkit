#!/usr/bin/env python3
"""Sync's first look at real calendars (#2223). It only reads.

It takes the configuration file of ``pk-validate-gcalendar-reservations`` and
asks Google for each of its calendars twice what Sync's job will ask, with and
without the guests. It changes nothing, answers nobody and keeps nothing. It
prints numbers alone: no name, address, title or ID. So what it prints can be
pasted into an issue.

    python tools/calendar_first_look.py CONFIG-FILE

It answers what only Google can (docs/specs/sync/calendar-reservations/spec.md,
"The first real request"):

* whether Sync's own narrow permissions are enough;
* whether a calendar's own answer comes along when the guests are left out;
* whether Sync would do as today's tool does, but for the written differences;
* how long it takes, and how much memory.

It goes when that tool goes.
"""

import argparse
import json
import logging
import os
import resource
import sys
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

SECONDS = 300  # for one calendar


def credential_of(config, base: Path) -> str:
    """The configuration's service account, as Sync stores one."""
    from parishkit.config import resolve_path

    google = config.get("google") or {}
    name = "service_account_file"
    if not google.get(name) or not google.get("delegated_subject"):
        sys.exit(f"The configuration needs google.{name} and google.delegated_subject.")
    key = resolve_path(google[name], f"google.{name}", base_dir=base)
    return json.dumps(
        {"key": json.loads(key.read_text()), "subject": google["delegated_subject"]}
    )


def own_answers(events, calendar: str) -> dict[str, str]:
    """The calendar's own answer to each event, by the event's ID."""
    from parishkit.sync.calendar_reservations.events import own_entry

    return {
        event["id"]: str(own_entry(event, calendar).get("responseStatus"))
        for event in events
    }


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
        found["no booker"] += not event.booker
        found["unreadable time"] += event.start is None
    for theirs in tool.reservation_decisions(raw, calendar, config):
        found[f"today's tool {theirs.response}"] += 1
    # What is over is no business of Sync's: answered or in another's way.
    ahead = [
        event
        for event in raw
        if not (end := kept[event["id"]].end) or end > now - decide.LOOK_BACK
    ]
    found["over"] = len(raw) - len(ahead)
    for theirs in tool.reservation_decisions(ahead, calendar, config):
        answer = sync.get(theirs.event["id"])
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
    for name, number in found.items():
        say(f"  {name.replace('_', ' ')}: {number}")
    return found


def main(argv=None, say=print) -> int:
    """Look at each calendar of a configuration. Returns 1 if something is
    other than Sync's plan says."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("config", type=Path, help="today's tool's configuration file")
    path = parser.parse_args(argv).config

    os.environ["DJANGO_SETTINGS_MODULE"] = "parishkit.sync.settings.test"
    import django

    django.setup()
    from parishkit import pk_validate_gcalendar_reservations as tool
    from parishkit.cli_options import DEFAULT_TIMEZONE
    from parishkit.config import ConfigError, load_yaml_config
    from parishkit.sync.calendar_reservations.google import Google
    from parishkit.sync.modules import google_calendar
    from parishkit.sync.modules.lookups import Failed, quiet

    logging.disable()  # today's tool logs who booked
    try:
        loaded = load_yaml_config(path, required=True)
        zone = (loaded.get("common") or {}).get("timezone") or DEFAULT_TIMEZONE
        config = tool.calendar_reservation_config(loaded, default_timezone=zone)
        credential = credential_of(loaded, path.parent)
    except ConfigError as error:
        sys.exit(f"The configuration can't be used: {error}")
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
    wrong = ("unusable", "unexplained", "own answer differs without guests")
    good = not any(total[name] for name in wrong)
    say("As planned." if good else "NOT as planned: see the lines above.")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
