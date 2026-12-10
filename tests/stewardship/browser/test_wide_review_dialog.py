"""One review dialog look on every converted page (#3000), in real browsers.

Campaign settings, Create the campaign and Mail's Deliveries (Sent mail's
bulk Send again) were the last converted pages whose review dialogs kept
the narrower confirmation dialog (34rem, lower in the window). Every review
dialog now takes the one shared look (UX conventions, "Review dialog";
stewardship-parts.css): up to 44rem wide and near the top of the window,
inside the window at 320 and 1366 px, in light and dark, axe-clean, and a
review too long for the window scrolls in its body while its title and its
Apply and Cancel buttons stay in view and never move. Each page's review
and Apply behaviour is its own test file's, unchanged.
"""

import pytest

from .campaign_create_components import PAGE as CREATE
from .campaign_create_components import REVIEW as CREATE_REVIEW
from .campaign_settings_components import LIVE, LIVE_REVIEW
from .review_helpers import answer_reviews
from .schedule_list_components import DATES, NEW
from .settings_components import SHARE
from .test_campaign_create import fill
from .test_components import axe_violations
from .test_live_end_date import answer_checks
from .test_outgoing_mail import answer_posts, open_bulk, rows
from .waits import visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each tested width and the window height it is paired with: a phone's and
# a laptop's.
SIZES = {320: 640, 1366: 900}
# Where the open dialog sits, and whether its title and buttons are whole
# inside both the dialog and the window.
MEASURE = """(dialog) => {
  const box = dialog.getBoundingClientRect();
  const body = dialog.querySelector('[data-review-body]');
  const inView = (node) => {
    const r = node.getBoundingClientRect();
    return r.top >= box.top && r.bottom <= box.bottom
      && r.top >= 0 && r.bottom <= window.innerHeight;
  };
  const place = (node) => {
    const r = node.getBoundingClientRect();
    return [Math.round(r.left), Math.round(r.top)];
  };
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  const apply = dialog.querySelector('[data-confirm-accept]');
  const cancel = dialog.querySelector('[data-confirm-cancel]');
  return {
    left: box.left, right: box.right, top: box.top, bottom: box.bottom,
    width: box.width, height: box.height, rem,
    window: [window.innerWidth, window.innerHeight],
    scrolls: body.scrollHeight > body.clientHeight + 100,
    title: inView(dialog.querySelector('h2')),
    apply: inView(apply), cancel: inView(cancel),
    buttons: [place(apply), place(cancel)],
    sideways: document.documentElement.scrollWidth > window.innerWidth,
  };
}"""
# A long review (a repeat's thirty reminders) stands in as a tall block at
# the end of the dialog's body, sized through the CSSOM (the pages' CSP
# refuses style attributes).
LENGTHEN = """(dialog) => {
  dialog.querySelector('[data-review-body]')
    .appendChild(document.createElement('div')).style.height = '2000px';
}"""
# Scroll the dialog's body to its end, as a reader does to see it all.
TO_END = """(dialog) => {
  const body = dialog.querySelector('[data-review-body]');
  body.scrollTop = body.scrollHeight;
  return body.scrollTop > 0;
}"""


def open_settings(page, origin):
    """Campaign settings' live review of an end date and a leader role."""
    answer_reviews(page, origin, LIVE_REVIEW, address=LIVE)
    answer_checks(page, origin)
    page.goto(origin + LIVE)
    page.get_by_label("Campaign end date").fill("2054-11-15")
    roles = page.get_by_role("group", name="Ministry leader roles")
    roles.get_by_label("Staff").uncheck()
    page.get_by_role("button", name="Save", exact=True).click()
    return page.get_by_role("dialog", name="Review campaign settings")


def open_create(page, origin):
    """Create the campaign's one-sentence confirmation."""
    answer_reviews(page, origin, CREATE_REVIEW, address=CREATE)
    page.goto(origin + CREATE)
    fill(page)
    page.get_by_role("button", name="Create the campaign").click()
    return page.get_by_role("dialog", name="Create the campaign?")


def open_deliveries(page, origin):
    """Sent mail's bulk Send again review of one chosen failed email."""
    answer_posts(page, origin, [("/deliveries-bulk-review", 200)])
    open_bulk(page, origin)
    rows(page).nth(0).check()
    page.get_by_role("button", name="Send again").click()
    return page.get_by_role("dialog", name="Send 3 emails again?")


OPENERS = {
    "campaign-settings": open_settings,
    "campaign-create": open_create,
    "deliveries": open_deliveries,
}


