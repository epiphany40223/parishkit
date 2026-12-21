"""Finishing setup's failure panel below the stage boxes (#3420).

A failed step's box says one short reason; the explanation, Load again and
how many of its runs are used are in a panel below the boxes, which the
page-level error names and links. The page follows setup in place, so each
stage that can fail is drawn here by a poll of the running page: nothing
above the panel moves, the failure is said once, and the page fits and is
accessible. Load again itself is in test_setup_load_again.py.
"""

import itertools
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.setup_finishing import SOURCE_FAILURES

from .conftest import NOW, SETUP_FINISHING_STATUS
from .setup_live_components import (
    LIMIT,
    LOAD_AGAIN,
    LOADING_AGAIN,
    final_load,
    finishing_status,
    load_again_status,
)
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_in_place import MARK, MARKED
from .test_setup_live_status import answer
from .test_setup_load_again import FONTS, OUTCOME, PANEL, STEPS, use_font
from .test_setup_stage_no_shift import next_poll, places
from .waits import focused, has_attribute, has_text, hidden, same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

RUNNING = "/setup-installation"
# What stands above the panel.
ABOVE = f"h1, .setup-finishing-notice, .stage-boxes, {STEPS}"
REJECTED = {
    "checkpoint": "validating",
    "prepared": False,
    "credentials": [
        {
            "target": "google_workspace",
            "request_id": uuid4(),
            "request__state": "failed",
            "request__cleanup_reason": "",
            "request__updated_at": datetime.now(UTC) - timedelta(minutes=1),
            "consumers": 2,
            "acknowledged": 0,
        }
    ],
}
# Each stage that can fail: its step, the final load's run and the other
# facts of the status, its short reason, and words only the panel says.
FAILURES = {
    "credential": (
        "google_workspace",
        None,
        REJECTED,
        "Failed: the key or mail relay did not pass the check",
        "Google did not accept the new service-account key",
    ),
    "configuration": (
        "configuration",
        None,
        {"checkpoint": "failed", "failure_code": "stale_base", "prepared": False},
        "Failed: the configuration changed after you confirmed",
        "so it was not applied. Cancel this setup",
    ),
    "start": (
        "start",
        final_load("cancelled", phase="unspecified"),
        {},
        "Failed: the load did not start",
        "The final parish data load did not start.",
    ),
    "load": (
        "source",
        final_load() | {"failure": "incomplete_collection"},
        {},
        "Failed: the parish data was incomplete",
        "You can load again up to 3 times.",
    ),
    "limit": (
        "source",
        final_load(retries=3, offered="limit"),
        {},
        "Failed: the parish data could not be read",
        "has already run again 3 times, the most one setup allows.",
    ),
}
# Count the changes of the page's announcer from now on.
COUNT_SAID = """() => {
  window.said = [];
  const node = document.querySelector('[data-live-announcer]');
  new MutationObserver(() => window.said.push(node.textContent))
    .observe(node, {childList: true, characterData: true, subtree: true});
}"""
# The room left in the panel's body under its last line, beyond its padding.
BLANK = """() => {
  const body = document.querySelector('.setup-finishing-failures');
  return body.getBoundingClientRect().bottom
    - parseFloat(getComputedStyle(body).paddingBottom)
    - body.lastElementChild.getBoundingClientRect().bottom;
}"""
# The height of the line above the boxes, and its tallest message's.
LINE = """() => {
  const line = document.querySelector('.setup-finishing-notice');
  const heights = [...line.children].map((one) => one.offsetHeight);
  return [line.offsetHeight, Math.max(...heights), heights.length];
}"""
FITS = "document.documentElement.scrollWidth <= window.innerWidth"


