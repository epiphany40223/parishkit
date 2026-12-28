"""Bounded artifact expiry/crash cleanup, and the discard of ended exports' data.

Exports are point-in-time (#1398): when an export ends, its file is removed
here (one task per attempt), and its saved capture and pins are discarded by
the SQL discard functions of frozen migration 0109 (``produce_discards``).
The request, receipts and audit history stay.
"""

from pathlib import Path
from uuid import uuid4

from django.db import OperationalError, connection
from django.db.models import BooleanField, Exists, Func, OuterRef, Value

from parishkit.config import ConfigError
from parishkit.stewardship.audit.schemas import ContextKind, Outcome
from parishkit.stewardship.audit.services import operational
from parishkit.stewardship.campaigns.read_guards import acquire_campaign_drain
from parishkit.stewardship.campaigns.work_locks import (
    require_work_order,
    work_transaction,
)
from parishkit.stewardship.jobs.dispatch import Handler, RecoveryPlan
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.ownership import lock_task_claim
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.jobs.scheduler import SchedulerGuard
from parishkit.stewardship.jobs.storage import enqueue, retry_failed
from parishkit.stewardship.observability import Event
from parishkit.stewardship.storage import StorageInvariantError

from .artifacts import remove_attempt_artifacts
from .export_models import ExportArtifactCleanup, ExportAttempt
from .export_services import admit_campaign, authorize
from .export_window import apply_to_database

TASK_TYPE = "report_export_cleanup"
MAX_CLEANUP_ATTEMPTS = 5
# Most attempts without a cleanup Task the scheduler lists before its locked
# pass (#715). Normally only a few recent, still published exports lack one;
# past this many it goes straight to the locked query, as before.
UNOWNED_LIMIT = 500


def _attempt(status, *, creating=False):
    """A cleanup task owns one retained attempt, never an arbitrary file UUID."""
    require_work_order()
    attempt = (
        ExportAttempt.objects.select_related("request")
        .filter(pk=status.domain_request_id)
        .first()
    )
    if (
        attempt is None
        or status.task_type != TASK_TYPE
        or (
            not creating
            and not TaskRun.objects.filter(
                pk=status.run_id,
                root_id=status.root_id,
                task_type=TASK_TYPE,
                domain_request_id=attempt.pk,
                version=status.version,
                state=status.state,
                fence=status.fence,
                worker_id=status.worker_id,
            ).exists()
        )
    ):
        raise PermissionError("Export cleanup ownership is unavailable.")
    return attempt


def _complete(attempt):
    """A durable removal receipt is the only proof of cleanup completion."""
    return ExportArtifactCleanup.objects.filter(attempt=attempt).exists()


def _eligible(attempt):
    """A current renderer or unexpired publication always prevents file removal."""
    admit_campaign(attempt.request.campaign_id, mutating=True)
    with connection.cursor() as cursor:
        # The file's end is its window's (#1398), which SQL reads from here;
        # the cleanup receipt's trigger, later on this connection, too.
        apply_to_database(cursor)
        cursor.execute("SELECT stewardship_export_disposable_v1(%s)", (attempt.pk,))
        return cursor.fetchone() == (True,)


def recover_cleanup(status):
    """Retry idempotent removal after a crash, never infer success from task state.

    While its campaign's work is held it stays abandoned, as an export does.
    """
    attempt = _attempt(status)
    if status.state != "abandoned":
        return None
    if _complete(attempt):
        return RecoveryPlan("recovery_complete")
    try:
        eligible = _eligible(attempt)
    except PermissionError:
        return None
    if not eligible:
        return None
    return (
        RecoveryPlan("recovery_fail")
        if status.attempt >= MAX_CLEANUP_ATTEMPTS
        else RecoveryPlan("recovery_retry", 60)
    )


def admit_cleanup(action, status):
    """Only the file-owning worker can create a receipt; scheduler owns hints only."""
    attempt = _attempt(status, creating=action == "enqueue")
    if action == "permanent_failure":
        return status.attempt >= MAX_CLEANUP_ATTEMPTS
    if action == "retryable_failure":
        return status.attempt < MAX_CLEANUP_ATTEMPTS
    if action in {
        "lease_expired",
        "recovery_hint",
    }:
        return True
    if action in {"complete", "recovery_complete"}:
        return _complete(attempt)
    if action in {"recovery_retry", "recovery_fail"}:
        plan = recover_cleanup(status)
        return plan is not None and action == plan.action
    return action in {
        "enqueue",
        "hint",
        "claim",
        "effect",
        "heartbeat",
        "progress",
        "explicit_retry",
        "explicit_retry_replay",
    } and (_complete(attempt) or _eligible(attempt))


