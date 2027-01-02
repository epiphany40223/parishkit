"""The shell in a browser: the drawer, the no-JS panel, CSP, no sideways scroll.

Sync UI spec, "Sync's layer"; UI-R-001, UI-S-001, UI-A-005.
"""

import pytest
from playwright.sync_api import expect
from shared_ui.shell import tab

from .conftest import ENGINES, visit

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

NARROW = {"width": 320, "height": 640}
WIDE = {"width": 1440, "height": 900}
CONTROLS = "a, button, input, select, textarea, summary, [tabindex]"


def focused_inside(page, selector):
    """Whether the focused element is inside ``selector``."""
    return page.evaluate(
        "s => !!document.activeElement && !!document.activeElement.closest(s)",
        selector,
    )


def test_drawer_opens_inert_page_escape_closes_focus_returns(page, app):
    """Below 60rem the sidebar is a drawer: opening moves focus into it and
    makes the page behind inert, the skip link with it (the shared shell,
    UI-R-007, UI-A-005); Escape closes it and focus returns to the menu
    button; widening the window closes it too."""
    page.set_viewport_size(NARROW)
    visit(page, app.url("/"))
    sidebar = page.locator("#sidebar")
    toggle = page.locator("[data-nav-toggle]")
    expect(sidebar).to_be_hidden()
    expect(toggle).to_be_visible()
    expect(toggle).to_have_attribute("aria-expanded", "false")

    toggle.click()
    expect(sidebar).to_be_visible()
    expect(toggle).to_have_attribute("aria-expanded", "true")
    assert focused_inside(page, "#sidebar")
    assert page.locator("main").get_attribute("inert") is not None
    assert page.locator("[data-skip-link]").get_attribute("inert") is not None
    # The closed drawer's links are out of the tab order; open, they are in.
    expect(page.locator("#sidebar a").first).to_be_visible()

    page.keyboard.press("Escape")
    expect(sidebar).to_be_hidden()
    expect(toggle).to_have_attribute("aria-expanded", "false")
    assert page.evaluate("document.activeElement.hasAttribute('data-nav-toggle')")
    assert page.locator("main").get_attribute("inert") is None
    assert page.locator("[data-skip-link]").get_attribute("inert") is None

    # The scrim (a click on the shell itself, outside the drawer) closes it.
    toggle.click()
    expect(sidebar).to_be_visible()
    # x=295: right of the 272 px drawer, left of the reserved scrollbar gutter.
    page.mouse.click(295, 600)
    expect(sidebar).to_be_hidden()

    # Widening past 60rem shows the sidebar in place and clears the state.
    toggle.click()
    page.set_viewport_size(WIDE)
    expect(sidebar).to_be_visible()
    expect(toggle).to_be_hidden()
    # The media query's change event is asynchronous, so wait for it.
    expect(page.locator(".shell")).not_to_have_attribute("data-nav-open", "")
    expect(page.locator("main")).not_to_have_attribute("inert", "")
    expect(page.locator("[data-skip-link]")).not_to_have_attribute("inert", "")


@pytest.mark.parametrize(
    "path, status",
    [("/", 200), ("/settings/", 200), ("/sign-in/", 200), ("/no-such-page/", 404)],
)
def test_no_page_scrolls_sideways_at_320(page, app, path, status):
    """Negative check from the spec: at 320 px nothing scrolls sideways."""
    page.set_viewport_size(NARROW)
    visit(page, app.url(path), status)
    expect(page.locator("main")).to_be_visible()
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


def test_without_javascript_only_the_panel_shows(browser_engine, app):
    """UI-R-001: script off shows the panel and nothing usable."""
    context = browser_engine.new_context(java_script_enabled=False)
    app.sign_in(context)
    try:
        page = context.new_page()
        visit(page, app.url("/"))
        expect(page.get_by_text("Sync needs JavaScript", exact=True)).to_be_visible()
        expect(page.locator("main")).to_be_hidden()
        expect(page.locator("#sidebar")).to_be_hidden()
        controls = page.locator(CONTROLS)
        assert controls.count() > 0
        assert not any(
            controls.nth(index).is_visible() for index in range(controls.count())
        )
    finally:
        context.close()


def test_with_javascript_the_shell_shows_and_the_panel_never_does(page, app):
    """UI-R-001: the marker script runs before paint and reveals the shell."""
    visit(page, app.url("/"))
    expect(page.locator("main")).to_be_visible()
    expect(page.locator(".no-js-panel")).to_be_hidden()
    assert page.evaluate("document.documentElement.classList.contains('js')")


def test_assets_load_under_the_policy_and_icons_render(page, app):
    """UI-S-001: the stylesheet, script and sprite load from the origin under
    the strict policy; the browser reports no policy violation."""
    messages = []
    failed = []
    page.on("console", lambda message: messages.append(message.text))
    page.on("pageerror", lambda error: messages.append(str(error)))
    page.on(
        "response",
        lambda response: (
            failed.append(response.url) if response.status >= 400 else None
        ),
    )
    visit(page, app.url("/"))
    expect(page.locator("#sidebar")).to_be_visible()
    # The stylesheet applied: the sidebar has the subtle surface, not none.
    background = page.evaluate(
        "getComputedStyle(document.getElementById('sidebar')).backgroundColor"
    )
    assert background not in ("rgba(0, 0, 0, 0)", "transparent", "")
    # The sprite's <use> resolved: the first navigation icon has a size.
    width = page.evaluate(
        "document.querySelector('.nav svg use').getBoundingClientRect().width"
    )
    assert width > 0
    assert not [m for m in messages if "Content Security Policy" in m or "Refused" in m]
    assert not [m for m in messages if "error" in m.lower()], messages
    # Every asset the page asked for was found (the @import included).
    assert failed == []


