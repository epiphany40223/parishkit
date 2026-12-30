"""Every Member card must be answered, and keeps its earlier answer (#3319).

Next stops on a Member's page whose "Are these details right?" or "Are these
ministries right?" has no answer, focuses the question and says what to do in
the card's status line, where nothing moves. The check before Review covers
every page again. The answers are sent beside the form's own, and a later
visit starts with the ones the server gives back.
"""

import os
from copy import deepcopy
from pathlib import Path

import pytest

from .test_components import axe_violations
from .test_dark_scheme import family_colours, family_colours_of, family_leftovers
from .test_family_ministry import SERVE, ministry_form
from .test_family_ministry_card import card, facts, option, recorder, refused_with, says
from .test_family_remaining_pages import at_end
from .test_family_response import (
    advance,
    answer_cards,
    current_page,
    expect,
    form_payload,
    household,
    prepare,
    review,
    show,
    unseen,
)
from .test_family_service import service_form

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

ASK = "Choose All correct or Change details."
# What the note adds when both of a page's cards are unanswered (#3097).
LEFT = "1 more answer on this page needs checking."
QUESTIONS = {
    "3": "Are these details right?",
    "3-ministry": "Are these ministries right?",
}
FORMS = {
    "census": (form_payload, ["3"]),
    "ministry": (lambda: ministry_form(census=False), ["3-ministry"]),
    "both": (ministry_form, ["3", "3-ministry"]),
}
# The top and height of everything on the page that is drawn.
PLACES = """() => [...document.querySelectorAll(
  "[data-page]:not([hidden]) :is(h1, h2, dt, dd, legend, label, section, button)")]
  .filter((node) => node.getClientRects().length)
  .map((node) => node.getBoundingClientRect())
  .flatMap((box) => [box.top + scrollY, box.height])"""


def open_member(page, origin, form, submit=None, *, member="3"):
    """Open ``form`` on a Member's page with none of that page's cards answered.

    Returns the list that collects the page's script errors.
    """
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    prepare(page, origin, form=form, submit=submit)
    expect(page.locator("[data-step-link]").first).to_be_attached()
    while current_page(page) != f"member-{member}":
        advance(page)
    return errors


def choose_next(page):
    """Press the visible Next, as a Family would, with no card answered for it."""
    page.get_by_role("button", name="Next", exact=True).click()


def stopped(page, key):
    """The card ``key`` asks for its answer and has focus. With another card
    unanswered on the page, a screen reader also hears that (#3097)."""
    unanswered = page.locator(
        "[data-page]:not([hidden]) .card-choice:enabled:not(:has(input:checked))"
    )
    note = "" if unanswered.count() == 1 else LEFT
    error = page.locator(f"#member-{key}-card-error")
    expect(error).to_have_text(ASK)
    expect(error).to_be_in_viewport()
    first = option(page, "ok", key)
    expect(first).to_be_focused()
    for value in ("ok", "edit"):
        radio = option(page, value, key)
        expect(radio).not_to_be_checked()
        expect(radio).to_have_attribute("aria-invalid", "true")
        expect(radio).to_have_accessible_description(
            f"{ASK} {note}".strip() if value == "ok" else ASK
        )
    # Read once: the message is no live region, the status stays empty, and
    # no second note is seen beside the buttons.
    says(page, "", key)
    expect(page.locator("[data-nav-error]")).to_have_text(note)
    assert unseen(page.locator("[data-nav-error]"))
    # Stopping never opens the details.
    expect(page.locator(f"#member-{key}-details")).to_be_hidden()


def cleared(page, key):
    """The card ``key`` shows no message and no error mark."""
    expect(page.locator(f"#member-{key}-card-error")).to_be_hidden()
    expect(page.locator(f"#member-{key}-card-error")).to_have_text("")
    for value in ("ok", "edit"):
        expect(option(page, value, key)).not_to_have_attribute("aria-invalid", "true")
    expect(card(page, key).locator(".is-missing")).to_have_count(0)


def capture(page, name):
    """Save a screenshot when the run asks for them (never in CI)."""
    directory = os.environ.get("FAMILY_SCREENSHOTS")
    if directory:
        page.screenshot(path=str(Path(directory) / f"{name}.png"))


@pytest.mark.parametrize("modules", list(FORMS))
@pytest.mark.parametrize("answer", ["ok", "edit"])
def test_next_stops_until_each_card_is_answered(
    page, component_origin, modules, answer
):
    """Each card the page shows must be answered; either answer will do, and
    Change details needs no edit."""
    make, keys = FORMS[modules]
    form = make()
    errors = open_member(page, component_origin, form)
    # Each question says so in words, as a required field's label does.
    legends = page.locator('[data-page="member-3"] .card-choice > legend')
    expect(legends).to_have_text([f"{QUESTIONS[key]} (required)" for key in keys])
    capture(page, f"required-{modules}-{answer}")
    for key in keys:
        choose_next(page)
        stopped(page, key)
        option(page, answer, key).check()
        cleared(page, key)
    choose_next(page)
    expect(page.locator('[data-page="additional"]')).to_be_visible()
    assert errors == []


