"""The Family form's Member pages in family panels (#2668, F3 of #2582).

A Member's page is four panels (Name, About, Contact, Ministry
participation); prefix, suffix, nickname and maiden name sit behind "More
name fields", open whenever they hold anything; the language is one
drop-down with a "Which language?" box only for Another language; the
household question is three radio buttons that ask first; each Member field
has one line for its error or its status; and the email opt-out is a
checkbox that keeps a parish record's "no answer".
"""

import re

import pytest

from .test_components import axe_violations
from .test_family_field_errors import PAGE_TOP, PLACES, assert_unmoved
from .test_family_ministry import begin, ministry_form
from .test_family_response import (
    answer,
    expect,
    form_payload,
    member_field,
    prepare,
    review,
    show,
)
from .waits import eventually, painted

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PANELS = {
    "name": ["first_name", "middle_name", "last_name", "prefix", "suffix"],
    "about": ["confirmed", "birth_date", "gender", "marital_status", "language"],
    "contact": ["email", "mobile_phone", "home_phone", "work_phone"],
}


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
    """Name, About, Contact, then the Ministry card and its choices (#2998)."""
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
    page.get_by_role("radio", name="Has moved out of this household").click()
    answer(page)
    expect(page.locator("#member-3-card")).to_have_count(0)
    page.get_by_role("radio", name="Lives in this household").click()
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
        ("Mobile phone", "Not given"),
    ]
    details = page.locator("#member-3-details")
    expect(details).to_be_hidden()
    expect(page.get_by_role("group", name="Are these details right?")).to_be_visible()
    ok = page.get_by_role("radio", name="All correct")
    change = page.get_by_role("radio", name="Change details")
    status = page.locator("#member-3-card-status")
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
    assert [term for term, _ in facts] == [
        "Nickname",
        "Household",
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
    expect(shown.get_by_role("radio", name="Continue in this ministry")).to_be_visible()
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
    expect(page.get_by_label("Primary spoken language (required)")).to_have_count(1)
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


def test_a_recorded_other_language_and_a_missing_one(page, component_origin):
    """Another language keeps its text; no language asks for a choice."""
    form = form_payload()
    member_field(form, "language")["value"] = "French"
    prepare(page, component_origin, form=form)
    choice = show(page, page.locator("#member-3-language-choice"))
    expect(choice).to_have_value("other")
    expect(page.locator("#member-3-language")).to_have_value("French")
    expect(page.locator("#member-3-language")).to_be_visible()
    choice.select_option("")
    expect(page.locator("#member-3-language-other")).to_be_hidden()
    expect(page.locator("#member-3-language-choice-inline-error")).to_have_text(
        "Choose a primary spoken language."
    )
    page.locator("[data-page-next]").click()
    expect(choice).to_be_focused()
    expect(choice).to_have_attribute("aria-invalid", "true")


def test_the_household_question_asks_first(page, component_origin):
    """Three radio buttons; moved out or died asks, and No keeps the answer."""
    sent = []
    prepare(page, component_origin, form=form_payload(), submit=recorder(sent))
    show(page, page.locator("#member-3-confirmed-current"))
    here = page.get_by_role("radio", name="Lives in this household")
    expect(page.get_by_role("group", name="Household")).to_be_visible()
    expect(here).to_be_checked()
    page.get_by_role("radio", name="Has moved out of this household").click()
    expect(page.locator("#family-dialog-title")).to_have_text(
        "Mark Alex Sample as moved out?"
    )
    page.keyboard.press("Escape")
    expect(here).to_be_checked()
    expect(here).to_be_focused()
    page.get_by_role("radio", name="Has passed away").click()
    expect(page.locator("#family-dialog-title")).to_have_text(
        "Record that Alex Sample has passed away?"
    )
    answer(page, yes=False)
    expect(here).to_be_checked()
    page.get_by_role("radio", name="Has passed away").click()
    answer(page)
    expect(page.get_by_role("radio", name="Has passed away")).to_be_checked()
    expect(page.get_by_role("radio", name="Has passed away")).to_be_focused()
    expect(page.locator("#member-3-name-panel")).to_have_count(0)
    expect(page.locator("#member-3-death_date")).to_be_visible()
    submit_all(page)
    request = sent[0]["members"]["3"]
    assert request["deceased_status"] is True and request["confirmed"] is True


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
        page.get_by_role("checkbox", name="Opt out of all parish emails")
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
    expect(box).to_have_accessible_name("Opt out of all parish emails")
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
    """Its link reads the legend and focuses the checked radio."""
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
    expect(link).to_have_text("Household: " + text)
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
