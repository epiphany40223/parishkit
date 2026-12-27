"""Dates and mail schedules' suggested schedules (#1404 PR 6a).

Dates and mail schedules as the campaign wizard draws it for a campaign with
no schedule saved (``stepper_components.SUGGESTED``): the Suggested schedules
panel lists the starting set, each "Not saved yet", with send times in the
browser's zone; the action row holds Back, Continue without schedules for
now (secondary) and Add these schedules and continue (the primary, last),
which posts only the page's version and request key without a page load,
follows the change, then opens the next step, whose status line says the
schedules were added. A refusal stays on the page with its reason in the
reserved status line, moving nothing.

The panel also lists the suggested report emails (#2038), each ticked with
an empty time: Add is held, its reserved hint saying why, until each ticked
row has a time; unticking a row greys its time in place, so nothing moves;
the save posts the ticks, times and browser zone; and a refused save's
redrawn page marks the missing time at its field, directly under its box,
where the time's own reading or refusal then takes its place (#3451).
"""

import json
import re
from html import escape
from urllib.parse import parse_qs

import pytest

from parishkit.stewardship.accounts.suggested_reports import TIME_MISSING
from parishkit.stewardship.reports.report_email_editor import ZONE_MISSING

from .stepper_components import (
    CONTENT,
    CONTENT_FROM_FILE,
    SUGGESTED,
    SUGGESTED_LAST,
    SUGGESTED_PASSED,
    SUGGESTED_REFUSED,
)
from .test_campaign_subpage_direct_save import applied_line
from .test_components import axe_violations
from .waits import has_text, reads, same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def placed(*locators):
    """Each locator's box in page coordinates, read in one script turn each."""
    return [
        locator.evaluate(
            """(node) => {
                const box = node.getBoundingClientRect();
                return {x: box.x + window.scrollX, y: box.y + window.scrollY,
                        width: box.width, height: box.height};
            }"""
        )
        for locator in locators
    ]


