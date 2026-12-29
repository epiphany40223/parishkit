"""Google-only provider boundary with early admission and signed identity.

Allauth owns PKCE, authorization URL construction, state and provider exchange.
This application deliberately exposes none of its signup/password/connect/token
endpoints and never persists SocialAccount, SocialToken or Django User objects.
"""

import logging
import re
import secrets
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
import requests
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter, get_adapter
from allauth.socialaccount.internal import jwtkit, statekit
from allauth.socialaccount.models import SocialApp
from allauth.socialaccount.providers.base import AuthError
from allauth.socialaccount.providers.google.views import (
    CERTS_URL,
    ID_TOKEN_ISSUER,
    GoogleOAuth2Adapter,
)
from allauth.socialaccount.providers.oauth2.client import OAuth2Error
from allauth.socialaccount.providers.oauth2.views import OAuth2CallbackView
from django.conf import settings
from django.core.exceptions import MultipleObjectsReturned
from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import F
from django.http import HttpResponse, HttpResponseRedirect
from django.middleware.csrf import get_token, rotate_token
from django.shortcuts import render
from django.template.loader import render_to_string
from django.views.decorators.http import (
    require_GET,
    require_http_methods,
    require_safe,
)

from parishkit.config import ConfigError
from parishkit.logging import log_extra
from parishkit.stewardship.observability import (
    FailureKind,
    bound_correlation,
    class_name_of,
    debug_swallowed,
)
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)
from parishkit.stewardship.web.error_pages import GENERIC_DENIAL
from parishkit.stewardship.web.namespaces import (
    ADMIN_HOME,
    STILL_SIGNED_IN,
    admin_return_path,
)
from parishkit.stewardship.web.refusals import (
    UserFacingDenied,
    UserFacingGone,
    annotate,
    gone_response,
    mark_recorded,
    with_reason,
)
from parishkit.stewardship.web.security import login_denial
from parishkit.stewardship.web.sign_out import is_unfinished, unfinished_redirect

from .admin_session_store import SessionStore as AdminSessionStore
from .auth_incidents import record_account_refusal, record_login_rejection
from .google_places import GoogleBusy, busy_line_due, google_place
from .limiting import Counter, Limiter, LimiterUnavailable
from .models import OAuthStateConsumption, PolicyEpoch, PortalUser
from .policy import current_principal
from .policy_schema import normalized_domain, normalized_email
from .sessions import (
    authenticated_admin,
    database_now,
    end_admin,
    issue_admin,
    last_restore_at,
    revocation_epoch,
)


@dataclass(frozen=True)
class AuthRuntime:
    """Validated authority and limiter, assembled by the service startup owner."""

    store: object
    limiter: Limiter
    setup_complete: Callable[[], bool] | None = None

    def configured(self):
        """Read the owning setup marker every request; absence always fails closed.

        ADM-02 supplies its durable completed-setup marker after its atomic
        finalization. A prepared YAML snapshot alone is not completed setup.
        """
        if self.setup_complete is None:
            return False
        result = self.setup_complete()
        if type(result) is not bool:
            raise ConfigError("The setup completion marker is unavailable.")
        return result


def runtime():
    """Missing startup integration is unavailable, not a development auth bypass."""
    value = settings.STEWARDSHIP_AUTH_RUNTIME
    if not isinstance(value, AuthRuntime):
        raise LimiterUnavailable("Authentication is temporarily unavailable.")
    return value


# The longest wait, in seconds, that "Wait a few seconds" is true of, on the
# busy-link page (#3802) and the Admin's busy page (#4011: by default its bucket
# waits 1 second, and no failure window less than 30). By default a link refused
# by the link budget is admitted again after 1 second; a budget set much lower,
# or the in-memory fallback with no room for a new address (60 seconds), keeps
# "try again later".
BUSY_LINK_SECONDS = 5
# The path of an emailed link: one segment, in the characters its token is made
# of (cryptography.encode). It has no dot, slash, backslash, control or encoded
# character, so a browser opens it exactly as written (SEC-R-002).
LINK_PATH = re.compile(r"/access/[A-Za-z0-9_-]+")


