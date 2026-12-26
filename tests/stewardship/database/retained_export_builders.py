"""Retained export requests that no page or command makes any more (#2780).

A latest-data export (``export exact create``) and one Ministry's join or
leave list (``export ministry``) were requested only by Admin commands
that #2780 retired with no replacement page. The Ministry list an
installation already holds keeps its status page, Cancel, Retry and
Download; the latest-data export's page is gone (#3902), but its worker
still runs one. So these tests make such requests here, exactly as the
retired services did: in the same work transaction, with the same
inputs, task and audit event, so every SQL guard the services met still
applies. Run them on the web login (``task_login(ServiceRole.WEB)``), as
the command did.
"""

from uuid import uuid4

from parishkit.stewardship.accounts.policy import Capability, allows, current_principal
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.schemas import Action, Outcome
from parishkit.stewardship.campaigns.work_locks import (
    export_transaction,
    work_transaction,
)
from parishkit.stewardship.jobs.storage import enqueue
from parishkit.stewardship.reports.exact_models import ExactExportRequest
from parishkit.stewardship.reports.exact_tasks import TASK_TYPE as EXACT_TASK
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
from parishkit.stewardship.reports.facts import FactUnavailable
from parishkit.stewardship.reports.ministries import MinistryQuery, can_report
from parishkit.stewardship.reports.selection import current_inputs
from parishkit.stewardship.source.pins import pin_snapshot


def create_exact_export(
    store,
    user_id,
    *,
    campaign_id,
    population_scope,
    format,
    browser_timezone,
    request_key,
):
    """A latest-data export request, frozen once, as the retired command made.

    The current-scope source rows are pinned in the same transaction (a
    database guard requires it). A replay of the same request key returns
    the original request; one with other values is ``ExportRequestBound``.
    """

    def admit(*args):
        """Recheck the requester's access and the campaign at each effect."""
        authorize(store, user_id)
        admit_campaign(campaign_id, mutating=True)
        return True

    with work_transaction():
        admit()
        previous = ExactExportRequest.objects.filter(
            requester_id=user_id, request_key=request_key
        ).first()
        if previous is not None:
            if (
                previous.campaign_id,
                previous.population_scope,
                previous.format,
                previous.browser_timezone,
            ) != (campaign_id, population_scope, format, browser_timezone):
                raise ExportRequestBound("Export request identity is already bound.")
            return previous
        inputs, _ = current_inputs(campaign_id, population_scope)
        if inputs is None:
            raise FactUnavailable("Campaign report inputs are unavailable.")
        identifier, correlation_id = uuid4(), uuid4()
        task = enqueue(
            task_type=EXACT_TASK,
            domain_request_id=identifier,
            actor_id=user_id,
            correlation_id=correlation_id,
            idempotency_key=identifier,
            admit=admit,
        )
        request = ExactExportRequest.objects.create(
            id=identifier,
            campaign_id=campaign_id,
            requester_id=user_id,
            request_key=request_key,
            task_id=task.run_id,
            configuration_id=SystemConfiguration.objects.get().active_configuration_id,
            population_scope=population_scope,
            source_id=inputs.source_id,
            submission_watermark=inputs.submission_watermark,
            review_watermark=inputs.review_watermark,
            timezone_configuration_id=inputs.timezone_configuration_id,
            through_date=inputs.through_date,
            format=format,
            browser_timezone=browser_timezone,
            actor_id=user_id,
            correlation_id=correlation_id,
        )
        if population_scope == "current":
            pin_snapshot(
                inputs.source_id,
                parent_kind="report",
                parent_id=request.pk,
                admit=admit,
            )
        audit(Action.EXPORT_REQUESTED, request, user_id, outcome=Outcome.STARTED)
        return request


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
