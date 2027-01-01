"""Readable pages for typed errors when a person, not a script, made the request.

Views report failures through ``validation_response``, which returns closed
JSON error codes for the progressive-enhancement scripts. A browser that
navigated or submitted an HTML form must never be shown that JSON, so this
middleware renders the same closed messages as an ordinary page instead,
keeping the status code, no-store caching and the safe-error marking. Only
server-owned text is shown: never exception strings or submitted values.
"""

import contextlib
import json
import logging
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.db import DatabaseError
from django.http import HttpResponse, HttpResponseRedirect
from django.middleware.csrf import get_token
from django.template.loader import render_to_string
from django.utils.cache import patch_vary_headers
from django.utils.translation import gettext_lazy as _

from ..deployment import DeploymentProfile
from .contracts import MESSAGES, ErrorCode, FieldError, validation_response
from .design_tokens import TEAL, using_palette
from .namespaces import (
    ADMIN_COOKIES,
    ADMIN_HOME,
    ADMIN_PREFIX,
    admin_return_path,
    is_admin,
)
from .refusal_levels import refusal_level
from .refusals import Refusal, SiteBusy
from .security import REFUSED_FORM, RefusedForm
from .sign_out import unfinished_address

# The sign-in page's fixed flag (``?ended=1``) for a page load whose Admin
# session had ended (#2058): it shows a short notice saying so. Never free
# text.
ENDED_FLAG = "ended"

# Set by ``accounts.authentication.denial()`` on its generic Admin denial,
# which the middleware redraws for a signed-in reader (#2165).
GENERIC_DENIAL = "stewardship_generic_denial"

# Headers that choose between the JSON and HTML representations.
NEGOTIATION_HEADERS = ("Accept", "Sec-Fetch-Mode", "X-Requested-With")

# One title and next step per closed error code; 404 has its own below.
# The advice for a refused form or an out-of-date page is the one for a page
# that offers the way back, "Return to the previous page" (#3417); ``_advice``
# picks another where the page does not.
_GUIDANCE = {
    ErrorCode.INVALID: (
        _("Check your entries"),
        _("Return to the form, correct the entries, and submit it again."),
    ),
    ErrorCode.REQUIRED: (
        _("Check your entries"),
        _("Return to the form, fill in the required entries, and submit it again."),
    ),
    ErrorCode.STALE: (
        _("This information changed"),
        _(
            "This information changed after you opened the page. Return to "
            "the previous page to see the current information, then make your "
            "change again."
        ),
    ),
    ErrorCode.UNAVAILABLE: (
        _("Temporarily unavailable"),
        _(
            "Wait a moment, then try again. If this keeps happening, tell your "
            "parish's stewardship Administrator."
        ),
    ),
    ErrorCode.DENIED: (
        _("Access unavailable"),
        _(
            "Your session may have ended, or your access may have changed. Sign "
            "in again; if the page is still unavailable, ask a parish "
            "Administrator for access."
        ),
    ),
    # Every view that answers ``not_available`` gives a refusal whose own
    # sentence names what is in the way (``web.refusals.UserFacingUnavailable``,
    # a greyed menu entry's reason), so this next step names no state of its
    # own: a guessed "the campaign's state or the mode" could be wrong (#3417).
    ErrorCode.NOT_AVAILABLE: (
        _("Not available right now"),
        _("Choose another page from the menu."),
    ),
    ErrorCode.GONE: (
        _("Page unavailable"),
        _("This page or action no longer works. Use the menu to find the page."),
    ),
}
# The same next steps on a page with no way back (``_back_path``): they
# never say to return where the page offers no link (#3417).
_NO_WAY_BACK = {
    ErrorCode.INVALID: _(
        "Open the form again, correct the entries, and submit it again."
    ),
    ErrorCode.REQUIRED: _(
        "Open the form again, fill in the required entries, and submit it again."
    ),
    ErrorCode.STALE: _(
        "This information changed after you opened the page. Open the page "
        "again to see the current information, then make your change again."
    ),
}
# A page load refused for its address (400): no form was posted, so the
# advice names the link instead (#3417). True with one button or two.
_BAD_ADDRESS = _(
    "The link may be incomplete or out of date. Use a button below to continue."
)
# The generic denial a signed-in Admin sees instead (#2165): the sign-in
# wording above fits only a reader without a current session, and signing in
# again cannot help someone already signed in. The fix is the role
# refusal's (accounts.role_refusal.role_denied_for, #1924). Scripts get it as
# their JSON refusal too (#2172), which an in-place region shows beside its
# control; no link, as the page already has the menu.
_SIGNED_IN = Refusal(
    _("Your access doesn't include this page."),
    fix=_(
        "Choose a page from the menu, or ask a parish Administrator if you "
        "need this one."
    ),
    sign_in=False,
)
_NOT_FOUND = (
    _("Page unavailable"),
    _("This item may have been removed, or the link may be incomplete."),
)
# A 404's sentence when its refusal has none of its own. A plain lookup error
# carries the closed code of an outage, whose "temporarily unavailable. Retry
# later" contradicts the page; scripts still get that code's message.
_ITEM_NOT_FOUND = _("This item was not found.")

# An address that no page answers (#927): no URL pattern matched, or a view
# raised Http404. Static and closed, so nothing from the address is shown.
_NO_PAGE_TITLE = _("Page not found")
_NO_PAGE = Refusal(
    _("There is no page at this address."),
    fix=_(
        "The link may be incomplete or out of date, or the page may have "
        "moved. Check the address, or use a button below to continue."
    ),
)