def _after_transition(action, status):
    """Persist a privacy-safe critical signal with the owning terminal transition.

    Do not manufacture new automatic roots indefinitely after bounded retries.
    The Admin operational log/task history identifies the failed cleanup; BG-10
    owns notification transport and Phase 5 owns additional report-job controls.
    Only the owning dispatcher invokes this after a real journal transition,
    inside its transaction. Admission probes are pure; a failed transaction
    rolls the alert back together with its state/event changes.
    """
    if action not in {"permanent_failure", "recovery_fail"}:
        return
    _attempt(status)
    if status.state != "failed" or status.attempt < MAX_CLEANUP_ATTEMPTS:
        raise StorageInvariantError("Cleanup exhaustion requires a failed run.")
    operational(
        Event.TASK_FAILED,
        level="CRITICAL",
        schema=ContextKind.FAILURE,
        context={
            "failure": "export_cleanup",
            "task_id": status.run_id,
            "attempt": status.attempt,
            "attempt_limit": MAX_CLEANUP_ATTEMPTS,
            "outcome": Outcome.FAILED,
        },
    )


def retry_cleanup(store, user_id, attempt_id, *, request_key, run_id=None):
    """An Admin may explicitly retry the same bounded cleanup root after repair."""
    with work_transaction():
        principal = authorize(store, user_id)
        if "administrator" not in principal.roles:
            raise PermissionError("Export cleanup requires an Administrator.")
        attempt = ExportAttempt.objects.select_related("request").get(pk=attempt_id)
        admit_campaign(attempt.request.campaign_id, mutating=True)
        # Production uses the one canonical enqueue key per attempt. Scope all
        # retry selection and replay to that root, like the TaskRun journal does.
        root = TaskRun.objects.get(
            task_type=TASK_TYPE,
            domain_request_id=attempt.pk,
            idempotency_key=str(attempt.pk),
            retry_sequence=0,
        )
        runs = root.chain_runs
        if run_id is None:
            previous = runs.filter(retry_command_id=request_key).first()
            latest = runs.order_by("-retry_sequence").first()
            run_id = previous.parent_id if previous is not None else latest.pk
        elif not runs.filter(pk=run_id).exists():
            raise PermissionError("This run does not belong to the cleanup root.")
        return retry_failed(
            run_id=run_id,
            command_id=request_key,
            actor_id=user_id,
            correlation_id=uuid4(),
            admit=admit_cleanup,
        )


def cleanup_handler(root=None):
    """Filesystem ownership is compiled by runtime; schedulers receive no root."""
    if root is not None and (not isinstance(root, Path) or not root.is_absolute()):
        raise ValueError("Export cleanup requires an admitted absolute reports root.")

    def execute(execution):
        """Drain readers before exact-file removal and atomically record its receipt."""
        if root is None:
            raise PermissionError("The scheduler cannot remove export files.")
        # Filesystem removal is only an unlink of at most two known files, not
        # content I/O. Keep the exclusive read barrier through receipt commit.
        try:
            with execution.effect():
                task = TaskRun.objects.get(pk=execution.claim.run_id)
                attempt = ExportAttempt.objects.select_related("request").get(
                    pk=task.domain_request_id
                )
                if not _complete(attempt):
                    acquire_campaign_drain(
                        [attempt.request.campaign_id], wait_seconds=5
                    )
                    execution.check()
                    lock_task_claim(execution.claim)
                    if not _eligible(attempt):
                        raise PermissionError("Export cleanup is no longer admitted.")
                    remove_attempt_artifacts(
                        root, attempt.request.campaign_id, attempt.pk
                    )
                    ExportArtifactCleanup.objects.create(
                        attempt=attempt,
                        task=task,
                        fence=execution.claim.fence,
                        actor_id=execution.claim.worker_id,
                    )
                execution.transition("complete")
        except (ConfigError, OperationalError):
            task = TaskRun.objects.get(pk=execution.claim.run_id)
            exhausted = task.attempt >= MAX_CLEANUP_ATTEMPTS
            execution.transition(
                "permanent_failure" if exhausted else "retryable_failure",
                **({} if exhausted else {"retry_seconds": 60}),
            )

    return Handler(
        WorkQueue.GENERAL,
        admit_cleanup,
        execute,
        recover=recover_cleanup,
        scope=work_transaction,
        after_transition=_after_transition,
    )


def _unowned():
    """Attempts that no cleanup Task owns yet (a plain indexed anti-join)."""
    existing = TaskRun.objects.filter(
        task_type=TASK_TYPE, domain_request_id=OuterRef("pk")
    )
    return ExportAttempt.objects.filter(~Exists(existing))


def _candidates():
    """Unowned attempts whose files are disposable under an admitted campaign."""
    return (
        _unowned()
        .alias(
            disposable=Func(
                "pk",
                function="stewardship_export_disposable_v1",
                output_field=BooleanField(),
            ),
            admitted=Func(
                "request__campaign_id",
                Value(True),
                function="stewardship_export_admitted_v1",
                output_field=BooleanField(),
            ),
        )
        .filter(disposable=True, admitted=True)
    )


