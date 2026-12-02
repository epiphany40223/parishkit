"""Send this email to chosen Families' Find a Family to add box (#531).

The page is ``family_test_components.PICK``: its header offers Find a Family,
so the page has its own box too. Each test answers the box's search route
itself with the real Add answer (``pick_answer``), so it can read what was
posted. Add puts a DUID on a new line of the Family IDs box, never twice and
never past ten, and the page's own checks run on it as for typing.
"""

from urllib.parse import parse_qs

import pytest

from .family_test_components import PICK, PICK_FIND, pick_answer
from .waits import has_text, has_value, recorded, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)


def _answer(page):
    """Answer every search with the Add answer; return the posted fields."""
    seen = []
    body = pick_answer()

    def handle(route):
        """Record the posted fields and answer with the Add results."""
        seen.append(parse_qs(route.request.post_data or ""))
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

    page.route("**" + PICK_FIND + "*", handle)
    return seen


def _search(page, component_origin):
    """Open the page and search the add box for "examp"; return its parts."""
    seen = _answer(page)
    page.goto(component_origin + PICK)
    field = page.get_by_role("searchbox", name="Find a Family to add")
    field.fill("examp")
    results = page.locator("#family-test-search-results")
    visible(results)
    recorded(page, seen, 1)
    return seen, results, page.locator("[data-find-family-added]")


def _reopen(page, results):
    """Return to the add box and reopen its answer (Down arrow), as a reader
    does after typing in the Family IDs box closed it."""
    page.get_by_role("searchbox", name="Find a Family to add").press("ArrowDown")
    visible(results)


def test_add_puts_each_duid_in_the_list_once(page, component_origin):
    """Add writes the DUID on its own line and says so; a repeat is refused.

    The search posts pick=1 to the header's route; the results stay open and
    the Family IDs box reads as typed, so Check is available. A Family with
    no campaign record has no Add.
    """
    seen, results, added = _search(page, component_origin)
    assert seen[0]["search"] == ["examp"] and seen[0]["pick"] == ["1"]
    has_text(
        results.locator("[data-find-family-summary]"),
        "12 Families found. The first 3 are listed; type more of the name to "
        "narrow the search.",
    )
    assert results.get_by_role("link").count() == 0
    assert results.get_by_role("button").count() == 2
    assert "Not in this campaign" in results.inner_text()
    families = page.locator("#id_families")
    check = page.get_by_role("button", name="Check these Families")
    assert check.is_disabled()
    results.get_by_role("button", name="Add Example 1, Anna and Ben").click()
    has_value(families, "101")
    has_text(added, "Added Example 1, Anna and Ben (DUID 101) to the list.")
    visible(results)
    results.get_by_role("button", name="Add Example 2, Anna and Ben").click()
    has_value(families, "101\n102")
    results.get_by_role("button", name="Add Example 1, Anna and Ben").click()
    has_value(families, "101\n102")
    has_text(added, "Example 1, Anna and Ben (DUID 101) is already in the list.")
    # The list reads as typed: the page's DUID check and Check's gate agree.
    assert check.is_enabled()
    # A DUID typed with a comma or leading zero is the same Family.
    families.fill("0,102")
    _reopen(page, results)
    results.get_by_role("button", name="Add Example 2, Anna and Ben").click()
    has_value(families, "0,102")
    has_text(added, "Example 2, Anna and Ben (DUID 102) is already in the list.")


def test_add_stops_at_the_list_limit(page, component_origin):
    """A list already holding ten DUIDs is left as it is, and says why."""
    _seen, results, added = _search(page, component_origin)
    families = page.locator("#id_families")
    full = "\n".join(str(number) for number in range(1, 11))
    families.fill(full)
    _reopen(page, results)
    results.get_by_role("button", name="Add Example 1, Anna and Ben").click()
    has_value(families, full)
    has_text(added, "The list already has 10 Families, the most one check takes.")