@pytest.mark.parametrize("font", list(FONTS))
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("stage", list(FAILURES))
def test_a_failure_arrives_with_nothing_above_its_panel_moving(
    page, component_origin, axe_source, stage, width, font
):
    """The failed box changes only its words, the panel comes below the
    boxes, as tall as its words, the page-level error takes the place kept
    for it above them, and the announcer says the failure once. Every box
    keeps one size."""
    key, source, facts, reason, words = FAILURES[stage]
    page.clock.install(time=NOW)
    failed = finishing_status(
        load_again_status(source, SETUP_FINISHING_STATUS, **facts)
    )
    polls = answer(page, SETUP_FINISHING_STATUS, [failed])
    problems = open_page(page, component_origin, RUNNING, width=width)
    use_font(page, font)
    page.evaluate(MARK)
    page.evaluate(COUNT_SAID)
    # While setup simply runs, the line says nothing and takes only the room
    # of its tallest message.
    shown = page.locator(".setup-finishing-notice > .notice:not(.reserve-ghost)")
    assert shown.count() == 0
    height, tallest, messages = page.evaluate(LINE)
    assert (height, messages) == (tallest, 5)
    assert page.locator(PANEL).count() == 0
    before = places(page, ABOVE)
    next_poll(page, polls, 1)
    box = page.locator(f'[data-finishing-step="{key}"]')
    has_attribute(box, "data-stage-state", "failed")
    has_text(box.locator("[data-load-status]"), reason)
    visible(page.locator(PANEL).get_by_text(words))
    visible(shown.get_by_text("Setup could not finish."))
    assert shown.count() == 1 and abs(page.evaluate(BLANK)) < 1
    assert same_place(places(page, ABOVE), before)
    sizes = [place[2:] for place in places(page, STEPS)]
    assert same_place(sizes, [sizes[0]] * len(sizes)), sizes
    # The explanation is in the panel alone, at the boxes' full width.
    assert words not in page.locator(".stage-boxes").inner_text()
    (panel,), (progress,) = places(page, PANEL), places(page, "[data-finishing]")
    assert same_place([panel[0], panel[2]], [progress[0], progress[2]])
    assert panel[1] >= progress[1] + progress[3]
    # Said once, with no alert of its own, and focus is left alone.
    page.clock.fast_forward(60000)
    page.wait_for_timeout(200)
    assert page.evaluate("window.said") == ["Setup could not finish."]
    assert page.locator(".setup-finishing-region :is([role], [aria-live])").count() == 0
    assert page.evaluate("document.activeElement === document.body")
    assert page.evaluate(MARKED) == "kept"
    assert page.evaluate(FITS)
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", [LOAD_AGAIN, LIMIT, "/setup-credential-rejected"])
def test_the_page_level_error_leads_to_the_panel_by_keyboard(
    page, component_origin, path, width
):
    """Enter on the error's link moves focus to the panel's heading, the
    link's own words, and brings it into view; the next stop from there is
    the panel's button, or past it when Load again is unavailable."""
    open_page(page, component_origin, path, width=width)
    link = page.locator(".setup-finishing-notice .notice-danger a")
    heading = page.locator(OUTCOME)
    assert link.inner_text() == heading.inner_text() == "What happened and what to do"
    link.focus()
    page.keyboard.press("Enter")
    focused(heading)
    box = heading.bounding_box()
    assert box["y"] >= 0 and box["y"] + box["height"] <= 900
    page.keyboard.press("Tab")
    name = "Load again" if path == LOAD_AGAIN else "Cancel initial setup"
    focused(page.get_by_role("button", name=name))


@pytest.mark.parametrize("width", [320, 1366])
def test_a_load_again_that_works_ends_with_focus_on_the_result(
    page, component_origin, axe_source, width
):
    """The new run works, the boxes and the panel hold their place, and when
    setup is complete focus goes from the panel's heading to the result's."""
    page.clock.install(time=NOW)
    running = load_again_status(
        final_load("running", retries=1, phase="loading"), SETUP_FINISHING_STATUS
    )
    polls = answer(
        page,
        SETUP_FINISHING_STATUS,
        [finishing_status(running), finishing_status({"overall": "completed"})],
    )
    open_page(page, component_origin, LOAD_AGAIN, width=width)
    page.evaluate(COUNT_SAID)
    before = places(page, f"{ABOVE}, {PANEL}, .setup-cancel")
    page.get_by_role("button", name="Load again").press("Enter")
    focused(page.locator(OUTCOME))
    has_text(page.locator(OUTCOME), "What happened and what to do")
    next_poll(page, polls, 1)
    has_attribute(
        page.locator('[data-finishing-step="source"]'), "data-stage-state", "active"
    )
    assert same_place(places(page, f"{ABOVE}, {PANEL}, .setup-cancel"), before)
    focused(page.locator(OUTCOME))
    next_poll(page, polls, 2)
    visible(page.get_by_role("heading", name="Setup is complete"))
    focused(page.get_by_role("heading", name="Setup is complete"))
    assert page.locator(PANEL).count() == 0
    assert page.evaluate("window.said") == ["Setup is finishing.", "Setup is complete."]
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("path", [LOAD_AGAIN, LIMIT, LOADING_AGAIN])
def test_the_page_opened_again_later_shows_the_panel_quietly(
    page, component_origin, path
):
    """Opened after a failure, or while the load runs again, the page has its
    panel from the start, takes no focus and announces nothing."""
    page.clock.install(time=NOW)
    open_page(page, component_origin, path, width=1366)
    visible(page.locator(PANEL))
    again = page.locator(PANEL).get_by_text("It is running again.")
    assert again.count() == (1 if path == LOADING_AGAIN else 0)
    assert page.locator("[data-live-announcer]").inner_text() == ""
    assert page.evaluate("document.activeElement === document.body")


