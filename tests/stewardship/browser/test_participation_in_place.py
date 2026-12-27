"""The Response dashboard's Families counted applies in place (#519 PR 5).

The Response dashboard (#1537) is served at its real address
(report_components.REAL), where its Families counted links (a binary
choice, #1535) lead, with the answers for the choices these tests make.
Each test sets a mark outside every region, which only a full page load
could lose, as test_in_place.py does.
"""

import pytest

from .report_components import REAL
from .test_in_place import MARK, MARKED, VIEWPORT, count_requests, scroll_below
from .waits import eventually, has_text, visible


def expect(page_or_locator):
    """Load the optional browser assertion library only after explicit opt-in."""
    from playwright.sync_api import expect as browser_expect

    return browser_expect(page_or_locator)


pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The Families counted's In this campaign today segment (#1535).
CURRENT = '#participation-scope a[data-in-place="scope-current"]'
# The binary choice's box and each segment's, in the viewport: choosing a
# segment must change only colours, never a size or a place (#1535), and
# nothing above may move it under the reader's pointer (#1537). Measured
# against the viewport, not the page or its panel, so a taller statistics
# row above fails here even where the browser's scroll anchoring would
# hide it (WebKit has none).
PAIR_LAYOUT = """() => [...document.querySelectorAll(
    '#participation-scope, #participation-scope a')].map((node) => {
  const box = node.getBoundingClientRect();
  return [box.x, box.y, box.width, box.height];
}).flat()"""
ZONE = "timezone=America%2FLos_Angeles"
# The page under Including Families that left, which the tests switch from:
# an address with no scope counts today's campaign Families (#2324).
HISTORICAL = REAL + "?scope=historical&" + ZONE
# The current-population answer's all-Families comparison value, which the
# first page lacks ($1,000.00 there): it shows that the Summary's Active
# population row was swapped in place. It is wider, so on Linux fonts it
# once wrapped onto a second line and made the row taller (#1537); a value
# is now one line.
REFRESHED = "$982,657.00"
# The daily chart panel's top, measured from the top of the Summary
# panel: the swapped-in Summary keeps its height (each tile value is one
# line, #1537), so the panel below it must not move. PAIR_LAYOUT checks
# that nothing above the Families counted moved in the viewport.
CHART_TOP = (
    "document.getElementById('participation-chart').getBoundingClientRect().top"
    " - document.getElementById('response-summary').getBoundingClientRect().top"
)
# The export panel's top, measured from the top of the daily chart panel:
# the redrawn daily chart keeps its space, so the panel below it must not
# move (#720). Relative, so the page above (and its fonts) does not matter.
EXPORT_TOP = (
    "document.getElementById('participation-export').getBoundingClientRect().top"
    " - document.getElementById('participation-chart').getBoundingClientRect().top"
)


def zones(page):
    """The zone the export form carries (the page has one, #1537)."""
    return page.locator("input[name=browser_timezone]").evaluate_all(
        "nodes => nodes.map(node => node.value)"
    )


def test_options_apply_in_place(page, component_origin):
    """Choosing In this campaign today (a binary choice, #1535) sends one GET
    and swaps the dashboard's region: no reload, no Apply
    button, the reader's place kept, focus on the segment just chosen, the
    view announced, the address replaced, the chosen segment marked, the
    pair not moved or resized, and the fresh daily chart drawn."""
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + HISTORICAL)
    page.evaluate(MARK)
    choice = page.get_by_role("group", name="Families counted")
    expect(choice.locator("a[aria-current=page]")).to_have_text(
        "Including Families that left"
    )
    assert page.get_by_role("button", name="Apply report options").count() == 0
    # The inactive subtotal option was removed (#728).
    expect(page.locator("input[name=inactive]")).to_have_count(0)
    # Families counted is the page's first control, under only the heading
    # since its About panel went (#3196), so it is scrolled up close under
    # the viewport's top: the page is still scrolled, and a jump to the top
    # or to the region's anchor would change the place.
    offset = scroll_below(page, CURRENT, above=40)
    layout = page.evaluate(PAIR_LAYOUT)
    gets = count_requests(page, "GET", "scope=current")
    page.locator(CURRENT).click()
    visible(
        page.get_by_role("heading", name="Daily participation — In this campaign today")
    )
    visible(page.locator("#response-summary .stat-value", has_text=REFRESHED))
    assert page.evaluate(MARKED) == "kept"
    # Exactly the same place: scroll anchoring would change it to
    # follow content that moved above.
    assert page.evaluate("window.scrollY") == pytest.approx(offset, abs=1)
    eventually(
        page,
        "() => document.activeElement?.dataset.inPlace === 'scope-current'",
        True,
    )
    has_text(
        page.get_by_role("status").filter(has_text="In this campaign today"),
        "In this campaign today",
    )
    expect(choice.locator("a[aria-current=page]")).to_have_text(
        "In this campaign today"
    )
    assert page.evaluate(PAIR_LAYOUT) == pytest.approx(layout, abs=1)
    # The default sort (newest first) is left out of the address (#1534).
    assert page.url == (
        component_origin + REAL + f"?scope=current&page=1&{ZONE}#response-dashboard"
    )
    assert len(gets) == 1
    # The swapped-in daily chart is drawn by chart-v1.js (#720).
    expect(
        page.locator("#participation-chart [data-chart-state=rendered]")
    ).to_have_count(1)


