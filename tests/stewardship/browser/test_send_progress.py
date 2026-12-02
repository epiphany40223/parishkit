"""The Mail queue in a real browser (#1562, #413): accessible, live and quiet."""

from datetime import timedelta
from itertools import pairwise
from time import monotonic

import pytest

from .send_progress_components import (
    FINISHED,
    PAGE,
    REST_DONE,
    REST_PAGE,
    REST_PENDING_STATUS,
    REST_PREVIEW,
    REST_STATUS,
    STATUS,
    STOP_DONE,
    STOP_PAGE,
    STOP_PREVIEW,
    STOP_STATUS,
    STOP_TALLER_STATUS,
    STOPPED_STATUS,
    status,
)
from .test_in_place import MARK, MARKED, VIEWPORT, scroll_below
from .waits import visible

# Every engine, except where a test names its own.
ENGINES = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
REGION = '[data-live-status="mail-queue"]'
ANNOUNCER = '[data-live-announcer="mail-queue"]'


@ENGINES
@pytest.mark.parametrize("width", [320, 1280])
def test_progress_pages_are_accessible_at_phone_and_desktop_widths(
    page, component_origin, axe_source, width
):
    """Running and idle pages pass axe and fit the phone; only running has a bar."""
    page.set_viewport_size({"width": width, "height": 900})
    for path in (PAGE, FINISHED):
        page.goto(component_origin + path)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate(axe_source)
        assert (
            page.evaluate("""async () => (await axe.run(document, {
            runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
        })).violations.map(({id,impact}) => ({id,impact}))""")
            == []
        )
        bar = page.get_by_role("progressbar")
        if path == FINISHED:
            # No send in progress: a one-line summary, no bar.
            assert bar.count() == 0
            visible(page.get_by_text("No Family email send is in progress right now"))
        else:
            assert bar.count() == 1
            name = page.evaluate(
                "document.getElementById("
                "document.querySelector('progress').getAttribute('aria-labelledby')"
                ").textContent"
            )
            assert "emails finished" in name
        # Counts change on every poll, so the region itself never speaks.
        assert page.locator(REGION).get_attribute("aria-live") is None
        # The link line above the heading keeps only the section the menu
        # does not reach (navigation rule 11, #2143).
        why = page.get_by_role("link", name="Why sends are waiting (System health)")
        assert why.count() == 1
        # Four headline tiles and one row per kind Sent mail lists.
        tiles = page.get_by_role("list", name="Emails waiting to go out")
        assert tiles.get_by_role("listitem").count() == 4
        table = page.get_by_role("table", name="Queued emails by kind")
        assert table.locator("tbody tr").count() >= 8


@ENGINES
def test_the_running_page_follows_the_send_and_announces_only_its_end(
    page, component_origin
):
    """One poll swaps in the idle state; the announcer says so once.

    The page keeps checking after the send ends, so the next one appears.
    """
    page.goto(component_origin + PAGE)
    region = page.locator(REGION)
    assert region.get_attribute("data-live-pending") is not None
    assert region.get_attribute("data-live-interval") == "5000"
    visible(page.get_by_text("500 of 1,100 emails finished (45%)"))
    visible(page.get_by_role("link", name="1 email queued in Testing"))
    kinds = page.get_by_role("table", name="Queued emails by kind")
    top = kinds.bounding_box()["y"]
    visible(kinds.get_by_role("link", name="Initial invitation"))
    # The first rendering is not announced; nothing has changed yet.
    assert page.locator(ANNOUNCER).text_content() == ""
    # The fixture's status fragment reports the send as finished.
    from playwright.sync_api import expect

    # The page polls every 5 s; allow a few polls on a slow engine.
    expect(
        page.get_by_text("No Family email send is in progress right now")
    ).to_be_visible(timeout=20000)
    assert region.get_attribute("data-live-pending") is not None
    visible(page.get_by_text("Last send: Invitation email"))
    # The queue emptied: the other mode's line and the Kind links went, and
    # nothing moved (no layout shift): the line kept its height and every
    # kind kept its row, its name now plain text.
    assert page.get_by_role("link", name="1 email queued in Testing").count() == 0
    assert kinds.get_by_role("link").count() == 0
    assert kinds.bounding_box()["y"] == top
    assert page.get_by_role("progressbar").count() == 0
    assert (
        page.locator(ANNOUNCER).text_content() == "No Family email send is in progress."
    )
    # The page has no Technical details (#2199).
    assert page.locator(REGION + " details").count() == 0
    assert page.get_by_text("Technical details").count() == 0


