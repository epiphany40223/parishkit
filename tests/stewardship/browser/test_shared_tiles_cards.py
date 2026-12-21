"""Disclosures, link cards, stat tiles, the Review work split and a chart's
Exact values look the same on every Admin page (#2804, step 7).

Each was drawn by more than one page group's sheet. The shared sheet draws
each once now, so pages of different groups give the same readings, and
those are the ones the UX conventions ask for, or, where they did not
settle it, the ones the Administrator picked (2026-12-21): every
disclosure's words at 14 px, a tile's value on a 32 px line, Home's link
cards on My review work too, the One at a time pane's lines 8 px apart,
and the Reports pages' Exact values table on a saved report.
"""

import pytest

from .keyboard import tab_to_next, tab_to_previous
from .review_wizard_components import GREYED_CARD_PATH
from .review_work_components import HOME_GREYED_PATH, HOME_PATH
from .review_work_components import PATH as MY_REVIEW_WORK
from .test_filter_bar_larger_text import LARGER_TEXT, ROOT_SIZE
from .user_components import EMAILS_TAB, LIST
from .waits import painted, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The Users page, where "See the email" shows once Email selected's review
# opens (``leader_sample``).
USERS_SAMPLE = LIST + EMAILS_TAB
# A page with each disclosure that showed the browser's own triangle: the
# Mail queue's sample, Share options' words, an email's plain-text version,
# the schedule preview's days, Automation's help, Setup's backup panel and
# the Users page's sample.
WERE_TRIANGLES = (
    "/mail-queue-rest/preview",
    "/share-table",
    "/content-history-email",
    "/refresh-schedule",
    "/automation-notices-page",
    "/setup-backup-local",
    USERS_SAMPLE,
)
# One page of each group that drew the chevron itself, and one that did not.
DISCLOSURES = (
    *WERE_TRIANGLES,
    "/hub-actions",
    "/logs",
    "/campaign-comparison",
    "/directory-responses",
    "/delivery-delivered-refused",
    "/report-email-copy",
    "/report-emails",
    "/ministry-requests-entry",
    "/go-live",
    "/backup-set-up",
)
# Each shown disclosure, whatever its class: its id, its summary's words,
# their size in rem and its height, whether the browser's own marker could
# show, how far the summary moves as it opens, and its chevron closed and
# open: its content, its width in rem, its line and the way it is turned
# (the sign of the sine).
CHEVRONS = """() => [...document.querySelectorAll('main details, dialog details')]
  .filter((node) => node.querySelector(':scope > summary').checkVisibility())
  .map((node) => {
    const summary = node.querySelector(':scope > summary');
    const was = node.open;
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    const read = (open) => {
      node.open = open;
      const mark = getComputedStyle(summary, '::before');
      return [mark.content, parseFloat(mark.width) / rem, mark.borderRightWidth,
        Math.sign(new DOMMatrix(mark.transform).b)];
    };
    const top = () => summary.getBoundingClientRect().top;
    const found = {id: node.id, words: summary.textContent.trim(),
      size: parseFloat(getComputedStyle(summary).fontSize) / rem,
      height: summary.getBoundingClientRect().height,
      marker: getComputedStyle(summary).display === 'list-item',
      closed: read(false), moved: -top(), open: read(true)};
    found.moved += top();
    node.open = was;
    return found;
  })"""


def opened(page, origin, path, width=1366, size="100%", scheme="light"):
    """Open one component page at a width, a text size and a colour scheme."""
    if size != "100%":
        page.add_init_script(LARGER_TEXT.replace("SIZE", ROOT_SIZE[size]))
    page.emulate_media(color_scheme=scheme)
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)
    painted(page)


def leader_sample(page):
    """Users: tick a leader and open Email selected's review, whose
    "See the email" is the disclosure."""
    page.locator("#emails-table").get_by_role(
        "checkbox", name="Select Leader, Lee (leader@example.org)"
    ).check()
    page.get_by_role("button", name="Email selected").click()
    dialog = page.get_by_role("dialog", name="Email 2 Ministry leaders?")
    visible(dialog.locator("details.email-sample > summary"))


