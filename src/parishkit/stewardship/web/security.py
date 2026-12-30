"""Trusted ingress, uniform private errors and browser security headers.

OPS-03/OPS-04 must supply STEWARDSHIP_PROXY_HOPS and the validated
STEWARDSHIP_TRUSTED_PROXY_NETWORKS from the actual private proxy topology.
browser_settings is the transport/browser projection; runtime_web assembles it
only after admitting the operational mounts, SQL roles and credentials.
Internal networks must exclude public ingress peers. Known proxy peers cannot
use internal routes even when forwarding headers are absent; OPS-03 must retain
the separate ingress deny rules and must not trust an entire shared network.
"""

from contextlib import nullcontext
from enum import StrEnum
from ipaddress import ip_address, ip_network
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import DisallowedHost
from django.http import HttpResponse
from django.template.loader import render_to_string

from parishkit.stewardship.deployment import DeploymentProfile
from parishkit.stewardship.web.design_tokens import TEAL, using_palette

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "font-src 'self'; connect-src 'self'; "
    "form-action 'self' https://accounts.google.com; base-uri 'none'; "
    "frame-ancestors 'none'; object-src 'none'"
)
# A page that previews a chosen image (setup's Parish logos, #2270, and
# Parish logos, #2279) also lets its own script show the file as a blob:
# object URL, which 'self' does not cover. Only those pages' responses ask
# for it (stewardship_blob_images).
CSP_BLOB_IMAGES = CSP.replace("img-src 'self'", "img-src 'self' blob:")
# Hosted files (#346) are served under this policy instead: nothing may load
# or run, and the bytes are never framed.
FILE_CSP = "default-src 'none'; sandbox; frame-ancestors 'none'"
# Public byte routes whose views may choose their own caching; see
# keeps_own_caching().
OWN_CACHING_PREFIXES = ("/branding/", "/files/")
# The only addresses a search engine may keep (#4404): the sign-in page and the
# public information pages. Every other answer asks engines not to keep it, such
# as a hosted file or the page of a refused personal link that somebody posts in
# public. A valid personal link sends an engine, which keeps no cookies, on to /.
# Whether engines obey the header on those redirects isn't known, so / also names
# its own address (canonical_url in family-base.html). There is no robots.txt
# that forbids addresses: an engine that may not read a page can't see its noindex.
SEARCHABLE_PATHS = frozenset({"/", "/about/", "/privacy/", "/terms/"})
FORWARDED = (
    "HTTP_FORWARDED",
    "HTTP_X_FORWARDED_FOR",
    "HTTP_X_FORWARDED_PROTO",
    "HTTP_X_FORWARDED_HOST",
    "HTTP_X_FORWARDED_PORT",
    "HTTP_X_FORWARDED_SSL",
    "HTTP_X_REAL_IP",
    "HTTP_CF_CONNECTING_IP",
    "HTTP_TRUE_CLIENT_IP",
    "HTTP_CLIENT_IP",
    "HTTP_FRONT_END_HTTPS",
)


def browser_settings(deployment):
    """Validated startup applies this profile without enabling production itself.

    Internal health is exempt from redirects, not ingress authorization. Do not
    infer trust from a Forwarded header or use Django's unchecked proxy shortcut.
    """
    if not isinstance(deployment.profile, DeploymentProfile):
        raise ValueError("A canonical deployment profile is required.")
    # Behind Caddy (production and LOCAL) every browser connection is HTTPS, so
    # cookies are secure and HTTP redirects. Only production pins HTTPS with
    # HSTS: a LOCAL developer runs other plain-HTTP services on localhost and
    # must not have the browser pin that whole host (#476).
    production = deployment.profile is DeploymentProfile.PRODUCTION
    https = deployment.profile.behind_proxy
    origin = urlsplit(deployment.public_origin)
    if (
        not origin.hostname
        or origin.username
        or origin.password
        or origin.query
        or origin.fragment
        or origin.path not in {"", "/"}
        or origin.scheme not in {"https", "http"}
        or (https and origin.scheme != "https")
    ):
        if deployment.profile is DeploymentProfile.LOCAL:
            raise ValueError("A valid HTTPS origin behind the proxy is required.")
        raise ValueError("A valid secure canonical production origin is required.")
    return {
        "STEWARDSHIP_CANONICAL_HOST": origin.hostname,
        "ALLOWED_HOSTS": [
            f"[{origin.hostname}]" if ":" in origin.hostname else origin.hostname
        ],
        "CSRF_TRUSTED_ORIGINS": [deployment.public_origin.rstrip("/")],
        "SESSION_COOKIE_SECURE": https,
        "CSRF_COOKIE_SECURE": https,
        "SECURE_SSL_REDIRECT": https,
        "SECURE_HSTS_SECONDS": 31536000 if production else 0,
        "SECURE_HSTS_INCLUDE_SUBDOMAINS": False,
        "SECURE_HSTS_PRELOAD": False,
        "SECURE_PROXY_SSL_HEADER": None,
        "SECURE_REDIRECT_EXEMPT": [r"health/(live|ready)$", r"metrics$"],
    }


