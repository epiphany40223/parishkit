"""The Family form's Member pages in family panels (#2668, F3 of #2582).

A Member's page is the household question, then Name, About, Contact and
Ministry participation panels; prefix, suffix, nickname and maiden name sit
behind "More name fields", open whenever they hold anything; the language
is one drop-down with a "Which language?" box only for Another language;
the household question is three radio buttons, first under Change details,
whose moved out or died is confirmed in place (#3051); each Member field
has one line for its error or its status; and the email opt-out is a
checkbox that keeps a parish record's "no answer".
"""

import re
from copy import deepcopy

import pytest

from .test_components import axe_violations
from .test_family_field_errors import PAGE_TOP, PLACES, assert_axe, assert_unmoved
from .test_family_ministry import begin, ministry_form
from .test_family_response import (
    expect,
    form_payload,
    household,
    member_field,
    prepare,
    review,
    show,
    unseen,
    visit_every_page,
)
from .test_family_service import SERVE, service_form
from .test_member_requests import fill_new
from .waits import eventually, painted

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PANELS = {
    "household": ["confirmed"],
    "name": ["first_name", "middle_name", "last_name", "prefix", "suffix"],
    "about": ["birth_date", "gender", "marital_status", "language"],
    "contact": ["email", "mobile_phone", "home_phone", "work_phone"],
}
# The household question, its panel's heading and its group's name (#3051).
QUESTION = "Does this person still live in this household?"


def recorder(sent):
    """Capture the one final Submit's answers, then accept it."""

    def submit(route):
        sent.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    return submit


def submit_all(page):
    """Review, then Submit, as a Family would."""
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!")).to_be_visible()


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_a_member_page_is_four_panels(page, component_origin, axe_source, width):
    """The household question first (#3051), then Name, About, Contact, then
    the Ministry card and its choices (#2998)."""
    page.set_viewport_size({"width": width, "height": 844})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    begin(page, component_origin, ministry_form(), None)
    show(page, page.locator("#member-3-first_name"))
    shown = page.locator("[data-page]:not([hidden])")
    expect(
        shown.locator(":is(.member-card, .member-panel, .ministry-panel) > h2")
    ).to_have_text(
        [
            "What the parish has",
            QUESTION,
            "Name",
            "About Alex",
            "Contact",
            "Ministry participation",
            "Ministry choices",
        ]
    )
    for panel, names in PANELS.items():
        for name in names:
            expect(
                page.locator(f"#member-3-{panel}-panel #member-3-{name}")
            ).to_have_count(1)
    # Every field is still in the page, in the order the panels give it.
    tops = [
        page.locator(f"#member-3-{panel}-panel").bounding_box()["y"] for panel in PANELS
    ]
    assert tops == sorted(tops)
    # The About heading follows the first name as it is typed.
    page.locator("#member-3-first_name").fill("Francis")
    expect(page.locator("#member-3-about-heading")).to_have_text("About Francis")
    expect(page.get_by_role("heading", level=1)).to_have_count(1)
    # Scanned at the page's end, where the sticky button row covers no
    # control. Firefox scrolls the typed-in field's caret into view at its
    # next refresh, not at once (waits.painted): unless that deferred scroll
    # lands first, it can pull the window back mid-scan and leave another
    # control under the row, which axe counts as an obscured target. So the
    # typing settles, the field is left, and the scroll is repeated until the
    # window rests at the end.
    painted(page)
    page.locator("#member-3-first_name").blur()
    eventually(
        page,
        """() => { const end = document.documentElement.scrollHeight;
          window.scrollTo(0, end);
          return Math.ceil(window.scrollY + window.innerHeight) >= end; }""",
    )
    painted(page)
    assert axe_violations(page, axe_source) == []
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert errors == []


def test_more_name_fields_start_closed_beside_the_card(page, component_origin):
    """Closed even with a value; the Family's opening survives a redraw."""
    form = form_payload()
    member_field(form, "nickname")["value"] = "Al"
    prepare(page, component_origin, form=form)
    more = page.locator("#member-3-more-names")
    expect(more).not_to_have_attribute("open", "")
    expect(show(page, page.locator("#member-3-nickname"))).to_have_value("Al")
    expect(more).to_have_attribute("open", "")
    # Moving the Member out and back redraws the form: the card's answer
    # and the open disclosure are drawn as the Family left them.
    household(page, "moved_household")
    expect(page.locator("#member-3-card")).to_have_count(0)
    household(page, "current")
    expect(page.locator("#member-3-card-edit")).to_be_checked()
    expect(page.locator("#member-3-details")).to_be_visible()
    expect(page.locator("#member-3-more-names")).to_have_attribute("open", "")


# Where each of a card's headings, facts, answers and status lines sits.
CARD_PLACES = """card => [...card.querySelectorAll("h2, dt, dd, legend, label, p")]
  .map((node) => node.getBoundingClientRect().top + scrollY)"""


def card_facts(page, member="3"):
    """A card's facts as (term, words) pairs, in order."""
    pairs = page.locator(f"#member-{member}-card dl").evaluate(
        """dl => [...dl.querySelectorAll("dt")].map((term) =>
          [term.textContent, term.nextElementSibling.textContent])"""
    )
    return [tuple(pair) for pair in pairs]


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_the_summary_card_answers_in_place(page, component_origin, axe_source, width):
    """All correct and Change details act in place; nothing above moves."""
    page.set_viewport_size({"width": width, "height": 844})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    sent = []
    prepare(page, component_origin, form=form_payload(), submit=recorder(sent))
    card = show(page, page.locator("#member-3-card"))
    assert card_facts(page) == [
        ("Household", "Lives in this household"),
        ("Birth date", "January 1, 1960"),
        ("Marital status", "Unknown"),
        ("Language", "English"),
        ("Email", "alex@example.org"),
        ("Mobile phone", "Not provided"),
    ]
    details = page.locator("#member-3-details")
    expect(details).to_be_hidden()
    expect(page.get_by_role("group", name="Are these details right?")).to_be_visible()
    ok = page.get_by_role("radio", name="All correct")
    change = page.get_by_role("radio", name="Change details")
    status = page.locator("#member-3-card-status")
    # At the page's end the sticky button row covers nothing: axe reports a
    # button it half covers as too small a target.
    page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
    assert axe_violations(page, axe_source) == []
    before = card.evaluate(CARD_PLACES)
    # By keyboard (a WebKit click does not focus a radio button): Space
    # chooses the focused answer, and focus stays on it.
    change.focus()
    page.keyboard.press("Space")
    expect(change).to_be_checked()
    expect(details).to_be_visible()
    expect(change).to_be_focused()
    expect(status).to_have_text("Change what is different below, then choose Next.")
    # The details open after the card, so the card and its answers stay.
    assert card.evaluate(CARD_PLACES) == pytest.approx(before, abs=0.75)
    assert axe_violations(page, axe_source) == []
    place = ok.evaluate(PAGE_TOP)
    page.keyboard.press("ArrowUp")
    expect(ok).to_be_checked()
    expect(details).to_be_hidden()
    expect(ok).to_be_focused()
    expect(status).to_have_text("Marked correct. Choose Next to continue.")
    assert ok.evaluate(PAGE_TOP) == pytest.approx(place, abs=0.75)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []
    # All correct changes no answer: the drawn values are sent.
    submit_all(page)
    drawn = {
        field["name"]: field["value"]
        for field in form_payload()["members"][0]["fields"]
    }
    assert sent[0]["members"]["3"] == drawn
    assert errors == []