@ENGINES
def test_polls_every_five_seconds_and_announces_only_quarter_changes(
    page, component_origin
):
    """A count change inside a quarter is silent; a new quarter speaks once."""
    from playwright.sync_api import expect

    from .conftest import NOW

    bodies = [
        # 530 of 1,100 (48%): new counts, same quarter as the page's 45%.
        status(NOW, sent=510, remaining=570),
        # 620 of 1,100 (56%): the 50% quarter.
        status(NOW, sent=600, remaining=480),
        status(NOW, sent=1080, remaining=0, recent=0, last_settled_at=NOW),
    ]
    polls = []

    def respond(route):
        """Answer each poll with the next state, recording when it came."""
        polls.append(monotonic())
        route.fulfill(content_type="text/html", body=bodies[min(len(polls), 3) - 1])

    page.route("**" + STATUS, respond)
    page.goto(component_origin + PAGE)
    announcer = page.locator(ANNOUNCER)
    expect(page.get_by_text("530 of 1,100 emails finished (48%)")).to_be_visible(
        timeout=10000
    )
    assert announcer.text_content() == ""
    expect(page.get_by_text("620 of 1,100 emails finished (56%)")).to_be_visible(
        timeout=10000
    )
    expect(announcer).to_have_text("Family email send in progress, 50% done.")
    expect(
        page.get_by_text("No Family email send is in progress right now")
    ).to_be_visible(timeout=10000)
    expect(announcer).to_have_text("No Family email send is in progress.")
    # A fixed 5-second pace, not the usual 2-second start and back-off; it
    # keeps checking after the send ends.
    gaps = [later - earlier for earlier, later in pairwise(polls[:3])]
    assert len(polls) >= 3 and all(4.5 <= gap < 8 for gap in gaps), gaps


# Counts each poll timer the page arms (its 5-second fixed pace, and the
# 30-second pace past its limit), so a test can wait until the page has read
# a poll's answer and scheduled the next one before it moves the clock again.
# The shared live-region ticker (liveTick, ui-v1.js) also re-arms every 5
# seconds on every page; it is not this page's poll, so it is not counted.
COUNT_ARMED_POLLS = """() => {
    const setTimeout = window.setTimeout;
    window.armedPolls = 0;
    window.slowPolls = 0;
    window.setTimeout = function (callback, delay, ...rest) {
        const ticker = callback && callback.name === "liveTick";
        if (delay === 5000 && !ticker) window.armedPolls += 1;
        if (delay === 30000) window.slowPolls += 1;
        return setTimeout.call(window, callback, delay, ...rest);
    };
}"""


