"""The Family error pages against the real configuration (#3083).

A failed page load on a Family address is the Family card
(``family-error.html``; the Stewardship UI spec, "Family error pages"). Here
it reads the real parish branding and, on a denial, the access-denied
contact text, as the web role (``pk_stewardship_web``, shared by both
portals). A failure of either lookup leaves only that part out, and
without a parish shown (a restore under review) there is no contact text.
The page's words and levels are checked without a database in
``tests/stewardship/test_web_error_pages.py``.
"""

import re

import pytest
from django.db import DatabaseError
from django.test import Client, RequestFactory

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.configuration_installation import (
    coherent_configuration,
)
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)
from parishkit.stewardship.web.error_pages import BrowserErrorMiddleware

from .auth_builders import unguarded
from .role_grants import web_login
from .test_response_content_postgresql import select_content

pytestmark = pytest.mark.django_db(transaction=True)

PAGE = {"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "navigate"}
CONTACT = "<p>Call the {{ parish_name }} office for help.</p>"
FAMILY_CARD = '<body class="fam fam-card">'
SIGN_IN = (
    '<a href="/" class="button fam-block btn btn-primary">Go to the sign-in page</a>'
)
NEUTRAL_BRAND = '<p class="brand">Parish campaign</p>'


def brand(body):
    """The page header's brand: the parish's logo and name, or the neutral text."""
    return re.search(r'<p class="brand">.*?</p>', body, re.DOTALL)[0]


def parish_name(harness):
    """The fixture parish's configured name."""
    root = coherent_configuration(harness.service.store)
    return root.active_configuration.parish.name


def denied():
    """The real middleware's page for a typed denial on a Family address."""
    original = validation_response([FieldError(ErrorCode.DENIED)], status=403)
    return BrowserErrorMiddleware(lambda _: original)(
        RequestFactory().get("/family/form", **PAGE)
    )


def assert_family_card(response, *, status=404):
    """The Family card: its status, no caching, the sign-in button."""
    body = response.content.decode()
    assert response.status_code == status
    assert response["Cache-Control"] == "no-store"
    assert FAMILY_CARD in body and SIGN_IN in body
    assert "ui-v1" not in body and "/admin/" not in body
    return body


def test_an_unknown_family_address_names_the_parish(response_service):
    """A signed-in Family and a stranger opening an unknown Family address
    see the same page: the parish's name in the header, no access-denied
    contact text (that is a denial's), and nothing from the address or
    about the Family. Through the whole middleware stack, the page sets no
    CSRF cookie: it has no form."""
    harness = response_service
    select_content(harness, "access_denied", CONTACT)
    name = parish_name(harness)
    with web_login():
        signed_in = harness.client.get("/family/no-such-page-private?x=private", **PAGE)
        stranger = Client().get("/family/no-such-page-private?x=private", **PAGE)
    for response in (signed_in, stranger):
        body = assert_family_card(response)
        assert "<h1>Page not found</h1>" in body
        assert name in brand(body)
        assert "content-block" not in body and "office for help" not in body
        assert "private" not in body
        assert "pk_family_csrf" not in response.cookies
    assert signed_in.content == stranger.content


@pytest.mark.parametrize(
    "code,status,title,level",
    [
        (ErrorCode.INVALID, 400, "Check your answers", "notice-danger"),
        (ErrorCode.REQUIRED, 400, "Check your answers", "notice-danger"),
        (ErrorCode.STALE, 409, "This information changed", "notice-danger"),
        (ErrorCode.UNAVAILABLE, 503, "Temporarily unavailable", "notice-warning"),
        (ErrorCode.DENIED, 403, "Access unavailable", "notice-danger"),
        (ErrorCode.NOT_AVAILABLE, 409, "Not available right now", "notice-danger"),
        (ErrorCode.GONE, 410, "Page unavailable", "notice-danger"),
    ],
)
def test_each_family_error_reads_the_parish_as_the_web_role(
    response_service, code, status, title, level
):
    """Every typed error on a Family address, rendered by the real
    middleware as the web role: the case's heading at its level, with the
    parish's branding, and on a denial alone its contact text."""
    harness = response_service
    select_content(harness, "access_denied", CONTACT)
    name = parish_name(harness)
    original = validation_response([FieldError(code)], status=status)
    with web_login():
        response = BrowserErrorMiddleware(lambda _: original)(
            RequestFactory().get("/family/form", **PAGE)
        )
    body = assert_family_card(response, status=status)
    assert f"<h1>{title}</h1>" in body
    assert f'<div class="notice {level}" role="' in body
    assert name in brand(body)
    assert (f"Call the {name} office for help." in body) is (code == ErrorCode.DENIED)


@pytest.mark.parametrize("error", [ConfigError, DatabaseError, ValueError])
def test_a_failed_contact_lookup_leaves_only_the_contact_out(
    response_service, monkeypatch, error
):
    """Optional contact text never turns a denial into another error: the
    page keeps its status, header and button, and no diagnostic shows."""
    from parishkit.stewardship.responses import availability

    harness = response_service

    def fail(service, slot):
        """Fail the optional lookup alone."""
        raise error("synthetic-private-diagnostic")

    monkeypatch.setattr(availability, "public_help", fail)
    with web_login():
        response = denied()
    body = assert_family_card(response, status=403)
    assert parish_name(harness) in brand(body)
    assert "content-block" not in body
    assert "synthetic-private-diagnostic" not in body


def test_a_failed_branding_lookup_leaves_the_neutral_header(
    response_service, monkeypatch
):
    """A branding outage leaves the header's neutral text, as on sign-in,
    and so no contact text either (no parish shown: #3083 review M1); the
    page itself is unaffected."""
    from parishkit.stewardship.accounts import branding_context

    harness = response_service
    select_content(harness, "access_denied", CONTACT)

    def fail(parish):
        """Fail the branding lookup alone."""
        raise DatabaseError("synthetic-private-diagnostic")

    monkeypatch.setattr(branding_context, "branding_for", fail)
    with web_login():
        response = denied()
    body = assert_family_card(response, status=403)
    assert brand(body) == NEUTRAL_BRAND
    assert "content-block" not in body and "office for help" not in body
    assert "synthetic-private-diagnostic" not in body


def test_a_restore_review_shows_no_campaign_text(response_service):
    """While a restored backup awaits review the access gate closes every
    Family page, but an unknown Family address runs no view and a denial
    can still be drawn: the card then names no parish and shows none of
    the restored campaign's contact text (#3083 review M1)."""
    harness = response_service
    select_content(harness, "access_denied", CONTACT)
    with unguarded():
        SystemConfiguration.objects.update(restore_review_required=True)
    with web_login():
        refused = denied()
        unknown = Client().get("/family/no-such-page", **PAGE)
    for response, status in ((refused, 403), (unknown, 404)):
        body = assert_family_card(response, status=status)
        assert brand(body) == NEUTRAL_BRAND
        assert "content-block" not in body and "office for help" not in body