# Family addresses (#3083): a failed page load there is the Family card
# (family-error.html) in Family words; every other address keeps error.html.
# Only /family/ is the rule here: "/" and "/access/…" (the sign-in routes the
# access gate also treats as Family) answer with family_authentication's own
# pages and today report no typed error, so they never reach error_page.
FAMILY_PREFIX = "/family/"
# The words of the Family card's one button, which the classic page also
# uses for its way on outside both portals.
_SIGN_IN_PAGE = _("Go to the sign-in page")
# The Family card's (heading, notice, next step) for each case (the
# Stewardship UI spec, "Family error pages"). Family words only: the Family
# portal has no menu, no Administrator and no mode, so the page never shows
# an Admin refusal's own text (scripts still get it in the JSON). The one
# button is "Go to the sign-in page", so a next step may name it.
# A cut-off emailed link lands here, so it names the Family code (#4332). It says
# what to try, not that it will work: outside /family/ the page reads nothing, and
# the sign-in page itself says when the campaign isn't open.
_FAMILY_NO_PAGE = (
    _("Page not found"),
    _("There is no page at this address."),
    _(
        "The link may be incomplete or out of date. Check the address, or go "
        "to the sign-in page and use your Family code."
    ),
)
# An internal error, on any page outside the Admin portal (#4293).
_INTERNAL_ERROR = (
    _("Something went wrong"),
    _("This page couldn't be shown just now."),
    _(
        "Wait a few minutes, then try again. If it keeps happening, call the "
        "parish office."
    ),
)
_FAMILY_NOT_FOUND = (
    _("Page unavailable"),
    _("This item may have been removed, or the link may be incomplete."),
    _("Go to the sign-in page to continue."),
)
_FAMILY_GUIDANCE = {
    ErrorCode.INVALID: (
        _("Check your answers"),
        _("Some of what was sent could not be accepted."),
        _(
            "Go back, check your answers, and send them again. If this keeps "
            "happening, go to the sign-in page and open your form again."
        ),
    ),
    ErrorCode.REQUIRED: (
        _("Check your answers"),
        _("Something that is needed was missing."),
        _("Go back, fill in what is needed, and send your answers again."),
    ),
    ErrorCode.STALE: (
        _("This information changed"),
        _("This information changed after you opened the page."),
        _(
            "Go to the sign-in page and open your form again to see the "
            "current information, then make your change again."
        ),
    ),
    ErrorCode.UNAVAILABLE: (
        _("Temporarily unavailable"),
        _("This page is temporarily unavailable."),
        # The page's one control is the sign-in button, so the advice names it
        # (Retry-After is only seconds).
        _("Wait a moment, then go to the sign-in page to try again."),
    ),
    ErrorCode.DENIED: (
        _("Access unavailable"),
        _(
            "You may have been signed out, or this page is not open to your "
            "Family code or link."
        ),
        _("Sign in again with your Family code or the link in your email."),
    ),
    ErrorCode.NOT_AVAILABLE: (
        _("Not available right now"),
        _("This is not available right now."),
        _(
            "The campaign may not be open at the moment. Go to the sign-in page "
            "to see what you can do now."
        ),
    ),
    ErrorCode.GONE: (
        _("Page unavailable"),
        _("This link no longer works."),
        _("Go to the sign-in page to start again."),
    ),
}

# A form refused by its CSRF check (#3456): its heading, notice, and Admin and
# Family next steps, by cause. An unknown cause may be a forged post, so its
# words never suggest trying again. No words name the check or repeat anything
# sent. A Family with a newer form open elsewhere is told to go on there:
# signing in again here would end that form. A missing cookie may be blocked or
# only cleared, so its words claim neither.
_REFUSED_FORMS = {
    RefusedForm.OUT_OF_DATE: (
        _("This page is out of date"),
        _(
            "Nothing was done, and anything you typed in the form was not saved. "
            "This can happen when you sign in again in another tab or window "
            "after you open a page."
        ),
        _("Open the page again, then try again."),
        _(
            "If your form is open in another tab or window, continue there. If "
            "not, go to the sign-in page to start again."
        ),
    ),
    RefusedForm.NO_COOKIE: (
        _("This website needs cookies"),
        _(
            "Nothing was done, and anything you typed in the form was not saved. "
            "Your browser did not send a cookie that this website needs."
        ),
        _(
            "Make sure your browser settings allow cookies for this website, "
            "then open the page again."
        ),
        # A mail app's own browser often has no cookie setting, so the Family
        # is first sent to the phone's browser (#4286).
        _(
            "If you opened this page from an email app, open it in your "
            "phone's own browser and enter your Family code there. "
            "Otherwise, allow cookies for this website, then go to the "
            "sign-in page to start again."
        ),
    ),
    RefusedForm.OTHER: (
        _("Request not accepted"),
        _("Nothing was done. This request could not be accepted."),
        _("Use the button below to continue."),
        _("Go to the sign-in page to continue."),
    ),
}

# The first parts of the addresses that never get a person's card of their own
# (``_family_visit``, #4293): the Admin portal's, and those that serve static
# files, images, parish files and monitors.
_NO_CARD = frozenset(
    {"admin", "static", "branding", "files", "health", "metrics", "status"}
)

# Portal addresses whose untyped 404s become the styled page: the Admin
# portal, and the Family portal in its own layout. A person's page load of any
# other address, such as "/family" without its slash or a link cut short, gets
# the Family card too, drawn without a read (#4293). Everything else (static
# assets, branding images, hosted files, probes, scripts) keeps the plain
# normalized 404 from the security middleware.
_STYLED_PREFIXES = (ADMIN_PREFIX, FAMILY_PREFIX)


def not_found_response():
    """The typed 404 for an address no page answers; scripts get its JSON."""
    response = validation_response(
        [FieldError(ErrorCode.INVALID)], status=404, refusal=_NO_PAGE
    )
    response.stewardship_no_page = True
    return response


