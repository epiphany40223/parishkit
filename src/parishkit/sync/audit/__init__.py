"""Seam for the audit trail (#2215).

``record()`` is the single call site for "who did what". It writes one row
synchronously, inside the caller's transaction, so the record commits or
rolls back with the change it records; it is never queued like a log
record (see the logging spec's Audit). Details must never hold tokens,
secrets or ID-token contents beyond issuer and subject.

The table is append-only, enforced by SQLite triggers (see ``models``).
Only retention removes records, through ``retention_gate()``.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any


def record(
    action: str,
    *,
    actor: str = "",
    target: str = "",
    outcome: str = "ok",
    details: dict[str, Any] | None = None,
    module: str = "",
) -> None:
    """Append one audit record.

    ``action`` is a dotted name such as ``sign_in``; ``actor`` is who did
    it (an administrator's address, ``host`` for host-side commands, or
    empty when unknown); ``outcome`` is ``ok`` or a refusal such as
    ``refused``; ``module`` names the module the action was about, if any.
    """
    from .models import AuditRecord

    AuditRecord.objects.create(
        action=action,
        actor=actor,
        target=target,
        outcome=outcome,
        details=details or {},
        module=module,
    )


def last_at(action: str, *, target: str = "") -> datetime | None:
    """When ``action`` on ``target`` was last recorded, or ``None`` if never."""
    from .models import AuditRecord

    return (
        AuditRecord.objects.filter(action=action, target=target)
        .order_by("-at", "-pk")
        .values_list("at", flat=True)
        .first()
    )


@contextmanager
def retention_gate() -> Iterator[None]:
    """Open the audit table's append-only gate for the body; for retention only.

    The triggers refuse every update or delete of an audit record while the
    gate is shut. Retention opens it inside its own ``transaction.atomic()``
    (an ``IMMEDIATE`` transaction, so it holds the write lock) and it is
    shut again before that transaction commits, so no other connection
    ever sees it open. Refused outside an atomic block, where the open gate
    would be committed at once.
    """
    from django.db import connection

    if not connection.in_atomic_block:
        raise RuntimeError("The audit gate opens only inside transaction.atomic().")
    with connection.cursor() as cursor:
        cursor.execute("UPDATE sync_audit_gate SET open = 1 WHERE id = 1")
    try:
        yield
    finally:
        # Shut even when the body failed, so a caller that catches the error
        # and commits never commits an open gate. A transaction already
        # marked for rollback refuses queries, and its rollback shuts it.
        if not connection.needs_rollback:
            with connection.cursor() as cursor:
                cursor.execute("UPDATE sync_audit_gate SET open = 0 WHERE id = 1")
