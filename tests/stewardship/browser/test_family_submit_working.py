"""A Submit on its way: it shows that it is working, for a minute at most.

The real page and scripts, with the answer to Submit held, lost or late (#3736;
the parishioner-portal spec, "Form state and navigation"; UI-R-011, UI-R-013,
UI-R-023). No message here may claim that a response was not submitted while
the parish may have it.
"""

from contextlib import suppress

import pytest

from .test_components import axe_violations
from .test_family_maintenance import MAINTENANCE
from .test_family_ministry_card import option
from .test_family_phone_density import assert_row, larger_text
from .test_family_reads_alike import open_page
from .test_family_remaining_pages import at_end
from .test_family_response import UNSENT, answer, expect, form_payload, review
from .test_family_status_screens import box, centre, console_lines, fits
from .test_family_unsubmitted_cards import (
    QUESTION,
    UNCONFIRMED,
    answered_form,
    reload_asks,
    sign_out,
)
from .waits import painted, recorded

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

HOUSE = "household"
SUBMIT = "Submit to Sample Parish"
WORKING = "Submitting your response…"
LEAVING = "Signing out…"
UNCERTAIN = "If you just submitted, sign in again to check your last submission time."
LIMIT = 61_000
# Every width, and twice the text size, where the row takes two lines on a phone.
SIZES = [(width, size) for width in (320, 390, 1366) for size in ("100%", "200%")]
# The boxes of the button, its ring and its word, and the word's lines. The
# ring may be turned, which grows its own box, so its place is worked out from
# its middle.
SIGN = """(button) => {
  const sign = button.querySelector(".family-nav-working");
  const ring = sign.querySelector(".spinner"), words = document.createRange();
  words.selectNodeContents(sign.lastChild);
  const edges = (box) => [box.left, box.top, box.right, box.bottom];
  const turned = ring.getBoundingClientRect();
  const x = (turned.left + turned.right) / 2, y = (turned.top + turned.bottom) / 2;
  const half = ring.offsetWidth / 2;
  return {ring: [x - half, y - half, x + half, y + half],
    words: edges(words.getBoundingClientRect()),
    button: edges(button.getBoundingClientRect()),
    lines: words.getClientRects().length};
}"""


def submit_button(page):
    """Review's Submit."""
    return page.get_by_role("button", name=SUBMIT)


def cancel_button(page):
    """Review's Cancel and sign out, below the flow."""
    return page.locator("#family-cancel button")


def sign(page):
    """What Submit itself shows while it works: the ring and "Submitting…"."""
    return submit_button(page).locator(".family-nav-working")


def status(page):
    """The polite status of a Submit or a sign-out."""
    return page.locator("#family-cancel [role=status]")


def message(page):
    """The warning at the top of the form."""
    return page.locator("#family-flow-message")


def on_review(page, origin, submit, **options):
    """A form on Review with every card answered; the script errors."""
    _, errors = open_page(page, origin, form_payload(), HOUSE, submit=submit, **options)
    option(page, "ok", HOUSE).click()
    assert review(page)
    return errors


def press(page):
    """Submit, and wait until the page shows it on its way."""
    submit_button(page).click()
    expect(submit_button(page)).to_have_attribute("aria-busy", "true")


def ready(page):
    """Every control works again, and nothing says that it is working."""
    for button in (submit_button(page), cancel_button(page)):
        expect(button).to_be_enabled()
        expect(button).not_to_have_attribute("aria-busy", "true")
    expect(sign(page)).to_be_hidden()
    expect(submit_button(page).locator(".family-nav-label")).to_be_visible()
    expect(cancel_button(page)).to_have_accessible_description("")
    expect(status(page)).to_have_text("")
    for control in page.locator("[data-review-edit]").all():
        expect(control).to_be_enabled()


def unconfirmed(page):
    """The message for a Submit that may have arrived, and no other claim."""
    expect(message(page)).to_contain_text("We could not confirm that your")
    expect(message(page)).not_to_contain_text("could not be submitted")


def refusal(route):
    """A definite refusal, which saved nothing."""
    route.fulfill(status=503, json={"error": "temporarily_unavailable"})


def thanked(page):
    """The thank-you page, which only an accepted Submit draws."""
    return page.get_by_role("heading", name="Thank you!", exact=True)


