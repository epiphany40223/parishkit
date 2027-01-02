"""The Logs and Audit pages laid out results first (#2517), in a browser:
what stands above the results, More filters, Search's help, and the exports
in the heading. What the pages do besides is in ``test_logs_browser``.

Sync UI spec, "Logs and Audit". Rules cited: UI-R-005 (the toggletip),
UI-R-010 (in place), UI-R-011 (nothing moves), UI-R-013 (unavailable with a
reason), UI-R-015 (field errors), UI-A-001 (text at 200%).
"""

import re
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import expect

from parishkit.sync import audit
from parishkit.sync.core.models import MIB, CoreSettings

from .conftest import ENGINES, visit, where
from .test_logs_browser import (
    REFUSED,
    SKIPPED,
    held_routes,
    log,
    messages,
    more_filters,
    no_sideways_scroll,
    wait_until_held,
)

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)

BAR = ["#lf-q", "#lf-q-tip", "#lf-range", "#lf-level"]
BUTTONS = ["#lf-apply", "#lf-clear", "#lf-more-toggle"]
EXPORTS = ["#logs-export-csv", "#logs-export-jsonl"]
RESULTS = [".logs-summary", "#logs-newer", ".logs-table", ".table-footer"]
UNFINISHED = "Finish the date and time, or clear it for no limit."


@pytest.fixture
def sized(browser_engine, app):
    """Pages in windows of a size, signed in; each closed at the end."""
    contexts = []

    def page(width, height=900, **more):
        context = browser_engine.new_context(
            viewport={"width": width, "height": height},
            reduced_motion="reduce",
            **more,
        )
        contexts.append(context)
        app.sign_in(context)
        return context.new_page()

    yield page
    for context in contexts:
        context.close()


def pill(page) -> str:
    """What More filters' count shows."""
    return page.locator("[data-more-count]").text_content()


# ---- Results first -------------------------------------------------------------


@pytest.mark.parametrize("size", [(1280, 800), (360, 740)], ids=["laptop", "phone"])
@pytest.mark.parametrize("path", ["/logs/", "/audit/"])
def test_the_first_row_shows_without_scrolling(sized, app, path, size):
    """Also with the longest words for how long records are kept."""
    settings = CoreSettings.load()
    settings.log_max_age_days = settings.audit_max_age_days = 1234
    settings.log_size_cap_bytes = 2345 * MIB
    settings.save()
    for n in range(60):
        log(f"lectors@example.org: added {n}")
        audit.record("credential.revealed", actor="admin@example.org", target="a.b")
    page = sized(*size)
    visit(page, app.url(path))
    expect(page.locator(".data-line")).to_contain_text("Kept 1,234 days")
    row = page.locator(".logs-table tbody tr").first.bounding_box()
    assert page.evaluate("window.scrollY") == 0
    assert row["y"] + row["height"] <= size[1]
    assert no_sideways_scroll(page)


# ---- More filters --------------------------------------------------------------


def test_more_filters_opens_and_stays_as_it_was_left(page, app):
    """The band opens under its button, which then leads into it;
    an answer leaves it open, or closed."""
    log("an info")
    visit(page, app.url("/logs/"))
    button, band = page.locator("#lf-more-toggle"), page.locator("#lf-more")
    expect(band).to_be_hidden()
    button.press("Enter")
    expect(band).to_be_visible()
    expect(button).to_have_attribute("aria-expanded", "true")
    expect(button).to_be_focused()
    page.keyboard.press("Tab")
    # Firefox passes a read-only date by.
    firefox = page.context.browser.browser_type.name == "firefox"
    expect(page.locator("#lf-module" if firefox else "#lf-from")).to_be_focused()
    page.locator("#lf-module").select_option("core")
    page.locator("#lf-apply").click()
    expect(page.locator(".logs-summary")).to_contain_text("from Sync itself")
    expect(band).to_be_visible()
    expect(button).to_have_attribute("aria-expanded", "true")
    button.click()
    expect(band).to_be_hidden()
    page.locator("#lf-apply").click()
    expect(page.locator("#lf-status")).to_contain_text("Showing")
    expect(band).to_be_hidden()
    expect(button).to_have_attribute("aria-expanded", "false")


