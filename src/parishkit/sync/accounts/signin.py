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
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from parishkit.sync import audit, notify
from parishkit.sync import secrets as secret_store
from parishkit.sync.core.models import CoreSettings

from . import outcomes, sessions
from .identity import Identity, Refused, identity_from_claims, verify_id_token
from .models import AllowlistEntry, IdentityProvider
from .providers import ENTRA, preset

LOGGER = logging.getLogger(__name__)
BACKEND = "parishkit.sync.accounts.backends.AllowlistBackend"
HOME = "/"


def configured_provider() -> tuple[IdentityProvider, str] | None:
    """Return the configured provider and its client secret, if both exist.

    Sign-in stays closed until first-run setup has finished, even though
    the wizard saves the provider at its first step. It is also closed,
    never a server error, while the client secret cannot be read (a key
    file with the wrong mode, a keyring that did not mount): the log says
    why, naming files and modes but never a key or the secret.
    """
    if not CoreSettings.setup_finished():
        return None
    provider = IdentityProvider.current()
    try:
        secret = secret_store.get(IdentityProvider.CLIENT_SECRET) if provider else None
    except secret_store.CredentialUnavailable:
        LOGGER.warning(
            "Sign-in is unavailable: the identity provider's client secret "
            "cannot be read. %s",
            secret_store.store_problem()
            or "Its stored record could not be decrypted with the keyring.",
        )
        return None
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
            # Not allauth's: the tenant this app was built for, so the
            # callback knows the whole configuration its code exchange and
            # token check used (``exchanged_with``).
            "sync_tenant_id": provider.tenant_id,
        },
    )


def exchanged_with(app: SocialApp) -> IdentityProvider:
    """The configuration ``app`` was built from: kind, client ID, tenant.

    allauth builds the app (``list_apps``) when the callback starts and
    exchanges the code with it, so this, not the provider row read later,
    is what the ID token is verified and admitted against. An unsaved row,
    never written.
    """
    return IdentityProvider(
        kind=app.provider_id,
        client_id=app.client_id,
        tenant_id=(app.settings or {}).get("sync_tenant_id", ""),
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


def fetch_json(url: str) -> object:
    """Fetch a provider JSON document (discovery or keys) over HTTPS.

    Whatever JSON the provider sent comes back; the callers check its
    shape, since "valid JSON" includes ``null`` and lists.
    """
    with get_adapter().get_requests_session() as session:
        response = session.get(url)
        response.raise_for_status()
        return response.json()


def check_discovery(document: object) -> dict:
    """Return the discovery document if Sync can use it, else refuse it.

    It must be an object whose endpoints Sync reads are non-empty strings;
    anything else (``null``, a list, a missing or empty endpoint) is the
    provider's failure, reported as "Sign-in didn't finish".
    """
    if not isinstance(document, dict):
        raise ProviderUnreachable("discovery document is not an object")
    for key in DISCOVERY_KEYS:
        value = document.get(key)
        if not isinstance(value, str) or not value:
            raise ProviderUnreachable(f"discovery document lacks {key}")
    return document


def fetch_keys(url: str) -> dict:
    """Fetch the provider's signing keys (a JWKS document) and check their shape.

    The document must be an object whose ``keys`` is a list of objects;
    which key matches, and whether it verifies the token, is
    ``identity.verify_id_token``'s business. A fetch failure or any other
    shape is ``ProviderUnreachable``.
    """
    try:
        document = fetch_json(url)
    except FETCH_FAILURES as exc:
        raise ProviderUnreachable(type(exc).__name__) from exc
    keys = document.get("keys") if isinstance(document, dict) else None
    if not isinstance(keys, list) or not all(isinstance(k, dict) for k in keys):
        raise ProviderUnreachable("keys document is not an object with a list of keys")
    return document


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
        return check_discovery(document)

    def complete_login(self, request, app, token, **kwargs):
        """Verify the ID token, apply the rules, and end the request here.

        This always raises ``ImmediateHttpResponse``: allauth's own login
        handling (which could create accounts) is never reached. Only the
        provider interaction (fetching the discovery document and the keys,
        and their shape) is turned into the generic refusal; the rules raise
        ``Refused`` with a reason, and a fault in
        Sync's own code (the preset, the allowlist, the session) propagates
        as a 500 with its traceback.
        """
        # The configuration the code was exchanged with, which the token is
        # verified against and which admit() compares with the current one
        # inside its transaction: host recovery changing the provider at any
        # point after the exchange began refuses the sign-in ("Sign-in
        # didn't finish"), so the old app's token never binds.
        provider = exchanged_with(app)
        state = getattr(request, "sync_oauth_state", None) or {}
        rules = preset(provider.kind, provider.tenant_id)
        try:
            keys = fetch_keys(self.openid_config["jwks_uri"])
        except ProviderUnreachable as exc:
            LOGGER.info("sign-in could not fetch the provider's keys: %s", exc)
            raise ImmediateHttpResponse(
                refuse(request, Refused("provider_error"))
            ) from None
        try:
            claims = verify_id_token(
                kwargs["response"].get("id_token"),
                keys=keys,
                client_id=provider.client_id,
            )
            identity = identity_from_claims(
                rules,
                claims,
                tenant_id=provider.tenant_id,
                nonce=(state.get("data") or {}).get("nonce", ""),
            )
            entry = admit(identity, provider)
        except Refused as refusal:
            raise ImmediateHttpResponse(refuse(request, refusal)) from None
        # A new session key on every sign-in, even when this browser is
        # already signed in as the same administrator (login() keeps the key
        # then), so a copied key never outlives its own 12-hour lifetime.
        request.session.cycle_key()
        login(request, entry.user, backend=BACKEND)
        sessions.begin(request)
        details = None
        # A step-up (``start`` with ``reauth``) is known only from the
        # one-use state allauth keeps in this session, never from the
        # callback's query string. Its verified token's ``auth_time``
        # decides whether Reveal opens; the sign-in succeeds either way.
        if (state.get("data") or {}).get("reauth") is True:
            fresh = sessions.step_up(request, claims.get("auth_time"))
            details = {"step_up": "fresh" if fresh else "not_fresh"}
        audit.record("sign_in", actor=entry.address, details=details)
        raise ImmediateHttpResponse(HttpResponseRedirect(state.get("next") or HOME))


class SyncCallbackView(OAuth2CallbackView):
    """Keep the one-use state for ``complete_login``'s nonce check."""

    def _get_state(self, request, provider):
        state, response = super()._get_state(request, provider)
        request.sync_oauth_state = state
        return state, response


def admit(identity: Identity, provider: IdentityProvider) -> AllowlistEntry:
    """Match the identity to the allowlist and its binding; bind on first use.

    Runs in one transaction (SQLite's write lock), so two first sign-ins of
    the same address cannot both bind. ``provider`` is the configuration the
    code was exchanged with and the token verified against
    (``exchanged_with``): if the provider was changed since (which resets
    every binding), the token belongs to the old configuration and is
    refused as "Sign-in didn't finish", logged, never bound.
    """
    with transaction.atomic():
        current = IdentityProvider.current()
        if current is None or (
            current.kind,
            current.client_id,
            current.tenant_id,
        ) != (provider.kind, provider.client_id, provider.tenant_id):
            raise Refused("provider_error")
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
            "If the account was legitimately re-created, select Unlink account "
            "for the address in Settings; its next sign-in links the new account.",
        )
    return refusal_page(request, refusal.reason)


