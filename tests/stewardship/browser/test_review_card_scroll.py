"""A review card's decision stops below the top bar with its card's first
line (#2945).

Below 60rem the shell's top bar stays over the page's top, and its
scroll-padding-top keeps a control the keyboard or a script scrolls to
below the bar (UI-A-005; UI conventions, "The shell"). In the review
table's card layout a card's decisions sit on the line under its name and
selection box, so stopping the decision just below the bar would leave
that first line under it: the box saying which card the decision acts on,
and whether it is ticked, hidden and out of reach. Each decision's
scroll-margin-top, its measured distance below its row's top (ui-v1.js,
stewardship-review.css), brings the first line below the bar too, however
tall the first line is (a Ministry request's contact lines, a larger text
size). Wider, with no bar, a decision on the table row's second line of
decisions brings the row's box into the window the same way. In all three
engines, whose focus scrolling differs.
"""

import pytest

from .followup_components import CONTACT_LINES, REQUESTS
from .keyboard import tab_to_next, tab_to_previous
from .review_worklist_components import PATH
from .waits import eventually, focused, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each page with the row the reader reaches and the row after it: the
# shared worklist's fixture, far enough down the list that the page
# scrolls to it at every width, and Ministry requests' first row, whose
# Member cell (its DUID and contact lines) makes the tallest first line;
# tallest of all with the widest contact lines a Member gets.
FIRST, SECOND = "#table tbody tr:nth-child(1)", "#table tbody tr:nth-child(2)"
PAGES = {
    "worklist": (PATH, "#worklist-row-4", "#worklist-row-5"),
    "ministry": (REQUESTS, FIRST, SECOND),
    "contacts": (CONTACT_LINES, FIRST, SECOND),
}

# True once every decision in the row has its measured scroll margin, at
# least its distance below the row's top: after the page loads and again
# after the text size changes.
MEASURED = """card => {
  const row = document.querySelector(card).getBoundingClientRect();
  return [...document.querySelectorAll(`${card} .decision-buttons > *`)]
    .every((button) => parseFloat(button.style.scrollMarginTop)
      >= button.getBoundingClientRect().top - row.top);
}"""

# The reader has scrolled (as a wheel would) until the row's first
# decision sits 20 px above the top bar's lower edge, under the bar (above
# the window's top where there is no bar), so its name and selection box
# are hidden above, while focus stays where it was: ``start``, focused
# without scrolling.
SCROLL_PAST = """([card, start]) => {
  const decision = document.querySelector(`${card} .decision-buttons > *`);
  const bar = document.querySelector('.topbar').getBoundingClientRect().bottom;
  window.scrollBy(0, decision.getBoundingClientRect().top - bar + 20);
  document.querySelector(start).focus({preventScroll: true});
}"""

# The top bar's lower edge (0 where it is not drawn) and the row's
# selection box's top and bottom, in the window.
EDGES = """card => {
  const bar = document.querySelector('.topbar').getBoundingClientRect();
  const box = document.querySelector(`${card} .select-col input`)
    .getBoundingClientRect();
  return {bar: bar.bottom, top: box.top, bottom: box.bottom};
}"""


# Each page at each window and root font size (None: the browser's 16 px;
# 24 px: a reader's 150% text size): a window low enough that the page can
# scroll the row to its top (the table layout's rows are short, and
# Ministry requests has two rows). Ministry requests at 1366 px adds
# nothing: there its Member cell is beside the decisions, as every table
# row's is. At 1366 px Tab to the row's first decision, on the decisions'
# first line, needs no margin to show the box beside it, so only Shift+Tab,
# to the last decision on the second line, is tried.
WINDOWS = [
    ("worklist", 320, 900, None),
    ("worklist", 700, 900, None),
    ("worklist", 1366, 480, None),
    ("ministry", 320, 900, None),
    ("ministry", 700, 480, None),
    ("contacts", 320, 900, None),
    ("worklist", 320, 900, "24px"),
    ("ministry", 320, 900, "24px"),
    ("contacts", 320, 900, "24px"),
]
CASES = [
    (*window, direction)
    for window in WINDOWS
    for direction in ("Tab", "Shift+Tab")
    if not (window[1] == 1366 and direction == "Tab")
]


@pytest.mark.parametrize(("which", "width", "height", "font", "direction"), CASES)
def test_a_decision_reached_by_keyboard_brings_its_card_below_the_top_bar(
    page, component_origin, which, width, height, font, direction
):
    """Tab from the row's field link (just before the decisions in the
    row, though a card draws it under them) to its first decision, or
    Shift+Tab from the next row's selection box to its last, scrolls the
    decision into view; the row's selection box comes with it, wholly below
    the top bar (their boxes do not overlap) and in the window, not left
    under the bar (#2945; UI-A-005). A larger text size, set after the page
    has loaded, is measured again."""
    path, card, after = PAGES[which]
    page.set_viewport_size({"width": width, "height": height})
    page.goto(component_origin + path)
    decisions = page.locator(f"{card} .decision-buttons > *")
    visible(decisions.first)
    if font:
        page.evaluate(f"document.documentElement.style.fontSize = '{font}'")
    eventually(page, MEASURED, arg=card)
    if direction == "Tab":
        start, target = f"{card} .field-cell a", decisions.first
    else:
        start, target = f"{after} .select-col input", decisions.last
    page.evaluate(SCROLL_PAST, [card, start])
    # The scroll hid the box (under the bar, or above the window), so the
    # check below is not met by where the page already stood.
    before = page.evaluate(EDGES, card)
    assert before["top"] < before["bar"], before
    if direction == "Tab":
        tab_to_next(page)
    else:
        tab_to_previous(page)
    focused(target)
    edges = page.evaluate(EDGES, card)
    assert edges["top"] >= edges["bar"], edges
    assert edges["bottom"] <= height, edges
