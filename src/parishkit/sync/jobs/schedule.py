"""When a job runs (jobs spec, Scheduling).

A schedule is text in one of four forms::

    every 30m          every so many minutes, 1 to 59
    every 4h           every so many hours, 1 to 23
    daily 07:00        every day at a time, on a 24-hour clock
    weekly mon 06:00   every week, on a day at a time

Times are the parish's: ``next_due`` is given its time zone, and answers in
UTC. Only this module knows the forms (the spec's question Q1).

* An interval is counted from the start of the parish's day, in real
  minutes. So jobs with different intervals fall due together and share
  their producers, and a clock change neither repeats nor drops a turn. The
  last turn of a day is shorter when the day isn't a multiple of it.
* A time the clocks skip is due at the next minute that exists; one they
  repeat is due once, the first time.

This module uses neither Django nor the database: a manifest's check reads
schedules before either is ready.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES = (
    "Mondays",
    "Tuesdays",
    "Wednesdays",
    "Thursdays",
    "Fridays",
    "Saturdays",
    "Sundays",
)
EVERY = re.compile(r"every ([1-9][0-9]?)([mh])")
AT = re.compile(rf"(?:daily|weekly ({'|'.join(DAYS)})) ([0-9]{{2}}):([0-9]{{2}})")
LONGEST = {"m": 59, "h": 23}
FORMS = "every 30m, every 4h, daily 07:00 or weekly mon 06:00"
MINUTE = timedelta(minutes=1)
DAY = timedelta(days=1)
# How many of an interval's times are named; of more only the first ones.
TIMES_NAMED = 6


class BadSchedule(ValueError):
    """Text in none of the forms; the message says which there are."""


class UnknownZone(LookupError):
    """A saved time zone this server doesn't know; the message says what to
    do about it."""


def zone(name: str) -> ZoneInfo:
    """The parish's saved time zone, or ``UnknownZone``. Nothing ever uses
    another one in its place: the times would be wrong."""
    try:
        return ZoneInfo(name)
    # An OSError is a name the system can't open, such as one that is too long.
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise UnknownZone(
            f"Sync doesn't know the saved time zone {name!r}. Choose the "
            "parish's time zone again in Settings."
        ) from None


@dataclass(frozen=True)
class Schedule:
    """A schedule that was read: an interval, or a time with or without a
    day of the week (0 is Monday)."""

    text: str
    every: timedelta | None = None
    at: time | None = None
    weekday: int | None = None

    def words(self) -> str:
        """What a page shows, such as "Every 4 hours"."""
        if self.every is not None:
            minutes = self.every // MINUTE
            count, unit = (
                (minutes // 60, "hour") if minutes >= 60 else (minutes, "minute")
            )
            return f"Every {unit}" if count == 1 else f"Every {count} {unit}s"
        day = "Every day" if self.weekday is None else DAY_NAMES[self.weekday]
        return f"{day} at {clock_words(self.at)}"

    def times_words(self) -> str:
        """When an interval's turns are on a usual day: each of them, or the
        first ones if there are many. Nothing of a schedule that names its
        time itself."""
        if self.every is None:
            return ""
        minutes = range(0, DAY // MINUTE, self.every // MINUTE)
        cut = len(minutes) > TIMES_NAMED
        clocks = [
            clock_words(time(*divmod(each, 60)))
            for each in (minutes[:3] if cut else minutes)
        ]
        if cut:
            return f"{', '.join(clocks)} and so on"
        first, last = clocks[:-1], clocks[-1]
        return f"{', '.join(first)} and {last}" if first else last

    def next_due(self, after: datetime, zone: ZoneInfo) -> datetime:
        """The first time due later than ``after``, in UTC."""
        # An earlier day's times are all past: even one the clocks skip moves
        # no later than the next day's start. The days never run out, as
        # every week has a time.
        day = day_of(after, zone)
        while True:
            for due in self._times(day, zone):
                if due > after:
                    return due
            day += DAY

    def last_due(self, until: datetime, zone: ZoneInfo) -> datetime:
        """The last time due at ``until`` or before it, in UTC."""
        day = day_of(until, zone)
        while True:
            times = [due for due in self._times(day, zone) if due <= until]
            if times:
                return times[-1]
            day -= DAY

    def _times(self, day: date, zone: ZoneInfo) -> Iterator[datetime]:
        """Each time due on the parish's ``day``, in order, in UTC."""
        if self.every is None:
            if self.weekday in (None, day.weekday()):
                yield instant(day, self.at, zone)
            return
        due, end = (instant(d, time(), zone) for d in (day, day + DAY))
        while due < end:
            yield due
            due += self.every


def day_of(moment: datetime, zone: ZoneInfo) -> date:
    """The parish's date at a moment."""
    if moment.tzinfo is None:
        raise ValueError("a time without a zone can't be compared")
    return moment.astimezone(zone).date()


def clock_words(clock: time) -> str:
    """A time of day as the pages show it, such as "7:05 AM"."""
    half = "AM" if clock.hour < 12 else "PM"
    return f"{clock.hour % 12 or 12}:{clock.minute:02} {half}"


def moment_words(moment: datetime, zone: ZoneInfo, now: datetime) -> str:
    """A coming time on the parish's clock, such as "tomorrow at 7:00 AM" or
    "Monday, January 4, at 7:00 AM"."""
    day = day_of(moment, zone)
    ahead = (day - day_of(now, zone)).days
    near = {0: "today", 1: "tomorrow"}.get(ahead)
    words = near or f"{day:%A}, {day:%B} {day.day},"
    return f"{words} at {clock_words(moment.astimezone(zone).time())}"


def instant(day: date, clock: time, zone: ZoneInfo) -> datetime:
    """When ``zone``'s clocks first show this time, in UTC, or the next
    minute they do show when they skip it."""
    local = datetime.combine(day, clock)
    while True:
        found = local.replace(tzinfo=zone).astimezone(UTC)
        # A skipped time comes back from UTC as another one.
        if found.astimezone(zone).replace(tzinfo=None) == local:
            return found
        local += MINUTE


def parse(text) -> Schedule:
    """Read a schedule's text; raise ``BadSchedule`` for anything else."""
    if isinstance(text, str):
        if match := EVERY.fullmatch(text):
            count, unit = int(match[1]), match[2]
            if count <= LONGEST[unit]:
                minutes = count * 60 if unit == "h" else count
                return Schedule(text, every=timedelta(minutes=minutes))
        elif match := AT.fullmatch(text):
            hour, minute = int(match[2]), int(match[3])
            if hour < 24 and minute < 60:
                weekday = DAYS.index(match[1]) if match[1] else None
                return Schedule(text, at=time(hour, minute), weekday=weekday)
    raise BadSchedule(f"{text!r} is not a schedule, such as {FORMS}")
