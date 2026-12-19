"""Admin pages fit a 1366 px laptop and a 320 px phone (#3423, UI-R-030).

Four fixes from the #3078 Admin review (findings A-08 and A-14), each
measured at both widths in the light scheme:

- Past campaigns names when and by whom a year was imported under its
  campaign's name, not in a column of its own, so at 1366 px the whole
  table fits its box (nothing is under the pinned Remove) and no heading
  takes three lines; at 320 px no cell's words run past the cell.
- A tab row wider than its box (the Family hub's) fades out at its end
  (parishkit.css, marked by shell.js), the chosen tab is brought whole
  into view on load and on a press, clear of the fade, and scrolled to its
  end the row has no fade. The fade takes no room: a row that fits, even
  with less than its width to spare, has none and does not scroll, and it
  ends in the page's colour in both schemes.
- A review worklist's filter select is as wide as its chosen value, up to
  a cap, and carries that value as its title only while it is cut; the
  Stage menu, whose counts an answer rewords, keeps its width as they
  change digits, and its title follows the new wording.
- A wide table's caption wraps within its scrolling box, so at 320 px the
  Live sessions caption is read whole, and stays there while the columns
  scroll.

Run in all three engines: each lays out a select, a caption and a sticky
item in a scrolling row in its own way.
"""

import pytest

from .census_components import PATH as CENSUS
from .past_campaign_components import EMAIL_ONLY_ADDRESS
from .past_campaign_components import PAGE as PAST
from .review_worklist_components import ACCEPTED as WORKLIST_ACCEPTED
from .review_worklist_components import PATH as WORKLIST
from .signed_in_components import PAGE as SESSIONS
from .test_table_sorting import fulfil_post_with
from .timeline_components import HUB_PLEDGE
from .waits import eventually, has_attribute, has_text, hidden, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
WIDTHS = pytest.mark.parametrize("width", [1366, 320])


def open_light(page, origin, path, width, scheme="light"):
    """Open ``path`` at ``width`` px in the light (or ``scheme``) scheme, its
    sheets loaded."""
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 768})
    page.goto(origin + path)
    styled(page)


# The number of lines a node's shown words take: the distinct tops of its
# text's line boxes (a pixel or two apart on one line, between fonts'
# baselines). Words only a screen reader hears, and the sort arrow, are not
# counted.
LINES = """(node) => {
  const tops = [];
  const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const text = walker.currentNode;
    if (!text.textContent.trim()) continue;
    if (text.parentElement.closest('.visually-hidden, [aria-hidden=true]')) continue;
    const range = document.createRange();
    range.selectNodeContents(text);
    for (const rect of range.getClientRects()) {
      const known = tops.some((top) => Math.abs(top - rect.top) < 4);
      if (rect.width && !known) tops.push(rect.top);
    }
  }
  return tops.length;
}"""


@WIDTHS
def test_past_campaigns_cuts_no_cell(page, component_origin, width):
    """Past campaigns' imported line sits in the Campaign cell; at 1366 px
    the table fits its box and every heading takes at most two lines; at
    either width no cell's words run past the cell."""
    open_light(page, component_origin, PAST, width)
    table = page.locator(".past-campaigns-table")
    visible(table)
    headings = table.locator("thead th").all_inner_texts()
    assert "Imported" not in [text.strip() for text in headings]
    campaign = table.locator("tbody tr").first.locator("td").first
    assert campaign.locator(".cell-detail time[data-local-instant]").count() == 1
    assert campaign.locator(".cell-detail").inner_text().startswith("Imported ")
    # Each import names who made it: a user by their Name, one with none by
    # their address (long enough to have needed a wider column, had it not
    # been allowed to break).
    assert campaign.locator(".cell-detail").inner_text().endswith(" by Example, Morgan")
    by_address = table.locator("tbody tr").nth(1).locator("td").first
    assert (
        by_address.locator(".cell-detail")
        .inner_text()
        .endswith(f" by {EMAIL_ONLY_ADDRESS}")
    )
    fit = page.evaluate(
        """() => {
          const box = document.querySelector('.past-campaigns-page .table-scroll');
          const cells = [...box.querySelectorAll('th, td')];
          return {over: box.scrollWidth - box.clientWidth,
                  cut: cells.filter((cell) => cell.scrollWidth > cell.clientWidth + 1)
                    .map((cell) => cell.textContent.trim())};
        }"""
    )
    assert fit["cut"] == []
    if width == 1366:
        assert fit["over"] <= 1, fit
        lines = [
            page.evaluate(LINES, th.element_handle())
            for th in table.locator("thead th").all()
        ]
        assert max(lines) <= 2, lines


