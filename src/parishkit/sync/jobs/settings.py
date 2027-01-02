"""What an administrator sets for one job (jobs spec, Scheduling; #2214 task 11):
whether it is on, when it runs, and how long it may take.

Each value is stored only if it differs from the module's own, so that a later
version of the module can bring a better one (``models.JobSetting``).
"""

import re
from dataclasses import dataclass

from django.db import transaction

from parishkit.sync import audit, inplace
from parishkit.sync.modules.manifest import MAX_TIMEOUT, Job
from parishkit.sync.modules.storage import Refused

from . import catalog, schedule
from .graph import JobKey
from .models import JobSetting

MINUTE = 60
CLOCK = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])(?::00)?")
# The four choices, as the form sends them, with what each shows until it is
# chosen for the first time.
MINUTES, HOURS, DAILY, WEEKLY = "minutes", "hours", "daily", "weekly"
FRESH = {
    "minutes": "30",
    "hours": "4",
    "daily_at": "07:00",
    "day": "mon",
    "weekly_at": "07:00",
}
UNITS = {MINUTES: "m", HOURS: "h"}
LIMITS = ("timeout", "stall_timeout")


@dataclass(frozen=True)
class Values:
    """One job's settings. ``schedule`` is the stored form's text, or None for
    a job that makes a dataset; the limits are in seconds."""

    on: bool
    schedule: str | None
    timeout: int
    stall_timeout: int


class OutOfDate(Refused):
    """The job's settings have changed since the page was shown: someone else
    saved some, or an update brought other ones."""


def own(job: Job) -> Values:
    """The values that the job's module brings."""
    return Values(True, job.schedule, job.timeout, job.stall_timeout)


def saved(key: JobKey) -> Values:
    """The values in force for a job, whether or not its module is on."""
    setting = JobSetting.objects.filter(module=key.module, job=key.job).first()
    entry = catalog.in_force(catalog.declared(*key), setting, True)
    when = entry.schedule.text if entry.schedule else None
    return Values(entry.on, when, entry.timeout, entry.stall_timeout)


def unusable(key: JobKey) -> str:
    """A stored schedule that isn't in force, since an update left one that this
    version can't read, or a job that no longer has any. Else nothing."""
    stored = JobSetting.objects.filter(module=key.module, job=key.job)
    text = stored.values_list("schedule", flat=True).first() or ""
    if text and catalog.declared(*key).schedule is not None:
        try:
            schedule.parse(text)
        except schedule.BadSchedule:
            return text
        return ""
    return text


def version(values: Values) -> str:
    """What a form carries of the values that it showed as saved."""
    return inplace.fingerprint(
        [values.on, values.schedule, values.timeout, values.stall_timeout]
    )


# ---- The form --------------------------------------------------------------------


def in_minutes(seconds: int) -> str:
    """A limit as its field shows it. A module's own can be no whole minute."""
    return f"{seconds / MINUTE:g}"


def minutes_words(seconds: int) -> str:
    """A limit in words."""
    text = in_minutes(seconds)
    return f"{text} minute{'' if text == '1' else 's'}"


def words(values: Values) -> dict[str, str]:
    """The values as a page says them, for the audit record."""
    when = values.schedule
    return {
        "on": "on" if values.on else "off",
        "schedule": "" if when is None else schedule.parse(when).words(),
        "timeout": minutes_words(values.timeout),
        "stall_timeout": minutes_words(values.stall_timeout),
    }


def fields(values: Values) -> dict[str, str]:
    """The form's fields for these values. The choices that aren't the
    schedule's own have something to start from."""
    found = {
        "on": "on" if values.on else "off",
        "timeout": in_minutes(values.timeout),
        "stall_timeout": in_minutes(values.stall_timeout),
    }
    if values.schedule is None:
        return found
    when = schedule.parse(values.schedule)
    if when.every is not None:
        number, unit = values.schedule.removeprefix("every ")[:-1], values.schedule[-1]
        kind = MINUTES if unit == "m" else HOURS
        mine = {kind: number}
    else:
        clock = f"{when.at:%H:%M}"
        kind = DAILY if when.weekday is None else WEEKLY
        mine = {f"{kind}_at": clock}
        if when.weekday is not None:
            mine["day"] = schedule.DAYS[when.weekday]
    return FRESH | found | {"kind": kind} | mine


