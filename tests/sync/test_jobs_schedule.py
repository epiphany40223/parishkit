"""When a job is due (jobs spec, Scheduling; #2214 task 2.3)."""

from datetime import UTC, datetime, timedelta
from itertools import pairwise
from zoneinfo import ZoneInfo

import pytest

from parishkit.sync.jobs.schedule import BadSchedule, parse

NEW_YORK = ZoneInfo("America/New_York")
PHOENIX = ZoneInfo("America/Phoenix")
# Clock changes are tested on past dates: a later law can move a future one.


def at(text: str) -> datetime:
    """A time in UTC, or with the offset it is written with."""
    found = datetime.fromisoformat(text)
    return found if found.tzinfo else found.replace(tzinfo=UTC)


def due(schedule: str, after: str, count: int, zone: ZoneInfo = NEW_YORK) -> list[str]:
    """The next ``count`` times due, as the zone's clocks show them."""
    found, moment = [], at(after)
    for _ in range(count):
        moment = parse(schedule).next_due(moment, zone)
        assert moment.utcoffset() == timedelta(0)
        found.append(moment.astimezone(zone).strftime("%a %d %H:%M %Z"))
    return found


@pytest.mark.parametrize(
    ("text", "words"),
    [
        ("every 1m", "Every minute"),
        ("every 30m", "Every 30 minutes"),
        ("every 59m", "Every 59 minutes"),
        ("every 1h", "Every hour"),
        ("every 23h", "Every 23 hours"),
        ("daily 07:00", "Every day at 7:00 AM"),
        ("daily 00:05", "Every day at 12:05 AM"),
        ("daily 12:00", "Every day at 12:00 PM"),
        ("weekly mon 06:00", "Mondays at 6:00 AM"),
        ("weekly sun 23:59", "Sundays at 11:59 PM"),
    ],
)
def test_each_form_is_read_and_said_in_words(text, words):
    """The words are the ones the Runs prototype shows."""
    schedule = parse(text)
    assert (schedule.text, schedule.words()) == (text, words)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "hourly",
        "every 0m",
        "every 60m",
        "every 24h",
        "every 030m",
        "every 30",
        "every 3d",
        "Every 30m",
        "every 30m\n",
        " every 30m",
        "every ٣m",
        "daily 7:00",
        "daily 24:00",
        "daily 07:60",
        "weekly 07:00",
        "weekly monday 07:00",
        "daily mon 07:00",
        "0 7 * * *",
        None,
        30,
    ],
)
def test_anything_else_is_refused_naming_the_forms(text):
    """A schedule has one spelling, so two are the same only if their text
    is."""
    with pytest.raises(BadSchedule, match="every 30m, every 4h, daily 07:00"):
        parse(text)


def test_a_time_due_is_later_than_the_one_given():
    """A job settled exactly when it was due isn't due again."""
    assert due("daily 07:00", "2027-01-04T07:00-05:00", 1) == ["Tue 05 07:00 EST"]
    assert due("daily 07:00", "2027-01-04T06:59:59.9-05:00", 1) == ["Mon 04 07:00 EST"]
    assert due("weekly mon 06:00", "2027-01-04T06:00-05:00", 2) == [
        "Mon 11 06:00 EST",
        "Mon 18 06:00 EST",
    ]


@pytest.mark.parametrize("name", ["next_due", "last_due"])
def test_a_time_without_a_zone_is_refused(name):
    """It would be read in the server's zone."""
    with pytest.raises(ValueError, match="without a zone"):
        getattr(parse("every 1h"), name)(datetime(2027, 1, 4), NEW_YORK)


@pytest.mark.parametrize(
    "schedule",
    ["every 50m", "every 7h", "daily 02:30", "daily 00:00", "weekly sun 01:30"],
)
@pytest.mark.parametrize(
    ("zone", "day"),
    [
        ("America/New_York", "2026-03-08"),
        ("America/New_York", "2026-11-01"),
        ("America/Havana", "2024-03-10"),
    ],
)
def test_the_last_time_due_is_the_one_next_due_gave(schedule, zone, day):
    """Over each clock change: at a time, and up to the next one, it is the
    last, and the moment before it isn't yet."""
    zone, text = ZoneInfo(zone), parse(schedule)
    moment, blink = at(day) - timedelta(days=8), timedelta(microseconds=1)
    times = []
    while moment < at(day) + timedelta(days=8):
        moment = text.next_due(moment, zone)
        times.append(moment)
    for before, after in pairwise(times):
        assert text.last_due(before, zone) == before
        assert text.last_due(after - blink, zone) == before
        assert text.last_due(before, zone).utcoffset() == timedelta(0)


