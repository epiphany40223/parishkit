"""The Ministries page's unreadable leaders come in by themselves (#3112).

When the ParishSoft Ministry leaders cannot be read, the Leaders and
Leaders by Ministry tabs each say so in place of their table and promise
to bring them in. live-status-v1.js checks the notice's passive status once
a minute; once that says a re-read would show the leaders, ui-v1.js
re-reads the page's own address once, quietly, in place and passively (UI
conventions, "Pages that update themselves"). The notice can be in a tab
the page was loaded on or one opened in place, and in a tab that is not
shown: that one is re-read when its tab is chosen again, and neither its
answer nor another tab's ever changes the tab the reader is on ("Tabs").
What the reader left in a tab that is not shown never holds the shown
tab's re-read, and is kept.

Each test installs a fake clock, answers the status checks and the page's
re-reads with the fixtures of ministry_leaders_components.py, and marks the
heading, which only a full page load could lose.
"""

from contextlib import suppress

import pytest

from .conftest import NOW
from .ministry_leaders_components import (
    AGAIN,
    PAGE,
    SORTED,
    STATUSES,
    UNREADABLE,
    UNREADABLE_SORTED,
)
from .test_in_place import MARK, MARKED
from .test_report_figures import answer

# Autouse: answer the header's Background work poll, which the component
# server does not serve, so the minutes the clock moves draw nothing else.
from .test_system_health import background_counts  # noqa: F401
from .waits import eventually, focused, has_count, hidden, recorded, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

STATUS = "/admin/parish/ministries/leaders/status/"
NOTICES = {
    "leaders": "#ministry-leaders-unavailable",
    "by-ministry": "#ministry-coverage-unavailable",
}
TABLES = {
    "leaders": "table.ministry-leaders-table",
    "by-ministry": "table.ministry-coverage-table",
}
ADDRESS = "location.pathname + location.search + location.hash"
# Where the tab row is on the page, and where the page is scrolled to.
PLACE = """() => {
    const row = document.querySelector('[role=tablist]').getBoundingClientRect();
    return [row.left, row.top, row.width, row.height, scrollX, scrollY];
}"""
SHOWN = """[...document.querySelectorAll('[role=tabpanel]:not([hidden])')]
    .map((panel) => panel.dataset.tabPanel).join()"""
# The first row's name; undefined until a re-read has drawn the table (#4312).
FIRST = "document.querySelector('#leaders-table tbody th')?.textContent.trim()"


@pytest.fixture(autouse=True)
def settle_routes(page):
    """Let any routed read still being fetched finish before the page
    closes, so its fulfil never fails into the next test (#1850)."""
    yield
    page.unroute_all(behavior="wait")


def tab(page, key):
    """The tab ``key`` of the row."""
    return page.locator(f"#ministry-tabs-tab-{key}")


def opened(page, origin, address):
    """Open ``address`` under a fake clock and mark the page."""
    page.set_viewport_size({"width": 1280, "height": 800})
    page.clock.install(time=NOW)
    page.goto(origin + address)
    page.evaluate(MARK)


def choose(page, key):
    """Choose the tab ``key`` and wait until only its panel shows."""
    tab(page, key).click()
    eventually(page, SHOWN, key)


def statuses(page, origin, key, *states):
    """Answer the tab ``key``'s status checks with ``states`` in turn."""
    return answer(
        page,
        origin,
        lambda url: STATUS in url and url.endswith(f"&tab={key}"),
        *(STATUSES[key][state] for state in states),
    )


def rereads(page, origin, address, *fixtures):
    """Answer the page's own re-reads of ``address`` with ``fixtures``."""
    return answer(
        page, origin, lambda url: url.split("#")[0] == origin + address, *fixtures
    )


def minute(page):
    """Let the answers already sent arrive, then move past one check."""
    page.wait_for_timeout(500)
    page.clock.fast_forward(61_000)


def paused(page):
    """Stop the page's clock a second from now, so a timer runs only when the
    test moves it: what then happens did not wait for a later tick."""
    page.clock.pause_at(page.evaluate("Date.now()") / 1000 + 1)


