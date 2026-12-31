"""What a parishioner who can't see the Family form is told (#4229).

The real page and scripts. Focus, accessible names and descriptions, the words
that live regions gain and the tab's title are the browser's own; no screen
reader runs here (the parishioner-portal spec; UI-A-001).
"""

from copy import deepcopy
from datetime import timedelta

import pytest

from .conftest import NOW
from .test_family_ministry import ministry_form
from .test_family_pages import next_page, paged_form
from .test_family_response import expect, form_payload, prepare, review, show
from .test_family_status_screens import (
    IDLE_WORDS,
    REASONS,
    SPOKEN_WORDS,
    box,
    centre,
    keepalive,
    warned,
    with_limit,
)
from .test_family_submit_working import (
    UNCERTAIN,
    on_review,
    submit_button,
    thanked,
    unconfirmed,
)
from .test_family_thank_you import SUBMITTED, submit, thanks_form
from .test_family_translated import translate
from .test_family_unsubmitted_cards import sign_out, signed_out
from .test_signed_out_page import pass_time
from .waits import recorded, same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# While ``window.alone`` is set, a press reaches the page as its click only, as
# assistive programs may send it; for "down" its release comes too. The click
# is still the browser's own.
ALONE = """for (const type of ["pointerdown", "pointerup", "keydown", "keyup"]) {
  window.addEventListener(type, (event) => {
    if (window.alone === true || (window.alone && type.endsWith(window.alone)))
      event.stopImmediatePropagation();
  }, true);
}"""
# The words in each live region that is drawn.
LIVE = """() => [...document.querySelectorAll(
    "[aria-live], [role=status], [role=alert]")]
  .filter((e) => e.getClientRects().length && e.innerText.trim())
  .map((e) => e.innerText.trim())"""
# Keep each text that a live region gains in ``window.heard``.
HEAR = """(region) => {
  window.heard = [];
  new MutationObserver((changes) => changes.forEach((change) =>
    change.addedNodes.forEach((added) => window.heard.push(added.textContent))
  )).observe(region, {childList: true, subtree: true});
}"""
# Show or hide the tab, as the page sees it.
SEEN = """(seen) => {
  Object.defineProperty(document, "hidden", {configurable: true, get: () => !seen});
  document.dispatchEvent(new Event("visibilitychange"));
}"""
LATER = {"idle_deadline": (NOW + timedelta(hours=3)).isoformat()}
MINUTE = 60_000


def heard(page):
    """What the watched region gained; the observer's records come first."""
    return page.evaluate("window.heard")


# ----- After Submit -----

NOT_SAVED = (
    "Your response was submitted, but your changes to ministries were not saved. "
    "The parish doesn't know yet, so please"
)
LEFT_OUT = [
    "Food pantry is no longer offered, so it isn't in your response.",
    "Greeters is no longer offered, so it isn't in your response.",
]
# What the page says of them all, last (#4292), its number a call link (#4388).
LAST = (
    "If you want to change or ask about any of this, call the parish office at "
    "+1\u00a0(202)\u00a0555-0100."
)


@pytest.mark.parametrize(
    ("reply", "starts", "ends"),
    [
        ({}, SUBMITTED, SUBMITTED),
        (
            {"unsaved": "ministry", "told": False},
            NOT_SAVED,
            "You are now signed out.",
        ),
        ({"notes": LEFT_OUT}, SUBMITTED, " ".join([*LEFT_OUT, LAST])),
        (
            {"unsaved": "ministry", "told": False, "notes": LEFT_OUT},
            NOT_SAVED,
            " ".join([*LEFT_OUT, LAST]),
        ),
    ],
    ids=["saved", "ministries not saved", "left out", "both"],
)
def test_the_thank_you_heading_says_what_happened(
    page, component_origin, reply, starts, ends
):
    """The heading that takes focus is described by the notices under it, and no
    live region says the same."""
    submit(
        page,
        component_origin,
        form=thanks_form(),
        reply={"accepted": True} | reply,
        joins=("Food pantry",),
        amount="1200",
    )
    heading = thanked(page)
    expect(heading).to_be_focused()
    notices = page.locator(".family-thanks .notice-body p").all_text_contents()
    words = " ".join(notices)
    assert words.startswith(starts) and words.endswith(ends)
    expect(heading).to_have_accessible_description(words)
    assert not [said for said in page.evaluate(LIVE) if "response" in said]


