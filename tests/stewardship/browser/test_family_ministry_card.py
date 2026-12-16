"""The Ministry participation summary card on a Member's page (#2998).

An existing Member's Ministry participation is a summary card built from
the census card's component: the Member's current Ministries in the
campaign, then "Are these ministries right?" answered All correct or Change
details. Change details shows the Ministry choices right after the card;
All correct hides them again, keeps every choice made, and the card lists
those choices. That an answer is required, and what is kept of it, is in
test_family_card_required.py (#3319). The leader-contact notice that used to
open the choices is gone (Administrator, 2026-12-10).

The cases about layout run at 320, 390 and 1366 px, in the light and dark
schemes; the cases about behaviour run at 390 px in the light scheme. Each
ends axe-clean with no horizontal overflow. The census card's wordings on a
page with this card are in test_family_card_next.py (#2997).
"""

from copy import deepcopy

import pytest

from .test_components import axe_violations
from .test_dark_scheme import family_colours, family_colours_of, family_leftovers
from .test_family_ministry import SERVE, ministry_form
from .test_family_remaining_pages import at_end
from .test_family_response import advance, expect, form_payload, prepare, review
from .test_family_service import service_form

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def every_size(test):
    """Run a layout case at every width, in both schemes."""
    test = pytest.mark.parametrize("scheme", ["light", "dark"])(test)
    return pytest.mark.parametrize("width", [320, 390, 1366])(test)


# The Ministry card's two wordings (#2998).
OK = "Marked correct. Choose Next to continue."
EDIT = "Change details below, then choose Next."
# The census card's, with and without the Ministry card below it.
CENSUS_OK = "Marked correct. Ministry participation is next, below."
CENSUS_EDIT = "Change details below. Ministry participation is next."
CENSUS_EDIT_ALONE = "Change what is different below, then choose Next."
FIX = "A detail above needs a fix. Choose Change details to fix it."
UPDATED = "Updated from parish records"
# "Cannot participate" as the card lists it, in the checkbox's words, with
# no mark: parish records hold no such flag.
LIMITATION = ("Limitations", "Cannot participate in any ministries")
STOP = "Stop participating in this ministry"
# Where each of a card's headings, facts, answers and status lines sits,
# in page coordinates.
PLACES = """card => [...card.querySelectorAll("h2, dt, dd, legend, label, p")]
  .map((node) => node.getBoundingClientRect().top + scrollY)"""
# An element's top on screen.
SCREEN_TOP = "e => e.getBoundingClientRect().top"
# Every wording a status line keeps room for, with whether each copy is
# hidden from assistive technology and from sight.
RESERVED = """line => [...line.querySelectorAll('.card-status-size')].map((copy) => [
  copy.textContent, copy.getAttribute('aria-hidden'),
  getComputedStyle(copy).visibility,
])"""


def open_form(page, origin, form, submit=None, *, width=390, scheme="light"):
    """Open ``form`` at ``width`` in ``scheme`` on the first Member's page.

    Returns the list that collects the page's script errors.
    """
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 844 if width < 1000 else 900})
    prepare(page, origin, form=form, submit=submit)
    link = page.locator('[data-step-link="member-3"]')
    expect(link).to_be_attached()
    while link.get_attribute("aria-disabled") == "true":
        page.locator("[data-page-next]").dispatch_event("click")
    link.dispatch_event("click")
    expect(page.locator('[data-page="member-3"]')).to_be_visible()
    return errors


def card(page, key="3-ministry"):
    """A summary card: the Ministry card by default, "3" for census."""
    return page.locator(f"#member-{key}-card")


def option(page, answer, key="3-ministry"):
    """A card's answer: "ok" (All correct) or "edit" (Change details)."""
    return page.locator(f"#member-{key}-card-{answer}")


def choices(page):
    """The Ministry choices behind the card's Change details."""
    return page.locator("#member-3-ministry-details")


def facts(page):
    """The Ministry card's facts as (term, words) pairs, in order."""
    pairs = (
        card(page)
        .locator("dl")
        .evaluate(
            """dl => [...dl.querySelectorAll("dt")].map((term) =>
          [term.textContent, term.nextElementSibling.textContent])"""
        )
    )
    return [tuple(pair) for pair in pairs]


