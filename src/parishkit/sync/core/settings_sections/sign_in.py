"""Settings' Sign-in section: the sign-in provider and its client secret."""

from django.urls import reverse

from parishkit.sync import inplace, secrets
from parishkit.sync.accounts import changes
from parishkit.sync.accounts.models import IdentityProvider
from parishkit.sync.accounts.providers import ENTRA, GOOGLE, KINDS
from parishkit.sync.accounts.words import WORDS

from .base import Outcome, Section


def version() -> str:
    """The version of the provider as saved (any save, a new secret alone
    included, moves its change time)."""
    return inplace.fingerprint(changes.saved_provider())


def app(provider: IdentityProvider | None) -> tuple[str, str, str] | None:
    """Which sign-in app ``provider`` is; its secret is not part of that."""
    if provider is None:
        return None
    return (provider.kind, provider.client_id, provider.tenant_id)


def context(request, form: dict) -> dict:
    """The provider's fields, as typed after a refusal, else as saved."""
    provider = IdentityProvider.current()
    saved_kind, saved_client, saved_tenant = app(provider) or (GOOGLE, "", "")
    posted = form["posted"] or {}
    kind = posted.get("kind") if posted.get("kind") in KINDS else saved_kind
    client_id = posted.get("client_id", saved_client).strip()
    tenant_id = posted.get("tenant_id", saved_tenant).strip()
    redirect_uris = {
        name: request.build_absolute_uri(
            reverse("openid_connect_callback", args=[name])
        )
        for name in KINDS
    }
    shown = (kind, client_id, tenant_id.lower() if kind == ENTRA else "")
    return {
        "provider": provider,
        "kind": kind,
        "client_id": client_id,
        "tenant_id": tenant_id,
        "secret_set": secrets.readable(IdentityProvider.CLIENT_SECRET),
        # The saved secret belongs to the saved app: another one needs its
        # own, and the secret's help asks for it (settings.js follows edits).
        "new_app": provider is not None and shown != app(provider),
        "redirect_uris": redirect_uris,
        "redirect_uri": redirect_uris[kind],
        # What to do before changing to another kind, shown once it is chosen.
        "switching": [
            (name, WORDS[name].switching)
            for name in KINDS
            if provider is not None and name != saved_kind
        ],
        "google": GOOGLE,
        "entra": ENTRA,
    }


def save(posted, who: str) -> Outcome:
    """Change the sign-in provider or its client secret.

    A new provider, client ID or tenant signs everyone out (bindings
    reset); a new secret alone keeps everyone signed in. The words say
    which happened.
    """
    before = app(IdentityProvider.current())
    errors = changes.set_provider(posted, actor=who)
    if before is not None and before == app(IdentityProvider.current()):
        return errors, "Saved. Everyone stays signed in."
    return errors, "Saved. Every administrator signs in again with the new provider."


SECTION = Section(
    slug="sign-in",
    title="Sign-in",
    page="sync/settings_page_sign_in.html",
    keys=("sign_in_provider",),
    region="provider-region",
    template="sync/settings_provider.html",
    version=version,
    field_ids={
        "kind": "s-kind-google",
        "client_id": "s-client-id",
        "client_secret": "s-secret",
        "tenant_id": "s-tenant",
    },
    shown=("kind", "client_id", "tenant_id"),
    context=context,
    save=save,
)
