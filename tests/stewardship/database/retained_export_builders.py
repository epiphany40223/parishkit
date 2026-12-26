"""Retained export requests that no page or command makes any more (#2780).

One Ministry's join or leave list (``export ministry``) was requested only
by an Admin command that #2780 retired with no replacement page. The list
an installation already holds keeps its status page, Cancel, Retry and
Download. So these tests make such a request here, exactly as the retired
service did: in the same work transaction, with the same inputs, task and
audit event, so every SQL guard the service met still applies. Run it on
the web login (``task_login(ServiceRole.WEB)``), as the command did.
"""

from uuid import uuid4

from parishkit.stewardship.accounts.policy import Capability, allows, current_principal
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.schemas import Action, Outcome
from parishkit.stewardship.campaigns.work_locks import (
    export_transaction,
)
from parishkit.stewardship.jobs.storage import enqueue
from parishkit.stewardship.reports.export_models import (
    ExportRequest,
    MinistryExportSnapshot,
)
from parishkit.stewardship.reports.export_services import TASK_TYPE as EXPORT_TASK
from parishkit.stewardship.reports.export_services import (
    ExportRequestBound,
    admit_campaign,
    audit,
    authorize,
)
from parishkit.stewardship.reports.ministries import MinistryQuery, can_report


def create_ministry_export(
    store,
    user_id,
    *,
    campaign_id,
    format,
    browser_timezone,
    request_key,
    query=None,
    ministry_id=None,
    action=None,
):
    """One Ministry's ``join`` or ``leave`` list, captured atomically, as the
    retired command requested it.

    SQL derives the source, privacy projection and authorized Ministry set
    from the snapshot row; a replay of the same request key returns the
    original request.
    """
    if not isinstance(query, MinistryQuery) or action not in {"join", "leave"}:
        raise ValueError("Ministry export requires typed selection.")
    query = MinistryQuery.parse(query.form_values(), detail=True)
    parameters = {
        "filters": query.selection_filters(),
        "ministry": ministry_id,
        "action": action,
    }

    def admit(*args):
        """Reload the requester's access and the campaign at each effect."""
        actor = current_principal(store, user_id)
        if not can_report(actor) or not allows(
            actor, Capability.MINISTRY_REPORT, ministry_id=ministry_id
        ):
            raise PermissionError("Ministry export is unavailable.")
        admit_campaign(campaign_id, mutating=True)
        return True

    with export_transaction(campaign_id):
        admit()
        previous = ExportRequest.objects.filter(
            requester_id=user_id, request_key=request_key
        ).first()
        if previous is not None:
            authorize(store, user_id, request=previous)
            if (
                previous.report,
                previous.campaign_id,
                previous.parameters,
                previous.format,
                previous.browser_timezone,
            ) != ("ministry", campaign_id, parameters, format, browser_timezone):
                raise ExportRequestBound("Export request identity is already bound.")
            return previous
        configuration_id = SystemConfiguration.objects.get().active_configuration_id
        correlation_id = uuid4()
        snapshot = MinistryExportSnapshot.objects.create(
            campaign_id=campaign_id,
            configuration_id=configuration_id,
            actor_id=user_id,
            correlation_id=correlation_id,
            parameters=parameters,
        )
        snapshot.refresh_from_db(fields=["source", "row_count", "authorization_scope"])
        identifier = uuid4()
        task = enqueue(
            task_type=EXPORT_TASK,
            domain_request_id=identifier,
            actor_id=user_id,
            correlation_id=correlation_id,
            idempotency_key=identifier,
            admit=admit,
        )
        result = ExportRequest.objects.create(
            id=identifier,
            campaign_id=campaign_id,
            requester_id=user_id,
            request_key=request_key,
            task_id=task.run_id,
            ministry_snapshot=snapshot,
            configuration_id=configuration_id,
            report="ministry",
            format=format,
            browser_timezone=browser_timezone,
            parameters=parameters,
            authorization_scope=snapshot.authorization_scope,
            actor_id=user_id,
            correlation_id=correlation_id,
        )
        audit(
            Action.EXPORT_REQUESTED,
            result,
            user_id,
            outcome=Outcome.STARTED,
            count=snapshot.row_count,
        )
        return result