# The chosen tab and the row's box, and the fade's look (the row's last
# item, ::after, drawn only while shell.js marks the row data-more): where
# the tab sits against the row's inside edges, how far the row can still
# scroll, and the fade's width.
TAB_ROW = """() => {
  const row = document.querySelector('[role=tablist]');
  const edge = row.getBoundingClientRect();
  const tab = row.querySelector('[role=tab][aria-selected=true]')
    .getBoundingClientRect();
  const fade = getComputedStyle(row, '::after');
  return {start: tab.left - edge.left, end: edge.left + row.clientWidth - tab.right,
          more: row.scrollWidth - row.clientWidth - row.scrollLeft,
          marked: row.hasAttribute('data-more'),
          scrolled: row.scrollLeft, position: fade.position,
          width: parseFloat(fade.width), image: fade.backgroundImage,
          page: {scrolled: window.scrollX, wider: document.documentElement.scrollWidth
                 > document.documentElement.clientWidth}};
}"""
# The row scrolled to its end: the last tab against the row's end, and
# whether the row is still marked and its fade drawn.
TO_END = """() => {
  const row = document.querySelector('[role=tablist]');
  row.scrollLeft = row.scrollWidth;
}"""
AT_END = """() => {
  const row = document.querySelector('[role=tablist]');
  const tabs = row.querySelectorAll('[role=tab]');
  const last = tabs[tabs.length - 1].getBoundingClientRect();
  return {end: row.getBoundingClientRect().left + row.clientWidth - last.right,
          marked: row.hasAttribute('data-more'),
          fade: getComputedStyle(row, '::after').content};
}"""
MARKED = "() => document.querySelector('[role=tablist]').hasAttribute('data-more')"


@WIDTHS
def test_the_hub_tab_row_shows_its_chosen_tab_and_its_overflow(
    page, component_origin, width
):
    """The hub with its Financial stewardship tab chosen: the row is wider
    than its box at both widths, the tab is whole in view and clear of the
    fade at the row's end, which sticks there, a gradient, while tabs run
    under it. Scrolled to its end the row has no fade at all. The page
    itself never scrolls sideways."""
    open_light(page, component_origin, HUB_PLEDGE, width)
    has_attribute(page.locator("#family-tabs-tab-financial"), "aria-selected", "true")
    eventually(page, MARKED)
    row = page.evaluate(TAB_ROW)
    assert row["position"] == "sticky"
    assert "gradient" in row["image"]
    assert row["page"] == {"scrolled": 0, "wider": False}
    assert row["start"] >= -1, row
    assert row["end"] >= row["width"] - 1, row
    assert row["more"] > 1, row
    page.evaluate(TO_END)
    eventually(page, MARKED, False)
    end = page.evaluate(AT_END)
    assert end["end"] >= -1, end
    assert end["fade"] == "none", end


@WIDTHS
def test_a_pressed_tab_is_brought_clear_of_the_fade(page, component_origin, width):
    """The chosen tab scrolled partly past the row's end, under the fade:
    a press on it scrolls the row until it is whole and clear of the fade
    (or the row is at its end, with no fade), as a load does."""
    open_light(page, component_origin, HUB_PLEDGE, width)
    tab = page.locator("#family-tabs-tab-financial")
    has_attribute(tab, "aria-selected", "true")
    page.evaluate(
        """() => {
          const row = document.querySelector('[role=tablist]');
          const tab = row.querySelector('[role=tab][aria-selected=true]');
          const end = row.getBoundingClientRect().left + row.clientWidth;
          row.scrollLeft += tab.getBoundingClientRect().right - end - 10;
        }"""
    )
    eventually(page, MARKED)
    cut = page.evaluate(TAB_ROW)
    assert cut["end"] < 0, cut
    tab.click(position={"x": 6, "y": 6})
    eventually(
        page,
        """() => {
          const row = document.querySelector('[role=tablist]');
          const tab = row.querySelector('[role=tab][aria-selected=true]');
          const end = row.getBoundingClientRect().left + row.clientWidth;
          const room = end - tab.getBoundingClientRect().right;
          return room >= -1 && (!row.hasAttribute('data-more')
            || room >= parseFloat(getComputedStyle(row).scrollPaddingInlineEnd) - 1);
        }""",
    )