def produce_cleanup(guard, *, limit=20):
    """Bound candidates before enqueue; one root per attempt prevents retry storms.

    Before the work-order lock (#715), list the attempts no cleanup Task owns
    yet: the locked path can only enqueue one of them. With none, or none of
    them disposable and admitted, it is skipped. The SQL admission functions
    run only for the listed rows; evaluating them for every attempt on every
    loop was most of this producer's idle cost.
    """
    if (
        not isinstance(guard, SchedulerGuard)
        or type(limit) is not int
        or not 1 <= limit <= 100
    ):
        raise TypeError("Export cleanup requires an owned bounded scheduler input.")
    if connection.in_atomic_block:
        raise StorageInvariantError("Export cleanup production owns its transaction.")
    guard.check()
    with connection.cursor() as cursor:
        apply_to_database(cursor)
    unowned = list(_unowned().values_list("pk", flat=True)[: UNOWNED_LIMIT + 1])
    if not unowned or (
        len(unowned) <= UNOWNED_LIMIT
        and not _candidates().filter(pk__in=unowned).exists()
    ):
        return ()
    with work_transaction():
        candidates = (
            _candidates().select_related("request").order_by("created_at", "pk")[:limit]
        )
        result = []
        for attempt in candidates:
            guard.check()
            try:
                admit_campaign(attempt.request.campaign_id, mutating=True)
            except PermissionError:
                continue
            result.append(
                enqueue(
                    task_type=TASK_TYPE,
                    domain_request_id=attempt.pk,
                    actor_id=None,
                    correlation_id=attempt.pk,
                    idempotency_key=attempt.pk,
                    admit=admit_cleanup,
                )
            )
        return tuple(result)


# How often the scheduler discards ended exports' saved data, in seconds. An
# export's data goes within about this long of its end.
DISCARD_INTERVAL_SECONDS = 60
# Exports of each kind per discard transaction: few, so the work order and
# the capture rows are held only briefly; the next pass takes the rest.
DISCARD_BATCH = 10
# The batch's own SQL limits, so it never holds up other work for long; a
# batch stopped by either is logged (what, limit, elapsed) and rolled back,
# and the next pass tries again.
DISCARD_LIMITS = {"statement_timeout": 10, "lock_timeout": 2}
_last_discard = [None]


def produce_discards(guard, *, batch=DISCARD_BATCH, clock=None):
    """Discard the saved data of ended exports, a small batch at a time.

    When an export ends (its window is over, it was cancelled, or a failed
    one was not retried within one window; ``export_window``), its capture's
    document is cleared, its fact and source pins are released and its link
    to a fact generation is cleared, in SQL
    (``stewardship_export_discard_due_v1``, frozen migration 0109), which
    rechecks that each export has ended and records each discard. The
    scheduler runs this as its own producer (``runtime_process``), so a
    failing discard never stops expired files' cleanup; it runs at most once
    a minute, failed or not, and returns no tasks.

    A cheap unlocked check comes first; only when something is due does it
    take the work order, as a retry does, so a retry and a discard never
    race. The batch has its own statement and lock limits: one stopped by
    either is recorded as a timeout and rolled back. An export the SQL could
    not discard this time is skipped there, and the batch writes how many as
    a WARNING operational log entry; candidates are drawn in random order,
    so one that keeps failing cannot hold back the rest.
    """
    import time

    from parishkit.stewardship.audit.timeouts import record_timeout
    from parishkit.stewardship.jobs.broker import sql_timeout_kind

    if not isinstance(guard, SchedulerGuard):
        raise TypeError("Export discards require an owned scheduler input.")
    now = (clock or time.monotonic)()
    if (
        _last_discard[0] is not None
        and now - _last_discard[0] < DISCARD_INTERVAL_SECONDS
    ):
        return ()
    # Before the work: a pass that fails waits a minute like any other.
    _last_discard[0] = now
    guard.check()
    with connection.cursor() as cursor:
        apply_to_database(cursor)
        cursor.execute(
            "SELECT (public.stewardship_export_discard_due_v1(0)->>'pending')::boolean"
        )
        if not cursor.fetchone()[0]:
            return ()
    started = time.monotonic()
    try:
        with work_transaction(), connection.cursor() as cursor:
            for kind, seconds in DISCARD_LIMITS.items():
                cursor.execute(f"SET LOCAL {kind} = '{seconds}s'")
            cursor.execute(
                "SELECT public.stewardship_export_discard_due_v1(%s)", [batch]
            )
    except Exception as error:
        kind = sql_timeout_kind(error)
        if kind not in DISCARD_LIMITS:
            raise
        record_timeout(
            Event.TASK_TIMED_OUT,
            what=kind,
            level="WARNING",
            bind_task=False,
            limit_seconds=DISCARD_LIMITS[kind],
            elapsed_seconds=time.monotonic() - started,
        )
        return ()
    return ()
