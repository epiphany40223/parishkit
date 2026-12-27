"""End the incidents that no health check ends, and tell what a pause held back.

The operational collector runs these every minute, under the work order (#3766).

- ``task_failed``, ``storage_integrity``, ``system_failure`` and
  ``retry_refusal_unrecorded`` have no recovery that anything could see. They
  end after six hours without a new failure (``QUIET``), and send nothing then.
  The next failure opens a new incident, so it alerts at once.
- ``production_cleanup_failed`` ends, with the usual notice, when the cleanup has
  finished or the go-live was stopped. ``backup_key_unusable`` ends with the next
  finished backup (``backup_health.end_key_unusable``).
- An alert repeats only when it is observed again, so a single failure in the
  pause between repeats was never told. ``tell_later`` tells it when the pause is
  over, for the kinds that nothing observes again by itself.
"""

from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.production_states import ProductionState
from parishkit.stewardship.campaigns.work_locks import require_work_order

from .operational_content import IncidentKind
from .operational_models import OperationalIncident
from .operational_policy import QUIET, QUIET_KINDS, TOLD_LATER_KINDS
from .operational_storage import record_recovery, record_reminder
from .ownership import database_now

# A go-live whose cleanup still has to finish, or to be stopped.
_CLEANING = (
    ProductionState.QUEUED,
    ProductionState.RUNNING,
    ProductionState.RETRY_WAIT,
    ProductionState.FAILED,
)


def _open(*kinds):
    """The open incidents of ``kinds``."""
    return OperationalIncident.objects.filter(kind__in=kinds, resolved_at__isnull=True)


def needs_incident_ends():
    """Whether an incident of these kinds is open, and may need ending or telling.

    The scheduler asks, whose login may read only the columns this names.
    """
    return _open(*TOLD_LATER_KINDS).exists()


def end_quiet_incidents():
    """End each incident of ``QUIET_KINDS`` with no new failure for six hours.

    A failure that no notice told yet is told first: its pause can be longer than
    the six hours. A clock that ran ahead and was put right only delays the end.
    """
    require_work_order()
    since = database_now() - QUIET
    for row in _open(*QUIET_KINDS).filter(last_seen__lt=since):
        kind = IncidentKind(row.kind)
        record_reminder(kind)
        record_recovery(kind, healthy_since=since)


def end_finished_cleanup():
    """End ``production_cleanup_failed`` once no go-live has a cleanup to finish.

    A Retry alone does not end it: the cleanup is then queued or running again.
    """
    require_work_order()
    kind = IncidentKind.PRODUCTION_CLEANUP_FAILED
    if (
        _open(kind).exists()
        and not ProductionTransitionRequest.objects.filter(state__in=_CLEANING).exists()
    ):
        record_recovery(kind, healthy_since=database_now())


def tell_later():
    """Tell each failure that fell in a pause between repeats, once that is over."""
    require_work_order()
    for kind in _open(*TOLD_LATER_KINDS).values_list("kind", flat=True):
        record_reminder(IncidentKind(kind))
