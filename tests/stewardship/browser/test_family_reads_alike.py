"""Family information and the Ministry choices read as the Member cards (#3090).

Family information opens with the Members' summary card, whose answer is as
required as theirs (#3319). A Member in no Ministry is asked whether to join
one, not to confirm "None". "Cannot participate" is said one way, about one
person, and a value nobody gave is "Not provided" everywhere. None of it
changes what is sent for the same answers.
"""

from copy import deepcopy

import pytest

from ..census_factory import address
from .test_components import axe_violations
from .test_dark_scheme import family_colours, family_colours_of, family_leftovers
from .test_family_ministry import SERVE, ministry_form
from .test_family_ministry_card import FIX, UPDATED, card, option, refused_with, says
from .test_family_remaining_pages import at_end
from .test_family_response import (
    advance,
    current_page,
    expect,
    form_payload,
    member_field,
    prepare,
    review,
    show,
)
from .test_family_service import service_form
from .waits import painted

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

HOUSE = "household"
NONE = "Not in any ministry yet"
ASK = "Choose All correct or Change details."
ASK_JOIN = "Choose Not now or Join a ministry."
OK = "Marked correct. Choose Next to continue."
EDIT = "Change what is different below, then choose Next."
NOT_NOW = "Not joining one for now. Choose Next to continue."
JOINING = "Choose ministries below, then choose Next."
HOME = "12 Elm St, Louisville, KY, 40223, US"
# The top and height of everything the page shown draws.
PLACES = """() => [...document.querySelectorAll(
  "[data-page]:not([hidden]) :is(h1, h2, dt, dd, legend, label, section, button)")]
  .filter((node) => node.getClientRects().length)
  .map((node) => node.getBoundingClientRect())
  .flatMap((box) => [box.top + scrollY, box.height])"""
TOP = "e => e.getBoundingClientRect().top"


def every_size(test):
    """The phone and laptop widths, in both schemes."""
    test = pytest.mark.parametrize("scheme", ["light", "dark"])(test)
    return pytest.mark.parametrize("width", [320, 390, 1366])(test)


def home():
    """A whole home address, as the form holds one."""
    return address(line1="12 Elm St", city="Louisville", region="KY")


def house_form(make=form_payload, **marks):
    """A form whose household has its usual records; ``marks`` go on its home
    address's field."""
    form = make()
    fields = form["household"]["fields"]
    fields[0].update({"value": home(), "available": True} | marks)
    fields[1].update(value=False, available=True)
    return form


def joinless(make=ministry_form):
    """A form whose one Member is in no Ministry."""
    form = make()
    form["ministries"]["members"]["3"]["current"] = []
    return form


def open_page(page, origin, form, key, *, submit=None, width=390, scheme="light"):
    """Open ``form`` on page ``key``, its cards unanswered.

    Returns what is submitted and the script errors, both live.
    """
    sent, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def accept(route):
        sent.append(route.request.post_data_json)
        route.fulfill(json={"accepted": True})

    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844 if width < 1000 else 900})
    prepare(page, origin, form=form, submit=submit or accept)
    expect(page.locator("[data-step-link]").first).to_be_attached()
    while current_page(page) != key:
        advance(page)
    return sent, errors


def choose_next(page):
    """Press Next, with no card answered for the Family."""
    page.get_by_role("button", name="Next", exact=True).click()


def send(page):
    """Submit from Review."""
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()


def refused(page):
    """Submit from Review, which the server answers with a refusal."""
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("button", name="Submit to Sample Parish")).to_have_count(0)


def clean(page, axe_source, scheme="light"):
    """The page fits, follows its scheme and passes axe, scrolled to its end."""
    at_end(page)
    assert family_colours(page) == family_colours_of(scheme)
    if scheme == "dark":
        assert family_leftovers(page) == []
    assert axe_violations(page, axe_source) == []
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


def facts(page, key=HOUSE):
    """A card's facts as [term, words] pairs, in order."""
    return (
        card(page, key)
        .locator("dl")
        .evaluate(
            """dl => [...dl.querySelectorAll("dt")].map((term) =>
              [term.textContent, term.nextElementSibling.textContent])"""
        )
    )