def says(page, words, key="3-ministry"):
    """A card's status shows ``words`` in its one polite live region."""
    status = card(page, key).get_by_role("status")
    expect(status).to_have_text(words)
    expect(status).to_have_id(f"member-{key}-card-status")
    expect(card(page, key).locator(":is([role=status], [aria-live])")).to_have_count(1)


def reserved(page, key="3-ministry"):
    """The wordings a card's status line keeps room for, checked hidden."""
    copies = card(page, key).locator(".card-status-line").evaluate(RESERVED)
    assert all(hidden == "true" and seen == "hidden" for _, hidden, seen in copies)
    return [words for words, _, _ in copies]


def clean(page, axe_source, scheme="light"):
    """The page follows ``scheme``, passes axe, fits, and has no notice.

    Scrolled to the end first, so the sticky row covers no control.
    """
    at_end(page)
    assert family_colours(page) == family_colours_of(scheme)
    if scheme == "dark":
        assert family_leftovers(page) == []
    assert axe_violations(page, axe_source) == []
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    # The leader-contact notice is gone everywhere (#2998).
    expect(page.get_by_text("leaders will see")).to_have_count(0)
    expect(page.locator(".ministry-panel .notice")).to_have_count(0)


def recorder(sent):
    """Capture the one final Submit's answers, then accept it."""

    def submit(route):
        sent.append(route.request.post_data_json["answers"])
        route.fulfill(json={"accepted": True})

    return submit


def refused_with(fresh):
    """A Submit handler that asks for review with the ``fresh`` form."""
    return lambda route: route.fulfill(
        status=409, json={"error": "review_required", "form": fresh}
    )


def submit_refused(page):
    """Review, then Submit, which the server refuses with a fresh form.

    Then open the first Member's page again, as the Family would.
    """
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("button", name="Submit to Sample Parish")).to_have_count(0)
    page.locator('[data-step-link="member-3"]').dispatch_event("click")
    expect(page.locator('[data-page="member-3"]')).to_be_visible()


@every_size
def test_the_card_answers_in_place(page, component_origin, axe_source, width, scheme):
    """The card asks first; its answers act in place and keep every choice.

    Change details opens the choices after the card, so nothing above
    moves; All correct closes them with the chosen answer kept under the
    pointer while the facts grow, and focus stays on the radio button.
    Neither answer changes the answers that are sent.
    """
    sent = []
    errors = open_form(
        page,
        component_origin,
        ministry_form(),
        recorder(sent),
        width=width,
        scheme=scheme,
    )
    heading = card(page).get_by_role("heading", name="Ministry participation")
    expect(heading).to_be_visible()
    question = page.get_by_role("group", name="Are these ministries right?")
    expect(question).to_be_visible()
    assert facts(page) == [("Ministries", "Choir")]
    expect(choices(page)).to_be_hidden()
    expect(option(page, "ok")).not_to_be_checked()
    expect(option(page, "edit")).not_to_be_checked()
    expect(option(page, "edit")).to_have_attribute(
        "aria-controls", "member-3-ministry-details"
    )
    says(page, "")
    assert reserved(page) == [OK, EDIT]
    clean(page, axe_source, scheme)
    # By keyboard (a WebKit click does not focus a radio button): Space
    # chooses Change details, and focus stays on it.
    edit, ok = option(page, "edit"), option(page, "ok")
    card(page).locator(".card-options").evaluate(
        "e => e.scrollIntoView({block: 'center'})"
    )
    edit.focus()
    before = card(page).evaluate(PLACES)
    page.keyboard.press("Space")
    expect(edit).to_be_checked()
    expect(edit).to_be_focused()
    expect(choices(page)).to_be_visible()
    says(page, EDIT)
    assert card(page).evaluate(PLACES) == pytest.approx(before, abs=0.75)
    # The census card's answer is its own.
    expect(option(page, "ok", key="3")).not_to_be_checked()
    expect(option(page, "edit", key="3")).not_to_be_checked()
    # Stop one Ministry and join another.
    choir = choices(page).get_by_role("group", name="Choir")
    choir.get_by_label(STOP).check()
    choices(page).get_by_text("Join more ministries", exact=True).click()
    choices(page).get_by_role("checkbox", name="Food pantry", exact=True).check()
    clean(page, axe_source, scheme)
    # All correct, from the keyboard: the new facts grow the card above the
    # answer, and the window follows, so the answer stays under the pointer.
    # Both answers on screen first, so focusing one scrolls nothing.
    card(page).locator(".card-options").evaluate(
        "e => e.scrollIntoView({block: 'center'})"
    )
    edit.focus()
    top = ok.evaluate(SCREEN_TOP)
    page.keyboard.press("ArrowUp")
    expect(ok).to_be_checked()
    expect(ok).to_be_focused()
    expect(choices(page)).to_be_hidden()
    says(page, OK)
    assert ok.evaluate(SCREEN_TOP) == pytest.approx(top, abs=1.5)
    assert facts(page) == [
        ("Ministries", "Choir"),
        ("Stopping", "Choir" + UPDATED),
        ("Joining", "Food pantry" + UPDATED),
    ]
    clean(page, axe_source, scheme)
    # Change details again: every choice is still there.
    edit.check()
    expect(choir.get_by_label(STOP)).to_be_checked()
    expect(choices(page).locator(".ministry-joining li")).to_have_text(["Food pantry"])
    ok.check()
    # The form's answers hold the choices, not how the card was answered.
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert sent[0]["ministries"] == {
        "members": {"3": {"join": [9], "leave": [4]}},
        "proposed_members": {},
    }
    assert "ministry-card" not in str(sent[0])
    assert errors == []


