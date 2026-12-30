"""Family information and the Ministry choices read as the Member cards (#3090).

Family information opens with the Members' summary card, whose answer is as
required as theirs (#3319). A Member in no Ministry is asked whether to join
one, not to confirm "None". A value nobody gave is "Not provided" everywhere.
None of it changes what is sent for the same answers. The "cannot participate"
box is in test_family_cannot_participate.py (#3459).
"""

from copy import deepcopy

import pytest

from ..census_factory import address
from .test_components import axe_violations
from .test_dark_scheme import family_colours, family_colours_of, family_leftovers
from .test_family_ministry import ministry_form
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
HOME = "12 Elm St, Louisville, KY, 40223, United States"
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


def open_page(
    page,
    origin,
    form,
    key,
    *,
    submit=None,
    width=390,
    scheme="light",
    presence=None,
    paused=False,
):
    """Open ``form`` on page ``key``, its cards unanswered.

    Returns what is submitted and the script errors, both live. With
    ``paused`` the page's clock stands still (``prepare``).
    """
    sent, errors = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def accept(route):
        sent.append(route.request.post_data_json)
        route.fulfill(json={"accepted": True})

    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844 if width < 1000 else 900})
    prepare(
        page,
        origin,
        form=form,
        submit=submit or accept,
        presence=presence,
        paused=paused,
    )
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
    # How it was answered is kept as the Members' are (#3376).
    assert sent[0]["card_answers"] == {
        "members": {"3": "ok"},
        "ministries": {},
        "household": "ok",
    }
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
def test_an_earlier_or_reviewed_value_is_listed_and_asked(page, component_origin, kind):
    """The card has it, marked, and asks as a Member's does (#3376) until it is
    answered. The value is sent again as it stands."""
    marks, words = MARKED[kind]
    sent, errors = open_page(page, component_origin, house_form(**marks), HOUSE)
    assert facts(page)[1] == ["Home address", HOME + words]
    expect(card(page, HOUSE).locator("input:checked")).to_have_count(0)
    expect(panels(page)).to_be_hidden()
    choose_next(page)
    expect(page.locator("#member-household-card-error")).to_have_text(ASK)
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
    assert sent[0]["card_answers"]["household"] == "ok"
    assert errors == []


@pytest.mark.parametrize("kind", ["as-recorded", "conflict"])
@pytest.mark.parametrize("answer", ["ok", "edit"])
def test_a_later_visit_opens_on_the_earlier_answer(
    page, component_origin, answer, kind
):
    """It counts as given (#3376), also over the Family's own change that waits
    for the parish, which the card lists; Next goes on, and it is sent again."""
    marks, words = MARKED.get(kind, ({}, ""))
    form = house_form(**marks)
    form["card_answers"]["household"] = answer
    sent, errors = open_page(page, component_origin, form, HOUSE)
    expect(option(page, answer, HOUSE)).to_be_checked()
    expect(panels(page)).to_be_visible(visible=answer == "edit")
    says(page, OK if answer == "ok" else EDIT, HOUSE)
    assert facts(page)[1] == ["Home address", HOME + words]
    choose_next(page)
    expect(page.locator('[data-page="member-3"]')).to_be_visible()
    assert review(page)
    send(page)
    assert sent[0]["card_answers"]["household"] == answer
    assert errors == []


def test_an_address_to_complete_outranks_an_earlier_answer(page, component_origin):
    """An earlier All correct never covers a part Next would stop on."""
    form = house_form(incomplete=True)
    form["household"]["fields"][0]["value"]["city"] = ""
    form["card_answers"]["household"] = "ok"
    _, errors = open_page(page, component_origin, form, HOUSE)
    expect(option(page, "edit", HOUSE)).to_be_checked()
    expect(page.locator("#family-home_address-city")).to_be_visible()
    assert errors == []


@pytest.mark.parametrize("width", [320, 1366])
def test_a_remembered_country_asks_nothing(page, component_origin, axe_source, width):
    """#3270: once a Family abroad has given its country, a later visit shows
    the whole address closed on its card, with nothing to complete and no
    Updated mark, and leaving it sends it as it came and lists no change."""
    abroad = home() | {"region": "Ontario", "postal_code": "M5V 2T6", "country": "CA"}
    form = house_form(incomplete=False, value=abroad)
    sent, errors = open_page(page, component_origin, form, HOUSE, width=width)
    expect(panels(page)).to_be_hidden()
    ((term, words),) = [fact for fact in facts(page) if fact[0] == "Home address"]
    assert words.endswith("M5V 2T6, Canada"), (term, words)
    clean(page, axe_source)
    option(page, "edit", HOUSE).check()
    expect(page.locator("#family-home_address-country")).to_have_value("CA")
    expect(page.locator("#family-home_address-status")).to_have_text("")
    option(page, "ok", HOUSE).check()
    assert review(page)
    expect(page.locator(".review-box dt", has_text="Home address")).to_have_count(0)
    send(page)
    assert sent[0]["answers"]["family"]["home_address"] == abroad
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
    details = page.locator("#member-3-ministry-details")
    expect(details).to_contain_text("Joining for Alex:")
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
