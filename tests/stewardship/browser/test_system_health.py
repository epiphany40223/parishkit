"""System health in a real browser (ADM-13, #530): accessible, live and quiet."""

import re
from urllib.parse import urlsplit

import pytest

from parishkit.stewardship.accounts.system_health_views import POLL_MILLISECONDS

from .system_health_components import (
    ACCEPT_CHANGED,
    ACCEPT_DONE,
    ACCEPT_LAPSED,
    ACCEPT_LATE,
    ACCEPT_OFFERED,
    ACCEPT_PAGE,
    ACCEPT_PREVIEW,
    ACCEPT_SETTLED,
    ACCEPT_STALE,
    ALLOW_CLEARED,
    ALLOW_CLEARED_STATUS,
    ALLOW_PAGE,
    ALLOW_PREVIEW,
    ALLOW_STATUS,
    BACKUP_BUSY,
    BACKUP_HELD,
    BACKUP_LIVE,
    BACKUP_PAGE,
    BACKUP_PREVIEW,
    BACKUP_REQUESTED,
    BACKUP_SIGNED_OUT,
    CLOCK,
    DATED,
    DEBUG_LIVE,
    DEBUG_PAGE,
    DEBUG_PREVIEW,
    DEBUG_SET,
    DEBUG_SIGNED_OUT,
    DEBUG_STATUS,
    DEBUG_TILE,
    DISK,
    DISK_STATES,
    FAMILIES_LOST,
    HEALTHY,
    HELP_PAGE,
    MAIL,
    PAGE,
    RECHECK,
    SPEED,
    SPEED_STATES,
    STALE,
    STALE_STATUS,
    STATUS,
    STEADY,
    TILE_PAGES,
)
from .test_signed_out_page import signed_in
from .waits import eventually, jump_until, same_place, visible


def expect(locator):
    """Load the optional browser assertion library only after explicit opt-in."""
    from playwright.sync_api import expect as browser_expect

    return browser_expect(locator)


pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


@pytest.fixture(autouse=True)
def background_counts(page):
    """Answer the header's Background work poll as the page drew it.

    The component server does not serve that endpoint, so the header's 30 s
    poll fails and shows "Background status unavailable", which used to wrap
    the header to a second row at 1280 px and move the whole page down (the
    sentence now replaces the pill's text in place, #1643). The
    Not current tests wait about 30 s for three failed checks, so whether
    that line had appeared by the time they measured was a race (seen in
    all three engines in CI). The counts match the fixture's "1 (running:
    1)", so the poll changes nothing, and the dashboard's own layout is
    measured alone.
    """
    page.route(
        "**/admin/background/counts",
        lambda route: route.fulfill(
            json={
                "counts": {
                    "queued": 0,
                    "running": 1,
                    "retry_wait": 0,
                    "abandoned": 0,
                    "active": 1,
                },
                "delivery_unknown": 0,
                "delivery_unknown_other": 0,
            }
        ),
    )


def _is_check(url):
    """Whether ``url`` is a System health status check (every component's
    status address starts /system-health and holds /status); the Admin
    session's own /admin/session/status is not one."""
    path = urlsplit(url).path
    return path.startswith("/system-health") and "/status" in path


@pytest.fixture
def poll(page):
    """Bring the page's next status checks now, not 10 seconds on (#3359).

    Waiting for the real 10-second polls made this the slowest browser
    file. The fixture installs Playwright's clock before the test opens a
    page (the clock still runs at its own pace) and returns
    ``next_check(count=1)``, which jumps the clock one poll interval at a
    time until the page has sent ``count`` more checks (waits.jump_until).
    It returns once the last is sent; the test's own expect then waits for
    the answer to be drawn. The page keeps its own timers, but its clock
    moves a poll interval per jump: only the waiting is skipped. A jump
    cannot show the pace (any delay up to the jump fires), so three tests
    that jump the clock 11 s pin the 10-second pace:
    test_a_poll_past_its_hour_slows_down_and_stays_current,
    test_the_page_load_tiles_recheck_by_themselves_every_five_minutes and
    test_a_held_page_load_panel_catches_up_on_a_later_poll. One more (a poll
    changes words but never opens, closes or moves a tile) waits for a real
    poll without this fixture.
    """
    page.clock.install()
    sent = []
    page.on(
        "request",
        lambda request: sent.append(request.url) if _is_check(request.url) else None,
    )

    def next_check(count=1):
        """Jump the clock until ``count`` more status checks are sent."""
        for _ in range(count):
            jump_until(page, sent, len(sent) + 1, step=POLL_MILLISECONDS)

    return next_check


REGION = '[data-live-status="system-health"]'
ANNOUNCER = '[data-live-announcer="system-health"]'


# Every tile, in the fixed order (admin-portal spec, "Health tiles").
TILES = ("mail", "source", "backups", "debug", "source-form", "resave", "version")
NAMES = [
    "Mail",
    "ParishSoft refresh",
    "Backups",
    "Debug logging",
    "Families the form cannot open",
    "Pages and emails to re-save",
    "Version and services",
]
# Where each tile's summary row (its toggle) is drawn in the document.
TOPS = """() => [...document.querySelectorAll('[data-health-toggle]')]
    .map((b) => b.getBoundingClientRect().top + window.scrollY)"""
# The overall line's shown form (the other is display: none), and the
# fixed-height line that holds it (there is no Refresh button, #1586).
LINE = "#health-overall > span:visible"
HOLDER = """() => {
    const box = document.querySelector('.health-line').getBoundingClientRect();
    return [box.top + window.scrollY, box.height];
}"""


def _toggle(page, tile):
    """The tile's summary row: the disclosure button."""
    return page.locator(f"#health-{tile} [data-health-toggle]")


def _band(page, tile):
    """The tile's details band."""
    return page.locator(f"#health-{tile}-details")


def _word(page, tile):
    """The tile's shown state word."""
    return page.locator(f"#health-{tile} .status-word").filter(visible=True)


def _away(page):
    """Move the pointer off the tile grid, so held details catch up."""
    page.mouse.move(1, 1)


def _axe(page, axe_source):
    """The page's axe violations for the WCAG 2.2 AA tags."""
    page.evaluate(axe_source)
    return page.evaluate("""async () => (await axe.run(document, {
        runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
    })).violations.map(({id,impact}) => ({id,impact}))""")


def test_the_resume_time_reads_as_a_local_clock_time(page, component_origin):
    """At the limit the count line ends with the browser-local resume time (#530)."""
    page.goto(component_origin + PAGE)
    resume = page.locator("#health-mail-details [data-daily-resume] time")
    stamp = resume.get_attribute("datetime")
    expected = page.evaluate(
        "(stamp) => ParishDates.dayTime(new Date(stamp), new Date())", stamp
    )
    expect(resume).to_have_text(expected)
    count = page.locator("#health-mail-details [data-daily-count]")
    assert "UTC" not in count.inner_text()
    page.goto(component_origin + HEALTHY)
    assert page.locator("#health-mail-details [data-daily-resume]").count() == 0


def test_a_resume_time_on_the_next_day_says_tomorrow(page, component_origin):
    """The clock time alone is never ambiguous: tomorrow is said, later days dated."""
    page.goto(component_origin + PAGE)
    worded = page.evaluate("""() => {
        const now = new Date(2054, 9, 12, 14, 0);
        const at = (day, hour, minute) => new Date(2054, 9, day, hour, minute);
        return [
            ParishDates.dayTime(at(12, 23, 59), now),
            ParishDates.dayTime(at(13, 3, 10), now),
            ParishDates.dayTime(at(14, 3, 10), now),
            ParishDates.instant(at(14, 3, 10)),
        ];
    }""")
    assert worded[:2] == ["11:59 PM", "3:10 AM tomorrow"]
    assert worded[2] == worded[3]


@pytest.mark.parametrize("width", [320, 1280])
def test_health_pages_are_accessible_at_phone_and_desktop_widths(
    page, component_origin, axe_source, width
):
    """Troubled and healthy pages pass axe and fit a phone without scrolling;
    the line is the first h2, then one hidden h2 per tile, in order."""
    page.set_viewport_size({"width": width, "height": 900})
    for path in (PAGE, HEALTHY):
        page.goto(component_origin + path)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert _axe(page, axe_source) == []
        headings = page.locator("[data-health-dashboard] h2")
        assert headings.nth(0).get_attribute("id") == "health-overall"
        assert headings.all_text_contents()[1:] == NAMES
        line = page.locator(LINE).inner_text().strip()
        if path == HEALTHY:
            assert line == "All working"
        else:
            assert line == "4 errors and 1 warning"


def test_each_tile_shows_its_state_as_a_word_an_icon_and_a_colour(
    page, component_origin
):
    """Working, Warning and Error read as words with their own icon shapes,
    and an Error's word is bolder than a Warning's (the family draws no
    start bar; status indicators); troubled tiles start open, Working ones
    closed, each band named for its tile."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + PAGE)
    states = {
        "mail": "error",
        "source": "error",
        "backups": "warning",
        "debug": "working",
        "source-form": "working",
        "resave": "error",
        "version": "error",
    }
    words = {"working": "Working", "warning": "Warning", "error": "Error"}
    icons = {"working": "ok", "warning": "warning", "error": "error"}
    for tile, state in states.items():
        expect(_word(page, tile)).to_have_text(words[state])
        box = page.locator(f"#health-{tile} .health-counted")
        expect(box.locator(f"svg.level-icon-{icons[state]}")).to_have_count(1)
        assert box.locator("svg").get_attribute("aria-hidden") == "true"
        toggle = _toggle(page, tile)
        opened = state != "working"
        assert toggle.get_attribute("aria-expanded") == str(opened).lower()
        assert toggle.get_attribute("aria-controls") == f"health-{tile}-details"
        band = _band(page, tile)
        if opened:
            expect(band).to_be_visible()
        else:
            expect(band).to_be_hidden()
        assert band.get_attribute("role") == "region"
    expect(page.get_by_role("region", name="Mail details")).to_be_visible()
    weight = """(tile) => parseFloat(getComputedStyle(document.querySelector(
        `#health-${tile} .health-counted .status-word`)).fontWeight)"""
    error, warning = (page.evaluate(weight, tile) for tile in ("mail", "backups"))
    assert error > warning
    # The summary names the tile's most severe problem.
    expect(page.locator("#health-mail .health-counted .health-said")).to_contain_text(
        "Mail sender 1 halted"
    )
    expect(page.locator("#health-mail-details")).to_contain_text(
        "Mail sender 1 has stopped all Family email"
    )


def test_a_tile_opens_and_closes_in_place_without_moving_its_row(
    page, component_origin
):
    """Opening a tile shows its band after the tile's row; the row's toggles
    and everything above stay put, only the rows below move. Pointer and
    keyboard both work, the cue says what a press does, and the page never
    reloads."""
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(component_origin + HEALTHY)
    kept = _not_reloaded(page)
    for tile in TILES:
        expect(_band(page, tile)).to_be_hidden()
    before = page.evaluate(TOPS)
    # Two or three columns on a laptop, filled in the fixed order.
    columns = sum(same_place(top, before[0]) for top in before)
    assert columns in (2, 3)
    row = before[:columns]
    source = _toggle(page, "source")
    expect(source).to_contain_text("Show details")
    source.click()
    expect(_band(page, "source")).to_be_visible()
    expect(source).to_have_attribute("aria-expanded", "true")
    expect(source).to_contain_text("Hide details")
    after = page.evaluate(TOPS)
    assert same_place(after[:columns], row)
    band = _band(page, "source").bounding_box()
    box = source.bounding_box()
    # The band follows the row, full width, and the next row follows it.
    assert band["y"] >= box["y"] + box["height"]
    assert after[columns] >= band["y"] + band["height"]
    assert band["width"] > 1.5 * box["width"]
    # The keyboard opens Mail, beside it: its band comes first, in tile
    # order, and the row still does not move.
    mail = _toggle(page, "mail")
    mail.focus()
    page.keyboard.press("Enter")
    expect(_band(page, "mail")).to_be_visible()
    assert (
        _band(page, "mail").bounding_box()["y"]
        < _band(page, "source").bounding_box()["y"]
    )
    assert same_place(page.evaluate(TOPS)[:columns], row)
    source.focus()
    page.keyboard.press("Space")
    expect(_band(page, "source")).to_be_hidden()
    expect(source).to_have_attribute("aria-expanded", "false")
    assert same_place(page.evaluate(TOPS)[:columns], row)
    assert kept()


def test_one_column_at_phone_width(page, component_origin):
    """At 320 pixels the tiles are one column; each row is at least 44px."""
    page.set_viewport_size({"width": 320, "height": 900})
    page.goto(component_origin + HEALTHY)
    tops = page.evaluate(TOPS)
    assert tops == sorted(tops) and len(set(round(top) for top in tops)) == 7
    for tile in TILES:
        assert _toggle(page, tile).bounding_box()["height"] >= 44


def _open_tiles(page):
    """The tiles whose toggle says open, each checked against its band."""
    opened = []
    for tile in TILES:
        is_open = _toggle(page, tile).get_attribute("aria-expanded") == "true"
        assert _band(page, tile).is_visible() == is_open
        if is_open:
            opened.append(tile)
    return opened


@pytest.mark.parametrize("named", ["source-form", "source", "backups", "mail"])
def test_an_anchor_opens_only_its_tile(page, component_origin, named):
    """An address naming a tile opens exactly that tile: on the troubled
    page every Error and Warning tile that would start open stays closed,
    and the named tile is in view (ui-conventions "Disclosures")."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + PAGE + f"#health-{named}")
    expect(_toggle(page, named)).to_have_attribute("aria-expanded", "true")
    assert _open_tiles(page) == [named]
    # Backups is the page's one Warning tile; it stays closed unless named.
    if named != "backups":
        expect(_band(page, "backups")).to_be_hidden()
    box = _toggle(page, named).bounding_box()
    # Within a pixel: scrolling it to the top can land a fraction above.
    assert box["y"] > -1 and box["y"] + box["height"] <= 900


