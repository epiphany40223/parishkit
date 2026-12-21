"""Disclosures, link cards and stat tiles look the same on every Admin page
(#2804, step 7).

Each was drawn by more than one page group's sheet. The shared sheet draws
each once now, so pages of different groups give the same readings, and
those are the ones the UX conventions ask for.
"""

import pytest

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
    "/ministry-requests-entry",
    "/go-live",
    "/backup-set-up",
)
# Each shown disclosure, whatever its class: its summary's words and height,
# whether the browser's own marker could show, how far the summary moves as
# it opens, and its chevron closed and open: its content, its width in rem,
# its line and the way it is turned (the sign of the sine).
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
    const found = {words: summary.textContent.trim(),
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
    its summary is a 24 px target at least (UI-A-004). On a phone with
    doubled text, where the words wrap, the chevron keeps its size. Those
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
