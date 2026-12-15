"""Send this email to chosen Families' Find a Family to add box (#531).

The page is ``family_test_components.PICK``: its header offers Find a Family,
so the page has its own box too, and both post to ``PICK_FIND``. Each test
answers that route itself, with the real Add answer (``pick_answer``) for
the add box's ``pick=1`` search and the header's own answer otherwise, so
it can read what was posted. Add puts a DUID on a new line of the Family DUIDs
box, never twice and never past ten DUIDs, reading the list as the page's
own check does; its status line and the open results move nothing.
"""

import json
from pathlib import Path
from urllib.parse import parse_qs

import pytest

from parishkit.stewardship.jobs.delivery_metadata import family_duid

from .family_test_components import (
    LONG_DUID,
    LONG_NAME,
    PICK,
    PICK_FIND,
    PICK_REVIEW,
    header_answer,
    pick_answer,
)
from .waits import focused, has_text, has_value, recorded, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)
CASES = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "field_rule_cases.json").read_text()
)["family_test_duids"]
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
    """The add box's search field."""
    return page.get_by_role("searchbox", name="Find a Family to add")


def _search(page, component_origin):
    """Open the page and search the add box for "examp"; return its parts."""
    seen = _answer(page)
    page.goto(component_origin + PICK)
    _field(page).fill("examp")
    results = page.locator("#family-test-search-results")
    visible(results)
    recorded(page, seen, 1)
    return seen, results, page.locator("[data-find-family-added]")


def _reopen(page, results):
    """Return to the add box and reopen its answer (Down arrow), as a reader
    does after typing in the Family DUIDs box closed it."""
    _field(page).press("ArrowDown")
    visible(results)


def test_add_puts_each_duid_in_the_list_once(page, component_origin):
    """Add writes the DUID on its own line and says so; a repeat is refused.

    The search posts pick=1 to the header's route; the results stay open and
    the Family DUIDs box reads as typed, so Check is available. A Family with
    no campaign record has no Add.
    """
    seen, results, added = _search(page, component_origin)
    assert seen[0]["search"] == ["examp"] and seen[0]["pick"] == ["1"]
    has_text(
        results.locator("[data-find-family-summary]"),
        "12 Families found. The first 4 are listed; type more of the name to "
        "narrow the search.",
    )
    assert results.get_by_role("link").count() == 0
    assert results.get_by_role("button").count() == 3
    assert "Not in this campaign" in results.inner_text()
    families = page.locator("#id_families")
    check = page.get_by_role("button", name="Check these Families")
    assert check.is_disabled()
    results.get_by_role("button", name=ADD_FIRST).click()
    has_value(families, "101")
    has_text(added, "Added DUID 101.")
    visible(results)
    results.get_by_role("button", name=ADD_SECOND).click()
    has_value(families, "101\n102")
    results.get_by_role("button", name=ADD_FIRST).click()
    has_value(families, "101\n102")
    has_text(added, "DUID 101 is already in the list.")
    # The same words again are written afresh, so they are announced again.
    page.evaluate(
        """() => {
            const line = document.querySelector("[data-find-family-added]");
            window.cleared = false;
            new MutationObserver(() => {
                if (!line.textContent) window.cleared = true;
            }).observe(line, {childList: true, characterData: true, subtree: true});
        }"""
    )
    results.get_by_role("button", name=ADD_FIRST).click()
    has_text(added, "DUID 101 is already in the list.")
    assert page.evaluate("window.cleared")
    # The list reads as typed: the page's DUID check and Check's gate agree.
    assert check.is_enabled()


def _expected(value, duid=102):
    """What Add of ``duid`` does to ``value``, by the server's own parser.

    Each white-space separated entry counts only if the server reads it as a
    Family DUID (``family_duid``); others are neither duplicates nor counted
    toward the ten. Returns the box's value and the status line after Add.
    """
    chosen = []
    for entry in value.split():
        try:
            chosen.append(family_duid(entry))
        except ValueError:
            continue
    if duid in chosen:
        return value, f"DUID {duid} is already in the list."
    if len(chosen) >= 10:
        return value, "The list is full: 10 Families."
    kept = value.rstrip()
    return (f"{kept}\n{duid}" if kept else str(duid)), f"Added DUID {duid}."