@pytest.mark.parametrize("opening", ["loaded", "in place"])
@pytest.mark.parametrize("key", ["leaders", "by-ministry"])
def test_the_leaders_come_in_by_themselves(page, component_origin, key, opening):
    """On each tab, loaded or opened from the Catalog while the leaders are
    unreadable: the status is checked once a minute, not faster, and once
    ready the page re-reads itself once, passively. The table takes the
    notice's place with no reload; the address, the chosen tab, focus and
    the tab row stay; and nothing is checked after that."""
    address = f"{UNREADABLE}?tab={key}"
    opened(page, component_origin, address if opening == "loaded" else UNREADABLE)
    if opening == "in place":
        choose(page, key)
    notice = page.locator(NOTICES[key])
    visible(notice)
    assert "appear here by themselves" in notice.inner_text()
    tab(page, key).focus()
    place = page.evaluate(PLACE)
    reads = statuses(page, component_origin, key, "waiting", "ready")
    page_reads = rereads(page, component_origin, address, f"{PAGE}?tab={key}")
    page.clock.fast_forward(10_000)
    page.evaluate("() => true")  # One round trip after the clock jump.
    assert reads == []
    page.clock.fast_forward(51_000)
    recorded(page, reads, 1)
    assert reads[0][0].endswith(f"{STATUS}?shown=3&retry=1&tab={key}")
    visible(notice)
    assert page_reads == []
    minute(page)
    recorded(page, reads, 2)
    visible(page.locator(TABLES[key]))
    has_count(notice, 0)
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate(ADDRESS) == address
    assert page.evaluate(SHOWN) == key
    assert page.evaluate(PLACE) == place
    focused(tab(page, key))
    assert len(page_reads) == 1
    assert page_reads[0][1] == "passive"
    for _ in range(3):
        minute(page)
    page.wait_for_timeout(500)
    assert len(reads) == 2
    assert len(page_reads) == 1


def test_the_chosen_sort_is_kept(page, component_origin):
    """The re-read is the address's own view: the table arrives in the sort
    the address names."""
    opened(page, component_origin, UNREADABLE_SORTED)
    visible(page.locator(NOTICES["leaders"]))
    statuses(page, component_origin, "leaders", "ready")
    page_reads = rereads(page, component_origin, UNREADABLE_SORTED, SORTED)
    minute(page)
    recorded(page, page_reads, 1)
    eventually(page, FIRST, "White, Grace")
    assert page.evaluate(ADDRESS) == UNREADABLE_SORTED


def test_leaders_still_unreadable_wait_for_newer_data(page, component_origin):
    """A re-read that still cannot read the leaders draws the notice again,
    and its checks go on at the same pace, now for newer data only."""
    opened(page, component_origin, f"{UNREADABLE}?tab=leaders")
    reads = statuses(page, component_origin, "leaders", "ready", "waiting")
    page_reads = rereads(
        page, component_origin, f"{UNREADABLE}?tab=leaders", AGAIN["leaders"]
    )
    minute(page)
    recorded(page, page_reads, 1)
    has_count(page.locator("[data-live-status][data-live-url*='shown=3&tab']"), 1)
    visible(page.locator(NOTICES["leaders"]))
    minute(page)
    recorded(page, reads, 2)
    assert reads[1][0].endswith(f"{STATUS}?shown=3&tab=leaders")
    assert len(page_reads) == 1


