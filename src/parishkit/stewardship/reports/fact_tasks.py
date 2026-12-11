"""Compiled ordinary fact rebuilds, retaining frozen inputs through crash recovery.

One task root belongs to one demand window. Later hints update the durable demand,
not the running generation. Domain completion and task completion commit together;
an interrupted publication resumes its original generation before newer demand.

The claim step (freezing the window's inputs) runs with bounded row-lock
waits once it holds the work-order lock, and gives its claim back at once
with a clean retry when it cannot proceed, instead of leaving it to wait
out its lease (#3061). A run that fails for good leaves a CRITICAL entry,
so an Administrator is told.
"""

import logging
import time

from django.db import OperationalError, connection

from parishkit.stewardship.audit.schemas import ContextKind, Outcome
from parishkit.stewardship.audit.services import operational
from parishkit.stewardship.audit.timeouts import record_timeout
from parishkit.stewardship.campaigns.work_locks import (
    require_work_order,
    work_transaction,
)
from parishkit.stewardship.jobs.dispatch import Handler, RecoveryPlan
from parishkit.stewardship.jobs.lifetime import LEASE_SECONDS, extend_lease
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.ownership import database_now, lock_task_claim
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.storage import _status
from parishkit.stewardship.observability import Event, emit_failure
from parishkit.stewardship.storage import StorageInvariantError

from .demand import claim_rebuild, complete_rebuild, requested_inputs
from .export_services import admit_campaign
from .fact_fields import rebuild_execution_key
from .facts import FactUnavailable, fact_inputs
from .materialization import materialize_fact_set
from .models import CampaignDailyFactSet, CampaignFactRebuildDemand, FactBuildReceipt
from .recovery import recover_rebuild

TASK_TYPE = "report_facts"
# Attempts one root may make, through lost leases or clean claim-step
# retries alike; the last one that fails fails the run for good.
MAX_ATTEMPTS = 5
# How long the claim step may wait for any one row lock (#3061). The step
# holds the worker's control lock, so the lease renewal thread waits behind
# it: an unbounded wait could outlast the 60-second lease with no heartbeat.
# Its locks are the task, campaign, demand, source snapshot and generation
# rows, so the worst case stays well inside the lease. The bound starts once
# the effect holds the work-order lock; the waits for that lock and the
# control lock before it are not bounded here.
CLAIM_LOCK_SECONDS = 5
# Extra wait before retrying a window that cannot be claimed now (#3061
# review M1). That is usually another live builder holding the exact
# generation, which clears when it finishes. Before #3061 each such attempt
# also sat out its lease, so this keeps the attempts as far apart as they
# were and the competing build as much time to finish. A stopped lock wait
# is a short contention and keeps the plain backoff. An owner that is not
# terminal but holds no live lease still blocks the window; #3064 tracks
# letting claim_rebuild take its generation over.
CONTENTION_SECONDS = LEASE_SECONDS
# SQLSTATE of a statement stopped by lock_timeout.
_LOCK_TIMEOUT = "55P03"


def _retry_delay(attempt):
    """Back off 30 s, 1, 2, 4 minutes ... up to 10 minutes after ``attempt``."""
    return min(30 * 2 ** max(attempt - 1, 0), 600)


def bound_demand(status):
    """Accept persisted task identity only; arbitrary broker metadata has no scope."""
    require_work_order()
    if (
        status.task_type != TASK_TYPE
        or not TaskRun.objects.filter(
            pk=status.run_id,
            root_id=status.root_id,
            task_type=TASK_TYPE,
            domain_request_id=status.domain_request_id,
            state=status.state,
            version=status.version,
            fence=status.fence,
            worker_id=status.worker_id,
        ).exists()
    ):
        raise PermissionError("Fact task ownership is unavailable.")
    demand = CampaignFactRebuildDemand.objects.filter(
        pk=status.domain_request_id
    ).first()
    if demand is None:
        raise PermissionError("Fact task demand is unavailable.")
    return demand


def _generation(status):
    """Recovery uses the root's frozen generation, never the latest requested tuple."""
    demand = bound_demand(status)
    if (
        demand.claimed_generation_id is not None
        and TaskRun.objects.filter(
            pk=demand.claimed_task_id, root_id=status.root_id
        ).exists()
    ):
        return demand.claimed_generation
    return CampaignDailyFactSet.objects.filter(task__root_id=status.root_id).first()


def _completed(status, demand):
    """A receipt survives later fact compaction and exact-generation reuse."""
    return FactBuildReceipt.objects.filter(
        task_id=status.root_id, demand=demand
    ).exists()


def recover_facts(status):
    """Retry immutable local calculations, or acknowledge their committed outcome."""
    return _recovery_plan(status, bound_demand(status))


