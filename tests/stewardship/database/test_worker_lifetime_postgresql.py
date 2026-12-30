"""Renewal uses real independent SQL sessions and cannot manufacture outcomes."""

from threading import Event, get_ident
from time import monotonic, sleep
from uuid import uuid4

import pytest
from django.db import connection

from parishkit.stewardship.jobs import lifetime
from parishkit.stewardship.jobs.dispatch import Handler, WorkQueue, execute_hint
from parishkit.stewardship.jobs.lifetime import ExecutionInterrupted
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.source.leases import (
    SourceFenceLost,
    acquire_source,
    release_source,
)
from parishkit.stewardship.source.models import SourceMutationLease

from .test_dispatch_postgresql import queued

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def idle_source_lease():
    """Recreate the migration seed after transaction-test flush removes it."""
    SourceMutationLease.objects.get_or_create(singleton=True)


def run(task, execute, *, admit=None, stop=None):
    """Dispatch a synthetic bounded handler with the actual heartbeat thread."""
    return execute_hint(
        task.run_id,
        queue=WorkQueue.GENERAL,
        worker_id=uuid4(),
        handlers={
            "dispatch_probe": Handler(
                WorkQueue.GENERAL, admit or (lambda *args: True), execute
            )
        },
        stop=stop,
    )


def pulse_notice(monkeypatch):
    """Signal after a genuine committed renewal, without twenty-second tests."""
    notice, threads = Event(), []
    original = lifetime.renew_once

    def renew(execution):
        """Keep the production renewal, only observe its successful completion."""
        renewed = original(execution)
        threads.append(get_ident())
        notice.set()
        return renewed

    monkeypatch.setattr(lifetime, "PULSE_SECONDS", 0.02)
    monkeypatch.setattr(lifetime, "renew_once", renew)
    return notice, threads


def test_heartbeat_runs_outside_work_connection_and_extends_task(monkeypatch):
    """A slow handler owns no transaction while the separate renewal commits."""
    task = queued()
    notice, threads = pulse_notice(monkeypatch)
    settings = connection.settings_dict

    def execute(context):
        """Wait for a heartbeat, then verify progress and explicit completion."""
        with context.control.lock:
            before = TaskRun.objects.get(pk=task.run_id).lease_expires_at
            notice.clear()
        assert not connection.in_atomic_block and notice.wait(5)
        assert TaskRun.objects.get(pk=task.run_id).lease_expires_at > before
        context.check()
        context.transition("complete")

    assert run(task, execute)
    assert threads and all(thread != get_ident() for thread in threads)
    assert connection.settings_dict is settings
    assert TaskRun.objects.get(pk=task.run_id).state == "succeeded"


def test_source_claim_renews_with_task_then_detaches_before_release(monkeypatch):
    """A corpus load may span many pulses without surrendering source ownership."""
    task = queued()
    notice, _ = pulse_notice(monkeypatch)

    def execute(context):
        """Attach only the exact owned lease around the simulated provider call."""
        claim = acquire_source(
            task_id=context.claim.run_id,
            task_fence=context.claim.fence,
            worker_id=context.claim.worker_id,
            phase="full",
        )
        before = SourceMutationLease.objects.get().expires_at
        with context.maintain_source(claim):
            notice.clear()
            assert notice.wait(5)
            assert SourceMutationLease.objects.get().expires_at > before
        release_source(claim)
        notice.clear()
        assert notice.wait(5)
        assert SourceMutationLease.objects.get().owner_id is None
        context.transition("complete")

    assert run(task, execute)
    assert TaskRun.objects.get(pk=task.run_id).state == "succeeded"


def test_revoked_renewal_stops_new_work_and_never_fakes_terminal_state(monkeypatch):
    """A domain gate change fails closed even before the old lease expires."""
    task = queued()
    monkeypatch.setattr(lifetime, "PULSE_SECONDS", 0.02)

    def admit(action, status):
        """Model a fresh gate denying renewal after an initially valid claim."""
        return action == "claim"

    def execute(context):
        """Wait for genuine admission failure, then reject every further effect."""
        assert context.control.failed.wait(5)
        with pytest.raises(ExecutionInterrupted):
            context.check()
        with pytest.raises(ExecutionInterrupted):
            context.transition("complete")

    assert run(task, execute, admit=admit)
    assert TaskRun.objects.get(pk=task.run_id).state == "running"


