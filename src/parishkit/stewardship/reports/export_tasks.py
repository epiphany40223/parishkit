"""Compiled general-worker export execution with fenced immutable publication."""

import os
from functools import partial
from pathlib import Path

from django.db import connection

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.campaigns.credential_keys import key_set_lock
from parishkit.stewardship.campaigns.models import CampaignConfiguration
from parishkit.stewardship.campaigns.read_guards import (
    BACKGROUND_LIMITS,
    CampaignReadGuard,
)
from parishkit.stewardship.campaigns.work_locks import (
    require_work_order,
    work_transaction,
)
from parishkit.stewardship.jobs.dispatch import Handler, RecoveryPlan
from parishkit.stewardship.jobs.models import TaskRun, TaskRunEvent
from parishkit.stewardship.jobs.ownership import database_now, lock_task_claim
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import _status, change_run
from parishkit.stewardship.source.snapshot_names import with_data_time
from parishkit.stewardship.storage import StorageInvariantError
from parishkit.stewardship.web import dates
from parishkit.stewardship.web.design_tokens import using_palette

from .artifacts import write_artifact
from .charts import render_participation
from .documents import participation_document, with_refresh_starts
from .export_models import (
    ExportAttempt,
    ExportCancellation,
    ExportPublication,
    ExportRequest,
    ParticipationExportSnapshot,
)
from .export_services import TASK_TYPE, admit_campaign, authorize
from .export_window import window
from .models import CampaignDailyFactSet, CampaignFactPin
from .participation import participation_csv
from .participation_summary import ParticipationSummary
from .testing_files import made_in_testing, unfinished_exports


def bound_request(status):
    """Bind actual persisted task metadata, not an untrusted caller's status view."""
    require_work_order()
    request = ExportRequest.objects.filter(
        pk=status.domain_request_id, task_id=status.root_id
    ).first()
    if (
        request is None
        or status.task_type != TASK_TYPE
        or not TaskRun.objects.filter(
            pk=status.run_id,
            root_id=request.task_id,
            task_type=TASK_TYPE,
            domain_request_id=request.pk,
            state=status.state,
            version=status.version,
            fence=status.fence,
            worker_id=status.worker_id,
        ).exists()
    ):
        raise PermissionError("Export task ownership is unavailable.")
    return request


def _outcome(request):
    """Task terminality is not publication proof; only immutable domain receipts are."""
    if ExportPublication.objects.filter(request=request).exists():
        return "complete"
    if ExportCancellation.objects.filter(request=request).exists():
        return "cancel"
    return None


# How many times an export's read guard may stop the worker at its deadline
# before recovery gives up (#386, L3): a render that overran once may have
# met a slow moment and is retried once; a second stop means it always
# overruns, so it fails instead of hard-stopping the worker three more times.
GUARD_STOPS_ALLOWED = 1
# The longest retry delay, used after a guard stop so that one slow spell of
# up to ten minutes passes before the single retry rather than failing it.
MAX_RETRY_SECONDS = 600


def guard_stops(run_id):
    """How many read-guard deadline stops the durable log records for a task.

    The guard writes that entry before it stops the process, waiting a few
    seconds at most, so a stop whose entry did not land is not counted and
    falls back to the ordinary attempt limit. The function scans the
    operational log for the task's entries; it runs only when an export is
    found abandoned (rare), so no index is added for it.
    """
    with connection.cursor() as cursor:
        cursor.execute("SELECT public.stewardship_read_guard_kills_v1(%s)", [run_id])
        return cursor.fetchone()[0]


