"""Keep the server's update runs in System logs (*Proposed, #3214*; the
background-processing spec, "Update runs in System logs").

The updater cannot write the database, so the operational collector reads its
status file once a minute (``update_status.runs``), beside the two alerts, and
records what is new. The file holds only the latest run and is not trusted:

- **Once.** A record's subject is made from the run's own time and version, and
  the collector holds the work order, so no second process, restart or retry
  records a run again. After a restore the run is missing from the database, so
  it is recorded again, once.
- **Never a flood.** Checks that stop, night after night, get one record in
  ``NEXT_DAY``, and a site held for a person one until a check works again or
  something else happens. No file, whatever it says, gets more than ``MOST`` in a
  day, and the process log says when that is reached; a run still there when the
  day is over is recorded then.
"""

import logging
from datetime import timedelta
from uuid import UUID, uuid5

from parishkit.logging import log_extra
from parishkit.stewardship import update_status
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.audit.schemas import Action, ActorKind
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.observability import FailureKind

from .ownership import database_now

LOG = logging.getLogger(__name__)
NAMESPACE = UUID("5d0f5f0e-6c8e-4d0c-9a53-2f3c1f2f3214")
ACTIONS = {
    "installed": Action.SERVER_UPDATE_INSTALLED,
    "rolled_back": Action.SERVER_UPDATE_ROLLED_BACK,
    "unsettled": Action.SERVER_UPDATE_UNSETTLED,
    "failed": Action.SERVER_UPDATE_FAILED,
    "stopped": Action.SERVER_UPDATE_STOPPED,
    "went_back": Action.SERVER_UPDATE_WENT_BACK,
}
# The most records in a day, more than any real server makes.
MOST = 10


def identity(run):
    """The run's own id: its time and version, never its kind, since a later
    file may tell the same update otherwise (unsettled, then settled). A person's
    going back is another event than the update it undid."""
    back = run.kind == "went_back"
    version = run.before if back else run.after
    return uuid5(NAMESPACE, f"{back} {run.at.isoformat()} {version}")


def record_update_runs():
    """Record what the updater's file tells of and System logs does not have.

    The worker may read an event's type, time and subject only, which is all
    that this asks."""
    require_work_order()
    now = database_now()
    kept = AuditEvent.objects.filter(event_type__in=ACTIONS.values())
    # A record made while the clock ran ahead must not silence later ones until
    # that date, so no limit counts it.
    timely = kept.filter(created_at__lte=now + update_status.AHEAD)
    for run in update_status.runs(now):
        if kept.filter(subject_id=identity(run)).exists() or _repeats(run, timely):
            continue
        today = timely.filter(created_at__gt=now - timedelta(days=1)).count()
        if today >= MOST:
            return
        record_action(
            ACTIONS[run.kind],
            actor_kind=ActorKind.SYSTEM,
            subject_id=identity(run),
            context=run.fields(),
        )
        if today + 1 == MOST:
            # The production formatter keeps the category alone, not these words.
            LOG.warning(
                "System logs takes no more of the updater's runs for now.",
                extra=log_extra({"failure_kind": FailureKind.UPDATE_RUNS_LIMITED}),
            )


def _repeats(run, timely):
    """Whether ``run`` says only what the last records say already: another check
    that stopped within ``NEXT_DAY`` of the last one recorded, or one refused
    because the site is still held.

    The time counted is the run's own, since the file keeps a night's last refusal
    until the next. A held site refuses before it looks for a release, so a check
    that worked after the record shows that this is another hold."""
    if run.kind == "stopped":
        timely = timely.filter(event_type=ACTIONS["stopped"])
    elif run.kind != "unsettled" or run.before is not None:
        return False
    newest = timely.order_by("-created_at").values_list("event_type", "created_at")
    event, recorded = newest.first() or (None, None)
    if event is None:
        return False
    if run.kind == "stopped":
        return run.at - recorded < update_status.NEXT_DAY
    again = run.worked is not None and run.worked > recorded
    return event == ACTIONS["unsettled"] and not again
