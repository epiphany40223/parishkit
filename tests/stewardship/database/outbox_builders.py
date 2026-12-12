"""Synthetic outbox message commands for the PostgreSQL delivery tests."""

from uuid import uuid4

from parishkit.stewardship.jobs.outbox_storage import change_message


def permit(*args):
    """Synthetic owner proof for internal storage only; no runtime port is granted."""
    return True


def change(status, action, **options):
    """Use the latest optimistic version while keeping each command independent."""
    return change_message(
        **(
            dict(
                message_id=status.message_id,
                action=action,
                command_id=uuid4(),
                expected_version=status.version,
                actor_id=status.worker_id or uuid4(),
                correlation_id=uuid4(),
                admit=permit,
            )
            | options
        )
    )
