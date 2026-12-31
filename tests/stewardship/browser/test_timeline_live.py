"""The Family hub's Timeline tab updates itself; What happened fits (#2197).

The Timeline table re-reads itself quietly every 60 seconds (UX
conventions, "Pages that update themselves", lists that others add to):
each test installs a fake clock, answers the page's own passive re-reads
with a later version of it (``timeline_components.LIVE``, two more lines)
or with the empty answer an unchanged read gets, and sets a mark outside
every region, which only a full page load could lose. The read waits while
the pointer is over the Timeline panel or focus is in it, while the pointer
is over the summary (#4447), and while its
tab is not shown; one on its way when another tab is chosen is dropped
(#3112). The What happened column keeps its words whole at
1280 px on both Timelines, and neither page scrolls sideways at 320 px.
"""

from contextlib import suppress
from urllib.parse import urlsplit

import pytest

from .automation_components import canonical
from .conftest import NOW
from .timeline_components import ADMIN, DRAWN, EMAILS, LIVE, TAB
from .user_timeline_components import PAGE as USER_PAGE
from .waits import eventually, has_count, has_text, hidden, recorded

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

VIEWPORT = {"width": 1280, "height": 800}
# A little more than the 60-second pace, and than the 5-second retry tick.
TICK = 61 * 1000
SHORT = 6 * 1000
MARK = "document.querySelector('h1').dataset.mark = 'kept'"
MARKED = "document.querySelector('h1').dataset.mark"
FIRST_LINE = "#table tbody tr:first-child th"
PROBLEM = "[data-reread-problem]"
# Every word in a What happened cell (heading or line) that the browser
# broke across lines: the tops of its range's boxes differ.
BROKEN_WORDS = """() => [...document.querySelectorAll(
  ".timeline-table .timeline-what, .timeline-table tbody th")].flatMap((cell) => {
  const broken = [];
  const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    for (const match of node.data.matchAll(/\\S+/g)) {
      const range = document.createRange();
      range.setStart(node, match.index);
      range.setEnd(node, match.index + match[0].length);
      const boxes = [...range.getClientRects()];
      const tops = new Set(boxes.map((box) => Math.round(box.top)));
      if (tops.size > 1) broken.push(match[0]);
    }
  }
  return broken;
})"""


# Long Details on every line, and the first three lines' words the long
# labels of a real Timeline, so the column is as squeezed as it gets.
SQUEEZE = """() => {
  const rows = [...document.querySelectorAll("table:has(.timeline-what) tbody tr")]
    .filter((row) => row.cells.length === 3);
  const long = "Email address for Adams, Ann; by staff@example.org; ".repeat(8);
  rows.forEach((row) => { row.cells[2].textContent = long; });
  ["Submissions", "Reminder", "Invitation"].forEach((word, index) => {
    if (rows[index]) rows[index].cells[1].textContent = `${word} sent`;
  });
  return rows.length;
}"""


def passive_reads(page, origin, answer=None, *, through=False):
    """Answer the page's passive re-reads of the Timeline with ``LIVE``, or
    with ``answer`` (a body) when given, or let them through to the page
    their address names (``through``); every other request goes through.
    Returns the list of the re-reads' headers, each with its ``url``."""
    reads = []
    path = urlsplit(origin + ADMIN).path

    def handle(route):
        """Serve a passive re-read; let loads and tab fetches through."""
        headers = route.request.headers
        if headers.get("x-parishkit-read") != "passive":
            route.continue_()
            return
        reads.append(headers | {"url": route.request.url})
        if through:
            route.continue_()
            return
        if answer is not None:
            route.fulfill(status=200, content_type="text/html", body=answer)
            return
        route.fulfill(response=route.fetch(url=origin + LIVE, method="GET"))

    page.route(lambda url: urlsplit(url).path == path, handle)
    return reads


