"""Finish the campaign (#527) in each engine.

The page fits a desktop, a phone and 320 px with no sideways scroll, loads no
classic sheet and passes axe in light and dark (UI-A-002). Coming back to its
tab reads it again in place, and nothing moves whatever the counts became
(UI-R-011). While the campaign runs, its menu entry is greyed out with its
reason (UI-R-013).
"""

import pytest

from .conftest import NOW
from .finish_campaign_components import CLOSE_FAILED, LATER, PATH, RUNNING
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


# The starting file's button, and with it the texts to check and their link.
FILE_BOXES = """() => [...document.querySelectorAll(
  '.finish-file button, .finish-check summary, .finish-check a'
)].map((node) => {
  const box = node.getBoundingClientRect();
  return [box.x + scrollX, box.y + scrollY, box.width, box.height];
})"""
BUTTON_BOX = FILE_BOXES.replace(", .finish-check a", "")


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
        "5 things are left before this site can be taken down. "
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


@pytest.mark.parametrize("width", [320, 390, 1024, 1210, 1366])
def test_the_starting_file_downloads_in_place(page, component_origin, width):
    """The file is saved without leaving the page, which then reads itself
    again: the row says who has it, nothing moves, and the keyboard stays."""
    open_page(page, component_origin, PATH, width=width)
    page.evaluate(MARK)
    styled(page)
    row = page.locator('[data-finish-row="setup_file"]')
    expect(row.locator(".badge")).to_have_text("To do")
    reads = answer_reads(page, component_origin, PATH, LATER)
    page.route(
        "**/admin/campaign/finish/setup-file/",
        lambda route: route.fulfill(
            body="{}",
            headers={
                "Content-Type": "application/json",
                "Content-Disposition": 'attachment; filename="starting-file.json"',
            },
        ),
    )
    before = page.evaluate(FILE_BOXES)
    button = row.get_by_role("button", name="Download next year's starting file")
    with page.expect_download() as download:
        button.click()
    assert download.value.suggested_filename == "starting-file.json"
    expect(row.locator(".badge")).to_have_text("Look")
    expect(row.locator(".finish-line-file")).to_contain_text("Downloaded by")
    painted(page)
    assert same_place(page.evaluate(FILE_BOXES), before)
    assert page.evaluate(MARKED) == "kept"
    expect(button).to_be_focused()
    assert len(reads) == 1


@pytest.mark.parametrize("width", [390, 1366])
def test_opening_the_texts_to_check_moves_nothing_above(page, component_origin, width):
    """On a desktop the link beside them stays too; a phone has it below."""
    open_page(page, component_origin, PATH, width=width)
    styled(page)
    boxes = FILE_BOXES if width > 1000 else BUTTON_BOX
    before = page.evaluate(boxes)
    page.locator("#finish-setup-notices summary").click()
    expect(page.get_by_text("Look at the pictures and documents too.")).to_be_visible()
    painted(page)
    assert same_place(page.evaluate(boxes), before)


def test_a_failed_reading_after_the_download_loads_the_page(page, component_origin):
    """The file is saved by then. The page loads again, as when its tab is shown
    again and the reading fails, so no old state is left to believe."""
    open_page(page, component_origin, PATH, width=1366)
    page.evaluate(MARK)
    page.route(
        lambda url: url.split("#")[0] == component_origin + PATH,
        lambda route: (
            route.continue_()
            if route.request.resource_type == "document"
            else route.fulfill(status=503, body="", content_type="text/html")
        ),
    )
    page.route(
        "**/admin/campaign/finish/setup-file/",
        lambda route: route.fulfill(
            body="{}",
            headers={
                "Content-Type": "application/json",
                "Content-Disposition": 'attachment; filename="starting-file.json"',
            },
        ),
    )
    with page.expect_download():
        page.get_by_role("button", name="Download next year's starting file").click()
    expect(page.locator("h1[data-mark]")).to_have_count(0)
    expect(page.get_by_role("heading", name="Finish the campaign")).to_be_visible()


def test_a_refused_starting_file_says_why_and_reads_nothing(page, component_origin):
    """The status line under the button keeps its room and names the refusal."""
    open_page(page, component_origin, PATH, width=1366)
    styled(page)
    reads = answer_reads(page, component_origin, PATH, LATER)
    page.route(
        "**/admin/campaign/finish/setup-file/",
        lambda route: route.fulfill(status=503, body="", content_type="text/html"),
    )
    before = page.evaluate(ROWS)
    page.get_by_role("button", name="Download next year's starting file").click()
    expect(page.locator("#campaign-setup-file [data-export-status]")).not_to_be_empty()
    assert same_place(page.evaluate(ROWS), before)
    assert reads == []


def test_nothing_moves_on_hover_or_focus(page, component_origin):
    """The no-layout-shift rule for the rows' links."""
    open_page(page, component_origin, PATH, width=1366)
    styled(page)
    before = page.evaluate(BOXES)
    for link in page.locator(".finish-links a").all():
        link.hover()
        link.focus()
        assert same_place(page.evaluate(BOXES), before)


@pytest.mark.parametrize(
    ("path", "words"),
    [
        (RUNNING, "The campaign has not closed yet"),
        (
            CLOSE_FAILED,
            "The task that closes the campaign failed; open it on Background work "
            "to retry it",
        ),
    ],
)
def test_the_menu_entry_is_greyed_until_the_campaign_closes(
    page, component_origin, path, words
):
    """While the campaign runs, or its close failed (#4074): no address, and the
    reason in view."""
    open_page(page, component_origin, path, width=1366)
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
    assert reason.inner_text() == words