@pytest.mark.parametrize("accepted", [True, False])
def test_the_page_after_an_uncertain_submit_is_heard_once(
    page, component_origin, accepted
):
    """Accepted at the next try, the thank-you page says so with its heading. A
    session found ended has its reason in an alert, so its heading adds none."""
    tries = []

    def answer(route):
        """Lose the first answer; accept or refuse the second try."""
        tries.append(route.request)
        if len(tries) == 1:
            route.abort()
        elif accepted:
            route.fulfill(json={"accepted": True})
        else:
            route.fulfill(status=403, json={"error": "session_ended"})

    errors = on_review(page, component_origin, answer)
    campaign = page.locator(".fam-campaign").inner_text()
    submit_button(page).click()
    unconfirmed(page)
    submit_button(page).click()
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text("Thank you!" if accepted else "Your session has ended")
    expect(heading).to_be_focused()
    said = page.evaluate(LIVE)
    if accepted:
        expect(heading).to_have_accessible_description(SUBMITTED)
        assert not [words for words in said if "response" in words]
    else:
        expect(heading).to_have_accessible_description("")
        [alert] = [words for words in said if UNCERTAIN in words]
        assert REASONS["other"] in " ".join(alert.split())
    expect(page).to_have_title(f"{heading.inner_text()} · {campaign}")
    assert errors == []


# ----- The session -----


@pytest.mark.parametrize("alone", [True, "down"], ids=["click", "with release"])
def test_a_press_that_comes_as_a_click_alone_keeps_the_session(
    page, component_origin, alone
):
    """A person's click counts as work, a script's doesn't, and a mouse press is
    one piece of work however long the button is held."""
    page.add_init_script(ALONE)
    prepare(page, component_origin)
    following = page.locator("[data-page-next]")
    expect(following).to_be_visible()
    warning = warned(page)
    asked = keepalive(page, lambda route: route.fulfill(json=LATER))
    following.evaluate("button => button.click()")
    page.clock.fast_forward(16_000)
    page.wait_for_timeout(200)
    assert asked == []
    page.evaluate("alone => { window.alone = alone; }", alone)
    following.click()
    page.clock.fast_forward(16_000)
    recorded(page, asked, 1)
    expect(warning).to_be_hidden()
    # Past the hour, with nothing more done, the form is still there.
    page.clock.fast_forward(6 * MINUTE)
    page.wait_for_timeout(200)
    expect(page.locator("#session-expired")).to_be_hidden()
    assert len(asked) == 1
    page.evaluate("window.alone = false")
    page.mouse.move(*centre(following))
    page.mouse.down()
    page.clock.fast_forward(16_000)
    recorded(page, asked, 2)
    page.wait_for_timeout(200)
    page.mouse.up()
    page.clock.fast_forward(6 * MINUTE)
    page.wait_for_timeout(200)
    assert len(asked) == 2


@pytest.mark.parametrize("alone", [False, True], ids=["mouse", "click alone"])
def test_the_spoken_warning_names_the_button_that_works(page, component_origin, alone):
    """The words seen stay; those heard add how to stay signed in. One press of
    that button sends one keepalive, now and five minutes later."""
    page.add_init_script(ALONE)
    prepare(page, component_origin)
    expect(page.locator("[data-page-next]")).to_be_visible()
    warning = warned(page)
    expect(page.locator("[data-session-announce]")).to_have_text(SPOKEN_WORDS)
    expect(warning.locator("[data-session-warning-text]")).to_have_text(IDLE_WORDS)
    asked = keepalive(page, lambda route: route.fulfill(json=LATER))
    page.evaluate("alone => { window.alone = alone; }", alone)
    warning.get_by_role("button", name="Stay signed in").click()
    recorded(page, asked, 1)
    expect(warning).to_be_hidden()
    page.clock.fast_forward(6 * MINUTE)
    page.wait_for_timeout(200)
    assert len(asked) == 1