def opened(page, origin):
    """Open the hub on its Timeline tab under a fake clock, mark it, and rest
    the pointer outside the Timeline panel."""
    page.set_viewport_size(VIEWPORT)
    page.clock.install(time=NOW)
    page.goto(origin + ADMIN)
    page.evaluate(MARK)
    page.mouse.move(VIEWPORT["width"] - 2, 2)
    return page.locator("#table").get_attribute("data-reread-seen")


def test_new_lines_join_the_table_in_place(page, component_origin):
    """A minute on, the table re-reads itself passively, sending the digest
    of the lines it drew, and the new lines join newest first: no reload,
    nothing said about it."""
    seen = opened(page, component_origin)
    reads = passive_reads(page, component_origin)
    assert seen
    assert page.locator("#table").get_by_text("Handled").count() == 0
    page.clock.fast_forward(TICK)
    has_text(page.locator(FIRST_LINE), "Handled")
    assert page.evaluate(MARKED) == "kept"
    assert page.url == component_origin + ADMIN
    assert len(reads) == 1
    assert reads[0]["x-parishkit-seen"] == seen
    # The fresh region carries the digest of the lines it now draws.
    assert page.locator("#table").get_attribute("data-reread-seen") != seen
    assert page.locator(PROBLEM).count() == 0


def test_submitted_follows_a_form_entered_in_another_tab(page, component_origin):
    """The page a paper form was opened from says "Not yet"; the read that
    brings the submission's line brings Submitted too, in place (#4447)."""
    opened(page, component_origin)
    submitted = page.locator("#timeline-submitted")
    drawn = submitted.inner_text()
    assert drawn.startswith("Yes, ")
    submitted.evaluate("node => { node.textContent = 'Not yet'; }")
    passive_reads(page, component_origin)
    page.clock.fast_forward(TICK)
    has_text(page.locator(FIRST_LINE), "Handled")
    # Word for word as a load draws it, its times in the browser's zone.
    has_text(submitted, drawn)
    assert page.evaluate(MARKED) == "kept"


def test_only_the_pointer_over_the_summary_holds_the_read(page, component_origin):
    """The read can make a summary field a line longer, so it waits while the
    pointer is over the summary, where Open form would move under it (#4447,
    UI-R-011). Focus on Open form, where its click leaves it, doesn't hold
    the read that brings Submitted."""
    opened(page, component_origin)
    reads = passive_reads(page, component_origin)
    button = page.locator("#timeline-summary form.open-form button")
    button.focus()
    button.hover()
    page.clock.fast_forward(TICK)
    page.evaluate("() => true")  # One round trip after the clock jump.
    assert reads == []
    page.mouse.move(VIEWPORT["width"] - 2, 2)
    page.clock.fast_forward(SHORT)
    has_text(page.locator(FIRST_LINE), "Handled")
    assert len(reads) == 1
    assert button.evaluate("node => node === document.activeElement")


def test_an_unchanged_answer_changes_nothing_and_reads_go_on(page, component_origin):
    """The empty answer to a read whose lines are the same is a read that
    worked: nothing is swapped, no problem is said, and the next read
    follows a minute later."""
    seen = opened(page, component_origin)
    reads = passive_reads(page, component_origin, answer="")
    rows = page.locator("#table tbody tr").count()
    page.clock.fast_forward(TICK)
    eventually(page, "() => !document.querySelector('[aria-busy=true]')")
    assert len(reads) == 1
    page.clock.fast_forward(TICK)
    eventually(page, "() => !document.querySelector('[aria-busy=true]')")
    assert len(reads) == 2
    assert page.locator("#table tbody tr").count() == rows
    assert page.locator("#table").get_attribute("data-reread-seen") == seen
    assert page.locator(f"{PROBLEM}:not([hidden])").count() == 0