def denial(
    *,
    status=403,
    retry=None,
    admin=True,
    sign_in=False,
    account=None,
    link_address="",
    account_limit=False,
    clock=False,
):
    """Retryable response, with no provider details, naming its refusal kind.

    The kind follows the status first: an outage (503) uses the
    temporary-unavailability text; a rate limit (429) reads "Too many
    sign-in attempts" on the Admin side (every Admin 429 is a sign-in
    route's), or "Sign-in is busy right now" when ``retry`` is at most
    ``BUSY_LINK_SECONDS`` (#4011), and the temporary text on the Family
    side, as Family ``denied()`` does, except an emailed link's short wait (#3802).
    ``link_address`` is that link request's own address: when ``retry`` is at
    most ``BUSY_LINK_SECONDS``, the page says to wait a few seconds and its
    button opens the same address again. Report views answer an outage with
    ``web.report_errors.report_unavailable`` instead, so Admins see a report
    error rather than this sign-in wording.

    Any other refusal of sign-in itself (``sign_in``: OAuth start, callback,
    login page) says why (#2116). ``account`` is ``(request, address)`` for
    the one case where Google verified the address this callback and policy
    gave it no Admin access: the page names that address, server-side in
    this response only, with a "Sign in with a different account" form.
    Every other sign-in refusal (cancelled at Google, a provider error, a
    used or expired OAuth state, a recovery-epoch change) reads "Sign-in
    didn't finish". Google does the authentication, so only the person who
    just proved control of an address learns whether it has access.
    ``clock`` is a sign-in refused for its token's times (#4066): the same
    heading, with the server's date and time as the reason.
    Any other refusal keeps the generic "Access unavailable" text for a
    reader without a current session; a browser's page load by a signed-in
    reader is drawn by the browser-error middleware without the sign-in
    wording instead, and a signed-in reader's script gets the typed
    ``denied`` JSON with that wording (``web.error_pages.GENERIC_DENIAL``,
    #2165, #2172).

    Every report view sends a ``PermissionError`` here, including the
    ``UserFacingGone`` refusal of a campaign that is not the current one
    (navigation rule 10, raised by ``reports.read_admission``). That one is
    answered with its own 410 page instead, which explains that reports
    show the current campaign only, rather than suggesting signing in again.
    A ``UserFacingDenied`` refusal (a Ministry leader who leads no Ministry
    now, #939) likewise keeps its 403 but shows its own plain explanation.
    Reading the exception being handled keeps that in one place instead of
    an extra ``except`` clause in every report view.
    """
    if account is not None and not sign_in:
        # The address page answers only the sign-in that just verified it;
        # a signed-in refusal naming an address would be a caller's mistake.
        raise ValueError("account is only for a sign-in refusal")
    error = sys.exception()
    if isinstance(error, UserFacingGone):
        debug_swallowed("admin request refused")
        return annotate(gone_response(error), error)
    if isinstance(error, UserFacingDenied):
        # A reviewed refusal says plainly why, still as a 403 (#939: a
        # Ministry leader who leads no Ministry now), never a sign-in prompt.
        debug_swallowed("admin request refused")
        return annotate(
            validation_response(
                [FieldError(ErrorCode.DENIED)], status=403, refusal=error.refusal
            ),
            error,
        )
    # Callers deny from inside an except block; record what actually failed.
    debug_swallowed("admin request denied")
    extra = {}
    if status == 429 and link_address and retry and retry <= BUSY_LINK_SECONDS:
        kind = "busy_link"
        extra = {"link_address": link_address}
    elif status == 503 or (status == 429 and not admin):
        kind = "unavailable"
    elif status == 429 and retry and retry <= BUSY_LINK_SECONDS:
        kind = "busy"
    elif status == 429:
        kind = "rate_limited"
        # A verified account's own window is fifteen minutes, a network's ten.
        extra = {"account_limit": account_limit or account is not None}
    elif account is not None:
        request, address = account
        kind = "no_access"
        extra = {"account": address, "csrf_token": get_token(request)}
    elif sign_in:
        kind = "clock" if clock else "unfinished"
    else:
        kind = ""
    response = login_denial(admin=admin, status=status, kind=kind, **extra)
    response.stewardship_safe_error = True
    if admin and not kind:
        # Its sign-in wording suits only a signed-out reader (#2165).
        setattr(response, GENERIC_DENIAL, True)
    if retry:
        response["Retry-After"] = str(min(3600, max(1, int(retry))))
    # The exception being handled, if any, names the refusal in its log;
    # without one this is an access check's own refusal (#1444).
    if error is not None:
        return annotate(response, error)
    return with_reason(response, "denied")


def ip_counter(limiter, source, *, initiation=False):
    """Callbacks count failures only; initiation is counted before state allocation."""
    return Counter(
        "admin_start" if initiation else "admin_callback",
        limiter.fingerprint("ip", source),
        limiter.limits.admin_starts if initiation else limiter.limits.admin_callbacks,
        600,
    )


def record_failure(request, *, identity="", counter=None, sampled=True):
    """Even early rejected callbacks contribute once; never parse tokens here.

    A request that only the per-minute bucket refused is ``record_busy``'s.

    ``counter`` is the limit of an account that Google verified. Its refusal
    counts there and not against its network, which a room of leaders shares
    (#4017): it proved who it is, and each try used up one start, counted at
    the address that made it. Whatever proves nothing has no ``counter`` and
    counts against its network.

    ``sampled=False`` skips the anonymous ``admin_login_denied`` sample for a
    refusal its caller has already named (``record_account_refusal``); the
    limiter accounting is the same either way.
    """
    if getattr(request, "auth_failure_counted", False):
        return 0
    request.auth_failure_counted = True
    # The sign-in's own record (the admin_login_denied sample, or the
    # caller's admin_login_refused) stands for this refusal: the refusal
    # log adds none (#1403).
    mark_recorded(request)
    limiter = runtime().limiter
    counter = counter or ip_counter(limiter, request.client_address)
    delay = limiter.counters([counter], failure=True)
    limiter.failed("admin", request.client_address, identity=identity)
    if sampled:
        record_login_rejection("admin_login_denied")
    return min(3600, delay * (2 if limiter.elevated("admin") else 1))


