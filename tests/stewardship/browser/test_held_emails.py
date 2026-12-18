"""The Held emails page in a real browser (#757): in place, accessible.

Every step posts to the page itself and is swapped into its region without a
reload; refusals and outcomes are drawn after the table, so nothing moves
under the pointer (a refusal's focus is test_refusal_focus.py's). Each POST
is answered from a rendered sample state, routed by its action, as the view
would answer it.
"""

import pytest

from .held_emails_components import (
    BLOCKED,
    CHANGED,
    NONE,
    NONE_REFUSED,
    PAGE,
    PREVIEW,
    PREVIEW_SECOND,
    SETTLED,
    SIGNED_OUT,
)
from .keyboard import tab_to_next
from .test_campaign_stepper import CHANGED_SPOKEN, SNAPSHOT_SPOKEN
from .test_restore_review import (
    AXE,
    THE_FOOT,
    _not_reloaded,
    _routed,
    _scroll_and_hold,
    _top,
    expect,
)
from .waits import painted

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
REGION = "#held-emails"
# The page's own live region (ui-v1.js announce).
SAID = "main > div.visually-hidden[role=status]"


def _route(page, component_origin, answers, start=None):
    """Answer this page's own POSTs by their action (see _routed)."""
    _routed(page, component_origin, answers, start, address=PAGE)


@pytest.mark.parametrize("width", [320, 1280])
def test_held_email_pages_are_accessible_at_phone_and_desktop_widths(
    page, component_origin, axe_source, width
):
    """Each state passes axe and fits a phone without sideways scrolling."""
    page.set_viewport_size({"width": width, "height": 900})
    for path in (
        PAGE,
        PREVIEW,
        PREVIEW_SECOND,
        SETTLED,
        SIGNED_OUT,
        BLOCKED,
        NONE,
        NONE_REFUSED,
    ):
        page.goto(component_origin + path)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.evaluate(axe_source)
        assert page.evaluate(AXE) == [], path
        expect(page.get_by_role("heading", name="Held emails", level=1)).to_be_visible()
        # No About this page panel: the held-emails topic is the page's help
        # (#3196), behind its Help control (test_page_help.py).
        expect(page.locator("details.about-page")).to_have_count(0)


@pytest.mark.parametrize("width", [320, 1280])
def test_preview_and_settle_in_place(page, component_origin, width):
    """Preview, the note-gated confirm and the outcome never reload the page.

    At phone width too, the blocked-reminders line (up to three lines there,
    empty once settled) keeps its space, so the row's buttons never move.
    """
    page.set_viewport_size({"width": width, "height": 900})
    _route(
        page,
        component_origin,
        {"group-preview": (200, PREVIEW), "group-confirm": (200, SETTLED)},
    )
    page.goto(component_origin + PAGE)
    kept = _not_reloaded(page)
    region = page.locator(REGION)
    summary = region.locator("[data-held-summary]")
    expect(summary).to_contain_text("10 Families get no reminders until their held")
    # The line fits the lines it reserves, even on a phone.
    assert summary.evaluate(
        "e => e.scrollHeight <= Math.ceil(parseFloat(getComputedStyle(e).minHeight))"
    )
    assume = region.get_by_role(
        "button", name="Assume these were sent", exact=True
    ).first
    before = _top(assume)
    assume.click()
    confirm = region.get_by_role("button", name="Confirm: assume sent")
    expect(confirm).to_be_visible()
    expect(
        region.get_by_role("heading", name="Assume 10 emails were sent")
    ).to_be_visible()
    # The row keeps its buttons while the preview is open, in place.
    assert _top(assume) == pytest.approx(before, abs=1)
    expect(confirm).to_be_disabled()
    region.get_by_label("Why (kept in the System logs)").fill("In the sent log.")
    expect(confirm).to_be_enabled()
    confirm.click()
    expect(region.get_by_text("12 held emails settled.")).to_be_visible()
    # The send stays listed, decided; its buttons stay where they were.
    expect(region.get_by_text("Every email of this send is decided.")).to_be_visible()
    assert _top(assume) == pytest.approx(before, abs=1)
    assert kept()
    assert page.evaluate(
        "document.getElementById('held-emails').contains(document.activeElement)"
    )


