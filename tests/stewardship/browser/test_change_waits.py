"""Why a confirmed change is not applied yet, on Change status and in a dialog.

An email that the change affects is still being sent, or is Not sure it
arrived (#4055). Change status is served at its real address
(``live_status_components``), and its own reads are answered with the change
held and then applied; the dialog is New user's, whose change stays pending.
A second change can't follow one that waits: its review says so first (#4103).
"""

import re

import pytest

from .live_status_components import (
    CHANGE,
    CHANGE_EARLIER,
    CHANGE_OVERTAKEN,
    CHANGE_SENDING,
    CHANGE_UNSURE,
    CHANGE_UNSURE_SEVERAL,
)
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_dialog_refusal_levels import ERROR_LINE, SAID, WAITING, check_line
from .test_in_place import MARK, MARKED
from .test_live_status_in_place import answer_reads
from .test_refusal_levels_in_place import WARNING
from .test_review_dialog import fill_new, review
from .user_components import NEW_BEHIND, NEW_PENDING, PENDING
from .waits import focused, recorded, same_place, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

SENDING = (
    "Emails this change affects are still being sent. The change is applied once "
    "none is. To apply it before the rest go out, pause mail."
)
UNSURE = (
    "An email this change affects is marked Not sure it arrived. Settle that "
    "email, and the change is applied by itself soon after."
)


@pytest.mark.parametrize("width", [320, 1366])
def test_the_reason_comes_and_goes_without_moving_the_page(
    page, component_origin, width
):
    """The page's own reads bring each reason in the same live region, and take
    it away once the change is applied. What follows it stays where it was, and
    a reader on the link to the email keeps their place."""
    page.set_viewport_size({"width": width, "height": 900})
    reads = answer_reads(
        page,
        component_origin,
        CHANGE,
        CHANGE_SENDING,
        CHANGE_UNSURE,
        CHANGE_UNSURE,
        "/live-change-applied",
    )
    page.goto(component_origin + CHANGE)
    styled(page)
    page.evaluate(MARK)
    region = page.locator("[data-live-status='configuration']")
    assert region.get_attribute("role") == "status"
    request = region.get_by_text("Request:")
    before = request.bounding_box()["y"]
    visible(region.get_by_text("Applying your change…"))
    visible(region.get_by_text(SENDING))
    visible(region.get_by_text("Waiting to apply…"))
    assert same_place(request.bounding_box()["y"], before)
    visible(region.get_by_text(UNSURE))
    link = region.get_by_role("link", name="Open the email")
    link.focus()
    assert same_place(request.bounding_box()["y"], before)
    with page.expect_response(lambda answer: answer.url.endswith(CHANGE)):
        pass
    focused(link)
    visible(page.get_by_role("heading", name="Applied: your change is saved"))
    assert region.get_by_text(UNSURE).count() == 0
    assert page.evaluate(MARKED) == "kept"
    assert len(reads) == 4


# Each swap of the region's contents: whether it is read out, and its heading.
SWAPS = """() => {
  window.swaps = [];
  const region = document.querySelector("[data-live-status='configuration']");
  new MutationObserver(() => {
    window.swaps.push(region.getAttribute("aria-live") + ": "
      + region.querySelector("strong, h2").textContent.trim());
  }).observe(region, {childList: true});
}"""


