"""A failed status poll does not move the Admin page (#1643).

The Admin header polls the background-work counts and the Families-on-the-
form count. When a poll fails, the header says so ("Background work:
unavailable", "Families on the form: unavailable"; the retry hint is
visually hidden). That text used to be an extra header item that appeared
only on failure; at desktop widths it wrapped onto its own row and pushed
the page down under
the reader's pointer, which the UI conventions forbid (ui-conventions spec,
"No layout shift"). Each pill now holds both its counts and its unavailable
sentence in one grid cell, so a failure swaps the text without changing the
header's size. Since #2662 the pills stand in a row at the top of the page,
in the shell, and since #2663 they are small links on one line in the
page-wide notices; the same holds there.

The page is the Find a Family page (``find_family_components``) with the
long parish name, with both pills.
"""

import re
from datetime import timedelta

import pytest

from .find_family_components import LONG
from .waits import eventually, recorded

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Viewport-relative boxes (no scroll offset: the reader's pointer is fixed to
# the window) of the status row, the main content's heading and both pills.
POSITIONS = """() => {
  const box = (selector) => {
    const rect = document.querySelector(selector).getBoundingClientRect();
    return [rect.left, rect.top, rect.width, rect.height];
  };
  return {
    status: box(".page-status"),
    main: box("main h1"),
    background: box("[data-background-indicator]"),
    presence: box("[data-presence-indicator]"),
  };
}"""


@pytest.mark.parametrize("width", [320, 760, 1280])
def test_failed_header_polls_do_not_move_the_page(page, component_origin, width):
    """Both polls failing changes the pills' text, not anything's position."""
    from playwright.sync_api import expect

    from .conftest import NOW

    page.clock.install(time=NOW)
    # The presence poll runs as soon as the page loads: hold it so the page
    # is measured first, then fail it. The background poll first runs on its
    # 30-second timer, which the test fires.
    presence = []
    page.route(
        lambda url: "/admin/presence?format=count" in url,
        lambda route: presence.append(route),
    )
    page.route("**/admin/background/counts", lambda route: route.abort())
    page.set_viewport_size({"width": width, "height": 800})
    page.goto(component_origin + LONG)
    eventually(page, "() => document.fonts.status === 'loaded'")
    background = page.locator("[data-background-unavailable]")
    unavailable = page.locator("[data-presence-unavailable]")
    expect(background).to_be_hidden()
    expect(unavailable).to_be_hidden()
    _wait_for(page, presence)
    before = page.evaluate(POSITIONS)
    # Before any failure each pill is named by its counts alone: the
    # invisible sizing copy of the failure text never reaches the name.
    background_pill = page.locator("[data-background-indicator]")
    presence_pill = page.locator("[data-presence-indicator]")
    expect(background_pill).to_have_accessible_name(
        re.compile(r"^Background work: \d+ \(running: \d+\)$")
    )
    expect(presence_pill).to_have_accessible_name(
        re.compile(r"^Families on the form now: (\d+|—)$")
    )

    presence[0].abort()
    page.clock.fast_forward(30000)
    expect(background).to_be_visible()
    expect(unavailable).to_be_visible()
    after = page.evaluate(POSITIONS)
    for name, edges in before.items():
        assert after[name] == pytest.approx(edges, abs=1), (name, before, after)
    # The failure text replaces the counts rather than sitting beside them:
    # each pill's accessible name starts with the visible words and ends
    # with the retry hint (a separate visually hidden element, hence the
    # space; the tooltip carries the hint too).
    expect(page.locator("[data-background-total]")).to_be_hidden()
    expect(page.locator("[data-presence-count]")).to_be_hidden()
    expect(background_pill).to_have_accessible_name(
        "Background work: unavailable Open the list to retry."
    )
    expect(presence_pill).to_have_accessible_name(
        "Families on the form: unavailable Open the list to retry."
    )
    for failed, visible in (
        (background, "Background work: unavailable"),
        (unavailable, "Families on the form: unavailable"),
    ):
        # The span's own first text node is the visible text; the hint
        # inside it is clipped but still counted by inner_text.
        assert failed.evaluate("el => el.firstChild.textContent") == visible
        assert failed.get_attribute("title") == visible + ". Open the list to retry."


def test_a_header_poll_that_hangs_is_ended_and_the_next_one_works(
    page, component_origin
):
    """A poll with no answer for a minute is ended: the pill says the count
    is unavailable, and the next poll brings it back (#3785). The clock is
    paused, so it moves only when the test moves it. Both polls are marked
    automatic, so an ended one loses no new session cookie (#3991)."""
    from playwright.sync_api import expect

    from .conftest import NOW

    page.clock.install(time=NOW)
    page.clock.pause_at(NOW + timedelta(seconds=1))
    asked = []
    page.route(
        lambda url: "/admin/presence?format=count" in url,
        lambda route: asked.append(route),
    )
    marks = []

    def background(route):
        """Fail the other poll, keeping its mark."""
        marks.append(route.request.headers.get("x-parishkit-read"))
        route.abort()

    page.route("**/admin/background/counts", background)
    page.goto(component_origin + LONG)
    unavailable = page.locator("[data-presence-unavailable]")
    recorded(page, asked, 1)
    page.clock.run_for(58_000)
    recorded(page, asked, 1)
    expect(unavailable).to_be_hidden()
    page.clock.run_for(3_000)
    expect(unavailable).to_be_visible()
    # The poll is on a 30-second timer; its second limit is two minutes.
    page.clock.run_for(30_000)
    recorded(page, asked, 2)
    asked[1].fulfill(content_type="application/json", body='{"count": 7}')
    expect(unavailable).to_be_hidden()
    expect(page.locator("[data-presence-count]")).to_have_text("7")
    marks += [route.request.headers.get("x-parishkit-read") for route in asked]
    assert len(marks) > len(asked) and set(marks) == {"passive"}


def _wait_for(page, held, timeout=10):
    """Wait (real time) until the held presence request has arrived."""
    import time

    deadline = time.monotonic() + timeout
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert len(held) == 1, held