def test_a_sign_out_sends_no_second_keepalive(page, component_origin):
    """Only the sign-out's own check goes out, however long it takes: another
    could reach the server after the sign-out and be refused."""
    prepare(page, component_origin, paused=True)
    expect(page.locator("[data-page-next]")).to_be_visible()
    held = []
    page.route("**/family/keepalive", lambda route: held.append(route))
    # The page looks for work every 15 seconds: the next time in five.
    pass_time(page, 6 * MINUTE)
    pass_time(page, 10_000)
    sign_out(page)
    recorded(page, held, 1)
    pass_time(page, 7_000)
    page.wait_for_timeout(200)
    assert len(held) == 1
    held[0].fulfill(json=LATER)
    signed_out(page)


def test_stay_signed_in_sends_nothing_beside_a_sign_out(page, component_origin):
    """The sign-out ends the session, so there is nothing to extend."""
    prepare(page, component_origin)
    expect(page.locator("[data-page-next]")).to_be_visible()
    warning = warned(page)
    held = []
    page.route("**/family/keepalive", lambda route: held.append(route))
    sign_out(page)
    recorded(page, held, 1)
    warning.get_by_role("button", name="Stay signed in").click()
    page.wait_for_timeout(200)
    assert len(held) == 1
    held[0].fulfill(json=LATER)
    signed_out(page)


@pytest.mark.parametrize(
    ("status", "answer"),
    [(200, "Signed out"), (200, None), (403, None)],
    ids=["signed out", "sign-out fails", "refused"],
)
def test_a_sign_out_pressed_just_before_the_end_ends_the_session(
    page, component_origin, status, answer
):
    """#4234: the page's timer ends it while the sign-out's check, which may
    have renewed the session, is out. One sign-out still goes, unless the check
    is refused (#3207), and the ended screen stays, also when it fails."""
    checks, sign_outs, errors = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    prepare(page, component_origin, paused=True)
    expect(page.locator("[data-page-next]")).to_be_visible()

    def end(route):
        """Record the sign-out; answer it, or lose it."""
        sign_outs.append(route.request)
        route.fulfill(body=answer) if answer else route.abort()

    page.route("**/family/keepalive", lambda route: checks.append(route))
    page.route("**/family/logout", end)
    # The page looks at the time every 15 seconds, so after this jump to 13
    # seconds before the end, next at 2 seconds past it.
    page.clock.fast_forward(59 * MINUTE + 47_000)
    pass_time(page, 7_000)
    page.get_by_role("button", name="Cancel and sign out").click()
    recorded(page, checks, 1)
    # Less than the ten seconds after which the check is abandoned.
    pass_time(page, 9_000)
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_text("Your session has ended")
    assert sign_outs == []
    if status == 200:
        checks[0].fulfill(json=LATER)
        recorded(page, sign_outs, 1)
        assert sign_outs[0].method == "POST"
        assert sign_outs[0].headers["x-csrftoken"] == "a" * 64
        assert sign_outs[0].headers["x-parishkit-sign-out"] == "background"
    else:
        checks[0].fulfill(status=status, body="No")
    pass_time(page, 20_000)
    page.wait_for_timeout(200)
    assert len(sign_outs) == (1 if status == 200 else 0)
    assert len(checks) == 1
    expect(title).to_have_text("Your session has ended")
    expect(title).to_be_focused()
    expect(page.locator("#session-expired").get_by_role("alert")).to_contain_text(
        REASONS["idle"]
    )
    assert errors == []


ENDED = "Your session has ended"
# A keepalive's good answer that moves nothing: the hour the page opened with.
SAME = {"idle_deadline": (NOW + timedelta(hours=1)).isoformat()}


