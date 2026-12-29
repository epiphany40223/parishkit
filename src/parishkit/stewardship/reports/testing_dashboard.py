"""The Response dashboard's figures in Testing mode, and their export (#3151).

In Production the daily chart is a stored fact generation, calculated in the
background and shared by the page, its export and the report emails. A
Testing rehearsal has none (``testing_figures``): the page and the export
calculate its days when they are asked for, by the same calculation, over
the rehearsal's answers only. The statistics and the response funnel beside
them are read as in Production, for the same answers.

An export keeps what its file needs in its own immutable capture: the
Summary, as a Production export's does, and the days (``kept_days``), so a
response after the request cannot change the file. Its request names the
rehearsal and no fact generation, which SQL checks (frozen migration 0237),
and go-live deletes the request and its capture.
"""

from dataclasses import replace
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from django.db import connection
from django.db.models import Max

from parishkit.stewardship.accounts.policy import Capability
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.schemas import Action, Outcome
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.work_locks import export_transaction
from parishkit.stewardship.jobs.storage import enqueue
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.schema_primitives import timezone_names

from .documents import with_refresh_starts
from .export_models import ExportRequest, ParticipationExportSnapshot
from .export_services import (
    TASK_TYPE,
    ExportRequestBound,
    admit_campaign,
    audit,
    authorize,
)
from .facts import FactUnavailable
from .models import POPULATION_SCOPES
from .participation_summary import ParticipationSummary
from .participation_summary import capture as summary_capture
from .report_email_inputs import report_start
from .response_metrics import ResponseScope
from .selection import ParticipationSelection
from .testing_figures import kept_days, kept_document, testing_participation
from .testing_files import marker, rehearsal_of, require_scope


def testing_selection(scope, *, population, browser_timezone):
    """The rehearsal's daily chart now, as the page's selection.

    ``scope`` is a Testing ``ResponseScope`` and ``population`` the Families
    counted choice. The days run from the campaign's start, or the
    rehearsal's first answer when a draft took it before then, to today or
    the campaign's end. Without ParishSoft data it is ``FactUnavailable``,
    as the page then says. The caller holds the campaign read guard or the
    export's lock.
    """
    projection = (
        Campaign.objects.select_related("active_configuration")
        .get(pk=scope.campaign_id)
        .active_configuration
    )
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_campaign_now_v1(), (SELECT snapshot_id "
            "FROM stewardship_source_current WHERE singleton)"
        )
        instant, source_id = cursor.fetchone()
    if source_id is None:
        raise FactUnavailable("No ParishSoft data has been loaded.")
    watermark = (
        Submission.objects.filter(
            campaign_id=scope.campaign_id, **scope.answers
        ).aggregate(last=Max("campaign_sequence"))["last"]
        or 0
    )
    today = instant.astimezone(ZoneInfo(projection.timezone)).date()
    document = testing_participation(
        scope,
        projection,
        source_id=source_id,
        watermark=watermark,
        start=report_start(projection, scope, watermark),
        through=min(projection.end_date, today),
        parish_name=SystemConfiguration.objects.select_related(
            "active_configuration__parish"
        )
        .get()
        .active_configuration.parish.name,
        at=instant,
        population=population,
    )
    # Calculated just now, so there is never an older generation to update.
    return ParticipationSelection(
        instant,
        None,
        None,
        replace(document, browser_timezone=browser_timezone),
    )


def create_testing_export(
    store,
    user_id,
    *,
    scope,
    population,
    format,
    browser_timezone,
    request_key,
):
    """Capture the rehearsal's dashboard once and queue its file.

    As ``export_services.create_export`` does from a stored generation, for
    the same requesters; ``scope`` is the rehearsal the page showed, refused
    once it no longer counts (``NoRehearsal``, the page's 409).
    """
    if not isinstance(scope, ResponseScope) or any(
        not isinstance(value, UUID) for value in (user_id, request_key)
    ):
        raise ValueError("Export identities must be canonical UUIDs.")
    if population not in POPULATION_SCOPES:
        raise ValueError("Unknown report population scope.")
    if type(format) is not str or format not in {"csv", "pdf", "xlsx"}:
        raise ValueError("Unsupported participation export format.")
    if type(browser_timezone) is not str or browser_timezone not in timezone_names():
        raise ValueError("Export timezone must be an IANA name.")
    campaign_id = scope.campaign_id
    parameters = {
        "population_scope": population,
        "sort": "date_asc",
        "filters": {},
        "selected_ids": [],
    } | marker(scope)

    def admit(*args):
        """Both enqueue and its owning transaction recheck current authorization."""
        authorize(store, user_id)
        admit_campaign(campaign_id, mutating=True)
        return True

    with export_transaction(campaign_id):
        admit()
        require_scope(campaign_id, scope)
        previous = ExportRequest.objects.filter(
            requester_id=user_id, request_key=request_key
        ).first()
        if previous is not None:
            if (
                previous.report,
                previous.campaign_id,
                previous.parameters,
                previous.format,
                previous.browser_timezone,
            ) != ("participation", campaign_id, parameters, format, browser_timezone):
                raise ExportRequestBound("Export request identity is already bound.")
            return previous
        selected = testing_selection(
            scope, population=population, browser_timezone=browser_timezone
        )
        identifier, correlation_id = uuid4(), uuid4()
        task = enqueue(
            task_type=TASK_TYPE,
            domain_request_id=identifier,
            actor_id=user_id,
            correlation_id=correlation_id,
            idempotency_key=identifier,
            admit=admit,
        )
        request = ExportRequest.objects.create(
            id=identifier,
            campaign_id=campaign_id,
            requester_id=user_id,
            request_key=request_key,
            task_id=task.run_id,
            configuration_id=SystemConfiguration.objects.get().active_configuration_id,
            report="participation",
            format=format,
            browser_timezone=browser_timezone,
            parameters=parameters,
            authorization_scope={"capability": Capability.CAMPAIGN_REPORT.value},
            actor_id=user_id,
            correlation_id=correlation_id,
        )
        ParticipationExportSnapshot.objects.create(
            request=request,
            campaign_id=campaign_id,
            actor_id=user_id,
            correlation_id=correlation_id,
            document=summary_capture(campaign_id, population, scope=scope)
            | {"days": kept_days(selected.document)},
        )
        audit(Action.EXPORT_REQUESTED, request, user_id, outcome=Outcome.STARTED)
        return request


def load_testing_export(request):
    """The worker's document for a Testing dashboard export, from its capture."""
    captured = request.summary_snapshot.document
    if not captured:
        raise FactUnavailable("The export's capture was discarded.")
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=request.campaign_id
    )
    document = kept_document(
        captured["days"],
        ResponseScope(campaign.pk, "testing", rehearsal_of(request.parameters)),
        campaign.active_configuration,
        watermark=0,
        parish_name=request.configuration.parish.name,
        at=request.created_at,
        population=request.parameters["population_scope"],
    )
    return replace(
        with_refresh_starts(document),
        browser_timezone=request.browser_timezone,
        summary=ParticipationSummary.from_document(captured),
    )
