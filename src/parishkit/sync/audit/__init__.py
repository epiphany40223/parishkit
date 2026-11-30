"""Seam for the audit trail (#2215).

``record()`` is the single call site for "who did what". It writes one row
to a minimal append-only table now; #2215 replaces the table and adds
search, export and retention (see the logging spec's Audit) without
changing callers. Details must never hold tokens, secrets or ID-token
contents beyond issuer and subject.
"""

from datetime import datetime
from typing import Any


def record(
    action: str,
    *,
    actor: str = "",
    target: str = "",
    outcome: str = "ok",
    details: dict[str, Any] | None = None,
) -> None:
    """Append one audit record.

    ``action`` is a dotted name such as ``sign_in``; ``actor`` is who did
    it (an administrator's address, ``host`` for host-side commands, or
    empty when unknown); ``outcome`` is ``ok`` or a refusal such as
    ``refused``.
    """
    from .models import AuditRecord

    AuditRecord.objects.create(
        action=action,
        actor=actor,
        target=target,
        outcome=outcome,
        details=details or {},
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