@pytest.mark.parametrize("width", [320, 1280])
def test_a_rows_two_buttons_keep_their_size_and_gap(page, component_origin, width):
    """The Actions cell's stacked buttons never touch and keep the 44px
    target, although the whole-words data-table shrinks its buttons (#2342)."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PAGE)
    row = page.locator(f"{REGION} tr[data-restore-group]").first
    assume = row.get_by_role("button", name="Assume these were sent", exact=True)
    resend = row.get_by_role("button", name="Send these again", exact=True)
    first, second = assume.bounding_box(), resend.bounding_box()
    assert first["height"] >= 44 - 0.5
    assert second["height"] >= 44 - 0.5
    # Stacked, with at least a .5rem (8px) gap between them.
    assert second["y"] - (first["y"] + first["height"]) >= 8 - 0.5


def _open(page, component_origin, size, preview, send):
    """Open ``preview`` with the ``send``-th send's button on the routed page.

    ``size`` is the window's (width, height). Returns the region and that
    send's "Assume these were sent".
    """
    page.set_viewport_size(dict(zip(("width", "height"), size, strict=True)))
    _route(
        page,
        component_origin,
        {
            "group-preview": (200, preview),
            "cancel": (200, PAGE),
            "group-confirm": (200, SETTLED),
        },
    )
    page.goto(component_origin + PAGE)
    region = page.locator(REGION)
    assume = region.get_by_role(
        "button", name="Assume these were sent", exact=True
    ).nth(send)
    assume.click()
    expect(region.locator("[data-restore-preview]")).to_be_visible()
    return region, assume


@pytest.mark.parametrize("size", [(1280, 900), (320, 640)])
def test_opening_a_preview_focuses_its_heading(page, component_origin, size):
    """The preview's heading takes focus, so a keyboard or screen-reader user
    goes on from the choice they opened, and Tab reaches its note next.

    The heading could not take focus (no tabindex), so focus fell to the
    page's body and the next Tab started again at the page's top (#3360,
    UI-A-005). Focus reading the heading is the only announcement: the
    page's live region says nothing (data-in-place-spoken, #3117). Restore
    review's three preview headings: test_restore_review.py.
    """
    region, _ = _open(page, component_origin, size, PREVIEW, 0)
    heading = region.get_by_role("heading", name="Assume 10 emails were sent")
    expect(heading).to_be_focused()
    expect(heading).to_be_in_viewport()
    # Past ui-v1.js's short announcement delay.
    page.wait_for_timeout(300)
    assert page.locator(SAID).text_content() == ""
    tab_to_next(page)
    expect(region.get_by_label("Why (kept in the System logs)")).to_be_focused()


@pytest.mark.parametrize("size", [(1280, 900), (320, 640)])
def test_a_refusal_with_no_send_left_says_why(page, component_origin, size):
    """A confirm refused once no send is left (its send gone) still draws
    its reason after the "No held emails" line, and the reason takes focus,
    said once by focus; before, nothing was drawn and the page's live region
    said only that the server did not accept this (#3360)."""
    region, _ = _open(page, component_origin, size, PREVIEW, 0)
    _route(page, component_origin, {"group-confirm": (400, NONE_REFUSED)})
    kept = _not_reloaded(page)
    region.get_by_label("Why (kept in the System logs)").fill("In the log.")
    confirm = region.get_by_role("button", name="Confirm: assume sent")
    page.evaluate(SNAPSHOT_SPOKEN)
    confirm.click()
    reason = region.locator('[data-restore-refused="invalid"]')
    expect(reason).to_be_focused()
    expect(reason).to_contain_text("That request could not be read")
    expect(reason).to_be_in_viewport()
    expect(region.get_by_text("No held emails.")).to_be_visible()
    # Past ui-v1.js's short announcement delay.
    page.wait_for_timeout(300)
    assert page.evaluate(CHANGED_SPOKEN) == []
    assert region.locator('[role="alert"]').count() == 0
    assert kept()


def _on_screen(locator):
    """The element's top in the window, so a scroll counts as a move."""
    return locator.evaluate("e => e.getBoundingClientRect().top")


@pytest.mark.parametrize("distance", [40, 80])
def test_closing_a_preview_near_the_foot_moves_nothing(
    page, component_origin, distance
):
    """Cancel leaves the table where it was, ``distance`` above the foot.

    The region is then shorter by that distance, and the browser's scroll
    anchoring followed the footer up, moving the table by as much (#3117).
    The second send's button takes focus back and is in view throughout, so
    focus scrolls nothing.
    """
    region, assume = _open(page, component_origin, (1280, 780), PREVIEW_SECOND, 1)
    kept = _not_reloaded(page)
    _scroll_and_hold(page, f"{THE_FOOT} - {distance}")
    table = region.locator("table")
    before = _on_screen(table)
    cancel = region.get_by_role("button", name="Cancel")
    cancel.click()
    expect(cancel).to_have_count(0)
    painted(page)
    # Within a pixel: engines round layout differently after a swap.
    assert _on_screen(table) == pytest.approx(before, abs=1)
    expect(assume).to_be_focused()
    expect(assume).to_be_in_viewport(ratio=1)
    assert kept()


def test_a_delivery_warning_above_moves_nothing(page, component_origin):
    """The warning ui-v1.js's poll shows at the page's top keeps the table put.

    The page keeps its scroll anchoring for this: turned off for the whole
    page, not only for what follows the region, the table moved down by the
    warning's height (#3117).
    """
    region, _ = _open(page, component_origin, (1280, 780), PREVIEW_SECOND, 1)
    _scroll_and_hold(page, f"{THE_FOOT} - 60")
    table = region.locator("table")
    before = _on_screen(table)
    warning = page.locator("[data-delivery-warning]")
    expect(warning).to_be_hidden()
    warning.evaluate("element => { element.hidden = false; }")
    painted(page)
    assert warning.bounding_box()["height"] > 20
    assert _on_screen(table) == pytest.approx(before, abs=1)


@pytest.mark.parametrize("size", [(1280, 900), (1280, 660), (320, 640)])
def test_confirm_focuses_the_outcome_and_says_it_once(page, component_origin, size):
    """After Confirm the outcome line takes focus, in view, moving nothing.

    The send's button is unavailable then, and focus on the region's hidden
    heading scrolled the page up to it, the outcome sometimes out of view
    (#3117). Focus reads the line, so no live region says it as well.
    """
    region, _ = _open(page, component_origin, size, PREVIEW, 0)
    kept = _not_reloaded(page)
    region.get_by_label("Why (kept in the System logs)").fill("In the log.")
    confirm = region.get_by_role("button", name="Confirm: assume sent")
    # Firefox scrolls the typed field into view at its next refresh (#1037).
    painted(page)
    confirm.scroll_into_view_if_needed()
    painted(page)
    table = region.locator("table")
    before = _on_screen(table)
    page.evaluate(SNAPSHOT_SPOKEN)
    confirm.click()
    outcome = region.get_by_text("12 held emails settled.", exact=True)
    expect(outcome).to_be_focused()
    expect(outcome).to_be_in_viewport(ratio=1)
    painted(page)
    if _on_screen(table) != pytest.approx(before, abs=1):
        # Only on a phone, whose sticky top bar can cover the outcome's place:
        # focus brings the line just below the bar, and no further.
        assert size[0] == 320
        bar = "parseFloat(getComputedStyle(document.documentElement).scrollPaddingTop)"
        assert _on_screen(outcome) == pytest.approx(page.evaluate(bar), abs=1)
    # Past ui-v1.js's short announcement delay.
    page.wait_for_timeout(300)
    assert page.evaluate(CHANGED_SPOKEN) == []
    assert kept()


def test_refusals_answer_inside_the_region(page, component_origin):
    """An ended session says to sign in again in place, moving nothing."""
    _route(
        page,
        component_origin,
        {"group-preview": (403, SIGNED_OUT), "group-confirm": (409, CHANGED)},
    )
    page.goto(component_origin + PAGE)
    kept = _not_reloaded(page)
    region = page.locator(REGION)
    resend = region.get_by_role("button", name="Send these again", exact=True).first
    assume = region.get_by_role(
        "button", name="Assume these were sent", exact=True
    ).nth(1)
    before = (_top(resend), _top(assume))
    resend.click()
    refusal = region.locator('[data-restore-refused="signed_out"]')
    expect(refusal).to_contain_text("Your sign-in has ended")
    expect(refusal).to_contain_text("Nothing was changed.")
    expect(refusal.get_by_role("link", name="Sign in again")).to_be_visible()
    # The refusal is drawn after the table, so no control moved.
    assert (_top(resend), _top(assume)) == pytest.approx(before, abs=1)
    # No sign-in gate holds the redrawn decisions (#1547).
    expect(resend).to_be_enabled()
    expect(assume).to_be_enabled()
    assert kept()


def test_a_blocked_resend_is_unavailable_with_its_reason(page, component_origin):
    """ "Send these again" is greyed out, named by a visible reason."""
    page.goto(component_origin + BLOCKED)
    region = page.locator(REGION)
    buttons = region.get_by_role("button", name="Send these again", exact=True)
    expect(buttons).to_have_count(2)
    for index in range(2):
        expect(buttons.nth(index)).to_be_disabled()
    expect(region.get_by_text("An earlier restore still holds")).to_be_visible()
    expect(region.get_by_text("can only be assumed sent")).to_be_visible()
    expect(
        region.get_by_role("button", name="Assume these were sent", exact=True).first
    ).to_be_enabled()


def test_without_holds_the_page_says_so(page, component_origin):
    """No held email: a short line, no table."""
    page.goto(component_origin + NONE)
    expect(page.get_by_text("No held emails.")).to_be_visible()
    expect(page.locator(f"{REGION} table")).to_have_count(0)