def panels(page):
    """What Family information's Change details shows."""
    return page.locator("#member-household-details")


def review_fact(page, term):
    """The value Review's panels give ``term``."""
    return page.locator(
        f"xpath=//*[contains(@class,'review-panel')]//dt[text()='{term}']"
        "/following-sibling::dd[1]"
    )


# ---- Family information ----------------------------------------------------


@every_size
def test_the_household_card_asks_first(
    page, component_origin, axe_source, width, scheme
):
    """What the parish has, then the Members' question, which Next waits for."""
    sent, errors = open_page(
        page, component_origin, house_form(), HOUSE, width=width, scheme=scheme
    )
    shown = card(page, HOUSE)
    expect(shown.get_by_role("heading", name="What the parish has")).to_be_visible()
    expect(shown.locator("legend")).to_have_text("Are these details right? (required)")
    assert facts(page) == [
        ["Envelope number", "123"],
        ["Home address", HOME],
        ["Parish emails", "Send them"],
    ]
    expect(panels(page)).to_be_hidden()
    expect(page.locator(".card-choice input:checked")).to_have_count(0)
    # A phone's first screen shows the whole first answer (#2680).
    if width < 1000:
        box = option(page, "ok", HOUSE).locator("xpath=..").bounding_box()
        row = page.locator(".family-nav").bounding_box()
        assert box["y"] + box["height"] <= row["y"]
    before = page.evaluate(PLACES)
    page.get_by_role("button", name="Next", exact=True).press("Enter")
    error = page.locator("#member-household-card-error")
    expect(error).to_have_text(ASK)
    expect(error).to_be_in_viewport()
    expect(option(page, "ok", HOUSE)).to_be_focused()
    expect(option(page, "ok", HOUSE)).to_have_accessible_description(ASK)
    expect(panels(page)).to_be_hidden()
    assert page.evaluate(PLACES) == pytest.approx(before, abs=0.75)
    clean(page, axe_source, scheme)
    page.keyboard.press("Space")
    expect(option(page, "ok", HOUSE)).to_be_checked()
    expect(error).to_be_hidden()
    says(page, OK, HOUSE)
    assert page.evaluate(PLACES) == pytest.approx(before, abs=0.75)
    choose_next(page)
    expect(page.locator('[data-page="member-3"]')).to_be_visible()
    assert review(page)
    send(page)
    assert sent[0]["answers"]["family"] == {
        "home_address": home(),
        "email_opt_out": False,
    }
    # How it was answered goes nowhere: the server keeps the Members' only.
    assert sent[0]["card_answers"] == {"members": {"3": "ok"}, "ministries": {}}
    assert errors == []


@every_size
def test_change_details_opens_the_editor_in_place(
    page, component_origin, axe_source, width, scheme
):
    """The panels open after the card; All correct closes them, keeps the
    edits and lists them, with the answer under the pointer throughout."""
    sent, errors = open_page(
        page, component_origin, house_form(), HOUSE, width=width, scheme=scheme
    )
    edit, ok = option(page, "edit", HOUSE), option(page, "ok", HOUSE)
    before = card(page, HOUSE).evaluate(TOP)
    edit.focus()
    page.keyboard.press("Space")
    expect(edit).to_be_checked()
    expect(edit).to_be_focused()
    expect(panels(page).get_by_role("heading")).to_have_text(
        ["Home address", "Parish email"]
    )
    says(page, EDIT, HOUSE)
    assert card(page, HOUSE).evaluate(TOP) == pytest.approx(before, abs=0.75)
    clean(page, axe_source, scheme)
    page.locator("#family-home_address-line1").fill("9 Oak St")
    page.get_by_label("Opt out of regular parish emails").check()
    card(page, HOUSE).locator(".card-options").evaluate(
        "e => e.scrollIntoView({block: 'center'})"
    )
    edit.focus()
    top = ok.evaluate(TOP)
    page.keyboard.press("ArrowUp")
    expect(ok).to_be_checked()
    expect(panels(page)).to_be_hidden()
    assert ok.evaluate(TOP) == pytest.approx(top, abs=1.5)
    says(page, OK, HOUSE)
    assert facts(page)[1:] == [
        ["Home address", HOME.replace("12 Elm", "9 Oak") + UPDATED],
        [
            "Parish emails",
            "Don't send them. Emails about this campaign still come." + UPDATED,
        ],
    ]
    clean(page, axe_source, scheme)
    edit.check()
    expect(page.locator("#family-home_address-line1")).to_have_value("9 Oak St")
    ok.check()
    assert review(page)
    panel = page.locator(".review-panel", has_text="Envelope number")
    expect(panel.get_by_role("heading", level=2)).to_have_text("Family information")
    # Edit goes to the card, with its answer.
    panel.get_by_role("button", name="Edit Family information").click()
    expect(ok).to_be_checked()
    expect(card(page, HOUSE)).to_be_in_viewport()
    assert review(page)
    send(page)
    assert sent[0]["answers"]["family"] == {
        "home_address": home() | {"line1": "9 Oak St"},
        "email_opt_out": True,
    }
    assert errors == []


