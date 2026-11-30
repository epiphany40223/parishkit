"""Creating, replacing, deleting and revealing module credentials.

The Credentials page saves through ``save``: the kind turns the form's
fields into one value (``kinds``), the provider check runs if the kind has
one, and only then is the value encrypted and stored. A refused value
leaves the stored one as it was. Every save is audited with the kind and
whether it was checked, never the value.

``delete`` removes a credential no slot of an owner that is on uses, and
unbinds the slots of modules that are off with it; ``reveal`` hands the
credential's own page its value after a fresh sign-in. Both are audited
with the name and label only, every refusal included, with its reason.

The page lists what is stored through ``listing`` (facts, never a value),
and ``connect_url`` gives it a kind's connect address (OAuth's Reconnect).
"""

import hashlib
import secrets as stdlib_secrets
from collections.abc import Callable, Mapping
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
STALE = "version"
DELETED = "This credential was deleted while you were editing it."
REPLACED = "Someone replaced this credential after you opened this page."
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
    based_on: datetime | None = None,
) -> tuple[str | None, dict[str, str]]:
    """Create (``name`` is ``None``) or replace a credential of ``kind``.

    Returns ``(name, {})`` when saved, or ``(None, errors)`` keyed by field
    name (``label``, a kind's field, ``check`` for the provider's refusal,
    ``keyring`` when nothing can be stored now, ``credential`` when the one
    being replaced was deleted meanwhile, ``version`` when it was replaced
    since ``based_on``, the ``set_at`` the form showed). Nothing changes
    unless it returns no errors. A replacement keeps what the kind carries
    over from the stored value (an OAuth client's tokens, when its ID is
    unchanged).

    ``based_on`` is checked again inside the write transaction, after the
    provider check (which runs outside it, so no network call holds the
    database's write lock): a replacement saved meanwhile is never
    overwritten (UI-R-004).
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
        if based_on is not None:
            now_at = (
                Credential.objects.filter(name=name)
                .values_list("set_at", flat=True)
                .first()
            )
            if now_at is None:
                return None, {GONE: DELETED}
            if now_at != based_on:
                return None, {STALE: REPLACED}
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


def listing(name: str | None = None) -> list["Stored"]:
    """Every stored record (or only ``name``), by label, as the page shows it.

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
    rows = Credential.objects.order_by("label", "name")
    if name is not None:
        rows = rows.filter(name=name)
    for row in rows:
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


def stored(name: str) -> "Stored | None":
    """What the page shows about credential ``name``, or ``None`` if none."""
    found = listing(name)
    return found[0] if found else None


class InUse(Exception):
    """Delete refused: slots whose owner is on use the credential.

    ``uses`` lists them (``slots.Use``), so the page can say who.
    """

    def __init__(self, uses: list):
        super().__init__("The credential is in use.")
        self.uses = uses


class Gone(LookupError):
    """Delete refused: no module credential has that name (any more)."""


class OutOfDate(Exception):
    """Delete refused: the credential or its slots changed since it was asked."""