@every_size
@pytest.mark.parametrize("modules", ["census", "ministry", "both"])
def test_census_only_ministry_only_and_both(
    page, component_origin, axe_source, width, scheme, modules
):
    """Each card says what is true on its page, and keeps room for it.

    Census only keeps the census card's own wordings; a ministry-only
    campaign has only the Ministry card; with both, the census card names
    Ministry participation before Next. Changing an answer moves nothing
    on its card.
    """
    form = {
        "census": form_payload,
        "ministry": lambda: ministry_form(census=False),
        "both": ministry_form,
    }[modules]()
    errors = open_form(page, component_origin, form, width=width, scheme=scheme)
    shown = page.locator("[data-page]:not([hidden])")
    expect(shown.locator(".member-card")).to_have_count(
        {"census": 1, "ministry": 1, "both": 2}[modules]
    )
    if modules == "census":
        expect(card(page)).to_have_count(0)
        expect(shown.locator(".ministry-panel")).to_have_count(0)
    if modules == "ministry":
        expect(card(page, "3")).to_have_count(0)
    keys = {"census": ["3"], "ministry": ["3-ministry"], "both": ["3", "3-ministry"]}
    words = {
        "3": [CENSUS_OK, CENSUS_EDIT, FIX]
        if modules == "both"
        else [OK, CENSUS_EDIT_ALONE, FIX],
        "3-ministry": [OK, EDIT],
    }
    for key in keys[modules]:
        assert reserved(page, key) == words[key]
        card(page, key).scroll_into_view_if_needed()
        before = card(page, key).evaluate(PLACES)
        for answer, said in [("ok", words[key][0]), ("edit", words[key][1])]:
            option(page, answer, key).check()
            says(page, said, key)
            assert card(page, key).evaluate(PLACES) == pytest.approx(before, abs=0.75)
        option(page, "ok", key).check()
        says(page, words[key][0], key)
    clean(page, axe_source, scheme)
    assert errors == []


def test_closed_only_ministries(page, component_origin, axe_source):
    """A Member whose only Ministries are closed has none in this campaign.

    Change details opens the join list; a join is listed once All correct
    closes it again.
    """
    form = ministry_form()
    form["ministries"]["members"]["3"]["current"] = []
    errors = open_form(page, component_origin, form)
    assert facts(page) == [("Ministries", "None in this campaign")]
    option(page, "edit").check()
    none = "No current ministries are included in this campaign."
    expect(choices(page).get_by_text(none)).to_be_visible()
    choices(page).get_by_text("Join more ministries", exact=True).click()
    choices(page).get_by_role("checkbox", name="Food pantry", exact=True).check()
    option(page, "ok").check()
    says(page, OK)
    assert facts(page) == [
        ("Ministries", "None in this campaign"),
        ("Joining", "Food pantry" + UPDATED),
    ]
    clean(page, axe_source)
    assert errors == []


