"""The Blocks list of New and Edit report email (#3279, UI-R-019).

A block moves by its Position menu or, with a mouse or a pen, by its drag
handle (the family's reorder.js, whose own behaviour is
test_share_options_table.py's); a block that stays last has neither, and no
other goes after it. The order posted is the order shown, and a block's own
fields keep what they hold. ``EDIT_BLOCKS`` has every block; the blocks'
options themselves are test_report_email_editor.py's.
"""

from urllib.parse import parse_qs

import pytest

from .keyboard import tab_to_next
from .report_email_editor_components import (
    BLOCKS,
    EDIT,
    EDIT_BLOCKS,
    NEW,
    NEW_GROUPS_REFUSED,
    review_answer,
)
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import (
    eventually,
    focused,
    has_text,
    hidden,
    painted,
    recorded,
    same_place,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
LAST = BLOCKS[-1]
MOVABLE = BLOCKS[:-1]
SAID = "[data-block-said]"
POST = "/admin/reports/report-emails/new/"
# Each row on show: its block, what its menu says and the places it offers.
ROWS = """() => [...document.querySelectorAll('#report-blocks > li')].map((row) => {
  const menu = row.querySelector('select');
  return [row.dataset.block, menu && menu.selectedOptions[0].textContent,
          menu && menu.options.length];
})"""
# The form's own order of blocks, and what their fields hold.
POSTED = """() => {
  const data = new FormData(document.getElementById('report-email-form'));
  return {block: data.getAll('block'), charts: data.getAll('charts'),
          days: data.getAll('days_shown'), digest: data.getAll('base_digest'),
          names: [...new Set(data.keys())].sort()};
}"""
# What a block moving must not move: the list's edges, the headings above it,
# and the status line, Add a block and everything below.
AROUND = """() => ['.report-blocks-head', '#report-blocks', '[data-block-said]',
    '#report-add-block', '#report-content_required', '#report-section-intro']
  .map((name) => document.querySelector(name)).filter((node) => node.checkVisibility())
  .flatMap((node) => {
    const box = node.getBoundingClientRect();
    return [box.left + scrollX, box.top + scrollY, box.bottom + scrollY];
  })"""


def open_editor(page, origin, path, **options):
    """``open_page``, with the Introduction's plain text, which the server
    generates from its HTML, answered here."""
    page.route(
        origin + "/admin/content/plain-text",
        lambda route: route.fulfill(json={"text": ""}),
    )
    return open_page(page, origin, path, **options)


def can_review(page, enabled):
    """Review changes is available only while the form differs from what is
    saved."""
    from playwright.sync_api import expect

    button = page.get_by_role("button", name="Review changes", exact=True)
    expect(button).to_be_enabled(enabled=enabled)


def row_of(page, key):
    """Block ``key``'s row."""
    return page.locator(f'#report-blocks > [data-block="{key}"]')


def position(page, key):
    """Block ``key``'s Position menu."""
    return page.locator(f"#report-position-{key}")


def moved(items, start, end):
    """``items`` with the one at ``start`` moved to ``end``."""
    items = list(items)
    items.insert(end, items.pop(start))
    return items


def in_order(page, expected):
    """Assert that the list shows ``expected``, posts it in that order, and
    that each movable block's menu says its place of those it may take."""
    places = [key for key in expected if key != LAST]
    assert page.evaluate(ROWS) == [
        [key, None, None]
        if key == LAST
        else [key, str(places.index(key) + 1), len(places)]
        for key in expected
    ]
    assert page.evaluate(POSTED)["block"] == list(expected)


def count_said(page):
    """Note each thing the status line says from now on (``window.heard``)."""
    page.locator(SAID).evaluate(
        """(line) => {
          window.heard = [];
          new MutationObserver(() => window.heard.push(line.textContent))
            .observe(line, {childList: true, characterData: true, subtree: true});
        }"""
    )


def press_handle(page, key):
    """Press block ``key``'s drag handle, in view; returns its middle's x."""
    handle = row_of(page, key).locator("[data-reorder-handle]")
    handle.scroll_into_view_if_needed()
    painted(page)
    box = handle.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    return box["x"] + box["width"] / 2


def drag_to(page, x, key, part):
    """Move the pressed pointer to ``part`` of block ``key``'s height (past
    1, below it)."""
    box = row_of(page, key).bounding_box()
    page.mouse.move(x, box["y"] + box["height"] * part, steps=8)


def line(page):
    """The block the drop line stands by and on which side, or None, once
    the page has drawn."""
    painted(page)
    return page.evaluate(
        """() => {
          const row = document.querySelector('[data-reorder-drop]');
          return row && [row.dataset.block, row.getAttribute('data-reorder-drop')];
        }"""
    )


def add_block(page, key):
    """Add block ``key`` with Add a block."""
    page.get_by_label("Add a block").select_option(key)
    page.get_by_role("button", name="Add", exact=True).last.click()


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 1366])
def test_the_list_fits_and_passes_axe(
    page, component_origin, axe_source, width, scheme
):
    """Every block at phone and desktop width: no sideways scroll, no
    accessibility violation, and the drag handle only where a mouse is."""
    problems = open_editor(
        page, component_origin, EDIT_BLOCKS, width=width, scheme=scheme
    )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert axe_violations(page, axe_source) == []
    handles = page.locator("#report-blocks [data-reorder-handle]")
    assert handles.count() == len(MOVABLE)
    assert handles.first.is_visible() == (width == 1366)
    # The column's heading where there is room, each menu's own label where
    # the rows stack.
    label = page.locator(f'label[for="report-position-{MOVABLE[0]}"]')
    assert page.locator(".report-blocks-head").is_visible() == (width == 1366)
    assert (label.bounding_box()["width"] > 40) == (width < 1366)
    in_order(page, BLOCKS)
    assert problems == []


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_choosing_a_position_moves_the_block_at_once(page, component_origin, width):
    """The block goes where it was told and the rest renumber; focus stays on
    its menu, the move is said once, nothing around the list moves, and every
    block's fields keep what they hold. Choosing the old place undoes it."""
    problems = open_editor(page, component_origin, EDIT_BLOCKS, width=width)
    page.set_viewport_size({"width": width, "height": 4000})
    can_review(page, False)
    count_said(page)
    start = page.evaluate(POSTED)
    around, top = page.evaluate(AROUND), page.evaluate("scrollY")
    # The longest name, so its words wrap most on a phone.
    menu = position(page, "additional_information")
    menu.focus()
    menu.select_option(label="2")
    expected = moved(BLOCKS, 4, 1)
    in_order(page, expected)
    focused(menu)
    assert page.evaluate("heard") == [
        "Open additional information requests moved to position 2 of 5."
    ]
    assert page.evaluate("scrollY") == top
    assert same_place(page.evaluate(AROUND), around)
    # The same fields, in the new order: the menu posts nothing.
    assert page.evaluate(POSTED) == start | {"block": expected}
    assert start["charts"] == ["first_submissions", "pledges"]
    assert start["days"] == ["7"]
    can_review(page, True)
    menu.select_option(label="5")
    in_order(page, BLOCKS)
    focused(menu)
    can_review(page, False)
    assert problems == []


