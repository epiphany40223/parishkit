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
    ASK_NEW_REVIEW,
    BOX_LOCKED,
    BOX_MOVE_REVIEW,
    BOX_MOVED,
    BOX_OFF_REVIEW,
    ORDER,
    ORDER_LOCKED,
    ORDER_OWN,
    ORDER_POST,
    ORDER_REVIEW,
    OWN_ADDED,
    OWN_CLOSED,
    OWN_CLOSING,
    OWN_DELETED,
    OWN_EVERY,
    OWN_FULL,
    OWN_LOCKED,
    OWN_NEW,
    OWN_REFUSED,
    OWN_TWO,
)
from .review_helpers import answer_reviews
from .stepper_components import ADD_PAGE
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_content_pages import EXPECTED, LAYOUT
from .test_dialog_slow_answer import HELD, LEFT, SLOW, close_slow, hold_posts, in_view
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
# Add a page's words for an outcome nobody knows: a reload would lose the text.
LOOK = (
    "Look on Pages and emails, in another tab, whether the page is there. Your title "
    "and text stay here."
)
# Additional information is off here, so it isn't among them.
USUAL = ["welcome", *BUILT_IN[:3], "review", "thank_you"]
# The rows as they stand, and what the form would post for them.
SHOWN = "() => [...document.querySelectorAll('[data-page]')].map((r) => r.dataset.page)"
POSTED = """() => new FormData(document.getElementById('page-order-form'))
  .getAll('page')"""
# What a move must not move: the list's edges, its headings, Save and what
# follows the panel.
AROUND = """() => ['.page-order-head', '.page-order-rows',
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
    """The Save under the list; the boxes' panel has one too."""
    return page.locator("#page-order-form .panel-footer").first.get_by_role("button")


def boxes(page):
    """The panel of the three "cannot" boxes."""
    return page.get_by_role("group", name="“Cannot” boxes")


def box(page, name):
    """One box's switch."""
    name = f"{name}, on the form"
    return boxes(page).get_by_role("checkbox", name=name, exact=True)


def attend_page(page):
    """The menu of the page that "cannot attend Mass" is on."""
    return page.get_by_role("combobox", name="Page of Cannot attend Mass")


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
    assert closing.locator("option").all_inner_texts() == ["1", "2", "3"]
    for name in ("Welcome", "Review and submit", "Thank you"):
        assert menu(page, name).count() == 0
    around = page.evaluate(AROUND)
    closing.focus()
    closing.select_option("1")
    focused(closing)
    has_text(page.locator(SAID), "Closing page moved to position 1 of 3.")
    moved = ["welcome", "closing", "people", "financial"]
    assert page.evaluate(SHOWN) == [*moved, "review", "thank_you"]
    assert page.evaluate(POSTED) == moved[1:]
    assert menu(page, "Financial stewardship").input_value() == "3"
    assert same_place(page.evaluate(AROUND), around)
    save(page).click()
    dialog = page.get_by_role("dialog", name="Save this order?")
    visible(dialog)
    after = dialog.locator("ol").nth(1).locator("li").all_inner_texts()
    assert after[:3] == ["Welcome", "Closing page", "Family information and people"]
    assert after[4:] == ["Review and submit", "Thank you"]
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
    menu(page, "Closing page").select_option("3")
    has_text(page.locator(SAID), "Closing page moved to position 3 of 3.")
    assert page.evaluate("window.notReloaded")
    assert problems == []


