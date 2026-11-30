"""Creating and replacing module credentials (API keys, service accounts…).

The Credentials page saves through ``save``: the kind turns the form's
fields into one value (``kinds``), the provider check runs if the kind has
one, and only then is the value encrypted and stored. A refused value
leaves the stored one as it was. Every save is audited with the kind and
whether it was checked, never the value.

The page lists what is stored through ``listing`` (facts, never a value),
and ``connect_url`` gives it a kind's connect address (OAuth's Reconnect).
"""

import hashlib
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
    current_keyring,
    get,
    put,
    sealed_of,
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


def fingerprint(value: str) -> str:
    """A short fingerprint of a credential's value: ``SHA256:3f9a…c41e``.

    The first and last four hex digits of the value's SHA-256. Every value
    stored here is a machine-generated secret (an API key, a Slack token,
    a service account's key, an OAuth client secret), far too random to be
    guessed from 32 bits of its hash, so this tells credentials apart and
    matches a copy elsewhere without revealing anything usable.
    """
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    return f"SHA256:{digest[:4]}…{digest[-4:]}"


@dataclass(frozen=True)
class Stored:
    """What the Credentials page shows about one stored record; never a value.

    ``kind_label`` is ``None`` for a secret with no module kind (stored
    with ``secrets.put``, such as the sign-in client secret), which the
    page lists read-only. ``facts`` are the kind's safe facts (a service
    account's address, never its key); ``fingerprint`` is ``None`` when the
    record cannot be read (its key is gone, or it was altered).
    """

    name: str
    label: str
    kind: str
    kind_label: str | None
    facts: dict[str, str]
    checked: bool
    set_by: str
    set_at: datetime
    last_used_at: datetime | None
    key_id: str
    fingerprint: str | None


def _read(row, ring) -> str | None:
    """``row``'s value with the keyring already loaded, or ``None`` if unreadable."""
    sealed = sealed_of(row)
    if ring is None or sealed is None:
        return None
    try:
        return ring.decrypt(row.name, sealed).decode("utf-8")
    except (CredentialUnavailable, UnicodeDecodeError):
        return None


def listing() -> list["Stored"]:
    """Every stored record, by label, as the Credentials page shows it.

    Each value is decrypted here only to compute its fingerprint and its
    kind's facts; neither repeats the value. The keyring is read once, and
    an unusable one makes every record read as unreadable (the page shows
    why in its Encryption keys section).
    """
    from .models import Credential
    from .reencrypt import MALFORMED

    try:
        ring = current_keyring()
    except KeyringError:
        ring = None
    stored = []
    for row in Credential.objects.order_by("label", "name"):
        kind = KINDS.get(row.kind)
        value = _read(row, ring)
        facts: dict[str, str] = {}
        identity = value
        if kind is not None and value is not None:
            try:
                facts = kind.facts(value)
                identity = kind.identity(value)
            except (ValueError, KeyError, TypeError):
                # A value of the wrong shape for its kind (altered, or
                # stored before a kind changed): no facts, the whole value.
                facts, identity = {}, value
        stored.append(
            Stored(
                name=row.name,
                label=row.label or row.name,
                kind=row.kind,
                kind_label=kind.label if kind else None,
                facts=facts,
                checked=row.checked_at is not None,
                set_by=row.set_by,
                set_at=row.set_at,
                last_used_at=row.last_used_at,
                key_id=row.key_id if isinstance(row.key_id, str) else MALFORMED,
                fingerprint=fingerprint(identity) if identity is not None else None,
            )
        )
    return stored


def connect_url(name: str) -> str | None:
    """Where to start the provider's authorization for credential ``name``.

    ``None`` when there is no such credential, its kind has no connect flow
    (``Kind.connect_url``), or the flow cannot start now. The page offers
    Reconnect only when this gives an address (5b renders it).
    """
    from .models import Credential

    row = Credential.objects.filter(name=name).only("kind").first()
    kind = KINDS.get(row.kind) if row is not None else None
    if kind is None or kind.connect_url is None:
        return None
    return kind.connect_url(name)