def test_review_and_preview_send_the_order_shown(page, component_origin):
    """Preview and Review each post the blocks as the list shows them, with
    their options and the version the page was drawn from, which is how the
    server refuses an older tab."""
    sent = []

    def answer(route):
        """Keep what the form posted, and answer with a review."""
        sent.append(parse_qs(route.request.post_data))
        route.fulfill(status=200, body=review_answer(), content_type="text/html")

    page.route(component_origin + POST, answer)
    open_editor(page, component_origin, EDIT_BLOCKS, width=1366)
    page.get_by_label("Days shown").fill("9")
    position(page, "day_by_day").select_option(label="1")
    expected = moved(BLOCKS, 3, 0)
    for name in ("Preview", "Review changes"):
        page.get_by_role("button", name=name, exact=True).click()
        recorded(page, sent, 1)
        fields = sent.pop()
        assert fields["block"] == expected
        assert fields["days_shown"] == ["9"]
        assert fields["charts"] == ["first_submissions", "pledges"]
        assert fields["base_digest"] == ["0" * 64]
        dialog = page.locator("dialog[open]")
        visible(dialog)
        page.keyboard.press("Escape")
        eventually(page, "document.querySelector('dialog[open]') === null")


def test_a_block_takes_its_fields_and_refusals_with_it(page, component_origin):
    """Typing, unticked boxes and a live refusal go with their block, whether
    it moves or others move past it."""
    problems = open_editor(page, component_origin, EDIT_BLOCKS, width=1366)
    days = page.get_by_label("Days shown")
    days.fill("3")
    charts = page.get_by_role("group", name="Charts")
    for name in ("First submissions of the day", "Effective annual pledges"):
        charts.get_by_label(name).uncheck()
    words = row_of(page, "participation_charts").get_by_text(
        "Choose at least one chart."
    )
    visible(words.last)
    position(page, "participation_charts").select_option(label="1")
    position(page, "campaign_totals").select_option(label="5")
    assert page.evaluate(POSTED)["charts"] == []
    assert page.evaluate(POSTED)["days"] == ["3"]
    visible(words.last)
    assert charts.get_by_role("checkbox").first.get_attribute("aria-invalid") == "true"
    charts.get_by_label("Cumulative participating Families").check()
    eventually(page, "document.getElementById('report-charts_error').hidden")
    in_order(
        page,
        [
            "participation_charts",
            "response_funnel",
            "day_by_day",
            "additional_information",
            "campaign_totals",
            LAST,
        ],
    )
    assert problems == []