def _recovery_plan(status, demand):
    """Reuse a freshly bound demand within this same ordered admission transaction."""
    if status.state != "abandoned":
        return None
    if _completed(status, demand):
        return RecoveryPlan("recovery_complete")
    try:
        admit_campaign(demand.campaign_id, mutating=True)
    except PermissionError:
        return None
    if status.attempt >= MAX_ATTEMPTS:
        # Keep the frozen demand/checkpoint for an explicit linked retry. A new
        # root here would discard ownership and silently reset the retry budget.
        return RecoveryPlan("recovery_fail")
    return RecoveryPlan("recovery_retry", _retry_delay(status.attempt))


def admit_facts(action, status):
    """Gate every task effect against current restore/purge/go-live authority."""
    demand = bound_demand(status)
    if action == "lease_expired":
        return True
    if action == "recovery_hint":
        return status.state == "running" or _recovery_plan(status, demand) is not None
    if action.startswith("recovery_"):
        plan = _recovery_plan(status, demand)
        return plan is not None and plan.action == action
    if action == "complete":
        return _completed(status, demand)
    if action in {"retryable_failure", "permanent_failure"}:
        # The claim step gives its claim back (#3061): only unfinished work
        # that is still admitted, and not a window another root has frozen.
        # Only the last allowed attempt may fail for good, and it may not
        # retry, so no caller can spend or stretch the root's budget.
        if _completed(status, demand) or (action == "permanent_failure") != (
            status.attempt >= MAX_ATTEMPTS
        ):
            return False
        admit_campaign(demand.campaign_id, mutating=True)
        return (
            demand.claimed_task_id is None
            or TaskRun.objects.filter(
                pk=demand.claimed_task_id, root_id=status.root_id
            ).exists()
        )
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
    if _completed(status, demand):
        return True
    admit_campaign(demand.campaign_id, mutating=True)
    if action == "explicit_retry_replay":
        # The command is already bound to this persisted run; return its actual
        # status without allocating or reviving work, even after supersession.
        return True
    if demand.claimed_task_id is not None:
        return TaskRun.objects.filter(
            pk=demand.claimed_task_id, root_id=status.root_id
        ).exists()
    if action in {"hint", "claim"}:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT stewardship_exact_priority_v1(%s,%s)",
                (demand.campaign_id, demand.population_scope),
            )
            if cursor.fetchone()[0]:
                return False
    if (
        action == "explicit_retry"
        and not TaskRun.objects.filter(
            pk=status.root_id,
            idempotency_key=str(
                rebuild_execution_key(demand.pk, demand.pending_revision)
            ),
        ).exists()
    ):
        # No inputs were frozen: a newer demand revision is independent work,
        # not authority to revive an obsolete terminal root against that window.
        return False
    return demand.pending_due_at is not None and demand.pending_due_at <= database_now()


def _execute(execution):
    """Freeze once, calculate outside write locks, then release only this revision."""
    if connection.in_atomic_block or not execution.control.active:
        raise StorageInvariantError(
            "Fact rebuilding requires maintained worker lifetime."
        )

    def admit(action, inputs):
        """A storage callback rechecks the actual task and its exact domain inputs."""
        execution.check()
        status = _status(lock_task_claim(execution.claim))
        demand = bound_demand(status)
        admit_campaign(demand.campaign_id, mutating=True)
        if (
            inputs.campaign_id != demand.campaign_id
            or inputs.population_scope != demand.population_scope
        ):
            return False
        if action in {"claim", "create"} or (
            action == "recover" and demand.claimed_generation_id is None
        ):
            return (
                requested_inputs(demand) == inputs
                and demand.claimed_generation_id is None
            )
        generation = _generation(status)
        return generation is not None and fact_inputs(generation) == inputs

    started = time.monotonic()
    try:
        with execution.effect():
            # The timeout entry's elapsed time starts here, where the bound
            # does, not before the work-order lock wait.
            started = _bound_lock_waits()
            status = _status(lock_task_claim(execution.claim))
            demand = bound_demand(status)
            if _completed(status, demand):
                execution.transition("complete")
                return
            if demand.claimed_generation_id is None:
                demand = claim_rebuild(
                    demand.campaign_id,
                    demand.population_scope,
                    execution.claim,
                    admit=admit,
                )
                if demand is None:
                    raise FactUnavailable("Fact rebuild window is no longer claimable.")
            else:
                demand = recover_rebuild(
                    demand.pk,
                    execution.claim,
                    revision=demand.claimed_revision,
                    admit=admit,
                )
            generation = demand.claimed_generation
            revision = demand.claimed_revision
    except (FactUnavailable, OperationalError) as error:
        if isinstance(error, OperationalError) and not _lock_timed_out(error):
            raise
        # Rolled back: nothing of this attempt is frozen or held any more.
        _give_back(execution, error, time.monotonic() - started)
        return
    # Renew the lease before the calculation, so a slow claim step never
    # eats into it, and the task history shows this attempt got past its
    # claim step (#3061).
    extend_lease(execution, LEASE_SECONDS)
    if generation.state != "ready":
        materialize_fact_set(generation.pk, execution.claim, admit=admit)
    with execution.effect():
        task = lock_task_claim(execution.claim)
        FactBuildReceipt.objects.create(
            task_id=task.root_id,
            run=task,
            demand=demand,
            revision=revision,
            task_fence=execution.claim.fence,
            worker_id=execution.claim.worker_id,
            fact_set_id=generation.pk,
            actor_id=execution.claim.worker_id,
            correlation_id=execution.correlation_id,
        )
        complete_rebuild(
            demand.pk, execution.claim, revision=revision, admit=admit, interactive=True
        )
        execution.transition("complete")


