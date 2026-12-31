"""Typed errors: HTML pages for browser requests, JSON for scripts."""

import json
import re
from html import unescape
from types import SimpleNamespace

import pytest
from django.db import DatabaseError
from django.template.loader import render_to_string
from django.test import Client, RequestFactory, override_settings

from parishkit.stewardship.accounts.admin_editing import error_response
from parishkit.stewardship.deployment import DeploymentProfile
from parishkit.stewardship.storage import StaleRecordError
from parishkit.stewardship.web import error_pages
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)
from parishkit.stewardship.web.error_pages import BrowserErrorMiddleware, page_request
from parishkit.stewardship.web.refusals import UserFacingMissing
from parishkit.stewardship.web.security import SecurityBoundaryMiddleware

from .error_page_ways import ways
from .test_admin_page_help import chrome

PAGE = {"HTTP_ACCEPT": "text/html,*/*;q=0.8", "HTTP_SEC_FETCH_MODE": "navigate"}
# What ui-v1.js's in-place regions send.
SCRIPT = {"HTTP_ACCEPT": "application/json", "HTTP_X_REQUESTED_WITH": "fetch"}


def through(request, response):
    """Run one response through the middleware as the view's result."""
    return BrowserErrorMiddleware(lambda _: response)(request)


@pytest.mark.parametrize(
    "headers,expected",
    [
        (PAGE, True),
        ({"HTTP_SEC_FETCH_MODE": "navigate"}, True),
        ({"HTTP_ACCEPT": "text/html"}, True),
        ({"HTTP_ACCEPT": "application/json", "HTTP_SEC_FETCH_MODE": "cors"}, False),
        ({"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "same-origin"}, False),
        ({"HTTP_ACCEPT": "application/json"}, False),
        ({"HTTP_ACCEPT": "*/*"}, False),
        ({"HTTP_ACCEPT": "text/html; a*=bogus'x'%ff"}, False),
        ({}, False),
        ({**PAGE, "HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}, False),
    ],
)
def test_page_request_negotiation(headers, expected):
    """Navigations and form posts are pages; fetch/XHR and bare clients are not."""
    assert page_request(RequestFactory().get("/admin/", **headers)) is expected


@pytest.mark.parametrize(
    "headers",
    [
        {"HTTP_ACCEPT": "application/json", "HTTP_SEC_FETCH_MODE": "cors"},
        {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest", **PAGE},
        {},
    ],
)
def test_scripts_keep_the_json_contract(headers):
    """Script callers receive the unchanged closed JSON, now varying on Accept."""
    request = RequestFactory().post("/admin/rules/autosave", **headers)
    response = through(
        request, validation_response([FieldError(ErrorCode.STALE)], status=409)
    )
    assert response.status_code == 409
    assert json.loads(response.content)["errors"][0]["code"] == "stale_version"
    assert "Accept" in response["Vary"]


@pytest.mark.parametrize(
    "code,status,title",
    [
        (ErrorCode.INVALID, 400, "Check your entries"),
        (ErrorCode.STALE, 409, "This information changed"),
        (ErrorCode.UNAVAILABLE, 503, "Temporarily unavailable"),
        (ErrorCode.DENIED, 403, "Access unavailable"),
        (ErrorCode.UNAVAILABLE, 404, "Page unavailable"),
    ],
)
def test_browser_pages_show_closed_messages_and_next_steps(code, status, title):
    """A person sees a titled page with the safe message and a way onward."""
    request = RequestFactory().get("/admin/integrations", **PAGE)
    original = validation_response([FieldError(code, "name")], status=status)
    response = through(request, original)
    body = response.content.decode()
    assert response.status_code == status
    assert response["Content-Type"].startswith("text/html")
    assert response["Cache-Control"] == "no-store"
    assert response.stewardship_safe_error
    assert title in body
    # A 404 says so itself: its code's message is an outage's (#3417).
    message = json.loads(original.content)["errors"][0]["message"]
    assert ("This item was not found." if status == 404 else message) in body
    assert 'href="/admin/"' in body
    assert '"errors"' not in body
    assert (response.get("Retry-After") == "5") is (status == 503)
    assert ('href="/admin/login"' in body) is (code == ErrorCode.DENIED)


def test_a_denial_offers_sign_in_and_no_step_up():
    """A refused Admin request links to sign-in; no page asks to confirm (#1547)."""
    request = RequestFactory().post("/admin/setup/credentials/parishsoft", **PAGE)
    response = through(request, error_response(PermissionError("private")))
    body = response.content.decode()
    assert response.status_code == 403
    assert 'href="/admin/login"' in body
    assert "Confirm with Google" not in body
    assert "For security" not in body
    assert 'name="next"' not in body
    assert "private" not in body


@pytest.mark.parametrize("outage", [False, True])
def test_local_denial_carries_the_local_flag(monkeypatch, outage):
    """LOCAL's error page keeps its LOCAL chrome even in the outage fallback.

    The outage fallback renders without context processors, so the page's
    own context must carry LOCAL's flag (#619).
    """
    real = error_pages.render_to_string

    def render(name, context, request=None):
        """Fail the chrome render, as a database outage would."""
        if outage and request is not None:
            raise DatabaseError("outage")
        return real(name, context, request=request)

    monkeypatch.setattr(error_pages, "render_to_string", render)
    request = RequestFactory().get("/admin/setup/credentials/parishsoft", **PAGE)
    with override_settings(STEWARDSHIP_DEPLOYMENT_PROFILE=DeploymentProfile.LOCAL):
        response = through(request, error_response(PermissionError()))
    body = response.content.decode()
    assert response.status_code == 403
    assert "This is the local laptop environment" in body
    assert "Google" not in body


BACK = ("primary", "/admin/integrations", "Return to the previous page")
HOME = ("primary", "/admin/", "Go to Home")
# Home beside another primary, on a page with no menu to reach it by.
HOME_TOO = ("secondary", "/admin/", "Go to Home")
SITE = "http://testserver"


def _page(path, error, *, referer=None, method="get"):
    """The error page ``error`` draws at ``path``, opened from ``referer``."""
    headers = {"HTTP_REFERER": referer} if referer is not None else {}
    request = getattr(RequestFactory(), method)(path, **headers, **PAGE)
    response = error if hasattr(error, "status_code") else error_response(error)
    return through(request, response).content.decode()


# Referers that never give a way back, for a page load and a refused form.
REFUSED_REFERERS = [
    # Another origin, by host, scheme, port or user info.
    "https://attacker.example/admin/integrations",
    "https://attacker.example/admin/integrations?run=1",
    "https://testserver/admin/integrations",
    "http://testserver:8080/admin/integrations",
    "http://testserver@attacker.example/admin/integrations",
    "http://testserver.attacker.example/admin/integrations?run=1",
    # Scheme-relative and script addresses have no matching scheme.
    "//attacker.example/admin/integrations",
    "//attacker.example/admin/integrations?run=1",
    "http://testserver//attacker.example/admin/integrations?run=1",
    "javascript:alert(1)",
    "javascript:alert(1)//testserver/admin/integrations?run=1",
    "data:text/html,attacker?run=1",
    "/admin/integrations",
    "/admin/integrations?run=1",
    # Same origin, but not a returnable Admin page.
    "http://testserver/admin/../family",
    "http://testserver/admin/../family?run=1",
    "http://testserver/family/",
    "http://testserver/admin/%2e%2e/family",
    "http://testserver/admin/%2e%2e/family?run=1",
    "http://testserver/admin/%2f%2fattacker.example?run=1",
    "http://testserver/admin/login",
    "http://testserver/admin/login?next=/admin/integrations",
    "http://testserver/admin\\attacker.example",
    "http://testserver/admin/\\attacker.example?run=1",
    # A good page whose query holds what no Admin link carries.
    "http://testserver/admin/integrations?next=//attacker.example",
    "http://testserver/admin/integrations?next=https://attacker.example",
    "http://testserver/admin/integrations?a=\\attacker",
    'http://testserver/admin/integrations?a="><script>attacker',
    "http://testserver/admin/integrations?a=" + "x" * 1024,
    # Not addresses at all: reading them raises (a 500 before #3417).
    "http://[bad",
    "http://[bad/admin/integrations?run=1",
    "http://testserver]/admin/integrations",
    "http://testserver\u2100/admin/integrations",
    # Home, with or without a query, is the fallback anyway.
    "http://testserver/admin/",
    "http://testserver/admin/?run=1",
    None,
]


@pytest.mark.parametrize("method", ["get", "post"])
@pytest.mark.parametrize("referer", REFUSED_REFERERS)
def test_no_way_back_but_to_an_admin_page_of_this_site(referer, method, caplog):
    """Any Referer but this site's own Admin page leaves only Go to Home, for
    a page load and a refused form (#3417), so the link is never an open
    redirect (SEC-R-002). The Referer is neither shown nor logged."""
    with caplog.at_level("DEBUG"):
        body = _page(
            "/admin/credentials/x",
            StaleRecordError("private"),
            referer=referer,
            method=method,
        )
    assert ways(body) == [HOME]
    for text in ("attacker", "private", "javascript:", "[bad", "run=1"):
        assert text not in body
        assert text not in caplog.text


@pytest.mark.parametrize(
    "path",
    [
        "/admin/integrations",
        # Review one at a time: without its run the page answers 400.
        "/admin/reports/review/3/?run=0b5f0c1e-6d0e-4f43-9a55-0a1f3f6f2c11",
        # A filtered, sorted report on its fourth page.
        "/admin/reports/pledges/?status=open&sort=-name&q=a%20b+c&page=4",
        # Encoded characters in a query stay encoded, as text.
        "/admin/integrations?q=%2F%2Fattacker.example%5C%22",
    ],
)
@pytest.mark.parametrize("method", ["get", "post"])
def test_the_way_back_is_the_whole_address_the_reader_came_from(path, method):
    """The way back keeps the previous page's query (#3417): its filters, or
    the run its address needs."""
    body = _page(
        "/admin/reports/review/4/?run=0b5f0c1e-6d0e-4f43-9a55-0a1f3f6f2c11",
        validation_response([FieldError(ErrorCode.UNAVAILABLE)], status=503),
        referer=SITE + path,
        method=method,
    )
    assert ways(body) == [("primary", path, "Return to the previous page"), HOME_TOO]


@pytest.mark.parametrize(
    "referer,back",
    [
        ("http://testserver/admin/parish", "/admin/parish"),
        ("http://testserver/admin/parish?tab=2", "/admin/parish?tab=2"),
        ("http://testserver/admin/parish/edit", "/admin/parish/edit"),
        ("https://attacker.example/admin/parish", None),
        (None, None),
    ],
)
@pytest.mark.parametrize(
    "error,returns,opens",
    [
        (
            ValueError("private submitted text"),
            "Return to the form, correct the entries, and submit it again.",
            "Open the form again, correct the entries, and submit it again.",
        ),
        (
            StaleRecordError("private submitted text"),
            "Return to the previous page to see the current information, then "
            "make your change again.",
            "Open the page again to see the current information, then make your "
            "change again.",
        ),
    ],
    ids=["invalid", "stale"],
)
def test_a_refused_form_returns_to_the_page_it_was_posted_from(
    referer, back, error, returns, opens
):
    """A POST's way back is its same-origin Referer, the form's page, even
    when that is the posted address itself; with none it is Home, and the
    advice names a return only where the page offers one (#3417)."""
    body = _page("/admin/parish", error, referer=referer, method="post")
    if back:
        assert ways(body) == [
            ("primary", back, "Return to the previous page"),
            HOME_TOO,
        ]
        assert returns in body and opens not in body
    else:
        assert ways(body) == [HOME]
        assert opens in body and returns not in body
    assert "private submitted text" not in body
    assert "Go back" not in body


def _refusal(status):
    """A typed refusal of ``status``, as a view answers a page load."""
    code = {
        400: ErrorCode.INVALID,
        403: ErrorCode.DENIED,
        404: ErrorCode.UNAVAILABLE,
        409: ErrorCode.NOT_AVAILABLE,
        410: ErrorCode.GONE,
        503: ErrorCode.UNAVAILABLE,
    }[status]
    return validation_response([FieldError(code)], status=status)


@pytest.mark.parametrize("status", [403, 404, 409, 410, 503])
def test_a_refused_page_is_never_its_own_way_back(status):
    """Two addresses of one page that differ only in their query are refused
    alike (a role, the campaign's state, a removed item), so neither offers
    the other and the two never lead to each other (#3417)."""
    first, second = "/admin/r/?page=1", "/admin/r/?page=2"
    for path, referer in [(first, second), (second, first), (second, "/admin/r/")]:
        body = _page(path, _refusal(status), referer=SITE + referer)
        signing_in = {"/admin/login"} if status == 403 else set()
        assert {url for _, url, _ in ways(body)} == {"/admin/"} | signing_in
        assert "Return to the previous page" not in body


def test_an_unknown_address_is_never_its_own_way_back():
    """The same for a page not found, whose closed code is ``invalid``."""
    body = _page(
        "/admin/no-such?a=1",
        error_pages.not_found_response(),
        referer=SITE + "/admin/no-such?a=2",
    )
    assert ways(body) == [HOME]


@pytest.mark.parametrize("code", [ErrorCode.INVALID, ErrorCode.REQUIRED])
def test_a_refused_query_leads_back_to_the_same_page(code):
    """A 400 refuses the address's own query, so the same page at another
    address, with its own query, is a way back; the refused address itself
    is not (#3417). The advice names no form, as none was posted."""
    refused = "/admin/system/logs?from=x&level=error"
    for referer, expected in [
        ("/admin/system/logs", "/admin/system/logs"),
        ("/admin/system/logs?level=error", "/admin/system/logs?level=error"),
        (refused, None),
    ]:
        response = validation_response([FieldError(code)], status=400)
        body = _page(refused, response, referer=SITE + referer)
        assert ways(body) == (
            [("primary", expected, "Return to the previous page"), HOME_TOO]
            if expected
            else [HOME]
        )
        assert "The link may be incomplete or out of date." in body
        assert "the form" not in body


def _notice(body):
    """The error page's notice, its words only."""
    return re.search(r'<div class="notice-body">(.*?)</div>', _main(body), re.S)[1]


@pytest.mark.parametrize(
    "code,status",
    [
        (ErrorCode.INVALID, 400),
        (ErrorCode.REQUIRED, 400),
        (ErrorCode.STALE, 409),
        (ErrorCode.NOT_AVAILABLE, 409),
        (ErrorCode.GONE, 410),
        (ErrorCode.DENIED, 403),
        (ErrorCode.UNAVAILABLE, 503),
    ],
)
def test_one_sentence_is_a_paragraph_and_one_button_is_primary(code, status):
    """For every closed code: no one-item list, one primary (UI-R-020)."""
    request = RequestFactory().get("/admin/users", **PAGE)
    original = validation_response([FieldError(code)], status=status)
    body = through(request, original).content.decode()
    message = json.loads(original.content)["errors"][0]["message"]
    assert _notice(body) == f"<p>{message}</p>"
    assert [way[0] for way in ways(body)].count("primary") == 1
    assert len(ways(body)) <= 2


def test_two_sentences_stay_a_list():
    """Two distinct closed messages are a list; a repeated one is shown once."""
    codes = [ErrorCode.INVALID, ErrorCode.REQUIRED, ErrorCode.INVALID]
    original = validation_response([FieldError(code) for code in codes])
    body = through(RequestFactory().get("/admin/x", **PAGE), original).content.decode()
    assert _notice(body) == (
        "<ul><li>Check this value.</li><li>Enter a value.</li></ul>"
    )


def _with_menu(monkeypatch, request, response):
    """The error page drawn beside a menu, which is a fixture's: the real one
    reads the database."""

    def draw(name, values, request=None):
        """The template with the fixture's menu in place of the request's."""
        return render_to_string(name, values | {"admin_chrome": chrome()})

    with monkeypatch.context() as patch:
        patch.setattr(error_pages, "render_to_string", draw)
        return error_pages.error_page(request, response).content.decode()


def test_a_greyed_page_names_what_is_in_the_way_and_the_way_forward(monkeypatch):
    """Not available: the menu's own reason, never a guessed state, with the
    entry that changes it as the one secondary (#3417, #1128)."""
    from parishkit.stewardship.accounts import admin_navigation as navigation
    from parishkit.stewardship.web.refusals import (
        UserFacingUnavailable,
        unavailable_response,
    )

    greyed = navigation.Greyed(
        "Share options",
        navigation.FINANCIAL_MISSING,
        ("Campaign settings", "/admin/campaign/settings/"),
    )
    request = RequestFactory().get(
        "/admin/campaign/share",
        HTTP_REFERER="http://testserver/admin/integrations",
        **PAGE,
    )
    refused = unavailable_response(greyed.refusal())
    body = _with_menu(monkeypatch, request, refused)
    assert _notice(body) == f"<p>{navigation.FINANCIAL_MISSING}.</p>"
    fix = ("/admin/campaign/settings/", "Go to Campaign settings")
    assert ways(body) == [BACK, ("secondary", *fix)]
    # Without the menu Home takes a place, and the fix is the next step.
    body = through(request, unavailable_response(greyed.refusal())).content.decode()
    assert ways(body) == [("primary", *fix), HOME_TOO]
    # Opened from the page that fixes it: the button there keeps its name.
    for query in ("", "?tab=2"):
        request = RequestFactory().get(
            "/admin/campaign/share", HTTP_REFERER=SITE + fix[0] + query, **PAGE
        )
        named = ("primary", fix[0] + query, fix[1])
        body = _with_menu(monkeypatch, request, unavailable_response(greyed.refusal()))
        assert ways(body) == [named]
        body = through(request, unavailable_response(greyed.refusal()))
        assert ways(body.content.decode()) == [named, HOME_TOO]
    # A refusal with no fix of its own: its reason, and no state added.
    plain = unavailable_response(UserFacingUnavailable("Mail is paused."))
    body = through(request, plain).content.decode()
    assert _notice(body) == "<p>Mail is paused.</p>"
    assert "<p>Choose another page from the menu.</p>" in body
    assert "state or the mode" not in body


@pytest.mark.parametrize(
    "role,name",
    [
        ("administrator", "Home"),
        ("staff", "My review work"),
        ("ministry_leader", "My review work"),
    ],
)
def test_home_is_named_as_the_reader_knows_it(recheck, role, name):
    """The way to /admin/ has the name the reader's menu gives it (#2405)."""
    recheck.result = _principal(role)
    request = _admitted(RequestFactory().get("/admin/users", **PAGE))
    body = through(request, error_response(PermissionError("x"))).content.decode()
    assert ways(body) == [("primary", "/admin/", f"Go to {name}")]


@pytest.mark.parametrize(
    "kind,line",
    [
        ("maintenance", "The portal opens again when the restore finishes."),
        ("setup", "The parish must complete setup before this portal is available."),
    ],
)
def test_the_signed_in_portal_unavailable_page(kind, line):
    """One line and a secondary Sign out; no sign-in link, since the gate
    draws this page only for someone signed in (#3417)."""
    from parishkit.stewardship.accounts.access_gate import status_page

    request = RequestFactory().get("/admin/users", **PAGE)
    response = status_page(request, kind=kind, admin=True)
    body = response.content.decode()
    assert response.status_code == 503
    assert _notice(body) == f"<p>{line}</p>"
    content = body[body.index('<div class="error-page">') :]
    content = content[: content.index("page-foot")]
    assert "<a " not in content and "btn-primary" not in content
    button = re.findall(r"<button([^>]*)>([^<]*)</button>", content)
    assert [words for _, words in button] == ["Sign out"]
    assert "button-secondary" in button[0][0]
    assert 'action="/admin/logout"' in content


def test_a_family_during_a_restore_review_is_promised_nothing():
    """Plain words, and not that submitted answers are safe: those sent after
    the backup may be missing (#4293)."""
    from parishkit.stewardship.accounts.access_gate import status_page

    response = status_page(RequestFactory().get("/", **PAGE), kind="maintenance")
    body = response.content.decode()
    assert response.status_code == 503
    # Not "today": a review can last until the next day.
    assert (
        "<p>The parish is working on this site. Please try again later.</p>"
    ) in body
    assert "maintenance" not in body and "safe" not in body


def test_an_administrators_post_during_a_review_is_told_where_to_go():
    """The gate still refuses it with a 503, but says the Restore review comes
    first and links to it (#3961); Staff, Ministry leaders and Families keep
    their page, and a read still redirects."""
    from parishkit.stewardship.accounts.access_gate import AccessGateMiddleware

    gate = AccessGateMiddleware(lambda _request: None)

    def answer(role, method="post", path="/admin/critical-events/acknowledge"):
        """The gate's answer for ``role`` during a review."""
        request = getattr(RequestFactory(), method)(path, **PAGE)
        return gate._unavailable(request, "maintenance", True, _principal(role))

    refused = answer("administrator")
    body = refused.content.decode()
    assert refused.status_code == 503 and refused["Retry-After"] == "5"
    assert "The Restore review comes first</h1>" in body
    assert _notice(body) == (
        "<p>Nothing was changed. The site stays closed until you finish the "
        "Restore review and release the site.</p>"
    )
    assert "restore finishes" not in body
    content = body[body.index('<div class="error-page">') : body.index("page-foot")]
    assert re.findall(r'<a [^>]*href="([^"]*)"', content) == ["/admin/maintenance"]
    assert "Go to Restore review" in content and "Sign out" in content
    # A script's in-place post gets the same refusal, never an admission.
    assert answer("administrator", path="/admin/users/").status_code == 503
    assert answer("administrator", "get")["Location"] == "/admin/maintenance"
    for role in ("staff", "ministry_leader"):
        for method in ("get", "post"):
            body = answer(role, method).content.decode()
            assert "The site is being restored</h1>" in body
            assert "The portal opens again when the restore finishes." in body
            assert "/admin/maintenance" not in body


def test_lookup_errors_render_not_found_pages():
    """Admin LookupError keeps its 404 JSON and becomes a readable 404 page."""
    response = error_response(LookupError("private"))
    assert response.status_code == 404
    assert json.loads(response.content)["errors"][0]["code"] == "unavailable"
    page = through(RequestFactory().get("/admin/x", **PAGE), response)
    body = page.content.decode()
    assert page.status_code == 404 and "<h1>Page unavailable</h1>" in body
    # Its words agree: not found, never an outage to retry.
    assert _notice(body) == "<p>This item was not found.</p>"
    assert "This item may have been removed, or the link may be incomplete." in body
    assert "temporarily unavailable" not in body and "Retry" not in body
    # A refusal's own sentence still shows instead.
    own = error_response(UserFacingMissing("Finish the earlier step."))
    body = through(RequestFactory().get("/admin/x", **PAGE), own).content.decode()
    assert _notice(body) == "<p>Finish the earlier step.</p>"


def test_family_pages_link_only_to_the_family_sign_in():
    """Outside /admin/ no Admin link or sign-in is offered: a Family page's
    one way on is the Family sign-in page (#3083)."""
    request = RequestFactory().get("/family/section", **PAGE)
    response = error_response(PermissionError())
    body = through(request, response).content.decode()
    assert "/admin/" not in body
    assert re.findall(r'<a [^>]*href="([^"]*)"', _main(body)) == ["/"]


@pytest.mark.parametrize(
    "kind,status",
    [
        ("UserFacingError", 400),
        ("UserFacingStale", 409),
        ("UserFacingMissing", 404),
        ("UserFacingDenied", 403),
    ],
)
def test_user_facing_refusals_explain_and_link_the_fix(kind, status):
    """A reviewed refusal keeps its status and shows its message, fix and link."""
    from parishkit.stewardship.web import refusals

    error = getattr(refusals, kind)(
        "The template is in use.",
        fix="Change the schedule first.",
        link="/admin/setup/schedules",
        link_label="Go to Mail schedules",
    )
    response = error_response(error)
    assert response.status_code == status
    assert json.loads(response.content)["refusal"] == {
        "message": "The template is in use.",
        "fix": "Change the schedule first.",
        "link": {"url": "/admin/setup/schedules", "label": "Go to Mail schedules"},
    }
    page = through(RequestFactory().post("/admin/setup/content", **PAGE), response)
    body = page.content.decode()
    assert page.status_code == status and page.stewardship_safe_error
    assert "The template is in use." in body and "Change the schedule first." in body
    # Its fix link is the one secondary, after the primary way on (#3417).
    primary = (
        ("primary", "/admin/login", "Sign in again")
        if kind == "UserFacingDenied"
        else ("primary", "/admin/", "Go to Home")
    )
    assert ways(body) == [
        primary,
        ("secondary", "/admin/setup/schedules", "Go to Mail schedules"),
    ]
    # The closed generic message is replaced, not repeated.
    assert "Check this value." not in body


def test_a_refusal_title_replaces_the_status_heading():
    """A refused page load whose status does not describe it (a 409 for the
    deployment's state, not an out-of-date form) is headed by its own title;
    scripts see no title."""
    from parishkit.stewardship.web.refusals import UserFacingStale

    titled = UserFacingStale("The campaign exists.", title="Creation is unavailable")
    response = error_response(titled)
    assert "title" not in json.loads(response.content)["refusal"]
    body = through(RequestFactory().get("/admin/x", **PAGE), response).content
    assert b"<h1>Creation is unavailable</h1>" in body
    assert b"<h1>This information changed</h1>" not in body
    plain = through(
        RequestFactory().get("/admin/x", **PAGE),
        error_response(UserFacingStale("The campaign exists.")),
    ).content
    assert b"<h1>This information changed</h1>" in plain


def test_plain_errors_keep_the_closed_generic_text():
    """An ordinary ValueError never exposes its text and has no refusal field."""
    response = error_response(ValueError("secret detail"))
    assert "refusal" not in json.loads(response.content)
    body = through(RequestFactory().get("/admin/x", **PAGE), response).content
    assert b"secret detail" not in body and b"Check this value." in body


def test_standard_refusals_and_link_validation():
    """Stale and unexpected-field refusals are static; links must be same-origin."""
    from parishkit.stewardship.web.refusals import (
        UserFacingError,
        stale_page,
        unexpected_fields,
    )

    stale = error_response(stale_page())
    assert stale.status_code == 409
    assert "another tab" in json.loads(stale.content)["refusal"]["message"]
    invalid = json.loads(error_response(unexpected_fields()).content)
    assert invalid["refusal"]["fix"] == "Reload the page, then try again."
    assert invalid["refusal"]["link"] is None
    for link, label in (
        ("https://example.org/", "Elsewhere"),
        ("//example.org/", "Elsewhere"),
        ("/admin/setup", None),
        (None, "Label"),
    ):
        with pytest.raises(TypeError):
            UserFacingError("Message", link=link, link_label=label)


def test_unexpected_fields_say_the_page_is_out_of_date():
    """A form posted with fields it does not have (#1401): the page says what
    happened and to reload, not "Check your entries" as if a value were
    wrong; the refusal itself (400, code ``invalid``) is unchanged."""
    from parishkit.stewardship.web.refusals import unexpected_fields

    response = error_response(unexpected_fields())
    assert response.status_code == 400
    data = json.loads(response.content)
    assert [error["code"] for error in data["errors"]] == ["invalid"]
    assert data["refusal"]["message"] == (
        "Nothing was done: this page sent something the server did not "
        "expect, which usually means the page changed after you opened it."
    )
    # A dialog or in-place region, still on the page, is told to reload.
    assert data["refusal"]["fix"] == "Reload the page, then try again."
    # The full page answering the POST is told to open the page again, by
    # its link: Reload there would send the same refused form again.
    request = RequestFactory().post(
        "/admin/setup/branding",
        HTTP_REFERER="http://testserver/admin/setup/branding",
        **PAGE,
    )
    page = through(request, response)
    body = page.content.decode()
    assert page.status_code == 400 and page.stewardship_safe_error
    assert "<h1>This page is out of date</h1>" in body
    assert "the page changed after you opened it" in body
    assert "Open the page again, then try again." in body
    assert ways(body) == [
        ("primary", "/admin/setup/branding", "Return to the previous page"),
        HOME_TOO,
    ]
    for generic in (
        "Reload the page",
        "Check your entries",
        "Check this value.",
        "correct the entries",
        "unexpected data",
    ):
        assert generic not in body


def test_refusal_text_picks_the_fix_for_where_it_shows():
    """Pages and regions with their own fixed text show a refusal's text
    instead (#1401): a region the in-place fix, a full page the page fix;
    any other error has none, so its closed text stays."""
    from parishkit.stewardship.web.refusals import (
        refusal_text,
        stale_page,
        unexpected_fields,
    )

    message = (
        "Nothing was done: this page sent something the server did not "
        "expect, which usually means the page changed after you opened it."
    )
    assert refusal_text(unexpected_fields()) == (
        message + " Reload the page, then try again."
    )
    assert refusal_text(unexpected_fields(), page=True) == (
        message + " Open the page again, then try again."
    )
    # Without a page fix, a full page shows the ordinary fix.
    assert refusal_text(stale_page(), page=True).endswith(
        "then make your change again."
    )
    assert refusal_text(ValueError("secret detail")) is None


@pytest.mark.parametrize(
    "template,region,extra",
    [
        ("stewardship/components/restore-review-outcome.html", "step", {}),
        # Take a backup now and both debug switches refuse in the review
        # dialog (#1356), so their refusals are drawn by its fragments.
        ("stewardship/system-health-backup-review.html", "backup_now", {}),
        ("stewardship/system-health-accept.html", "accept", {}),
        ("stewardship/system-health-debug-off-review.html", "debug_off", {}),
        (
            "stewardship/system-health-debug-allow-review.html",
            "debug_off",
            {"allow": True},
        ),
    ],
)
def test_in_place_regions_show_a_stale_forms_refusal(template, region, extra):
    """A region's "invalid" answer shows a stale form's refusal text when
    there is one, and its own closed text otherwise (#1401)."""
    from django.template.loader import render_to_string

    from parishkit.stewardship.web.refusals import refusal_text, unexpected_fields

    text = refusal_text(unexpected_fields())

    def render(answer):
        """The region's markup for one refused answer."""
        return render_to_string(template, {region: answer | extra})

    stale = render({"refused": "invalid", "refusal_text": text})
    assert "the page changed after you opened it" in stale
    assert "Reload the page, then try again." in stale
    assert "could not be read" not in stale
    plain = render({"refused": "invalid", "refusal_text": None})
    assert "could not be read" in plain
    assert "the page changed after you opened it" not in plain


# Untyped 404s on portal addresses (#927): an unknown address or Http404.
JSON = {"HTTP_ACCEPT": "application/json", "HTTP_SEC_FETCH_MODE": "cors"}
SECRET = "/admin/no-such-page-private?token=private-query"
# The Admin base's JavaScript gate (#565), which only an Admin page loads.
GATE = '<script src="/static/stewardship/admin-gate-v1.js"></script>'


def _assert_no_page(response, *, admin=True):
    """The styled not-found page: 404, closed text, nothing from the address."""
    body = response.content.decode()
    assert response.status_code == 404
    assert response["Content-Type"].startswith("text/html")
    assert response["Cache-Control"] == "no-store"
    assert "<h1>Page not found</h1>" in body
    assert "There is no page at this address." in body
    assert (
        "Check the address, or use a button below to continue."
        if admin
        else "Check the address, or go to the sign-in page and use your Family code."
    ) in body
    assert "private" not in body
    assert "Check this value." not in body
    # The JavaScript-gated Admin base, converted since #3076.
    assert (GATE in body) is admin
    return body


@pytest.mark.parametrize("debug", [False, True])
def test_unknown_admin_address_shows_the_styled_page(client, debug):
    """No URL pattern matches: a person sees the Admin page, never plain text.

    Under DEBUG Django skips handler404 and builds its own trace page; the
    middleware replaces both, so the path and query are never echoed.
    """
    with override_settings(DEBUG=debug):
        response = client.get(SECRET, **PAGE)
    body = _assert_no_page(response)
    # One way on, as the next step says ("a button below", #3417).
    assert ways(body) == [HOME]
    # Signed out: the minimal Admin layout, with no menu.
    assert 'id="sidebar"' not in body
    # The outer security envelope still applies.
    assert response["X-Frame-Options"] == "DENY"


def test_unknown_admin_address_answers_scripts_with_typed_json(client):
    """A script gets the closed JSON refusal instead of plain text."""
    response = client.get(SECRET, **JSON)
    assert response.status_code == 404
    assert response["Content-Type"] == "application/json"
    assert "Accept" in response["Vary"]
    body = json.loads(response.content)
    assert body["errors"][0]["code"] == "invalid"
    assert body["refusal"]["message"] == "There is no page at this address."
    assert "private" not in response.content.decode()


def test_raised_http404_becomes_the_styled_page():
    """A view's Http404 (Django's own 404 response) is styled too."""
    from django.http import HttpResponseNotFound

    request = RequestFactory().get("/admin/reports/lists/x/", **PAGE)
    _assert_no_page(through(request, HttpResponseNotFound(b"Not Found")))


def test_typed_not_found_keeps_its_own_title():
    """A view's typed 404 already says something specific; it is not replaced."""
    request = RequestFactory().get("/admin/x", **PAGE)
    response = through(request, error_response(LookupError("private")))
    body = response.content.decode()
    assert "Page unavailable" in body and "Page not found" not in body


@pytest.mark.parametrize(
    "path",
    [
        "/static/stewardship/missing-v1.css",
        "/branding/missing.png",
        "/files/",
        "/health/missing",
        "/metrics",
        "/status/",
    ],
)
def test_non_portal_not_found_stays_plain(client, path):
    """Assets, files and probes keep the plain normalized 404."""
    response = client.get(path, **PAGE)
    assert response.status_code == 404
    assert response.content == b"Not Found\n"


# What a person meets by hand or by a broken link, and what scanners ask for.
STRAY = ["/family", "/access", "/access/", "/index.html", "/ABCDEFGH", "/private.php"]


@pytest.fixture
def no_reads(monkeypatch):
    """Fail whatever would read the parish, the limits or a session; the test
    settings refuse the database itself."""
    from django.contrib.sessions.backends.db import SessionStore

    from parishkit.stewardship.accounts import authentication, branding_context

    def fail(*args, **kwargs):
        """Nothing may be read for a stray address."""
        raise AssertionError("a stray address was looked into")

    for name in ("display_parish", "parish_branding", "request_palette"):
        monkeypatch.setattr(branding_context, name, fail)
    monkeypatch.setattr(SessionStore, "load", fail)
    # Every address under /access/ passes the links' own limit first.
    limiter = SimpleNamespace(bucket=lambda kind, source: 0)
    monkeypatch.setattr(
        authentication, "runtime", lambda: SimpleNamespace(limiter=limiter)
    )


@pytest.mark.usefixtures("no_reads")
@pytest.mark.parametrize("path", STRAY)
def test_a_persons_stray_address_is_the_family_card_and_reads_nothing(client, path):
    """#4293: "/family" without its slash, and a link cut short. The same
    page for every address, no redirect, and no look at a session cookie."""
    client.cookies["pk_family"] = "x" * 32
    response = client.get(path + "?code=private", **PAGE)
    body = _assert_no_page(response, admin=False)
    assert FAMILY_CARD in body and SIGN_IN_BUTTON in body
    assert "Parish campaign" in body and "/admin/" not in body
    assert not response.cookies and response["X-Frame-Options"] == "DENY"
    assert response.content == client.get("/another", **PAGE).content


@pytest.mark.usefixtures("no_reads")
@pytest.mark.parametrize("headers", [PAGE, JSON, {}])
def test_the_portals_address_without_its_slash_opens_home(client, headers):
    """#4330: "/admin", typed by hand, redirects to Home through the whole
    middleware, signed out or with cookies, and reads nothing."""
    client.cookies["pk_family"] = client.cookies["pk_admin"] = "x" * 32
    for method in (client.get, client.head):
        response = method("/admin", **headers)
        assert response.status_code == 301
        assert response["Location"] == "/admin/"
        assert not response.cookies and response["Cache-Control"] == "no-store"
    assert client.get("/admin?a=1", **headers)["Location"] == "/admin/?a=1"


@pytest.mark.usefixtures("no_reads")
@pytest.mark.parametrize("path", STRAY)
@pytest.mark.parametrize("headers", [JSON, SCRIPT, {}, {"HTTP_ACCEPT": "*/*"}])
def test_a_scripts_stray_address_keeps_the_plain_answer(client, path, headers):
    """No JSON either: only the portals' own addresses have that."""
    response = client.get(path, **headers)
    assert response.status_code == 404 and response.content == b"Not Found\n"


@pytest.mark.usefixtures("no_reads")
@pytest.mark.parametrize(
    "path", ["/robots.txt", "/favicon.ico", "/.well-known/security.txt"]
)
def test_a_tools_well_known_address_keeps_the_plain_answer(client, path):
    """As a crawler or a browser's icon request asks for it."""
    for headers in ({"HTTP_ACCEPT": "*/*"}, {"HTTP_ACCEPT": "image/png,image/*"}):
        response = client.get(path, **headers)
        assert response.status_code == 404 and response.content == b"Not Found\n"


@pytest.mark.usefixtures("no_reads")
def test_a_stray_address_whose_card_fails_stays_a_plain_404(
    client, monkeypatch, caplog
):
    """A fault in the card must not turn every scanner's request into a server
    error (#4293). One WARNING names the failure's type alone."""
    from parishkit.logging import STRUCTURED_EXTRA_FIELD
    from parishkit.stewardship.observability import Event

    def fail(*args, **kwargs):
        """Fail to draw."""
        raise RuntimeError("private detail")

    monkeypatch.setattr(error_pages, "render_to_string", fail)
    with caplog.at_level("WARNING"):
        response = client.get("/nothing-here", **PAGE)
    assert response.status_code == 404 and response.content == b"Not Found\n"
    assert not [r for r in caplog.records if r.levelname == "ERROR"]
    (line,) = [
        getattr(r, STRUCTURED_EXTRA_FIELD)
        for r in caplog.records
        if r.msg is Event.REPORT_SHAPING_FAILED
    ]
    assert line["shaping"] == "not_found_page"
    assert "private detail" not in str(line)


@pytest.mark.usefixtures("no_reads")
def test_a_local_stray_address_carries_the_local_banner(client):
    """Read from the process's own settings alone."""
    with override_settings(STEWARDSHIP_DEPLOYMENT_PROFILE=DeploymentProfile.LOCAL):
        body = client.get("/nothing-here", **PAGE).content.decode()
    assert "This is the local laptop environment" in body


def test_chrome_check_is_read_only_and_needs_a_session(monkeypatch):
    """Only a request with a session cookie is checked, read-only, for chrome.

    A failure of that check leaves the minimal layout, never another error.
    """
    from types import SimpleNamespace

    from django.http import HttpResponseNotFound

    from parishkit.stewardship.accounts import authentication, sessions
    from parishkit.stewardship.accounts.limiting import LimiterUnavailable
    from parishkit.stewardship.web import error_pages

    calls = []
    restored = []
    monkeypatch.setattr(error_pages, "_restore_review", lambda: bool(restored))

    def check(request, *, store, read_only=False):
        """Record the call, then fail like an outage would."""
        calls.append((store, read_only))
        raise LimiterUnavailable("outage")

    monkeypatch.setattr(sessions, "authenticated_admin", check)
    monkeypatch.setattr(
        authentication, "runtime", lambda: SimpleNamespace(store="store")
    )
    signed_out = RequestFactory().get("/admin/missing", **PAGE)
    signed_out.session = SimpleNamespace(session_key=None)
    _assert_no_page(through(signed_out, HttpResponseNotFound()))
    assert calls == []
    signed_in = RequestFactory().get("/admin/missing", **PAGE)
    signed_in.session = SimpleNamespace(session_key="key")
    _assert_no_page(through(signed_in, HttpResponseNotFound()))
    assert calls == [("store", True)]
    # During a restore review the gate closes every real page, so the
    # not-found page skips the check and keeps the menu-less layout.
    restored.append(True)
    under_review = RequestFactory().get("/admin/missing", **PAGE)
    under_review.session = SimpleNamespace(session_key="key")
    _assert_no_page(through(under_review, HttpResponseNotFound()))
    assert calls == [("store", True)]


def test_unknown_family_address_shows_the_family_page(client):
    """A Family address gets the Family card (#3083), its one way on the
    sign-in page."""
    response = client.get("/family/no-such-page-private?code=private", **PAGE)
    body = _assert_no_page(response, admin=False)
    assert FAMILY_CARD in body and SIGN_IN_BUTTON in body
    assert "/admin/" not in body
    script = client.get("/family/no-such-page-private", **JSON)
    assert script.status_code == 404
    assert json.loads(script.content)["refusal"]["message"] == (
        "There is no page at this address."
    )


def _role_refusal():
    """The 403 a current Staff session gets for an Administrator page."""
    from parishkit.stewardship.accounts.policy import Capability
    from parishkit.stewardship.accounts.role_refusal import response, role_denied

    return response(role_denied(Capability.SYSTEM_LOGS))


def test_a_role_refusal_page_offers_home_and_no_sign_in():
    """The page says the role is the reason; signing in again cannot help."""
    request = RequestFactory().get("/admin/system/logs", **PAGE)
    response = through(request, _role_refusal())
    body = response.content.decode()
    assert response.status_code == 403
    assert "<h1>Access unavailable</h1>" in body
    assert "This page is for Administrators. Your access doesn&#x27;t include it." in (
        body
    )
    assert "Choose a page from the menu" in body
    assert "Your session may have ended" not in body
    # One way on: Home, never Sign in again, and the refusal's own link to
    # Home is that step, not a second control (#3417).
    assert ways(body) == [HOME]


def test_a_role_refusal_reaches_scripts_as_the_same_closed_json():
    """In-place regions and scripts get the same refusal and closed code."""
    request = RequestFactory().get(
        "/admin/system/logs",
        HTTP_ACCEPT="application/json",
        HTTP_SEC_FETCH_MODE="cors",
    )
    response = through(request, _role_refusal())
    data = json.loads(response.content)
    assert response.status_code == 403
    assert data["errors"][0]["code"] == "denied"
    assert data["refusal"] == {
        "message": "This page is for Administrators. Your access doesn't include it.",
        "fix": (
            "Choose a page from the menu, or ask a parish Administrator if you "
            "need this one."
        ),
        "link": {"url": "/admin/", "label": "Go to Home"},
    }


def test_only_the_ended_sign_in_is_marked_so_for_scripts():
    """The mark a dialog keeps its button by (#4460, ui-v1.js): the refusal of
    a missing session has it, a role's refusal does not."""
    from parishkit.stewardship.accounts.role_refusal import signed_out_response

    ended = json.loads(signed_out_response().content)["refusal"]
    assert ended["signed_out"] is True and "again" not in ended
    assert "signed_out" not in json.loads(_role_refusal().content)["refusal"]


def test_a_denial_linking_home_still_offers_sign_in_unless_it_says_not():
    """Sign in again is dropped by ``Refusal.sign_in``, not by the link (#1924)."""
    from parishkit.stewardship.accounts.role_refusal import response
    from parishkit.stewardship.web.refusals import UserFacingDenied

    error = UserFacingDenied(
        "This action is unavailable.", link="/admin/", link_label="Go to Home"
    )
    request = RequestFactory().get("/admin/system/logs", **PAGE)
    body = through(request, response(error)).content.decode()
    # Signing in is the step; Home, once, the way back (#3417).
    assert ways(body) == [
        ("primary", "/admin/login", "Sign in again"),
        ("secondary", "/admin/", "Go to Home"),
    ]


def _principal(role="administrator"):
    """A current principal of ``role``, as a view's admission finds one."""
    from uuid import uuid4

    from parishkit.stewardship.accounts.policy import Principal

    return Principal(identity=uuid4(), roles=frozenset({role}))


def _admitted(request):
    """Mark ``request`` as the view's admission does (``AdminCaller.admitted``).

    A real ``Principal`` with a session cookie, but no ``portal_session``, so
    the Admin chrome stays empty and needs no database.
    """
    from types import SimpleNamespace

    request.principal = _principal()
    request.session = SimpleNamespace(session_key="key")
    return request


@pytest.fixture
def recheck(monkeypatch):
    """Stub the redraw's read-only session check; returns its call log.

    Set ``recheck.result`` to what ``authenticated_admin`` answers: a current
    principal (the default), None for a session that ended after its
    admission, or an exception to raise.
    """
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import authentication, sessions

    log = SimpleNamespace(calls=[], result=_principal())

    def check(request, *, store, read_only=False):
        """Record the call, then answer as ``log.result`` says."""
        log.calls.append((store, read_only))
        if isinstance(log.result, Exception):
            raise log.result
        return log.result

    monkeypatch.setattr(error_pages, "_restore_review", lambda: False)
    monkeypatch.setattr(sessions, "authenticated_admin", check)
    monkeypatch.setattr(
        authentication, "runtime", lambda: SimpleNamespace(store="store")
    )
    return log


def _assert_signed_in_denial(response, message="Your access doesn&#x27;t include"):
    """A 403 that says why, links home and never asks to sign in (#2165)."""
    body = response.content.decode()
    assert response.status_code == 403
    assert "<h1>Access unavailable</h1>" in body
    assert message in body
    assert "Choose a page from the menu" in body
    for text in (
        "Your session may have ended",
        "Access is unavailable. Sign in again.",
        "Sign-in is unavailable",
        "Try signing in again",
    ):
        assert text not in body
    # One way on, Home; never Sign in again (#3417).
    assert ways(body) == [HOME]
    assert "Accept" in response["Vary"]


@pytest.mark.parametrize("method", ["get", "post"])
def test_a_signed_in_denial_offers_home_and_no_sign_in(method, recheck):
    """A signed-in reader's generic denial drops the sign-in hint (#2165)."""
    request = _admitted(getattr(RequestFactory(), method)("/admin/users", **PAGE))
    _assert_signed_in_denial(
        through(request, error_response(PermissionError("private")))
    )


def test_a_signed_in_refusal_keeps_its_own_sentence_without_sign_in(recheck):
    """A reviewed sentence (#939) still shows, with no Sign in again (#2165)."""
    from parishkit.stewardship.accounts.role_refusal import response
    from parishkit.stewardship.web.refusals import UserFacingDenied

    error = UserFacingDenied("You don't lead any Ministry.")
    request = _admitted(RequestFactory().get("/admin/reports/ministries", **PAGE))
    _assert_signed_in_denial(
        through(request, response(error)), "You don&#x27;t lead any Ministry."
    )


def _report_denial():
    """What a report view's plain ``PermissionError`` answers (``denial()``)."""
    from parishkit.stewardship.accounts.authentication import denial

    try:
        raise PermissionError("private")
    except PermissionError:
        return denial()


def test_a_signed_in_report_denial_is_drawn_without_sign_in(recheck):
    """``denial()``'s sign-in text becomes the signed-in page (#2165).

    The page is drawn from the fresh read-only check's principal, not the
    one the view admitted earlier in the request.
    """
    request = _admitted(RequestFactory().get("/admin/reports/directory", **PAGE))
    _assert_signed_in_denial(through(request, _report_denial()))
    assert recheck.calls == [("store", True)]
    assert request.principal is recheck.result


def _assert_sign_in_denial(response):
    """``denial()``'s original generic page, with its sign-in wording."""
    body = response.content.decode()
    assert response.status_code == 403
    assert "Sign-in is unavailable. Please try again." in body
    assert 'href="/admin/login">Try signing in again</a>' in body
    assert "Your access doesn&#x27;t include" not in body
    assert "Accept" in response["Vary"]


@pytest.mark.parametrize("headers", [PAGE, SCRIPT], ids=["page", "script"])
def test_a_report_denial_keeps_sign_in_for_signed_out_readers(recheck, headers):
    """Without an admitted session the response is unchanged, with no query."""
    request = RequestFactory().get("/admin/reports/directory", **headers)
    _assert_sign_in_denial(through(request, _report_denial()))
    assert recheck.calls == []


@pytest.mark.parametrize(
    "answer",
    [None, PermissionError("refused"), DatabaseError("outage")],
    ids=["ended", "refused", "outage"],
)
def test_a_session_ended_after_admission_keeps_the_sign_in_page(recheck, answer):
    """A later recheck refused the admitted session: no signed-in redraw.

    The view admitted a real principal, then (say) Admin home's or a
    report's recheck found the session revoked, disabled or changed in role
    and called ``denial()``. The admitted principal is still on the request,
    but the fresh read-only check refuses it, so the page keeps its sign-in
    wording and draws no chrome from the old roles (#2165).
    """
    recheck.result = answer
    request = _admitted(RequestFactory().get("/admin/reports/directory", **PAGE))
    admitted = request.principal
    _assert_sign_in_denial(through(request, _report_denial()))
    assert recheck.calls == [("store", True)]
    # Nothing later in the request draws from the old roles (#2172).
    assert admitted is not None
    assert not hasattr(request, "principal")


def _other_denials():
    """``denial()`` answers that carry their own wording, not the generic text."""
    from parishkit.stewardship.accounts.authentication import denial

    return {
        "rate_limited": denial(status=429),
        "outage": denial(status=503),
        "sign_in": denial(sign_in=True),
        "family": denial(admin=False),
    }


@pytest.mark.parametrize("kind", ["rate_limited", "outage", "sign_in", "family"])
def test_only_the_generic_admin_denial_is_redrawn(recheck, kind):
    """A 429, a 503, a sign-in refusal and a Family denial keep their page.

    None is marked ``GENERIC_DENIAL``, so even a signed-in page load gets
    the original response and no session recheck runs (#2165).
    """
    response = _other_denials()[kind]
    body = response.content.decode()
    assert not getattr(response, error_pages.GENERIC_DENIAL, False)
    path = "/" if kind == "family" else "/admin/reports/directory"
    request = _admitted(RequestFactory().get(path, **PAGE))
    drawn = through(request, response)
    assert drawn.status_code == response.status_code
    assert "Your access doesn&#x27;t include" not in drawn.content.decode()
    assert drawn.content.decode() == body
    assert recheck.calls == []


# The signed-in wording a script or in-place region receives (#2172).
SIGNED_IN_REFUSAL = {
    "message": "Your access doesn't include this page.",
    "fix": (
        "Choose a page from the menu, or ask a parish Administrator if you "
        "need this one."
    ),
    "link": None,
}


def _ended_answers():
    """What a fresh read-only check answers for a session no longer live."""
    from uuid import uuid4

    from parishkit.stewardship.accounts.policy import Principal

    return {
        "ended": None,
        "refused": PermissionError("refused"),
        "outage": DatabaseError("outage"),
        "no_role": Principal(identity=uuid4(), roles=frozenset()),
    }


ENDED = ["ended", "refused", "outage", "no_role"]


def test_a_signed_in_scripts_denial_carries_the_signed_in_wording(recheck):
    """An in-place region's plain denied JSON says what the page says."""
    request = _admitted(RequestFactory().post("/admin/users", **SCRIPT))
    plain = error_response(PermissionError("private"))
    plain.set_cookie("probe", "kept")
    response = through(request, plain)
    data = json.loads(response.content)
    assert response.status_code == 403
    assert response["Content-Type"] == "application/json"
    assert response.cookies["probe"].value == "kept"
    assert data["errors"] == [
        {
            "code": "denied",
            "field_id": None,
            "message": "Your access doesn't include this page.",
        }
    ]
    assert data["refusal"] == SIGNED_IN_REFUSAL
    assert "Sign in" not in response.content.decode()
    assert recheck.calls == [("store", True)]
    assert request.principal is recheck.result


@pytest.mark.parametrize(
    "role,name", [("administrator", "Home"), ("staff", "My review work")]
)
def test_a_signed_in_scripts_own_refusal_keeps_its_sentence(recheck, role, name):
    """A reviewed refusal keeps its own sentence; only the closed text changes,
    and its link to Home has the name the reader's menu gives it (#3417)."""
    recheck.result = _principal(role)
    request = _admitted(RequestFactory().get("/admin/system/logs", **SCRIPT))
    data = json.loads(through(request, _role_refusal()).content)
    assert data["refusal"]["message"] == (
        "This page is for Administrators. Your access doesn't include it."
    )
    assert data["refusal"]["link"] == {"url": "/admin/", "label": f"Go to {name}"}
    assert data["errors"][0]["message"] == "Your access doesn't include this page."


def _assert_sign_in_json(response):
    """The closed denied JSON as it was: sign-in text and no added refusal."""
    data = json.loads(response.content)
    assert response.status_code == 403
    assert data["errors"][0]["message"] == "Access is unavailable. Sign in again."
    assert "refusal" not in data


def test_a_script_refused_before_admission_keeps_the_sign_in_wording(recheck):
    """No admitted session: the JSON is unchanged, with no session query."""
    request = RequestFactory().post("/admin/users", **SCRIPT)
    _assert_sign_in_json(through(request, error_response(PermissionError("x"))))
    assert recheck.calls == []


def test_a_scripts_signed_out_refusal_is_unchanged(recheck):
    """An ended-session refusal keeps its own sign-in refusal (#2058)."""
    from parishkit.stewardship.accounts.role_refusal import signed_out_response

    request = _admitted(RequestFactory().post("/admin/users", **SCRIPT))
    data = json.loads(through(request, signed_out_response()).content)
    assert data["refusal"]["link"] == {"url": "/admin/login", "label": "Sign in"}
    assert data["errors"][0]["message"] == "Access is unavailable. Sign in again."
    assert recheck.calls == []


@pytest.mark.parametrize("answer", ENDED)
def test_a_script_whose_session_ended_keeps_the_sign_in_wording(recheck, answer):
    """The view admitted a session that a later recheck refused (#2172)."""
    recheck.result = _ended_answers()[answer]
    request = _admitted(RequestFactory().post("/admin/users", **SCRIPT))
    _assert_sign_in_json(through(request, error_response(PermissionError("x"))))
    assert recheck.calls == [("store", True)]
    assert not hasattr(request, "principal")


def test_a_signed_in_scripts_report_denial_becomes_the_typed_json(recheck):
    """``denial()``'s sign-in page reaches an in-place region as typed JSON.

    The region would otherwise show that page whole, with its sign-in text.
    """
    request = _admitted(RequestFactory().post("/admin/reports/directory", **SCRIPT))
    response = through(request, _report_denial())
    data = json.loads(response.content)
    assert response.status_code == 403
    assert data["errors"][0]["code"] == "denied"
    assert data["refusal"] == SIGNED_IN_REFUSAL
    assert "Accept" in response["Vary"]
    assert recheck.calls == [("store", True)]


@pytest.mark.parametrize("answer", ENDED)
def test_a_scripts_report_denial_keeps_its_page_once_the_session_ended(recheck, answer):
    """A session no longer live keeps ``denial()``'s sign-in page (#2172)."""
    recheck.result = _ended_answers()[answer]
    request = _admitted(RequestFactory().post("/admin/reports/directory", **SCRIPT))
    _assert_sign_in_denial(through(request, _report_denial()))
    assert not hasattr(request, "principal")


def test_a_typed_denial_page_is_drawn_from_the_fresh_principal(recheck):
    """A view's own typed denial checks the session again before the menu."""
    request = _admitted(RequestFactory().get("/admin/users", **PAGE))
    _assert_signed_in_denial(through(request, error_response(PermissionError("x"))))
    assert recheck.calls == [("store", True)]
    assert request.principal is recheck.result


@pytest.mark.parametrize("answer", ENDED)
def test_a_typed_denial_page_whose_session_ended_keeps_sign_in(recheck, answer):
    """A session revoked mid-request sees the sign-in wording and no old menu.

    The view admitted a principal, then a later recheck refused the session
    and the view answered its own typed ``denied`` error. The fresh check
    refuses too, so the page says to sign in again and the admitted
    principal, whose roles would draw the menu, is dropped (#2172).
    """
    recheck.result = _ended_answers()[answer]
    request = _admitted(RequestFactory().get("/admin/users", **PAGE))
    # The admitted session too, which the chrome would draw from.
    request.portal_session = object()
    response = through(request, error_response(PermissionError("x")))
    body = response.content.decode()
    assert response.status_code == 403
    assert "Your session may have ended" in body
    assert ways(body) == [
        ("primary", "/admin/login", "Sign in again"),
        ("secondary", "/admin/", "Go to Home"),
    ]
    assert "Your access doesn&#x27;t include" not in body
    assert recheck.calls == [("store", True)]
    assert not hasattr(request, "principal")
    assert not hasattr(request, "portal_session")


# The failures the error page's no-menu fallback absorbs (#3382), by kind.
# "permission" is the pause banner's inventory, an OSError subclass. Each
# message is private: the page and the log name only the type.
CHROME_FAILURES = ["database", "permission", "file", "config", "limiter"]


def _chrome_failure(kind):
    """One failure of ``CHROME_FAILURES``, as the menu's reads raise it."""
    from parishkit.config import ConfigError
    from parishkit.stewardship.accounts.limiting import LimiterUnavailable

    return {
        "database": DatabaseError("private outage"),
        "permission": PermissionError("private refusal"),
        "file": OSError("private path"),
        "config": ConfigError("private setting"),
        "limiter": LimiterUnavailable("private limiter"),
    }[kind]


def _failing_chrome(monkeypatch, error):
    """Make the Admin chrome's first read raise ``error``; return its call log.

    ``portal_chrome`` reads the current configuration first, so a failure
    there stands for any of the menu's reads; the log shows the chrome ran.
    """
    from types import SimpleNamespace

    from parishkit.stewardship.accounts import admin_context

    calls = []

    class Rows:
        """``SystemConfiguration.objects`` whose read fails."""

        def select_related(self, *names):
            """Keep the chain going to ``first``."""
            return self

        def first(self):
            """Record the read, then fail as ``error``."""
            calls.append(type(error))
            raise error

    monkeypatch.setattr(
        admin_context, "SystemConfiguration", SimpleNamespace(objects=Rows())
    )
    return calls


def _chrome_request():
    """A signed-in Admin page load whose error page draws the menu."""
    request = _admitted(RequestFactory().get("/admin/users", **PAGE))
    request.portal_session = object()
    return request


@pytest.mark.parametrize("kind", CHROME_FAILURES)
@pytest.mark.parametrize(
    "code,status", [(ErrorCode.UNAVAILABLE, 503), (ErrorCode.STALE, 409)]
)
def test_a_failed_menu_still_draws_the_explained_page(
    monkeypatch, caplog, kind, code, status
):
    """The page is drawn again without the menu, as it was refused (#3382).

    It keeps the original status and Retry-After, its one notice at the
    status's level and no sidebar, and logs the failure's type only.
    """
    from parishkit.logging import STRUCTURED_EXTRA_FIELD
    from parishkit.stewardship.observability import Event, class_name_of
    from parishkit.stewardship.web.refusal_levels import refusal_level

    error = _chrome_failure(kind)
    calls = _failing_chrome(monkeypatch, error)
    original = validation_response([FieldError(code)], status=status)
    with caplog.at_level("WARNING", logger="parishkit.stewardship"):
        response = through(_chrome_request(), original)
    body = response.content.decode()
    assert calls == [type(error)]
    assert response.status_code == status
    assert response.get("Retry-After") == original.get("Retry-After")
    assert (response.get("Retry-After") is not None) is (status == 503)
    level = refusal_level(status)
    notice = f'<div class="notice notice-{level.tone}" role="{level.role}">'
    assert body.count('<div class="notice notice-') == 1
    assert body.count(notice) == 1
    assert json.loads(original.content)["errors"][0]["message"] in body
    assert 'id="sidebar"' not in body
    assert "private" not in body
    lines = [r for r in caplog.records if r.msg == Event.REPORT_SHAPING_FAILED]
    assert [r.levelname for r in lines] == ["WARNING"]
    logged = getattr(lines[0], STRUCTURED_EXTRA_FIELD)
    assert logged["error_class"] == class_name_of(error)
    # The step names the error page's menu, not the open counts' line.
    assert logged["shaping"] == "error_page_menu"
    assert "private" not in json.dumps(logged, default=str)


@pytest.mark.parametrize("error", [RuntimeError("bug"), ValueError("bug")])
def test_an_unexpected_menu_failure_still_raises(monkeypatch, error):
    """Only the closed set is absorbed: a bug in the menu stays loud (#3382)."""
    calls = _failing_chrome(monkeypatch, error)
    original = validation_response([FieldError(ErrorCode.UNAVAILABLE)], status=503)
    with pytest.raises(type(error)):
        through(_chrome_request(), original)
    assert calls == [type(error)]


# The Family error pages (#3083; the Stewardship UI spec, "Family error
# pages"): the Family card, in Family words, with one way on.
FAMILY_CARD = '<body class="fam fam-card">'
SIGN_IN_BUTTON = (
    '<p><a href="/" class="button fam-block btn btn-primary">'
    "Go to the sign-in page</a></p>"
)
DANGER = '<div class="notice notice-danger" role="alert">'
WARNING = '<div class="notice notice-warning" role="status">'
# Admin words a Family page never uses: it has no menu, no Administrator
# and no mode.
ADMIN_WORDS = re.compile(r"\bmenu\b|Administrator|\bmode\b", re.I)


def _main(body):
    """The page's <main> element, where the card's own content is."""
    return re.search(r"<main\b.*?</main>", body, re.S)[0]


@pytest.mark.parametrize(
    "code,status,title,message,guidance,level",
    [
        (
            ErrorCode.INVALID,
            400,
            "Check your answers",
            "Some of what was sent could not be accepted.",
            "Go back, check your answers, and send them again.",
            DANGER,
        ),
        (
            ErrorCode.REQUIRED,
            422,
            "Check your answers",
            "Something that is needed was missing.",
            "Go back, fill in what is needed, and send your answers again.",
            DANGER,
        ),
        (
            ErrorCode.STALE,
            409,
            "This information changed",
            "This information changed after you opened the page.",
            "open your form again to see the current information",
            DANGER,
        ),
        (
            ErrorCode.UNAVAILABLE,
            503,
            "Temporarily unavailable",
            "This page is temporarily unavailable.",
            "Wait a moment, then go to the sign-in page to try again.",
            WARNING,
        ),
        (
            ErrorCode.DENIED,
            403,
            "Access unavailable",
            "You may have been signed out, or this page is not open to your "
            "Family code or link.",
            "Sign in again with your Family code or the link in your email.",
            DANGER,
        ),
        (
            ErrorCode.NOT_AVAILABLE,
            409,
            "Not available right now",
            "This is not available right now.",
            "The campaign may not be open at the moment.",
            DANGER,
        ),
        (
            ErrorCode.GONE,
            410,
            "Page unavailable",
            "This link no longer works.",
            "Go to the sign-in page to start again.",
            DANGER,
        ),
        (
            # A view's own 404 (a LookupError's), whatever its code.
            ErrorCode.UNAVAILABLE,
            404,
            "Page unavailable",
            "This item may have been removed, or the link may be incomplete.",
            "Go to the sign-in page to continue.",
            DANGER,
        ),
    ],
)
@pytest.mark.parametrize("method", ["get", "post"])
def test_each_family_error_is_the_family_card(
    code, status, title, message, guidance, level, method
):
    """Every typed error on a Family address is family-error.html: the
    family layer with no Admin asset, the case's heading, one notice at
    #3100's level (a 503 a warning, anything else an error), its next
    step and one full-width sign-in button. The refusal's status,
    Retry-After, no-store and safe-error marking stay; nothing Admin."""
    request = getattr(RequestFactory(), method)("/family/form", **PAGE)
    original = validation_response([FieldError(code, "name")], status=status)
    response = through(request, original)
    body = response.content.decode()
    main = _main(body)
    assert response.status_code == status
    assert response["Content-Type"].startswith("text/html")
    assert response["Cache-Control"] == "no-store"
    assert response.stewardship_safe_error
    assert (response.get("Retry-After") == "5") is (status == 503)
    assert "Sec-Fetch-Mode" in response["Vary"]
    assert FAMILY_CARD in body and 'data-density="comfortable"' in body
    assert "ui-v1" not in body and "admin-" not in body and "<script" not in body
    assert f"<title>{title}</title>" in body
    assert f"<h1>{title}</h1>" in main
    assert main.count('class="notice ') == 1 and level in main
    assert f"<p>{message}</p>" in main and guidance in main
    assert main.count("<a ") == 1 and SIGN_IN_BUTTON in main
    assert not ADMIN_WORDS.search(main)
    # No session cookie or CSRF cookie of the page's own.
    assert not response.cookies


def test_a_family_page_never_shows_an_admin_refusal():
    """A reviewed refusal is written for the Admin portal: on a Family
    address the page keeps its Family words, and drops the refusal's
    title and link. Scripts still get the refusal in the JSON."""
    from parishkit.stewardship.web.refusals import UserFacingDenied

    def refused():
        """A denial carrying an Admin-worded refusal and fix link."""
        return error_response(
            UserFacingDenied(
                "Choose another page from the menu.",
                fix="Ask a parish Administrator.",
                link="/admin/users",
                link_label="Go to Users",
                title="Users are unavailable",
            )
        )

    body = through(RequestFactory().get("/family/form", **PAGE), refused())
    main = _main(body.content.decode())
    assert "<h1>Access unavailable</h1>" in main
    for text in ("menu", "Administrator", "/admin/", "Go to Users", "Users are"):
        assert text not in main
    script = through(RequestFactory().get("/family/form", **SCRIPT), refused())
    assert json.loads(script.content)["refusal"]["link"]["url"] == "/admin/users"


def test_a_family_page_checks_no_session_and_keeps_cookie_changes(monkeypatch):
    """A Family error page reads no Admin session (no read-only admission,
    no live-principal check, no chrome) and sets no CSRF cookie, but a
    cookie change the refused view made still reaches the browser."""

    def refuse(*args, **kwargs):
        """A Family page must never reach the Admin session checks."""
        raise AssertionError("Admin session check on a Family page")

    for name in ("_read_only_admission", "_live_principal", "_admit_for_chrome"):
        monkeypatch.setattr(error_pages, name, refuse)
    monkeypatch.setattr(error_pages, "get_token", refuse)
    for original in (
        validation_response([FieldError(ErrorCode.DENIED)], status=403),
        error_pages.not_found_response(),
    ):
        original.delete_cookie("pk_family")
        response = through(RequestFactory().get("/family/", **PAGE), original)
        assert FAMILY_CARD in response.content.decode()
        assert list(response.cookies) == ["pk_family"]
        assert response.cookies["pk_family"]["max-age"] == 0


BRANDING = {
    "parish_branding": {
        "name": "Saint Example Parish",
        "menu": "/branding/menu.png",
        "menu_width": 64,
        "menu_height": 64,
    }
}
# The number is a link that starts a call (#4388).
CONTACT = (
    "<p>If it keeps happening, call the parish office at "
    '<a class="call-link" href="tel:+12025550100" translate="no">'
    "+1\u00a0(202)\u00a0555-0100</a>.</p>"
)
OFFICE = "If it keeps happening, call the parish office"


@pytest.fixture
def lookups(monkeypatch):
    """A parish with a phone number, and no reading of its text for a refused
    code (#4293). ``lookups.parish`` None is no parish shown."""
    from parishkit.stewardship.accounts import branding_context, family_authentication

    def refuse(slot):
        """No code or link was looked up, so that text has no place here."""
        raise AssertionError("the access-denied text was read")

    state = SimpleNamespace(parish=SimpleNamespace(phone="+12025550100"))
    monkeypatch.setattr(
        branding_context, "display_parish", lambda request: state.parish
    )
    monkeypatch.setattr(
        branding_context,
        "parish_branding",
        lambda request: BRANDING if state.parish else {},
    )
    monkeypatch.setattr(family_authentication, "optional_public_help", refuse)
    return state


def _denied(path="/family/form"):
    """The Family page for a typed denial on ``path``."""
    response = through(
        RequestFactory().get(path, **PAGE),
        validation_response([FieldError(ErrorCode.DENIED)], status=403),
    )
    return response.content.decode()


@pytest.mark.usefixtures("lookups")
def test_a_family_denial_shows_the_parishs_branding_and_number():
    """The header names the parish with its logo, as on sign-in, and on a
    denial the line to call the office follows the next step. The parish's
    text for a refused code is not even read (#4293)."""
    body = _denied()
    assert '<img src="/branding/menu.png" alt="" width="64" height="64">' in body
    assert "Saint Example Parish" in body and "Parish campaign" not in body
    assert CONTACT in body


@pytest.mark.parametrize(
    "code,status",
    [
        (None, 404),
        (ErrorCode.UNAVAILABLE, 404),
        (ErrorCode.INVALID, 400),
        (ErrorCode.REQUIRED, 422),
        (ErrorCode.STALE, 409),
        (ErrorCode.UNAVAILABLE, 503),
        (ErrorCode.NOT_AVAILABLE, 409),
        (ErrorCode.GONE, 410),
    ],
)
@pytest.mark.usefixtures("lookups")
def test_only_a_family_denial_names_the_office(code, status):
    """Every other Family card keeps the parish's header without that line."""
    original = (
        error_pages.not_found_response()
        if code is None
        else validation_response([FieldError(code)], status=status)
    )
    response = through(RequestFactory().get("/family/missing", **PAGE), original)
    body = response.content.decode()
    assert "Saint Example Parish" in body
    assert OFFICE not in body


def test_without_a_parish_shown_the_line_has_no_number(lookups):
    """No parish in the header (no campaign yet, a restore under review, or
    a failed read: ``display_parish`` returns None) means no number either:
    during a restore review nothing of the restored campaign shows before it
    is reviewed (#3083 review M1)."""
    lookups.parish = None
    body = _denied()
    assert "Parish campaign" in body and f"<p>{OFFICE}.</p>" in body


def test_without_a_parish_the_family_page_stays_neutral():
    """No configured parish or campaign (these settings have no runtime):
    the header says "Parish campaign", and the page still renders."""
    response = through(
        RequestFactory().get("/family/missing", **PAGE),
        error_pages.not_found_response(),
    )
    body = response.content.decode()
    assert response.status_code == 404
    assert "Parish campaign" in body and OFFICE not in body


def test_a_local_internal_error_carries_the_local_banner(broken):
    """So does the card that reads nothing (#4293): only the process's own
    settings say LOCAL."""
    with override_settings(STEWARDSHIP_DEPLOYMENT_PROFILE=DeploymentProfile.LOCAL):
        response = broken("/", **PAGE)
    assert response.status_code == 500
    assert "This is the local laptop environment" in response.content.decode()


def test_a_local_family_page_carries_the_local_banner():
    """LOCAL's banner shows on the Family card too (#476), though it
    renders without the context processors."""
    with override_settings(STEWARDSHIP_DEPLOYMENT_PROFILE=DeploymentProfile.LOCAL):
        response = through(
            RequestFactory().get("/family/missing", **PAGE),
            error_pages.not_found_response(),
        )
    assert "This is the local laptop environment" in response.content.decode()


def test_only_family_addresses_get_the_family_card():
    """Admin errors keep error.html on the Admin base, and an address
    outside both portals keeps the classic page; "/family" without its
    slash, or a path that only contains it, is no Family address."""
    for path, family in [
        ("/family/form", True),
        ("/family/", True),
        ("/admin/family/", False),
        ("/familyx", False),
        ("/admin/integrations", False),
    ]:
        response = through(
            RequestFactory().get(path, **PAGE),
            validation_response([FieldError(ErrorCode.GONE)], status=410),
        )
        body = response.content.decode()
        assert (FAMILY_CARD in body) is family, path
        assert ("<h1>Page unavailable</h1>" in body) is True
        assert (GATE in body) is path.startswith("/admin/")
        # The classic page outside both portals offers the Family sign-in page
        # in the card's words; "Family portal home" is gone with its portal.
        assert ('<a href="/">Go to the sign-in page</a>' in body) is (
            path == "/familyx"
        )
        assert "Family portal home" not in body


# An internal error on a page a person opened outside the Admin portal (#4293).
PLAIN_ERROR = b"The request could not be completed.\n"


@pytest.fixture
def broken(monkeypatch):
    """Every Family and Admin view fails as with the database away, and so does
    whatever would read the parish or a session. Returns a sending function."""
    from django.contrib.sessions.backends.db import SessionStore

    from parishkit.stewardship.accounts import (
        access_gate,
        authentication,
        branding_context,
    )

    def fail(*args, **kwargs):
        """The database is away."""
        raise DatabaseError("private detail")

    # The limit on emailed links comes first, and has no wait.
    limiter = SimpleNamespace(bucket=lambda kind, source: 0)
    monkeypatch.setattr(
        authentication, "runtime", lambda: SimpleNamespace(limiter=limiter)
    )
    monkeypatch.setattr(access_gate, "runtime", fail)
    for name in ("display_parish", "parish_branding", "request_palette"):
        monkeypatch.setattr(branding_context, name, fail)
    monkeypatch.setattr(SessionStore, "load", fail)

    def send(path, *, method="get", **headers):
        """Send with a session cookie, and return the answer."""
        client = Client(raise_request_exception=False)
        client.cookies["pk_family"] = "x" * 32
        return getattr(client, method)(path, **headers)

    return send


@pytest.mark.parametrize(
    "path,method",
    [
        ("/", "get"),
        ("/", "post"),
        ("/access/private-token", "get"),
        ("/family/", "get"),
        ("/family/logout", "post"),
    ],
)
def test_an_internal_error_is_a_family_card_that_reads_nothing(
    broken, caplog, path, method
):
    """The page needs neither the database, the parish's settings nor the
    session, any of which may be what failed. It keeps the status and the
    security headers, and Django has logged the error and told its receivers."""
    from django.core.signals import got_request_exception

    told = []

    def receiver(**kwargs):
        """Count the error as an alert's receiver would."""
        told.append(kwargs["request"].path)

    got_request_exception.connect(receiver)
    try:
        with caplog.at_level("ERROR", logger="django.request"):
            response = broken(path, method=method, **PAGE)
    finally:
        got_request_exception.disconnect(receiver)
    body = response.content.decode()
    main = unescape(_main(body))
    assert response.status_code == 500
    assert FAMILY_CARD in body and "Parish campaign" in body
    assert "stewardship-accent.css" in body
    assert "<h1>Something went wrong</h1>" in main and DANGER in main
    assert "<p>This page couldn't be shown just now.</p>" in main
    assert (
        "<p>Wait a few minutes, then try again. If it keeps happening, call the "
        "parish office.</p>"
    ) in main
    # A sign-out that failed left the session alive: the button leads to the
    # sign-in page that says so and offers Sign out (web/sign_out.py).
    way = '<a href="/?signout=unfinished"' if "logout" in path else '<a href="/"'
    assert SIGN_IN_BUTTON.replace('<a href="/"', way) in main
    assert main.count("<a ") == 1
    assert "private" not in body and not response.cookies
    assert response["Cache-Control"] == "no-store"
    assert response["X-Frame-Options"] == "DENY"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "default-src 'none'" in response["Content-Security-Policy"]
    assert response["Referrer-Policy"] == (
        "no-referrer" if path.startswith("/access/") else "same-origin"
    )
    assert told == [path]
    errors = [r for r in caplog.records if r.name == "django.request"]
    assert {(r.levelname, r.status_code) for r in errors} == {("ERROR", 500)}
    # The first line, which has the exception itself, is there as before.
    assert errors[0].exc_info[0] is DatabaseError


@pytest.mark.parametrize(
    "path,headers",
    [
        ("/", {}),
        ("/", JSON),
        ("/family/form", SCRIPT),
        ("/admin/", PAGE),
        ("/admin/", JSON),
    ],
)
def test_scripts_and_the_admin_portal_keep_the_plain_error(broken, path, headers):
    """The form's own requests read the status, and #4293 is about Families."""
    response = broken(path, **headers)
    assert response.status_code == 500 and response.content == PLAIN_ERROR


@pytest.mark.parametrize(
    "path",
    [
        "/static/x.css",
        "/branding/x.png",
        "/files/token",
        "/health/live",
        "/metrics",
        "/status",
    ],
)
def test_files_and_probes_keep_the_plain_error(path):
    """Even when a person's browser asked for one."""
    from django.http import HttpResponseServerError

    request = RequestFactory().get(path, REMOTE_ADDR="127.0.0.1", **PAGE)
    with override_settings(STEWARDSHIP_INTERNAL_NETWORKS=("127.0.0.0/8",)):
        response = SecurityBoundaryMiddleware(lambda _: HttpResponseServerError())(
            request
        )
    assert response.status_code == 500 and response.content == PLAIN_ERROR


@pytest.mark.parametrize("error", [RuntimeError, DatabaseError, KeyError])
def test_an_internal_errors_page_that_fails_leaves_the_plain_answer(
    broken, monkeypatch, caplog, error
):
    """Whatever stops the drawing, today's answer remains, and one WARNING
    names the failure's type alone."""

    def fail(*args, **kwargs):
        """Fail to draw."""
        raise error("private detail")

    from parishkit.logging import STRUCTURED_EXTRA_FIELD
    from parishkit.stewardship.observability import Event

    monkeypatch.setattr(error_pages, "render_to_string", fail)
    with caplog.at_level("WARNING", logger="parishkit.stewardship"):
        response = broken("/", **PAGE)
    assert response.status_code == 500 and response.content == PLAIN_ERROR
    assert response["X-Frame-Options"] == "DENY"
    (line,) = [
        getattr(r, STRUCTURED_EXTRA_FIELD)
        for r in caplog.records
        if r.msg is Event.REPORT_SHAPING_FAILED
    ]
    assert line["shaping"] == "internal_error_page"
    assert "private detail" not in str(line)