def row(page):
    """The action row's Back, Continue without schedules and Add."""
    actions = page.locator("[data-campaign-step-actions]")
    return (
        actions.locator("[data-campaign-step-back]"),
        actions.locator("[data-campaign-continue] button"),
        actions.locator("[data-campaign-add]"),
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_add_these_schedules_and_continue(page, component_origin, axe_source, width):
    """The suggested set is listed and Add saves it, then the next step opens."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": width, "height": 900})
    sent = []

    def note(route):
        """Note the save's posted fields and let it through."""
        if route.request.method == "POST":
            sent.append(parse_qs(route.request.post_data or ""))
        route.continue_()

    page.route(lambda url: url.split("#")[0] == component_origin + SUGGESTED, note)
    page.goto(component_origin + SUGGESTED)
    panel = page.locator("#suggested-schedules")
    visible(panel)
    rows = panel.locator("table.schedule-table tbody tr")
    assert rows.count() == 2
    assert [rows.nth(index).locator("th").inner_text() for index in range(2)] == [
        "Initial invitation",
        "Reminder 1",
    ]
    # Two Family schedules and two report emails, each not saved yet.
    assert panel.locator(".status-badge").all_inner_texts() == ["Not saved yet"] * 4
    # Send times are drawn in the browser's zone, as every schedule's are.
    when = rows.nth(0).locator("time")
    assert re.search(r"\d{1,2}:\d{2}", when.inner_text())
    assert "T" not in when.inner_text()
    reports = page.locator("[data-suggested-report]")
    assert reports.count() == 2
    assert reports.locator("th").all_inner_texts() == ["Daily report", "Weekly report"]
    assert reports.nth(1).locator("td").first.inner_text().startswith("Every Monday")
    assert page.locator("#suggested-report_daily").is_checked()
    back, keep, add = row(page)
    # Each ticked report needs its time first; the reserved hint says so.
    assert add.is_disabled()
    hint = page.locator("#suggested-reports-hint")
    has_text(hint, "Enter the time Daily report sends, or untick it.")
    assert add.get_attribute("aria-describedby") == "suggested-reports-hint"
    page.locator("#suggested-report_daily_time").fill("7:00 AM")
    has_text(hint, "Enter the time Weekly report sends, or untick it.")
    page.locator("#suggested-report_weekly_time").fill("8:30 AM")
    has_text(hint, "")
    assert add.is_enabled()
    assert back.inner_text().startswith("Back")
    assert keep.inner_text() == "Continue without schedules for now"
    assert add.inner_text() == "Add these schedules and continue"
    assert "button-secondary" in (keep.get_attribute("class") or "")
    # One row, the primary last; nothing wider than the page.
    if width >= 1280:
        boxes = [node.bounding_box() for node in (back, keep, add)]
        assert boxes[0]["x"] < boxes[1]["x"] < boxes[2]["x"]
        assert same_place(boxes[1]["y"], boxes[2]["y"], tolerance=1)
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert axe_violations(page, axe_source) == []
    add.click()
    page.wait_for_url(component_origin + CONTENT)
    [body] = sent
    assert sorted(body) == [
        "base_digest",
        "csrfmiddlewaretoken",
        "report_daily",
        "report_daily_time",
        "report_weekly",
        "report_weekly_time",
        "request_key",
        "zone",
    ]
    # The time entry writes each time canonically once it is left.
    assert body["report_daily_time"] == ["07:00"]
    assert body["report_weekly"] == ["yes"]
    assert body["zone"] and body["zone"][0]
    applied_line(page, "Suggested schedules added.")
    assert failures == []


@pytest.mark.parametrize("width", [320, 1280])
def test_last_years_schedules_and_reports(page, component_origin, axe_source, width):
    """From last year's file (#527): each report has its time, so nothing is typed.

    Unticking one moves nothing, what isn't suggested is named with its reason, and
    Add posts the ticks alone.
    """
    failures, sent = [], []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": width, "height": 900})

    def note(route):
        """Note the save's posted fields and let it through."""
        if route.request.method == "POST":
            sent.append(parse_qs(route.request.post_data or ""))
        route.continue_()

    page.route(lambda url: url.split("#")[0] == component_origin + SUGGESTED_LAST, note)
    page.goto(component_origin + SUGGESTED_LAST)
    panel = page.locator("#suggested-schedules")
    visible(panel)
    assert panel.locator("table.schedule-table tbody tr").count() == 2
    reports = page.locator("[data-suggested-report]")
    assert reports.locator("th").all_inner_texts() == [
        "Council report",
        "Weekly report",
    ]
    assert panel.locator("input[type=text]").count() == 0
    # Each time is drawn in the browser's zone, as on Report emails.
    council, weekly = (reports.nth(n).locator("td").first.inner_text() for n in (0, 1))
    assert re.match(r"Once, .*2054.* \d{1,2}:\d{2}", council)
    assert re.match(r"Every Monday at \d{1,2}:\d{2}", weekly)
    assert "It keeps sending after the campaign's last day." in weekly
    has_text(page.locator("#not-offered-title"), "Not suggested from last year")
    lines = panel.locator(".setup-lines > li")
    assert "Its part “horoscope” is left out" in lines.nth(0).inner_text()
    assert "It falls outside this campaign's dates." in lines.nth(1).inner_text()
    back, keep, add = row(page)
    assert add.is_enabled()
    before = placed(reports.nth(0), reports.nth(1), add, keep, back)
    page.locator("#suggested-report_last_1").uncheck()
    assert same_place(
        placed(reports.nth(0), reports.nth(1), add, keep, back), before, tolerance=1
    )
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert axe_violations(page, axe_source) == []
    add.click()
    page.wait_for_url(component_origin + CONTENT)
    [body] = sent
    assert sorted(body) == [
        "base_digest",
        "csrfmiddlewaretoken",
        "report_last_2",
        "request_key",
    ]
    assert failures == []


def test_reading_the_files_page_keeps_the_ticks(page, component_origin):
    """The link opens a new tab, so what was unticked stays so (#527)."""
    page.goto(component_origin + SUGGESTED_LAST)
    tick = page.locator("#suggested-report_last_1")
    tick.uncheck()
    link = page.get_by_role("link", name="See what to check in last year's file")
    assert link.get_attribute("href").endswith("?from=schedules")
    with page.expect_popup() as opened:
        link.click()
    opened.value.close()
    assert page.url == component_origin + SUGGESTED_LAST
    assert not tick.is_checked()


def test_only_a_campaign_from_the_file_links_its_page(page, component_origin):
    """On Pages and emails, in the same tab, and on neither page otherwise."""
    name = "See what to check in last year's file"
    page.goto(component_origin + CONTENT_FROM_FILE)
    link = page.get_by_role("link", name=name)
    visible(link)
    assert link.get_attribute("target") is None
    for path in (CONTENT, SUGGESTED):
        page.goto(component_origin + path)
        assert page.get_by_role("link", name=name).count() == 0


def test_a_refused_add_stays_and_moves_nothing(page, component_origin):
    """A refusal (a schedule saved meanwhile) is said in the status line; the
    page stays and the row does not move."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    refusal = {
        "message": "The suggested schedules no longer apply, so nothing was saved.",
        "fix": (
            "Reload the page to see the campaign's schedules, then add any you need."
        ),
    }

    def refuse(route):
        """Answer the save as a stale page (409, JSON)."""
        if route.request.method != "POST":
            route.continue_()
            return
        route.fulfill(
            status=409,
            content_type="application/json",
            body=json.dumps({"refusal": refusal}),
        )

    page.route(lambda url: url.split("#")[0] == component_origin + SUGGESTED, refuse)
    page.goto(component_origin + SUGGESTED)
    _, keep, add = row(page)
    # No report email this time, so Add is not held for their times.
    page.locator("#suggested-report_daily").uncheck()
    page.locator("#suggested-report_weekly").uncheck()
    # Scrolled into view first, so the click itself scrolls nothing.
    add.scroll_into_view_if_needed()
    before = placed(add, keep)
    add.click()
    line = page.locator("#campaign-step-status")
    has_text(line, f"{refusal['message']} {refusal['fix']}")
    assert page.url == component_origin + SUGGESTED
    assert same_place(placed(add, keep), before, tolerance=1)
    # Continue without schedules for now is available again.
    assert keep.is_enabled()
    assert not keep.evaluate("(node) => node.closest('form').inert")
    assert failures == []


def test_a_passed_initial_time_suggests_nothing(page, component_origin):
    """Once the Initial invitation's time has passed there is no panel and no
    Add (it would send at once); Continue without schedules for now stays."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.goto(component_origin + SUGGESTED_PASSED)
    visible(page.locator("[data-campaign-step-actions]"))
    assert page.locator("#suggested-schedules").count() == 0
    assert page.locator("[data-campaign-add]").count() == 0
    keep = page.locator("[data-campaign-step-actions] button", has_text="Continue")
    assert keep.inner_text() == "Continue without schedules for now"
    assert failures == []


def test_unticking_a_report_greys_its_time_in_place(page, component_origin):
    """An unticked report's time is greyed, not sent, and nothing moves."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    sent = []

    def note(route):
        """Note the save's posted fields and let it through."""
        if route.request.method == "POST":
            sent.append(parse_qs(route.request.post_data or "", keep_blank_values=True))
        route.continue_()

    page.route(lambda url: url.split("#")[0] == component_origin + SUGGESTED, note)
    page.goto(component_origin + SUGGESTED)
    daily = page.locator("#suggested-report_daily_time")
    weekly = page.locator("#suggested-report_weekly_time")
    _, keep, add = row(page)
    add.scroll_into_view_if_needed()
    before = placed(daily, weekly, add, keep)
    page.locator("#suggested-report_daily").uncheck()
    page.locator("#suggested-report_weekly").uncheck()
    assert daily.is_disabled() and weekly.is_disabled()
    assert add.is_enabled()
    assert same_place(placed(daily, weekly, add, keep), before, tolerance=1)
    # Ticked again, the time is asked for again.
    page.locator("#suggested-report_daily").check()
    assert daily.is_enabled() and add.is_disabled()
    page.locator("#suggested-report_daily").uncheck()
    add.click()
    page.wait_for_url(component_origin + CONTENT)
    [body] = sent
    assert sorted(body) == ["base_digest", "csrfmiddlewaretoken", "request_key", "zone"]
    assert failures == []


@pytest.mark.parametrize("width", [320, 1280])
def test_a_refused_report_time_is_marked_at_its_field(
    page, component_origin, axe_source, width
):
    """A save refused for a report's time stays, marking that field.

    The server answers with the page drawn again (400), as the real view
    does when a ticked report has no readable time; the time typed for the
    other report stays as typed.
    """
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + SUGGESTED_REFUSED)
    refused = page.content()

    def refuse(route):
        """Answer the save with the redrawn page (400)."""
        if route.request.method != "POST":
            route.continue_()
            return
        route.fulfill(status=400, content_type="text/html", body=refused)

    page.route(lambda url: url.split("#")[0] == component_origin + SUGGESTED, refuse)
    page.goto(component_origin + SUGGESTED)
    daily = page.locator("#suggested-report_daily_time")
    page.locator("#suggested-report_weekly_time").fill("8:30 AM")
    # The page's gate lets the save go; the server's own check is the one
    # refusing it here (the answer is fixed), as it refuses a time the page
    # could not have checked.
    daily.fill("7:00 AM")
    _, _keep, add = row(page)
    add.click()
    error = page.locator("#suggested-report_daily_time_error")
    has_text(error, "Enter the time it sends, or untick it.")
    assert daily.get_attribute("aria-invalid") == "true"
    assert page.url == component_origin + SUGGESTED
    assert page.locator("#suggested-report_weekly_time").input_value() == "08:30"
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert axe_violations(page, axe_source) == []
    assert failures == []