def test_all_correct_keeps_an_edit_and_lists_it(page, component_origin):
    """An edit made before All correct is kept and listed as Updated."""
    sent = []
    prepare(page, component_origin, form=form_payload(), submit=recorder(sent))
    show(page, page.locator("#member-3-card"))
    alone = page.evaluate("document.documentElement.scrollHeight")
    show(page, page.locator("#member-3-home_phone")).fill("(502) 555-0100")
    ok = page.get_by_role("radio", name="All correct")
    ok.scroll_into_view_if_needed()
    place = ok.evaluate("e => e.getBoundingClientRect().top")
    ok.check()
    expect(page.locator("#member-3-details")).to_be_hidden()
    assert dict(card_facts(page))["Home phone"] == (
        "+1 (502) 555-0100Updated from parish records"
    )
    # The new fact grew the card above the answer; the window followed, so
    # the answer stayed under the pointer (within a pixel: WebKit scrolls by
    # whole pixels).
    assert ok.evaluate("e => e.getBoundingClientRect().top") == pytest.approx(
        place, abs=1.5
    )
    # The form keeps only the height the window's place needs: no page of
    # blank space where the details were.
    assert page.evaluate("document.documentElement.scrollHeight") <= alone + 844
    submit_all(page)
    assert sent[0]["members"]["3"]["home_phone"] == "(502) 555-0100"


def test_all_correct_lists_an_error_it_hides(page, component_origin):
    """All correct over a field's error lists the error and says to fix it."""
    prepare(page, component_origin, form=form_payload())
    email = show(page, page.locator("#member-3-email"))
    email.fill("not-an-email")
    email.blur()
    message = "Enter valid email addresses separated by commas."
    expect(page.locator("#member-3-email-inline-error")).to_have_text(message)
    page.locator("#member-3-card-ok").check()
    expect(page.locator("#member-3-details")).to_be_hidden()
    expect(page.locator("#member-3-card .card-error")).to_have_text(message)
    assert dict(card_facts(page))["Email"].startswith("not-an-email")
    expect(page.locator("#member-3-card-status")).to_have_text(
        "A detail above needs a fix. Choose Change details to fix it."
    )
    page.locator("[data-page-next]").click()
    expect(page.locator("#member-3-card-edit")).to_be_checked()
    expect(email).to_be_focused()


def refresh_on_submit(page, component_origin, fresh):
    """Load the form; its Submit is refused for review with ``fresh``."""
    prepare(
        page,
        component_origin,
        form=form_payload(),
        submit=lambda route: route.fulfill(
            status=409, json={"error": "review_required", "form": fresh}
        ),
    )


def submit_refused(page):
    """Review, then Submit, which the server refuses with a fresh form."""
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("button", name="Submit to Sample Parish")).to_have_count(0)


def test_a_refresh_that_changed_values_clears_all_correct(page, component_origin):
    """All correct confirmed other values, so a changed record asks again."""
    fresh = form_payload()
    fresh["members"][0]["fields"][
        [field["name"] for field in fresh["members"][0]["fields"]].index("home_phone")
    ]["value"] = "(502) 555-0111"
    refresh_on_submit(page, component_origin, fresh)
    show(page, page.locator("#member-3-card-ok")).check()
    submit_refused(page)
    expect(page.locator("#member-3-card-ok")).not_to_be_checked()
    expect(page.locator("#member-3-card-edit")).not_to_be_checked()
    expect(page.locator("#member-3-details")).to_be_hidden()


def test_an_unchanged_refresh_keeps_all_correct(page, component_origin):
    """A fresh form with the same values keeps the Family's answer."""
    refresh_on_submit(page, component_origin, form_payload())
    show(page, page.locator("#member-3-card-ok")).check()
    submit_refused(page)
    expect(page.locator("#member-3-card-ok")).to_be_checked()
    expect(page.locator("#member-3-details")).to_be_hidden()


def test_a_competing_value_shows_the_details(page, component_origin):
    """A competing-value choice chooses Change details and opens More name fields."""
    fresh = form_payload()
    member_field(fresh, "nickname")["value"] = "Bo"
    refresh_on_submit(page, component_origin, fresh)
    show(page, page.locator("#member-3-nickname")).fill("Al")
    # The Family closes More name fields and chooses All correct.
    page.locator("#member-3-more-names > summary").click()
    page.locator("#member-3-card-ok").check()
    submit_refused(page)
    expect(page.locator("#member-3-card-edit")).to_be_checked()
    expect(page.locator("#member-3-more-names")).to_have_attribute("open", "")
    choice = page.locator('[data-conflict="members.3.nickname"]')
    expect(show(page, choice)).to_be_visible()


def test_the_card_lists_every_marked_field(page, component_origin):
    """A value that differs from parish records is never confirmed unseen."""
    form = form_payload()
    member_field(form, "nickname").update(value="Al", changed=True)
    member_field(form, "work_phone").update(value="(202) 555-0199", conflict=True)
    member_field(form, "gender")["added"] = True
    sent = []
    prepare(page, component_origin, form=form, submit=recorder(sent))
    show(page, page.locator("#member-3-card"))
    facts = card_facts(page)
    # Household is always first (#3051), whatever is marked.
    assert [term for term, _ in facts] == [
        "Household",
        "Nickname",
        "Birth date",
        "Gender",
        "Marital status",
        "Language",
        "Email",
        "Mobile phone",
        "Work phone",
    ]
    assert dict(facts)["Nickname"] == "AlUpdated from parish records"
    assert dict(facts)["Gender"] == "UnspecifiedAdded by the parish"
    assert dict(facts)["Work phone"] == (
        "+1 (202) 555-0199Your requested change is awaiting parish review."
    )
    page.get_by_role("radio", name="All correct").check()
    submit_all(page)
    answers = sent[0]["members"]["3"]
    assert (answers["nickname"], answers["work_phone"], answers["gender"]) == (
        "Al",
        "(202) 555-0199",
        "Unspecified",
    )


def test_the_details_open_for_what_needs_the_family(page, component_origin):
    """A missing value, a failed check and a refusal each show the field."""
    form = form_payload()
    member_field(form, "gender")["value"] = ""
    page.route(
        "**/family/submit",
        lambda route: route.fulfill(
            status=422,
            json={"error": "validation", "fields": {"members.3.email": "Too long."}},
        ),
    )
    prepare(page, component_origin, form=form)
    # The parish record has no gender, which the form requires.
    show(page, page.locator("#member-3-card"))
    change = page.locator("#member-3-card-edit")
    expect(change).to_be_checked()
    expect(page.locator("#member-3-gender")).to_be_visible()
    page.locator("#member-3-gender").select_option("Female")
    ok = page.locator("#member-3-card-ok")
    ok.check()
    expect(page.locator("#member-3-details")).to_be_hidden()
    # Next checks the hidden fields too, and shows the one that fails.
    first = page.locator("#member-3-first_name")
    first.evaluate("e => { e.value = ''; e.dispatchEvent(new Event('input')); }")
    page.locator("[data-page-next]").click()
    expect(change).to_be_checked()
    expect(first).to_be_focused()
    expect(page.locator("#member-3-first_name-inline-error")).to_have_text(
        "Enter a first name."
    )
    expect(page.locator("#member-3-card-status")).to_have_text(
        "Change what is different below, then choose Next."
    )
    first.fill("Alex")
    ok.check()
    # A refusal shows its field, whatever the card's answer was.
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#member-3-email-error")).to_have_text("Too long.")
    expect(change).to_be_checked()
    expect(page.locator("#member-3-email")).to_have_attribute("aria-invalid", "true")


