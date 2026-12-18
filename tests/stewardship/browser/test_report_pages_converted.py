"""The last Parish data pages on the converted base (#3072, A6 slice 4).

A6 of #2420, slice 4: Past campaigns, a latest-data export's page and the
four review worklists' refusal pages stand on admin-page.html in the family
look. Each state here loads no ui-v1.css and draws no classic body, fits
1366 and 320 px with no sideways page scroll and nothing past the page
column (the UI conventions' "Product facts": every page works at 320 px; a
wide table scrolls inside its own region, UI-R-030), passes axe in light and
dark (UI-A-002), and keeps the heading the base draws. Past campaigns keeps
its About panel first after the heading. A refusal page draws one family
notice at its status's level, its icon beside its words (UI-R-025,
UI-R-022). Each page's own layout is read too: Past campaigns' column a
step between its parts, Add an archive file's heading at its panel's top
as This campaign's archive's is, and at 1366 px every column but the last
beside the pinned Remove (its headings wrap between words); the export's
details each a cell, its label over its value; a refusal's way back a step
below its notice. The Review dialog's card lists its figures and notes as
labels beside their values (over them on a phone), and a long file name
with no space in it wraps inside its value. What each page does is held
by its own tests
(``test_past_campaigns.py``, ``test_report_workspace.py``,
``test_live_status_in_place.py``, ``test_refusal_notices.py``).
"""

import pytest

from . import past_campaign_components as past
from . import report_pages_components as pages
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_past_campaigns import choose, dialog_of, review_button
from .waits import styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Each state and its heading: Past campaigns with two years, with none,
# with Review unavailable for an unresolvable year, with the archive
# unavailable and final, and with a file too large; a latest-data export
# queued, waiting behind a named task, failed, ready and locked; and each
# refusal page.
HEADINGS = {
    past.PAGE: "Past campaigns",
    f"{past.PAGE}-empty": "Past campaigns",
    f"{past.PAGE}-year": "Past campaigns",
    f"{past.PAGE}-archive-unavailable": "Past campaigns",
    f"{past.PAGE}-archive-closed": "Past campaigns",
    pages.PAST_TOO_LARGE: "Past campaigns",
    "/report-exact": "Latest-data export",
    pages.EXACT_WAITING: "Latest-data export",
    pages.EXACT_FAILED: "Latest-data export",
    pages.EXACT_READY: "Latest-data export",
    pages.EXACT_LOCKED: "Latest-data export",
} | {path: heading for path, (heading, _level) in pages.REFUSALS.items()}
# What only that state says, so a fixture that stops drawing its state
# fails here rather than passing on a page without it.
SAYS = {
    f"{past.PAGE}-empty": "No past campaigns are imported yet.",
    f"{past.PAGE}-year": "this campaign's year can't be worked out",
    f"{past.PAGE}-archive-unavailable": "no Family has responded yet",
    f"{past.PAGE}-archive-closed": "A final archive of Stewardship 2027",
    pages.PAST_TOO_LARGE: "This file is larger than 20 MB.",
    pages.EXACT_WAITING: "the ParishSoft update",
    pages.EXACT_FAILED: "Calculating this export failed.",
    pages.EXACT_READY: "The export's figures are ready.",
    pages.EXACT_LOCKED: "Other campaign work",
    "/information-error-400-item": "Reload this item",
}
# The level of each family notice a page draws, in order: a refusal page's
# one notice, and the failed and locked export's.
LEVELS = {path: [level] for path, (_heading, level) in pages.REFUSALS.items()} | {
    pages.EXACT_FAILED: ["danger"],
    pages.EXACT_LOCKED: ["danger", "warning"],
}
ICONS = {"warning": "i-warning", "danger": "i-error"}
# The family's steps, in px: a refusal's way back is --s4 below its notice;
# Past campaigns' parts are --s5 apart.
S4, S5 = 16, 20
# The columns of Past campaigns' table that may sit under the pinned Remove
# at 1366 px: only the last, Imported. Its headings no longer wrapped when
# it converted, so three more were hidden there.
UNDER_REMOVE = ["Imported"]