@CHROMIUM
def test_a_drag_goes_past_no_page_that_stays_first_or_last(page, component_origin):
    """Its line, and the drop, stop below Welcome and above Review; a drop
    where the row already is changes nothing."""
    problems = open_page(page, component_origin, ORDER, width=1366)
    page.set_viewport_size({"width": 1366, "height": 1200})
    assert drag(page, "closing", "welcome", 0.2) == ["people", "before"]
    has_text(page.locator(SAID), "Closing page moved to position 1 of 3.")
    assert drag(page, "closing", "welcome", 0.2) is None
    assert drag(page, "closing", "thank_you", 0.8) == ["review", "before"]
    has_text(page.locator(SAID), "Closing page moved to position 3 of 3.")
    assert page.evaluate(SHOWN) == [
        *("welcome", "people", "financial", "closing", "review", "thank_you")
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
    has ended the list says so, and has numbers and no control; the boxes are greyed."""
    answer_reviews(page, component_origin, ORDER_REVIEW, address=ORDER_POST)
    layout = EXPECTED | {"heading": "Pages and emails"}
    problems = open_page(page, component_origin, ORDER_OWN, width=1366, scheme=scheme)
    assert page.evaluate(LAYOUT) == layout
    menu(page, "Closing page").select_option("3")
    assert axe_violations(page, axe_source) == []
    save(page).click()
    visible(page.get_by_role("dialog", name="Save this order?"))
    assert axe_violations(page, axe_source) == []
    page.goto(component_origin + ORDER_LOCKED)
    visible(page.get_by_text("The campaign has ended"))
    assert page.evaluate(LAYOUT) == layout
    listing = page.locator("#family-pages")
    usable = "select:enabled, input:enabled, button, [data-reorder-handle]"
    assert listing.locator(usable).count() == 0
    assert page.locator(".page-order-rows select").count() == 0
    rows = page.locator(".page-order-position").all_inner_texts()
    assert [row.split()[-1] for row in rows] == [
        *("first", "1", "2", "3", "last", "last")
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
        page.locator("#content-outcome-form"),
        re.compile("^Page “Parish picnic” added"),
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
def test_a_page_is_added_inside_the_campaign_wizard(page, component_origin):
    """Leaving asks before what was typed is lost; the review and its Apply are those
    outside the wizard, and lead back to the new row."""
    answer_reviews(page, component_origin, OWN_ADDED, address=ORDER_POST)
    problems = open_page(page, component_origin, ADD_PAGE, width=1366)
    page.get_by_label("Title", exact=True).fill("Parish picnic")
    write(page, "Sing with us.")
    page.locator("[data-campaign-step-back]").click()
    asks = page.get_by_role("dialog", name="Discard your changes and go back?")
    visible(asks)
    asks.get_by_role("button", name="Stay").click()
    hidden(asks)
    has_text(page.locator("[data-content-editor]"), "Sing with us.")
    page.get_by_role("button", name="Review the page").click()
    page.get_by_role("button", name="Add the page").click()
    page.wait_for_url("**" + OWN_FULL)
    focused(page.locator("#content-page-own_3"))
    assert problems == []


@EVERY
def test_a_page_is_renamed_and_deleted_from_its_row(page, component_origin):
    """Rename opens with the title and waits for another; Cancel puts it back.
    Delete goes straight to its review. Closing alone of the others has Delete."""
    answers = answer_reviews(page, component_origin, OWN_DELETED, address=ORDER_POST)
    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    assert page.get_by_role("button", name=re.compile("^Rename ")).count() == 2
    deletes = page.locator(".page-order-row").get_by_role("button", name="Delete ")
    assert deletes.count() == 3
    # One under the other.
    assert len({deletes.nth(n).bounding_box()["x"] for n in range(3)}) == 1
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
def test_closing_is_deleted_for_good(page, component_origin):
    """Its dialog says what an own page's says, and names no way back."""
    answers = answer_reviews(page, component_origin, OWN_CLOSING, address=ORDER_POST)
    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    page.get_by_role("button", name="Delete Closing page").click()
    asked = page.get_by_role("dialog", name="Delete this page?")
    visible(asked.get_by_text("A deleted page cannot be restored."))
    visible(asked.get_by_text("its text goes with it"))
    after = asked.locator("ol").nth(1).locator("li").all_inner_texts()
    assert "Closing page" not in after and "Our new hall" in after
    assert "page=closing" in answers[0] and "add it back" not in asked.inner_text()
    assert problems == []


@EVERY
@pytest.mark.parametrize("change", ["Delete", "Rename", "Save", "Add"])
def test_a_change_without_an_answer_says_so_on_the_page(page, component_origin, change):
    """Its review may be closed after a minute (#3785). The words then stand on the
    page at the control used, under its row in the list, and the same change is not
    sent again. A link no longer asks about an order that may have been saved. Add a
    page, here in the campaign wizard, keeps its text and asks for no reload."""
    fixture = {"Save": ORDER_REVIEW, "Add": OWN_ADDED}.get(change, OWN_DELETED)
    answer_reviews(page, component_origin, fixture, address=ORDER_POST)
    page.clock.install()
    address = ADD_PAGE if change == "Add" else OWN_TWO
    open_page(page, component_origin, address, width=1366)
    if change == "Save":
        menu(page, "Our new hall").select_option("1")
        opener = again = save(page)
    elif change == "Add":
        page.get_by_label("Title", exact=True).fill("Parish picnic")
        write(page, "Sing with us.")
        opener = again = page.get_by_role("button", name="Review the page")
    else:
        opener = again = page.get_by_role("button", name=f"{change} Our new hall")
    if change == "Rename":
        opener.click()
        page.locator("dialog[open]").get_by_label("Title").fill("Our hall")
        again = page.get_by_role("button", name="Review the title")
    again.click()
    review = page.locator("#own-page-add-review, #page-order-review")
    visible(review)
    held = hold_posts(page)
    review.locator("[data-confirm-accept]").click()
    left = LEFT
    if change == "Add":
        close_slow(page, held, f"{SLOW.split('.')[0]}. {LOOK}")
        left = f"{LEFT.split('.')[0]}. {LOOK}"
    else:
        close_slow(page, held)
    focused(opener)
    note = page.locator("main [data-in-place-error]", has_text=left)
    visible(note)
    in_view(note)
    if change in ("Delete", "Rename"):
        row = page.locator('[data-page="own_1"]')
        assert row.locator("> [data-in-place-error]").count() == 1
        assert note.bounding_box()["width"] > 0.9 * row.bounding_box()["width"]
    opener.click()
    if change == "Rename":
        page.locator("dialog[open]").get_by_label("Title").fill("Our hall")
        again.click()
        visible(page.locator("dialog[open]").get_by_text(HELD))
    page.clock.run_for(1_000)
    hidden(review)
    assert len(held) == 1
    if change == "Add":
        assert "Reload" not in note.inner_text() and "reload" not in note.inner_text()
        page.locator("[data-campaign-step-back]").click()
        visible(page.get_by_role("dialog", name="Discard your changes and go back?"))
        page.get_by_role("button", name="Stay").click()
        has_text(page.locator("[data-content-editor]"), "Sing with us.")
    if change == "Save":
        page.route("**/content-edit", lambda route: route.fulfill(body="<p>The editor"))
        page.get_by_role("link", name="Our new hall").click()
        visible(page.get_by_text("The editor"))


@EVERY
def test_a_page_that_stays_says_why(page, component_origin, axe_source):
    """By pointer or key, in a note over the page; nothing moves as it opens."""
    from playwright.sync_api import expect

    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    required = page.locator("[data-page] .page-order-required")
    assert required.count() == 5
    around = page.evaluate(AROUND)
    for name, words in (
        ("welcome", "Every form starts with this page."),
        ("financial", "Switch it off there to remove it."),
    ):
        button = page.locator(f'[data-page="{name}"]').get_by_role(
            "button", name="More information"
        )
        expect(button).to_have_accessible_description(re.compile("^Required "))
        button.focus()
        page.keyboard.press("Enter")
        tip = page.locator(f"#page-required-why-{name}")
        visible(tip)
        assert words in tip.inner_text()
        assert same_place(page.evaluate(AROUND), around)
        assert axe_violations(page, axe_source) == []
        page.keyboard.press("Escape")
        hidden(tip)
        focused(button)
    fixed = page.locator(".page-order-fixed").all_inner_texts()
    assert fixed == ["Always first", "Always next to last", "Always last"]
    assert problems == []


@CHROMIUM
def test_a_page_that_is_switched_off_says_so_under_the_list(page, component_origin):
    """Under the list, not in it, with its setting's link until that is locked. A
    deleted Closing is nowhere, and with nothing switched off there is no heading."""
    problems = open_page(page, component_origin, OWN_CLOSED, width=1366)
    assert page.locator('[data-page="closing"], [data-page="additional"]').count() == 0
    assert page.get_by_text("Closing").count() == 0
    group = page.get_by_role("group", name="Switched off in Campaign settings")
    lines = group.get_by_role("listitem").all_inner_texts()
    assert [line.split(" — ")[0] for line in lines] == ["Additional information"]
    settings = group.get_by_role("link", name="Campaign settings")
    has_attribute(settings, "href", "/admin/campaign/settings/")
    page.goto(component_origin + OWN_LOCKED)
    visible(group.get_by_text("can't change once the campaign is scheduled or live"))
    assert group.get_by_role("link").count() == 0
    page.goto(component_origin + OWN_EVERY)
    assert page.locator('[data-page="additional"]').count() == 1
    assert group.count() == 0
    assert problems == []


@EVERY
def test_a_link_asks_before_an_unsaved_move_is_lost(page, component_origin, axe_source):
    """A link in the list and one under it. Stay keeps the move and gives
    the link focus; an unmoved list, or one moved back, asks nothing."""
    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    page.route("**/content-edit", lambda route: route.fulfill(body="<p>The editor"))
    menu(page, "Our new hall").select_option("1")
    dialog = page.get_by_role("dialog", name="Leave without saving your changes?")
    for link in (
        page.get_by_role("link", name="Our new hall"),
        page.get_by_role("link", name="Campaign settings"),
    ):
        link.click()
        visible(dialog)
        focused(dialog.get_by_role("button", name="Stay"))
        assert axe_violations(page, axe_source) == []
        page.keyboard.press("Escape")
        hidden(dialog)
        focused(link)
    assert menu(page, "Our new hall").input_value() == "1"
    page.get_by_role("link", name="Our new hall").click()
    dialog.get_by_role("button", name="Leave without saving").click()
    visible(page.get_by_text("The editor"))
    page.goto(component_origin + OWN_TWO)
    menu(page, "Our new hall").select_option("1")
    menu(page, "Our new hall").select_option("2")
    page.get_by_role("link", name="Our new hall").click()
    visible(page.get_by_text("The editor"))
    assert problems == []


@CHROMIUM
def test_own_pages_wait_while_a_move_is_unsaved(page, component_origin):
    """A redraw would lose the move, so the buttons say what to do first; nothing
    moves as they change, and they come back with the saved order. Add a page asks
    first, as every link does."""
    from playwright.sync_api import expect

    answers = answer_reviews(page, component_origin, OWN_DELETED, address=ORDER_POST)
    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    around = page.evaluate(AROUND)
    menu(page, "Our new hall").select_option("1")
    for name in ("Rename Our", "Delete Our"):
        button = page.get_by_role("button", name=name)
        has_attribute(button, "aria-disabled", "true")
        expect(button).to_have_accessible_description(
            "Before you rename or delete a page, save your changes or put them back."
        )
        button.click(force=True)
    assert page.locator("dialog[open]").count() == 0 and answers == []
    assert same_place(page.evaluate(AROUND), around)
    add_page(page).click()
    asked = page.get_by_role("dialog", name="Leave without saving your changes?")
    visible(asked)
    asked.get_by_role("button", name="Stay").click()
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


# What a switch must not move: every row and button of both panels. A hidden input
# has no place: its box is 0, whatever the scrolling.
ALL_AROUND = """() => [...document.querySelectorAll(
    '#family-pages .panel, .page-order-row:not([hidden]), .form-boxes-row, '
    + '.form-boxes-row > :not([type=hidden]), '
    + '#family-pages .panel-footer button, #page-order-outcome')]
  .flatMap((node) => {
    const box = node.getBoundingClientRect();
    return [box.left + scrollX, box.top + scrollY,
            box.right + scrollX, box.bottom + scrollY];
  })"""


@EVERY
def test_a_box_is_switched_off_in_its_own_panel(page, component_origin):
    """By keyboard; nothing moves, either Save is ready, Rename and Delete wait, and
    the review says what it means without comparing the pages. A box put back asks
    nothing, and somebody who only orders pages has Save where it was."""
    from playwright.sync_api import expect

    answers = answer_reviews(page, component_origin, BOX_OFF_REVIEW, address=ORDER_POST)
    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    saves = page.locator("#page-order-form").get_by_role("button", name="Save")
    assert saves.count() == 3
    for each in saves.all():
        greyed(each)
        expect(each).to_have_accessible_description(
            "Move a page, or change a box or a question, to save."
        )
    around = page.evaluate(ALL_AROUND)
    give = box(page, "Cannot contribute financially")
    expect(give).to_have_accessible_description(
        "While it is off, each Family has to fill in a pledge. 0 is allowed."
    )
    give.focus()
    page.keyboard.press("Space")
    expect(give).not_to_be_checked()
    focused(give)
    assert saves.first.is_enabled() and saves.last.is_enabled()
    for hint in page.locator(".form-boxes-hint").all():
        hidden(hint)
    held = page.get_by_role("button", name="Delete Our new hall")
    has_attribute(held, "aria-disabled", "true")
    expect(held).to_have_accessible_description(re.compile("save your changes"))
    assert same_place(page.evaluate(ALL_AROUND), around)
    page.keyboard.press("Space")
    greyed(saves.last)
    has_attribute(held, "aria-disabled", "false")
    page.keyboard.press("Space")
    saves.last.click()
    dialog = page.get_by_role("dialog", name="Save the boxes?")
    visible(dialog.get_by_text("have to fill in a pledge"))
    assert dialog.locator("ol").count() == 0
    dialog.get_by_role("button", name="Cancel").click()
    focused(saves.last)
    sent = answers[0]
    assert "box=cannot_attend&" in sent and "box=cannot_give" not in sent
    assert sent.count("box_offered=") == 3 and "attend_page=welcome" in sent
    assert problems == []


@EVERY
def test_the_box_goes_to_another_page_only_while_it_is_on(page, component_origin):
    """Its menu waits while the box is off, and keeps its place and its choice."""
    from playwright.sync_api import expect

    answer_reviews(page, component_origin, BOX_MOVE_REVIEW, address=ORDER_POST)
    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    menu_of = attend_page(page)
    assert menu_of.locator("option").all_inner_texts() == [
        "Welcome",
        "Family information",
        "Our new hall",
        "Financial stewardship",
        "Closing page",
        "Thank you from the food pantry",
    ]
    around = page.evaluate(ALL_AROUND)
    attend = box(page, "Cannot attend Mass")
    menu_of.select_option("own_1")
    assert save(page).is_enabled()
    attend.uncheck()
    expect(menu_of).to_be_disabled()
    attend.check()
    expect(menu_of).to_be_enabled()
    assert menu_of.input_value() == "own_1" and save(page).is_enabled()
    assert same_place(page.evaluate(ALL_AROUND), around)
    page.get_by_role("link", name="Our new hall").click()
    asked = page.get_by_role("dialog", name="Leave without saving your changes?")
    visible(asked)
    asked.get_by_role("button", name="Stay").click()
    save(page).click()
    dialog = page.get_by_role("dialog", name="Save the boxes?")
    visible(dialog.get_by_text("taken out of the text of “Welcome”"))
    dialog.get_by_role("button", name="Save").click()
    has_text(page.locator("#page-order-outcome"), re.compile("^“Cannot” boxes changed"))
    assert problems == []


# The lines that say what was applied: the tab's own, then one under each panel.
LINES = """() => [...document.querySelectorAll('#family-pages .review-outcome')]
  .filter((line) => line.textContent).map((line) => line.id)"""
# What ui-v1.js keeps for the page that an editor returns to.
RETURN = """([path, focus, text]) => sessionStorage.setItem('pk-review-outcome',
  JSON.stringify({path, id: 'content-outcome-form', text, focus,
                  at: Date.now()}))"""


# What can be seen of the line over the tab: whether it covers the panel's width, and
# the space from it to the shell's top bar, when there is one, and to an element,
# which may end below the window.
SEEN = """(node) => {
  const line = document.getElementById('content-outcome-form');
  const box = line.getBoundingClientRect();
  const bar = document.querySelector('.topbar')?.getBoundingClientRect();
  const panel = document.querySelector('.page-order .panel').getBoundingClientRect();
  const middle = (box.top + box.bottom) / 2;
  return {
    onTop: [box.left + 2, panel.right - 2].every(
      (x) => document.elementFromPoint(x, middle) === line),
    bar: box.top - (bar && bar.height ? bar.bottom : 0),
    gap: node.getBoundingClientRect().top - box.bottom,
    below: node.getBoundingClientRect().bottom - innerHeight,
  };
}"""
# How far the list and the window move when the line's words go.
MOVED = """() => {
  const line = document.getElementById('content-outcome-form');
  const place = () => [scrollY,
    document.querySelector('.page-order-rows').getBoundingClientRect().top];
  const before = place();
  line.textContent = '';
  const after = place();
  return after.map((value, index) => Math.abs(value - before[index]));
}"""


@EVERY
@pytest.mark.parametrize(
    ("address", "width"),
    [
        (OWN_TWO, 1366),
        (OWN_FULL, 1366),
        (OWN_EVERY, 1366),
        (BOX_LOCKED, 1366),
        (OWN_FULL, 390),
    ],
)
@pytest.mark.parametrize("slot", ["welcome", "own_2", "thank_you"])
def test_an_editors_change_is_said_in_view(
    page, component_origin, address, width, slot
):
    """#4493, before and after go-live, in the window of a small laptop and of a phone:
    after a save of the first, a middle or the last row, the line and the row with focus
    are both in view, neither over the other, and one line says it."""
    # From another page: a reload would put back where the page was scrolled to.
    problems = open_page(page, component_origin, ORDER_LOCKED, width=width)
    page.set_viewport_size({"width": width, "height": 650})
    said = "Family welcome changed. Applied at 3:04 PM."
    page.evaluate(RETURN, [address, f"content-page-{slot}", said])
    page.goto(component_origin + address)
    line = page.locator("#content-outcome-form")
    row = page.locator(f"#content-page-{slot}")
    has_text(line, said)
    focused(row)
    painted(page)
    in_view(line)
    assert page.evaluate(LINES) == ["content-outcome-form"]
    seen = row.evaluate(SEEN)
    assert seen["onTop"] and seen["bar"] >= 0 and seen["gap"] > 0, seen
    assert seen["below"] <= 0, seen
    # A control further up that takes focus stops clear of the line.
    link = page.locator("#content-page-welcome a")
    link.focus()
    painted(page)
    in_view(link)
    assert link.evaluate(SEEN)["gap"] > 0
    # Its place in the page is its own: the words moved nothing.
    page.evaluate("() => scrollTo(0, document.documentElement.scrollHeight)")
    painted(page)
    assert max(page.evaluate(MOVED)) < 1
    assert problems == []


@EVERY
@pytest.mark.parametrize(
    ("address", "panel"),
    [
        (BOX_MOVED, "order"),
        (BOX_LOCKED, "order"),
        (BOX_MOVED, "boxes"),
        (BOX_MOVED, "questions"),
    ],
)
def test_a_change_is_said_under_the_save_that_was_pressed(
    page, component_origin, address, panel
):
    """#4493: the line under that panel, in view, takes focus, and the page doesn't
    move; an earlier line goes with the redraw."""
    fixture = {"order": ORDER_REVIEW, "boxes": BOX_OFF_REVIEW}.get(
        panel, ASK_NEW_REVIEW
    )
    answer_reviews(page, component_origin, fixture, address=ORDER_POST)
    problems = open_page(page, component_origin, address, width=1366)
    page.set_viewport_size({"width": 1366, "height": 768})
    page.evaluate(RETURN, [address, "content-page-welcome", "Family welcome changed."])
    page.reload()
    has_text(page.locator("#content-outcome-form"), "Family welcome changed.")
    if panel == "order":
        menu(page, "Our new hall").select_option("1")
        pressed = save(page)
    else:
        pressed = page.locator(f"button[name=save][value={panel}]")
    if panel == "boxes":
        box(page, "Cannot attend Mass").uncheck()
    if panel == "questions":
        page.get_by_role("button", name="Add a question").click()
        new = page.locator('[data-question="1"]')
        new.get_by_label("Question", exact=True).fill("How do you come?")
        new.get_by_label("Choice 1", exact=True).fill("By car")
        new.get_by_label("Choice 2", exact=True).fill("On foot")
    pressed.evaluate("node => node.scrollIntoView({block: 'center'})")
    painted(page)
    place = pressed.bounding_box()
    pressed.click()
    dialog = page.locator("#page-order-review")
    visible(dialog)
    dialog.locator("[data-confirm-accept]").click()
    hidden(dialog)
    line = page.locator(f"#page-{panel}-outcome")
    has_text(line, re.compile(r" changed\. Applied at"))
    focused(line)
    painted(page)
    in_view(line)
    assert page.evaluate(LINES) == [f"page-{panel}-outcome"]
    # The sample's next state has no question, so its page is shorter.
    if panel != "questions":
        assert same_place(pressed.bounding_box(), place)
    # No line stands under a panel that has no Save.
    assert page.locator("#family-pages .review-outcome").count() == (
        2 if address == BOX_LOCKED else 4
    )
    assert problems == []


@EVERY
def test_enter_in_a_panel_presses_its_own_save(page, component_origin):
    """#4493: not the first Save of the form, which is the list's."""
    answers = answer_reviews(page, component_origin, BOX_OFF_REVIEW, address=ORDER_POST)
    problems = open_page(page, component_origin, OWN_TWO, width=1366)
    give = box(page, "Cannot contribute financially")
    give.focus()
    # Nothing to save yet.
    page.keyboard.press("Enter")
    page.keyboard.press("Space")
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name="Save the boxes?")
    visible(dialog)
    assert len(answers) == 1 and "save=boxes" in answers[0]
    dialog.get_by_role("button", name="Cancel").click()
    focused(page.locator("button[name=save][value=boxes]"))
    assert problems == []


