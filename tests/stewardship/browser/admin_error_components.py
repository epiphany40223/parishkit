"""The Admin error and availability pages, in every state (#3076, part 2).

The Admin halves of ``error.html`` and ``availability.html``. A page drawn
without the menu (the bare shell, the card) is its view's own answer, as
the browser-error middleware or the access gate draws it; one drawn with
the menu has it from the same context its view gives it. There is no menu
with no one signed in, before setup, or when the chrome's data cannot be
read (``error_page``'s outage fallback, drawn without the request). The
fixture server answers every path with 200; the statuses are
``test_refusal_levels.py``'s.
"""

from unittest import mock

from django.template.loader import render_to_string
from django.test import RequestFactory

from parishkit.stewardship.accounts import (
    access_gate,
    admin_navigation,
    branding_context,
)
from parishkit.stewardship.accounts.role_refusal import signed_out_response
from parishkit.stewardship.campaigns import single_campaign
from parishkit.stewardship.web import error_pages
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)
from parishkit.stewardship.web.refusals import gone_response, unavailable_response
from parishkit.stewardship.web.security import FORM_CAUSE, RefusedForm, csrf_failure

from .menu_components import BRANDING
from .restore_review_components import review_chrome

PAGE = {"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "navigate"}

# Signed out (no menu): an address no page answers, the same once setup has
# saved a parish (the card then carries its logo and name, as the sign-in
# card does), an outage, a refused link, a refused entry, a form posted
# after the session ended, the outage fallback drawn without the request, and
# the local laptop environment's banner.
NOT_FOUND = "/admin-error/not-found"
NOT_FOUND_BRANDED = "/admin-error/not-found-logo"
UNAVAILABLE = "/admin-error/unavailable"
BAD_LINK = "/admin-error/bad-link"
INVALID = "/admin-error/invalid"
SIGNED_OUT = "/admin-error/signed-out"
OUTAGE = "/admin-error/outage"
LOCAL = "/admin-error/local"
# A form its CSRF check refused (#3456): out of date, with the menu and, with
# no session, without it; one sent without its cookie; and one that may be
# forged. The last two never have a menu.
FORM_OLD = "/admin-error/form-old"
FORM_OLD_CARD = "/admin-error/form-old-signed-out"
FORM_NO_COOKIE = "/admin-error/form-no-cookie"
FORM_REFUSED = "/admin-error/form-refused"
# Signed in (the menu): a page the reader's role lacks, a retired address, a
# page the menu greys out with its way forward, and a form refused for two
# reasons (the one notice that is a list, #3417).
NO_ACCESS = "/admin-error/no-access"
GONE = "/admin-error/gone"
NOT_AVAILABLE = "/admin-error/not-available"
MANY = "/admin-error/two-reasons"
# The availability page, which the access gate draws only for a signed-in
# person (a signed-out one gets signed_out_response first): before setup no
# configuration exists to draw the menu from, so it is the card; during a
# restore review the menu shows.
SETUP = "/admin-availability/setup"
RESTORING_SIGNED_IN = "/admin-availability/maintenance-signed-in"
# An Administrator's POST refused during a review (#3961).
REVIEW_FIRST = "/admin-availability/review-first"

# The heading each state shows.
HEADINGS = {
    NOT_FOUND: "Page not found",
    NOT_FOUND_BRANDED: "Page not found",
    UNAVAILABLE: "Temporarily unavailable",
    BAD_LINK: "Check your entries",
    INVALID: "Check your entries",
    SIGNED_OUT: "Access unavailable",
    OUTAGE: "Temporarily unavailable",
    LOCAL: "Temporarily unavailable",
    FORM_OLD: "This page is out of date",
    FORM_OLD_CARD: "This page is out of date",
    FORM_NO_COOKIE: "This website needs cookies",
    FORM_REFUSED: "Request not accepted",
    NO_ACCESS: "Access unavailable",
    GONE: "Page unavailable",
    NOT_AVAILABLE: "Share options isn't available right now",
    MANY: "Check your entries",
    SETUP: "The system is not configured yet",
    RESTORING_SIGNED_IN: "The site is being restored",
    REVIEW_FIRST: "The Restore review comes first",
}
# The states drawn with the menu.
SIGNED_IN = {
    NO_ACCESS,
    GONE,
    NOT_AVAILABLE,
    MANY,
    RESTORING_SIGNED_IN,
    REVIEW_FIRST,
    FORM_OLD,
}


def middleware(path, response, *, method="get", **headers):
    """The browser-error middleware's page for ``response`` to ``path``."""
    request = getattr(RequestFactory(), method)(path, **PAGE, **headers)
    page = error_pages.BrowserErrorMiddleware(lambda _: response)(request)
    assert page.status_code == response.status_code
    return page.content.decode()


def branded(path, response):
    """``middleware``'s page once setup has saved a parish: the
    ``parish_branding`` context processor's lookup answers with a parish."""
    with mock.patch.multiple(
        branding_context,
        display_parish=lambda request: object(),
        branding_for=lambda parish: BRANDING["parish_branding"],
    ):
        return middleware(path, response)


def typed(code, status):
    """A view's typed refusal of ``code`` at ``status``."""
    return validation_response([FieldError(code)], status=status)


def signed_in(context, admin, path, response, *, method="get", **headers):
    """``error_page``'s page for a signed-in reader, beside the menu.

    Its words and ways on are ``error_page``'s own; only the chrome, which
    the context processors would read from the database, is the fixture's.
    """

    def draw(name, values, request=None):
        """The template with the fixture's chrome in place of the request's."""
        return render_to_string(name, context | values | {"admin_chrome": admin})

    request = getattr(RequestFactory(), method)(path, **PAGE, **headers)
    # A denial's fresh session check, which would read the database.
    live = response.stewardship_errors[0].code == ErrorCode.DENIED
    with mock.patch.object(error_pages, "render_to_string", draw):
        page = error_pages.error_page(request, response, live=live)
    return page.content.decode()


def refused_form(cause, chrome=None):
    """The page for a form posted from Users that the CSRF check refused
    (#3456), beside the menu when the fixture's ``chrome`` is given."""

    def draw(name, values, request=None):
        """The template, with the fixture's chrome as the menu."""
        return render_to_string(name, (chrome or {}) | values)

    request = RequestFactory().post(
        "/admin/users/save", **PAGE, HTTP_REFERER="http://testserver/admin/users"
    )
    setattr(request, FORM_CAUSE, cause)
    with mock.patch.object(error_pages, "render_to_string", draw):
        page = error_pages.refused_form_page(request, csrf_failure(request))
    assert page.status_code == 403
    return page.content.decode()


def outage(context, **values):
    """The outage page drawn directly, as ``error_page``'s fallback does."""
    return render_to_string(
        "stewardship/error.html",
        context
        | {
            "admin": True,
            "title": "Temporarily unavailable",
            "guidance": str(error_pages._GUIDANCE[ErrorCode.UNAVAILABLE][1]),
            "error_messages": ["The service is temporarily unavailable."],
            "status": 503,
            "primary": ("/admin/users", "Return to the previous page"),
            "home": ("/admin/", "Go to Home"),
        }
        | values,
    )


def greyed():
    """The 409 a page the menu greys out answers (Share options while the
    campaign has no pledges), with the menu's reason and its way forward."""
    page = admin_navigation.Greyed(
        "Share options",
        admin_navigation.FINANCIAL_MISSING,
        ("Campaign settings", "/admin/campaign/settings/"),
    )
    return unavailable_response(page.refusal())


def availability(request, kind):
    """The access gate's page for ``kind`` at an Admin address."""
    response = access_gate.status_page(request, kind=kind, admin=True)
    assert response.status_code == 503
    return response.content.decode()


def components(context, admin):
    """Each Admin error and availability page by its fixture path."""
    unavailable = typed(ErrorCode.UNAVAILABLE, 503)
    pages = {
        NOT_FOUND: middleware("/admin/no-such-page", error_pages.not_found_response()),
        NOT_FOUND_BRANDED: branded(
            "/admin/no-such-page", error_pages.not_found_response()
        ),
        UNAVAILABLE: middleware("/admin/files", unavailable),
        # A page load whose own address is refused, with no page before it.
        BAD_LINK: middleware("/admin/reports/review/9/", typed(ErrorCode.INVALID, 400)),
        # A form posted to its own page (Users) with an entry refused.
        INVALID: middleware(
            "/admin/users",
            typed(ErrorCode.INVALID, 400),
            method="post",
            HTTP_REFERER="http://testserver/admin/users",
        ),
        # A form posted from Users after the session ended: one sign-in link
        # back to it, and no back or home link (#2058).
        SIGNED_OUT: middleware(
            "/admin/users/save",
            signed_out_response(),
            method="post",
            HTTP_REFERER="http://testserver/admin/users",
        ),
        # error_page's fallback: no context processors, so no menu and no
        # parish, whoever asked.
        OUTAGE: outage({"csrf_token": context["csrf_token"]}),
        LOCAL: outage(context, local_environment=True),
        FORM_OLD: refused_form(
            RefusedForm.OUT_OF_DATE, chrome=context | {"admin_chrome": admin}
        ),
        FORM_OLD_CARD: refused_form(RefusedForm.OUT_OF_DATE),
        FORM_NO_COOKIE: refused_form(RefusedForm.NO_COOKIE),
        FORM_REFUSED: refused_form(RefusedForm.OTHER),
        NO_ACCESS: signed_in(
            context, admin, "/admin/system/logs", typed(ErrorCode.DENIED, 403)
        ),
        GONE: signed_in(
            context,
            admin,
            "/admin/campaign/reopen",
            gone_response(single_campaign.not_current_refused()),
            HTTP_REFERER="http://testserver/admin/users",
        ),
        NOT_AVAILABLE: signed_in(
            context,
            admin,
            "/admin/campaign/share",
            greyed(),
            HTTP_REFERER="http://testserver/admin/users",
        ),
        MANY: signed_in(
            context,
            admin,
            "/admin/users",
            validation_response(
                [FieldError(ErrorCode.INVALID), FieldError(ErrorCode.REQUIRED)]
            ),
            method="post",
            HTTP_REFERER="http://testserver/admin/users",
        ),
        # A signed-in reader before setup (a POST, or a role other than
        # Administrator): no configuration yet, so no menu. The gate has
        # checked the principal already; the page itself reads none.
        SETUP: availability(RequestFactory().get("/admin/", **PAGE), "setup"),
        RESTORING_SIGNED_IN: render_to_string(
            "stewardship/availability.html",
            context
            | {"admin_chrome": admin, "admin": True, "setup": False, "status": 503},
        ),
        REVIEW_FIRST: render_to_string(
            "stewardship/availability.html",
            context
            | {
                "admin_chrome": review_chrome(admin) | {"page_help": None},
                "admin": True,
                "setup": False,
                "review_url": "/admin/maintenance",
                "status": 503,
            },
        ),
    }
    return {path: ("text/html", body) for path, body in pages.items()}
