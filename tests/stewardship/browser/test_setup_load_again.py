"""Finishing setup's Load again runs a failed final load again in place (#2506).

The page is served at its real address with a final load that failed for
good, so its Load again form posts where the real one does; the fixture
server answers with a Post/Redirect/Get redirect to the page as it is once
the final load runs again (setup_live_components). The test then answers
the page's polls with the new run working and failing again, and measures
the boxes, the line above them and the panel below them (#3420) after each
swap: nothing moves. A Load again that is refused, or that never reaches the
server, says so under the button, which moves nothing above it, however wide
the machine's font is (#3287), and the panel never gets shorter.
"""

import json

import pytest

from .conftest import NOW, SETUP_FINISHING_STATUS
from .setup_live_components import (
    LOAD_AGAIN,
    final_load,
    finishing_status,
    load_again_status,
)
from .test_in_place import MARK, MARKED
from .test_setup_live_status import answer
from .test_setup_stage_no_shift import next_poll, places
from .waits import focused, has_attribute, same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

STEPS = "[data-finishing-step]"
PANEL = ".setup-finishing-failure"
OUTCOME = "#setup-finishing-outcome"
# The line above the boxes, the boxes' list, the panel below them and Cancel
# setup under it, which must not move either.
PARTS = f".setup-finishing-notice, .stage-boxes, {PANEL}, .setup-cancel"
# Letter spacings that stand for a narrow and a wide system font.
FONTS = {"narrow": "-0.04em", "wide": "0.08em"}


def use_font(page, font):
    """Draw the page as with a ``font`` (``FONTS``) of another machine."""
    page.evaluate(
        "spacing => { document.documentElement.style.letterSpacing = spacing; }",
        FONTS[font],
    )


def fragment(source):
    """The polled status region for the final load ``source``."""
    return finishing_status(load_again_status(source, SETUP_FINISHING_STATUS))


@pytest.mark.parametrize("width", [320, 760, 1280])
def test_load_again_runs_the_final_load_again_in_place(
    page, component_origin, axe_source, width
):
    """Only the panel below the boxes offers Load again; its answer turns
    the step back to running in place, with focus on the panel's heading,
    where it stays. Neither it nor the new run's progress or failure moves
    the line, the boxes or the panel's top, and Cancel setup never moves up:
    a count of tries that wraps may make the panel taller."""
    from .test_components import axe_violations

    page.set_viewport_size({"width": width, "height": 900})
    page.clock.install(time=NOW)
    polls = answer(
        page,
        SETUP_FINISHING_STATUS,
        [
            fragment(final_load("running", retries=1, phase="loading")),
            fragment(final_load(retries=1)),
        ],
    )
    page.goto(component_origin + LOAD_AGAIN)
    page.evaluate(MARK)
    region = page.locator("#setup-finishing-run")
    has_attribute(region, "data-finishing-state", "failed")
    final = page.locator('[data-finishing-step="source"]')
    button = page.get_by_role("button", name="Load again")
    panel = page.locator(PANEL)
    assert button.count() == 1 and panel.get_by_role("button").count() == 1
    failure = page.locator(".notice-danger", has_text="Setup could not finish")
    assert failure.is_visible()
    assert axe_violations(page, axe_source) == []
    boxes = places(page, STEPS)
    line, row, below, cancel = places(page, PARTS)

    def nothing_rose():
        """What is above the panel stays, and it and Cancel setup never move
        up or get shorter."""
        nonlocal below, cancel
        now = places(page, PARTS)
        assert same_place(now[:2], [line, row])
        assert same_place([now[2][:3]], [below[:3]])
        assert now[2][3] >= below[3] - 0.5 and now[3][1] >= cancel[1] - 0.5
        below, cancel = now[2:]

    button.click()
    visible(page.locator("[data-load-again-notice]"))
    has_attribute(region, "data-finishing-state", "working")
    focused(page.locator(OUTCOME))
    assert page.evaluate(MARKED) == "kept"
    has_attribute(final, "data-stage-state", "waiting")
    has_attribute(
        page.locator('[data-finishing-step="start"]'), "data-stage-state", "active"
    )
    visible(panel.get_by_text("Load again has been used 1 of 3 times."))
    assert page.get_by_role("button", name="Load again").count() == 0
    assert same_place(places(page, STEPS), boxes)
    nothing_rose()
    assert axe_violations(page, axe_source) == []
    # The page updates itself again: the new run works, then fails again.
    for count, state in enumerate(("active", "failed"), start=1):
        next_poll(page, polls, count)
        has_attribute(final, "data-stage-state", state)
        assert same_place(places(page, STEPS), boxes), state
        nothing_rose()
        focused(page.locator(OUTCOME))
    assert panel.get_by_role("button", name="Load again").count() == 1
    assert page.evaluate(MARKED) == "kept"


def unreachable(route):
    """The server never answers."""
    route.abort()


def refused(status):
    """The server's answer with ``status``, such as a 409 when another tab
    has already loaded again."""
    body = json.dumps({"errors": [{"code": "not_available_now"}]})
    return lambda route: route.fulfill(
        status=status, content_type="application/json", body=body
    )


