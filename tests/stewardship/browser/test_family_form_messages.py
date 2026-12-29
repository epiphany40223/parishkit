"""What the Family form says when something doesn't work (#4292).

Each message names its real cause or none, says what to do next, and gives the
parish office's number, or, in a session Open form started, an Administrator.
"""

import pytest

from .test_family_response import expect, prepare, review
from .test_family_status_screens import failing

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


def without_phone(route):
    """The page as the server draws it for a parish with no phone."""
    answer = route.fetch()
    body, number = answer.text(), 'data-parish-phone="+1 (202) 555-0100"'
    assert number in body
    route.fulfill(response=answer, body=body.replace(number, ""))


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