def private_response(message, *, status=200):
    """Use only caller-owned messages; never reflect paths, queries or exceptions."""
    response = HttpResponse(
        message, status=status, content_type="text/plain; charset=utf-8"
    )
    response["Cache-Control"] = "no-store"
    response["Referrer-Policy"] = "no-referrer"
    if status >= 400:
        # A plain-text refusal says no more than its status: the refusal log
        # records the code it stands for (#1403).
        from .refusals import with_status_code

        with_status_code(response)
    return response


# Denial kinds select only the fixed message category, never a reason within
# it. "code" and "link" are the Family portal's generic credential failures;
# "unavailable" is a limiter/configuration outage, or a Family rate limit
# ("code" is also the 429 of a refused code that itself reached a limit,
# #4305);
# "unchecked" is such an outage met by a Family code or link, which was
# therefore not checked, right or wrong (#4293);
# "busy_link" is the one Family rate limit that ends within seconds, the
# emailed links' (#3802), and "wrong_codes" the one a network's wrong Family
# codes cause, whether the code now typed is right or wrong (#3753).
# The Admin sign-in kinds (#2116) say what kind of refusal it was, because
# Google does the authentication: "no_access" (Google verified the account
# but it has no Admin access), "unfinished" (Google sign-in didn't complete),
# "busy" (too many requests this minute, over within seconds, #4011) and
# "rate_limited" (too many attempts). The empty default keeps the
# original generic text used by signed-in Admin refusals and by Family fetch
# endpoints whose bodies are never displayed.
DENIAL_KINDS = frozenset(
    {
        "",
        "code",
        "link",
        "busy_link",
        "wrong_codes",
        "unavailable",
        "unchecked",
        "unchecked_link",
        "no_access",
        "unfinished",
        "clock",
        "busy",
        "rate_limited",
    }
)


def login_denial(
    *,
    admin=False,
    status=403,
    public_content="",
    kind="",
    account="",
    csrf_token=None,
    branding=None,
    admin_return=False,
    link_address="",
    account_limit=False,
    links_work=False,
    office_phone=None,
):
    """Accessible error with a fixed retry route, never an input redirect.

    An Admin ``busy`` page's link is empty: the browser loads its own address
    again, and nothing of the request is put into the page (SEC-R-002, #4017).

    The one exception is ``busy_link``, whose "Try again" opens
    ``link_address``: the address this very request was for, an emailed link
    refused before its token was read (#3802). The caller checks that it has
    a link's shape and nothing else (SEC-R-002). The browser already has it in
    its address bar and history, and the page is ``no-store`` and, under
    /access/, ``no-referrer``.

    Callers choose ``kind`` from ``DENIAL_KINDS`` by denial category alone, so
    every reason within one category renders the same content. ``no_access``
    alone also shows ``account``, the address Google verified on this very
    callback, and a CSRF-protected "Sign in with a different account" form,
    so it needs the request's ``csrf_token``; the address is rendered into
    this response only, never into a URL, query string or cookie (#2116).
    ``account_limit`` makes an Admin ``rate_limited`` page say fifteen
    minutes, the window of one account's limit, instead of a network's ten.
    ``links_work`` makes an ``unchecked`` page, a typed code's, suggest the
    emailed link; ``unchecked_link`` is an opened link's.
    ``office_phone``, unless None, adds a Family page's line to call the parish
    office, with that number when it isn't empty (#4293).

    ``branding`` is the parish name and logo for the header (#2597), the same
    public values the Family sign-in page shows. A Family caller looks them
    up; without them the header is neutral, and only the palette is read here. An
    Admin refusal's card names the parish too (#3153): its many callers have
    no request, so it takes the request's own lookup
    (``branding_context.request_branding``), which gives nothing when the
    settings cannot be read. An outage (503) reads nothing more, so its card
    is unbranded, and teal, whatever the parish's palette (#3012). So is a
    Family's rate limit (429): many Families behind one address can meet it
    right after a mailing, and the page that sheds that load reads nothing.
    A typed code's 429 reads only the parish's text ("code") or phone number
    ("wrong_codes"), never the palette or the header.

    ``admin_return`` is for Open form's hand-off (``/family/assisted``),
    which only Staff ever post (#3114): its Family page then offers the
    Campaign Family directory and the Admin portal instead of the Family
    sign-in, as the hand-off's refused page does (#4403). No Family
    credential route passes it.
    """
    if kind not in DENIAL_KINDS:
        raise ValueError("Unsupported denial kind.")
    if admin and branding is None and status != 503:
        from parishkit.stewardship.accounts.branding_context import (
            request_branding,
        )

        branding = request_branding()
    if kind == "no_access" and not (admin and account and csrf_token):
        raise ValueError("A no-access denial needs its verified account.")
    if (kind == "busy_link") != bool(link_address) or (admin and link_address):
        raise ValueError("A busy-link denial, and no other, needs its link.")
    unread = status in (429, 503) and not branding
    with using_palette(TEAL.code) if unread else nullcontext():
        content = render_to_string(
            # The Admin page is on the JavaScript-gated Admin base (#565);
            # the Family page needs no script (family-base.html, #2633).
            "stewardship/denied.html" if admin else "stewardship/family-denied.html",
            {
                "admin": admin,
                "retry_path": link_address or ("/admin/login" if admin else "/"),
                "public_content": public_content,
                "kind": kind,
                "account": account if kind == "no_access" else "",
                # Rendering without the request keeps the context
                # processors (and their queries) off this page; the
                # {% csrf_token %} tag reads this value directly, and the
                # header reads the branding a caller looked up.
                "csrf_token": csrf_token,
                "parish_branding": branding or {},
                "admin_return": admin_return,
                "account_limit": account_limit,
                "links_work": links_work,
                "call_office": office_phone is not None,
                "office_phone": office_phone,
            },
        )
    response = HttpResponse(content, status=status)
    response.stewardship_safe_error = True
    response["Cache-Control"] = "no-store"
    return response


