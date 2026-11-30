"""Creating and replacing module credentials (API keys, service accounts…).

The Credentials page saves through ``save``: the kind turns the form's
fields into one value (``kinds``), the provider check runs if the kind has
one, and only then is the value encrypted and stored. A refused value
leaves the stored one as it was. Every save is audited with the kind and
whether it was checked, never the value.
"""

import secrets as stdlib_secrets
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from parishkit.sync import audit

from . import (
    MAX_VALUE_BYTES,
    CredentialUnavailable,
    KeyringError,
    get,
    put,
    store_problem,
)
from .kinds import KINDS, CheckFailed, InvalidValue, run_check

# Field names for errors that belong to the whole form, not one input.
LABEL = "label"
CHECK = "check"
KEYRING = "keyring"
GONE = "credential"
DELETED = "This credential was deleted while you were editing it."
MAX_LABEL = 200


@dataclass(frozen=True)
class Summary:
    """What the Credentials page may show about one credential."""

    name: str
    label: str
    kind: str
    checked: bool
    set_by: str
    set_at: datetime


def new_name(kind: str) -> str:
    """A fresh internal name for a credential of ``kind``.

    The name is bound into the ciphertext and never changes, so it is not
    the label (which can); a random suffix keeps it unique.
    """
    return f"{kind.replace('_', '-')}.{stdlib_secrets.token_hex(6)}"


def save(
    kind: str,
    fields: Mapping[str, str],
    *,
    label: str,
    actor: str,
    name: str | None = None,
) -> tuple[str | None, dict[str, str]]:
    """Create (``name`` is ``None``) or replace a credential of ``kind``.

    Returns ``(name, {})`` when saved, or ``(None, errors)`` keyed by field
    name (``label``, a kind's field, ``check`` for the provider's refusal,
    ``keyring`` when nothing can be stored now, ``credential`` when the one
    being replaced was deleted meanwhile). Nothing changes unless it
    returns no errors. A replacement keeps what the kind carries over from
    the stored value (an OAuth client's tokens, when its ID is unchanged).
    """
    from .models import Credential

    errors: dict[str, str] = {}
    label = " ".join(label.split())
    if not label or len(label) > MAX_LABEL:
        errors[LABEL] = f"Enter a name for this credential (up to {MAX_LABEL} letters)."
    existing = Credential.objects.filter(name=name).first() if name else None
    if name and existing is None:
        # Deleted by someone else since the form was opened.
        return None, {GONE: DELETED}
    if existing is not None and existing.kind != kind:
        raise ValueError("Only an existing credential of the same kind is replaced.")
    try:
        value = KINDS[kind].build(fields)
    except InvalidValue as exc:
        errors[exc.field] = str(exc)
        value = None
    if value is not None and len(value.encode("utf-8")) > MAX_VALUE_BYTES:
        errors[KINDS[kind].fields[0].name] = "This is too long to be a credential."
    if not errors and (problem := store_problem()):
        errors[KEYRING] = problem
    if errors:
        return None, errors
    try:
        checked = run_check(kind, value)
    except CheckFailed as exc:
        # The provider said no: keep whatever is stored now.
        return None, {CHECK: str(exc)}
    if existing:
        try:
            old = get(name)
        except CredentialUnavailable:
            old = None  # unreadable: nothing to carry over
        if old is not None:
            value = KINDS[kind].carry(old, value)
    name = name or new_name(kind)
    with transaction.atomic():
        try:
            put(
                name,
                value,
                actor=actor,
                replace_only=existing is not None,
                kind=kind,
                label=label,
                checked_at=timezone.now() if checked else None,
                expires_at=KINDS[kind].expires_at(value),
                refresh_failed_at=None,
            )
        except KeyringError as exc:
            transaction.set_rollback(True)
            return None, {KEYRING: str(exc)}
        except LookupError:
            transaction.set_rollback(True)
            return None, {GONE: DELETED}
        audit.record(
            "credential.replaced" if existing else "credential.created",
            actor=actor,
            target=name,
            details={"kind": kind, "label": label, "checked": checked},
        )
    return name, {}


def summaries(kinds: tuple[str, ...] | None = None) -> list[Summary]:
    """Module credentials (of ``kinds``, or all), by label: never a value."""
    from .models import Credential

    rows = Credential.objects.filter(kind__in=kinds or tuple(KINDS))
    return [
        Summary(
            row.name,
            row.label or row.name,
            row.kind,
            row.checked_at is not None,
            row.set_by,
            row.set_at,
        )
        for row in rows.order_by("label", "name")
    ]