@pytest.mark.parametrize("width", [320, 1280])
def test_typing_a_report_time_moves_nothing(page, component_origin, width):
    """Typing a report's time moves nothing (#2038).

    The shared time entry's "Reads as" line, or a refusal, appears under
    the Daily report's Time as the Admin types (an Administrator's pk-local
    check saw it push the Weekly row and Add down). The cell reserves room
    for the longest of them, so the field itself, the Weekly row and Add
    stay under the pointer (ui-conventions "No layout shift").
    """
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + SUGGESTED)
    daily = page.locator("#suggested-report_daily_time")
    weekly = page.locator("#suggested-report_weekly_time")
    weekly_row = page.locator('[data-suggested-report="weekly"]')
    _, keep, add = row(page)
    # Shown first, as it is before a click: on a phone the table scrolls
    # sideways to bring a field into view, which is not the layout moving
    # (WebKit's focus() leaves that scroll to the first keystroke).
    daily.evaluate(
        "(node) => node.scrollIntoView({block: 'nearest', inline: 'nearest'})"
    )
    before = placed(daily, weekly, weekly_row, add, keep)
    reading = page.locator("#suggested-report_daily_time_reading")
    daily.press_sequentially("7")
    has_text(reading, reads("Reads as 7:00 AM"))
    assert same_place(placed(daily, weekly, weekly_row, add, keep), before, tolerance=1)
    # A refusal, shown once typing pauses, keeps the same reserved space:
    # the seconds one and a 32-character entry's (the field's limit) are
    # the longest. The complete gate's hint under the table says the
    # refusal again (#398), which on a phone can take another line there,
    # so below the table only the desktop rows are held still.
    shown = 5 if width >= 1280 else 3
    for entry, refusal in (
        ("9xx", "“9xx” isn't a time. Try 2:00 PM, 2pm, 14:00 or 1400."),
        ("07:00:30", "“07:00:30” has seconds: these times are to the minute, so"),
        ("x" * 32, f"“{'x' * 32}” isn't a time. Try 2:00 PM"),
    ):
        daily.fill("")
        daily.press_sequentially(entry)
        has_text(reading, re.compile(re.escape(refusal)))
        after = placed(daily, weekly, weekly_row, add, keep)
        assert same_place(after[:shown], before[:shown], tolerance=1)
    assert failures == []


