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


@dataclass(frozen=True)
class Values:
    """One job's settings. ``schedule`` is the stored form's text, or None for
    a job that makes a dataset; the limits are in seconds."""

    on: bool
    schedule: str | None
    timeout: int
    stall_timeout: int


class OutOfDate(Refused):
    """Someone else has changed the job's settings since the page was shown."""


def own(job: Job) -> Values:
    """The values that the job's module brings."""
    return Values(True, job.schedule, job.timeout, job.stall_timeout)


def saved(key: JobKey) -> Values:
    """The values in force for a job, whether or not its module is on."""
    setting = JobSetting.objects.filter(module=key.module, job=key.job).first()
    entry = catalog.in_force(catalog.declared(*key), setting, True)
    when = entry.schedule.text if entry.schedule else None
    return Values(entry.on, when, entry.timeout, entry.stall_timeout)


def version(values: Values) -> str:
    """What a form carries of the values that it showed as saved."""
    return inplace.fingerprint(
        [values.on, values.schedule, values.timeout, values.stall_timeout]
    )


# ---- The form --------------------------------------------------------------------


def in_minutes(seconds: int) -> str:
    """A limit as its field shows it. A module's own can be no whole minute."""
    return f"{seconds / MINUTE:g}"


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
    limit that shows what was saved ``before`` is kept to the second."""
    errors: dict[str, str] = {}
    when = None
    if job.schedule is not None:
        when = read_schedule(posted, errors)
    limits = {}
    for name in ("timeout", "stall_timeout"):
        text = posted.get(name, "").strip()
        kept = getattr(before, name)
        found = kept if text == in_minutes(kept) else None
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
    return Values(posted.get("on") != "off", when, total, stall), {}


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
                "Nothing was saved: someone else has changed this job since you "
                "opened the page.",
            )
        # Also a stored value that an update left and that can't be used, which
        # the page doesn't show: it goes with the next save of anything.
        store(key, values, own(catalog.declared(*key)))
        changed = {
            name: {"from": getattr(before, name), "to": getattr(values, name)}
            for name in ("on", "schedule", "timeout", "stall_timeout")
            if getattr(before, name) != getattr(values, name)
        }
        if changed:
            audit.record(
                "job.settings",
                actor=actor,
                target=f"{key.module} {key.job}",
                module=key.module,
                details=changed,
            )
    return bool(changed)


def store(key: JobKey, values: Values, default: Values) -> None:
    """Keep what differs from the module's own values, or nothing at all."""
    mine = {
        "enabled": None if values.on == default.on else values.on,
        "schedule": "" if values.schedule == default.schedule else values.schedule,
        "timeout": None if values.timeout == default.timeout else values.timeout,
        "stall_timeout": None
        if values.stall_timeout == default.stall_timeout
        else values.stall_timeout,
    }
    found = JobSetting.objects.filter(module=key.module, job=key.job).first()
    if not any(each not in (None, "") for each in mine.values()):
        if found:
            found.delete()
        return
    setting = found or JobSetting(module=key.module, job=key.job)
    for name, value in mine.items():
        setattr(setting, name, value)
    setting.full_clean()
    setting.save()