def test_ministry_choices_stay_beside_all_correct(page, component_origin):
    """The census All correct hides the census panels only (#2998).

    The Ministry card below it is answered on its own: its Change details
    shows the Ministry choices. A proposed Member has no card at all.
    """
    begin(page, component_origin, ministry_form(), None)
    show(page, page.locator("#member-3-card-ok")).check()
    expect(page.locator("#member-3-details")).to_be_hidden()
    shown = page.locator("[data-page]:not([hidden])")
    expect(shown.locator("#member-3-ministry-card")).to_be_visible()
    expect(shown.locator(".ministry-panel")).to_be_hidden()
    shown.locator("#member-3-ministry-card-edit").check()
    expect(shown.locator(".ministry-panel")).to_be_visible()
    expect(shown.get_by_role("radio", name="Continue")).to_be_visible()
    expect(page.locator("#member-3-details")).to_be_hidden()
    shown.get_by_role("button", name="Add a household member").click()
    expect(page.locator("[data-page]:not([hidden]) .member-card")).to_have_count(0)
    expect(
        page.locator("[data-page]:not([hidden]) .member-panel").first
    ).to_be_visible()
    # The proposed Member's Ministry choices stay open, under their own
    # "Ministry participation" heading.
    proposed = page.locator("[data-page]:not([hidden]) .ministry-panel")
    expect(proposed).to_be_visible()
    expect(proposed.locator("> h2")).to_have_text("Ministry participation")


def test_more_name_fields_open_for_a_check_and_a_refusal(page, component_origin):
    """Next and a server refusal open the disclosure before focusing inside."""
    page.route(
        "**/family/submit",
        lambda route: route.fulfill(
            status=422,
            json={
                "error": "validation",
                "fields": {"members.3.prefix": "Enter a shorter prefix."},
            },
        ),
    )
    prepare(page, component_origin, form=form_payload())
    more = page.locator("#member-3-more-names")
    show(page, page.locator("#member-3-first_name"))
    expect(more).not_to_have_attribute("open", "")
    expect(page.get_by_text("Prefix, suffix, nickname, maiden name")).to_be_visible()
    nickname = page.locator("#member-3-nickname")
    nickname.evaluate(
        "e => { e.value = 'a\\tb'; e.dispatchEvent(new Event('input')); }"
    )
    page.locator("[data-page-next]").click()
    expect(more).to_have_attribute("open", "")
    expect(nickname).to_be_focused()
    expect(page.locator("#member-3-nickname-inline-error")).to_have_text(
        "Retype as plain text."
    )
    nickname.fill("")
    more.locator("summary").click()
    expect(more).not_to_have_attribute("open", "")
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(more).to_have_attribute("open", "")
    expect(page.locator("#member-3-prefix-error")).to_have_text(
        "Enter a shorter prefix."
    )
    page.locator("#family-flow-message a", has_text="Enter a shorter prefix.").click()
    expect(page.locator("#member-3-prefix")).to_be_focused()


def test_one_language_control(page, component_origin):
    """English, Spanish or Another language, whose box shows only then."""
    sent = []
    prepare(page, component_origin, form=form_payload(), submit=recorder(sent))
    choice = show(page, page.locator("#member-3-language-choice"))
    expect(page.get_by_label("Primary spoken language (optional)")).to_have_count(1)
    expect(choice.locator("option")).to_have_text(
        ["Not provided", "English", "Spanish", "Another language"]
    )
    typed = page.locator("#member-3-language")
    expect(page.locator("#member-3-language-other")).to_be_hidden()
    expect(typed).to_be_disabled()
    top = choice.evaluate(PAGE_TOP)
    choice.select_option("other")
    expect(page.get_by_label("Which language? (required)")).to_be_focused()
    assert choice.evaluate(PAGE_TOP) == pytest.approx(top, abs=0.75)
    typed.fill("French")
    choice.select_option("Spanish")
    expect(page.locator("#member-3-language-other")).to_be_hidden()
    submit_all(page)
    assert sent[0]["members"]["3"]["language"] == "Spanish"


def test_a_recorded_other_language_may_be_cleared(page, component_origin):
    """Another language keeps its text and asks for one; "Not provided" clears
    it, which Review marks as a change (#3258)."""
    form, sent = form_payload(), []
    member_field(form, "language")["value"] = "French"
    prepare(page, component_origin, form=form, submit=recorder(sent))
    choice = show(page, page.locator("#member-3-language-choice"))
    expect(choice).to_have_value("other")
    expect(page.locator("#member-3-language")).to_have_value("French")
    expect(page.locator("#member-3-language")).to_be_visible()
    # Blank, the text box is asked for, whatever the drop-down's own rule.
    page.locator("#member-3-language").fill("")
    page.locator("[data-page-next]").click()
    expect(page.locator("#member-3-language")).to_be_focused()
    expect(page.locator("#member-3-language-inline-error")).to_have_text(
        "Enter a primary spoken language."
    )
    choice.select_option("")
    expect(page.locator("#member-3-language-other")).to_be_hidden()
    expect(page.locator("#member-3-language-choice-inline-error")).to_be_hidden()
    assert review(page)
    terms = page.locator(".review-box dt", has_text="Primary spoken language")
    expect(terms.locator("+ dd")).to_have_text("Removed Was: French")
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!")).to_be_visible()
    assert sent[0]["members"]["3"]["language"] == ""


@pytest.mark.parametrize("available", [True, False])
def test_all_correct_passes_a_member_whose_only_gap_is_the_language(
    page, component_origin, axe_source, available
):
    """Nothing is asked for a language parish records lack (#3258)."""
    form, sent = form_payload(), []
    member_field(form, "language").update(value="", available=available)
    prepare(page, component_origin, form=form, submit=recorder(sent))
    show(page, page.locator("#member-3-card"))
    # The card asks, rather than starting on Change details as for a gap.
    expect(page.locator("#member-3-details")).to_be_hidden()
    language = page.locator("#member-3-card dt", has_text="Language").locator("+ dd")
    expect(language).to_have_text(
        "Not provided" if available else "Not available in parish records"
    )
    page.locator("#member-3-card-ok").check()
    expect(page.locator("#member-3-card-status")).to_contain_text("Marked correct")
    assert axe_violations(page, axe_source) == []
    assert review(page)
    # Left out while blank and untouched, unless the parish does not have it.
    expect(page.locator("dt", has_text="Primary spoken language")).to_have_count(
        0 if available else 1
    )
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!")).to_be_visible()
    assert sent[0]["members"]["3"]["language"] == ""


def test_an_added_member_may_have_no_language(page, component_origin):
    """A new person's language starts blank and is not asked for (#3258)."""
    sent = []
    prepare(page, component_origin, form=form_payload(), submit=recorder(sent))
    identity = fill_new(page)
    expect(page.locator(f"#member-{identity}-language-choice")).to_have_value("")
    expect(page.get_by_label("Primary spoken language (optional)")).to_have_count(2)
    submit_all(page)
    assert sent[0]["proposed_members"][identity]["language"] == ""


