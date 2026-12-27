"""Provider-free report email preparation with bounded, resumable effects (#1786).

One ``report_email_prepare`` task moves its preparation through the report
pipeline's phases (report-emails spec, "Report pipeline"), each in its own
owned effect, as the Daily digest's task did. Facts
are built and the email is compiled outside the lifecycle locks; a chart
that cannot be drawn is retried until the last attempt, which sends the
report without that chart rather than not at all.

The handler is registered with the worker and the scheduler.
"""

from functools import partial

from django.db import connection

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.schemas import ContextKind, Outcome
from parishkit.stewardship.audit.services import operational
from parishkit.stewardship.campaigns.credential_models import CampaignCredentialState
from parishkit.stewardship.campaigns.models import ScheduleRevision
from parishkit.stewardship.campaigns.schedule_models import (
    ScheduleDefinition,
    ScheduleOccurrence,
)
from parishkit.stewardship.campaigns.work_locks import (
    require_work_order,
    work_transaction,
)
from parishkit.stewardship.jobs.dispatch import Handler, RecoveryPlan
from parishkit.stewardship.jobs.ownership import lock_task_claim
from parishkit.stewardship.jobs.phases import TaskPhase
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.observability import Event, emit_failure, failure_kind_of
from parishkit.stewardship.storage import StorageInvariantError

from .chart_rendering import ChartRenderError
from .facts import FactUnavailable
from .materialization import materialize_fact_set
from .report_email_capture import (
    admit_report_facts,
    begin_report_facts,
    compile_report_email,
    load_report_document,
    placeholder_values,
    record_inputs,
    retain_snapshot,
    without_chart,
)
from .report_email_fanout import CoverageUncertain, fanout_report
from .report_email_ownership import (
    bound_preparation,
    checkpoint_preparation,
    current_preparation,
)
from .report_email_planning import cover_dates, discover_dates

# A compile that cannot finish is retried until this attempt, then fails
# permanently. A chart that cannot be drawn on this last attempt is withheld
# instead, so the report is still sent (#477; the Daily
# digest's rule, kept when report emails replaced it, #1834).
FINAL_ATTEMPT = 5


def charts_withheld(claim, error, attempt):
    """Record durably that this report is sent without a chart.

    One ERROR ``task_failed`` entry naming the chart that could not be
    drawn (a closed failure word), the failure's category, the task and the
    attempt, so System logs show why the email lacks it. ERROR is the
    level the worker login may record for ``task_failed`` below CRITICAL
    (``stewardship_operational_log_writer_v1``); only CRITICAL opens an
    incident, and the report itself was sent. Whatever draws a chart names
    it (``chart_rendering.render_digest_chart``, or the Participation charts
    block for the chart it draws itself), so an unnamed failure is a
    programming error, refused rather than guessed.
    """
    if error.chart is None:
        raise ValueError("A withheld digest chart must be named.")
    operational(
        Event.TASK_FAILED,
        level="ERROR",
        schema=ContextKind.FAILURE,
        context={
            "failure": error.chart,
            # What went wrong inside the drawing, when it is known.
            "failure_kind": failure_kind_of(error.__cause__ or error),
            "task_id": claim.run_id,
            "attempt": attempt,
            "attempt_limit": FINAL_ATTEMPT,
            "outcome": Outcome.FAILED,
        },
    )


PHASES = {
    "dates": TaskPhase.PREPARING,
    "cover": TaskPhase.RECONCILING,
    "inputs": TaskPhase.STAGING,
    "capture": TaskPhase.RENDERING,
    "fanout": TaskPhase.STAGING,
}


