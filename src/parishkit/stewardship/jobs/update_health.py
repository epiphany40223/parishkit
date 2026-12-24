"""Alert Administrators when the server's updates go wrong (#3553).

Two incidents, read once a minute from the file the updater leaves
(``update_status``), by the general worker in the operational collector, which
runs each as a check of its own, so that an error in one undoes nothing of the
other:

- ``update_failed``: the server could not update this site. An update that
  failed, or that waits for a person, alerts at once. A check that was refused
  or undone alerts only when a later one, ``NEXT_DAY`` on, could not install
  either, so that one the next check makes good writes to nobody at night.
  An update stuck although nothing failed alerts at once, since the file
  says so only once it has lasted (*Proposed, #3628*): put off three nights
  in a row because the site was busy, or the busy check with no answer a
  day after the first (``update_status``'s "put_off" and "unanswered").
  A release that a person went back from is no failure, and alerts nobody
  (*Proposed, #3835*, ``update_status``'s ``RolledBack``); one whose update
  failed first still is one, told once as any other.
- ``update_checks_stopped``: no successful check for ``Updates.allowed``
  (counted from ``Updates.since``), which follows the updater's policy and is
  None with checks turned off (*Proposed, #3641*), or a report that cannot be
  used for a day.
  It is the only sign of a dead timer, since an updater that never runs
  reports nothing.

Where a trouble must last, its episode starts as a WARNING, which notifies
nobody and remembers when it was first seen. An alert somebody can act on is
repeated once a day while it lasts, that of a refused or undone check only once
a later check was too; a failed release, which only a newer one settles, is told
once, unless later checks are refused too. A server without the updater has no
file, and gets neither.

An update that leaves the site down is told by the server itself, with the
one-off ``update_notice`` (#3590). One told so is not told again here until it
would be repeated; one the server could not tell is told here as any other.
"""

from datetime import timedelta

from parishkit.stewardship import update_status
from parishkit.stewardship.campaigns.work_locks import require_work_order

from .operational_content import IncidentKind, IncidentLevel
from .operational_models import OperationalIncident
from .operational_policy import IncidentPolicy
from .operational_storage import record_observation, record_recovery
from .ownership import database_now
from .update_facts import SENDING, SENT
from .update_notice_models import LEASE, UpdateNotice

KINDS = (IncidentKind.UPDATE_FAILED, IncidentKind.UPDATE_CHECKS_STOPPED)
# How long a trouble that may pass by itself must last before it alerts.
PATIENCE = timedelta(days=1)
# A later check this long after counts as the next day's (``update_status``
# says why; Home's stuck updates wait for it too).
NEXT_DAY = update_status.NEXT_DAY
# The troubles of an update that cannot go in although nothing failed
# (#3628), which ``update_status`` gives only once they have lasted.
STUCK = frozenset({"put_off", "unanswered"})
# An observed WARNING escalates by itself after PATIENCE, and an open alert
# repeats once a day. Not the parish's own policy: its minutes are for faults
# that somebody must act on now.
POLICY = IncidentPolicy(
    suppression_seconds=int(PATIENCE.total_seconds()),
    escalation_seconds=int(PATIENCE.total_seconds()),
)
# A silent WARNING nobody observed for this long means the site itself was
# down: the day starts again, so that coming back alerts nobody at once.
AWAY = timedelta(hours=6)


def needs_update_observation():
    """Whether an episode of either kind is open and may need resolving."""
    return OperationalIncident.objects.filter(
        kind__in=KINDS, resolved_at__isnull=True
    ).exists()


def observe_update_failure():
    """Open, keep or end ``update_failed``."""
    _observe(IncidentKind.UPDATE_FAILED, _observe_failure)


def observe_update_checks():
    """Open, keep or end ``update_checks_stopped``."""
    _observe(IncidentKind.UPDATE_CHECKS_STOPPED, _observe_checks)


def _observe(kind, decide):
    """Let ``decide`` act on one reading of the file, under the work order.

    The incident stays as it is in two cases. A file of a newer updater's form
    says nothing this release understands. And after a clock that ran ahead was
    put right, the database refuses any change to an episode last seen at a
    time still to come; trying would only log an error every minute.
    """
    require_work_order()
    now = database_now()
    found, row = update_status.read(now), _open(kind)
    if found.state != "newer" and not (row and now < row.last_seen):
        decide(kind, found, now, row)


