"""A value cut to one line shows in full through the shared tip (#3786).

UI-R-030: a value cut short shows in full on focus and hover. The shared
``cell-ellipsis`` class cuts a value to one line; admin-menu-v1.js shows it
whole in the one shared tip (``data-clip-tip``), and a cut value that is no
link is a tab stop while it is cut. These tests check that on the Users
page's table, in both steps of its Import review dialog, where the tip has to
stand in the dialog to be seen at all and takes Escape before the dialog
does, and for a value that changes width while its tab is hidden. Nothing on
the page or in the dialog moves for a tip (UI-R-011). Pages and POST answers
are user_components'; the dialog's addresses are made long on their way to
the page.
"""

import pytest

from .test_components import axe_violations
from .user_components import (
    IMPORT,
    LEADERS_TAB,
    LIST,
    LIST_FOLLOW,
    LONG_EMAIL,
    LONG_NAME,
    STEP,
)
from .waits import eventually, focused, has_attribute, hidden, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
TIP = ".admin-tip[aria-hidden=true]"
ANN = "ann.jones@example.org"
# Whether what is drawn at the tip's middle is the tip: nothing covers it.
ON_TOP = """(tip) => {
  const box = tip.getBoundingClientRect();
  const [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
  return document.elementFromPoint(x, y) === tip;
}"""
# Where everything in ``root`` stands, the tip left out.
PLACES = """(root) => [...root.querySelectorAll('*')]
  .filter((node) => !node.closest('.admin-tip'))
  .map((node) => {
    const box = node.getBoundingClientRect();
    return [box.x, box.y, box.width, box.height].map(Math.round).join(' ');
  }).join('|')"""


def shows_whole(page, value, text):
    """Hover and focus each show ``text`` in the tip, over everything."""
    from playwright.sync_api import expect

    tip = page.locator(TIP)
    page.mouse.move(1, 1)
    value.hover()
    visible(tip)
    expect(tip).to_have_text(text)
    assert tip.evaluate(ON_TOP)
    page.mouse.move(1, 1)
    hidden(tip)
    value.focus()
    visible(tip)
    expect(tip).to_have_text(text)
    assert tip.evaluate(ON_TOP)
    return tip


def lengthen(page, address):
    """Make Ann's address too long for its line in the answer to ``address``."""

    def answer(route):
        """The page's own answer, its short address made long."""
        response = route.fetch()
        route.fulfill(response=response, body=response.text().replace(ANN, LONG_EMAIL))

    page.route(lambda url: url.endswith(address), answer)


def test_a_cut_value_in_a_table_shows_whole_and_moves_nothing(page, component_origin):
    """The Users table: a long Name is a tab stop, a long address its own
    link, a value that fits neither; each cut one shows whole on hover and
    focus, with no second tip from a title, and Escape hides it."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST)
    styled(page)
    table = page.locator("#users-table")
    name = table.locator(".cell-ellipsis", has_text=LONG_NAME)
    address = table.locator("a.cell-ellipsis", has_text=LONG_EMAIL)
    has_attribute(name, "tabindex", "0")
    assert address.get_attribute("tabindex") is None
    assert table.locator(".cell-ellipsis[tabindex]").count() == 1
    assert table.locator(".cell-ellipsis[title]").count() == 0
    before = table.evaluate(PLACES)
    for value, text in ((name, LONG_NAME), (address, LONG_EMAIL)):
        tip = shows_whole(page, value, text)
        assert table.evaluate(PLACES) == before
        page.keyboard.press("Escape")
        hidden(tip)
        focused(value)


@pytest.mark.parametrize("width", [390, 1280])
def test_a_cut_value_in_a_review_dialog_shows_whole_over_it(
    page, component_origin, axe_source, width
):
    """The Import review: the tip stands over the modal dialog and moves
    nothing in it. Escape hides the tip alone, and the next one closes the
    dialog, as with the Help panel; so it is when only the pointer shows it."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + LIST + LEADERS_TAB)
    lengthen(page, IMPORT)
    opener = page.get_by_role("button", name="Import all")
    opener.click()
    dialog = page.locator("#leader-review")
    visible(dialog)
    value = dialog.locator(".cell-ellipsis", has_text=LONG_EMAIL)
    has_attribute(value, "tabindex", "0")
    value.scroll_into_view_if_needed()
    before = dialog.evaluate(PLACES)
    tip = shows_whole(page, value, LONG_EMAIL)
    assert dialog.evaluate(PLACES) == before
    assert axe_violations(page, axe_source) == []
    page.keyboard.press("Escape")
    hidden(tip)
    visible(dialog)
    focused(value)
    # The pointer alone, with focus elsewhere in the dialog.
    dialog.locator("[data-confirm-cancel]").focus()
    value.hover()
    visible(tip)
    page.keyboard.press("Escape")
    hidden(tip)
    visible(dialog)
    page.keyboard.press("Escape")
    hidden(dialog)
    focused(opener)