DAILY = "#suggested-report_daily_time"
NOTE = "suggested-reports-zone-note"
ERROR = "suggested-report_daily_time_error"
READING = "suggested-report_daily_time_reading"
# The narrow and wide windows, at the browser's own text size and twice it.
SIZES = pytest.mark.parametrize(
    ("width", "scale"), [(1366, 1), (1366, 2), (320, 1), (320, 2)]
)

# The Daily report's Time, read in one pass: how far under its box the
# server's error line and the time's reading start, how tall the room they
# share is, the words each shows, what follows the box in the markup (the
# order a screen reader meets them in), what describes the box, and the
# heights no state may change: both rows' and the Time field's own (on a
# phone the row's summary is the taller cell and would hide its growth).
TIME_CELL = """(box) => {
  const field = box.parentElement;
  const line = field.querySelector(".field-error-line");
  const reading = document.getElementById(`${box.id}_reading`);
  const list = document.getElementById(`${box.id}_error`);
  const rect = (node) => node.getBoundingClientRect();
  const under = (node) => rect(node).top - rect(box).bottom;
  const shown = Boolean(list && list.getClientRects().length);
  return {
    gaps: [under(shown ? list : line), under(reading)],
    room: [rect(line).height, rect(reading).height],
    error: shown ? list.textContent.trim() : "",
    reading: reading.textContent,
    listIn: Boolean(list && line.contains(list)),
    order: [...field.children].slice([...field.children].indexOf(box) + 1)
      .map((node) => node === line ? "error" : node === reading ? "reading"
        : node.getAttribute("aria-live") ? "live" : node.tagName),
    described: box.getAttribute("aria-describedby").split(/\\s+/),
    invalid: box.getAttribute("aria-invalid"),
    heights: [...document.querySelectorAll("[data-suggested-report]"), field]
      .map((node) => rect(node).height),
  };
}"""


