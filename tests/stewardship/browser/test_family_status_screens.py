"""The Family form's status screens (#3086, F-04, F-05 and F-16 of #3079).

The session-ending warning in the bar along the screen's bottom, with Stay
signed in; the session-ended screen with its reason and Sign in again; and
the load-failure screen with Try again. The real family.html, family-v1.js
and family-session-v1.js, with the form's boundary answered by routes and
the browser clock moved forward (the parishioner-portal spec, "Form state
and navigation"; UI-R-003, UI-R-011, UI-R-022).
"""

import re
from datetime import timedelta

import pytest

from .conftest import NOW
from .test_components import axe_violations
from .test_dark_scheme import family_leftovers
from .test_family_maintenance import MAINTENANCE
from .test_family_remaining_pages import at_end
from .test_family_response import expect, form_payload, prepare, show
from .waits import eventually, recorded

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The fixture page's idle deadline is an hour after NOW, its four-hour
# limit four hours after; the warning shows five minutes before the nearer.
WARNED = 56 * 60 * 1000
# A little longer than the press guard: a press inside the warning's box
# within half a second after it appears or closes is ignored (#3086).
GUARD = 600
IDLE_WORDS = (
    "You'll be signed out in 4 minutes unless you keep working. "
    "Your answers aren't sent until you submit."
)
# What the polite status says: also how to stay signed in (#4229).
SPOKEN_WORDS = (
    f"{IDLE_WORDS} To stay signed in, choose “Stay signed in” near the end of the page."
)
STAY_ERROR = "Your session couldn't be extended. Check your connection, then try again."
WORKING = "Keeping you signed in…"
LIMIT_WORDS = (
    "You'll be signed out in 4 minutes, when your session reaches its "
    "four-hour limit. Your answers aren't sent until you submit."
)
UNSENT = "Answers you had not submitted were not saved."
REASONS = {
    "idle": "You were signed out after an hour without activity.",
    "limit": "Your session reached its four-hour limit, so you were signed out.",
    "other": (
        "A response may have been submitted, or you may have signed out or "
        "signed in again, in another tab or window."
    ),
}


def box(locator):
    """``locator``'s box in the viewport, rounded to whole pixels."""
    return {key: round(value) for key, value in locator.bounding_box().items()}


def fits(page):
    """Nothing scrolls sideways at this width."""
    return page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def first_name(page):
    """Open the Member page, long enough to scroll on a phone, and return its
    first field."""
    return show(page, page.get_by_label("First name (required)"))


def warned(page, at=WARNED):
    """Run the clock to ``at`` (four minutes before the idle deadline) and
    past the press guard; return the warning, shown."""
    page.clock.fast_forward(at)
    warning = page.locator("#session-warning")
    expect(warning).to_be_visible()
    page.clock.fast_forward(GUARD)
    return warning


def idle_words(count):
    """The idle warning's words with ``count`` minutes left."""
    return IDLE_WORDS.replace("4 minutes", f"{count} minutes")


def centre(locator):
    """The middle of ``locator``'s box, for a mouse press there."""
    shown = locator.bounding_box()
    return shown["x"] + shown["width"] / 2, shown["y"] + shown["height"] / 2


def keepalive(page, reply):
    """Answer the keepalive with ``reply`` and return the requests it got.

    Routed once the warning shows: the clicks that open the Member page count
    as activity, so the page's own keepalive, five minutes after it opened,
    reaches the fixture server before then and changes nothing.
    """
    requests = []

    def answer(route):
        """Record the empty activity claim, then answer it."""
        requests.append(route.request)
        reply(route)

    page.route("**/family/keepalive", answer)
    return requests


