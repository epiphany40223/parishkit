"""The sign-in flow: allauth's OpenID Connect client plus Sync's own checks.

allauth runs the protocol: the authorization redirect, PKCE, the one-use
state stored in the session, and the code exchange. Sync supplies the
rest:

* the provider app, built in memory from ``IdentityProvider`` (never a
  ``SocialApp`` row, so the client secret stays behind the secrets seam);
* a one-use nonce, sent with the redirect and checked in the ID token;
* ID-token verification and the provider rules (``identity``);
* the allowlist and subject binding (``admit``);
* the session: the administrator is logged in directly, and allauth's own
  account, signup and connect flows are never reached.

A refusal of a verified identity is audited with its reason code, issuer
and subject; earlier refusals are logged with their reason code only (see
``refuse``). Nothing else from the token is recorded.
"""

import logging
import secrets as stdlib_secrets

import requests
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter, get_adapter
from allauth.socialaccount.models import SocialApp
from allauth.socialaccount.providers.oauth2.views import OAuth2CallbackView
from allauth.socialaccount.providers.openid_connect.views import (
    OpenIDConnectOAuth2Adapter,
)
from django.contrib.auth import get_user_model, login
from django.db import transaction
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from parishkit.sync import audit, notify
from parishkit.sync import secrets as secret_store

from . import sessions
from .identity import Identity, Refused, identity_from_claims, verify_id_token
from .models import AllowlistEntry, IdentityProvider
from .providers import preset

LOGGER = logging.getLogger(__name__)
BACKEND = "parishkit.sync.accounts.backends.AllowlistBackend"
HOME = "/"


def configured_provider() -> tuple[IdentityProvider, str] | None:
    """Return the configured provider and its client secret, if both exist."""
    provider = IdentityProvider.current()
    secret = secret_store.get(IdentityProvider.CLIENT_SECRET) if provider else None
    return (provider, secret) if provider and secret else None


def build_app(provider: IdentityProvider, secret: str) -> SocialApp:
    """Build allauth's (unsaved) app for the configured provider."""
    settings = preset(provider.kind, provider.tenant_id)
    return SocialApp(
        provider="openid_connect",
        provider_id=provider.kind,
        name=provider.kind,
        client_id=provider.client_id,
        secret=secret,
        settings={
            "server_url": settings.discovery_url,
            # Claims come from the signed ID token only, never userinfo.
            "fetch_userinfo": False,
            "oauth_pkce_enabled": True,
            # Both providers accept it; naming it saves a discovery read.
            "token_auth_method": "client_secret_post",
        },
    )


class SyncSocialAccountAdapter(DefaultSocialAccountAdapter):
    """Serve the one configured app; close every allauth account flow."""

    def list_apps(self, request, provider=None, client_id=None):
        """Return only the configured provider's app, never database rows."""
        current = configured_provider()
        if current is None:
            return []
        app = build_app(*current)
        if provider not in (None, app.provider, app.provider_id):
            return []
        if client_id not in (None, app.client_id):
            return []
        return [app]

    def is_open_for_signup(self, request, sociallogin):
        """No account is ever created through allauth."""
        return False

    def pre_social_login(self, request, sociallogin):
        """Unreachable: the callback finishes before allauth's login code."""
        raise ImmediateHttpResponse(refusal_page(request, "provider_error"))

    def on_authentication_error(self, request, provider, **kwargs):
        """Cancelled, error callbacks, bad state, failed exchange: one refusal.

        The provider's own error text and the exception are not shown or
        recorded beyond the exception's class name, which is logged.
        """
        exception = kwargs.get("exception")
        if isinstance(exception, Refused):
            raise ImmediateHttpResponse(refuse(request, exception))
        LOGGER.info(
            "sign-in did not finish: %s",
            type(exception).__name__ if exception else kwargs.get("error"),
        )
        raise ImmediateHttpResponse(refuse(request, Refused("provider_error")))


class ProviderUnreachable(Exception):
    """The provider's discovery document could not be fetched or read.

    Raised only by ``SyncOIDCAdapter.openid_config``, so ``start`` and
    ``callback`` can turn exactly that, and nothing else, into the
    "Sign-in didn't finish" refusal. The message is the failure's class
    name, never the provider's text.
    """


