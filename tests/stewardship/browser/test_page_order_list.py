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
    OWN_ADDED,
    OWN_DELETED,
    OWN_FULL,
    OWN_NEW,
    OWN_REFUSED,
    OWN_TWO,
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
    '#page-order-form .panel-footer [type=submit]', '[data-page-order-usual]',
    '#own-page-add', '#page-order-outcome']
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
    dialog.get_by_role("button", name="Save").click()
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
def test_a_changed_and_an_ended_list_fit_and_pass_axe(
    page, component_origin, axe_source, scheme
):
    """UI-R-030 and UI-A-002 at 1366 px, with the review open too. Once the campaign
    has ended the list says so, and has numbers and no control."""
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
    visible(page.get_by_text("The campaign has ended"))
    assert page.evaluate(LAYOUT) == layout
    listing = page.locator("#family-pages")
    assert listing.locator("select, button, [data-reorder-handle]").count() == 0
    rows = page.locator(".page-order-position").all_inner_texts()
    assert [row.split()[-1] for row in rows] == [
        *("first", "1", "2", "3", "4", "last", "last")
    ]
    assert axe_violations(page, axe_source) == []
    assert problems == []


def add_page(page, role="link"):
    """Add a page: a link to its editor, or a held button at the most pages."""
    return page.get_by_role(role, name="Add a page")


def write(page, words):
    """Type ``words`` in the editor's writing area."""
    page.locator("[data-content-editor]").click()
    page.keyboard.type(words)


@EVERY
def test_a_page_is_added_in_the_editor(page, component_origin):
    """The title and the whole editor. A refusal is said at both and keeps what was
    typed; the review says what the page costs; and the applied page opens the list
    at its row, here with the most pages there can be."""
    from playwright.sync_api import expect

    answers = answer_reviews(
        page, component_origin, OWN_REFUSED, status=400, address=ORDER_POST
    )
    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    opener = add_page(page)
    expect(opener).to_have_accessible_description("2 of 5 pages of your own.")
    opener.click()
    page.wait_for_url("**" + OWN_NEW)
    tools = page.get_by_role("toolbar", name="Text tools")
    for name in ("Bold", "Heading", "Bulleted list", "Image", "Link", "Button"):
        visible(tools.get_by_role("button", name=name, exact=True))
    visible(tools.get_by_role("button", name="Placeholder"))
    assert tools.get_by_role("button", name="Form part").count() == 0
    review = page.get_by_role("button", name="Review the page")
    title = page.get_by_label("Title", exact=True)
    greyed(review)
    write(page, "Sing with us.")
    greyed(review)
    expect(review).to_have_accessible_description(re.compile("Type a title."))
    title.fill("Our new hall")
    assert review.is_enabled()
    review.click()
    visible(page.locator("#id_title_error"))
    has_attribute(title, "aria-invalid", "true")
    assert title.input_value() == "Our new hall"
    has_text(page.locator("[data-content-editor]"), "Sing with us.")
    title.fill("Parish picnic")
    page.unroute_all()
    answer_reviews(page, component_origin, OWN_ADDED, address=ORDER_POST)
    review.click()
    asked = page.get_by_role("dialog", name="Add this page?")
    visible(asked)
    visible(asked.get_by_text("one more press of Next"))
    after = asked.locator("ol").nth(1).locator("li").all_inner_texts()
    assert after[-3:] == ["Parish picnic", "Review and submit", "Thank you"]
    # Cancel goes back to the text.
    asked.get_by_role("button", name="Cancel").click()
    has_text(page.locator("[data-content-editor]"), "Sing with us.")
    review.click()
    asked.get_by_role("button", name="Add the page").click()
    page.wait_for_url("**" + OWN_FULL)
    has_text(
        page.locator("#page-order-outcome"), re.compile("^Page “Parish picnic” added")
    )
    focused(page.locator("#content-page-own_3"))
    # Now there are five, and the reason stands where the count stood.
    opener = add_page(page, "button")
    has_attribute(opener, "aria-disabled", "true")
    expect(opener).to_have_accessible_description(re.compile("^You have 5 pages"))
    opener.click(force=True)
    assert page.url.endswith(OWN_FULL)
    assert "title=Our+new+hall" in answers[0] and "own_" not in answers[0]
    # Nothing but the 400 of the refusal, which a browser may log.
    assert [each for each in problems if "400" not in str(each)] == []


