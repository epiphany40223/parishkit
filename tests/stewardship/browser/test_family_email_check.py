"""An email address in the Family form, in every engine (#4292).

The same list goes through the server's rule in ``../test_family_email_check.py``.
"""

import pytest

from ..family_emails import REFUSED, TAKEN, UNSEEN
from .test_family_response import (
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
WRONG = "Write it like name@example.org. Separate two with a comma."


def test_the_form_takes_what_the_server_takes(page, component_origin):
    """And says what is wrong with the rest as the field is left."""
    prepare(page, component_origin)
    email = show(page, page.locator("#member-3-email"))
    error = page.locator("#member-3-email-inline-error")
    for address in TAKEN:
        email.fill(address)
        email.blur()
        expect(email).to_have_attribute("aria-invalid", "false")
    for address in REFUSED:
        email.fill(address)
        email.blur()
        expect(email).to_have_attribute("aria-invalid", "true")
        expect(error).to_have_text(WRONG)
        # Its example is words only, never a link (#4481).
        expect(error.locator("a")).to_have_count(0)


def test_an_address_is_checked_and_sent_without_what_nobody_sees(
    page, component_origin
):
    """A copied zero-width space or direction mark stops nobody and is not sent;
    alone, it is a blank, which an email address may be and a name may not."""
    sent = []

    def submit(route):
        sent.append(route.request.post_data_json)
        route.fulfill(json={"accepted": True})

    prepare(page, component_origin, submit=submit)
    email = show(page, page.locator("#member-3-email"))
    for address in (*UNSEEN, "\u200b"):
        email.fill(address)
        email.blur()
        expect(email).to_have_attribute("aria-invalid", "false")
    name = page.get_by_label("First name (required)")
    typed = name.input_value()
    name.fill("\u200b")
    name.blur()
    expect(name).to_have_attribute("aria-invalid", "true")
    name.fill(typed)
    email.fill(UNSEEN[0])
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    [body] = sent
    assert body["answers"]["members"]["3"]["email"] == "bob@example.org"


@pytest.mark.parametrize(
    ("own", "typed", "expected"),
    [
        ("mary\u2010ann@example.org", "mary-ann@example.org", "mary-ann@example.org"),
        ("bob@example.org\u200b", "bob@example.org", "bob@example.org"),
        ("bob@example.org\u200b", None, "bob@example.org\u200b"),
    ],
    ids=["look-alike dash retyped", "unseen character retyped", "untouched"],
)
def test_only_an_untouched_address_is_sent_as_it_came(
    page, component_origin, own, typed, expected
):
    """Retyped so that it looks the same, ParishSoft's address is put right."""
    sent = []

    def submit(route):
        sent.append(route.request.post_data_json)
        route.fulfill(json={"accepted": True})

    form = form_payload()
    member_field(form, "email")["value"] = own
    prepare(page, component_origin, form=form, submit=submit)
    if typed:
        show(page, page.locator("#member-3-email")).fill(typed)
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    expect(page.get_by_role("heading", name="Thank you!", exact=True)).to_be_visible()
    [body] = sent
    assert body["answers"]["members"]["3"]["email"] == expected


def test_an_address_the_form_came_with_stops_nobody_at_next(page, component_origin):
    """Left alone, ParishSoft's own address without an ending passes, as before.
    Submit refuses it, and the page then says that nothing was sent."""
    form = form_payload()
    member_field(form, "email")["value"] = "bob@gmail"
    fields = {"members.3.email": "Enter valid email addresses."}
    prepare(
        page,
        component_origin,
        form=form,
        submit=lambda route: route.fulfill(
            status=422, json={"error": "validation", "fields": fields}
        ),
    )
    assert review(page)
    page.get_by_role("button", name="Submit to Sample Parish").click()
    message = page.locator("#family-flow-message")
    expect(message).to_contain_text(
        "Your response was not sent yet. Please correct what is listed here, "
        "then submit again."
    )
    expect(message).to_have_class("notice notice-warning")
    expect(message).to_be_focused()
    message.get_by_role("link").click()
    email = page.locator("#member-3-email")
    expect(email).to_be_focused()
    # Changed, it is checked as any other.
    email.fill("bob@gmai")
    email.blur()
    expect(page.locator("#member-3-email-inline-error")).to_have_text(WRONG)