@pytest.mark.parametrize(("width", "size"), SIZES)
def test_the_sign_is_in_the_button_pressed_from_the_top_of_review(
    page, component_origin, width, size
):
    """The status is far below, so the button itself says it (UI-R-023), whole
    and with the ring standing still too, and no button of the row moves."""
    page.emulate_media(reduced_motion="reduce")
    errors = on_review(page, component_origin, lambda route: None, width=width)
    page.set_viewport_size({"width": width, "height": 500})
    larger_text(page, size)
    page.evaluate("window.scrollTo(0, 0)")
    painted(page)
    expect(sign(page)).to_be_hidden()
    buttons = page.locator(".family-nav button").all()
    # No button is cut or touches another, before or after the press.
    assert_row(page)
    before = [box(button) for button in buttons]
    # A real press where Submit is. ``click()`` first asks the browser to bring
    # the button into view, which scrolls the page: the scroll padding that
    # keeps focused fields clear of the row covers the row itself.
    page.mouse.click(*centre(submit_button(page)))
    expect(submit_button(page)).to_have_attribute("aria-busy", "true")
    assert_row(page)
    assert [box(button) for button in buttons] == before
    assert page.evaluate("window.scrollY") == 0
    expect(status(page)).to_have_text(WORKING)
    expect(status(page)).not_to_be_in_viewport()
    expect(sign(page)).to_have_text("Submitting…")
    expect(sign(page)).to_be_visible()
    expect(sign(page)).to_be_in_viewport(ratio=1)
    expect(sign(page).locator(".spinner")).to_be_visible()
    expect(submit_button(page).locator(".family-nav-label")).to_be_hidden()
    found = submit_button(page).evaluate(SIGN)
    assert found["lines"] == 1, found
    left, top, right, bottom = found["button"]
    for part in (found["ring"], found["words"]):
        assert left <= part[0] and part[2] <= right, found
        assert top <= part[1] and part[3] <= bottom, found
    # The ring is before the word, or above it where the two do not fit.
    ring, words = found["ring"], found["words"]
    assert ring[2] <= words[0] + 0.5 or ring[3] <= words[1] + 0.5, found
    assert errors == []


@pytest.mark.parametrize(("width", "size"), SIZES)
def test_a_slow_submit_shows_that_it_is_working_and_nothing_moves(
    page, component_origin, axe_source, width, size
):
    """The spinner, the words and the greyed Cancel take no room; a second
    press sends nothing, and the answer still counts."""
    held = []
    errors = on_review(
        page, component_origin, lambda route: held.append(route), width=width
    )
    larger_text(page, size)
    at_end(page)
    parts = [
        submit_button(page),
        page.locator(".family-nav").get_by_role("button", name="Back"),
        cancel_button(page),
        page.locator("#family-flow"),
    ]
    before = [box(part) for part in parts]
    height = page.evaluate("document.documentElement.scrollHeight")
    press(page)
    assert [box(part) for part in parts] == before
    assert page.evaluate("document.documentElement.scrollHeight") == height
    assert fits(page)
    expect(sign(page)).to_be_visible()
    # The status's words are on the screen, clear of the button row.
    expect(status(page)).to_have_text(WORKING)
    expect(status(page)).to_be_in_viewport(ratio=1)
    line = box(status(page))
    assert line["y"] + line["height"] <= box(page.locator(".family-dock"))["y"] + 1
    assert axe_violations(page, axe_source) == []
    submit_button(page).click(force=True)
    recorded(page, held, 1)
    held[0].fulfill(json={"accepted": True})
    expect(thanked(page)).to_be_visible()
    expect(page.get_by_text(WORKING)).to_have_count(0)
    assert errors == []


def test_a_screen_reader_hears_that_it_is_working(page, component_origin):
    """One polite status, there before its words are; Submit keeps the focus."""
    on_review(page, component_origin, lambda route: None)
    expect(status(page)).to_have_count(1)
    expect(status(page)).to_have_text("")
    submit_button(page).focus()
    page.keyboard.press("Enter")
    expect(submit_button(page)).to_have_attribute("aria-busy", "true")
    expect(submit_button(page)).to_be_focused()
    expect(page.get_by_role("status").filter(has_text=WORKING)).to_have_count(1)
    # What the button shows is for the eye: it keeps its own name.
    expect(submit_button(page)).to_have_accessible_name(SUBMIT)


