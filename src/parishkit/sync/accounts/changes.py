"""Changes to the identity provider and the allowlist, shared by the setup
wizard and the Settings page.

Each function validates its input and returns the refusal as a dict of
plain-language messages keyed by the field they belong to (an empty dict
when it saved), so either page can mark each field and list the errors in
its summary (UI-R-015). A save commits together with its audit record.
Secrets are never audited, only whether one changed.

``saved_provider`` and ``saved_allowlist`` are what each page shows as
saved, from which both build the version their forms carry (UI-R-004).
"""

from django.db import transaction

from parishkit.sync import audit, secrets

from .identity import normalize_address
from .models import AllowlistEntry, IdentityProvider
from .providers import ENTRA, KINDS, valid_tenant_id
from .words import address_words


def saved_provider() -> list:
    """The provider as saved, never its secret. ``configure`` runs on every
    save, so the change time also moves when only the secret is replaced."""
    provider = IdentityProvider.current()
    if provider is None:
        return []
    return [provider.kind, provider.client_id, provider.tenant_id, provider.updated_at]


def saved_allowlist() -> list:
    """The addresses on the allowlist, as (pk, address).

    A binding made by someone's first sign-in is not part of it: it is not
    a change anyone made on a page, and acting on an entry whose account
    has since been linked does no harm.
    """
    return list(AllowlistEntry.objects.order_by("pk").values_list("pk", "address"))


def set_provider(data, *, actor: str) -> dict:
    """Save the provider from form ``data`` (kind, client_id, tenant_id,
    client_secret).

    An empty secret keeps the saved one, but only while the provider,
    tenant and client ID stay the same: a secret belongs to one app
    registration. Changing any of them resets every binding (see
    ``IdentityProvider.configure``), which signs everyone out.
    """
    kind = data.get("kind", "")
    client_id = data.get("client_id", "").strip()
    tenant_id = data.get("tenant_id", "").strip().lower() if kind == ENTRA else ""
    secret = data.get("client_secret", "").strip()
    errors = {}
    if kind not in KINDS:
        errors["kind"] = "Choose Google or Microsoft Entra."
    if not client_id:
        errors["client_id"] = (
            "Enter the client ID from the provider's app registration."
        )
    # The check against the saved provider and the save share one
    # transaction (it holds SQLite's write lock), so another change cannot
    # slip in between and leave a client paired with another's secret.
    with transaction.atomic():
        current = IdentityProvider.current()
        same_client = current is not None and (
            current.kind,
            current.client_id,
            current.tenant_id,
        ) == (kind, client_id, tenant_id)
        # A blank secret keeps the saved one only if it can still be read:
        # one whose master key is gone or changed must be entered again.
        if not secret and not (
            same_client and secrets.readable(IdentityProvider.CLIENT_SECRET)
        ):
            if current is None:
                errors["client_secret"] = "Enter the client secret."
            elif same_client and secrets.is_set(IdentityProvider.CLIENT_SECRET):
                errors["client_secret"] = (
                    "Sync can no longer read the saved client secret (its "
                    "master key is missing or changed). Enter it again."
                )
            else:
                errors["client_secret"] = (
                    "Enter the client secret for this provider and client ID."
                )
        # A new secret needs a master key to be stored encrypted, and fits
        # the store's limit (far above any real client secret).
        if secret and "client_secret" not in errors:
            if len(secret.encode("utf-8")) > secrets.MAX_VALUE_BYTES:
                errors["client_secret"] = (
                    "This is too long for a client secret. Copy just the "
                    "secret's value from the app registration."
                )
            elif problem := secrets.store_problem():
                errors["client_secret"] = problem
        if kind == ENTRA and not valid_tenant_id(tenant_id):
            errors["tenant_id"] = (
                "Enter the directory (tenant) ID: the letters, numbers and "
                "dashes on the app registration's Overview page."
            )
        if errors:
            return errors
        reset = IdentityProvider.configure(kind, client_id, tenant_id)
        if secret:
            try:
                secrets.put(IdentityProvider.CLIENT_SECRET, secret, actor=actor)
            except secrets.KeyringError as exc:
                # The keyring changed since the check above: undo the
                # provider change too, and say why beside the field.
                transaction.set_rollback(True)
                return {"client_secret": str(exc)}
        audit.record(
            "identity_provider.set",
            actor=actor,
            details={
                "kind": kind,
                "client_id": client_id,
                "tenant_id": tenant_id,
                "client_secret_changed": bool(secret),
                "bindings_reset": reset,
            },
        )
    return {}


def add_entry(typed: str, *, actor: str) -> dict:
    """Put an address on the allowlist (refused under ``address``)."""
    address = normalize_address(typed)
    if address is None:
        return {"address": address_words().add_invalid}
    with transaction.atomic():
        if AllowlistEntry.objects.filter(address=address).exists():
            return {"address": f"{address} is already on the list."}
        AllowlistEntry.objects.create(address=address, added_by=actor)
        audit.record("allowlist.add", actor=actor, target=address)
    return {}


def remove_entry(entry_id: int, *, actor: str) -> dict:
    """Take an address off the allowlist, ending its sessions.

    The last entry cannot be removed: nobody could sign in afterwards.
    Refused under ``entry``.
    """
    with transaction.atomic():
        entry = AllowlistEntry.objects.filter(pk=entry_id).first()
        if entry is None:
            return {"entry": "That address is no longer on the list."}
        if AllowlistEntry.objects.count() == 1:
            return {"entry": "Add another administrator before removing the last one."}
        entry.delete()
        audit.record("allowlist.remove", actor=actor, target=entry.address)
    return {}


def reset_entry(entry_id: int, *, actor: str) -> dict:
    """Forget the account bound to an address; it binds at its next sign-in.

    Refused under ``entry`` when the address is gone.
    """
    with transaction.atomic():
        entry = AllowlistEntry.objects.filter(pk=entry_id).first()
        if entry is None:
            return {"entry": "That address is no longer on the list."}
        entry.reset_binding()
        audit.record("allowlist.reset_binding", actor=actor, target=entry.address)
    return {}