def test_add_reads_the_list_as_the_page_check_does(page, component_origin):
    """Duplicates and the limit count only entries the server reads as DUIDs.

    Every list in the shared case table (``fixtures/field_rule_cases.json``,
    which the server's parser and the page's own check both run), and a few
    more: "0x66" is no DUID (not 102), "0102" is 102, and entries that are
    no DUID do not count toward the ten.
    """
    _seen, results, added = _search(page, component_origin)
    families = page.locator("#id_families")
    nine = " ".join(str(number) for number in range(1, 10))
    values = [
        *CASES["accept"],
        *CASES["refuse"],
        "0x66",
        "0102",
        "102 ",
        "1,02",
        f"{nine} 0x66 abc",
        f"{nine} 10",
    ]
    for value in values:
        families.fill(value)
        _reopen(page, results)
        results.get_by_role("button", name=ADD_SECOND).click()
        expected, words = _expected(value)
        has_text(added, words)
        has_value(families, expected)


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


def test_the_search_survives_check(page, component_origin):
    """Check redraws the review region; the add box and its text stay."""
    _seen, results, _added = _search(page, component_origin)
    results.get_by_role("button", name=ADD_FIRST).click()

    def answer(route):
        """Answer Check (a POST to the page) with the page's review."""
        if route.request.method != "POST":
            route.continue_()
            return
        route.fulfill(
            response=route.fetch(url=component_origin + PICK_REVIEW, method="GET")
        )

    page.route("**" + PICK, answer)
    page.get_by_role("button", name="Check these Families").click()
    visible(page.get_by_role("heading", name="Reviewed Families"))
    has_value(_field(page), "examp")


def test_the_keyboard_adds_and_keeps_focus(page, component_origin):
    """Down arrow reaches Add, Enter adds, and focus stays on that Add."""
    _seen, results, added = _search(page, component_origin)
    _field(page).press("ArrowDown")
    first = results.get_by_role("button", name=ADD_FIRST)
    focused(first)
    page.keyboard.press("Enter")
    has_value(page.locator("#id_families"), "101")
    has_text(added, "Added DUID 101.")
    focused(first)
    page.keyboard.press("ArrowDown")
    focused(results.get_by_role("button", name=ADD_SECOND))


def test_a_new_search_clears_the_status_line(page, component_origin):
    """Typing a new search drops the last Add's words."""
    _seen, results, added = _search(page, component_origin)
    results.get_by_role("button", name=ADD_FIRST).click()
    has_text(added, "Added DUID 101.")
    _field(page).press_sequentially("l")
    has_text(added, "")


_BOXES = """() => {
    const box = (selector) => document.querySelector(selector).getBoundingClientRect();
    return {
        panel: box("[data-find-family-pick]").height,
        results: box("#family-test-search-results").top,
        bottom: box("#family-test-search-results").bottom,
        families: box("#id_families").top,
        add: box("[data-family-pick='LONG_DUID']").top,
    };
}""".replace("LONG_DUID", str(LONG_DUID))


@pytest.mark.parametrize("width", [320, 1280])
def test_nothing_moves_when_the_status_line_fills(
    page, component_origin, axe_source, width
):
    """Add's longest words fit the reserved line: the panel, the open
    results, the Add under the pointer and the Family DUIDs box stay put.

    The long-name Family's DUID is the largest there is, so its "already in
    the list" sentence is the longest Add can say. Where there is room
    (1280), the open results end above the Family DUIDs box.
    """
    page.set_viewport_size({"width": width, "height": 900})
    _seen, results, added = _search(page, component_origin)
    long_add = results.get_by_role("button", name=f"Add {LONG_NAME}")
    # Bring it into view first (the results scroll inside their cap), so the
    # click itself scrolls nothing and every later move is Add's own.
    long_add.scroll_into_view_if_needed()
    before = page.evaluate(_BOXES)
    long_add.click()
    has_text(added, f"Added DUID {LONG_DUID}.")
    assert page.evaluate(_BOXES) == before
    long_add.click()
    has_text(added, f"DUID {LONG_DUID} is already in the list.")
    assert page.evaluate(_BOXES) == before
    if width == 1280:
        assert before["bottom"] <= before["families"]
    # With the results open and the line full, axe finds nothing and the
    # page never scrolls sideways.
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
