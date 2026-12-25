"""Send to the Testing recipient in the directory and on the Timeline (#3235).

The control opens the shared review dialog, whose Send answers in place: the
page is never loaded again, nothing moves, and the result shows on the
reserved line under the button (UI-R-010, UI-R-011). A route answers the
dialog's two POSTs with what the view draws.
"""

import re
from urllib.parse import parse_qs, urlsplit

import pytest
from django.urls import reverse

from parishkit.stewardship.accounts.admin_editing import error_response
from parishkit.stewardship.web.refusals import UserFacingStale

from .directory_components import (
    LINK_EMAIL,
    LINK_FULL,
    LINK_REASON,
    LINK_REVIEW,
    LINK_ROWS,
    LINK_SENT,
)
from .test_components import axe_violations
from .test_in_place import MARK, MARKED
from .timeline_components import LINK_EMAIL as TIMELINE
from .waits import closes, focused, has_count, has_text, hidden, same_place, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
NAME = "Send to the Testing recipient"
SEND = "Send 1 test email"


def answer(page, origin, review=LINK_REVIEW):
    """Answer the action's POSTs as the view does; return each one's fields."""
    posts = []

    def reply(route):
        """The review for a preview, the sent line for a confirm."""
        fields = parse_qs(route.request.post_data or "", keep_blank_values=True)
        posts.append(fields)
        fixture = review if fields["action"] == ["preview"] else LINK_SENT
        route.fulfill(response=route.fetch(url=origin + fixture, method="GET"))

    page.route(
        lambda url: urlsplit(url).path == reverse("admin:family_link_email"), reply
    )
    return posts


def opened(page, origin, number):
    """The directory with one row's Contact details open; its details."""
    page.set_viewport_size({"width": 1280, "height": 720})
    page.goto(origin + LINK_EMAIL)
    page.evaluate(MARK)
    row = page.get_by_role("row").filter(has_text=f"Example {number}, Anna")
    row.locator("summary").click()
    return row


def box(locator):
    """Where ``locator`` is in the window."""
    return locator.bounding_box()


def centred(button):
    """Scroll ``button`` to the window's middle; where it is in the window.

    At the window's bottom edge, focus on the result under the button would
    rightly scroll that line into view. From the middle nothing may move:
    neither a scroll nor a layout shift.
    """
    button.evaluate("node => node.scrollIntoView({block: 'center'})")
    return box(button)


def test_a_directory_row_sends_once_in_place(page, component_origin, axe_source):
    """From row 7: the dialog names the address; a double click sends once."""
    posts = answer(page, component_origin)
    row = opened(page, component_origin, 7)
    button = row.get_by_role("button", name=f"{NAME} for Example 7, Anna", exact=True)
    before = centred(button)
    line = row.locator(".review-outcome")
    room = box(line)
    button.click()
    dialog = page.locator("#family-link-email-dialog")
    visible(dialog)
    focused(dialog.locator("[data-review-title]"))
    has_text(dialog, re.compile("tests@example.org"))
    has_text(dialog, re.compile("Nothing goes to the Family."))
    assert axe_violations(page, axe_source) == []
    accept = dialog.get_by_role("button", name=SEND, exact=True)
    closes(dialog, lambda: accept.dblclick())
    has_text(line, re.compile("Test email requested at "))
    focused(line)
    # The words fit the room kept for them, so nothing widened or moved.
    assert same_place(box(line), room)
    assert [fields["action"] for fields in posts] == [["preview"], ["confirm"]]
    assert posts[0]["family"] == ["00000000-0000-0000-0000-00000000038b"]
    assert posts[1]["preview"] == ["signed-review"]
    # The same page, at the same place, its row still open.
    assert page.evaluate(MARKED) == "kept"
    assert page.url == component_origin + LINK_EMAIL
    assert same_place(box(button), before)
    assert axe_violations(page, axe_source) == []


def test_cancel_sends_nothing_and_returns_to_the_button(page, component_origin):
    """Cancel closes the dialog; focus is on the row's button again."""
    posts = answer(page, component_origin)
    row = opened(page, component_origin, 2)
    button = row.get_by_role("button", name=NAME)
    button.click()
    dialog = page.locator("#family-link-email-dialog")
    visible(dialog)
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    hidden(dialog)
    focused(button)
    assert [fields["action"] for fields in posts] == [["preview"]]