# The hub's row set to ``spare`` px more (or, below 0, less) than its tabs
# need, scrolled to its start: the fade takes no room, so it neither makes
# a row that fits scroll nor adds to one that does not.
NEAR_FIT = """(spare) => {
  const row = document.querySelector('[role=tablist]');
  row.scrollLeft = 0;
  const tabs = row.querySelectorAll('[role=tab]');
  const need = tabs[tabs.length - 1].getBoundingClientRect().right
    - row.getBoundingClientRect().left;
  row.style.maxWidth = 'none';
  row.style.width = `${Math.ceil(need) + spare}px`;
  return Math.ceil(need) + spare;
}"""
ROW_FIT = """() => {
  const row = document.querySelector('[role=tablist]');
  return {over: row.scrollWidth - row.clientWidth,
          marked: row.hasAttribute('data-more'),
          fade: getComputedStyle(row, '::after').content};
}"""


@pytest.mark.parametrize("spare", [0, 5, 20, 31])
def test_a_tab_row_that_fits_has_no_fade(page, component_origin, spare):
    """A row whose tabs fit with less than the fade's width to spare
    (0–31 px) does not scroll and has no fade over its last tab, so it looks
    as it did before the fade; 10 px too narrow, it scrolls by those 10 px
    alone, with the fade."""
    open_light(page, component_origin, HUB_PLEDGE, 1366)
    eventually(page, MARKED)
    page.evaluate(NEAR_FIT, spare)
    eventually(page, MARKED, False)
    fit = page.evaluate(ROW_FIT)
    assert fit == {"over": 0, "marked": False, "fade": "none"}, fit
    page.evaluate(NEAR_FIT, -10)
    eventually(page, MARKED)
    over = page.evaluate(ROW_FIT)["over"]
    assert 9 <= over <= 11, over


# The fade's colour at its end (the last colour of its gradient) and the
# page's own background, as the browser serialises them.
FADE_END = """() => {
  const row = document.querySelector('[role=tablist]');
  return {image: getComputedStyle(row, '::after').backgroundImage,
          page: getComputedStyle(document.documentElement).backgroundColor};
}"""


def test_the_fade_ends_in_the_pages_colour_in_both_schemes(page, component_origin):
    """The fade runs to the page's own background in the light and the dark
    scheme, so the row's end blends into the page in either."""
    import re

    pages = []
    for scheme in ("light", "dark"):
        open_light(page, component_origin, HUB_PLEDGE, 1366, scheme)
        eventually(page, MARKED)
        found = page.evaluate(FADE_END)
        colours = re.findall(r"rgba?\([^)]*\)", found["image"])
        assert colours and colours[-1] == found["page"], (scheme, found)
        pages.append(found["page"])
    assert pages[0] != pages[1], pages


@WIDTHS
def test_a_filter_select_shows_its_value_whole_with_its_title(
    page, component_origin, width
):
    """Census changes' "How it reaches ParishSoft" shows its chosen
    "Automatic and by hand" whole: the select is at least the words' width
    plus its padding (the arrow's room) and, at 1366 px, no wider than the
    16rem cap (on a phone each field takes the whole row). A value shown
    whole has no title; one cut short has itself as the title, which
    follows a new choice."""
    open_light(page, component_origin, CENSUS, width)
    route = page.locator("#census-route")
    visible(route)
    room = page.evaluate(
        """(select) => {
          const style = getComputedStyle(select);
          const context = document.createElement('canvas').getContext('2d');
          context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
          const value = select.selectedOptions[0].textContent;
          const words = context.measureText(value).width;
          const pad = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight);
          const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
          return {need: words + pad, inside: select.clientWidth,
                  outside: select.offsetWidth, cap: 16 * rem,
                  title: select.getAttribute('title')};
        }""",
        route.element_handle(),
    )
    assert room["need"] <= room["inside"] + 1, room
    assert room["title"] is None, room
    if width == 1366:
        assert room["outside"] <= room["cap"] + 1, room
    # Narrowed until its value is cut, the menu takes the value as its
    # title, and a new choice's.
    route.evaluate(
        "(select) => { select.style.width = '5rem';"
        " window.dispatchEvent(new Event('resize')); }"
    )
    has_attribute(route, "title", "Automatic and by hand")
    route.select_option(label="By hand only")
    has_attribute(route, "title", "By hand only")