def _observe_failure(kind, found, now, row):
    """``update_failed``. A report that cannot be used is no evidence that a
    failure is over, and an update only put off ("deferred") is no failure,
    until it is stuck (``STUCK``, #3628): put off three nights in a row
    because the site was busy, or a day with no answer from the busy check."""
    told = row is not None and row.level == IncidentLevel.CRITICAL
    last = row.last_notice_at if told else None
    troubles = {trouble.kind: trouble for trouble in found.troubles}
    held, failure = "held" in troubles, troubles.get("failed")
    stuck = bool(STUCK & troubles.keys())
    by_server = None
    if held or failure:
        # The run that left this trouble wrote its mark and its update into
        # the file just before it told of itself, so its notice is the first
        # since. A later run's says nothing of whether this one was told.
        ends = [end for end in (failure and failure.at, found.updated) if end]
        state, at = _first_notice(max(ends, default=None))
        # Measured both ways: a time still to come is from a clock put right.
        if state == SENDING and abs(now - at) < LEASE:
            return
        if state == SENT:
            by_server, last = at, max(last or at, at)
    if held:
        if by_server is None or now - by_server >= PATIENCE:
            record_observation(kind, IncidentLevel.CRITICAL, policy=POLICY)
    elif failure:
        # Told once for each failure (HT-R-032): its mark can stay for weeks,
        # until a newer release, and nobody can do anything about it. A later
        # day's refusal is told beside it, since somebody can act on that,
        # and so is a stuck update, a day after the last notice. Not timed by
        # the last check, as a refusal is: a busy deferral after a failure
        # keeps the failed check as it was, so its time never moves; the
        # stuck trouble itself has already lasted.
        if (
            last is None
            or failure.at > last
            or ("stopped" in troubles and found.checked - last >= NEXT_DAY)
            or (stuck and now - last >= NEXT_DAY)
        ):
            record_observation(kind, IncidentLevel.CRITICAL, policy=POLICY)
    elif stuck:
        # Already lasted (three nights, or a day of no answer): at once, then
        # once a day while it lasts. Home names which.
        record_observation(kind, IncidentLevel.CRITICAL, policy=POLICY)
    elif "stopped" in troubles:
        since = row and (row.last_notice_at if told else row.first_seen)
        if row is None:
            record_observation(kind, IncidentLevel.WARNING, policy=POLICY)
        # Not observed until then: that alone would escalate it after a day,
        # whether or not the server had looked again. Nor is it repeated
        # before then, a week with that cadence: it may be put right by now.
        elif found.checked - since >= NEXT_DAY:
            record_observation(kind, IncidentLevel.CRITICAL, policy=POLICY)
    elif found.state != "unreadable":
        record_recovery(kind)


def _observe_checks(kind, found, now, row):
    """``update_checks_stopped``. The WARNING opens PATIENCE before the time
    ``allowed`` is over, so the alert comes when it is, or a day after the site
    itself came back. It counts from ``since``, as Home's "stale" line does,
    not from the last check, which may be a refusal, one every quarter of an
    hour. With checks turned off (``allowed`` is None) nothing is late, and an
    open alert ends."""
    late = found.state == "unreadable" or (
        found.state == "known"
        and found.allowed is not None
        and now - found.since >= found.allowed - PATIENCE
    )
    away = row and row.level == IncidentLevel.WARNING and now - row.last_seen > AWAY
    if away or not late:
        record_recovery(kind)
    if late:
        record_observation(kind, IncidentLevel.WARNING, policy=POLICY)


def _first_notice(since):
    """The state, and its time, of the first notice the server itself sent of
    a run (``update_notice``) since ``since``, or ever; two Nones without one."""
    notices = UpdateNotice.objects.order_by("created_at")
    if since is not None:
        notices = notices.filter(created_at__gte=since)
    return notices.values_list("state", "state_at").first() or (None, None)


def _open(kind):
    """The open episode of ``kind``, or None."""
    return OperationalIncident.objects.filter(
        kind=kind, resolved_at__isnull=True
    ).first()
