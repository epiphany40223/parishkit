"""Dates and mail schedules on the converted base (#2772).

A5c part 2 of #2420: the list, New and Edit scheduled email, the
date-change review and the Campaign calendar stand on admin-page.html in
the family look. Each state here loads no ui-v1.css or stepper-v1.css,
fits 1366 and 320 px with no sideways page scroll (UI-R-030), passes axe in
light and dark (UI-A-002), and keeps the heading the base draws with its
About panel first after it. Their behaviour (the time entry, the repeat
rule's live date list, the change and complete gates, the review dialogs,
the direct saves inside the wizard, the calendar's grid and Move dialog)
is the existing browser and database tests', unchanged. The shared rules
these pages added or moved (stewardship-parts.css) leave other converted
pages' notices, panels, sort headings and binary choices as they were.
"""

import pytest

from . import home_overview_components as home
from . import review_wizard_components as review
from . import schedule_list_components as schedules
from . import stepper_components as stepper
from .test_admin_notices import open_page
from .test_campaign_pages import UNTOUCHED
from .test_components import axe_violations
from .test_schedule_list import generated_text
from .waits import visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

LIST = "Dates and mail schedules"
# Each page state and its heading.
PAGES = {
    schedules.LIST: LIST,
    schedules.NEW: "New scheduled email",
    schedules.EDIT: "Edit scheduled email",
    schedules.EDIT_SERIES_RULE: "Edit scheduled email",
    schedules.NEW_INVALID: "New scheduled email",
    schedules.DATES: LIST,
    schedules.DATES_INVALID: LIST,
    schedules.CALENDAR: "Campaign calendar",
    stepper.SCHEDULES: LIST,
    stepper.SUGGESTED: LIST,
    stepper.NEW_DIRECT: "New scheduled email",
    stepper.EDIT_DIRECT: "Edit scheduled email",
}

# The page's own layout, as test_campaign_pages.py reads it: whether a
# classic sheet is loaded, whether the page scrolls sideways, every element
# whose right edge passes the page column's (outside a table's own scroll
# region), the heading, whether the About panel (after any refused form's
# summary) follows the page header, each family notice whose icon is not
# beside its text, and, with the stepper, whether its action row's primary
# sits at the row's end.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .visually-hidden, .setup-sr-only'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const after = header.nextElementSibling;
  const apart = [...document.querySelectorAll('.schedule-page .notice')]
    .filter((n) => n.checkVisibility() && n.querySelector(':scope > .icon'))
    .filter((n) => {
      const icon = n.querySelector(':scope > .icon').getBoundingClientRect();
      const body = n.querySelector(':scope > .notice-body').getBoundingClientRect();
      return !(icon.right <= body.left && icon.top < body.bottom);
    })
    .map((n) => n.textContent.trim().slice(0, 30));
  const row = document.querySelector('#campaign-step-actions');
  const next = row?.querySelector(':scope > [data-nav-slot="next"]');
  return {
    classic: [...document.styleSheets]
      .some((s) => /ui-v1\\.css|stepper-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    next: (after?.matches('[data-error-summary]') ? after.nextElementSibling : after)
      ?.matches('details[data-about-page]') ?? false,
    apart,
    primaryAtEnd: !next || Math.abs(
      next.getBoundingClientRect().right - row.getBoundingClientRect().right
    ) < 1,
  };
}"""

EXPECTED = {
    "classic": False,
    "sideways": False,
    "past": [],
    "next": True,
    "apart": [],
    "primaryAtEnd": True,
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_a_schedule_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """UI-R-030 and UI-A-002 on the converted base: no classic sheet, no
    sideways scroll, nothing past the page column, and no axe violation,
    with the base's heading and the About panel right after it; a notice's
    icon stays beside its text at 320 px too, and the stepper's primary
    keeps the action row's end (UI-R-040)."""
    # The schedule's own email asks for its generated plain text.
    generated_text(page)
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    assert page.evaluate(LAYOUT) == EXPECTED | {"heading": PAGES[path]}
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_new_with_repeating_and_its_own_email_fits(
    page, component_origin, axe_source, width, scheme
):
    """New scheduled email with every conditional part shown: Sends, the
    repeat rule (From, Until and Send time on one row on desktop, boxes
    level), and the schedule's own email; nothing passes the column and
    axe finds nothing (UI-R-014, UI-R-030, UI-A-002)."""
    generated_text(page)
    problems = open_page(
        page, component_origin, schedules.NEW, width=width, scheme=scheme
    )
    page.get_by_label("Mail type").select_option("reminder")
    page.locator("#repeat-sends").get_by_text("Repeating").click()
    visible(page.locator("#repeat-from"))
    page.get_by_label("Edit this schedule's email").check()
    visible(page.locator("[data-schedule-email] fieldset.panel"))
    assert page.evaluate(LAYOUT) == EXPECTED | {"heading": "New scheduled email"}
    tops = page.evaluate(
        """() => ['#repeat-from', '#repeat-until', '#id_schedule-time']
            .map((s) => Math.round(document.querySelector(s)
              .getBoundingClientRect().top))"""
    )
    assert len(set(tops)) == (1 if width == 1366 else 3)
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_the_delete_dialog_and_the_move_dialog_fit(
    page, component_origin, axe_source, width, scheme
):
    """The list's Delete confirmation and the calendar's Move dialog open in
    the family's dialog look, inside the window, and pass axe."""
    for path, opener, dialog in (
        (schedules.LIST, "Delete Reminder 1", "#schedule-delete"),
        (schedules.CALENDAR, "Move Reminder 1…", "#calendar-move"),
    ):
        problems = open_page(page, component_origin, path, width=width, scheme=scheme)
        page.get_by_role("button", name=opener).first.click()
        visible(page.locator(dialog))
        box = page.locator(dialog).bounding_box()
        assert box["x"] >= 0 and box["x"] + box["width"] <= width
        assert axe_violations(page, axe_source) == []
        assert problems == []


