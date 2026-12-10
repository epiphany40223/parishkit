"""Unavailable decision icons give their reason to everyone (#2613).

A review worklist's unavailable icon (aria-disabled) shows its reason in
the shared tip on keyboard focus, Enter or Space, and a tap, not only in a
hover-only title (UI-R-005, UI-R-013; UX conventions, "Row actions and
confirmation"), and rows redrawn in place do too. In all three engines;
the rest of the worklist's browser tests are in test_review_worklist.py.
"""

import pytest

from .keyboard import tab_to_next
from .review_worklist_components import ACCEPTED, ACCEPTED_NOTICE, PATH
from .test_bulk_bar import assert_accessible
from .test_review_worklist import boxes, icon, name, posts_to, row
from .waits import focused, has_text, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

TIP = ".admin-tip.is-shown"
IGNORE_REASON = f"Ignore {name(2)}; send it back to review first"


@pytest.mark.parametrize("width", [320, 700, 1366])
def test_an_unavailable_icons_reason_shows_on_keyboard_focus(
    page, component_origin, axe_source, width
):
    """Tab reaches an unavailable decision icon and shows its reason in a
    tip at once; Enter and Space open nothing and keep it shown; Escape
    hides it with focus kept (#2613; UI-R-005, UI-R-013). Nothing moves,
    and axe passes with the tip shown. After a decision redraws the table
    in place, the redrawn row's unavailable icons show their reasons too."""
    from playwright.sync_api import expect

    # Tall enough that reaching row 2 scrolls nothing. At 900 px, focusing
    # row 2 centres it, and at that scroll position another row's selection
    # box, or the select-all box above the cards, can straddle the shell's
    # sticky top bar, which axe's target-size counts against the menu button
    # (Linux fonts, 700 px). Which box straddles changes with the engine and
    # with the cards' scroll margin (#2945), so this is the bar against
    # whatever lies under it, not these toggles; the focused card's own box
    # stays below the bar (test_review_card_scroll.py). Restoring 900 px
    # waits on #2952.
    page.set_viewport_size({"width": width, "height": 1600})
    page.goto(component_origin + PATH)
    ignore = icon(page, 2, "Ignore")
    visible(ignore)
    # A decision toggle's accessible name is its reason, so a screen reader
    # hears why with the icon itself.
    expect(ignore).to_have_accessible_name(IGNORE_REASON)
    before = boxes(row(page, 2))
    tip = page.locator(TIP)
    # Reach Ignore by Tab from the icon before it (Edit, unavailable too,
    # whose own reason shows first).
    ignore.evaluate("node => node.previousElementSibling.focus()")
    has_text(tip, f"Edit {name(2)}; send it back to review first")
    tab_to_next(page)
    focused(ignore)
    has_text(tip, IGNORE_REASON)
    for key in ("Enter", "Space"):
        page.keyboard.press(key)
        has_text(tip, IGNORE_REASON)
        assert page.locator("dialog[open]").count() == 0
    assert boxes(row(page, 2)) == before
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert_accessible(page, axe_source)
    page.keyboard.press("Escape")
    hidden(tip)
    focused(ignore)
    # A decision redraws the table in place; the new rows' icons are served
    # by the same listeners.
    posts_to(page, component_origin, ACCEPTED)
    icon(page, 0, "Accept").click()
    dialog = page.locator("#worklist-decide-dialog")
    dialog.get_by_role("button", name="Record").click()
    has_text(page.locator("#worklist-notice"), ACCEPTED_NOTICE)
    # The pointer leaves the table first: resting on another icon would show
    # that icon's tip instead, as hovering does.
    page.mouse.move(0, 0)
    icon(page, 2, "Ignore").focus()
    has_text(tip, IGNORE_REASON)


def test_an_unavailable_icons_reason_shows_on_tap(browser_engine, component_origin):
    """On a touch screen a tap on an unavailable decision icon shows its
    reason and opens nothing; a tap elsewhere hides it (#2613). A key
    press afterwards means the keyboard is in use again, so Enter shows the
    tip in focus mode, not tapped mode."""
    context = browser_engine.new_context(
        has_touch=True, viewport={"width": 320, "height": 844}
    )
    try:
        page = context.new_page()
        page.goto(component_origin + PATH)
        ignore = icon(page, 2, "Ignore")
        visible(ignore)
        before = boxes(row(page, 2))
        tip = page.locator(TIP)
        # Playwright treats aria-disabled as disabled, so taps are forced.
        ignore.tap(force=True)
        has_text(tip, IGNORE_REASON)
        assert page.locator("dialog[open]").count() == 0
        assert boxes(row(page, 2)) == before
        page.locator("main h1").tap()
        hidden(tip)
        icon(page, 6, "Accept").tap(force=True)
        has_text(tip, "Accepted; undo Entered by hand first")
        # The keyboard after a tap: Enter on an unavailable icon shows its
        # tip in focus mode, not in the tapped mode the earlier tap set.
        page.locator("main h1").tap()
        hidden(tip)
        ignore.focus()
        has_text(tip, IGNORE_REASON)
        page.keyboard.press("Escape")
        hidden(tip)
        page.keyboard.press("Enter")
        has_text(tip, IGNORE_REASON)
        assert page.locator(f"{TIP}.is-tapped").count() == 0
    finally:
        context.close()