def error_response(request, *, status):
    """Internal explicit-status helper, not a Django handler4xx callback."""
    messages = {
        400: "Invalid request.\n",
        403: "Access is not authorized.\n",
        404: "Not Found\n",
        500: "The request could not be completed.\n",
    }
    return private_response(messages[status], status=status)


class RefusedForm(StrEnum):
    """Why the CSRF check refused a form, which picks its page's words (#3456).

    The first two are said only of a form known to come from this site.
    """

    # A missing or an old token, as after signing in again in another tab.
    OUT_OF_DATE = "out_of_date"
    # The browser sent no CSRF cookie: it blocks cookies, or lost them.
    NO_COOKIE = "no_cookie"
    # Any other refusal: perhaps a forged post, or a cause that is not certain.
    OTHER = "other"


# Set on a request whose form was refused for a known cause
# (``accounts.sessions.NamespacedCsrfMiddleware``, the one place that sets it).
FORM_CAUSE = "stewardship_form_cause"
# Set on every CSRF refusal: its ``RefusedForm`` cause.
REFUSED_FORM = "stewardship_refused_form"


def csrf_failure(request, reason=""):
    """Do not disclose the supplied origin, cookie, referer or framework reason.

    The refusal log records the closed reason ``csrf_failed`` (#1403), never
    Django's ``reason`` text. This plain answer is what a script gets. For a
    person, ``web.error_pages`` draws a page in its place (#3456), choosing
    the words by the ``REFUSED_FORM`` mark.
    """
    response = error_response(request, status=403)
    response.stewardship_reason = "csrf_failed"
    setattr(response, REFUSED_FORM, getattr(request, FORM_CAUSE, RefusedForm.OTHER))
    return response


def _in_networks(address, networks):
    """Configuration errors fail closed, never implicitly trust an arbitrary peer."""
    return any(address in ip_network(network, strict=True) for network in networks)


def resolve_client(request):
    """Trust exactly one normalized forwarding hop from configured proxy peers.

    REMOTE_ADDR is supplied by the WSGI server, never by a browser header.
    Production provisioning validates the peer networks and hop count. Strip
    the enumerated identity/scheme forwarding headers after resolving them so
    middleware cannot reinterpret those inputs; Host stays separately checked.
    """
    peer = ip_address(request.META.get("REMOTE_ADDR", ""))
    request.client_address = peer
    forwarded = any(key in request.META for key in FORWARDED)
    proxy_peer = _in_networks(peer, settings.STEWARDSHIP_TRUSTED_PROXY_NETWORKS)
    trusted = settings.STEWARDSHIP_PROXY_HOPS == 1 and proxy_peer
    if trusted and forwarded:
        if "HTTP_FORWARDED" in request.META:
            raise ValueError("Unsupported forwarding format.")
        candidate = request.META.get("HTTP_X_FORWARDED_FOR", "")
        scheme = request.META.get("HTTP_X_FORWARDED_PROTO", "")
        if scheme not in {"http", "https"} or len(candidate) > 45:
            raise ValueError("Invalid forwarding metadata.")
        request.client_address = ip_address(candidate)
        request.META["wsgi.url_scheme"] = scheme
    for key in FORWARDED:
        request.META.pop(key, None)
    request.internal_request = (
        not proxy_peer
        and not forwarded
        and _in_networks(peer, settings.STEWARDSHIP_INTERNAL_NETWORKS)
    )