@every_size
def test_cannot_participate_keeps_the_answer(
    page, component_origin, axe_source, width, scheme
):
    """The "cannot participate" box redraws the page; the answers survive.

    The box stays where it was on screen and keeps focus, Change details
    stays chosen with the choices open, the census card's answer stays,
    and the card lists the limitation and the stops it made.
    """
    sent = []
    errors = open_form(
        page,
        component_origin,
        service_form(),
        recorder(sent),
        width=width,
        scheme=scheme,
    )
    option(page, "ok", key="3").check()
    option(page, "edit").check()
    lock = page.get_by_label(SERVE)
    lock.scroll_into_view_if_needed()
    top = lock.evaluate(SCREEN_TOP)
    lock.check()
    expect(lock).to_be_checked()
    expect(lock).to_be_focused()
    assert lock.evaluate(SCREEN_TOP) == pytest.approx(top, abs=1.5)
    expect(option(page, "edit")).to_be_checked()
    expect(choices(page)).to_be_visible()
    expect(option(page, "ok", key="3")).to_be_checked()
    says(page, EDIT)
    says(page, CENSUS_OK, key="3")
    assert facts(page) == [
        ("Ministries", "Choir"),
        LIMITATION,
        ("Stopping", "Choir" + UPDATED),
    ]
    option(page, "ok").check()
    expect(choices(page)).to_be_hidden()
    says(page, OK)
    clean(page, axe_source, scheme)
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert sent[0]["ministries"]["members"]["3"] == {"join": [], "leave": [4]}
    assert errors == []


def test_unavailable_choices_start_on_change_details(
    page, component_origin, axe_source
):
    """A refresh that made a choice unavailable asks again, behind Change details.

    The card starts on Change details while that question stands, even over
    an earlier All correct. All correct may still be chosen, but Next chooses
    Change details again and focuses the question.
    """
    fresh = ministry_form()
    fresh["ministries"]["options"] = [{"id": 4, "name": "Choir"}]
    errors = open_form(page, component_origin, ministry_form(), refused_with(fresh))
    option(page, "edit").check()
    choices(page).get_by_text("Join more ministries", exact=True).click()
    choices(page).get_by_role("checkbox", name="Food pantry", exact=True).check()
    option(page, "ok").check()
    submit_refused(page)
    discard = page.get_by_role(
        "button", name="Discard unavailable choices and use the current list"
    )
    expect(option(page, "edit")).to_be_checked()
    expect(choices(page)).to_be_visible()
    expect(discard).to_be_visible()
    says(page, EDIT)
    option(page, "ok").check()
    expect(choices(page)).to_be_hidden()
    page.locator("[data-page-next]").click()
    expect(option(page, "edit")).to_be_checked()
    expect(discard).to_be_visible()
    expect(discard).to_be_focused()
    # Answering the question redraws the page; Change details stays.
    discard.click()
    expect(discard).to_have_count(0)
    expect(option(page, "edit")).to_be_checked()
    assert facts(page) == [("Ministries", "Choir")]
    clean(page, axe_source)
    assert errors == []


def test_a_member_taken_off_the_list_has_no_card(page, component_origin, axe_source):
    """A Member a refresh took off the Ministry list keeps today's question.

    There is no Ministry card; the question stands in its place, and the
    census card still names Ministry participation until it is answered.
    """
    fresh = ministry_form()
    fresh["ministries"]["members"] = {}
    errors = open_form(page, component_origin, ministry_form(), refused_with(fresh))
    option(page, "edit").check()
    choices(page).get_by_role("group", name="Choir").get_by_label(STOP).check()
    option(page, "ok", key="3").check()
    submit_refused(page)
    discard = page.get_by_role("button", name="Discard unavailable Ministry edits")
    expect(discard).to_be_visible()
    expect(card(page)).to_have_count(0)
    says(page, CENSUS_OK, key="3")
    assert reserved(page, "3") == [CENSUS_OK, CENSUS_EDIT, FIX]
    clean(page, axe_source)
    discard.click()
    expect(discard).to_have_count(0)
    expect(card(page)).to_have_count(0)
    says(page, OK, key="3")
    assert errors == []