def _untyped_not_found(request, response):
    """Whether Django, not a view's typed error, produced this 404 for a page.

    That is a URL no pattern matches, or a view that raised ``Http404``
    (including Django's DEBUG 404 page), under either portal or opened by a
    person elsewhere (``_family_visit``). Any response a view already marked
    safe keeps its own content.
    """
    return (
        response.status_code == 404
        and not getattr(response, "stewardship_safe_error", False)
        and (request.path_info.startswith(_STYLED_PREFIXES) or _family_visit(request))
    )


def _restore_review():
    """Whether a restore awaits review: the flag the access gate reads."""
    from parishkit.stewardship.accounts.runtime_models import SystemConfiguration

    return bool(
        SystemConfiguration.objects.values_list(
            "restore_review_required", flat=True
        ).first()
    )


def _admit_for_chrome(request):
    """Let a signed-in Admin's not-found page show the usual header and menu.

    An unknown address runs no view, so nothing has authenticated the request
    and the chrome (``admin_context.portal_chrome``) would be empty. This is
    the read-only check the old-address redirects use: it renews no idle time,
    rotates nothing and revokes no ended session, and marks the request with
    the principal it finds. (Like every Admin check, it still refuses a
    command-line session's cookie used in a browser, which queues that
    session's revocation.) A signed-out visitor (no session cookie) costs no
    query, and any failure just leaves the minimal layout: presentation must
    never turn a 404 into a different error.

    During a restore review every real Admin page shows the maintenance page
    (or sends an Administrator to it) from the access gate, which never runs
    for an unknown address. So the not-found page then skips the session
    check, too, and keeps the menu-less layout rather than offering a menu
    whose every link is closed. It reads the same flag the gate reads.
    """
    if getattr(request, "principal", None) is None:
        _read_only_admission(request)


def _read_only_admission(request):
    """The request's current Admin principal by a read-only check, or None.

    ``authenticated_admin(read_only=True)`` renews no idle time, rotates
    nothing and revokes no ended session; when it admits, it marks the
    request with the principal (and session) it finds. A request with no
    session cookie costs no query, and during a restore review nothing is
    checked (see ``_admit_for_chrome``). Any failure is None: presentation
    must never turn a refusal or a 404 into a different error.
    """
    session = getattr(request, "session", None)
    if session is None or not session.session_key:
        return None
    from parishkit.config import ConfigError
    from parishkit.stewardship.accounts.authentication import runtime
    from parishkit.stewardship.accounts.limiting import LimiterUnavailable
    from parishkit.stewardship.accounts.sessions import authenticated_admin

    # The failures the access gate and old-address redirects already treat
    # as "no chrome": a missing runtime, a limiter or database outage, or a
    # refused session.
    with contextlib.suppress(
        ConfigError, LimiterUnavailable, DatabaseError, PermissionError
    ):
        if not _restore_review():
            return authenticated_admin(request, store=runtime().store, read_only=True)
    return None


def page_request(request):
    """Whether a browser navigated or posted a form, rather than a script fetch.

    Browsers label navigations, reloads and HTML form posts with
    ``Sec-Fetch-Mode: navigate``; ``fetch()`` sends ``cors`` or
    ``same-origin``. Without that header (older browsers, tests), only an
    explicit ``text/html`` in Accept marks a page, and ``X-Requested-With``
    always marks script. The supplied scripts send ``Accept: application/json``.
    An Accept header that cannot be parsed asks for no page, so it never turns
    a refusal into a server error (#3456).
    """
    if request.headers.get("X-Requested-With"):
        return False
    mode = request.headers.get("Sec-Fetch-Mode")
    if mode:
        return mode == "navigate"
    try:
        accepted = request.accepted_types
    except (LookupError, ValueError):
        # Django decodes an encoded parameter with the charset it names, which
        # may be none that Python knows.
        return False
    return any(
        media.main_type == "text" and media.sub_type == "html" for media in accepted
    )


def _family_visit(request):
    """Whether a person opened a page outside the Admin portal (``_NO_CARD``).

    It reads only the address and the headers.
    """
    first = request.path_info.lstrip("/").partition("/")[0]
    return first not in _NO_CARD and page_request(request)


def _referer_path(request):
    """The same-origin Referer's path and query, or None for any other.

    A value that is no address at all (``http://[bad``) is None too, so a
    malformed header never turns an error page into a server error (#3417).
    It is never logged.
    """
    try:
        referer = urlsplit(request.headers.get("Referer", ""))
    except ValueError:
        return None
    if (referer.scheme, referer.netloc) != (request.scheme, request.get_host()):
        return None
    return referer.path + (f"?{referer.query}" if referer.query else "")


def _back_path(request, status):
    """The same-origin Admin page the person came from, for the way back.

    Only from a same-origin Referer (#3417): its scheme and host must equal
    the request's own, so an off-site, scheme-relative (``//host``) or
    ``javascript:`` Referer gives none, and only its path and query are
    kept, which ``admin_return_path`` must then accept as an Admin page (no
    dot segments, backslashes, encoded paths or sign-in routes, and only
    plain query characters). The link always starts with ``/admin/``, so it
    can never send the person to another site (the Admin portal spec: "open
    redirects are prohibited"). The query stays because a page may need it
    (Review one at a time's ``?run=``) or hold the reader's filters.

    A form POST's Referer is the form's page, which may be the posted
    address itself. A page load's is never the refused page: what refused
    one of its addresses (a role, the campaign's state, a removed item)
    refuses the others too, and the two would lead to each other. Only a
    400 refuses the address's own query, so after it the same page at
    another address (the list before a refused filter) is a way back. The
    Admin home is never offered here, as Home is the fallback. Family
    addresses have their own page (``_family_error_page``) with one fixed
    way on.
    """
    candidate = _referer_path(request) if is_admin(request) else None
    if candidate is None:
        return None
    back = admin_return_path(candidate)
    page = back.partition("?")[0]
    if page == ADMIN_HOME:
        return None
    if request.method != "POST" and page == request.path:
        return back if status == 400 and back != request.get_full_path() else None
    return back


