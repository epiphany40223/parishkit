"""End the incident a Family's failed submit opened (#3317).

Web records the failure (``responses.submit_failures``) and the operational
collector opens the ``family_submit_failed`` incident from it, as from every
CRITICAL entry. The incident ends once no failure is current
(``system_health.CURRENT_SUBMIT_FAILURES``): each Family has since submitted,
an Administrator acknowledged its entry, or the entry left the
critical-problems banner's day.
"""

from django.db import connection

from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.campaigns.work_locks import require_work_order
from parishkit.stewardship.observability import Event
from parishkit.stewardship.system_health import (
    CURRENT_SUBMIT_FAILURES,
    submit_failure_params,
)

from .operational_content import IncidentKind
from .operational_models import OperationalIncident, OperationalLogReceipt
from .operational_storage import record_recovery


def needs_submit_observation():
    """Whether a family_submit_failed incident is open and may need resolving."""
    return OperationalIncident.objects.filter(
        kind=IncidentKind.FAMILY_SUBMIT_FAILED, resolved_at__isnull=True
    ).exists()


def observe_submit_health():
    """Resolve the open incident when no Family's failure is current.

    Runs in the operational collector under the work order. An entry the
    collector has not taken in yet keeps the incident open, so that entry
    never opens a second one right after this one ends.
    """
    require_work_order()
    if not needs_submit_observation():
        return
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT EXISTS(SELECT 1 FROM {CURRENT_SUBMIT_FAILURES})",
            submit_failure_params(),
        )
        if cursor.fetchone()[0]:
            return
    if (
        OperationalLog.objects.filter(
            level="CRITICAL", event=Event.FAMILY_SUBMIT_FAILED
        )
        .exclude(pk__in=OperationalLogReceipt.objects.values("log_id"))
        .exists()
    ):
        return
    record_recovery(IncidentKind.FAMILY_SUBMIT_FAILED)