def redraw(page, how):
    """Make the form rebuild itself the way ``how`` names, then return to
    the Member's page with its fields shown."""
    if how == "add a member":
        fill_new(page)
    elif how == "cannot participate":
        show(page, page.get_by_label(SERVE)).check()
    elif how == "household":
        household(page, "moved_household")
        expect(page.locator("#member-3-language-choice")).to_have_count(0)
        household(page, "current")
    show(page, page.locator("#member-3-language-choice"))


@pytest.mark.parametrize("recorded", ["", "English"])
@pytest.mark.parametrize("how", ["add a member", "cannot participate", "household"])
def test_another_language_waits_for_its_text_across_a_redraw(
    page, component_origin, how, recorded
):
    """Chosen but not typed, it never turns into "Not provided" (#3258).

    Next stops on "Which language?" after the redraw as before it, until the
    Family types one.
    """
    form, sent = service_form(), []
    member_field(form, "language")["value"] = recorded
    prepare(page, component_origin, form=form, submit=recorder(sent))
    choice = show(page, page.locator("#member-3-language-choice"))
    choice.select_option("other")
    error = page.locator("#member-3-language-inline-error")
    expect(error).to_have_text("Enter a primary spoken language.")
    redraw(page, how)
    expect(choice).to_have_value("other")
    typed = page.locator("#member-3-language")
    expect(typed).to_be_visible()
    expect(typed).to_have_value("")
    expect(error).to_have_text("Enter a primary spoken language.")
    page.locator("[data-page-next]").click()
    expect(typed).to_be_focused()
    # All correct does not pass it either: the card names the error, and
    # the step to Review stops on the same box.
    page.locator("#member-3-card-ok").check()
    expect(page.locator("#member-3-card-status")).to_contain_text("needs a fix")
    review(page)
    expect(page.get_by_role("button", name="Submit to Sample Parish")).to_have_count(0)
    expect(typed).to_be_focused()
    typed.fill("French")
    submit_all(page)
    assert sent[0]["members"]["3"]["language"] == "French"


@pytest.mark.parametrize("how", ["add a member", "cannot participate", "household"])
def test_not_given_chosen_after_another_language_stands(page, component_origin, how):
    """A Family that really chooses "Not provided" is not asked again (#3258)."""
    sent = []
    prepare(page, component_origin, form=service_form(), submit=recorder(sent))
    choice = show(page, page.locator("#member-3-language-choice"))
    choice.select_option("other")
    choice.select_option("")
    redraw(page, how)
    expect(choice).to_have_value("")
    expect(page.locator("#member-3-language-other")).to_be_hidden()
    submit_all(page)
    assert sent[0]["members"]["3"]["language"] == ""


def test_an_emptied_recorded_language_still_waits_after_a_redraw(
    page, component_origin
):
    """Emptying "Which language?" does not choose "Not provided" (#3258)."""
    form = service_form()
    member_field(form, "language")["value"] = "French"
    prepare(page, component_origin, form=form)
    show(page, page.locator("#member-3-language")).fill("")
    redraw(page, "cannot participate")
    expect(page.locator("#member-3-language-choice")).to_have_value("other")
    page.locator("[data-page-next]").click()
    expect(page.locator("#member-3-language")).to_be_focused()


def test_an_added_members_untyped_language_survives_a_redraw(page, component_origin):
    """The same for a person the Family adds (#3258)."""
    prepare(page, component_origin, form=form_payload())
    first = fill_new(page)
    choice = page.locator(f"#member-{first}-language-choice")
    choice.select_option("other")
    fill_new(page)
    show(page, choice)
    expect(choice).to_have_value("other")
    # Added people's pages follow their random ids, so this Next may be the
    # last page's; either stops here.
    page.get_by_role("button", name="Next", exact=True).click()
    expect(page.locator(f"#member-{first}-language")).to_be_focused()


def test_a_refresh_keeps_an_untyped_language_as_the_familys_edit(
    page, component_origin
):
    """Against a language the parish recorded meanwhile, "my edit" is still
    Another language to type, not "Not provided" (#3258)."""
    form, sent = form_payload(), []
    member_field(form, "language")["value"] = "English"
    fresh = deepcopy(form)
    member_field(fresh, "language")["value"] = "Spanish"

    def submit(route):
        """Refuse the first Submit with the refreshed records."""
        sent.append(route.request.post_data_json["answers"])
        if len(sent) == 1:
            route.fulfill(status=409, json={"error": "review_required", "form": fresh})
        else:
            route.fulfill(json={"accepted": True})

    prepare(page, component_origin, form=form, submit=submit)
    # A waiting language never reaches Submit from its own page, so the
    # Member is moved out for the Submit that the parish's change refuses.
    choice = show(page, page.locator("#member-3-language-choice"))
    choice.select_option("other")
    household(page, "moved_household")
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#family-flow-message")).to_contain_text("Parish records")
    household(page, "current")
    conflict = page.locator('[data-conflict="members.3.language"]')
    show(page, conflict)
    conflict.get_by_role("radio", name="Use updated records: Spanish").check()
    expect(choice).to_have_value("Spanish")
    conflict.get_by_role("radio", name="Use my edit: Not provided").check()
    expect(choice).to_have_value("other")
    page.locator("[data-page-next]").click()
    expect(page.locator("#member-3-language")).to_be_focused()
    conflict.get_by_role("radio", name="Use updated records: Spanish").check()
    submit_all(page)
    assert sent[1]["members"]["3"]["language"] == "Spanish"


def test_an_updated_responses_blank_language_is_not_given(page, component_origin):
    """Taking another response's version of an added person drops this tab's
    Another language still to be typed (#3258)."""
    form = form_payload()
    identity = "7f000000-0000-4000-8000-000000000001"
    person = {
        "id": identity,
        "fields": [
            {**field, "value": member_field(form, field["name"])["value"]}
            for field in form["new_member_fields"]
        ],
    }
    form["proposed_members"] = [person]
    person["fields"][-1]["value"] = ""
    fresh = deepcopy(form)
    for field in fresh["proposed_members"][0]["fields"]:
        if field["name"] == "first_name":
            field["value"] = "Theirs"

    def refuse(route):
        """Answer Submit with the other response's version of the person."""
        route.fulfill(status=409, json={"error": "review_required", "form": fresh})

    prepare(page, component_origin, form=form, submit=refuse)
    show(page, page.locator(f"#member-{identity}-first_name")).fill("Mine")
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    conflict = page.locator(f'[data-conflict="proposed_members.{identity}"]')
    expect(conflict).to_be_visible()
    choice = show(page, page.locator(f"#member-{identity}-language-choice"))
    choice.select_option("other")
    show(page, conflict)
    conflict.get_by_role("button", name="Use the updated response: Theirs").click()
    show(page, choice)
    expect(page.locator(f"#member-{identity}-first_name")).to_have_value("Theirs")
    expect(choice).to_have_value("")


def test_a_recorded_language_of_only_spaces_is_not_given(page, component_origin):
    """The card says "Not provided", and so does the field; Next passes (#3258)."""
    form, sent = form_payload(), []
    member_field(form, "language")["value"] = "  "
    prepare(page, component_origin, form=form, submit=recorder(sent))
    show(page, page.locator("#member-3-card"))
    language = page.locator("#member-3-card dt", has_text="Language").locator("+ dd")
    expect(language).to_have_text("Not provided")
    page.locator("#member-3-card-ok").check()
    expect(page.locator("#member-3-language-choice")).to_have_value("")
    submit_all(page)
    # Untouched, so sent as recorded: the server sees no change.
    assert sent[0]["members"]["3"]["language"] == "  "