def _same_revision(request, back):
    """Whether ``back`` is another page of the email whose address was refused.

    An email's editor and its test page both have its revision in their address, so
    once that is an earlier one (``content_views.earlier_refusal``) both are gone.
    """
    match = request.resolver_match
    refused = match and match.kwargs.get("revision_id")
    return bool(refused) and str(refused) in back.partition("?")[0].split("/")


def _advice(request, response, code, back):
    """The next step for ``code``, true for the ways on the page offers (#3417).

    It names the form only where one was posted, and says to return only
    when there is a way back (``back``). A 404 keeps its own words.
    """
    if response.status_code == 404:
        return _NOT_FOUND[1]
    if request.method != "POST" and code in {ErrorCode.INVALID, ErrorCode.REQUIRED}:
        return _BAD_ADDRESS
    guidance = _GUIDANCE[code][1]
    return guidance if back else _NO_WAY_BACK.get(code, guidance)


# Set on a request whose response became an error page, so the Admin chrome
# drops the step indicator and placed trail the failed view recorded
# (accounts.admin_navigation): a refusal is not a step of any flow.
ERROR_PAGE_ATTRIBUTE = "_stewardship_error_page"


def _signed_in(request):
    """Whether the view admitted a current Admin session for this request.

    ``AdminCaller.admitted`` marks the request with its principal; a request
    refused before that (no session, an ended one, a CSRF failure) has none.
    Nothing clears it when a later recheck refuses the session, so callers
    use ``_live_principal``, which also rechecks.
    """
    return is_admin(request) and getattr(request, "principal", None) is not None


def _live_principal(request):
    """The admitted Admin session's current principal, by a fresh check, or None.

    The principal the view admitted is no proof the session is still live:
    a later recheck in the same request (Admin home's, a report's
    authorize, a service's) may have refused it as revoked, disabled or
    changed in role. So a denial is drawn as signed in only when a fresh
    read-only check (``_read_only_admission``) still admits the session
    with a role; the request then carries that check's principal, so the
    chrome shows the current roles (#2165, #2172).

    A request refused before admission costs no query. When the check
    refuses, the admitted principal and session are dropped from the
    request, as ``admin_context.greyed_page`` does for a page hidden by
    role, so the chrome (``admin_context.portal_chrome``) draws nothing from the old
    roles.
    """
    if not _signed_in(request):
        return None
    principal = _read_only_admission(request)
    if principal is None or not principal.roles:
        for name in ("principal", "portal_session"):
            request.__dict__.pop(name, None)
        return None
    request.principal = principal
    return principal


# The labels of the error page's ways on (#3417). The shared page cannot
# know which page the reader came from, so its way back says "the previous
# page" (Stewardship UX conventions, navigation rule 4).
_BACK_LABEL = _("Return to the previous page")
_SIGN_IN_AGAIN = _("Sign in again")


def _home_label(request):
    """The Admin home's "Go to" label, in the name the reader knows (#2405).

    My review work for Staff and Ministry leaders, Home for an
    Administrator and for anyone not signed in (``review_work.home_label``,
    which reads only the principal's roles, so this needs no database).
    """
    from ..accounts.review_work import home_label

    principal = getattr(request, "principal", None)
    page = _("Home") if principal is None else home_label(principal)
    return _("Go to %(page)s") % {"page": page}


def _actions(*, sign_in, back, home, fix):
    """The error page's one primary way on and at most one secondary (#3417).

    Each argument is a ``(url, label)`` pair or None. The primary is the
    likeliest next step (UI-R-020: one primary per group): signing in when
    only that can help, else the same-origin Admin page the reader came
    from (``_back_path``), else Home. The secondary is the refusal's own
    fix link (a greyed page's "Go to …"), the one other step worth a
    control, since a signed-in reader has the menu for the rest. When the
    reader came from the very page that fixes the problem, the one button
    to it has the fix's name, which says why to go there. A page whose
    primary is signing in keeps a way back as its secondary instead, when
    it has no fix link (navigation rule 3).

    Returns ``(primary, secondary, home)``. The secondary may be None, and
    never repeats the primary. The last is Home when neither button leads
    there, for a page drawn without the menu, the other way to reach it:
    ``error.html`` then offers Home as the secondary, after the fix link or
    else the way back. It is None when Home or signing in, which leads to
    Home, is there already.
    """
    if back and fix and fix[0] in {back[0], back[0].partition("?")[0]}:
        back, fix = (back[0], fix[1]), None
    primary = sign_in or back or home
    secondary = fix or ((back or home) if sign_in else None)
    if secondary and secondary[0] == primary[0]:
        secondary = None
    return primary, secondary, None if primary in (sign_in, home) else home


def _is_local():
    """Whether this process serves the LOCAL laptop environment (#476)."""
    value = getattr(settings, "STEWARDSHIP_DEPLOYMENT_PROFILE", None)
    return value is not None and DeploymentProfile(value) is DeploymentProfile.LOCAL


