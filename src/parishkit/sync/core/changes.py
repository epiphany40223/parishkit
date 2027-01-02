"""Changes to the core settings, shared by the setup wizard and Settings.

The parish time zone is chosen from one list (``zone_groups``) that both
pages offer and ``set_timezone`` accepts: one rule for the browser and the
server (UI-R-015). Limits that are numbers (``set_numbers``, Settings only)
are checked by the model's own validators.
"""

import functools
import zoneinfo

from django.core.exceptions import ValidationError
from django.db import transaction

from parishkit.sync import audit

from .models import (
    DRAIN_FLOOR_MINUTES,
    LOG_SIZE_CAP_FLOOR_BYTES,
    MAX_AGE_DAYS,
    MAX_CONCURRENT_RUNS,
    MAX_DRAIN_MINUTES,
    MAX_MAIL_SENDER_NAME,
    MIB,
    CoreSettings,
)

# The time zones offered first, with names a parish office recognises; the
# rest of the IANA database follows.
COMMON_ZONES = (
    ("America/New_York", "Eastern (New York)"),
    ("America/Chicago", "Central (Chicago)"),
    ("America/Denver", "Mountain (Denver)"),
    ("America/Phoenix", "Mountain, no daylight saving (Phoenix)"),
    ("America/Los_Angeles", "Pacific (Los Angeles)"),
    ("America/Anchorage", "Alaska (Anchorage)"),
    ("Pacific/Honolulu", "Hawaii (Honolulu)"),
    ("America/Puerto_Rico", "Atlantic (Puerto Rico)"),
)


@functools.cache
def other_zones() -> tuple[tuple[str, str], ...]:
    """Every other place-named IANA zone, sorted, plus UTC.

    Legacy aliases (``US/Eastern``, ``EST5EDT``, ``Etc/GMT+5``) are left
    out: each has a place-named equivalent, and the list is long enough.
    Cached: the database is read from disk and does not change while Sync
    runs.
    """
    common = {name for name, _ in COMMON_ZONES}
    names = sorted(
        name
        for name in zoneinfo.available_timezones()
        if "/" in name
        and name not in common
        and not name.startswith(("Etc/", "SystemV/", "US/"))
    )
    return tuple(
        [(name, name.replace("_", " ")) for name in names]
        + [("UTC", "Coordinated Universal Time (UTC)")]
    )


def zone_groups() -> list[tuple[str, list[tuple[str, str]]]]:
    """The time zone select's option groups: (label, [(value, text)])."""
    return [("United States", list(COMMON_ZONES)), ("Other", other_zones())]


def zone_label(name: str) -> str:
    """The words the select shows for zone ``name``."""
    for _, zones in zone_groups():
        for value, text in zones:
            if value == name:
                return text
    return name


def saved_timezone() -> str:
    """The parish time zone as saved (empty if never saved)."""
    return CoreSettings.load().timezone


def set_timezone(name: str, *, actor: str) -> dict:
    """Save the parish time zone, one of ``zone_groups``' zones.

    Refused under ``timezone``; saved with its audit record.
    """
    name = name.strip()
    if name not in {value for _, zones in zone_groups() for value, _ in zones}:
        return {"timezone": "Choose the parish's time zone from the list."}
    with transaction.atomic():
        settings = CoreSettings.load()
        settings.timezone = name
        settings.save()
        audit.record("settings.set", actor=actor, details={"timezone": name})
    return {}


def set_organization(number: int, name: str, *, actor: str) -> None:
    """Save which ParishSoft organization is the parish's, with its audit
    record. The caller has seen that ParishSoft named it."""
    values = {"parishsoft_organization_id": number, "parishsoft_organization": name}
    with transaction.atomic():
        settings = CoreSettings.load()
        for field, value in values.items():
            setattr(settings, field, value)
        settings.save(update_fields=list(values))
        audit.record("settings.set", actor=actor, details=values)


def note_parishsoft_check(found: dict[int, str], key: str, *, actor: str) -> bool:
    """Keep that ParishSoft answered for the key with the mark ``key``, with
    what it opens. If the parish's organization has another name there now, it
    is taken over, with its audit record: the number says that it is the same.
    Returns whether it was."""
    with transaction.atomic():
        settings = CoreSettings.load()
        settings.parishsoft_checked_key = key
        settings.save(update_fields=["parishsoft_checked_key"])
        number = settings.parishsoft_organization_id
        name = found.get(number)
        if name is None or name == settings.parishsoft_organization:
            return False
        set_organization(number, name, actor=actor)
        return True