def disposition(row):
    """Tell permanent obsolescence (cancel) from temporary holds (retry).

    A send whose report, revision, campaign, mode or Testing epoch changed,
    or whose occurrence is no longer pending, is cancelled, as a digest's
    is. A report change is refused while a send of it is in progress
    (spec, "Review and Apply"), so a prepared snapshot is not cut short by
    an edit.
    """
    require_work_order()
    if row.phase in {"complete", "cancelled"}:
        return "complete" if row.phase == "complete" else "safe_cancel"
    runtime = SystemConfiguration.objects.get()
    if (
        runtime.current_campaign_id != row.campaign_id
        or runtime.mode != row.mode
        or not ScheduleDefinition.objects.filter(
            pk=row.definition_id, current_revision_id=row.revision_id
        ).exists()
        or (
            row.mode == "testing"
            and not CampaignCredentialState.objects.filter(
                campaign_id=row.campaign_id, rehearsal_epoch_id=row.rehearsal_epoch_id
            ).exists()
        )
        or (
            row.occurrence_id is not None
            and not ScheduleOccurrence.objects.filter(
                pk=row.occurrence_id, state="pending"
            ).exists()
        )
    ):
        return "safe_cancel"
    current_preparation(row)
    return None


def recover_report(status):
    """Only durable phase completion proves success; no provider is involved.

    An abandoned attempt is retried until the last attempt, then failed,
    except in ``fanout``: there the snapshot is committed and the cohort is
    owed its messages, and a fanout may be waiting, at any attempt count,
    for an earlier message to settle (#1835), so failing it would leave
    recipients unsent. It is always retried instead.
    """
    row = bound_preparation(status)
    if status.state != "abandoned":
        return None
    try:
        outcome = disposition(row)
    except PermissionError:
        return None
    if outcome is not None:
        return RecoveryPlan(
            "recovery_complete" if outcome == "complete" else "recovery_cancel"
        )
    if status.attempt >= FINAL_ATTEMPT and row.phase != "fanout":
        return RecoveryPlan("recovery_fail")
    return RecoveryPlan(
        "recovery_retry", min(60 * 2 ** max(status.attempt - 1, 0), 600)
    )


def admit_report(action, status):
    """Every effect rechecks its root; expired ownership may always be fenced."""
    row = bound_preparation(status)
    if action == "lease_expired":
        return True
    if action == "recovery_hint":
        return status.state == "running" or recover_report(status) is not None
    if action.startswith("recovery_"):
        plan = recover_report(status)
        return plan is not None and plan.action == action
    outcome = disposition(row)
    if action in {"complete", "safe_cancel"}:
        return outcome == action
    if action in {"hint", "claim", "effect", "heartbeat", "progress"}:
        return True
    return outcome is None and action in {
        "explicit_retry",
        "explicit_retry_replay",
        "permanent_failure",
        "retryable_failure",
    }


def _wait_for_settlement(execution):
    """Retry later while an earlier message to a recipient is unsettled (#1835).

    The fanout page was rolled back. This is never a permanent failure
    (nor is a fanout's lost lease, ``recover_report``): the earlier message
    settles when mail dispatch finishes it or an Administrator resolves its
    unknown outcome, and only then can the send tell whether that recipient
    already has it. Until then this report's later sends wait behind it.
    The task's retry_wait state and transition history record the wait;
    the earlier message's own unknown outcome is logged by mail dispatch.
    """
    with execution.effect():
        status = _status(lock_task_claim(execution.claim))
        execution.transition(
            "retryable_failure",
            retry_seconds=min(60 * 2 ** max(status.attempt - 1, 0), 600),
        )


def _report_facts(execution, *, comparison=False):
    """One generation the send reads, built or reused and made ready; or None.

    ``comparison`` names the historical generation of the Compared with
    past campaigns block rather than the one the snapshot pins (#2331).
    """
    with execution.effect():
        facts = begin_report_facts(execution.claim, comparison=comparison)
    if facts is not None and facts.state != "ready":
        materialize_fact_set(
            facts.pk,
            execution.claim,
            admit=partial(admit_report_facts, execution.claim),
        )
    return facts


