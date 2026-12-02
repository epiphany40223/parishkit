"""The Ministries page's Leaders tabs in the browser (#2418).

The fixture (ministry_leaders_components.py) draws the real page on each
tab. Choosing a leaders tab fetches its panel in place (no reload, no jump,
the tab row held still); the Leaders table sorts in place; and at phone
width each table scrolls sideways in its own box while the page never
does. Axe and the 320 px page-width check for each tab are in
test_components.py's list.
"""

import pytest

from .ministry_leaders_components import PAGE, SORTED
from .waits import eventually, has_attribute, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)

MARK = "document.querySelector('h1').dataset.mark = 'kept'"
MARKED = "document.querySelector('h1').dataset.mark"
ROW_TOP = (
    "document.querySelector('[role=tablist]').getBoundingClientRect().top"
    " + window.scrollY"
)
ADDRESS = "location.pathname + location.search"
FIRST = "document.querySelector('#leaders-table tbody th').textContent.trim()"


def open_page(page, origin, address=PAGE, *, width=1280):
    """Open ``address`` at ``width`` and mark the document."""
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(origin + address)
    visible(page.locator("[role=tablist]"))
    page.evaluate(MARK)


def test_the_leaders_tabs_open_in_place(page, component_origin):
    """Leaders and Leaders by Ministry load their panels in place; the page
    is never reloaded and the tab row never moves."""
    open_page(page, component_origin)
    has_attribute(page.locator("#ministry-tabs-tab-catalog"), "aria-selected", "true")
    top = page.evaluate(ROW_TOP)
    page.locator("#ministry-tabs-tab-leaders").click()
    leaders = page.locator("#ministry-tabs-panel-leaders")
    visible(leaders.get_by_text("Ministry leaders and the Ministries they lead"))
    eventually(page, ADDRESS, PAGE + "?tab=leaders")
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate(ROW_TOP) == top
    # A leader who is not a user links to the import table on Users.
    link = leaders.get_by_role("link", name="Not a user: import on Users")
    assert link.get_attribute("href") == "/admin/users/#leaders-table"
    visible(leaders.get_by_text("None in ParishSoft"))
    page.locator("#ministry-tabs-tab-by-ministry").click()
    coverage = page.locator("#ministry-tabs-panel-by-ministry")
    visible(coverage.get_by_text("No leader in ParishSoft", exact=True))
    visible(
        coverage.get_by_text("No leader with a usable email in ParishSoft", exact=True)
    )
    # There, too, a leader who is not a user is named without a link and
    # their "not a user" links to the import table.
    link = coverage.get_by_role("link", name="Not a user: import on Users").first
    assert link.get_attribute("href") == "/admin/users/#leaders-table"
    assert coverage.get_by_role("link", name="Garcia-Lopez, Anastasia").count() == 0
    visible(coverage.get_by_text("No leader is a user").first)
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate(ROW_TOP) == top


def test_the_leaders_table_sorts_in_place(page, component_origin):
    """The Member heading re-sorts the table without reloading the page."""
    open_page(page, component_origin, PAGE + "?tab=leaders")
    region = page.locator("#leaders-table")
    assert page.evaluate(FIRST) == "Brown, Bo"
    with page.expect_request(lambda request: "leaders_sort=-name" in request.url):
        region.locator("thead a").first.click()
    eventually(page, FIRST, "Staff, Sam")
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate(ADDRESS) == SORTED


@pytest.mark.parametrize("tab", ["leaders", "by-ministry"])
def test_tables_scroll_in_their_own_box_at_phone_width(page, component_origin, tab):
    """At 320 px the page never scrolls sideways; a wide table does, inside
    its own box."""
    open_page(page, component_origin, f"{PAGE}?tab={tab}", width=320)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    box = page.locator(f"#ministry-tabs-panel-{tab} .table-scroll")
    assert box.evaluate("box => box.scrollWidth > box.clientWidth")
