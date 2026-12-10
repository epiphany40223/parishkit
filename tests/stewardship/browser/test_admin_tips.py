"""One delegated tip for every unavailable control (#2656).

admin-menu-v1.js serves unavailable in-page controls and tabs
(``data-menu-tip``), unavailable icons (``data-unavailable-tip``) and
clipped names (``data-clip-tip``) from one set of document-level
listeners (UX conventions, "Row actions and confirmation"). These tests
check what the merge added for ``data-menu-tip``: a control a page draws
after load shows its tip exactly as one present at load (UI-R-010); a key
press after a tap means the keyboard is in use, so Enter shows the tip in
focus mode, not tapped mode; Clear filters' tip, which ui-v1.js hides
itself, shows again once the button is unavailable again; and the :hover a
tap leaves behind keeps no tip once focus leaves. Each kind's own
behaviour is tested with
its page: test_admin_menu.py, test_tabs.py, test_clear_filters.py,
test_review_worklist_unavailable_tips.py, test_report_emails_page.py and
the clipped-name tests.
"""

import pytest

from .menu_components import LINKS_PATH
from .waits import focused, has_class, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

DIRECTORY = "Campaign Family directory"
REASON = "ParishSoft data has not been downloaded yet"
CLEAR = "#table-filters [data-clear-filters]"
CLEAR_TIP = "#table-filters-clear-tip"
APPLY = "#table-filters button[type=submit]:not([data-clear-filters])"
# Set a filter field's value as typing does, firing its input event.
EDIT = (
    "(field, value) => { field.value = value;"
    " field.dispatchEvent(new Event('input', {bubbles: true})); }"
)


def _directory(page):
    """The greyed Campaign Family directory link and its tip."""
    link = page.locator("#report-links").get_by_role("link", name=DIRECTORY)
    return link, page.locator("#" + link.get_attribute("aria-describedby"))


def _shows_its_tip_beside_it(page, link, tip):
    """Hover (after the delay), focus, a click and Escape each act on the
    tip as the shared mechanism promises, and the tip opens beside the
    link; nothing navigates."""
    from playwright.sync_api import expect

    hidden(tip)
    link.hover(force=True)
    visible(tip)
    expect(tip).to_have_text(REASON)
    box, own = tip.bounding_box(), link.bounding_box()
    assert box["x"] >= own["x"] + own["width"]
    page.mouse.move(5, 5)
    hidden(tip)
    link.focus()
    visible(tip)
    page.keyboard.press("Escape")
    hidden(tip)
    focused(link)
    # Playwright treats aria-disabled as disabled, so the click is forced.
    link.click(force=True)
    visible(tip)
    assert page.url.endswith(LINKS_PATH)
    page.locator("h1").click()
    hidden(tip)


def test_a_control_drawn_after_load_shows_its_tip_as_one_at_load(
    page, component_origin
):
    """An unavailable in-page link drawn after the page loaded (as an
    in-place redraw draws a row) shows its tip on hover, focus and click,
    beside it, and hides it on Escape, exactly as the one drawn at load
    does: the listeners are the document's, so nothing rebinds (#2656)."""
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(component_origin + LINKS_PATH)
    link, tip = _directory(page)
    _shows_its_tip_beside_it(page, link, tip)
    # Redraw the line: every node in it, tip included, is new, and no
    # swap event tells any script about it.
    old = link.element_handle()
    page.evaluate(
        "() => { const line = document.getElementById('report-links');"
        " line.outerHTML = line.outerHTML; }"
    )
    link, tip = _directory(page)
    assert not old.evaluate("node => node.isConnected")
    _shows_its_tip_beside_it(page, link, tip)


def test_a_redrawn_controls_tip_shows_on_tap(browser_engine, component_origin):
    """On a touch screen a tap on an unavailable link drawn after load
    shows its tip at once, in tapped mode, and a tap elsewhere hides it."""
    context = browser_engine.new_context(
        has_touch=True, viewport={"width": 390, "height": 844}
    )
    try:
        page = context.new_page()
        page.goto(component_origin + LINKS_PATH)
        page.evaluate(
            "() => { const line = document.getElementById('report-links');"
            " line.outerHTML = line.outerHTML; }"
        )
        link, tip = _directory(page)
        link.tap(force=True)
        visible(tip)
        has_class(tip, "is-tapped")
        assert page.url.endswith(LINKS_PATH)
        page.locator("h1").tap()
        hidden(tip)
    finally:
        context.close()


def test_enter_after_a_tap_shows_the_tip_in_focus_mode(
    browser_engine, component_origin
):
    """A key press means the keyboard is in use again: after a tap, Enter
    on an unavailable control (Clear filters with nothing to clear) shows
    its tip in focus mode, not in the tapped mode the earlier tap set
    (which ignores the pointer and hides on the next tap) (#2656)."""
    from playwright.sync_api import expect

    context = browser_engine.new_context(
        has_touch=True, viewport={"width": 390, "height": 844}
    )
    try:
        page = context.new_page()
        page.goto(component_origin + "/ministries")
        clear, tip = page.locator(CLEAR), page.locator(CLEAR_TIP)
        expect(clear).to_have_attribute("aria-disabled", "true")
        sent = []
        page.on("request", lambda request: sent.append(request.url))
        clear.tap(force=True)
        visible(tip)
        has_class(tip, "is-tapped")
        page.locator("h1").tap()
        hidden(tip)
        clear.focus()
        visible(tip)
        # The pointer reaching another control hides the tip while Clear
        # keeps focus. No key is pressed before Enter, so only Enter's own
        # key press can say the keyboard is in use.
        page.locator(APPLY).hover()
        hidden(tip)
        focused(clear)
        page.keyboard.press("Enter")
        visible(tip)
        assert "is-tapped" not in (tip.get_attribute("class") or "")
        page.wait_for_timeout(300)
        assert sent == []
    finally:
        context.close()


def test_clear_filters_shows_its_tip_again_once_unavailable_again(
    page, component_origin
):
    """ui-v1.js hides Clear filters' tip itself when an edit makes the
    button available. Once the edit is undone, so it is unavailable again,
    hovering it shows its tip: admin-menu-v1.js forgets a tip hidden
    behind its back instead of taking it as still shown (#2656)."""
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto(component_origin + "/ministries")
    clear, tip = page.locator(CLEAR), page.locator(CLEAR_TIP)
    field = page.locator("#table-filters [name=q]")
    clear.focus()
    visible(tip)
    field.evaluate(EDIT, "Lectors")
    expect(clear).not_to_have_attribute("aria-disabled", "true")
    hidden(tip)
    field.evaluate(EDIT, "")
    expect(clear).to_have_attribute("aria-disabled", "true")
    hidden(tip)
    focused(clear)
    clear.hover(force=True)
    visible(tip)


def test_the_hover_a_tap_leaves_keeps_no_tip_once_focus_leaves(
    browser_engine, component_origin
):
    """A tap leaves :hover on the control it touched. Focus showing that
    control's tip later (a hardware keyboard on a touch screen) and then
    leaving it hides the tip, as for any focused control (#2656)."""
    context = browser_engine.new_context(
        has_touch=True, viewport={"width": 390, "height": 844}
    )
    try:
        page = context.new_page()
        page.goto(component_origin + "/ministries")
        clear, tip = page.locator(CLEAR), page.locator(CLEAR_TIP)
        clear.tap(force=True)
        visible(tip)
        page.keyboard.press("Escape")
        hidden(tip)
        page.locator(APPLY).focus()
        clear.focus()
        visible(tip)
        page.locator(APPLY).focus()
        hidden(tip)
    finally:
        context.close()