def test_cancel_and_sign_out_waits_for_the_submit(page, component_origin):
    """Unavailable but focusable, with its reason; a press asks nothing and
    signs nobody out (UI-R-013)."""
    calls = []
    for path in ("keepalive", "logout"):
        page.route(f"**/family/{path}", lambda route: route.abort())
    on_review(page, component_origin, lambda route: None)
    press(page)
    page.on("request", lambda request: calls.append(request.url))
    cancel = cancel_button(page)
    expect(cancel).to_have_attribute("aria-disabled", "true")
    expect(cancel).to_have_accessible_description(WORKING)
    cancel.click(force=True)
    cancel.focus()
    expect(cancel).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.locator("#family-dialog")).to_be_hidden()
    expect(status(page)).to_have_text(WORKING)
    assert not [url for url in calls if url.endswith("/family/logout")]


def test_submit_waits_for_the_sign_out(page, component_origin):
    """Keep working leaves Submit as it was. Once the sign-out goes on, Submit
    is unavailable but focusable, with its reason, and sends nothing, also from
    a Review opened again meanwhile: leaving would drop the answer."""
    from playwright.sync_api import Error

    sent, checks = [], []

    def submit(route):
        """Record a Submit, which must not come, and answer it."""
        sent.append(route.request)
        route.fulfill(json={"accepted": True})

    errors = on_review(page, component_origin, submit)
    page.route("**/family/keepalive", lambda route: checks.append(route))
    sign_out(page)
    answer(page, yes=False)
    expect(submit_button(page)).to_be_enabled()
    expect(submit_button(page)).to_have_accessible_description("")
    at_end(page)
    before = box(submit_button(page))
    cancel_button(page).click()
    answer(page)
    for again in (False, True):
        if again:
            page.get_by_role("button", name="Back to edit").click()
            page.get_by_role("button", name="Next", exact=True).click()
        held = submit_button(page)
        expect(held).to_have_attribute("aria-disabled", "true")
        expect(held).to_have_accessible_description(LEAVING)
        expect(sign(page)).to_be_hidden()
        assert box(held) == before
        held.click(force=True)
        held.focus()
        expect(held).to_be_focused()
        page.keyboard.press("Enter")
        expect(status(page)).to_have_text(LEAVING)
    assert checks and sent == []
    # The first answer may already take the page away.
    for check in checks:
        with suppress(Error):
            check.fulfill(json={})
    expect(page.locator("body")).to_have_text("Signed out")
    assert sent == [] and errors == []


@pytest.mark.parametrize("state", ["on its way", "in doubt"])
def test_leaving_a_submit_asks_although_nothing_was_changed(
    page, component_origin, state
):
    """A returning Family changed nothing, but would lose the answer."""
    lost = state == "in doubt"
    held = []
    open_page(
        page,
        component_origin,
        answered_form(),
        HOUSE,
        submit=lambda route: route.abort() if lost else held.append(route),
    )
    assert review(page)
    submit_button(page).click()
    if lost:
        unconfirmed(page)
        sign_out(page)
        expect(page.get_by_role("dialog", name=UNCONFIRMED[0])).to_be_visible()
        answer(page, yes=False)
    else:
        recorded(page, held, 1)
    assert reload_asks(page) == ["beforeunload"]


def test_a_refusal_with_the_current_form_settles_an_earlier_try(page, component_origin):
    """The session still lives, so the lost first try was not accepted: the
    page and the question no longer call it uncertain."""
    tries = []

    def submit(route):
        """Lose the first answer; refuse the second try with a newer form."""
        tries.append(route.request)
        if len(tries) == 1:
            route.abort()
        else:
            reply = {"error": "review_required", "form": answered_form()}
            route.fulfill(status=409, json=reply)

    on_review(page, component_origin, submit)
    submit_button(page).click()
    unconfirmed(page)
    submit_button(page).click()
    expect(message(page)).to_contain_text("Your response was not saved")
    sign_out(page)
    expect(page.get_by_role("dialog", name=QUESTION[0])).to_be_visible()


def test_a_session_that_ends_during_a_submit_stays_uncertain(page, component_origin):
    """Refused by a beat first, then without an answer to the limit."""
    held, told = [], console_lines(page, "ended a Submit")
    errors = on_review(
        page, component_origin, lambda route: held.append(route), paused=True
    )
    press(page)
    recorded(page, held, 1)
    page.route(
        "**/family/presence",
        lambda route: route.fulfill(status=403, json={"error": "session_ended"}),
    )
    ended = page.locator("#session-expired")
    page.clock.run_for(31_000)
    expect(ended).to_be_visible()
    page.clock.run_for(LIMIT)
    recorded(page, told, 1)
    expect(ended.get_by_text(UNCERTAIN)).to_be_visible()
    expect(ended.get_by_text(UNSENT)).to_be_hidden()
    assert errors == []