def saved_mail_sender() -> str:
    """The name that Sync's email is sent under, as saved."""
    return CoreSettings.load().mail_sender_name


def set_mail_sender(name: str, *, actor: str) -> dict:
    """Save the name that Sync's email is sent under.

    Refused under ``mail_sender_name``; saved with its audit record, but for
    the name that is saved already. An address in it, or the signs around
    one, would look like another sender.
    """
    name = " ".join(name.split())
    if not name:
        return {"mail_sender_name": "Enter a name, such as your parish's."}
    if len(name) > MAX_MAIL_SENDER_NAME:
        return {"mail_sender_name": f"Enter at most {MAX_MAIL_SENDER_NAME} characters."}
    if not name.isprintable():
        return {
            "mail_sender_name": "This name has an invisible character in it. Type it "
            "instead of pasting it."
        }
    if set(name) & set("<>@"):
        return {"mail_sender_name": "Enter a name without an address, < or >."}
    if "=?" in name:  # a mail program would decode it (``parishkit.email.gmail_api``)
        return {"mail_sender_name": "Enter a name without =?."}
    with transaction.atomic():
        settings = CoreSettings.load()
        if settings.mail_sender_name != name:
            settings.mail_sender_name = name
            settings.save(update_fields=["mail_sender_name"])
            audit.record(
                "settings.set", actor=actor, details={"mail_sender_name": name}
            )
    return {}


# Log retention's fields as Settings posts them, each with the model field
# it sets, the unit it is typed in (the size cap in megabytes) and the
# words for a value the model refuses (logging spec, Retention).
AGE_REFUSED = f"Enter a whole number of days from 1 to {MAX_AGE_DAYS:,}."
RETENTION = {
    "log_max_age_days": ("log_max_age_days", 1, AGE_REFUSED),
    "log_size_cap_mb": (
        "log_size_cap_bytes",
        MIB,
        "Enter a whole number of megabytes, at least "
        f"{LOG_SIZE_CAP_FLOOR_BYTES // MIB}.",
    ),
    "audit_max_age_days": ("audit_max_age_days", 1, AGE_REFUSED),
}


# The same for the limit of an update's wait for the jobs that run.
JOBS = {
    "concurrent_runs": (
        "concurrent_runs",
        1,
        f"Choose how many, from 1 to {MAX_CONCURRENT_RUNS}.",
    ),
    "drain_limit_minutes": (
        "drain_limit_minutes",
        1,
        "Enter a whole number of minutes from "
        f"{DRAIN_FLOOR_MINUTES} to {MAX_DRAIN_MINUTES}.",
    ),
}


def saved_numbers(table: dict) -> dict[str, int]:
    """The limits of one such table as saved, by the names Settings posts."""
    settings = CoreSettings.load()
    return {
        name: getattr(settings, field) // unit
        for name, (field, unit, _) in table.items()
    }


def typed_number(posted, name: str) -> int | None:
    """The whole number posted under ``name``, commas allowed, or None."""
    text = str(posted.get(name, "")).strip().replace(",", "")
    # Twelve digits of megabytes still fit the column; longer is nonsense.
    good = text.isascii() and text.isdigit() and len(text) <= 12
    return int(text) if good else None


def set_numbers(table: dict, posted, *, actor: str) -> dict:
    """Save the limits of one such table from ``posted`` (Settings' names).

    Each is a whole number (commas allowed), in the unit it is typed in. The
    model's validators decide what is allowed, and each refusal is put in
    words under the posted name. Nothing is saved unless all of them are
    good; the ``settings.set`` audit record holds the changed values only
    (none changed: no record).
    """
    errors: dict[str, str] = {}
    values: dict[str, int] = {}
    for name, (field, unit, refused) in table.items():
        number = typed_number(posted, name)
        if number is None:
            errors[name] = refused
        else:
            values[field] = number * unit
    names = {field: name for name, (field, _, _) in table.items()}
    with transaction.atomic():
        settings = CoreSettings.load()
        before = {field: getattr(settings, field) for field in values}
        for field, value in values.items():
            setattr(settings, field, value)
        others = [f.name for f in CoreSettings._meta.fields if f.name not in values]
        try:
            settings.full_clean(exclude=others)
        except ValidationError as error:
            for field in error.message_dict:
                if field in names:
                    errors[names[field]] = table[names[field]][2]
        if errors:
            return errors
        changed = {f: v for f, v in values.items() if before[f] != v}
        if changed:
            settings.save(update_fields=list(changed))
            audit.record("settings.set", actor=actor, details=changed)
    return {}