@pytest.mark.parametrize("width", [320, 1366])
def test_the_send_date_and_time_boxes_stay_level(page, component_origin, width):
    """Edit's send date and send time, and the date-change review's two
    campaign dates, share a row on desktop with their boxes level, their
    help and reading lines under them (#1851)."""
    for path, pair in (
        (schedules.EDIT, ("#id_schedule-date", "#id_schedule-time")),
        (schedules.DATES, ("#id_window-start_date", "#id_window-end_date")),
    ):
        open_page(page, component_origin, path, width=width)
        tops = [round(page.locator(s).bounding_box()["y"]) for s in pair]
        if width == 1366:
            assert tops[0] == tops[1], path
        else:
            assert tops[0] < tops[1], path


# The shared rules these pages added to stewardship-parts.css leave the
# Response dashboard's sort headings and binary choice (which the review
# worklist's and Mail's groups moved there from the Reports sheet) as they
# were: the chosen segment on the surface, the others transparent, the
# sort link bare.
REPORTS = """() => {
  const probe = document.createElement('div');
  document.querySelector('main .page').append(probe);
  probe.style.cssText = 'background-color: var(--surface)';
  const surface = getComputedStyle(probe).backgroundColor;
  probe.remove();
  const found = {};
  const options = '.segmented-choice-options';
  const chosen = document.querySelector(`${options} [aria-current="page"]`);
  if (chosen) found.chosen = [getComputedStyle(chosen).backgroundColor, surface];
  const other = document.querySelector(`${options} :is(a, button):not([aria-current])`);
  const clear = 'rgba(0, 0, 0, 0)';
  if (other) found.other = [getComputedStyle(other).backgroundColor, clear];
  const sort = document.querySelector('th .sort-link');
  if (sort) found.sort = [getComputedStyle(sort).borderTopWidth, '0px'];
  return found;
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_shared_rules_leave_other_pages_alone(page, component_origin, scheme):
    """Home's danger and warning notices keep their level's colours, the
    review start panel its own padding and heading size (as for #2776), and
    the Response dashboard's binary choice and sort headings their look."""
    for path in (home.PATH, review.START_PATH):
        open_page(page, component_origin, path, width=1366, scheme=scheme)
        found = page.evaluate(UNTOUCHED)
        assert len(found) == 4
        assert {k: v[0] for k, v in found.items()} == {
            k: v[1] for k, v in found.items()
        }
    open_page(page, component_origin, "/participation", width=1366, scheme=scheme)
    found = page.evaluate(REPORTS)
    assert found
    assert {k: v[0] for k, v in found.items()} == {k: v[1] for k, v in found.items()}