@pytest.mark.parametrize("font", [*FONTS, None])
@pytest.mark.parametrize("width", [320, 760, 1366])
def test_a_failure_never_puts_load_again_where_cancel_setup_was(
    page, component_origin, width, font
):
    """The pointer is on Cancel initial setup when a poll brings a failed load:
    the panel comes in above Cancel setup, and no button, Load again least of
    all, is drawn where Cancel initial setup was, however the failure's
    sentence wraps (UI-R-011). A press there starts nothing."""
    page.clock.install(time=NOW)
    failed = finishing_status(load_again_status(final_load(), SETUP_FINISHING_STATUS))
    polls = answer(page, SETUP_FINISHING_STATUS, [failed])
    open_page(page, component_origin, RUNNING, width=width)
    if font:
        use_font(page, font)
    cancel = page.get_by_role("button", name="Cancel initial setup")
    cancel.hover()
    (_left, top, _width, height) = places(page, ".setup-cancel button")[0]
    at = cancel.bounding_box()
    next_poll(page, polls, 1)
    visible(page.locator(PANEL))
    under = page.evaluate(
        "([x, y]) => document.elementFromPoint(x, y)"
        "?.closest('button, a')?.textContent ?? null",
        [at["x"] + at["width"] / 2, at["y"] + at["height"] / 2],
    )
    assert under is None
    sentence = page.locator(f"{PANEL} .setup-finishing-failures > p:first-child")
    for _reason, words in SOURCE_FAILURES.values():
        sentence.evaluate("(node, words) => { node.textContent = words; }", str(words))
        (button,) = places(page, f"{PANEL} form button")
        clear = max(button[1] - (top + height), top - (button[1] + button[3]))
        assert clear > 0, (words, button, top)


@pytest.mark.parametrize(
    "path", [LOAD_AGAIN, LIMIT, "/setup-credential-rejected", LOADING_AGAIN]
)
def test_the_panels_parts_stand_apart(page, component_origin, path):
    """Each part of the panel starts 8 px below the one before it, so the
    sentence, Load again and the advice don't run together."""
    open_page(page, component_origin, path, width=1366)
    parts = places(page, f"{PANEL} .setup-finishing-failures > *")
    assert len(parts) >= 2
    for above, below in itertools.pairwise(parts):
        assert 7.5 <= below[1] - (above[1] + above[3]) <= 8.5


def test_a_setup_that_ended_elsewhere_takes_cancel_setup_away(
    page, component_origin, axe_source
):
    """Cancelled in another tab: the panel says so and links the setup status,
    and the Cancel setup panel goes, since it would end nothing."""
    page.clock.install(time=NOW)
    ended = SimpleNamespace(state="expired", attempt_id=uuid4())
    status = load_again_status(None, SETUP_FINISHING_STATUS, attempt=ended)
    polls = answer(page, SETUP_FINISHING_STATUS, [finishing_status(status)])
    open_page(page, component_origin, RUNNING, width=320)
    next_poll(page, polls, 1)
    visible(page.locator(PANEL).get_by_role("link", name="Check setup status"))
    hidden(page.locator(".setup-cancel"))
    assert page.get_by_role("button", name="Cancel initial setup").count() == 0
    assert axe_violations(page, axe_source) == []