@CHROMIUM
def test_the_page_of_the_box_has_no_delete(page, component_origin):
    """It says Required, with what to do, and can still be renamed."""
    problems = open_page(page, component_origin, BOX_MOVED, width=1366)
    row = page.locator('[data-page="own_1"]')
    assert row.get_by_role("button", name="Delete Our new hall").count() == 0
    visible(row.get_by_role("button", name="Rename Our new hall"))
    row.get_by_role("button", name="More information").click()
    visible(row.get_by_text("first choose another page for that box"))
    assert attend_page(page).input_value() == "own_1"
    assert not box(page, "Cannot contribute financially").is_checked()
    assert problems == []


@CHROMIUM
@pytest.mark.parametrize(("width", "scheme"), [(1366, "light"), (320, "dark")])
def test_the_boxes_fit_and_pass_axe_open_and_locked(
    page, component_origin, axe_source, width, scheme
):
    """UI-R-030 and UI-A-002. After go-live the boxes are greyed with the reason, no
    second Save stands there, and the pages still move."""
    from playwright.sync_api import expect

    answer_reviews(page, component_origin, BOX_MOVE_REVIEW, address=ORDER_POST)
    wide = "document.documentElement.scrollWidth <= innerWidth"
    problems = open_page(page, component_origin, BOX_MOVED, width=width, scheme=scheme)
    assert page.evaluate(wide) and axe_violations(page, axe_source) == []
    # "Page:" stands where the columns have no headings, and is spoken anyway.
    words = page.locator(".form-boxes-word")
    assert words.count() == 3
    for at in range(3):
        assert words.nth(at).is_visible() is (width == 320)
    box(page, "Cannot attend Mass").uncheck()
    assert axe_violations(page, axe_source) == []
    save(page).click()
    visible(page.get_by_role("dialog", name="Save the boxes?"))
    assert page.evaluate(wide) and axe_violations(page, axe_source) == []
    page.goto(component_origin + BOX_LOCKED)
    assert page.evaluate(wide) and axe_violations(page, axe_source) == []
    controls = boxes(page).locator("input:not([type=hidden]), select")
    assert controls.count() == 4
    for at in range(4):
        expect(controls.nth(at)).to_be_disabled()
        expect(controls.nth(at)).to_have_accessible_description(
            "These boxes can't change once the campaign is scheduled or live."
        )
    assert boxes(page).get_by_role("button").count() == 0
    visible(boxes(page).get_by_text("each Family has to fill in a pledge"))
    menu(page, "Our new hall").select_option("1")
    assert save(page).is_enabled()
    assert problems == []
