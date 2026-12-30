"""The Family form in a session Open form started (#3096, F-15 of #3079).

The notice that marks it, on every step through the thank-you page and
under the Testing banner; its ended screen, whose words and ways on are for
Staff; and the refused page's way back. An ordinary Family session shows
none of it and never links to the Admin portal. The real family.html and its
scripts, with the form's boundary answered by routes (the reports spec,
"Open form"; the parishioner-portal spec, "Form state and navigation").
"""

import re

import pytest

from .test_components import axe_violations
from .test_dark_scheme import family_colours, family_colours_of, family_leftovers
from .test_family_maintenance import MAINTENANCE
from .test_family_pages import paged_form
from .test_family_remaining_pages import at_end
from .test_family_response import (
    answer,
    answer_cards,
    current_page,
    expect,
    prepare,
    review,
    show,
)
from .test_family_status_screens import REASONS, UNSENT, box, failing, fits

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

MARK = (
    "Opened by parish staff with Open form. "
    "Responses submitted here are marked as entered by Staff."
)
REPLACED = (
    "You are no longer signed in to this form. You may have submitted it, opened "
    "this or another Family's form, or signed out, in another tab or window, or "
    "you may no longer have access to Open form."
)
# After a Submit with no answer: the form's own message, then, once the session
# has ended, the ended screen's check-it line. Each reader's whole words, so
# neither reader can be given the other's way to check.
UNCERTAIN = {
    True: (
        "We could not confirm that your response arrived. Keep this page open and "
        "choose Submit again; sending it twice does no harm. If it keeps "
        "happening, tell an Administrator.",
        "If you just submitted, choose Open form again to check the last "
        "submission time.",
    ),
    False: (
        "We could not confirm that your response arrived. Keep this page open and "
        "choose Submit again; sending it twice does no harm. If it keeps "
        "happening, call the parish office at +1 (202) 555-0100.",
        "If you just submitted, sign in again to check your last submission time.",
    ),
}
# Whether a button's words stay inside it, clear of its left and right edges.
WORDS_INSIDE = """(link) => { const range = document.createRange();
  range.selectNodeContents(link);
  const words = range.getBoundingClientRect(), button = link.getBoundingClientRect();
  return words.left >= button.left + 4 && words.right <= button.right - 4 &&
    words.top >= button.top && words.bottom <= button.bottom; }"""
ADMIN_LINKS = '[href*="admin" i], [action*="admin" i]'


def back_button(page, screen):
    """The screen's way to Home, a full-width 44 px link to the Admin portal."""
    link = page.get_by_role("link", name="Return to the Admin portal")
    expect(link).to_have_count(1)
    expect(link).to_be_visible()
    expect(link).to_have_attribute("href", "/admin/")
    assert abs(box(link)["width"] - box(screen)["width"]) <= 1
    assert box(link)["height"] >= 44
    # A label wider than the button wraps: never past its edges at 320 px.
    assert link.evaluate(WORDS_INSIDE)
    expect(page.get_by_role("link", name="Sign in again")).to_have_count(0)
    return link


def refuse_presence(page):
    """The server ends the session: the next presence beat gets a 403."""
    page.route(
        "**/family/presence", lambda route: route.fulfill(status=403, body="Forbidden")
    )
    page.clock.fast_forward(31_000)


