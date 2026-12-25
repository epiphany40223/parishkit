"""Bounded, fenced intake of critical logs from Python and SQL domain producers."""

from functools import partial
from uuid import UUID, uuid5

from django.db import connection, transaction

from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.audit.schemas import ContextKind, Outcome
from parishkit.stewardship.audit.services import operational
from parishkit.stewardship.campaigns.work_locks import (
    require_work_order,
    work_transaction,
)
from parishkit.stewardship.disk_space import DiskReader
from parishkit.stewardship.observability import Event, correlation, failure_kind_of
from parishkit.stewardship.source.health import (
    admitted_source_scope,
    observe_source_health,
)
from parishkit.stewardship.storage import StorageInvariantError

from .backup_health import needs_backup_observation, observe_backup_health
from .disk_health import needs_disk_observation, observe_disk
from .dispatch import Handler, RecoveryPlan
from .due_work_health import needs_due_work_observation, observe_due_work_health
from .failed_send_health import (
    needs_failed_send_observation,
    observe_failed_sends,
    observe_mail_preparation,
)
from .mail_health import (
    needs_mail_observation,
    observe_follow_up_halt,
    observe_mail_health,
)
from .models import TaskRun
from .operational_models import OperationalLogReceipt
from .operational_sources import critical_log
from .ownership import database_now
from .phases import TaskPhase
from .queues import WorkQueue
from .scheduler import SchedulerGuard
from .storage import enqueue
from .submit_health import needs_submit_observation, observe_submit_health
from .update_health import (
    needs_update_observation,
    observe_update_checks,
    observe_update_failure,
)
from .web_health import needs_web_observation, observe_web_health

TASK_TYPE = "operational_collect"
NAMESPACE = UUID("66b36d0c-07e5-4f86-956e-91e589973b36")
BATCH_SIZE = 50
# The entry a failed health check leaves (#633), by its ``failure`` word. A
# failed source check is CRITICAL, since source health has no other watcher;
# a monitoring defect elsewhere is an ERROR, so it cannot recursively
# generate mail alerts.
HEALTH_CHECKS = {
    "source_health_check": (Event.SOURCE_INVALID, "CRITICAL"),
    "mail_health_check": (Event.TASK_FAILED, "ERROR"),
    "due_work_health_check": (Event.TASK_FAILED, "ERROR"),
    "backup_health_check": (Event.TASK_FAILED, "ERROR"),
    "web_health_check": (Event.TASK_FAILED, "ERROR"),
    "submit_health_check": (Event.TASK_FAILED, "ERROR"),
    "update_health_check": (Event.TASK_FAILED, "ERROR"),
    "disk_health_check": (Event.TASK_FAILED, "ERROR"),
}


def pending_logs():
    """Anti-join exact receipts, never a time cursor that skips late commits."""
    return OperationalLog.objects.filter(level="CRITICAL").exclude(
        pk__in=OperationalLogReceipt.objects.values("log_id")
    )


