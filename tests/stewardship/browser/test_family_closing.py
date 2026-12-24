"""The campaign closing while a Family is on the form (#3732).

On a form that can live into the close, a notice above it says from the start
until when it can be submitted; at the end the ended screen says that the
campaign has closed and what became of the answers. The real page and scripts,
with the server's answers routed and the clock moved (the parishioner-portal
spec, "Form state and navigation"; UI-R-011, UI-A-001).
"""

import re
from datetime import timedelta

import pytest

from .conftest import NOW
from .test_components import axe_violations
from .test_family_ministry_card import option
from .test_family_reads_alike import choose_next, open_page, send
from .test_family_remaining_pages import at_end
from .test_family_response import UNSENT, expect, form_payload, review
from .test_family_status_screens import box, fits

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

HOUSE = "household"
BEAT = 31_000
# The browser's zone is Los Angeles, seven hours behind UTC in September.
AT_FIVE_THIRTY = (NOW + timedelta(minutes=30)).isoformat()
AT_MIDNIGHT = (NOW + timedelta(hours=19)).isoformat()
NOTICE = "You can submit until {}. Nothing is saved until you submit."
TONIGHT = NOTICE.format("midnight tonight")
CONTENT = "<h1>Thank you</h1><p>Please contact the parish office.</p>"
CLOSED = {"error": "campaign_closed", "content": CONTENT}
REASON = "The campaign has closed, so this form can no longer be submitted."
UNCERTAIN = (
    "If you just submitted, your response may have been received. "
    "The parish office can check."
)
SUBMIT = "Submit to Sample Parish"


def open_late(page, origin, key, *, ends=AT_MIDNIGHT, **options):
    """Open the form of a session that can live into the campaign's close: the
    page has the notice as the server sends it, and each beat has the end."""

    def serve(route):
        """The real page with the notice shown."""
        response = route.fetch()
        body = response.text()
        for bare, shown in (
            ('tonight" hidden>', f'tonight" data-closing data-closes-at="{ends}">'),
            ('text"></p>', f'text">{TONIGHT}</p>'),
        ):
            assert body.count(bare) == 1, bare
            body = body.replace(bare, shown)
        route.fulfill(response=response, body=body)

    page.route(origin + "/family", serve)
    return open_page(
        page, origin, form_payload(), key, presence={"closes_at": ends}, **options
    )


def beat(page, **reply):
    """The next presence beat, answered with ``reply``, which the page has
    then read."""
    page.route(
        "**/family/presence",
        lambda route: route.fulfill(json={"recorded": True} | reply),
    )
    with page.expect_response("**/family/presence") as answered:
        page.clock.fast_forward(BEAT)
    answered.value.finished()
    page.evaluate("() => new Promise((done) => queueMicrotask(done))")


def refuse(page, path, reply=CLOSED):
    """Answer ``path`` with a 403."""
    page.route(path, lambda route: route.fulfill(status=403, json=reply))


def slot(page):
    """The closing notice, shown or not."""
    return page.locator("[data-campaign-closing]")


def places(page):
    """Where the form's heading, its card and the button row stand."""
    parts = (
        page.locator("#family-flow h2:visible").first,
        option(page, "ok", HOUSE),
        page.locator(".family-nav"),
    )
    return [box(part) for part in parts]


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_the_notice_is_there_from_the_start_and_nothing_moves(
    page, component_origin, axe_source, width
):
    """A repeated beat changes nothing; an extended end clears the notice,
    whose room goes only as the next page is drawn (UI-R-011)."""
    _, errors = open_late(page, component_origin, HOUSE, width=width)
    expect(slot(page)).to_be_visible()
    expect(slot(page)).to_have_text(TONIGHT)
    before = places(page)
    beat(page, closes_at=AT_MIDNIGHT)
    expect(slot(page)).to_be_visible()
    expect(slot(page)).to_have_text(TONIGHT)
    assert places(page) == before
    assert fits(page)
    assert axe_violations(page, axe_source) == []
    beat(page)
    expect(slot(page)).to_have_css("visibility", "hidden")
    assert places(page) == before
    option(page, "ok", HOUSE).click()
    choose_next(page)
    expect(slot(page)).to_have_attribute("hidden", "")
    assert errors == []


