"""Admin empty tables and lists say why they are empty and what to do (#227).

The text guard (tests/stewardship/test_admin_empty_states.py) checks every
empty message in the templates; this checks the converted pages in a real
browser: the message is drawn where the rows would be, with the page's help
still closed, no script error, and nothing moving once the page has loaded.
"""

import pytest

from .waits import visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

HISTORY_SAVE = "Each follow-up you save, with Save follow-up or Save and next"
# Fixture page, and the start of each message its empty tables or lists show.
EMPTY_PAGES = {
    "/census-changes-none": (
        "Nothing to review yet. Items are listed here as Families' answers",
    ),
    "/census-changes-none-stage": (
        "Nothing is at this stage. Choose another Stage above to see more.",
    ),
    "/census-changes-none-open": (
        "Nothing is at these stages. Choose another Stage above to see more.",
    ),
    "/delivery-no-evidence": ("No Admin evidence yet. Each note or decision",),
    "/go-live-families-none": (
        "No Families have Testing responses left to delete, so cleanup has",
    ),
    "/information-item-new": (
        "No Staff decisions yet. Each decision made on the Additional",
    ),
    "/information-item-past-end": (
        "No Staff decisions on this page of the history. Use Newer history",
    ),
    "/information-none": ("Nothing to review yet. Items are listed here as",),
    "/information-none-stage": ("Nothing is at this stage. Choose another Stage",),
    "/followup-item-new": ("No follow-up edits yet. " + HISTORY_SAVE,),
    "/followup-item-past-end": (
        "No follow-up edits on this page of the history. Use Newer history",
    ),
    "/limitations-report-none": ("Nothing to review yet. Items are listed here as",),
    "/limitations-report-none-searched": (
        "Nothing is at this stage. Choose another Stage",
    ),
    "/source-form-none": ("Every campaign Family can open the form,",),
}
# Pages whose About this page panel was retired for the Help control (#3196):
# the Help control is checked in test_page_help.py, so there is no panel to count.
# Batch 1's Follow-up request pages, then batch 2's review lists and
# Information request pages.
# Then the mail pages, an email's page among them.
NO_PANEL = {
    "/followup-item-new",
    "/followup-item-past-end",
    "/delivery-no-evidence",
    "/go-live-families-none",
    "/source-form-none",
} | {
    path
    for path in EMPTY_PAGES
    if path.startswith(("/census-changes-", "/information-", "/limitations-report-"))
}


@pytest.mark.parametrize("path", sorted(EMPTY_PAGES))
def test_empty_state_says_why_and_stays_put(page, component_origin, path):
    """Each empty message shows with help closed, no page error and no shift."""
    from playwright.sync_api import expect

    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.goto(component_origin + path)
    page.evaluate("document.fonts.ready.then(() => true)")
    panel = page.locator("details[data-about-page]")
    if path in NO_PANEL:
        expect(panel).to_have_count(0)
    else:
        expect(panel).to_have_count(1)
        expect(panel).not_to_have_attribute("open", "")
    messages = [page.locator("main").get_by_text(text) for text in EMPTY_PAGES[path]]
    for message in messages:
        expect(message).to_have_count(1)
        visible(message)
    before = [message.bounding_box() for message in messages]
    # Anything the page's scripts draw after load (times, counts, in-place
    # regions) must not move a message under the reader (no layout shift).
    page.wait_for_timeout(500)
    assert [message.bounding_box() for message in messages] == before
    assert not failures, failures