MARKED = {
    # An earlier answer, one still waiting for the parish, one the parish added.
    "changed": ({"changed": True}, UPDATED),
    "conflict": (
        {"changed": True, "conflict": True},
        "Your requested change is awaiting parish review.",
    ),
    "added": ({"changed": True, "added": True}, UPDATED + "Added by the parish"),
}


@pytest.mark.parametrize("kind", list(MARKED))
def test_an_earlier_or_reviewed_answer_is_shown_open(page, component_origin, kind):
    """It is seen before it is confirmed, and is sent again as it stands."""
    marks, words = MARKED[kind]
    sent, errors = open_page(page, component_origin, house_form(**marks), HOUSE)
    expect(option(page, "edit", HOUSE)).to_be_checked()
    expect(page.locator("#family-home_address-line1")).to_be_visible()
    assert facts(page)[1] == ["Home address", HOME + words]
    # It counts as answered, as a Member's card that opens so does.
    choose_next(page)
    expect(page.locator('[data-page="member-3"]')).to_be_visible()
    page.get_by_role("button", name="Back", exact=True).click()
    option(page, "ok", HOUSE).check()
    expect(panels(page)).to_be_hidden()
    assert facts(page)[1] == ["Home address", HOME + words]
    # The Family's own answer stands when the form is drawn again.
    assert review(page)
    page.get_by_role("button", name="Back to edit").click()
    page.locator('[data-step-link="household"]').dispatch_event("click")
    expect(option(page, "ok", HOUSE)).to_be_checked()
    assert review(page)
    send(page)
    assert sent[0]["answers"]["family"]["home_address"] == home()
    assert errors == []


def test_an_address_to_complete_opens_and_is_never_called_right(page, component_origin):
    """The parish's address lacks a part: the panels open quietly, Next
    shows the part's error there, All correct says what is wrong, and Next
    opens them again on the part itself, which clears as it is filled."""
    form = house_form(incomplete=True)
    form["household"]["fields"][0]["value"]["city"] = ""
    _, errors = open_page(page, component_origin, form, HOUSE)
    expect(option(page, "edit", HOUSE)).to_be_checked()
    city = page.locator("#family-home_address-city")
    constraint = page.locator("#family-home_address-city-constraint")
    listed = card(page, HOUSE).locator(".card-error")
    expect(city).to_be_visible()
    # Nothing is marked wrong before the Family has been there: not the
    # field, and not the card above it.
    expect(city).to_have_attribute("aria-invalid", "false")
    expect(constraint).to_be_hidden()
    expect(listed).to_have_count(0)
    says(page, EDIT, HOUSE)
    # Next shows the error on the part, as any field's, and not on the card.
    choose_next(page)
    expect(city).to_be_focused()
    expect(constraint).to_have_text("Enter a city or locality.")
    expect(listed).to_have_count(0)
    option(page, "ok", HOUSE).check()
    says(page, FIX, HOUSE)
    expect(listed).to_have_text("Enter a city or locality.")
    choose_next(page)
    expect(city).to_be_focused()
    expect(option(page, "edit", HOUSE)).to_be_checked()
    expect(constraint).to_be_visible()
    expect(listed).to_have_count(0)
    # Filling the part clears its error at once.
    city.fill("Louisville")
    expect(constraint).to_be_hidden()
    expect(city).to_have_attribute("aria-invalid", "false")
    expect(listed).to_have_count(0)
    option(page, "ok", HOUSE).check()
    says(page, OK, HOUSE)
    choose_next(page)
    expect(page.locator('[data-page="member-3"]')).to_be_visible()
    assert errors == []


