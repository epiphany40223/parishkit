"""An answered card is unsubmitted work until Submit succeeds (#3733).

A Family that chooses All correct everywhere changes nothing else, and used to
leave without a word although the parish had no response. Leaving is Cancel and
sign out, which asks in the form's own dialog, or closing or reloading the page,
where the browser asks. Looking around, having submitted, and a form whose cards
start answered ask nothing (the parishioner-portal spec, "Form state and
navigation").
"""

import pytest

from .test_components import axe_violations
from .test_family_ministry_card import option
from .test_family_reads_alike import choose_next, open_page, send
from .test_family_response import (
    answer,
    current_page,
    expect,
    form_payload,
    review,
)

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

HOUSE = "household"
QUESTION = (
    "Discard your unsubmitted answers and sign out?",
    "Nothing is saved until you submit. If you leave now, the parish receives "
    "none of these answers.",
)
# After a Submit whose answer was lost, the parish may have the answers.
UNCONFIRMED = (
    "Sign out before your response is confirmed?",
    "We could not confirm that your response was submitted. If you leave now, "
    "the parish may not have your answers.",
)
SUBMIT = "Submit to Sample Parish"


def answered_form(household="ok"):
    """A form whose cards start with an earlier visit's answers."""
    form = form_payload()
    form["card_answers"].update(members={"3": "ok"}, household=household)
    return form


def sign_out(page):
    """Press Cancel and sign out, with the sign-out itself answered."""
    page.route("**/family/logout", lambda route: route.fulfill(body="Signed out"))
    page.get_by_role("button", name="Cancel and sign out").click()


def signed_out(page):
    """The sign-out went on."""
    expect(page.locator("body")).to_have_text("Signed out")


def reload_asks(page):
    """Reload the page; return the browser's own questions, each accepted."""
    dialogs = []

    def accept(dialog):
        """Record the question, then leave."""
        dialogs.append(dialog.type)
        dialog.accept()

    page.on("dialog", accept)
    page.reload()
    return dialogs


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("chosen", ["ok", "edit"])
def test_sign_out_asks_after_a_card_was_answered(
    page, component_origin, axe_source, chosen, width
):
    """All correct alone, or Change details alone, is asked about; Keep working
    keeps the answer, and the question's words are true of it."""
    _, errors = open_page(page, component_origin, form_payload(), HOUSE, width=width)
    option(page, chosen, HOUSE).click()
    sign_out(page)
    dialog = page.get_by_role("dialog", name=QUESTION[0])
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text(QUESTION[1])
    assert axe_violations(page, axe_source) == []
    answer(page, yes=False)
    expect(option(page, chosen, HOUSE)).to_be_checked()
    page.get_by_role("button", name="Cancel and sign out").click()
    answer(page)
    signed_out(page)
    assert errors == []


def test_closing_the_page_asks_after_a_card_was_answered(page, component_origin):
    """The browser's own question, for a card answered by a real click."""
    open_page(page, component_origin, form_payload(), HOUSE)
    option(page, "ok", HOUSE).click()
    assert reload_asks(page) == ["beforeunload"]


def test_a_card_answered_from_the_keyboard_counts_too(page, component_origin):
    """Space on the focused answer, with no pointer."""
    open_page(page, component_origin, form_payload(), HOUSE)
    option(page, "ok", HOUSE).focus()
    page.keyboard.press("Space")
    expect(option(page, "ok", HOUSE)).to_be_checked()
    sign_out(page)
    expect(page.get_by_role("dialog", name=QUESTION[0])).to_be_visible()


def test_after_a_lost_answer_the_question_claims_nothing(page, component_origin):
    """The parish may have the response, so it isn't said to receive nothing."""
    open_page(
        page,
        component_origin,
        form_payload(),
        HOUSE,
        submit=lambda route: route.abort(),
    )
    option(page, "ok", HOUSE).click()
    assert review(page)
    page.get_by_role("button", name=SUBMIT).click()
    expect(page.locator("#family-flow-message")).to_contain_text("could not confirm")
    sign_out(page)
    dialog = page.get_by_role("dialog", name=UNCONFIRMED[0], exact=True)
    expect(dialog).to_be_visible()
    expect(dialog).to_contain_text(UNCONFIRMED[1])
    expect(dialog).not_to_contain_text("receives none")
    expect(dialog.get_by_role("button", name="Sign out", exact=True)).to_be_visible()
    answer(page)
    signed_out(page)


@pytest.mark.parametrize("error", ["review_required", "reload_required"])
def test_a_refused_submit_leaves_something_to_ask_about(page, component_origin, error):
    """The current form is drawn with nothing changed, but nothing was saved."""
    reply = {"error": error, "form": answered_form()}
    open_page(
        page,
        component_origin,
        answered_form(),
        HOUSE,
        submit=lambda route: route.fulfill(status=409, json=reply),
    )
    assert review(page)
    page.get_by_role("button", name=SUBMIT).click()
    expect(page.locator("#family-flow-message")).to_contain_text("was not saved")
    sign_out(page)
    expect(page.get_by_role("dialog", name=QUESTION[0])).to_be_visible()


@pytest.mark.parametrize("leaving", ["sign out", "reload"])
def test_looking_around_asks_nothing(page, component_origin, leaving):
    """A Family that opened the form and a page, and answered nothing."""
    open_page(page, component_origin, form_payload(), "intro")
    choose_next(page)
    assert current_page(page) == HOUSE
    page.get_by_role("button", name="Back", exact=True).click()
    if leaving == "reload":
        assert reload_asks(page) == []
        return
    sign_out(page)
    signed_out(page)


def test_a_card_the_page_opened_itself_asks_nothing(page, component_origin):
    """Change details that a missing value opened is not the Family's answer."""
    form = answered_form()
    for field in form["members"][0]["fields"]:
        if field["name"] == "last_name":
            field["value"] = ""
    open_page(page, component_origin, form, "member-3")
    expect(option(page, "edit", "3")).to_be_checked()
    sign_out(page)
    signed_out(page)


def test_after_submit_nothing_asks(page, component_origin):
    """The answers reached the parish, so the thank-you page just closes."""
    sent, errors = open_page(page, component_origin, form_payload(), HOUSE)
    option(page, "ok", HOUSE).click()
    assert review(page)
    send(page)
    assert len(sent) == 1
    assert reload_asks(page) == []
    assert errors == []


@pytest.mark.parametrize("leaving", ["sign out", "reload"])
def test_coming_back_to_answered_cards_asks_nothing(page, component_origin, leaving):
    """The earlier response is with the parish; its card answers are no new
    work, on any page, Review included."""
    open_page(page, component_origin, answered_form(), "member-3")
    expect(option(page, "ok", "3")).to_be_checked()
    assert review(page)
    if leaving == "reload":
        assert reload_asks(page) == []
        return
    sign_out(page)
    signed_out(page)


def test_only_a_card_left_different_asks_on_a_return(page, component_origin):
    """Change details and back to All correct leaves the form as it opened;
    Change details alone does not."""
    open_page(page, component_origin, answered_form(), HOUSE)
    option(page, "edit", HOUSE).click()
    sign_out(page)
    answer(page, yes=False)
    option(page, "ok", HOUSE).click()
    page.get_by_role("button", name="Cancel and sign out").click()
    signed_out(page)