def test_a_submit_without_an_answer_ends_after_a_minute(page, component_origin):
    """Uncertain, never "not submitted"; a new try can then be accepted."""
    held = []
    on_review(page, component_origin, lambda route: held.append(route), paused=True)
    press(page)
    recorded(page, held, 1)
    page.clock.run_for(59_000)
    expect(status(page)).to_have_text(WORKING)
    page.clock.run_for(2_000)
    unconfirmed(page)
    expect(message(page)).to_be_focused()
    ready(page)
    press(page)
    expect(message(page)).to_have_text("")
    recorded(page, held, 2)
    held[1].fulfill(json={"accepted": True})
    expect(thanked(page)).to_be_visible()


def slept(page, origin, asleep=600_000, *, refused=False):
    """A phone that slept while its Submit was on its way (#4217), awake since
    a second; with ``refused`` the server has ended its session meanwhile.
    Returns its Submits, held, and the console's lines of its end."""
    held, told = [], console_lines(page, "ended a Submit")
    on_review(page, origin, lambda route: held.append(route), paused=True)
    press(page)
    recorded(page, held, 1)
    if refused:
        page.route(
            "**/family/presence",
            lambda route: route.fulfill(status=403, json={"error": "session_ended"}),
        )
    page.clock.fast_forward(asleep)
    page.clock.run_for(1_000)
    return held, told


def still_working(page, held, told):
    """The page is as in the Submit's first minute, and sent no second one."""
    expect(submit_button(page)).to_have_attribute("aria-busy", "true")
    expect(submit_button(page)).to_have_attribute("aria-disabled", "true")
    expect(sign(page)).to_be_visible()
    # The status keeps its words, so a screen reader hears nothing new.
    expect(status(page)).to_have_text(WORKING)
    expect(message(page)).to_have_text("")
    expect(cancel_button(page)).to_have_attribute("aria-disabled", "true")
    expect(page.get_by_role("button", name="Back to edit")).to_be_disabled()
    assert len(held) == 1 and told == []


@pytest.mark.parametrize("answered", [True, False])
def test_a_phone_that_slept_gives_the_submit_ten_seconds_more(
    page, component_origin, answered
):
    """The waiting answer brings the thank-you page; without one the Submit is
    uncertain, once, and the page sends no other by itself."""
    held, told = slept(page, component_origin)
    page.clock.run_for(8_000)
    still_working(page, held, told)
    if answered:
        held[0].fulfill(json={"accepted": True})
        expect(thanked(page)).to_be_visible()
        page.clock.run_for(LIMIT)
        assert told == []
    else:
        page.clock.run_for(2_000)
        unconfirmed(page)
        expect(message(page)).to_be_focused()
        ready(page)
        recorded(page, told, 1)
        page.clock.run_for(2 * LIMIT)
        page.wait_for_timeout(100)
        unconfirmed(page)
        recorded(page, told, 1)
    recorded(page, held, 1)


def test_a_connection_cut_by_the_sleep_is_told_at_once(page, component_origin):
    """The ten seconds are for a waiting answer; a lost one needs none."""
    held, told = slept(page, component_origin)
    still_working(page, held, told)
    held[0].abort()
    unconfirmed(page)
    ready(page)
    page.clock.run_for(LIMIT)
    page.wait_for_timeout(100)
    unconfirmed(page)
    assert len(held) == 1 and told == []


def test_the_seconds_after_a_sleep_are_as_the_first_minute(page, component_origin):
    """Submit pressed again, and the browser's Back, change nothing, and the
    answer still counts."""
    held, told = slept(page, component_origin)
    still_working(page, held, told)
    submit_button(page).click(force=True)
    submit_button(page).focus()
    page.keyboard.press("Enter")
    page.evaluate("history.back()")
    page.wait_for_timeout(100)
    still_working(page, held, told)
    held[0].fulfill(json={"accepted": True})
    expect(thanked(page)).to_be_visible()


def test_closing_the_page_after_a_sleep_asks_first(page, component_origin):
    """Leaving would lose the answer that may be waiting."""
    held, told = slept(page, component_origin)
    still_working(page, held, told)
    assert reload_asks(page) == ["beforeunload"]


