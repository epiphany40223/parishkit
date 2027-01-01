"""The credential store: encrypted secrets and the master keys' escrow facts.

Every caller stores and reads secrets through ``put()`` and ``get()``
(today, only the identity provider's OAuth client secret), and the setup
wizard's escrow step reads ``escrow_keys()``: facts about each master key,
never the key. ``confirm_escrow()`` records that an administrator saved
keys outside Sync, and ``unescrowed()`` lists the keys nobody has
confirmed yet, which every signed-in page asks about until someone does.
Values are sealed with AES-256-GCM under the newest key in the keyring
directory (``crypto`` and ``keyring``), bound to their credential's
immutable name.

Rules: values are never logged, never rendered back into a page (only
whether one is set) and never included in audit details. Only this package
may import the ``Credential`` model; a test fails if any other module does.
"""

import shlex
from dataclasses import dataclass
from pathlib import Path

from .crypto import (
    MAX_PLAINTEXT,
    CredentialUnavailable,
    Sealed,
    check_name,
    fingerprint_of,
)
from .keyring import KeyringError
from .keyring import load as load_keyring

__all__ = [
    "any_stored",
    "confirm_escrow",
    "CredentialUnavailable",
    "EscrowKey",
    "KeyringError",
    "MAX_VALUE_BYTES",
    "NoMasterKey",
    "escrow_problem",
    "escrow_keys",
    "forget_escrow",
    "fingerprint_of",
    "get",
    "host_path",
    "is_set",
    "readable",
    "put",
    "store_problem",
    "unescrowed",
]

# What an operator runs on the host to make the first key.
CREATE_KEY_COMMAND = "sudo parishkit-sync create-key"


class NoMasterKey(KeyringError):
    """There is no master key yet, so nothing can be stored."""

    def __init__(self):
        super().__init__(
            "There is no credential master key yet. Run "
            f"“{CREATE_KEY_COMMAND}” on the host, then try again."
        )


def _settings():
    """Return Django's settings (imported late: the CLI runs without Django)."""
    from django.conf import settings

    return settings


def keyring_dir() -> Path | None:
    """The keyring directory this process reads, if one is configured."""
    directory = getattr(_settings(), "SYNC_KEYRING_DIR", None)
    return Path(directory) if directory else None


def current_keyring():
    """Load the keyring now (it is small), or ``None`` if there is no key.

    Reading it on every use costs a few file reads and means a key added on
    the host takes effect without a stale copy in memory.
    """
    return load_keyring(keyring_dir())


# The largest value a credential can hold, in UTF-8 bytes; forms check it.
MAX_VALUE_BYTES = MAX_PLAINTEXT


def store_problem() -> str | None:
    """Say why a secret cannot be stored right now, or ``None`` if it can.

    Forms call this before saving, so a missing or unusable keyring is a
    plain message beside the field, not a server error after other changes
    were made. The message names files and modes, never a key.
    """
    try:
        if current_keyring() is None:
            return str(NoMasterKey())
    except KeyringError as exc:
        return str(exc)
    return None


# The facts about a credential, besides its value, that ``put`` may set.
METADATA = ("kind", "label", "checked_at", "expires_at", "refresh_failed_at")


def put(
    name: str, value: str, *, actor: str = "", replace_only: bool = False, **metadata
) -> None:
    """Encrypt and store (or replace) the secret called ``name``.

    ``metadata`` sets any of ``METADATA`` (``credentials.save`` uses them;
    the identity provider's secret needs none). With ``replace_only`` it
    updates an existing record and raises ``LookupError`` if there is none,
    so a credential deleted meanwhile is never recreated. Refuses with
    ``NoMasterKey`` when the keyring holds no key: a secret is never stored
    unencrypted. The keyring is read inside the write transaction, which
    holds the database's write lock (``IMMEDIATE``), so ``delete-key``
    (which deletes a key under that lock) can never remove the key between
    choosing it and the record being written, on either path.
    """
    from django.db import transaction

    from .models import Credential

    check_name(name)
    unknown = set(metadata) - set(METADATA)
    if unknown:
        raise TypeError(f"put() got unknown metadata {sorted(unknown)}")
    with transaction.atomic():
        ring = current_keyring()
        if ring is None:
            raise NoMasterKey()
        sealed = ring.encrypt(name, value.encode("utf-8"))
        fields = {
            "key_id": sealed.key_id,
            "nonce": sealed.nonce,
            "ciphertext": sealed.ciphertext,
            "set_by": actor,
            **metadata,
        }
        if replace_only:
            # One UPDATE: nothing to recreate if the row is gone.
            from django.utils import timezone

            if not Credential.objects.filter(name=name).update(
                **fields, set_at=timezone.now()
            ):
                raise LookupError(f"No stored credential is called {name!r}.")
            return
        Credential.objects.update_or_create(name=name, defaults=fields)


def sealed_of(row) -> Sealed | None:
    """The stored record's ``Sealed`` value, or ``None`` if it is malformed.

    SQLite does not enforce column types, so an altered record can hold
    text or a number where bytes belong; that reads as unavailable, never
    as an error.
    """
    fields = (row.key_id, row.nonce, row.ciphertext)
    if not (
        isinstance(fields[0], str)
        and all(isinstance(value, bytes | memoryview) for value in fields[1:])
    ):
        return None
    return Sealed(row.key_id, bytes(row.nonce), bytes(row.ciphertext))