@pytest.mark.parametrize("field", ["home_address.city", "email_opt_out"])
def test_a_refused_household_answer_is_shown(page, component_origin, field):
    """A refusal opens Change details over All correct, and its link goes there."""
    refusal = {"error": "validation", "fields": {f"family.{field}": "Review this."}}
    _, errors = open_page(
        page,
        component_origin,
        house_form(),
        HOUSE,
        submit=lambda route: route.fulfill(status=422, json=refusal),
    )
    option(page, "ok", HOUSE).check()
    assert review(page)
    refused(page)
    control = page.locator("#family-" + field.replace(".", "-"))
    expect(control).to_be_visible()
    expect(control).to_have_attribute("aria-invalid", "true")
    expect(option(page, "edit", HOUSE)).to_be_checked()
    option(page, "ok", HOUSE).check()
    expect(control).to_be_hidden()
    says(page, FIX, HOUSE)
    page.locator("#family-flow-message a").click()
    expect(control).to_be_focused()
    assert errors == []


@pytest.mark.parametrize("change", ["", "address", "emails", "envelope", "registered"])
def test_all_correct_stands_only_for_what_it_confirmed(page, component_origin, change):
    """A refresh that changed a listed fact asks again; another one does not."""
    form = house_form()
    fresh = deepcopy(form)
    fields = fresh["household"]["fields"]
    if change == "address":
        fields[0]["value"]["line1"] = "7 Ash St"
    elif change == "emails":
        fields[1]["value"] = True
    elif change == "envelope":
        fresh["family"]["envelopeNumber"] = "124"
    elif change == "registered":
        fresh["family"]["registration_date"] = "2001-05-06"
    else:
        member_field(fresh, "nickname")["value"] = "Lex"
    _, errors = open_page(
        page, component_origin, form, HOUSE, submit=refused_with(fresh)
    )
    option(page, "ok", HOUSE).check()
    assert review(page)
    refused(page)
    page.locator('[data-step-link="household"]').dispatch_event("click")
    expect(panels(page)).to_be_hidden()
    expect(option(page, "ok", HOUSE)).to_be_checked(checked=not change)
    if change:
        choose_next(page)
        expect(page.locator("#member-household-card-error")).to_have_text(ASK)
    assert errors == []


def test_the_browsers_history_cannot_skip_the_household(page, component_origin):
    """The check before Review covers Family information too, from any page."""
    form = house_form()
    fresh = deepcopy(form)
    fresh["family"]["envelopeNumber"] = "124"
    _, errors = open_page(
        page, component_origin, form, HOUSE, submit=refused_with(fresh)
    )
    assert review(page)
    refused(page)
    page.locator('[data-step-link="additional"]').dispatch_event("click")
    choose_next(page)
    expect(page.locator('[data-page="household"]')).to_be_visible()
    expect(option(page, "ok", HOUSE)).to_be_focused()
    expect(page.locator("[data-nav-error]")).to_have_text(
        "Please check “Are these details right?” on the “Family information” page."
    )
    assert errors == []


# ---- One word for a missing value ------------------------------------------