@pytest.mark.parametrize("width, size", [(1366, "100%"), (320, "200%")])
def test_every_disclosure_draws_the_one_chevron(page, component_origin, width, size):
    """On each group's pages a disclosure has the same chevron, which turns
    from sideways to down as it opens, in place of the browser's marker, and
    its summary is a 24 px target at least (UI-A-004). Its words are 14 px
    (.875rem) on every page, the Mail pages' and Campaign comparison's Data
    notes too (the Administrator, 2026-12-21, #2804), and keep that size in
    rem with doubled text. On a phone with doubled text, where the words
    wrap, the chevron keeps its size. Those
    that showed the browser's triangle stay put as they open (UI-R-011),
    but for the Users page's sample: its review holds its body's height on
    the summary's click (data-keep-dialog-height), which opening it from
    a script skips; test_leader_import_then_email.py clicks the same
    sample and finds the dialog's buttons stay put."""
    failures = []
    for path in DISCLOSURES:
        opened(page, component_origin, path, width, size)
        if path == USERS_SAMPLE:
            leader_sample(page)
        found = page.evaluate(CHEVRONS)
        failures += [] if found else [(path, "no disclosure")]
        for each in found:
            # .4rem, within a hundredth: engines round a laid-out width (to
            # 1/64 px in WebKit), and a chevron that shrinks loses far more.
            closed, opens = each["closed"], each["open"]
            wrong_size = any(abs(mark[1] - 0.4) > 0.004 for mark in (closed, opens))
            if (
                wrong_size
                or [closed[0], *closed[2:]] != ['""', "2px", -1]
                or [opens[0], *opens[2:]] != ['""', "2px", 1]
                or each["marker"]
                or each["height"] < 23.9
                or abs(each["size"] - 0.875) > 0.001
                or (
                    path in WERE_TRIANGLES
                    and path != USERS_SAMPLE
                    and abs(each["moved"]) > 0.5
                )
            ):
                failures.append((path, each))
    assert failures == []


# Each shown card's class list, its start edge and its other edges' width.
EDGES = """() => [...document.querySelectorAll('main .link-card')]
  .filter((node) => node.checkVisibility()).map((node) => {
    const style = getComputedStyle(node);
    return [[...node.classList], style.borderInlineStartWidth,
      style.borderInlineStartColor, style.borderInlineEndWidth];
  })"""
# A colour token as the browser computes it.
TOKEN = """(name) => {
  const node = document.createElement('span');
  node.style.color = `var(${name})`;
  document.querySelector('main .page').append(node);
  const colour = getComputedStyle(node).color;
  node.remove();
  return colour;
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_every_link_card_has_the_start_bar(page, component_origin, scheme):
    """A card's start bar says its count's state on Home and on My review
    work alike: warning above zero, the accent at zero, plain without a
    count (UX conventions, "Overview pages")."""
    failures, states = [], set()
    for path in ("/home-next-steps", "/review-work-home", "/review-work"):
        opened(page, component_origin, path, scheme=scheme)
        warning, accent, plain = (
            page.evaluate(TOKEN, name)
            for name in ("--warning-border", "--accent", "--border")
        )
        cards = page.evaluate(EDGES)
        failures += [] if cards else [(path, "no card")]
        for classes, width, colour, end in cards:
            if "link-card-attention" in classes:
                state, expected = "waiting", warning
            elif "link-card-clear" in classes:
                state, expected = "clear", accent
            else:
                state, expected = "plain", plain
            states.add((path, state))
            if [width, colour, end] != ["4px", expected, "1px"]:
                failures.append((path, classes, width, colour, end))
    assert failures == []
    assert {state for path, state in states if path == "/review-work"} == {
        "waiting",
        "clear",
        "plain",
    }


# Rows of tiles off the Reports pages, and one on them.
TILES = (
    "/mail-queue",
    "/daily-digest",
    "/daily-digest-comparison",
    "/report-email-copy",
    "/campaign-comparison",
)
# The longest value of each StatTile.fit size: 7, 9, 13 and 17 characters.
LONGEST_VALUES = ("$200.00", "$9,999.99", "$9,999,999.99", "$9,999,999,999.99")
# Puts ``text`` (at its StatTile.fit size) in every shown tile; returns, for
# each row, how many tiles each line holds, how many values run past their
# tile or onto a second line, and the values' text size in rem.
ROWS = """([text, fit]) => [...document.querySelectorAll('main .stat-tiles')]
  .filter((row) => row.checkVisibility()).map((row) => {
    const lines = new Map();
    const values = [...row.children].map((tile) => {
      const value = tile.querySelector('.stat-value');
      value.textContent = text;
      value.className = ('stat-value ' + fit).trim();
      return [tile, value];
    });
    const past = values.map(([tile, value]) => {
      const box = tile.getBoundingClientRect();
      const top = Math.round(box.top);
      lines.set(top, (lines.get(top) || 0) + 1);
      const range = document.createRange();
      range.selectNodeContents(value);
      const drawn = range.getBoundingClientRect();
      const count = new Set([...range.getClientRects()]
        .map((rect) => Math.round(rect.top))).size;
      return count > 1 || drawn.left < box.left - 0.5
        || drawn.right > box.right + 0.5;
    });
    const px = (node) => parseFloat(getComputedStyle(node).fontSize);
    return {lines: [...lines.values()], past: past.filter(Boolean).length,
      size: px(values[0][1]) / px(document.documentElement)};
  })"""


@pytest.mark.parametrize("size", ["100%", "200%"])
@pytest.mark.parametrize("width", [320, 1280])
def test_every_row_of_tiles_fits_and_balances(page, component_origin, width, size):
    """A value of every length stays on one line inside its tile on every
    page, at normal and doubled text, and four or five tiles never leave one
    alone on a line (UX conventions, "Stat tiles"). A short value, which fits
    a phone with doubled text at three quarters of a rem, is never smaller."""
    from parishkit.stewardship.web.stat_tiles import StatTile

    failures = []
    for path in TILES:
        opened(page, component_origin, path, width, size)
        for text in LONGEST_VALUES:
            fit = StatTile(key="probe", label="Probe", text=text).fit
            rows = page.evaluate(ROWS, [text, fit])
            failures += [] if rows else [(path, "no tiles")]
            for row in rows:
                lines = row["lines"]
                alone = sum(lines) in (4, 5) and max(lines) > 1 and min(lines) == 1
                small = text == LONGEST_VALUES[0] and row["size"] < 0.745
                if row["past"] or alone or small:
                    failures.append((path, text, row))
    assert failures == []


# Each shown tile value's line height in rem, and for an unknown value's "i"
# its top and bottom against its value's line in px (negative when it runs
# out of it).
VALUE_LINES = """() => [...document.querySelectorAll('main .stat-value')]
  .filter((value) => value.checkVisibility()).map((value) => {
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
    const line = value.getBoundingClientRect();
    const tip = value.querySelector('.tip-toggle');
    const button = tip && tip.getBoundingClientRect();
    return {height: line.height / rem,
      tip: button && [button.top - line.top, line.bottom - button.bottom]};
  })"""


@pytest.mark.parametrize("width, size", [(1366, "100%"), (320, "200%")])
def test_a_values_line_is_32px_on_every_page(page, component_origin, width, size):
    """A tile's value line is 2rem (32 px at normal text) on every page, the
    Reports pages' included, whose 2.1rem went (the Administrator,
    2026-12-21, #2804), on a laptop and on a phone with doubled text; an
    unknown value's "i" stays inside that line."""
    failures, tips = [], 0
    for path in (*TILES, "/participation-unknown"):
        opened(page, component_origin, path, width, size)
        values = page.evaluate(VALUE_LINES)
        failures += [] if values else [(path, "no tiles")]
        for value in values:
            tips += bool(value["tip"])
            inside = not value["tip"] or min(value["tip"]) >= -0.5
            if abs(value["height"] - 2) > 0.03 or not inside:
                failures.append((path, value))
    assert failures == []
    assert tips


