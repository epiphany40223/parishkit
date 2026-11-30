"""Changes to the core settings, shared by the setup wizard and Settings.

The parish time zone is chosen from one list (``zone_groups``) that both
pages offer and ``set_timezone`` accepts: one rule for the browser and the
server (UI-R-015).
"""

import functools
import zoneinfo

from django.db import transaction

from parishkit.sync import audit

from .models import CoreSettings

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