def _compile(execution, document, compile_email):
    """The compiled email, and an ``(error, attempt)`` for each chart left out.

    A chart that cannot be drawn raises until the last attempt, which leaves
    it out and compiles again: at most once for each named failure, so this
    always ends.
    """
    left_out = []
    while True:
        try:
            return compile_email(document), left_out
        except ChartRenderError as error:
            with execution.effect():
                attempt = _status(lock_task_claim(execution.claim)).attempt
            # The cause's class, in the process log only: nothing else names
            # it, and a mistake in the drawing code must be findable.
            emit_failure(
                error.__cause__ or error,
                task_id=execution.claim.run_id,
                name_class=True,
            )
            if attempt < FINAL_ATTEMPT or any(
                error.chart == earlier.chart for earlier, _attempt in left_out
            ):
                raise
            left_out.append((error, attempt))
            document = without_chart(document, error)


def _capture(execution, public_origin):
    """Build or reuse the facts, compile the email, then commit the snapshot."""
    facts = _report_facts(execution)
    comparison = _report_facts(execution, comparison=True)
    with execution.effect():
        row = bound_preparation(_status(lock_task_claim(execution.claim)))
        scope = current_preparation(row)
        document = load_report_document(execution.claim, facts, comparison)
        values = ScheduleRevision.objects.values_list("values", flat=True).get(
            pk=row.revision_id
        )
        names = placeholder_values(scope)
    execution.check()
    # The detached compiler writes only bounded memory; the next effect
    # rechecks admission before the snapshot is committed.
    compile_email = partial(
        compile_report_email, values=values, public_origin=public_origin, names=names
    )
    compiled, left_out = _compile(execution, document, compile_email)
    with execution.effect():
        retain_snapshot(execution.claim, document, compiled, facts)
        # With the snapshot, so a chart left out is logged once per send: a
        # later attempt resumes from the snapshot and draws nothing again.
        for error, attempt in left_out:
            charts_withheld(execution.claim, error, attempt)


def _execute(execution, *, public_origin):
    """Advance finite pages under maintained lifetime, without a provider call."""
    if connection.in_atomic_block or not execution.control.active:
        raise StorageInvariantError(
            "Report preparation requires maintained worker lifetime."
        )
    while True:
        try:
            with execution.effect():
                status = _status(lock_task_claim(execution.claim))
                row = bound_preparation(status)
                outcome = disposition(row)
                if outcome is not None:
                    if outcome == "safe_cancel" and row.phase != "cancelled":
                        checkpoint_preparation(execution.claim, phase="cancelled")
                    execution.transition(outcome)
                    return
                if status.phase != PHASES[row.phase]:
                    execution.progress(0, 0, phase=PHASES[row.phase])
                if row.phase == "dates":
                    discover_dates(execution.claim)
                elif row.phase == "cover":
                    cover_dates(execution.claim)
                elif row.phase == "inputs":
                    record_inputs(execution.claim)
                elif row.phase == "fanout":
                    fanout_report(execution.claim)
        except CoverageUncertain:
            _wait_for_settlement(execution)
            return
        if row.phase == "capture":
            try:
                _capture(execution, public_origin)
            except (FactUnavailable, ChartRenderError):
                with execution.effect():
                    status = _status(lock_task_claim(execution.claim))
                    final = status.attempt >= FINAL_ATTEMPT
                    execution.transition(
                        "permanent_failure" if final else "retryable_failure",
                        **(
                            {}
                            if final
                            else {
                                "retry_seconds": min(
                                    60 * 2 ** max(status.attempt - 1, 0), 600
                                )
                            }
                        ),
                    )
                return


def report_email_handler(*, scheduler=False, public_origin=None):
    """Scheduler admission is metadata-only; only a configured worker may build."""
    if type(scheduler) is not bool or (
        not scheduler and not isinstance(public_origin, str)
    ):
        raise TypeError(
            "Report preparation requires an admitted runtime role and origin."
        )

    def unavailable(execution):
        """Reading a preparation root confers no report or mail execution authority."""
        raise PermissionError("The scheduler cannot prepare report emails.")

    return Handler(
        WorkQueue.GENERAL,
        admit_report,
        unavailable if scheduler else partial(_execute, public_origin=public_origin),
        recover=recover_report,
        scope=work_transaction,
    )