def get(name: str) -> str | None:
    """Return the secret called ``name``, or ``None`` if it is not set.

    Raises ``CredentialUnavailable`` (which says nothing about the value or
    why) whenever it is stored but cannot be read: its key is missing, the
    keyring is unusable, or the record was altered (even to the wrong column
    type) or copied from another credential. ``store_problem()`` gives the
    operator the details about the keyring.
    """
    from .models import Credential

    row = Credential.objects.filter(name=name).first()
    if row is None:
        return None
    try:
        ring = current_keyring()
    except KeyringError:
        raise CredentialUnavailable() from None
    sealed = sealed_of(row)
    if ring is None or sealed is None:
        raise CredentialUnavailable()
    try:
        return ring.decrypt(name, sealed).decode("utf-8")
    except UnicodeDecodeError:
        raise CredentialUnavailable() from None


def is_set(name: str) -> bool:
    """Say whether a secret called ``name`` is stored, without reading it."""
    from .models import Credential

    return Credential.objects.filter(name=name).exists()


def readable(name: str) -> bool:
    """Say whether a secret called ``name`` is stored and can be read now.

    A form that lets a saved secret stand must ask this, not ``is_set``: a
    secret whose key is gone or changed is stored but no use to anyone.
    """
    try:
        return get(name) is not None
    except CredentialUnavailable:
        return False


def any_stored() -> bool:
    """Say whether any credential is stored (so a keyring must exist)."""
    from .models import Credential

    return Credential.objects.exists()


@dataclass(frozen=True)
class EscrowKey:
    """Where one master key lives and how to recognise it, never the key.

    The setup wizard's "Save the master key" step shows these facts and the
    host command that prints the key (Sync UI spec, "First-run setup
    wizard"): the key itself never passes through a browser.
    """

    key_id: str
    # The key file's path on the host, where the command below runs.
    path: str
    # A short digest that tells keys apart (``fingerprint_of``).
    fingerprint: str

    @property
    def command(self) -> str:
        """The host command that prints the key for the password manager."""
        return f"sudo cat {shlex.quote(self.path)}"


def escrow_keys() -> list[EscrowKey]:
    """Return one ``EscrowKey`` for each master key in the keyring, oldest first.

    Escrow covers every key, retired ones included, because a backup may
    need any of them. Returns ``[]`` when there is no key yet, and raises
    ``KeyringError`` when the keyring is unusable (``escrow_problem`` says
    why, for a page).
    """
    ring = current_keyring()
    if ring is None:
        return []
    return [
        EscrowKey(key.id, host_path(f"{key.id}.key"), key.fingerprint)
        for key in ring.keys.values()
    ]


def host_path(filename: str) -> str:
    """Where ``filename`` in the keyring is on the host (``keyring_host_dir``).

    The commands shown to an administrator run on the host, which may see
    the keyring at another path than this process does (a container).
    """
    host_dir = getattr(_settings(), "SYNC_KEYRING_HOST_DIR", None) or str(keyring_dir())
    return f"{host_dir.rstrip('/')}/{filename}"


def escrow_problem() -> str | None:
    """Say why the keyring cannot be listed for escrow, or ``None`` if it can.

    The escrow step shows this instead of failing, naming the file and the
    reason (never a key), so the administrator can fix it on the host.
    """
    try:
        escrow_keys()
    except KeyringError as exc:
        return str(exc)
    return None


def unescrowed() -> list[EscrowKey]:
    """Return the keyring's keys that no administrator has confirmed saving.

    A key counts as escrowed only when a confirmation holds its key ID and
    its current fingerprint, so a key file replaced under the same ID asks
    again. Returns ``[]`` when there is no key or the keyring is unusable:
    the escrow step and the Credentials page report those, and a page
    must not fail because of them.
    """
    from .models import EscrowConfirmation

    try:
        keys = escrow_keys()
    except KeyringError:
        return []
    if not keys:
        return []
    confirmed = set(
        EscrowConfirmation.objects.filter(
            key_id__in=[key.key_id for key in keys]
        ).values_list("key_id", "fingerprint")
    )
    return [key for key in keys if (key.key_id, key.fingerprint) not in confirmed]


def forget_escrow(key_id: str) -> None:
    """Drop the escrow confirmation of a deleted key (``delete-key``)."""
    from .models import EscrowConfirmation

    EscrowConfirmation.objects.filter(key_id=key_id).delete()


def confirm_escrow(keys: list[EscrowKey], *, actor: str) -> None:
    """Record that ``keys`` are saved outside Sync (a password manager).

    One confirmation per key ID, replacing an older one for the same ID,
    and one audit record ``keyring.escrow_confirmed`` whose details name
    the keys by ID and fingerprint only, never the key. Callers pass the
    keys the person was shown (the escrow step's, the notice's, or the
    key ``rotate-key`` just published), never "whatever is there now".
    """
    from django.db import transaction
    from django.utils import timezone

    from parishkit.sync import audit

    from .models import EscrowConfirmation

    if not keys:
        return
    now = timezone.now()
    with transaction.atomic():
        for key in keys:
            EscrowConfirmation.objects.update_or_create(
                key_id=key.key_id,
                defaults={
                    "fingerprint": key.fingerprint,
                    "confirmed_by": actor,
                    "confirmed_at": now,
                },
            )
        audit.record(
            "keyring.escrow_confirmed",
            actor=actor,
            details={
                "keys": [
                    {"key_id": key.key_id, "fingerprint": key.fingerprint}
                    for key in keys
                ]
            },
        )