# Network and document failures while fetching a provider document (the
# discovery document, the signing keys): unreachable, an HTTP error, or a
# body that is not JSON. Nothing else is caught under this name, so a fault
# in Sync's own code propagates as a 500 with its traceback.
FETCH_FAILURES = (requests.RequestException, ValueError)
# What Sync reads from the discovery document.
DISCOVERY_KEYS = ("authorization_endpoint", "token_endpoint", "jwks_uri")


def fetch_json(url: str) -> dict:
    """Fetch a provider JSON document (discovery or keys) over HTTPS."""
    with get_adapter().get_requests_session() as session:
        response = session.get(url)
        response.raise_for_status()
        return response.json()


class SyncOIDCAdapter(OpenIDConnectOAuth2Adapter):
    """Finish the sign-in from the signed ID token, then log in or refuse."""

    @property
    def openid_config(self):
        """The discovery document, or ``ProviderUnreachable``.

        allauth reads it while building its client, outside its own error
        handling, in both the redirect and the callback; a document that
        cannot be fetched, is not JSON, or lacks an endpoint Sync needs is
        a provider failure, not a fault in Sync.
        """
        try:
            document = super().openid_config
        except FETCH_FAILURES as exc:
            raise ProviderUnreachable(type(exc).__name__) from exc
        missing = [key for key in DISCOVERY_KEYS if key not in document]
        if missing:
            raise ProviderUnreachable(f"discovery document lacks {missing[0]}")
        return document

    def complete_login(self, request, app, token, **kwargs):
        """Verify the ID token, apply the rules, and end the request here.

        This always raises ``ImmediateHttpResponse``: allauth's own login
        handling (which could create accounts) is never reached. Only the
        provider interaction (fetching the keys) is turned into the generic
        refusal; the rules raise ``Refused`` with a reason, and a fault in
        Sync's own code (the preset, the allowlist, the session) propagates
        as a 500 with its traceback.
        """
        provider = IdentityProvider.current()
        state = getattr(request, "sync_oauth_state", None) or {}
        if provider is None or provider.kind != app.provider_id:
            raise ImmediateHttpResponse(refuse(request, Refused("provider_error")))
        rules = preset(provider.kind, provider.tenant_id)
        try:
            keys = fetch_json(self.openid_config["jwks_uri"])
        except (ProviderUnreachable, *FETCH_FAILURES) as exc:
            LOGGER.info(
                "sign-in could not fetch the provider's keys: %s", type(exc).__name__
            )
            raise ImmediateHttpResponse(
                refuse(request, Refused("provider_error"))
            ) from None
        try:
            claims = verify_id_token(
                kwargs["response"].get("id_token"), keys=keys, client_id=app.client_id
            )
            identity = identity_from_claims(
                rules,
                claims,
                tenant_id=provider.tenant_id,
                nonce=(state.get("data") or {}).get("nonce", ""),
            )
            entry = admit(identity)
        except Refused as refusal:
            raise ImmediateHttpResponse(refuse(request, refusal)) from None
        # A new session key on every sign-in, even when this browser is
        # already signed in as the same administrator (login() keeps the key
        # then), so a copied key never outlives its own 12-hour lifetime.
        request.session.cycle_key()
        login(request, entry.user, backend=BACKEND)
        sessions.begin(request)
        audit.record("sign_in", actor=entry.address)
        raise ImmediateHttpResponse(HttpResponseRedirect(state.get("next") or HOME))


class SyncCallbackView(OAuth2CallbackView):
    """Keep the one-use state for ``complete_login``'s nonce check."""

    def _get_state(self, request, provider):
        state, response = super()._get_state(request, provider)
        request.sync_oauth_state = state
        return state, response


def admit(identity: Identity) -> AllowlistEntry:
    """Match the identity to the allowlist and its binding; bind on first use.

    Runs in one transaction (SQLite's write lock), so two first sign-ins of
    the same address cannot both bind.
    """
    with transaction.atomic():
        entry = AllowlistEntry.objects.filter(address=identity.address).first()
        if entry is None:
            raise Refused(
                "not_allowlisted", issuer=identity.issuer, subject=identity.subject
            )
        if entry.bound and (entry.issuer, entry.subject) != (
            identity.issuer,
            identity.subject,
        ):
            raise Refused(
                "subject_mismatch", issuer=identity.issuer, subject=identity.subject
            )
        if not entry.bound:
            entry.issuer, entry.subject = identity.issuer, identity.subject
            entry.bound_at = timezone.now()
        if entry.user is None:
            user = get_user_model()(username=f"sync-{entry.pk}")
            user.set_unusable_password()
            user.save()
            entry.user = user
        entry.save()
        return entry