def error_page(request, response, *, live=None, way_back=True):
    """Render a typed error response's closed messages as an HTML page.

    ``live`` says whether the caller's ``_live_principal`` check already
    found the session live, so it is not checked twice; None checks here.
    ``way_back`` False offers no way back (``refused_form_page``).
    """
    setattr(request, ERROR_PAGE_ATTRIBUTE, True)
    if request.path_info.startswith(FAMILY_PREFIX):
        # Decided before anything Admin: a Family page checks no session.
        return _family_error_page(request, response)
    errors = response.stewardship_errors
    admin = is_admin(request)
    code = errors[0].code
    title = (_NOT_FOUND if response.status_code == 404 else _GUIDANCE[code])[0]
    back = _back_path(request, response.status_code) if way_back else None
    guidance = _advice(request, response, code, back)
    if getattr(response, "stewardship_no_page", False):
        title = _NO_PAGE_TITLE
        if admin:
            _admit_for_chrome(request)
    # A user-facing refusal replaces the closed message with its own reviewed
    # explanation, fix and link (see web.refusals); still never raw text.
    refusal = getattr(response, "stewardship_refusal", None)
    signed_out = admin and refusal is not None and refusal.signed_out
    if (
        back
        and refusal is not None
        and refusal.reason == "stale_page"
        and refusal.link
        and _same_revision(request, back)
    ):
        # That page would be refused too, so the fix is the one way on (#4493).
        back = refusal.link
    # A signed-in reader is never told to sign in again (#2165). The check
    # runs even for a signed-out refusal, so that a principal admitted
    # earlier but no longer live leaves no menu behind (#2172).
    if live is None:
        live = code == ErrorCode.DENIED and _live_principal(request) is not None
    signed_in = live and not signed_out
    messages = list(dict.fromkeys(str(MESSAGES[e.code]) for e in errors))
    if response.status_code == 404:
        messages = [str(_ITEM_NOT_FOUND)]
    if signed_in:
        messages = [str(_SIGNED_IN.message)]
        guidance = _SIGNED_IN.fix
    if refusal is not None:
        messages = [str(refusal.message)]
        # The page answering a form's POST shows the full-page fix: Reload
        # here would send the same refused form again (Refusal.page_fix).
        page_fix = refusal.page_fix if request.method == "POST" else None
        guidance = page_fix or refusal.fix or guidance
        title = refusal.title or title
    primary, secondary, home = _ways_on(
        request,
        admin=admin,
        code=code,
        refusal=refusal,
        back=back,
        signed_in=signed_in,
        signed_out=signed_out,
    )
    context = {
        # Admin errors extend the JavaScript-gated Admin base (#565). Family
        # addresses have their own page above (#3083); any other address
        # (no view there reports a typed error today) keeps the ungated base.
        "admin": admin,
        "title": title,
        "guidance": guidance,
        # Distinct closed messages only; field errors have no field to link here.
        "error_messages": messages,
        # The notice's level (#3100; web.refusal_levels): an outage a warning.
        "status": response.status_code,
        # The one primary way on and at most one secondary (#3417), each a
        # (url, label) pair of server-owned paths and closed words.
        "primary": primary,
        "secondary": secondary,
        # Home where neither leads there, for a page drawn without the menu.
        # Only the template knows that: the fallback below has no menu either.
        "home": home,
        # The chrome's forms need this even without request context.
        "csrf_token": get_token(request),
        # So does the chrome's LOCAL wording (#619): the outage fallback below
        # renders without context processors, which otherwise set this flag
        # (accounts.branding_context.local_environment).
        "local_environment": _is_local(),
    }
    if context["local_environment"]:
        # The banner's ParishSoft wording and the Google sign-in flag too
        # (#1399).
        from ..accounts.branding_context import local_banner

        context.update(local_banner())
    try:
        content = render_to_string("stewardship/error.html", context, request=request)
    except _chrome_failures() as error:
        # Admin chrome reads current configuration. When an outage caused this
        # error, still explain it, without the navigation that needs the data.
        _record_chrome_failure(error)
        content = render_to_string("stewardship/error.html", context)
    return _page_response(response, content)


def refused_form_page(request, response):
    """The page for a form that the CSRF check refused, or None (#3456).

    ``response`` is ``web.security.csrf_failure``'s plain answer, which the
    refusal log has already read; no view has run. Nothing the form sent is
    read here: the page is closed words, chosen by the ``REFUSED_FORM`` mark,
    and a same-origin Referer's checked way back (SEC-R-002).

    None keeps the plain answer: for a script always, and for a person when
    the page cannot be drawn, for whatever reason. One WARNING line then says
    so, naming only the failure's type.

    The page keeps the mark, so that it changes no cookie, as the plain
    answer never has (``web.security.SecurityBoundaryMiddleware``).
    """
    if not page_request(request):
        return None
    cause = getattr(response, REFUSED_FORM)
    try:
        if is_admin(request):
            return _admin_refused_form(request, response, cause)
        # Any other address is the Family's, as its cookies are
        # (``cookie_namespace``): "/" is where a Family code is posted.
        title, message, _admin_fix, guidance = _REFUSED_FORMS[cause]
        return _family_page(
            request, response, title=title, message=message, guidance=guidance
        )
    except Exception as error:
        _record_undrawn(error, "refused_form_page")
        return None


def _record_undrawn(error, page):
    """Log, never raising, that ``page`` gave way to the plain answer."""
    from parishkit.stewardship.observability import Event, emit_failure

    with contextlib.suppress(Exception):
        emit_failure(
            error,
            event=Event.REPORT_SHAPING_FAILED,
            level=logging.WARNING,
            shaping=page,
            name_class=True,
        )


def internal_error_page(request, response):
    """The Family card for an internal error (500), or None (#4293).

    ``response`` is ``web.security``'s plain answer, whose status it keeps. None
    keeps that answer: for the Admin portal, scripts, files and probes
    (``_family_visit``), and when the page can't be drawn, which one WARNING
    line then says. The security middleware calls it, outside every layer that
    can fail, after Django has logged the error.

    A sign-out that failed left the session alive, so its button leads to the
    sign-in page that says so and has the Sign out button (``web.sign_out``).
    """
    if not _family_visit(request):
        return None
    unfinished = request.method == "POST" and request.path_info == "/family/logout"
    return _unread_family_page(
        response,
        _INTERNAL_ERROR,
        step="internal_error_page",
        sign_in=unfinished_address() if unfinished else "/",
    )