def test_a_form_opened_before_the_language_was_optional_keeps_its_edits(
    page, component_origin
):
    """The upgrade's refusal brings a fresh form, where the edits stand (#3258).

    The old form required a language; the fresh one does not.
    """
    old, loads, sent = form_payload(), [], []
    for field in (member_field(old, "language"), old["new_member_fields"][-1]):
        assert field["name"] == "language"
        field["required"] = True
    fresh = form_payload()

    def load(route):
        """The old form, then, after the refusal, the upgraded server's."""
        loads.append(old if not loads else fresh)
        route.fulfill(json={"form": loads[-1]})

    def submit(route):
        """Refuse the old baseline as the upgraded server does."""
        sent.append(route.request.post_data_json)
        if sent[-1]["baseline"] != fresh["baseline"]:
            route.fulfill(status=409, json={"error": "reload_required"})
        else:
            route.fulfill(json={"accepted": True})

    prepare(page, component_origin, load=load, submit=submit)
    show(page, page.locator("#member-3-first_name")).fill("My edit")
    page.locator("#member-3-language-choice").select_option("other")
    page.locator("#member-3-language").fill("French")
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#family-flow-message")).to_contain_text(
        "the site was updated. Your edits are preserved."
    )
    assert loads == [old, fresh]
    expect(show(page, page.locator("#member-3-first_name"))).to_have_value("My edit")
    expect(page.locator("#member-3-language")).to_have_value("French")
    expect(page.get_by_label("Primary spoken language (optional)")).to_have_count(1)
    submit_all(page)
    assert [body["baseline"] for body in sent] == [old["baseline"], fresh["baseline"]]
    kept = sent[1]["answers"]["members"]["3"]
    assert (kept["first_name"], kept["language"]) == ("My edit", "French")


# The household answer's words (#3051), with the Member's name as typed.
MOVED = (
    "The parish office will review this move before updating its records. "
    "Nothing else for {name} on this page{more} will be sent."
)
DIED = (
    "The parish office will review this before updating its records. "
    "Nothing else for {name} on this page{more} will be sent."
)
# "Lives in this household" after moved out or died was confirmed.
BACK = "The rest of {name}’s page{more} will come back and be sent."
# What the line says once Next or Review stopped on a waiting answer.
STOP = "Choose “{button}” to confirm, or choose {keep}."
MINISTRIES = ", including ministries,"
# Whether an element lies wholly inside the window.
IN_VIEW = """e => { const box = e.getBoundingClientRect();
  return box.top >= 0 && box.bottom <= innerHeight; }"""
# How far the page runs past both the window's place and the shown page's
# content: what an anchored change left as blank page below the form.
BLANK_BELOW = """() => {
  const shown = document.querySelector("[data-page]:not([hidden])");
  const end = Math.max(scrollY + innerHeight,
    shown.getBoundingClientRect().bottom + scrollY);
  return document.documentElement.scrollHeight - end; }"""
# Record, once per batch of changes, the text of the household line
# ``id`` whenever its own contents change in the page: a line drawn
# already filled (or swapped in filled) records nothing, so a live region
# announced only what is recorded.
WATCH_LINE = """id => { window.lineSaid = [];
  new MutationObserver((records) => {
    if (records.some((record) => record.target.id === id))
      window.lineSaid.push(document.getElementById(id)?.textContent ?? null);
  }).observe(document.body, {subtree: true, childList: true, characterData: true});
}"""


def household_note(page, member="3"):
    """A Member's household line: what a moved out or died answer will do."""
    return page.locator(f"#member-{member}-confirmed-note")


def household_button(page, member="3"):
    """A Member's in-place household confirmation button (#3051)."""
    return page.locator(f"#member-{member}-confirmed-confirm")


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 390, 1366])
def test_the_household_question_is_confirmed_in_place(
    page, component_origin, axe_source, width, scheme
):
    """First under Change details; confirmed in place, moving nothing (#3051).

    Moved out or died shows one line and a primary button after the radios,
    in reserved room, with the name as typed; "Lives in this household"
    drops it. Only the button hides the rest; the chosen answer then stays
    in view and focused (near the top it may move up, so it is not held
    under the pointer), no long blank page is left, and the request is sent.
    """
    page.set_viewport_size({"width": width, "height": 844})
    page.emulate_media(color_scheme=scheme)
    errors, sent = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    begin(page, component_origin, ministry_form(), recorder(sent))
    show(page, page.locator("#member-3-card-edit")).check()
    expect(page.locator("#member-3-details > .member-panel > h2")).to_have_text(
        [QUESTION, "Name", "About Alex", "Contact"]
    )
    # The question is read once: it names the group, and its panel is not
    # a second, same-named region.
    expect(page.get_by_role("group", name=QUESTION)).to_be_visible()
    expect(page.get_by_role("region", name=QUESTION)).to_have_count(0)
    expect(page.get_by_role("heading", name="Household", exact=True)).to_have_count(0)
    note, button = household_note(page), household_button(page)
    expect(note).to_have_text("")
    expect(note).to_have_attribute("role", "status")
    expect(button).to_be_hidden()
    expect(button).to_have_attribute("aria-describedby", "member-3-confirmed-note")
    before = page.evaluate(PLACES)
    page.locator("#member-3-confirmed-moved_household").click()
    expect(note).to_have_text(MOVED.format(name="Alex Sample", more=MINISTRIES))
    expect(button).to_have_text("Alex Sample moved out")
    expect(button).to_have_class(re.compile(r"\bbtn-primary\b"))
    expect(button).not_to_have_class(re.compile(r"\bbtn-danger\b"))
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert_unmoved(page, before)
    died = page.locator("#member-3-confirmed-deceased_status")
    died.click()
    expect(note).to_have_text(DIED.format(name="Alex Sample", more=MINISTRIES))
    expect(button).to_have_text("Alex Sample has passed away")
    assert_unmoved(page, before)
    # Nothing hides until the button is pressed.
    expect(page.locator("#member-3-name-panel")).to_be_visible()
    expect(page.locator("#member-3-ministry-card")).to_be_visible()
    page.locator("#member-3-confirmed-current").click()
    expect(note).to_have_text("")
    expect(button).to_be_hidden()
    assert_unmoved(page, before)
    # A name edited meanwhile is the name the confirmation uses, and the
    # radios still do not move.
    page.locator("#member-3-first_name").fill("Alexander")
    place = died.evaluate(PAGE_TOP)
    died.click()
    expect(button).to_have_text("Alexander Sample has passed away")
    assert died.evaluate(PAGE_TOP) == pytest.approx(place, abs=0.75)
    assert_axe(page, axe_source)
    page.evaluate(WATCH_LINE, "member-3-confirmed-note")
    show(page, button).click()
    died = page.locator("#member-3-confirmed-deceased_status")
    expect(died).to_be_checked()
    expect(died).to_be_focused()
    assert died.evaluate(IN_VIEW)
    for gone in ["card", "name-panel", "about-panel", "ministry-card"]:
        expect(page.locator(f"#member-3-{gone}")).to_have_count(0)
    # The same line stays, without the button, then the death date. The
    # redrawn line is filled a moment after the redraw, so it is announced.
    line = DIED.format(name="Alexander Sample", more=MINISTRIES)
    expect(household_note(page)).to_have_text(line)
    eventually(page, "() => window.lineSaid", ["", line])
    expect(household_button(page)).to_be_hidden()
    expect(page.locator("#member-3-death_date")).to_be_visible()
    assert page.evaluate(BLANK_BELOW) <= 300
    assert_axe(page, axe_source)
    submit_all(page)
    request = sent[0]["members"]["3"]
    assert request["deceased_status"] is True and request["confirmed"] is True
    assert "moved_household" not in request and "first_name" not in request
    assert "3" not in sent[0]["ministries"]["members"]
    assert errors == []