@pytest.mark.parametrize("stop", ["next", "review"])
@pytest.mark.parametrize("size", [(390, 664), (375, 667), (390, 844)])
def test_the_message_shows_above_the_button_row(page, component_origin, size, stop):
    """On a phone with its browser's bars, the first stop shows its reason.

    The answer is in view already, so focusing it scrolls nothing, and the
    sticky row would cover the message below it. The button is pressed where
    it is, from the top of a page with the default introductions: Playwright's
    own click scrolls the page first.
    """
    from parishkit.stewardship.accounts.content_defaults import PAGES

    page.set_viewport_size({"width": size[0], "height": size[1]})
    form = ministry_form()
    form["content"] |= {key: PAGES[key] for key in ("member_census", "ministry")}
    # Without the closing question the Member's page is the last one, whose
    # Next is the check before Review.
    form["additional_enabled"] = stop == "next"
    open_member(page, component_origin, form)
    page.evaluate("window.scrollTo(0, 0)")
    button = page.get_by_role("button", name="Next", exact=True).bounding_box()
    page.mouse.click(
        button["x"] + button["width"] / 2, button["y"] + button["height"] / 2
    )
    error = page.locator("#member-3-card-error")
    expect(error).to_have_text(ASK)
    expect(option(page, "ok", "3")).to_be_focused()
    shown = page.evaluate(
        """() => {
          const edges = (selector) =>
            document.querySelector(selector).getBoundingClientRect();
          return [edges("#member-3-card .card-choice").top,
            edges("#member-3-card-error").bottom, edges(".family-nav").top];
        }"""
    )
    assert shown[0] >= 0 and shown[1] <= shown[2], shown
    if stop == "next":
        name = page.context.browser.browser_type.name
        capture(page, f"{name}-{size[0]}x{size[1]}-light-first-stop")


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 1366])
def test_the_message_moves_nothing(
    page, component_origin, axe_source, width, scheme, browser_engine
):
    """The message, its mark and the borders come and go in place, axe-clean."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844 if width < 1000 else 900})
    errors = open_member(page, component_origin, ministry_form())
    before = page.evaluate(PLACES)
    choose_next(page)
    stopped(page, "3")
    assert page.evaluate(PLACES) == pytest.approx(before, abs=0.75)
    name = browser_engine.browser_type.name
    capture(page, f"{name}-{width}-{scheme}-details")
    at_end(page)
    assert family_colours(page) == family_colours_of(scheme)
    if scheme == "dark":
        assert family_leftovers(page) == []
    assert axe_violations(page, axe_source) == []
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    option(page, "ok", "3").check()
    cleared(page, "3")
    choose_next(page)
    stopped(page, "3-ministry")
    capture(page, f"{name}-{width}-{scheme}-ministries")
    option(page, "ok").check()
    cleared(page, "3-ministry")
    assert page.evaluate(PLACES) == pytest.approx(before, abs=0.75)
    assert errors == []


def test_forced_colours_outline_the_answers(page, component_origin):
    """Forced colours draw no border colour of ours: an outline marks them."""
    page.emulate_media(forced_colors="active")
    open_member(page, component_origin, form_payload())
    box = card(page, "3").locator(".card-option").last
    outline = "e => getComputedStyle(e).outlineStyle"
    assert box.evaluate(outline) == "none"
    choose_next(page)
    stopped(page, "3")
    # Not the focused answer, which the focus ring outlines.
    if page.evaluate("matchMedia('(forced-colors: active)').matches"):
        assert box.evaluate(outline) == "solid"


def test_the_keyboard_answers_the_question_it_lands_on(page, component_origin):
    """Space on the focused question answers it; the question says it is required."""
    open_member(page, component_origin, form_payload())
    page.get_by_role("button", name="Next", exact=True).press("Enter")
    stopped(page, "3")
    assert option(page, "ok", "3").evaluate("e => e.required")
    # Enter there is Next again, never a way past the question. Focus does not
    # move, so an alert only screen readers get says what is wrong.
    page.keyboard.press("Enter")
    expect(page.locator('[data-page="member-3"]')).to_be_visible()
    note = page.locator("[data-nav-error]")
    expect(note).to_have_text("Please check “Are these details right?”.")
    expect(note).to_have_class("notice notice-danger family-nav-error visually-hidden")
    expect(option(page, "ok", "3")).to_be_focused()
    # The answer clears it all.
    page.keyboard.press("Space")
    expect(option(page, "ok", "3")).to_be_checked()
    cleared(page, "3")
    expect(note).to_have_text("")
    expect(option(page, "ok", "3")).to_have_accessible_description("")


def with_nickname(form, value):
    """A copy of ``form`` whose first Member has another nickname on record."""
    fresh = deepcopy(form)
    for field in fresh["members"][0]["fields"]:
        if field["name"] == "nickname":
            field["value"] = value
    return fresh


def test_browser_history_cannot_skip_a_card(page, component_origin):
    """Back goes from Review to the last page, past a Member whose answer a
    refused Submit cleared; the check before Review opens that Member's page."""
    form = form_payload()
    second = deepcopy(form["members"][0])
    second["id"] = "4"
    form["members"].append(second)
    fresh = with_nickname(form, "Lex")
    errors = open_member(page, component_origin, form, refused_with(fresh))
    option(page, "ok", "3").check()
    choose_next(page)
    option(page, "ok", "4").check()
    choose_next(page)
    choose_next(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("button", name="Submit to Sample Parish")).to_have_count(0)
    page.evaluate("history.back()")
    expect(page.locator('[data-page="additional"]')).to_be_visible()
    choose_next(page)
    # Nothing was saved, so Family information asks again too (#3371).
    expect(page.locator('[data-page="household"]')).to_be_visible()
    option(page, "ok", "household").check()
    page.locator('[data-step-link="additional"]').dispatch_event("click")
    choose_next(page)
    expect(page.locator('[data-page="member-3"]')).to_be_visible()
    expect(option(page, "ok", "3")).to_be_focused()
    expect(page.locator("#member-3-card-error")).to_have_text(ASK)
    # The second Member's card asks again too: nothing was saved.
    expect(page.locator("#member-4-card-error")).to_have_text(ASK)
    assert errors == []


