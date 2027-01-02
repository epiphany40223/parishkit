"""Credential slots: how modules name the credentials they need (#2213).

A module's manifest declares its slots as ``credentials = {"api": Slot(...)}``
(the module framework, #2216). The administrator binds each slot to a
stored credential on the Credentials page; one credential can fill several
slots. Modules see only:

* ``status(module, slot)`` for their page (never a value);
* ``binding_url(module, slot)``, the Credentials page address to link to;
* ``value_for(module, slot)``, for jobs only.

The pages' lookups get a value through ``value_for_lookup``, which needs a
signed-in administrator.

Sync itself owns slots too: the owner ``core`` declares them here
(``CORE_SLOTS``), not in a manifest, and is always on; no module may be
called ``core`` (``modules.manifest.RESERVED``).

The Credentials page also uses ``all_slots``, ``bindings``, ``choices``,
``bind`` and ``unbind``; binding is audited without values. This module
never imports the module framework at import time (manifests import
``Slot`` from here); the registry and the enabled state are read lazily.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlencode

from django.db import DatabaseError, connection, transaction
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
# ``last_used_at`` moves at most this often, so a busy job does not write
# on every read.
USE_INTERVAL = timedelta(minutes=1)
# How long recording a use may wait for SQLite's write lock, in ms: the
# read it follows must never wait on it.
USE_WAIT_MS = 100
LOGGER = logging.getLogger(__name__)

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
    while no provider check has passed ("Not checked"). ``stale_kind`` is
    set only on a ``not_set`` slot that is still bound, to a credential of
    a kind it no longer accepts: that credential's kind, so the page can
    say why the slot needs another one.
    """

    state: str
    credential: str | None = None
    expires_at: datetime | None = None
    checked: bool = False
    stale_kind: str | None = None


# The owner of Sync's own slots, and how the Credentials page names it.
CORE = "core"
CORE_LABEL = "Sync itself"
# Sync's own slots (credential-store spec, "Slots and binding"): the core
# is always on, so these are never refused for a disabled owner.
CORE_SLOTS = {
    "parishsoft": Slot(("api_key",), "ParishSoft connection"),
}


@dataclass(frozen=True)
class Owned:
    """One slot with its owner, for the Credentials page.

    ``owner`` is ``core`` or a module's name, ``owner_label`` what the page
    calls it, and ``on`` whether it is enabled (the core always is).
    """

    owner: str
    owner_label: str
    on: bool
    name: str
    slot: Slot


def all_slots() -> Iterator[Owned]:
    """Every declared slot: the core's first, then each module's, by name."""
    from parishkit.sync.modules import registry, storage

    for name, slot in sorted(CORE_SLOTS.items()):
        yield Owned(CORE, CORE_LABEL, True, name, slot)
    for manifest in sorted(registry.all(), key=lambda manifest: manifest.name):
        if not manifest.credentials:
            continue
        on = storage.is_enabled(manifest.name)
        for name, slot in sorted(manifest.credentials.items()):
            yield Owned(manifest.name, manifest.title, on, name, slot)


@dataclass(frozen=True)
class Use:
    """One slot a stored credential fills, as Delete judges it.

    ``on`` is whether the slot's owner is on: the core always is, a module
    when it is enabled. A binding left by a module that is no longer
    installed is named by its module and slot, and counts as on while its
    stored state still says enabled (the cautious reading).
    """

    owner: str
    owner_label: str
    on: bool
    slot: str
    slot_label: str


def uses() -> dict[str, list[Use]]:
    """Every binding, grouped by the bound credential's name."""
    from parishkit.sync.modules import storage

    known = {(owned.owner, owned.name): owned for owned in all_slots()}
    found: dict[str, list[Use]] = {}
    for (owner, slot), name in sorted(bindings().items()):
        owned = known.get((owner, slot))
        if owned is not None:
            use = Use(owner, owned.owner_label, owned.on, slot, owned.slot.label)
        else:
            on = owner == CORE or storage.is_enabled(owner)
            use = Use(owner, owner, on, slot, slot)
        found.setdefault(name, []).append(use)
    return found


def declared(module: str, slot: str) -> Slot:
    """Return the slot ``module``'s manifest declares as ``slot``.

    Raises ``LookupError``: the registry's own for an unknown module,
    ``UnknownSlot`` for an unknown slot. The core's slots are ``CORE_SLOTS``.
    """
    if module == CORE:
        found = CORE_SLOTS.get(slot)
    else:
        from parishkit.sync.modules import registry

        found = registry.get(module).credentials.get(slot)
    if found is None:
        raise UnknownSlot(f"The {module} module has no credential slot {slot!r}.")
    return found


def called(module: str, slot: str) -> str:
    """What a slot's credential is called in a sentence that asks for it."""
    if module == CORE:
        return "ParishSoft key"  # as in Settings, where it is the core's only one
    return f"{declared(module, slot).label} credential"


def _binding(module: str, slot: str):
    """The slot's binding with its credential, or ``None``."""
    from .models import SlotBinding

    return (
        SlotBinding.objects.select_related("credential")
        .filter(module=module, slot=slot)
        .first()
    )


def filled(module: str, slot: str) -> bool:
    """Whether a credential of a kind that it takes is chosen for ``module``'s
    ``slot``. It opens none, so that one may still be unusable (``status``)."""
    wanted, binding = declared(module, slot), _binding(module, slot)
    return binding is not None and binding.credential.kind in wanted.kinds


