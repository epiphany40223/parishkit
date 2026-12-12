"""Claim and deliver Family mail through the real MAIL handlers in tests."""

from uuid import uuid4

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.dispatch import Handler, claim_hint
from parishkit.stewardship.jobs.family_mail_delivery_tasks import delivery_handler
from parishkit.stewardship.jobs.family_mail_dispatch import TASK_TYPE, bound_dispatch
from parishkit.stewardship.jobs.lifetime import maintain_execution
from parishkit.stewardship.jobs.queues import WorkQueue

from .task_logins import task_login


def claim(message):
    """Exercise storage ownership independently of external Workspace credentials."""

    def admitted(action, status):
        bound_dispatch(status)
        return True

    owner = Handler(
        WorkQueue.MAIL, admitted, lambda execution: None, scope=work_transaction
    )
    return claim_hint(
        message.task_id,
        queue=WorkQueue.MAIL,
        worker_id=uuid4(),
        handlers={TASK_TYPE: owner},
    )


def family_owner(harness, path):
    """The installed Family MAIL handler, with its own delivery circuit."""
    return delivery_handler(
        harness.service.store,
        private=harness.rings.private,
        public_origin="http://localhost:8000",
        credential_path=path,
    )


def deliver(harness, path, message, owner=None):
    """Execute the real maintained worker, including connection closure/rebinding.

    Pass ``owner`` to share one handler (and its circuit) across deliveries,
    as the long-lived worker process does.
    """
    owner = owner or family_owner(harness, path)
    with task_login(ServiceRole.MAIL_DISPATCH, exact=True, reconnect=True):
        execution = claim_hint(
            message.task_id,
            queue=WorkQueue.MAIL,
            worker_id=uuid4(),
            handlers={TASK_TYPE: owner},
        )
        with maintain_execution(execution):
            owner.execute(execution)
    return owner