@pytest.mark.parametrize("answered", [True, False])
@pytest.mark.parametrize("cause", ["its own hour", "the server"])
def test_a_session_that_ended_in_the_sleep_still_gets_the_answer(
    page, component_origin, cause, answered
):
    """The ended screen may come first: an accepted Submit ends the session,
    which the next beat finds out. It says that the Submit is in doubt, and
    gives way to the thank-you page."""
    refused = cause == "the server"
    held, told = slept(
        page, component_origin, 600_000 if refused else 3_700_000, refused=refused
    )
    ended = page.locator("#session-expired")
    expect(ended).to_be_visible()
    page.clock.run_for(8_000)
    page.wait_for_timeout(100)
    assert len(held) == 1 and told == []
    if answered:
        held[0].fulfill(json={"accepted": True})
        expect(thanked(page)).to_be_visible()
        expect(ended).to_be_hidden()
        expect(page.get_by_role("heading", level=1)).to_have_count(1)
    else:
        page.clock.run_for(2_000)
        recorded(page, told, 1)
        expect(ended.get_by_text(UNCERTAIN)).to_be_visible()
        expect(ended.get_by_text(UNSENT)).to_be_hidden()
    recorded(page, held, 1)


def answer_late(page, held, status, reply):
    """Give the last Submit its answer, and the page time to act on it."""
    with page.expect_response("**/family/submit") as given:
        held[-1].fulfill(status=status, json=reply)
    given.value.finished()
    page.wait_for_timeout(100)


@pytest.mark.parametrize("ended", [False, True], ids=["form", "ended screen"])
@pytest.mark.parametrize(
    ("status_code", "error"),
    [
        (403, "session_ended"),
        (503, "temporarily_unavailable"),
        (503, "maintenance"),
        (422, "validation"),
        (409, "review_required"),
    ],
)
def test_a_refusal_after_a_sleep_claims_only_what_it_proves(
    page, component_origin, status_code, error, ended
):
    """An accepted Submit ends the session, so a 403 may follow one that was
    saved, and a 503 says nothing of it: both leave it in doubt. Field errors
    or the current form come from a session that still lives, and a portal
    closed for maintenance read no Submit (#4229): not saved."""
    held, told = slept(page, component_origin, 3_700_000 if ended else 600_000)
    screen = page.locator("#session-expired")
    if ended:
        expect(screen.get_by_text(UNCERTAIN)).to_be_visible()
    page.clock.run_for(5_000)
    page.wait_for_timeout(100)
    assert len(held) == 1 and told == []
    reply = {"error": error}
    if error == "validation":
        reply["fields"] = {"members.3.first_name": "Review the name."}
    elif error == "review_required":
        reply["form"] = answered_form()
    elif error == "maintenance":
        reply = MAINTENANCE
    answer_late(page, held, status_code, reply)
    if not ended and status_code != 403:
        if error == "temporarily_unavailable":
            unconfirmed(page)
            ready(page)
        else:
            words = {"validation": "Please correct", "maintenance": "was not sent"}
            expect(message(page)).to_contain_text(words.get(error, "was not saved"))
        # What the ended screen says later shows what the page took it for.
        page.clock.fast_forward(3_700_000)
    expect(screen).to_be_visible()
    expect(message(page)).to_be_hidden()
    doubt = error in ("session_ended", "temporarily_unavailable")
    shown, hidden = (UNCERTAIN, UNSENT) if doubt else (UNSENT, UNCERTAIN)
    expect(screen.get_by_text(shown)).to_be_visible()
    expect(screen.get_by_text(hidden)).to_be_hidden()
    assert len(held) == 1 and told == []


@pytest.mark.parametrize("earlier", [False, True], ids=["one try", "an earlier try"])
def test_maintenance_after_a_sleep_settles_only_its_own_try(
    page, component_origin, earlier
):
    """The page says that this try was not sent, so signing out doesn't call the
    Submit unconfirmed (#4229). An earlier one without an answer still is."""
    held, _ = slept(page, component_origin)
    if earlier:
        answer_late(page, held, 503, {"error": "temporarily_unavailable"})
        unconfirmed(page)
        press(page)
        recorded(page, held, 2)
        page.clock.fast_forward(600_000)
        page.clock.run_for(1_000)
    answer_late(page, held, 503, MAINTENANCE)
    expect(message(page)).to_contain_text("This try was not sent: this site is")
    expect(message(page)).to_be_focused()
    sign_out(page)
    question = (UNCONFIRMED if earlier else QUESTION)[0]
    expect(page.get_by_role("dialog", name=question)).to_be_visible()