def test_without_a_tile_anchor_the_troubled_tiles_start_open(page, component_origin):
    """No anchor, or one naming no tile, keeps the default: Error and
    Warning tiles open, Working ones closed."""
    troubled = ["mail", "source", "backups", "resave", "version"]
    for suffix in ("", "#main", "#health-nothing"):
        page.goto(component_origin + PAGE + suffix)
        expect(_band(page, "mail")).to_be_visible()
        assert _open_tiles(page) == troubled


def test_a_later_link_to_a_tile_opens_it_and_closes_nothing(page, component_origin):
    """After the load, a changed anchor opens its tile and leaves the tiles
    already open as they are."""
    page.goto(component_origin + PAGE)
    page.evaluate("location.hash = '#health-debug'")
    expect(_band(page, "debug")).to_be_visible()
    # Debug joins the troubled tiles; only Working Families-form stays closed.
    assert _open_tiles(page) == [tile for tile in TILES if tile != "source-form"]


# A band click closes its tile only after the double-click interval
# (system-health-v1.js SECOND_CLICK_MS), so a check that it did not close
# waits longer than that first.
PAST_SECOND_CLICK_MS = 700


def test_a_click_anywhere_on_a_tile_toggles_it(page, component_origin):
    """The whole summary row is the toggle, and a click on an open band's
    blank space or plain text closes the tile and focuses its toggle; the
    row's toggles do not move, and the page does not reload."""
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(component_origin + HEALTHY)
    kept = _not_reloaded(page)
    source = _toggle(page, "source")
    row = page.evaluate(TOPS)[:2]
    # A summary row's corners and blank middle are the toggle too.
    box = source.bounding_box()
    source.click(position={"x": 3, "y": 3})
    expect(_band(page, "source")).to_be_visible()
    source.click(position={"x": box["width"] - 3, "y": box["height"] - 3})
    expect(_band(page, "source")).to_be_hidden()
    source.click(position={"x": box["width"] / 2, "y": box["height"] / 2})
    expect(source).to_have_attribute("aria-expanded", "true")
    assert same_place(page.evaluate(TOPS)[:2], row)
    # The band's blank padding closes it, after the double-click interval.
    band = _band(page, "source")
    width = band.bounding_box()["width"]
    band.click(position={"x": width - 4, "y": 4})
    expect(band).to_be_hidden()
    expect(source).to_have_attribute("aria-expanded", "false")
    expect(source).to_be_focused()
    assert same_place(page.evaluate(TOPS)[:2], row)
    # So does a single click on plain text.
    source.click()
    band.locator("p").filter(visible=True).first.click(position={"x": 2, "y": 2})
    expect(band).to_be_hidden()
    # The keyboard still opens and closes it through the toggle.
    source.focus()
    page.keyboard.press("Enter")
    expect(band).to_be_visible()
    page.keyboard.press("Space")
    expect(band).to_be_hidden()
    assert same_place(page.evaluate(TOPS)[:2], row)
    assert kept()


