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

from parishkit.stewardship.accounts import access_gate, branding_context
from parishkit.stewardship.accounts.role_refusal import signed_out_response
from parishkit.stewardship.web import error_pages
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)

from .menu_components import BRANDING

PAGE = {"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "navigate"}

# Signed out (no menu): an address no page answers, the same once setup has
# saved a parish (the card then carries its logo and name, as the sign-in
# card does), an outage, a refused entry, a form posted after the session
# ended, the outage fallback drawn without the request, and the local laptop
# environment's banner.
NOT_FOUND = "/admin-error/not-found"
NOT_FOUND_BRANDED = "/admin-error/not-found-logo"
UNAVAILABLE = "/admin-error/unavailable"
INVALID = "/admin-error/invalid"
SIGNED_OUT = "/admin-error/signed-out"
OUTAGE = "/admin-error/outage"
LOCAL = "/admin-error/local"
# Signed in (the menu): a page the reader's role lacks, and a removed item.
NO_ACCESS = "/admin-error/no-access"
GONE = "/admin-error/gone"
# The availability page, which the access gate draws only for a signed-in
# person (a signed-out one gets signed_out_response first): before setup no
# configuration exists to draw the menu from, so it is the card; during a
# restore review the menu shows.
SETUP = "/admin-availability/setup"
RESTORING_SIGNED_IN = "/admin-availability/maintenance-signed-in"

# The heading each state shows.
HEADINGS = {
    NOT_FOUND: "Page not found",
    NOT_FOUND_BRANDED: "Page not found",
    UNAVAILABLE: "Temporarily unavailable",
    INVALID: "Check your entries",
    SIGNED_OUT: "Access unavailable",
    OUTAGE: "Temporarily unavailable",
    LOCAL: "Temporarily unavailable",
    NO_ACCESS: "Access unavailable",
    GONE: "Page unavailable",
    SETUP: "The system is not configured yet",
    RESTORING_SIGNED_IN: "The site is being restored",
}
# The states drawn with the menu.
SIGNED_IN = {NO_ACCESS, GONE, RESTORING_SIGNED_IN}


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


def error(context, **values):
    """``error.html``'s Admin half drawn directly with ``values``."""
    return render_to_string(
        "stewardship/error.html",
        context
        | {
            "admin": True,
            "back": "/admin/users",
            "home": "/admin/",
            "home_label": "Administration home",
        }
        | values,
    )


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
        INVALID: middleware("/admin/files", typed(ErrorCode.INVALID, 400)),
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
        OUTAGE: error(
            {"csrf_token": context["csrf_token"]},
            title="Temporarily unavailable",
            guidance=str(error_pages._GUIDANCE[ErrorCode.UNAVAILABLE][1]),
            error_messages=["The service is temporarily unavailable."],
            status=503,
        ),
        LOCAL: error(
            context,
            title="Temporarily unavailable",
            guidance=str(error_pages._GUIDANCE[ErrorCode.UNAVAILABLE][1]),
            error_messages=["The service is temporarily unavailable."],
            status=503,
            local_environment=True,
        ),
        NO_ACCESS: error(
            context,
            admin_chrome=admin,
            title="Access unavailable",
            guidance=str(error_pages._SIGNED_IN.fix),
            error_messages=[str(error_pages._SIGNED_IN.message)],
            status=403,
        ),
        GONE: error(
            context,
            admin_chrome=admin,
            title=str(error_pages._NOT_FOUND[0]),
            guidance=str(error_pages._NOT_FOUND[1]),
            error_messages=["The requested item was not found."],
            status=404,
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
    }
    return {path: ("text/html", body) for path, body in pages.items()}
