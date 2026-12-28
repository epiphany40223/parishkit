"""Background work and its error pages on the converted base (#3074).

A8 of #2420, slice 4: Background work, a task's page, and the export
cleanup's and the delivery commands' error pages stand on admin-page.html in
the family look. Each state here loads no ui-v1.css, fits 1366 and 320 px
with no sideways page scroll (the tables scroll inside their own region,
UI-R-030), passes axe in light and dark (UI-A-002), and keeps the heading the
base draws. A task's state is told by its words and an icon of its own, never
by colour alone (UI-R-022). The pages' behaviour is test_auto_refresh.py's,
test_components.py's and test_live_status.py's, unchanged.
"""

import pytest

from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each state of the two pages: the heading, and words only that state says,
# so a fixture that stops drawing its state fails here.
LIST = "Background work"
TASK = "Background task"
PAGES = {
    "/background-none": (LIST, "No tasks match this view."),
    "/background-states": (LIST, "Showing 1–8 of 8"),
    "/background-filtered": (LIST, "No tasks match this view."),
    "/background-task-queued": (TASK, "Waiting for a ParishSoft refresh"),
    "/background-task-running": (TASK, "400 out of 1,031 (38.8%)"),
    "/background-task-lost": (TASK, "stopped responding"),
    "/background-task-waiting": (TASK, "Attempts so far: 2."),
    "/background-task-stopped": (TASK, "Stopped unexpectedly; recovering"),
    "/background-task-succeeded": (TASK, "Finished successfully."),
    "/background-task-failed": (TASK, "This task failed."),
    "/background-task-retried": (TASK, "View the latest retry"),
    "/background-task-cancelled": (TASK, "This task was cancelled."),
    "/background-task-downloading": (TASK, "This step shows no count yet"),
    "/background-task-refresh-failed": (TASK, "2,000 of 4,000 records checked"),
    "/background-task-retry-mail": (TASK, "Retry preparation"),
    "/background-task-retry-waits": (TASK, "is waiting to be applied."),
    "/background-task-retry-late": (TASK, "has still not been applied."),
    "/background-task-retry-report": (TASK, "Retry report work"),
    "/background-task-retry-start": (TASK, "Retry starting the campaign"),
    "/background-task-retry-close": (TASK, "Retry closing the campaign"),
    "/background-task-close-done": (TASK, "The campaign has closed since"),
    "/background-task-close-replaced": (TASK, "dates were changed since"),
    "/background-task-close-held": (TASK, "Retry isn't available now"),
    "/background-task-close-queued": (TASK, "Campaign start or end"),
    "/export-cleanup-task": (TASK, "Retry export cleanup"),
}
CLEANUP = "Cleanup retry unavailable"
DELIVERY = "Delivery action unavailable"
ERRORS = {
    "/export-cleanup-conflict": (CLEANUP, "Only the latest failed cleanup"),
    "/export-cleanup-invalid": (CLEANUP, "The retry request was invalid."),
    "/delivery-error": (DELIVERY, "This information changed."),
    "/delivery-error-bare": (DELIVERY, "Return to the previous page"),
}

# The page's own layout: whether a classic sheet is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's
# or its own panel's (outside a table's scroll region), the heading, each
# page part, panel part or notice paragraph that sits against the one above
# it, and the parts of a table's badges that pass their badge's edge.
LAYOUT = """() => {
  const shown = (selector) => [...document.querySelectorAll(selector)]
    .filter((el) => el.checkVisibility() && el.getBoundingClientRect().height);
  const box = (el) => el.getBoundingClientRect();
  const name = (el) => `${el.tagName}.${el.className}#${el.id}`;
  const column = box(document.querySelector('main .page'));
  const own = (el) => !el.closest('.table-scroll, .visually-hidden');
  const above = (el) => {
    let at = el.previousElementSibling;
    while (at && !(own(at) && at.checkVisibility() && box(at).height)) {
      at = at.previousElementSibling;
    }
    return at;
  };
  const parts = shown('.background-page > *, .background-page .panel > *,'
    + ' .background-page .notice-body > *').filter(own);
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: shown('main .page *').filter(own)
      .filter((el) => box(el).right > column.right + 0.5).map(name).slice(0, 5),
    over: shown('.background-page .panel *:not(.panel-body)').filter(own)
      .filter((el) => box(el).right > box(el.closest('.panel')).right - 8)
      .map(name).slice(0, 5),
    heading: document.querySelector('main .page-header h1').textContent.trim(),
    tight: parts.filter((el) => above(el) && box(el).top - box(above(el)).bottom < 3.5)
      .map(name).slice(0, 5),
    cut: shown('.background-table .badge *')
      .filter((el) => box(el).right > box(el.closest('.badge')).right
        || box(el).bottom > box(el.closest('.badge')).bottom + 0.5)
      .map(name).slice(0, 5),
  };
}"""