def test_the_pointer_over_the_table_holds_the_read(page, component_origin):
    """While the pointer is over the table no line moves under it; moved
    away, the table catches up within a short tick."""
    opened(page, component_origin)
    reads = passive_reads(page, component_origin)
    page.locator(FIRST_LINE).hover()
    page.clock.fast_forward(TICK)
    page.evaluate("() => true")  # One round trip after the clock jump.
    assert reads == []
    page.mouse.move(VIEWPORT["width"] - 2, 2)
    page.clock.fast_forward(SHORT)
    has_text(page.locator(FIRST_LINE), "Handled")
    assert len(reads) == 1


def test_a_filter_being_chosen_holds_the_read(page, component_origin):
    """Focus in the filter bar (outside the table's region, but in the
    Timeline panel) holds the read too, until it leaves."""
    opened(page, component_origin)
    reads = passive_reads(page, component_origin)
    page.locator("#timeline-kind").focus()
    page.clock.fast_forward(TICK)
    page.evaluate("() => true")
    assert reads == []
    page.evaluate("() => document.activeElement.blur()")
    page.clock.fast_forward(SHORT)
    has_text(page.locator(FIRST_LINE), "Handled")


def test_a_hidden_tab_is_not_read_and_catches_up_when_chosen(page, component_origin):
    """On another tab the Timeline is not read; choosing it again reads at
    once."""
    opened(page, component_origin)
    reads = passive_reads(page, component_origin)
    page.get_by_role("tab", name="Family", exact=True).click()
    eventually(page, f"() => location.search === '{TAB['family'].split(ADMIN)[1]}'")
    hidden(page.locator("#table"))
    page.mouse.move(VIEWPORT["width"] - 2, 2)
    page.clock.fast_forward(2 * TICK)
    page.evaluate("() => true")
    assert reads == []
    page.get_by_role("tab", name="Timeline").click()
    page.mouse.move(VIEWPORT["width"] - 2, 2)
    has_text(page.locator(FIRST_LINE), "Handled")
    assert len(reads) == 1


SHOWN = """() => [...document.querySelectorAll("[role=tabpanel]:not([hidden])")]
  .map((panel) => panel.dataset.tabPanel).join()"""


def test_choosing_another_tab_drops_the_read_on_its_way(page, component_origin):
    """The minute's read is on its way when the reader chooses the Family
    tab, drawn before: its late answer changes neither the address nor the
    panel shown (#3112). Choosing the Timeline again reads it once more, at
    once, and the new lines come in."""
    opened(page, component_origin)
    family = page.get_by_role("tab", name="Family", exact=True)
    timeline = page.get_by_role("tab", name="Timeline", exact=True)
    family.click()
    eventually(page, SHOWN, "family")
    held, served = [], []
    path = urlsplit(component_origin + ADMIN).path

    def handle(route):
        """Hold the first passive read, answer later ones with ``LIVE``."""
        if route.request.headers.get("x-parishkit-read") != "passive":
            route.continue_()
        elif not held:
            held.append(route)
        else:
            served.append(route.request.url)
            route.fulfill(response=route.fetch(url=component_origin + LIVE))

    page.route(lambda url: urlsplit(url).path == path, handle)
    timeline.click()
    recorded(page, held, 1)
    family.click()
    eventually(page, SHOWN, "family")
    from playwright.sync_api import Error

    # The answer arrives now, unless the page already gave the read up.
    answer = held[0].fetch(url=component_origin + LIVE)
    with suppress(Error):
        held[0].fulfill(response=answer)
    page.wait_for_timeout(500)
    assert page.evaluate(SHOWN) == "family"
    assert page.url.removeprefix(component_origin).split("#")[0] == TAB["family"]
    assert served == []
    timeline.click()
    has_text(page.locator(FIRST_LINE), "Handled")
    assert len(served) == 1
    assert page.evaluate(SHOWN) == "timeline"
    assert page.evaluate(MARKED) == "kept"