@EVERY
def test_a_page_is_renamed_and_deleted_from_its_row(page, component_origin):
    """Rename opens with the title and waits for another; Cancel puts it back.
    Delete goes straight to its review. A built-in page has neither."""
    answers = answer_reviews(page, component_origin, OWN_DELETED, address=ORDER_POST)
    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    assert page.locator(".page-order-actions button").count() == 4
    rename = page.get_by_role("button", name="Rename Our new hall")
    rename.click()
    dialog = page.get_by_role("dialog", name="Rename Our new hall")
    title = dialog.get_by_label("Title")
    has_text(dialog.locator("h2"), "Rename Our new hall")
    assert title.input_value() == "Our new hall"
    review = dialog.get_by_role("button", name="Review the title")
    greyed(review)
    title.fill("Our hall")
    assert review.is_enabled()
    page.keyboard.press("Escape")
    hidden(dialog)
    focused(rename)
    rename.click()
    assert title.input_value() == "Our new hall"
    greyed(review)
    dialog.get_by_role("button", name="Cancel").click()
    page.get_by_role("button", name="Delete Our new hall").click()
    asked = page.get_by_role("dialog", name="Delete this page?")
    visible(asked.get_by_text("A deleted page cannot be restored."))
    visible(asked.get_by_text("The hall opens in spring.").first)
    assert "change=delete" in answers[0] and "page=own_1" in answers[0]
    asked.get_by_role("button", name="Delete").click()
    has_text(
        page.locator("#page-order-outcome"), re.compile("^Page “Our new hall” deleted")
    )
    assert problems == []


@CHROMIUM
def test_own_pages_wait_while_a_move_is_unsaved(page, component_origin):
    """A redraw would lose the move, so the buttons say what to do first; nothing
    moves as they change, and they come back with the saved order."""
    from playwright.sync_api import expect

    answers = answer_reviews(page, component_origin, OWN_DELETED, address=ORDER_POST)
    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    around = page.evaluate(AROUND)
    menu(page, "Our new hall").select_option("1")
    for name in ("Rename Our", "Delete Our"):
        button = page.get_by_role("button", name=name)
        has_attribute(button, "aria-disabled", "true")
        expect(button).to_have_accessible_description(
            "Before you rename or delete a page, save your moves or put them back."
        )
        button.click(force=True)
    assert page.locator("dialog[open]").count() == 0 and answers == []
    assert same_place(page.evaluate(AROUND), around)
    menu(page, "Our new hall").select_option("2")
    button = page.get_by_role("button", name="Delete Our")
    has_attribute(button, "aria-disabled", "false")
    assert problems == []


@CHROMIUM
@pytest.mark.parametrize(("width", "scheme"), [(1366, "dark"), (320, "light")])
def test_own_pages_fit_and_pass_axe(page, component_origin, axe_source, width, scheme):
    """UI-R-030 and UI-A-002: the full list, Rename, then Add a page and its review."""
    answer_reviews(page, component_origin, OWN_ADDED, address=ORDER_POST)
    wide = "document.documentElement.scrollWidth <= innerWidth"
    problems = open_page(page, component_origin, OWN_FULL, width=width, scheme=scheme)
    assert page.evaluate(wide) and axe_violations(page, axe_source) == []
    page.get_by_role("button", name="Rename Our new hall").click()
    visible(page.get_by_role("dialog", name="Rename Our new hall"))
    assert page.evaluate(wide) and axe_violations(page, axe_source) == []
    page.goto(component_origin + OWN_NEW)
    write(page, "Come along.")
    page.get_by_label("Title", exact=True).fill("Parish picnic")
    assert page.evaluate(wide) and axe_violations(page, axe_source) == []
    page.get_by_role("button", name="Review the page").click()
    visible(page.get_by_role("dialog", name="Add this page?"))
    assert page.evaluate(wide) and axe_violations(page, axe_source) == []
    assert problems == []