def test_options_keep_the_panels_in_place(page, component_origin):
    """Choosing the Families counted choice swaps in the Summary's fresh tiles and
    redraws the daily chart, its only chart (#1537), and each keeps its
    space, so the panels below stay as far below as they were (#720, #736)."""
    from .test_charts import assert_clean, watch
    from .test_response_dashboard import FITTED

    errors = watch(page)
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + HISTORICAL)
    rendered = page.locator("[data-chart-state=rendered]")
    daily = page.locator("#participation-chart [data-chart-state=rendered]")
    expect(daily).to_have_count(1)
    expect(rendered).to_have_count(1)
    eventually(page, FITTED)
    top = page.evaluate(CHART_TOP)
    export = page.evaluate(EXPORT_TOP)
    page.locator(CURRENT).click()
    visible(page.locator("#response-summary .stat-value", has_text=REFRESHED))
    expect(daily).to_have_count(1)
    expect(rendered).to_have_count(1)
    eventually(page, FITTED)
    assert abs(page.evaluate(CHART_TOP) - top) < 2
    assert abs(page.evaluate(EXPORT_TOP) - export) < 2
    assert_clean(page, errors)


def test_daily_table_refreshes_every_panel(page, component_origin):
    """Sorting the daily table refreshes the Summary and the Chart
    population from the same answer, as the whole region is refreshed."""
    page.goto(component_origin + HISTORICAL)
    page.evaluate(MARK)
    body = page.request.get(
        component_origin + REAL + f"?scope=current&page=1&{ZONE}"
    ).text()
    page.route(
        lambda url: "sort=" in url,
        lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=body
        ),
    )
    page.locator("#table a.sort-link").first.click()
    visible(page.locator("#response-summary .stat-value", has_text=REFRESHED))
    choice = page.get_by_role("group", name="Families counted")
    expect(choice.locator("a[aria-current=page]")).to_have_text(
        "In this campaign today"
    )
    assert page.evaluate(MARKED) == "kept"


def test_browser_zone_is_applied_in_place_once(page, component_origin):
    """A report opened without a zone loads the same address with this
    browser's zone in place: one fetch, not a second page load, the address
    replaced, the export panels carrying the zone, and neither focus moved
    nor anything announced, since the reader did not act. An explicit zone
    in the address is kept."""
    documents, fetches = [], []
    page.on(
        "request",
        lambda request: (
            (documents if request.resource_type == "document" else fetches).append(
                request.url
            )
            if REAL in request.url
            else None
        ),
    )
    page.goto(component_origin + REAL)
    expect(page).to_have_url(component_origin + REAL + "?" + ZONE)
    assert zones(page) == ["America/Los_Angeles"]
    assert documents == [component_origin + REAL]
    assert fetches == [component_origin + REAL + "?" + ZONE]
    assert page.evaluate("document.activeElement === document.body")
    assert (
        page.get_by_role("status").filter(has_text="In this campaign today").count()
        == 0
    )
    # The Families counted's links carry the zone too (#1535).
    for link in page.locator("#participation-scope a").all():
        assert ZONE in link.get_attribute("href")
    page.goto(component_origin + REAL + "?timezone=UTC")
    expect(page.locator("[data-report-options]")).to_have_attribute(
        "data-report-zone", "UTC"
    )
    assert page.url.endswith("?timezone=UTC")