def read(posted, job: Job, before: Values) -> tuple[Values | None, dict[str, str]]:
    """The values that a form asks for, or what is wrong with its fields. A
    limit that shows what was saved ``before``, or the module's own, is taken to
    the second."""
    errors: dict[str, str] = {}
    on = posted.get("on")
    if on not in ("on", "off"):
        errors["on"] = "Choose On or Off."
    when = None
    if job.schedule is not None:
        when = read_schedule(posted, errors)
    limits = {}
    for name in LIMITS:
        text = posted.get(name, "").strip()
        known = (getattr(values, name) for values in (before, own(job)))
        found = next((each for each in known if text == in_minutes(each)), None)
        if found is None:
            whole = number(text, MAX_TIMEOUT // MINUTE)
            found = whole and whole * MINUTE
        if found is None:
            most = MAX_TIMEOUT // MINUTE
            errors[name] = f"Enter a whole number of minutes from 1 to {most:,}."
        limits[name] = found
    total, stall = limits["timeout"], limits["stall_timeout"]
    if total and stall and stall > total:
        errors["stall_timeout"] = (
            f"Enter at most {in_minutes(total)}, the longest it may take."
        )
    if errors:
        return None, errors
    return Values(on == "on", when, total, stall), {}


def read_schedule(posted, errors: dict[str, str]) -> str | None:
    """The schedule that the chosen line of the form says. Only that line's
    fields count, so what stands in another is never refused."""
    kind = posted.get("kind", "")
    if kind in UNITS:
        unit = UNITS[kind]
        most = schedule.LONGEST[unit]
        if count := number(posted.get(kind, "").strip(), most):
            return f"every {count}{unit}"
        errors[kind] = f"Enter a whole number of {kind} from 1 to {most}."
        return None
    if kind not in (DAILY, WEEKLY):
        errors["kind"] = "Choose when it runs."
        return None
    day = posted.get("day", "")
    if kind == WEEKLY and day not in schedule.DAYS:
        errors["day"] = "Choose a day."
    clock = CLOCK.fullmatch(posted.get(f"{kind}_at", "").strip())
    if clock is None:
        errors[f"{kind}_at"] = "Enter a time."
    if errors:
        return None
    at = f"{clock[1]}:{clock[2]}"
    return f"daily {at}" if kind == DAILY else f"weekly {day} {at}"


def number(text: str, most: int) -> int | None:
    """A whole number from 1 to ``most``, or None."""
    if not (text.isascii() and text.isdigit() and len(text) <= 6):
        return None
    return int(text) if 1 <= int(text) <= most else None


# ---- Saving ----------------------------------------------------------------------


def save(key: JobKey, values: Values, shown: str, actor: str) -> bool:
    """Save a job's settings for a person, with the audit record of what
    changed, and say whether anything did. ``shown`` is the ``version`` that
    the page was made from."""
    with transaction.atomic():
        before = saved(key)
        if version(before) != shown:
            raise OutOfDate(
                "stale",
                "Nothing was saved: this job's settings have changed since you "
                "opened the page.",
            )
        was, now = words(before), words(values)
        changed = {
            name: {"from": was[name], "to": now[name]}
            for name in was
            if getattr(before, name) != getattr(values, name)
        }
        # Any save takes away a schedule that an update left and that can't be
        # used. Nothing else tells what it was.
        if old := unusable(key):
            changed["removed_schedule"] = old
        store(key, values, before)
        if changed:
            audit.record(
                "job.settings",
                actor=actor,
                target=f"{key.module} {key.job}",
                module=key.module,
                details=changed,
            )
    return bool(changed)


def store(key: JobKey, values: Values, before: Values) -> None:
    """Keep what differs from the module's own values, or nothing at all.

    A limit that wasn't changed from ``before`` stays as it is stored, if it
    still gives the same: one may be in force only because the other, or an
    update, holds it lower (``catalog.in_force``), and a save of something else
    must not make that last.
    """
    job = catalog.declared(*key)
    default = own(job)
    found = JobSetting.objects.filter(module=key.module, job=key.job).first()
    setting = found or JobSetting(module=key.module, job=key.job)
    setting.enabled = None if values.on == default.on else values.on
    setting.schedule = "" if values.schedule == default.schedule else values.schedule

    def limits(names: tuple[str, ...]) -> None:
        """Set these as the values have them."""
        for name in names:
            value = getattr(values, name)
            setattr(setting, name, None if value == getattr(default, name) else value)

    limits(tuple(n for n in LIMITS if getattr(values, n) != getattr(before, n)))
    now = catalog.in_force(job, setting, True)
    if any(getattr(now, name) != getattr(values, name) for name in LIMITS):
        limits(LIMITS)
    for name in LIMITS:
        if getattr(setting, name) == getattr(default, name):
            setattr(setting, name, None)
    kept = (setting.enabled, setting.schedule, setting.timeout, setting.stall_timeout)
    if any(each not in (None, "") for each in kept):
        setting.clean_fields()  # the database holds the limits to each other
        setting.save()
    elif found:
        found.delete()