@pytest.mark.parametrize("assisted", [True, False])
def test_only_an_open_form_session_is_marked_on_every_page(
    page, component_origin, axe_source, assisted
):
    """The notice stays put from the first step through Review and Thank you;
    a Family's own session has no notice and no Admin link on any of them."""
    prepare(
        page,
        component_origin,
        assisted=assisted,
        form=paged_form(),
        submit=lambda route: route.fulfill(json={"accepted": True}),
    )
    notice = page.locator("[data-assisted]")
    links = page.locator("[data-step-link]")
    expect(links.first).to_be_attached()
    places = []

    def check():
        """This page's notice, or its absence, and where it is."""
        if assisted:
            expect(notice).to_be_visible()
            expect(notice).to_have_text(MARK)
            page.evaluate("window.scrollTo(0, 0)")
            places.append(box(notice))
        else:
            expect(notice).to_have_count(0)
            expect(page.get_by_text("Open form")).to_have_count(0)
            expect(page.locator(ADMIN_LINKS)).to_have_count(0)

    for _ in range(links.count()):
        check()
        if current_page(page) == "financial":
            # The annual pledge is required; zero is a valid answer.
            page.get_by_label("Annual pledge in dollars").fill("0")
        answer_cards(page)
        page.get_by_role("button", name="Next", exact=True).click()
    submit = page.get_by_role("button", name="Submit to Sample Parish")
    expect(submit).to_be_visible()
    check()
    submit.click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    check()
    # It never moves from page to page (UI-R-011).
    assert all(place == places[0] for place in places)
    if assisted:
        # Staff's ways on from the thank-you page (#3114), below its words:
        # the directory first, for the next Family (#4046), at any width.
        for width in (1366, 390, 320):
            page.set_viewport_size({"width": width, "height": 844})
            thanks, flow = (
                page.locator(".family-thanks"),
                page.locator("#family-flow"),
            )
            home = back_button(page, flow)
            directory = page.get_by_role(
                "link", name="Return to Campaign Family directory"
            )
            expect(directory).to_be_visible()
            expect(directory).to_have_attribute("href", "/admin/reports/families/")
            assert directory.get_attribute("target") is None
            assert directory.evaluate(WORDS_INSIDE)
            assert abs(box(directory)["width"] - box(flow)["width"]) <= 1
            assert box(directory)["height"] >= 44
            assert box(directory)["y"] > box(thanks)["y"] + box(thanks)["height"]
            assert box(home)["y"] >= box(directory)["y"] + box(directory)["height"] + 8
            assert fits(page)
        assert axe_violations(page, axe_source) == []


# The fixture's earlier response (three days before NOW) in the browser's own
# zone, Los Angeles, in the default date format.
EARLIER = "September 7, 2026 at 5:00 AM PDT"
ADVICE = "If you are entering an older paper form, ask the Family first."
WHO = {
    "named": "Example, Ann and Bo · Envelope number 1207",
    "online": "Example, Ann and Bo · Envelope number 1207",
    "staff": (
        "Example-Montgomery-Featherstonehaugh / Exampleton, Ann / Bo"
        " · Family DUID 12345"
    ),
}


@pytest.mark.parametrize("width", [320, 390, 1366])
@pytest.mark.parametrize("family", ["named", "online", "staff"])
def test_the_notice_names_the_family_and_its_earlier_answer(
    page, component_origin, axe_source, family, width
):
    """#4352: whose form it is on every page, Review and Thank you included,
    and the earlier answer with its time in this browser's zone. It never
    moves while the form is filled in; after Submit the earlier answer, which
    no longer counts, goes, and the notice is information. It has no live
    role, so neither change is said over the page."""
    page.set_viewport_size({"width": width, "height": 844 if width < 1000 else 768})
    prepare(
        page,
        component_origin,
        assisted=family,
        form=paged_form(),
        submit=lambda route: route.fulfill(json={"accepted": True}),
    )
    notice = page.locator("[data-assisted]")
    who, earlier = (
        page.locator("#family-assisted-family"),
        page.locator("#family-assisted-earlier"),
    )
    how = {"online": "online", "staff": "entered by Staff"}.get(family)
    said = f"This Family already submitted on {EARLIER}, {how}."
    links = page.locator("[data-step-link]")
    expect(links.first).to_be_attached()
    places = []

    def check():
        """The notice's words and place on this page."""
        expect(who).to_be_visible()
        expect(who).to_have_text(WHO[family])
        if how:
            expect(earlier).to_have_text(f"{said} {ADVICE}")
        else:
            expect(earlier).to_have_count(0)
        page.evaluate("window.scrollTo(0, 0)")
        places.append(box(notice))
        assert fits(page)

    # Its paragraphs stand apart.
    expect(who).to_be_visible()
    marked = box(page.locator("#family-assisted-text"))
    assert marked["y"] - box(who)["y"] - box(who)["height"] >= 4
    # Heard with the first heading, top first (#3115).
    heading = page.locator('[data-page="intro"] h1')
    expect(heading).to_be_focused()
    expect(heading).to_have_accessible_description(
        re.compile("^" + re.escape(f"{WHO[family]} {MARK}" + (f" {said}" * bool(how))))
    )
    for _ in range(links.count()):
        check()
        if current_page(page) == "financial":
            page.get_by_label("Annual pledge in dollars").fill("0")
        answer_cards(page)
        page.get_by_role("button", name="Next", exact=True).click()
    submit = page.get_by_role("button", name="Submit to Sample Parish")
    expect(submit).to_be_visible()
    check()
    assert all(place == places[0] for place in places)
    at_end(page)
    assert axe_violations(page, axe_source) == []
    submit.click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    expect(who).to_have_text(WHO[family])
    expect(page.get_by_text("This Family already submitted")).to_be_hidden()
    expect(notice).to_have_class("notice notice-info")
    expect(notice.locator("use")).to_have_attribute("href", re.compile("#i-info$"))
    assert notice.get_attribute("role") is None
    assert fits(page)
    assert axe_violations(page, axe_source) == []