def open_review(page, origin, which, width, scheme):
    """Open ``which`` page's review dialog in a ``width`` px window in
    ``scheme``; return the dialog and the page's script errors."""
    failures = []
    page.on("pageerror", lambda error: failures.append(str(error)))
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": SIZES[width]})
    dialog = OPENERS[which](page, origin)
    visible(dialog)
    return dialog, failures


def assert_shared_look(found, width):
    """The shared review dialog: 44rem wide at a laptop's width, and on a
    phone the window's width less at most 2rem a side (the browser's own
    dialog margin may take more than the sheet's 1rem); inside the window,
    its top 5% of the window's height down, its title and buttons in
    view."""
    rem = found["rem"]
    if width == 1366:
        assert found["width"] == pytest.approx(44 * rem, abs=0.5)
    else:
        assert found["width"] >= width - 4 * rem
    assert found["left"] >= 0 and found["right"] <= width
    assert found["top"] == pytest.approx(0.05 * found["window"][1], abs=1)
    assert found["bottom"] <= found["window"][1]
    assert found["title"] and found["apply"] and found["cancel"]
    assert found["sideways"] is False


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", sorted(SIZES))
@pytest.mark.parametrize("which", OPENERS)
def test_the_review_takes_the_shared_wide_look(
    page, component_origin, axe_source, which, width, scheme
):
    """Each page's review dialog is the shared one: 44rem at a laptop's
    width, the window less 2rem on a phone, near the top of the window,
    its title and buttons in view, and axe finds nothing."""
    dialog, failures = open_review(page, component_origin, which, width, scheme)
    assert_shared_look(dialog.evaluate(MEASURE), width)
    assert axe_violations(page, axe_source) == []
    assert not failures


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", sorted(SIZES))
@pytest.mark.parametrize("which", OPENERS)
def test_a_long_review_scrolls_with_apply_and_cancel_in_view(
    page, component_origin, axe_source, which, width, scheme
):
    """A review taller than the window keeps the dialog inside it, short of
    the height limit by a refusal's room (min(7rem, 20dvh), #1482): the
    body scrolls, the title, Apply and Cancel stay in view, and scrolling
    the body to its end never moves the buttons."""
    dialog, failures = open_review(page, component_origin, which, width, scheme)
    dialog.evaluate(LENGTHEN)
    found = dialog.evaluate(MEASURE)
    assert found["scrolls"]
    assert_shared_look(found, width)
    height = found["window"][1]
    limit = 0.9 * height - min(7 * found["rem"], 0.2 * height)
    assert found["height"] == pytest.approx(limit, abs=1)
    assert dialog.evaluate(TO_END)
    scrolled = dialog.evaluate(MEASURE)
    assert scrolled["buttons"] == found["buttons"]
    assert scrolled["title"] and scrolled["apply"] and scrolled["cancel"]
    assert axe_violations(page, axe_source) == []
    assert not failures


# A review dialog drawn inside an in-place region or a form, as its page,
# the dialog's id and the region's or form's: the options and schedule
# pages' sheets space such a region's or form's parts apart
# (stewardship-options.css, stewardship-schedules.css), which must not move
# the dialog off the shared rule's place near the top of the window.
INSIDE = {
    "options-region": (SHARE, "share-review", "settings-editor"),
    "schedules-region": (DATES, "schedule-dates-review", "schedule-dates"),
    "schedules-form": (NEW, "schedule-review", "schedule-entry-form"),
}
# Move the dialog to the end of the region or form, after its other parts,
# open it, and say where it sits and how tall the window is.
MOVE_IN = """([dialogId, intoId]) => {
  const dialog = document.getElementById(dialogId);
  document.getElementById(intoId).append(dialog);
  dialog.showModal();
  return [dialog.getBoundingClientRect().top, window.innerHeight];
}"""


@pytest.mark.parametrize("where", INSIDE)
def test_a_review_inside_a_region_or_form_keeps_its_place(
    page, component_origin, where
):
    """A review dialog that is a later part of an options page's in-place
    region, or of a schedule page's region or form, still sits 5% of the
    window's height down: the shared rule outweighs the page sheets'
    spacing between those parts (#3000 review)."""
    address, dialog_id, into = INSIDE[where]
    page.set_viewport_size({"width": 1366, "height": SIZES[1366]})
    page.goto(component_origin + address)
    visible(page.locator(f"#{into}"))
    top, height = page.evaluate(MOVE_IN, [dialog_id, into])
    assert top == pytest.approx(0.05 * height, abs=1)