def test_in_place_reads_name_the_answers_the_page_was_drawn_with(
    page, component_origin
):
    """#3151: the table's re-read and a tab panel fetched when first chosen
    send the answers the page was drawn with (its head's meta), so the
    server can refuse a read once those no longer count. Refused (410), the
    re-read stops and asks for a reload, leaving the table as drawn; the tab
    panel loads the page again, whose own load sends no name."""
    opened(page, component_origin)
    path = urlsplit(component_origin + ADMIN).path
    sent, loads = [], []

    def handle(route):
        """Refuse every in-place read; let page loads through."""
        headers = route.request.headers
        if headers.get("x-requested-with") != "fetch":
            loads.append(headers.get("x-parishkit-answers"))
            route.continue_()
            return
        sent.append(headers.get("x-parishkit-answers"))
        route.fulfill(status=410, content_type="text/plain", body="Reload the page.\n")

    page.route(lambda url: urlsplit(url).path == path, handle)
    rows = page.locator("#table tbody tr").count()
    page.clock.fast_forward(TICK)
    recorded(page, sent, 1)
    has_text(
        page.locator(PROBLEM),
        "Couldn't check for updates. Reload the page or sign in again.",
    )
    assert sent == [DRAWN]
    assert page.locator("#table tbody tr").count() == rows
    assert page.evaluate(MARKED) == "kept"
    # Loaded again (a new document's load, not the tab's history entry):
    # the load itself named no answers, the mark is gone and the address
    # names the tab.
    with page.expect_event("load"):
        page.get_by_role("tab", name="Family", exact=True).click()
    assert sent == [DRAWN, DRAWN]
    assert loads == [None]
    assert page.evaluate(MARKED) is None
    assert page.url.removeprefix(component_origin).split("#")[0] == TAB["family"]


# Put a page number box, changed but not applied, in a region of the page:
# the Timeline table's own, in the shown tab, or a new one outside the tabs.
UNAPPLIED = """(place) => {
  let region = document.getElementById("table");
  if (place === "outside the tabs") {
    region = document.createElement("div");
    region.id = "outside";
    region.setAttribute("data-in-place-region", "");
    document.querySelector("main").append(region);
  }
  region.insertAdjacentHTML("beforeend", '<input type="number" id="typed" value="1">');
  document.getElementById("typed").value = "2";
}"""


@pytest.mark.parametrize("place", ["in the shown tab", "outside the tabs"])
def test_an_unapplied_change_still_holds_the_read(page, component_origin, place):
    """A value typed but not applied holds the read when it is in the shown
    tab or outside the tabs, where a re-read would replace it, until it is
    put back."""
    opened(page, component_origin)
    reads = passive_reads(page, component_origin)
    page.evaluate(UNAPPLIED, place)
    page.clock.fast_forward(TICK)
    page.wait_for_timeout(300)
    assert reads == []
    assert page.locator("#typed").input_value() == "2"
    page.evaluate("document.getElementById('typed').value = '1'")
    page.clock.fast_forward(TICK)
    has_text(page.locator(FIRST_LINE), "Handled")
    assert len(reads) == 1


def test_a_tab_comes_back_with_its_filters(page, component_origin):
    """Filtered, then left for another tab and chosen again, the Timeline
    comes back at its filtered address, so its catch-up read (and a reload)
    keeps the filters rather than drawing every line under them."""
    opened(page, component_origin)
    reads = passive_reads(page, component_origin, through=True)
    page.locator("#timeline-kind").select_option("emails")
    page.get_by_role("button", name="Apply filters", exact=True).click()
    has_count(page.locator("#table tbody tr", has_text="Got past"), 0)
    page.get_by_role("tab", name="Family", exact=True).click()
    hidden(page.locator("#table"))
    page.get_by_role("tab", name="Timeline").click()
    page.mouse.move(VIEWPORT["width"] - 2, 2)
    page.clock.fast_forward(SHORT)
    eventually(page, "() => !document.querySelector('[aria-busy=true]')")
    assert canonical(page.url.removeprefix(component_origin).split("#")[0]) == EMAILS
    assert reads and "kind=emails" in reads[-1]["url"]
    assert page.locator("#table tbody tr", has_text="Got past").count() == 0
    assert page.locator("#timeline-kind").input_value() == "emails"