def refuse(request, refusal: Refused):
    """Record a refusal and return the page that explains it.

    A refusal of a verified ID token (one that names its issuer) is
    audited: someone proved an identity and was turned away. A refusal
    before any token was verified (a cancelled or forged callback, an
    unreachable provider, a bad token) is logged instead. Anyone can send
    those to the unauthenticated callback, and auditing them would let
    them grow the append-only audit trail without limit.
    """
    if not refusal.issuer:
        LOGGER.info("sign-in refused before verification: %s", refusal.reason)
        return refusal_page(request, refusal.reason)
    details = {"reason": refusal.reason, "issuer": refusal.issuer}
    if refusal.subject:
        details["subject"] = refusal.subject
    audit.record("sign_in", outcome="refused", details=details)
    if refusal.reason == "subject_mismatch":
        notify.send(
            logging.WARNING,
            "Sign-in refused: an allowlisted address arrived with a different "
            "account than the one bound to it",
            "Remove and re-add the entry if the account was legitimately re-created.",
        )
    return refusal_page(request, refusal.reason)


def refusal_page(request, reason: str):
    """Render the refusal: 'no access' for allowlist outcomes, else generic.

    The page offers to try again: a new sign-in that keeps the page the
    administrator was going to (the sign-in's own ``next``, checked again)
    and, like every sign-in, asks the provider to show its account chooser,
    so a different account can be picked.
    """
    no_access = reason in {"not_allowlisted", "subject_mismatch"}
    state = getattr(request, "sync_oauth_state", None) or {}
    return render(
        request,
        "sync/sign_in_refused.html",
        {
            "title": "Sign-in refused",
            "no_access": no_access,
            "can_retry": configured_provider() is not None,
            "next": safe_next(state.get("next") or request.POST.get("next")),
        },
        status=403,
    )


def safe_next(value: object) -> str:
    """Return ``value`` if it is a path on this site, else the dashboard."""
    if (
        isinstance(value, str)
        and value.startswith("/")
        and url_has_allowed_host_and_scheme(value, allowed_hosts=set())
    ):
        return value
    return HOME


def start(request):
    """Begin sign-in: redirect to the provider with a fresh nonce and PKCE.

    Only the provider being unreachable (``ProviderUnreachable``, from the
    discovery read allauth does while building its client) is a refusal
    here; a fault in Sync's own configuration, such as a preset that cannot
    be built, propagates as a 500 with its traceback.
    """
    current = configured_provider()
    if current is None:
        return refusal_page(request, "provider_error")
    provider_row, _ = current
    scopes = list(preset(provider_row.kind, provider_row.tenant_id).scopes)
    next_url = safe_next(request.POST.get("next"))
    nonce = stdlib_secrets.token_urlsafe(32)
    try:
        provider = get_adapter(request).get_provider(request, provider_row.kind)
        # The redirect reads the discovery document through Sync's adapter,
        # whose openid_config turns a failure into ProviderUnreachable.
        provider.oauth2_adapter_class = SyncOIDCAdapter
        return provider.redirect(
            request,
            process="login",
            next_url=next_url,
            data={"nonce": nonce},
            scope=scopes,
            auth_params={"nonce": nonce, "prompt": "select_account"},
        )
    except ProviderUnreachable as exc:
        LOGGER.info("sign-in could not reach the provider: %s", exc)
        return refuse(request, Refused("provider_error"))


def callback(request, provider_id):
    """Finish sign-in at the provider's redirect.

    A callback for a provider that is not (or no longer) configured, or a
    provider whose discovery document cannot be read, is a refusal like any
    other, never a 404 or a 500. allauth handles the token exchange's own
    failures (``on_authentication_error``); nothing else is caught, so a
    fault in Sync's code after the identity was accepted is a 500 with its
    traceback.
    """
    try:
        view = SyncCallbackView.adapter_view(SyncOIDCAdapter(request, provider_id))
        return view(request)
    except SocialApp.DoesNotExist:
        return refuse(request, Refused("provider_error"))
    except ProviderUnreachable as exc:
        LOGGER.info("sign-in could not reach the provider: %s", exc)
        return refuse(request, Refused("provider_error"))
