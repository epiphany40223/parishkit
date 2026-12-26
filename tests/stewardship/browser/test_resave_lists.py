"""Content to re-save on Go live and System health (#838)."""

import pytest

from .content_catalog_components import EMAILS
from .content_catalog_components import RESAVE as CATALOG_RESAVE
from .content_page_components import EDITOR_BLOCKED, EDITOR_STALE
from .go_live_components import RESAVE
from .system_health_components import HEALTHY, PAGE
from .test_components import axe_violations
from .waits import visible

pytestmark = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)


def expect(locator):
    """Load the optional browser assertion library only after explicit opt-in."""
    from playwright.sync_api import expect as browser_expect

    return browser_expect(locator)


def _check_state(badge, blocked):
    """``badge`` (or the editor's notice) draws the state's one icon."""
    icon = "warning" if blocked else "info"
    visible(badge.locator("svg").first)
    assert badge.locator("use").first.get_attribute("href").endswith(f"#i-{icon}")


def _check_row(row, item):
    """The row links to its editor and says, with its state's icon (UI-R-022),
    whether it can still be sent."""
    name = item["label"] + (f": {item['subject']}" if item["subject"] else "")
    link = row.get_by_role("link", name=name)
    assert link.get_attribute("href") == item["url"]
    tone, words = (
        ("warning", "Can't be sent until fixed")
        if item["blocked"]
        else ("info", "Re-save recommended")
    )
    assert row.inner_text().endswith(words)
    _check_state(row.locator(f".badge-{tone}"), item["blocked"])


def _check_rows(page, container):
    """The container's lists hold RESAVE's two rows and nothing else."""
    rows = page.locator(f"{container} ul.resave-list li")
    expect(rows).to_have_count(2)
    for item in RESAVE:
        _check_row(rows.filter(has_text=item["label"]), item)


def test_go_live_check_links_each_page_or_email_to_re_save(page, component_origin):
    """The lists sit with Check's readiness lines, a link to each editor."""
    page.set_viewport_size({"width": 320, "height": 900})
    page.goto(component_origin + "/go-live")
    visible(page.get_by_role("heading", name="Pages and emails to re-save"))
    _check_rows(page, "#resave-content")
    # The long subject wraps instead of widening the page.
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_system_health_list_stays_put_through_a_poll(page, component_origin):
    """The list is read on page load, in its tile outside the polled region
    (#1214), so the 10-second poll that brings the healthy state leaves it
    untouched. Its item that cannot be sent makes the tile an Error tile,
    open from the start, and the line keeps counting it."""
    page.goto(component_origin + PAGE)
    summary = page.locator("#resave-summary")
    visible(
        summary.get_by_text("1 email cannot be sent until it is fixed", exact=False)
    )
    visible(summary.get_by_role("link", name="Pages and emails"))
    _check_rows(page, "#resave-summary")
    page.evaluate("document.querySelector('#resave-summary').dataset.original = 'yes'")
    box = summary.bounding_box()
    expect(page.get_by_role("heading", name="1 error")).to_be_visible(timeout=30000)
    # The same element, never rebuilt, still listing both rows.
    assert summary.get_attribute("data-original") == "yes"
    expect(page.locator("#resave-summary ul.resave-list li")).to_have_count(2)
    assert summary.bounding_box()["x"] == box["x"]


def test_system_health_says_when_nothing_needs_re_saving(page, component_origin):
    """With nothing flagged, one sentence says so and no list appears."""
    page.goto(component_origin + HEALTHY + "#health-resave")
    summary = page.locator("#resave-summary")
    visible(summary.get_by_text("No saved page or email needs re-saving."))
    expect(summary.locator("ul")).to_have_count(0)


@pytest.mark.parametrize("width", [320, 1366])
def test_pages_and_emails_and_the_editor_draw_the_same_icons(
    page, component_origin, axe_source, width
):
    """Each state has one icon in the list a row is reached from, on Pages
    and emails and in the editor it opens (UI-R-022, #3416)."""
    page.set_viewport_size({"width": width, "height": 900})
    for tab, words, blocked in (
        ("", "Re-save recommended", False),
        (EMAILS, "Can't be sent until fixed", True),
    ):
        page.goto(component_origin + CATALOG_RESAVE + tab)
        badge = page.locator("main .badge").filter(has_text=words)
        expect(badge).to_have_count(1)
        _check_state(badge, blocked)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert axe_violations(page, axe_source) == []
    for path, blocked in ((EDITOR_STALE, False), (EDITOR_BLOCKED, True)):
        page.goto(component_origin + path)
        _check_state(page.locator("[data-resave-notice]"), blocked)