def test_arrow_keys_move_through_the_household_answers(page, component_origin):
    """Arrowing only shows each answer's line; Next stops on one (#3051).

    Next says what to do in the line under the radios, in its reserved
    room, and focuses the button that line describes.
    """
    sent = []
    prepare(page, component_origin, form=form_payload(), submit=recorder(sent))
    current = show(page, page.locator("#member-3-confirmed-current"))
    moved = page.locator("#member-3-confirmed-moved_household")
    died = page.locator("#member-3-confirmed-deceased_status")
    note, button = household_note(page), household_button(page)
    current.focus()
    page.keyboard.press("ArrowDown")
    expect(moved).to_be_checked()
    expect(moved).to_be_focused()
    # No Ministry card here, so the words do not name ministries.
    expect(note).to_have_text(MOVED.format(name="Alex Sample", more=""))
    expect(button).to_have_text("Alex Sample moved out")
    page.keyboard.press("ArrowDown")
    expect(died).to_be_checked()
    expect(died).to_be_focused()
    expect(button).to_have_text("Alex Sample has passed away")
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(page.locator("#member-3-name-panel")).to_be_visible()
    # Next stops on an answer not yet confirmed: the line says what to do,
    # with the error look, and the button it describes takes focus. The
    # line is the one notice, so the note by Next stays empty (#295).
    before = page.evaluate(PLACES)
    page.locator("[data-page-next]").click()
    expect(button).to_be_focused()
    expect(note).to_have_text(
        STOP.format(
            button="Alex Sample has passed away", keep="Lives in this household"
        )
    )
    expect(note).to_have_class(re.compile(r"\bfamily-error\b"))
    expect(page.locator("[data-nav-error]")).to_be_hidden()
    assert_unmoved(page, before)
    # Back up the list (WebKit does not wrap from the last radio). The
    # instruction gives way to the answer's words.
    died.focus()
    page.keyboard.press("ArrowUp")
    expect(moved).to_be_checked()
    expect(note).to_have_text(MOVED.format(name="Alex Sample", more=""))
    expect(note).not_to_have_class(re.compile(r"\bfamily-error\b"))
    expect(button).to_have_text("Alex Sample moved out")
    page.keyboard.press("ArrowUp")
    expect(current).to_be_checked()
    expect(current).to_be_focused()
    expect(note).to_have_text("")
    expect(button).to_be_hidden()
    submit_all(page)
    request = sent[0]["members"]["3"]
    assert request["first_name"] == "Alex"
    assert not {"moved_household", "deceased_status", "confirmed"} & set(request)


@pytest.mark.parametrize("width", [320, 1366])
def test_review_stops_on_a_waiting_household_answer(page, component_origin, width):
    """Review shows the waiting answer's page, line and button (#3051)."""
    page.set_viewport_size({"width": width, "height": 844})
    prepare(page, component_origin, form=form_payload(), submit=recorder([]))
    visit_every_page(page)
    household(page, "deceased_status", confirm=False)
    assert review(page)
    button = household_button(page)
    expect(button).to_be_focused()
    expect(household_note(page)).to_have_text(
        STOP.format(
            button="Alex Sample has passed away", keep="Lives in this household"
        )
    )
    # The note by Review names the question and its page for screen
    # readers; sighted Families see the line under the radios.
    nav = page.locator("[data-nav-error]")
    expect(nav).to_have_text(f"Please check “{QUESTION}” on the “Alex Sample” page.")
    assert unseen(nav)
    assert button.evaluate(IN_VIEW)


def test_a_waiting_answer_survives_a_rebuild_and_all_correct_drops_it(
    page, component_origin
):
    """A rebuilt form draws it the same; All correct drops it (#3051).

    All correct affirms the card's "Household: Lives in this household",
    so a waiting moved out or died never stands behind it.
    """
    sent = []
    prepare(page, component_origin, form=form_payload(), submit=recorder(sent))
    household(page, "moved_household", confirm=False)
    # Adding a proposed Member redraws the whole form.
    show(page, page.get_by_role("button", name="Add a household member")).click()
    expect(page.locator("[data-page]:not([hidden]) .member-card")).to_have_count(0)
    moved = show(page, page.locator("#member-3-confirmed-moved_household"))
    expect(moved).to_be_checked()
    expect(page.locator("#member-3-card-edit")).to_be_checked()
    expect(household_note(page)).to_have_text(MOVED.format(name="Alex Sample", more=""))
    expect(household_button(page)).to_have_text("Alex Sample moved out")
    page.locator("#member-3-card-ok").check()
    expect(page.locator("#member-3-details")).to_be_hidden()
    assert card_facts(page)[0] == ("Household", "Lives in this household")
    expect(page.locator("#member-3-card-status")).to_contain_text("Marked correct.")
    page.locator("#member-3-card-edit").check()
    expect(page.locator("#member-3-confirmed-current")).to_be_checked()
    expect(household_note(page)).to_have_text("")
    expect(household_button(page)).to_be_hidden()
    # The proposed Member's page needs a name; remove it to submit.
    show(
        page,
        page.get_by_role("button", name="Remove proposed member", include_hidden=True),
    ).click()
    page.locator("#family-dialog [data-dialog-yes]").click()
    submit_all(page)
    assert not {"moved_household", "confirmed"} & set(sent[0]["members"]["3"])


def test_a_stored_household_request_is_drawn_confirmed(page, component_origin):
    """A form loaded with a request shows it confirmed (#3051).

    The question, its line without a button and the death date; no card,
    no other panel and no Ministry card.
    """
    form = ministry_form()
    form["members"][0]["request"] = {
        "deceased_status": True,
        "confirmed": True,
        "death_date": "2026-01-02",
    }
    begin(page, component_origin, form, None)
    died = show(page, page.locator("#member-3-confirmed-deceased_status"))
    expect(died).to_be_checked()
    expect(household_note(page)).to_have_text(
        DIED.format(name="Alex Sample", more=MINISTRIES)
    )
    expect(household_button(page)).to_be_hidden()
    expect(page.locator("#member-3-death_date")).to_have_value("2026-01-02")
    for gone in ["card", "name-panel", "about-panel", "ministry-card"]:
        expect(page.locator(f"#member-3-{gone}")).to_have_count(0)


