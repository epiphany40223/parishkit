"""An email address in the Family form, in every engine (#4292).

The same list goes through the server's rule in ``../test_family_email_check.py``.
"""

import pytest

from ..family_emails import REFUSED, TAKEN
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
WRONG = "Enter valid email addresses separated by commas."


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