# The Stage menu and Apply filters beside it, and the width the menu needs
# for its widest choice with a "9,999" count, in its own font and padding.
STAGE = """() => {
  const select = document.querySelector('#worklist-stage');
  const apply = select.form.querySelector('.filter-actions .btn');
  const style = getComputedStyle(select);
  const context = document.createElement('canvas').getContext('2d');
  context.font = `${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
  const widest = Math.max(...[...select.options].map((option) => context.measureText(
    option.textContent.replace(/\\([0-9,]+\\)$/, '(9,999)')).width));
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
  return {menu: select.getBoundingClientRect().width,
          apply: apply.getBoundingClientRect().left,
          need: widest + parseFloat(style.paddingLeft) + parseFloat(style.paddingRight)
            + select.offsetWidth - select.clientWidth,
          cap: 16 * rem};
}"""
# Every Stage count reworded in place to ``count``, as an answer's
# syncControls rewords them.
REWORD = """(count) => {
  for (const option of document.querySelector('#worklist-stage').options) {
    option.textContent = option.textContent.replace(/\\([0-9,]+\\)$/, `(${count})`);
  }
}"""


def test_the_stage_menu_keeps_its_width_as_its_counts_change(page, component_origin):
    """The worklist's Stage menu reserves the room its widest choice needs
    with a "9,999" count, up to the cap, from the first paint; its counts
    reworded from one digit to four and back move neither the menu's edge
    nor Apply filters beside it (UI-R-011), in every engine (WebKit sizes a
    select by its choices' words)."""
    open_light(page, component_origin, WORKLIST, 1366)
    visible(page.locator("#worklist-stage"))
    before = page.evaluate(STAGE)
    assert before["menu"] >= min(before["need"], before["cap"]) - 1, before
    for count in ("9,876", "3,000,000", "7"):
        page.evaluate(REWORD, count)
        page.evaluate(
            "new Promise((done) =>"
            " requestAnimationFrame(() => requestAnimationFrame(done)))"
        )
        after = page.evaluate(STAGE)
        assert abs(after["menu"] - before["menu"]) < 0.5, (count, before, after)
        assert abs(after["apply"] - before["apply"]) < 0.5, (count, before, after)


def test_the_stage_menus_title_follows_an_answers_counts(page, component_origin):
    """A decision's answer rewords the Stage menu's counts in place; a Stage
    value cut short has the new wording as its title at once (#3423)."""
    open_light(page, component_origin, WORKLIST, 1366)
    stage = page.locator("#worklist-stage")
    visible(stage)
    stage.select_option("to_review")
    stage.evaluate(
        "(select) => { select.style.minWidth = '0'; select.style.width = '4rem';"
        " window.dispatchEvent(new Event('resize')); }"
    )
    has_attribute(stage, "title", "To review (2)")
    fulfil_post_with(
        page, "**" + WORKLIST, component_origin, lambda request: WORKLIST_ACCEPTED
    )
    page.locator('#worklist-row-0 button[data-row-action="accept"]').click()
    dialog = page.locator("#worklist-decide-dialog")
    visible(dialog)
    dialog.get_by_role("button", name="Record").click()
    hidden(dialog)
    has_text(stage.locator("option[value=to_review]"), "To review (1)")
    has_attribute(stage, "title", "To review (1)")


@WIDTHS
def test_a_wide_tables_caption_stays_in_its_box(page, component_origin, width):
    """Live sessions' caption is within its scrolling box and its words
    within the caption, at both widths, and it stays in the box when the
    columns are scrolled to their end on a phone."""
    open_light(page, component_origin, SESSIONS, width)
    caption = page.locator("#sessions-caption")
    visible(caption)
    where = """() => {
      const caption = document.querySelector('#sessions-caption');
      const box = caption.closest('.table-scroll');
      const inside = box.getBoundingClientRect();
      const left = inside.left + box.clientLeft;
      const own = caption.getBoundingClientRect();
      return {start: own.left - left, end: left + box.clientWidth - own.right,
              spill: caption.scrollWidth - caption.clientWidth,
              more: box.scrollWidth - box.clientWidth};
    }"""
    found = page.evaluate(where)
    assert found["start"] >= -1 and found["end"] >= -1, found
    assert found["spill"] <= 1, found
    if width == 320:
        assert found["more"] > 0, found
        page.evaluate(
            "() => { const box = document.querySelector('#sessions-caption')"
            ".closest('.table-scroll'); box.scrollLeft = box.scrollWidth; }"
        )
        eventually(
            page,
            "() => { const box = document.querySelector('#sessions-caption')"
            ".closest('.table-scroll'); return box.scrollLeft > 0; }",
        )
        found = page.evaluate(where)
        assert found["start"] >= -1 and found["end"] >= -1, found