def test_arrow_keys_never_undo_a_confirmed_answer(page, component_origin):
    """After Has passed away, arrowing only shows lines; the date is kept (#3051).

    "Lives in this household" is confirmed in place too, with its own line
    and button, so arrowing, the wrap-around included, redraws nothing and
    drops no typed death date. Next stops on a waiting answer here too.
    """
    sent = []
    prepare(page, component_origin, form=form_payload(), submit=recorder(sent))
    show(page, page.locator("#member-3-first_name")).fill("Alexander")
    household(page, "deceased_status")
    date = page.locator("#member-3-death_date")
    date.fill("2026-01-02")
    current, moved, died = (
        page.locator(f"#member-3-confirmed-{value}")
        for value in ["current", "moved_household", "deceased_status"]
    )
    note, button = household_note(page), household_button(page)
    name = "Alexander Sample"
    words = {
        "current": (BACK.format(name=name, more=""), f"{name} still lives here"),
        "moved_household": (MOVED.format(name=name, more=""), f"{name} moved out"),
        "deceased_status": (DIED.format(name=name, more=""), None),
    }
    place = died.evaluate(PAGE_TOP)

    def unchanged(radio, value):
        """``radio`` holds the answer and focus; only its line and button
        changed: nothing was redrawn, the radios did not move and the death
        date is still as typed."""
        expect(radio).to_be_checked()
        expect(radio).to_be_focused()
        line, label = words[value]
        expect(note).to_have_text(line)
        if label:
            expect(button).to_have_text(label)
        else:
            expect(button).to_be_hidden()
        expect(page.locator("#member-3-card")).to_have_count(0)
        expect(date).to_have_value("2026-01-02")
        assert died.evaluate(PAGE_TOP) == pytest.approx(place, abs=0.75)

    died.focus()
    page.keyboard.press("ArrowUp")
    unchanged(moved, "moved_household")
    page.keyboard.press("ArrowUp")
    unchanged(current, "current")
    # Next stops here too, naming the answer the form holds.
    page.locator("[data-page-next]").click()
    expect(button).to_be_focused()
    expect(note).to_have_text(
        STOP.format(button=f"{name} still lives here", keep="Has passed away")
    )
    current.focus()
    if page.context.browser.browser_type.name == "webkit":
        # WebKit does not wrap: down the list back to Has passed away.
        page.keyboard.press("ArrowDown")
        unchanged(moved, "moved_household")
        page.keyboard.press("ArrowDown")
        unchanged(died, "deceased_status")
    else:
        # The wrap-around: from the first radio up to the last, then down
        # past it to the first, and back up.
        page.keyboard.press("ArrowUp")
        unchanged(died, "deceased_status")
        page.keyboard.press("ArrowDown")
        unchanged(current, "current")
        page.keyboard.press("ArrowUp")
        unchanged(died, "deceased_status")
    submit_all(page)
    request = sent[0]["members"]["3"]
    assert request == {
        "deceased_status": True,
        "confirmed": True,
        "death_date": "2026-01-02",
    }


def test_lives_in_this_household_undoes_a_confirmed_answer(page, component_origin):
    """Its own button undoes it; the card and every edit come back (#3051).

    A death date typed before the undo comes back with Has passed away.
    """
    sent = []
    prepare(page, component_origin, form=form_payload(), submit=recorder(sent))
    show(page, page.locator("#member-3-first_name")).fill("Alexander")
    household(page, "deceased_status")
    page.locator("#member-3-death_date").fill("2026-01-02")
    expect(page.locator("#member-3-card")).to_have_count(0)
    household(page, "current", confirm=False)
    expect(household_note(page)).to_have_text(
        BACK.format(name="Alexander Sample", more="")
    )
    button = household_button(page)
    expect(button).to_have_text("Alexander Sample still lives here")
    expect(page.locator("#member-3-card")).to_have_count(0)
    button.click()
    current = page.locator("#member-3-confirmed-current")
    expect(current).to_be_checked()
    expect(current).to_be_focused()
    expect(page.locator("#member-3-card")).to_be_visible()
    expect(page.locator("#member-3-first_name")).to_have_value("Alexander")
    expect(household_note(page)).to_have_text("")
    household(page, "deceased_status")
    expect(page.locator("#member-3-death_date")).to_have_value("2026-01-02")
    household(page, "current")
    expect(page.locator("#member-3-card")).to_be_visible()
    submit_all(page)
    request = sent[0]["members"]["3"]
    assert request["first_name"] == "Alexander"
    assert not {"moved_household", "deceased_status"} & set(request)


def test_the_line_and_button_follow_the_name_as_typed(page, component_origin):
    """A shown line and button follow a name typed below them (#3051).

    The field being typed in stays where it is on screen, also when the
    longer name makes the room taller (a phone), and the line is swapped
    in quietly, so it is not read at every keystroke.
    """
    page.set_viewport_size({"width": 320, "height": 844})
    prepare(page, component_origin, form=form_payload())
    household(page, "deceased_status", confirm=False)
    first = page.locator("#member-3-first_name")
    first.scroll_into_view_if_needed()
    first.focus()
    room = page.locator("#member-3-household-panel .household-confirm")
    height = room.evaluate("e => e.offsetHeight")
    top = first.evaluate("e => e.getBoundingClientRect().top")
    page.evaluate(WATCH_LINE, "member-3-confirmed-note")
    long = "Alexandrina Maximiliana Bartholomea"
    first.fill(long)
    expect(household_button(page)).to_have_text(f"{long} Sample has passed away")
    expect(household_note(page)).to_have_text(
        DIED.format(name=f"{long} Sample", more="")
    )
    assert room.evaluate("e => e.offsetHeight") > height
    assert first.evaluate("e => e.getBoundingClientRect().top") == pytest.approx(
        top, abs=0.75
    )
    expect(first).to_be_focused()
    assert page.evaluate("() => window.lineSaid") == []


def test_the_ministry_introduction_is_on_the_first_page_with_ministries(
    page, component_origin
):
    """Never on a moved out Member's page: it moves to the next (#3051)."""
    form = ministry_form()
    second = deepcopy(form["members"][0])
    second["id"] = "5"
    next(f for f in second["fields"] if f["name"] == "first_name")["value"] = "Jordan"
    form["members"].append(second)
    form["ministries"]["members"]["5"] = {"current": [], "join": [], "leave": []}
    form["content"]["ministry"] = "<p>Ministries serve our parish.</p>"
    begin(page, component_origin, form, None)
    intro = page.locator(".content-block", has_text="Ministries serve our parish.")

    def placed():
        """The page the introduction is on, and what follows it."""
        return intro.evaluate(
            "e => [e.closest('[data-page]').dataset.page, e.nextElementSibling.id]"
        )

    expect(intro).to_have_count(1)
    assert placed() == ["member-3", "member-3-ministry-card"]
    household(page, "moved_household")
    expect(page.locator("#member-3-ministry-card")).to_have_count(0)
    expect(intro).to_have_count(1)
    assert placed() == ["member-5", "member-5-ministry-card"]


@pytest.mark.parametrize("width", [320, 1366])
def test_an_error_and_the_updated_mark_share_one_line(page, component_origin, width):
    """The error takes the status's place and gives it back; nothing moves."""
    page.set_viewport_size({"width": width, "height": 900})
    prepare(page, component_origin, form=form_payload())
    email = show(page, page.locator("#member-3-email"))
    status = page.locator("#member-3-email-status")
    error = page.locator("#member-3-email-inline-error")
    email.fill("alex.sample@example.org")
    expect(status).to_have_text("Updated from parish records")
    before = page.evaluate(PLACES)
    place = status.evaluate(PAGE_TOP)
    email.fill("not an address")
    email.blur()
    expect(error).to_be_visible()
    expect(status).to_be_hidden()
    assert error.evaluate(PAGE_TOP) == pytest.approx(place, abs=0.75)
    assert_unmoved(page, before)
    email.fill("alex.sample@example.org")
    email.blur()
    expect(error).to_be_hidden()
    expect(status).to_be_visible()
    assert_unmoved(page, before)