def with_limit(page, origin, minutes, *, assisted=False):
    """Serve the form page with its four-hour limit ``minutes`` after NOW,
    so that limit, not the idle deadline, is the nearer one. ``assisted``
    serves the page of a session Open form started (#3096)."""
    limit = (NOW + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")

    def serve(route):
        """The real page with only its absolute deadline moved."""
        response = route.fetch()
        body = re.sub(
            r'data-absolute-deadline="[^"]*"',
            f'data-absolute-deadline="{limit}"',
            response.text(),
        )
        route.fulfill(response=response, body=body)

    page.route(origin + "/family" + ("-assisted" if assisted else ""), serve)


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_the_warning_shows_above_the_buttons_wherever_the_family_is(
    page, component_origin, width
):
    """F-04: the warning is in view at the scrolled place, just above the
    button row, and nothing on the page or in the row moves (UI-R-011)."""
    page.set_viewport_size({"width": width, "height": 640})
    prepare(page, component_origin)
    field = first_name(page)
    page.evaluate("window.scrollTo(0, 300)")
    nav = page.locator(".family-nav")
    following = page.get_by_role("button", name="Next", exact=True)
    before = (box(field), box(following), box(nav), page.evaluate("scrollY"))
    warning = warned(page)
    expect(warning).to_have_text(re.compile(re.escape(IDLE_WORDS)))
    stay = warning.get_by_role("button", name="Stay signed in")
    expect(stay).to_be_visible()
    # Nothing moved: not the field, not the buttons, not the scroll place.
    assert (box(field), box(following), box(nav), page.evaluate("scrollY")) == before
    # In view, wholly, just above the row, and inside the window's width.
    shown, row = box(warning), box(nav)
    assert shown["y"] >= 0 and shown["y"] + shown["height"] <= row["y"] + 1
    assert shown["x"] >= 0 and shown["x"] + shown["width"] <= width
    assert box(stay)["height"] >= 44
    assert fits(page)
    # The polite status speaks them too; the warning takes no focus.
    announce = page.locator("[data-session-announce]")
    expect(announce).to_have_attribute("role", "status")
    expect(announce).to_have_text(SPOKEN_WORDS)
    expect(stay).not_to_be_focused()
    # The page's scroll padding grows with the bar, so focus clears it.
    padding = page.evaluate(
        "parseFloat(getComputedStyle(document.documentElement).scrollPaddingBottom)"
    )
    assert padding >= row["height"] + shown["height"]


def test_stay_signed_in_extends_the_session(page, component_origin):
    """Stay signed in sends the empty keepalive at once; the warning closes,
    focus returns to the field the Family was in, and the session lives on
    past the old deadline until the new one."""
    later = NOW + timedelta(hours=2)
    prepare(page, component_origin)
    field = first_name(page)
    field.focus()
    warning = warned(page)
    requests = keepalive(
        page, lambda route: route.fulfill(json={"idle_deadline": later.isoformat()})
    )
    stay = warning.get_by_role("button", name="Stay signed in")
    stay.focus()
    page.keyboard.press("Enter")
    recorded(page, requests, 1)
    assert requests[0].method == "POST" and not requests[0].post_data
    assert requests[0].headers["x-csrftoken"] == "a" * 64
    expect(warning).to_be_hidden()
    expect(field).to_be_focused()
    expect(page.locator("[data-session-announce]")).to_have_text("")
    # Past the old deadline the form is still there, with no warning...
    page.clock.fast_forward(10 * 60 * 1000)
    expect(page.locator("#session-expired")).to_be_hidden()
    expect(warning).to_be_hidden()
    expect(field).to_be_visible()
    # ...until five minutes before the new one.
    page.clock.fast_forward(50 * 60 * 1000)
    expect(warning).to_be_visible()
    assert len(requests) == 1


def test_a_failed_stay_signed_in_says_so_and_moves_nothing(page, component_origin):
    """A keepalive that fails keeps the warning, says so above the button,
    and leaves the button where the pointer is."""
    prepare(page, component_origin)
    first_name(page)
    warning = warned(page)
    requests = keepalive(page, lambda route: route.fulfill(status=503, body="No"))
    stay = warning.get_by_role("button", name="Stay signed in")
    where = box(stay)
    stay.click()
    recorded(page, requests, 1)
    error = warning.locator("[data-session-stay-error]")
    expect(error).to_be_visible()
    expect(error).to_have_text(STAY_ERROR)
    expect(page.locator("[data-session-announce]")).to_have_text(STAY_ERROR)
    expect(warning).to_be_visible()
    assert box(stay) == where
    assert box(error)["y"] < where["y"]


def test_after_a_failed_stay_signed_in_typing_keeps_the_session(page, component_origin):
    """#3086: a failed press must not hold the automatic
    keepalive back for five minutes, past the deadline. The Family types on,
    the keepalive is retried about 30 seconds later, and the session lives
    on past the old deadline."""
    later = NOW + timedelta(hours=2)
    prepare(page, component_origin)
    field = first_name(page)
    warning = warned(page)
    requests = []

    def reply(route):
        """Fail the press; answer the retry with a later deadline."""
        requests.append(route.request)
        if len(requests) == 1:
            route.fulfill(status=503, body="No")
        else:
            route.fulfill(json={"idle_deadline": later.isoformat()})

    page.route("**/family/keepalive", reply)
    warning.get_by_role("button", name="Stay signed in").click()
    recorded(page, requests, 1)
    expect(warning.locator("[data-session-stay-error]")).to_be_visible()
    field.fill("Typed after the failure")
    page.clock.fast_forward(45_000)
    recorded(page, requests, 2)
    assert not requests[1].post_data
    expect(warning).to_be_hidden()
    # Past the old deadline the form and the typed answer are still there.
    page.clock.fast_forward(10 * 60 * 1000)
    expect(page.locator("#session-expired")).to_be_hidden()
    expect(field).to_have_value("Typed after the failure")


def test_a_hung_keepalive_is_followed_by_one_that_keeps_the_session(
    page, component_origin
):
    """#3785: the page waits 30 seconds for an automatic keepalive. Stay
    signed in, pressed meanwhile, then says that it failed; nobody is signed
    out and what was typed stays. The next one goes out by itself about 30
    seconds later, with nothing more typed, and the session lives on past the
    old deadline. The clock is paused, so it moves only when the test moves
    it."""
    later = NOW + timedelta(hours=2)
    prepare(page, component_origin)
    field = first_name(page)
    requests = []

    def reply(route):
        """Leave the first keepalive without an answer; answer the next."""
        requests.append(route.request)
        if len(requests) > 1:
            route.fulfill(json={"idle_deadline": later.isoformat()})

    page.route("**/family/keepalive", reply)
    said = console_lines(page, "ended the wait for a keepalive")
    field.fill("Typed before it hung")
    # The jump fires the tick that shows the warning and sends the keepalive.
    page.clock.pause_at(NOW + timedelta(milliseconds=WARNED))
    warning = page.locator("#session-warning")
    expect(warning).to_be_visible()
    recorded(page, requests, 1)
    page.clock.run_for(28_000)
    stay = warning.get_by_role("button", name="Stay signed in")
    stay.focus()
    page.keyboard.press("Enter")
    expect(stay).to_have_attribute("aria-busy", "true")
    assert said == [] and len(requests) == 1
    page.clock.run_for(3_000)
    expect(warning.locator("[data-session-stay-error]")).to_have_text(STAY_ERROR)
    expect(stay).not_to_have_attribute("aria-busy", "true")
    recorded(page, said, 1)
    assert "limit 30000 ms" in said[0]
    expect(page.locator("#session-expired")).to_be_hidden()
    expect(field).to_have_value("Typed before it hung")
    page.clock.run_for(46_000)
    recorded(page, requests, 2)
    assert not requests[1].post_data
    expect(warning).to_be_hidden()
    page.clock.fast_forward(10 * 60 * 1000)
    expect(warning).to_be_hidden()
    expect(page.locator("#session-expired")).to_be_hidden()
    expect(field).to_have_value("Typed before it hung")


def console_lines(page, words):
    """The console lines holding ``words``, collected from now on."""
    lines = []
    page.on(
        "console",
        lambda said: lines.append(said.text) if words in said.text else None,
    )
    return lines


def two_unanswered_keepalives(page, origin):
    """Type just before the warning on a server that doesn't answer: return
    the field and the two keepalives still out. The clock is paused."""
    prepare(page, origin)
    field = first_name(page)
    held = []
    page.route("**/family/keepalive", lambda route: held.append(route))
    field.fill("Typed on a slow day")
    page.clock.pause_at(NOW + timedelta(minutes=54, seconds=10))
    recorded(page, held, 1)
    # The second follows about 30 seconds after the wait for the first
    # ended, though the warning didn't show yet then.
    page.clock.run_for(31_000)
    assert len(held) == 1
    page.clock.run_for(46_000)
    recorded(page, held, 2)
    expect(page.locator("#session-warning")).to_be_visible()
    return field, held


def test_a_late_keepalive_answer_still_keeps_the_session(page, component_origin):
    """#3785: a slow server's answer counts after the page stopped waiting
    for it, and an older deadline that arrives last moves nothing back."""
    field, held = two_unanswered_keepalives(page, component_origin)
    later = NOW + timedelta(hours=2)
    held[0].fulfill(json={"idle_deadline": later.isoformat()})
    expect(page.locator("#session-warning")).to_be_hidden()
    held[1].fulfill(json={"idle_deadline": (NOW + timedelta(hours=1)).isoformat()})
    page.clock.run_for(16_000)
    expect(page.locator("#session-warning")).to_be_hidden()
    page.clock.fast_forward(10 * 60 * 1000)
    expect(page.locator("#session-expired")).to_be_hidden()
    expect(field).to_have_value("Typed on a slow day")


def test_a_late_answer_never_brings_an_ended_form_back(page, component_origin):
    """#3785: once the server has refused the session, the late answer to an
    older keepalive changes nothing."""
    field, held = two_unanswered_keepalives(page, component_origin)
    held[1].fulfill(status=403, body="No")
    expect(page.locator("#session-expired")).to_be_visible()
    later = NOW + timedelta(hours=2)
    held[0].fulfill(json={"idle_deadline": later.isoformat()})
    page.clock.run_for(16_000)
    expect(page.locator("#session-expired")).to_be_visible()
    expect(page.locator("#session-warning")).to_be_hidden()
    expect(field).to_have_count(0)


def test_late_answers_after_submit_change_nothing(page, component_origin):
    """#3785: once the form was submitted (family-v1.js says so with this
    event), neither a late deadline nor a late refusal shows anything."""
    _, held = two_unanswered_keepalives(page, component_origin)
    page.evaluate("document.dispatchEvent(new Event('stewardship:family-finished'))")
    expect(page.locator("#session-warning")).to_be_hidden()
    soon = NOW + timedelta(minutes=57)
    held[0].fulfill(json={"idle_deadline": soon.isoformat()})
    held[1].fulfill(status=403, body="No")
    page.clock.run_for(10 * 60 * 1000)
    expect(page.locator("#session-warning")).to_be_hidden()
    expect(page.locator("#session-expired")).to_be_hidden()


def test_typing_on_a_dead_connection_loses_nothing(page, component_origin):
    """#3785: with no keepalive ever answered, at most four are out at once,
    and the form and what was typed stay until the session's own end."""
    prepare(page, component_origin)
    field = first_name(page)
    held = []
    page.route("**/family/keepalive", lambda route: held.append(route))
    ended = console_lines(page, "ended a keepalive")
    field.fill("Typed with no connection")
    page.clock.pause_at(NOW + timedelta(minutes=54, seconds=10))
    recorded(page, held, 1)
    for count in (2, 3, 4):
        page.clock.run_for(61_000)
        recorded(page, held, count)
    assert ended == []
    page.clock.run_for(61_000)
    recorded(page, held, 5)
    recorded(page, ended, 1)
    expect(field).to_have_value("Typed with no connection")
    expect(page.locator("#session-expired")).to_be_hidden()
    # The oldest was not the one ended: its answer, the next to come, counts.
    held[0].fulfill(json={"idle_deadline": (NOW + timedelta(hours=2)).isoformat()})
    expect(page.locator("#session-warning")).to_be_hidden()


def test_a_phone_that_wakes_just_before_the_end_asks_at_once(page, component_origin):
    """#3785: a keepalive that was out while the phone slept fails as it
    wakes, 40 seconds before the end. Five minutes have passed since it was
    sent, so the next goes out at the next tick, not 30 seconds later."""
    prepare(page, component_origin)
    field = first_name(page)
    held = []
    page.route("**/family/keepalive", lambda route: held.append(route))
    field.fill("Typed before it slept")
    page.clock.pause_at(NOW + timedelta(minutes=50, seconds=10))
    recorded(page, held, 1)
    waits = console_lines(page, "ended the wait for a keepalive")
    page.clock.fast_forward((9 * 60 + 10) * 1000)
    recorded(page, waits, 1)
    page.clock.run_for(16_000)
    recorded(page, held, 2)
    held[1].fulfill(json={"idle_deadline": (NOW + timedelta(hours=2)).isoformat()})
    expect(page.locator("#session-warning")).to_be_hidden()
    page.clock.run_for(60_000)
    expect(page.locator("#session-expired")).to_be_hidden()
    expect(field).to_have_value("Typed before it slept")


def test_a_clock_set_back_does_not_stop_the_next_keepalive(page, component_origin):
    """#3785: phones correct their clock when they join a network, which is
    also when a request fails. The next keepalive still goes out 30 seconds
    later, not five minutes."""
    prepare(page, component_origin)
    field = first_name(page)
    held = []
    page.route("**/family/keepalive", lambda route: held.append(route))
    field.fill("Typed while the clock was wrong")
    page.clock.pause_at(NOW + timedelta(milliseconds=WARNED))
    recorded(page, held, 1)
    # Only the wall clock moves; the timers run on, as on a real phone.
    page.evaluate("() => { const now = Date.now; Date.now = () => now() - 20000; }")
    with page.expect_response("**/family/keepalive") as failed:
        held[0].fulfill(status=503, body="No")
    failed.value.finished()
    page.evaluate("() => new Promise((done) => queueMicrotask(done))")
    page.clock.run_for(46_000)
    recorded(page, held, 2)
    held[1].fulfill(json={"idle_deadline": (NOW + timedelta(hours=2)).isoformat()})
    expect(page.locator("#session-warning")).to_be_hidden()
    expect(field).to_have_value("Typed while the clock was wrong")


def test_a_hung_presence_beat_does_not_stop_the_next(page, component_origin):
    """#3785: a presence beat with no answer for two minutes is ended, the
    Family sees nothing of it, and a later beat goes out."""
    prepare(page, component_origin)
    field = first_name(page)
    beats = []
    # Registered after prepare(), so this route wins; no beat is answered.
    page.route("**/family/presence", lambda route: beats.append(route.request))
    page.clock.pause_at(NOW + timedelta(minutes=10))
    recorded(page, beats, 1)
    page.clock.run_for(118_000)
    recorded(page, beats, 1)
    page.clock.run_for(33_000)
    recorded(page, beats, 2)
    expect(page.locator("#session-expired")).to_be_hidden()
    expect(field).to_be_visible()


def test_stay_signed_in_shows_its_work_and_shares_an_automatic_keepalive(
    page, component_origin
):
    """While the keepalive runs, Stay signed in is busy and the line above it
    says so beside the shared spinner (UI-R-023), moving nothing; a press
    while the automatic keepalive is in flight waits for its answer rather
    than doing nothing or sending another."""
    later = NOW + timedelta(hours=2)
    prepare(page, component_origin)
    field = first_name(page)
    held = []
    page.route("**/family/keepalive", lambda route: held.append(route))
    # Typing is activity, so the warning's own tick sends the automatic
    # keepalive, which is held unanswered.
    field.fill("Activity")
    warning = warned(page)
    recorded(page, held, 1)
    stay = warning.get_by_role("button", name="Stay signed in")
    where = box(stay)
    stay.click()
    working = warning.locator("[data-session-stay-working]")
    expect(working).to_be_visible()
    expect(working).to_have_text(WORKING)
    expect(working.locator(".spinner")).to_have_count(1)
    expect(stay).to_have_attribute("aria-busy", "true")
    expect(page.locator("[data-session-announce]")).to_have_text(WORKING)
    assert box(stay) == where
    # Above the button on a phone, beside it on a wider screen; never below.
    assert box(working)["y"] + box(working)["height"] <= where["y"] + where["height"]
    held[0].fulfill(json={"idle_deadline": later.isoformat()})
    expect(warning).to_be_hidden()
    expect(page.locator("[data-session-stay]")).not_to_have_attribute(
        "aria-busy", "true"
    )
    page.wait_for_timeout(100)
    assert len(held) == 1


def test_the_warning_speaks_whole_once_then_the_minutes_left(page, component_origin):
    """#3086: the polite status says the whole warning when it
    appears, then only the minutes left as each minute passes; the visible
    words count down every minute."""
    prepare(page, component_origin)
    first_name(page)
    warning = warned(page)
    announce = page.locator("[data-session-announce]")
    expect(announce).to_have_text(SPOKEN_WORDS)
    for count in (3, 2, 1):
        page.clock.fast_forward(60_000)
        expect(announce).to_have_text(f"{count} minute{'s' if count > 1 else ''} left.")
        expect(warning).to_contain_text(
            idle_words(count).replace("1 minutes", "1 minute")
        )


def test_focus_returns_to_the_heading_when_it_came_from_nowhere(page, component_origin):
    """Stay signed in, reached with focus on nothing (not from a field),
    returns focus to the page's heading on success, not to a field focus
    came from long before (#3086)."""
    later = NOW + timedelta(hours=2)
    prepare(page, component_origin)
    field = first_name(page)
    warning = warned(page)
    keepalive(
        page, lambda route: route.fulfill(json={"idle_deadline": later.isoformat()})
    )
    stay = warning.get_by_role("button", name="Stay signed in")
    field.focus()
    stay.focus()
    page.evaluate("document.activeElement.blur()")
    stay.focus()
    page.keyboard.press("Enter")
    expect(warning).to_be_hidden()
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_be_focused()
    expect(field).not_to_be_focused()


def test_a_press_on_the_band_just_after_it_appears_or_closes_is_ignored(
    page, component_origin
):
    """#3086: for half a second after the warning appears, a
    press on it (one aimed at the page beneath) does nothing; for half a
    second after it closes, a press where it was (a double tap's second
    tap) reaches nothing. Then presses work again. The clock is paused, so
    the half second passes only when the test moves it."""
    later = NOW + timedelta(hours=2)
    page.set_viewport_size({"width": 390, "height": 844})
    prepare(page, component_origin)
    first_name(page)
    page.clock.pause_at(NOW + timedelta(milliseconds=WARNED))
    warning = page.locator("#session-warning")
    expect(warning).to_be_visible()
    requests = keepalive(
        page, lambda route: route.fulfill(json={"idle_deadline": later.isoformat()})
    )
    stay = warning.get_by_role("button", name="Stay signed in")
    x, y = centre(stay)
    page.mouse.click(x, y)
    page.wait_for_timeout(300)
    assert requests == []
    expect(warning).to_be_visible()
    expect(page.locator("[data-session-stay]")).not_to_have_attribute(
        "aria-busy", "true"
    )
    page.clock.fast_forward(GUARD)
    page.mouse.click(x, y)
    recorded(page, requests, 1)
    expect(warning).to_be_hidden()
    # Clicks reaching the page are counted from here.
    page.evaluate(
        "window.pkHits = 0;"
        "document.addEventListener('click', () => { window.pkHits += 1; }, true)"
    )
    page.mouse.click(x, y)
    page.wait_for_timeout(100)
    assert page.evaluate("window.pkHits") == 0
    page.clock.fast_forward(GUARD)
    page.mouse.click(x, y)
    # A press on a label is two clicks, its own and the one it gives its field.
    eventually(page, "() => window.pkHits > 0", True)
    assert len(requests) == 1


def test_the_idle_warning_when_the_four_hour_limit_is_also_near(page, component_origin):
    """#3086: with the idle deadline two minutes away and the
    four-hour limit four, the warning is the idle one, with Stay signed in.
    Pressed, it renews up to the limit, so the warning becomes the
    four-hour one, without the button; focus, which was on it, returns to
    the field; the end then gives the limit as the reason."""
    with_limit(page, component_origin, 62)
    prepare(page, component_origin)
    field = first_name(page)
    warning = warned(page, at=58 * 60 * 1000)
    expect(warning).to_have_text(re.compile(re.escape(idle_words(2))))
    stay = warning.get_by_role("button", name="Stay signed in")
    expect(stay).to_be_visible()
    requests = keepalive(
        page,
        lambda route: route.fulfill(
            json={"idle_deadline": (NOW + timedelta(hours=2)).isoformat()}
        ),
    )
    field.focus()
    stay.focus()
    page.keyboard.press("Enter")
    recorded(page, requests, 1)
    expect(warning).to_have_text(re.compile(re.escape(LIMIT_WORDS)))
    expect(stay).to_be_hidden()
    expect(field).to_be_focused()
    expect(page.locator("[data-session-announce]")).to_have_text(LIMIT_WORDS)
    page.clock.fast_forward(5 * 60 * 1000)
    screen = page.locator("#session-expired")
    expect(screen).to_contain_text(REASONS["limit"])
    expect(screen.get_by_text(REASONS["idle"])).to_be_hidden()


def test_a_refusal_just_before_the_idle_deadline_reads_as_inactivity(
    page, component_origin
):
    """#3086: the tab's clock trails the server's by the
    page's load, so a refused presence beat within a minute of the idle
    deadline gives that reason, not "another tab"."""
    prepare(page, component_origin)
    first_name(page)
    page.route("**/family/presence", lambda route: route.fulfill(status=403, body="No"))
    page.clock.fast_forward(59 * 60 * 1000 + 30_000)
    screen = page.locator("#session-expired")
    expect(screen).to_contain_text(REASONS["idle"])
    expect(screen.get_by_text(REASONS["other"])).to_be_hidden()


def test_a_refused_form_load_gives_the_server_reason(page, component_origin):
    """A 403 to the form load, long before any deadline, ends the session
    with the server's reason (the stewardship:family-refused path)."""
    prepare(
        page,
        component_origin,
        load=lambda route: route.fulfill(status=403, body="Forbidden"),
    )
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_text("Your session has ended")
    expect(title).to_be_focused()
    screen = page.locator("#session-expired")
    expect(screen).to_contain_text(REASONS["other"])
    for cause in ("idle", "limit"):
        expect(screen.get_by_text(REASONS[cause])).to_be_hidden()
    expect(screen).to_contain_text(UNSENT)


def test_the_warning_band_keeps_its_edge_in_forced_colours(page, component_origin):
    """In forced colours the band stays opaque with a solid top edge in a
    colour other than its background, so it stands apart from the page.
    All three engines emulate forced colours at the pinned Playwright
    (1.65.3), so the check asserts the emulation is on and cannot pass
    without it (#3239)."""
    prepare(page, component_origin)
    first_name(page)
    page.emulate_media(forced_colors="active")
    assert page.evaluate("matchMedia('(forced-colors: active)').matches")
    warning = warned(page)
    background, edge, width, ink = warning.evaluate(
        "e => { const s = getComputedStyle(e); return [s.backgroundColor,"
        " s.borderTopStyle, parseFloat(s.borderTopWidth), s.borderTopColor]; }"
    )
    assert background not in ("transparent", "rgba(0, 0, 0, 0)")
    assert edge == "solid" and width >= 1 and ink != background
    page.emulate_media(forced_colors="none")


def test_a_refused_stay_signed_in_ends_the_session(page, component_origin):
    """A 403 keepalive means the server ended the session: the ended screen,
    with that reason rather than inactivity."""
    prepare(page, component_origin)
    first_name(page)
    warning = warned(page)
    requests = keepalive(page, lambda route: route.fulfill(status=403, body="No"))
    warning.get_by_role("button", name="Stay signed in").click()
    recorded(page, requests, 1)
    screen = page.locator("#session-expired")
    expect(screen).to_be_visible()
    expect(screen).to_contain_text(REASONS["other"])
    expect(screen.get_by_text(REASONS["idle"])).to_be_hidden()
    expect(page.locator("#session-warning")).to_be_hidden()


def test_the_four_hour_limit_warns_without_stay_signed_in(page, component_origin):
    """Only when the four-hour limit is the nearer deadline does the warning
    name it, with no Stay signed in, which cannot extend it; then the ended
    screen gives that reason."""
    with_limit(page, component_origin, 57)
    prepare(page, component_origin)
    first_name(page)
    page.clock.fast_forward(53 * 60 * 1000)
    warning = page.locator("#session-warning")
    expect(warning).to_be_visible()
    expect(warning).to_have_text(re.compile(re.escape(LIMIT_WORDS)))
    expect(warning.get_by_role("button", name="Stay signed in")).to_be_hidden()
    page.clock.fast_forward(5 * 60 * 1000)
    screen = page.locator("#session-expired")
    expect(screen).to_contain_text(REASONS["limit"])
    expect(screen.get_by_text(REASONS["idle"])).to_be_hidden()


def test_the_idle_warning_never_mentions_the_four_hour_limit(page, component_origin):
    """F-04: the limit is named only when it is the one ending."""
    prepare(page, component_origin)
    first_name(page)
    expect(warned(page)).not_to_contain_text("four-hour")


@pytest.mark.parametrize("cause", ["idle", "other"])
def test_the_ended_screen_gives_the_reason_and_a_way_back(
    page, component_origin, cause
):
    """F-05: h1 "Your session has ended", focused; a notice with the reason
    and what happened to unsubmitted answers; how to sign in again; and one
    full-width Sign in again to the sign-in page."""
    page.set_viewport_size({"width": 390, "height": 844})
    prepare(page, component_origin)
    first_name(page).fill("My edit")
    if cause == "other":
        page.route(
            "**/family/presence",
            lambda route: route.fulfill(status=403, body="Forbidden"),
        )
        page.clock.fast_forward(31_000)
    else:
        page.clock.fast_forward(3_700_000)
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_text("Your session has ended")
    expect(title).to_have_count(1)
    expect(title).to_be_focused()
    screen = page.locator("#session-expired")
    notice = screen.get_by_role("alert")
    expect(notice).to_contain_text(REASONS[cause])
    for other, words in REASONS.items():
        if other != cause:
            expect(screen.get_by_text(words)).to_be_hidden()
    expect(notice).to_contain_text(UNSENT)
    expect(
        screen.get_by_text(
            "To continue, use the personal link in your invitation email, "
            "or your Family code."
        )
    ).to_be_visible()
    link = page.get_by_role("link", name="Sign in again")
    expect(link).to_have_count(1)
    expect(link).to_have_attribute("href", "/")
    # Full width and an easy target, below the notice.
    assert abs(box(link)["width"] - box(screen)["width"]) <= 1
    assert box(link)["height"] >= 44
    assert box(link)["y"] > box(notice)["y"] + box(notice)["height"]
    expect(page.get_by_label("First name (required)")).to_have_count(0)
    expect(page.get_by_role("button", name="Cancel and sign out")).to_have_count(0)


@pytest.mark.parametrize("assisted", [False, True])
@pytest.mark.parametrize("cause", ["idle", "limit", "other"])
def test_the_ended_notice_starts_level_with_its_icon(
    page, component_origin, cause, assisted
):
    """Whichever reason shows, it is the notice's first line, level with the
    icon, and the line after it is spaced from it. The reasons that do not
    show come first in the markup and must add no space of their own."""
    page.set_viewport_size({"width": 390, "height": 844})
    if cause == "limit":
        with_limit(page, component_origin, 57, assisted=assisted)
    prepare(page, component_origin, assisted=assisted)
    expect(page.locator("[data-step-link]").first).to_be_attached()
    if cause == "other":
        page.route(
            "**/family/presence", lambda route: route.fulfill(status=403, body="No")
        )
    page.clock.fast_forward(31_000 if cause == "other" else 3_700_000)
    screen = page.locator("#session-expired")
    reason = screen.locator(f'[data-session-ended="{cause}"]')
    expect(reason).to_be_visible()
    unsent = screen.get_by_text(UNSENT)
    icon, body = screen.locator(".notice > .icon"), screen.locator(".notice-body")
    first, following = box(reason), box(unsent)
    assert first["y"] == box(body)["y"]
    # The icon stands beside the reason's first line, not above it.
    line = reason.evaluate("e => parseFloat(getComputedStyle(e).lineHeight)")
    middle = box(icon)["y"] + box(icon)["height"] / 2
    assert abs(middle - (first["y"] + line / 2)) <= 3
    assert 7 <= following["y"] - (first["y"] + first["height"]) <= 9


@pytest.mark.parametrize("kind", ["failed", "maintenance"])
def test_the_load_failure_screen(page, component_origin, kind):
    """F-16: a notice under the screen's h1 (focused): a warning that the
    form didn't load, or the neutral maintenance note under the maintenance
    page's heading; a full-width Try again, and Cancel and sign out as a
    quiet link centred under it, both 44 px tall; a successful retry gives
    the button back its usual look."""
    page.set_viewport_size({"width": 390, "height": 844})
    failures = []

    def load(route):
        """Fail the first automatic load, then return the form."""
        if failures:
            route.fulfill(json={"form": form_payload()})
        else:
            failures.append(route.request)
            if kind == "failed":
                failing(route)
            else:
                route.fulfill(status=503, json=MAINTENANCE)

    attempts = prepare(page, component_origin, load=load)
    title = page.get_by_role("heading", level=1)
    message = page.locator("#family-flow-message")
    if kind == "failed":
        expect(title).to_have_text("The form didn't load")
        expect(message).to_have_class("notice notice-warning")
        expect(message).to_contain_text(
            "Your form couldn't be loaded. Check that you are online, then try "
            "again in a few minutes."
        )
        assert message.locator("use").get_attribute("href").endswith("#i-warning")
    else:
        expect(title).to_have_text("Sorry, the site is temporarily unavailable")
        expect(message).to_have_class("notice")
        expect(message).to_contain_text("Back by 3 PM.")
        assert message.locator("use").get_attribute("href").endswith("#i-info")
    expect(title).to_have_count(1)
    expect(title).to_be_focused()
    retry = page.get_by_role("button", name="Try again")
    flow = page.locator("#family-flow")
    assert abs(box(retry)["width"] - box(flow)["width"]) <= 1
    assert box(retry)["y"] > box(message)["y"]
    assert box(retry)["height"] >= 44
    cancel = page.locator("#family-cancel button")
    expect(cancel).to_have_text("Cancel and sign out")
    expect(cancel).to_have_class(re.compile(r"\bbtn-quiet\b"))
    assert box(cancel)["y"] > box(retry)["y"] + box(retry)["height"]
    assert box(cancel)["height"] >= 44
    # Centred under the full-width button.
    middle = box(cancel)["x"] + box(cancel)["width"] / 2
    assert abs(middle - (box(retry)["x"] + box(retry)["width"] / 2)) <= 2
    retry.click()
    expect(page.locator("[data-step-link]").first).to_be_attached()
    expect(cancel).not_to_have_class(re.compile(r"\bbtn-quiet\b"))
    assert len(attempts) == 2


def failing(route):
    """Fail every form load."""
    route.fulfill(status=503, body="unavailable", content_type="text/plain")


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 1366])
@pytest.mark.parametrize("screen", ["warning", "ended", "failed"])
def test_each_screen_fits_and_passes_axe(
    page, component_origin, axe_source, screen, width, scheme
):
    """Each status screen fits the width with nothing sideways, draws from
    the device's scheme (no light leftovers in dark) and is axe-clean."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844 if width < 1000 else 768})
    if screen == "failed":
        prepare(page, component_origin, load=failing)
        expect(page.get_by_role("button", name="Try again")).to_be_visible()
    else:
        prepare(page, component_origin)
        first_name(page)
        if screen == "warning":
            warned(page)
        else:
            page.clock.fast_forward(3_700_000)
            expect(page.locator("#session-expired")).to_be_visible()
    assert fits(page)
    at_end(page)
    if scheme == "dark":
        assert family_leftovers(page) == []
    assert axe_violations(page, axe_source) == []
    assert errors == []