def test_the_ended_screen_still_names_the_family(page, component_origin):
    """#4352: another Family's form took this tab's session: the tab's notice
    is its own Family's still, so nobody takes it for the other one's."""
    prepare(page, component_origin, assisted="online")
    refuse_presence(page)
    expect(page.locator("#session-expired")).to_be_visible()
    expect(page.locator("#family-assisted-family")).to_have_text(WHO["online"])


def test_the_testing_banner_stays_the_top_most_bar(page, component_origin):
    """In Testing both show, the Testing banner first, apart from each other."""
    prepare(page, component_origin, testing=True, assisted=True)
    testing, notice = page.locator(".family-testing"), page.locator("[data-assisted]")
    expect(testing).to_be_visible()
    expect(notice).to_be_visible()
    assert box(testing)["y"] + box(testing)["height"] < box(notice)["y"]


@pytest.mark.parametrize("cause", ["idle", "other"])
def test_the_ended_screen_sends_staff_back_to_the_admin_portal(
    page, component_origin, cause
):
    """The same screen with words for Staff: the reason, what happened to the
    answers, and two full-width ways back: the directory, where Open form is,
    then Home (#4332)."""
    page.set_viewport_size({"width": 390, "height": 844})
    prepare(page, component_origin, assisted=True)
    if cause == "other":
        refuse_presence(page)
    else:
        page.clock.fast_forward(3_700_000)
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_text("Your session has ended")
    expect(title).to_be_focused()
    screen = page.locator("#session-expired")
    notice = screen.get_by_role("alert")
    expect(notice).to_contain_text(REPLACED if cause == "other" else REASONS["idle"])
    expect(notice).to_contain_text(UNSENT)
    expect(
        screen.get_by_text("To continue, choose Open form again in the Admin portal.")
    ).to_be_visible()
    expect(page.get_by_text("Family code")).to_have_count(0)
    for width in (390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        home = back_button(page, screen)
        directory = screen.get_by_role(
            "link", name="Return to Campaign Family directory"
        )
        expect(directory).to_have_attribute("href", "/admin/reports/families/")
        assert directory.evaluate(WORDS_INSIDE)
        assert abs(box(directory)["width"] - box(screen)["width"]) <= 1
        assert box(directory)["height"] >= 44
        assert box(directory)["y"] > box(notice)["y"] + box(notice)["height"]
        assert box(home)["y"] >= box(directory)["y"] + box(directory)["height"] + 8
        assert fits(page)


def cancel_and_sign_out(page):
    """Press Cancel and sign out in the editing page's button row."""
    nav = page.locator(".family-nav")
    nav.get_by_role("button", name="Cancel and sign out").click()


@pytest.mark.parametrize("dirty", [False, True])
@pytest.mark.parametrize("assisted", [True, False])
def test_a_stale_tab_shows_the_ended_screen_instead_of_signing_out(
    page, component_origin, assisted, dirty
):
    """#3207: a later sign-in in this browser (another Family's Open form, or
    another household's link) has taken this tab's session, so the server
    refuses its token. Cancel and sign out asks first with the keepalive,
    then shows the ended screen with the reason for a session the server
    ended, and sends no sign-out, which would be refused anyway. With
    unsubmitted changes, the discard question still comes first."""
    prepare(page, component_origin, assisted=assisted)
    checks, sign_outs = [], []

    def refuse(route):
        """The stale token's answer: the CSRF refusal's plain 403."""
        checks.append(route.request)
        route.fulfill(status=403, body="Access is not authorized.\n")

    def sign_out(route):
        """A sign-out that should never be sent, answered so nothing hangs."""
        sign_outs.append(route.request)
        route.fulfill(body="Signed out")

    page.route("**/family/keepalive", refuse)
    page.route("**/family/logout", sign_out)
    if dirty:
        show(page, page.get_by_label("First name (required)")).fill("Changed")
    cancel_and_sign_out(page)
    if dirty:
        answer(page)
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_text("Your session has ended")
    expect(title).to_be_focused()
    notice = page.locator("#session-expired").get_by_role("alert")
    expect(notice).to_contain_text(REPLACED if assisted else REASONS["other"])
    expect(notice).to_contain_text(UNSENT)
    expect(page.get_by_role("button", name="Cancel and sign out")).to_have_count(0)
    if assisted:
        back_button(page, page.locator("#session-expired"))
    else:
        expect(page.get_by_role("link", name="Sign in again")).to_be_visible()
        expect(page.locator(ADMIN_LINKS)).to_have_count(0)
    # The check is the empty keepalive with the page's own token, sent once.
    assert len(checks) == 1
    assert checks[0].headers["x-csrftoken"] == "a" * 64
    assert not checks[0].post_data
    assert sign_outs == []


@pytest.mark.parametrize("assisted", [True, False])
def test_a_current_tab_checks_then_signs_out(page, component_origin, assisted):
    """#3207: the session is still this tab's, so the keepalive is answered
    and the sign-out goes on, after it, as the form's own submission."""
    prepare(page, component_origin, assisted=assisted)
    order = []

    def reply(route):
        """Record which boundary was reached, in order, and answer it."""
        order.append(route.request.url.rsplit("/", 1)[1])
        if order[-1] == "logout":
            route.fulfill(body="Signed out")
        else:
            route.fulfill(json={})

    page.route("**/family/keepalive", reply)
    page.route("**/family/logout", reply)
    cancel_and_sign_out(page)
    expect(page.locator("body")).to_have_text("Signed out")
    assert order == ["keepalive", "logout"]


@pytest.mark.parametrize("assisted", [True, False])
def test_a_check_that_never_answers_lets_the_sign_out_go_on(
    page, component_origin, assisted
):
    """#3207: a hung keepalive must not hold the button busy for good. The
    check is abandoned after ten seconds (on the page's clock) and the
    sign-out goes on as the form's own submission; the server's token check
    still decides."""
    prepare(page, component_origin, assisted=assisted)
    held, sign_outs = [], []

    def hang(route):
        """Never answer: the route is neither fulfilled nor continued."""
        held.append(route)

    def sign_out(route):
        """Record the sign-out and answer it."""
        sign_outs.append(route.request)
        route.fulfill(body="Signed out")

    page.route("**/family/keepalive", hang)
    page.route("**/family/logout", sign_out)
    cancel_and_sign_out(page)
    expect(page.get_by_role("button", name="Cancel and sign out")).to_have_attribute(
        "aria-disabled", "true"
    )
    page.clock.fast_forward(5_000)
    assert sign_outs == []
    page.clock.fast_forward(6_000)
    expect(page.locator("body")).to_have_text("Signed out")
    assert len(held) == 1
    assert len(sign_outs) == 1


@pytest.mark.parametrize("kind", ["failed", "maintenance"])
def test_the_notice_stays_on_the_load_failure_screens(page, component_origin, kind):
    """The form didn't load, or the site is closed for maintenance: the notice
    still shows, above the screen's title."""

    def load(route):
        """Refuse every form load in this screen's way."""
        if kind == "failed":
            failing(route)
        else:
            route.fulfill(status=503, json=MAINTENANCE)

    prepare(page, component_origin, assisted=True, load=load)
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_text(
        "The form didn't load"
        if kind == "failed"
        else "Sorry, the site is temporarily unavailable"
    )
    notice = page.locator("[data-assisted]")
    expect(notice).to_be_visible()
    expect(notice).to_have_text(MARK)
    assert box(notice)["y"] + box(notice)["height"] <= box(title)["y"]


@pytest.mark.parametrize("assisted", [True, False])
def test_an_uncertain_submit_says_how_this_reader_checks(
    page, component_origin, assisted
):
    """A Submit with no answer says to choose Submit again (#4292), and whom to
    tell when that does not help (#3317). After the end Staff choose Open form
    again, never sign in as the Family."""
    prepare(
        page, component_origin, assisted=assisted, submit=lambda route: route.abort()
    )
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    unconfirmed, ended = UNCERTAIN[assisted]
    message = page.locator("#family-flow-message")
    expect(message).to_have_text(unconfirmed)
    # Submit is at the foot of a long page and the message at its top (#3317).
    expect(message).to_be_focused()
    expect(message).to_be_in_viewport(ratio=1)
    expect(message).to_have_class("notice notice-warning")
    refuse_presence(page)
    line = page.locator("[data-session-uncertain]")
    expect(line).to_be_visible()
    expect(line).to_have_text(ended)
    expect(page.get_by_text(UNSENT)).to_be_hidden()


@pytest.mark.parametrize("width", [320, 390, 1366])
@pytest.mark.parametrize("refusal", ["refused", "unavailable"])
def test_the_refused_page_leads_back_to_the_admin_portal(
    page, component_origin, axe_source, refusal, width
):
    """Open form not available, or its hand-off throttled or unavailable
    (#3114): two full-width buttons under the words, the directory's first
    (#4403), and no way to the Family sign-in. ``test_family_shell.py`` runs
    axe on the refused page in both schemes; this runs it on the other."""
    page.set_viewport_size({"width": width, "height": 844})
    if refusal == "refused":
        page.goto(component_origin + "/family-assist-refused")
        words = page.get_by_text("This Open form request did not work.")
    else:
        page.goto(component_origin + "/denied-assisted")
        words = page.get_by_role("status")
        expect(words).to_have_text(
            "Sign-in is temporarily unavailable. Please try again later."
        )
        expect(page.get_by_role("link", name="Try signing in again")).to_have_count(0)
        assert axe_violations(page, axe_source) == []
    # The card's full width, as its heading's.
    heading = page.get_by_role("heading", level=1)
    home = back_button(page, heading)
    directory = page.get_by_role("link", name="Return to Campaign Family directory")
    expect(directory).to_have_attribute("href", "/admin/reports/families/")
    assert directory.evaluate(WORDS_INSIDE)
    assert abs(box(directory)["width"] - box(heading)["width"]) <= 1
    assert box(directory)["height"] >= 44
    assert box(directory)["y"] > box(words)["y"] + box(words)["height"]
    assert box(home)["y"] >= box(directory)["y"] + box(directory)["height"] + 8
    assert fits(page)


def test_the_longest_family_label_stays_inside_its_button_too(page, component_origin):
    """A refused link's button, the other full-width label that may wrap at
    320 px where the font is wide: its words stay inside its edges."""
    page.set_viewport_size({"width": 320, "height": 844})
    page.goto(component_origin + "/denied-link")
    link = page.get_by_role("link", name="Enter your Family code instead")
    expect(link).to_be_visible()
    assert link.evaluate(WORDS_INSIDE)
    assert box(link)["height"] >= 44
    assert fits(page)


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 1366])
@pytest.mark.parametrize("screen", ["form", "testing", "ended"])
def test_each_screen_fits_and_passes_axe(
    page, component_origin, axe_source, screen, width, scheme
):
    """The marked form, alone and under the Testing banner, and the ended
    screen: no sideways scroll, the device's scheme, axe-clean, no error."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844 if width < 1000 else 768})
    prepare(page, component_origin, assisted=True, testing=screen == "testing")
    expect(page.locator("[data-assisted]")).to_be_visible()
    if screen == "ended":
        refuse_presence(page)
        expect(page.locator("#session-expired")).to_be_visible()
    assert fits(page)
    at_end(page)
    assert family_colours(page) == family_colours_of(scheme)
    if scheme == "dark":
        assert family_leftovers(page) == []
    assert axe_violations(page, axe_source) == []
    assert errors == []