def _unread_family_page(response, words, *, step, sign_in="/"):
    """The Family card with these closed words, drawn from nothing else, or None.

    It reads no database, parish setting or session, so it needs nothing that
    may have failed and costs little when a scanner asks for it (#4293). The
    header is therefore neutral and the palette teal, as on an outage's page
    (``web.security.login_denial``). The LOCAL banner comes from the process's
    own settings. ``sign_in`` is the button's fixed address.

    None is a card that could not be drawn, for whatever reason: one WARNING
    line names ``step``, and the caller keeps its plain answer.
    """
    title, message, guidance = words
    context = {
        "title": title,
        "message": message,
        "guidance": guidance,
        "warning": refusal_level(response.status_code).temporary,
        "sign_in": sign_in,
    }
    try:
        context |= _local_flags()
        with using_palette(TEAL.code):
            content = render_to_string("stewardship/family-error.html", context)
        return _page_response(response, content)
    except Exception as error:
        _record_undrawn(error, step)
        return None


def _local_flags():
    """What the LOCAL banner needs on a page drawn without the request."""
    from ..accounts.branding_context import local_banner

    if not _is_local():
        return {"local_environment": False}
    return {"local_environment": True} | local_banner()


def _admin_refused_form(request, response, cause):
    """The Admin error page for a form the CSRF check refused (#3456).

    An out-of-date form's page has the menu, from the same read-only session
    check as a not-found page's. The menu's forms need a token, and one made
    from the CSRF cookie the browser sent leaves its secret as it is. Without
    that cookie there is no menu: the answer sets no cookie, so the token of
    a menu's form could never be accepted.

    A form that may be forged gets no session check, no menu and no way back,
    only Home.
    """
    title, message, fix, _family_fix = _REFUSED_FORMS[cause]
    if cause is RefusedForm.OUT_OF_DATE:
        _admit_for_chrome(request)
    typed = validation_response(
        [FieldError(ErrorCode.DENIED)],
        status=response.status_code,
        refusal=Refusal(
            message,
            fix=fix,
            title=title,
            # The person is usually signed in already.
            sign_in=False,
        ),
    )
    known = cause is not RefusedForm.OTHER
    return error_page(request, typed, live=False, way_back=known)


def _ways_on(request, *, admin, code, refusal, back, signed_in, signed_out):
    """The error page's ``(primary, secondary, home)`` (see ``_actions``).

    Outside /admin/ (no view there reports a typed error today; Family
    addresses have their own page) Home is the Family sign-in page. Sign in
    again is offered only for a denial that signing in can fix; a refusal's
    own link to the sign-in is that step, in its words, shown once.
    """
    if signed_out:
        # Only signing in helps (#2058): one sign-in step that returns here,
        # and no back or home, which would only be refused again.
        sign_in = (sign_in_address(request, ended=False), refusal.link_label)
        return sign_in, None, None
    home = ADMIN_HOME if admin else "/"
    sign_in = ("/admin/login" if admin else "/") if code == ErrorCode.DENIED else None
    if signed_in or (refusal is not None and not refusal.sign_in):
        # A refusal that signing in cannot fix (a role that lacks the page,
        # #1924; any refusal of a signed-in reader, #2165) offers no Sign in
        # again (Refusal.sign_in).
        sign_in = None
    sign_in = (sign_in, _SIGN_IN_AGAIN) if sign_in else None
    fix = (refusal.link, refusal.link_label) if refusal and refusal.link else None
    if fix is not None and fix[0] == home:
        # A refusal's link to the Admin home (the role refusal's) is the
        # Home step, named as the reader knows it, never a second control.
        fix = None
    if sign_in and fix and fix[0].partition("?")[0] == sign_in[0]:
        sign_in, fix = fix, None
    return _actions(
        sign_in=sign_in,
        back=(back, _BACK_LABEL) if back else None,
        home=(home, _home_label(request) if admin else _SIGN_IN_PAGE),
        fix=fix,
    )


def _chrome_failures():
    """The failures that drop an error page's menu, never its explanation (#3382).

    Drawing the page with the request runs the context processors, and
    ``admin_context.portal_chrome`` builds the menu. If that fails with one
    of these, the page is drawn again from its own closed context, so the
    person still reads why the page was refused, with the original status.
    The set is closed on purpose: any other exception (a template or
    programming error) still propagates, so real bugs stay loud. Each
    member, and whether the chrome can raise it today:

    - ``DatabaseError``: every menu read; an outage.
    - ``OSError``: a process's first read of the help topics' files
      (``help.topics.load_topics``) for the menu's and the page's Help. It
      also covers its subclass ``PermissionError``, which the pause banner's
      mail inventory (``delivery_control_commands.inventory``) raises when
      its row for the read campaign is gone, as when the current campaign
      changes mid-request; ``_read_only_admission`` above treats that as
      "no chrome" too (see ``_record_chrome_failure`` for its log line).
    - ``ConfigError``, ``LimiterUnavailable``: a missing runtime or a
      limiter (Valkey) outage. The chrome's own reads catch both today
      (``admin_context._setup_pending``, ``branding_context.display_parish``),
      but the rest of the request path treats them as outages (the access
      gate, ``_read_only_admission``), so a later read that lets one
      through still gets the explained page.
    """
    # Imported here, as ``_read_only_admission`` does: the accounts package
    # imports this module.
    from parishkit.config import ConfigError
    from parishkit.stewardship.accounts.limiting import LimiterUnavailable

    return (DatabaseError, OSError, ConfigError, LimiterUnavailable)


