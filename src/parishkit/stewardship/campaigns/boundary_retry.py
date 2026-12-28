"""An Administrator's Retry of the campaign's failed start or close (#4074).

The scheduler makes one task for each start or close and never a second one, so a
task that failed for good (``boundary_tasks``: five attempts) leaves the campaign
as it was. Families are let in and shut out by the clock all the same, but a
campaign that is never marked closed keeps Finish the campaign unavailable and
the email a pause holds undecided. The task's page on Background work offers
Retry, which adds a run to the same chain; that run does exactly what an
undisturbed one does.

``refusal`` says why a retry would do nothing, for the page and the command
alike. The page reads it without a lock; the command reads it again under the
work order, and ``admit_boundary`` has the last word.
"""

from uuid import UUID

from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.jobs.delivery_admin import authorize
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import _status, retry_failed
from parishkit.stewardship.storage import StaleRecordError

from .boundary_production import TASK_TYPE
from .boundary_tasks import admit_boundary
from .credential_models import CampaignCredentialState
from .models import CampaignBoundaryOccurrence, CampaignWorkGate
from .work_locks import work_transaction

# Why a failed start or close can't be retried: it has happened since, a
# changed date replaced it, or the campaign's dates are on hold for now.
DONE, REPLACED, HELD = "done", "replaced", "held"


def boundary_of(root_id):
    """The start or close that a task chain carries out, or None."""
    key = TaskRun.objects.values_list("idempotency_key", flat=True).get(pk=root_id)
    return (
        CampaignBoundaryOccurrence.objects.select_related(
            "campaign__active_configuration"
        )
        .filter(pk=key)
        .first()
    )


def refusal(row):
    """Why retrying ``row`` (``boundary_of``) would do nothing now, or None."""
    if row is None:
        return REPLACED
    if row.state != "pending":
        return REPLACED if row.reason == "boundary_replaced" else DONE
    dates = row.campaign.active_configuration
    if row.due_at != (dates.starts_at if row.kind == "start" else dates.ends_at):
        return REPLACED
    return HELD if _held(row.campaign) else None


def _held(campaign):
    """What ``boundary_scope`` refuses, read without its locks."""
    runtime = SystemConfiguration.objects.get()
    return (
        runtime.current_campaign_id != campaign.pk
        or runtime.mode != "production"
        or runtime.restore_review_required
        or campaign.state not in {"scheduled", "active", "closed"}
        or CampaignWorkGate.objects.filter(campaign_id=campaign.pk)
        .exclude(state="released")
        .exists()
        or not CampaignCredentialState.objects.filter(
            campaign_id=campaign.pk, go_live_gate=False
        ).exists()
    )


def failed_close(campaign_id):
    """The id of the failed run that leaves the campaign open, or None.

    Only while its newest close still waits and that close's newest run failed: a
    retry that is queued or running isn't a failure.
    """
    row = (
        CampaignBoundaryOccurrence.objects.filter(campaign_id=campaign_id, kind="close")
        .order_by("-execution_revision")
        .first()
    )
    if row is None or row.state != "pending":
        return None
    newest = (
        TaskRun.objects.filter(
            task_type=TASK_TYPE,
            root__task_type=TASK_TYPE,
            root__idempotency_key=str(row.pk),
        )
        .order_by("-retry_sequence")
        .values_list("pk", "state")
        .first()
    )
    return newest[0] if newest and newest[1] == "failed" else None


def retry_boundary(store, user_id, task_id, *, command_id):
    """Retry the selected latest failed run, rechecking authority even on replay.

    The same command again returns the same retry, also once that retry is done.
    Another Administrator's is stale, as is one for work that no longer matters.
    """
    if any(not isinstance(value, UUID) for value in (user_id, task_id, command_id)):
        raise ValueError("Boundary retries require canonical identities.")
    with work_transaction():
        authorize(store, user_id)
        task = TaskRun.objects.get(pk=task_id, task_type=TASK_TYPE)
        runs = TaskRun.objects.filter(root_id=task.root_id)
        previous = runs.filter(retry_command_id=command_id).first()
        if previous is not None:
            if previous.parent_id != task_id:
                raise StaleRecordError("Boundary retry selects a different run.")
            if previous.initiated_by_id != user_id:
                raise ValueError("Boundary retry command is already bound.")
            return _status(previous)
        if runs.order_by("-retry_sequence").first().pk != task_id:
            raise StaleRecordError("This start or close has a newer execution.")
        if refusal(boundary_of(task.root_id)) is not None:
            raise StaleRecordError("This start or close no longer needs a retry.")
        return retry_failed(
            run_id=task_id,
            command_id=command_id,
            actor_id=user_id,
            correlation_id=command_id,
            admit=admit_boundary,
        )