def test_a_tap_shows_a_cut_value_in_a_review_dialog(browser_engine, component_origin):
    """On a touch screen, a tap elsewhere in the dialog hides the tip again and
    leaves the dialog open."""
    from playwright.sync_api import expect

    context = browser_engine.new_context(
        has_touch=True, viewport={"width": 390, "height": 844}
    )
    try:
        page = context.new_page()
        page.goto(component_origin + LIST + LEADERS_TAB)
        lengthen(page, IMPORT)
        page.get_by_role("button", name="Import all").tap()
        dialog = page.locator("#leader-review")
        visible(dialog)
        value = dialog.locator(".cell-ellipsis", has_text=LONG_EMAIL)
        has_attribute(value, "tabindex", "0")
        value.tap()
        # In the dialog, which would cover it otherwise. (A tapped tip ignores the
        # pointer, so ON_TOP can't find it.)
        tip = dialog.locator(TIP)
        visible(tip)
        expect(tip).to_have_text(LONG_EMAIL)
        dialog.locator("h2").first.tap()
        hidden(tip)
        visible(dialog)
    finally:
        context.close()


def test_a_cut_value_in_a_reviews_second_step_shows_whole(page, component_origin):
    """Import, then email (#2419): the second step, drawn in the dialog that
    is already open, has its cut values measured as the first step's are."""
    page.set_viewport_size({"width": 390, "height": 900})
    page.goto(component_origin + LIST_FOLLOW + LEADERS_TAB)
    lengthen(page, STEP)
    page.get_by_role("checkbox", name=f"Select Jones, Ann ({ANN})").check()
    page.get_by_role("button", name="Import selected").click()
    dialog = page.locator("#leader-review")
    visible(dialog)
    dialog.locator("[data-confirm-accept]").click()
    eventually(
        page,
        "document.querySelector('#leader-review [data-review-step]').textContent"
        " === 'Step 2 of 2: Email'",
    )
    value = dialog.locator(".cell-ellipsis", has_text=LONG_EMAIL)
    has_attribute(value, "tabindex", "0")
    value.scroll_into_view_if_needed()
    tip = shows_whole(page, value, LONG_EMAIL)
    page.keyboard.press("Escape")
    hidden(tip)
    visible(dialog)


def test_a_value_keeps_its_stop_through_a_hidden_tab(page, component_origin):
    """A value's tab stop follows its own width, not only the window's: it
    goes when the value fits, and comes back for one that was squeezed, or
    whose window was resized, while another tab was showing."""
    from playwright.sync_api import expect

    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + LIST)
    styled(page)
    name = page.locator("#users-table .cell-ellipsis", has_text=LONG_NAME)
    users = page.locator("#user-tabs-tab-users")
    leaders = page.locator("#user-tabs-tab-leaders")

    def width(value):
        """Give the Users table's panel this width (none: its own)."""
        page.locator("#users-table").evaluate(
            "(node, value) => { node.style.width = value; }", value
        )

    has_attribute(name, "tabindex", "0")
    width("2400px")
    expect(name).not_to_have_attribute("tabindex", "0")
    leaders.click()
    visible(page.locator("#leaders-table"))
    width("")
    users.click()
    visible(name)
    has_attribute(name, "tabindex", "0")
    leaders.click()
    hidden(name)
    page.set_viewport_size({"width": 1100, "height": 900})
    users.click()
    visible(name)
    has_attribute(name, "tabindex", "0")
    shows_whole(page, name, LONG_NAME)