def test_more_filters_counts_what_is_set_in_it(page, app):
    """As it is typed, in the button's name too: a closed band never hides
    that it narrows the results."""
    visit(page, app.url("/logs/?run=42&module=core"))
    expect(page.locator("#lf-more")).to_be_hidden()
    named = page.get_by_role("button", name="More filters (2 set)", exact=True)
    expect(named).to_have_count(1)
    more_filters(page)
    page.locator("#lf-run").fill(" ")
    assert pill(page) == "1"
    page.locator("#lf-range").select_option("custom")
    assert pill(page) == "2"
    page.locator("#lf-range").select_option("7d")
    page.locator("#lf-module").select_option("")
    assert pill(page) == ""
    named = page.get_by_role("button", name="More filters", exact=True)
    expect(named).to_have_count(1)


def test_custom_range_opens_more_filters(page, app):
    """From and To are there; the page as it loads leaves it closed."""
    visit(page, app.url("/logs/"))
    page.locator("#lf-range").select_option("7d")
    expect(page.locator("#lf-more")).to_be_hidden()
    page.locator("#lf-range").select_option("custom")
    expect(page.locator("#lf-from")).to_be_visible()
    visit(page, app.url("/logs/?range=custom&from=2026-01-01T00:00Z"))
    expect(page.locator("#lf-more")).to_be_hidden()
    assert pill(page) == "1"


def test_an_error_in_closed_more_filters_opens_it(page, app):
    """UI-R-015: refused by Sync, and where the summary leads, though the band
    was closed again."""
    visit(page, app.url("/logs/"))
    more_filters(page)
    page.locator("#lf-run").fill("abc")
    page.locator("#lf-more-toggle").click()
    page.locator("#lf-apply").click()
    expect(page.locator(".error-summary")).to_be_focused()
    expect(page.locator("#lf-run-error")).to_be_visible()
    expect(page.locator("#lf-more-toggle")).to_have_attribute("aria-expanded", "true")
    page.locator("#lf-more-toggle").click()
    page.get_by_role("link", name=re.compile("^Run: ")).click()
    expect(page.locator("#lf-run")).to_be_visible()
    expect(page.locator("#lf-run")).to_be_focused()


def test_a_skipped_time_in_closed_more_filters_opens_it(sized, app):
    """Refused by the page itself, which has no summary: so the bar's line
    says it, and focus goes to the field."""
    page = sized(1280, timezone_id="America/New_York")
    visit(page, app.url("/logs/"))
    page.locator("#lf-range").select_option("custom")
    page.locator("#lf-from").fill("2026-03-08T02:30")
    page.locator("#lf-more-toggle").click()
    expect(page.locator("#lf-more")).to_be_hidden()
    page.locator("#lf-apply").click()
    expect(page.locator("#lf-from-error")).to_have_text(SKIPPED)
    expect(page.locator("#lf-from-error")).to_be_visible()
    expect(page.locator("#lf-from")).to_be_focused()
    expect(page.locator("#lf-status")).to_have_text(REFUSED)


def test_an_unfinished_date_is_refused_at_its_field(page, app):
    """It is never taken for an end left out."""
    visit(page, app.url("/logs/"))
    sent = []
    page.on("request", lambda r: sent.append(r.url) if "range=custom" in r.url else 0)
    page.locator("#lf-range").select_option("custom")
    start = page.locator("#lf-from")
    start.press("1")
    start.press("2")
    assert start.evaluate("(field) => field.validity.badInput")  # every engine tells
    page.locator("#lf-apply").click()
    expect(page.locator("#lf-from-error")).to_have_text(UNFINISHED)
    expect(start).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#lf-status")).to_have_text(REFUSED)
    assert sent == []
    start.fill("2026-01-02T03:04")
    expect(page.locator("#lf-from-error")).to_have_text("")
    page.locator("#lf-apply").click()
    expect(page.locator(".logs-summary")).to_contain_text("in the custom range")


# What a browser does to a page it loads anew for Back: it puts the fields'
# last values in after the scripts ran, with no event, before pageshow.
REFILL = """addEventListener("load", () => {
  for (const [id, value] of [["lf-range", "custom"], ["lf-level", "error"],
      ["lf-from", "2026-03-01T10:00"], ["lf-module", "core"]]) {
    document.getElementById(id).value = value;
  }
})"""