def test_a_cleared_all_correct_must_be_answered_again(page, component_origin):
    """A refused Submit saved nothing, so the current form's cards ask again
    (#3371), and Review stops there from any page, saying which question and
    where."""
    form = ministry_form()
    fresh = with_nickname(form, "Lex")
    errors = open_member(page, component_origin, form, refused_with(fresh))
    option(page, "ok", "3").check()
    option(page, "ok").check()
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("button", name="Submit to Sample Parish")).to_have_count(0)
    # The last page, reached by the step bar: no Next passes the Member.
    page.locator('[data-step-link="additional"]').dispatch_event("click")
    page.locator("[data-page-review]").click()
    # Nothing was saved, so Family information asks again first (#3371).
    expect(page.locator('[data-page="household"]')).to_be_visible()
    option(page, "ok", "household").check()
    page.locator('[data-step-link="additional"]').dispatch_event("click")
    page.locator("[data-page-review]").click()
    expect(page.locator('[data-page="member-3"]')).to_be_visible()
    expect(option(page, "ok", "3")).to_be_focused()
    expect(page.locator("#member-3-card-error")).to_have_text(ASK)
    note = page.locator("[data-nav-error]")
    expect(note).to_have_text(
        f"Please check “Are these details right?” on the “Alex Sample” page. {LEFT}"
    )
    # Seen, since Review moved to this page (#4303).
    expect(note).to_have_class("notice notice-danger family-nav-error")
    # The Ministry card asks again too.
    expect(option(page, "ok")).not_to_be_checked()
    option(page, "ok", "3").check()
    option(page, "ok").check()
    page.locator('[data-step-link="additional"]').dispatch_event("click")
    page.locator("[data-page-review]").click()
    expect(page.get_by_role("button", name="Submit to Sample Parish")).to_be_visible()
    assert errors == []


def test_a_redrawn_page_keeps_no_old_message(page, component_origin):
    """The "cannot participate" box redraws the page: the message goes, the
    census card is still unanswered, and Next stops on it again. The Ministry
    card, which the box hides, asks nothing."""
    errors = open_member(page, component_origin, service_form())
    choose_next(page)
    stopped(page, "3")
    page.get_by_label(SERVE).check()
    cleared(page, "3")
    choose_next(page)
    stopped(page, "3")
    option(page, "ok", "3").check()
    choose_next(page)
    expect(page.locator('[data-page="additional"]')).to_be_visible()
    assert errors == []