def status(module: str, slot: str) -> SlotStatus:
    """The state of ``module``'s ``slot`` (see ``SlotStatus``)."""
    wanted = declared(module, slot)
    binding = _binding(module, slot)
    if binding is None:
        return SlotStatus(NOT_SET)
    if binding.credential.kind not in wanted.kinds:
        # Bound under a manifest that accepted other kinds (task 5.0).
        return SlotStatus(NOT_SET, stale_kind=binding.credential.kind)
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


def bindings() -> dict[tuple[str, str], str]:
    """Every binding: ``(owner, slot)`` to the bound credential's name."""
    from .models import SlotBinding

    return {
        (module, slot): name
        for module, slot, name in SlotBinding.objects.values_list(
            "module", "slot", "credential__name"
        )
    }


def version(module: str, slot: str) -> str:
    """A mark of what fills ``module``'s ``slot`` now, which another
    credential, or a new value of this one, changes; "" for none."""
    binding = _binding(module, slot)
    return (
        f"{binding.credential.pk}-{binding.credential.set_at.timestamp()}"
        if binding
        else ""
    )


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
            module=module,
        )


def unbind(module: str, slot: str, *, actor: str) -> None:
    """Empty ``module``'s ``slot`` (the credential itself stays stored)."""
    from .models import SlotBinding

    declared(module, slot)
    with transaction.atomic():
        deleted, _ = SlotBinding.objects.filter(module=module, slot=slot).delete()
        if deleted:
            audit.record(
                "credential.unbound",
                actor=actor,
                target=f"{module}.{slot}",
                module=module,
            )


def value_for(module: str, slot: str, *, for_preview: bool = False) -> str:
    """The value filling ``module``'s ``slot``, for that module's jobs.

    ``for_preview`` serves a module that is off as well, as a module is tried
    out before it is turned on. Only the context of a Preview's step sets it
    (``jobs.context``), which a test checks.

    Raises ``SlotUnavailable`` when the module is disabled, the slot is not
    bound (or bound to a kind it no longer accepts), or its credential
    cannot be read or is not ready (an OAuth client not authorized yet).
    The core is always on. A value handed over is recorded as used
    (``note_use``).
    """
    declared(module, slot)  # an unknown one is a mistake in the caller
    if module != CORE and not for_preview:
        from parishkit.sync.modules import storage

        if not storage.is_enabled(module):
            raise SlotUnavailable(module, slot)
    return _read(module, slot)


def value_for_lookup(user, module: str, slot: str) -> str:
    """The value filling ``module``'s ``slot``, for a lookup that ``user``
    asked for on a page (``modules.lookups``), and for nothing else.

    Unlike ``value_for`` it serves a module that is off as well: a module is
    set up before it is turned on. So it asks for the person instead: anyone
    but a signed-in administrator is refused with ``PermissionError``. Raises
    ``SlotUnavailable`` as ``value_for`` does.
    """
    from parishkit.sync.accounts.models import AllowlistEntry

    if (
        not user.is_authenticated
        or not AllowlistEntry.objects.filter(user_id=user.pk).exists()
    ):
        raise PermissionError("Only a signed-in administrator can look names up.")
    return _read(module, slot)


def _read(module: str, slot: str) -> str:
    """The value filling ``module``'s ``slot``, recorded as used, whether or
    not the module is on. Raises ``SlotUnavailable``."""
    wanted = declared(module, slot)
    binding = _binding(module, slot)
    fits = binding is not None and binding.credential.kind in wanted.kinds
    try:
        value = get(binding.credential.name) if fits else None
    except CredentialUnavailable:
        value = None
    if value is None or not KINDS[binding.credential.kind].ready(value):
        raise SlotUnavailable(module, slot) from None
    note_use(binding.credential)
    return value


def note_use(row) -> None:
    """Record that a job or lookup just read ``row``, at most once a minute.

    Best effort: the read it follows must never fail or wait because of
    it. So it is skipped within a minute of the last record; it is one
    UPDATE (never ``save()``, which would move ``set_at``) in a savepoint,
    so a failure leaves a caller's transaction usable; outside a caller's
    transaction SQLite waits at most ``USE_WAIT_MS`` for its write lock
    (inside one, the ``IMMEDIATE`` transaction already holds it). Any
    database error is logged by type only (no value, no name) and dropped.
    """
    from .models import Credential

    now = timezone.now()
    if row.last_used_at is not None and now - row.last_used_at < USE_INTERVAL:
        return
    try:
        with _short_wait(), transaction.atomic():
            Credential.objects.filter(pk=row.pk).update(last_used_at=now)
    except DatabaseError as exc:
        LOGGER.warning(
            "Sync could not record when a credential was last used (%s).",
            type(exc).__name__,
        )


@contextmanager
def _short_wait():
    """Lower SQLite's lock wait for what runs inside, outside a transaction.

    The connection's own wait is put back afterwards. Inside a transaction
    (which already holds the lock) or on another database, nothing changes.
    """
    if connection.vendor != "sqlite" or connection.in_atomic_block:
        yield
        return
    with connection.cursor() as cursor:
        cursor.execute("PRAGMA busy_timeout")
        before = int(cursor.fetchone()[0])
        cursor.execute(f"PRAGMA busy_timeout = {USE_WAIT_MS}")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute(f"PRAGMA busy_timeout = {before}")
