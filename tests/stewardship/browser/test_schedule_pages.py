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
A live campaign's dates line keeps its Campaign settings link on one line
while its row has room, and drops the link to a line of its own whole when
it is not; the Schedule column's names line up in rows that have sent and
rows that can still change, each on one line and level with its row's
other values (#2772). The scheduled emails table's rows stay short: below
1280 px a Last send's counts keep one line and an email's name keeps a
readable width, and the table scrolls inside its own region sooner
instead; from 1280 px the table fits its region and the counts may wrap
at their comma (#3024).
"""

from statistics import median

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
    # Its series scope refused (#3048): the marked group still fits.
    schedules.EDIT_SERIES_REFUSED: "Edit scheduled email",
    schedules.NEW_INVALID: "New scheduled email",
    schedules.DATES: LIST,
    schedules.DATES_INVALID: LIST,
    schedules.DATES_PAST: LIST,
    schedules.LIST_LIVE: LIST,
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


# The campaign dates line of a live campaign: its width without wrapping
# (measured at max-content, then put back), the width its row offers, and
# whether it takes one line (shorter than one and a half of its first
# line's height).
DATES_LINE = """() => {
  const line = document.querySelector('.schedule-page .campaign-dates');
  const row = line.parentElement;
  const style = getComputedStyle(row);
  const room = row.clientWidth - parseFloat(style.paddingLeft)
    - parseFloat(style.paddingRight);
  line.style.width = 'max-content';
  line.style.maxWidth = 'none';
  const natural = line.getBoundingClientRect().width;
  line.removeAttribute('style');
  const range = document.createRange();
  range.selectNodeContents(line);
  const first = range.getClientRects()[0].height;
  return {
    natural,
    room,
    oneLine: line.getBoundingClientRect().height < 1.5 * first,
    text: line.textContent,
  };
}"""


def test_the_campaign_dates_line_wraps_only_when_its_row_is_full(
    page, component_origin
):
    """A live campaign's "Change the end date in Campaign settings" stays on
    the campaign dates' line at 1366 px, where the row has room for it: the
    line is a data line, not prose held to the paragraphs' 70ch measure
    (#2772)."""
    open_page(page, component_origin, schedules.LIST_LIVE, width=1366)
    found = page.evaluate(DATES_LINE)
    assert "Change the end date in Campaign settings" in found["text"]
    # The row has room for the whole line, so it must not wrap.
    assert found["natural"] <= found["room"]
    assert found["oneLine"], found


# The Campaign settings link at the end of a live campaign's dates line: its
# width on one line (measured at nowrap, then put back), the width of the
# line's box, the line top and left of each line the link's text takes,
# and the dates line's first line top and left edge.
SETTINGS_LINK = """() => {
  const line = document.querySelector('.schedule-page .campaign-dates');
  const link = line.querySelector('a');
  link.style.whiteSpace = 'nowrap';
  const natural = link.getBoundingClientRect().width;
  link.removeAttribute('style');
  const box = line.getBoundingClientRect();
  const all = document.createRange();
  all.selectNodeContents(line);
  const first = all.getClientRects()[0];
  const range = document.createRange();
  range.selectNodeContents(link);
  const rects = [...range.getClientRects()].filter((r) => r.width > 0);
  return {
    natural,
    room: line.clientWidth,
    lineLeft: box.left,
    lineRight: box.right,
    firstTop: first.top,
    linkLines: [...new Set(rects.map((r) => Math.round(r.top)))],
    linkLeft: Math.min(...rects.map((r) => r.left)),
    linkRight: Math.max(...rects.map((r) => r.right)),
    linkTop: Math.min(...rects.map((r) => r.top)),
  };
}"""


@pytest.mark.parametrize("width", [320, 700, 1366])
def test_the_campaign_settings_link_never_splits_while_a_line_holds_it(
    page, component_origin, width
):
    """The dates line's "Change the end date in Campaign settings" never
    breaks across lines while a line could hold it whole: it stays on the
    dates' first line, or starts a new line at the line's left edge. Only
    where no line can hold it (320 px) does it wrap inside itself, and then
    within the line's box (#2772)."""
    open_page(page, component_origin, schedules.LIST_LIVE, width=width)
    found = page.evaluate(SETTINGS_LINK)
    if width >= 700:
        # A line holds the whole link here, so the check is not vacuous.
        assert found["natural"] <= found["room"], found
    if found["natural"] <= found["room"]:
        assert len(found["linkLines"]) == 1, found
        if found["linkTop"] > found["firstTop"] + 1:
            assert abs(found["linkLeft"] - found["lineLeft"]) <= 1, found
    else:
        assert found["linkRight"] <= found["lineRight"] + 1, found


# Each scheduled email row's state; its Schedule name's left edge, vertical
# centre and number of lines (the cell's first visible text, a screen
# reader's hidden "Change" skipped); and the vertical centre of each other
# cell's content (its whole contents' box), empty cells skipped.
SCHEDULE_NAMES = """() => [...document.querySelectorAll(
    'table.schedule-table tbody tr')].map((row) => {
  const centre = (r) => r.top + r.height / 2;
  const others = [...row.querySelectorAll(':scope > td')].map((cell) => {
    const range = document.createRange();
    range.selectNodeContents(cell);
    const box = range.getBoundingClientRect();
    return box.height > 0 ? centre(box) : null;
  }).filter((c) => c !== null);
  const walk = document.createTreeWalker(row.querySelector('th'),
    NodeFilter.SHOW_TEXT);
  for (let node = walk.nextNode(); node; node = walk.nextNode()) {
    if (!node.textContent.trim() || node.parentElement.closest('.visually-hidden')) {
      continue;
    }
    const range = document.createRange();
    range.selectNodeContents(node);
    const rects = [...range.getClientRects()];
    return {past: row.classList.contains('schedule-past'),
      name: node.textContent.trim(), left: rects[0].left,
      centre: centre(rects[0]),
      lines: new Set(rects.map((r) => Math.round(r.top))).size, others};
  }
  return {past: row.classList.contains('schedule-past'), left: null};
})"""


@pytest.mark.parametrize("width", [320, 700, 1366])
@pytest.mark.parametrize("path", [schedules.LIST, schedules.DATES_PAST])
def test_the_schedule_names_line_up_in_past_and_future_rows(
    page, component_origin, path, width
):
    """The Schedule column's names start at one left edge, within 1 px,
    whether the row has already sent (plain text) or can still change (on
    the date-change review, the button that opens its editor, whose hidden
    "(editing below)" keeps its room). Each name takes one line, and its
    vertical centre is within 2 px of its row's other values' (their
    median: a cell of a badge and a Repeats chip sits a px or two off its
    row's text), so an editable name never sits above its row (a page fix
    for #2772)."""
    open_page(page, component_origin, path, width=width)
    rows = page.evaluate(SCHEDULE_NAMES)
    lefts = [row["left"] for row in rows]
    assert None not in lefts, rows
    assert any(row["past"] for row in rows), rows
    assert not all(row["past"] for row in rows), rows
    assert max(lefts) - min(lefts) <= 1, rows
    for row in rows:
        assert row["lines"] == 1, row
        assert row["others"], row
        assert abs(row["centre"] - median(row["others"])) <= 2, row


# Each scheduled email row's Email to send and Last send cells: how many
# text lines each takes (text whose middles lie within half a line of each
# other share a line, so a badge or link beside text is not a line of its
# own) and the email cell's width; the root font size; and whether the
# page or the table's own region scrolls sideways.
ROW_CELLS = """() => {
  const table = document.querySelector('table.schedule-table');
  const region = table.closest('.table-scroll');
  const lines = (cell) => {
    const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
    const middles = [];
    for (let text = walker.nextNode(); text; text = walker.nextNode()) {
      if (!text.textContent.trim() || !text.parentElement.checkVisibility()) continue;
      const range = document.createRange();
      range.selectNodeContents(text);
      for (const rect of range.getClientRects()) {
        if (rect.width > 0) middles.push((rect.top + rect.bottom) / 2);
      }
    }
    middles.sort((a, b) => a - b);
    const half = parseFloat(getComputedStyle(cell).lineHeight) / 2;
    return middles.filter((m, i) => i === 0 || m - middles[i - 1] > half).length;
  };
  const last = [...table.querySelectorAll('thead th')]
    .findIndex((th) => th.textContent.trim() === 'Last send');
  return {
    rows: [...table.querySelectorAll('tbody tr')].map((row) => ({
      email: lines(row.querySelector('.email-name')),
      width: row.querySelector('.email-name').getBoundingClientRect().width,
      last: lines(row.children[last]),
    })),
    rem: parseFloat(getComputedStyle(document.documentElement).fontSize),
    page: document.documentElement.scrollWidth > window.innerWidth,
    region: region.scrollWidth > region.clientWidth,
  };
}"""


@pytest.mark.parametrize("width", [320, 641, 700, 760, 1280, 1366])
@pytest.mark.parametrize(
    "path",
    [
        schedules.LIST,
        schedules.DATES_PAST,
        stepper.SCHEDULES,
        schedules.LIST_LONG,
        schedules.DATES_PAST_LONG,
    ],
)
def test_scheduled_email_rows_stay_short(page, component_origin, path, width):
    """The scheduled emails table's rows stay short (UI-R-030), on the
    list, in the wizard and on the date-change review, with short email
    names and with names as long as a parish's real ones (#3024). The sent
    Initial invitation's Last send ("1,031 emails delivered, 2 sends failed"
    above Family email history) once wrapped word by word into a row eight
    lines tall at tablet widths, and a long email name into five lines.

    Below 1280 px the table scrolls inside its own region, never the page;
    each Last send takes at most two lines (its counts on one, its link on
    the next), and each email name keeps at least 12rem, so even "Second
    reminder for families who have not yet responded" takes at most three
    lines. From 1280 px the table fits its region, and a Last send takes at
    most three lines (its counts may break, but only between the two).
    These are each cell's own text lines, not row heights, so they hold
    whatever the font."""
    generated_text(page)
    open_page(page, component_origin, path, width=width)
    found = page.evaluate(ROW_CELLS)
    rows = found["rows"]
    assert len(rows) == 3, found
    assert not found["page"], found
    if width < 1280:
        # Below 1280 px the table scrolls in its region, so the checks
        # below are of the squeezed table, not one with room to spare.
        assert found["region"], found
        assert all(row["last"] <= 2 for row in rows), found
        assert all(row["width"] >= 12 * found["rem"] - 0.5 for row in rows), found
        assert all(row["email"] <= 3 for row in rows), found
        if path in (schedules.LIST_LONG, schedules.DATES_PAST_LONG):
            # The long names do wrap, so the bound above is a real one.
            assert max(row["email"] for row in rows) >= 2, found
    else:
        # From 1280 px the table fits its region (UI-R-030, #2234).
        assert not found["region"], found
        assert all(row["last"] <= 3 for row in rows), found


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