def keeps_own_caching(request, response):
    """Whether a response may keep the Cache-Control header its view chose.

    Everything else is forced to no-store. Only public, anonymous byte routes
    opt out: hosted files (#346) revalidate, and retained branding images
    (#355) are immutable for a year. The view's marker alone is not enough,
    so a marker that leaks onto a private route, an error page or a response
    that sets or depends on cookies can never become cacheable by a browser
    or a shared cache.
    """
    return (
        getattr(response, "stewardship_own_policy", False)
        and request.path_info.startswith(OWN_CACHING_PREFIXES)
        and response.status_code in {200, 304}
        and not response.cookies
        and "cookie" not in response.get("Vary", "").lower()
    )


class SecurityBoundaryMiddleware:
    """Run before sessions/CSRF: validate ingress, hide internal routes, seal errors."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        """Apply a single security envelope even to errors and early denials."""
        try:
            hostname = urlsplit("//" + request.get_host()).hostname
            resolve_client(request)
            internal_route = request.path_info in {
                "/health/live",
                "/health/ready",
                "/metrics",
            }
            canonical = getattr(settings, "STEWARDSHIP_CANONICAL_HOST", None)
            if (
                canonical
                and hostname != canonical
                and not (internal_route and request.internal_request)
            ):
                raise DisallowedHost("Application routes require the canonical host.")
        except (ValueError, DisallowedHost):
            response = error_response(request, status=400)
        else:
            if (
                request.path_info in {"/health/live", "/health/ready", "/metrics"}
                and not request.internal_request
            ):
                response = error_response(request, status=404)
            else:
                response = self.get_response(request)
        # Django's DEBUG handlers may include tokens/paths or exception values.
        # Preserve typed validation 400/403 responses supplied by our views only
        # when explicitly marked; otherwise normalize framework error responses.
        if response.status_code in {400, 403, 404, 500} and not getattr(
            response, "stewardship_safe_error", False
        ):
            status = response.status_code
            response.close()
            response = error_response(request, status=status)
            if status == 500:
                # Django has already logged the error and sent its signal. A
                # person outside the Admin portal gets a page for it (#4293).
                from .error_pages import internal_error_page

                response = internal_error_page(request, response) or response
        # A refused form's page (#3456) changes no cookie, like the plain answer
        # above, which drops any the inner middleware set. Even the same CSRF
        # secret sent again, or an ended session's cookie deleted, could reach
        # the browser after a sign-in in another tab, and undo it there.
        if hasattr(response, REFUSED_FORM):
            response.cookies.clear()
        # A hosted file response (#346) keeps its own sandbox policy.
        if getattr(response, "stewardship_own_policy", False):
            policy = FILE_CSP
        elif getattr(response, "stewardship_blob_images", False):
            policy = CSP_BLOB_IMAGES
        else:
            policy = CSP
        response["Content-Security-Policy"] = policy
        response["X-Content-Type-Options"] = "nosniff"
        response["X-Frame-Options"] = "DENY"
        # Same-origin never sends a Referer to another site, and lets browsers
        # send our real Origin with form POSTs; under no-referrer they send
        # "Origin: null", which fails every CSRF check. Access-token URLs keep
        # no-referrer so the token itself is never a Referer, even to us; so do
        # hosted-file links (#346), whose documents may link elsewhere.
        response["Referrer-Policy"] = (
            "no-referrer"
            if request.path_info.startswith(("/access/", "/files/"))
            else "same-origin"
        )
        response["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        if request.path_info not in SEARCHABLE_PATHS:
            response["X-Robots-Tag"] = "noindex, nofollow"
        if request.is_secure() and settings.SECURE_HSTS_SECONDS:
            response["Strict-Transport-Security"] = (
                f"max-age={settings.SECURE_HSTS_SECONDS}"
            )
        if not request.path_info.startswith(
            settings.STATIC_URL
        ) and not keeps_own_caching(request, response):
            response["Cache-Control"] = "no-store"
        return response