def record_busy(kind, source):
    """Count a request that only the per-minute bucket refused (#4011).

    Nothing looked at it, so it is no failed sign-in: it counts in the
    deployment-wide detector, never in its address's failures. Otherwise a
    room of leaders pressing at once would lock its own network out.
    """
    with suppress(LimiterUnavailable):
        runtime().limiter.failed(kind, source)


class AuthLimitMiddleware:
    """Run after trusted-client resolution, before session/state/provider access."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        """Secure opaque links alone use the bounded per-process outage fallback."""
        callback = request.path_info == "/admin/oauth/callback"
        admin = request.path_info in {
            "/admin/login",
            "/admin/oauth/start",
            "/admin/oauth/callback",
        }
        access = request.path_info.startswith("/access/")
        if not admin and not access:
            return self.get_response(request)
        try:
            limiter = runtime().limiter
            source = request.client_address
            delay = busy = limiter.bucket("admin" if admin else "access", source)
            if not busy and callback:
                delay = limiter.counters([ip_counter(limiter, source)])
            if delay:
                if callback and not busy:
                    record_failure(request)
                elif callback or access:
                    record_busy("admin" if admin else "family", source)
                # Decided before the token is read, so a refusal says nothing
                # of whether the link is valid. This runs before URL matching,
                # so the path can be anything under /access/, even one that a
                # browser resolves to another page ("x%2F..%2F..%2Fadmin");
                # only a link's own shape is offered again (SEC-R-002).
                link = LINK_PATH.fullmatch(request.path)
                return denial(
                    status=429,
                    retry=delay,
                    admin=admin,
                    link_address=request.get_full_path() if link else "",
                )
        except LimiterUnavailable:
            if access:
                from .family_authentication import outage

                return outage(request, office_phone="")
            return denial(status=503, retry=5)
        return self.get_response(request)


class GoogleBoundary(DefaultSocialAccountAdapter):
    """No account creation/connect flow may cross our PortalUser/session boundary."""

    def get_provider(self, request, provider, client_id=None):
        """Missing/ambiguous operational app configuration is retryable, not a 500."""
        try:
            return super().get_provider(request, provider, client_id=client_id)
        except (SocialApp.DoesNotExist, MultipleObjectsReturned):
            raise LimiterUnavailable(
                "Google login is temporarily unavailable."
            ) from None

    def is_open_for_signup(self, request, sociallogin):
        return False

    def pre_social_login(self, request, sociallogin):
        raise ImmediateHttpResponse(denial(sign_in=True))

    def get_requests_session(self):
        """allauth's session to Google, for tokens and certificates.

        allauth tells a refused code and a failure of Google's apart by
        nothing but text, so ``google_answered`` looks at each answer first.
        Each request, its redirects and body included, holds one of the few
        places for sign-ins at Google (#4109).
        """
        session = super().get_requests_session()
        session.hooks["response"].append(google_answered)
        ask = session.request

        def request(*args, **kwargs):
            """allauth's own request with its time limit, once a place is free."""
            with google_place():
                return ask(*args, **kwargs)

        session.request = request
        return session

    def on_authentication_error(self, request, provider, **kwargs):
        """Discard provider exceptions, raw callback parameters and identity hints.

        What the visitor can bring about counts against the network: an error
        in the callback's address, a made-up code, a token that doesn't fit.
        What only this server's clock or Google can does not (#4066, #4105).
        """
        error = kwargs.get("exception")
        if kwargs.get("error") == AuthError.CANCELLED:
            raise ImmediateHttpResponse(denial(sign_in=True))
        if isinstance(error, TokenTimeRefused):
            raise ImmediateHttpResponse(refused_for_time(request, error))
        if isinstance(error, requests.RequestException):
            raise ImmediateHttpResponse(failed_at_google(request, error))
        try:
            delay = record_failure(request)
            response = denial(status=429 if delay else 403, retry=delay, sign_in=True)
        except LimiterUnavailable:
            response = denial(status=503, retry=5)
        raise ImmediateHttpResponse(response)


# Tolerated difference, in seconds, between this server's clock and Google's,
# for every time in an identity token (#4066); Sync's sign-in has the same
# (sync/accounts/identity.py). The library allows none, so a clock one second
# slow refused everybody.
TOKEN_LEEWAY = 60


class GoogleFailed(requests.RequestException):
    """Google answered a sign-in with a failure of its own (#4105)."""


def google_answered(response, **kwargs):
    """Raise ``GoogleFailed`` for an answer that judges nobody's sign-in.

    That is a 429 or a 5xx, and a 200 that isn't a JSON object, such as an
    empty body or a web page. Every other 4xx is left to allauth and counts,
    readable or not: Google refuses a made-up or used code with a 400.
    """
    status = response.status_code
    if status == 429 or status >= 500:
        raise GoogleFailed("Google sign-in is unavailable.")
    if status == 200:
        try:
            readable = isinstance(response.json(), dict)
        except (ValueError, RecursionError):
            readable = False
        if not readable:
            raise GoogleFailed("Google sign-in is unavailable.")


class TokenTimeRefused(OAuth2Error):
    """Google signed the token, but its times are off by more than the leeway."""


def signed_claims(client_id, credential):
    """The claims of an identity token that Google signed for this site.

    allauth's own ``_verify_and_decode`` can't be given a tolerance, so this
    makes its two calls itself: allauth still fetches Google's certificates and
    picks the key (``jwtkit.fetch_key``), and PyJWT, called with a leeway,
    still checks everything else as strictly. RS256 is named here, never taken
    from the token.

    PyJWT checks the signature before any claim, so ``TokenTimeRefused`` is
    raised only for a token that Google signed.
    """
    _, key = jwtkit.fetch_key(
        credential, CERTS_URL, jwtkit.lookup_kid_pem_x509_certificate
    )
    try:
        claims = jwt.decode(
            credential,
            key,
            algorithms=["RS256"],
            audience=client_id,
            issuer=ID_TOKEN_ISSUER,
            leeway=TOKEN_LEEWAY,
            options={"require": ["iss", "sub", "aud", "exp", "iat"]},
        )
    except (jwt.ExpiredSignatureError, jwt.ImmatureSignatureError) as error:
        raise TokenTimeRefused("Verified identity is unavailable.") from error
    jwtkit.verify_jti(claims)
    return claims


def refused_for_time(request, error):
    """Refuse a sign-in for its token's times: the clock's fault, not a guess.

    It doesn't count toward its network's failed callbacks or the abuse
    detector (#4066): only a token Google signed gets here, through a one-use
    state whose start was counted at the address that made it, and nothing was
    learned from it. The anonymous audit sample stays. ``error_class`` tells
    the operator which way the clock is off: ``ImmatureSignatureError`` when
    it is behind Google's, ``ExpiredSignatureError`` when it is ahead.
    """
    LOGGER.warning(
        "Admin sign-in refused: this server's date and time differ from "
        "Google's by more than %d seconds.",
        TOKEN_LEEWAY,
        extra=log_extra(
            {
                "correlation_id": bound_correlation(),
                "failure_kind": FailureKind.SIGN_IN_CLOCK,
                "error_class": class_name_of(error.__cause__),
            }
        ),
    )
    return _refused_uncounted(request, clock=True)


def failed_at_google(request, error):
    """End a sign-in that Google didn't answer, or answered with a failure.

    Or that found no place to ask Google (``GoogleBusy``, #4109). A burst of
    those logs one line a minute from each web process.

    Like ``refused_for_time``, it counts neither toward its network's failed
    callbacks nor in the abuse detector (#4105): else ten tries of a room of
    Ministry leaders during Google's outage would lock the room out. Nobody
    learns whether a code was right, and each try used up a one-use state
    whose start was counted at the address that made it. ``error_class``
    tells the operator a timeout from a refused connection or an answer.
    """
    if not isinstance(error, GoogleBusy) or busy_line_due():
        LOGGER.warning(
            "Admin sign-in didn't finish: Google didn't answer, answered with "
            "a failure, or had too many sign-ins waiting for it.",
            extra=log_extra(
                {
                    "correlation_id": bound_correlation(),
                    "failure_kind": FailureKind.SIGN_IN_GOOGLE,
                    "error_class": class_name_of(error),
                }
            ),
        )
    return _refused_uncounted(request)


def _refused_uncounted(request, *, clock=False):
    """The page of a sign-in whose failure isn't the visitor's, sampled only."""
    mark_recorded(request)
    try:
        record_login_rejection("admin_login_denied")
    except LimiterUnavailable:
        return denial(status=503, retry=5)
    return denial(sign_in=True, clock=clock)


class SignedGoogleAdapter(GoogleOAuth2Adapter):
    """Require signed OIDC claims even after a direct TLS-protected token exchange."""

    def complete_login(self, request, app, token, **kwargs):
        """A userinfo-only response cannot establish signed hosted-domain evidence."""
        credential = kwargs["response"].get("id_token")
        if type(credential) is not str or not 0 < len(credential) <= 16384:
            raise OAuth2Error("Verified identity is unavailable.")
        try:
            if jwt.get_unverified_header(credential).get("alg") != "RS256":
                raise OAuth2Error("Verified identity is unavailable.")
            claims = signed_claims(app.client_id, credential)
        except (jwt.PyJWTError, ValueError, KeyError, TypeError):
            raise OAuth2Error("Verified identity is unavailable.") from None
        state = request.stewardship_oauth_state
        nonce = claims.get("nonce")
        if (
            type(nonce) is not str
            or len(nonce) > 128
            or not nonce.isascii()
            or not secrets.compare_digest(nonce, state["data"]["nonce"])
            or claims.get("email_verified") is not True
            or type(claims.get("sub")) is not str
            or not 0 < len(claims["sub"]) <= 255
            or type(claims.get("exp")) is not int
            or type(claims.get("iat")) is not int
        ):
            raise OAuth2Error("Verified identity is unavailable.")
        try:
            email = normalized_email(claims.get("email"))
            hosted = normalized_domain(claims["hd"]) if "hd" in claims else None
        except ConfigError:
            raise OAuth2Error("Verified identity is unavailable.") from None
        authenticated_at = verified_authentication_time(claims, state)
        raise ImmediateHttpResponse(
            complete_identity(
                request, claims["sub"], email, hosted, authenticated_at=authenticated_at
            )
        )


def verified_authentication_time(claims, state):
    """Preserve signed provider authentication independently of local login time.

    The one-use nonce binds this exchange; auth_time, when present, records
    the provider's authentication, which may predate it. Google never sends
    auth_time (its discovery document lists no such claim), so the token's
    issue time stands in: the nonce binds this token to a sign-in started
    here within 15 minutes. The instant is recorded on the session and on
    privileged actions; no action requires it to be recent (#1547). An
    auth_time that is present is still validated. The token's time may be
    ahead of this server's by the tolerance its decoding allowed; auth_time
    against iat compares Google's clock with itself, so it needs no more.
    """
    now = database_now()
    authenticated = claims["auth_time"] if "auth_time" in claims else claims["iat"]
    initiated = state.get("data", {}).get("initiated_at")
    if (
        type(authenticated) is not int
        or type(initiated) is not int
        or not now.timestamp() - 900 <= initiated <= now.timestamp()
        or not 0 < authenticated <= now.timestamp() + TOKEN_LEEWAY
        or authenticated > claims["iat"] + 30
    ):
        raise OAuth2Error("Verified identity is unavailable.")
    return min(now, datetime.fromtimestamp(authenticated, UTC))


def _started_before_restore(data):
    """Whether a pending sign-in came out of a restored backup (#3727).

    ``initiated_at`` is in whole seconds, so the restore's time is too: a
    sign-in started in the restore's own second is a new one, since web is
    stopped while a restore runs. A malformed instant is refused, as
    ``verified_authentication_time`` refuses it.
    """
    restored_at = last_restore_at()
    if restored_at is None:
        return False
    initiated = data.get("initiated_at")
    return type(initiated) is not int or initiated < int(restored_at.timestamp())


# The session key naming the last sign-in this browser itself used up.
SPENT_STATE = "spent_sign_in"


class GoogleCallback(OAuth2CallbackView):
    """State is one-use and recovery-bound before any external provider request."""

    def _get_state(self, request, provider):
        """Admit a sign-in this browser started, once.

        After Back to Google's list of accounts a second choice brings a state
        that is used up (#4021). It never reaches Google, so which account was
        chosen stays unknown. Two such callbacks are no failed sign-in:

        - A signed-in browser's goes to Home, at a fixed address (SEC-R-002)
          whose query makes the page say whose session it is (#4024).
          The check reads only: a prepared link neither replaces nor renews
          the session, and does no more than a link to Home would. Changed
          roles are no sign-out (``stale_authority``): Home applies them.
        - One for the sign-in this browser's own session used up last was
          judged at its first use. Only the page says that it didn't finish.

        Nor is a sign-in that this browser's own session still holds, but that
        waited at Google longer than allauth's ten minutes (#4025). It is used
        up here. Each took a counted start; the per-minute limit holds repeats,
        which reach no provider and say nothing new. The session, which only
        this browser's cookie opens, proves who started it, and keeps it until
        it ends itself (15 minutes after the last start, unless signed in) or a
        new start clears it.

        Every other unknown state counts against its network.
        """
        state_id = request.GET.get("state")
        started = statekit.get_states(request).get(state_id)
        if started is None:
            if authenticated_admin(
                request, store=runtime().store, read_only=True, stale_authority=True
            ):
                return None, HttpResponseRedirect(f"{ADMIN_HOME}?{STILL_SIGNED_IN}")
            if state_id and state_id == request.session.get(SPENT_STATE):
                return None, denial(sign_in=True)
        elif time.time() - started[1] > statekit.STATE_TTL:
            statekit.unstash_state(request, state_id=state_id, provider_id=provider.id)
            request.session[SPENT_STATE] = state_id
            return None, denial(sign_in=True)
        state, response = super()._get_state(request, provider)
        if response:
            return state, response
        data = state.get("data", {})
        if (
            data.get("recovery_epoch") != revocation_epoch()
            or not data.get("nonce")
            or _started_before_restore(data)
        ):
            delay = record_failure(request)
            return None, denial(status=429 if delay else 403, retry=delay, sign_in=True)
        request.stewardship_oauth_state = state
        fingerprint = runtime().limiter.fingerprint(
            "oauth_state", request.session.session_key + "\x00" + data["nonce"]
        )
        _, created = OAuthStateConsumption.objects.get_or_create(
            fingerprint=fingerprint,
            defaults={"expires_at": database_now() + timedelta(minutes=15)},
        )
        if not created:
            delay = record_failure(request)
            return None, denial(status=429 if delay else 403, retry=delay, sign_in=True)
        # Persist the one-use receipt before provider I/O, independently of later
        # session saves by simultaneous browser tabs or callback requests.
        request.session[SPENT_STATE] = state_id
        request.session.save()
        return state, response


LOGGER = logging.getLogger(__name__)

# The message and SQLSTATE of stewardship_portal_session_admission_v1's
# refusal (schema/functions.sql); only that refusal becomes a sign-in denial.
_ADMISSION_REFUSAL = "Admin session requires a current authorized principal"


def _session_admission_refused(error):
    """Say whether an IntegrityError is the Admin session insert guard's refusal."""
    cause = error.__cause__
    message = getattr(getattr(cause, "diag", None), "message_primary", None) or ""
    return getattr(cause, "sqlstate", None) == "23514" and message.startswith(
        _ADMISSION_REFUSAL
    )


def complete_identity(request, subject, email, hosted, *, authenticated_at):
    """Only a verified Google identity can be created or refresh its email claims.

    The recovery epoch comes from the one-use OAuth state the callback
    admitted; everything after that is the shared identity core,
    ``establish_identity``, which the LOCAL test sign-in also calls.
    """
    data = request.stewardship_oauth_state["data"]
    return establish_identity(
        request,
        subject,
        email,
        hosted,
        authenticated_at=authenticated_at,
        recovery_epoch=data["recovery_epoch"],
        # Checked again here, though the sign-in stored only a checked path.
        destination=admin_return_path(data.get("next")),
    )


def establish_identity(
    request,
    subject,
    email,
    hosted,
    *,
    authenticated_at,
    recovery_epoch,
    destination=ADMIN_HOME,
):
    """The post-verification identity core shared by every Admin sign-in path.

    The caller has already verified who is signing in: the Google callback
    with signed OIDC claims, or the LOCAL test sign-in with its one-time
    token. This function does everything after that, identically for both:
    the identity rate limiter, the recovery-epoch check (``recovery_epoch``
    is the epoch the sign-in started under, and must still be current),
    ``PortalUser`` get-or-create and the disabled check, current-policy
    authorization, ``issue_admin``, the SQL session guard's
    ``IntegrityError`` handling and the CSRF rotation. Neither path may call
    ``issue_admin`` on its own, so sessions, audit and login rules cannot
    drift apart.

    A new session replaces whatever the browser held, the CSRF secret
    rotates and the browser goes to ``destination``: the Admin home, or
    the Admin page an ended session was sent to sign in from (#2058),
    which the caller has passed through ``admin_return_path``. There is no
    step-up sign-in that keeps a session (#1547).
    """
    service = runtime()
    epoch = (
        PolicyEpoch.objects.order_by("-sequence")
        .values_list("sequence", flat=True)
        .first()
    )
    if epoch is None:
        raise ConfigError("Authentication policy is unavailable.")
    fingerprint = service.limiter.fingerprint("identity", subject + "\x00" + email)
    counter = Counter(
        f"admin_identity_{epoch}",
        fingerprint,
        service.limiter.limits.admin_identity,
        900,
    )
    delay = service.limiter.counters([counter])
    if delay:
        record_failure(request, identity=fingerprint, counter=counter)
        return denial(status=429, retry=delay, account_limit=True)
    with transaction.atomic():
        if recovery_epoch != revocation_epoch():
            return denial(sign_in=True)
        user, created = PortalUser.objects.select_for_update().get_or_create(
            google_subject=subject,
            defaults=dict(
                email=email, hosted_domain=hosted, verified_at=database_now()
            ),
        )
        if not created:
            PortalUser.objects.filter(pk=user.pk).update(
                email=email,
                hosted_domain=hosted,
                verified_at=database_now(),
                version=F("version") + 1,
            )
        principal = None if user.disabled else current_principal(service.store, user.pk)
        if principal is not None and principal.roles:
            # A session this browser let go idle, expire or lose its
            # authority ends with that reason first, as admission records
            # it; issue_admin then ends a live one as admin_reauthenticated.
            authenticated_admin(request, store=service.store)
            try:
                issue_admin(
                    request,
                    user.pk,
                    store=service.store,
                    authenticated_at=authenticated_at,
                )
            except IntegrityError as error:
                # The SQL session guard (#306) re-checks the Admin rule at the
                # insert. A policy activation that removed it after
                # current_principal ends in the ordinary denial, not a 500;
                # the insert's savepoint has already rolled back. Any other
                # integrity violation is a bug and still fails loudly.
                if not _session_admission_refused(error):
                    LOGGER.warning(
                        "Admin sign-in failed an unexpected database invariant"
                    )
                    raise
                LOGGER.warning(
                    "Admin sign-in denied: the SQL session guard found no "
                    "current Admin rule"
                )
                request.session = AdminSessionStore()
                principal = None
            else:
                rotate_token(request)
    if principal is None or not principal.roles:
        # Google verified this account and policy refused it, so the audit
        # entry names the account, bounded per account and deployment-wide
        # (#953), in place of the anonymous sample. Limiter accounting runs
        # first so it still counts the attempt if the audit write fails.
        delay = record_failure(
            request, identity=fingerprint, counter=counter, sampled=False
        )
        record_account_refusal(user.pk)
        # Only this branch names the address: Google verified it on this
        # callback, so the person seeing it is the one who controls it.
        return denial(
            status=429 if delay else 403,
            retry=delay,
            sign_in=True,
            account=(request, email),
        )
    service.limiter.clear(counter)
    return HttpResponseRedirect(destination)


@require_http_methods(["GET", "HEAD", "POST"])
def login(request):
    """Only a CSRF-protected POST initiates authentication; ignore dynamic scopes.

    The sign-in returns to the Admin home, or to the Admin page in the
    form's ``next`` (``admin_return_path`` accepts only a same-origin Admin
    page; anything else means home). A page load whose session had ended
    is sent here with that page as ``next`` and the fixed ``ended=1`` flag,
    which shows a short notice (#2058). A refused sign-in's retry link is
    plain ``/admin/login``, so that sign-in opens the Admin home. Google is
    asked only to let the person choose an account
    (``prompt=select_account``); it ignores ``max_age``, so none is sent
    (#1547).
    """
    try:
        service = runtime()
        if request.method != "POST":
            destination = admin_return_path(request.GET.get("next"))
            return render(
                request,
                "stewardship/login.html",
                {
                    "ended": request.GET.get("ended") == "1",
                    "signout_unfinished": is_unfinished(request),
                    # A cancelling Sign out during setup (#2272): fixed flags.
                    "setup_cancelled": request.GET.get("setup")
                    in {"cancelled", "cancelled-finishing"},
                    "setup_finishing": request.GET.get("setup")
                    == "cancelled-finishing",
                    "next": None if destination == ADMIN_HOME else destination,
                },
            )
        limiter = service.limiter
        counter = ip_counter(limiter, request.client_address, initiation=True)
        delay = limiter.counters([counter])
        if delay:
            return denial(status=429, retry=delay)
        limiter.counters([counter], failure=True)
        nonce = secrets.token_urlsafe(32)
        if "principal" not in request.session:
            request.session.set_expiry(database_now() + timedelta(minutes=15))
        provider = get_adapter(request).get_provider(request, "google")
        return provider.redirect(
            request,
            process="login",
            next_url=ADMIN_HOME,
            data={
                "nonce": nonce,
                "recovery_epoch": revocation_epoch(),
                "initiated_at": int(database_now().timestamp()),
                # Where the callback sends the browser: a checked Admin page.
                "next": admin_return_path(request.POST.get("next")),
            },
            scope=["openid", "email"],
            auth_params={
                "nonce": nonce,
                "prompt": "select_account",
            },
        )
    except (LimiterUnavailable, ConfigError):
        return denial(status=503, retry=5)


@require_GET
def callback(request):
    """All errors use the same safe retry page; the library owns exchange failures."""
    try:
        return GoogleCallback.adapter_view(SignedGoogleAdapter)(request)
    except (LimiterUnavailable, ConfigError):
        return denial(status=503, retry=5)


@require_http_methods(["GET", "HEAD", "POST"])
def logout(request):
    """CSRF-protected logout revokes authority and drops only the Admin cookie.

    A GET signs nobody out (``web/sign_out.py``).
    A command session's key presented here is refused as tampering first,
    which also ends its automation session (``misused``).
    """
    if request.method != "POST":
        return unfinished_redirect(request)
    from .automation_sessions import MARKER, refuse_web_session

    if request.session.get(MARKER) is not None:
        refuse_web_session(request.session)
        request.session = AdminSessionStore()
        return HttpResponseRedirect("/admin/login")
    notice = _cancel_setup_on_logout(request)
    end_admin(request)
    return HttpResponseRedirect(
        "/admin/login" + (f"?setup=cancelled{notice}" if notice is not None else "")
    )


def _cancel_setup_on_logout(request):
    """Cancel the owned setup attempt a Sign out asked to cancel (#2272).

    Only a POST field ``cancel_setup`` (the attempt's id) asks. Returns ""
    after a cancelled collecting attempt and "-finishing" after a finishing
    one (the suffix of the sign-in page's fixed ``setup`` flag), or None
    when nothing was cancelled. Sign out is an escape hatch, so a refused or
    failed cancellation never blocks it: the session still ends and the
    scheduler expires the attempt with reason ``session``, as for a plain
    logout. Ownership is checked by the cancellation itself.
    """
    raw = request.POST.get("cancel_setup")
    if not raw:
        return None
    from parishkit.stewardship.storage import StaleRecordError

    from .setup_cancellation import cancel_for_sign_out

    # The cancellation authenticates the request, which may rotate a stale
    # session (replacing request.session) and then roll that back when the
    # attempt is refused. Always put the browser's own session back, so the
    # sign-out revokes the row the cookie names, never a rolled-back new one.
    original = request.session
    try:
        kind = cancel_for_sign_out(request, runtime(), UUID(raw))
    except (
        ConfigError,
        DatabaseError,
        LimiterUnavailable,
        LookupError,
        PermissionError,
        StaleRecordError,
        ValueError,
    ):
        kind = None
    except Exception:
        # Sign out must always end the session, whatever went wrong.
        LOGGER.exception("Setup cancellation during sign-out failed.")
        kind = None
    finally:
        request.session = original
    return {"collecting": "", "finishing": "-finishing"}.get(kind)


def _review_counts(request, caller, principal, store, live):
    """The Review work cards that changed since the page drew them (#2174).

    ``live`` is the cards a review region drew (``review_live.drawn``). The
    counts are read as My review work reads them (``review_work.observe``),
    in one snapshot, and the panels built from the viewer's menu, as both
    My review work and Admin Home draw them; a Ministry leader's page draws
    its Step 2 choices instead, as one item (#2405), or nothing once the
    leader leads no Ministry here. With no card changed
    the answer is empty and nothing is recorded; otherwise it is the panels
    (or the choices), and the dashboard view is recorded once, marked
    automatic (#1620).
    """
    from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
    from parishkit.stewardship.audit.services import record_action
    from parishkit.stewardship.web.review_live import item_key, item_token

    from . import review_work
    from .admin_context import portal_chrome

    observed = review_work.observe(principal, store)
    if observed is None:
        return denial(status=503, retry=5)
    config, review, now = observed
    request._stewardship_display_now = now
    request._stewardship_display_configuration = config
    chrome = portal_chrome(request).get("admin_chrome") or {}
    steps = review_work.leader_steps(chrome, review, principal)
    if steps is not None:
        # A Ministry leader's page draws its Step 2 choices as one item
        # (#2405), keyed and tokened as review-leader-choices.html does.
        token = item_token(steps)
        drawn = live.get(item_key("choices", "leader"), token)
        changed = steps.offered and drawn != token
        template, context = "stewardship/review-leader-choices.html", {"steps": steps}
    else:
        panels = review_work.panels(chrome, review) if review["campaign"] else []
        changed = sum(
            1
            for panel in panels
            for card in panel.cards
            if live.get(item_key(card.label, panel.stream), item_token(card))
            != item_token(card)
        )
        template = "stewardship/review-work-panels.html"
        context = {"panels": panels, "nested": not review_work.lands_here(principal)}
    body = b""
    if changed:
        body = render_to_string(template, context).encode()
        with transaction.atomic():
            if authenticated_admin(caller, store=store, read_only=True) != principal:
                return denial(status=403)
            record_action(
                Action.DASHBOARD_VIEWED,
                actor_kind=ActorKind.PORTAL_USER,
                actor_id=principal.identity,
                parish_id=config.active_configuration.parish.pk,
                campaign_id=config.current_campaign_id,
                context={"outcome": Outcome.SUCCEEDED, "automatic": True},
            )
    response = HttpResponse(body, content_type="text/html; charset=utf-8")
    response["Cache-Control"] = "no-store"
    return response


@require_safe
def index(request):
    """Show Home, or My review work, under fresh, capability-filtered authorization.

    Staff and Ministry leaders sign in to My review work instead of Home
    (review pipeline spec, "Role views", decision 8; ``review_work``); an
    Administrator keeps Home. Both are the dashboard view for the audit.
    """
    from parishkit.stewardship.audit.schemas import Action, ActorKind, Outcome
    from parishkit.stewardship.audit.services import record_action
    from parishkit.stewardship.web import drawn_answers, review_live

    from . import review_work
    from .admin_caller import AdminCaller
    from .admin_dashboard import observe
    from .sessions import automatic_read

    try:
        # The Review work cards' review region check (#2174): its drawn
        # cards, answered by ``_review_counts``. It never extends the
        # sign-in, whatever its headers say (``review_live.checking``).
        live = review_live.drawn(request)
    except ValueError:
        return denial(status=400)
    passive = automatic_read(request) or review_live.checking(request)
    try:
        service = runtime()
        caller = AdminCaller.from_request(request)
        # A read-only automation session reads Home too (the admin-automation
        # spec's Scopes); it never renews activity, which the seam refuses.
        principal = authenticated_admin(
            caller, store=service.store, activity=not passive and not caller.read_only
        )
        if live is not None and principal is not None:
            return _review_counts(request, caller, principal, service.store, live)
        if principal is None:
            # With the ended flag when the browser still had a session
            # (#2058), as every other Admin page load does.
            from parishkit.stewardship.web.error_pages import sign_in_address

            return HttpResponseRedirect(sign_in_address(request, ended=True))
        landing = review_work.lands_here(principal)
        if landing:
            observed = review_work.observe(principal, service.store, page=True)
        else:
            observed = observe(principal, service.store)
        if observed is None:
            return denial(status=503, retry=5)
        config, data, now = observed
        # The chrome renders right after the snapshot; it reuses this
        # instant, read inside that snapshot, instead of another clock query.
        request._stewardship_display_now = now
        # Presentation only: this exact projection is already verified and
        # captured with the summary in the same snapshot. Rendering happens
        # after release; chrome must use that observation, not independently
        # choose a newer projection for the same response.
        request._stewardship_display_configuration = config
        if not landing and data.get("review"):
            # Home's Review work counts ride on the menu's open-count
            # statement (review_work.with_counts), which reads this.
            request._stewardship_review_flags = data["review"]["flags"]
        response = render(
            request,
            "stewardship/my-review-work.html" if landing else "stewardship/home.html",
            {
                "principal": principal,
                "configuration": config,
                ("review" if landing else "dashboard"): data,
                # A Ministry leader's Step 1 names the answers the page was
                # drawn with, as a report page's export does (#3151).
                **(
                    {"answers_scope": drawn_answers.token(data["scope"])}
                    if landing and data["scope"]
                    else {}
                ),
            },
        )
        with transaction.atomic():
            if (
                authenticated_admin(caller, store=service.store, read_only=True)
                != principal
            ):
                return denial(status=403)
            # A rendered-but-revoked or failed response never claims a successful
            # disclosure. The request boundary owns failure/denial diagnostics.
            record_action(
                Action.DASHBOARD_VIEWED,
                actor_kind=ActorKind.PORTAL_USER,
                actor_id=principal.identity,
                parish_id=config.active_configuration.parish.pk,
                campaign_id=config.current_campaign_id,
                context={"outcome": Outcome.SUCCEEDED},
            )
        response["Cache-Control"] = "no-store"
        return response
    except (LimiterUnavailable, ConfigError, DatabaseError):
        return denial(status=503, retry=5)
