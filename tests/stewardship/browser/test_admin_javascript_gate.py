"""The Admin portal requires JavaScript; the Family portal does not (#565).

Without JavaScript an Admin page, including the sign-in and setup pages, shows
only the plain-language panel and offers nothing to click, focus or submit.
With JavaScript the normal page shows and the panel never does. The template
guard is ``tests/stewardship/test_admin_javascript_gate.py``.
"""

import pytest

from .waits import hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)

HEADING = "The Admin portal needs JavaScript."
INSTRUCTION = "Turn it on in your browser settings, then reload this page."
# A dashboard page, a page full of form controls, the sign-in page and a setup
# wizard step.
ADMIN_PAGES = ("/home", "/share-settings", "/login", "/setup-branding")
CONTROLS = "a, button, input, select, textarea, summary, [tabindex]"


def _assert_only_panel(page):
    """Only the panel shows: no visible control, form, or focusable element."""
    visible(page.get_by_text(HEADING, exact=True))
    visible(page.get_by_text(INSTRUCTION))
    hidden(page.locator("main"))
    hidden(page.locator(".shell"))
    controls = page.locator(CONTROLS)
    assert controls.count() > 0
    assert not any(
        controls.nth(index).is_visible() for index in range(controls.count())
    )
    forms = page.locator("form")
    assert not any(forms.nth(index).is_visible() for index in range(forms.count()))
    # Keyboard users cannot reach a hidden control either.
    for _ in range(3):
        page.keyboard.press("Tab")
    assert page.locator(f":is({CONTROLS}):focus").count() == 0


@pytest.mark.parametrize("path", ADMIN_PAGES)
def test_admin_page_without_javascript_shows_only_the_panel(
    browser_engine, component_origin, path
):
    """With script off, the panel explains what to do and nothing is usable."""
    context = browser_engine.new_context(java_script_enabled=False)
    try:
        page = context.new_page()
        page.goto(component_origin + path)
        _assert_only_panel(page)
    finally:
        context.close()


@pytest.mark.parametrize("path", ADMIN_PAGES)
def test_admin_page_with_javascript_shows_the_normal_page(page, component_origin, path):
    """With script on the js class is set, the page shows and the panel never
    does."""
    page.goto(component_origin + path)
    visible(page.locator("main"))
    visible(page.locator("main a, main button").first)
    hidden(page.locator(".no-js-panel"))
    # The hidden panel adds no heading, so the page keeps exactly one h1.
    assert page.locator("h1").count() == 1
    assert "js" in (page.locator("html").get_attribute("class") or "").split()


# The gate script is the family's theme.js, which adds the js class
# (UI-R-001), on every Admin page: a dashboard and a setup wizard step. The
# classic base's own gate (the js-required class admin-gate-v1.js lifted,
# and its stylesheet fallback) went with that base (#3076).
@pytest.mark.parametrize("path", ["/setup-parish", "/home"])
def test_admin_page_whose_gate_script_fails_still_explains(
    page, component_origin, path
):
    """A blocked or failed gate script leaves the panel, not a blank page."""
    page.route("**/parishkit/theme.js", lambda route: route.abort())
    page.goto(component_origin + path)
    _assert_only_panel(page)


def test_family_page_without_javascript_is_not_gated(browser_engine, component_origin):
    """The Family portal keeps working without script: no panel, the form shows."""
    context = browser_engine.new_context(java_script_enabled=False)
    try:
        page = context.new_page()
        page.goto(component_origin + "/family-login")
        visible(page.locator("main"))
        visible(page.locator("main form").first)
        assert page.locator(".js-required-panel").count() == 0
    finally:
        context.close()