def test_the_notice_has_the_time_in_the_browsers_own_zone(page, component_origin):
    """The parish's midnight is another time here, said before the form shows."""
    open_late(page, component_origin, "intro", ends=AT_FIVE_THIRTY)
    expect(slot(page)).to_have_text(NOTICE.format("5:30 AM"))


def test_the_notice_is_heard_once_with_the_first_heading(page, component_origin):
    """As the standing notices are; it is no live region of its own."""
    open_late(page, component_origin, "intro")
    heading = page.locator("[data-page]:not([hidden]) h1")
    expect(heading).to_be_focused()
    expect(heading).to_have_accessible_description(re.compile(re.escape(TONIGHT)))
    expect(slot(page).locator("[role=status], [aria-live]")).to_have_count(0)
    choose_next(page)
    expect(heading).to_be_focused()
    expect(heading).not_to_have_accessible_description(re.compile("You can submit"))


def test_an_end_moved_near_shows_the_notice_from_the_next_page(page, component_origin):
    """Nothing moves at once, and the next page's heading says it."""
    open_page(page, component_origin, form_payload(), "intro")
    before = box(page.locator(".family-nav"))
    beat(page, closes_at=AT_MIDNIGHT)
    expect(slot(page)).to_have_attribute("data-closing", "")
    expect(slot(page)).to_be_hidden()
    assert box(page.locator(".family-nav")) == before
    choose_next(page)
    expect(slot(page)).to_be_visible()
    expect(slot(page)).to_have_text(TONIGHT)
    heading = page.locator("[data-page]:not([hidden]) h1")
    expect(heading).to_be_focused()
    expect(heading).to_have_accessible_description(re.compile(re.escape(TONIGHT)))


def test_the_notice_goes_with_the_form(page, component_origin):
    """The thank-you page has none, whatever a beat answered late says."""
    open_late(page, component_origin, HOUSE)
    option(page, "ok", HOUSE).click()
    assert review(page)
    held = []
    page.route("**/family/presence", lambda route: held.append(route))
    with page.expect_request("**/family/presence"):
        page.clock.fast_forward(BEAT)
    send(page)
    held[0].fulfill(json={"recorded": True, "closes_at": AT_MIDNIGHT})
    expect(slot(page)).to_be_hidden()
    refuse(page, "**/family/presence")
    page.clock.fast_forward(BEAT)
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    expect(page.locator("#session-expired")).to_be_hidden()
    expect(slot(page)).to_be_hidden()


def closed_screen(page, line=UNSENT):
    """The ended screen of a closed campaign, with ``line`` about the answers."""
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_text("Sorry, the campaign is over")
    expect(title).to_have_count(1)
    expect(title).to_be_focused()
    screen = page.locator("#session-expired")
    alert = screen.get_by_role("alert")
    expect(alert.get_by_text(REASON)).to_be_visible()
    for words in (UNSENT, UNCERTAIN):
        expect(alert.get_by_text(words)).to_be_visible(visible=words == line)
    # Signing in again could not work.
    expect(page.get_by_role("link", name="Sign in again")).to_have_count(0)
    expect(page.locator("[data-campaign-closing]")).to_be_hidden()
    return screen


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("content", [CONTENT, ""])
def test_a_refused_beat_says_that_the_campaign_closed(
    page, component_origin, axe_source, content, width
):
    """The parish's own words, their headings under the h1, or, without any,
    the line with the parish office's number."""
    _, errors = open_page(page, component_origin, form_payload(), HOUSE, width=width)
    refuse(page, "**/family/presence", CLOSED | {"content": content})
    page.clock.fast_forward(BEAT)
    screen = closed_screen(page)
    call = screen.get_by_text("If you have questions, call the parish office at")
    expect(call).to_be_visible(visible=not content)
    if content:
        expect(screen.get_by_role("heading", level=2)).to_have_text("Thank you")
        expect(screen.get_by_text("Please contact the parish office.")).to_be_visible()
    at_end(page)
    assert fits(page)
    assert axe_violations(page, axe_source) == []
    assert errors == []


