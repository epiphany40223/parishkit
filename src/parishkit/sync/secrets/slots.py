"""Credential slots: how modules name the credentials they need (#2213).

A module's manifest declares its slots as ``credentials = {"api": Slot(...)}``
(the module framework, #2216). The administrator binds each slot to a
stored credential on the Credentials page; one credential can fill several
slots. Modules see only:

* ``status(module, slot)`` for their page (never a value);
* ``binding_url(module, slot)``, the Credentials page address to link to;
* ``value_for(module, slot)``, for jobs only.

The Credentials page also uses ``choices``, ``bind`` and ``unbind``, which
are audited without values. This module never imports the module framework
at import time (manifests import ``Slot`` from here); the registry and the
enabled state are read lazily.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlencode

from django.db import transaction
from django.utils import timezone

from parishkit.sync import audit

from . import CredentialUnavailable, get
from .credentials import Summary, summaries
from .kinds import KINDS

# A credential that expires within this is "expiring" (worth a warning).
EXPIRING = timedelta(days=7)
ZERO = timedelta(0)
# The Credentials page (#2213's last slice).
CREDENTIALS_PAGE = "/credentials/"

NOT_SET = "not_set"
VALID = "valid"
EXPIRING_SOON = "expiring"
REFRESH_FAILED = "refresh_failed"
UNREADABLE = "unreadable"
NOT_AUTHORIZED = "not_authorized"


class UnknownSlot(LookupError):
    """The module has no credential slot by that name."""


class SlotUnavailable(Exception):
    """A job asked for a slot's value that cannot be had.

    Not bound, unreadable, or its module is disabled: the message names the
    module and slot, never a value.
    """

    def __init__(self, module: str, slot: str):
        super().__init__(f"The credential for {module} ({slot}) is not available.")


@dataclass(frozen=True)
class Slot:
    """One credential a module needs, as its manifest declares it."""

    kinds: tuple[str, ...]
    label: str
    required: bool = True

    def __post_init__(self):
        """Refuse a slot no credential could ever fill."""
        if not self.kinds or any(kind not in KINDS for kind in self.kinds):
            raise ValueError(f"A slot's kinds must be some of {sorted(KINDS)}.")


@dataclass(frozen=True)
class SlotStatus:
    """A slot's state for a module page; never a value.

    ``state`` is ``not_set`` (nothing bound, or a credential of a kind the
    slot no longer accepts), ``valid``, ``expiring`` (stops working within
    7 days unless an administrator acts), ``refresh_failed`` (a refresh
    failed, or that expiry passed), ``unreadable`` (stored, but its master
    key is lost or replaced) or ``not_authorized`` (an OAuth client the
    provider has not authorized yet).
    ``credential`` is the bound credential's label; ``checked`` is false
    while no provider check has passed ("Not checked").
    """

    state: str
    credential: str | None = None
    expires_at: datetime | None = None
    checked: bool = False


def declared(module: str, slot: str) -> Slot:
    """Return the slot ``module``'s manifest declares as ``slot``.

    Raises ``LookupError``: the registry's own for an unknown module,
    ``UnknownSlot`` for an unknown slot.
    """
    from parishkit.sync.modules import registry

    manifest = registry.get(module)
    found = getattr(manifest, "credentials", {}).get(slot)
    if found is None:
        raise UnknownSlot(f"The {module} module has no credential slot {slot!r}.")
    return found


def _binding(module: str, slot: str):
    """The slot's binding with its credential, or ``None``."""
    from .models import SlotBinding

    return (
        SlotBinding.objects.select_related("credential")
        .filter(module=module, slot=slot)
        .first()
    )


def status(module: str, slot: str) -> SlotStatus:
    """The state of ``module``'s ``slot`` (see ``SlotStatus``)."""
    wanted = declared(module, slot)
    binding = _binding(module, slot)
    if binding is None or binding.credential.kind not in wanted.kinds:
        # Unbound, or bound under a manifest that accepted other kinds.
        return SlotStatus(NOT_SET)
    row = binding.credential
    facts = {
        "credential": row.label or row.name,
        "expires_at": row.expires_at,
        "checked": row.checked_at is not None,
    }
    try:
        value = get(row.name)
    except CredentialUnavailable:
        return SlotStatus(UNREADABLE, **facts)
    left = row.expires_at - timezone.now() if row.expires_at else None
    if row.refresh_failed_at is not None or (left is not None and left <= ZERO):
        return SlotStatus(REFRESH_FAILED, **facts)
    if not KINDS[row.kind].ready(value):
        return SlotStatus(NOT_AUTHORIZED, **facts)
    if left is not None and left < EXPIRING:
        return SlotStatus(EXPIRING_SOON, **facts)
    return SlotStatus(VALID, **facts)


def binding_url(module: str, slot: str) -> str:
    """The Credentials page, opened at ``module``'s ``slot``."""
    return f"{CREDENTIALS_PAGE}?{urlencode({'module': module, 'slot': slot})}"


def choices(module: str, slot: str) -> list[Summary]:
    """The stored credentials whose kind can fill ``module``'s ``slot``."""
    return summaries(declared(module, slot).kinds)


def bind(module: str, slot: str, credential: str, *, actor: str) -> None:
    """Fill ``module``'s ``slot`` with the stored credential ``credential``.

    Raises ``ValueError`` if there is no such credential or its kind does
    not fit the slot. Audited with the names only.
    """
    from .models import Credential, SlotBinding

    wanted = declared(module, slot)
    with transaction.atomic():
        row = Credential.objects.filter(name=credential).first()
        if row is None or row.kind not in wanted.kinds:
            raise ValueError(f"{credential!r} cannot fill the {module} {slot} slot.")
        SlotBinding.objects.update_or_create(
            module=module, slot=slot, defaults={"credential": row, "bound_by": actor}
        )
        audit.record(
            "credential.bound",
            actor=actor,
            target=f"{module}.{slot}",
            details={"credential": row.name, "label": row.label},
        )


def unbind(module: str, slot: str, *, actor: str) -> None:
    """Empty ``module``'s ``slot`` (the credential itself stays stored)."""
    from .models import SlotBinding

    declared(module, slot)
    with transaction.atomic():
        deleted, _ = SlotBinding.objects.filter(module=module, slot=slot).delete()
        if deleted:
            audit.record("credential.unbound", actor=actor, target=f"{module}.{slot}")


def value_for(module: str, slot: str) -> str:
    """The value filling ``module``'s ``slot``, for that module's jobs.

    Raises ``SlotUnavailable`` when the module is disabled, the slot is not
    bound (or bound to a kind it no longer accepts), or its credential
    cannot be read or is not ready (an OAuth client not authorized yet).
    """
    from parishkit.sync.modules import storage

    wanted = declared(module, slot)
    if not storage.is_enabled(module):
        raise SlotUnavailable(module, slot)
    binding = _binding(module, slot)
    fits = binding is not None and binding.credential.kind in wanted.kinds
    try:
        value = get(binding.credential.name) if fits else None
    except CredentialUnavailable:
        value = None
    if value is None or not KINDS[binding.credential.kind].ready(value):
        raise SlotUnavailable(module, slot) from None
    return value