@pytest.mark.parametrize("font", list(FONTS))
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    "failure,message,words",
    [
        (unreachable, "[data-in-place-error]", "The server could not be reached"),
        *(
            (refused(status), "[data-in-place-refusal]", "This was not done")
            for status in (403, 409, 503)
        ),
    ],
    ids=["unreachable", "403", "409", "503"],
)
def test_a_load_again_that_fails_says_so_clear_of_the_button(
    page, component_origin, failure, message, words, width, font
):
    """The message comes after the button and its line, at least 8 px from
    the button and inside the panel, which gets taller for it: the button,
    its line and everything above them stay where they were (UI-R-011). A
    second press that works takes it away, and the panel keeps its height, so
    Cancel setup never moves up."""
    page.set_viewport_size({"width": width, "height": 900})
    page.clock.install(time=NOW)
    page.goto(component_origin + LOAD_AGAIN)
    page.evaluate(MARK)
    use_font(page, font)
    pressed = []

    def post(route):
        """Fail the first press; let the second reach the server."""
        if route.request.method != "POST" or pressed:
            route.fallback()
            return
        pressed.append(route.request)
        failure(route)

    page.route("**" + LOAD_AGAIN, post)
    button = page.get_by_role("button", name="Load again")
    button.scroll_into_view_if_needed()
    still = (
        f"{STEPS}, .setup-finishing-notice, {PANEL} .panel-header, "
        f"{PANEL} form button, #setup-load-again-note"
    )
    before = places(page, still)
    (short,) = places(page, PANEL)
    button.click()
    note = page.locator(f"{PANEL} {message}")
    visible(note)
    assert words in note.inner_text()
    assert page.evaluate(MARKED) == "kept"
    assert same_place(places(page, still), before)
    above, said = button.bounding_box(), note.bounding_box()
    box = page.locator(PANEL).bounding_box()
    assert said["y"] - (above["y"] + above["height"]) >= 7.9
    assert said["y"] + said["height"] <= box["y"] + box["height"]
    (tall,) = places(page, PANEL)
    assert tall[3] >= short[3] + said["height"]
    below = places(page, ".setup-cancel")
    button.click()
    visible(page.locator("[data-load-again-notice]"))
    assert page.locator(message).count() == 0
    assert same_place(places(page, PANEL), [tall])
    assert same_place(places(page, ".setup-cancel"), below)


@pytest.mark.parametrize("width", [320, 1366])
def test_the_panel_grows_for_longer_words_and_never_shrinks(
    page, component_origin, width
):
    """A retry that fails with longer words makes the panel taller by a poll;
    the next Load again, and the load running and failing with shorter
    words, leave it as tall, so Cancel setup never moves up (UI-R-011). A
    second press that fails too keeps the room of the first one's message
    while its answer is on its way."""
    page.clock.install(time=NOW)
    longer = final_load(retries=1) | {
        "failure": "shifted_scan",
        "failure_shift": "dangling_reference",
        "failure_attempts": 5,
    }
    running = fragment(final_load("running", retries=2, phase="loading"))
    polls = answer(
        page,
        SETUP_FINISHING_STATUS,
        [fragment(longer), running, fragment(final_load(retries=2))],
    )
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + LOAD_AGAIN)
    button = page.get_by_role("button", name="Load again")
    lasting = f"{PANEL}, .setup-cancel"
    (first, _cancel) = places(page, lasting)
    button.click()
    visible(page.locator("[data-load-again-notice]"))
    next_poll(page, polls, 1)
    visible(page.locator(PANEL).get_by_text("All 5 attempts failed."))
    grown = places(page, lasting)
    assert grown[0][3] > first[3]
    # The next press gets no answer, twice: its message's room stays.
    posts = []
    page.route(
        "**" + LOAD_AGAIN,
        lambda route: (
            (posts.append(1), route.abort())
            if route.request.method == "POST" and len(posts) < 2
            else route.fallback()
        ),
    )
    button.click()
    visible(page.locator("[data-in-place-error]"))
    taller = places(page, lasting)
    assert taller[0][3] > grown[0][3]
    page.evaluate(
        """() => { const panel = document.querySelector('.setup-finishing-failure');
          window.heights = [];
          new MutationObserver(() => window.heights.push(panel.offsetHeight))
            .observe(panel, {childList: true, subtree: true}); }"""
    )
    button.click()
    visible(page.locator("[data-in-place-error]"))
    heights = page.evaluate("window.heights")
    assert heights and min(heights) >= round(taller[0][3]) - 1
    assert same_place(places(page, lasting), taller)
    button.click()
    visible(page.locator("[data-load-again-notice]"))
    assert same_place(places(page, lasting), taller)
    final = page.locator('[data-finishing-step="source"]')
    for count, state in ((2, "active"), (3, "failed")):
        next_poll(page, polls, count)
        # The poll is sent; measure once its answer is on the page.
        has_attribute(final, "data-stage-state", state)
        assert same_place(places(page, lasting), taller), state
    visible(page.locator(PANEL).get_by_text("could not be read."))