@pytest.mark.parametrize("path", ["ministries.members.3.join", "service.members.3"])
def test_a_ministry_refusal_shows_the_choices(page, component_origin, axe_source, path):
    """A refusal about a Member's Ministries chooses Change details first."""
    errors = open_form(
        page,
        component_origin,
        service_form(),
        lambda route: route.fulfill(
            status=422,
            json={"error": "validation", "fields": {path: "Review this person."}},
        ),
    )
    option(page, "ok").check()
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.locator("#member-section-3-error")).to_have_text("Review this person.")
    # Focus lands on the refusal's message, which links to the Member's
    # section; choosing Change details does not take it.
    message = page.locator("#family-flow-message")
    expect(message).to_be_focused()
    expect(message.get_by_role("link", name="Review this person.")).to_have_attribute(
        "href", "#member-section-3"
    )
    expect(option(page, "edit")).to_be_checked()
    expect(choices(page)).to_be_visible()
    says(page, EDIT)
    clean(page, axe_source)
    assert errors == []


# What each refresh changes in the stored form, and the card's facts after it.
REFRESHES = {
    "none": ({}, False, [("Ministries", "Choir")]),
    "current": (
        {"current": [4, 9]},
        False,
        [("Ministries", "Choir, Food pantry")],
    ),
    "join": (
        {"join": [9]},
        False,
        [("Ministries", "Choir"), ("Joining", "Food pantry" + UPDATED)],
    ),
    "leave": (
        {"leave": [4]},
        False,
        [("Ministries", "Choir"), ("Stopping", "Choir" + UPDATED)],
    ),
    "cannot": (
        {"leave": [4]},
        True,
        [("Ministries", "Choir"), LIMITATION, ("Stopping", "Choir" + UPDATED)],
    ),
    "cannot-unchanged": (
        {"leave": [4]},
        True,
        [("Ministries", "Choir"), LIMITATION, ("Stopping", "Choir" + UPDATED)],
    ),
}


@pytest.mark.parametrize("change", list(REFRESHES))
def test_a_refresh_that_changed_the_ministries_clears_all_correct(
    page, component_origin, axe_source, change
):
    """All correct confirmed other Ministries, so a changed refresh asks again.

    A refresh that changed the Member's current Ministries, stored joins,
    stored stops or "cannot participate" clears it. An unchanged refresh
    keeps the answer, also for a Member who already cannot participate.
    """
    entry, cannot, listed = REFRESHES[change]
    form = service_form()
    if change == "cannot-unchanged":
        form["ministries"]["members"]["3"].update(entry)
        form["service"]["members"]["3"]["cannot_serve"] = cannot
    fresh = deepcopy(form)
    fresh["ministries"]["members"]["3"].update(entry)
    fresh["service"]["members"]["3"]["cannot_serve"] = cannot
    changed = fresh != form
    assert changed == (change not in {"none", "cannot-unchanged"})
    errors = open_form(page, component_origin, form, refused_with(fresh))
    option(page, "ok").check()
    option(page, "ok", key="3").check()
    submit_refused(page)
    expect(option(page, "ok")).to_be_checked(checked=not changed)
    expect(option(page, "edit")).not_to_be_checked()
    expect(choices(page)).to_be_hidden()
    says(page, "" if changed else OK)
    # The census card's answer follows its own values, which did not change.
    expect(option(page, "ok", key="3")).to_be_checked()
    assert facts(page) == listed
    clean(page, axe_source)
    assert errors == []


def main_answers(cannot):
    """What main sent, before the Ministry card, for the same clicks (#2998),
    less the mailing address the form no longer asks for (#3274).

    The census card's All correct, "cannot participate" when ``cannot``,
    then Review and Submit: the service fixture's Member, unchanged. The
    card's answers add nothing.
    """
    blank = dict.fromkeys(
        ("city", "country", "line1", "line2", "postal_code", "region"), ""
    )
    return {
        "additional_information": "",
        "cannot_attend": False,
        "family": {
            "email_opt_out": None,
            "home_address": blank,
        },
        "members": {
            "3": {
                "birth_date": "1960-01-01",
                "email": "alex@example.org",
                "first_name": "Alex",
                "gender": "Unspecified",
                "home_phone": "",
                "language": "English",
                "last_name": "Sample",
                "maiden_name": "",
                "marital_status": "",
                "middle_name": "",
                "mobile_phone": "",
                "nickname": "",
                "prefix": "",
                "suffix": "",
                "work_phone": "",
            }
        },
        "ministries": {
            "members": {"3": {"join": [], "leave": [4] if cannot else []}},
            "proposed_members": {},
        },
        "proposed_members": {},
        "service": {
            "members": {"3": {"cannot_serve": cannot}},
            "proposed_members": {},
        },
    }