def test_intervals_start_with_the_parishs_day_so_they_meet():
    """Jobs with different intervals fall due together, and so share their
    producers. The day's last turn is cut short by the next day."""
    evening = "2027-01-04T19:30-05:00"
    assert due("every 4h", evening, 2) == ["Mon 04 20:00 EST", "Tue 05 00:00 EST"]
    assert due("every 7h", evening, 3) == [
        "Mon 04 21:00 EST",
        "Tue 05 00:00 EST",
        "Tue 05 07:00 EST",
    ]
    kathmandu = ZoneInfo("Asia/Kathmandu")  # 5 h 45 min ahead of UTC
    assert due("every 1h", "2027-01-04T00:00", 1, kathmandu) == ["Mon 04 06:00 +0545"]


# ---- The clocks go forward: March 8, 2026, 2:00 EST becomes 3:00 EDT ----------


def test_a_skipped_time_runs_at_the_next_minute_that_exists():
    """2:30 isn't on the clock that day; the next day it is again."""
    before = "2026-03-07T12:00-05:00"
    skipped = ["Sun 08 03:00 EDT", "Mon 09 02:30 EDT"]
    assert due("daily 02:30", before, 2) == skipped
    assert due("weekly sun 02:30", before, 2) == [
        "Sun 08 03:00 EDT",
        "Sun 15 02:30 EDT",
    ]
    assert due("daily 03:00", before, 1) == ["Sun 08 03:00 EDT"]


def test_a_skipped_midnight_still_starts_the_day():
    """Havana's clocks skipped from midnight to 1:00 in 2024."""
    havana = ZoneInfo("America/Havana")
    before = "2024-03-09T23:30-05:00"
    assert due("daily 00:00", before, 2, havana) == [
        "Sun 10 01:00 CDT",
        "Mon 11 00:00 CDT",
    ]
    assert due("every 12h", before, 3, havana) == [
        "Sun 10 01:00 CDT",
        "Sun 10 13:00 CDT",
        "Mon 11 00:00 CDT",
    ]


# ---- The clocks go back: November 1, 2026, 2:00 EDT becomes 1:00 EST -----------


def test_a_repeated_time_runs_once():
    """1:30 is on the clock twice; only the first one counts."""
    before = "2026-10-31T12:00-04:00"
    assert due("daily 01:30", before, 2) == ["Sun 01 01:30 EDT", "Mon 02 01:30 EST"]
    assert due("weekly sun 01:30", before, 2) == [
        "Sun 01 01:30 EDT",
        "Sun 08 01:30 EST",
    ]


def test_a_repeated_midnight_starts_one_day():
    """Havana's clocks went from 1:00 back to midnight in 2024."""
    havana = ZoneInfo("America/Havana")
    assert due("daily 00:00", "2024-11-02T12:00-04:00", 2, havana) == [
        "Sun 03 00:00 CDT",
        "Mon 04 00:00 CST",
    ]


@pytest.mark.parametrize("start", ["2026-03-07T12:00-05:00", "2026-10-31T12:00-04:00"])
def test_an_interval_keeps_its_pace_through_a_clock_change(start):
    """It counts real minutes, so neither hour is dropped nor run twice."""
    times, moment = [], at(start)
    for _ in range(72):
        moment = parse("every 30m").next_due(moment, NEW_YORK)
        times.append(moment)
    assert {b - a for a, b in pairwise(times)} == {timedelta(minutes=30)}


def test_a_long_interval_is_back_in_step_the_day_after_a_clock_change():
    """Only the day of the change shows other hours."""
    assert due("every 12h", "2026-03-07T13:00-05:00", 4) == [
        "Sun 08 00:00 EST",
        "Sun 08 13:00 EDT",
        "Mon 09 00:00 EDT",
        "Mon 09 12:00 EDT",
    ]
    assert due("every 12h", "2026-10-31T13:00-04:00", 4) == [
        "Sun 01 00:00 EDT",
        "Sun 01 11:00 EST",
        "Sun 01 23:00 EST",
        "Mon 02 00:00 EST",
    ]


# ---- A zone whose clocks never change -------------------------------------------


@pytest.mark.parametrize("day", ["2026-03-07", "2026-10-31"])
def test_a_zone_without_clock_changes_has_none(day):
    """Phoenix keeps its time on the days the rest of the country's moves."""
    times = due("daily 02:30", f"{day}T12:00-07:00", 2, PHOENIX)
    assert [time[7:] for time in times] == ["02:30 MST"] * 2
