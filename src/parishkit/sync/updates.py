"""What the server's updater says of updates, in the file that it writes for Sync.

The updater runs on the server, outside the image. At the end of each run it writes
``update-status.json`` whole, and Sync's unit mounts its directory read-only
(``SYNC_UPDATE_STATUS``). It may be newer than this release, so what this reads is
little: a file that is missing, damaged or of another ``format`` says nothing, and
neither does a field that is not in its form. One that is there and can't be used is
logged, once for as long as that stays so.
"""

import json
import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from django.conf import settings

from parishkit.sync.version import VERSION

LOGGER = logging.getLogger(__name__)
FORMAT = 1
# As much as is read: what is cut off there is damaged too.
LARGEST = 64 * 1024
RELEASE = re.compile(r"sync-v((?:0|[1-9]\d{0,5})(?:\.(?:0|[1-9]\d{0,5})){2})", re.ASCII)
# The outcome of a release that ran, and that a person went back from: no failure
# (HT-R-032). Any other one is a failure, a word that is not known here too.
WENT_BACK = "rolled back from"

# What was logged last of this file, as every look at the Dashboard reads it.
_logged = ""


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
    global _logged
    held, failed, why = False, ("", None), ""
    try:
        found = _read()
        held = found.get("held_for_person") is True
        failed = _failed(found.get("failed"))
    except OSError as error:
        why = error.strerror or type(error).__name__
    except (ValueError, RecursionError):
        why = "it is damaged, or of a form that this release doesn't know"
    if why and why != _logged:
        LOGGER.warning("What the server says of updates can't be read: %s", why)
    _logged = why
    return Status(held, *failed)


def _failed(mark) -> tuple[str, datetime | None]:
    """The release that the updater marked as failed, with when, if that is newer than
    this one. ``ValueError`` if the mark can't be read."""
    if mark is None:
        return "", None
    if not isinstance(mark, dict):
        raise ValueError("no mark")
    named = RELEASE.fullmatch(str(mark.get("release")))
    at = datetime.strptime(str(mark.get("time")), "%Y-%m-%dT%H:%M:%SZ")
    if not named:
        raise ValueError("no release")
    if mark.get("outcome") == WENT_BACK or numbers(named[1]) <= numbers(VERSION):
        return "", None
    return named[1], at.replace(tzinfo=UTC)


def _read() -> dict:
    """The file's fields, or none if it is not there."""
    path = settings.SYNC_UPDATE_STATUS
    if path is None:
        return {}
    try:
        with path.open("rb") as file:
            found = json.loads(file.read(LARGEST))
    except FileNotFoundError:
        return {}
    if not isinstance(found, dict) or found.get("format") != FORMAT:
        raise ValueError("another form")
    return found