def test_browser_zone_keeps_the_address_and_its_fragment(page, component_origin):
    """Applying the zone keeps the address's other parameters (the daily
    table's sort) and its fragment."""
    page.goto(component_origin + REAL + "?sort=date_asc#participation-chart")
    expect(page).to_have_url(
        component_origin + REAL + f"?sort=date_asc&{ZONE}#participation-chart"
    )
    assert zones(page) == ["America/Los_Angeles"]


# Appends "load" to the tab's sessionStorage "steps" when a page finishes
# loading, and "leave" when it starts to leave for another (beforeunload,
# which fires as a navigation starts), so a test can see whether a page
# started its replacement before its own load event. Recorded in the pages
# themselves: Playwright's load, request and navigation events can reach
# the test out of order across two documents (Firefox). Each page also
# starts loading an image (HELD_IMAGE), kept referenced so it is not
# collected: an image the page is loading holds back its load event, so a
# test that holds the image's request holds the page's load.
HELD_IMAGE = "/held-image-2511.gif"
PAGE_STEPS = """(() => {
  const step = (name) => sessionStorage.setItem("steps",
    [sessionStorage.getItem("steps"), name].filter(Boolean).join(" "));
  addEventListener("load", () => step("load"));
  addEventListener("beforeunload", () => step("leave"));
  window.heldImage = new Image();
  window.heldImage.src = "HELD_IMAGE";
})();""".replace("HELD_IMAGE", HELD_IMAGE)
STEPS = "sessionStorage.getItem('steps')"


def _wait_for(page, condition):
    """Let Playwright run route handlers until ``condition()`` holds."""
    import time

    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        page.wait_for_timeout(50)


def open_with_the_load_held(page, component_origin):
    """Open the dashboard without a zone while its load is held back.

    The first page's image is held, so its load event cannot fire, and the
    in-place request that applies the browser's zone gets no answer (it is
    aborted; later zone requests and images are answered). Waits until the
    page has handled that failure, and checks that nothing has left the
    page yet: the fallback is waiting for the load (#2511). Returns the
    function that releases the image, letting the first page finish
    loading.
    """
    held, failed = [], []

    def image(route):
        """Hold the first page's image; answer any later page's at once."""
        if held:
            route.fulfill(status=404)
        else:
            held.append(route)

    def answer(route):
        """Drop the in-place fetch; let any later request through."""
        if route.request.resource_type == "fetch" and not failed:
            failed.append(route.request.url)
            route.abort()
        else:
            route.continue_()

    page.add_init_script(PAGE_STEPS)
    page.route(lambda url: url.endswith(HELD_IMAGE), image)
    page.route(lambda url: ZONE in url, answer)
    page.goto(component_origin + REAL, wait_until="commit")
    _wait_for(page, lambda: held and failed)
    assert failed == [component_origin + REAL + "?" + ZONE]
    # The region is no longer busy once the page has handled the failure;
    # an immediate fallback would have started leaving by then, and a
    # moment later its beforeunload has surely been recorded.
    eventually(
        page,
        "document.getElementById('response-dashboard').hasAttribute('aria-busy')",
        False,
    )
    page.wait_for_timeout(500)
    assert page.evaluate(STEPS) is None
    assert page.evaluate("document.readyState") != "complete"
    return lambda: held[0].fulfill(status=404)


def test_browser_zone_falls_back_without_a_jump(page, component_origin):
    """When the in-place request gets no answer, the same address with the
    zone is loaded the ordinary way, landing at the top of the page rather
    than at a panel. That load starts only once the first page has
    finished loading (#2511): the failed fetch can be reported before then
    (WebKit, Firefox), and an ordinary load started at once replaced a page
    still loading, which once left WebKit loading neither page."""
    release = open_with_the_load_held(page, component_origin)
    release()
    expect(page).to_have_url(component_origin + REAL + "?" + ZONE)
    page.wait_for_load_state()
    assert page.evaluate(STEPS) == "load leave load"
    assert page.evaluate("window.scrollY") == 0
    assert zones(page) == ["America/Los_Angeles"]


def test_a_newer_choice_cancels_a_waiting_fallback(page, component_origin):
    """A choice the reader makes while the fallback waits for the page's
    load cancels it: sorting the daily table applies the zone in place
    too, and the fallback's older address would undo the sort with a
    reload (#2511)."""
    utc = page.request.get(component_origin + REAL).text()
    zoned = page.request.get(component_origin + REAL + "?" + ZONE).text()
    release = open_with_the_load_held(page, component_origin)

    def answer(route):
        """The sort link's page without a zone, then with this browser's."""
        body = zoned if ZONE in route.request.url else utc
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

    page.route(lambda url: "sort=" in url, answer)
    page.evaluate(MARK)
    page.locator("#table a.sort-link").first.click()
    eventually(
        page,
        f"() => location.href.includes('{ZONE}') && location.href.includes('sort=')",
        True,
    )
    address = page.url
    release()
    eventually(page, STEPS, "load")
    # The fallback would run from that same load event; give its
    # navigation a moment to show.
    page.wait_for_timeout(500)
    assert page.evaluate(STEPS) == "load"
    assert page.evaluate(MARKED) == "kept"
    assert page.url == address
    assert zones(page) == ["America/Los_Angeles"]


