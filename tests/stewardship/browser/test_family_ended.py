"""Families following an emailed link after close see the campaign-ended page."""

import pytest

from .test_family_maintenance import AXE
from .test_family_response import expect

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


@pytest.mark.parametrize("width", [320, 1280])
def test_the_ended_page_is_friendly_and_accessible(
    page, component_origin, axe_source, width
):
    """#1793: the heading and parish content, no denial text or Check again.

    With parish content the notice is left out, so the page says only once
    that the campaign is over (#3089).
    """
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + "/family-ended")
    expect(
        page.get_by_role("heading", name="Sorry, the campaign is over")
    ).to_be_visible()
    expect(page.get_by_text("2055 Stewardship Renewal has ended.")).to_have_count(0)
    expect(page.get_by_text("Thank you for taking part.")).to_be_visible()
    expect(page.get_by_role("link", name="Check again")).to_have_count(0)
    expect(page.get_by_text("cannot be found or used")).to_have_count(0)
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