def unavailable(current) -> bool:
    """Say whether sign-in is set up but cannot work right now.

    ``current`` is ``configured_provider()``'s answer. Setup is finished
    and a provider is saved, yet there is no usable client secret (its
    keyring is unusable or the record cannot be decrypted): the page says
    sign-in is unavailable rather than "not set up yet".
    """
    return (
        current is None
        and CoreSettings.setup_finished()
        and IdentityProvider.current() is not None
    )


_NOT_GIVEN = object()


def refusal_page(request, reason: str, current=_NOT_GIVEN):
    """Render the sign-in page reporting the refusal (``outcomes``).

    The page offers to try again: a new sign-in that keeps the page the
    administrator was going to (the sign-in's own ``next``, checked again)
    and, like every sign-in, asks the provider to show its account chooser,
    so a different account can be picked. A caller that already has
    ``configured_provider()``'s answer passes it as ``current``, so an
    unreadable secret is logged once per request.
    """
    state = getattr(request, "sync_oauth_state", None) or {}
    if current is _NOT_GIVEN:
        current = configured_provider()
    return outcomes.page(
        request,
        reason,
        next_url=safe_next(state.get("next") or request.POST.get("next")),
        provider=current[0] if current else None,
        unavailable=unavailable(current),
        reauth=(state.get("data") or {}).get("reauth") is True
        or wants_reauth(request.POST),
    )


def wants_reauth(params) -> bool:
    """Whether a sign-in asks for a step-up (``reauth=1``; see ``start``)."""
    return params.get("reauth") == "1"


def auth_params(kind: str, nonce: str, *, reauth: bool) -> dict:
    """The authorization request's extra parameters.

    Every sign-in shows the provider's account chooser
    (``prompt=select_account``). A step-up also asks for a fresh
    authentication with ``max_age=0`` (OpenID Connect), which obliges the
    provider to put ``auth_time`` in the ID token; Microsoft Entra is also
    sent ``prompt=login``, which it honours. Google documents only none,
    consent and select_account for ``prompt``, so it keeps select_account.
    Entra sends ``auth_time`` only when the app registration enables that
    optional ID-token claim, whatever ``max_age`` says; Settings says
    so, and the credential page hints at it when a step-up comes back
    without one. Whatever the provider does, ``complete_login`` opens
    Reveal only on a fresh ``auth_time`` (``sessions.step_up``).
    """
    params = {"nonce": nonce, "prompt": "select_account"}
    if reauth:
        params["max_age"] = "0"
        if kind == ENTRA:
            params["prompt"] = "login"
    return params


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

    ``reauth=1`` in the form makes it a step-up (``auth_params``), as the
    credential page's "Sign in again to reveal" asks.

    Only the provider being unreachable (``ProviderUnreachable``, from the
    discovery read allauth does while building its client) is a refusal
    here; a fault in Sync's own configuration, such as a preset that cannot
    be built, propagates as a 500 with its traceback.
    """
    current = configured_provider()
    if current is None:
        return refusal_page(request, "provider_error", current)
    provider_row, _ = current
    scopes = list(preset(provider_row.kind, provider_row.tenant_id).scopes)
    next_url = safe_next(request.POST.get("next"))
    reauth = wants_reauth(request.POST)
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
            # Kept server-side in allauth's one-use state (this session),
            # with next_url: the callback reads both from there.
            data={"nonce": nonce, "reauth": reauth},
            scope=scopes,
            auth_params=auth_params(provider_row.kind, nonce, reauth=reauth),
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