def test_a_reason_that_comes_back_is_read_out_once(page, component_origin):
    """Between two emails of a send nothing holds the change for a moment: the
    page shows it, but only words it hasn't said yet are read out."""
    reads = answer_reads(
        page,
        component_origin,
        CHANGE,
        CHANGE_SENDING,
        CHANGE,
        CHANGE_SENDING,
        "/live-change-applied",
    )
    page.goto(component_origin + CHANGE)
    page.evaluate(SWAPS)
    region = page.locator("[data-live-status='configuration']")
    # The polls back off, so each is waited for before the last words.
    recorded(page, reads, 4, timeout=30000)
    visible(region.get_by_role("heading", name="Applied: your change is saved"))
    assert page.evaluate("window.swaps") == [
        "polite: Waiting to apply…",
        "off: Applying your change…",
        "off: Waiting to apply…",
        "polite: Applied: your change is saved",
    ]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize(
    ("address", "links"),
    [
        (CHANGE_SENDING, ["pause mail"]),
        (CHANGE_EARLIER, ["An earlier change", "Open the email"]),
        (CHANGE_OVERTAKEN, ["An earlier change"]),
        (CHANGE_UNSURE, ["Open the email"]),
        (CHANGE_UNSURE_SEVERAL, ["Open these emails"]),
    ],
)
def test_the_waiting_change_is_accessible(
    page, component_origin, axe_source, address, links, width, scheme
):
    """Each reason, light and dark: its link, nothing passes the window, and no
    axe violation."""
    open_page(page, component_origin, address, width=width, scheme=scheme)
    styled(page)
    region = page.locator("[data-live-status='configuration']")
    assert region.get_by_role("link").all_text_contents() == links
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(
    ("held", "words"), [(CHANGE_SENDING, SENDING), (CHANGE_UNSURE, UNSURE)]
)
def test_the_dialog_that_stops_waiting_gives_the_reason(
    page, component_origin, axe_source, held, words, scheme
):
    """After half a minute the dialog says that the change is saved but not
    applied yet, and why, once; its link leads to Change status."""
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.set_viewport_size({"width": 1366, "height": 900})
    page.clock.install()
    fill_new(page, component_origin, NEW_PENDING)
    styled(page)
    accept = review(page).get_by_role("button", name="Apply")
    answer_reads(page, component_origin, PENDING, held)
    with page.expect_response(lambda answer: answer.url.endswith(PENDING)):
        accept.click()
    line = page.locator(ERROR_LINE)
    for _ in range(40):
        page.clock.fast_forward(2000)
        if line.is_visible():
            break
    check_line(page, WARNING, f"{WAITING} {words}")
    assert page.locator(SAID).text_content() == f"{WAITING} {words}"
    visible(line.get_by_role("link", name="See the change's status"))
    assert axe_violations(page, axe_source) == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_the_review_says_first_that_an_earlier_change_waits(
    page, component_origin, axe_source, width, scheme
):
    """The notice comes before the review and is heard with it; its time is the
    reader's own, its links open a new tab, and Cancel keeps what was typed."""
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": 720})
    fill_new(page, component_origin, NEW_BEHIND)
    styled(page)
    dialog = review(page)
    notice = dialog.locator("[data-review-earlier]")
    visible(notice.get_by_text("If you apply this one now, it fails once"))
    assert "2026-12-28T" not in notice.inner_text()
    assert "2026" in notice.locator("time").inner_text()
    above = dialog.locator("[data-review-body] > *").first
    assert above.get_attribute("id") == "review-earlier-change"
    assert dialog.get_attribute("aria-describedby") == (
        "review-earlier-change user-review-summary"
    )
    links = notice.get_by_role("link")
    assert links.all_text_contents() == [
        "An earlier change (new tab)",
        "Open the email (new tab)",
    ]
    for link in links.all():
        assert link.get_attribute("target") == "_blank"
    visible(dialog.get_by_role("button", name="Apply"))
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert axe_violations(page, axe_source) == []
    dialog.get_by_role("button", name="Cancel").click()
    assert page.get_by_label("Email", exact=True).input_value() == "new@example.org"
    assert page.get_by_label("Name", exact=True).input_value() == "Smith, Ann"


def test_the_dialog_says_that_the_earlier_change_was_applied(page, component_origin):
    """A change that fails while its dialog is open names the one applied first,
    with the time in the reader's own form."""
    page.set_viewport_size({"width": 1366, "height": 900})
    page.clock.install()
    fill_new(page, component_origin, NEW_PENDING)
    accept = review(page).get_by_role("button", name="Apply")
    answer_reads(page, component_origin, PENDING, CHANGE_OVERTAKEN)
    with page.expect_response(lambda answer: answer.url.endswith(PENDING)):
        accept.click()
    line = page.locator(ERROR_LINE)
    for _ in range(10):
        page.clock.fast_forward(2000)
        if line.is_visible():
            break
    visible(line.get_by_text("was applied first, so this one was not applied"))
    assert not re.search(r"\d{4}-\d{2}-\d{2}T", line.inner_text())