def test_the_reason_outranks_the_tabs_own_deadline(page, component_origin):
    """Refused within the last minute of the idle hour, it is still the end."""
    open_page(page, component_origin, form_payload(), HOUSE)
    refuse(page, "**/family/presence")
    page.clock.fast_forward(59 * 60 * 1000 + 30_000)
    closed_screen(page)


def test_a_refused_submit_says_that_the_campaign_closed(page, component_origin):
    """Submit itself meets the end: the answers were not submitted."""
    open_page(
        page,
        component_origin,
        form_payload(),
        HOUSE,
        submit=lambda route: route.fulfill(status=403, json=CLOSED),
    )
    option(page, "ok", HOUSE).click()
    assert review(page)
    page.get_by_role("button", name=SUBMIT).click()
    closed_screen(page)


@pytest.mark.parametrize("told_by", ["beat", "submit"])
def test_after_an_uncertain_submit_it_claims_nothing(page, component_origin, told_by):
    """A Submit whose answer was lost may have been received, whichever later
    request is refused, a second Submit included."""
    replies = []

    def submit(route):
        """Lose the first answer, then refuse."""
        replies.append(route.request)
        if len(replies) == 1:
            route.abort()
        else:
            route.fulfill(status=403, json=CLOSED)

    open_page(page, component_origin, form_payload(), HOUSE, submit=submit)
    option(page, "ok", HOUSE).click()
    assert review(page)
    page.get_by_role("button", name=SUBMIT).click()
    expect(page.locator("#family-flow-message")).to_contain_text("could not confirm")
    if told_by == "beat":
        refuse(page, "**/family/presence")
        page.clock.fast_forward(BEAT)
    else:
        page.get_by_role("button", name=SUBMIT).click()
    closed_screen(page, UNCERTAIN)


def test_an_accepted_submit_wins_over_the_close(page, component_origin):
    """A beat refused while the Submit is out claims nothing; its answer then
    draws the thank-you page."""
    held = []
    open_page(
        page,
        component_origin,
        form_payload(),
        HOUSE,
        submit=lambda route: held.append(route),
    )
    option(page, "ok", HOUSE).click()
    assert review(page)
    page.get_by_role("button", name=SUBMIT).click()
    expect(page.get_by_role("button", name=SUBMIT)).to_be_disabled()
    refuse(page, "**/family/presence")
    page.clock.fast_forward(BEAT)
    closed_screen(page, UNCERTAIN)
    held[0].fulfill(json={"accepted": True})
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    expect(page.locator("#session-expired")).to_be_hidden()


def test_a_returning_family_is_not_told_that_its_response_is_lost(
    page, component_origin
):
    """Its form shows the answers it submitted earlier, and it only looks."""
    form = form_payload()
    form["last_submitted_at"] = "2026-09-06T12:00:00+00:00"
    form["last_submitted_display"] = "September 6, 2026 at 8:00 AM EDT"
    form["card_answers"].update(members={"3": "ok"}, household="ok")
    open_page(page, component_origin, form, HOUSE)
    refuse(page, "**/family/presence")
    page.clock.fast_forward(BEAT)
    screen = closed_screen(page)
    expect(screen).not_to_contain_text("our answers")


def test_a_refused_form_load_says_that_the_campaign_closed(page, component_origin):
    """The page opened just before the end, its form asked for just after."""
    page.route("**/family/presence", lambda route: route.fulfill(json={}))
    page.route("**/family/form", lambda route: route.fulfill(status=403, json=CLOSED))
    page.goto(component_origin + "/family")
    closed_screen(page)


def test_cancel_and_sign_out_after_the_end_says_so(page, component_origin):
    """Its check (the keepalive) is refused, so the screen says why."""
    open_page(page, component_origin, form_payload(), HOUSE)
    refuse(page, "**/family/keepalive")
    page.get_by_role("button", name="Cancel and sign out").click()
    closed_screen(page)
