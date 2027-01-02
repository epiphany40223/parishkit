"""Log storage alerts: what retention found wrong, and telling people once.

Each retention pass measures the database and the disk and hands its
findings to ``update``, which keeps them in the one ``LogHealth`` row:

* ``non_log``: data other than logs takes more than a quarter of the size
  cap, so log retention cannot make room by deleting logs;
* ``over_cap``: the database is still over its cap after a full pass;
* ``low_disk``: the data directory's disk has less free space than
  ``retention.low_disk_threshold``: 10% of its size, but at least 1 GB and
  at most 5 GB.

A finding notifies the administrators once, when it starts; it clears when
a pass no longer finds it, and notifies again if it comes back.
``alerts()`` gives the standing findings in plain language for the
Dashboard; ``warning()`` only says whether there are any, for ``/health``,
which must never say which.
"""

import logging
from dataclasses import dataclass
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from parishkit.sync import notify

LOGGER = logging.getLogger(__name__)
NON_LOG = "non_log"
OVER_CAP = "over_cap"
LOW_DISK = "low_disk"
SUBJECT = "Sync log storage needs attention"


@dataclass(frozen=True)
class Alert:
    """One standing finding: its stable ``code`` and what to tell people."""

    code: str
    text: str


def size_text(size: float) -> str:
    """``size`` bytes in words people read: ``"350 MB"``, ``"1.2 GB"``."""
    for unit in ("bytes", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def text(code: str, values: dict) -> str:
    """The plain-language sentence for the finding ``code`` with ``values``."""
    size = {key: size_text(value) for key, value in values.items() if key != "since"}
    if code == NON_LOG:
        return (
            f"Data other than logs (settings, credentials, audit records and "
            f"module data) takes up {size['non_log']}, more than a quarter of "
            f"the {size['cap']} log size cap, so little room is left for logs. "
            "Raise the size cap in Settings, under Logs."
        )
    if code == OVER_CAP:
        return (
            f"Sync's database is {size['size']}, still over its {size['cap']} "
            "size cap after log retention ran. Raise the size cap in Settings, "
            "under Logs."
        )
    return (
        f"The disk that holds Sync's data has only {size['free']} free, less "
        f"than {size['threshold']}. Free some space or enlarge the disk: Sync "
        "stops working when it is full."
    )


def update(found: dict[str, dict], unknown=(), *, using: str = "default") -> None:
    """Store this pass's findings; notify those that start, log those that clear.

    ``found`` maps each finding's code to its numbers. A code in
    ``unknown`` was not checked this time (a pass stopped at its limit
    cannot say whether it would have got under the cap), so it keeps its
    earlier state. The row is written in one short transaction, and the
    notifications are sent after it commits.
    """
    from .models import LogHealth

    now = timezone.now()
    with transaction.atomic(using=using):
        row = LogHealth.objects.using(using).filter(pk=1).first()
        old = row.findings if row else {}
        new = {
            code: {**values, "since": old.get(code, {}).get("since", now.isoformat())}
            for code, values in found.items()
        }
        new.update({code: old[code] for code in unknown if code in old})
        LogHealth.objects.using(using).update_or_create(
            pk=1, defaults={"findings": new, "checked_at": now}
        )
    for code in sorted(new.keys() - old.keys()):
        notify.send(logging.WARNING, SUBJECT, text(code, new[code]))
    for code in sorted(old.keys() - new.keys()):
        LOGGER.info("Log storage alert resolved: %s", code)


def _findings(using: str) -> dict:
    """The standing findings, read only (no row yet: none)."""
    from .models import LogHealth

    row = LogHealth.objects.using(using).filter(pk=1).values("findings").first()
    return row["findings"] if row else {}


def alerts(*, using: str = "default") -> list[Alert]:
    """The standing log storage findings, for the Dashboard."""
    return [
        Alert(code, text(code, values)) for code, values in _findings(using).items()
    ]


def checked(*, using: str = "default") -> datetime | None:
    """When a retention pass last measured, if one has."""
    from .models import LogHealth

    rows = LogHealth.objects.using(using).filter(pk=1)
    return rows.values_list("checked_at", flat=True).first()


def warning(*, using: str = "default") -> bool:
    """Whether any finding stands (``/health`` says only this)."""
    return bool(_findings(using))
