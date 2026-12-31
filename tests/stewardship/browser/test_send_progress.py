"""The Mail queue in a real browser (#1562, #413): accessible, live and quiet."""

from datetime import timedelta
from itertools import pairwise
from time import monotonic

import pytest

from .send_progress_components import (
    FINISHED,
    IDLE_STATES,
    PAGE,
    PAUSED_PAGE,
    PAUSED_STATUS,
    PREPARE_FAILED_PAGE,
    PREPARE_FAILED_STATUS,
    PREPARING_PAGE,
    REST_BLOCKED,
    REST_DONE,
    REST_NONE,
    REST_OFFERS,
    REST_PAGE,
    REST_PENDING_STATUS,
    REST_PREVIEW,
    REST_REFUSED,
    REST_STATUS,
    SEND_STATES,
    STATUS,
    STOP_DONE,
    STOP_PAGE,
    STOP_PREVIEW,
    STOP_STATUS,
    STOP_TALLER_STATUS,
    STOPPED_STATUS,
    status,
)
from .test_components import axe_violations
from .test_in_place import MARK, MARKED, VIEWPORT, scroll_below
from .test_signed_out_page import signed_in
from .waits import eventually, has_text, same_place, visible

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
def test_a_check_that_hangs_is_ended_and_the_page_goes_on(page, component_origin):
    """A check with no answer for a minute is ended and the page says so; the
    next one gets two minutes and the one after that four, so slow work still
    gets its answer. One that works brings the page up to date, and the limit
    is a minute again (#3781). The clock is paused, so it moves only when the
    test moves it."""
    from playwright.sync_api import expect

    from .conftest import NOW
    from .waits import eventually, recorded

    asked, ended = [], []

    def respond(route):
        """Answer the fourth check only. Each is marked automatic, so an
        ended one loses no new session cookie (#3991)."""
        assert route.request.headers.get("x-parishkit-read") == "passive"
        asked.append(route)
        if len(asked) == 4:
            route.fulfill(
                content_type="text/html", body=status(NOW, sent=600, remaining=480)
            )

    def warned(message):
        """Keep each console line that says a check was ended."""
        if "ended a check" in message.text:
            ended.append(message.text)

    page.on("console", warned)
    page.clock.install(time=NOW)
    page.clock.pause_at(NOW + timedelta(seconds=1))
    page.route("**" + STATUS, respond)
    page.goto(component_origin + PAGE)
    page.evaluate(COUNT_ARMED_POLLS)
    problem = page.locator(".live-status-problem")
    page.clock.run_for(5_000)
    recorded(page, asked, 1)
    for count, seconds in enumerate((60, 120, 240), start=1):
        # Nothing else is asked while a check is open and within its limit.
        page.clock.run_for((seconds - 1) * 1000)
        assert page.evaluate("window.armedPolls") == count - 1
        assert len(asked) == count
        if count == 1:
            expect(problem).to_be_hidden()
        page.clock.run_for(1_000)
        eventually(page, "window.armedPolls", count)
        recorded(page, ended, count)
        assert f"limit {seconds * 1000} ms" in ended[-1]
        expect(problem).to_have_text("Couldn't check for updates — retrying.")
        page.clock.run_for(5_000)
        recorded(page, asked, count + 1)
    expect(page.get_by_text("620 of 1,100 emails finished (56%)")).to_be_visible()
    expect(problem).to_be_hidden()
    eventually(page, "window.armedPolls", 4)
    # The limit starts over after a check that worked.
    page.clock.run_for(5_000)
    recorded(page, asked, 5)
    page.clock.run_for(60_000)
    recorded(page, ended, 4)
    assert "limit 60000 ms" in ended[-1]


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
    waking from sleep would. The jump also runs out that check's own limit
    (#3781), so it is ended and the page says it is retrying; since it was sent
    before the jump, the page still checks once more at its pace before it
    slows.
    """
    from playwright.sync_api import expect

    from .conftest import NOW
    from .waits import eventually, recorded

    polls = []

    def respond(route):
        """New counts on the first three polls, then the same ones."""
        polls.append(monotonic())
        if jump == "during_a_poll" and len(polls) == 4:
            return  # Never answered: the clock jump below ends it.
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
    # Still signed in, however long the watch, or the page would be hidden and
    # its polls would rest (#4061).
    code, answer = signed_in(minutes=240)
    page.route(
        "**/admin/session/status",
        lambda route: route.fulfill(status=code, json=answer),
    )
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
        eventually(page, "window.armedPolls", 4)
        expect(problem).to_have_text("Couldn't check for updates — retrying.")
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
            "Reminders whose time passes before the invitation reaches them "
            "are skipped for those Families.",
            exact=False,
        )
    )
    # Each number says what it counts: 0 here is not "no Family misses out".
    unplanned = "Families with no email planned yet: 0."
    visible(preview.get_by_text(unplanned, exact=True))
    # The emails still tried at a second address are counted too (#4139).
    visible(preview.locator('[data-stop-count="retrying"]'))
    focused_heading()
    kept_place()
    # A poll that would make the panel taller (a Held line comes) is held
    # while the preview is open, even with the pointer elsewhere, so the
    # preview's buttons stay where they are.
    held = page.locator("#mail-queue dt", has_text="Held: earlier email not sent")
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


@ENGINES
@pytest.mark.parametrize("width", [320, 1280])
def test_the_preparation_states_pass_axe_and_fit_the_phone(
    page, component_origin, axe_source, width
):
    """Preparing mail after going live, and its failure (#3724)."""
    page.set_viewport_size({"width": width, "height": 900})
    for path in (PREPARING_PAGE, PREPARE_FAILED_PAGE):
        page.goto(component_origin + path)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate(axe_source)
        assert (
            page.evaluate("""async () => (await axe.run(document, {
            runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
        })).violations.map(({id,impact}) => ({id,impact}))""")
            == []
        )


# The state line's reserved room: its height, and where what follows it is:
# the rest of the panel, or with no send in progress what is under the panel.
STATE_SLOT = """() => {
  const slot = document.querySelector('#send-progress .send-state');
  const next = slot.nextElementSibling || document.querySelector('#send-stop');
  return {height: slot.getBoundingClientRect().height,
          next: next.getBoundingClientRect().top + scrollY};
}"""


@ENGINES
@pytest.mark.parametrize(
    "width", [320, 384, 385, 390, 448, 449, 640, 641, 959, 960, 1280]
)
def test_the_send_panels_state_line_is_one_height_in_every_state(
    page, component_origin, width
):
    """No layout shift (UI-R-011, #3724): the state line's room is the same
    height in every state, on either side of each breakpoint (24rem, 28rem,
    40rem) and of the sidebar's (60rem), so nothing below it moves when the
    state changes."""
    page.set_viewport_size({"width": width, "height": 900})
    for states in (SEND_STATES, IDLE_STATES):
        drawn = {}
        for state, path in states.items():
            page.goto(component_origin + path)
            drawn[state] = page.evaluate(STATE_SLOT)
        for part in ("height", "next"):
            assert len({round(slot[part], 1) for slot in drawn.values()}) == 1, drawn


@ENGINES
@pytest.mark.parametrize("width", [320, 1280])
def test_the_preparations_states_move_nothing_under_the_pointer(
    page, component_origin, width
):
    """No layout shift (UI-R-011, #3724): sending starts, and a failure
    comes, in the preparing line's own room. The page's hold still keeps the
    failure back while the pointer is over the controls below the panel."""
    from playwright.sync_api import expect

    page.set_viewport_size({"width": width, "height": 900})
    button = page.locator(STOP_REGION + " form.send-stop-offer button")

    def top():
        """Where Stop this send's button is in the page."""
        return button.evaluate(
            "node => node.getBoundingClientRect().top + window.scrollY"
        )

    page.goto(component_origin + STOP_PAGE)
    sending = top()
    failed = page.request.get(component_origin + PREPARE_FAILED_STATUS).text()
    polls = []

    def poll(route):
        """The next poll finds that the preparation failed."""
        polls.append(True)
        route.fulfill(content_type="text/html; charset=utf-8", body=failed)

    page.route("**" + STOP_STATUS, poll)
    page.goto(component_origin + PREPARING_PAGE)
    assert abs(top() - sending) < 1
    button.hover()
    deadline = monotonic() + 15
    while not polls and monotonic() < deadline:
        page.wait_for_timeout(250)
    assert polls, "the page did not poll"
    page.wait_for_timeout(500)
    notice = page.locator('[data-mail-preparation="failed"]')
    expect(notice).to_have_count(0)
    assert abs(top() - sending) < 1
    page.mouse.move(1, 1)
    visible(notice.get_by_role("link", name="Production activation"))
    assert abs(top() - sending) < 1
    expect(page.locator(ANNOUNCER)).to_have_text("Preparing mail failed.")


REST_OFFER = STOP_REGION + " form.send-rest-offer button[type=submit]"
REST_BUTTON = "#send-rest-button"


@pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
def test_send_to_the_rest_previews_keeps_it_stopped_and_confirms_in_place(
    page, component_origin
):
    """Send to the rest, Keep it stopped, Send to the rest again and confirm
    (#2546, #2551).

    As Stop this send's steps: each answer is swapped in place, the page is
    never reloaded and the reader's place is kept. The preview takes focus
    at its heading and gives its context and count; See the email opens
    after the buttons without moving them. Keep it stopped returns focus to
    the offer line's button, and polls keep it. The confirmation's outcome
    has its own heading, which takes focus, and says it is recorded; then
    the offer line says Send to the rest is being applied, with no button.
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

    def focused_heading(name="Send to the rest"):
        """The region's heading takes focus once the answer is swapped in."""
        expect(page.locator(FOCUSED_HEADING)).to_be_focused(timeout=3000)
        expect(page.locator(FOCUSED_HEADING)).to_have_text(name)

    def next_poll():
        """Wait for the page's next poll (every 5 s), and for its swap."""
        seen = len(polls)
        deadline = monotonic() + 15
        while len(polls) == seen and monotonic() < deadline:
            page.wait_for_timeout(250)
        assert len(polls) > seen, "the page did not poll"
        page.wait_for_timeout(500)

    expect(page.locator(OFFER)).to_have_count(0)
    visible(region.get_by_text("590 Families not reached.", exact=False))
    page.locator(REST_OFFER).click()
    preview = region.locator("[data-rest-preview]")
    visible(preview)
    visible(preview.get_by_text("412 Families got it before the stop.", exact=False))
    visible(
        preview.get_by_text(
            "Families who get it: 590 (the 588 the stop skipped and 2 whose "
            "email failed).",
            exact=False,
        )
    )
    visible(
        preview.get_by_text(
            "Families who already got it are not emailed again.", exact=False
        )
    )
    visible(preview.get_by_text("Nothing is sent until you choose", exact=False))
    focused_heading()
    kept_place()
    # See the email opens below the buttons, so they stay where they were.
    confirm = preview.get_by_role("button", name="Send to 590 Families")
    # In page coordinates: clicking the disclosure may scroll it into view.
    where = "node => { const box = node.getBoundingClientRect();" + (
        " return [box.left + scrollX, box.top + scrollY]; }"
    )
    before = confirm.evaluate(where)
    preview.get_by_text("See the email", exact=True).click()
    visible(preview.get_by_text("A sample with made-up Family details.", exact=False))
    assert confirm.evaluate(where) == before
    preview.get_by_role("button", name="Keep it stopped").click()
    expect(preview).to_have_count(0)
    visible(page.locator(REST_OFFER))
    expect(page.locator(REST_BUTTON)).to_be_focused(timeout=3000)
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
    focused_heading("Send to the rest recorded")
    assert page.evaluate(MARKED) == "kept"
    visible(
        done.get_by_text("Send to the rest recorded for 590 Families.", exact=False)
    )
    visible(done.get_by_role("link", name="See the change's status"))
    assert done.evaluate(
        "node => { const box = node.getBoundingClientRect();"
        " return box.top >= 0 && box.bottom <= innerHeight; }"
    )
    assert posts == ["rest_preview", "rest_cancel", "rest_preview", "rest_confirm"]
    expect(page.locator(REST_OFFER)).to_have_count(0)
    # While the change waits the line says so, with no button, poll or not.
    pending = region.get_by_text("Send to the rest is being applied", exact=False)
    visible(pending)
    next_poll()
    expect(page.locator(REST_OFFER)).to_have_count(0)
    visible(pending)
    visible(done)


def answered_polls(page, origin, address, first):
    """Answer the polls of ``address`` with the fragment named in the returned
    dict's ``now`` (``first`` at first); its ``next`` waits for one more poll
    and for its swap."""
    state, seen = {"now": first}, []

    def poll(route):
        """The status as the test has it now."""
        seen.append(monotonic())
        body = page.request.get(origin + state["now"]).text()
        route.fulfill(content_type="text/html; charset=utf-8", body=body)

    def following():
        """Wait for the next poll (every 5 s), and for its swap."""
        count, deadline = len(seen), monotonic() + 15
        while len(seen) == count and monotonic() < deadline:
            page.wait_for_timeout(250)
        assert len(seen) > count, "the page did not poll"
        page.wait_for_timeout(500)

    page.route("**" + address, poll)
    state["next"] = following
    return state


@ENGINES
def test_the_panel_follows_the_new_send_under_a_resting_mouse(page, component_origin):
    """#4450: after Send to the rest is confirmed nothing under the mouse can be
    pressed, so the panel shows the new send while the mouse rests there, and
    goes on when Stop this send comes. Once the mouse moves to that button the
    panel waits again, until it leaves (UI-R-011)."""
    from playwright.sync_api import expect

    page.set_viewport_size(VIEWPORT)
    polls = answered_polls(page, component_origin, REST_STATUS, STOP_STATUS)
    page.goto(component_origin + REST_DONE)
    # Its first words, not the link that follows them.
    page.locator("[data-rest-done]").hover(position={"x": 4, "y": 6})
    expect(page.locator(OFFER)).to_have_count(0)
    polls["next"]()
    visible(page.locator("#mail-queue").get_by_text("emails finished", exact=False))
    visible(page.locator(OFFER))
    held = page.locator("#mail-queue dt", has_text="Held: earlier email not sent")
    polls["now"] = STOP_TALLER_STATUS
    polls["next"]()
    visible(held)
    page.locator(OFFER).hover()
    polls["now"] = STOP_STATUS
    polls["next"]()
    visible(held)
    page.mouse.move(1, 1)
    expect(held).to_have_count(0, timeout=3000)


@ENGINES
@pytest.mark.parametrize("width", [320, 1366])
def test_the_pause_notice_follows_the_page_in_place(
    page, component_origin, axe_source, width
):
    """#4450: once mail was resumed elsewhere, the notice above an open Mail
    queue says so in its own room, and again when a new pause begins."""
    page.set_viewport_size({"width": width, "height": 768})
    polls = answered_polls(page, component_origin, STOP_STATUS, PAUSED_STATUS)
    page.goto(component_origin + PAUSED_PAGE)
    notice = page.locator('[aria-labelledby="delivery-paused-title"]')
    parts = (notice, notice.locator(".notice-action"), page.locator("main h1"))

    def places():
        """The notice, its link and what follows it, on the page."""
        return [
            value
            for part in parts
            for value in part.evaluate(
                "node => { const box = node.getBoundingClientRect();"
                " return [box.left + scrollX, box.top + scrollY, box.height]; }"
            )
        ]

    # A check that finds mail still paused changes nothing.
    polls["next"]()
    visible(notice.get_by_text("Checking the wording", exact=False))
    before = places()
    body = notice.locator(".notice-body")
    polls["now"] = STOP_STATUS
    polls["next"]()
    has_text(body, "Live campaign email delivery is no longer paused.")
    assert same_place(places(), before)
    assert axe_violations(page, axe_source) == []
    polls["now"] = PAUSED_STATUS
    polls["next"]()
    has_text(body, "Live campaign email delivery is paused.")
    assert same_place(places(), before)


@ENGINES
def test_the_panel_goes_on_where_send_to_the_rest_was_pressed(page, component_origin):
    """#4450: the mouse presses Send to N Families and never moves again. The
    confirmation makes the page shorter, so the region slides under the mouse and
    the panel is drawn afresh; its checks show the new send and go on when Stop
    this send comes, also after a move at the same place, which a browser may
    send by itself. The wheel turned there counts as going for that button, so
    the panel then waits."""
    bodies = {
        method: page.request.get(component_origin + path).text()
        for method, path in (("GET", REST_PREVIEW), ("POST", REST_DONE))
    }

    def answer(route):
        """The page with its open preview, and the confirmation's answer."""
        route.fulfill(
            content_type="text/html; charset=utf-8", body=bodies[route.request.method]
        )

    page.route("**" + ADDRESS, answer)
    page.set_viewport_size(VIEWPORT)
    polls = answered_polls(page, component_origin, REST_STATUS, STOP_STATUS)
    page.goto(component_origin + ADDRESS)
    # WebKit sends such a move by itself at once, the others none: hold its own
    # back, so that in every engine the one below is the first since the press.
    page.evaluate("""() => {
      window.addEventListener("pointerup", (event) => {
        window.pressedAt = [event.clientX, event.clientY];
      }, true);
      window.addEventListener("pointermove", (event) => {
        if (window.pressedAt && event.isTrusted) event.stopImmediatePropagation();
      }, true);
    }""")
    page_end = "window.scrollTo(0, document.documentElement.scrollHeight)"
    page.evaluate(page_end)
    page.get_by_role("button", name="Send to 590 Families").click()
    visible(page.locator("[data-rest-done]"))
    over = f"document.querySelector('{STOP_REGION}').matches(':hover')"
    eventually(page, over, True)
    polls["next"]()
    visible(page.locator(OFFER))
    eventually(page, over, True)
    page.evaluate("""() => {
      const [clientX, clientY] = window.pressedAt;
      document.elementFromPoint(clientX, clientY).dispatchEvent(
        new PointerEvent("pointermove", { clientX, clientY, bubbles: true }));
    }""")
    held = page.locator("#mail-queue dt", has_text="Held: earlier email not sent")
    polls["now"] = STOP_TALLER_STATUS
    polls["next"]()
    visible(held)
    # The taller panel may have pushed the region from under the mouse.
    page.evaluate(page_end)
    eventually(page, over, True)
    page.evaluate(
        "document.body.dispatchEvent(new WheelEvent('wheel', {bubbles: true}))"
    )
    polls["now"] = STOP_STATUS
    polls["next"]()
    visible(held)


@ENGINES
def test_a_pressed_mouse_button_holds_the_panel(page, component_origin):
    """#4450: nothing is replaced under a mouse button that is held down; the
    update comes once it is released."""
    from playwright.sync_api import expect

    page.set_viewport_size(VIEWPORT)
    polls = answered_polls(page, component_origin, STOP_STATUS, STOP_TALLER_STATUS)
    page.goto(component_origin + STOP_PAGE)
    page.locator("#send-progress-heading").hover()
    page.mouse.down()
    held = page.locator("#mail-queue dt", has_text="Held: earlier email not sent")
    polls["next"]()
    expect(held).to_have_count(0)
    page.mouse.up()
    polls["next"]()
    visible(held)


@pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
@pytest.mark.parametrize("width", [320, 1280])
def test_send_to_the_rest_passes_axe_and_fits_the_phone(
    page, component_origin, axe_source, width
):
    """The offer line in every state, the preview, each preview with nothing
    to confirm, the outcome and a refusal of Send to the rest (#2546) pass
    axe and fit a phone's width; an unavailable button names its reason."""
    page.set_viewport_size({"width": width, "height": 900})
    paths = (
        REST_PAGE,
        REST_PREVIEW,
        REST_DONE,
        REST_REFUSED,
        REST_NONE,
        *REST_OFFERS.values(),
        *REST_BLOCKED.values(),
    )
    for path in paths:
        page.goto(component_origin + path)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate(axe_source)
        assert (
            page.evaluate("""async () => (await axe.run(document, {
            runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
        })).violations.map(({id,impact}) => ({id,impact}))""")
            == []
        ), path
    for state, path in REST_OFFERS.items():
        page.goto(component_origin + path)
        button = page.locator(REST_BUTTON)
        if state == "pending":
            assert button.count() == 0
            continue
        assert button.get_attribute("aria-disabled") == "true"
        assert button.get_attribute("aria-describedby") == "send-rest-reason"
    for path in REST_BLOCKED.values():
        page.goto(component_origin + path)
        preview = page.locator("[data-rest-preview]")
        assert preview.locator("input[name=token]").count() == 0
        visible(preview.get_by_role("button", name="Keep it stopped"))


# The offer line in every state: no stopped send, ready, then each other
# state (being applied, another change waits, not due yet, still sending,
# not sure it arrived, nobody left, the first-minute rule).
REST_LINES = {"none": REST_NONE, "ready": REST_PAGE, **REST_OFFERS}
# The slot's height and its top on the page.
SLOT = """() => {
  const slot = document.querySelector('#send-stop [data-rest-slot]');
  const box = slot.getBoundingClientRect();
  return {height: box.height, top: box.top + scrollY};
}"""


def slot_in_each_state(page, origin, font="100%"):
    """The offer line's slot in each of REST_LINES, with the root text size
    ``font``.

    200% set inline on the root stands in for a reader's larger default
    text only roughly: rem in a media query is the browser's default size,
    not the root's, so the slot's reserved lines still follow the window's
    breakpoints at their default-size widths. The top-never-moves check
    holds whatever the reservation is, so the stand-in is enough for it.
    """
    drawn = {}
    for state, path in REST_LINES.items():
        page.goto(origin + path)
        page.evaluate(f"document.documentElement.style.fontSize = '{font}'")
        drawn[state] = page.evaluate(SLOT)
    return drawn


@ENGINES
@pytest.mark.parametrize(
    "width", [320, 352, 353, 390, 416, 417, 480, 481, 640, 641, 960, 1280]
)
def test_the_offer_lines_space_is_one_height_in_every_state(
    page, component_origin, width
):
    """No layout shift (UI-R-011, #2956): at the default text size the offer
    line's space is the same height in every state, at a phone's width and
    on either side of each breakpoint (22rem, 26rem, 30rem, 40rem) as at a
    laptop's, so its coming, going or changing state moves nothing, not
    even the site footer below it. Measured in Linux's wide DejaVu font,
    with the widest times the line shows; the changing, notdue and rule
    states have the longest words, so they wrap the most."""
    page.set_viewport_size({"width": width, "height": 900})
    drawn = slot_in_each_state(page, component_origin)
    assert len({round(slot["height"], 1) for slot in drawn.values()}) == 1, drawn
    assert len({round(slot["top"], 1) for slot in drawn.values()}) == 1, drawn


@ENGINES
@pytest.mark.parametrize("width", [320, 1280])
def test_larger_text_moves_nothing_above_the_offer_line(page, component_origin, width):
    """With 200% text the words wrap further than the space reserves (a
    reservation for them would be mostly blank at the default size), so the
    line's height still changes with its state (#2956), but only its bottom
    edge moves: the line's top, and so everything above it, stays put."""
    page.set_viewport_size({"width": width, "height": 900})
    drawn = slot_in_each_state(page, component_origin, "200%")
    assert len({round(slot["top"], 1) for slot in drawn.values()}) == 1, drawn