def whole(page, heading):
    """The page's layout is whole, under its heading."""
    assert page.evaluate(LAYOUT) == {
        "classic": False,
        "sideways": False,
        "past": [],
        "over": [],
        "heading": heading,
        "tight": [],
        "cut": [],
    }


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES | ERRORS))
def test_the_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit and UI-A-002 on the converted base, in every state."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    heading, words = (PAGES | ERRORS)[path]
    whole(page, heading)
    assert words in page.locator("main .page").inner_text()
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("width", [320, 375])
@pytest.mark.parametrize(
    "path",
    [
        "/background-none",
        "/background-states",
        "/background-task-retry-mail",
        "/background-task-waiting",
        "/export-cleanup-task",
        "/delivery-error",
    ],
)
def test_larger_text_on_a_phone_never_widens_the_page(
    page, component_origin, path, width
):
    """With text half as large again the filter, the Retry button, the notices
    and the badges still keep to their panel and the page."""
    open_page(page, component_origin, path, width=width)
    styled(page)
    page.evaluate("document.documentElement.style.fontSize = '150%'")
    whole(page, (PAGES | ERRORS)[path][0])


@pytest.mark.parametrize("path", sorted(ERRORS))
def test_an_error_page_is_one_notice_with_its_message_as_the_alert(
    page, component_origin, path
):
    """One danger notice, its icon beside its words, and one alert outside the
    session dialog, as the in-place commands read it."""
    open_page(page, component_origin, path, width=1366)
    styled(page)
    notice = page.locator("main .background-page .notice-danger")
    assert notice.count() == 1
    icon = notice.locator(":scope > .icon").bounding_box()
    body = notice.locator(":scope > .notice-body").bounding_box()
    assert icon["x"] + icon["width"] <= body["x"]
    assert body["y"] - 1 <= icon["y"] < body["y"] + body["height"]
    alert = page.locator("main [role=alert]:not(dialog *)")
    assert alert.count() == 1 and alert.inner_text().strip()


# A task's notices at the levels its state's badge has (#3100, UI-R-022):
# a failure is the danger notice with the error icon and role="alert"; a
# task waiting to try again, or whose worker stopped responding, is the
# warning notice with the warning icon, in the panel's own live region.
TASK_NOTICES = {
    "/background-task-failed": ("notice-danger", "error", "alert"),
    "/background-task-waiting": ("notice-warning", "warning", None),
    "/background-task-lost": ("notice-warning", "warning", None),
}


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(TASK_NOTICES))
def test_a_tasks_notice_is_at_its_states_level(page, component_origin, path, width):
    """Every notice the status panel draws (a wait may say both why and
    which attempt) has its level's class, icon and role, the icon beside
    its words. The line live-status-v1.js adds when a poll fails is its
    own, not the panel's."""
    tone, icon, role = TASK_NOTICES[path]
    open_page(page, component_origin, path, width=width)
    styled(page)
    notices = page.locator("#task-status [data-live-status] > .notice").all()
    assert notices
    for notice in notices:
        assert tone in notice.get_attribute("class").split()
        assert notice.get_attribute("role") == role
        use = notice.locator(":scope > .icon use").get_attribute("href")
        assert use.endswith(f"#i-{icon}")
        mark = notice.locator(":scope > .icon").bounding_box()
        body = notice.locator(":scope > .notice-body").bounding_box()
        assert mark["x"] + mark["width"] <= body["x"]
        assert body["y"] - 1 <= mark["y"] < body["y"] + body["height"]


# Each state badge's words, icon (the sprite's name, or the spinner) and
# whether the icon is drawn and the badge has a visible edge.
BADGES = """() => [...document.querySelectorAll('.background-table .badge')]
  .map((badge) => {
    const mark = badge.querySelector('.icon, .spinner');
    const use = mark.querySelector('use');
    const at = mark.getBoundingClientRect();
    return [badge.textContent.trim().replace(/\\s+/g, ' '),
      use ? use.getAttribute('href').split('#')[1] : 'spinner',
      at.width > 5 && at.height > 5,
      parseFloat(getComputedStyle(badge).borderTopWidth) > 0];
  })"""
STATES = {
    "Waiting to start": "i-clock",
    "Running": "spinner",
    "Waiting to try again": "i-timeout",
    "Stopped unexpectedly; recovering": "i-interrupted",
    "Finished successfully": "i-ok",
    "Failed": "i-error",
    "Cancelled": "i-stop",
}


