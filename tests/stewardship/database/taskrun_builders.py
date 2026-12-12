"""Synthetic task run commands for the PostgreSQL task storage tests."""

from uuid import uuid4

from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.storage import change_run, enqueue


def permit(action, status):
    """Synthetic admission only; no operational callback is installed by this PR."""
    assert action and status.root_id
    return True


def new(**kwargs):
    """Give each synthetic logical operation an independent domain request."""
    return enqueue(
        **(
            dict(
                task_type="storage_probe",
                domain_request_id=uuid4(),
                actor_id=uuid4(),
                correlation_id=uuid4(),
                admit=permit,
            )
            | kwargs
        )
    )


def act(status, action, **kwargs):
    """Use a fresh status version and the current worker identity/fence by default."""
    run = TaskRun.objects.get(pk=status.run_id)
    values = dict(
        run_id=status.run_id,
        expected_version=status.version,
        action=action,
        actor_id=run.worker_id,
        correlation_id=uuid4(),
        admit=permit,
    )
    if run.state == "running" and action != "lease_expired":
        values["fence"] = status.fence
    if action == "claim":
        values.update(actor_id=uuid4(), lease_seconds=60)
    if action in ("retryable_failure", "recovery_retry"):
        values["retry_seconds"] = 1
    if action == "lease_expired":
        values["actor_id"] = None
    return change_run(**(values | kwargs))
