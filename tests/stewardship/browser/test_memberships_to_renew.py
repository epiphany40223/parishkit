"""Memberships to renew (#3361) on the new base, in each engine.

Each state fits 1366 and 320 px with no sideways page scroll (a wide table
scrolls inside its own region, UI-R-030), loads no classic sheet and passes
axe in light and dark (UI-A-002), every Status badge included. Its table
sorts in place (ui-v1.js), as every GET table does, and an in-place Apply
brings the chosen Ministry's counts into the Status menu it keeps.
"""

import pytest

from .conftest import NOW
from .memberships_to_renew_components import (
    CHOIR,
    EMPTY,
    EVERY,
    PATH,
    STILL_WAITING,
    TAKEN,
    TESTING,
    WAITING,
)
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_report_figures import answer

# Autouse: answer the header's Background work poll, which the component server
# does not serve, so the minutes the clock moves draw nothing else.
from .test_system_health import background_counts  # noqa: F401
from .test_table_sorting import MARK, MARKED, sort_heading
from .waits import has_attribute, has_count, has_text, recorded, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PAGE = "Memberships to renew"
REFUSED = "Memberships to renew unavailable"
OTHERS = "Export the memberships that aren't on this list"
PAGES = {
    PATH: PAGE,
    EVERY: PAGE,
    TESTING: PAGE,
    EMPTY: PAGE,
    WAITING: PAGE,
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


def test_the_refused_data_notice_goes_in_place(page, component_origin):
    """Checked once a minute. Once ParishSoft's data is in, the notice goes, what
    is below stays where it is (UI-R-011), a screen reader is told, and the page
    re-reads itself once, passively, for its new rows (#4463)."""
    page.clock.install(time=NOW)
    page.goto(component_origin + WAITING)
    page.evaluate(MARK)
    notice = page.locator("[data-refused-refresh]")
    visible(notice)
    # The time is shown as a reader's own, not as the server's words.
    assert "after October 20, 2054" in notice.inner_text()
    filters, spoken = page.locator("#table-filters"), "[data-live-announcer]"
    top = filters.bounding_box()["y"]
    reads = answer(
        page,
        component_origin,
        lambda url: "/refused-refresh/status/" in url,
        STILL_WAITING,
        TAKEN,
    )
    page_reads = answer(
        page, component_origin, lambda url: url == component_origin + WAITING, PATH
    )
    page.clock.fast_forward(50_000)
    page.evaluate("() => true")  # One round trip after the clock jump.
    assert reads == []
    page.clock.fast_forward(11_000)
    recorded(page, reads, 1)
    page.wait_for_timeout(500)
    visible(notice)
    assert page_reads == []
    page.clock.fast_forward(61_000)
    recorded(page, page_reads, 1)
    has_count(notice, 0)
    assert "has taken in ParishSoft's new data" in page.locator(spoken).inner_text()
    assert abs(filters.bounding_box()["y"] - top) < 1
    assert page.evaluate(MARKED) == "kept"
    assert (len(reads), len(page_reads)) == (2, 1)
    assert reads[0][1] == page_reads[0][1] == "passive"
    page.unroute_all(behavior="wait")


def test_every_column_shows_on_a_laptop(page, component_origin):
    """With headings that wrap, the default view is no wider than its box at
    1366 px, every DUID in its own column (#4464). Every status, with its
    longer badges, may still scroll in the box."""
    open_page(page, component_origin, PATH, width=1366)
    styled(page)
    box = page.locator("#table .table-scroll")
    assert box.evaluate("(node) => node.scrollWidth - node.clientWidth") <= 0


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


def test_the_other_memberships_have_their_own_file(page, component_origin):
    """The line above the filters leads to their export row, which posts the
    second list and none of the page's filters. With none of them the line
    says so and the buttons are unavailable (#4462)."""
    page.goto(component_origin + PATH)
    line = page.locator("#renewals-others")
    assert line.inner_text() == (
        "Memberships not on this list that end before December 31, 2055: "
        "1,203. Export them"
    )
    line.get_by_role("link").click()
    row = page.get_by_role("group", name=OTHERS, exact=True)
    visible(row)
    posted = page.locator("#other-memberships-export").evaluate(
        "(form) => [...new FormData(form).keys()].filter((name) => "
        "name !== 'csrfmiddlewaretoken').sort()"
    )
    assert "list" in posted and not {"status", "ministry", "sort"} & set(posted)
    assert row.locator("button[aria-disabled=true]").count() == 0
    page.goto(component_origin + EMPTY)
    assert line.inner_text() == (
        "Memberships not on this list that end before December 31, 2055: 0"
    )
    assert row.locator("button[aria-disabled=true]").count() == 3


def test_the_testing_notice_is_in_the_table_region(page, component_origin):
    """The Testing answers notice redraws with the rows it describes."""
    page.goto(component_origin + TESTING)
    notice = page.locator("#table [data-testing-answers]")
    assert notice.inner_text().startswith("Testing answers:")
