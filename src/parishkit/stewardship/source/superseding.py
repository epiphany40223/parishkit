"""Retire refresh requests for data that is no longer needed, and find the one to
ask for again once that data is needed after all (#4198)."""

from uuid import UUID, uuid5

from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
from parishkit.stewardship.audit.services import record_action
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.models import NONTERMINAL_STATES, TaskRun
from parishkit.stewardship.jobs.storage import _locked, _status, change_run

from .models import SourceCurrent
from .outcomes import (
    admit_refresh_metadata,
    read_attempts_drained,
    scope_fingerprint,
    superseding_digest,
)
from .refresh_models import SourceRefreshCommand, SourceRefreshRequest
from .requests import TASK_TYPE


def cancel_superseded_refresh(run_id, *, worker_id):
    """Cancel only waiting/abandoned old-window work with drained-read proof.

    The scanner calls this before attempting a stale hint. A live running owner
    is never impersonated; ordinary lease-expiry recovery fences it first.
    Current-window holds, completed observations and unrelated tasks are not
    cancellation evidence. Neither the request nor historical staging is deleted.
    """
    if not isinstance(run_id, UUID) or not isinstance(worker_id, UUID):
        raise TypeError("Source cancellation requires canonical worker/task IDs.")
    original = TaskRun.objects.filter(pk=run_id, task_type=TASK_TYPE).first()
    if original is None:
        return False
    with work_transaction(), _locked(original.correlation_id, root_id=original.root_id):
        row = TaskRun.objects.select_for_update().get(pk=run_id)
        if row.state not in {"queued", "retry_wait", "abandoned"}:
            return False
        status = _status(row)
        digest = superseding_digest(status)
        if digest is None or not read_attempts_drained(status):
            return False
        change_run(
            run_id=row.pk,
            expected_version=row.version,
            action="recovery_cancel" if row.state == "abandoned" else "safe_cancel",
            actor_id=worker_id,
            correlation_id=row.correlation_id,
            admit=admit_refresh_metadata,
        )
        request = SourceRefreshRequest.objects.get(pk=row.domain_request_id)
        record_action(
            Action.SOURCE_SUPERSEDED,
            actor_kind=ActorKind.SYSTEM,
            actor_id=worker_id,
            subject_id=row.pk,
            context={
                "source_fingerprint": scope_fingerprint(
                    request.organization_id, request.window_digest
                ),
                "candidate_fingerprint": digest,
                "outcome": Outcome.CANCELLED,
            },
        )
        return True


# Names the one command that may ask again after a request (``refresh_to_repeat``).
_AGAIN = UUID("5b0f4a53-0d0b-4a0e-9a53-6f0c1f1f4198")


def refresh_to_repeat(scope, organization_id, window_digest):
    """The command ID that asks again for data the draft needs once more, or None.

    A scheduled slot is asked for once for each scope of the data (tenant and
    window). A draft that leaves a scope and comes back to it the same day
    (Financial stewardship off and on) has had its slot, so nothing would read the
    scope again before the next slot (#4198). It is asked for again only while

    - the data in use was read for another scope;
    - no refresh for this scope waits or runs; and
    - the newest one for it was overtaken by a change of scope: it was cancelled,
      which only a superseded refresh is (``admit_refresh_metadata``), or it
      succeeded, and a refresh for another scope replaced its data since.

    One that failed, or that the drop check refused, is not repeated. The ID is
    made from that newest request, so each request is repeated at most once, however
    often, by whichever scheduler and on whatever clock this is asked. (After the
    clock was set back, an earlier request can look newer than one that failed, and
    gets its one repeat.) Only a draft's scope can change and change back
    (``structural_edit_admitted``). Reads only.
    """
    if scope.campaign is None or scope.campaign.state != "draft":
        return None
    in_use = SourceCurrent.objects.values_list(
        "snapshot__cursor__window_digest", flat=True
    ).first()
    if in_use == window_digest:
        return None
    requests = SourceRefreshRequest.objects.filter(
        organization_id=organization_id, window_digest=window_digest, kind="full"
    )
    newest = requests.order_by("-created_at", "-id").first()
    if newest is None:
        return None
    runs = TaskRun.objects.filter(root_id__in=requests.values("task_root_id"))
    if runs.filter(state__in=NONTERMINAL_STATES).exists():
        return None
    state = (
        TaskRun.objects.filter(root_id=newest.task_root_id)
        .order_by("-retry_sequence")
        .values_list("state", flat=True)
        .first()
    )
    command_id = uuid5(_AGAIN, str(newest.pk))
    if (
        state not in {"cancelled", "succeeded"}
        or SourceRefreshCommand.objects.filter(pk=command_id).exists()
    ):
        return None
    return command_id
