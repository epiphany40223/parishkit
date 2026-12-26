"""Pages and emails' Family pages list (#1063), with the shared reordering
control's "Always first" and "Always last" (UI-R-019).

Rows move by their Position menu, by the drag handle and with Use the usual
order; Save reviews the order now and after, and Apply redraws the list in
place. The pages are ``content_catalog_components``'. The usual order's page is
also in test_content_pages.py, at both widths in every engine.
"""

import re

import pytest

from parishkit.stewardship.campaigns.family_pages import BUILT_IN

from .content_catalog_components import (
    ORDER,
    ORDER_LOCKED,
    ORDER_OWN,
    ORDER_POST,
    ORDER_REVIEW,
)
from .review_helpers import answer_reviews
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_content_pages import EXPECTED, LAYOUT
from .waits import (
    focused,
    greyed,
    has_attribute,
    has_text,
    hidden,
    painted,
    same_place,
    visible,
)

CHROMIUM = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
EVERY = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
SAID = "[data-page-order-said]"
USUAL = ["welcome", *BUILT_IN, "review", "thank_you"]
# The rows as they stand, and what the form would post for them.
SHOWN = "() => [...document.querySelectorAll('[data-page]')].map((r) => r.dataset.page)"
POSTED = """() => new FormData(document.getElementById('page-order-form'))
  .getAll('page')"""
# What a move must not move: the list's edges, its headings, Save and what
# follows the panel.
AROUND = """() => ['.page-order-head', '.page-order-rows', '#other-pages-title',
    '#page-order-form [type=submit]', '[data-page-order-usual]', '#page-order-outcome']
  .flatMap((name) => {
    const box = document.querySelector(name).getBoundingClientRect();
    return [box.left + scrollX, box.top + scrollY, box.bottom + scrollY];
  })"""


def menu(page, name):
    """A page's Position menu, by its accessible name."""
    return page.get_by_role("combobox", name=f"Position of {name}", exact=True)


def save(page):
    """The list's Save button."""
    return page.locator("#page-order-form").get_by_role("button", name="Save")


def drag(page, name, target, part):
    """Drag row ``name`` over the upper (``part`` 0.2) or lower (0.8) part of
    row ``target``, and return the drop line's row and side before the drop."""
    handle = page.locator(f'[data-page="{name}"] [data-reorder-handle]').bounding_box()
    box = page.locator(f'[data-page="{target}"]').bounding_box()
    x = handle["x"] + handle["width"] / 2
    page.mouse.move(x, handle["y"] + handle["height"] / 2)
    page.mouse.down()
    page.mouse.move(x, box["y"] + box["height"] * part, steps=8)
    painted(page)
    line = page.evaluate(
        """() => {
          const row = document.querySelector('[data-reorder-drop]');
          return row && [row.dataset.page, row.getAttribute('data-reorder-drop')];
        }"""
    )
    page.mouse.up()
    return line


@EVERY
def test_a_page_moves_by_its_menu_and_the_order_is_saved(page, component_origin):
    """By keyboard: the row moves at once with focus on its menu, nothing else
    moves, the status line says it once, and Save, unavailable until then,
    shows the order now and after; Apply draws the list anew in place."""
    answer_reviews(page, component_origin, ORDER_REVIEW, address=ORDER_POST)
    problems = open_page(page, component_origin, ORDER, width=1366)
    greyed(save(page))
    closing = menu(page, "Closing page")
    assert closing.locator("option").all_inner_texts() == ["1", "2", "3", "4"]
    for name in ("Welcome", "Review and submit", "Thank you"):
        assert menu(page, name).count() == 0
    around = page.evaluate(AROUND)
    closing.focus()
    closing.select_option("1")
    focused(closing)
    has_text(page.locator(SAID), "Closing page moved to position 1 of 4.")
    moved = ["welcome", "closing", "people", "financial", "additional"]
    assert page.evaluate(SHOWN) == [*moved, "review", "thank_you"]
    assert page.evaluate(POSTED) == moved[1:]
    assert menu(page, "Additional information").input_value() == "4"
    assert same_place(page.evaluate(AROUND), around)
    save(page).click()
    dialog = page.get_by_role("dialog", name="Save this order?")
    visible(dialog)
    after = dialog.locator("ol").nth(1).locator("li").all_inner_texts()
    assert after[:3] == ["Welcome", "Closing page", "Family information and people"]
    assert after[4] == "Additional information (not shown)"
    page.evaluate("window.notReloaded = true")
    dialog.get_by_role("button", name="Apply").click()
    hidden(dialog)
    has_attribute(
        page.locator("#page-order-form [name=base_digest]"), "value", "b" * 64
    )
    line = page.locator("#page-order-outcome")
    has_text(line, re.compile(r"^Order of the Family pages changed\. Applied at"))
    focused(line)
    greyed(save(page))
    # The list drawn anew still moves.
    menu(page, "Closing page").select_option("4")
    has_text(page.locator(SAID), "Closing page moved to position 4 of 4.")
    assert page.evaluate("window.notReloaded")
    assert problems == []


