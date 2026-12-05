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
    """Name, About, Contact and Ministry participation, in that order."""
    page.set_viewport_size({"width": width, "height": 844})
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    begin(page, component_origin, ministry_form(), None)
    show(page, page.locator("#member-section-3"))
    shown = page.locator("[data-page]:not([hidden])")
    expect(shown.locator(":is(.member-panel, .ministry-panel) > h2")).to_have_text(
        ["Name", "About Alex", "Contact", "Ministry participation"]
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


def test_more_name_fields_open_when_they_hold_anything(page, component_origin):
    """Closed only while all four are empty; a check failure inside opens it."""
    form = form_payload()
    member_field(form, "nickname")["value"] = "Al"
    prepare(page, component_origin, form=form)
    more = page.locator("#member-3-more-names")
    expect(more).to_have_attribute("open", "")
    expect(show(page, page.locator("#member-3-nickname"))).to_have_value("Al")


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
    page.get_by_role("radio", name="Has died").click()
    expect(page.locator("#family-dialog-title")).to_have_text(
        "Record that Alex Sample has died?"
    )
    answer(page, yes=False)
    expect(here).to_be_checked()
    page.get_by_role("radio", name="Has died").click()
    answer(page)
    expect(page.get_by_role("radio", name="Has died")).to_be_checked()
    expect(page.get_by_role("radio", name="Has died")).to_be_focused()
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
    show(page, more)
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