def _minute_key(now):
    """The intake key for ``now``'s minute: one intake task per clock minute."""
    return uuid5(NAMESPACE, str(int(now.timestamp()) // 60))


def produce_collection(guard):
    """At most one new bounded intake task per minute, independent of campaign gates.

    Returns the task this call allocated, or found under the lock. The only
    write below is enqueueing this minute's task, so once that task exists
    the locked path can write nothing more this minute (#715): the read
    before the lock then returns () without joining the work order. While a
    source scope is admitted (always, in a running parish) intake is wanted
    every minute, so the lock is taken once a minute instead of on every
    loop.
    """
    if not isinstance(guard, SchedulerGuard):
        raise PermissionError("Operational intake requires the owned scheduler.")
    guard.check()
    with transaction.atomic():
        allocated = TaskRun.objects.filter(
            task_type=TASK_TYPE, idempotency_key=str(_minute_key(database_now()))
        ).exists()
    if allocated:
        return ()
    with work_transaction():
        if (
            not pending_logs().exists()
            and admitted_source_scope() is None
            and not needs_mail_observation()
            and not needs_due_work_observation()
            and not needs_backup_observation()
            and not needs_web_observation()
            and not needs_submit_observation()
            and not needs_update_observation()
            and not needs_disk_observation()
            and not needs_failed_send_observation()
        ):
            return ()
        key = _minute_key(database_now())
        task = enqueue(
            task_type=TASK_TYPE,
            domain_request_id=key,
            idempotency_key=key,
            actor_id=None,
            correlation_id=key,
            admit=admit_collection,
        )
        return (task.run_id,)


def _current(status):
    """A task hint never supplies its own type, progress or current fencing proof."""
    require_work_order()
    if status.task_type != TASK_TYPE:
        raise PermissionError("Operational intake task type differs.")
    return TaskRun.objects.get(
        pk=status.run_id,
        root_id=status.root_id,
        task_type=TASK_TYPE,
        domain_request_id=status.domain_request_id,
        state=status.state,
        version=status.version,
        fence=status.fence,
    )


def _completed(row):
    """A bounded batch is complete only with its retained receipts/progress."""
    if (
        row.phase != TaskPhase.VERIFYING.value
        or row.progress_current != row.progress_total
    ):
        return False
    return OperationalLogReceipt.objects.filter(run=row).count() == row.progress_total


def recovery_collection(status):
    """Committed intake is repeat-safe; an interrupted transaction left no receipts."""
    row = _current(status)
    if row.state != "abandoned":
        return None
    if _completed(row):
        return RecoveryPlan("recovery_complete")
    if row.attempt >= 3:
        return RecoveryPlan("recovery_fail")
    return RecoveryPlan("recovery_retry", 30)


def admit_collection(action, status):
    """Operational intake ignores campaign modes, but retains exact Task ownership."""
    require_work_order()
    if status.task_type != TASK_TYPE or not isinstance(status.domain_request_id, UUID):
        return False
    if action == "enqueue":
        return True
    row = _current(status)
    if action == "lease_expired" or action == "heartbeat":
        return True
    if action == "complete":
        return _completed(row)
    if action == "recovery_hint" and row.state == "running":
        return True
    if action.startswith("recovery_"):
        plan = recovery_collection(status)
        return plan is not None and (action == "recovery_hint" or plan.action == action)
    return action in {"hint", "claim", "effect", "progress"}


def _execute(execution, read_disk):
    """Persist one safe page and its acknowledgements under the live execution fence.

    ``read_disk`` gives the server's ``(total, free)`` bytes, or two Nones. It
    is asked before the work order is taken: a disk that hangs then costs this
    task a second, and nothing else waits for it (#3768).
    """
    if connection.in_atomic_block or not execution.control.active:
        raise StorageInvariantError("Operational intake requires maintained ownership.")
    disk = read_disk()
    with execution.effect():
        # Work-order serialization excludes another collector while reading the
        # absent receipts. The producer's log remains immutable and independently
        # durable; notice failure rolls back this entire page, not the source log.
        page = list(
            pending_logs()
            .only("id", "event", "correlation_id")
            .order_by("created_at", "pk")[:BATCH_SIZE]
        )
        for record in page:
            execution.check()
            with correlation(record.correlation_id):
                incident = critical_log(Event(record.event))
                OperationalLogReceipt.objects.create(
                    log=record,
                    incident=incident,
                    incident_version=incident.version,
                    run_id=execution.claim.run_id,
                    fence=execution.claim.fence,
                    worker_id=execution.claim.worker_id,
                    actor_id=execution.claim.worker_id,
                )
        # Each health check runs in its own savepoint: a defect in one must not
        # roll back unrelated alert intake, and a failed sample keeps no
        # partial health effects. The durable entry names the check and the
        # failure's category (#633), never the exception's values.
        for check, observe in (
            ("source_health_check", observe_source_health),
            ("mail_health_check", observe_follow_up_halt),
            ("mail_health_check", observe_mail_health),
            ("mail_health_check", observe_mail_preparation),
            ("mail_health_check", observe_failed_sends),
            ("due_work_health_check", observe_due_work_health),
            ("backup_health_check", observe_backup_health),
            ("web_health_check", observe_web_health),
            ("submit_health_check", observe_submit_health),
            ("update_health_check", observe_update_failure),
            ("update_health_check", observe_update_checks),
            ("disk_health_check", partial(observe_disk, *disk)),
        ):
            event, level = HEALTH_CHECKS[check]
            try:
                with transaction.atomic():
                    observe()
            except Exception as error:
                execution.check()
                operational(
                    event,
                    level=level,
                    schema=ContextKind.FAILURE,
                    context={
                        "failure": check,
                        "failure_kind": failure_kind_of(error),
                        "task_id": execution.claim.run_id,
                        "outcome": Outcome.FAILED,
                    },
                )
        execution.progress(len(page), len(page), phase=TaskPhase.VERIFYING)
        execution.transition("complete")


def collection_handler(*, scheduler=False, paths=None):
    """Schedulers only allocate/recover opaque work; workers consume safe metadata.

    ``paths`` are the deployment's, whose disk the worker measures; without
    them the disk is never judged.
    """
    if type(scheduler) is not bool:
        raise TypeError("Operational intake requires a compiled role.")

    reader = DiskReader()

    def read_disk():
        """The disk now: bounded, never an error (``DiskReader.read``)."""
        return (None, None) if paths is None else reader.read(paths)

    def unavailable(execution):
        """A metadata-only scheduler cannot impersonate an incident consumer."""
        raise PermissionError("The scheduler cannot consume critical logs.")

    return Handler(
        WorkQueue.GENERAL,
        admit_collection,
        unavailable if scheduler else partial(_execute, read_disk=read_disk),
        recover=recovery_collection,
        scope=work_transaction,
    )