@CHROMIUM
def test_a_drag_goes_past_no_page_that_stays_first_or_last(page, component_origin):
    """Its line, and the drop, stop below Welcome and above Review; a drop
    where the row already is changes nothing."""
    problems = open_page(page, component_origin, ORDER, width=1366)
    page.set_viewport_size({"width": 1366, "height": 1200})
    assert drag(page, "closing", "welcome", 0.2) == ["people", "before"]
    has_text(page.locator(SAID), "Closing page moved to position 1 of 4.")
    assert drag(page, "closing", "welcome", 0.2) is None
    assert drag(page, "closing", "thank_you", 0.8) == ["review", "before"]
    has_text(page.locator(SAID), "Closing page moved to position 4 of 4.")
    assert page.evaluate(SHOWN) == [
        *("welcome", "people", "financial", "additional", "closing"),
        *("review", "thank_you"),
    ]
    assert page.locator("[data-reorder-first] [data-reorder-handle]").count() == 0
    # The page's own move holds to the same ends.
    page.evaluate(
        """() => {
          const row = (name) => document.querySelector(`[data-page=${name}]`);
          window.ParishKitReorder.move(row('financial'), row('welcome'));
        }"""
    )
    assert page.evaluate(SHOWN)[:3] == ["welcome", "financial", "people"]
    assert problems == []


@CHROMIUM
def test_the_usual_order_comes_back_in_the_page(page, component_origin):
    """Use the usual order puts the rows back and waits for Save; once they
    are back it is unavailable, with its reason, and keeps focus."""
    from playwright.sync_api import expect

    problems = open_page(page, component_origin, ORDER_OWN, width=1366)
    button = page.get_by_role("button", name="Use the usual order")
    reason = page.locator("#page-order-usual-hint")
    greyed(save(page))
    hidden(reason)
    # A description is read even from hidden words, so there is none.
    expect(button).to_have_accessible_description("")
    around = page.evaluate(AROUND)
    button.click()
    assert page.evaluate(SHOWN) == USUAL
    has_text(page.locator(SAID), "The pages are back in the usual order.")
    greyed(button)
    visible(reason)
    expect(button).to_have_accessible_description("The pages are in the usual order.")
    focused(button)
    assert same_place(page.evaluate(AROUND), around)
    assert save(page).is_enabled()
    # Back to the saved order, there is nothing to save.
    menu(page, "Closing page").select_option("1")
    greyed(save(page))
    has_attribute(button, "aria-disabled", "false")
    expect(button).to_have_accessible_description("")
    assert problems == []


@CHROMIUM
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_changed_and_a_locked_list_fit_and_pass_axe(
    page, component_origin, axe_source, scheme
):
    """UI-R-030 and UI-A-002 at 1366 px, with the review open too. A locked
    list says why, and has numbers and no control."""
    answer_reviews(page, component_origin, ORDER_REVIEW, address=ORDER_POST)
    layout = EXPECTED | {"heading": "Pages and emails"}
    problems = open_page(page, component_origin, ORDER_OWN, width=1366, scheme=scheme)
    assert page.evaluate(LAYOUT) == layout
    assert "Not shown: Collect additional information is off" in (
        page.locator('[data-page="additional"]').inner_text()
    )
    menu(page, "Closing page").select_option("3")
    assert axe_violations(page, axe_source) == []
    save(page).click()
    visible(page.get_by_role("dialog", name="Save this order?"))
    assert axe_violations(page, axe_source) == []
    page.goto(component_origin + ORDER_LOCKED)
    visible(page.get_by_text("The order is locked"))
    assert page.evaluate(LAYOUT) == layout
    listing = page.locator("#family-pages")
    assert listing.locator("select, button, [data-reorder-handle]").count() == 0
    rows = page.locator(".page-order-position").all_inner_texts()
    assert [row.split()[-1] for row in rows] == [
        *("first", "1", "2", "3", "4", "last", "last")
    ]
    assert axe_violations(page, axe_source) == []
    assert problems == []