def recover_export(status):
    """Retry a fresh artifact attempt or acknowledge an already committed outcome.

    An abandoned export is retried up to five attempts, unless its read
    guard has already stopped the worker more than GUARD_STOPS_ALLOWED times.
    After a guard stop the retry waits the longest delay (MAX_RETRY_SECONDS)
    rather than the attempt's backoff. While its campaign's work is held it
    stays abandoned, quietly, as the other report jobs do.
    """
    request = bound_request(status)
    if status.state != "abandoned":
        return None
    outcome = _outcome(request)
    if outcome:
        return RecoveryPlan("recovery_" + outcome)
    stops = guard_stops(status.run_id)
    if status.attempt >= 5 or stops > GUARD_STOPS_ALLOWED:
        return RecoveryPlan("recovery_fail")
    try:
        admit_campaign(request.campaign_id, mutating=True)
    except PermissionError:
        return None
    if stops:
        return RecoveryPlan("recovery_retry", MAX_RETRY_SECONDS)
    return RecoveryPlan(
        "recovery_retry", min(30 * 2 ** max(status.attempt - 1, 0), MAX_RETRY_SECONDS)
    )


def admit_export(action, status, *, store=None):
    """Schedulers inspect metadata; only the worker can execute with coherent policy."""
    request = bound_request(status)
    outcome = _outcome(request)
    if action in {"lease_expired", "recovery_hint"}:
        return True
    if action.startswith("recovery_"):
        plan = recover_export(status)
        return plan is not None and action == plan.action
    if action == "complete":
        return outcome == "complete"
    if action == "safe_cancel":
        return outcome == "cancel"
    if action not in {
        "hint",
        "claim",
        "effect",
        "heartbeat",
        "progress",
        "explicit_retry",
        "explicit_retry_replay",
    }:
        return False
    if outcome is not None:
        return True
    admit_campaign(request.campaign_id, mutating=True)
    if store is not None:
        authorize(store, request.requester_id, request=request)
    return True


def end_cancelled_exports(campaign_id, execution):
    """End the cancelled Testing exports' waiting tasks; True once none is left.

    The go-live cleanup's worker calls this (``execution`` is its own) before
    it deletes the requests those tasks need, under the work lock and with
    the go-live gate closed. Start go-live recorded each cancellation
    (``export_services.cancel_testing_exports``), without which
    ``admit_export`` refuses here. A running one is left to the worker that
    renders it, which finds the cancellation at its next step and publishes
    nothing; if that worker died, its lease ends and recovery cancels it.
    """
    ended = True
    for run in unfinished_exports(campaign_id).order_by("pk"):
        if run.state == "running":
            ended = False
            continue
        change_run(
            run_id=run.pk,
            action="recovery_cancel" if run.state == "abandoned" else "safe_cancel",
            expected_version=run.version,
            actor_id=execution.claim.worker_id,
            correlation_id=execution.correlation_id,
            admit=admit_export,
        )
    return ended


def _abort_render_worker():
    """Hard-stop the isolated solo worker before releasing a timed-out read guard.

    A background worker has no HTTP socket to abort. Merely setting a cooperative
    flag cannot prove a blocked renderer stopped writing files. Terminating this
    single-task process closes its SQL sessions and files; durable attempts and
    TaskRun lease recovery retain the real unfinished outcome. Compose restarts
    the worker. This hook is used only by the finite guard's deadline thread.
    """
    os._exit(70)