def _record_chrome_failure(error):
    """Log that an error page was drawn without its menu (#3382).

    A WARNING process-log line naming the failure's type and closed kind,
    never its message, under the reviewed display-step event the menu's
    open counts use (``admin_context._record_open_counts_failure``), so an
    outage the fallback hides still shows in the logs. Its ``shaping`` step,
    ``error_page_menu``, tells it apart from those counts' line.

    The kind comes from the type's family, so the inventory's
    ``PermissionError`` (its row gone mid-request) reads
    ``filesystem_unavailable`` with ``error_class``
    ``builtins.PermissionError``, as a help file the process may not read
    would. An operator tells them apart by what else fails: an unreadable
    help file also fails the menu of every other Admin page (a server error
    there), while the inventory's case is one line for one request.
    """
    from parishkit.stewardship.observability import Event, emit_failure

    emit_failure(
        error,
        event=Event.REPORT_SHAPING_FAILED,
        level=logging.WARNING,
        shaping="error_page_menu",
        name_class=True,
    )


def _page_response(response, content):
    """The HTML page ``content`` in place of the typed ``response``.

    It keeps the refusal's status, its cookie changes (a revoked session's
    cookie deletion must still reach the browser) and its ``Retry-After``,
    is never cached, stays marked as a safe error, and varies on the
    headers that chose the page over the JSON. It keeps the typed errors,
    whose code pk-admin reads (#3762), and the reason of a busy site, a refused
    resume, a retry that waits for a change or a test email refused in Testing or
    while going live, whose 409 alone pk-admin would take for an out-of-date page
    (#4099, #4111, #4122, #4137, #4168, #4186); browsers see no difference.
    """
    page = HttpResponse(content, status=response.status_code)
    page.cookies = response.cookies
    page.stewardship_safe_error = True
    page.stewardship_errors = getattr(response, "stewardship_errors", ())
    reason = getattr(response, "stewardship_reason", None)
    if reason in {
        SiteBusy.default_reason,
        "resume_refused",
        "change_waiting",
        "recipient_leaving",
        "sample_in_testing",
        "go_live_running",
    }:
        page.stewardship_reason = reason
    page["Cache-Control"] = "no-store"
    if response.has_header("Retry-After"):
        page["Retry-After"] = response["Retry-After"]
    patch_vary_headers(page, NEGOTIATION_HEADERS)
    return page


def _family_extras(request, *, contact):
    """The Family card's parish branding and, when ``contact``, its office line.

    One campaign-wide lookup, and nothing about the Family, the session or
    the address: the request only caches the configuration read
    (``branding_context.display_parish``). It returns nothing without a
    campaign, during a restore review and when it can't read the
    configuration: the header then says "Parish campaign", and the line to
    call the parish office has no number.
    """
    from ..accounts.branding_context import parish_branding
    from ..accounts.family_authentication import office_phone_of

    return {
        "parish_branding": parish_branding(request).get("parish_branding") or {},
        "call_office": contact,
        "office_phone": office_phone_of(request) if contact else "",
    }


def _family_error_page(request, response):
    """The Family card for a typed error on a Family address (#3083).

    The Stewardship UI spec's "Family error pages": a heading, one notice,
    a next step and one "Go to the sign-in page" button, in Family words
    chosen by the case alone (no page, a view's 404, or the first error's
    closed code). Only a denial adds the line to call the parish office, and
    never the parish's access-denied text, which asks to check a code: no
    code or link was looked up here (#4293). A refusal only
    waiting clears (503, 429) is a warning with ``role="status"``, anything
    else an error with ``role="alert"`` (#3100; UI-R-025, UI-R-022), as
    ``web.refusal_levels`` maps every refusal. An Admin refusal's own
    text, title and link are never shown: they are written for the Admin
    portal.

    The page itself renders without the request: no context processor
    runs, so nothing reads the Admin chrome or a session, and no CSRF
    cookie is set (the page has no form). The LOCAL banner's flags are
    passed in, as the Admin page's outage fallback does.
    """
    code = response.stewardship_errors[0].code
    if getattr(response, "stewardship_no_page", False):
        title, message, guidance = _FAMILY_NO_PAGE
    elif response.status_code == 404:
        title, message, guidance = _FAMILY_NOT_FOUND
    else:
        title, message, guidance = _FAMILY_GUIDANCE[code]
    denied = response.status_code != 404 and code == ErrorCode.DENIED
    return _family_page(
        request,
        response,
        title=title,
        message=message,
        guidance=guidance,
        contact=denied,
    )


def _family_page(request, response, *, title, message, guidance, contact=False):
    """The Family card with these closed words, in place of ``response``.

    ``contact`` adds the line to call the parish office.
    """
    context = {
        "title": title,
        "message": message,
        "guidance": guidance,
        "warning": refusal_level(response.status_code).temporary,
        "sign_in": "/",
    }
    context |= _local_flags() | _family_extras(request, contact=contact)
    content = render_to_string("stewardship/family-error.html", context)
    return _page_response(response, content)


def sign_in_address(request, *, ended):
    """The Admin sign-in address that returns to the page ``request`` came from.

    ``next`` is the page a GET asked for, or the page a form was posted
    from (its same-origin Referer): a POST's own address may answer only
    POST, and signing in must never repeat it. It is kept only when
    ``admin_return_path`` accepts it as a same-origin Admin page other than
    the home page (where sign-in goes anyway). ``ended`` adds the fixed flag
    for the sign-in page's notice (``ENDED_FLAG``), but only when the
    browser sent an Admin session cookie: a visitor who never signed in
    (a new browser, a bookmark) is not told they were signed out.
    """
    ended = ended and ADMIN_COOKIES[0] in request.COOKIES
    query = {ENDED_FLAG: "1"} if ended else {}
    if request.method in {"GET", "HEAD"}:
        candidate = request.get_full_path()
    else:
        candidate = _referer_path(request)
    path = admin_return_path(candidate)
    if path != ADMIN_HOME:
        query["next"] = path
    return "/admin/login" + (f"?{urlencode(query)}" if query else "")