# Each shown card's count: whether it is on My review work's stream panels
# (.review-work), its text size and its line height.
COUNTS = """() => [...document.querySelectorAll('main .link-card-count')]
  .filter((count) => count.checkVisibility()).map((count) => {
    const style = getComputedStyle(count);
    return [count.closest('.review-work') !== null, style.fontSize,
      style.lineHeight];
  })"""
# Each shown greyed card's background colour.
GREYED = """() => [...document.querySelectorAll('main .link-card-off')]
  .filter((card) => card.checkVisibility())
  .map((card) => getComputedStyle(card).backgroundColor)"""


def test_my_review_works_cards_are_homes(page, component_origin):
    """My review work's cards take Home's look (the Administrator,
    2026-12-21, #2804; UX conventions, "Overview pages"): the large count
    (24 px), on a 30 px line there so the page still ends within a 1366 x 768
    window, Home's 32 px; a greyed card on the card's own surface, not
    tinted; and a card's name underlined on keyboard focus, on both pages."""
    failures = []
    for path in (HOME_PATH, MY_REVIEW_WORK):
        opened(page, component_origin, path)
        counts = page.evaluate(COUNTS)
        failures += [] if counts else [(path, "no count")]
        for mine, size, line in counts:
            if [size, line] != ["24px", "30px" if mine else "32px"]:
                failures.append((path, mine, size, line))
        assert (path, any(mine for mine, _, _ in counts)) == (
            path,
            path == MY_REVIEW_WORK,
        )
    greyed = []
    for path in (MY_REVIEW_WORK, GREYED_CARD_PATH):
        opened(page, component_origin, path)
        surface = page.evaluate(TOKEN, "--surface")
        found = page.evaluate(GREYED)
        greyed += found
        failures += [(path, colour) for colour in found if colour != surface]
    assert failures == []
    assert greyed
    for path in (HOME_PATH, MY_REVIEW_WORK):
        opened(page, component_origin, path)
        page.mouse.move(0, 0)
        link = page.locator("main .link-card > a:first-child").first
        # Reached with the keyboard, so it matches :focus-visible in every
        # engine: back one control and on again.
        link.focus()
        tab_to_previous(page)
        tab_to_next(page)
        assert link.evaluate("(node) => node === document.activeElement"), path
        line = link.locator(".link-card-label").evaluate(
            "(node) => getComputedStyle(node).textDecorationLine"
        )
        assert (path, line) == (path, "underline")