def redrawn_behind(page, origin, table):
    """Choose row 7's button, then Apply filters while its review is
    prepared: the dialog opens over a table drawn again from ``table``."""
    row = opened(page, origin, 7)
    held = []

    def reply(route):
        """Keep the review back; answer the confirm at once."""
        if "action=preview" in (route.request.post_data or ""):
            held.append(route)
        else:
            route.fulfill(response=route.fetch(url=origin + LINK_SENT, method="GET"))

    page.route(
        lambda url: urlsplit(url).path == reverse("admin:family_link_email"), reply
    )
    page.route(
        lambda url: urlsplit(url).path == reverse("admin:family_directory"),
        lambda route: route.fulfill(
            response=route.fetch(url=origin + table, method="GET")
        ),
    )
    page.evaluate("document.querySelector('.directory-table').dataset.old = 'yes'")
    row.get_by_role("button", name=NAME).click()
    page.get_by_role("button", name="Apply filters").click()
    has_count(page.locator(".directory-table[data-old]"), 0)
    [review] = held
    review.fulfill(response=review.fetch(url=origin + LINK_REVIEW, method="GET"))
    dialog = page.locator("#family-link-email-dialog")
    visible(dialog)
    return dialog


# The new table has the row, its Contact details closed again, or not at all.
@pytest.mark.parametrize("table", [LINK_EMAIL, "/family-directory"])
def test_a_table_redrawn_behind_the_dialog_loses_nothing(page, component_origin, table):
    """Cancel puts focus on the table; Send's result shows above it."""
    dialog = redrawn_behind(page, component_origin, table)
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    hidden(dialog)
    focused(page.locator("#directory-results"))
    page.unroute_all()
    dialog = redrawn_behind(page, component_origin, table)
    region = page.locator("[data-table-region]")
    accept = dialog.get_by_role("button", name=SEND, exact=True)
    closes(dialog, lambda: accept.click())
    line = page.locator("#directory-outcome")
    has_text(line, re.compile("Test email requested at "))
    visible(line)
    focused(line)
    # The line kept its room, so the table did not move under it.
    assert line.bounding_box()["height"] > 0
    assert box(line)["y"] + box(line)["height"] <= box(region)["y"] + 1
    assert page.evaluate(MARKED) == "kept"


def test_a_refused_send_says_so_in_the_dialog(page, component_origin):
    """Out of date: why, what to do next, and no way to send it again."""
    refused = error_response(
        UserFacingStale("Out of date, nothing was sent.", fix="Choose it again.")
    )
    answer(page, component_origin)
    row = opened(page, component_origin, 5)
    button = row.get_by_role("button", name=NAME)
    button.click()
    dialog = page.locator("#family-link-email-dialog")
    visible(dialog)
    page.route(
        lambda url: urlsplit(url).path == reverse("admin:family_link_email"),
        lambda route: route.fulfill(
            status=409, content_type="application/json", body=refused.content.decode()
        ),
    )
    dialog.get_by_role("button", name=SEND, exact=True).click()
    error = dialog.locator("[data-confirm-error]")
    has_text(error, re.compile("Out of date, nothing was sent. Choose it again."))
    assert dialog.get_by_role("button", name=SEND, exact=True).is_disabled()
    dialog.get_by_role("button", name="Cancel", exact=True).click()
    hidden(dialog)
    focused(button)
    has_text(row.locator(".review-outcome"), "")


def test_at_the_allowance_send_is_greyed_with_the_reason(page, component_origin):
    """The dialog opens, its Send unavailable and described by why."""
    posts = answer(page, component_origin, LINK_FULL)
    opened(page, component_origin, 3).get_by_role("button", name=NAME).click()
    dialog = page.locator("#family-link-email-dialog")
    visible(dialog)
    accept = dialog.get_by_role("button", name=SEND, exact=True)
    assert accept.get_attribute("aria-disabled") == "true"
    has_text(dialog.locator("[data-confirm-status]"), re.compile("Ten Family tests"))
    accept.click(force=True)
    assert len(posts) == 1


def test_a_family_that_cannot_be_sent_says_why(page, component_origin):
    """The greyed button takes focus, described by its reason, and posts nothing."""
    posts = answer(page, component_origin)
    row = opened(page, component_origin, LINK_ROWS)
    button = row.get_by_role("button", name=NAME)
    button.focus()
    focused(button)
    reason = page.locator("#" + button.get_attribute("aria-describedby"))
    has_text(reason, LINK_REASON)
    button.click(force=True)
    assert posts == []


@pytest.mark.parametrize("width", [320, 1280])
def test_the_timeline_sends_in_place(page, component_origin, axe_source, width):
    """The Summary's button acts the same way, and the page never widens."""
    posts = answer(page, component_origin)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + TIMELINE)
    page.evaluate(MARK)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    button = page.get_by_role("button", name=NAME)
    before = centred(button)
    line = page.locator("#timeline-summary .review-outcome")
    room = box(line)
    button.click()
    dialog = page.locator("#family-link-email-dialog")
    visible(dialog)
    accept = dialog.get_by_role("button", name=SEND, exact=True)
    closes(dialog, lambda: accept.click())
    has_text(line, re.compile("Test email requested at "))
    assert same_place(box(line), room)
    assert len(posts) == 2 and page.evaluate(MARKED) == "kept"
    assert same_place(box(button), before)
    assert axe_violations(page, axe_source) == []