def test_controls_and_text_selection_inside_a_tile_do_not_toggle_it(
    page, component_origin
):
    """A link in an open band does its own job, and
    a double click or a drag that selects text, or the click that clears
    that selection, leaves the tile open."""
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto(component_origin + HEALTHY)
    _toggle(page, "version").click()
    band = _band(page, "version")
    expect(band).to_be_visible()
    # The link's own click still reaches it; the test only stops the
    # navigation, so the page stays to be checked.
    link = band.get_by_role("link", name="System logs")
    link.evaluate("(a) => a.addEventListener('click', (e) => e.preventDefault())")
    link.click()
    page.wait_for_timeout(PAST_SECOND_CLICK_MS)
    expect(band).to_be_visible()
    # A double click selects a word (the paragraph is wider than its text,
    # so the click lands on its first word) and keeps the tile open.
    words = band.locator("p").filter(visible=True).first
    words.dblclick(position={"x": 12, "y": 8})
    page.wait_for_timeout(PAST_SECOND_CLICK_MS)
    assert page.evaluate("getSelection().toString().trim()") != ""
    expect(band).to_be_visible()
    # So does the click that clears it.
    words.click(position={"x": 2, "y": 2})
    page.wait_for_timeout(PAST_SECOND_CLICK_MS)
    expect(band).to_be_visible()
    # A drag across the text selects it and keeps the tile open.
    box = words.bounding_box()
    page.mouse.move(box["x"] + 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    page.mouse.move(box["x"] + 90, box["y"] + box["height"] / 2, steps=5)
    page.mouse.up()
    page.wait_for_timeout(PAST_SECOND_CLICK_MS)
    assert page.evaluate("getSelection().toString().trim()") != ""
    expect(band).to_be_visible()
    expect(_toggle(page, "version")).to_have_attribute("aria-expanded", "true")


def test_a_poll_changes_words_but_never_opens_closes_or_moves_a_tile(
    page, component_origin
):
    """The troubled page's next poll is healthy: summaries and the line
    follow it, a tile that turns Working while open stays open, a tile the
    Administrator closed stays closed, the line and the first row stay put,
    and the announcer says the new line once.

    The one test that waits for a real poll rather than bringing it forward
    with the poll fixture (#3359), so a timer firing on the real clock stays
    covered. It does not pin the 10-second pace (it passes at anything up to
    30 s); the three tests that jump the clock 11 s pin that (see the poll
    fixture)."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + PAGE)
    region = page.locator(REGION)
    assert region.get_attribute("data-live-interval") == "10000"
    assert page.locator(ANNOUNCER).text_content() == ""
    _toggle(page, "version").click()
    expect(_band(page, "version")).to_be_hidden()
    _toggle(page, "debug").click()
    expect(_band(page, "debug")).to_be_visible()
    _away(page)
    line = page.evaluate(HOLDER)
    tops = page.evaluate(TOPS)
    expect(_word(page, "mail")).to_have_text("Working", timeout=30000)
    expect(page.locator(LINE)).to_have_text("1 error")
    expect(page.locator(ANNOUNCER)).to_have_text(
        "System health: 1 error (Pages and emails to re-save)."
    )
    # The open Mail tile stays open and follows the poll.
    expect(_band(page, "mail")).to_be_visible()
    visible(_band(page, "mail").get_by_text("Nothing is holding Family email back."))
    expect(_band(page, "mail")).not_to_contain_text("has stopped all Family email")
    expect(_band(page, "version")).to_be_hidden()
    expect(_band(page, "debug")).to_be_visible()
    # The page-load tile keeps the state it was drawn with.
    expect(_word(page, "resave")).to_have_text("Error")
    assert same_place(page.evaluate(HOLDER), line)
    assert same_place(page.evaluate(TOPS)[:2], tops[:2])
    assert region.get_attribute("data-live-pending") is not None


def test_open_details_wait_while_the_pointer_is_over_the_grid(
    page, component_origin, poll
):
    """The summary rows follow at once; the details, which can change
    height, wait until the pointer leaves the grid."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + PAGE)
    mail = _band(page, "mail")
    visible(mail.get_by_text("Mail sender 1 has stopped all Family email"))
    _toggle(page, "source").hover()
    poll()
    expect(_word(page, "mail")).to_have_text("Working")
    # Held while the pointer is over the grid.
    visible(mail.get_by_text("Mail sender 1 has stopped all Family email"))
    _away(page)
    poll()
    expect(mail).not_to_contain_text("has stopped all Family email")
    visible(mail.get_by_text("Nothing is holding Family email back."))


def test_an_unchanged_poll_keeps_the_readers_focus_and_place(
    page, component_origin, poll
):
    """Polls that bring the same state leave the elements alone.

    A keyboard user resting on a link in an open tile keeps focus through
    two 10-second polls; only "Last checked" (outside the region) moves.
    """
    page.goto(component_origin + STEADY)
    _toggle(page, "source").click()
    _away(page)
    link = _band(page, "source").get_by_role("link", name="Refresh from ParishSoft")
    link.focus()
    page.evaluate("""() => {
        document.getElementById('health-overall').dataset.original = 'yes';
        document.querySelector('[data-live-mirror-target="health-source-panel"] p')
            .dataset.original = 'yes';
    }""")
    checked = page.locator("time[data-live-checked]")
    first = checked.get_attribute("datetime")
    # Two polls, each with the same state.
    poll()
    expect(checked).not_to_have_attribute("datetime", first)
    second = checked.get_attribute("datetime")
    poll()
    expect(checked).not_to_have_attribute("datetime", second)
    expect(link).to_be_focused()
    # The same elements: nothing was rebuilt.
    assert page.evaluate("""() =>
        document.getElementById('health-overall').dataset.original === 'yes'
        && document.querySelector('[data-live-mirror-target="health-source-panel"] p')
            .dataset.original === 'yes'""")


def test_a_change_only_in_a_times_datetime_updates_the_tiles(
    page, component_origin, poll
):
    """Times are compared by their datetime, not by how the browser words them."""
    page.goto(component_origin + DATED)
    since = page.locator(
        '[data-live-mirror-target="health-backups-summary"]'
        " .health-counted time[data-live-since]"
    ).first
    first = since.get_attribute("datetime")
    poll()
    expect(since).not_to_have_attribute("datetime", first)
    expect(since).to_have_text("1 hour ago")


SPEED_CELLS = {
    "figures": ["84", "2.8 seconds", "6", "31", "3.4 seconds", "4"],
    "none": ["0", "None yet", "None yet", "0", "None yet", "None yet"],
    "unread": ["(not read)"] * 6,
    "slow": ["84", "7.2 seconds", "70", "31", "3.4 seconds", "4"],
}


@pytest.mark.parametrize("state", SPEED_STATES)
def test_the_family_forms_speed_fits_a_phone_in_every_state(
    page, component_origin, axe_source, state
):
    """#3802: the table shows with figures, with none and while they could
    not be read, and only a slow form turns the tile to Warning."""
    page.set_viewport_size({"width": 320, "height": 900})
    page.goto(component_origin + SPEED + state)
    expect(_word(page, "version")).to_have_text(
        "Warning" if state == "slow" else "Working"
    )
    if state == "slow":
        expect(_said(page, "version")).to_contain_text("The Family form is slow")
    else:
        _toggle(page, "version").click()
    band = _band(page, "version")
    expect(band).to_be_visible()
    table = band.locator("[data-family-speed]")
    expect(table.locator("td")).to_have_text(SPEED_CELLS[state])
    expect(band.locator('[data-problem="family_pages_slow"]')).to_have_count(
        int(state == "slow")
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # The click may have scrolled a control half under the sticky top bar,
    # where axe measures only what is left of it (AXE_WRAPPER, #2952).
    page.evaluate("scrollTo(0, 0)")
    assert _axe(page, axe_source) == []


@pytest.mark.parametrize("width", [390, 1280])
def test_a_poll_of_the_speed_keeps_the_details_place_and_height(
    page, component_origin, poll, width
):
    """#3802, UI-R-011: figures that a poll could not read change the cells'
    words, never where the table is or how tall, nor anything below it."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + SPEED + "figures")
    _toggle(page, "version").click()
    band = _band(page, "version")
    table = band.locator("[data-family-speed]")
    expect(table).to_be_visible()
    _away(page)

    def places():
        """The top and height of the table and of the whole details."""
        boxes = [table.bounding_box(), band.bounding_box()]
        return [box[side] for box in boxes for side in ("y", "height")]

    before, tops = places(), page.evaluate(TOPS)
    poll()
    expect(table.locator("td")).to_have_text(SPEED_CELLS["unread"])
    assert same_place(places(), before)
    assert same_place(page.evaluate(TOPS), tops)


DISK_LINES = {
    "roomy": "Server disk: 41 GB free of 80 GB.",
    "unread": "Free disk space could not be read.",
    "elsewhere": "Server disk: 41 GB free of 80 GB.",
    "low": "Server disk: 9 GB free of 80 GB.",
    "full": "Server disk: 2 GB free of 80 GB.",
}
DISK_TILES = {"low": "Warning", "full": "Error"}


@pytest.mark.parametrize("state", DISK_STATES)
def test_the_servers_disk_fits_a_phone_in_every_state(
    page, component_origin, axe_source, state
):
    """#3768: the line always shows, and only a disk that is low or nearly
    full changes the tile."""
    page.set_viewport_size({"width": 320, "height": 900})
    page.goto(component_origin + DISK + state)
    expect(_word(page, "version")).to_have_text(DISK_TILES.get(state, "Working"))
    if state not in DISK_TILES:
        _toggle(page, "version").click()
    band = _band(page, "version")
    expect(band).to_be_visible()
    expect(band.locator("[data-server-disk]")).to_have_text(DISK_LINES[state])
    for words in ("The database is on another path", "The backups are on another"):
        expect(band.get_by_text(words)).to_have_count(int(state == "elsewhere"))
    expect(band.locator('[data-problem^="disk_"]')).to_have_count(
        int(state in DISK_TILES)
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # As in the speed's test: axe measures only what the top bar leaves.
    page.evaluate("scrollTo(0, 0)")
    assert _axe(page, axe_source) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_fewer_families_are_a_warning_with_both_counts(
    page, component_origin, axe_source, width, scheme
):
    """#4052: the ParishSoft tile is a Warning, open, and says how many Families
    there are and were."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + FAMILIES_LOST)
    expect(_word(page, "source")).to_have_text("Warning")
    problem = _band(page, "source").locator('[data-problem="families_lost"]')
    expect(problem).to_be_visible()
    expect(problem).to_contain_text("120 fewer Families")
    expect(problem).to_contain_text("1,380 now, 1,500 before.")
    expect(problem.get_by_role("link")).to_have_text("Refresh from ParishSoft")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # As in the speed's test: axe measures only what the top bar leaves.
    page.evaluate("scrollTo(0, 0)")
    assert _axe(page, axe_source) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_a_clock_set_back_says_by_how_much_and_when_work_goes_on(
    page, component_origin, axe_source, width, scheme
):
    """#4141: Version and services is an Error, open, and its longest sentence fits,
    with a local time that has its year."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + CLOCK)
    expect(_word(page, "version")).to_have_text("Error")
    problem = _band(page, "version").locator('[data-problem="clock_set_back"]')
    expect(problem).to_be_visible()
    expect(problem).to_contain_text("went back by about 3 days")
    expect(problem).to_contain_text("Don't just wait that long")
    when = problem.locator("time[data-local-instant]")
    expect(when).to_have_text(re.compile(r"\b20\d\d\b.*\d:\d\d [AP]M"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # As in the speed's test: axe measures only what the top bar leaves.
    page.evaluate("scrollTo(0, 0)")
    assert _axe(page, axe_source) == []


@pytest.mark.parametrize("width", [320, 390, 1280])
def test_a_poll_of_the_disk_keeps_the_details_place_and_height(
    page, component_origin, poll, width
):
    """#3768, UI-R-011: a reading that failed changes the line's words, never
    its height nor anything below it."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + DISK + "roomy")
    _toggle(page, "version").click()
    band = _band(page, "version")
    line = band.locator("[data-server-disk]")
    expect(line).to_have_text(DISK_LINES["roomy"])
    _away(page)

    def places():
        """The top and height of the line and of the whole details."""
        boxes = [line.bounding_box(), band.bounding_box()]
        return [box[side] for box in boxes for side in ("y", "height")]

    before, tops = places(), page.evaluate(TOPS)
    poll()
    expect(line).to_have_text(DISK_LINES["unread"])
    assert same_place(places(), before)
    assert same_place(page.evaluate(TOPS), tops)


def test_an_update_leaves_focus_outside_and_keeps_a_tables_sideways_scroll(
    page, component_origin, poll
):
    """Focus outside the tiles stays put; a wide table in an open tile keeps
    its sideways offset when the poll replaces the tile's details."""
    page.set_viewport_size({"width": 320, "height": 900})
    page.goto(component_origin + HELP_PAGE)
    # Make the Services table wider than the phone, as a long one would be.
    # Through the CSS object model: the page's CSP refuses inline styles.
    # At the sheet's end, after any @import rule, before which none may go.
    page.evaluate(
        "(sheet => sheet.insertRule("
        "'#health-version-details .table-scroll table { min-width: 900px }',"
        " sheet.cssRules.length))(document.styleSheets[0])"
    )
    table = page.locator("#health-version-details .table-scroll").first
    assert table.evaluate("(node) => node.scrollWidth > node.clientWidth")
    table.evaluate("(node) => { node.scrollLeft = 40; }")
    # The heading's Help control, outside the tiles and the polled region.
    outside = page.locator("[data-help-toggle]")
    outside.focus()
    _away(page)
    poll()
    expect(
        page.locator("#health-version-details td", has_text="Not running")
    ).to_have_count(0)
    expect(outside).to_be_focused()
    swapped = page.locator("#health-version-details .table-scroll").first
    assert swapped.evaluate("(node) => node.scrollLeft") == 40


def test_last_checked_does_not_advance_while_a_swap_is_held(
    page, component_origin, poll
):
    """A selection holds the swap; the page must not claim a fresher check."""
    polls = []
    page.on(
        "requestfinished",
        lambda request: polls.append(1) if request.url.endswith("/status") else None,
    )
    page.goto(component_origin + STEADY)
    checked = page.locator("time[data-live-checked]")
    first = checked.get_attribute("datetime")
    page.evaluate(
        """() => {
        const range = document.createRange();
        range.selectNodeContents(document.getElementById('health-overall'));
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
    }"""
    )
    # Two polls while the selection holds the swap, both answered.
    poll(2)
    for _ in range(100):
        if len(polls) >= 2:
            break
        page.wait_for_timeout(50)
    assert len(polls) >= 2
    assert checked.get_attribute("datetime") == first
    # Once the selection ends, the next poll is adopted and "Last checked" moves.
    page.evaluate("window.getSelection().removeAllRanges()")
    poll()
    expect(checked).not_to_have_attribute("datetime", first)


def test_the_page_says_when_it_is_not_current_and_recovers_in_place(
    page, component_origin, poll
):
    """After three failed checks the line reads Not current with when it
    last checked, every tile turns Not current with its last known state,
    nothing opens, closes or moves, and the announcer says so once. The
    page has no Refresh button (#1586): it keeps checking, and the first
    check that works brings the counted states back."""
    page.set_viewport_size({"width": 1280, "height": 900})
    failures = []

    def fail(route):
        """Answer a status check as a server that cannot answer."""
        failures.append(1)
        route.fulfill(status=500, content_type="text/plain", body="")

    page.route(f"{component_origin}{STALE_STATUS}", fail)
    page.goto(component_origin + STALE)
    kept = _not_reloaded(page)
    expect(page.get_by_role("button", name="Refresh System health")).to_have_count(0)
    _toggle(page, "backups").click()
    _away(page)
    line = page.evaluate(HOLDER)
    tops = page.evaluate(TOPS)
    dashboard = page.locator("[data-health-dashboard]")
    poll(3)
    expect(dashboard).to_have_attribute("data-not-current", "")
    assert len(failures) >= 3
    expect(page.locator(LINE)).to_contain_text("Not current")
    expect(page.locator(LINE)).to_contain_text("Not checked since")
    last = page.locator("time[data-health-last]")
    stamp = page.locator("time[data-live-checked]").get_attribute("datetime")
    expect(last).to_have_attribute("datetime", stamp)
    expect(last).to_have_text(
        page.evaluate("(stamp) => ParishDates.time(new Date(stamp))", stamp)
    )
    for tile in TILES:
        expect(_word(page, tile)).to_have_text("Not current")
        expect(
            page.locator(f"#health-{tile} .health-unknown .health-said")
        ).to_contain_text("Last known: Working.")
    expect(
        page.get_by_role("region", name="Backups details, not current")
    ).to_be_visible()
    expect(_band(page, "mail")).to_be_hidden()
    expect(page.locator(ANNOUNCER)).to_have_text(
        "System health is not current; last checked at "
        f"{last.text_content()}. The tiles show what was last known."
    )
    assert same_place(page.evaluate(HOLDER), line)
    assert same_place(page.evaluate(TOPS), tops)
    # Current again, from the poll's own retry, with the troubled state it
    # reads.
    # Count what the announcer is given: the sentence once, not twice.
    page.evaluate("""() => {
        window.announced = 0;
        new MutationObserver((records) => { window.announced += records.length; })
            .observe(document.querySelector('[data-live-announcer="system-health"]'),
                {childList: true, characterData: true, subtree: true});
    }""")
    page.unroute(f"{component_origin}{STALE_STATUS}")
    poll()
    expect(dashboard).not_to_have_attribute("data-not-current", "")
    expect(page.locator(LINE)).to_have_text("3 errors and 1 warning")
    expect(_word(page, "mail")).to_have_text("Error")
    expect(page.locator(ANNOUNCER)).to_have_text(
        "System health: 3 errors (Mail, ParishSoft refresh, Version and services)"
        " and 1 warning (Backups)."
    )
    assert page.evaluate("window.announced") == 1
    expect(page.get_by_role("region", name="Backups details")).to_be_visible()
    # A poll never opens a tile, even one that turned Error.
    expect(_band(page, "mail")).to_be_hidden()
    assert kept()


# The fragment of the troubled page, whatever its ?loaded= says.
TROUBLED_ROUTE = f"**{STATUS}*"
# The line box and the overall line's heading, in the viewport.
INSIDE = """() => {
    const line = document.querySelector('.health-line').getBoundingClientRect();
    const said = document.querySelector('#health-overall').getBoundingClientRect();
    return {line: [line.left, line.top, line.right, line.bottom],
            said: [said.left, said.top, said.right, said.bottom]};
}"""


@pytest.mark.parametrize("width", [320, 660, 1000, 1280])
def test_not_current_takes_over_troubled_tiles_and_the_line_fits(
    page, component_origin, poll, width
):
    """Open Error and Warning bands, and their rows' notches, take the Not
    current border, one width all round; the Not current line fits the
    line's fixed box, beside the menu too, so it is neither cut off nor
    overlaps the tiles."""
    page.set_viewport_size({"width": width, "height": 900})
    page.route(
        TROUBLED_ROUTE,
        lambda route: route.fulfill(status=500, content_type="text/plain", body=""),
    )
    page.goto(component_origin + PAGE)
    look = """(selector) => {
        const style = getComputedStyle(document.querySelector(selector));
        return [style.borderTopColor, style.borderInlineStartWidth];
    }"""
    neutral = page.evaluate(
        """() => { const probe = document.createElement('span');
        probe.style.color = 'var(--border-control)';
        document.body.append(probe);
        const color = getComputedStyle(probe).color;
        probe.remove();
        return color; }"""
    )
    assert page.evaluate(look, "#health-mail-details")[0] != neutral
    dashboard = page.locator("[data-health-dashboard]")
    poll(3)
    expect(dashboard).to_have_attribute("data-not-current", "")
    for tile in ("mail", "backups"):
        assert page.evaluate(look, f"#health-{tile}-details") == [neutral, "1px"]
        notch = page.evaluate(
            """(tile) => getComputedStyle(document.getElementById(tile),
            '::after').borderTopColor""",
            f"health-{tile}",
        )
        assert notch == neutral
    box = page.evaluate(INSIDE)
    line, said = box["line"], box["said"]
    assert line[0] <= said[0] and said[2] <= line[2] + 1
    assert line[1] <= said[1] and said[3] <= line[3] + 1
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_a_poll_past_its_hour_slows_down_and_stays_current(page, component_origin):
    """After an hour of watching the poll slows to every 30 seconds rather
    than stopping (#1586): the line stays current, with no notice, and
    every later check still brings the page up to date."""
    page.clock.install()
    # Still signed in (the watcher is active in another tab), or the page
    # would be hidden and its checks would rest (#4061).
    status, answer = signed_in(minutes=61)
    page.route(
        "**/admin/session/status",
        lambda route: route.fulfill(status=status, json=answer),
    )
    page.goto(component_origin + STEADY)
    kept = _not_reloaded(page)
    dashboard = page.locator("[data-health-dashboard]")
    checked = page.locator("time[data-live-checked]")
    # One ordinary check, then a jump past the hour.
    first = checked.get_attribute("datetime")
    page.clock.fast_forward(11_000)
    expect(checked).not_to_have_attribute("datetime", first)
    stamp = checked.get_attribute("datetime")
    page.clock.fast_forward(61 * 60 * 1000)
    expect(checked).not_to_have_attribute("datetime", stamp)
    expect(dashboard).not_to_have_attribute("data-not-current", "")
    expect(page.locator(".live-status-problem")).to_be_hidden()
    # Ten seconds is no longer the pace; thirty is.
    stamp = checked.get_attribute("datetime")
    page.clock.fast_forward(11_000)
    page.evaluate("() => true")  # One round trip after the clock jump.
    assert checked.get_attribute("datetime") == stamp
    page.clock.fast_forward(20_000)
    expect(checked).not_to_have_attribute("datetime", stamp)
    expect(dashboard).not_to_have_attribute("data-not-current", "")
    expect(page.locator(LINE)).to_have_text("All working")
    assert kept()


def test_a_refused_check_turns_not_current_at_once(page, component_origin, poll):
    """A refused check (signed out) turns the page Not current at once, with
    nothing squeezed into the line's fixed box."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.route(
        TROUBLED_ROUTE,
        lambda route: route.fulfill(status=401, content_type="text/plain", body=""),
    )
    page.goto(component_origin + PAGE)
    dashboard = page.locator("[data-health-dashboard]")
    poll()
    expect(dashboard).to_have_attribute("data-not-current", "")
    expect(page.locator(".live-status-problem")).to_be_hidden()
    box = page.evaluate(INSIDE)
    assert box["said"][3] <= box["line"][3] + 1


def _routed(page, component_origin, answers, shown=None):
    """Answer the page's own POSTs as the view would, by the posted action.

    ``answers`` maps an action to ``(status, component path)``. GETs of the
    page go to the component server unchanged, or, with ``shown``, are
    answered with that component, so another state of the page is served at
    the page's real address.
    """
    from urllib.request import urlopen

    def body(path):
        """The component at ``path``, as text."""
        with urlopen(component_origin + path) as response:
            return response.read().decode()

    bodies = {
        action: (status, body(path)) for action, (status, path) in answers.items()
    }
    first = None if shown is None else body(shown)

    def respond(route):
        """Fulfil a POST from ``answers``; let anything else through."""
        if route.request.method != "POST":
            if first is None:
                route.continue_()
            else:
                route.fulfill(status=200, content_type="text/html", body=first)
            return
        data = route.request.post_data or ""
        # The action's whole value, so "preview" never matches
        # "debug_off_preview".
        action = next(
            name
            for name in bodies
            if re.search(rf"(^|&)action={re.escape(name)}(&|$)", data)
        )
        status, body = bodies[action]
        route.fulfill(status=status, content_type="text/html", body=body)

    page.route(f"{component_origin}{BACKUP_PAGE}", respond)


# ------------------------------------------------- the Mail tile (slice 3)


@pytest.mark.parametrize(
    "state, word, said, shown",
    [
        ("sending", "Working", "Sending", "A Family email send is in progress."),
        ("paused", "Working", "Paused by an Administrator since", "Mail is paused"),
        (
            "daily",
            "Working",
            "Waiting for the daily limit until about",
            "Waiting for the daily limit (Both mail senders).",
        ),
        (
            "stopped",
            "Error",
            "Mail sender 1 not running",
            "Mail sender 1: Not running.",
        ),
        (
            "scheduler",
            "Working",
            "Waiting for the scheduler",
            "The scheduler is not running.",
        ),
        (
            "parts",
            "Working",
            "Waiting for the scheduler",
            "The background worker is not running.",
        ),
    ],
)
def test_the_mail_tile_says_what_mail_is_doing(
    page, component_origin, axe_source, state, word, said, shown
):
    """The pk-local states of slice 3: a send, a pause and the daily limit
    are Working tiles that name the wait (decision 3) and start closed; a
    stopped mail sender is an Error tile that starts open. So is a stopped
    scheduler or worker, but in Version and services (#4494). Opened, the band
    shows the reason with its data and links, passes axe and fits a
    phone."""
    page.set_viewport_size({"width": 320, "height": 900})
    page.goto(component_origin + MAIL + state)
    expect(_word(page, "mail")).to_have_text(word)
    summary = page.locator("#health-mail .health-counted .health-said")
    expect(summary).to_contain_text(said)
    band = _band(page, "mail")
    if word == "Working":
        expect(band).to_be_hidden()
        _toggle(page, "mail").click()
    expect(band).to_be_visible()
    visible(band.get_by_text(shown))
    # Each time reads in the browser's own clock, never with a zone label.
    for time in summary.locator("time").all():
        expected = page.evaluate(
            "(stamp) => ParishDates.dayTime(new Date(stamp), new Date())",
            time.get_attribute("datetime"),
        )
        expect(time).to_have_text(expected)
    assert "UTC" not in band.inner_text()
    senders = band.locator("[data-sender]")
    if state == "stopped":
        # The two senders differ, so each has its own line; only the server
        # operator can start the stopped one.
        expect(senders).to_have_count(2)
        expect(band.get_by_role("link", name="deployment runbook")).to_be_visible()
    else:
        expect(senders).to_have_count(1)
        expect(senders).to_contain_text("Both mail senders:")
    parts = band.locator("[data-mail-part]")
    expect(parts).to_have_count({"scheduler": 1, "parts": 2}.get(state, 0))
    if state in {"scheduler", "parts"}:
        # The link leads to the tile that holds the error.
        parts.first.get_by_role("link", name="See Version and services").click()
        expect(_band(page, "version")).to_be_visible()
        expect(page.locator("#health-version")).to_be_in_viewport()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert _axe(page, axe_source) == []


def test_a_mail_toggletip_opens_in_place_and_survives_an_unchanged_poll(
    page, component_origin, poll
):
    """Why a wait happens is one click away: the toggletip floats over the
    band, so no summary row moves, and an unchanged poll leaves it open."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + MAIL + "daily")
    kept = _not_reloaded(page)
    _toggle(page, "mail").click()
    band = _band(page, "mail")
    tops = page.evaluate(TOPS)
    height = band.bounding_box()["height"]
    button = band.locator(".tip-toggle").first
    button.click()
    bubble = band.locator(".tip-note").first
    expect(bubble).to_be_visible()
    expect(bubble).to_contain_text("Sending resumes by itself")
    expect(button).to_have_attribute("aria-expanded", "true")
    assert same_place(page.evaluate(TOPS), tops)
    assert same_place(band.bounding_box()["height"], height)
    # Two polls bring the same state; the open tip and its band stay put.
    checked = page.locator("time[data-live-checked]")
    first = checked.get_attribute("datetime")
    poll()
    expect(checked).not_to_have_attribute("datetime", first)
    expect(bubble).to_be_visible()
    assert same_place(page.evaluate(TOPS), tops)
    assert kept()


# ------------------------------------- the ParishSoft refresh tile (slice 4)


def _said(page, tile):
    """The tile's counted summary words."""
    return page.locator(f"#health-{tile} .health-counted .health-said")


@pytest.mark.parametrize("width", [320, 1280])
def test_a_working_parishsoft_refresh_tile_says_how_current_the_data_is(
    page, component_origin, axe_source, width
):
    """Closed and Working, its summary is the data's age in the browser's
    clock and the connection; opened, the panel repeats no problem and ends
    with Refresh from ParishSoft, passes axe and fits a phone."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + HEALTHY)
    expect(_word(page, "source")).to_have_text("Working")
    said = _said(page, "source")
    expect(said).to_contain_text("Data as of")
    expect(said).to_contain_text("; connection working")
    stamp = said.locator("time")
    expected = page.evaluate(
        "(stamp) => ParishDates.dayTime(new Date(stamp), new Date())",
        stamp.get_attribute("datetime"),
    )
    expect(stamp).to_have_text(expected)
    band = _band(page, "source")
    expect(band).to_be_hidden()
    _toggle(page, "source").click()
    expect(band).to_be_visible()
    expect(band.locator("[data-problem]")).to_have_count(0)
    links = band.get_by_role("link")
    expect(links.last).to_have_text("Refresh from ParishSoft")
    assert "UTC" not in band.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert _axe(page, axe_source) == []


def test_a_refused_change_holds_its_counts_and_follows_an_acceptance(
    page, component_origin, axe_source, poll
):
    """The pk-local state of slice 4. The refusal's item holds its counts,
    Accept this change once sits right under them, and the "Before" help is
    a toggletip that moves no summary row. A poll that brings an acceptance
    turns the tile Working, named for the acceptance, with the tile still
    open and no summary row of its own row moved."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + ACCEPT_PAGE)
    kept = _not_reloaded(page)
    band = _band(page, "source")
    expect(band).to_be_visible()
    expect(_word(page, "source")).to_have_text("Error")
    expect(_said(page, "source")).to_have_text(
        "ParishSoft refresh refused: too large a change"
    )
    item = band.locator('[data-problem="source_destructive_change"]')
    expect(item.locator("[data-refused-change] table")).to_be_visible()
    _beside_the_refusal(page)
    tops = page.evaluate(TOPS)
    button = item.locator(".tip-toggle")
    button.click()
    bubble = item.locator(".tip-note")
    expect(bubble).to_contain_text("highest value over the full refreshes")
    assert same_place(page.evaluate(TOPS), tops)
    assert _axe(page, axe_source) == []
    page.keyboard.press("Escape")
    # A target holding focus waits, as does one under the pointer.
    page.evaluate("document.activeElement.blur()")
    _away(page)
    # The next poll: another Administrator accepted the change once.
    poll()
    expect(_word(page, "source")).to_have_text("Working")
    expect(_said(page, "source")).to_have_text(
        "Change accepted once; waiting for the next full refresh"
    )
    expect(band).to_be_visible()
    expect(item).to_have_attribute("data-problem-handled", "")
    # The tile's own row stays put; only rows after its band may move, as
    # its details changed height (the tile grid's rule).
    row = [top for top in tops if top <= tops[1] + 0.5]
    assert same_place(page.evaluate(TOPS)[: len(row)], row)
    _beside_the_refusal(page)
    assert kept()


def _not_reloaded(page):
    """Mark the document, so a reload or a rewritten document loses the mark."""
    page.evaluate("document.body.dataset.notReloaded = 'yes'")
    return lambda: page.evaluate("document.body.dataset.notReloaded === 'yes'")


def _dialog(page, name):
    """The review dialog named ``name``, once it is open."""
    dialog = page.get_by_role("dialog", name=name)
    expect(dialog).to_be_visible()
    return dialog


def test_take_a_backup_now_confirms_in_the_review_dialog(
    page, component_origin, axe_source
):
    """The button opens the review dialog as a confirmation (#1356): focus on
    its question, its one sentence as its description, and only the server's
    held-send warning beside it. Apply records the request; the dialog
    closes, the region is redrawn from Apply's answer (its button greyed)
    and the status line after it says the backup was requested. Nothing
    reloads, and the page is not read again.

    The page and its POST answers share the page's own address, as in the
    app.
    """
    _routed(
        page,
        component_origin,
        {"preview": (200, BACKUP_PREVIEW), "confirm": (200, BACKUP_REQUESTED)},
    )
    page.goto(component_origin + BACKUP_PAGE + "#health-backups")
    kept = _not_reloaded(page)
    reads = []
    page.on(
        "request",
        lambda request: (
            reads.append(request.url)
            if request.method == "GET" and request.url.endswith(BACKUP_PAGE)
            else None
        ),
    )
    page.locator("#backup-now").get_by_role(
        "button", name="Take a backup now", exact=True
    ).click()
    dialog = _dialog(page, "Take a backup now?")
    expect(dialog.locator("[data-review-title]")).to_be_focused()
    assert dialog.get_attribute("aria-describedby") == "backup-review-summary"
    summary = dialog.locator("#backup-review-summary")
    expect(summary).to_contain_text("off-site copies are not set up")
    visible(dialog.get_by_text("the backup will wait until the send finishes"))
    # Nothing the Backups details already show, and no fixed bullets.
    assert "The last backup finished" not in dialog.inner_text()
    assert "retention" not in dialog.inner_text()
    assert _axe(page, axe_source) == []
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    line = page.locator("#backup-now-outcome")
    expect(line).to_have_text(re.compile(r"^Backup requested\. Applied at "))
    expect(line).to_be_focused()
    region = page.locator("#backup-now")
    expect(
        region.get_by_role("button", name="Take a backup now", exact=True)
    ).to_be_disabled()
    assert kept()
    assert reads == []


def test_a_requested_backups_progress_follows_under_its_button(page, component_origin):
    """Applying the review dialog shows the request waiting under the greyed
    button; the status then shows it running, then finished with the button
    offered again, in place, while the pointer stays on the tile grid
    (#1317, now confirmed in the review dialog, #1356)."""
    from urllib.request import urlopen

    def body(path):
        """The component at ``path``, as text."""
        with urlopen(component_origin + path) as response:
            return response.read().decode()

    answers = {
        "preview": body(BACKUP_PREVIEW),
        "confirm": body(BACKUP_LIVE + "/requested"),
    }
    shown = body(BACKUP_LIVE)
    states = [
        body(f"{BACKUP_LIVE}/status-{state}") for state in ("running", "finished")
    ]
    before = body(BACKUP_LIVE + "/status")
    confirmed = {"done": False, "away": False, "checks": 0}

    def respond(route):
        """The page for a GET; for a POST, the answer to its action."""
        if route.request.method != "POST":
            route.fulfill(status=200, content_type="text/html", body=shown)
            return
        action = re.search(r"(^|&)action=([a-z]+)", route.request.post_data).group(2)
        confirmed["done"] = confirmed["done"] or action == "confirm"
        route.fulfill(status=200, content_type="text/html", body=answers[action])

    def status(route):
        """No request until it is confirmed; then running, then finished.

        The held copy waits while the pointer is over the grid, so the
        states advance only once the test has moved the pointer away.
        """
        if not confirmed["done"]:
            text = before
        else:
            text = states[min(confirmed["checks"], 1)]
            confirmed["checks"] += confirmed["away"]
        route.fulfill(status=200, content_type="text/html", body=text)

    page.route(f"{component_origin}{BACKUP_PAGE}", respond)
    page.route(f"{component_origin}{BACKUP_LIVE}/status", status)
    page.goto(component_origin + BACKUP_PAGE + "#health-backups")
    kept = _not_reloaded(page)
    region = page.locator("#backup-now")
    # The progress line keeps its room (reserve-lines-wrap), so the region
    # keeps its height as the line changes (measured below).
    region.get_by_role("button", name="Take a backup now", exact=True).click()
    dialog = _dialog(page, "Take a backup now?")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    # The status line after the region says so; the line under the button
    # follows the request.
    expect(page.locator("#backup-now-outcome")).to_contain_text("Backup requested.")
    line = region.locator("[data-backup-request]")
    # The polled line waits while the pointer is over the grid
    # (data-live-mirror-hold); once the pointer is away it follows.
    page.mouse.move(0, 0)
    confirmed["away"] = True
    expect(line).to_have_attribute("data-backup-request", "running")
    running_height = region.bounding_box()["height"]
    expect(line).to_contain_text("and is running; it started at")
    expect(
        region.get_by_role("button", name="Take a backup now", exact=True)
    ).to_be_disabled()
    expect(line).to_have_attribute("data-backup-request", "finished", timeout=15000)
    expect(line).to_contain_text("finished at")
    expect(
        region.get_by_role("button", name="Take a backup now", exact=True)
    ).to_be_enabled()
    assert "UTC" not in region.inner_text()
    # Running to finished moves nothing under the pointer.
    assert same_place(region.bounding_box()["height"], running_height)
    assert kept()


def test_refusals_show_in_the_dialog(page, component_origin):
    """An ended session says to sign in again, a race says so; never raw
    JSON."""
    _routed(page, component_origin, {"preview": (403, BACKUP_SIGNED_OUT)})
    page.goto(component_origin + BACKUP_PAGE + "#health-backups")
    kept = _not_reloaded(page)
    page.locator("#backup-now").get_by_role(
        "button", name="Take a backup now", exact=True
    ).click()
    dialog = _dialog(page, "Take a backup now?")
    error = dialog.locator("[data-confirm-error]")
    alert = error.locator('p[role="alert"][data-backup-refused="signed_out"]')
    expect(alert).to_contain_text("Your sign-in has ended")
    expect(alert).to_contain_text("Nothing was requested.")
    expect(alert.get_by_role("link", name="Sign in again")).to_be_visible()
    # Only the sentence is the alert, never the region around it.
    assert error.get_attribute("role") is None
    expect(dialog.get_by_role("button", name="Apply")).to_be_hidden()
    # The title first, as for any review, so the reader hears what it is.
    expect(dialog.locator("[data-review-title]")).to_be_focused()
    assert kept()
    assert '"errors"' not in page.content()
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_be_hidden()
    page.unroute(f"{component_origin}{BACKUP_PAGE}")
    _routed(page, component_origin, {"preview": (409, BACKUP_BUSY)})
    page.goto(component_origin + BACKUP_PAGE + "#health-backups")
    kept = _not_reloaded(page)
    page.locator("#backup-now").get_by_role(
        "button", name="Take a backup now", exact=True
    ).click()
    dialog = _dialog(page, "Take a backup now?")
    expect(dialog.get_by_text("A backup is already requested")).to_be_visible()
    assert kept()


def test_the_button_follows_a_request_made_elsewhere(page, component_origin, poll):
    """The poll greys the button when another request starts waiting."""
    page.goto(component_origin + BACKUP_PAGE + "#health-backups")
    region = page.locator("#backup-now")
    expect(
        region.get_by_role("button", name="Take a backup now", exact=True)
    ).to_be_enabled()
    poll()
    expect(
        region.get_by_role("button", name="Take a backup now", exact=True)
    ).to_be_disabled()
    visible(region.get_by_text("and is held while a Family email send is in progress."))


def test_an_unchanged_poll_leaves_the_button_in_place(page, component_origin, poll):
    """The first poll bringing the same button keeps the page's own element.

    Replacing an unchanged button could lose a click landing just then.
    """
    page.goto(component_origin + STEADY)
    page.evaluate(
        "document.querySelector('[data-live-mirror-target] form')"
        ".dataset.original = 'yes'"
    )
    checked = page.locator("time[data-live-checked]")
    first = checked.get_attribute("datetime")
    poll()
    expect(checked).not_to_have_attribute("datetime", first)
    assert page.evaluate(
        "document.querySelector('[data-live-mirror-target] form')"
        ".dataset.original === 'yes'"
    )


def test_the_button_catches_up_once_the_reader_leaves_it(page, component_origin, poll):
    """A poll skipped while the button had focus is applied once focus moves.

    The polled region then stays the same, so the copy must still be put in
    on a later poll, not only when the region changes.
    """
    page.goto(component_origin + BACKUP_PAGE + "#health-backups")
    region = page.locator("#backup-now")
    button = region.get_by_role("button", name="Take a backup now", exact=True)
    button.focus()
    # The first poll brings the waiting request; the focused button is left.
    poll()
    eventually(
        page,
        """() => document.querySelector(
            '[data-live-status] template[data-live-mirror="backup-now-button"]'
        ).innerHTML.includes('disabled')""",
        timeout=30000,
    )
    expect(button).to_be_enabled()
    expect(button).to_be_focused()
    page.evaluate("document.activeElement.blur()")
    poll()
    expect(button).to_be_disabled()
    visible(region.get_by_text("and is held while a Family email send is in progress."))


def test_turn_off_debug_logging_confirms_in_the_review_dialog(
    page, component_origin, axe_source
):
    """The button opens the review dialog as a confirmation (#1356), naming
    the services with debug logging on; Apply closes it, the region is
    redrawn from Apply's answer, its button replaced by the status line
    naming who set the switch (browser-local time), and the line after the
    region says so; nothing above the region moves, and nothing reloads
    (ADM-13 PR 6b)."""
    _routed(
        page,
        component_origin,
        {
            "debug_off_preview": (200, DEBUG_PREVIEW),
            "debug_off_confirm": (200, DEBUG_SET),
        },
        shown=DEBUG_PAGE,
    )
    page.goto(component_origin + BACKUP_PAGE)
    kept = _not_reloaded(page)
    region = page.locator("#debug-off")
    heading = region.get_by_role("heading", name="Turn off debug logging", exact=True)

    def place():
        """The heading's place in the document, wherever the page is scrolled."""
        return heading.evaluate("e => e.getBoundingClientRect().top + window.scrollY")

    top = place()
    # The help is one click away, in a toggletip, before and after: before,
    # what the switch does; once it is set, how it is cleared.
    region.get_by_role("button", name="More information").click()
    visible(region.get_by_text("Lines already written stay in the logs."))
    region.get_by_role("button", name="Turn off debug logging", exact=True).click()
    dialog = _dialog(page, "Turn off debug logging?")
    expect(dialog.locator("[data-review-title]")).to_be_focused()
    assert dialog.get_attribute("aria-describedby") == "debug-off-review-summary"
    expect(dialog.locator("#debug-off-review-summary")).to_contain_text(
        "in the services that have it on (Web portal)"
    )
    assert "Lines already written" not in dialog.inner_text()
    assert _axe(page, axe_source) == []
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    line = page.locator("#debug-off-outcome")
    expect(line).to_have_text(re.compile(r"^Debug logging turned off\. Applied at "))
    expect(line).to_be_focused()
    reason = region.locator("#debug-off-status")
    expect(reason).to_contain_text("Debug logging was turned off by other@example.org")
    # Shown in the browser's own time zone, never as the ISO instant.
    stamp = reason.locator("time").get_attribute("datetime")
    expect(reason.locator("time")).not_to_have_text(stamp)
    assert "UTC" not in region.inner_text()
    region.get_by_role("button", name="More information").click()
    visible(region.get_by_text("using pk-stewardship debug-off-clear"))
    assert kept()
    # Firefox may report the same place a few millionths of a pixel apart.
    assert abs(place() - top) < 0.5


def _answered_then_set(page, component_origin, base, answers):
    """Serve ``base`` at the page's real address and answer its POSTs from
    ``answers`` (action to component path), as ``_routed`` does; the page's
    status reads ``base``'s ``/status`` until the confirmation is answered,
    then ``/status-set``, as the server's would once the switch is set."""
    from urllib.request import urlopen

    def body(path):
        """The component at ``path``, as text."""
        with urlopen(component_origin + path) as response:
            return response.read().decode()

    bodies = {action: body(path) for action, path in answers.items()}
    shown, before, after = (body(base + end) for end in ("", "/status", "/status-set"))
    state = {"set": False}

    def respond(route):
        """The page for a GET; for a POST, the answer to its action."""
        data = route.request.post_data or ""
        if route.request.method != "POST":
            route.fulfill(status=200, content_type="text/html", body=shown)
            return
        action = next(
            name for name in bodies if re.search(rf"(^|&)action={name}(&|$)", data)
        )
        state["set"] = state["set"] or action.endswith("_confirm")
        route.fulfill(status=200, content_type="text/html", body=bodies[action])

    def status(route):
        """The status as of now: the switch is set once confirmed."""
        text = after if state["set"] else before
        route.fulfill(status=200, content_type="text/html", body=text)

    page.route(f"{component_origin}{BACKUP_PAGE}", respond)
    page.route(f"{component_origin}{base}/status", status)


@pytest.mark.parametrize("mode", ["production", "testing"])
def test_turning_off_debug_logging_updates_the_tile_and_both_buttons_at_once(
    page, component_origin, mode
):
    """Applying the review dialog (#1356) updates the Debug logging tile's
    word and summary, the overall line and both buttons without a reload,
    and without waiting for the next poll (a minute away here): the answer
    checks the status at once (#1317). Turn off debug logging gives way to
    the status line, and Allow debug logging again is drawn in Testing
    only, never in Production (Administrator, 2026-10-15)."""
    base = DEBUG_LIVE + mode
    _answered_then_set(
        page,
        component_origin,
        base,
        {"debug_off_preview": DEBUG_PREVIEW, "debug_off_confirm": base + "/set"},
    )
    page.goto(component_origin + BACKUP_PAGE)
    kept = _not_reloaded(page)
    region = page.locator("#debug-off")
    word = _word(page, "debug")
    if mode == "production":
        expect(word).to_have_text("Warning")
    region.get_by_role("button", name="Turn off debug logging", exact=True).click()
    dialog = _dialog(page, "Turn off debug logging?")
    # The preview's own check found the switch not yet set.
    if mode == "production":
        expect(word).to_have_text("Warning")
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#debug-off-outcome")).to_contain_text(
        "Debug logging turned off."
    )
    # The pointer stays on the tile grid: the summary row and the buttons
    # still follow at once.
    expect(word).to_have_text("Working", timeout=5000)
    expect(_said(page, "debug")).to_contain_text(
        "Turned off from this page by other@example.org at"
    )
    expect(page.locator(LINE)).to_contain_text("All working")
    turn_off = region.get_by_role("button", name="Turn off debug logging", exact=True)
    expect(turn_off).to_have_count(0)
    expect(region.locator('[data-debug-status="set"]')).to_contain_text(
        "Debug logging was turned off by other@example.org at"
    )
    allow = region.get_by_role("button", name="Allow debug logging again")
    if mode == "testing":
        expect(allow).to_be_enabled()
    else:
        expect(allow).to_have_count(0)
    expect(region.locator("button[disabled]")).to_have_count(0)
    assert kept()


def test_an_ended_session_is_said_in_the_debug_dialog(page, component_origin):
    """The shared signed-out sentence and its Sign in again link, in the
    dialog (#1547)."""
    _routed(
        page,
        component_origin,
        {"debug_off_preview": (403, DEBUG_SIGNED_OUT)},
        shown=DEBUG_PAGE,
    )
    page.goto(component_origin + BACKUP_PAGE)
    kept = _not_reloaded(page)
    region = page.locator("#debug-off")
    region.get_by_role("button", name="Turn off debug logging", exact=True).click()
    dialog = _dialog(page, "Turn off debug logging?")
    error = dialog.locator("[data-confirm-error]")
    alert = error.locator('p[role="alert"][data-debug-off-refused="signed_out"]')
    expect(alert).to_contain_text("Your sign-in has ended")
    expect(alert).to_contain_text("Nothing was changed.")
    expect(alert.get_by_role("link", name="Sign in again")).to_be_visible()
    expect(dialog.get_by_role("button", name="Apply")).to_be_hidden()
    assert kept()
    assert '"errors"' not in page.content()


def test_the_debug_button_follows_a_switch_set_elsewhere(page, component_origin, poll):
    """A poll that finds the switch set replaces the button with the status
    line naming who set it and when, but not while the pointer is over the
    tile grid (data-live-mirror-hold), so nothing moves under it."""
    page.goto(component_origin + DEBUG_PAGE)
    region = page.locator("#debug-off")
    button = region.get_by_role("button", name="Turn off debug logging", exact=True)
    expect(button).to_be_enabled()
    # Held: a poll that arrives while the pointer rests on the button
    # leaves the button where it is.
    button.hover()
    with page.expect_response(lambda r: DEBUG_STATUS in r.url):
        poll()
    page.wait_for_timeout(250)
    expect(button).to_be_enabled()
    _away(page)
    poll()
    expect(button).to_have_count(0)
    line = region.locator('[data-debug-status="set"]')
    expect(line).to_contain_text("Debug logging was turned off by other@example.org")
    stamp = line.locator("time").get_attribute("datetime")
    expect(line.locator("time")).not_to_have_text(stamp)
    expect(region.locator("button[disabled]")).to_have_count(0)
    # The tile's details add that the server's setting is still on.
    panel = page.locator('[data-debug-switch="set"]')
    expect(panel).to_contain_text("still says “on”")


@pytest.mark.parametrize("width", [320, 1280])
def test_the_debug_region_is_accessible_at_phone_and_desktop_widths(
    page, component_origin, axe_source, width
):
    """Its button, and its confirmation in the review dialog (#1356), pass
    axe and fit a phone without scrolling."""
    page.set_viewport_size({"width": width, "height": 900})
    _routed(
        page,
        component_origin,
        {"debug_off_preview": (200, DEBUG_PREVIEW)},
        shown=DEBUG_PAGE,
    )
    page.goto(component_origin + BACKUP_PAGE)
    assert page.locator("#debug-off").count() == 1
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert _axe(page, axe_source) == []
    page.locator("#debug-off").get_by_role(
        "button", name="Turn off debug logging", exact=True
    ).click()
    dialog = _dialog(page, "Turn off debug logging?")
    box = dialog.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert _axe(page, axe_source) == []


def test_accept_this_change_once_previews_and_confirms_in_place(
    page, component_origin, axe_source
):
    """Preview, the tick box, then confirm, each in #accept-change right
    under the refusal; no heading above the region or of it moves, and the
    page is never reloaded (ADM-13 PR 5b). The preview lists the example
    Families under the failing count (PR 5c)."""
    _routed(
        page,
        component_origin,
        {"accept_preview": (200, ACCEPT_PREVIEW), "accept_confirm": (200, ACCEPT_DONE)},
        shown=ACCEPT_PAGE,
    )
    page.goto(component_origin + BACKUP_PAGE)
    kept = _not_reloaded(page)
    region = page.locator("#accept-change")
    heading = region.get_by_role("heading", name="Accept this change once", exact=True)
    _beside_the_refusal(page)
    places = _places(page, heading)
    region.get_by_role("button", name="Accept this change once", exact=True).click()
    confirm = region.get_by_role("button", name="Confirm: accept this change once")
    expect(confirm).to_be_visible()
    visible(region.get_by_text("Families with an email address"))
    visible(region.get_by_text("44%"))
    # The example Families come with the preview, under the failing count
    # (PR 5c), so nothing appears or moves after it is drawn.
    examples = region.locator('[data-accept-examples="email_eligible_families"]')
    expect(
        examples.get_by_role("row", name="Example, Ann and Bob 1201")
    ).to_be_visible()
    expect(examples.get_by_role("row", name="Sample, Carol 1202")).to_be_visible()
    assert places() == []
    # Confirm waits for the tick box, with its reason after it.
    expect(confirm).to_be_disabled()
    visible(region.get_by_text("Tick the box to confirm that you checked this"))
    region.get_by_label("I checked this in ParishSoft, and the change is real.").check()
    expect(confirm).to_be_enabled()
    # The rules are one click away, in a toggletip, and so is what the
    # examples are and when they are deleted.
    region.locator('[aria-controls="accept-change-rules-tip"]').click()
    visible(region.get_by_text("the limit itself is not raised"))
    page.keyboard.press("Escape")
    expect(region.locator("#accept-change-rules-tip")).to_be_hidden()
    region.locator('[aria-controls="accept-change-examples-tip"]').click()
    visible(region.get_by_text("Only Administrators see them"))
    page.keyboard.press("Escape")
    expect(region.locator("#accept-change-examples-tip")).to_be_hidden()
    page.evaluate(axe_source)
    assert (
        page.evaluate("""async () => (await axe.run(document, {
        runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
    })).violations.map(({id,impact}) => ({id,impact}))""")
        == []
    )
    confirm.click()
    expect(region.get_by_text("A full refresh was requested")).to_be_visible()
    reason = region.locator("#accept-change-reason")
    expect(reason).to_contain_text("Accepted by other@example.org at")
    # Both times in the browser's own time zone, never as ISO instants.
    for stamp in reason.locator("time").all():
        expect(stamp).not_to_have_text(stamp.get_attribute("datetime"))
    assert "UTC" not in region.inner_text()
    assert kept()
    assert places() == []
    _beside_the_refusal(page)


def _beside_the_refusal(page):
    """#accept-change is in the ParishSoft refresh tile's details, directly
    after its problems, which end with the refused change's item and its
    counts (#1214), and starts within a line of them."""
    assert page.evaluate("""() => {
        const notice = document.querySelector('[data-refused-change]');
        const problems = notice.closest(
            '[data-live-mirror-target="health-source-problems"]');
        const keyed = problems.nextElementSibling;
        // The counts are the last thing in the problems: each element from
        // them up to the problems' target is its parent's last child.
        let last = true;
        for (let node = notice; node !== problems; node = node.parentElement) {
            last = last && node === node.parentElement.lastElementChild;
        }
        return last
            && keyed.matches('[data-live-keyed="accept-change"]')
            && keyed.firstElementChild === document.getElementById('accept-change')
            && keyed.parentElement.id === 'health-source-details';
    }""")
    gap = page.evaluate("""() =>
        document.getElementById('accept-change').getBoundingClientRect().top
        - document.querySelector('[data-refused-change]').getBoundingClientRect().bottom
    """)
    assert 0 <= gap < 40, gap


def _places(page, heading):
    """Record where ``heading`` and every shown heading above it in the page
    are in the document, each known by its id (the overall line's words
    change) or its text; the returned check lists those that moved since
    (Firefox may report the same place a few millionths of a pixel apart).
    The sidebar's headings do not count: it is sticky, so the page scrolling
    moves them in the document (the shell, #2662)."""
    script = """(own) => [...document.querySelectorAll('h1, h2, h3')]
        .filter((h) => h.getClientRects().length && !h.closest('#sidebar')
            && (h === own
                || h.compareDocumentPosition(own) & Node.DOCUMENT_POSITION_FOLLOWING))
        .map((h) => [h.id || h.textContent.trim(),
            h.getBoundingClientRect().top + window.scrollY])"""
    before = heading.evaluate(f"own => ({script})(own)")

    def moved():
        """The headings whose place changed by half a pixel or more."""
        now = dict(heading.evaluate(f"own => ({script})(own)"))
        return [name for name, top in before if abs(now.get(name, -1e9) - top) >= 0.5]

    return moved


def test_an_open_preview_survives_a_poll(page, component_origin, poll):
    """The poll swaps the status around the open preview, even while its
    tick box has focus: the preview, its tick, the box's focus and the
    headings stay."""
    _routed(
        page,
        component_origin,
        {"accept_preview": (200, ACCEPT_PREVIEW)},
        shown=ACCEPT_PAGE,
    )
    page.goto(component_origin + BACKUP_PAGE)
    region = page.locator("#accept-change")
    heading = region.get_by_role("heading", name="Accept this change once", exact=True)
    region.get_by_role("button", name="Accept this change once", exact=True).click()
    confirm = region.get_by_role("button", name="Confirm: accept this change once")
    expect(confirm).to_be_visible()
    box = region.get_by_label("I checked this in ParishSoft, and the change is real.")
    box.check()
    # Focused, as Chromium and Firefox leave it after a click (WebKit does
    # not, so the test puts it there): it must not hold the poll.
    box.focus()
    places = _places(page, heading)
    page.evaluate("""() => {
        document.getElementById('accept-change').dataset.marked = 'yes';
    }""")
    # The next poll's status says another Administrator accepted it.
    poll()
    eventually(
        page,
        """() => {
            const mirror = document.querySelector(
                'template[data-live-mirror="accept-button"]');
            return !!mirror && mirror.innerHTML.includes('Accepted by');
        }""",
    )
    # The same region element, its preview still open, ticked and focused.
    assert region.get_attribute("data-marked") == "yes"
    expect(confirm).to_be_visible()
    expect(box).to_be_checked()
    expect(box).to_be_focused()
    expect(confirm).to_be_enabled()
    # The same refusal is shown, so the preview is not marked changed.
    assert region.locator("[data-live-stale]").count() == 0
    assert places() == []
    _beside_the_refusal(page)


def test_an_open_preview_of_an_older_refusal_is_marked_changed(
    page, component_origin, poll
):
    """A poll showing another refusal marks the open preview "This changed
    since you looked" on its reserved line and holds Confirm, ticked or
    not; nothing moves."""
    _routed(
        page,
        component_origin,
        {"accept_preview": (200, ACCEPT_PREVIEW)},
        shown=ACCEPT_STALE,
    )
    page.goto(component_origin + BACKUP_PAGE)
    region = page.locator("#accept-change")
    region.get_by_role("button", name="Accept this change once", exact=True).click()
    confirm = region.get_by_role("button", name="Confirm: accept this change once")
    expect(confirm).to_be_visible()
    region.get_by_label("I checked this in ParishSoft, and the change is real.").check()
    expect(confirm).to_be_enabled()
    note = region.locator("[data-live-stale-note]")
    expect(note).to_have_text("")
    where = confirm.evaluate("e => e.getBoundingClientRect().top + window.scrollY")
    heading = region.get_by_role("heading", name="Accept this change once", exact=True)
    places = _places(page, heading)
    poll()
    expect(note).to_have_text("This changed since you looked; review it again.")
    expect(confirm).to_be_disabled()
    # Unticking and ticking again (the tick box's own gate) does not free it.
    box = region.get_by_label("I checked this in ParishSoft, and the change is real.")
    box.uncheck()
    box.check()
    expect(confirm).to_be_disabled()
    after = confirm.evaluate("e => e.getBoundingClientRect().top + window.scrollY")
    assert abs(after - where) < 0.5
    assert places() == []


def test_a_refusal_shown_by_a_poll_brings_its_accept_button(
    page, component_origin, poll
):
    """A page drawn before the refusal shows no Accept this change once
    (batch 24a); the poll that shows the refusal brings its counts and the
    section together, the button right under them; no reload needed, and
    the tile is not opened for the reader."""
    page.goto(component_origin + ACCEPT_LATE + "#health-source")
    region = page.locator("#accept-change")
    expect(region).to_be_attached()
    assert region.evaluate("e => e.innerText.trim()") == ""
    button = region.get_by_role("button", name="Accept this change once", exact=True)
    expect(button).to_have_count(0)
    _away(page)
    # The same poll brings both: never the counts without the section.
    poll()
    eventually(
        page,
        """() => !!document.querySelector('[data-refused-change]')""",
    )
    assert page.evaluate("""() => !!document.querySelector(
        '#accept-change [data-in-place="accept-preview"]')""")
    expect(button).to_be_enabled()
    expect(page.locator("[data-refused-change]")).to_be_visible()
    _beside_the_refusal(page)


def test_a_refusal_settled_by_a_poll_takes_its_accept_button_with_it(
    page, component_origin, poll
):
    """The reverse of the test above: the poll in which the refusal goes away
    removes the Accept this change once section and the refused counts in
    the same update, never one without the other."""
    page.goto(component_origin + ACCEPT_SETTLED + "#health-source")
    region = page.locator("#accept-change")
    button = region.get_by_role("button", name="Accept this change once", exact=True)
    expect(button).to_be_enabled()
    expect(page.locator("[data-refused-change]")).to_be_visible()
    _away(page)
    poll()
    eventually(
        page,
        """() => !document.querySelector('[data-refused-change]')""",
    )
    # Both went in the one update: the section is gone when the counts are.
    expect(button).to_have_count(0)
    assert page.evaluate("""() => !document.querySelector(
        '#accept-change [data-in-place="accept-preview"]')""")
    assert region.evaluate("e => e.innerText.trim()") == ""


def test_a_lapsed_acceptance_takes_the_section_away_and_says_why(
    page, component_origin, poll
):
    """A refusal accepted once whose acceptance lapses on the next poll can
    never be accepted again, so that poll removes the section and the
    problem line says why, in the same update; nothing above the tile's
    details moves and the page is not reloaded (Administrator, 2026-10-15)."""
    page.goto(component_origin + ACCEPT_LAPSED + "#health-source")
    kept = _not_reloaded(page)
    region = page.locator("#accept-change")
    expect(region.locator("#accept-change-reason")).to_contain_text("Accepted by")
    places = _places(page, page.locator("#health-source-name"))
    _away(page)
    poll()
    eventually(
        page,
        """() => !!document.querySelector(
            '#health-source-details [data-accept-unavailable="lapsed"]')""",
    )
    # Both in the one update: the reason is there once the section is gone.
    assert region.evaluate("e => e.innerText.trim()") == ""
    expect(region.get_by_role("button")).to_have_count(0)
    reason = page.locator('#health-source-details [data-accept-unavailable="lapsed"]')
    expect(reason).to_contain_text("can be accepted only once")
    expect(
        page.locator("#health-source-details").get_by_role(
            "link", name="Refresh from ParishSoft"
        )
    ).not_to_have_count(0)
    expect(page.locator("[data-refused-change]")).to_be_visible()
    assert kept()
    assert places() == []


def test_a_changed_refusal_is_said_in_the_region(page, component_origin):
    """ "This changed since you looked", never the database's words."""
    _routed(
        page,
        component_origin,
        {"accept_preview": (409, ACCEPT_CHANGED)},
        shown=ACCEPT_PAGE,
    )
    page.goto(component_origin + BACKUP_PAGE)
    kept = _not_reloaded(page)
    region = page.locator("#accept-change")
    region.get_by_role("button", name="Accept this change once", exact=True).click()
    visible(region.get_by_text("This changed since you looked; review it again."))
    assert kept()
    assert '"errors"' not in page.content()


def test_the_accept_button_follows_an_acceptance_given_elsewhere(
    page, component_origin, poll
):
    """The poll greys the button, naming who accepted, when and until when."""
    page.goto(component_origin + ACCEPT_PAGE)
    region = page.locator("#accept-change")
    button = region.get_by_role("button", name="Accept this change once", exact=True)
    expect(button).to_be_enabled()
    poll()
    expect(button).to_be_disabled()
    reason = region.locator("#accept-change-reason")
    expect(reason).to_contain_text("Accepted by other@example.org at")
    expect(reason).to_contain_text("The next full refresh will use it")


@pytest.mark.parametrize("width", [320, 1280])
def test_the_accept_region_is_accessible_at_phone_and_desktop_widths(
    page, component_origin, axe_source, width
):
    """Its button and its preview pass axe and fit a phone without scrolling."""
    page.set_viewport_size({"width": width, "height": 900})
    for path in (ACCEPT_PAGE, ACCEPT_PREVIEW):
        page.goto(component_origin + path)
        assert page.locator("#accept-change").count() == 1
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate(axe_source)
        assert (
            page.evaluate("""async () => (await axe.run(document, {
            runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
        })).violations.map(({id,impact}) => ({id,impact}))""")
            == []
        )


def test_allow_debug_logging_again_confirms_in_the_review_dialog(
    page, component_origin, axe_source
):
    """In Testing with the switch set: the button opens the review dialog as
    a confirmation (#1356) that keeps the personal-information caution;
    Apply closes it, the region is redrawn from Apply's answer and the
    status line after it says so; nothing above the region moves, nothing
    reloads, and the page passes axe with the dialog open (ADM-13 PR 6c)."""
    _routed(
        page,
        component_origin,
        {
            "debug_allow_preview": (200, ALLOW_PREVIEW),
            "debug_allow_confirm": (200, ALLOW_CLEARED),
        },
        shown=ALLOW_PAGE,
    )
    # Debug logging is off and the switch set, so the tile is Working and
    # starts closed; its anchor opens it.
    page.goto(component_origin + BACKUP_PAGE + "#health-debug")
    kept = _not_reloaded(page)
    region = page.locator("#debug-off")
    heading = region.get_by_role("heading", name="Turn off debug logging", exact=True)

    def place():
        """The heading's place in the document, wherever the page is scrolled."""
        return heading.evaluate("e => e.getBoundingClientRect().top + window.scrollY")

    top = place()
    # The switch is set: only its status line, then Allow debug logging
    # again; no Turn off button, greyed or not (Administrator, 2026-10-15).
    expect(
        region.get_by_role("button", name="Turn off debug logging", exact=True)
    ).to_have_count(0)
    expect(region.locator('[data-debug-status="set"]')).to_be_visible()
    region.get_by_role("button", name="Allow debug logging again", exact=True).click()
    dialog = _dialog(page, "Allow debug logging again?")
    expect(dialog.locator("[data-review-title]")).to_be_focused()
    assert dialog.get_attribute("aria-describedby") == "debug-allow-review-summary"
    expect(dialog.locator("#debug-allow-review-summary")).to_contain_text(
        "personal information"
    )
    assert abs(place() - top) < 0.5
    assert _axe(page, axe_source) == []
    # Once Apply clears the switch, the page's own recheck (#1317) reads the
    # status the server would then give.
    page.route(
        f"{component_origin}{ALLOW_STATUS}",
        lambda route: route.continue_(url=component_origin + ALLOW_CLEARED_STATUS),
    )
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    line = page.locator("#debug-off-outcome")
    expect(line).to_have_text(re.compile(r"^Debug logging allowed again\. Applied at "))
    expect(line).to_be_focused()
    # With the switch clear and no service in debug form, the region shows
    # only its plain status line; Allow is no longer drawn (#1295 rule).
    expect(region.locator('[data-debug-status="off"]')).to_be_visible()
    expect(
        region.get_by_role("button", name="Allow debug logging again", exact=True)
    ).to_have_count(0)
    assert "UTC" not in region.inner_text()
    assert kept()
    assert abs(place() - top) < 0.5


@pytest.mark.parametrize("width", [320, 1280])
def test_the_allow_region_is_accessible_at_phone_and_desktop_widths(
    page, component_origin, axe_source, width
):
    """The Testing region with its status line and Allow debug logging
    again, and its confirmation in the review dialog, pass axe and fit a
    phone without scrolling."""
    page.set_viewport_size({"width": width, "height": 900})
    _routed(
        page,
        component_origin,
        {"debug_allow_preview": (200, ALLOW_PREVIEW)},
        shown=ALLOW_PAGE,
    )
    # The anchor opens the Debug logging tile, Working in Testing, so axe
    # checks the region as the reader sees it.
    page.goto(component_origin + BACKUP_PAGE + "#health-debug")
    expect(page.locator("#debug-off")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert _axe(page, axe_source) == []
    page.locator("#debug-off").get_by_role(
        "button", name="Allow debug logging again", exact=True
    ).click()
    dialog = _dialog(page, "Allow debug logging again?")
    box = dialog.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert _axe(page, axe_source) == []
    page.unroute(f"{component_origin}{BACKUP_PAGE}")
    page.goto(component_origin + DEBUG_PAGE + "#health-debug")
    expect(page.locator("#debug-off")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert _axe(page, axe_source) == []


# ------------------------------ the Backups and Debug logging tiles (slice 5)


def _row_of(tops, index):
    """The summary rows' places up to and including the row holding tile
    ``index``: what opening or growing that tile's band must never move."""
    return [top for top in tops if top <= tops[index] + 0.5]


def test_take_a_backup_now_from_its_tile(page, component_origin, poll):
    """The pk-local state of slice 5. Closed and Working, the tile names the
    last backup and its off-site copy; opened, Take a backup now confirms
    in the review dialog (#1356) without moving its row, and the next poll's
    request is named in the summary with the tile still open."""
    _routed(
        page,
        component_origin,
        {"preview": (200, BACKUP_PREVIEW), "confirm": (200, BACKUP_REQUESTED)},
    )
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + BACKUP_PAGE)
    kept = _not_reloaded(page)
    expect(_word(page, "backups")).to_have_text("Working")
    said = _said(page, "backups")
    expect(said).to_contain_text("Last backup")
    expect(said).to_contain_text("; off-site copy")
    band = _band(page, "backups")
    expect(band).to_be_hidden()
    _toggle(page, "backups").click()
    expect(band).to_be_visible()
    expect(band.locator("[data-problem]")).to_have_count(0)
    tops = page.evaluate(TOPS)
    row = _row_of(tops, 2)
    region = band.locator("#backup-now")
    region.get_by_role("button", name="Take a backup now", exact=True).click()
    dialog = _dialog(page, "Take a backup now?")
    assert same_place(page.evaluate(TOPS)[: len(row)], row)
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#backup-now-outcome")).to_contain_text("Backup requested.")
    page.evaluate("document.activeElement.blur()")
    _away(page)
    # The next poll: the request waits for the Family email send.
    poll()
    expect(said).to_contain_text("is held during the email send")
    expect(said).to_contain_text("Backup requested at")
    stamp = said.locator("time")
    expected = page.evaluate(
        "(stamp) => ParishDates.dayTime(new Date(stamp), new Date())",
        stamp.get_attribute("datetime"),
    )
    expect(stamp).to_have_text(expected)
    expect(_word(page, "backups")).to_have_text("Working")
    expect(band).to_be_visible()
    assert same_place(page.evaluate(TOPS)[: len(row)], row)
    assert kept()


def test_turn_off_debug_logging_from_its_tile(page, component_origin, poll):
    """The pk-local state of slice 5. In Production debug logging in effect
    opens the tile as a Warning whose problem says it once; Turn off debug
    logging confirms in the review dialog (#1356) without moving its row, and
    the next poll turns the tile Working, named for the switch, still
    open."""
    _routed(
        page,
        component_origin,
        {
            "debug_off_preview": (200, DEBUG_PREVIEW),
            "debug_off_confirm": (200, DEBUG_SET),
        },
        shown=DEBUG_TILE,
    )
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + BACKUP_PAGE)
    kept = _not_reloaded(page)
    band = _band(page, "debug")
    expect(band).to_be_visible()
    expect(_word(page, "debug")).to_have_text("Warning")
    expect(band.locator('[data-problem="debug_logging"]')).to_have_count(1)
    assert "Debug logging must be off in Production" not in band.inner_text()
    tops = page.evaluate(TOPS)
    row = _row_of(tops, 3)
    region = band.locator("#debug-off")
    region.get_by_role("button", name="Turn off debug logging", exact=True).click()
    dialog = _dialog(page, "Turn off debug logging?")
    assert same_place(page.evaluate(TOPS)[: len(row)], row)
    dialog.get_by_role("button", name="Apply").click()
    expect(dialog).to_be_hidden()
    expect(page.locator("#debug-off-outcome")).to_contain_text(
        "Debug logging turned off."
    )
    page.evaluate("document.activeElement.blur()")
    _away(page)
    # The next poll: the switch is set and no service logs in debug form.
    poll()
    expect(_word(page, "debug")).to_have_text("Working")
    said = _said(page, "debug")
    expect(said).to_contain_text("Turned off from this page by other@example.org at")
    stamp = said.locator("time")
    expect(stamp).not_to_have_text(stamp.get_attribute("datetime"))
    expect(band).to_be_visible()
    # The answer's own check came while the pointer was over the grid, so
    # the problems follow on the first poll after it left (#1317).
    poll()
    expect(band.locator("[data-problem]")).to_have_count(0)
    assert same_place(page.evaluate(TOPS)[: len(row)], row)
    assert "UTC" not in band.inner_text()
    assert kept()


@pytest.mark.parametrize("width", [320, 1280])
def test_working_backups_and_debug_tiles_fit_and_pass_axe(
    page, component_origin, axe_source, poll, width
):
    """Opened while Working, both bands pass axe and fit a phone; a held
    request's help is a toggletip that moves no summary row and stays inside
    the viewport."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + BACKUP_PAGE)
    for tile in ("backups", "debug"):
        _toggle(page, tile).click()
        expect(_band(page, tile)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert _axe(page, axe_source) == []
    _away(page)
    # The next poll brings a held request, with its toggletip.
    panel = _band(page, "backups").locator('[data-backup-request="held"]')
    poll()
    expect(panel).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    tops = page.evaluate(TOPS)
    panel.locator(".tip-toggle").click()
    bubble = panel.locator(".tip-note")
    expect(bubble).to_contain_text(
        "can still show for a few minutes after the send ends"
    )
    assert same_place(page.evaluate(TOPS), tops)
    box = bubble.bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= width
    assert _axe(page, axe_source) == []


def test_the_held_request_toggletip_survives_an_unchanged_poll(
    page, component_origin, poll
):
    """Why a held request can outlast the send is one click away; the tip
    floats over the band, so no summary row moves, and polls that bring the
    same state leave it open."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + BACKUP_HELD)
    kept = _not_reloaded(page)
    _toggle(page, "backups").click()
    band = _band(page, "backups")
    panel = band.locator('[data-backup-request="held"]')
    expect(panel).to_be_visible()
    tops = page.evaluate(TOPS)
    height = band.bounding_box()["height"]
    button = panel.locator(".tip-toggle")
    button.click()
    bubble = panel.locator(".tip-note")
    expect(bubble).to_contain_text("can still show for a few minutes")
    expect(button).to_have_attribute("aria-expanded", "true")
    assert same_place(page.evaluate(TOPS), tops)
    assert same_place(band.bounding_box()["height"], height)
    # Two polls bring the same state; the open tip and its band stay put.
    checked = page.locator("time[data-live-checked]")
    for _ in range(2):
        first = checked.get_attribute("datetime")
        poll()
        expect(checked).not_to_have_attribute("datetime", first)
    expect(bubble).to_be_visible()
    assert same_place(page.evaluate(TOPS), tops)
    assert kept()


# ------------------------------- the page-load and services tiles (slice 6)

# Each slice 6 page's states and summaries: (tile, state word, summary).
TILE_WORDS = {
    "working": [
        ("source-form", "Working", "Every Family can open the form"),
        ("resave", "Working", "Nothing to re-save"),
        ("version", "Working", "Version 1.4.2, Production, all services running"),
    ],
    "warning": [
        ("source-form", "Warning", "3 Families cannot open the form"),
        ("resave", "Warning", "1 to re-save"),
        ("version", "Warning", "installer not running"),
    ],
    "error": [
        ("source-form", "Working", "Every Family can open the form"),
        ("resave", "Error", "1 email cannot be sent until it is fixed and 1 more"),
        ("version", "Error", "not running"),
    ],
    "unchecked": [
        ("source-form", "Warning", "Could not be checked"),
        ("resave", "Warning", "Could not be checked"),
        ("version", "Working", "Version 1.4.2, Production, all services running"),
    ],
}
# The overall line each page reads, counting its tiles.
TILE_LINES = {
    "working": "All working",
    "warning": "3 warnings",
    "error": "2 errors",
    "unchecked": "2 warnings",
}


@pytest.mark.parametrize("state", list(TILE_WORDS))
def test_the_page_load_and_services_tiles_in_each_state(
    page, component_origin, axe_source, poll, state
):
    """The pk-local states of slice 6 at phone width. Each tile names its
    state and summary; Working tiles start closed and the others open with
    the finding as their problem item. The list links are drawn only while
    they have something to show, the version panel repeats no problem, and
    a poll that brings the same state leaves the page-load tiles' details
    untouched. Every band passes axe and fits a phone."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.set_viewport_size({"width": 320, "height": 900})
    page.goto(component_origin + TILE_PAGES + state)
    kept = _not_reloaded(page)
    expect(page.locator(LINE)).to_contain_text(TILE_LINES[state])
    for tile, word, said in TILE_WORDS[state]:
        expect(_word(page, tile)).to_have_text(word)
        expect(_said(page, tile)).to_contain_text(said)
        band = _band(page, tile)
        if word == "Working":
            expect(band).to_be_hidden()
            _toggle(page, tile).click()
        expect(band).to_be_visible()
    form = _band(page, "source-form")
    resave = _band(page, "resave")
    version = _band(page, "version")
    listed = form.get_by_role("link", name="Families the form cannot open")
    catalog = resave.get_by_role("link", name="Pages and emails")
    if state == "working":
        expect(form.locator("[data-problem]")).to_have_count(0)
        expect(listed).to_have_count(0)
        expect(resave.locator("[data-problem]")).to_have_count(0)
        expect(catalog).to_have_count(0)
    if state in {"warning", "unchecked"}:
        item = form.locator('[data-problem="source_form"]')
        expect(item).to_have_attribute("data-severity", "warning")
        expect(item.get_by_role("link")).to_have_text("Families the form cannot open")
        expect(resave.locator('[data-problem="resave"]')).to_have_attribute(
            "data-severity", "warning"
        )
        expect(catalog).to_be_visible()
    if state == "error":
        item = resave.locator('[data-problem="resave"]')
        expect(item).to_have_attribute("data-severity", "error")
        expect(item).to_have_class(re.compile(r"\bnotice-danger\b"))
        expect(resave.locator("ul.resave-list li")).to_have_count(2)
        # Different versions and the database are said once, as problems.
        for kind in ("versions_differ", "schema_mismatch", "not_running"):
            expect(version.locator(f'[data-problem="{kind}"]')).to_have_count(1)
        text = version.inner_text()
        assert text.count("The services run different versions") == 1
        assert "The database matches" not in text
        assert "All services run version" not in text
    else:
        visible(
            version.get_by_text("The database matches the version that is running.")
        )
    # No Technical details (#2199): the logs links end the band.
    expect(version.locator("details")).to_have_count(0)
    expect(version.get_by_role("link").last).to_have_text("Background work")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert _axe(page, axe_source) == []
    # A poll brings the same state: the page-load details are not rebuilt.
    page.evaluate(
        "document.querySelector('#health-resave-details').dataset.kept = 'yes'"
    )
    _away(page)
    checked = page.locator("time[data-live-checked]")
    first = checked.get_attribute("datetime")
    poll()
    expect(checked).not_to_have_attribute("datetime", first)
    expect(page.locator(LINE)).to_contain_text(TILE_LINES[state])
    assert resave.get_attribute("data-kept") == "yes"
    assert kept()
    # No script on the page failed (a broken ui-v1.js would end its gating).
    assert errors == []


def test_a_page_load_tiles_toggletip_moves_no_row(page, component_origin):
    """Why a page-load tile does not follow the poll is one click away, in
    a toggletip that floats over the band, so no summary row moves."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + TILE_PAGES + "warning")
    band = _band(page, "source-form")
    expect(band).to_be_visible()
    tops = page.evaluate(TOPS)
    height = band.bounding_box()["height"]
    button = band.locator(".tip-toggle")
    button.click()
    bubble = band.locator(".tip-note")
    expect(bubble).to_contain_text("checked about every 5 minutes")
    expect(bubble).not_to_contain_text("Reload")
    expect(button).to_have_attribute("aria-expanded", "true")
    assert same_place(page.evaluate(TOPS), tops)
    assert same_place(band.bounding_box()["height"], height)


# The page-load tiles' slow recheck (#1790): the status reads, and how to
# hide or show the tab (a test cannot hide a real one).
SLOW = "slow=1"
SHOWN = """(hidden) => {
    Object.defineProperty(document, 'visibilityState',
        {configurable: true, get: () => hidden ? 'hidden' : 'visible'});
    document.dispatchEvent(new Event('visibilitychange'));
}"""


def _status_reads(page):
    """Every status read the page sends, as a growing list of URLs."""
    reads = []
    page.on(
        "request",
        lambda request: (
            reads.append(request.url) if f"{RECHECK}/status" in request.url else None
        ),
    )
    return reads


def test_the_page_load_tiles_recheck_by_themselves_every_five_minutes(
    page, component_origin
):
    """Ordinary polls echo the page-load tiles' states; the first poll after
    5 minutes asks for a recheck (slow=1), whose answer changes the tile's
    words, icon and the overall line in place, without opening the tile or
    reloading the page. Later polls echo the new state, and the next
    recheck waits another 5 minutes."""
    page.clock.install()
    reads = _status_reads(page)
    page.goto(component_origin + RECHECK)
    _away(page)
    kept = _not_reloaded(page)
    expect(_word(page, "resave")).to_have_text("Working")
    expect(page.locator(LINE)).to_have_text("All working")
    tops = page.evaluate(TOPS)
    checked = page.locator("time[data-live-checked]")
    first = checked.get_attribute("datetime")
    page.clock.fast_forward(11_000)
    expect(checked).not_to_have_attribute("datetime", first)
    assert reads and not any(SLOW in url for url in reads)
    # Five minutes on, the next poll rechecks and the tile follows it.
    page.clock.fast_forward(5 * 60 * 1000)
    expect(_word(page, "resave")).to_have_text("Error")
    expect(_said(page, "resave")).to_contain_text("1 email cannot be sent")
    expect(page.locator(LINE)).to_contain_text("1 error")
    assert sum(SLOW in url for url in reads) == 1
    expect(_band(page, "resave")).to_be_hidden()
    _toggle(page, "resave").click()
    expect(_band(page, "resave").locator('[data-problem="resave"]')).to_have_attribute(
        "data-severity", "error"
    )
    # Later polls echo the fresh state and ask for no recheck.
    _away(page)
    count = len(reads)
    stamp = checked.get_attribute("datetime")
    page.clock.fast_forward(11_000)
    expect(checked).not_to_have_attribute("datetime", stamp)
    later = reads[count:]
    assert later and all("loaded=resave%3Aerror" in url for url in later)
    assert not any(SLOW in url for url in later)
    expect(_word(page, "resave")).to_have_text("Error")
    expect(_band(page, "resave")).to_be_visible()
    assert same_place(page.evaluate(TOPS)[:5], tops[:5])
    assert kept()


def test_a_hidden_tab_does_not_recheck_until_it_is_shown(page, component_origin):
    """While the tab is hidden nothing is read, however long; once it is
    shown again the page catches up at once, with the recheck that is due."""
    page.clock.install()
    reads = _status_reads(page)
    page.goto(component_origin + RECHECK)
    _away(page)
    page.evaluate(SHOWN, True)
    page.clock.fast_forward(6 * 60 * 1000)
    page.evaluate("() => true")  # One round trip after the clock jump.
    assert reads == []
    page.evaluate(SHOWN, False)
    expect(_word(page, "resave")).to_have_text("Error")
    assert len(reads) == 1 and SLOW in reads[0]


def test_a_failed_recheck_is_asked_for_again_on_the_next_poll(page, component_origin):
    """A recheck answered 503 does not count: the next poll asks again,
    not 5 minutes later, and that answer brings the tile up to date."""
    page.clock.install()
    reads = _status_reads(page)
    refused = []

    def once(route):
        """Answer the first recheck 503, then let the server answer."""
        if refused:
            route.fallback()
        else:
            refused.append(route.request.url)
            route.fulfill(status=503, body="")

    page.route(f"**{RECHECK}/status?slow=1", once)
    page.goto(component_origin + RECHECK)
    _away(page)
    page.clock.fast_forward(5 * 60 * 1000 + 1000)
    for _ in range(50):  # Round trips until the refused recheck was sent.
        if refused:
            break
        page.evaluate("() => true")
    assert refused
    expect(_word(page, "resave")).to_have_text("Working")
    # The next poll asks again. (Tick until it is sent: the refused answer
    # schedules it only once the page has read that answer.)
    after = len(reads)
    for _ in range(5):
        page.clock.fast_forward(11_000)
        page.evaluate("() => true")
        if len(reads) > after:
            break
    expect(_word(page, "resave")).to_have_text("Error")
    assert len(refused) == 1
    assert SLOW in reads[after]


def test_a_held_page_load_panel_catches_up_on_a_later_poll(page, component_origin):
    """While the pointer is over the grid the recheck's panel copy waits
    (the summary row follows at once); once the pointer leaves, the next
    ordinary poll, which carries no copy, applies the recheck's."""
    page.clock.install()
    page.goto(component_origin + RECHECK)
    _toggle(page, "resave").click()
    band = _band(page, "resave")
    expect(band).to_be_visible()
    band.hover()
    page.clock.fast_forward(5 * 60 * 1000 + 1000)
    expect(_word(page, "resave")).to_have_text("Error")
    expect(band.locator('[data-problem="resave"]')).to_have_count(0)
    _away(page)
    page.clock.fast_forward(11_000)
    expect(band.locator('[data-problem="resave"]')).to_have_attribute(
        "data-severity", "error"
    )


def _polls(page, poll, count=2):
    """Bring ``count`` successful status checks, one after another."""
    checked = page.locator("time[data-live-checked]")
    for _ in range(count):
        first = checked.get_attribute("datetime")
        poll()
        expect(checked).not_to_have_attribute("datetime", first)


@pytest.mark.parametrize("width", [320, 1280])
def test_accept_this_change_once_is_offered_and_polls_keep_it(
    page, component_origin, axe_source, poll, width
):
    """An open refusal's offer is one enabled button, whenever the
    Administrator signed in (#1547): no sign-in notice names it, it fits
    and passes axe, and polls bringing the same refusal leave it enabled."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + ACCEPT_OFFERED)
    region = page.locator("#accept-change")
    button = region.get_by_role("button", name="Accept this change once")
    expect(button).to_have_count(1)
    expect(button).to_be_enabled()
    assert "sign-in" not in region.inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert _axe(page, axe_source) == []
    _away(page)
    _polls(page, poll)
    expect(button).to_be_enabled()