@pytest.mark.parametrize(
    ("key", "target", "part", "mark", "end"),
    [
        ("additional_information", "response_funnel", 0.1, ["response_funnel"], 1),
        ("campaign_totals", "day_by_day", 0.9, ["additional_information"], 3),
        # Dropped on the block that stays last, or below the whole list, it
        # goes before that block.
        ("day_by_day", LAST, 0.9, [LAST], 4),
        ("campaign_totals", LAST, 1.6, [LAST], 4),
    ],
)
def test_a_handle_drags_its_block(page, component_origin, key, target, part, mark, end):
    """A line shows where the block would go, never after the one that stays
    last; dropped, it goes there, the rest renumber and it is said once.
    Focus stays in the field in use, its value too, and nothing around
    moves."""
    problems = open_editor(page, component_origin, EDIT_BLOCKS, width=1366)
    page.set_viewport_size({"width": 1366, "height": 4000})
    count_said(page)
    days = page.get_by_label("Days shown")
    days.focus()
    can_review(page, False)
    around = page.evaluate(AROUND)
    x = press_handle(page, key)
    drag_to(page, x, target, part)
    assert line(page) == [*mark, "before"]
    assert same_place(page.evaluate(AROUND), around)
    in_order(page, BLOCKS)
    page.mouse.up()
    in_order(page, moved(BLOCKS, BLOCKS.index(key), end))
    assert line(page) is None
    name = row_of(page, key).locator(".report-block-label").inner_text()
    assert page.evaluate("heard") == [f"{name} moved to position {end + 1} of 5."]
    focused(days)
    assert page.evaluate(POSTED)["days"] == ["7"]
    assert same_place(page.evaluate(AROUND), around)
    can_review(page, True)
    assert problems == []


def test_a_block_stays_last(page, component_origin):
    """The block that stays last says so, with no menu and no handle. The
    others offer the places before it; the last of those is above it, and a
    drag from there past it has nowhere to go. The shared move keeps to the
    same limit whatever a page asks."""
    problems = open_editor(page, component_origin, EDIT_BLOCKS, width=1366)
    page.set_viewport_size({"width": 1366, "height": 4000})
    last = row_of(page, LAST)
    visible(last.get_by_text("Always last"))
    visible(last.get_by_text("This block always follows the dashboard button."))
    assert last.locator("select, [data-reorder-handle]").count() == 0
    position(page, "campaign_totals").select_option(label="5")
    in_order(page, moved(BLOCKS, 0, 4))
    has_text(page.locator(SAID), "Campaign totals moved to position 5 of 5.")
    count_said(page)
    x = press_handle(page, "campaign_totals")
    drag_to(page, x, LAST, 1.6)
    assert page.locator("[data-reorder-dragging]").count() == 1
    assert line(page) is None
    page.mouse.up()
    assert page.evaluate("heard") == []
    in_order(page, moved(BLOCKS, 0, 4))
    shown = page.evaluate(
        """() => {
          const list = document.getElementById('report-blocks');
          ParishKitReorder.move(list.children[0], null);
          return [...list.children].map((row) => row.dataset.block);
        }"""
    )
    assert shown == [*moved(moved(BLOCKS, 0, 4), 0, 4)]
    assert problems == []


def test_the_list_works_by_keyboard_alone(page, component_origin):
    """Tab goes from a block's Position to its own fields and its Remove,
    never to the handle or the block that stays last; each names its block."""
    from playwright.sync_api import expect

    problems = open_editor(page, component_origin, EDIT_BLOCKS, width=1366)
    position(page, "day_by_day").focus()
    active = page.locator(":focus")
    for number, name in enumerate(
        (
            "Position of Day by day table",
            "Days shown",
            "Remove Day by day table",
            "Position of Open additional information requests",
            "Remove Open additional information requests",
            "Remove Compared with past campaigns",
        )
    ):
        if number:
            tab_to_next(page)
        expect(active).to_have_accessible_name(name)
    # Removing the last row sends focus to Add a block.
    page.keyboard.press("Enter")
    focused(page.get_by_label("Add a block"))
    has_text(page.locator(SAID), "Compared with past campaigns removed.")
    assert problems == []