# The One at a time pane's label and line: the room between them and each
# one's line height, in px.
PANE_LINES = """() => {
  const text = document.querySelector('main .review-work-wizard-text');
  const [label, line] = text.children;
  return {gap: line.getBoundingClientRect().top
      - label.getBoundingClientRect().bottom,
    label: parseFloat(getComputedStyle(label).lineHeight),
    line: parseFloat(getComputedStyle(line).lineHeight)};
}"""
# A greyed pane's reason, in place of its button: its text size and line
# height, in px.
PANE_REASON = """() => {
  const style = getComputedStyle(
    document.querySelector('main [data-review-wizard-reason]'));
  return [parseFloat(style.fontSize), parseFloat(style.lineHeight)];
}"""


def test_the_one_at_a_time_panes_lines_are_8px_apart(page, component_origin):
    """On Home and My review work alike the pane's label and its line are
    8 px apart, with My review work's line heights: the line 1.45 times its
    14 px (the Administrator, 2026-12-21, #2804). A greyed pane's reason
    takes the same 1.45 on both pages too, where Home's once inherited the
    page's."""
    found = {}
    for path in (HOME_PATH, MY_REVIEW_WORK):
        opened(page, component_origin, path)
        found[path] = page.evaluate(PANE_LINES)
    for path, lines in found.items():
        assert abs(lines["gap"] - 8) <= 0.5, (path, lines)
        assert abs(lines["line"] - 14 * 1.45) <= 0.05, (path, lines)
    assert found[HOME_PATH]["label"] == found[MY_REVIEW_WORK]["label"]
    for path in (HOME_GREYED_PATH, GREYED_CARD_PATH):
        opened(page, component_origin, path)
        size, line = page.evaluate(PANE_REASON)
        assert (path, size) == (path, 14)
        assert abs(line - 14 * 1.45) <= 0.05, (path, line)


# A Reports page's charts and two saved reports' (a saved daily report and
# a report email's copy).
REPORTS_CHARTS = ("/campaign-comparison",)
SAVED_CHARTS = ("/daily-digest-comparison", "/report-email-copy")
# Each shown Exact values table, opened: the room above its box, and each
# distinct look of its cells (padding top, bottom, left and right, white
# space and vertical alignment), lengths in rem to three places.
EXACT_VALUES = """() => [...document.querySelectorAll('main details.chart-table')]
  .filter((node) => node.querySelector(':scope > summary').checkVisibility())
  .map((node) => {
    const px = parseFloat(getComputedStyle(document.documentElement).fontSize);
    const rem = (length) => Math.round(parseFloat(length) / px * 1000) / 1000;
    node.open = true;
    const box = node.querySelector(':scope > .table-scroll');
    const looks = [...box.querySelectorAll('th, td')].map((cell) => {
      const style = getComputedStyle(cell);
      return [rem(style.paddingTop), rem(style.paddingBottom),
        rem(style.paddingLeft), rem(style.paddingRight), style.whiteSpace,
        style.verticalAlign].join(' ');
    });
    return {room: rem(getComputedStyle(box).marginTop),
      looks: [...new Set(looks)]};
  })"""


@pytest.mark.parametrize("width, size", [(1366, "100%"), (320, "200%")])
def test_exact_values_look_the_same_on_a_saved_report(
    page, component_origin, width, size
):
    """A chart's Exact values table has the Reports pages' look on a saved
    report too (the Administrator, 2026-12-21, #2804), on a laptop and on a
    phone with doubled text: .5rem (8 px at normal text) under its line,
    cells with .5rem above and below and 1rem at each side, each value on
    one line and at its cell's top."""
    failures, seen = [], set()
    for path in (*REPORTS_CHARTS, *SAVED_CHARTS):
        opened(page, component_origin, path, width, size)
        for table in page.evaluate(EXACT_VALUES):
            seen.add(path in SAVED_CHARTS)
            if table != {"room": 0.5, "looks": ["0.5 0.5 1 1 nowrap top"]}:
                failures.append((path, table))
    assert failures == []
    assert seen == {False, True}
