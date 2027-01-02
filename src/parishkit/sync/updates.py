"""What the server's updater says of updates, in the file that it writes for Sync.

The updater runs on the server, outside the image. At the end of each run it writes
``update-status.json`` whole, and Sync's unit mounts its directory read-only
(``SYNC_UPDATE_STATUS``). It may be newer than this release, so what this reads is
little: a file that is missing, damaged or of another ``format`` says nothing, and
neither does a field that is not in its form.
"""

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from django.conf import settings

from parishkit.sync.version import VERSION

FORMAT = 1
# As much as is read: what is cut off there is damaged too.
LARGEST = 64 * 1024
RELEASE = re.compile(r"sync-v((?:0|[1-9]\d{0,5})(?:\.(?:0|[1-9]\d{0,5})){2})")


@dataclass(frozen=True)
class Status:
    """What matters of it: whether a change waits for a person (``held``), and the
    release that could not be installed, if it is newer than this one, with when."""

    held: bool = False
    failed: str = ""
    at: datetime | None = None


def numbers(version: str) -> list[int]:
    """A version to compare by."""
    return [int(each) for each in version.split(".")]


def status() -> Status:
    """What the file says now."""
    found = _read()
    held = found.get("held_for_person") is True
    mark = found.get("failed")
    mark = mark if isinstance(mark, dict) else {}
    named = RELEASE.fullmatch(str(mark.get("release")))
    try:
        at = datetime.strptime(str(mark.get("time")), "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return Status(held)
    if not named or numbers(named[1]) <= numbers(VERSION):
        return Status(held)
    return Status(held, named[1], at.replace(tzinfo=UTC))


def _read() -> dict:
    """The file's fields, or none."""
    path = settings.SYNC_UPDATE_STATUS
    if path is None:
        return {}
    try:
        with path.open("rb") as file:
            found = json.loads(file.read(LARGEST))
    except (OSError, ValueError, RecursionError):
        return {}
    known = isinstance(found, dict) and found.get("format") == FORMAT
    return found if known else {}
