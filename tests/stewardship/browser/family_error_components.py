"""The Family error pages (#3083), as served, for the browser tests.

Each page is the real ``BrowserErrorMiddleware`` answer to a person who
opened a Family address: an address no page answers, or a view's typed
error. The branded pages read the fixture parish's name and phone number in
place of the two configuration lookups ``error_pages._family_extras`` makes,
which these settings cannot make; ``_family_extras`` itself still decides
that only the denial shows the number. The neutral page makes the
real lookups and so shows the header's neutral text; an internal error's page
(#4293) makes none, and is neutral too. The fixture server
answers these paths
with 200; the status is checked server-side in
``tests/stewardship/test_web_error_pages.py``.
"""

import contextlib
from types import SimpleNamespace
from unittest import mock

from django.http import HttpResponseNotFound
from django.test import RequestFactory

from parishkit.stewardship.accounts import branding_context
from parishkit.stewardship.web import error_pages
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)
from parishkit.stewardship.web.security import (
    FORM_CAUSE,
    RefusedForm,
    csrf_failure,
    error_response,
)

PAGE = {"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "navigate"}
BRANDING = {"parish_branding": {"name": "Sample Parish"}}
PARISH = SimpleNamespace(phone="+12025550100")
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
INTERNAL = "/family-error-internal"
# A form its CSRF check refused (#3456), by fixture path -> (cause, heading).
FORMS = {
    "/family-error-form-old": (RefusedForm.OUT_OF_DATE, "This page is out of date"),
    "/family-error-form-no-cookie": (
        RefusedForm.NO_COOKIE,
        "This website needs cookies",
    ),
    "/family-error-form-refused": (RefusedForm.OTHER, "Request not accepted"),
}


@contextlib.contextmanager
def parish():
    """The fixture parish's name and phone number, for the two lookups."""
    with (
        mock.patch.object(
            branding_context, "parish_branding", lambda request: BRANDING
        ),
        mock.patch.object(branding_context, "display_parish", lambda request: PARISH),
    ):
        yield


def render(code, status, *, branded=True):
    """The middleware's page for a person opening a Family address."""
    request = RequestFactory().get("/family/form", **PAGE)
    original = (
        HttpResponseNotFound()
        if code is None
        else validation_response([FieldError(code)], status=status)
    )
    with parish() if branded else contextlib.nullcontext():
        response = error_pages.BrowserErrorMiddleware(lambda _: original)(request)
    assert response.status_code == status
    return response.content.decode()


def refused_form(cause):
    """The card for a Family code form that the CSRF check refused."""
    request = RequestFactory().post("/", **PAGE)
    setattr(request, FORM_CAUSE, cause)
    with parish():
        page = error_pages.refused_form_page(request, csrf_failure(request))
    assert page.status_code == 403
    return page.content.decode()


def internal_error():
    """The card for an internal error on the sign-in page (#4293)."""
    request = RequestFactory().get("/", **PAGE)
    plain = error_response(request, status=500)
    with parish():
        return error_pages.internal_error_page(request, plain).content.decode()


def components(context, admin):
    """Render each Family error page through the real middleware."""
    pages = {
        path: ("text/html", render(code, status))
        for path, (code, status, _title) in PAGES.items()
    }
    pages[NEUTRAL] = ("text/html", render(None, 404, branded=False))
    pages[INTERNAL] = ("text/html", internal_error())
    for path, (cause, _title) in FORMS.items():
        pages[path] = ("text/html", refused_form(cause))
    return pages