def test_a_waiting_fallback_never_takes_over_a_navigation(page, component_origin):
    """The reader leaving the page while the fallback waits for its load
    cancels the fallback, so their own navigation goes ahead, however long
    it takes (#2511)."""
    # The reader's page is held while the first page's load is released and
    # then until the wait's 10 s limit has passed, so the fallback would
    # run, from either, while their navigation is under way: a navigation
    # under way can keep the first page's load from firing, and the limit
    # fires after the 2 s ``unloading`` mark is gone. Real time, not
    # Playwright's clock: moving the clock runs script in the page, which
    # stalls while its navigation is under way.
    elsewhere = component_origin + "/elsewhere-2511"
    held, fallbacks = [], []
    page.route(elsewhere, lambda route: held.append(route))
    page.on(
        "request",
        lambda request: (
            fallbacks.append(request.url)
            if request.resource_type == "document" and ZONE in request.url
            else None
        ),
    )
    release = open_with_the_load_held(page, component_origin)
    page.evaluate(
        """(href) => {
          const link = document.createElement("a");
          link.href = href;
          link.textContent = "Elsewhere";
          document.querySelector("main").append(link);
        }""",
        elsewhere,
    )
    page.get_by_role("link", name="Elsewhere").click(no_wait_after=True)
    _wait_for(page, lambda: held)
    release()
    # The page is not read meanwhile, for the same reason.
    page.wait_for_timeout(11_000)
    assert fallbacks == []
    held[0].fulfill(status=200, content_type="text/html", body="<p>Arrived</p>")
    expect(page).to_have_url(elsewhere)
    expect(page.get_by_text("Arrived")).to_be_visible()


@pytest.mark.parametrize(
    ("loaded", "failure"),
    [(False, "abort"), (True, "abort"), (True, "error")],
    ids=["loading-aborted", "loaded-aborted", "loaded-error"],
)
def test_a_read_failing_during_a_slow_navigation_never_takes_it_over(
    page, component_origin, loaded, failure
):
    """The zone's read failing after the reader has followed a link never
    loads the fallback over their navigation, even once that navigation
    has taken longer than the 2 s ``unloading`` flag lasts (#2511), whether
    the first page was still loading or had loaded, and whether the read
    got no answer or an error answer."""
    # The read and the reader's page are both held: the read fails only
    # once the click is 2.5 s old, past the ``unloading`` flag. A loaded
    # page would fall back at once; a page still loading (its image held,
    # then released) would fall back from its load or, if a navigation
    # under way keeps that from firing, from the 10 s wait limit, so that
    # case is watched for 10.5 s. Real time, not Playwright's clock, and
    # the page is not read after the click: script run in a page stalls
    # while its navigation is under way. Only Chromium lets the read run on
    # once the navigation starts; Firefox and WebKit cut it off then, while
    # ``unloading`` still holds, so there it can never fall back.
    elsewhere = component_origin + "/elsewhere-2511"
    reads, images, held, fallbacks = [], [], [], []

    def read(route):
        """Hold the zone's in-place read; let any later request through."""
        if route.request.resource_type == "fetch" and not reads:
            reads.append(route)
        else:
            route.continue_()

    def image(route):
        """Hold a loading page's image, holding back its load event."""
        if loaded or images:
            route.fulfill(status=404)
        else:
            images.append(route)

    page.add_init_script(PAGE_STEPS)
    page.route(lambda url: url.endswith(HELD_IMAGE), image)
    page.route(lambda url: ZONE in url, read)
    page.route(elsewhere, lambda route: held.append(route))
    page.on(
        "request",
        lambda request: (
            fallbacks.append(request.url)
            if request.resource_type == "document" and ZONE in request.url
            else None
        ),
    )
    page.goto(component_origin + REAL, wait_until="commit")
    _wait_for(page, lambda: reads and (loaded or images))
    eventually(page, "document.readyState === 'complete'", loaded)
    page.evaluate(
        """(href) => {
          const link = document.createElement("a");
          link.href = href;
          link.textContent = "Elsewhere";
          document.querySelector("main").append(link);
        }""",
        elsewhere,
    )
    page.get_by_role("link", name="Elsewhere").click(no_wait_after=True)
    _wait_for(page, lambda: held)
    page.wait_for_timeout(2_500)
    if failure == "abort":
        reads[0].abort()
    else:
        reads[0].fulfill(status=500, content_type="text/html", body="<p>Failed</p>")
    if not loaded:
        images[0].fulfill(status=404)
    page.wait_for_timeout(1_000 if loaded else 10_500)
    assert fallbacks == []
    held[0].fulfill(status=200, content_type="text/html", body="<p>Arrived</p>")
    expect(page).to_have_url(elsewhere)
    expect(page.get_by_text("Arrived")).to_be_visible()
    assert fallbacks == []