@ENGINES
@pytest.mark.parametrize("jump", ["between_polls", "during_a_poll"])
def test_watching_outlasts_the_old_hour_while_the_send_progresses(
    page, component_origin, jump
):
    """The limit counts from the last change, so a long watch keeps going.

    A page opened up to an hour before a send must follow it to the end.
    Each poll that brings new counts restarts the 3-hour limit; once the
    counts stop changing for that long, the page slows to one check every
    30 seconds rather than stopping (it has no Refresh link, #1586), and
    says nothing under the region.

    The clock is paused and only moves when the test moves it, and each
    jump waits until the page has re-armed its poll timer: the page arms the
    next poll only after the previous answer arrives, so jumping earlier
    would skip that timer (#425). The ``during_a_poll`` case deliberately
    jumps 150 minutes while the fourth poll is in flight, as a computer
    waking from sleep would: the page must still check once more at its pace before it
    slows, because that answer predates the jump.
    """
    from playwright.sync_api import expect

    from .conftest import NOW
    from .waits import eventually, recorded

    polls = []
    held = []

    def respond(route):
        """New counts on the first three polls, then the same ones."""
        polls.append(monotonic())
        if jump == "during_a_poll" and len(polls) == 4:
            held.append(route)  # Answered after the clock jump below.
            return
        step = min(len(polls), 3)
        body = status(NOW, sent=480 + 10 * step, remaining=600 - 10 * step)
        route.fulfill(content_type="text/html", body=body)

    def poll(minutes, count):
        """Jump ``minutes`` ahead; the poll it fires is answered and re-armed."""
        page.clock.fast_forward(minutes * 60 * 1000)
        recorded(page, polls, count)
        eventually(page, "window.armedPolls", count)

    page.clock.install(time=NOW)
    page.clock.pause_at(NOW + timedelta(seconds=1))
    page.route("**" + STATUS, respond)
    page.goto(component_origin + PAGE)
    page.evaluate(COUNT_ARMED_POLLS)
    problem = page.locator(".live-status-problem")
    for count in (1, 2, 3):
        # Two hours after load in all, well past the old one-hour limit.
        poll(40, count)
    expect(page.get_by_text("530 of 1,100 emails finished (48%)")).to_be_visible()
    assert problem.is_hidden()
    # Unchanged counts no longer renew the limit: 40 + 150 minutes later the
    # page slows down, after one last poll at its pace that still shows no
    # change.
    if jump == "between_polls":
        poll(40, 4)
        page.clock.fast_forward(150 * 60 * 1000)
    else:
        page.clock.fast_forward(40 * 60 * 1000)
        recorded(page, polls, 4)
        page.clock.fast_forward(150 * 60 * 1000)
        held[0].fulfill(
            content_type="text/html", body=status(NOW, sent=510, remaining=570)
        )
        eventually(page, "window.armedPolls", 4)
        assert problem.is_hidden()
        page.clock.fast_forward(5000)
    recorded(page, polls, 5)
    eventually(page, "window.slowPolls", 1)
    assert page.evaluate("window.armedPolls") == 4
    # Every 30 seconds from then on, with nothing said under the region.
    page.clock.fast_forward(30 * 1000)
    recorded(page, polls, 6)
    eventually(page, "window.slowPolls", 2)
    assert problem.is_hidden()
    assert page.evaluate("window.armedPolls") == 4


# The Mail queue's real address, which a step's form posts to.
ADDRESS = "/admin/mail/queue/"
STOP_REGION = "#send-stop"
OFFER = STOP_REGION + " form.send-stop-offer button[type=submit]"
FOCUSED_HEADING = "#send-stop-heading"


@pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
def test_stop_this_send_previews_cancels_and_confirms_in_place(page, component_origin):
    """Stop this send, Cancel, Stop this send again and Confirm (#531 review).

    Each step's answer is swapped in place: the page is never reloaded (a
    mark outside every region stays), the reader's place is kept, and the
    preview and the outcome take focus at the region's heading. The preview
    warns that an invitation's reminders wait too. While the preview is
    open, a poll that would make the panel above taller is held, so the
    preview's buttons never move (UI-R-011); it arrives as soon as the
    preview is closed and the pointer has left. Cancel brings the button
    back, and polls keep it; after Confirm the panel shows the Stopped line
    at once and the polled copy of the button is gone.
    """
    from playwright.sync_api import expect

    answers = {
        "stop_preview": STOP_PREVIEW,
        "stop_cancel": STOP_PAGE,
        "stop_confirm": STOP_DONE,
    }
    bodies = {
        path: page.request.get(component_origin + path).text()
        for path in (*answers.values(), STOP_STATUS, STOP_TALLER_STATUS, STOPPED_STATUS)
    }
    posts, polls = [], []
    stopped, taller = [], []

    def answer(route):
        """Answer the Mail queue's address: the page itself, or for a step's
        POST, that step's page."""
        if route.request.method != "POST":
            route.fulfill(
                content_type="text/html; charset=utf-8", body=bodies[STOP_PAGE]
            )
            return
        action = dict(
            pair.split("=", 1) for pair in route.request.post_data.split("&")
        )["action"]
        posts.append(action)
        if action == "stop_confirm":
            stopped.append(True)
        route.fulfill(
            content_type="text/html; charset=utf-8", body=bodies[answers[action]]
        )

    def poll(route):
        """Answer each poll with the send running (with a Held line once
        ``taller``), or stopped once confirmed."""
        polls.append(monotonic())
        running = STOP_TALLER_STATUS if taller else STOP_STATUS
        route.fulfill(
            content_type="text/html; charset=utf-8",
            body=bodies[STOPPED_STATUS if stopped else running],
        )

    page.route("**" + ADDRESS, answer)
    page.route("**" + STOP_STATUS, poll)
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + ADDRESS)
    page.evaluate(MARK)
    offset = scroll_below(page, OFFER)
    region = page.locator(STOP_REGION)

    def kept_place():
        """No reload and no scroll jump since the page was opened."""
        assert page.evaluate(MARKED) == "kept"
        assert abs(page.evaluate("window.scrollY") - offset) < 40

    def focused_heading():
        """The region's heading takes focus once the answer is swapped in."""
        try:
            # expect() polls without eval, which the CSP blocks.
            expect(page.locator(FOCUSED_HEADING)).to_be_focused(timeout=3000)
        except Exception:
            focused = page.evaluate("document.activeElement?.outerHTML?.slice(0, 200)")
            raise AssertionError(f"focus is on {focused}") from None

    def next_poll():
        """Wait for the page's next poll (every 5 s), and for its swap."""
        seen = len(polls)
        deadline = monotonic() + 15
        while len(polls) == seen and monotonic() < deadline:
            page.wait_for_timeout(250)
        assert len(polls) > seen, "the page did not poll"
        page.wait_for_timeout(500)

    page.locator(OFFER).click()
    preview = region.locator("[data-stop-preview]")
    visible(preview)
    visible(
        preview.get_by_text(
            "Their reminders also wait until the invitation reaches them.",
            exact=False,
        )
    )
    focused_heading()
    kept_place()
    # A poll that would make the panel taller (a Held line comes) is held
    # while the preview is open, even with the pointer elsewhere, so the
    # preview's buttons stay where they are.
    held = page.locator("#mail-queue dt", has_text="Held: invitation failed")
    buttons = preview.locator("button")

    def places():
        """Where the preview's buttons are in the page."""
        return buttons.evaluate_all(
            "nodes => nodes.map(node => node.getBoundingClientRect().top"
            " + window.scrollY)"
        )

    before = places()
    page.mouse.move(1, 1)
    taller.append(True)
    next_poll()
    assert places() == before
    expect(held).to_have_count(0)
    # Closing the preview, with the pointer off the region, brings the held
    # update in without waiting for the next poll.
    preview.get_by_role("button", name="Cancel").click()
    expect(preview).to_have_count(0)
    visible(page.locator(OFFER))
    kept_place()
    page.mouse.move(1, 1)
    visible(held)
    # The pointer over the button holds a poll that would move it (the Held
    # line going), until the pointer leaves: then it is checked at once.
    page.locator(OFFER).hover()
    taller.clear()
    next_poll()
    visible(held)
    seen = len(polls)
    page.mouse.move(1, 1)
    expect(held).to_have_count(0, timeout=2000)
    assert len(polls) > seen
    kept_place()
    # A poll keeps the button: the send can still be stopped.
    next_poll()
    visible(page.locator(OFFER))
    page.locator(OFFER).click()
    visible(preview)
    preview.get_by_role("button", name="Stop this send").click()
    visible(region.locator("[data-stop-done]"))
    focused_heading()
    assert page.evaluate(MARKED) == "kept"
    # The confirmation redrew the panel above: its Stopped line shows at
    # once, and the outcome is still where the reader is.
    visible(page.locator("#mail-queue [data-send-stopped]"))
    assert region.locator("[data-stop-done]").evaluate(
        "node => { const box = node.getBoundingClientRect();"
        " return box.top >= 0 && box.bottom <= innerHeight; }"
    )
    assert posts == ["stop_preview", "stop_cancel", "stop_preview", "stop_confirm"]
    expect(page.locator(OFFER)).to_have_count(0)
    # The polled copy of the button is empty now: no button comes back.
    next_poll()
    expect(page.locator(OFFER)).to_have_count(0)
    visible(region.locator("[data-stop-done]"))


REST_OFFER = STOP_REGION + " form.send-rest-offer button[type=submit]"


@pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
def test_send_to_the_rest_previews_cancels_and_confirms_in_place(
    page, component_origin
):
    """Send to the rest, Cancel, Send to the rest again and confirm (#2546).

    As Stop this send's steps: each answer is swapped in place, the page is
    never reloaded, the reader's place is kept, and the preview and the
    outcome take focus at the region's heading. The preview counts the
    Families who get it now and promises no repeat to those who already got
    it; its confirm button names the count. Cancel brings the button back,
    and polls keep it; after the confirmation the change waits for the
    installer, so the polled copy of the button is gone.
    """
    from playwright.sync_api import expect

    answers = {
        "rest_preview": REST_PREVIEW,
        "rest_cancel": REST_PAGE,
        "rest_confirm": REST_DONE,
    }
    bodies = {
        path: page.request.get(component_origin + path).text()
        for path in (*answers.values(), REST_STATUS, REST_PENDING_STATUS)
    }
    posts, polls, confirmed = [], [], []

    def answer(route):
        """Answer the Mail queue's address: the page itself, or for a step's
        POST, that step's page."""
        if route.request.method != "POST":
            route.fulfill(
                content_type="text/html; charset=utf-8", body=bodies[REST_PAGE]
            )
            return
        action = dict(
            pair.split("=", 1) for pair in route.request.post_data.split("&")
        )["action"]
        posts.append(action)
        if action == "rest_confirm":
            confirmed.append(True)
        route.fulfill(
            content_type="text/html; charset=utf-8", body=bodies[answers[action]]
        )

    def poll(route):
        """Answer each poll with the stopped send, offered until confirmed."""
        polls.append(monotonic())
        route.fulfill(
            content_type="text/html; charset=utf-8",
            body=bodies[REST_PENDING_STATUS if confirmed else REST_STATUS],
        )

    page.route("**" + ADDRESS, answer)
    page.route("**" + REST_STATUS, poll)
    page.set_viewport_size(VIEWPORT)
    page.goto(component_origin + ADDRESS)
    page.evaluate(MARK)
    offset = scroll_below(page, REST_OFFER)
    region = page.locator(STOP_REGION)

    def kept_place():
        """No reload and no scroll jump since the page was opened."""
        assert page.evaluate(MARKED) == "kept"
        assert abs(page.evaluate("window.scrollY") - offset) < 40

    def focused_heading():
        """The region's heading takes focus once the answer is swapped in."""
        expect(page.locator(FOCUSED_HEADING)).to_be_focused(timeout=3000)
        expect(page.locator(FOCUSED_HEADING)).to_have_text("Send to the rest")

    def next_poll():
        """Wait for the page's next poll (every 5 s), and for its swap."""
        seen = len(polls)
        deadline = monotonic() + 15
        while len(polls) == seen and monotonic() < deadline:
            page.wait_for_timeout(250)
        assert len(polls) > seen, "the page did not poll"
        page.wait_for_timeout(500)

    expect(page.locator(OFFER)).to_have_count(0)
    page.locator(REST_OFFER).click()
    preview = region.locator("[data-rest-preview]")
    visible(preview)
    visible(preview.get_by_text("Families who get it now: 590.", exact=False))
    visible(
        preview.get_by_text(
            "Families who already got it are not emailed again.", exact=False
        )
    )
    focused_heading()
    kept_place()
    preview.get_by_role("button", name="Cancel").click()
    expect(preview).to_have_count(0)
    visible(page.locator(REST_OFFER))
    kept_place()
    # A poll keeps the button: the send can still be sent to the rest.
    page.mouse.move(1, 1)
    next_poll()
    visible(page.locator(REST_OFFER))
    page.locator(REST_OFFER).click()
    visible(preview)
    preview.get_by_role("button", name="Send to 590 Families").click()
    done = region.locator("[data-rest-done]")
    visible(done)
    focused_heading()
    assert page.evaluate(MARKED) == "kept"
    visible(done.get_by_role("link", name="See the change's status"))
    assert done.evaluate(
        "node => { const box = node.getBoundingClientRect();"
        " return box.top >= 0 && box.bottom <= innerHeight; }"
    )
    assert posts == ["rest_preview", "rest_cancel", "rest_preview", "rest_confirm"]
    expect(page.locator(REST_OFFER)).to_have_count(0)
    # The polled copy of the button is empty while the change waits.
    next_poll()
    expect(page.locator(REST_OFFER)).to_have_count(0)
    visible(done)


@pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
@pytest.mark.parametrize("width", [320, 1280])
def test_send_to_the_rest_passes_axe_and_fits_the_phone(
    page, component_origin, axe_source, width
):
    """The offer, the preview and the outcome of Send to the rest (#2546)
    pass axe and fit a phone's width."""
    page.set_viewport_size({"width": width, "height": 900})
    for path in (REST_PAGE, REST_PREVIEW, REST_DONE):
        page.goto(component_origin + path)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate(axe_source)
        assert (
            page.evaluate("""async () => (await axe.run(document, {
            runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
        })).violations.map(({id,impact}) => ({id,impact}))""")
            == []
        ), path