def ending(page, origin, *, worked=True, lost=False, **options):
    """Open the form with its clock paused and, if ``worked``, one piece of work
    done. Returns its keepalives, all held, its sign-outs and script errors."""
    checks, sign_outs, errors = [], [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    prepare(page, origin, paused=True, **options)
    expect(page.locator("[data-page-next]")).to_be_visible()

    def end(route):
        """Record the sign-out, then answer it, or lose it."""
        sign_outs.append(route.request)
        route.abort() if lost else route.fulfill(body="Signed out")

    page.route("**/family/keepalive", lambda route: checks.append(route))
    page.route("**/family/logout", end)
    if worked:
        page.keyboard.press("Shift")
    return checks, sign_outs, errors


def assert_ended(page, reason="idle"):
    """The ended screen shows, with ``reason``."""
    expect(page.get_by_role("heading", level=1)).to_have_text(ENDED)
    expect(page.locator("#session-expired").get_by_role("alert")).to_contain_text(
        REASONS[reason]
    )


@pytest.mark.parametrize("pressed", [False, True], ids=["by itself", "pressed"])
def test_a_keepalive_out_at_the_end_is_followed_by_one_sign_out(
    page, component_origin, pressed
):
    """#4242: the server may have renewed the session. The ended screen stays,
    whatever comes later, and nothing renews the session after the sign-out."""
    checks, sign_outs, errors = ending(page, component_origin, worked=not pressed)
    # The page looks at the time every 15 seconds: now, 13 seconds before the
    # end, and next at 2 seconds past it.
    page.clock.fast_forward(59 * MINUTE + 47_000)
    if pressed:
        # Past the press guard.
        pass_time(page, 1_000)
        page.get_by_role("button", name="Stay signed in").click()
    recorded(page, checks, 1)
    assert sign_outs == []
    pass_time(page, 16_000)
    assert_ended(page)
    recorded(page, sign_outs, 1)
    assert sign_outs[0].method == "POST"
    assert sign_outs[0].headers["x-csrftoken"] == "a" * 64
    assert sign_outs[0].headers["x-parishkit-sign-out"] == "background"
    checks[0].fulfill(json=LATER)
    page.keyboard.press("Shift")
    pass_time(page, 6 * MINUTE)
    page.wait_for_timeout(200)
    assert len(sign_outs) == 1 and len(checks) == 1
    assert_ended(page)
    expect(page.get_by_role("heading", level=1)).to_be_focused()
    assert errors == []


@pytest.mark.parametrize(
    ("answer", "count"),
    [
        (lambda route: route.abort(), 1),
        (lambda route: route.fulfill(json=SAME), 0),
        (lambda route: route.fulfill(status=503, body="No"), 0),
        (lambda route: route.fulfill(status=403, body="No"), 0),
    ],
    ids=["lost", "answered", "error", "refused"],
)
def test_only_a_keepalive_without_an_answer_brings_a_sign_out(
    page, component_origin, answer, count
):
    """#4242: a duplicated tab shares the session, so a page that knows how its
    keepalive ended signs nobody out; nor does a refused one (#3207). A
    sign-out that fails too is not noticed."""
    checks, sign_outs, errors = ending(page, component_origin, lost=True)
    page.clock.fast_forward(59 * MINUTE + 47_000)
    recorded(page, checks, 1)
    # Stay signed in shares the wait, so its button tells when that is over.
    pass_time(page, 1_000)
    stay = page.locator("[data-session-stay]")
    stay.click()
    expect(stay).to_have_attribute("aria-busy", "true")
    answer(checks[0])
    expect(stay).not_to_have_attribute("aria-busy", "true")
    pass_time(page, 16_000)
    assert_ended(page)
    recorded(page, sign_outs, count)
    pass_time(page, MINUTE)
    page.wait_for_timeout(200)
    assert len(sign_outs) == count and len(checks) == 1
    assert errors == []


def test_an_idle_page_signs_nobody_out(page, component_origin):
    """#4242: it sent no keepalive, or a later answer settled the one without:
    the Family may be working in a duplicated tab."""
    checks, sign_outs, errors = ending(page, component_origin)
    page.clock.fast_forward(56 * MINUTE)
    recorded(page, checks, 1)
    # The page stops waiting after 30 seconds, so the press sends another.
    pass_time(page, 31_000)
    stay = page.locator("[data-session-stay]")
    stay.click()
    recorded(page, checks, 2)
    checks[1].fulfill(json=SAME)
    expect(stay).not_to_have_attribute("aria-busy", "true")
    pass_time(page, 4 * MINUTE)
    assert_ended(page)
    page.wait_for_timeout(200)
    assert sign_outs == [] and errors == []
    # Loaded again and left alone.
    page.reload()
    expect(page.locator("[data-page-next]")).to_be_visible()
    page.clock.fast_forward(61 * MINUTE)
    assert_ended(page)
    page.wait_for_timeout(200)
    assert len(checks) == 2 and sign_outs == [] and errors == []


@pytest.mark.parametrize("frozen", [False, True])
def test_a_hidden_idle_page_signs_nobody_out(page, component_origin, frozen):
    """#4242: the Family went on in a duplicated tab after this one's keepalive
    was lost. Hidden at the limit it sends no sign-out, nor once it is shown,
    also when the browser had frozen it, so that it finds its end only then."""
    checks, sign_outs, errors = ending(page, component_origin)
    page.clock.fast_forward(50 * MINUTE)
    recorded(page, checks, 1)
    checks[0].abort()
    page.evaluate(SEEN, False)
    if frozen:
        # The time goes on, but no timer fires until the tab is shown.
        page.evaluate(
            "late => { const now = Date.now; Date.now = () => now() + late; }",
            11 * MINUTE,
        )
        expect(page.locator("#session-expired")).to_be_hidden()
    else:
        page.clock.fast_forward(11 * MINUTE)
        assert_ended(page)
    page.evaluate(SEEN, True)
    pass_time(page, 16_000)
    assert_ended(page)
    pass_time(page, MINUTE)
    page.wait_for_timeout(200)
    assert len(checks) == 1 and sign_outs == [] and errors == []


def test_an_idle_page_shown_again_before_the_end_signs_out(page, component_origin):
    """#4242: in view at the limit, it counts as any other."""
    checks, sign_outs, errors = ending(page, component_origin)
    page.clock.fast_forward(59 * MINUTE + 47_000)
    recorded(page, checks, 1)
    page.evaluate(SEEN, False)
    pass_time(page, 5_000)
    page.evaluate(SEEN, True)
    pass_time(page, 11_000)
    assert_ended(page)
    recorded(page, sign_outs, 1)
    assert errors == []


def beating(page, answer):
    """Once the page's first beat is over, answer each with ``answer``.
    Returns the beats."""
    page.wait_for_load_state("networkidle")
    beats = []

    def beat(route):
        """Record the beat, then answer it."""
        beats.append(route)
        answer(route)

    page.route("**/family/presence", beat)
    return beats


def test_an_old_tab_empties_as_soon_as_it_is_seen_again(page, component_origin):
    """#4331: another household signed in in another tab. No time passes on the
    page's clock, so only coming into view can have asked."""
    checks, sign_outs, errors = ending(page, component_origin, worked=False)
    field = show(page, page.get_by_label("First name (required)"))
    beats = beating(page, lambda route: route.fulfill(status=403, body="No"))
    page.evaluate(SEEN, False)
    page.wait_for_timeout(200)
    assert beats == []
    page.evaluate(SEEN, True)
    assert_ended(page, "other")
    expect(field).to_have_count(0)
    page.wait_for_timeout(200)
    assert len(beats) == 1
    assert checks == [] and sign_outs == [] and errors == []


def test_coming_back_to_the_form_is_no_activity(page, component_origin):
    """#4331: the form stays, no keepalive goes, and the hour ends as ever."""
    checks, sign_outs, errors = ending(page, component_origin, worked=False)
    beats = beating(page, lambda route: route.fulfill(json={"recorded": True}))
    for count in range(1, 4):
        page.evaluate(SEEN, False)
        page.clock.fast_forward(15 * MINUTE)
        with page.expect_response("**/family/presence") as answered:
            page.evaluate(SEEN, True)
        answered.value.finished()
        page.wait_for_timeout(100)
        assert len(beats) == count
        expect(page.locator("[data-page-next]")).to_be_visible()
        expect(page.locator("#session-expired")).to_be_hidden()
    page.evaluate(SEEN, False)
    page.clock.fast_forward(16 * MINUTE)
    assert_ended(page)
    assert checks == [] and sign_outs == [] and errors == []


@pytest.mark.parametrize(
    "answer",
    [
        lambda route: route.abort(),
        lambda route: route.fulfill(status=503, body="No"),
        lambda route: route.fulfill(body="<p>Sign in to this network</p>"),
    ],
    ids=["offline", "error", "not the site's"],
)
def test_a_failed_beat_on_coming_back_changes_nothing(page, component_origin, answer):
    """#4331: a phone that returns without a connection keeps its form, with
    what was typed, and asks again the next time."""
    checks, sign_outs, errors = ending(page, component_origin, worked=False)
    field = show(page, page.get_by_label("First name (required)"))
    field.fill("Typed before")
    beats = beating(page, answer)
    for count in (1, 2):
        page.evaluate(SEEN, False)
        page.evaluate(SEEN, True)
        recorded(page, beats, count)
        page.wait_for_timeout(200)
        expect(field).to_have_value("Typed before")
        expect(field).to_be_visible()
        expect(page.locator("#session-expired")).to_be_hidden()
    assert sign_outs == [] and errors == []


def test_coming_back_sends_no_second_beat_beside_one(page, component_origin):
    """#4331: however often somebody switches, one beat is out at a time."""
    _, _, errors = ending(page, component_origin, worked=False)
    beats = beating(page, lambda route: None)
    for _ in range(3):
        page.evaluate(SEEN, False)
        page.evaluate(SEEN, True)
    recorded(page, beats, 1)
    pass_time(page, 31_000)
    page.wait_for_timeout(200)
    assert len(beats) == 1
    with page.expect_response("**/family/presence") as answered:
        beats[0].fulfill(json={"recorded": True})
    answered.value.finished()
    page.wait_for_timeout(100)
    page.evaluate(SEEN, False)
    page.evaluate(SEEN, True)
    recorded(page, beats, 2)
    assert errors == []


@pytest.mark.parametrize(("minutes", "count"), [(25, 1), (61, 0)])
def test_a_sleep_past_the_end_brings_a_sign_out_while_it_can_matter(
    page, component_origin, minutes, count
):
    """#4242: the keepalive was out when the device slept. An hour after it the
    renewed session is over too, and only another tab could hold one."""
    checks, sign_outs, errors = ending(page, component_origin)
    page.clock.fast_forward(50 * MINUTE)
    recorded(page, checks, 1)
    page.clock.fast_forward(minutes * MINUTE)
    pass_time(page, 16_000)
    assert_ended(page)
    recorded(page, sign_outs, count)
    page.wait_for_timeout(200)
    assert len(sign_outs) == count and len(checks) == 1
    assert errors == []


def test_the_four_hour_limit_brings_no_sign_out(page, component_origin):
    """#4242: no keepalive extends that limit."""
    with_limit(page, component_origin, 60)
    checks, sign_outs, errors = ending(page, component_origin)
    page.clock.fast_forward(59 * MINUTE + 47_000)
    recorded(page, checks, 1)
    pass_time(page, 16_000)
    assert_ended(page, "limit")
    page.wait_for_timeout(200)
    assert sign_outs == [] and errors == []


@pytest.mark.parametrize(
    ("answer", "count", "title"),
    [
        (lambda route: route.fulfill(json={"accepted": True}), 0, "Thank you!"),
        (lambda route: route.fulfill(status=403, json={}), 0, ENDED),
        (lambda route: route.fulfill(status=503, json={"error": "busy"}), 1, ENDED),
        (lambda route: route.abort(), 1, ENDED),
    ],
    ids=["accepted", "session refused", "not saved", "lost"],
)
def test_the_sign_out_waits_for_a_submit(page, component_origin, answer, count, title):
    """#4242: beside the Submit it could get the response refused. Afterwards
    it goes only if the Submit may have left a session."""
    held = []
    checks, sign_outs, errors = ending(
        page, component_origin, submit=lambda route: held.append(route)
    )
    assert review(page)
    page.clock.fast_forward(59 * MINUTE + 47_000)
    recorded(page, checks, 1)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    recorded(page, held, 1)
    pass_time(page, 16_000)
    assert_ended(page)
    page.wait_for_timeout(200)
    assert sign_outs == []
    answer(held[0])
    recorded(page, sign_outs, count)
    page.wait_for_timeout(300)
    assert len(sign_outs) == count and errors == []
    expect(page.get_by_role("heading", level=1)).to_have_text(title)


@pytest.mark.parametrize(("status", "count"), [(200, 1), (403, 0)])
def test_a_pressed_sign_out_is_the_only_one(page, component_origin, status, count):
    """#4242: with a keepalive out as well, the sign-out's own check still
    decides, and one sign-out goes at most."""
    checks, sign_outs, errors = ending(page, component_origin)
    page.clock.fast_forward(59 * MINUTE + 47_000)
    recorded(page, checks, 1)
    pass_time(page, 7_000)
    page.get_by_role("button", name="Cancel and sign out").click()
    recorded(page, checks, 2)
    pass_time(page, 9_000)
    assert_ended(page)
    page.wait_for_timeout(200)
    assert sign_outs == []
    checks[1].fulfill(status=status, json=LATER)
    recorded(page, sign_outs, count)
    pass_time(page, 20_000)
    page.wait_for_timeout(200)
    assert len(sign_outs) == count and errors == []


def test_the_warning_shows_on_a_page_without_the_new_words(page, component_origin):
    """A page served just before an upgrade may load the script after it."""
    prepare(page, component_origin)
    expect(page.locator("[data-page-next]")).to_be_visible()
    page.locator("[data-stay-text]").evaluate(
        "words => words.removeAttribute('data-stay-text')"
    )
    expect(warned(page)).to_be_visible()
    expect(page.locator("[data-session-announce]")).to_have_text(IDLE_WORDS)


# ----- What the Ministry search found -----

NO_MATCH = "No matching ministries."
NONE_SHOWN = "Ningún ministerio coincide."


def two_searches(page, origin):
    """Two Members' lists of Ministries to join, both open; the page's clock is
    paused. Returns each one's search and its status."""
    form = ministry_form()
    form["ministries"]["options"] += [
        {"id": 11, "name": "Food drive"},
        {"id": 12, "name": "Greeters"},
    ]
    second = deepcopy(form["members"][0])
    second["id"] = "4"
    form["members"].append(second)
    form["ministries"]["members"]["4"] = {"current": [], "join": [], "leave": []}
    prepare(page, origin, form=form)
    found = []
    for member in ("4", "3"):
        details = page.locator(f"#member-{member}-ministry-details .ministry-join")
        show(page, page.locator(f"#member-{member}-ministry-details"))
        if details.get_attribute("open") is None:
            details.locator("summary").click()
        search = details.get_by_label("Search ministries")
        expect(search).to_be_visible()
        # By its attribute: the first Member's page is hidden by the end.
        found.append((search, details.locator("[role=status]")))
    page.clock.pause_at(NOW + timedelta(minutes=2))
    return found[::-1]


def test_the_ministry_search_says_what_it_found(page, component_origin):
    """Once, half a second after the last letter: how many Ministries show, in
    the words shown, or none. Each search has its own status, and nothing
    moves."""
    (search, status), (_, other) = two_searches(page, component_origin)
    expect(status).to_have_count(1)
    status.evaluate(HEAR)

    def places():
        """The search and what is below its status."""
        group = page.get_by_role("group", name="Ministries you can join")
        return [box(search), box(group), box(page.locator(".family-nav"))]

    # The letters come faster than the pause, so only the last is told.
    for letters in ("f", "fo", "foo"):
        search.fill(letters)
        page.clock.run_for(400)
        expect(status).to_have_text("")
    page.clock.run_for(200)
    expect(status).to_have_text("2 ministries match.")
    search.fill("food d")
    expect(status).to_have_text("")
    # Typing may scroll the search into view, so only from here on.
    before = places()
    page.clock.run_for(600)
    expect(status).to_have_text("1 ministry matches.")
    assert same_place(places(), before)
    # What was said goes, so nobody reading on meets it beside the list.
    page.clock.run_for(5_000)
    expect(status).to_have_text("")
    assert same_place(places(), before)
    translate(page, {NO_MATCH: NONE_SHOWN})
    search.fill("zzz")
    page.clock.run_for(600)
    expect(status).to_have_text(NONE_SHOWN)
    search.fill("")
    expect(status).to_have_text("")
    page.clock.run_for(1_000)
    assert heard(page) == ["2 ministries match.", "1 ministry matches.", NONE_SHOWN]
    expect(other).to_have_text("")


# ----- The payment -----


def test_the_payment_is_said_when_the_amount_is_left(page, component_origin):
    """The words seen follow each digit. They are heard once as the amount is
    left, once for another frequency, and not when nothing changed."""
    prepare(page, component_origin, form=paged_form())
    amount = show(page, page.get_by_label("Annual pledge in dollars"))
    amount.fill("5")
    frequency = page.get_by_label("Pledge frequency")
    frequency.select_option("monthly")
    page.clock.pause_at(NOW + timedelta(minutes=2))
    seen = page.locator("#financial-installment")
    status = page.locator(".financial-conditional").get_by_role("status")
    expect(status).to_have_count(1)
    expect(seen).not_to_have_attribute("aria-live", "polite")
    page.clock.run_for(6_000)
    expect(status).to_have_text("")
    status.evaluate(HEAR)
    amount.fill("")
    for digit, words in (("1", "$0.08"), ("2", "$1"), ("0", "$10"), ("0", "$100")):
        amount.press(digit)
        expect(seen).to_contain_text(f"{words} per month.")
        page.clock.run_for(1_000)
    assert heard(page) == []
    amount.press("Tab")
    page.clock.run_for(1_000)
    assert heard(page) == ["$100 per month."]
    amount.focus()
    amount.press("Tab")
    page.clock.run_for(1_000)
    assert heard(page) == ["$100 per month."]
    frequency.select_option("quarterly")
    expect(seen).to_have_text("$300 per quarter.")
    page.clock.run_for(1_000)
    assert heard(page) == ["$100 per month.", "$300 per quarter."]


# ----- Where the person is -----


def test_the_tab_is_named_for_its_page(page, component_origin):
    """The heading, then the campaign, on every page and after going back; a
    Member's page never puts the name in the browser's history."""
    prepare(
        page,
        component_origin,
        form=paged_form(),
        submit=lambda route: route.fulfill(json={"accepted": True}),
    )
    campaign = page.locator(".fam-campaign").inner_text()
    heading = page.locator("#family-flow h1:visible")
    titles = [
        "Welcome",
        "Family information",
        "Household member",
        "Financial stewardship",
        "Additional information",
    ]
    for index, title in enumerate(titles):
        if index:
            if index == 4:
                page.get_by_label("Annual pledge in dollars").fill("0")
            next_page(page)
        expect(page).to_have_title(f"{title} · {campaign}")
        expect(heading).to_have_text("Alex Sample" if index == 2 else title)
    page.go_back()
    expect(page).to_have_title(f"Financial stewardship · {campaign}")
    page.go_forward()
    expect(page).to_have_title(f"Additional information · {campaign}")
    assert review(page)
    expect(page).to_have_title(f"Review and submit · {campaign}")
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(thanked(page)).to_be_focused()
    expect(page).to_have_title(f"Thank you! · {campaign}")


def test_a_form_without_its_script_names_the_tab_too(page, component_origin):
    """The support script's screen, then the session's end on it (#4199)."""
    page.route("**/family-v1.js*", lambda route: route.abort())
    page.clock.install(time=NOW)
    page.goto(component_origin + "/family")
    campaign = page.locator(".fam-campaign").inner_text()
    expect(page).to_have_title(f"The form didn't load · {campaign}")
    page.clock.fast_forward(61 * MINUTE)
    expect(page).to_have_title(f"Your session has ended · {campaign}")


def test_edit_family_information_opens_at_its_heading(page, component_origin):
    """As Next opens the page: focus on the named heading, the page's top in
    view."""
    page.set_viewport_size({"width": 390, "height": 600})
    prepare(page, component_origin)
    assert review(page)
    page.get_by_role("button", name="Edit Family information").click()
    heading = page.get_by_role("heading", name="Family information", level=1)
    expect(heading).to_be_focused()
    assert page.evaluate("window.scrollY") == 0
    page.go_back()
    expect(page.get_by_role("heading", name="Review and submit")).to_be_focused()


def test_a_refused_field_is_listed_with_its_person(page, component_origin):
    """The same field of two Members gives two links that differ."""
    words = "Write it like name@example.org. Separate two with a comma."
    form = form_payload()
    second = deepcopy(form["members"][0])
    second["id"] = "4"
    next(field for field in second["fields"] if field["name"] == "first_name")[
        "value"
    ] = "Blair"
    form["members"].append(second)
    fields = {f"members.{member}.email": words for member in ("3", "4")}
    prepare(
        page,
        component_origin,
        form=form,
        submit=lambda route: route.fulfill(
            json={"accepted": False, "error": "validation", "fields": fields}
        ),
    )
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    message = page.locator("#family-flow-message")
    expect(message).to_be_focused()
    expect(message.get_by_role("link")).to_have_text(
        [
            f"{name} Sample: Email address (optional): {words}"
            for name in ("Alex", "Blair")
        ]
    )
    message.get_by_role("link").last.click()
    expect(page.locator("#member-4-email")).to_be_focused()
