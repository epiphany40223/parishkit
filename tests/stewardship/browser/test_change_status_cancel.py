"""Change status's Cancel this change, confirmed and answered in place (#2808).

A stuck live end-date change's Change status (``live_status_components``)
offers Cancel this change in its live region. The button opens the shared
confirmation dialog, which waits for the required reason and posts the
page's own form; a route answers the post with the page once the
cancellation is recorded, as the view's redirect leads there, and answers
the region's later polls the same way. A mark outside every region shows
the page never reloaded.
"""

import pytest

from .live_status_components import (
    CANCEL_REASON,
    CANCELLING,
    CHANGE_CANCEL,
    CHANGE_CANCELLED,
    CHANGE_STUCK,
    CHANGE_STUCK_APPLIED,
    CHANGE_STUCK_LATER,
)
from .test_bulk_bar import assert_accessible
from .test_in_place import MARK, MARKED
from .waits import available, focused, has_text, hidden, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)


def answered(page, origin, *, after=CHANGE_CANCELLED, refusal=None):
    """Route the cancellation and the page's own reads; the posted bodies.

    The post is answered with ``after`` (or, given ``refusal``, a 409 JSON
    refusal with that message); once it is answered, the region's polls of
    the page read ``after`` too, as the server would draw it then.
    """
    sent = []

    def cancel(route):
        """Keep the body; answer as the view does."""
        sent.append(route.request.post_data)
        if refusal is not None:
            route.fulfill(
                status=409,
                content_type="application/json",
                body=(
                    '{"errors": [{"code": "stale_version", "field_id": null, '
                    '"message": "x"}], "refusal": {"message": "' + refusal + '", '
                    '"fix": null, "link": null}}'
                ),
            )
            return
        route.fulfill(response=route.fetch(url=origin + after, method="GET"))

    def read(route):
        """The page's own load goes through; later polls read ``after``."""
        if route.request.resource_type == "document" or not sent or refusal:
            route.continue_()
            return
        route.fulfill(response=route.fetch(url=origin + after, method="GET"))

    # The form's address carries its region's fragment, so match by part.
    page.route(lambda url: CHANGE_CANCEL in url, cancel)
    page.route(lambda url: CHANGE_STUCK in url and CHANGE_CANCEL not in url, read)
    return sent


def opened(page):
    """Open the dialog from the region's button; the dialog."""
    page.locator("#change-status").get_by_role(
        "button", name="Cancel this change"
    ).click()
    dialog = page.locator("#change-cancel-dialog")
    visible(dialog)
    return dialog


@pytest.mark.parametrize("width", [320, 1280])
def test_the_dialog_waits_for_a_reason_and_cancels_in_place(
    page, component_origin, axe_source, width
):
    """The dialog names the change, waits for the required reason (saying
    so), and then posts the change's id and reason; the status region is
    redrawn in place from the answer, saying the cancellation is recorded
    with its reason, focus on that line, with no reload and no Cancel."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + CHANGE_STUCK)
    page.evaluate(MARK)
    sent = answered(page, component_origin)
    dialog = opened(page)
    has_text(dialog.locator("h2"), "Cancel this end-date change?")
    accept = dialog.get_by_role("button", name="Cancel the change")
    assert accept.is_disabled()
    has_text(dialog.locator("[data-complete-hint]"), "Say why the change is cancelled.")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert_accessible(page, axe_source)
    dialog.get_by_label("Reason (required)").fill(CANCEL_REASON)
    available(accept)
    accept.click()
    hidden(dialog)
    done = page.locator("#change-cancel-done")
    has_text(
        done,
        f"Cancellation recorded, with the reason “{CANCEL_REASON}”. The previous "
        "settings are being restored; this page then says Not applied.",
    )
    focused(done)
    hidden(page.locator("#change-status").get_by_role("button"))
    [body] = sent
    assert f"request={CANCELLING}" in body
    assert "reason=The+parish+decided+to+keep+the+date." in body
    assert page.evaluate(MARKED) == "kept"


def test_keep_the_change_closes_and_posts_nothing(page, component_origin):
    """Keep the change closes the dialog, changing nothing; focus returns
    to Cancel this change, and an earlier reason is gone when it reopens."""
    page.goto(component_origin + CHANGE_STUCK)
    sent = answered(page, component_origin)
    dialog = opened(page)
    dialog.get_by_label("Reason (required)").fill("Not yet")
    dialog.get_by_role("button", name="Keep the change").click()
    hidden(dialog)
    focused(page.get_by_role("button", name="Cancel this change"))
    assert sent == []
    dialog = opened(page)
    assert dialog.get_by_label("Reason (required)").input_value() == ""


def test_a_refusal_is_said_in_the_dialog(page, component_origin):
    """A refusal (here, the change applied meanwhile) is said in the
    dialog's own words under its buttons; the region is left as it was."""
    page.goto(component_origin + CHANGE_STUCK)
    page.evaluate(MARK)
    message = "This change can no longer be cancelled."
    sent = answered(page, component_origin, refusal=message)
    dialog = opened(page)
    dialog.get_by_label("Reason (required)").fill(CANCEL_REASON)
    dialog.get_by_role("button", name="Cancel the change").click()
    has_text(dialog.locator("[data-confirm-error]"), message)
    assert len(sent) == 1
    visible(page.locator("#change-status").get_by_role("button"))
    assert page.evaluate(MARKED) == "kept"


def test_a_settled_change_takes_cancel_away(page, component_origin):
    """When a poll finds the change settled, the region's Cancel goes with
    the running status, in place."""
    page.goto(component_origin + CHANGE_STUCK)
    page.evaluate(MARK)

    def settled(route):
        """The page's own load goes through; its polls read it applied."""
        if route.request.resource_type == "document":
            route.continue_()
            return
        route.fulfill(
            response=route.fetch(
                url=component_origin + CHANGE_STUCK_APPLIED, method="GET"
            )
        )

    page.route(lambda url: url.endswith(CHANGE_STUCK), settled)
    has_text(page.locator("#change-status h2"), "Applied: your change is saved")
    hidden(page.locator("#change-status").get_by_role("button"))
    assert page.evaluate(MARKED) == "kept"


def test_a_cancel_a_poll_brings_opens_its_dialog(page, component_origin):
    """A page opened while the change was staged has no form; the poll that
    brings Cancel this change copies the form and dialog in from the
    region, so the button opens its dialog and the cancellation posts."""
    page.goto(component_origin + CHANGE_STUCK_LATER)
    page.evaluate(MARK)
    assert page.locator("#change-cancel-dialog").count() == 0
    sent = []

    def read(route):
        """The page's own load goes through; its polls read it stuck."""
        if route.request.resource_type == "document":
            route.continue_()
            return
        route.fulfill(
            response=route.fetch(url=component_origin + CHANGE_STUCK, method="GET")
        )

    def cancel(route):
        """Keep the body; answer with the page once the cancellation is
        recorded."""
        sent.append(route.request.post_data)
        route.fulfill(
            response=route.fetch(url=component_origin + CHANGE_CANCELLED, method="GET")
        )

    page.route(lambda url: url.endswith(CHANGE_STUCK_LATER), read)
    page.route(lambda url: CHANGE_CANCEL in url, cancel)
    dialog = opened(page)
    dialog.get_by_label("Reason (required)").fill(CANCEL_REASON)
    dialog.get_by_role("button", name="Cancel the change").click()
    hidden(dialog)
    visible(page.locator("#change-cancel-done"))
    assert len(sent) == 1 and f"request={CANCELLING}" in sent[0]
    assert page.evaluate(MARKED) == "kept"
