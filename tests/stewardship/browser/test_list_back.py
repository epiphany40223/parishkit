"""Back from another page shows a list and its search box in step (#4447).

A list's search is private, so it never enters the address: Back draws the
whole list. The ui-conventions spec, "Reload on a POST report": the browser
must not put the typed search back in the box over it, nor in the hidden
fields of the list's file. An engine that keeps the whole page in memory
shows the searched list again, with its search. Either way the two agree.
"""

import re

import pytest

from .pledges_components import ADDRESS, EVERY, EVERY_ADDRESS
from .test_table_sorting import MARK, MARKED, fulfil_post_with
from .waits import eventually, has_count, has_text, has_value

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
SEARCH = "Family 05"
# The search each list form would send, by its form's id.
SENT = """() => Object.fromEntries(["table-filters", "table-export"].map((id) =>
    [id, new FormData(document.getElementById(id)).get("search") || ""]))"""


def test_back_shows_the_list_and_its_search_in_step(page, component_origin):
    """Every stage and a search applied, another page opened, then Back: the
    Stage, which the address keeps, still shows, and the search box says what
    the list shows."""
    page.goto(component_origin + ADDRESS)
    fulfil_post_with(
        page,
        "**/admin/reports/financial/pledges/",
        component_origin,
        lambda request: EVERY,
    )
    page.get_by_label("Stage").select_option("all")
    box = page.get_by_label("Search Family name or Family DUID")
    box.fill(SEARCH)
    page.get_by_role("button", name="Apply filters").click()
    page.wait_for_url(component_origin + EVERY_ADDRESS)
    # The fixture's answer lists every pledge, unsearched; the real one's file
    # form holds the search, written in by the script, as here.
    page.locator("#table-export").evaluate(
        "(form, search) => { form.elements.search.value = search; }", SEARCH
    )
    page.evaluate(MARK)
    # No route is left, so Back's own fetch goes straight to the server.
    page.unroute_all()
    page.goto(component_origin + "/ministries")
    page.go_back()
    page.wait_for_url(component_origin + EVERY_ADDRESS)
    has_value(page.get_by_label("Stage"), "all")
    has_count(page.locator("#table tbody tr"), 6)
    # Kept whole in memory, the page still is the searched one.
    kept = page.evaluate(MARKED) == "kept"
    has_value(box, SEARCH if kept else "")
    eventually(page, "document.readyState", "complete")
    typed = SEARCH if kept else ""
    assert page.evaluate(SENT) == {"table-filters": typed, "table-export": typed}


# What Back leaves of a search: words, never the name that was typed (#4464).
CLEARED = "Your search was cleared. To search again, type it again."
STATE = "() => JSON.stringify(history.state)"


def searched(page, origin, box):
    """Apply SEARCH; the answer holds it in the box, as the real page's does."""

    def handle(route):
        if route.request.method != "POST":
            route.continue_()
            return
        found = route.fetch(url=origin + EVERY, method="GET")
        body = re.sub(
            r'(<input[^>]*name="search"[^>]*?)value=""',
            rf'\1value="{SEARCH}"',
            found.text(),
        )
        assert SEARCH + '"' in body
        route.fulfill(response=found, body=body)

    page.route("**/admin/reports/financial/pledges/", handle)
    box.fill(SEARCH)
    page.get_by_role("button", name="Apply filters").click()
    page.wait_for_url(origin + EVERY_ADDRESS)
    eventually(page, "() => Boolean(history.state?.searched)")
    page.unroute_all()


def test_a_reload_says_that_the_search_was_cleared(page, component_origin):
    """Once, on the notice line, moving nothing; the name itself is kept
    nowhere in the browser. A second reload has nothing to say."""
    page.goto(component_origin + ADDRESS)
    box = page.get_by_label("Search Family name or Family DUID")
    line = page.locator(".worklist-notice")
    assert line.inner_text() == ""
    place = page.locator("#table").evaluate("(node) => node.offsetTop")
    searched(page, component_origin, box)
    assert SEARCH not in page.evaluate(STATE)
    assert page.evaluate("sessionStorage.length + localStorage.length") == 0
    page.reload()
    has_text(line.locator("p"), CLEARED)
    has_value(box, "")
    has_text(page.get_by_role("status").filter(has_text="cleared").first, CLEARED)
    assert page.locator("#table").evaluate("(node) => node.offsetTop") == place
    assert "Family" not in page.url
    page.reload()
    eventually(page, "document.readyState", "complete")
    has_count(line.locator("p"), 0)


def test_a_list_that_was_not_searched_says_nothing(page, component_origin):
    """A Stage applied without a search, then a reload; and a search that
    was cleared again before it."""
    page.goto(component_origin + ADDRESS)
    box = page.get_by_label("Search Family name or Family DUID")
    searched(page, component_origin, box)
    fulfil_post_with(
        page,
        "**/admin/reports/financial/pledges/",
        component_origin,
        lambda request: EVERY,
    )
    box.fill("")
    page.get_by_role("button", name="Apply filters").click()
    eventually(page, "() => history.state?.searched === false")
    page.unroute_all()
    page.reload()
    eventually(page, "document.readyState", "complete")
    has_count(page.locator(".worklist-notice p"), 0)
