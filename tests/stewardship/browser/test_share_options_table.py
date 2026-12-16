"""Share options' table editor (#2995) and the shared drag (UI-R-019).

Rows move by their Position menu or, with a mouse or a pen, by their drag
handle; Delete waits for Save, with Undo; only a blank new row goes at once; a
refusal stays with its row. What the page posts is read from the form itself. The
pages are ``settings_components``' ``SHARE_TABLE`` and the names after it,
with made-up options. The review dialog, the gates and the repeated short
label are test_share_options_dialog.py's, and axe on each page as it loads is
test_option_pages.py's.
"""

import pytest

from .keyboard import tab_to_next
from .review_helpers import answer_reviews, expect_review
from .settings_components import (
    SHARE,
    SHARE_EMPTY,
    SHARE_FULL,
    SHARE_REFUSED,
    SHARE_TABLE,
)
from .stepper_components import DIRECT
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import (
    available,
    eventually,
    focused,
    has_attribute,
    has_text,
    hidden,
    painted,
    same_place,
    visible,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
SHORTS = ["Bank check", "Online", "New e-giving", "Stock gift", "IRA", "Envelopes"]
ALL = [*SHORTS, "Other"]
HINT = "Change an option to save it."
SAID = "[data-share-said]"
# The rows on show, by the short label each holds, in order.
ORDER = """() => [...document.querySelectorAll('[data-share-row]:not([hidden])')]
  .map((row) => row.querySelector('[name$="-short_label"]').value)"""
# What the form would post for each row, by its short label: its position,
# and whether it is deleted.
POSTED = """() => {
  const data = new FormData(document.getElementById('settings-form'));
  const rows = [];
  for (let index = 0; index < Number(data.get('options-TOTAL_FORMS')); index += 1) {
    const field = (name) => data.get(`options-${index}-${name}`);
    rows.push({label: field('label'), short: field('short_label'),
               order: field('ORDER'), gone: field('DELETE') === 'on'});
  }
  return rows;
}"""
# Every place that a row moving, being deleted or refused must not move: the
# list's own edges, the headings above it, and Add an option and Save below.
AROUND = """() => ['.share-head', '.share-rows', '[data-share-add]', '#share-outcome']
  .map((name) => document.querySelector(name)).filter((node) => node.checkVisibility())
  .flatMap((node) => {
    const box = node.getBoundingClientRect();
    return [box.left + scrollX, box.top + scrollY, box.bottom + scrollY];
  })"""


def row_of(page, index):
    """The row whose fields post as ``index``, wherever it stands now."""
    return page.locator(f"[data-share-row]:has(#id_options-{index}-label)")


def position(page, index):
    """That row's Position menu."""
    return page.locator(f"#id_options-{index}-ORDER")


def order(page):
    """The short labels on show, in order."""
    return page.evaluate(ORDER)


def sent_order(page):
    """The kept options' short labels in the order the server will save."""
    rows = [row for row in page.evaluate(POSTED) if row["order"]]
    return [row["short"] for row in sorted(rows, key=lambda row: int(row["order"]))]


def moved(items, start, end):
    """``items`` with the one at ``start`` moved to ``end``."""
    items = list(items)
    items.insert(end, items.pop(start))
    return items


def count_said(page):
    """Note each thing the status line says from now on (``window.heard``)."""
    page.locator(SAID).evaluate(
        """(line) => {
          window.heard = [];
          new MutationObserver(() => window.heard.push(line.textContent))
            .observe(line, {childList: true, characterData: true, subtree: true});
        }"""
    )


def press_handle(page, index):
    """Press the drag handle of the row posted as ``index``, in view."""
    handle = row_of(page, index).locator("[data-reorder-handle]")
    handle.scroll_into_view_if_needed()
    painted(page)
    box = handle.bounding_box()
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    return box["x"] + box["width"] / 2


def drag_to(page, x, target, part):
    """Move the pressed pointer over row ``target``'s upper (``part`` 0.2) or
    lower (0.8) half."""
    box = row_of(page, target).bounding_box()
    page.mouse.move(x, box["y"] + box["height"] * part, steps=8)


def line(page):
    """Where the drop line is: the short label of the row it stands by, and
    on which side, or None. It follows the pointer once a frame, so the page
    draws first."""
    painted(page)
    return page.evaluate(
        """() => {
          const row = document.querySelector('[data-reorder-drop]');
          return row && [row.querySelector('[name$="-short_label"]').value,
                         row.getAttribute('data-reorder-drop')];
        }"""
    )


def test_choosing_a_position_moves_the_row_at_once(page, component_origin):
    """The row goes where it was told and the rest renumber; focus stays on
    its menu, the move is said once, the window does not scroll and nothing
    around the list moves. Choosing the old position undoes it."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    page.set_viewport_size({"width": 1366, "height": 1300})
    expect_review(page, enabled=False, hint=HINT, name="Save")
    count_said(page)
    around, top = page.evaluate(AROUND), page.evaluate("scrollY")
    menu = position(page, 5)
    menu.focus()
    menu.select_option(label="2")
    expected = moved(ALL, 5, 1)
    assert order(page) == expected
    assert sent_order(page) == expected
    focused(menu)
    assert page.evaluate("heard") == ["Envelopes moved to position 2 of 7."]
    assert page.evaluate("scrollY") == top
    assert same_place(page.evaluate(AROUND), around)
    # Every menu says its row's place.
    assert page.evaluate(
        "[...document.querySelectorAll('.share-rows select')].slice(0, 7)"
        ".map((menu) => menu.selectedOptions[0].textContent)"
    ) == ["1", "2", "3", "4", "5", "6", "7"]
    expect_review(page, enabled=True, hint=HINT, name="Save")
    menu.select_option(label="6")
    assert order(page) == ALL
    focused(menu)
    expect_review(page, enabled=False, hint=HINT, name="Save")
    assert problems == []


def test_a_row_moved_out_of_view_is_followed(page, component_origin):
    """In a short window the last option moved to the top brings the page
    with it, so the menu in use stays in view and in focus."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    page.set_viewport_size({"width": 1366, "height": 420})
    menu = position(page, 6)
    menu.scroll_into_view_if_needed()
    menu.focus()
    menu.select_option(label="1")
    focused(menu)
    assert order(page)[0] == "Other"
    painted(page)
    inside = "menu => { const b = menu.getBoundingClientRect();"
    inside += " return b.top >= 0 && b.bottom <= innerHeight; }"
    assert menu.evaluate(inside)
    assert problems == []


def test_the_editor_works_by_keyboard_alone(page, component_origin):
    """Tab goes through a row's Position, Full label, Short label, Asks for
    details and Delete, never the drag handle; each names its option, and
    Delete, Undo and Add an option answer the keyboard."""
    from playwright.sync_api import expect

    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    assert page.locator("[data-reorder-handle]").first.get_attribute("aria-hidden")
    position(page, 2).focus()
    names = ["Position of New e-giving"]
    active = page.locator(":focus")
    expect(active).to_have_accessible_name(names[0])
    for name in (
        "Full label (option 3)",
        "Short label (option 3)",
        "Asks for details (option 3): Yes",
        "Delete New e-giving",
    ):
        tab_to_next(page)
        expect(active).to_have_accessible_name(name)
    page.keyboard.press("Enter")
    expect(active).to_have_accessible_name("Undo the deletion of New e-giving")
    has_text(page.locator(SAID), "New e-giving will be removed when you save.")
    page.keyboard.press("Space")
    expect(active).to_have_accessible_name("Delete New e-giving")
    has_text(page.locator(SAID), "New e-giving is back at position 3.")
    add = page.get_by_role("button", name="Add an option")
    add.focus()
    page.keyboard.press("Enter")
    expect(active).to_have_accessible_name("Full label (option 8)")
    page.keyboard.type("A gift card")
    tab_to_next(page)
    page.keyboard.type("Gift card")
    expect(position(page, 7)).to_have_accessible_name("Position of Gift card")
    position(page, 7).select_option(label="1")
    has_text(page.locator(SAID), "Gift card moved to position 1 of 8.")
    assert sent_order(page) == ["Gift card", *ALL]
    assert problems == []


@pytest.mark.parametrize(
    ("index", "target", "part", "mark", "end"),
    [
        (5, 1, 0.2, ["Online", "before"], 1),
        (0, 3, 0.8, ["IRA", "before"], 3),
        (2, 6, 0.8, ["Other", "after"], 6),
    ],
)
def test_a_handle_drags_its_row(page, component_origin, index, target, part, mark, end):
    """The row being dragged is marked and a line shows where it would go;
    dropped, it goes there, the rest renumber, and it is said once. Focus and
    the caret stay in the field that was in use, and nothing around moves."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    page.set_viewport_size({"width": 1366, "height": 1300})
    count_said(page)
    field = page.locator(f"#id_options-{index}-short_label")
    field.focus()
    field.evaluate("field => field.setSelectionRange(2, 2)")
    around = page.evaluate(AROUND)
    x = press_handle(page, index)
    drag_to(page, x, target, part)
    assert line(page) == mark
    has_attribute(row_of(page, index), "data-reorder-dragging", "")
    assert same_place(page.evaluate(AROUND), around)
    assert order(page) == ALL
    page.mouse.up()
    expected = moved(ALL, index, end)
    assert order(page) == expected
    assert sent_order(page) == expected
    assert line(page) is None
    assert page.locator("[data-reorder-dragging]").count() == 0
    assert page.evaluate("heard") == [f"{ALL[index]} moved to position {end + 1} of 7."]
    focused(field)
    assert field.evaluate("field => field.selectionStart") == 2
    assert same_place(page.evaluate(AROUND), around)
    expect_review(page, enabled=True, hint=HINT, name="Save")
    assert problems == []


def test_escape_or_no_real_move_drops_nothing(page, component_origin):
    """Escape ends a drag, even before the button is let go; a drop on the
    row's own place, a press that does not move and a right click change
    nothing and say nothing."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    page.set_viewport_size({"width": 1366, "height": 1300})
    count_said(page)
    x = press_handle(page, 5)
    drag_to(page, x, 1, 0.2)
    eventually(page, "document.querySelector('[data-reorder-drop]') !== null")
    page.keyboard.press("Escape")
    assert line(page) is None
    assert page.evaluate("document.documentElement.dataset.reorderActive") is None
    drag_to(page, x, 0, 0.2)
    assert line(page) is None
    page.mouse.up()
    assert order(page) == ALL
    # Its own place, on either side: no line and no move.
    x = press_handle(page, 3)
    drag_to(page, x, 2, 0.8)
    has_attribute(row_of(page, 3), "data-reorder-dragging", "")
    assert line(page) is None
    page.mouse.up()
    press_handle(page, 3)
    page.mouse.up()
    row_of(page, 3).locator("[data-reorder-handle]").click(button="right")
    assert order(page) == ALL
    assert page.evaluate("heard") == []
    expect_review(page, enabled=False, hint=HINT, name="Save")
    assert problems == []


def test_a_drag_scrolls_a_short_window(page, component_origin):
    """Held near the window's edge, a drag scrolls toward the rows still out
    of view and stops at the list's end; the drop lands where the line is."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    page.set_viewport_size({"width": 1366, "height": 480})
    x = press_handle(page, 6)
    start = page.evaluate("scrollY")
    page.mouse.move(x, 200, steps=4)
    page.mouse.move(x, 6, steps=4)
    first = "document.querySelector('[data-share-row]')"
    eventually(page, f"{first}.getAttribute('data-reorder-drop') === 'before'")
    assert page.evaluate("scrollY") < start
    # It scrolls no further than the top of the list.
    list_top = "document.querySelector('[data-share-rows]').getBoundingClientRect().top"
    eventually(page, f"{list_top} >= 0")
    painted(page)
    assert page.evaluate(list_top) < 100
    page.mouse.up()
    assert order(page) == moved(ALL, 6, 0)
    assert problems == []


# Press and move one pointer of ``kind`` on row 0's handle, as the browser
# sends it; returns whether the press was taken and what is marked after it.
POINTER = """(kind) => {
  const handle = document.querySelector('[data-reorder-handle]');
  handle.setPointerCapture = () => {};
  const box = handle.getBoundingClientRect();
  const send = (type, y) => handle.dispatchEvent(new PointerEvent(type, {
    bubbles: true, cancelable: true, isPrimary: true, pointerId: 7, pointerType: kind,
    button: type === 'pointermove' ? -1 : 0, buttons: 1,
    clientX: box.x + 8, clientY: y,
  }));
  const over = send('pointerover', box.y + 8);
  const pen = getComputedStyle(handle).touchAction;
  const taken = !send('pointerdown', box.y + 8);
  send('pointermove', box.y + 200);
  const dragging = document.querySelectorAll('[data-reorder-dragging]').length;
  send('pointercancel', box.y + 200);
  send('pointerout', box.y + 200);
  return {pen, taken, dragging, after: getComputedStyle(handle).touchAction,
          left: document.querySelectorAll('[data-reorder-dragging]').length};
}"""


def test_a_finger_scrolls_and_a_pen_drags(page, component_origin):
    """A finger on the handle is left to scroll the page (UI-R-019): the
    press is not taken and the handle asks for no special touch. A pen drags,
    and a drag the browser takes back moves nothing."""
    open_page(page, component_origin, SHARE_TABLE, width=1366)
    assert page.evaluate(POINTER, "touch") == {
        "pen": "auto",
        "taken": False,
        "dragging": 0,
        "after": "auto",
        "left": 0,
    }
    assert page.evaluate(POINTER, "pen") == {
        "pen": "none",
        "taken": True,
        "dragging": 1,
        "after": "auto",
        "left": 0,
    }
    assert order(page) == ALL


# A press on row 5's handle, a move up to row 1 with the button down (or not,
# for ``drags`` false), then one with no button down, as when the release went
# elsewhere, and a click's release; says what is marked after each move.
LOST = """(drags) => {
  const rows = document.querySelectorAll('[data-share-row]');
  const handle = rows[5].querySelector('[data-reorder-handle]');
  handle.setPointerCapture = () => {};
  const from = handle.getBoundingClientRect(), to = rows[1].getBoundingClientRect();
  const send = (type, buttons, y) => handle.dispatchEvent(new PointerEvent(type, {
    bubbles: true, cancelable: true, isPrimary: true, pointerId: 7,
    pointerType: 'mouse', button: type === 'pointermove' ? -1 : 0, buttons,
    clientX: from.x + 8, clientY: y,
  }));
  const marked = () => document.querySelectorAll('[data-reorder-dragging]').length;
  send('pointerdown', 1, from.y + 8);
  if (drags) send('pointermove', 1, to.y + 4);
  const before = marked();
  send('pointermove', 0, to.y + 2);
  const after = marked();
  send('pointerup', 0, to.y + 2);
  return [before, after];
}"""


@pytest.mark.parametrize("drags", [False, True])
def test_a_lost_release_ends_the_drag(page, component_origin, drags):
    """A release that never reaches the page (a context menu took it) leaves
    no drag behind: the next move, with no button down, ends it, and the next
    click drops nothing."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    page.set_viewport_size({"width": 1366, "height": 1300})
    count_said(page)
    assert page.evaluate(LOST, drags) == [int(drags), 0]
    assert line(page) is None
    assert order(page) == ALL
    assert page.evaluate("heard") == []
    assert problems == []


def test_a_drag_ends_when_the_handle_loses_the_pointer(page, component_origin):
    """The browser takes the pointer from the handle in the middle of a drag
    (lostpointercapture), with the button still down: the marks go, and the
    release drops nothing."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    page.set_viewport_size({"width": 1366, "height": 1300})
    page.evaluate(
        "document.addEventListener('pointerdown', (event) => {"
        " window.held = event.pointerId; })"
    )
    x = press_handle(page, 5)
    drag_to(page, x, 1, 0.2)
    assert line(page) == ["Online", "before"]
    row_of(page, 5).locator("[data-reorder-handle]").evaluate(
        "(handle) => handle.releasePointerCapture(held)"
    )
    drag_to(page, x, 2, 0.2)
    assert line(page) is None
    assert page.locator("[data-reorder-dragging]").count() == 0
    page.mouse.up()
    assert order(page) == ALL
    assert problems == []


def test_a_press_with_control_never_drags(page, component_origin):
    """Control with the main button is a Mac's right click, so it starts no
    drag, whatever becomes of its release."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    page.set_viewport_size({"width": 1366, "height": 1300})
    page.keyboard.down("Control")
    x = press_handle(page, 5)
    page.keyboard.up("Control")
    drag_to(page, x, 1, 0.2)
    assert line(page) is None
    assert page.locator("[data-reorder-dragging]").count() == 0
    page.mouse.up()
    assert order(page) == ALL
    assert problems == []


@pytest.mark.parametrize("width", [320, 1366])
def test_delete_waits_for_save_with_undo(page, component_origin, width):
    """Delete strikes the row through where it stands and says when it goes,
    with no question; the rest renumber, and the one button, now Undo, keeps
    focus and its place. Undo puts everything back. Nothing moves."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=width)
    button = row_of(page, 2).locator("[data-share-delete]")
    note = row_of(page, 2).get_by_text("Removed when you save.")
    below = "document.getElementById('id_options-3-label').getBoundingClientRect().top"
    button.scroll_into_view_if_needed()
    around, after = page.evaluate(AROUND), page.evaluate(f"{below} + scrollY")
    hidden(note)
    button.click()
    visible(note)
    focused(button)
    assert page.get_by_role("dialog").count() == 0
    assert order(page) == ALL
    label = page.locator("#id_options-2-label")
    assert label.is_disabled()
    assert "line-through" in label.evaluate("e => getComputedStyle(e).textDecoration")
    hidden(position(page, 2))
    assert sent_order(page) == [short for short in ALL if short != "New e-giving"]
    assert [row["gone"] for row in page.evaluate(POSTED)][:4] == [
        False,
        False,
        True,
        False,
    ]
    assert same_place(
        [*page.evaluate(AROUND), page.evaluate(f"{below} + scrollY")],
        [*around, after],
    )
    expect_review(page, enabled=True, hint=HINT, name="Save")
    button.click()
    hidden(note)
    focused(button)
    assert sent_order(page) == ALL
    assert same_place(page.evaluate(AROUND), around)
    expect_review(page, enabled=False, hint=HINT, name="Save")
    assert problems == []


def test_rows_move_past_a_deleted_one(page, component_origin):
    """A deleted row keeps its place and takes no number; the others move
    around it, and Undo gives it the number its place now has."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    row_of(page, 1).locator("[data-share-delete]").click()
    position(page, 6).select_option(label="2")
    assert order(page) == ["Bank check", "Online", "Other", *ALL[2:6]]
    has_text(page.locator(SAID), "Other moved to position 2 of 6.")
    row_of(page, 1).locator("[data-share-delete]").click()
    has_text(page.locator(SAID), "Online is back at position 2.")
    assert sent_order(page) == ["Bank check", "Online", "Other", *ALL[2:6]]
    position(page, 1).select_option(label="7")
    assert sent_order(page) == ["Bank check", "Other", *ALL[2:6], "Online"]
    assert problems == []


def test_a_new_row_is_filled_in_or_goes_at_once(page, component_origin):
    """Add an option shows one blank row with the cursor in its full label,
    and again while it is blank; it posts no position and counts as no
    change, even moved. Its Delete takes a blank one away at once, with focus
    back on Add an option, and the next one starts blank."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    add = page.get_by_role("button", name="Add an option")
    add.click()
    label = page.locator("#id_options-7-label")
    focused(label)
    add.click()
    focused(label)
    assert order(page) == [*ALL, ""]
    assert page.evaluate(POSTED)[7] == {
        "label": "",
        "short": "",
        "order": "",
        "gone": False,
    }
    position(page, 7).select_option(label="3")
    assert order(page) == [*ALL[:2], "", *ALL[2:]]
    assert page.evaluate(POSTED)[7]["order"] == ""
    assert sent_order(page) == ALL
    expect_review(page, enabled=False, hint=HINT, name="Save")
    label.fill("A gift card")
    assert page.evaluate(POSTED)[7]["order"] == "3"
    expect_review(page, enabled=True, hint=HINT, name="Save")
    # A second new row posts under the next number, with its own labels.
    add.click()
    second = page.locator("#id_options-8-label")
    focused(second)
    assert page.locator("[name=options-TOTAL_FORMS]").input_value() == "9"
    assert page.locator('label[for="id_options-8-short_label"]').count() == 1
    # Spaces are nothing to lose.
    second.fill("  ")
    row_of(page, 8).locator("[data-share-delete]").click()
    hidden(second)
    focused(add)
    has_text(page.locator(SAID), "The new option is gone.")
    expect_review(page, enabled=True, hint=HINT, name="Save")
    add.click()
    focused(second)
    assert second.input_value() == ""
    assert second.get_attribute("aria-invalid") != "true"
    label.fill("")
    for index in (8, 7):
        row_of(page, index).locator("[data-share-delete]").click()
    assert order(page) == ALL
    expect_review(page, enabled=False, hint=HINT, name="Save")
    assert problems == []


def test_a_new_row_with_text_waits_with_undo(page, component_origin):
    """Delete on a new row that holds anything crosses it out, with Undo, as
    on a saved one, so no typing is lost. It then posts nothing, as if it had
    never been added, and is no change by itself; Undo gives all of it back,
    its refusal too."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    page.get_by_role("button", name="Add an option").click()
    label = page.locator("#id_options-7-label")
    label.fill("A grant of {{ nothing }}")
    page.locator("#id_options-7-short_label").fill("Grant")
    page.locator("#id_options-7-free_text").check()
    label.focus()
    label.press("Tab")
    error = page.locator("#id_options-7-label_error")
    visible(error)
    button = row_of(page, 7).locator("[data-share-delete]")
    button.click()
    visible(row_of(page, 7).get_by_text("Removed when you save."))
    has_text(page.locator(SAID), "Grant will be removed when you save.")
    focused(button)
    hidden(error)
    assert order(page) == [*ALL, "Grant"]
    assert sent_order(page) == ALL
    assert (
        page.evaluate(
            "[...new FormData(document.getElementById('settings-form')).keys()]"
            ".filter((name) => /^options-7-(?!id$)/.test(name))"
        )
        == []
    )
    expect_review(page, enabled=False, hint=HINT, name="Save")
    # Add an option starts another row; it never reuses the deleted one.
    page.get_by_role("button", name="Add an option").click()
    focused(page.locator("#id_options-8-label"))
    row_of(page, 8).locator("[data-share-delete]").click()
    button.click()
    has_text(page.locator(SAID), "Grant is back at position 8.")
    assert label.input_value() == "A grant of {{ nothing }}"
    assert page.locator("#id_options-7-free_text").is_checked()
    visible(error)
    has_attribute(label, "aria-invalid", "true")
    label.fill("A grant")
    assert page.evaluate(POSTED)[7] == {
        "label": "A grant",
        "short": "Grant",
        "order": "8",
        "gone": False,
    }
    expect_review(page, enabled=True, hint=HINT, name="Save")
    # One choice alone is something to lose too.
    label.fill("")
    page.locator("#id_options-7-short_label").fill("")
    button.click()
    visible(row_of(page, 7).get_by_text("Removed when you save."))
    assert problems == []


def test_an_option_needs_its_full_label(page, component_origin):
    """An emptied full label, or a new row with only a short label or only
    Asks for details, says what to do and holds Save; deleting it frees
    Save."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    words = "Enter a full label, or delete this option."
    save = page.get_by_role("button", name="Save", exact=True)
    label = page.locator("#id_options-3-label")
    label.fill("")
    label.press("Tab")
    has_text(page.locator("#id_options-3-label_error"), words)
    has_text(page.locator("#share-complete-hint"), words)
    assert save.is_disabled()
    row_of(page, 3).locator("[data-share-delete]").click()
    hidden(page.locator("#id_options-3-label_error"))
    assert label.get_attribute("aria-invalid") == "false"
    available(save)
    row_of(page, 3).locator("[data-share-delete]").click()
    visible(page.locator("#id_options-3-label_error"))
    has_attribute(label, "aria-invalid", "true")
    label.fill("A gift of stock")
    available(save)
    page.get_by_role("button", name="Add an option").click()
    available(save)
    page.locator("#id_options-7-free_text").check()
    has_text(page.locator("#share-complete-hint"), words)
    assert save.is_disabled()
    page.locator("#id_options-7-free_text").uncheck()
    available(save)
    assert problems == []


@pytest.mark.parametrize("width", [320, 1366])
def test_a_refusal_stays_with_its_row(page, component_origin, width):
    """Each live refusal (an unknown word, a label too long, a repeated short
    label) stands under its own field in room kept for it, so nothing moves,
    and goes with its row when the row moves."""
    from playwright.sync_api import expect

    problems = open_page(page, component_origin, SHARE_TABLE, width=width)
    painted(page)
    around = page.evaluate(AROUND)
    label = page.locator("#id_options-6-label")
    label.fill("Gift of {{ stock }}")
    short = page.locator("#id_options-3-short_label")
    short.fill("Gift of some stock")
    short.press("Tab")
    said = {
        "#id_options-6-label": "{{ stock }} is not in the list of words above.",
        "#id_options-3-short_label": "Use at most 12 characters.",
    }
    for field, words in said.items():
        has_text(page.locator(f"{field}_error"), words)
        has_attribute(page.locator(field), "aria-invalid", "true")
    assert same_place(page.evaluate(AROUND), around)
    position(page, 6).select_option(label="1")
    position(page, 3).select_option(label="1")
    assert order(page)[1] == "Other"
    for field, words in said.items():
        box, error = page.locator(field), page.locator(f"{field}_error")
        assert error.inner_text() == words
        expect(box).to_have_accessible_description(words_after(words))
        assert box.evaluate(
            "(box, id) => document.getElementById(id).getBoundingClientRect().top"
            " >= box.getBoundingClientRect().bottom - 0.5",
            f"{field[1:]}_error",
        )
    assert page.get_by_role("button", name="Save", exact=True).is_disabled()
    # Fixed where it now stands, each mark goes at once.
    label.fill("Other")
    short.fill("Stock gift")
    for field in said:
        hidden(page.locator(f"{field}_error"))
    available(page.get_by_role("button", name="Save", exact=True))
    assert problems == []


def words_after(words):
    """A description that ends with ``words``, after the column's own."""
    import re

    return re.compile(rf"\. {re.escape(words)}$")


def test_a_refused_save_marks_the_row_wherever_it_moved(page, component_origin):
    """The server names a field, not a place: after a move, a refused Save
    marks the row that field is in, which then moves with its message."""
    answer_reviews(page, component_origin, SHARE_REFUSED, 400, address=SHARE)
    open_page(page, component_origin, SHARE, width=1366)
    label = page.locator("#id_options-0-label")
    position(page, 0).select_option(label="4")
    page.get_by_role("button", name="Save", exact=True).click()
    visible(page.locator("[data-error-summary]"))
    has_attribute(label, "aria-invalid", "true")
    error = page.locator("#id_options-0-label_error")
    has_text(error, "{{ family_code }} is not in the list of words above.")
    assert order(page)[3] == "Bank check"
    position(page, 0).select_option(label="2")
    visible(error)
    assert order(page)[1] == "Bank check"
    page.locator("[data-error-summary] a").first.click()
    focused(label)


def test_a_long_label_shows_whole_and_stays_one_line_of_text(page, component_origin):
    """The box wraps and grows to show every word, at each width; Enter does
    nothing in it, and a pasted line break or tab becomes a space."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    label = page.locator("#id_options-1-label")
    whole = "box => box.scrollHeight <= box.clientHeight + 1"
    tall = {}
    for width in (1366, 320):
        page.set_viewport_size({"width": width, "height": 900})
        eventually(
            page,
            "() => [...document.querySelectorAll('.share-row:not([hidden]) textarea')]"
            f".every({whole})",
        )
        tall[width] = label.bounding_box()["height"]
    assert tall[320] > tall[1366] > 60
    label = page.locator("#id_options-3-label")
    one = label.bounding_box()["height"]
    label.focus()
    label.evaluate("box => box.setSelectionRange(box.value.length, box.value.length)")
    page.keyboard.press("Enter")
    assert label.input_value() == "A stock gift to {{ parish_name }}"
    page.keyboard.insert_text(" and\nits\tneighbours, whoever they may turn out to be")
    expected = (
        "A stock gift to {{ parish_name }} and its neighbours, whoever they may "
        "turn out to be"
    )
    assert label.input_value() == expected
    assert label.evaluate("box => box.selectionStart") == len(expected)
    assert label.bounding_box()["height"] > one
    assert label.evaluate(whole)
    label.evaluate("box => box.blur()")
    assert label.get_attribute("aria-invalid") == "false"
    assert problems == []


def test_a_label_past_its_limit_is_marked_not_cut(page, component_origin):
    """A browser would cut a paste short without a word; the page keeps all
    of it and says the limit, counting as the server counts."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    label = page.locator("#id_options-6-label")
    save = page.get_by_role("button", name="Save", exact=True)
    label.fill("x" * 1025)
    assert len(label.input_value()) == 1025
    assert save.is_disabled()
    label.press("Tab")
    has_text(page.locator("#id_options-6-label_error"), "Use at most 1024 characters.")
    # Spaces around it are not counted, nor is one character counted twice.
    label.fill("  " + "x" * 1023 + "🎁 ")
    available(save)
    short = page.locator("#id_options-6-short_label")
    short.fill("🎁" * 12)
    available(save)
    short.fill("🎁" * 13)
    assert save.is_disabled()
    has_text(page.locator("#share-complete-hint"), "Use at most 12 characters.")
    assert problems == []


def test_the_list_stops_at_its_limit(page, component_origin):
    """At 100 options Add an option is unavailable, says why and adds
    nothing; a deleted one still counts until it is saved."""
    from playwright.sync_api import expect

    problems = open_page(page, component_origin, SHARE_FULL, width=1366)
    add = page.get_by_role("button", name="Add an option")
    why = "A list holds at most 100 options, and a deleted one counts until you save."
    has_attribute(add, "aria-disabled", "true")
    expect(add).to_have_accessible_description(why)
    visible(page.locator("#share-limit"))
    row_of(page, 0).locator("[data-share-delete]").click()
    add.click(force=True)
    assert len(order(page)) == 100
    assert problems == []


def test_an_empty_list_says_so(page, component_origin):
    """With no option the list says so and why it matters, until one is
    added."""
    problems = open_page(page, component_origin, SHARE_EMPTY, width=1366)
    empty = page.get_by_text("There are no share options. Go live needs at least one.")
    visible(empty)
    page.get_by_role("button", name="Add an option").click()
    hidden(empty)
    page.locator("textarea:focus").fill("A gift")
    available(page.get_by_role("button", name="Save", exact=True))
    assert sent_order(page) == [""]
    assert problems == []


def test_a_reload_starts_from_the_saved_list(page, component_origin):
    """No browser puts back field values for rows that moved or were added,
    which would pair them with the wrong options."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    position(page, 5).select_option(label="1")
    page.locator("#id_options-0-label").fill("Changed")
    row_of(page, 3).locator("[data-share-delete]").click()
    page.reload()
    visible(page.locator("main h1"))
    assert order(page) == ALL
    assert sent_order(page) == ALL
    assert page.locator("#id_options-0-label").input_value().startswith("{{ pronoun")
    expect_review(page, enabled=False, hint=HINT, name="Save")
    assert problems == []


def test_the_words_a_label_may_hold_are_one_click_away(page, component_origin):
    """Words that fill themselves in lists each word as it is typed, with
    what this campaign's Families read for it."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=1366)
    words = page.locator(".share-words")
    hidden(words.locator("dl"))
    words.locator("summary").click()
    visible(words.locator("dl"))
    shown = dict(
        zip(
            words.locator("dt").all_inner_texts(),
            words.locator("dd").all_inner_texts(),
            strict=True,
        )
    )
    assert shown["{{ parish_name }}"] == "Sample Parish"
    assert shown["{{ campaign_year }}"] == "2055"
    assert "“We” for more" in shown["{{ pronoun }}"]
    assert len(shown) == 6
    assert problems == []


def test_the_wizard_saves_the_moved_list_directly(page, component_origin):
    """Inside the campaign wizard a move, a deletion and a new row turn
    Continue into Save and continue, which posts them with no dialog."""
    from urllib.parse import parse_qs

    sent = []

    def watch(route):
        """Note a save's values and let everything through."""
        if route.request.method == "POST":
            sent.append(parse_qs(route.request.post_data, keep_blank_values=True))
        route.continue_()

    page.route(component_origin + DIRECT, watch)
    open_page(page, component_origin, DIRECT, width=1366)
    save = page.locator("[data-campaign-save]")
    hidden(save)
    position(page, 6).select_option(label="1")
    available(save)
    row_of(page, 1).locator("[data-share-delete]").click()
    page.get_by_role("button", name="Add an option").click()
    page.locator("textarea:focus").fill("A gift card")
    save.click()
    eventually(page, "location.pathname.endsWith('-content')")
    (body,) = sent
    assert body["action"] == ["save"]
    assert body["options-6-ORDER"] == ["1"] and body["options-0-ORDER"] == ["2"]
    assert body["options-1-DELETE"] == ["on"] and "options-1-ORDER" not in body
    assert body["options-7-label"] == ["A gift card"]
    assert body["options-7-ORDER"] == ["7"]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_the_table_passes_axe_while_it_is_edited(
    page, component_origin, axe_source, width, scheme
):
    """UI-A-002: with a refused row, a deleted one, a new one and the words
    open, the page has no axe violation and does not scroll sideways."""
    problems = open_page(
        page, component_origin, SHARE_TABLE, width=width, scheme=scheme
    )
    page.locator(".share-words summary").click()
    page.locator("#id_options-0-label").fill("{{ nothing }}")
    short = page.locator("#id_options-1-short_label")
    short.fill("Other")
    short.press("Tab")
    row_of(page, 2).locator("[data-share-delete]").click()
    page.get_by_role("button", name="Add an option").click()
    visible(page.locator("#id_options-6-short_label_error"))
    assert axe_violations(page, axe_source) == []
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert problems == []


def test_the_full_label_is_never_narrower_than_on_a_phone(page, component_origin):
    """The rows stack by their panel's own width, since the sidebar takes
    part of the window: at no width is the full label, which every Family
    reads, narrower than on a 390 px phone, with the headings on show exactly
    where the rows are a table. A mouse can drag a stacked row too."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=390)
    label = page.locator("#id_options-1-label")
    head = page.locator(".share-head")
    phone = label.bounding_box()["width"]
    hidden(head)
    stacked = {}
    for width in (769, 900, 960, 1024, 1100, 1152, 1200, 1280, 1366):
        page.set_viewport_size({"width": width, "height": 1300})
        painted(page)
        assert label.bounding_box()["width"] >= phone, width
        stacked[width] = not head.is_visible()
        own = page.locator(".share-row .share-label > .label").first.bounding_box()
        assert (own["height"] > 1) == stacked[width], width
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert stacked[960] and stacked[1024] and not stacked[1280]
    page.set_viewport_size({"width": 1024, "height": 1300})
    page.evaluate("scrollTo(0, 0)")
    x = press_handle(page, 2)
    drag_to(page, x, 1, 0.2)
    assert line(page) == ["Online", "before"]
    page.mouse.up()
    assert order(page) == moved(ALL, 2, 1)
    assert problems == []


@pytest.mark.parametrize("width", [320, 360, 390, 769, 960, 1024, 1180, 1366])
def test_what_the_status_line_says_moves_nothing(page, component_origin, width):
    """UI-R-011: the line keeps its room, so the longest name an option can
    go by, one with no short label, wraps without moving what follows."""
    problems = open_page(page, component_origin, SHARE_TABLE, width=width)
    page.locator("#id_options-5-label").fill("Offertory envelopes WWWWWW WWW and more")
    page.locator("#id_options-5-short_label").fill("")
    painted(page)
    places = page.evaluate(AROUND)
    row_of(page, 5).locator("[data-share-delete]").click()
    has_text(
        page.locator(SAID),
        "Offertory envelopes WWWWWW WWW will be removed when you save.",
    )
    assert same_place(page.evaluate(AROUND), places)
    row_of(page, 5).locator("[data-share-delete]").click()
    position(page, 5).select_option(label="1")
    assert same_place(page.evaluate(AROUND), places)
    # A short label past its limit is cut to the same length.
    page.locator("#id_options-4-short_label").fill("W" * 60)
    row_of(page, 4).locator("[data-share-delete]").click()
    has_text(page.locator(SAID), "W" * 30 + " will be removed when you save.")
    assert problems == []


def test_the_handle_shows_only_where_the_row_is_a_table_row(page, component_origin):
    """On a narrow screen the rows stack and the Position menu is the one
    way to move them; on a wide one the handle is at least 24 px square."""
    open_page(page, component_origin, SHARE_TABLE, width=1366)
    handle = page.locator("[data-reorder-handle]").first
    visible(handle)
    box = handle.bounding_box()
    assert box["width"] >= 24 and box["height"] >= 24
    page.set_viewport_size({"width": 320, "height": 900})
    hidden(handle)
    visible(position(page, 0))
