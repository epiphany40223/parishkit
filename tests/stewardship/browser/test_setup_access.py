"""The setup wizard's access step lists users by address only (#993)."""

import pytest

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def test_access_step_offers_three_address_lists_and_no_domain(page, component_origin):
    """Administrators, Staff and Ministry leaders by address; no hosted domain.

    Sign-in is by address only (#952), so each listed address becomes one
    user and the page never offers to let in a whole domain.
    """
    page.goto(component_origin + "/setup-access")
    fields = page.locator("form textarea").evaluate_all(
        "fields => fields.map(field => field.name)"
    )
    assert sorted(fields) == [
        "admin_addresses",
        "ministry_addresses",
        "staff_addresses",
    ]
    # What the step does is the setup help topic's Administrative access
    # section now (#3196; test_admin_help_topics checks it says so); the
    # page draws no About panel and offers no domain.
    assert page.locator("details[data-about-page]").count() == 0
    text = page.locator("main").text_content()
    assert "Domains may grant" not in text