def test_a_tall_block_moved_out_of_view_is_followed(page, component_origin):
    """In a window shorter than the block, the page follows the menu in use,
    which stays in view and in focus."""
    problems = open_editor(page, component_origin, EDIT_BLOCKS, width=390)
    page.set_viewport_size({"width": 390, "height": 260})
    menu = position(page, "participation_charts")
    for place in ("5", "1"):
        menu.scroll_into_view_if_needed()
        menu.focus()
        menu.select_option(label=place)
        focused(menu)
        painted(page)
        assert menu.evaluate(
            "(menu) => { const box = menu.getBoundingClientRect();"
            " const at = document.elementFromPoint(box.x + 8, box.y + 8);"
            " return box.top >= 0 && box.bottom <= innerHeight && at === menu; }"
        )
    assert problems == []


def test_blocks_are_added_and_removed_in_place(page, component_origin):
    """Add a block puts one at the end, before the one that stays last, and
    Remove offers it again; every menu follows. While every block is in, the
    reason Add a block is unavailable stays, whatever else is said."""
    problems = open_editor(page, component_origin, EDIT_BLOCKS, width=1366)
    reason = page.locator("[data-block-reason]")
    full = "Every block is in the report already; each block is in it at most once."
    has_text(reason, full)
    position(page, "response_funnel").select_option(label="1")
    has_text(reason, full)
    assert page.get_by_label("Add a block").is_disabled()
    # A screen reader hears the line: it is a live region all along.
    assert page.get_by_role("status").and_(page.locator(SAID)).count() == 1
    page.get_by_role("button", name="Remove Response funnel").click()
    has_text(page.locator(SAID), "Response funnel removed.")
    focused(page.get_by_role("button", name="Remove Campaign totals"))
    has_text(reason, "")
    in_order(page, [key for key in BLOCKS if key != "response_funnel"])
    add_block(page, "response_funnel")
    has_text(page.locator(SAID), "Response funnel added.")
    focused(page.get_by_role("button", name="Remove Response funnel"))
    in_order(page, [*moved(MOVABLE, 1, 4), LAST])
    has_text(reason, full)
    # The copied row moves as the drawn ones do.
    position(page, "response_funnel").select_option(label="2")
    in_order(page, BLOCKS)
    can_review(page, False)
    assert problems == []


def test_start_from_clears_what_was_said(page, component_origin):
    """Start from draws another list, so what was said of the old one goes."""
    page.goto(component_origin + NEW)
    start = page.get_by_role("group", name="Start from")
    start.get_by_role("radio", name="Weekly report").check()
    menu = page.locator("#report-blocks > li select").first
    menu.select_option(label="2")
    has_text(
        page.locator(SAID),
        "Open additional information requests moved to position 2 of 2.",
    )
    start.get_by_role("radio", name="Blank").check()
    page.get_by_role("dialog").get_by_role("button", name="Replace").click()
    assert page.locator("#report-blocks > li").count() == 0
    assert page.locator(SAID).text_content().strip() == ""


def test_an_empty_list_draws_no_headings(page, component_origin):
    """New has no block yet, so no headings; the first one added brings them,
    with one place to choose, and they go with the last one removed."""
    problems = open_editor(page, component_origin, NEW, width=1366)
    head = page.locator(".report-blocks-head")
    hidden(head)
    add_block(page, LAST)
    visible(head)
    add_block(page, "campaign_totals")
    in_order(page, ["campaign_totals", LAST])
    for name in ("Campaign totals", "Compared with past campaigns"):
        page.get_by_role("button", name=f"Remove {name}").click()
    hidden(head)
    focused(page.get_by_label("Add a block"))
    assert problems == []


def test_a_reload_shows_the_saved_order(page, component_origin):
    """A move not applied is gone after a reload, and no menu keeps its old
    number: the order shown is the saved one."""
    problems = open_editor(page, component_origin, EDIT_BLOCKS, width=1366)
    position(page, "day_by_day").select_option(label="1")
    in_order(page, moved(BLOCKS, 3, 0))
    page.reload()
    visible(page.locator("main h1"))
    in_order(page, BLOCKS)
    can_review(page, False)
    page.goto(component_origin + EDIT)
    page.go_back()
    visible(page.locator("main h1"))
    in_order(page, BLOCKS)
    assert problems == []


def test_a_refused_review_keeps_the_order_and_its_menus(page, component_origin):
    """A page drawn again after a refusal numbers its blocks too, and its
    refusal goes with its block."""
    problems = open_editor(page, component_origin, NEW_GROUPS_REFUSED, width=1366)
    add_block(page, "campaign_totals")
    position(page, "participation_charts").select_option(label="2")
    in_order(page, ["campaign_totals", "participation_charts"])
    visible(
        row_of(page, "participation_charts")
        .locator("#report-charts_error")
        .get_by_text("Choose at least one chart.")
    )
    assert problems == []