def test_a_fallback_stops_waiting_after_a_while(page, component_origin):
    """A load that never ends (an image that never arrives) holds the
    fallback back only for a while (10 s), so the page does not stay in
    the server's zone (#2511)."""
    page.clock.install()
    open_with_the_load_held(page, component_origin)
    page.clock.fast_forward(10_000)
    expect(page).to_have_url(component_origin + REAL + "?" + ZONE)
    page.wait_for_load_state()
    assert page.evaluate(STEPS) == "leave load"
    assert zones(page) == ["America/Los_Angeles"]


def test_a_link_followed_before_the_zone_applies_gets_it_too(page, component_origin):
    """A daily-table link followed while the zone is still being applied
    cancels that request, and the page it brings has no zone (UTC). The zone
    is then applied to that page in turn, its sort kept."""
    page.goto(component_origin + REAL + "?scope=historical")
    utc = page.request.get(component_origin + REAL + "?scope=historical").text()
    zoned = page.request.get(component_origin + REAL + "?" + ZONE).text()

    def answer(route):
        """The sort link's page without a zone, then with this browser's."""
        body = zoned if ZONE in route.request.url else utc
        route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body)

    page.route(lambda url: "sort=" in url, answer)
    # The zone's own request is answered after a pause (SLOW_GETS).
    page.locator("#table a.sort-link").first.click()
    eventually(
        page,
        f"() => location.href.includes('{ZONE}') && location.href.includes('sort=')",
        True,
    )
    expect(page.locator("input[name=browser_timezone]").first).to_have_value(
        "America/Los_Angeles"
    )
    assert zones(page) == ["America/Los_Angeles"]


# Each component-drawn value's overflow past its tile's border box, in px,
# after writing ``text`` (at its StatTile.fit size) into every one: 0 when
# it stays inside. Measured on a range around the text, not the value's
# element: a tile is a flex column, so the element is stretched to the
# tile's width and only the text inside it runs past the border.
OVERFLOW = """([text, fit]) => [...document.querySelectorAll(
    '.stat-tile[data-stat]')].map((tile) => {
  const value = tile.querySelector('.stat-value');
  value.textContent = text;
  value.className = ('stat-value ' + fit).trim();
  const outer = tile.getBoundingClientRect();
  const range = document.createRange();
  range.selectNodeContents(value);
  const inner = range.getBoundingClientRect();
  return Math.max(0, outer.left - inner.left, inner.right - outer.right);
})"""


@pytest.mark.parametrize("width", [760, 1100, 1600])
@pytest.mark.parametrize("text", ["$9,999,999.99", "$1,000.00"])
@pytest.mark.parametrize("font_size", ["100%", "150%"])
def test_long_values_stay_inside_their_tiles(
    page, component_origin, width, text, font_size
):
    """A one-line value stays inside its tile (#1537) at the widths where a
    four-across row once sat at its narrowest column: without a wider
    minimum column, a 13-character money value at the long size and a
    9-character one at full size ran past the tile's border. 150% stands
    in for a reader's 24px default font size."""
    from parishkit.stewardship.web.stat_tiles import StatTile

    page.set_viewport_size({"width": width, "height": 800})
    page.goto(component_origin + REAL + "?" + ZONE)
    page.evaluate(f"document.documentElement.style.fontSize = '{font_size}'")
    fit = StatTile(key="probe", label="Probe", text=text).fit
    overflow = page.evaluate(OVERFLOW, [text, fit])
    assert len(overflow) >= 4
    assert overflow == [0] * len(overflow)