# The family's --surface, which the page (html) draws on.
@pytest.mark.parametrize(
    "scheme, expected", [("light", "rgb(255, 255, 255)"), ("dark", "rgb(27, 30, 36)")]
)
def test_the_scheme_follows_the_device_without_script(
    browser_engine, app, scheme, expected
):
    """UI-V-001: with no saved choice the page matches the device, from the
    stylesheet alone (light-dark()), so the first paint is right. A new
    context's first page, as every dark axe scan opens: in Firefox this
    also checks that the first navigation to a page sending
    Cross-Origin-Opener-Policy keeps the context's scheme, which
    Playwright before 1.64 lost there (microsoft/playwright#42731)."""
    context = browser_engine.new_context(color_scheme=scheme, reduced_motion="reduce")
    app.sign_in(context)
    try:
        page = context.new_page()
        visit(page, app.url("/"))
        assert (
            page.evaluate("getComputedStyle(document.documentElement).backgroundColor")
            == expected
        )
    finally:
        context.close()


@pytest.mark.parametrize("size", [NARROW, WIDE], ids=["320", "1440"])
def test_skip_link_is_the_first_stop(page, app, size):
    """UI-A-005: Tab reaches the skip link first, visibly, at the window's
    top left and on top; it is a 24 px target and a control's height
    (UI-A-004; the family's .pk-skip-link, #2643); it leads to main."""
    page.set_viewport_size(size)
    visit(page, app.url("/"))
    tab(page)
    skip = page.locator("[data-skip-link]")
    expect(skip).to_be_focused()
    expect(skip).to_be_in_viewport()
    assert skip.get_attribute("class") == "pk-skip-link"
    box = skip.bounding_box()
    assert 0 <= box["x"] <= 16 and 0 <= box["y"] <= 16, box
    # The family's standard control height, 2.25rem.
    assert box["width"] >= 24 and box["height"] >= 36, box
    assert page.evaluate(
        "([x, y]) => document.elementFromPoint(x, y).closest('[data-skip-link]')"
        " !== null",
        [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2],
    )
    page.keyboard.press("Enter")
    assert page.evaluate("location.hash") == "#main"


def test_maintenance_banner_is_a_status_notice(page, app, settings, tmp_path):
    """UI-R-022: the barrier shows as a notice with the spinner and words."""
    settings.SYNC_MAINTENANCE_FILE = tmp_path / "maintenance"
    settings.SYNC_MAINTENANCE_FILE.write_text("Updating to 1.4.0\n")
    visit(page, app.url("/runs/"))
    notice = page.locator(".maintenance-notice")
    expect(notice).to_be_visible()
    expect(notice).to_have_attribute("role", "status")
    expect(notice).to_contain_text("Sync is being updated or repaired")
    expect(notice).to_contain_text("Updating to 1.4.0")
    expect(notice.locator(".spinner")).to_be_visible()


def sync_groups(page):
    """{group id: whether its list shows} for Sync's collapsible groups;
    each button's aria-expanded agrees with its list (aria-controls)."""
    return page.evaluate("""() => Object.fromEntries(
        [...document.querySelectorAll('[data-nav-group]')].map((group) => {
            const button = group.querySelector('h2 > [data-nav-group-toggle]');
            const list = document.getElementById(button.getAttribute('aria-controls'));
            if ((button.getAttribute('aria-expanded') === 'true') === list.hidden) {
                throw new Error(group.getAttribute('data-nav-group'));
            }
            return [group.getAttribute('data-nav-group'), !list.hidden];
        }))""")


def test_menu_groups_collapse_and_are_remembered(page, app):
    """UI-R-008 on Sync's pages: each headed group collapses from a button in
    its heading, the choice is remembered across pages under
    pk-nav-collapsed:sync, and the current page's group starts open even
    when remembered as collapsed, without the value being rewritten."""
    page.set_viewport_size(WIDE)
    visit(page, app.url("/logs/"))
    every = {"modules": True, "activity": True, "administration": True}
    assert sync_groups(page) == every
    expect(page.get_by_role("heading", name="Administration")).to_have_count(1)
    page.get_by_role("button", name="Administration").click()
    page.get_by_role("button", name="Activity").click()
    expect(page.get_by_role("link", name="Logs")).to_be_hidden()
    stored = "localStorage.getItem('pk-nav-collapsed:sync')"
    raw = page.evaluate(stored)
    assert raw == '{"administration":true,"activity":true}'
    visit(page, app.url("/"))
    assert sync_groups(page) == {**every, "administration": False, "activity": False}
    # The Logs page's group opens on its own page; the value stays.
    visit(page, app.url("/logs/"))
    assert sync_groups(page) == {**every, "administration": False}
    expect(page.locator('a[aria-current="page"]')).to_be_visible()
    assert page.evaluate(stored) == raw


def test_menu_groups_collapse_in_the_drawer(page, app):
    """Below 60rem the drawer's groups behave the same: Enter on a group's
    button collapses it and the drawer stays open, focus on the button."""
    page.set_viewport_size(NARROW)
    visit(page, app.url("/"))
    page.locator("[data-nav-toggle]").click()
    button = page.get_by_role("button", name="Modules")
    button.focus()
    page.keyboard.press("Enter")
    assert sync_groups(page)["modules"] is False
    expect(page.locator("#sidebar")).to_be_visible()
    assert page.evaluate("document.activeElement.hasAttribute('data-nav-group-toggle')")
    page.keyboard.press("Space")
    assert sync_groups(page)["modules"] is True
