"""Setup's stage boxes hold their place as the work moves on (#1903).

Finishing setup's boxes change their words on every state. Each sits in one
grid cell over invisible copies of its other running forms (ui-conventions,
"Stage boxes"), so from the first rendering on, every box keeps its place
and size through each state the page shows while it still updates itself.
The test answers the page's polls with one state after another and
measures every box after each swap.
"""

from datetime import timedelta
from uuid import uuid4

import pytest

from parishkit.stewardship.campaigns.domain import Percentage
from parishkit.stewardship.source.failure_notice import SAMPLES

from .conftest import (
    NOW,
    SETUP_FINISHING_STATUS,
    finishing_context,
)
from .setup_live_components import finishing_status
from .test_in_place import MARK, MARKED
from .test_setup_live_status import answer, credential
from .waits import has_attribute, recorded, same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Where each of ``selector``'s elements is drawn on the page (not in the
# viewport, which focus may scroll), with its size.
PLACES = (
    "selector => [...document.querySelectorAll(selector)].map(node => {"
    " const box = node.getBoundingClientRect();"
    " return [box.left + scrollX, box.top + scrollY, box.width, box.height]; })"
)


def places(page, selector):
    """Every CSS ``selector`` element's place and size, in document order.

    Found and measured in one call: a locator's ``evaluate_all`` takes two, and
    an element that a poll replaces between them measures 0 by 0 (#3855)."""
    return page.evaluate(PLACES, selector)


def next_poll(page, polls, count):
    """Advance the page's clock until it has sent ``count`` polls."""
    for _ in range(30):
        if len(polls) >= count:
            break
        page.clock.fast_forward(2000)
        page.wait_for_timeout(50)
    recorded(page, polls, count)


@pytest.mark.parametrize("width", [320, 760, 1280])
def test_finishing_setup_boxes_keep_their_place(page, component_origin, width):
    """Every Finishing setup box keeps its place and size as its words change,
    from waiting through installing, the services' acknowledgement and its
    overdue form that asks for the server operator (#2228), preparing the
    configuration, the final load waiting for a worker and the worker
    picking it up (#1903, #1916), and the load waiting to retry (#2911); the
    running final load shows no task reference (#1969). The line above the
    boxes says what to ask the operator and why the load waits, and nothing
    else, and neither it nor Cancel setup moves (#3420)."""
    page.set_viewport_size({"width": width, "height": 900})
    page.clock.install(time=NOW)

    def acknowledged(target, done, **installed):
        """A credential ``done`` services have acknowledged."""
        return credential(target, "awaiting_ack", **installed) | {"acknowledged": done}

    load = {
        "id": uuid4(),
        "state": "running",
        "phase": "loading",
        "progress": Percentage(1234, 5678),
    }
    # The final load queued, then taken by a worker (#1916): Start the load
    # turns Done and the load's own box begins, in the same render.
    queued = load | {"state": "queued", "phase": "unspecified", "progress": None}
    claimed = load | {"phase": "starting"}
    both = [acknowledged("parishsoft", 2), acknowledged("google_workspace", 2)]
    # Each poll's answer: the step that moved on, its new state, and the
    # facts finalization_status would read for it.
    states = [
        ("parishsoft", "active", [credential("parishsoft", "testing")], None),
        (
            "parishsoft",
            "active",
            [acknowledged("parishsoft", 1), credential("google_workspace", "staged")],
            None,
        ),
        (
            "parishsoft",
            "operator",
            [
                acknowledged("parishsoft", 1, installed=timedelta(minutes=11)),
                credential("google_workspace", "staged"),
            ],
            None,
        ),
        ("configuration", "active", both, None),
        ("start", "active", both, queued),
        ("start", "done", both, claimed),
        *(
            ("source", "active", both, load | {"state": "retry_wait", "notice": one})
            for one in (SAMPLES["retrying"], SAMPLES["retrying_reference"])
        ),
        ("source", "active", both, load),
    ]
    said = {
        2: "Taking longer than expected. Ask the server operator",
        6: "ParishSoft's data changed while it was being downloaded",
        7: "A ParishSoft record points to a Family, Member or Ministry",
    }
    contexts = [
        finishing_context(
            checkpoint="validating",
            prepared=source is not None,
            credentials=credentials,
            source=source,
        )
        for _key, _state, credentials, source in states
    ]
    polls = answer(
        page, SETUP_FINISHING_STATUS, [finishing_status(c) for c in contexts]
    )
    page.goto(component_origin + "/setup-installation")
    page.evaluate(MARK)
    steps = "[data-finishing-step]"
    boxes = places(page, steps)
    around = places(page, ".setup-finishing-notice, .setup-cancel")
    line = page.locator(".setup-finishing-notice > .notice:not(.reserve-ghost)")
    assert line.count() == 0
    assert len(boxes) == 6
    # Every row of the list has one height, so a wrapped second row is never
    # shorter than the first (#2145).
    assert len({round(height) for _x, _y, _w, height in boxes}) == 1, boxes
    # No time since confirmation and no line under the boxes (#2152): a
    # working step shows only the shared spinner in its box.
    assert page.locator("[data-finishing] > p").count() == 0
    assert "You confirmed setup" not in page.locator("[data-finishing]").inner_text()
    for count, (key, state, _credentials, _source) in enumerate(states, start=1):
        next_poll(page, polls, count)
        has_attribute(
            page.locator(f'[data-finishing-step="{key}"]'), "data-stage-state", state
        )
        assert same_place(places(page, steps), boxes), (key, state)
        now = places(page, ".setup-finishing-notice, .setup-cancel")
        assert same_place(now, around), (key, state)
        shown = [text.strip() for text in line.all_inner_texts()]
        words = said.get(count - 1)
        assert len(shown) == (1 if words else 0), (key, state, shown)
        assert not words or shown[0].startswith(words)
        active = page.locator(f'[data-finishing-step="{key}"] > .spinner')
        assert active.count() == (1 if state == "active" else 0), (key, state)
    # The running final load, its reserved forms included, names no task.
    final = page.locator('[data-finishing-step="source"]')
    assert "1,234" in final.inner_text()
    html = final.evaluate("node => node.outerHTML")
    assert "Task reference" not in html and str(load["id"]) not in html
    assert page.evaluate(MARKED) == "kept"


def test_a_failed_box_is_no_taller_than_the_others(page, component_origin):
    """A failed box holds one short reason, so every box keeps one height and
    one width; the explanation is in the panel below (#3420)."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.goto(component_origin + "/setup-credential-rejected")
    boxes = places(page, "[data-finishing-step]")
    failed = places(page, '[data-finishing-step][data-stage-state="failed"]')
    assert len(failed) == 1
    assert same_place([box[2:] for box in boxes], [failed[0][2:]] * len(boxes)), boxes
