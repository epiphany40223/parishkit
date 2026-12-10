"""Retained latest-data participation exports: status, Cancel and Retry.

Nothing requests a new one: the Response dashboard stopped offering it
(#1537) and #2780 retired ``export exact create``, its last way in. A
request an installation already holds keeps its status page, whose Cancel
and Retry come here.
"""

from uuid import uuid4

from django.db import transaction

from parishkit.stewardship.audit.schemas import Action, Outcome
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.storage import TaskRetryConflict, retry_failed

from .exact_models import (
    ExactExportCancellation,
    ExactExportRequest,
    ExactExportResolution,
)
from .export_services import (
    ExportExpired,
    admit_campaign,
    audit,
    authorize,
    cancel_export,
    export_ended,
    export_status,
    failed_end,
    retry_export,
    task_ended,
)

TASK_TYPE = "report_exact_export"


def cancel_exact_export(store, user_id, request_id):
    """Serialize cancellation with handoff and delegate once the export exists."""
    with work_transaction():
        request = ExactExportRequest.objects.get(pk=request_id)
        authorize(store, user_id, request=request)
        admit_campaign(request.campaign_id, mutating=True)
        resolution = ExactExportResolution.objects.filter(request=request).first()
        if resolution is not None:
            return cancel_export(store, user_id, resolution.export_id)
        receipt, created = ExactExportCancellation.objects.get_or_create(
            request=request,
            defaults={"actor_id": user_id},
        )
        if created:
            audit(Action.EXPORT_CANCELLED, request, user_id, outcome=Outcome.CANCELLED)
        return receipt


def retry_exact_export(store, user_id, request_id, *, request_key):
    """Keep original inputs/budgets; resolved failures belong downstream."""
    from .exact_tasks import admit_exact

    with work_transaction():
        request = ExactExportRequest.objects.get(pk=request_id)
        authorize(store, user_id, request=request)
        admit_campaign(request.campaign_id, mutating=True)
        resolution = ExactExportResolution.objects.filter(request=request).first()
        if resolution is not None:
            return retry_export(
                store, user_id, resolution.export_id, request_key=request_key
            )
        if ExactExportCancellation.objects.filter(request=request).exists():
            raise TaskRetryConflict("Cancelled exact exports cannot be retried.")
        previous = request.task.chain_runs.filter(retry_command_id=request_key).first()
        # As for a report export: a replay returns its result; a new Retry
        # is refused once the Retry window is over (#1398).
        if previous is None and task_ended(request.task):
            raise ExportExpired("This export's Retry window has ended.")
        latest = request.task.chain_runs.order_by("-retry_sequence").first()
        return retry_failed(
            run_id=previous.parent_id if previous is not None else latest.pk,
            command_id=request_key,
            actor_id=user_id,
            correlation_id=uuid4(),
            admit=lambda action, status: admit_exact(action, status, store=store),
        )


def exact_export_ended(request):
    """Whether this latest-data export has ended (#1398): it was cancelled
    before its file was made, its failed calculation was not retried within
    one window, or the file it handed off to has ended. The caller has
    already checked the reader's access (``authorize``)."""
    resolution = (
        ExactExportResolution.objects.select_related("export")
        .filter(request=request)
        .first()
    )
    if resolution is not None:
        return export_ended(resolution.export)
    if ExactExportCancellation.objects.filter(request=request).exists():
        return True
    # A failed calculation can be retried for one window (export_window).
    return task_ended(request.task)


def exact_export_status(store, user_id, request_id):
    """Expose real task status with the original request identity."""
    with transaction.atomic():
        request = ExactExportRequest.objects.get(pk=request_id)
        authorize(store, user_id, request=request)
        admit_campaign(request.campaign_id, mutating=False)
        resolution = ExactExportResolution.objects.filter(request=request).first()
        result = {
            "id": str(request.pk),
            "campaign_id": str(request.campaign_id),
            "report": "participation",
            "format": request.format,
            "population_scope": request.population_scope,
            "created_at": request.created_at.isoformat(),
            "export_id": None,
            "expires_at": None,
        }
        if resolution is not None:
            downstream = export_status(store, user_id, resolution.export_id)
            result.update(
                state=downstream["state"],
                export_id=str(resolution.export_id),
                expires_at=downstream["expires_at"],
            )
        elif ExactExportCancellation.objects.filter(request=request).exists():
            result["state"] = "cancelled"
        else:
            # A failed calculation's Retry end, as for a report export.
            state, end = failed_end(request.task)
            result["state"] = state
            result["expires_at"] = end.isoformat() if end is not None else None
        return result