def delete(
    name: str,
    *,
    actor: str,
    unchanged: Callable[[datetime, list], bool] | None = None,
) -> list:
    """Delete module credential ``name``; return the slots it was unbound from.

    Refused with ``Gone`` (a ``LookupError``) when there is no such module
    credential (a secret with no module kind, such as the sign-in client
    secret, is never deleted here); with ``OutOfDate`` when ``unchanged``
    (given the credential's ``set_at`` and the slots it fills) says the
    request was based on something else (UI-R-004, the page's dialog
    version); and with ``InUse`` while a slot whose owner is on uses it
    (the core's slots always count). The checks run under the write
    transaction (SQLite's write lock), so a module turned on or a slot
    bound meanwhile is seen. The slots of modules that are off are unbound
    in the same transaction as the delete, so none is left pointing at
    nothing.

    Every attempt is audited as ``credential.deleted`` with the label and
    each slot unbound (module and slot names only); a refusal with its
    ``reason`` code (``gone``, ``out_of_date``, ``in_use``) and, in use,
    the slots using it. Never a value. ``last_used_at`` is left alone: a
    delete is not a use.
    """
    from .models import Credential, SlotBinding
    from .slots import uses

    with transaction.atomic():
        row = Credential.objects.filter(name=name, kind__in=tuple(KINDS)).first()
        bound = uses().get(name, []) if row is not None else []
        busy = [use for use in bound if use.on]
        # Only a module credential's label: a secret with no module kind
        # is not this page's to describe.
        details: dict = {"label": row.label if row is not None else ""}
        if row is None:
            refusal = Gone(f"No module credential is called {name!r}.")
            details["reason"] = "gone"
        elif unchanged is not None and not unchanged(row.set_at, bound):
            refusal = OutOfDate("The credential or its slots changed.")
            details["reason"] = "out_of_date"
        elif busy:
            refusal = InUse(busy)
            details["reason"] = "in_use"
            details["in_use"] = [
                {"module": use.owner, "slot": use.slot} for use in busy
            ]
        else:
            SlotBinding.objects.filter(credential=row).delete()
            row.delete()
            details["unbound"] = [
                {"module": use.owner, "slot": use.slot} for use in bound
            ]
            audit.record(
                "credential.deleted", actor=actor, target=name, details=details
            )
            return bound
        audit.record(
            "credential.deleted",
            actor=actor,
            target=name,
            outcome="refused",
            details=details,
        )
    # Raised after the block, so the refusal's audit record is kept.
    raise refusal


class RevealRefused(Exception):
    """Reveal refused; ``code`` says why, the message says it in words."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


NOT_RECENT = (
    "Sign in again to reveal it: revealing needs you to confirm who you are "
    "at sign-in within the last 5 minutes."
)
NOT_REVEALABLE = "This credential can't be revealed."
UNREADABLE = (
    "This credential can't be read: its master key is missing or it was "
    "altered. Replace it, or restore the key on the host."
)


def reveal(name: str, *, actor: str, recent: bool) -> str:
    """Return credential ``name``'s value for its own page; audited.

    ``recent`` is whether the administrator authenticated afresh at the
    provider within the last 5 minutes
    (``accounts.sessions.reauthenticated_recently``): the store knows
    nothing of sessions, so the page says. Refused with ``RevealRefused``
    when it is not recent, when the credential is not a module credential
    or its kind is not revealable (an OAuth client: its tokens are never
    shown), or when it cannot be read. Every attempt is audited as
    ``credential.revealed`` with the label only (a refusal with its reason
    code), never the value. Reading it is not a use: ``last_used_at`` stays.
    """
    from .models import Credential

    row = Credential.objects.filter(name=name).first()
    kind = KINDS.get(row.kind) if row is not None else None
    value = refusal = None
    if kind is None or not kind.revealable:
        refusal = RevealRefused("not_revealable", NOT_REVEALABLE)
    elif not recent:
        refusal = RevealRefused("not_recent", NOT_RECENT)
    else:
        try:
            value = get(name)
        except CredentialUnavailable:
            value = None
        if value is None:
            refusal = RevealRefused("unreadable", UNREADABLE)
    details = {"label": row.label if row is not None else ""}
    if refusal is not None:
        details["reason"] = refusal.code
    audit.record(
        "credential.revealed",
        actor=actor,
        target=name,
        outcome="refused" if refusal else "ok",
        details=details,
    )
    if refusal is not None:
        raise refusal
    return value


def shown_fields(name: str) -> dict[str, str]:
    """The stored values of credential ``name``'s non-secret fields.

    The Replace form starts from them (``Kind.shown``: an OAuth client's
    ID, the address a service account acts as); never a secret. Empty when
    the credential cannot be read or has no module kind.
    """
    from .models import Credential

    row = Credential.objects.filter(name=name).only("kind").first()
    kind = KINDS.get(row.kind) if row is not None else None
    if kind is None:
        return {}
    try:
        value = get(name)
        return kind.shown(value) if value is not None else {}
    except (CredentialUnavailable, ValueError, KeyError, TypeError):
        return {}
