"""Finishing setup's Load again runs a failed final load again in place (#2506).

The page is served at its real address with a final load that failed for
good, so its Load again form posts where the real one does; the fixture
server answers with a Post/Redirect/Get redirect to the page as it is once
the final load runs again (setup_live_components). The test then answers
the page's polls with the new run working and failing again, and measures
the boxes and the line above them after each swap: nothing moves. A Load
again that is refused, or that never reaches the server, says so under the
button, and nothing moves either.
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
# The line above the boxes and the boxes' list, which must not move either.
PARTS = ".setup-finishing-notice, .stage-boxes"


def fragment(source):
    """The polled status region for the final load ``source``."""
    return finishing_status(load_again_status(source, SETUP_FINISHING_STATUS))


@pytest.mark.parametrize("width", [320, 760, 1280])
def test_load_again_runs_the_final_load_again_in_place(
    page, component_origin, axe_source, width
):
    """Only the failed final load's step offers Load again; its answer turns
    the step back to running in place, with focus on the step's line, and
    neither it nor the new run's progress or failure moves anything. The
    reserved copies (an invisible, disabled Load again among them) leave the
    page accessible."""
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
    assert button.count() == 1 and final.get_by_role("button").count() == 1
    failure = page.locator(".notice-danger", has_text="Setup could not finish")
    assert failure.is_visible()
    assert axe_violations(page, axe_source) == []
    boxes, parts = places(page, STEPS), places(page, PARTS)
    button.click()
    has_attribute(region, "data-finishing-retried", "")
    focused(page.locator("#setup-finishing-load-line"))
    assert page.evaluate(MARKED) == "kept"
    has_attribute(final, "data-stage-state", "waiting")
    has_attribute(
        page.locator('[data-finishing-step="start"]'), "data-stage-state", "active"
    )
    assert page.locator("[data-load-again-notice]").is_visible()
    assert page.get_by_role("button", name="Load again").count() == 0
    assert same_place(places(page, STEPS), boxes)
    assert same_place(places(page, PARTS), parts)
    assert axe_violations(page, axe_source) == []
    # The page updates itself again: the new run works, then fails again.
    for count, state in enumerate(("active", "failed"), start=1):
        next_poll(page, polls, count)
        has_attribute(final, "data-stage-state", state)
        assert same_place(places(page, STEPS), boxes), state
        assert same_place(places(page, PARTS), parts), state
    assert final.get_by_role("button", name="Load again").count() == 1
    assert page.evaluate(MARKED) == "kept"


def unreachable(route):
    """The server never answers."""
    route.abort()


def refused(route):
    """The server's answer when another tab has already loaded again."""
    body = json.dumps({"errors": [{"code": "stale_version"}]})
    route.fulfill(status=409, content_type="application/json", body=body)


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    "failure,message,words",
    [
        (unreachable, "[data-in-place-error]", "The server could not be reached"),
        (refused, "[data-in-place-refusal]", "This was not done"),
    ],
    ids=["unreachable", "refused"],
)
def test_a_load_again_that_fails_says_so_clear_of_the_button(
    page, component_origin, failure, message, words, width
):
    """The message comes after the button, at least 8 px from it and inside
    the final load's box, in the room the box already reserves: the button,
    the boxes and what follows them stay where they were (UI-R-011)."""
    page.set_viewport_size({"width": width, "height": 900})
    page.clock.install(time=NOW)
    page.goto(component_origin + LOAD_AGAIN)
    page.evaluate(MARK)
    page.route(
        "**" + LOAD_AGAIN,
        lambda route: (
            failure(route) if route.request.method == "POST" else route.fallback()
        ),
    )
    button = page.get_by_role("button", name="Load again")
    button.scroll_into_view_if_needed()
    still = f"{STEPS}, {PARTS}, .setup-load-again form button, .setup-cancel"
    before = places(page, still)
    button.click()
    note = page.locator(f'[data-finishing-step="source"] {message}')
    visible(note)
    assert words in note.inner_text()
    assert page.evaluate(MARKED) == "kept"
    assert same_place(places(page, still), before)
    pressed, said = button.bounding_box(), note.bounding_box()
    box = page.locator('[data-finishing-step="source"]').bounding_box()
    assert said["y"] - (pressed["y"] + pressed["height"]) >= 7.9
    assert said["y"] + said["height"] <= box["y"] + box["height"]
