"""Queue and run a go-live cleanup request in the PostgreSQL tests."""

from datetime import timedelta
from uuid import uuid4

from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.cleanup_requests import begin_cleanup
from parishkit.stewardship.campaigns.cleanup_tasks import TASK_TYPE, cleanup_handler
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.outbox_models import OutboxMessage
from parishkit.stewardship.jobs.queues import WorkQueue

from .outbox_builders import change


def settle_test_receipts(harness):
    """Fixture readiness drains synthetic unsent receipts through their journal.

    This is owner-level test setup, not a runtime cancellation port. Actual MAIL
    admission and provider drainage are independently covered by receipt tests.
    """
    from parishkit.stewardship.jobs.delivery_states import DeliveryAction
    from parishkit.stewardship.jobs.outbox_storage import _status
    from parishkit.stewardship.jobs.storage import _status as task_status
    from parishkit.stewardship.jobs.storage import change_run

    for message in OutboxMessage.objects.filter(
        campaign_id=harness.campaign.pk,
        purpose="receipt",
        mode="testing",
        state="pending",
    ):
        change(_status(message), DeliveryAction.CANCEL_UNSENT)
        task = task_status(message.task)
        change_run(
            run_id=task.run_id,
            action="safe_cancel",
            expected_version=task.version,
            actor_id=uuid4(),
            correlation_id=uuid4(),
            admit=lambda *args: True,
        )


def queued(harness):
    """Admit only synthetic readiness, with actual inventory and gate ownership."""
    # The database's clock, as production uses: its trigger refuses a later time.
    now = database_now()
    with work_transaction():
        settle_test_receipts(harness)
    return begin_cleanup(
        campaign_id=harness.campaign.pk,
        request_key=uuid4(),
        actor_id=uuid4(),
        correlation_id=uuid4(),
        readiness_digest="b" * 64,
        acknowledged_at=now,
        reauthenticated_at=now - timedelta(seconds=1),
        admit=lambda *args: True,
    )


def run(status, *, handlers=None):
    """Run a maintained general worker, not the test journal's admission bypass."""
    return execute_hint(
        status.task_id,
        queue=WorkQueue.GENERAL,
        worker_id=uuid4(),
        handlers=handlers or {TASK_TYPE: cleanup_handler()},
    )
