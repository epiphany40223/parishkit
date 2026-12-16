"""Try this email as real Families' Add a Family box (#531, #3227 D6, D8).

The page is ``family_test_components.PICK``: its header offers Find a
Family, so the page has its own box too, and both post to ``PICK_FIND``.
Each test answers that route itself, with the real Add answer
(``pick_answer``) for the Add a Family box's ``pick=1`` search and the
header's own answer otherwise, so it can read what was posted. Add offers
only Families that can be tried, names the Family on its status line, and
its status line and the open results move nothing.
"""

from urllib.parse import parse_qs

import pytest

from .family_test_components import (
    ADDED_ONE,
    LONG_NAME,
    NO_EMAIL,
    PICK,
    PICK_FIND,
    header_answer,
    pick_answer,
)
from .test_family_test_in_place import answer_checks
from .waits import focused, has_text, recorded, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)
AXE = """async () => (await axe.run(document, {
    runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
})).violations.map(({id,impact}) => ({id,impact}))"""
ADD_FIRST = "Add Example 1, Anna and Ben"
ADD_SECOND = "Add Example 2, Anna and Ben"


def _answer(page):
    """Answer every search: the Add answer for pick=1, the header's otherwise.

    Returns the posted fields of each search, in order.
    """
    seen = []
    picks, header = pick_answer(), header_answer()

    def handle(route):
        """Record the posted fields and answer with the matching results."""
        fields = parse_qs(route.request.post_data or "")
        seen.append(fields)
        body = picks if fields.get("pick") == ["1"] else header
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

    page.route("**" + PICK_FIND + "*", handle)
    return seen


def _field(page):
    """The Add a Family search field."""
    return page.get_by_role("searchbox", name="Add a Family")


def _search(page, component_origin):
    """Open the page and search Add a Family for "examp"; return its parts."""
    seen = _answer(page)
    page.goto(component_origin + PICK)
    _field(page).fill("examp")
    results = page.locator("#family-test-search-results")
    visible(results)
    recorded(page, seen, 1)
    return seen, results, page.locator("[data-find-family-added]")


def test_add_is_offered_only_for_families_that_can_be_tried(page, component_origin):
    """The search posts pick=1 to the header's route. A Family that can be
    tried has Add; one that can't says "Can't be tried:" and why in its
    place (#3227 D8), so it is never chosen. Nothing is a link."""
    seen, results, _added = _search(page, component_origin)
    assert seen[0]["search"] == ["examp"] and seen[0]["pick"] == ["1"]
    has_text(
        results.locator("[data-find-family-summary]"),
        "12 Families found. The first 5 are listed; type more of the name to "
        "narrow the search.",
    )
    assert results.get_by_role("link").count() == 0
    assert results.get_by_role("button").count() == 3
    text = results.inner_text()
    assert f"Can't be tried: {NO_EMAIL}" in text
    assert "Can't be tried: not part of this campaign" in text
    assert "Family DUID 104" in text and "Family ID" not in text


def test_the_header_box_still_opens_timelines(page, component_origin):
    """On the two-box page the header's search posts no pick and links the
    Timeline, as everywhere else."""
    seen = _answer(page)
    page.goto(component_origin + PICK)
    page.get_by_role("searchbox", name="Find a Family", exact=True).fill("examp")
    recorded(page, seen, 1)
    assert "pick" not in seen[0] and seen[0]["search"] == ["examp"]
    header = page.locator("#find-family-results")
    visible(header)
    visible(header.get_by_role("link", name="Example 1, Anna and Ben"))
    assert header.get_by_role("button", name=ADD_FIRST).count() == 0


def test_the_keyboard_adds_and_keeps_focus(page, component_origin):
    """Down arrow reaches Add, Enter adds (and checks the Family), and focus
    stays on that Add, so the next can be added at once."""
    _seen, results, added = _search(page, component_origin)
    posts, _ = answer_checks(page, component_origin, PICK, ADDED_ONE)
    _field(page).press("ArrowDown")
    first = results.get_by_role("button", name=ADD_FIRST)
    focused(first)
    page.keyboard.press("Enter")
    has_text(added, "Added Example 1, Anna and Ben.")
    recorded(page, posts, 1)
    visible(page.get_by_role("button", name="Send 1 test email"))
    focused(first)
    page.keyboard.press("ArrowDown")
    focused(results.get_by_role("button", name=ADD_SECOND))


def test_a_new_search_clears_the_status_line(page, component_origin):
    """Typing a new search drops the last Add's words."""
    _seen, results, added = _search(page, component_origin)
    answer_checks(page, component_origin, PICK, ADDED_ONE)
    results.get_by_role("button", name=ADD_FIRST).click()
    has_text(added, "Added Example 1, Anna and Ben.")
    _field(page).press_sequentially("l")
    has_text(added, "")


_BOXES = """() => {
    const box = (selector) => document.querySelector(selector).getBoundingClientRect();
    return {
        panel: box("[data-find-family-pick]").height,
        results: box("#family-test-search-results").top,
        table: box("#family-test-chosen table").top,
        add: box("[data-family-name^='Featherstonehaugh']").top,
    };
}"""


@pytest.mark.parametrize("width", [320, 1280])
def test_nothing_moves_when_the_status_line_fills(
    page, component_origin, axe_source, width
):
    """Add's longest words fit the reserved line: the box, the open results,
    the Add under the pointer and the Chosen Families table stay put.

    The long-name Family's "already chosen" sentence is the longest Add can
    say. Its check is left unanswered, so the list still holds the Family
    when Add is selected again.
    """
    page.set_viewport_size({"width": width, "height": 900})
    _seen, results, added = _search(page, component_origin)
    page.route(
        lambda url: url.split("#")[0] == component_origin + PICK,
        lambda route: None if route.request.method == "POST" else route.continue_(),
    )
    long_add = results.get_by_role("button", name=f"Add {LONG_NAME}")
    # Bring it into view first (the results scroll inside their cap), so the
    # click itself scrolls nothing and every later move is Add's own.
    long_add.scroll_into_view_if_needed()
    before = page.evaluate(_BOXES)
    long_add.click()
    has_text(added, f"Checking {LONG_NAME}…")
    assert page.evaluate(_BOXES) == before
    long_add.click()
    has_text(added, f"{LONG_NAME} is already chosen.")
    assert page.evaluate(_BOXES) == before
    # With the results open and the line full, axe finds nothing and the
    # page never scrolls sideways.
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
