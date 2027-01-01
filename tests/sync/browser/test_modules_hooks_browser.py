"""The module pages' references, Credentials section and Schedule tab in a
browser, and their states under axe (#2216 phase 4), against modules
shaped like the real ones (``fake_module.planned``).

Sync UI spec, "Collection table" and "Configuration form"; UI-R-011 to
UI-R-013, UI-A-002, UI-A-004.
"""

import pytest
from playwright.sync_api import expect

from parishkit.sync.modules import references, runs, storage

from ..fake_module.planned import PATHS
from ..test_modules_hooks import (
    GROUPS,
    LEADERS,
    MINISTRY,
    PAGE,
    SOURCES,
    called,
    gone,
    rule,
)
from .conftest import ENGINES, STILL, axe_violations, description, visit
from .test_modules_browser import SCHEMES, WIDTHS

pytestmark = pytest.mark.parametrize("browser_engine", ENGINES, indirect=True)


@pytest.fixture(autouse=True)
def planned(settings):
    """Install the planned modules."""
    settings.SYNC_MODULES = PATHS


@pytest.fixture
def rules(monkeypatch):
    """Three rules by id, two of them broken: one by a ministry and by its
    leaders' workgroup, the other by the workgroup alone."""
    gone(monkeypatch, MINISTRY, LEADERS)
    return [
        rule("01a", sources=SOURCES),
        rule("02b", sources=[SOURCES[1]], enabled=True),
        rule("03c"),
    ]


def names(page):
    """The rules the table lists, in order."""
    return page.locator("#ct-rules th.ct-name a").all_inner_texts()


def tops(page):
    """Where on the page the notice, the toolbar's line and the table are,
    once it stopped scrolling; unrounded, to compare within half a pixel,
    as engines round differently."""
    page.evaluate(STILL)
    return page.evaluate(
        """() => ["#ct-broken-rules", "#ct-nav-status-rules", "#ct-frame-rules"]
          .map((each) => window.scrollY +
            document.querySelector(each).getBoundingClientRect().top)"""
    )


def test_show_broken_rules_filters_in_place(page, app, rules):
    """The notice's button sets the Show filter, clears a search, keeps
    the keyboard on what it set, and the address keeps the view."""
    visit(page, app.url(f"{PAGE}?q=03c"))
    assert names(page) == ["Google Group 03c"]
    page.get_by_role("button", name="Show broken rules").click()
    expect(page.locator("#ct-rules th.ct-name a")).to_have_count(2)
    assert names(page) == ["Google Group 01a", "Google Group 02b"]
    expect(page.locator("#ct-show-rules-broken")).to_be_checked()
    expect(page.locator("#ct-show-rules-broken")).to_be_focused()
    expect(page.locator("#ct-search-rules")).to_have_value("")
    expect(page).to_have_url(app.url(f"{PAGE}?status=broken"))


@pytest.mark.parametrize("width", WIDTHS)
def test_deleting_the_last_broken_rule_never_moves_the_table(
    browser_engine, app, rules, width
):
    """The notice turns to its good news in the same room (UI-R-011)."""
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900}, reduced_motion="reduce"
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(PAGE))
        before = tops(page)
        for name in ("01a", "02b"):
            page.get_by_role("checkbox", name=f"Select Google Group {name}").check()
        page.locator("#ct-delete-rules").click()
        page.locator("#ct-dialog-go-rules").click()
        expect(page.locator("#ct-broken-rules")).to_contain_text(
            "No rule uses anything that Sync can no longer find."
        )
        expect(page.locator("#ct-broken-show-rules")).to_be_hidden()
        expect(page.locator("#ct-count-broken-rules")).to_have_text("0")
        # On a phone the notice's button gives its line back, and the long
        # outcome takes its room only when it comes (Sync UI spec,
        # "Exceptions").
        still = 1 if width < 600 else 3
        assert tops(page)[:still] == pytest.approx(before[:still], abs=0.5)
    finally:
        context.close()