def test_fields_that_the_browser_filled_in_are_taken_in(page, app):
    """UI-R-013 (#4510): what is available, and the count, follow them."""
    page.add_init_script(REFILL)
    visit(page, app.url("/logs/"))
    expect(page.locator("#lf-clear")).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#lf-from")).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("#lf-from")).to_have_value("2026-03-01T10:00")
    assert pill(page) == "2"


def test_back_to_edited_filters_shows_what_they_hold(page, app):
    """Whatever the browser keeps of them as the person leaves and comes back:
    the page as it was, or new, with or without the edits."""
    visit(page, app.url("/logs/"))
    page.locator("#lf-range").select_option("custom")
    page.locator("#lf-module").select_option("core")
    visit(page, app.url("/audit/"))
    page.go_back()
    expect(page.locator(".page-header h1")).to_have_text("Logs")
    page.wait_for_load_state("load")
    custom = page.locator("#lf-range").input_value() == "custom"
    module = page.locator("#lf-module").input_value() == "core"
    edited = custom or module
    unavailable = page.locator("#lf-clear[aria-disabled='true']")
    expect(unavailable).to_have_count(0 if edited else 1)
    unavailable = page.locator("#lf-from[aria-disabled='true']")
    expect(unavailable).to_have_count(0 if custom else 1)
    assert pill(page) == (str(custom + module) if edited else "")


# ---- Search's help -------------------------------------------------------------


def test_search_help_floats_over_the_page(page, app):
    """UI-R-005, UI-R-011: it moves nothing, is the field's description while
    it is closed too, and closes on Escape, with focus on its button."""
    log("an info")
    visit(page, app.url("/logs/"))
    search, tip = page.locator("#lf-q"), page.locator("#lf-q-tip")
    note = page.locator("#lf-q-help")
    still = BAR + BUTTONS + EXPORTS + RESULTS
    before = where(page, still)
    expect(note).to_be_hidden()
    expect(search).to_have_accessible_description(
        re.compile("^Finds records containing every word")
    )
    search.focus()
    page.keyboard.press("Tab")
    expect(tip).to_be_focused()
    page.keyboard.press("Enter")
    expect(note).to_be_visible()
    expect(note).to_be_in_viewport(ratio=1)
    assert where(page, still) == before
    page.keyboard.press("Escape")
    expect(note).to_be_hidden()
    expect(tip).to_be_focused()


def test_enter_in_search_applies(page, app):
    """Not its help, which is a button too."""
    log("lectors")
    log("ushers")
    visit(page, app.url("/logs/"))
    page.locator("#lf-q").fill("lectors")
    page.locator("#lf-q").press("Enter")
    expect(page.locator("#lf-status")).to_have_text("Showing 1–1 of 1 record.")
    assert messages(page) == ["lectors"]
    expect(page.locator("#lf-q-help")).to_be_hidden()


# ---- Nothing moves (UI-R-011) ----------------------------------------------------


@pytest.mark.parametrize("width", [1280, 360, 320])
def test_nothing_moves_as_filters_are_set_and_applied(sized, app, width):
    """More filters opens under the bar; its count, and Apply's spinner,
    widen no button; what Apply says stands where the reason was."""
    log("lectors")
    page = sized(width)
    visit(page, app.url("/logs/"))
    bar = where(page, BAR + BUTTONS + EXPORTS)
    results = where(page, RESULTS)
    # The three buttons stand on one line, and Clear's reason at the edge.
    assert len({page.locator(name).bounding_box()["y"] for name in BUTTONS}) == 1
    edge = page.locator("#lf-q").locator("xpath=ancestor::form").bounding_box()["x"]
    reason = page.locator("#lf-clear-reason-reason")
    expect(reason).to_have_text("Filters are at their defaults.")
    assert reason.bounding_box()["x"] == pytest.approx(edge, abs=1)
    more_filters(page)
    page.locator("#lf-module").select_option("core")
    assert pill(page) == "1"
    assert where(page, BAR + BUTTONS + EXPORTS) == bar
    page.locator("#lf-more-toggle").click()
    assert where(page, RESULTS) == results
    held = held_routes(page, lambda url: "module=core" in url)
    page.locator("#lf-apply").click()
    wait_until_held(page, held)
    expect(page.locator("#lf-apply .spinner")).to_be_visible()
    assert where(page, BAR + BUTTONS + EXPORTS + RESULTS) == bar + results
    held[0].continue_()
    expect(page.locator("#lf-status")).to_have_text("Showing 1–1 of 1 record.")
    assert where(page, BAR + BUTTONS + EXPORTS) == bar
    if width == 1280:  # on a phone the line about the results may wrap
        top = where(page, [".logs-table"])[0]
        assert top == results[RESULTS.index(".logs-table")]
    assert no_sideways_scroll(page)