@pytest.mark.parametrize("cannot", [False, True])
def test_all_correct_sends_what_it_sent_before_the_card(page, component_origin, cannot):
    """Answering both cards All correct sends exactly what main sent.

    The answers on main came from the same clicks there: the census card's
    All correct, and "cannot participate", which main showed without a card.
    """
    sent = []
    errors = open_form(page, component_origin, service_form(), recorder(sent))
    option(page, "ok", key="3").check()
    if cannot:
        option(page, "edit").check()
        page.get_by_label(SERVE).check()
    option(page, "ok").check()
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    assert sent == [main_answers(cannot)]
    assert errors == []


def test_review_reaches_a_hidden_ministry_question(page, component_origin, axe_source):
    """Review, like Next, opens Change details for a question behind it.

    A refresh made a join unavailable; the Family chose All correct, which
    hides that question. Review stops on the Member's page, chooses Change
    details and focuses the question's control.
    """
    fresh = ministry_form()
    fresh["ministries"]["options"] = [{"id": 4, "name": "Choir"}]
    errors = open_form(page, component_origin, ministry_form(), refused_with(fresh))
    option(page, "edit").check()
    choices(page).get_by_text("Join more ministries", exact=True).click()
    choices(page).get_by_role("checkbox", name="Food pantry", exact=True).check()
    option(page, "ok").check()
    submit_refused(page)
    discard = page.get_by_role(
        "button", name="Discard unavailable choices and use the current list"
    )
    option(page, "ok").check()
    expect(choices(page)).to_be_hidden()
    page.locator('[data-step-link="household"]').dispatch_event("click")
    expect(page.locator('[data-page="member-3"]')).to_be_hidden()
    page.locator("[data-step-review]").dispatch_event("click")
    expect(page.locator('[data-page="member-3"]')).to_be_visible()
    expect(option(page, "edit")).to_be_checked()
    expect(choices(page)).to_be_visible()
    expect(discard).to_be_focused()
    says(page, EDIT)
    clean(page, axe_source)
    assert errors == []


def test_a_proposed_member_keeps_the_open_choices(page, component_origin, axe_source):
    """A proposed Member has no parish record to summarize, so no card."""
    errors = open_form(page, component_origin, ministry_form())
    page.get_by_role("button", name="Add a household member").click()
    shown = page.locator("[data-page]:not([hidden])")
    expect(shown.locator(".member-card")).to_have_count(0)
    panel = shown.locator(".ministry-panel")
    expect(panel).to_be_visible()
    expect(panel.locator("> h2")).to_have_text("Ministry participation")
    expect(panel.get_by_text("Join more ministries", exact=True)).to_be_visible()
    clean(page, axe_source)
    assert errors == []


def test_two_members_answer_alone(page, component_origin, axe_source):
    """Each Member's Ministry card keeps its own answer."""
    form = ministry_form()
    second = deepcopy(form["members"][0])
    second["id"] = "4"
    form["members"].append(second)
    form["ministries"]["members"]["4"] = {"current": [9], "join": [], "leave": []}
    errors = open_form(page, component_origin, form)
    option(page, "ok").check()
    page.locator('[data-step-link="member-4"]').dispatch_event("click")
    while page.locator('[data-page="member-4"]').is_hidden():
        advance(page)
    expect(option(page, "ok", key="4-ministry")).not_to_be_checked()
    expect(page.locator("#member-4-ministry-card dd").first).to_have_text("Food pantry")
    option(page, "edit", key="4-ministry").check()
    expect(page.locator("#member-4-ministry-details")).to_be_visible()
    clean(page, axe_source)
    page.locator('[data-step-link="member-3"]').dispatch_event("click")
    expect(option(page, "ok")).to_be_checked()
    expect(choices(page)).to_be_hidden()
    assert errors == []