def test_back_never_gives_another_tab_the_timelines_address(page, component_origin):
    """Filtered, then another tab, then Back to the Timeline: choosing the
    other tab again names that tab, not the Timeline's filtered address."""
    opened(page, component_origin)
    page.locator("#timeline-kind").select_option("emails")
    page.get_by_role("button", name="Apply filters", exact=True).click()
    has_count(page.locator("#table tbody tr", has_text="Got past"), 0)
    page.get_by_role("tab", name="Family", exact=True).click()
    hidden(page.locator("#table"))
    page.go_back()
    eventually(page, "() => !document.querySelector('#table').closest('[hidden]')")
    assert canonical(page.url.removeprefix(component_origin).split("#")[0]) == EMAILS
    page.get_by_role("tab", name="Family", exact=True).click()
    hidden(page.locator("#table"))
    assert page.url.removeprefix(component_origin).split("#")[0] == TAB["family"]


@pytest.mark.parametrize("path", [ADMIN, USER_PAGE])
def test_what_happened_keeps_its_words_whole(page, component_origin, path):
    """At 1280 px What happened's heading and its lines' words (Reminder,
    Invitation, Submissions) each stay on one line, at least as wide as the
    column's minimum; at 320 px the page itself never scrolls sideways."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + path)
    column = page.locator("thead .timeline-what")
    assert column.count() == 1
    # The squeeze the Administrator saw (R52): long Details beside the
    # column, and lines that start with each of the three words.
    assert page.evaluate(SQUEEZE) >= 3
    assert page.evaluate(BROKEN_WORDS) == []
    minimum = page.evaluate(
        "() => 9 * parseFloat(getComputedStyle(document.documentElement).fontSize)"
    )
    assert column.bounding_box()["width"] >= minimum - 0.5
    page.set_viewport_size({"width": 320, "height": 640})
    eventually(
        page,
        "() => document.documentElement.scrollWidth"
        " <= document.documentElement.clientWidth",
    )


# The When column's width and the widest one-line value in it. The
# measuring span clones the cell's own text styling, so the value is the
# width the browser-local date and time needs on one line (heading
# included), unaffected by how the table shares room (#2251).
WHEN_WIDTHS = """() => {
  const column = document.querySelector("thead th:first-child");
  const widest = (cell) => {
    const probe = document.createElement("span");
    probe.style.cssText = "position:absolute;visibility:hidden;white-space:nowrap";
    probe.append(...[...cell.childNodes].map((node) => node.cloneNode(true)));
    cell.append(probe);
    const width = probe.getBoundingClientRect().width;
    probe.remove();
    return width;
  };
  const cells = [...document.querySelectorAll("tbody tr td:first-child time")];
  const padding = (cell) => {
    const style = getComputedStyle(cell);
    return parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
  };
  const longest = Math.max(widest(column), ...cells.map(
    (time) => widest(time.parentElement)));
  return {column: column.getBoundingClientRect().width,
    content: longest, padding: padding(column)};
}"""


@pytest.mark.parametrize("path", [ADMIN, USER_PAGE])
def test_when_is_no_wider_than_its_longest_value(page, component_origin, path):
    """At 1280 px the When column is its longest one-line date and time
    plus the cell's padding, and no more (#2251), even with long Details
    beside it; What happened keeps its one-line minimum."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + path)
    # No squeeze here: short Details leave the table room to spare, which
    # auto layout shares among columns unless When is held to its content.
    widths = page.evaluate(WHEN_WIDTHS)
    assert widths["column"] <= widths["content"] + widths["padding"] + 1, widths
    assert page.locator("thead .timeline-what").bounding_box()["width"] >= 9 * 16 - 0.5