# The page's own layout: whether a classic sheet or body is drawn, whether
# the page scrolls sideways, every element whose right edge passes the page
# column's (outside a table's own scroll box and a closed dialog), the
# heading, whether an About panel follows the page header (past an error
# summary), and each family notice in the page's content, after its header
# and outside a dialog (not the page-wide notices above it, nor the shared
# error summary): its level, its icon, and whether the icon stands beside
# the words. Then each page's own parts, where the page has them: the gaps
# between the visible parts of Past campaigns' column and of a refusal's
# column, each of Past campaigns' panel headings' offset from its panel's
# top, the headings of the table's columns that pass the pinned Actions
# column's left edge (or the scroll box's right edge), and for each of the
# export's details whether it is one cell with its label over its value.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .visually-hidden, dialog'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  // The page's first part after its header, past the error summary (a file
  // too large to review) that the base draws first.
  let after = header.nextElementSibling;
  if (after?.matches('[data-error-summary]')) after = after.nextElementSibling;
  const box = (el) => el.getBoundingClientRect();
  const gaps = (el) => {
    if (!el) return null;
    const kids = [...el.children].filter((kid) => kid.checkVisibility());
    return kids.slice(1)
      .map((kid, i) => Math.round(box(kid).top - box(kids[i]).bottom));
  };
  const offset = (heading) =>
    Math.round(box(heading).top - box(heading.closest('.panel')).top);
  const headings = document.querySelectorAll(
    'main .past-campaigns-page :is(#campaign-archive-heading, #archive-upload > h2)');
  const table = document.querySelector('main .past-campaigns-table');
  let under = null;
  // Read on a wide window only: on a phone the table scrolls, so any column
  // may be under Remove.
  if (table && window.innerWidth >= 1024) {
    const cells = [...table.querySelectorAll('thead th')];
    const scroll = box(table.closest('.table-scroll'));
    const edge = Math.min(box(cells.at(-1)).left, scroll.right);
    under = cells.slice(0, -1).filter((th) => box(th).right > edge + 0.5)
      .map((th) => th.querySelector('.sort-link').firstChild.textContent.trim());
  }
  const facts = document.querySelector('main dl.export-facts');
  return {
    column: gaps(document.querySelector('main .past-campaigns-page')),
    refusal: gaps(document.querySelector('main .refusal-page')),
    // Add an archive file's heading's offset less This campaign's archive's.
    panels: headings.length ? offset(headings[1]) - offset(headings[0]) : null,
    under,
    facts: facts && [...facts.children].map((cell) => {
      const dt = cell.querySelector(':scope > dt');
      const dd = cell.querySelector(':scope > dd');
      return cell.tagName === 'DIV' && Boolean(dt && dd)
        && box(dt).bottom <= box(dd).top + 0.5
        && Math.abs(box(dt).left - box(dd).left) < 0.5;
    }),
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || ''))
      || document.querySelector('.classic-body') !== null,
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    about: after?.matches('details[data-about-page]') ?? false,
    notices: [...document.querySelectorAll(
      'main .page-header ~ .notice, main .page-header ~ * .notice:not(dialog *)')]
      .filter((n) => n.checkVisibility() && !n.matches('[data-error-summary]'))
      .map((n) => {
        const icon = n.querySelector(':scope > svg.icon');
        const body = n.querySelector(':scope > .notice-body');
        return {
          level: n.className.split(' ')[1].replace('notice-', ''),
          icon: icon?.querySelector('use').getAttribute('href').split('#')[1],
          beside: Boolean(icon && body) && box(icon).right <= box(body).left
            && box(icon).top < box(body).bottom && box(body).top < box(icon).bottom,
        };
      }),
  };
}"""


PARTS = ("column", "refusal", "panels", "under", "facts")


def expected_parts(path, width):
    """What LAYOUT reads of the page's own parts at ``width``: Past
    campaigns' three parts a step apart, both panel headings at the same
    offset from their panel's top, and at 1366 px only UNDER_REMOVE under
    Remove where it has a table (LAYOUT does not read a phone's, which
    scrolls); a refusal's ways back a step below the notice and each other;
    the export's seven details each one cell, label over value."""
    parts = dict.fromkeys(PARTS)
    if path.startswith(past.PAGE):
        parts["column"] = [S5, S5]
        parts["panels"] = 0
        if width == 1366 and path != f"{past.PAGE}-empty":
            parts["under"] = UNDER_REMOVE
    if path in pages.REFUSALS:
        ways_back = 2 if path == "/information-error-400-item" else 1
        parts["refusal"] = [S4] * ways_back
    if path.startswith("/report-exact"):
        parts["facts"] = [True] * 7
    return parts


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(HEADINGS))
def test_each_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit (the UI conventions' "Product facts", UI-R-030) and
    UI-A-002 on the converted base: no classic sheet or body, no sideways
    scroll, nothing past the page column, the base's heading (with Past
    campaigns' About panel right after it), each notice at its level with
    its icon beside its words (UI-R-022, UI-R-025), the words only that
    state says, no axe violation and no script error."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    layout = page.evaluate(LAYOUT)
    notices = layout.pop("notices")
    parts = {key: layout.pop(key) for key in PARTS}
    assert parts == expected_parts(path, width)
    assert layout == {
        "classic": False,
        "sideways": False,
        "past": [],
        "heading": HEADINGS[path],
        "about": path.startswith(past.PAGE),
    }
    found = [(n["level"], n["icon"], n["beside"]) for n in notices]
    assert found == [(level, ICONS[level], True) for level in LEVELS.get(path, [])]
    if path in SAYS:
        assert SAYS[path] in page.locator("main").inner_text()
    assert axe_violations(page, axe_source) == []
    assert problems == []


# Each label and value pair of the Review card's two lists: whether the
# label stands beside its value (on one row, before it) or over it (at the
# same left edge), whether the value fits its own box (a long file name
# with no space in it would otherwise run past it, clipped by the dialog),
# and whether the label is bold, as the family's labelled lists are.
CARD = """(dialog) => [...dialog.querySelectorAll('dl.review-figures, dl.review-notes')]
  .flatMap((dl) => [...dl.querySelectorAll(':scope > dt')].map((dt) => {
    const dd = dt.nextElementSibling;
    const [a, b] = [dt.getBoundingClientRect(), dd.getBoundingClientRect()];
    return {
      beside: a.right <= b.left && Math.abs(a.top - b.top) < 1,
      over: a.bottom <= b.top + 0.5 && Math.abs(a.left - b.left) < 0.5,
      fits: dd.scrollWidth <= dd.clientWidth + 1
        && b.right <= dl.getBoundingClientRect().right + 0.5,
      bold: Number(getComputedStyle(dt).fontWeight) >= 600,
    };
  }))"""


@pytest.mark.parametrize("width", [320, 1366])
def test_the_review_card_lists_a_long_file_name_whole(
    page, component_origin, tmp_path, width
):
    """The Review dialog's figures and notes on the converted page (#3072):
    each label beside its value, or over it on a phone, and every value
    inside its own box, so a long file name with no space to break at wraps
    whole rather than being cut off at the dialog's edge (UI-R-030: nothing
    runs past its box)."""
    problems = open_page(page, component_origin, f"{past.PAGE}-long-name", width=width)
    choose(page, tmp_path)
    review_button(page).click()
    dialog = dialog_of(page, "Replace 2025?")
    pairs = dialog.evaluate(CARD)
    # Nine figures, then the five notes (the file's own and the flagged one).
    assert len(pairs) == 14
    place = "beside" if width == 1366 else "over"
    assert [(pair[place], pair["fits"], pair["bold"]) for pair in pairs] == [
        (True, True, True)
    ] * len(pairs)
    name = dialog.locator("dl.review-figures dd").first
    assert name.inner_text().replace("\n", "") == past.LONG_NAME
    assert problems == []
