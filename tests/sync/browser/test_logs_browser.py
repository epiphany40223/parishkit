"""The Logs and Audit pages, and Settings' Logs section, in a browser.

Sync UI spec, "Logs and Audit", "The in-place helper" and "Common states";
logging spec, "Search and export". Rules cited: UI-R-010 (in place, no
reload), UI-R-011 (nothing moves), UI-R-013 (unavailable with a reason),
UI-R-014 (conditional fields), UI-R-015 (field errors), UI-R-018 (local
times), UI-R-023 (one working indicator), UI-R-030 (table fit, no
sideways page scroll at 320 px), UI-A-002 (axe).
"""

import json
import re
import time
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from parishkit.sync.core.models import CoreSettings
from parishkit.sync.logbook import search
from parishkit.sync.logbook.models import LogRecord

from ..planned_jobs import DOWNLOAD, GROUPS
from ..runs_states import ended
from .conftest import (
    ENGINES,
    LOST,
    PAGESHOW,
    axe_violations,
    back_from_cache,
    visit,
    where,
)

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

# A mark on the page that only a reload would remove (UI-R-010).
MARK = "document.querySelector('h1').dataset.mark = 'kept'"
MARKED = "document.querySelector('h1').dataset.mark"
WIDTHS = (1440, 320)
SCHEMES = ("light", "dark")
SKIPPED = (
    "That time doesn't exist here: the clocks went forward. "
    "Choose a time outside the change."
)
REFUSED = "The filters weren't applied: fix the problem marked above."


def log(message="m", *, ago=timedelta(minutes=1), level=20, **kw):
    """Add one log record ``ago`` before now; return it."""
    row = {"logger": "t", "source": "web", **kw}
    return LogRecord.objects.create(
        at=timezone.now() - ago, level=level, message=message, **row
    )


def messages(page) -> list[str]:
    """The Message column, top to bottom."""
    return page.locator("td.logs-message").all_inner_texts()


def offset_words(when: datetime) -> str:
    """``when``'s UTC offset as the browser sends it: "-07:00"."""
    words = when.strftime("%z")
    return f"{words[:3]}:{words[3:]}"


def held_routes(page, matches) -> list:
    """Hold every request whose address ``matches``: each one's route is
    kept, unanswered, until the test continues it, so the answers can be
    made to arrive in any order."""
    held = []
    page.route(matches, lambda route: held.append(route))
    return held


def wait_until_held(page, held, count=1):
    """Waits (up to 10 s) until ``count`` held requests have arrived."""
    deadline = time.monotonic() + 10
    while len(held) < count:
        assert time.monotonic() < deadline, "the held request never arrived"
        page.wait_for_timeout(50)


def more_filters(page):
    """Open More filters, where the less-used fields are."""
    page.locator("#lf-more-toggle").click()
    expect(page.locator("#lf-more")).to_be_visible()


def no_sideways_scroll(page) -> bool:
    """Whether the page fits its window (only a table scrolls, in its frame)."""
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


# ---- Filters -----------------------------------------------------------------


def test_apply_and_clear_act_in_place(page, app):
    """UI-R-010: Apply filters swaps the results without a reload, says
    what it found on its line, keeps focus on Apply and writes the view
    into the address; Clear filters goes back to the defaults the same
    way, then is unavailable with its reason."""
    log("an info")
    log("a warning", level=30)
    visit(page, app.url("/logs/"))
    page.evaluate(MARK)
    clear = page.locator("#lf-clear")
    expect(clear).to_have_attribute("aria-disabled", "true")
    page.locator("#lf-level").select_option("warning")
    page.locator("#lf-apply").click()
    expect(page.locator("#lf-status")).to_have_text("Showing 1–1 of 1 record.")
    expect(page.locator("#lf-apply")).to_be_focused()
    assert messages(page) == ["a warning"]
    assert page.evaluate(MARKED) == "kept"
    assert page.url == app.url("/logs/?range=24h&level=warning")
    expect(clear).not_to_have_attribute("aria-disabled", "true")
    clear.click()
    expect(page.locator("#lf-status")).to_have_text("Showing 1–2 of 2 records.")
    expect(page.locator("#lf-clear")).to_be_focused()
    expect(page.locator("#lf-clear")).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#lf-clear-reason")).to_have_text(
        "Filters are at their defaults."
    )
    assert page.evaluate(MARKED) == "kept"
    assert page.url == app.url("/logs/?range=24h&level=info")


# A record's instant in Denver's winter (MST, UTC-07:00) and summer (MDT,
# UTC-06:00): fixed, so the test checks both offsets whatever the date.
SEASONS = {
    "winter": (datetime(2026, 1, 15, 19, 0, tzinfo=UTC), "-07:00"),
    "summer": (datetime(2026, 7, 15, 19, 0, tzinfo=UTC), "-06:00"),
}