def test_a_tab_that_is_not_shown_waits_until_it_is_chosen(page, component_origin):
    """Both leaders tabs were opened while unreadable, and both become ready
    while the reader searches the Catalog: the Catalog, its search and its
    focus stay as they are and neither tab is read. Choosing each tab
    brings its own table in at once, with no further check."""
    opened(page, component_origin, UNREADABLE)
    for key in NOTICES:
        choose(page, key)
        visible(page.locator(NOTICES[key]))
    choose(page, "catalog")
    search = page.locator("#ministry-query")
    search.fill("Cho")
    place = page.evaluate(PLACE)
    reads = {
        key: statuses(page, component_origin, key, "ready", "waiting")
        for key in NOTICES
    }
    page_reads = {
        key: rereads(
            page, component_origin, f"{UNREADABLE}?tab={key}", f"{PAGE}?tab={key}"
        )
        for key in NOTICES
    }
    minute(page)
    for key in NOTICES:
        recorded(page, reads[key], 1)
    minute(page)
    page.wait_for_timeout(500)
    assert [len(page_reads[key]) for key in NOTICES] == [0, 0]
    assert [len(reads[key]) for key in NOTICES] == [1, 1]
    assert page.evaluate(SHOWN) == "catalog"
    assert page.evaluate(PLACE) == place
    assert search.input_value() == "Cho"
    focused(search)
    for key in NOTICES:
        choose(page, key)
        visible(page.locator(TABLES[key]))
        has_count(page.locator(NOTICES[key]), 0)
        assert page.evaluate(ADDRESS) == f"{UNREADABLE}?tab={key}"
        assert page.evaluate(SHOWN) == key
        assert len(page_reads[key]) == 1
        assert page_reads[key][0][1] == "passive"
        page.wait_for_timeout(300)
    choose(page, "catalog")
    assert search.input_value() == "Cho"
    assert page.evaluate(PLACE) == place
    assert page.evaluate(MARKED) == "kept"


SETTLED = "#ministry-tabs-panel-{} a[data-reread]"


def test_both_tabs_come_in_at_once_when_chosen_quickly(page, component_origin):
    """Both tabs are ready. Choosing Leaders by Ministry while the Leaders
    tab's re-read is still on its way drops that one and reads this tab at
    once, without moving the clock; Leaders comes in when chosen again."""
    from playwright.sync_api import Error

    opened(page, component_origin, UNREADABLE)
    for key in NOTICES:
        choose(page, key)
        visible(page.locator(NOTICES[key]))
    choose(page, "catalog")
    for key in NOTICES:
        statuses(page, component_origin, key, "ready")
    held = []
    address = f"{component_origin}{UNREADABLE}?tab=leaders"
    page.route(
        lambda url: url.split("#")[0] == address, lambda route: held.append(route)
    )
    coverage = rereads(
        page,
        component_origin,
        f"{UNREADABLE}?tab=by-ministry",
        f"{PAGE}?tab=by-ministry",
    )
    minute(page)
    for key in NOTICES:
        has_count(page.locator(SETTLED.format(key)), 1)
    paused(page)
    choose(page, "leaders")
    recorded(page, held, 1)
    choose(page, "by-ministry")
    # The page gave that read up; the route still needs its answer.
    with suppress(Error):
        held[0].abort()
    visible(page.locator(TABLES["by-ministry"]))
    assert len(coverage) == 1
    choose(page, "leaders")
    recorded(page, held, 2)
    held[1].fulfill(response=held[1].fetch(url=f"{component_origin}{PAGE}?tab=leaders"))
    visible(page.locator(TABLES["leaders"]))


def test_a_hidden_tab_never_takes_the_shown_tabs_turn(page, component_origin):
    """Leaders is shown and ready, but its re-read waits while text is
    selected. Leaders by Ministry, opened earlier and not shown, becomes
    ready meanwhile. Once the selection goes, Leaders comes in."""
    opened(page, component_origin, f"{UNREADABLE}?tab=leaders")
    page.clock.fast_forward(20_000)
    choose(page, "by-ministry")
    visible(page.locator(NOTICES["by-ministry"]))
    choose(page, "leaders")
    for key in NOTICES:
        statuses(page, component_origin, key, "ready")
    page_reads = rereads(
        page, component_origin, f"{UNREADABLE}?tab=leaders", f"{PAGE}?tab=leaders"
    )
    page.evaluate("getSelection().selectAllChildren(document.querySelector('h1'))")
    # Leaders' own check first, then the later one of the tab not shown.
    page.clock.fast_forward(41_000)
    has_count(page.locator(SETTLED.format("leaders")), 1)
    has_count(page.locator(SETTLED.format("by-ministry")), 0)
    page.clock.fast_forward(20_000)
    has_count(page.locator(SETTLED.format("by-ministry")), 1)
    page.wait_for_timeout(300)
    assert page_reads == []
    page.evaluate("getSelection().removeAllRanges()")
    page.clock.fast_forward(6_000)
    visible(page.locator(TABLES["leaders"]))
    assert len(page_reads) == 1


