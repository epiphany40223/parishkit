"""Shared helpers of the remaining Admin command line actions (ADM-11 PR 9).

#2780 retired ``task retry`` and the ``delivery`` commands, which this
module held, in favour of ``pk-admin get``/``post`` on Background work and
Sent mail. What is left is shared by the commands that remain until
their own retirement: ``report-email send-test`` and ``send-now`` admit as
Background work's retry posts do, project their task as a retry's, and
report a guard's refusal as the pages do; ``admin_exports`` does the last.
"""

from dataclasses import dataclass
from uuid import UUID

from .admin_reads import ReadModel, _recheck


@dataclass(frozen=True)
class TaskRetry(ReadModel):
    """A task a command created, or found for its request key.

    ``created`` is false when the key had already made it (a repeat),
    which returns the original unchanged. ``task`` is its run: follow it
    with ``pk-admin get background_task_page task_id=ID``.
    """

    created: bool
    request_key: UUID
    task: dict


def task_retry_model(status, *, created, request_key):
    """The command's projection of a task's ``TaskStatus``."""
    return TaskRetry(
        created=created,
        request_key=request_key,
        task={
            "id": status.run_id,
            "root_id": status.root_id,
            "parent_id": status.parent_id,
            "retry_sequence": status.retry_sequence,
            "type": status.task_type,
            "state": status.state,
        },
    )


# The constraint refusals the pages answer with 409 (stale): a check
# (23514) or a uniqueness conflict (23505) a concurrent change caused.
STALE_STATES = frozenset({"23514", "23505"})


def _raise_stale_on_conflict(error):
    """Report a check or uniqueness refusal as the page does: ``stale_version``.

    The delivery and retry pages answer these with 409 (read again); other
    database errors keep their own classification.
    """
    from django.db import IntegrityError

    from .storage import StaleRecordError

    if isinstance(error, IntegrityError) and (
        getattr(error.__cause__, "sqlstate", None) in STALE_STATES
    ):
        raise StaleRecordError("The record changed; read it again.") from None


def _admit(caller, service, *, activity=True):
    """The page's admission of a retry, recording activity as its post does.

    A session that ended since the command was admitted is exit 5
    (``session_ended``), not the page's refusal. ``activity`` false is the
    read-only admission of a read made before a prompt, which writes
    nothing.
    """
    from .accounts.automation_sessions import SessionUnusable
    from .accounts.sessions import authenticated_admin
    from .jobs.task_retries import background_principal

    try:
        return background_principal(
            caller, service.store, activity=activity, final=not activity
        )
    except PermissionError:
        if authenticated_admin(caller, store=service.store, read_only=True) is None:
            raise SessionUnusable("session_ended") from None
        raise


def _ended_or_raise(caller, service, actor, error):
    """Re-raise a refusal, as exit 5 when the session ended meanwhile."""
    from .accounts.policy import Capability

    _recheck(caller, service.store, actor, Capability.BACKGROUND_WORK)
    raise error
