"""Finish the campaign (#527) in each engine.

The page fits a desktop, a phone and 320 px with no sideways scroll, loads no
classic sheet and passes axe in light and dark (UI-A-002). Coming back to its
tab reads it again in place, and nothing moves whatever the counts became
(UI-R-011). While the campaign runs, its menu entry is greyed out with its
reason (UI-R-013).
"""

import pytest

from .conftest import NOW
from .finish_campaign_components import LATER, PATH, RUNNING
from .test_admin_notices import open_page
from .test_auto_refresh import HIDE, SHOW
from .test_components import axe_violations
from .test_family_response import expect
from .test_in_place import MARK, MARKED
from .test_live_status_in_place import answer_reads

# Autouse: answer the header's Background work poll, which the component
# server does not serve, so a clock that moves draws nothing else.
from .test_system_health import background_counts  # noqa: F401
from .waits import has_text, painted, same_place, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

SENTENCE = "[data-finish-sentence]"
FITS = """() => ({
  classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
  sideways: document.documentElement.scrollWidth > window.innerWidth,
})"""
# Every row, heading and link of the page, in page coordinates.
BOXES = """() => [...document.querySelectorAll(
  '[data-finish-row], [data-finish-row] h3, .finish-links a, .finish-count'
)].map((node) => {
  const box = node.getBoundingClientRect();
  return [box.x + scrollX, box.y + scrollY, box.width, box.height];
})"""
ROWS = """() => [...document.querySelectorAll('[data-finish-row]')].map((node) => {
  const box = node.getBoundingClientRect();
  return [box.x + scrollX, box.y + scrollY, box.width, box.height];
})"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 1024, 1280, 1366])
@pytest.mark.parametrize("path", [PATH, LATER])
def test_the_page_fits_and_passes_axe(
    page, component_origin, axe_source, path, width, scheme
):
    """No classic sheet, no sideways scroll and no axe violation."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    assert page.locator("main h1").inner_text() == "Finish the campaign"
    assert page.evaluate(FITS) == {"classic": False, "sideways": False}
    assert axe_violations(page, axe_source) == []
    assert problems == []


def test_the_rows_say_their_state_and_link_their_pages(page, component_origin):
    """Each state is a word beside an icon; a count is beside its link."""
    open_page(page, component_origin, PATH, width=1366)
    held = page.locator('[data-finish-row="held"]')
    expect(held.locator(".badge")).to_have_text("To do")
    assert held.locator(".badge svg").count() == 1
    pause = held.get_by_role("link", name="Pause and resume mail")
    expect(pause).to_have_attribute("href", "/admin/mail/controls/")
    expect(held.locator("[data-finish-count]")).to_have_text(["4", "11", "0"])
    backup = page.locator('[data-finish-row="backup"]')
    expect(backup.locator(".badge")).to_have_text("Could not check")
    expect(backup.get_by_role("link")).to_be_visible()
    has_text(
        page.locator(SENTENCE),
        "4 things are left before this site can be taken down. "
        "Start with Memberships to renew, then do the rows marked To do. "
        "1 thing could not be checked.",
    )


# 1210 is just wide enough for the three columns beside the menu.
@pytest.mark.parametrize("width", [320, 390, 1024, 1210, 1280, 1366, 1440])
def test_coming_back_reads_it_again_and_moves_nothing(page, component_origin, width):
    """The tab shown again reads the page once, in place; every row keeps its
    place and size although nearly every count and state changed, and the
    keyboard stays on its link."""
    page.set_viewport_size({"width": width, "height": 900})
    page.clock.install(time=NOW)
    page.goto(component_origin + PATH)
    page.evaluate(MARK)
    styled(page)
    painted(page)
    reads = answer_reads(page, component_origin, PATH, LATER)
    before = page.evaluate(ROWS)
    link = page.locator('[data-finish-row="held"]').get_by_role(
        "link", name="Mail queue"
    )
    link.evaluate("(node) => node.focus({preventScroll: true})")
    page.evaluate(HIDE)
    page.evaluate(SHOW)
    expect(page.locator(SENTENCE)).to_contain_text("No row is marked To do.")
    painted(page)
    assert same_place(page.evaluate(ROWS), before)
    assert page.evaluate(MARKED) == "kept"
    expect(link).to_be_focused()
    assert len(reads) == 1


def test_nothing_moves_on_hover_or_focus(page, component_origin):
    """The no-layout-shift rule for the rows' links."""
    open_page(page, component_origin, PATH, width=1366)
    styled(page)
    before = page.evaluate(BOXES)
    for link in page.locator(".finish-links a").all():
        link.hover()
        link.focus()
        assert same_place(page.evaluate(BOXES), before)


def test_the_menu_entry_is_greyed_until_the_campaign_closes(page, component_origin):
    """While the campaign runs: no address, and the reason in view."""
    open_page(page, component_origin, RUNNING, width=1366)
    entry = page.get_by_role("navigation", name="Administration").get_by_role(
        "link", name="Finish the campaign"
    )
    assert entry.get_attribute("href") is None
    expect(entry).to_have_attribute("aria-disabled", "true")
    group = page.locator('ul[aria-labelledby="nav-campaign"]')
    if not group.is_visible():
        page.locator("#nav-campaign").click()
    reason = page.locator("#" + entry.get_attribute("aria-describedby"))
    visible(reason)
    assert reason.inner_text() == "The campaign has not closed yet"