@pytest.mark.parametrize("ended", [False, True], ids=["form", "ended screen"])
@pytest.mark.parametrize("closed", [True, False], ids=["maintenance", "cut off"])
def test_a_sleep_while_the_current_form_loads_puts_nothing_in_doubt(
    page, component_origin, closed, ended
):
    """The server has said that the Submit saved nothing. What then happens to
    the load of the current form changes nothing in that (#4229)."""
    submits, loads = [], []
    on_review(page, component_origin, lambda route: submits.append(route), paused=True)
    page.route("**/family/form", lambda route: loads.append(route))
    press(page)
    recorded(page, submits, 1)
    submits[0].fulfill(status=409, json={"error": "reload_required"})
    recorded(page, loads, 1)
    page.clock.fast_forward(3_700_000 if ended else 600_000)
    page.clock.run_for(1_000)
    if closed:
        loads[0].fulfill(status=503, json=MAINTENANCE)
    else:
        loads[0].abort()
    page.wait_for_timeout(100)
    if ended:
        screen = page.locator("#session-expired")
        expect(screen.get_by_text(UNSENT)).to_be_visible()
        expect(screen.get_by_text(UNCERTAIN)).to_be_hidden()
        expect(message(page)).to_be_hidden()
        return
    words = "Your response was not sent yet" if closed else "could not be submitted"
    expect(message(page)).to_contain_text(words)
    sign_out(page)
    expect(page.get_by_role("dialog", name=QUESTION[0])).to_be_visible()


@pytest.mark.parametrize("accepted", [True, False])
def test_the_next_press_after_a_sleep_settles_the_doubt_only_when_accepted(
    page, component_origin, accepted
):
    """Pressing Submit again proves nothing of the first: a 403 then still
    leaves it in doubt."""
    held, _ = slept(page, component_origin)
    still_working(page, held, [])
    answer_late(page, held, 503, {"error": "temporarily_unavailable"})
    unconfirmed(page)
    press(page)
    recorded(page, held, 2)
    if accepted:
        answer_late(page, held, 200, {"accepted": True})
        expect(thanked(page)).to_be_visible()
        expect(page.locator("#session-expired")).to_be_hidden()
    else:
        answer_late(page, held, 403, {"error": "session_ended"})
        ended = page.locator("#session-expired")
        expect(ended.get_by_text(UNCERTAIN)).to_be_visible()
        expect(ended.get_by_text(UNSENT)).to_be_hidden()


@pytest.mark.parametrize("told", ["accepted", "refused"])
def test_an_answer_after_the_limit_changes_nothing(page, component_origin, told):
    """The message stands, and the ended screen later claims nothing either."""
    from playwright.sync_api import Error

    held = []
    errors = on_review(
        page, component_origin, lambda route: held.append(route), paused=True
    )
    press(page)
    recorded(page, held, 1)
    page.clock.run_for(LIMIT)
    unconfirmed(page)
    # An engine may refuse to answer a request that is gone.
    with suppress(Error):
        if told == "accepted":
            held[0].fulfill(json={"accepted": True})
        else:
            refusal(held[0])
    # Time for a late answer to do harm.
    page.wait_for_timeout(100)
    unconfirmed(page)
    expect(thanked(page)).to_have_count(0)
    page.route(
        "**/family/presence",
        lambda route: route.fulfill(status=403, json={"error": "session_ended"}),
    )
    page.clock.fast_forward(31_000)
    ended = page.locator("#session-expired")
    expect(ended).to_be_visible()
    expect(ended.get_by_text(UNCERTAIN)).to_be_visible()
    expect(ended.get_by_text(UNSENT)).to_be_hidden()
    assert errors == []


def test_a_lost_answer_gives_the_controls_back(page, component_origin):
    """The same message at once, when the connection itself fails."""
    on_review(page, component_origin, lambda route: route.abort())
    submit_button(page).click()
    unconfirmed(page)
    ready(page)


def test_a_refused_retry_leaves_the_first_try_in_doubt(page, component_origin):
    """The refusal is of the second try only; the first may have arrived."""
    tries = []

    def submit(route):
        """Lose the first answer; refuse the second try."""
        tries.append(route.request)
        if len(tries) == 1:
            route.abort()
        else:
            refusal(route)

    on_review(page, component_origin, submit)
    submit_button(page).click()
    unconfirmed(page)
    ready(page)
    with page.expect_response("**/family/submit"):
        submit_button(page).click()
    ready(page)
    unconfirmed(page)
    assert len(tries) == 2


def test_a_refused_submit_gives_the_controls_back(page, component_origin):
    """With none in doubt it is said to be not submitted, as before."""
    on_review(page, component_origin, refusal)
    submit_button(page).click()
    expect(message(page)).to_contain_text("The response could not be submitted.")
    ready(page)