def test_a_member_who_moves_out_leaves_no_question(page, component_origin):
    """The cards go with the Member, and Next passes the page."""
    form = ministry_form()
    errors = open_member(page, component_origin, form)
    choose_next(page)
    stopped(page, "3")
    household(page, "moved_household")
    expect(page.locator("[data-page]:not([hidden]) .member-card")).to_have_count(0)
    expect(page.locator("[data-page]:not([hidden])").get_by_text(ASK)).to_have_count(0)
    choose_next(page)
    expect(page.locator('[data-page="additional"]')).to_be_visible()
    assert errors == []


def test_a_proposed_member_has_no_question(page, component_origin):
    """A person being added has no card, so only their fields are checked."""
    errors = open_member(page, component_origin, ministry_form())
    page.get_by_role("button", name="Add a household member").click()
    expect(page.locator("[data-page]:not([hidden]) .member-card")).to_have_count(0)
    choose_next(page)
    expect(page.get_by_label("First name (required)").last).to_be_focused()
    expect(page.locator("[data-page]:not([hidden])").get_by_text(ASK)).to_have_count(0)
    assert errors == []


def test_a_field_that_needs_the_family_answers_the_card(page, component_origin):
    """The card opened on Change details by itself; Next stops on the field."""
    form = form_payload()
    for field in form["members"][0]["fields"]:
        if field["name"] == "last_name":
            field["value"] = ""
    open_member(page, component_origin, form)
    expect(option(page, "edit", "3")).to_be_checked()
    choose_next(page)
    expect(page.get_by_label("Last name (required)")).to_be_focused()
    cleared(page, "3")


@pytest.mark.parametrize("assisted", [False, True])
def test_the_answers_are_sent_beside_the_form(page, component_origin, assisted):
    """Sent once, at Submit, apart from the answers, by Families and staff;
    a proposed Member and one who moved out have none."""
    form, bodies = ministry_form(), []
    second = deepcopy(form["members"][0])
    second["id"] = "4"
    form["members"].append(second)
    form["ministries"]["members"]["4"] = {"current": [], "join": [], "leave": []}

    def submit(route):
        bodies.append(route.request.post_data_json)
        route.fulfill(json={"accepted": True})

    prepare(page, component_origin, form=form, submit=submit, assisted=assisted)
    show(page, option(page, "edit", "3")).check()
    option(page, "ok").check()
    show(page, option(page, "ok", "4")).check()
    household(page, "moved_household", member="4")
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert set(bodies[0]) == {"baseline", "answers", "card_answers"}
    assert bodies[0]["card_answers"] == {
        "members": {"3": "edit"},
        "ministries": {"3": "ok"},
        "household": "ok",
    }


def test_a_later_visit_starts_with_the_earlier_answers(page, component_origin):
    """They count as answered: the Family may go straight to Next."""
    form, sent = ministry_form(), []
    form["card_answers"] = {"members": {"3": "ok"}, "ministries": {"3": "edit"}}
    errors = open_member(page, component_origin, form, recorder(sent))
    expect(option(page, "ok", "3")).to_be_checked()
    expect(page.locator("#member-3-details")).to_be_hidden()
    expect(option(page, "edit")).to_be_checked()
    expect(page.locator("#member-3-ministry-details")).to_be_visible()
    assert facts(page) == [("Ministries", "Choir")]
    choose_next(page)
    expect(page.locator('[data-page="additional"]')).to_be_visible()
    assert errors == []


def test_an_earlier_answer_the_server_left_out_is_asked(page, component_origin):
    """One card kept its answer; the other's facts changed, so Next asks."""
    form = ministry_form()
    form["card_answers"] = {"members": {}, "ministries": {"3": "ok"}}
    open_member(page, component_origin, form)
    expect(option(page, "ok")).to_be_checked()
    choose_next(page)
    stopped(page, "3")


def test_a_field_that_needs_the_family_outranks_an_earlier_answer(
    page, component_origin
):
    """An earlier All correct never covers a field Next would stop on."""
    form = form_payload()
    form["card_answers"] = {"members": {"3": "ok"}, "ministries": {}}
    for field in form["members"][0]["fields"]:
        if field["name"] == "last_name":
            field["value"] = ""
    open_member(page, component_origin, form)
    expect(option(page, "edit", "3")).to_be_checked()
    expect(page.get_by_label("Last name (required)")).to_be_visible()


def test_a_form_from_before_the_answers_were_kept_opens(page, component_origin):
    """A server reply without the key draws every question unanswered."""
    form = ministry_form()
    del form["card_answers"]
    errors = open_member(page, component_origin, form)
    shown = page.locator('[data-page="member-3"] .card-choice')
    expect(shown).to_have_count(2)
    expect(shown.locator("input:checked")).to_have_count(0)
    answer_cards(page)
    choose_next(page)
    expect(page.locator('[data-page="additional"]')).to_be_visible()
    assert errors == []