@pytest.mark.parametrize(
    ("record", "clicks", "sent_value"),
    [
        (None, 0, None),
        (None, 1, True),
        (None, 2, None),
        (False, 2, False),
        (True, 1, False),
    ],
)
def test_the_email_opt_out_is_a_checkbox(
    page, component_origin, record, clicks, sent_value
):
    """Checked sends yes; unchecked keeps a record's no answer as it was."""
    form = form_payload()
    opt_out = next(
        field
        for field in form["household"]["fields"]
        if field["name"] == "email_opt_out"
    )
    opt_out["value"] = record
    sent = []
    prepare(page, component_origin, form=form, submit=recorder(sent))
    box = show(page, page.locator("#family-email_opt_out"))
    expect(box).to_have_attribute("type", "checkbox")
    expect(
        page.get_by_role("checkbox", name="Opt out of regular parish emails")
    ).to_have_count(1)
    if record:
        expect(box).to_be_checked()
    for _ in range(clicks):
        box.click()
    submit_all(page)
    assert sent[0]["family"]["email_opt_out"] is sent_value


@pytest.mark.parametrize("recorded", [True, False])
def test_another_language_survives_review_and_back(page, component_origin, recorded):
    """A recorded or typed other language comes back unchanged after Review."""
    form = form_payload()
    if recorded:
        member_field(form, "language")["value"] = "French"
    sent = []
    prepare(page, component_origin, form=form, submit=recorder(sent))
    choice = show(page, page.locator("#member-3-language-choice"))
    typed = page.locator("#member-3-language")
    if not recorded:
        choice.select_option("other")
        typed.fill("Tagalog")
    language = "French" if recorded else "Tagalog"
    assert review(page)
    expect(page.get_by_role("button", name="Submit to Sample Parish")).to_be_visible()
    page.get_by_role("button", name="Back to edit").click()
    show(page, choice)
    expect(choice).to_have_value("other")
    expect(typed).to_be_visible()
    expect(typed).to_have_value(language)
    submit_all(page)
    assert sent[0]["members"]["3"]["language"] == language


def test_an_opt_out_refusal_takes_its_own_line(page, component_origin):
    """The server's words follow the box's row, never inside its label."""
    text = "Review the parish email preference."
    prepare(
        page,
        component_origin,
        form=form_payload(),
        submit=lambda route: route.fulfill(
            status=422,
            json={"error": "validation", "fields": {"family.email_opt_out": text}},
        ),
    )
    box = show(page, page.locator("#family-email_opt_out"))
    status = page.locator("#family-email_opt_out-status")
    gap = status.evaluate(PAGE_TOP) - box.evaluate(PAGE_TOP)
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    refusal = page.locator("#family-email_opt_out-error")
    expect(refusal).to_have_text(text)
    assert refusal.evaluate("e => e.closest('label') === null")
    expect(box).to_have_accessible_name("Opt out of regular parish emails")
    expect(box).to_have_accessible_description(re.compile(re.escape(text)))
    # The line kept its room: the status below the box did not move.
    assert status.evaluate(PAGE_TOP) - box.evaluate(PAGE_TOP) == pytest.approx(
        gap, abs=0.75
    )
    page.locator("#family-flow-message a", has_text=text).click()
    expect(box).to_be_focused()
    box.click()
    expect(refusal).to_have_count(0)


def test_a_household_refusal_names_the_question(page, component_origin):
    """Its link reads the question and focuses the checked radio."""
    text = "Confirm exactly one household change."
    prepare(
        page,
        component_origin,
        form=form_payload(),
        submit=lambda route: route.fulfill(
            status=422,
            json={"error": "validation", "fields": {"members.3.confirmed": text}},
        ),
    )
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    link = page.locator("#family-flow-message a", has_text=text)
    expect(link).to_have_text(QUESTION + ": " + text)
    link.click()
    expect(page.get_by_role("radio", name="Lives in this household")).to_be_focused()


def test_every_refused_field_is_revealed(page, component_origin):
    """A refusal inside More name fields opens it, even when not the first."""
    prepare(
        page,
        component_origin,
        form=form_payload(),
        submit=lambda route: route.fulfill(
            status=422,
            json={
                "error": "validation",
                "fields": {
                    "members.3.first_name": "Enter a shorter first name.",
                    "members.3.prefix": "Enter a shorter prefix.",
                },
            },
        ),
    )
    more = page.locator("#member-3-more-names")
    show(page, page.locator("#member-3-first_name"))
    expect(more).not_to_have_attribute("open", "")
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(more).to_have_attribute("open", "")
    expect(page.locator("#member-3-prefix-error")).to_be_visible()


def test_a_long_first_name_keeps_the_about_heading_one_line(page, component_origin):
    """At 320 px typing a long first name never wraps "About …" (#2668)."""
    page.set_viewport_size({"width": 320, "height": 844})
    prepare(page, component_origin, form=form_payload())
    first = show(page, page.locator("#member-3-first_name"))
    heading = page.locator("#member-3-about-heading")
    height = heading.bounding_box()["height"]
    name = "Maximiliana-Josephine-Bernadette"
    first.fill(name)
    expect(heading).to_have_text("About " + name)
    expect(page.get_by_role("heading", name="About " + name)).to_have_count(1)
    assert heading.bounding_box()["height"] == pytest.approx(height, abs=0.5)
    # Shortened by its ellipsis, not wrapped or overflowing the panel.
    assert heading.evaluate("e => e.scrollWidth > e.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("width", [320, 390])
def test_a_long_name_keeps_the_page_heading_one_line(page, component_origin, width):
    """Typing a long name never wraps the page's h1 or moves the field (#2679).

    The Member page's h1 is the Member's full name and follows the name
    fields key by key; on a phone a long name ends in an ellipsis instead of
    wrapping, so the name fields below it stay put (no layout shift).
    """
    page.set_viewport_size({"width": width, "height": 844})
    prepare(page, component_origin, form=form_payload())
    first = show(page, page.locator("#member-3-first_name"))
    last = page.locator("#member-3-last_name")
    heading = page.locator("[data-page]:not([hidden]) h1")
    height = heading.bounding_box()["height"]
    tops = [field.evaluate(PAGE_TOP) for field in (first, last)]
    first.fill("Maximiliana")
    last.click()
    last.press("End")
    # Typed key by key, as a Family would: the heading follows every key.
    last.press_sequentially("-Fitzgerald-Bernadotte-Rosenthal")
    name = "Maximiliana " + last.input_value()
    expect(heading).to_have_text(name)
    # The whole name stays the heading's text, so screen readers hear it.
    expect(page.get_by_role("heading", level=1, name=name)).to_have_count(1)
    assert heading.bounding_box()["height"] == pytest.approx(height, abs=0.5)
    assert heading.evaluate("e => e.scrollWidth > e.clientWidth")
    assert [field.evaluate(PAGE_TOP) for field in (first, last)] == pytest.approx(
        tops, abs=0.5
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