def test_task_and_source_renewal_roll_back_together_on_source_fence_loss(monkeypatch):
    """A released source lease cannot be covered up by a successful task pulse."""
    task = queued()
    monkeypatch.setattr(lifetime, "PULSE_SECONDS", 0.05)

    def execute(context):
        """Simulate loss after attachment; neither independent lease is revived."""
        claim = acquire_source(
            task_id=context.claim.run_id,
            task_fence=context.claim.fence,
            worker_id=context.claim.worker_id,
            phase="full",
        )
        with context.control.lock, context.maintain_source(claim):
            release_source(claim)
            before = TaskRun.objects.get(pk=task.run_id).lease_expires_at
            with pytest.raises(SourceFenceLost):
                lifetime.renew_once(context)
            assert TaskRun.objects.get(pk=task.run_id).lease_expires_at == before

    assert run(task, execute)


def test_stop_before_claim_leaves_queued_work_available_to_next_worker():
    """Drainage does not claim a new unit just to strand it."""
    task, stop = queued(), Event()
    stop.set()
    assert not run(task, lambda context: pytest.fail("Unexpected execution"), stop=stop)
    assert TaskRun.objects.get(pk=task.run_id).state == "queued"


def test_stop_during_unit_allows_verified_completion_but_not_new_external_work():
    """Current safe effects can commit; a stop signal does not mean cancellation."""
    task, stop = queued(), Event()

    def execute(context):
        """Model SIGTERM while the handler finishes its current bounded unit."""
        stop.set()
        with pytest.raises(ExecutionInterrupted):
            context.check()
        context.transition("complete")

    assert run(task, execute, stop=stop)
    assert TaskRun.objects.get(pk=task.run_id).state == "succeeded"


def test_exception_stops_background_renewal_and_preserves_claim(monkeypatch):
    """The daemon never survives a handler scope continuing to renew dead work."""
    task = queued()
    notice, _ = pulse_notice(monkeypatch)
    controls = []

    def execute(context):
        """Fail after renewal has actually used its independent connection."""
        controls.append(context.control)
        assert notice.wait(5)
        raise RuntimeError("synthetic interruption")

    with pytest.raises(RuntimeError, match="synthetic interruption"):
        run(task, execute)
    assert not controls[0].active
    assert TaskRun.objects.get(pk=task.run_id).state == "running"


def test_renewal_stopped_by_its_lock_limit_is_retried_then_ends_the_task(
    monkeypatch,
):
    """The heartbeat's 2 s lock limit names the task and limit (#293). While
    the last confirmed lease keeps its margin, the timeout is a WARNING with
    outcome retry and the renewal tries again (#386); once it does not, one
    ERROR entry is written and new work is refused, the task still running.

    The lease is shortened so the margin runs out after one retry: claim at
    0, first renewal times out at about 2 s (retry decided at 2 + 2 <= 7,
    which leaves 3 s for a slow machine), the second at about 6 s (6 + 2 > 7,
    not retried).
    """
    from django.db import connections

    from parishkit.stewardship.audit.models import OperationalLog

    task = queued()
    monkeypatch.setattr(lifetime, "PULSE_SECONDS", 0.02)
    monkeypatch.setattr(lifetime, "LEASE_SECONDS", 27)
    blocker = connections["default"].copy(alias="renewal-blocker")
    logged_first = []

    def execute(context):
        """Hold the task row so every renewal waits past its lock limit."""
        with blocker.cursor() as cursor:
            cursor.execute("BEGIN")
            cursor.execute(
                "SELECT id FROM stewardship_task_run WHERE id=%s FOR UPDATE",
                [task.run_id],
            )
            try:
                assert context.control.failed.wait(40)
                # New work is refused first; the entry follows while the task
                # is still running.
                deadline = monotonic() + 15
                while monotonic() < deadline and not logged_first:
                    if OperationalLog.objects.filter(
                        event="task_timed_out", level="ERROR"
                    ).exists():
                        logged_first.append(True)
                    sleep(0.05)
            finally:
                cursor.execute("ROLLBACK")

    try:
        assert run(task, execute)
    finally:
        blocker.close()
    assert logged_first == [True]
    entries = list(
        OperationalLog.objects.filter(event="task_timed_out").order_by("created_at")
    )
    assert [(e.level, e.context["outcome"]) for e in entries] == [
        ("WARNING", "retry"),
        ("ERROR", "failed"),
    ]
    for entry in entries:
        assert entry.context["what"] == "lock_timeout"
        assert entry.context["task_id"] == str(task.run_id)
        assert entry.context["limit_seconds"] == 2
        assert entry.context["elapsed_seconds"] >= 2
    assert TaskRun.objects.get(pk=task.run_id).state == "running"