@pytest.mark.parametrize("known", [True, False])
def test_a_missing_value_has_one_word(page, component_origin, known):
    """ "Not provided" on the cards, in the choices and on Review; only what
    the parish's records cannot say is "Not available in parish records"."""
    form = form_payload()
    form["family"]["envelopeNumber"] = None
    for field in form["household"]["fields"][:2]:
        field["available"] = known
    for name in ("email", "mobile_phone", "language"):
        member_field(form, name).update(value="", available=known)
    member_field(form, "middle_name")["value"] = "Lee"
    words = "Not provided" if known else "Not available in parish records"
    _, errors = open_page(page, component_origin, form, HOUSE)
    assert facts(page) == [
        ["Envelope number", "Not provided"],
        ["Home address", words],
        ["Parish emails", words],
    ]
    option(page, "edit", HOUSE).check()
    expect(page.locator("#family-home_address-status")).to_have_text(
        "" if known else words + "."
    )
    advance(page)
    shown = dict(facts(page, "3"))
    # Marital status's blank is a choice of its own, "Unknown".
    assert shown["Marital status"] == "Unknown"
    for term in ("Language", "Email", "Mobile phone"):
        assert shown[term] == words
    option(page, "edit", "3").check()
    expect(page.locator("#member-3-language-choice option").first).to_have_text(
        "Not provided"
    )
    page.locator("#member-3-middle_name").fill("")
    assert review(page)
    expect(review_fact(page, "Envelope number")).to_have_text("Not provided")
    expect(review_fact(page, "Home address")).to_have_text(words)
    expect(review_fact(page, "Parish emails")).to_have_text(words)
    expect(review_fact(page, "Middle name")).to_have_text("Removed Was: Lee")
    if not known:
        expect(review_fact(page, "Email address")).to_have_text(words)
    body = page.locator("#family-flow").text_content()
    for gone in ("Not given", "Blank", "Not available."):
        assert gone not in body
    assert errors == []


def test_a_cleared_marital_status_reads_as_its_own_choice(page, component_origin):
    """Review says "Unknown", as the list the Family chose it from does."""
    form = form_payload()
    member_field(form, "marital_status")["value"] = "Married"
    _, errors = open_page(page, component_origin, form, "member-3")
    option(page, "edit", "3").check()
    page.locator("#member-3-marital_status").select_option(label="Unknown")
    assert review(page)
    expect(page.locator(".review-box dt")).to_have_text(["Marital status"])
    expect(review_fact(page, "Marital status")).to_have_text("Unknown Was: Married")
    assert errors == []


def test_a_competing_marital_status_reads_as_its_own_choice(page, component_origin):
    """Against a marital status the parish recorded meanwhile, the Family's
    blank is "Unknown" there too, not "Not provided"."""
    form = form_payload()
    member_field(form, "marital_status")["value"] = "Married"
    fresh = deepcopy(form)
    member_field(fresh, "marital_status")["value"] = "Single"
    _, errors = open_page(
        page, component_origin, form, "member-3", submit=refused_with(fresh)
    )
    option(page, "edit", "3").check()
    page.locator("#member-3-marital_status").select_option(label="Unknown")
    assert review(page)
    refused(page)
    conflict = show(page, page.locator('[data-conflict="members.3.marital_status"]'))
    expect(conflict.locator("label")).to_have_text(
        ["Use my edit: Unknown", "Use updated records: Single"]
    )
    assert errors == []


# ---- A Member in no Ministry -----------------------------------------------


@every_size
def test_a_member_in_no_ministry_is_asked_whether_to_join(
    page, component_origin, axe_source, width, scheme
):
    """A real question, required as every card's is, and nothing to confirm."""
    form = joinless(lambda: ministry_form(census=False))
    sent, errors = open_page(
        page, component_origin, form, "member-3", width=width, scheme=scheme
    )
    key = "3-ministry"
    assert facts(page, key) == [["Ministries", NONE]]
    expect(card(page, key).locator("legend")).to_have_text(
        "Would this person like to join a ministry? (required)"
    )
    expect(card(page, key).locator(".card-option")).to_have_text(
        ["Not now", "Join a ministry"]
    )
    before = page.evaluate(PLACES)
    page.get_by_role("button", name="Next", exact=True).press("Enter")
    expect(page.locator("#member-3-ministry-card-error")).to_have_text(ASK_JOIN)
    expect(option(page, "ok")).to_be_focused()
    assert page.evaluate(PLACES) == pytest.approx(before, abs=0.75)
    clean(page, axe_source, scheme)
    page.keyboard.press("Space")
    says(page, NOT_NOW)
    assert page.evaluate(PLACES) == pytest.approx(before, abs=0.75)
    # Join a ministry opens the list at once, under the card.
    page.keyboard.press("ArrowDown")
    expect(option(page, "edit")).to_be_focused()
    says(page, JOINING)
    expect(page.get_by_label("Search ministries")).to_be_visible()
    assert page.evaluate(PLACES)[: len(before)] == pytest.approx(before, abs=0.75)
    clean(page, axe_source, scheme)
    option(page, "ok").check()
    choose_next(page)
    expect(page.locator('[data-page="additional"]')).to_be_visible()
    assert review(page)
    person = page.locator(".review-panel", has_text="Alex Example")
    expect(show(page, person.get_by_text(NONE, exact=True))).to_be_visible()
    text = page.locator("#family-flow").text_content()
    assert "None" not in text and "Continuing" not in text
    send(page)
    assert sent[0]["answers"]["ministries"]["members"] == {
        "3": {"join": [], "leave": []}
    }
    assert sent[0]["card_answers"] == {"members": {}, "ministries": {"3": "ok"}}
    assert errors == []