@pytest.mark.parametrize("season", list(SEASONS))
def test_filters_survive_a_reload_with_the_custom_range_in_local_time(
    browser_engine, app, season
):
    """UI-R-018: the custom range is typed in the browser's zone, sent with
    its offset at that time (MST in winter, MDT in summer), kept in the
    address in UTC, and shown in local time again after a reload. From and
    To are unavailable until the range is custom (UI-R-014), and stay in
    place (UI-R-011)."""
    at, offset = SEASONS[season]
    inside = LogRecord.objects.create(
        at=at, level=20, message="inside", logger="t", source="web"
    )
    LogRecord.objects.create(
        at=at - timedelta(days=2), level=20, message="outside", logger="t", source="web"
    )
    context = browser_engine.new_context(
        timezone_id="America/Denver", reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url("/logs/"))
        start = page.locator("#lf-from")
        expect(start).to_have_attribute("aria-disabled", "true")
        box = page.locator("#lf-level").bounding_box()
        page.locator("#lf-range").select_option("custom")
        expect(start).not_to_have_attribute("aria-disabled", "true")
        assert page.locator("#lf-level").bounding_box() == box
        local = inside.at.astimezone(ZoneInfo("America/Denver"))
        assert offset_words(local) == offset
        typed = (local - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        start.fill(typed)
        page.locator("#lf-to").fill(
            (local + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
        )
        with page.expect_request(lambda r: "range=custom" in r.url) as sent:
            page.locator("#lf-apply").click()
        asked = parse_qs(urlparse(sent.value.url).query)
        assert asked["from"] == [typed + offset]
        assert asked["to"][0].endswith(offset)
        expect(page.locator("#lf-status")).to_have_text("Showing 1–1 of 1 record.")
        assert messages(page) == ["inside"]
        address = parse_qs(urlparse(page.url).query)
        assert address["range"] == ["custom"] and address["from"][0].endswith("Z")
        page.reload()
        expect(page.locator("#lf-range")).to_have_value("custom")
        expect(start).to_have_value(typed)
        assert messages(page) == ["inside"]
    finally:
        context.close()


def test_a_time_the_clocks_skipped_is_refused_at_its_field(browser_engine, app):
    """UI-R-015, UI-R-018: in New York, 2026-03-08T02:30 never happens (the
    clocks go from 02:00 to 03:00). Apply sends nothing: From is marked,
    with the reason on its line, the bar's line says why, and focus goes to
    From. Editing clears the mark. 2026-11-01T01:30 happens twice (the
    clocks go back from 02:00 to 01:00): the earlier one, EDT, is sent."""
    context = browser_engine.new_context(
        timezone_id="America/New_York", reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url("/logs/"))
        sent = []
        page.on(
            "request",
            lambda r: sent.append(r.url) if "range=custom" in r.url else None,
        )
        start, end = page.locator("#lf-from"), page.locator("#lf-to")
        page.locator("#lf-range").select_option("custom")
        start.fill("2026-03-08T02:30")
        end.fill("2026-03-08T04:00")
        page.locator("#lf-apply").click()
        expect(page.locator("#lf-from-error")).to_have_text(SKIPPED)
        expect(start).to_have_attribute("aria-invalid", "true")
        expect(start).to_be_focused()
        expect(page.locator("#lf-status")).to_have_text(REFUSED)
        expect(end).not_to_have_attribute("aria-invalid", "true")
        assert sent == []
        start.fill("2026-11-01T01:30")
        expect(start).not_to_have_attribute("aria-invalid", "true")
        expect(page.locator("#lf-from-error")).to_have_text("")
        end.fill("2026-11-01T01:45")
        with page.expect_request(lambda r: "range=custom" in r.url) as request:
            page.locator("#lf-apply").click()
        asked = parse_qs(urlparse(request.value.url).query)
        assert asked["from"] == ["2026-11-01T01:30-04:00"]
        assert asked["to"] == ["2026-11-01T01:45-04:00"]
        expect(page.locator("#lf-status")).to_have_text(
            "No records match these filters."
        )
        address = parse_qs(urlparse(page.url).query)
        assert address["from"] == ["2026-11-01T05:30:00Z"]
    finally:
        context.close()


# Views whose custom range a reapply must send exactly as it came: an end
# with seconds (the field shows minutes), and the second 01:30:45 of New
# York's fall-back hour (EST), which the field shows as the same wall time
# as the first.
KEPT = {
    "seconds": ("2026-01-15T18:00:30Z", "2026-01-15T13:00"),
    "fall-back": ("2026-11-01T06:30:45Z", "2026-11-01T01:30"),
}


@pytest.mark.parametrize("case", list(KEPT))
def test_reapplying_a_view_sends_its_range_unchanged(browser_engine, app, case):
    """UI-R-018: the custom range's ends the page came with are sent as
    they came while their fields are not edited; the earlier-instant rule
    and the skipped-time refusal are for typed times only."""
    start, shown = KEPT[case]
    end = "2026-11-01T07:10:00Z" if case == "fall-back" else "2026-01-15T20:00:00Z"
    context = browser_engine.new_context(
        timezone_id="America/New_York", reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(f"/logs/?range=custom&from={start}&to={end}"))
        expect(page.locator("#lf-from")).to_have_value(shown)
        with page.expect_request(lambda r: "range=custom" in r.url) as request:
            page.locator("#lf-apply").click()
        asked = parse_qs(urlparse(request.value.url).query)
        assert asked["from"] == [start] and asked["to"] == [end]
        expect(page.locator("#lf-status")).to_have_text(
            "No records match these filters."
        )
        address = parse_qs(urlparse(page.url).query)
        assert address["from"] == [start] and address["to"] == [end]
    finally:
        context.close()


def test_an_edited_end_follows_the_typed_time_rules(browser_engine, app):
    """UI-R-018: once an end the page came with is edited, typing its wall
    time back sends the typed time (the earlier fall-back instant), not
    the second one the page came with."""
    context = browser_engine.new_context(
        timezone_id="America/New_York", reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        came = "/logs/?range=custom&from=2026-11-01T06:30:45Z&to=2026-11-01T07:10:00Z"
        visit(page, app.url(came))
        start = page.locator("#lf-from")
        expect(start).to_have_value("2026-11-01T01:30")
        more_filters(page)
        start.fill("2026-11-01T01:31")
        start.fill("2026-11-01T01:30")
        with page.expect_request(lambda r: "range=custom" in r.url) as request:
            page.locator("#lf-apply").click()
        asked = parse_qs(urlparse(request.value.url).query)
        assert asked["from"] == ["2026-11-01T01:30-04:00"]
    finally:
        context.close()


def test_a_restored_page_keeps_the_times_typed(browser_engine, app):
    """UI-R-013: a page shown again from the back/forward cache re-checks
    availability but keeps the times as typed: a refused skipped time
    stays on screen and stays refused, never quietly replaced."""
    context = browser_engine.new_context(
        timezone_id="America/New_York", reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url("/logs/"))
        sent = []
        page.on(
            "request",
            lambda r: sent.append(r.url) if "range=custom" in r.url else None,
        )
        start = page.locator("#lf-from")
        page.locator("#lf-range").select_option("custom")
        start.fill("2026-03-08T02:30")
        page.locator("#lf-to").fill("2026-03-08T04:00")
        page.locator("#lf-apply").click()
        expect(page.locator("#lf-from-error")).to_have_text(SKIPPED)
        restored = "new PageTransitionEvent('pageshow', {persisted: true})"
        page.evaluate(f"window.dispatchEvent({restored})")
        expect(start).to_have_value("2026-03-08T02:30")
        page.locator("#lf-apply").click()
        expect(page.locator("#lf-from-error")).to_have_text(SKIPPED)
        assert sent == []
    finally:
        context.close()


def test_clear_filters_follows_the_fields(page, app):
    """UI-R-013, as in the prototype: Clear filters is unavailable, with its
    reason, only while every field and the results shown are at the
    defaults, checked again as the fields are edited."""
    visit(page, app.url("/logs/"))
    clear, reason = page.locator("#lf-clear"), page.locator("#lf-clear-reason")
    expect(clear).to_have_attribute("aria-disabled", "true")
    page.locator("#lf-q").fill("lectors")
    expect(clear).not_to_have_attribute("aria-disabled", "true")
    expect(reason).to_have_text("")
    page.locator("#lf-q").fill("")
    expect(clear).to_have_attribute("aria-disabled", "true")
    expect(reason).to_have_text("Filters are at their defaults.")
    page.locator("#lf-level").select_option("error")
    expect(clear).not_to_have_attribute("aria-disabled", "true")
    page.locator("#lf-level").select_option("info")
    expect(clear).to_have_attribute("aria-disabled", "true")
    # Fields back at the defaults over results that are not: Clear still
    # has something to do.
    visit(page, app.url("/logs/?level=warning"))
    expect(clear).not_to_have_attribute("aria-disabled", "true")
    page.locator("#lf-level").select_option("info")
    expect(clear).not_to_have_attribute("aria-disabled", "true")
    expect(reason).to_have_text("")


def test_clear_filters_reason_is_sync_js_s(page, app):
    """Clear's reason is sync.js's prerequisite, drawn by its renderer on
    Clear's description (Sync UI spec, "Status lines"), and its own
    request's working words go on the filters' line, as Apply's do."""
    visit(page, app.url("/logs/?level=warning"))
    clear, reason = page.locator("#lf-clear"), page.locator("#lf-clear-reason")
    page.locator("#lf-level").select_option("info")
    expect(clear).not_to_have_attribute("aria-disabled", "true")
    held = held_routes(page, re.compile(r"/logs/(\?.*)?$"))
    clear.click()
    wait_until_held(page, held)
    expect(page.locator("#lf-status")).not_to_have_text("")
    expect(reason).to_have_text("")
    held[0].continue_()
    expect(clear).to_have_attribute("data-unavailable", "prerequisite")
    expect(clear).to_have_attribute("aria-disabled", "true")
    expect(reason).to_have_text("Filters are at their defaults.")
    drawn = page.evaluate(
        "window.ParishKitSync.lineText(document.getElementById('lf-clear-reason')).text"
    )
    assert drawn == "Filters are at their defaults."
    page.locator("#lf-q").fill("x")
    expect(clear).not_to_have_attribute("data-unavailable", "prerequisite")
    expect(reason).to_have_text("")


def test_a_refused_apply_moves_no_filter_or_button(page, app):
    """UI-R-011: the error summary sits under the bar's line, so neither a
    refused Apply nor the good retry that takes the summary away moves the
    buttons or any filter; Search's message is on that line (UI-R-015)."""
    log("lectors added")
    visit(page, app.url("/logs/"))
    apply, status = page.locator("#lf-apply"), page.locator("#lf-status")
    apply.click()
    expect(status).to_have_text("Showing 1–1 of 1 record.")
    boxes = {
        name: page.locator(name).bounding_box()
        for name in ("#lf-apply", "#lf-clear", "#lf-range", "#lf-q")
    }
    page.locator("#lf-q").fill('"lectors')
    apply.click()
    expect(page.locator(".error-summary")).to_be_focused()
    expect(page.locator("#lf-q-error")).to_have_text(search.UNBALANCED)
    assert {name: page.locator(name).bounding_box() for name in boxes} == boxes
    page.locator("#lf-q").fill("lectors")
    apply.click()
    expect(page.locator(".error-summary")).to_have_count(0)
    expect(status).to_have_text("Showing 1–1 of 1 record.")
    assert {name: page.locator(name).bounding_box() for name in boxes} == boxes


def test_a_search_syntax_message_shows_beside_the_search_box(page, app):
    """UI-R-015: a refused Apply marks the search field, puts the message
    on the bar's line, which says nothing else then, and focuses the
    summary; the results stay those of the last filters that worked, and
    editing the field clears its mark."""
    log("lectors added")
    visit(page, app.url("/logs/"))
    search_box = page.locator("#lf-q")
    search_box.fill('"lectors')
    page.locator("#lf-apply").click()
    expect(page.locator("#lf-q-error")).to_have_text(search.UNBALANCED)
    expect(search_box).to_have_attribute("aria-invalid", "true")
    expect(page.locator(".error-summary")).to_be_focused()
    expect(page.locator(".error-summary")).to_contain_text(
        "The filters weren't applied"
    )
    expect(page.locator("#lf-status")).to_have_text("")
    assert messages(page) == ["lectors added"]
    assert page.url == app.url("/logs/?range=24h&level=info")
    search_box.fill("lectors")
    expect(search_box).not_to_have_attribute("aria-invalid", "true")
    expect(page.locator("#lf-q-error")).to_have_text("")


def test_step_lists_the_steps_of_the_run_that_was_applied(page, app, planned):
    """Another run typed empties it, until that run is applied."""
    run = ended((DOWNLOAD, "succeeded", 5, {}), (GROUPS, "succeeded", 5, {}))
    second = str(run.steps.get(position=2).pk)
    visit(page, app.url("/logs/"))
    step, help_line = page.locator("#lf-step"), page.locator("#lf-step-help")
    expect(help_line).to_have_text("Enter a run first.")
    more_filters(page)
    page.locator("#lf-run").fill(str(run.pk))
    expect(help_line).to_have_text("Apply the run first.")
    expect(step.locator("option")).to_have_text(["Any step"])
    page.locator("#lf-apply").click()
    expect(help_line).to_have_text(f"The steps of run {run.pk}.")
    step.select_option(label="Google Groups sync")
    page.locator("#lf-apply").click()
    expect(page).to_have_url(re.compile(rf"run={run.pk}&step={second}"))
    expect(step).to_have_value(second)
    page.locator("#lf-run").fill("")
    expect(step).to_have_value("")
    expect(step.locator("option")).to_have_text(["Any step"])
    expect(help_line).to_have_text("Enter a run first.")


# ---- Results -----------------------------------------------------------------


def test_a_rows_fields_expand_in_place(page, app):
    """The disclosure shows the row's fields as a list, and hides them."""
    record = log("with fields", fields={"group": "lectors@example.org"})
    visit(page, app.url("/logs/"))
    toggle = page.get_by_role("button", name=f"Show fields of record {record.id}")
    detail = page.locator(f"#lr-{record.id}-d")
    expect(detail).to_be_hidden()
    toggle.click()
    expect(detail).to_be_visible()
    expect(detail).to_contain_text("lectors@example.org")
    toggle = page.get_by_role("button", name=f"Hide fields of record {record.id}")
    expect(toggle).to_have_attribute("aria-expanded", "true")
    toggle.click()
    expect(detail).to_be_hidden()


def test_the_pager_and_rows_per_page(page, app):
    """Rows per page applies in place and keeps focus; Next and Previous
    follow the keyset cursors, which the address keeps."""
    counts = page.locator("[data-count-line]")
    for n in range(30):
        log(f"r{n}")
    visit(page, app.url("/logs/"))
    page.evaluate(MARK)
    page.locator("#logs-size").select_option("25")
    expect(page.locator("[data-count-line]")).to_have_text("Showing 1–25 of 30 records")
    expect(page.locator("#logs-size")).to_be_focused()
    expect(page.locator("#logs-prev")).to_have_attribute("aria-disabled", "true")
    page.locator("#logs-next").click()
    expect(counts).to_have_text("Showing 26–30 of 30 records")
    expect(page.locator("#logs-page-status")).to_have_text(
        "Showing 26–30 of 30 records."
    )
    expect(page.locator("#logs-next")).to_be_focused()
    assert "before=" in page.url and "size=25" in page.url
    expect(page.locator("#logs-newer")).to_have_attribute("aria-disabled", "true")
    page.reload()
    expect(counts).to_have_text("Showing 26–30 of 30 records")
    page.locator("#logs-prev").click()
    expect(page.locator("[data-count-line]")).to_have_text("Showing 1–25 of 30 records")
    assert "before=" not in page.url
    assert page.evaluate(MARKED) is None  # the reload above


def test_newer_records_adds_rows_at_the_top(page, app):
    """Newer records reads the records after the newest shown and adds
    them at the top in place, with the counts; then says none are new."""
    log("first")
    visit(page, app.url("/logs/"))
    page.evaluate(MARK)
    log("second")
    log("third")
    newer = page.locator("#logs-newer")
    newer.click()
    expect(page.locator("#logs-newer-status")).to_have_text(
        "2 newer records added at the top."
    )
    assert messages(page) == ["third", "second", "first"]
    expect(page.locator("[data-count-line]")).to_have_text("Showing 1–3 of 3 records")
    expect(page.locator(".logs-summary")).to_have_text(
        "3 records in the last 24 hours showing 1–3"
    )
    expect(newer).to_be_focused()
    newer.click()
    expect(page.locator("#logs-newer-status")).to_have_text("No newer records.")
    assert page.evaluate(MARKED) == "kept"


@pytest.mark.parametrize("failure", ["refused", "no-answer"])
def test_show_the_first_page_stays_to_retry_after_a_failure(
    page, app, monkeypatch, failure
):
    """UI-R-010: Show the first page sits beside Newer records' live line,
    not in it, so the line's working words don't take it away. A refused
    or unanswered request leaves it there, focused, with the reason on the
    line; pressed again, the first page comes in and focus goes back to
    Newer records."""
    from parishkit.sync.logbook import query

    log("first")
    visit(page, app.url("/logs/"))
    monkeypatch.setattr(query, "TAIL_LIMIT", 2)
    for n in range(3):
        log(f"later {n}")
    page.locator("#logs-newer").click()
    line = page.locator("#logs-newer-status")
    expect(line).to_contain_text("There are too many newer records to add here.")
    first = page.locator("#logs-first")

    def refuse(route):
        """The first page's answer: a refusal, or none at all."""
        if failure == "no-answer":
            route.abort()
        else:
            route.fulfill(
                status=400,
                content_type="application/json",
                body=json.dumps({"error": "bad_filters", "message": "Choose a level."}),
            )

    pattern = re.compile(r"/logs/\?(?!.*after=)")
    page.route(pattern, refuse)
    first.focus()
    first.press("Enter")
    expect(line).to_contain_text(
        "Choose a level." if failure == "refused" else "didn't answer"
    )
    expect(first).to_be_focused()
    expect(first).not_to_have_attribute("aria-disabled", "true")
    page.unroute(pattern)
    first.press("Enter")
    expect(page.locator("[data-count-line]")).to_have_text("Showing 1–4 of 4 records")
    expect(page.locator("#logs-first")).to_have_count(0)
    expect(page.locator("#logs-newer")).to_be_focused()


# ---- One viewer request at a time ---------------------------------------------

# Submits a viewer form as Enter or Rows per page would, past any inert
# button: sync.js must still refuse it while another viewer request is out.
SUBMIT = "id => document.getElementById(id).requestSubmit()"
HELD = ("#lf-apply", "#lf-clear", "#logs-size", "#logs-newer", "#logs-export-csv")


def test_a_page_request_out_holds_every_other_viewer_control(page, app):
    """UI-R-010, UI-R-013: while Next's answer is out (held back here), no
    other viewer request starts, from a button, Enter in a field or Rows
    per page, so no older answer can land after a newer one and undo it.
    When Next answers, the viewer and the address are its page, and the
    controls are back."""
    for n in range(30):
        log(f"r{n}")
    visit(page, app.url("/logs/?size=25"))
    sent = []
    page.on("request", lambda r: sent.append(r.url) if "/logs/?" in r.url else None)
    held = held_routes(page, lambda url: "before=" in url)
    page.locator("#logs-next").click()
    wait_until_held(page, held)
    for name in HELD:
        assert page.locator(name).evaluate("el => el.inert"), name
    page.evaluate(SUBMIT, "lf-form")
    page.evaluate(SUBMIT, "lf-clear-form")
    page.evaluate(SUBMIT, "logs-size-form")
    page.locator("#lf-q").press("Enter")
    page.wait_for_timeout(300)
    assert len(sent) == 1, sent
    held[0].continue_()
    expect(page.locator("[data-count-line]")).to_have_text(
        "Showing 26–30 of 30 records"
    )
    assert "before=" in page.url and "size=25" in page.url
    for name in (*HELD[:3], HELD[4]):  # Newer records is for the first page
        assert not page.locator(name).evaluate("el => el.inert"), name


@pytest.mark.parametrize("read", ["newer", "export"])
def test_a_read_out_holds_the_viewer(page, app, read):
    """Newer records and the export's check hold the viewer too: no swap
    can replace the rows a newer answer is added to, nor change the
    filters under an export. Each lets go when answered."""
    log("first")
    visit(page, app.url("/logs/"))
    log("second")
    sent = []
    page.on("request", lambda r: sent.append(r.url) if "/logs/?" in r.url else None)
    key = "after=" if read == "newer" else "check=1"
    held = held_routes(page, lambda url: key in url)
    page.locator("#logs-newer" if read == "newer" else "#logs-export-csv").click()
    wait_until_held(page, held)
    assert page.locator("#lf-apply").evaluate("el => el.inert")
    assert page.locator("#logs-export-jsonl").evaluate("el => el.inert")
    page.evaluate(SUBMIT, "lf-form")
    page.locator("#lf-q").press("Enter")
    page.wait_for_timeout(300)
    assert [url for url in sent if "after=" not in url] == []
    if read == "newer":
        held[0].continue_()
        expect(page.locator("#logs-newer-status")).to_have_text(
            "1 newer record added at the top."
        )
        assert messages(page) == ["second", "first"]
    else:
        with page.expect_download():
            held[0].continue_()
        expect(page.locator("#logs-export-status")).to_contain_text("Export ready")
    for name in ("#lf-apply", "#logs-export-csv", "#logs-export-jsonl"):
        assert not page.locator(name).evaluate("el => el.inert"), name


# The focused element, named: its id, else its tag.
FOCUSED = "() => document.activeElement.id || document.activeElement.tagName"
# Resolves after the tasks already queued (sync.js's focus rule) ran.
AFTER_A_TASK = "() => new Promise((done) => setTimeout(() => setTimeout(done)))"


def rows_per_page_held(page, app):
    """Rows per page changed with the keyboard's focus on it: its read is
    out (held back) and the viewer's hold (logs.js, through sync.js's
    hold) has made it inert, so the hold took focus. Returns once the
    browser has dropped focus to the body; the held read is
    ``page.held[0]``."""
    for n in range(30):
        log(f"r{n}")
    visit(page, app.url("/logs/?size=25"))
    held = page.held = held_routes(page, lambda url: "size=50" in url)
    size = page.locator("#logs-size")
    size.focus()
    size.select_option("50")
    wait_until_held(page, held)
    expect(size).to_have_attribute("inert", "")
    expect(page.locator("body")).to_be_focused()
    return size


def lose_the_read(page):
    """Back and Forward (a synthetic pageshow): the read ends lost, and a
    task later sync.js has applied its focus rule to every hold out."""
    page.evaluate(PAGESHOW)
    expect(page.get_by_text(LOST).first).to_be_visible()
    page.evaluate(AFTER_A_TASK)


def test_focus_the_viewers_hold_took_goes_back(page, app):
    """Focus the viewer's hold took from Rows per page goes back to it, by
    its key, when the read is lost to the back/forward cache: sync.js's
    rule for every hold, logs.js giving none back itself (review r9 M1
    b)."""
    size = rows_per_page_held(page, app)
    lose_the_read(page)
    expect(size).to_be_focused()


def test_focus_moved_after_the_viewers_hold_stays(page, app):
    """Rows per page, then a press elsewhere (the sidebar's empty space,
    leaving focus on the body), then Back and Forward: focus stays where
    the person left it, never back on Rows per page (review r9 M1 a)."""
    rows_per_page_held(page, app)
    side = page.locator("aside.sidebar")
    side.click(position={"x": 4, "y": side.bounding_box()["height"] - 4})
    lose_the_read(page)
    assert page.evaluate(FOCUSED) == "BODY"
    assert not page.locator("#logs-size").evaluate("el => el.inert")


@pytest.mark.parametrize("end", ["lost", "refused"])
def test_a_rows_per_page_read_that_never_swapped_asks_for_no_focus(page, app, end):
    """Rows per page's read ends without replacing the viewer (lost to the
    back/forward cache, or refused): it asks for no focus any more. The
    person leaves focus on the body; a later read of the viewer that
    leaves focus there too (sent by a script, with no control) keeps it
    there, never sending it to Rows per page (review r10 verification
    LOW 4)."""
    size = rows_per_page_held(page, app)
    if end == "lost":
        lose_the_read(page)
    else:
        page.held[0].fulfill(
            status=400,
            content_type="application/json",
            body=json.dumps({"error": "bad_filters", "message": "Choose a level."}),
        )
        expect(page.get_by_text("Choose a level.").first).to_be_visible()
        expect(size).not_to_have_attribute("inert", "")
    # Rows per page now shows 50: the next read may carry it, unheld.
    page.unroute_all(behavior="ignoreErrors")
    side = page.locator("aside.sidebar")
    side.click(position={"x": 4, "y": side.bounding_box()["height"] - 4})
    assert page.evaluate(FOCUSED) == "BODY"
    page.evaluate(
        "() => { document.getElementById('lf-form').dataset.pkOld = '';"
        " document.getElementById('lf-form').requestSubmit(); }"
    )
    expect(page.locator("#lf-form[data-pk-old]")).to_have_count(0)
    expect(page.locator("#lf-form")).to_have_count(1)
    page.evaluate(AFTER_A_TASK)
    assert page.evaluate(FOCUSED) == "BODY"


# ---- Exports -----------------------------------------------------------------


def test_an_export_downloads_with_its_ready_message(page, app):
    """The check, then the browser's own download; the ready message names
    the file and its count."""
    log("one")
    log("two")
    visit(page, app.url("/logs/"))
    with page.expect_download() as download:
        page.locator("#logs-export-csv").click()
    name = download.value.suggested_filename
    assert re.fullmatch(r"sync-logs-\d{4}-\d\d-\d\d\.csv", name)
    expect(page.locator("#logs-export-status")).to_have_text(
        f"Export ready: {name}, 2 records. Recorded in Audit."
    )
    with page.expect_download() as download:
        page.locator("#logs-export-jsonl").click()
    assert download.value.suggested_filename.endswith(".jsonl")
    lines = download.value.path().read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["message"] for line in lines] == ["two", "one"]


def test_an_export_in_an_unknown_time_zone_says_so(page, app):
    """The file comes, and its line says that its date is in UTC (#4512)."""
    log("one")
    CoreSettings.load()
    CoreSettings.objects.update(timezone="America/Nowhere")
    visit(page, app.url("/logs/"))
    with page.expect_download():
        page.locator("#logs-export-csv").click()
    expect(page.locator("#logs-export-status")).to_contain_text(
        "Recorded in Audit. The file's date is in UTC, as Sync "
        "doesn't know the saved time zone. Choose the time zone again in Settings."
    )


def test_an_export_that_fails_says_why(page, app):
    """A refused check shows its message; no answer says Sync stopped
    responding. Either way the buttons are available again."""
    visit(page, app.url("/logs/"))
    page.route(
        "**/logs/export.csv?*check=1*",
        lambda route: route.fulfill(
            status=400,
            content_type="application/json",
            body=json.dumps({"error": "bad_filters", "message": "Choose a level."}),
        ),
    )
    button = page.locator("#logs-export-csv")
    button.click()
    expect(page.locator("#logs-export-status")).to_have_text(
        "Export failed: Choose a level."
    )
    expect(button).not_to_have_attribute("aria-disabled", "true")
    page.unroute("**/logs/export.csv?*check=1*")
    page.route("**/logs/export.jsonl?*check=1*", lambda route: route.abort())
    page.locator("#logs-export-jsonl").click()
    expect(page.locator("#logs-export-status")).to_have_text(
        "Export failed: Sync stopped responding while preparing the file. Try again."
    )
    expect(page.locator("#logs-export-csv")).not_to_have_attribute(
        "aria-disabled", "true"
    )


# ---- Settings' Logs section --------------------------------------------------


def test_the_settings_logs_section_saves_and_refuses_in_place(page, app):
    """UI-R-010, UI-R-015: a refused value is marked at its field in place;
    a good one saves, with the outcome on Save's line."""
    visit(page, app.url("/settings/logs/"))
    page.evaluate(MARK)
    cap = page.locator("#s-log-cap")
    cap.fill("50")
    page.locator("#logs-save").click()
    expect(page.locator("#s-log-cap-error")).to_contain_text("at least 100")
    expect(cap).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#logs-region .error-summary")).to_be_focused()
    cap.fill("2048")
    expect(cap).not_to_have_attribute("aria-invalid", "true")
    page.locator("#logs-save").click()
    expect(page.locator("#logs-status")).to_contain_text("Saved. Retention uses")
    expect(page.locator("#logs-save")).to_be_focused()
    assert page.evaluate(MARKED) == "kept"
    assert CoreSettings.load().log_size_cap_bytes == 2048 * 1024 * 1024


# ---- axe and table fit (UI-A-002, UI-R-030) ----------------------------------


def expand_first_row(page):
    """A row's fields, open."""
    page.locator("[data-logs-toggle]").first.click()
    expect(page.locator("tr.logs-detail").first).to_be_visible()


def refuse_search(page):
    """A refused Apply: the search field marked and the summary shown."""
    page.locator("#lf-q").fill('"open')
    page.locator("#lf-apply").click()
    expect(page.locator(".error-summary")).to_be_visible()


def export_ready(page):
    """An export's ready message."""
    with page.expect_download():
        page.locator("#logs-export-csv").click()
    expect(page.locator("#logs-export-status")).to_contain_text("Export ready")


def custom_range(page):
    """The custom range chosen: From and To available."""
    page.locator("#lf-range").select_option("custom")
    expect(page.locator("#lf-from")).not_to_have_attribute("aria-disabled", "true")


def search_help(page):
    """Search's help open, over the page."""
    page.locator("#lf-q-tip").click()
    expect(page.locator("#lf-q-help")).to_be_visible()


def more_refused(page):
    """A refused Apply with an error in More filters, which it opened."""
    more_filters(page)
    page.locator("#lf-run").fill("abc")
    page.locator("#lf-more-toggle").click()
    page.locator("#lf-apply").click()
    expect(page.locator("#lf-run-error")).to_be_visible()


def refuse_settings(page):
    """Settings' Logs section with a refused value."""
    page.locator("#s-log-age").fill("0")
    page.locator("#logs-save").click()
    expect(page.locator("#logs-region .error-summary")).to_be_visible()


# (name, path, action)
STATES = {
    "logs": ("/logs/", None),
    "logs-expanded": ("/logs/", expand_first_row),
    "logs-refused": ("/logs/", refuse_search),
    "logs-custom": ("/logs/", custom_range),
    "logs-export-ready": ("/logs/", export_ready),
    "logs-empty": ("/logs/?level=error", None),
    "logs-filtered": ("/logs/?run=42&module=core", more_filters),
    "logs-more-refused": ("/logs/", more_refused),
    "logs-help": ("/logs/", search_help),
    "audit": ("/audit/", expand_first_row),
    "audit-more": ("/audit/", more_filters),
    "settings-logs-refused": ("/settings/logs/", refuse_settings),
}


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", list(STATES))
def test_logs_states_have_no_axe_violations(
    browser_engine, app, axe_source, state, width, scheme
):
    """Each state, at each width, in each scheme, with no sideways page
    scroll (the table scrolls inside its own frame)."""
    from parishkit.sync import audit

    log(
        "lectors@example.org: added 5, removed 1 " * 3,
        fields={"group": "lectors@example.org", "counts": {"added": 5}},
    )
    log("Rate limited by Google; retrying", level=30)
    audit.record(
        "credential.revealed",
        actor="admin@example.org",
        target="parishsoft.api_key",
        details={"fingerprint": "SHA256:3f9a"},
    )
    path, action = STATES[state]
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
        accept_downloads=True,
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(path))
        if action:
            action(page)
        assert no_sideways_scroll(page)
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()


def test_from_and_to_are_unavailable_through_sync_js(page, app):
    """From and To apply to a custom range only: each is unavailable with
    sync.js's prerequisite reason (read-only, still focusable), said on its
    help line, which sync.js draws: the help's own hint (UI-R-013)."""
    visit(page, app.url("/logs/"))
    start = page.locator("#lf-from")
    for field in (start, page.locator("#lf-to")):
        expect(field).to_have_attribute("data-unavailable", "prerequisite")
        expect(field).to_have_attribute("aria-disabled", "true")
        expect(field).to_have_js_property("readOnly", True)
    expect(page.locator("#lf-from-help")).to_have_text("For a custom range.")
    page.locator("[data-range]").select_option("custom")
    expect(start).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#lf-from-help")).to_have_text("For a custom range.")


@pytest.mark.parametrize("run", ["", "%20%20", "7"])
def test_steps_help_stays_as_it_was_served(page, app, run):
    """A run of only spaces is none, as logs.js trims it, so the words never
    change as the page loads (review r8, logs LOW)."""
    url = app.url("/logs/" + (f"?run={run}" if run else ""))
    html = page.context.request.get(url).text()
    served = re.search(r'id="lf-step-help">([^<]*)<', html)[1]
    visit(page, url)
    expect(page.locator("#lf-step-help")).to_have_text(served)
    missing = "Sync has no such run any more."
    assert served == (missing if run.isdigit() else "Enter a run first.")


def test_apply_out_when_the_page_comes_back_says_so_once(page, app):
    """Apply filters reads in place, so its request can be out when the
    page comes back: after every pageshow listener (sync.js's ends it;
    logs.js's checks From, To, Step and Clear again) its line says it
    didn't finish, once, focus stays on Apply and nothing moves; the
    fields' and Clear's reasons are as their values say."""
    log("an info")
    visit(page, app.url("/logs/"))
    more_filters(page)
    held = []
    page.route(
        "**/logs/**",
        lambda route: (
            held.append(route)
            if route.request.headers.get("x-parishkit-region")
            else route.continue_()
        ),
    )
    page.locator("#lf-level").select_option("warning")
    still = ["#lf-apply", "#lf-clear", "#lf-from", "#lf-step"]
    before = where(page, still)
    page.locator("#lf-apply").click()
    wait_until_held(page, held)
    back_from_cache(page, "#lf-status", still, before)
    expect(page.locator("#lf-apply")).to_be_focused()
    expect(page.locator("#lf-step-help")).to_have_text("Enter a run first.")
    expect(page.locator("#lf-clear")).not_to_have_attribute("aria-disabled", "true")