@pytest.mark.parametrize("width", [1280, 1000, 700, 360, 320])
def test_an_export_moves_nothing_but_once_under_the_heading(sized, app, width):
    """Neither its spinner, which takes the icon's place, nor its end, whose
    line wraps under the buttons, nor the next one. Where the buttons are under
    the heading (a phone, a tablet, and beside the menu at 1000 px) the line has
    no room until an export is pressed: then all that is below moves down by
    it, and stays there."""
    for n in range(140):
        log(f"lectors {n}")
    page = sized(width, accept_downloads=True)
    visit(page, app.url("/logs/"))
    above = [".page-header h1", ".data-line"] + EXPORTS
    below = BAR + BUTTONS + RESULTS
    before, lower = where(page, above), where(page, below)
    button = page.locator("#logs-export-jsonl").bounding_box()
    search = page.locator("#lf-q").bounding_box()
    assert width == 1280 or search["y"] - button["y"] - button["height"] < 64
    held = held_routes(page, lambda url: "check=1" in url)
    page.locator("#logs-export-jsonl").click()
    wait_until_held(page, held)
    expect(page.locator("#logs-export-jsonl .spinner")).to_be_visible()
    assert where(page, above) == before
    if width == 1280:
        assert where(page, below) == lower
    else:
        pressed = where(page, below)
        down = [now[2] - was[2] for now, was in zip(pressed, lower, strict=True)]
        assert min(down) > 20 and max(down) - min(down) <= 1  # each is rounded
        lower = pressed
    with page.expect_download():
        held[0].continue_()
    expect(page.locator("#logs-export-status")).to_contain_text("Recorded in Audit.")
    assert where(page, above + below) == before + lower
    page.locator("#logs-export-csv").click()
    wait_until_held(page, held, 2)
    assert where(page, above + below) == before + lower
    with page.expect_download():
        held[1].continue_()
    assert no_sideways_scroll(page)


@pytest.mark.parametrize("width", [1280, 1000, 700, 360, 320])
def test_an_export_in_an_unknown_time_zone_moves_nothing(sized, app, width):
    """Its line says more then (#4512), and has the room for it: from the start
    beside the heading, and under it once an export is pressed."""
    for n in range(140):
        log(f"lectors {n}")
    CoreSettings.load()
    CoreSettings.objects.update(timezone="America/Nowhere")
    page = sized(width, accept_downloads=True)
    visit(page, app.url("/logs/"))
    still = [".page-header h1", ".data-line"] + EXPORTS
    below = BAR + BUTTONS + RESULTS
    before, lower = where(page, still), where(page, below)
    held = held_routes(page, lambda url: "check=1" in url)
    page.locator("#logs-export-jsonl").click()
    wait_until_held(page, held)
    assert where(page, still) == before
    pressed = where(page, below)
    assert width < 1280 or pressed == lower
    with page.expect_download():
        held[0].continue_()
    line = page.locator("#logs-export-status")
    expect(line).to_contain_text("Choose the time zone again in Settings.")
    assert where(page, still + below) == before + pressed
    assert no_sideways_scroll(page)


def test_newer_records_moves_no_button(page, app):
    """Its spinner takes the icon's place, and its line has its room."""
    log("first")
    visit(page, app.url("/logs/"))
    log("second")
    still = ["#logs-newer", ".logs-table thead"] + BAR + BUTTONS
    before = where(page, still)
    held = held_routes(page, lambda url: "after=" in url)
    page.locator("#logs-newer").click()
    wait_until_held(page, held)
    expect(page.locator("#logs-newer .spinner")).to_be_visible()
    assert where(page, still) == before
    held[0].continue_()
    expect(page.locator("#logs-newer-status")).to_have_text(
        "1 newer record added at the top."
    )
    assert where(page, still) == before