def time_cell(page, scale):
    """The Daily report's Time cell, checked for what holds in every state.

    The error line and the reading start the field's own gap (.25rem) under
    the box, in one place of six lines of small text (.8125rem, 1.5 lines),
    the error first in the markup; and only one of the two ever has words.
    """
    cell = page.locator(DAILY).evaluate(TIME_CELL)
    assert same_place(cell["gaps"], [4 * scale] * 2, tolerance=1), cell
    assert cell["order"] == ["error", "reading", "live"], cell
    assert same_place(cell["room"], [6 * 19.5 * scale] * 2, tolerance=1), cell
    assert not (cell["error"] and cell["reading"]), cell
    return cell


def open_at(page, origin, path, width, scale):
    """Open ``path`` in a ``width`` window with text ``scale`` times as large."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)
    page.evaluate(
        "(size) => { document.documentElement.style.fontSize = size; }",
        f"{16 * scale}px",
    )


@SIZES
def test_a_refused_time_shows_its_error_directly_under_its_box(
    page, component_origin, width, scale
):
    """The server's refusal starts right under the Time's box (#3451), and
    the page's own takes its place on the first edit, the row as tall.

    Each refusal tried is as long as its kind gets: the seconds one, and one
    quoting the field's full 32 characters, in wide letters and in words that
    wrap worst (six lines). The server's words can be selected: the empty
    reading that shares their place takes no pointer.
    """
    wide = "WWWWWWW WWWWWWW WWWWWWW WWWWWWWW"
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    open_at(page, component_origin, SUGGESTED_REFUSED, width, scale)
    refused = time_cell(page, scale)
    assert refused["error"] == str(TIME_MISSING)
    assert refused["described"] == [NOTE, ERROR, READING]
    assert refused["invalid"] == "true"
    page.locator(f"#{ERROR} li").click(trial=True, timeout=5000)
    daily = page.locator(DAILY)
    reading = page.locator(f"#{READING}")
    for entry, words in (
        ("07:00:30", "“07:00:30” has seconds: these times are to the minute"),
        (wide, f"“{wide}” isn't a time. Try 2:00 PM"),
        ("7am", "Reads as 7:00 AM"),
        ("", "For example 9am or 21:00"),
    ):
        daily.fill(entry)
        has_text(reading, re.compile(re.escape(words)))
        cell = time_cell(page, scale)
        assert cell["described"] == [NOTE, READING], cell
        assert cell["invalid"] == ("true" if "”" in words else "false"), cell
        assert same_place(cell["heights"], refused["heights"], tolerance=1), cell
    assert failures == []


@SIZES
def test_a_refused_add_gives_the_error_the_readings_place(
    page, component_origin, width, scale
):
    """A refusal answered in place takes the reading's place, and gives it
    back on the first edit, each time Add is refused (#3451).

    The answer is the server's own page, with its longest refusal of a time
    (a missing time zone): a reading ("Reads as 7:00 AM") shows until then,
    and it must still describe the box once the refusal clears.
    """
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    answer = page.request.get(component_origin + SUGGESTED_REFUSED).text()
    assert str(TIME_MISSING) in answer
    answer = answer.replace(str(TIME_MISSING), escape(str(ZONE_MISSING)))

    def refuse(route):
        """Answer the save with the redrawn page (400)."""
        if route.request.method != "POST":
            route.continue_()
            return
        route.fulfill(status=400, content_type="text/html", body=answer)

    page.route(lambda url: url.split("#")[0] == component_origin + SUGGESTED, refuse)
    open_at(page, component_origin, SUGGESTED, width, scale)
    daily = page.locator(DAILY)
    reading = page.locator(f"#{READING}")
    _, _keep, add = row(page)
    page.locator("#suggested-report_weekly_time").fill("8:30 AM")
    empty = time_cell(page, scale)
    for entry, words in (("7:00 AM", "7:00 AM"), ("7:15 AM", "7:15 AM")):
        daily.fill(entry)
        has_text(reading, reads(f"Reads as {words}"))
        read = time_cell(page, scale)
        assert read["described"] == [NOTE, READING], read
        add.click()
        has_text(page.locator(f"#{ERROR}"), str(ZONE_MISSING))
        refused = time_cell(page, scale)
        # In its reserved line the second time too, never before the box.
        assert refused["listIn"], refused
        assert refused["described"] == [NOTE, ERROR, READING], refused
        assert refused["invalid"] == "true", refused
        daily.fill("9xx")
        has_text(reading, re.compile("“9xx” isn't a time"))
        edited = time_cell(page, scale)
        assert edited["described"] == [NOTE, READING], edited
        for cell in (read, refused, edited):
            assert same_place(cell["heights"], empty["heights"], tolerance=1), cell
    assert failures == []
