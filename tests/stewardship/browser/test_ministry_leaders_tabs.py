"""The Ministries page's Leaders tabs in the browser (#2418).

The fixture (ministry_leaders_components.py) draws the real page on each
tab. Choosing a leaders tab fetches its panel in place (no reload, no jump,
the tab row held still); both name a leader with no usable email; the
Leaders table sorts in place, its export row (#2523) following the sort; and
at narrow widths (320 and 400 px) the
page never scrolls sideways, the Leaders table scrolling in its own box.
Axe and the 320 px page-width check for each tab are in test_components.py's
list.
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
    # A leader with no usable email is named, with no address and no link.
    visible(leaders.get_by_text("No usable email in ParishSoft", exact=True))
    grace = leaders.locator("tr", has_text="White, Grace")
    assert grace.locator("a").count() == 0
    page.locator("#ministry-tabs-tab-by-ministry").click()
    coverage = page.locator("#ministry-tabs-panel-by-ministry")
    visible(coverage.get_by_text("No leader in ParishSoft", exact=True))
    visible(
        coverage.get_by_text("No leader with a usable email in ParishSoft", exact=True)
    )
    council = coverage.locator("tr", has_text="Parish council")
    assert "White, Grace: no usable email" in council.inner_text()
    assert council.locator("a").count() == 0
    # The Leaders who are users count column is gone.
    headings = coverage.locator("thead th").all_inner_texts()
    assert len(headings) == 2 and headings[0].startswith("Ministry")
    assert headings[1] == "Leaders"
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
    eventually(page, FIRST, "White, Grace")
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate(ADDRESS) == SORTED


SORT = "document.querySelector('#leaders-export [name=sort]').value"


def test_the_export_row_follows_the_tab_and_its_sort(page, component_origin):
    """Each tab opened in place has its own export row below its table, with
    the browser's zone; an in-place sort is what the Leaders row posts. No
    row is on the Catalog tab, and at 320 px it fits its panel."""
    open_page(page, component_origin, width=320)
    assert page.locator(".export-actions").count() == 0
    page.locator("#ministry-tabs-tab-leaders").click()
    row = page.get_by_role("group", name="Export these leaders", exact=True)
    visible(row)
    assert row.get_by_role("button").all_inner_texts() == ["Export XLSX", "Export CSV"]
    form = page.locator("#leaders-export")
    eventually(
        page,
        "document.querySelector('#leaders-export [name=browser_timezone]').value",
        "America/Los_Angeles",
    )
    assert page.evaluate(SORT) == "name"
    page.locator("#leaders-table thead a").first.click()
    eventually(page, FIRST, "White, Grace")
    eventually(page, SORT, "-name")
    table = page.locator("#leaders-table").bounding_box()
    assert form.bounding_box()["y"] >= table["y"] + table["height"] - 1
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.locator("#ministry-tabs-tab-by-ministry").click()
    row = page.get_by_role("group", name="Export these Ministries", exact=True)
    visible(row)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.evaluate(MARKED) == "kept"


@pytest.mark.parametrize("width", [320, 400])
@pytest.mark.parametrize("tab", ["leaders", "by-ministry"])
def test_tables_scroll_in_their_own_box_at_phone_width(
    page, component_origin, tab, width
):
    """At 320 and 400 px the page never scrolls sideways. The six-column
    Leaders table scrolls inside its own box; Leaders by Ministry, now two
    columns, wraps its cells and stays inside its box."""
    open_page(page, component_origin, f"{PAGE}?tab={tab}", width=width)
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    box = page.locator(f"#ministry-tabs-panel-{tab} .table-scroll")
    assert box.evaluate("box => box.getBoundingClientRect().right") <= width
    if tab == "leaders":
        assert box.evaluate("box => box.scrollWidth > box.clientWidth")
