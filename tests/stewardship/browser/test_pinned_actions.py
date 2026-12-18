"""Pinned row actions (UI-R-033, #3277), on the real Admin pages.

A table wider than its scrolling box keeps its Actions column at the box's
end while the other columns scroll under it: the shared pinned-actions.css,
on converted and classic pages alike, with no page rule. A table whose rows
hold more than two icon buttons, or a button in words, scrolls whole. Each
page is drawn at 320, 390 and 1366 px, and at 683 px, which is 1366 at 200%
zoom.
"""

from io import BytesIO

import pytest
from PIL import Image

from .family_test_components import CHOSEN, CHOSEN_ONE
from .keyboard import tab_to_next, tab_to_previous
from .past_campaign_components import CLASSIC
from .test_family_test_in_place import answer_checks
from .waits import (
    eventually,
    focused,
    has_count,
    has_text,
    painted,
    same_place,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
WIDTHS = [320, 390, 683, 1366]
HOSTED = "/admin/parish/files/"
# Each page with one or two icon buttons to a row, and the narrowest of
# WIDTHS at which its column is pinned: Hosted files is still a classic page,
# whose two 44 px buttons need a little more room (classic-bridge.css).
PINNED = {
    CHOSEN: 320,
    "/users": 320,
    "/admin/users/sessions/": 320,
    "/admin/users/automation/": 320,
    "/content-catalog": 320,
    "/campaign-stepper-schedules": 320,
    "/schedule-calendar": 320,
    "/past-campaigns": 320,
    HOSTED: 390,
}
# Pages whose rows take more: three or more icon buttons, or decisions in
# words.
WHOLE = ["/report-emails", "/hub-actions", "/hub-pledge", "/review-wizard-pledge"]

# The first table with row actions: its box, marked for the test, and the
# last heading and first Actions cell that holds a button.
FIND = """() => {
    const cell = [...document.querySelectorAll(
        ".table-scroll > table > tbody > tr > .table-actions"
    )].find((one) => one.querySelector(".btn"));
    cell.closest(".table-scroll").dataset.testBox = "";
}"""
MEASURE = """(box) => {
    const table = box.querySelector(":scope > table");
    const cell = [...table.querySelectorAll(":scope > tbody > tr > .table-actions")]
        .find((one) => one.querySelector(".btn"));
    const head = table.tHead.rows[0].lastElementChild;
    const line = getComputedStyle(cell, "::before");
    const edge = box.getBoundingClientRect().right - box.clientLeft;
    const at = (node) => node.getBoundingClientRect();
    return {
        pinned: getComputedStyle(cell).position === "sticky",
        gaps: [edge - at(cell).right, edge - at(head).right],
        starts: [at(cell).left, at(head).left],
        share: at(cell).width / box.clientWidth,
        over: box.scrollWidth - box.clientWidth,
        down: box.scrollHeight - box.clientHeight,
        marked: box.hasAttribute("data-columns-under"),
        line: line.content === "none" ? 0 : parseFloat(line.borderInlineStartWidth),
        page: document.documentElement.scrollWidth - innerWidth,
    };
}"""
# How opaque each colour is, and the colour a row's own cells show: the
# pinned cell's must be its neighbour's, whichever element sets it.
COLOURS = """(row) => {
    const alpha = (value) => {
        const parts = value.match(/[\\d.]+/g);
        return parts.length > 3 ? Number(parts[3]) : 1;
    };
    const shown = (node) => {
        for (let at = node; at; at = at.parentElement) {
            const colour = getComputedStyle(at).backgroundColor;
            if (alpha(colour) > 0) return colour;
        }
    };
    const cell = row.lastElementChild;
    return {
        own: alpha(getComputedStyle(cell).backgroundColor),
        cell: shown(cell), neighbour: shown(cell.previousElementSibling),
    };
}"""


def open_table(page, component_origin, path, width, height=800):
    """Open ``path`` at ``width`` and return its first actions table's box."""
    page.set_viewport_size({"width": width, "height": height})
    page.goto(component_origin + path, wait_until="load")
    page.evaluate(FIND)
    return page.locator("[data-test-box]")


def scroll_to(page, box, offset):
    """Scroll the box sideways and wait for the edge to follow: marked
    unless the end is reached."""
    box.evaluate("(node, offset) => { node.scrollLeft = offset; }", offset)
    eventually(
        page,
        """() => {
            const box = document.querySelector("[data-test-box]");
            const cell = box.querySelector(".table-actions:has(.btn)");
            const under = getComputedStyle(cell).position === "sticky"
                && box.scrollWidth - box.clientWidth - box.scrollLeft > 1;
            return box.hasAttribute("data-columns-under") === under;
        }""",
    )


def row_colours(row):
    """The row's pinned and neighbouring colours, checked to be one, solid."""
    found = row.evaluate(COLOURS)
    assert found["own"] == 1
    assert found["cell"] == found["neighbour"]
    return found["cell"]


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("path", PINNED)
def test_row_actions_stay_in_view(page, component_origin, path, width):
    """UI-R-033: wherever the box is scrolled, the column and its heading
    stand at its end; the edge shows only while columns are under them; and
    the column takes near a third of the box at most. Where the table fits,
    nothing is drawn over anything. The box never scrolls up and down, edge
    or not: where scrollbars take room, one would come and go with the edge
    and move the column."""
    box = open_table(page, component_origin, path, width)
    scroll_to(page, box, 0)
    first = box.evaluate(MEASURE)
    assert first["page"] <= 0
    if width < PINNED[path]:
        assert not first["pinned"] and first["over"] > 1
        return
    assert first["pinned"]
    assert first["share"] <= 0.37
    assert same_place(first["starts"][0], first["starts"][1])
    assert same_place(first["gaps"], [0, 0], tolerance=1.5)
    assert first["marked"] == (first["over"] > 1)
    assert first["line"] == (1 if first["marked"] else 0)
    assert first["down"] == 0
    if width <= 390:
        assert first["marked"]
    for offset in (first["over"] / 2, first["over"]):
        scroll_to(page, box, offset)
        now = box.evaluate(MEASURE)
        # The end is the column's own place in the table, up to a rounded
        # border; nothing shifted on the way.
        assert same_place(now["starts"], first["starts"], tolerance=1.5)
        assert now["line"] == (1 if now["marked"] else 0)
        assert now["down"] == 0
    assert not now["marked"]


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("path", WHOLE)
def test_wider_row_actions_scroll_with_their_table(page, component_origin, path, width):
    """UI-R-033: more than two icon buttons, or words, would leave too little
    to read beside them, so these tables scroll whole, with no edge."""
    box = open_table(page, component_origin, path, width)
    scroll_to(page, box, 0)
    found = box.evaluate(MEASURE)
    assert not found["pinned"] and not found["marked"] and found["line"] == 0
    assert found["page"] <= 0
    if width == 320:
        assert found["share"] > 0.37 and found["gaps"][0] < -1


# One change to a table of two icon buttons a row: a button in words in place
# of an icon, and a row of four, two of them hidden, so nothing changes size.
WIDER = {
    "words": """(button) => {
        button.classList.remove("btn-icon");
        button.textContent = "Delete";
    }""",
    "more": """(button) => {
        for (let count = 0; count < 2; count += 1) {
            const extra = button.cloneNode(true);
            extra.hidden = true;
            extra.style.display = "none";
            button.after(extra);
        }
    }""",
}


@pytest.mark.parametrize("change", WIDER)
def test_one_wider_row_unpins_the_table(page, component_origin, change):
    """UI-R-033: one button in words is enough for a table to scroll whole,
    however few its buttons, and so is one row of more than two. The edge
    goes with the pinning, though no size changed and nothing scrolled."""
    box = open_table(page, component_origin, "/users", 320)
    scroll_to(page, box, 0)
    before = box.evaluate(MEASURE)
    assert before["pinned"] and before["line"] == 1
    box.locator(".table-actions .btn-icon").last.evaluate(WIDER[change])
    after = box.evaluate(MEASURE)
    assert not after["pinned"] and after["line"] == 0


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("path", ["/campaign-stepper-schedules", CLASSIC])
def test_the_pinned_cell_wears_its_rows_colour(page, component_origin, path, scheme):
    """What scrolls under the column never shows through: each pinned cell is
    solid, in its row's own colour, plain, ticked or under the pointer, and
    in its heading row's. On a converted page the cells are coloured, on a
    classic one (Past campaigns' table on the classic base, since the page
    converted, #3072) the row; in forced colours both are the system's."""
    page.emulate_media(color_scheme=scheme)
    box = open_table(page, component_origin, path, 320)
    scroll_to(page, box, 40)
    # Pinned, with columns still under it after 40 px.
    found = box.evaluate(MEASURE)
    assert found["pinned"] and found["over"] > 41
    row = box.locator("tbody > tr:has(.table-actions .btn)").first
    plain = row_colours(row)
    assert row_colours(box.locator("thead > tr")) != plain
    if path == CLASSIC:
        row.locator(".table-actions").hover()
        assert row_colours(row) != plain
    else:
        row.locator("input[data-select-row]").check()
        assert row_colours(row) != plain
    page.emulate_media(color_scheme=scheme, forced_colors="active")
    row_colours(row)
    assert box.evaluate(MEASURE)["line"] == 1


# Whether the focused control stands whole between the box's start and the
# pinned column.
CLEAR = """() => {
    const box = document.querySelector("[data-test-box]");
    const cell = box.querySelector(".table-actions");
    const control = document.activeElement.getBoundingClientRect();
    return box.contains(document.activeElement)
        && control.right <= cell.getBoundingClientRect().left + 1
        && control.left >= box.getBoundingClientRect().left - 1;
}"""


def test_focus_scrolls_a_covered_control_clear(page, component_origin):
    """UI-A-005: each sort heading reached by keyboard comes clear of the
    pinned column, forwards and back, and the pinned buttons themselves
    scroll nothing. A press on a heading half under the column scrolls
    nothing either: it must not move under the pointer (UI-R-011)."""
    box = open_table(page, component_origin, "/users", 390)
    links = box.locator("thead .sort-link")
    has_count(links, 4)
    links.nth(0).focus()
    for index, move in enumerate([tab_to_next] * 3 + [tab_to_previous] * 2):
        move(page)
        focused(links.nth([1, 2, 3, 2, 1][index]))
        eventually(page, CLEAR, timeout=5000)
    scroll_to(page, box, 100)
    before = box.evaluate("(node) => node.scrollLeft")
    button = box.locator(".table-actions .btn").first
    button.focus()
    focused(button)
    painted(page)
    assert box.evaluate("(node) => node.scrollLeft") == before
    # The second heading, its end 15 px under the column.
    covered = """(link) => {
        const box = document.querySelector("[data-test-box]");
        const column = box.querySelector(".table-actions").getBoundingClientRect();
        box.scrollLeft += link.getBoundingClientRect().right - column.left - 15;
        return box.scrollLeft;
    }"""
    before = links.nth(1).evaluate(covered)
    place = links.nth(1).bounding_box()
    page.mouse.move(place["x"] + 5, place["y"] + place["height"] / 2)
    page.mouse.down()
    painted(page)
    assert box.evaluate("(node) => node.scrollLeft") == before
    # Let go elsewhere, so the press sorts nothing.
    page.mouse.move(5, 5)
    page.mouse.up()


@pytest.mark.parametrize("width", [390, 1366])
def test_a_focused_rows_ring_crosses_the_column(page, component_origin, width):
    """Coming back from an email's page focuses its row in the table (Pages
    and emails): its ring runs on over the pinned cells, at any width, and
    the box stays where it was."""
    box = open_table(page, component_origin, "/content-catalog", width)
    scroll_to(page, box, 0)
    row = box.locator("tbody > tr[tabindex]").first
    row.scroll_into_view_if_needed()

    def above():
        """The pixels just above the row, in the pinned column and in the one
        before it as far as that column can be seen."""
        painted(page)
        spots = row.evaluate(
            """(row) => {
                const at = row.lastElementChild.getBoundingClientRect();
                return [[at.left + at.width / 2, at.top], [at.left - 6, at.top]];
            }"""
        )
        with Image.open(BytesIO(page.screenshot())) as shot:
            return [
                [shot.getpixel((int(x), int(top) - up)) for up in range(1, 6)]
                for x, top in spots
            ]

    plain = above()
    row.focus()
    focused(row)
    pinned, beside = above()
    assert pinned == beside != plain[1]
    assert box.evaluate("(node) => node.scrollLeft") == 0


def test_tips_and_dialogs_open_over_the_column(page, component_origin):
    """The tip of an unavailable pinned button (the one tip every row action
    uses) is drawn whole, over the pinned cells of the rows under it, and
    another row's Delete opens its dialog inside the window."""
    box = open_table(page, component_origin, "/users", 320)
    buttons = box.locator(".table-actions [data-confirm-open]")
    buttons.first.evaluate(
        """(button) => {
            button.setAttribute("aria-disabled", "true");
            button.dataset.unavailableTip = "Delete: not while a change is being saved";
        }"""
    )
    buttons.first.focus()
    tip = page.locator(".admin-tip.is-shown")
    visible(tip)
    assert tip.evaluate(
        """(tip) => {
            const at = tip.getBoundingClientRect();
            const points = [[4, 4], [at.width / 2, at.height / 2],
                [at.width - 4, 4], [at.width - 4, at.height - 4]];
            return at.left >= 0 && at.right <= innerWidth
                && points.every(([x, y]) =>
                    tip.contains(document.elementFromPoint(at.left + x, at.top + y)));
        }"""
    )
    page.keyboard.press("Escape")
    buttons.nth(1).click()
    dialog = page.locator("dialog[open]")
    visible(dialog)
    place = dialog.bounding_box()
    assert place["x"] >= 0 and place["x"] + place["width"] <= 320


def test_a_redrawn_table_keeps_its_column_pinned(page, component_origin):
    """Remove redraws the Chosen Families table in place: its actions stay
    where they were, with their edge, and no script call is needed."""
    box = open_table(page, component_origin, CHOSEN, 320)
    scroll_to(page, box, 0)
    before = box.evaluate(MEASURE)
    answer_checks(page, component_origin, CHOSEN, CHOSEN_ONE)
    box.locator("[data-family-remove]").first.click()
    has_text(page.locator("#family-test-count"), "1 of 10 chosen")
    page.evaluate(FIND)
    redrawn = page.locator("#family-test-chosen .table-scroll")
    scroll_to(page, redrawn, 0)
    after = redrawn.evaluate(MEASURE)
    assert after["pinned"] and after["marked"]
    assert same_place(after["gaps"], before["gaps"], tolerance=1.5)