# What the reader can leave behind in the Catalog: a page number typed but
# not applied, and selected text.
LEFT = {
    "typed": "box => { box.value = '7'; box.blur(); }",
    "selected": "() => getSelection().selectAllChildren("
    "document.querySelector('#ministry-table-caption'))",
}


@pytest.mark.parametrize("left", sorted(LEFT))
def test_what_is_left_in_a_hidden_tab_holds_nothing(page, component_origin, left):
    """The Leaders tab's re-read does not wait for what was left in the
    Catalog, which keeps it: the table comes in as soon as it is ready, and
    a page number typed in the Catalog is still there afterwards."""
    opened(page, component_origin, f"{UNREADABLE}?tab=leaders")
    visible(page.locator(NOTICES["leaders"]))
    choose(page, "catalog")
    box = page.locator("#ministry-tabs-panel-catalog [data-page-number]").first
    visible(box)
    box.evaluate(LEFT[left])
    # Back shows Leaders without a click, which would clear the rest.
    page.go_back()
    eventually(page, SHOWN, "leaders")
    statuses(page, component_origin, "leaders", "ready")
    page_reads = rereads(
        page, component_origin, f"{UNREADABLE}?tab=leaders", f"{PAGE}?tab=leaders"
    )
    paused(page)
    minute(page)
    visible(page.locator(TABLES["leaders"]))
    assert len(page_reads) == 1
    assert page.evaluate(MARKED) == "kept"
    choose(page, "catalog")
    assert box.input_value() == ("7" if left == "typed" else "1")


def test_focus_left_in_a_hidden_tab_holds_nothing(page, component_origin):
    """Leaders became ready while the reader was in the Catalog's Page box.
    Back, which moves no focus, shows Leaders and reads it at once, although
    the box it hides still has focus at that moment."""
    opened(page, component_origin, f"{UNREADABLE}?tab=leaders")
    choose(page, "catalog")
    statuses(page, component_origin, "leaders", "ready")
    page_reads = rereads(
        page, component_origin, f"{UNREADABLE}?tab=leaders", f"{PAGE}?tab=leaders"
    )
    minute(page)
    has_count(page.locator(SETTLED.format("leaders")), 1)
    paused(page)
    box = page.locator("#ministry-tabs-panel-catalog [data-page-number]").first
    box.focus()
    focused(box)
    page.go_back()
    visible(page.locator(TABLES["leaders"]))
    assert len(page_reads) == 1
    assert page.evaluate(MARKED) == "kept"


def test_choosing_another_tab_overtakes_the_re_read(page, component_origin):
    """The reader moves to the Catalog while the Leaders tab's own re-read
    is still on its way: the Catalog and its address stay, with only its
    panel shown, and the leaders come in once their tab is chosen again."""
    address = f"{UNREADABLE}?tab=leaders"
    opened(page, component_origin, UNREADABLE)
    choose(page, "leaders")
    visible(page.locator(NOTICES["leaders"]))
    statuses(page, component_origin, "leaders", "ready")
    table = component_origin + f"{PAGE}?tab=leaders"
    held, served = [], []

    def hold(route):
        """Keep the first re-read waiting; answer any later one."""
        if not held:
            held.append(route)
            return
        served.append(route.request.url)
        route.fulfill(response=route.fetch(url=table))

    page.route(lambda url: url.split("#")[0] == component_origin + address, hold)
    minute(page)
    recorded(page, held, 1)
    choose(page, "catalog")
    # The answer arrives now, unless the page already gave the read up.
    from playwright.sync_api import Error

    answered = held[0].fetch(url=table)
    with suppress(Error):
        held[0].fulfill(response=answered)
    page.wait_for_timeout(500)
    assert page.evaluate(SHOWN) == "catalog"
    # The Catalog comes back at the address it was last shown at.
    assert page.evaluate(ADDRESS) == UNREADABLE
    hidden(page.locator(TABLES["leaders"]))
    assert served == []
    choose(page, "leaders")
    visible(page.locator(TABLES["leaders"]))
    has_count(page.locator(NOTICES["leaders"]), 0)
    assert page.evaluate(ADDRESS) == address
    assert len(served) == 1
    assert page.evaluate(MARKED) == "kept"