def _ended_session_load(request, response):
    """Whether a browser page load (GET or HEAD) was refused as signed out.

    Only these go to the sign-in page (#2058). A form POST keeps its error
    page, so nothing posted is ever replayed after signing in; scripts and
    in-place regions never reach here (``page_request``) and keep the typed
    refusal for the Admin base's session-ended dialog.
    """
    refusal = getattr(response, "stewardship_refusal", None)
    return (
        refusal is not None
        and refusal.signed_out
        and is_admin(request)
        and request.method in {"GET", "HEAD"}
    )


def sign_in_redirect(request, response):
    """Send an ended session's page load to sign-in, keeping cookie changes."""
    redirect = HttpResponseRedirect(sign_in_address(request, ended=True))
    # A revoked session's cookie deletion must still reach the browser.
    redirect.cookies = response.cookies
    patch_vary_headers(redirect, NEGOTIATION_HEADERS)
    return redirect


class BrowserErrorMiddleware:
    """Show typed errors to people as pages; scripts keep the JSON contract.

    It sits inside the session and CSRF middleware so a rendered page's CSRF
    token and any session change still reach the browser.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        """Replace only the responses a person is owed a page for.

        Those are the typed ones (``stewardship_errors``), a form its CSRF
        check refused (``REFUSED_FORM``) and a signed-in reader's generic
        denial. An untyped portal 404 first becomes the typed not-found
        response, so it is negotiated like every other refusal. A person's
        404 at any other address is drawn at once, without a read: scanners
        ask for many such addresses. If it can't be drawn, the untyped 404
        goes on, and the security middleware makes it plain.
        """
        response = self.get_response(request)
        if hasattr(response, REFUSED_FORM):
            # A form refused by its CSRF check. A script, and a person whose
            # page cannot be drawn, keep the plain answer (#3456).
            page = refused_form_page(request, response)
            if page is None:
                return response
            response.close()
            setattr(page, REFUSED_FORM, getattr(response, REFUSED_FORM))
            return page
        redrawn = self._signed_in_denial(request, response)
        if redrawn is not None:
            return redrawn
        if _untyped_not_found(request, response):
            if not request.path_info.startswith(_STYLED_PREFIXES):
                page = _unread_family_page(
                    response, _FAMILY_NO_PAGE, step="not_found_page"
                )
                if page is None:
                    return response
                response.close()
                return page
            response.close()
            response = not_found_response()
        if not getattr(response, "stewardship_errors", None):
            return response
        patch_vary_headers(response, NEGOTIATION_HEADERS)
        if not page_request(request):
            return _signed_in_script_denial(request, response)
        response.close()
        if _ended_session_load(request, response):
            return sign_in_redirect(request, response)
        return error_page(request, response)

    def _signed_in_denial(self, request, response):
        """Redraw a signed-in reader's generic sign-in denial as its error page.

        ``accounts.authentication.denial()`` answers a plain refusal (a
        report view's ``PermissionError``) with the sign-in page's default
        text, which suits only a reader without a current session. It has
        no request, so it marks the response (``GENERIC_DENIAL``) and this
        draws a browser's page load for a signed-in reader as the typed
        ``denied`` page instead, with the menu and no Sign in link (#2165),
        and a signed-in reader's script as the typed ``denied`` JSON with
        the signed-in wording (#2172). Signed-out readers and a session that
        ended after its admission keep the original response.
        """
        if not getattr(response, GENERIC_DENIAL, False):
            return None
        # Its page and script answers now differ by these headers.
        patch_vary_headers(response, NEGOTIATION_HEADERS)
        # Only a session that passes a fresh read-only check gets the
        # signed-in answer, drawn from its current principal; any other
        # keeps the sign-in page (#2165).
        if _live_principal(request) is None:
            return None
        response.close()
        typed = validation_response(
            [FieldError(ErrorCode.DENIED)], status=response.status_code
        )
        typed.cookies = response.cookies
        if not page_request(request):
            # An in-place region would show denial()'s page whole, with its
            # sign-in text; the typed JSON is shown as a line beside the
            # control instead (#2172).
            patch_vary_headers(typed, NEGOTIATION_HEADERS)
            return _signed_in_json(request, typed)
        return error_page(request, typed, live=True)


def _signed_in_script_denial(request, response):
    """Give a signed-in reader's ``denied`` JSON the signed-in wording (#2172).

    Scripts and in-place regions read the JSON's ``refusal`` (ui-v1.js's
    in-place refusal line) and closed messages, whose ``denied`` text says to
    sign in again. A refusal of a session that a fresh read-only check still
    admits (``_live_principal``) says instead what the page says. Any other
    response, including a refusal that says the session ended and any
    request refused before admission, is returned unchanged.
    """
    refusal = response.stewardship_refusal
    if (
        response.stewardship_errors[0].code != ErrorCode.DENIED
        or (refusal is not None and refusal.signed_out)
        or _live_principal(request) is None
    ):
        return response
    return _signed_in_json(request, response)


def _signed_in_json(request, response):
    """Rewrite a typed ``denied`` JSON response in place for a signed-in reader.

    Each ``denied`` error's closed message becomes the signed-in sentence,
    and a response with no reviewed refusal of its own gains the signed-in
    refusal; one with its own sentence keeps it, its link to Home named as
    the page names it (``_home_label``, #3417). Status, headers, cookies
    and the typed markers the refusal log already read stay as they are.
    """
    body = json.loads(response.content)
    for item in body["errors"]:
        if item["code"] == ErrorCode.DENIED:
            item["message"] = str(_SIGNED_IN.message)
    if body.get("refusal") is None:
        body["refusal"] = _SIGNED_IN.as_dict()
    link = body["refusal"]["link"]
    if link and link["url"] == ADMIN_HOME:
        link["label"] = str(_home_label(request))
    response.content = json.dumps(body)
    return response