def test_a_rule_that_lost_ten_ministries_still_fits_a_phone(
    browser_engine, app, monkeypatch
):
    """The sentence once and five names, not a screenful for each."""
    lost = [references.Use("ps_ministry", number) for number in range(1, 11)]
    gone(monkeypatch, *lost)
    called(monkeypatch, {use: f"Ministers of Care, team {use.id}" for use in lost})
    rule(sources=[{"type": "ministries", "ministries": [use.id for use in lost]}])
    context = browser_engine.new_context(viewport={"width": 320, "height": 900})
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(PAGE))
        expect(page.locator("#ct-rules .cell-error")).to_contain_text("and 5 more.")
        height = page.locator("#ct-rules th[scope=row]").bounding_box()["height"]
        assert height < 600, height
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
    finally:
        context.close()


def test_the_tabs_and_the_address_follow_each_other(page, app):
    """Schedule is a tab like the others: the arrow keys reach it, and the
    address keeps it (UI-R-012)."""
    visit(page, app.url(PAGE))
    page.locator("#tab-settings").focus()
    page.keyboard.press("ArrowRight")
    expect(page.locator("#tab-schedule")).to_be_focused()
    expect(page.locator("#panel-schedule")).to_be_visible()
    expect(page.locator("#panel-settings")).to_be_hidden()
    expect(page).to_have_url(app.url(f"{PAGE}?tab=schedule"))
    page.reload()
    expect(page.locator("#panel-schedule")).to_be_visible()
    page.keyboard.press("Tab")
    page.locator("#tab-schedule").press("End")
    expect(page).to_have_url(app.url(f"{PAGE}?tab=history"))
    page.locator("#tab-settings").click()
    expect(page).to_have_url(app.url(PAGE))


def test_run_now_says_why_and_does_nothing(page, app):
    """Unavailable with its reason as its description (UI-R-013)."""
    visit(page, app.url(f"{PAGE}?tab=schedule"))
    button = page.locator("#cf-run-sync")
    assert description(page, "#cf-run-sync") == [runs.RUNS]
    button.click(force=True)
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(page.locator("#cf-runs")).to_have_text(runs.RUNS)


def test_a_reference_is_kept_and_an_added_source_says_why(page, app, rules):
    """Change is unavailable with its reason, in an added source too, and
    a save of another field keeps every reference."""
    visit(page, app.url(f"{PAGE}rules/{rules[0]}/"))
    assert description(page, "#f-group-change") == [references.PICKERS]
    page.get_by_role("button", name="Add source").click()
    added = page.locator('button[id$="-change"]:visible').last
    added_id = added.get_attribute("id")
    assert description(page, f"#{added_id}") == [references.PICKERS]
    page.get_by_role("button", name="Remove").last.click()
    page.locator("#f-notify").fill("office@example.org")
    page.locator("#cf-save").click()
    expect(page.locator("#cf-status")).to_contain_text("Saved")
    _, stored = storage.find(storage.newest(GROUPS).document, "rules", rules[0])
    assert (stored["group"], stored["sources"]) == ("01a", SOURCES)


STATES = {
    "broken": PAGE,
    "none-broken": f"{PAGE}?q=nothing&status=broken",
    "schedule": f"{PAGE}?tab=schedule",
    "producer": "/modules/parishsoft/?tab=schedule",
    "rule": f"{PAGE}rules/{{0}}/",
}


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("state", list(STATES))
def test_hook_states_have_no_axe_violations(
    browser_engine, app, axe_source, rules, state, width, scheme
):
    """Each state, at each width, in each scheme: no page scrolls sideways
    and every new control is a full-size target (UI-A-004)."""
    context = browser_engine.new_context(
        viewport={"width": width, "height": 900},
        color_scheme=scheme,
        reduced_motion="reduce",
    )
    app.sign_in(context)
    page = context.new_page()
    try:
        visit(page, app.url(STATES[state].format(rules[0])))
        assert page.evaluate(
            "document.documentElement.scrollWidth <= window.innerWidth"
        )
        small = page.evaluate(
            """() => Array.from(document.querySelectorAll(
              "[data-ct-broken], .cf-rows .btn, .cf-reference .btn"))
              .map((el) => el.getBoundingClientRect())
              .filter((box) => box.width && (box.width < 24 || box.height < 24))
              .length"""
        )
        assert small == 0
        assert axe_violations(page, axe_source) == []
    finally:
        context.close()