def test_not_now_sends_no_join(page, component_origin):
    """It takes back what was ticked, and Join a ministry brings it back, so
    what is sent is always what the card says."""
    sent, errors = open_page(page, component_origin, joinless(), "member-3")
    option(page, "ok", "3").check()
    option(page, "edit").check()
    pantry = page.get_by_role("checkbox", name="Food pantry", exact=True)
    joining = page.locator("#member-3-ministry-details .ministry-joining")
    pantry.check()
    expect(joining).to_contain_text("Food pantry")
    option(page, "ok").check()
    assert facts(page, "3-ministry") == [["Ministries", NONE]]
    assert review(page)
    assert "Joining" not in page.locator("#family-flow").text_content()
    page.get_by_role("button", name="Back to edit").click()
    page.locator('[data-step-link="member-3"]').dispatch_event("click")
    option(page, "edit").check()
    expect(pantry).to_be_checked()
    expect(joining).to_contain_text("Food pantry")
    assert review(page)
    # Only the join shows: nothing continues and nothing says so.
    person = page.locator(".review-panel", has_text="Alex Sample")
    expect(person.locator(".review-box dd")).to_have_text(["Food pantry"])
    text = person.text_content()
    assert "Continuing" not in text and NONE not in text
    send(page)
    assert sent[0]["answers"]["ministries"]["members"] == {
        "3": {"join": [9], "leave": []}
    }
    assert errors == []


@pytest.mark.parametrize("earlier", [None, "ok"])
def test_an_earlier_join_is_shown_and_can_be_taken_back(
    page, component_origin, earlier
):
    """Neither an unanswered card nor an earlier All correct covers it."""
    form = joinless()
    form["ministries"]["members"]["3"]["join"] = [9]
    if earlier:
        form["card_answers"]["ministries"]["3"] = earlier
    sent, errors = open_page(page, component_origin, form, "member-3")
    expect(option(page, "edit")).to_be_checked()
    expect(page.locator("#member-3-ministry-details")).to_contain_text("Joining:")
    expect(page.get_by_role("checkbox", name="Food pantry")).to_be_checked()
    assert facts(page, "3-ministry") == [
        ["Ministries", NONE],
        ["Joining", "Food pantry" + UPDATED],
    ]
    if earlier:
        option(page, "ok").check()
    assert review(page)
    back = page.locator(".review-box").get_by_text("Joining Food pantry")
    expect(back).to_have_count(1 if earlier else 0)
    send(page)
    members = sent[0]["answers"]["ministries"]["members"]
    assert members == {"3": {"join": [] if earlier else [9], "leave": []}}
    assert errors == []


def test_only_the_family_brings_a_join_back(page, component_origin):
    """A refusal opens the choices, but ticks nothing the Family took back."""
    refusal = {
        "error": "validation",
        "fields": {"ministries.members.3": "Review these choices."},
    }
    _, errors = open_page(
        page,
        component_origin,
        joinless(),
        "member-3",
        submit=lambda route: route.fulfill(status=422, json=refusal),
    )
    option(page, "edit").check()
    pantry = page.get_by_role("checkbox", name="Food pantry", exact=True)
    pantry.check()
    option(page, "ok").check()
    assert review(page)
    refused(page)
    expect(option(page, "edit")).to_be_checked()
    expect(pantry).to_be_visible()
    expect(pantry).not_to_be_checked()
    assert errors == []