@pytest.mark.parametrize("width", [1280, 360])
def test_newer_records_fill_an_empty_page(sized, app, width):
    """The line about the results then says so too, and the button stays where
    it was pressed."""
    log("old", level=40, ago=timedelta(days=3))
    page = sized(width)
    visit(page, app.url("/logs/?level=error"))
    line = page.locator(".logs-summary")
    expect(line).to_have_text("No matching records in the last 24 hours")
    still = ["#logs-newer", ".logs-table thead"] + BAR + BUTTONS
    before = where(page, still)
    log("new", level=40)
    page.locator("#logs-newer").click()
    expect(line).to_have_text("1 matching record in the last 24 hours showing 1–1")
    assert messages(page) == ["new"]
    assert where(page, still) == before


def test_the_rows_shown_have_their_own_line_on_a_phone(sized, app):
    """However long what stands before is, so the button under it is in one
    place. On a laptop it is all one line."""
    log("lectors", level=40, module="core")
    for width, one_line in ((1280, True), (360, False)):
        page = sized(width)
        visit(page, app.url("/logs/?level=error"))
        count = page.locator("[data-results-count]").bounding_box()
        rows = page.locator("[data-results-showing]")
        assert (rows.bounding_box()["y"] < count["y"] + 4) is one_line
        dot = "(el) => getComputedStyle(el, '::before').content"
        assert ("·" in rows.evaluate(dot)) is one_line


@pytest.mark.parametrize("path", ["/logs/?run=42", "/audit/"])
def test_large_text_on_a_phone_fits(sized, app, path):
    """UI-A-001: at 320 px and 200% text nothing is cut off at the side."""
    log("lectors")
    page = sized(320)
    visit(page, app.url(path))
    page.evaluate("document.documentElement.style.fontSize = '200%'")
    more_filters(page)
    wide = """() => [...document.querySelectorAll("main *")].filter((el) =>
        !el.closest(".table-wrap") && el.getBoundingClientRect().right > 320.5
      ).map((el) => el.id || el.className || el.tagName)"""
    assert page.evaluate(wide) == []
    assert no_sideways_scroll(page)
    for name in BUTTONS + EXPORTS:
        box = page.locator(name).bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= 320, name


# ---- The exports in the heading --------------------------------------------------


def test_an_export_has_the_filters_of_the_results(page, app):
    """Those applied, in place too; not what is typed and not applied, nor
    which page of the results is shown."""
    for n in range(30):
        log(f"lectors {n}", level=30)
    visit(page, app.url("/logs/?size=25"))
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "check=1" in r.url else 0)

    def exported():
        """The filters that the next export asks with."""
        with page.expect_download():
            page.locator("#logs-export-csv").click()
        expect(page.locator("#logs-export-status")).to_contain_text("Export ready")
        query = parse_qs(urlparse(asked.pop()).query)
        del query["check"]
        return {name: value[0] for name, value in query.items()}

    shown = {"range": "24h", "level": "info", "size": "25"}
    page.locator("#lf-level").select_option("error")
    assert exported() == shown
    page.locator("#lf-level").select_option("warning")
    page.locator("#lf-q").fill("lectors")
    page.locator("#lf-apply").click()
    expect(page.locator("#lf-status")).to_have_text("Showing 1–25 of 30 records.")
    shown |= {"level": "warning", "q": "lectors"}
    assert exported() == shown
    page.locator("#logs-next").click()
    expect(page.locator("#logs-page-status")).to_contain_text("Showing 26–30")
    assert exported() == shown
    page.locator("#lf-q").fill('"open')
    page.locator("#lf-apply").click()
    expect(page.locator(".error-summary")).to_be_visible()
    assert exported() == shown


def test_what_an_export_said_stays_over_an_answer(page, app):
    """Its line isn't the viewer's, which the answer replaces."""
    log("lectors")
    visit(page, app.url("/logs/"))
    with page.expect_download():
        page.locator("#logs-export-csv").click()
    expect(page.locator("#logs-export-status")).to_contain_text("Export ready")
    page.locator("#lf-apply").click()
    expect(page.locator("#lf-status")).to_contain_text("Showing")
    expect(page.locator("#logs-export-status")).to_contain_text("Export ready")