def _bound_lock_waits():
    """Stop any one row-lock wait in this transaction after CLAIM_LOCK_SECONDS.

    The work-order lock is already held (the effect's scope takes it first),
    so this bounds only the waits behind writers outside that order. Returns
    the monotonic time the bound began.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT set_config('lock_timeout', %s, true)", [f"{CLAIM_LOCK_SECONDS}s"]
        )
    return time.monotonic()


def _lock_timed_out(error):
    """Whether PostgreSQL stopped ``error``'s statement at its lock_timeout."""
    return getattr(error.__cause__, "sqlstate", None) == _LOCK_TIMEOUT


def _give_back(execution, error, elapsed):
    """Release a claim whose claim step could not proceed, with a clean retry.

    The step stopped at a lock wait, or found its window not claimable now
    (another live builder holds these exact inputs, say). Before #3061 the
    handler raised and the claim sat out its 60-second lease, which the
    task history could not tell from a stall. Now the run goes straight to
    retry_wait with the recovery backoff (plus CONTENTION_SECONDS for an
    unclaimable window), so the history says retryable_failure. The last
    allowed attempt fails the run for good instead (permanent_failure,
    which _after_transition reports).

    The attempt is logged after its transition, with the outcome the run
    really got: a lock wait as a timeout entry (what, limit, elapsed,
    outcome), anything else as a process-log WARNING naming its class. A
    refused transition (another root froze the window, the campaign is no
    longer admitted, or the lease was lost) raises, and the claim ends
    through lease expiry as before; its entry then says failed, not retry.
    """
    attempt = TaskRun.objects.values_list("attempt", flat=True).get(
        pk=execution.claim.run_id
    )
    unclaimable = isinstance(error, FactUnavailable)
    result = None
    try:
        if attempt >= MAX_ATTEMPTS:
            result = execution.transition("permanent_failure")
        else:
            delay = _retry_delay(attempt)
            result = execution.transition(
                "retryable_failure",
                retry_seconds=delay + CONTENTION_SECONDS if unclaimable else delay,
            )
    finally:
        retrying = result is not None and result.state == "retry_wait"
        if unclaimable:
            emit_failure(
                error,
                level=logging.WARNING,
                task_id=execution.claim.run_id,
                name_class=True,
            )
        else:
            record_timeout(
                Event.TASK_TIMED_OUT,
                what="lock_timeout",
                level="WARNING" if retrying else "ERROR",
                task_id=execution.claim.run_id,
                limit_seconds=CLAIM_LOCK_SECONDS,
                elapsed_seconds=elapsed,
                outcome=Outcome.RETRY if retrying else Outcome.FAILED,
            )


def _after_transition(action, status):
    """Say so durably when a rebuild has failed for good (#3061).

    A CRITICAL entry opens the Background task failed incident, its alert
    and the critical-problems banner, as a failed fact verification does.
    It names only the task and its attempts, never facts or exception
    text. It commits with the failing transition, in its transaction.
    """
    if action in {"permanent_failure", "recovery_fail"}:
        operational(
            Event.TASK_FAILED,
            level="CRITICAL",
            schema=ContextKind.FAILURE,
            context={
                "failure": "report_facts",
                "task_id": status.run_id,
                "attempt": status.attempt,
                "outcome": Outcome.FAILED,
            },
        )


def fact_handler(*, scheduler=False):
    """Only the general worker executes calculations; the scheduler reads metadata."""
    if type(scheduler) is not bool:
        raise TypeError("Fact execution requires a compiled service role.")

    def unavailable(execution):
        """A metadata registry is not permission to calculate or publish reports."""
        raise PermissionError("The scheduler cannot build report facts.")

    return Handler(
        WorkQueue.GENERAL,
        admit_facts,
        unavailable if scheduler else _execute,
        recover=recover_facts,
        scope=work_transaction,
        after_transition=_after_transition,
    )
