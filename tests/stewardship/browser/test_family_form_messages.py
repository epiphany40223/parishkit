"""What the Family form says when something doesn't work (#4292).

Each message names its real cause or none, says what to do next, and gives the
parish office's number, or, in a session Open form started, an Administrator.
"""

import re

import pytest

from .test_components import axe_violations
from .test_family_phone_density import larger_text
from .test_family_response import expect, prepare, review, show, without_phone
from .test_family_status_screens import failing, fits
from .test_family_unsubmitted_cards import reload_asks

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PHONE = "call the parish office at +1 (202) 555-0100."
NO_PHONE = "contact the parish office."
STAFF = "tell an Administrator."
READERS = pytest.mark.parametrize(
    ("assisted", "phone", "whom"),
    [(False, True, PHONE), (False, False, NO_PHONE), (True, True, STAFF)],
    ids=["family", "no phone", "staff"],
)


def busy(route):
    """The server's definite refusal, also for a record the form can't take."""
    route.fulfill(status=503, json={"error": "temporarily_unavailable"})


@READERS
@pytest.mark.parametrize(
    ("load", "words"),
    [
        (
            failing,
            "Your form couldn't be loaded. Check that you are online, then try "
            "again in a few minutes.",
        ),
        (
            busy,
            "Your form can't be opened right now. Please try again in a few minutes.",
        ),
    ],
    ids=["no answer", "refused"],
)
def test_a_form_that_does_not_open_says_whom_to_call(
    page, component_origin, load, words, assisted, phone, whom
):
    """Both are warnings under the screen's heading, which keeps the focus."""
    if not phone:
        page.route("**/family", without_phone)
    prepare(page, component_origin, assisted=assisted, load=load)
    message = page.locator("#family-flow-message")
    expect(message).to_have_text(f"{words} If it keeps happening, {whom}")
    expect(message).to_have_class("notice notice-warning")
    title = page.get_by_role("heading", level=1)
    expect(title).to_have_text("The form didn't load")
    expect(title).to_be_focused()
    expect(page.get_by_role("button", name="Try again")).to_be_visible()


@READERS
def test_what_was_left_out_ends_with_whom_to_call(
    page, component_origin, assisted, phone, whom
):
    """However many lines there are, the page says so once, last."""
    notes = [
        "Food pantry is no longer offered, so it isn't in your response.",
        "“Online” is no longer offered, so it isn't in your response.",
    ]
    if not phone:
        page.route("**/family", without_phone)
    prepare(
        page,
        component_origin,
        assisted=assisted,
        submit=lambda route: route.fulfill(json={"accepted": True, "notes": notes}),
    )
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    wish = (
        "the Family wants to change" if assisted else "you want to change or ask about"
    )
    expect(page.locator(".family-thanks.notice-warning p")).to_have_text(
        [*notes, f"If {wish} any of this, {whom}"]
    )


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_number_in_a_message_starts_a_call_and_keeps_the_answers(
    page, component_origin, axe_source, scheme
):
    """#4388: after a Submit that failed, the number is a link, heard as the
    number, with a target as tall as its line. Calling asks nothing about
    leaving the page and leaves the answers in it. At 320 px and twice the
    text size nothing runs past the side."""
    questions = []

    def asked(dialog):
        """Note a question about leaving, and stay."""
        questions.append(dialog.type)
        dialog.dismiss()

    page.on("dialog", asked)
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": 320, "height": 740})
    prepare(page, component_origin, submit=busy)
    show(page, page.get_by_label("First name (required)")).fill("My edit")
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    message = page.locator("#family-flow-message")
    call = message.get_by_role("link", name="+1 (202) 555-0100", exact=True)
    expect(call).to_have_attribute("href", "tel:+12025550100")
    expect(call).to_have_attribute("translate", "no")
    expect(message).to_contain_text(PHONE)
    assert call.bounding_box()["height"] >= 24
    assert axe_violations(page, axe_source) == []
    address = page.url
    call.click()
    page.wait_for_timeout(500)
    assert questions == [] and page.url == address
    expect(message).to_contain_text(PHONE)
    expect(page.locator("main")).to_contain_text("My edit")
    larger_text(page, "200%")
    expect(call).to_be_visible()
    assert fits(page)
    # Really leaving still asks, a moment later.
    page.clock.fast_forward(2000)
    page.wait_for_timeout(1100)
    page.remove_listener("dialog", asked)
    assert reload_asks(page) == ["beforeunload"]


def from_before(route):
    """The page as it was before the number became a link: without the words that
    the script now takes from it."""
    answer = route.fetch()
    body, changed = re.subn(
        r'<template id="family-whom">.*?</template>| data-unsaved-[a-z-]*="[^"]*"',
        "",
        answer.text(),
    )
    assert changed == 3
    route.fulfill(response=answer, body=body)


def test_an_older_page_with_the_new_script_still_says_whom_to_contact(
    page, component_origin
):
    """#4388: a page sent just before an update may get the script from after
    it. A load that fails still offers Try again."""
    page.route("**/family", from_before)
    prepare(page, component_origin, load=failing)
    expect(page.locator("#family-flow-message")).to_contain_text(
        f"If it keeps happening, {NO_PHONE}"
    )
    expect(page.get_by_role("button", name="Try again")).to_be_visible()


def test_an_older_page_with_the_new_script_still_says_thank_you(page, component_origin):
    """The same after a Submit accepted without its Ministry changes."""
    page.route("**/family", from_before)
    reply = {"accepted": True, "unsaved": "ministry", "told": True}
    prepare(page, component_origin, submit=lambda route: route.fulfill(json=reply))
    review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_focused()
    expect(page.locator(".family-thanks")).to_have_text(
        f"Your changes to ministries were not saved. Please {NO_PHONE}"
    )
