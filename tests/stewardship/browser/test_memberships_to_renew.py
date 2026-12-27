"""Memberships to renew (#3361) on the new base, in each engine.

Each state fits 1366 and 320 px with no sideways page scroll (a wide table
scrolls inside its own region, UI-R-030), loads no classic sheet and passes
axe in light and dark (UI-A-002), every Status badge included. Its table
sorts in place (ui-v1.js), as every GET table does, and an in-place Apply
brings the chosen Ministry's counts into the Status menu it keeps.
"""

import pytest

from .memberships_to_renew_components import CHOIR, EMPTY, EVERY, PATH, TESTING
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_table_sorting import MARK, MARKED, sort_heading
from .waits import has_attribute, has_count, has_text, styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PAGE = "Memberships to renew"
REFUSED = "Memberships to renew unavailable"
PAGES = {
    PATH: PAGE,
    EVERY: PAGE,
    TESTING: PAGE,
    EMPTY: PAGE,
    "/memberships-to-renew-error-400": REFUSED,
    "/memberships-to-renew-error-503": REFUSED,
}
FAMILIES = "#table tbody th[scope=row]"
# Whether a classic sheet is loaded, whether the page scrolls sideways, and
# the elements past the page column outside a table's own scroll region.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: [...document.querySelectorAll('main .page *')]
      .filter((el) => el.checkVisibility())
      .filter((el) => !el.closest('.table-scroll, .visually-hidden'))
      .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
      .map((el) => el.tagName + '.' + el.className)
      .slice(0, 5),
    heading: document.querySelector('main .page-header h1').textContent.trim(),
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_the_page_fits_and_passes_axe(
    page, component_origin, axe_source, path, width, scheme
):
    """No classic sheet, no sideways scroll, nothing past the page column,
    the page's heading and no axe violation."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    assert page.evaluate(LAYOUT) == {
        "classic": False,
        "sideways": False,
        "past": [],
        "heading": PAGES[path],
    }
    assert axe_violations(page, axe_source) == []
    assert problems == []


def test_the_table_sorts_in_place(page, component_origin):
    """A heading re-sorts the table in place; the page never reloads."""
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    assert page.locator(FAMILIES).first.inner_text() == "Family 00, Ann"
    page.locator("#table").get_by_role("link", name="Family (sort descending)").click()
    has_text(page.locator(FAMILIES).first, "Family 08, Ann")
    has_attribute(sort_heading(page, "family"), "aria-sort", "descending")
    assert page.evaluate(MARKED) == "kept"


def test_a_filter_applies_in_place_and_updates_the_counts(page, component_origin):
    """Apply swaps the rows in place and the Status menu, which keeps its
    element, takes the chosen Ministry's counts (data-sync-options, #3361
    review P2-2); the page never reloads."""
    # The in-place Apply asks for the page with Choir chosen.
    page.route(
        lambda url: (
            url.startswith(component_origin + PATH + "?") and "ministry=5" in url
        ),
        lambda route: route.fulfill(
            response=route.fetch(url=component_origin + CHOIR, method="GET")
        ),
    )
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    menu = page.locator("#renewals-status option")
    assert menu.all_text_contents() == [
        "To renew (18)",
        "Leave to review (1)",
        "Renewed (8)",
        "No end date (1)",
        "Role no longer counts (1)",
        "Member gone (1)",
        "Every status (30)",
    ]
    has_count(page.locator("#table tbody tr"), 18)
    page.locator("#renewals-ministry").select_option("5")
    page.get_by_role("button", name="Apply filters").click()
    has_count(page.locator("#table tbody tr"), 6)
    has_text(menu.first, "To renew (6)")
    assert menu.all_text_contents() == [
        "To renew (6)",
        "Leave to review (0)",
        "Renewed (8)",
        "No end date (1)",
        "Role no longer counts (0)",
        "Member gone (0)",
        "Every status (15)",
    ]
    assert page.locator("#renewals-ministry").input_value() == "5"
    assert page.evaluate(MARKED) == "kept"


def test_the_testing_notice_is_in_the_table_region(page, component_origin):
    """The Testing answers notice redraws with the rows it describes."""
    page.goto(component_origin + TESTING)
    notice = page.locator("#table [data-testing-answers]")
    assert notice.inner_text().startswith("Testing answers:")