def test_cannot_participate_in_none(page, component_origin, axe_source):
    """The box leaves a limitation to confirm, so the ordinary question asks;
    unticked, the joins it set aside are back."""
    sent, errors = open_page(page, component_origin, joinless(service_form), "member-3")
    option(page, "edit").check()
    pantry = page.get_by_role("checkbox", name="Food pantry", exact=True)
    pantry.check()
    box = page.get_by_label(SERVE)
    box.check()
    expect(
        page.get_by_role("group", name="Are these ministries right?")
    ).to_be_visible()
    expect(page.locator("#service-3-cannot-serve-note")).to_have_text(
        "No new ministry will be joined, because of the choice above."
    )
    expect(page.locator(".ministry-join")).not_to_have_attribute("open", "")
    expect(option(page, "edit")).to_be_checked()
    clean(page, axe_source)
    box.uncheck()
    expect(
        page.get_by_role("group", name="Would this person like to join a ministry?")
    ).to_be_visible()
    expect(pantry).to_be_checked()
    box.check()
    option(page, "ok").check()
    assert facts(page, "3-ministry") == [
        ["Ministries", NONE],
        ["Limitations", "Cannot participate in any ministries"],
    ]
    assert review(page)
    send(page)
    answers = sent[0]["answers"]
    assert answers["ministries"]["members"] == {"3": {"join": [], "leave": []}}
    assert answers["service"]["members"] == {"3": {"cannot_serve": True}}
    assert errors == []


# ---- "Cannot participate" --------------------------------------------------


@pytest.mark.parametrize("width", [320, 390, 1366])
def test_cannot_participate_names_the_person(page, component_origin, axe_source, width):
    """The box names the person, with the first name as it is typed; Review
    says it short, under their name."""
    form = service_form()
    form["service"]["members"]["3"]["cannot_serve"] = True
    form["cannot_attend"] = True
    _, errors = open_page(page, component_origin, form, "member-3", width=width)
    option(page, "edit", "3").check()
    option(page, "edit").check()
    expect(page.get_by_label(SERVE, exact=True)).to_be_checked()
    long = "Maximilianaconstantinopolitana" * 3
    page.locator("#member-3-first_name").fill(long)
    expect(page.get_by_label(SERVE.replace("Alex", long), exact=True)).to_be_checked()
    clean(page, axe_source)
    page.locator("#member-3-first_name").fill("Sam")
    words = SERVE.replace("Alex", "Sam")
    expect(page.get_by_label(words, exact=True)).to_be_checked()
    assert review(page)
    person = page.locator(".review-panel", has_text="Sam Sample")
    expect(person.locator(".review-box dd")).to_contain_text(
        ["Cannot participate in any ministries"]
    )
    clean(page, axe_source)
    assert errors == []


def test_cannot_participate_without_a_first_name(page, component_origin):
    """A ministry-only form has the whole name, a person being added none yet."""
    form = ministry_form(census=False)
    form["service"] = {
        "talent_options": [],
        "members": {"3": {"cannot_serve": False}},
        "proposed_members": {},
    }
    _, errors = open_page(page, component_origin, form, "member-3")
    option(page, "edit").check()
    expect(page.get_by_label(SERVE.replace("Alex", "Alex Example"))).to_be_visible()
    page.unroute("**/family/form")
    prepare(page, component_origin, form=service_form())
    show(
        page,
        page.get_by_role("button", name="Add a household member", include_hidden=True),
    ).click()
    shown = page.locator("[data-page]:not([hidden])")
    expect(shown.get_by_label(SERVE.replace("Alex", "this person"))).to_be_visible()
    expect(shown.get_by_text(NONE + ".", exact=True)).to_be_visible()
    expect(shown.locator(".ministry-join > summary")).to_have_text("Join a ministry")
    shown.get_by_label("First name (required)").fill("Robin")
    expect(shown.get_by_label(SERVE.replace("Alex", "Robin"))).to_be_visible()
    painted(page)
    assert errors == []
