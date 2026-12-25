"""Alert Administrators when the server's disk is low, and when it no longer is
(#3768).

The operational collector, in the general worker, reads the disk once a minute
(``disk_space``), through the two folders it mounts as web does, and judges it
by the limits System health uses. It reads before it takes the work order, so
a disk that is slow or hangs holds up no email and no Submit.

One incident, ``disk_low``, stands for both states:

- **Low** opens it as a WARNING, which notifies nobody, and alerts once it has
  lasted ``PATIENCE``: an update or a backup needs room for a few minutes.
- **Nearly full** alerts at once.
- It ends once the disk has ``CLEAR_BY`` more than the limit, or has stayed
  above the limit for ``STEADY``, so that space moving about the limit sends
  no string of alerts. A WARNING nobody was told of ends at the limit.

A disk that could not be read is no evidence: it opens, repeats and ends
nothing.
"""

from datetime import timedelta

from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.disk_space import GB, NEARLY_FULL, disk_state

from .backup_models import BackupRun
from .operational_content import IncidentKind, IncidentLevel
from .operational_models import OperationalIncident
from .operational_policy import IncidentPolicy
from .operational_storage import record_observation, record_recovery
from .ownership import database_now

# How long a low disk must last before it alerts.
PATIENCE = timedelta(hours=1)
# How far above the limit the free space ends an alert at once, and how long
# above it at all ends one that never gets that far.
CLEAR_BY = 2 * GB
STEADY = timedelta(days=1)
# An open alert repeats once a day, whatever the parish's own policy: its
# minutes are for faults that somebody must act on now.
POLICY = IncidentPolicy(
    suppression_seconds=int(timedelta(days=1).total_seconds()),
    escalation_seconds=int(PATIENCE.total_seconds()),
)


def _open():
    """The open episode, as a query."""
    return OperationalIncident.objects.filter(
        kind=IncidentKind.DISK_LOW, resolved_at__isnull=True
    )


def needs_disk_observation():
    """Whether an episode is open and may need resolving.

    The scheduler asks, whose login may read only the columns this names.
    """
    return _open().exists()


def _backup_bytes():
    """The newest backup's size, which an update needs room for, or None."""
    newest = (
        BackupRun.objects.order_by("-completed_at", "-id")
        .values_list("database_bytes", "files_bytes")
        .first()
    )
    return None if newest is None else sum(newest)


def observe_disk(total, free):
    """Open, keep or end ``disk_low`` by one reading, in bytes or both None.

    An episode last seen at a time still to come, after a clock that ran ahead
    was put right, stays as it is: the database refuses any change to it.
    """
    require_work_order()
    if free is None:
        return
    now, row, backup = database_now(), _open().first(), _backup_bytes()
    if row is not None and now < row.last_seen:
        return
    state = disk_state(total, free, backup)
    if state is not None:
        record_observation(
            IncidentKind.DISK_LOW,
            IncidentLevel.CRITICAL if state == NEARLY_FULL else IncidentLevel.WARNING,
            policy=POLICY,
        )
    elif row is not None and (
        row.level == IncidentLevel.WARNING
        or disk_state(total, free - CLEAR_BY, backup) is None
        or now - row.last_seen >= STEADY
    ):
        record_recovery(IncidentKind.DISK_LOW)