@pytest.mark.parametrize("forced", [False, True])
def test_each_state_has_words_and_an_icon_of_its_own(page, component_origin, forced):
    """UI-R-022: no two states differ by colour alone, and nothing that tells
    them apart goes in forced colours. A task's history marks a Running row
    with a still icon, since that moment is over. All three engines emulate
    forced colours at the pinned Playwright (1.65.3), so that check cannot
    pass without them (#3239)."""
    open_page(page, component_origin, "/background-states", width=1366)
    styled(page)
    if forced:
        page.emulate_media(forced_colors="active")
        assert page.evaluate("matchMedia('(forced-colors: active)').matches")
    drawn = page.evaluate(BADGES)
    assert {words: icon for words, icon, _, _ in drawn} == STATES
    assert all(seen and edge for _, _, seen, edge in drawn)
    page.goto(component_origin + "/background-task-failed")
    styled(page)
    past = {words: icon for words, icon, _, _ in page.evaluate(BADGES)}
    assert past["Running"] == "i-play"
    assert len(set(past.values())) == len(past)


@pytest.mark.parametrize("width", [1280, 1366])
@pytest.mark.parametrize("path", ["/background-states", "/background-task-failed"])
def test_the_table_fits_its_box_on_a_desktop(page, component_origin, path, width):
    """No column is out of sight, with long names in the cells."""
    open_page(page, component_origin, path, width=width)
    styled(page)
    region = page.locator(".table-scroll")
    assert region.evaluate("(el) => el.scrollWidth - el.clientWidth") <= 0


# The words drawn on two lines, but for the internal names, which must break.
BROKEN = """() => {
  const broken = [];
  const cells = '.background-table tbody :is(th, .background-phase)';
  for (const cell of document.querySelectorAll(cells)) {
    const walk = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
    while (walk.nextNode()) {
      for (const word of walk.currentNode.data.matchAll(/\\S+/g)) {
        if (word[0].includes('_')) continue;
        const range = document.createRange();
        range.setStart(walk.currentNode, word.index);
        range.setEnd(walk.currentNode, word.index + word[0].length);
        const tops = [...range.getClientRects()].map((box) => Math.round(box.top));
        if (new Set(tops).size > 1) broken.push(word[0]);
      }
    }
  }
  return broken;
}"""


@pytest.mark.parametrize("width", [320, 1280])
def test_no_ordinary_word_breaks_in_the_middle(page, component_origin, width):
    """The Task and Phase columns, whose internal names may break anywhere,
    are never too narrow for the longest ordinary word."""
    open_page(page, component_origin, "/background-states", width=width)
    styled(page)
    assert page.evaluate(BROKEN) == []


@pytest.mark.parametrize("width,text", [(320, 100), (1024, 150), (1366, 200)])
@pytest.mark.parametrize("path", ["/background-none", "/export-cleanup-task"])
def test_the_empty_tables_line_is_read_without_scrolling(
    page, component_origin, path, width, text
):
    """The line saying why there is no row ends inside its box on a phone, and
    beside the sidebar with larger text."""
    open_page(page, component_origin, path, width=width)
    styled(page)
    page.evaluate(f"document.documentElement.style.fontSize = '{text}%'")
    region = page.locator(".table-scroll").bounding_box()
    line = page.locator(".background-empty").bounding_box()
    assert line["x"] + line["width"] <= region["x"] + region["width"]


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    "path",
    ["/background-task-running", "/background-task-waiting", "/background-task-queued"],
)
def test_the_running_line_keeps_its_shape_as_its_words_change(
    page, component_origin, path, width
):
    """UI-R-011: the spinner is beside its words, short or long, and the help
    is on a line of its own below them."""
    open_page(page, component_origin, path, width=width)
    styled(page)
    line = page.locator(".live-running")
    spinner = line.locator(".spinner").bounding_box()
    words = line.locator("strong").bounding_box()
    help_line = line.locator(".help").bounding_box()
    assert spinner["x"] + spinner["width"] <= words["x"]
    assert spinner["y"] < words["y"] + words["height"]
    assert help_line["y"] >= words["y"] + words["height"]


@pytest.mark.parametrize("path", ["/background-states", "/background-task-running"])
def test_a_progress_bar_is_the_familys(page, component_origin, path):
    """The bar is a thin outlined track, on the list and in the status panel,
    not the engine's own."""
    open_page(page, component_origin, path, width=1366)
    styled(page)
    bar = page.locator("main progress").first
    assert bar.evaluate("(el) => getComputedStyle(el).appearance") == "none"
    assert 4 <= bar.bounding_box()["height"] <= 12
    assert bar.evaluate("(el) => getComputedStyle(el).borderTopWidth") != "0px"