def test_a_renewal_that_times_out_once_keeps_the_execution(monkeypatch):
    """The work-order lock held past one renewal's limit, then released: the
    timeout is logged as a retry, the next renewal commits, and the handler
    completes its work (#386, M2)."""
    from django.db import connections

    from parishkit.stewardship.audit.models import OperationalLog

    task = queued()
    notice, _ = pulse_notice(monkeypatch)
    blocker = connections["default"].copy(alias="renewal-blocker")
    before = []

    def execute(context):
        """Block renewal until it times out once, then let it through."""
        assert notice.wait(15)
        before.append(TaskRun.objects.get(pk=task.run_id).lease_expires_at)
        with blocker.cursor() as cursor:
            cursor.execute("BEGIN")
            cursor.execute(
                "SELECT id FROM stewardship_task_run WHERE id=%s FOR UPDATE",
                [task.run_id],
            )
            try:
                deadline = monotonic() + 30
                while (
                    monotonic() < deadline
                    and not OperationalLog.objects.filter(
                        event="task_timed_out"
                    ).exists()
                ):
                    sleep(0.05)
            finally:
                cursor.execute("ROLLBACK")
        notice.clear()
        assert notice.wait(30)
        # The renewal after the timeout committed: the lease moved on.
        assert TaskRun.objects.get(pk=task.run_id).lease_expires_at > before[0]
        context.check()
        context.transition("complete")

    try:
        assert run(task, execute)
    finally:
        blocker.close()
    [entry] = OperationalLog.objects.filter(event="task_timed_out")
    assert (entry.level, entry.context["outcome"]) == ("WARNING", "retry")
    assert TaskRun.objects.get(pk=task.run_id).state == "succeeded"


def test_a_renewal_stopped_by_its_statement_limit_is_retried(monkeypatch):
    """A real PostgreSQL statement timeout (SQLSTATE 57014) in the renewal's
    transaction is recognized and retried like a lock timeout (#386, M2).
    The first renewal provokes one with a 1-second limit and a 2-second
    sleep; the next renewal is the production one. The entry names the
    renewal's own 5-second statement limit, which it reports."""
    from django.db import connection as renewal_connection
    from django.db import transaction

    from parishkit.stewardship.audit.models import OperationalLog

    task = queued()
    monkeypatch.setattr(lifetime, "PULSE_SECONDS", 0.02)
    original = lifetime.renew_once
    provoked, renewed = [], Event()

    def renew(execution):
        """Time out once on the renewal's own connection, then renew."""
        if not provoked:
            provoked.append(True)
            with transaction.atomic(), renewal_connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '1s'")
                cursor.execute("SELECT pg_sleep(2)")
        result = original(execution)
        renewed.set()
        return result

    monkeypatch.setattr(lifetime, "renew_once", renew)

    def execute(context):
        """Wait for the retried renewal to commit, then complete."""
        assert renewed.wait(30)
        context.check()
        context.transition("complete")

    assert run(task, execute)
    [entry] = OperationalLog.objects.filter(event="task_timed_out")
    assert entry.level == "WARNING"
    assert (entry.context["what"], entry.context["outcome"]) == (
        "statement_timeout",
        "retry",
    )
    assert entry.context["limit_seconds"] == 5
    assert TaskRun.objects.get(pk=task.run_id).state == "succeeded"


def test_renewal_outliving_its_drain_limit_is_logged(monkeypatch):
    """A renewer that will not drain is recorded before the consumer stops."""
    from parishkit.stewardship.audit.models import OperationalLog

    task = queued()
    renewing = Event()

    def stuck(execution):
        """A renewal still running when the task finishes."""
        renewing.set()
        sleep(1)

    monkeypatch.setattr(lifetime, "PULSE_SECONDS", 0.02)
    monkeypatch.setattr(lifetime, "RENEWAL_DRAIN_SECONDS", 0.1)
    monkeypatch.setattr(lifetime, "renew_once", stuck)
    with pytest.raises(lifetime.RenewalDrainFailure):
        run(task, lambda context: renewing.wait(5))
    entry = OperationalLog.objects.get(event="task_timed_out")
    assert entry.context["what"] == "renewal_drain"
    assert entry.context["task_id"] == str(task.run_id)
    assert entry.context["limit_seconds"] == 0
    sleep(1)
