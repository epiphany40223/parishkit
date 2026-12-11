"""Every confirmation opens 12vh down, wherever its markup sits (#3041).

A confirmation (components/confirm-dialog.html without review, or a page's
own dialog.confirm-dialog such as the Campaign calendar's Move dialog)
opens 12% of the window's height down (stewardship-parts.css). The
converted page sheets space the parts of a page, an in-place region, a
form or a panel's body apart (stewardship-content.css, stewardship-mail.css,
stewardship-options.css, stewardship-schedules.css); those rules pass over
every dialog, so one drawn among those parts still opens in the same place.
The Move dialog sits in the calendar's in-place region and opened 16px from
the top before. Review dialogs sit 5dvh down instead
(test_wide_review_dialog.py).
"""

import pytest

from .campaign_test_components import PAGE as CAMPAIGN_MAIL
from .report_emails_components import PAGE as REPORT_EMAILS
from .schedule_list_components import CALENDAR, DATES, NEW
from .settings_components import SHARE
from .test_schedule_calendar import at_now, move_button
from .waits import visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each tested width and the window height it is paired with: a phone's and
# a laptop's.
SIZES = {320: 640, 1366: 900}
# Where an open dialog's top sits, and the window's height.
PLACE = """(dialog) => [dialog.getBoundingClientRect().top, window.innerHeight]"""


@pytest.mark.parametrize("width", sorted(SIZES))
def test_the_calendar_move_dialog_opens_12vh_down(page, component_origin, width):
    """Move… on Reminder 1 opens the Move dialog 12% of the window's height
    down, like every other confirmation, though the dialog is a later part
    of the calendar's in-place region (#3041)."""
    page.set_viewport_size({"width": width, "height": SIZES[width]})
    at_now(page)
    page.goto(component_origin + CALENDAR)
    move_button(page, 10, "Reminder 1").click()
    dialog = page.locator("#calendar-move")
    visible(dialog)
    top, height = dialog.evaluate(PLACE)
    assert top == pytest.approx(0.12 * height, abs=1)


# A page whose sheet spaces the parts of a region, a form or a panel's body
# apart, and the CSS selector of one such region, form or body.
INSIDE = {
    "content-region": (CAMPAIGN_MAIL, "#campaign-tests"),
    "mail-panel-body": (REPORT_EMAILS, ".mail-page .panel-body"),
    "options-region": (SHARE, "#settings-editor"),
    "schedules-region": (DATES, "#schedule-dates"),
    "schedules-form": (NEW, "#schedule-entry-form"),
}
# Add a confirmation to the end of the region, form or body, after its
# other parts, open it, and say where it sits and how tall the window is.
ADD_IN = """(into) => {
  const dialog = document.createElement('dialog');
  dialog.className = 'confirm-dialog';
  dialog.appendChild(document.createElement('h2')).textContent = 'Confirm?';
  document.querySelector(into).append(dialog);
  dialog.showModal();
  return [dialog.getBoundingClientRect().top, window.innerHeight];
}"""


@pytest.mark.parametrize("where", INSIDE)
def test_a_confirmation_inside_a_region_or_form_keeps_its_place(
    page, component_origin, where
):
    """A confirmation that is a later part of a content page's in-place
    region, a mail page's panel body, an options page's region, or a
    schedule page's region or form, still opens 12% of the window's height
    down: no page sheet's spacing reaches a dialog (#3041)."""
    address, into = INSIDE[where]
    page.set_viewport_size({"width": 1366, "height": SIZES[1366]})
    page.goto(component_origin + address)
    visible(page.locator(into).first)
    top, height = page.evaluate(ADD_IN, into)
    assert top == pytest.approx(0.12 * height, abs=1)