def load_document(request, *, general=None, store=None):
    """Load exactly one pinned ready generation inside the caller's campaign guard."""
    if request.report == "ministry":
        # One Ministry's join or leave list. A capture of a removed kind (the
        # summary, #1126, or the Follow-up packet, #2394) is refused there.
        from .ministry_documents import ministry_document

        payload = request.ministry_snapshot.document
        return ministry_document(
            payload | {"metadata": with_data_time(payload["metadata"])},
            request.parameters,
            parish_name=request.configuration.parish.name,
            requested_at=request.created_at,
            timezone=request.browser_timezone,
        )
    if request.report in {"family_directory", "postal_outreach"}:
        from .directories import add_codes, add_head_emails, add_staff_entered
        from .directory_documents import directory_document

        if general is None:
            raise StorageInvariantError("Directory render keys are unavailable.")
        snapshot = request.directory_snapshot
        payload = snapshot.document
        with key_set_lock(general):
            add_codes(request.campaign_id, payload["rows"], general=general)
        # Head emails are not stored in the capture (#604). They are read from
        # the capture's source, or, once the 15-minute refresh has compacted
        # it (a retry or a late render), from the current
        # ParishSoft data for the same heads; the file then says so.
        emails_as_of = add_head_emails(
            snapshot.source_id, payload["rows"], current=True
        )
        if request.report == "family_directory":
            # Not in the capture either: the page's Staff mark (#4326).
            add_staff_entered(
                request.campaign_id,
                payload["rows"],
                captured_at=snapshot.created_at,
            )
        return directory_document(
            payload,
            request.parameters,
            parish_name=request.configuration.parish.name,
            captured_at=snapshot.created_at,
            requested_at=request.created_at,
            timezone=request.browser_timezone,
            testing=SystemConfiguration.objects.filter(mode="testing").exists(),
            head_emails_as_of=emails_as_of,
        )
    if request.report == "additional_information":
        from .information import name_families
        from .information_contacts import add_contacts
        from .information_documents import information_document

        payload = name_families(request.information_snapshot.document)
        # Not stored in the capture either (#4386), and read as the directory's
        # head emails are: from its source, or else from the current data.
        contacts_as_of = add_contacts(payload["metadata"]["source_id"], payload["rows"])
        # The end in the request's own configuration, so a retry says the same
        # requests are Late (#4329).
        ends_at = CampaignConfiguration.objects.values_list("ends_at", flat=True).get(
            configuration_id=request.configuration_id,
            record_id=request.campaign_id,
        )
        return information_document(
            payload | {"metadata": with_data_time(payload["metadata"])},
            request.parameters,
            parish_name=request.configuration.parish.name,
            requested_at=request.created_at,
            timezone=request.browser_timezone,
            ends_at=ends_at,
            contacts_as_of=contacts_as_of,
        )
    if request.report == "financial":
        from .financial_exports import export_document

        return export_document(request)
    if request.report == "family_test_names":
        from .family_test_names import names_document

        return names_document(request)
    if request.report == "family_timeline":
        from .timeline_documents import load_timeline

        return load_timeline(request, general=general, store=store)
    if request.report == "campaign_comparison":
        from .comparison_documents import load_comparison

        return load_comparison(request)
    if request.report == "campaign_archive":
        from .archive_exports import archive_document

        return archive_document(request)
    if made_in_testing(request.parameters):
        # A Testing rehearsal's dashboard, from the request's own capture.
        from .testing_dashboard import load_testing_export

        return load_testing_export(request)
    facts = CampaignDailyFactSet.objects.get(
        pk=request.fact_set_id, campaign_id=request.campaign_id, state="ready"
    )
    if not CampaignFactPin.objects.filter(
        fact_set=facts, parent_kind="export", parent_id=request.pk
    ).exists():
        raise StorageInvariantError("Export calculation pin is unavailable.")
    # The page's Summary, frozen with the request (#1557). A request made
    # before migration 0142, or by the removed latest-data export (#3902),
    # has none and carries its daily rows only.
    captured = (
        ParticipationExportSnapshot.objects.filter(request=request)
        .values_list("document", flat=True)
        .first()
    )
    if captured == {}:
        raise StorageInvariantError("Export summary capture was discarded.")
    return with_refresh_starts(
        participation_document(
            facts,
            parish_name=request.configuration.parish.name,
            browser_timezone=request.browser_timezone,
            requested_at=request.created_at,
            summary=(
                ParticipationSummary.from_document(captured)
                if captured is not None
                else None
            ),
        )
    )


