"""UI-A-002: every page and state passes axe's WCAG 2.2 AA rules with no
violations, at 1440 px and 320 px, in light and dark.

The scan runs in the job's engine (Chromium by default, see conftest):
axe's findings are about the DOM and computed styles, which the engines
agree on.
"""

import pytest
from playwright.sync_api import expect

from .conftest import ENGINES, axe_violations, visit
from .test_signin_browser import HOLD_SUBMIT

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

WIDTHS = (1440, 320)
SCHEMES = ("light", "dark")

# (name, path, signed in, expected status) for every page the shell has on
# this branch, the whole-page states included.
PAGES = [
    ("dashboard", "/", True, 200),
    ("modules", "/modules/", True, 200),
    ("runs", "/runs/", True, 200),
    ("logs", "/logs/", True, 200),
    ("audit", "/audit/", True, 200),
    ("credentials", "/credentials/", True, 200),
    # Settings' sections; Sign-in and the states are in test_settings_browser.
    ("settings", "/settings/administrators/", True, 200),
    ("settings-parish", "/settings/parish/", True, 200),
    ("settings-parishsoft", "/settings/parishsoft/", True, 200),
    ("settings-email", "/settings/email/", True, 200),
    ("settings-jobs", "/settings/jobs/", True, 200),
    ("settings-logs", "/settings/logs/", True, 200),
    ("settings-later", "/settings/later/", True, 200),
    ("about", "/about/", True, 200),
    ("fixture", "/fixture/", True, 200),
    ("sign-in", "/sign-in/", False, 200),
    ("not-found", "/no-such-page/", True, 404),
    ("not-found-signed-out", "/no-such-page/", False, 404),
    ("server-error", "/boom/", True, 500),
]


def open_page(browser_engine, app, path, *, signed_in, width, scheme, status=200):
    """A new context at ``width`` in ``scheme``, on ``path`` (``status`` asserted)."""
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    if signed_in:
        app.sign_in(context)
    page = context.new_page()
    visit(page, app.url(path), status)
    return context, page


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize(
    "name, path, signed_in, status", PAGES, ids=[p[0] for p in PAGES]
)
def test_page_has_no_axe_violations(
    browser_engine, app, axe_source, name, path, signed_in, status, width, scheme
):
    """Each page, at each width, in each scheme, with the status it should have."""
    context, page = open_page(
        browser_engine,
        app,
        path,
        signed_in=signed_in,
        width=width,
        scheme=scheme,
        status=status,
    )
    try:
        assert page.locator("main").is_visible()
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


# The sign-in page's states (Sync UI spec, "Sign-in"): plain, each outcome
# and the working button. (path, status, held) where ``held`` presses the
# button with the native submission stopped, so the working state stays.
SIGN_IN_STATES = [
    ("plain", "/sign-in/", 200, False),
    ("working", "/sign-in/", 200, True),
    ("not-allowlisted", "/fixture/sign-in/not_allowlisted/", 403, False),
    ("subject-mismatch", "/fixture/sign-in/subject_mismatch/", 403, False),
    ("not-finished", "/fixture/sign-in/provider_error/", 403, False),
    ("signed-out", "/fixture/sign-in/signed_out/", 200, False),
    ("expired", "/fixture/sign-in/expired/", 200, False),
]


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize(
    "name, path, status, held", SIGN_IN_STATES, ids=[s[0] for s in SIGN_IN_STATES]
)
def test_sign_in_states_have_no_axe_violations(
    browser_engine, app, axe_source, name, path, status, held, width, scheme
):
    """Each sign-in state with a provider configured (UI-R-022, UI-R-023)."""
    app.configure_provider()
    context, page = open_page(
        browser_engine,
        app,
        path,
        signed_in=False,
        width=width,
        scheme=scheme,
        status=status,
    )
    try:
        if held:
            page.evaluate(HOLD_SUBMIT)
            page.locator(".signin-btn").click()
            assert page.locator(".signin-btn[aria-busy=true]").is_visible()
        assert page.locator(".signin-card").is_visible()
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
def test_appearance_switch_after_a_save_has_no_axe_violations(
    browser_engine, app, axe_source, width, scheme
):
    """The sidebar foot with the status line filled (UI-V-003, UI-R-022)."""
    context, page = open_page(
        browser_engine, app, "/", signed_in=True, width=width, scheme=scheme
    )
    try:
        if width == 320:
            page.locator("[data-nav-toggle]").click()
        page.locator(".appearance label").filter(has_text="Dark").click()
        expect(page.locator("[data-appearance-status]")).to_have_text("Saved.")
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
def test_maintenance_banner_has_no_axe_violations(
    browser_engine, app, axe_source, settings, tmp_path, width, scheme
):
    """The barrier's notice on a page (UI-R-022)."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    context, page = open_page(
        browser_engine, app, "/runs/", signed_in=True, width=width, scheme=scheme
    )
    try:
        assert (
            page.get_by_role("status")
            .filter(has_text="updated or repaired")
            .is_visible()
        )
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


@pytest.mark.parametrize("scheme", SCHEMES)
def test_open_drawer_has_no_axe_violations(browser_engine, app, axe_source, scheme):
    """The narrow-screen drawer, open, with the page behind it inert."""
    context, page = open_page(
        browser_engine, app, "/", signed_in=True, width=320, scheme=scheme
    )
    try:
        page.locator("[data-nav-toggle]").click()
        assert page.locator("#sidebar").is_visible()
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize(
    "name, status",
    [("out-of-date", 403), ("maintenance-refusal", 503)],
)
def test_posted_states_have_no_axe_violations(
    browser_engine,
    app,
    axe_source,
    settings,
    tmp_path,
    name,
    status,
    width,
    scheme,
):
    """The whole-page answers to a refused form (CSRF 403, maintenance 503),
    fetched through Django's test client and shown in the browser at the
    app's origin so the real stylesheets apply. The out-of-date case posts
    without a token through a CSRF-enforcing client; the maintenance case
    posts with the ordinary signed-in client so the barrier, not CSRF,
    answers it."""
    from django.test import Client

    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    client = app.sign_in(context)
    if status == 503:
        settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
        settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
        response = client.post("/settings/", {})
    else:
        strict = Client(enforce_csrf_checks=True)
        strict.cookies = client.cookies
        response = strict.post("/settings/", {})
    assert response.status_code == status
    body = response.content.decode()
    page = context.new_page()
    page.route(
        app.url("/state/" + name),
        lambda route: route.fulfill(
            status=response.status_code, body=body, content_type="text/html"
        ),
    )
    try:
        visit(page, app.url("/state/" + name), status)
        assert page.locator(".state-title").is_visible()
        expected = "updated or repaired" if status == 503 else "out of date"
        assert expected in page.locator(".state-title").inner_text()
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
def test_no_javascript_panel_has_no_axe_violations(
    browser_engine, app, axe_source, width, scheme
):
    """UI-R-001: the panel shown without script.

    axe itself needs script to run, so the no-script state is reproduced by
    removing the marker class theme.js adds: the same DOM and styles a
    browser without JavaScript shows (test_shell_browser checks that).
    """
    context, page = open_page(
        browser_engine, app, "/", signed_in=True, width=width, scheme=scheme
    )
    try:
        page.evaluate("document.documentElement.classList.remove('js')")
        assert page.get_by_text("Sync needs JavaScript").is_visible()
        assert page.locator("main").is_hidden()
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()
