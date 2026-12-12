"""The Family error pages (#3083), as served, for the browser tests.

Each page is the real ``BrowserErrorMiddleware`` answer to a person who
opened a Family address: an address no page answers, or a view's typed
error. The branded pages read the fixture parish's name and contact text in
place of the two configuration lookups ``error_pages._family_extras`` makes,
which these settings cannot make; ``_family_extras`` itself still decides
that only the denial shows the contact text. The neutral page makes the
real lookups and so shows the header's neutral text. The fixture server
answers these paths
with 200; the status is checked server-side in
``tests/stewardship/test_web_error_pages.py``.
"""

import contextlib
from unittest import mock

from django.http import HttpResponseNotFound
from django.test import RequestFactory

from parishkit.stewardship.accounts import branding_context, family_authentication
from parishkit.stewardship.web import error_pages
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)

PAGE = {"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "navigate"}
BRANDING = {"parish_branding": {"name": "Sample Parish"}}
CONTACT = (
    "<p>If you still can’t get in, contact the Sample Parish office at "
    "555-0100 or email office@example.org, and we’ll help.</p>"
)
# Fixture path -> (closed code, or None for no page; status; heading).
PAGES = {
    "/family-error-not-found": (None, 404, "Page not found"),
    "/family-error-denied": (ErrorCode.DENIED, 403, "Access unavailable"),
    "/family-error-stale": (ErrorCode.STALE, 409, "This information changed"),
    "/family-error-gone": (ErrorCode.GONE, 410, "Page unavailable"),
    "/family-error-unavailable": (
        ErrorCode.UNAVAILABLE,
        503,
        "Temporarily unavailable",
    ),
}
NEUTRAL = "/family-error-neutral"


def render(code, status, *, branded=True):
    """The middleware's page for a person opening a Family address."""
    request = RequestFactory().get("/family/form", **PAGE)
    original = (
        HttpResponseNotFound()
        if code is None
        else validation_response([FieldError(code)], status=status)
    )
    with contextlib.ExitStack() as patches:
        if branded:
            patches.enter_context(
                mock.patch.object(
                    branding_context, "parish_branding", lambda request: BRANDING
                )
            )
            patches.enter_context(
                mock.patch.object(
                    family_authentication, "optional_public_help", lambda slot: CONTACT
                )
            )
        response = error_pages.BrowserErrorMiddleware(lambda _: original)(request)
    assert response.status_code == status
    return response.content.decode()


def components(context, admin):
    """Render each Family error page through the real middleware."""
    pages = {
        path: ("text/html", render(code, status))
        for path, (code, status, _title) in PAGES.items()
    }
    pages[NEUTRAL] = ("text/html", render(None, 404, branded=False))
    return pages