def _execute(execution, *, store, root, general=None):
    """Record attempt, render under a read guard, then freshly authorize publish."""
    if connection.in_atomic_block or not execution.control.active:
        raise StorageInvariantError("Exports require maintained worker lifetime.")
    with execution.effect():
        task = lock_task_claim(execution.claim)
        request = bound_request(_status(task))
        outcome = _outcome(request)
        if outcome is not None:
            execution.transition("complete" if outcome == "complete" else "safe_cancel")
            return
        event = TaskRunEvent.objects.get(run=task, fence=task.fence, action="claim")
        attempt = ExportAttempt.objects.create(
            request=request,
            run=task,
            fence=task.fence,
            claim_event=event,
            actor_id=task.worker_id,
            correlation_id=event.pk,
        )

    def authorize_render(guard):
        """No stale requester or source selection grants worker query access."""
        authorize(store, request.requester_id, request=request)
        admit_campaign(request.campaign_id, mutating=True)

    # PDF dates use the parish format of the configuration this export was
    # requested under; CSV (ISO) and XLSX (native cells) do not depend on it.
    # A workbook's printed footer is in that parish's zone too (#4239).
    # PDFs and workbooks are drawn in that configuration's palette (#3012).
    with (
        dates.using(request.configuration.parish.date_format),
        dates.using_zone(request.configuration.parish.timezone),
        using_palette(request.configuration.palette),
        # Rendering stays inside the guard: its campaign barrier must outlast
        # every file write, so the deadline still hard-stops the renderer.
        # A background export gets the longer bounded budget, and the guard
        # records what it stopped before the process ends (#293).
        CampaignReadGuard(
            [request.campaign_id],
            authorize=authorize_render,
            abort=_abort_render_worker,
            limits=BACKGROUND_LIMITS,
            timeout_task=execution.claim.run_id,
            # The campaign archive's several reads see one snapshot (#1018).
            repeatable_read=request.report == "campaign_archive",
        ) as guard,
    ):
        document = load_document(request, general=general, store=store)

        def render(stream):
            """Closed report dispatch consumes only the retained typed document."""
            guard.check()
            execution.check()
            if request.report in {"family_directory", "postal_outreach"}:
                from .directory_rendering import render_directory

                render_directory(document, stream, format=request.format)
            elif request.report in {
                "additional_information",
                "ministry",
                "financial",
                "family_test_names",
            }:
                from .information_rendering import render_information

                render_information(document, stream, format=request.format)
            elif request.report == "campaign_comparison":
                from .comparison_documents import render_comparison

                render_comparison(document, stream, format=request.format)
            elif request.report == "family_timeline":
                # The shared CSV and XLSX; the PDF is the infographic sheet.
                from .timeline_pdf import render_timeline

                render_timeline(document, stream, format=request.format)
            elif request.report == "campaign_archive":
                from .archive_exports import render_archive

                render_archive(document, stream)
            elif request.format == "csv":
                participation_csv(document, stream)
            elif request.format == "xlsx":
                from .spreadsheets import participation_xlsx

                participation_xlsx(document, stream)
            else:
                render_participation(document, stream, format=request.format)
            guard.check()
            execution.check()

        receipt = write_artifact(root, request.campaign_id, attempt.pk, render)
        guard.check()
    with execution.effect():
        request = bound_request(_status(lock_task_claim(execution.claim)))
        if _outcome(request) == "cancel":
            execution.transition("safe_cancel")
            return
        authorize(store, request.requester_id, request=request)
        admit_campaign(request.campaign_id, mutating=True)
        ExportPublication.objects.create(
            request=request,
            attempt=attempt,
            size=receipt.size,
            sha256=receipt.sha256,
            row_count=(
                document.item_count
                if request.report != "participation"
                else len(document.days)
            ),
            # The point-in-time window (#1398): downloadable, as often as
            # needed, until then; cleanup deletes the file afterwards.
            expires_at=database_now() + window(),
            actor_id=execution.claim.worker_id,
            correlation_id=attempt.claim_event_id,
        )
        execution.transition("complete")


def export_handler(*, store=None, root=None, general=None, scheduler=False):
    """The registry, not broker payloads, supplies the render and filesystem owner."""
    if type(scheduler) is not bool or (
        not scheduler and (store is None or not isinstance(root, Path))
    ):
        raise TypeError("Export execution requires configured storage and policy.")

    def unavailable(execution):
        """Scheduler metadata authority is never permission to render or write files."""
        raise PermissionError("The scheduler cannot render exports.")

    return Handler(
        WorkQueue.GENERAL,
        partial(admit_export, store=store),
        unavailable
        if scheduler
        else partial(_execute, store=store, root=root, general=general),
        recover=recover_export,
        scope=work_transaction,
    )
