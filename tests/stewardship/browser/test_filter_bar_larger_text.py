"""Filter bars with larger text on a phone (#3135).

The shared filter bar (stewardship-parts.css) keeps each field at least
12rem wide, which grows with the reader's text size. Its least width is
now capped at the bar's own width, so at 150% and 200% text on a 320 or
375 px phone no converted Admin page with a filter bar scrolls sideways
(UI-A-001: WCAG 2.2 AA's Reflow and Resize text; the UI conventions'
"Desktop first, phone usable"), and at normal text size the cap never
binds, so nothing moves.

One page of each kind of filter bar is checked: the plain bar (Campaign
Family directory, Refused addresses, Ministries' Catalog), Sent mail's
five filters, the two Timelines', System logs' two rows, and Background
work's single filter. At normal text size the review worklist's form and
the financial report's Filters panel grid are checked too, since the
shared Apply filters and Clear filters rule reaches them.
"""

import pytest

from .review_worklist_components import PATH as WORKLIST
from .test_admin_notices import open_page
from .timeline_components import ADMIN as FAMILY_TIMELINE
from .user_timeline_components import PAGE as USER_TIMELINE
from .waits import eventually, styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# One page of each kind, with the class its filter bar carries.
PAGES = {
    "/directory-responses": "filter-bar",
    "/delivery-refusals": "filter-bar",
    "/ministries": "filter-bar",
    "/deliveries": "mail-filters",
    FAMILY_TIMELINE: "timeline-filters",
    USER_TIMELINE: "timeline-filters",
    "/logs-default": "log-fields",
    "/background-states": "filter-bar",
}
# Filter forms with no capped least width that the shared button rule
# (white-space) still reaches: the review worklist's wrapping rows and the
# financial report's Filters panel grid, closed until opened.
OTHER_FORMS = [WORKLIST, "/financial-report"]

# The root font size each larger text gives, from the browser's 16 px.
ROOT_SIZE = {"150%": "24px", "200%": "32px"}

# The reader's larger text, as a browser's text-size setting gives it: the
# root font size is set as soon as the root element exists, before any page
# script runs, so ui-v1.js places Apply and Clear filters (#1776) for the
# text the reader sees rather than for normal text.
LARGER_TEXT = """(() => {
  const set = () => document.documentElement
    && (document.documentElement.style.fontSize = 'SIZE');
  if (!set()) {
    new MutationObserver((_, observer) => set() && observer.disconnect())
      .observe(document, {childList: true});
  }
})();"""

# Whether the page scrolls sideways, whether a filter bar of the page's own
# kind shows, and each shown part of a bar that passes the bar's right edge
# or its panel's.
FIT = """(kind) => {
  const box = (el) => el.getBoundingClientRect();
  const shown = (el) => el.checkVisibility() && box(el).height > 0;
  const name = (el) => `${el.tagName}.${el.className}#${el.id}`;
  const bars = [...document.querySelectorAll('main .filter-bar')].filter(shown);
  return {
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    bars: bars.length > 0 && bars.some((bar) => bar.classList.contains(kind)),
    past: bars.flatMap((bar) => {
      const edge = Math.min(box(bar).right, box(bar.closest('.panel') || bar).right);
      return [...bar.querySelectorAll('*')].filter(shown)
        .filter((el) => box(el).right > edge + 0.5).map(name);
    }).slice(0, 5),
  };
}"""

# The box of every shown part of the filter form and of a Filters panel's
# summary, rounded to a tenth of a pixel.
BOXES = """() => [...document.querySelectorAll(
    'main #table-filters, main #table-filters *, main details.filter-panel > summary,'
    + ' main details.filter-panel > summary *')]
  .filter((el) => el.checkVisibility())
  .map((el) => {
    const r = el.getBoundingClientRect();
    return [r.x, r.y, r.width, r.height].map((v) => Math.round(v * 10) / 10);
  })"""

# The rules as they stood before #3135, put back over the page's own, each
# at its old selector's weight: the fixed least widths, the buttons' words
# kept on one line, the zone note's words kept whole, and a Filters panel's
# summary on one line. The page's CSP (style-src 'self') blocks an inline
# <style>, so they go in through the CSSOM as a constructed sheet, which
# the cascade takes after the page's own. Returned: how many parts of the
# form (the zone note aside) changed their computed least width, and the
# computed values the other old rules set, so the test can tell that the
# old rules took hold.
OLD_RULES = """() => {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`
    .filter-bar > div { min-width: 12rem; }
    .filter-bar.mail-filters > div:not(.hint-row-messages) { min-width: 6.5rem; }
    .filter-bar.mail-filters > div:not(.short):has(> .label-row) { min-width: 7.5rem; }
    .filter-bar.mail-filters > div.short { min-width: 10rem; }
    @media (max-width: 40rem) {
      .page .log-fields > .log-level-choices > label { min-width: 6.25rem; }
    }
    .filter-actions .btn { white-space: nowrap; }
    #table-filters [data-browser-zone-note] { min-width: auto; overflow-wrap: normal; }
    details.filter-panel > summary { flex-wrap: nowrap; }`);
  const form = document.querySelector('main #table-filters');
  // The fields' least widths; the zone note's is checked below by its wrap.
  const parts = [...form.querySelectorAll('*:not([data-browser-zone-note])')];
  const before = parts.map((el) => getComputedStyle(el).minWidth);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  // The distinct computed values of one property over every match.
  const style = (selector, name) => [...new Set([...document.querySelectorAll(selector)]
    .map((el) => getComputedStyle(el)[name]))];
  return {
    widths: parts.filter((el, i) => getComputedStyle(el).minWidth !== before[i]).length,
    buttons: style('main #table-filters .filter-actions .btn', 'whiteSpace'),
    notes: style('main #table-filters [data-browser-zone-note]', 'overflowWrap'),
    summaries: style('main details.filter-panel > summary', 'flexWrap'),
  };
}"""

# ui-v1.js places Apply and Clear filters again (#1776), as after an
# in-place swap, so their place is chosen under the rules now in force;
# then every box is measured, before any other script can move anything.
PLACED_AGAIN = (
    """() => {
  document.querySelector('main #table-filters')
    .dispatchEvent(new CustomEvent('parishkit:swap', {bubbles: true}));
  return ("""
    + BOXES
    + """)();
}"""
)


@pytest.mark.parametrize("font", ["150%", "200%"])
@pytest.mark.parametrize("width", [320, 375])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_larger_text_on_a_phone_never_widens_the_page(
    page, component_origin, path, width, font
):
    """Every field of the filter bar keeps to its bar and panel, and the
    page never scrolls sideways (UI-A-001)."""
    page.add_init_script(LARGER_TEXT.replace("SIZE", font))
    problems = open_page(page, component_origin, path, width=width)
    styled(page)
    assert page.evaluate("document.documentElement.style.fontSize") == font
    # The text really is larger, not only asked to be.
    assert (
        page.evaluate("getComputedStyle(document.documentElement).fontSize")
        == ROOT_SIZE[font]
    )
    assert page.evaluate(FIT, PAGES[path]) == {
        "sideways": False,
        "bars": True,
        "past": [],
    }
    assert problems == []


@pytest.mark.parametrize("width", [320, 375, 1366])
@pytest.mark.parametrize("path", sorted(PAGES) + OTHER_FORMS)
def test_normal_text_lays_the_filter_bar_out_as_before(
    page, component_origin, path, width
):
    """At normal text size the caps and the buttons' wrapping never bind:
    with the old rules put back and the filter pair placed again, every
    part of every filter form keeps its exact box."""
    problems = open_page(page, component_origin, path, width=width)
    styled(page)
    # A closed Filters panel is opened, and its pair placed once shown.
    summary = page.locator("details[data-filter-panel]:not([open]) > summary")
    if summary.count():
        summary.click()
    eventually(
        page,
        "Boolean(document.querySelector('#table-filters .filter-actions')"
        "?.dataset.filterPlace)",
    )
    now = page.evaluate(BOXES)
    assert now
    applied = page.evaluate(OLD_RULES)
    # The old rules took hold: every bar's least widths changed (the other
    # forms have none), and the buttons, notes and summaries read as before.
    assert (applied["widths"] > 0) == (path in PAGES), applied
    assert applied["buttons"] == ["nowrap"], applied
    assert applied["notes"] in ([], ["normal"]), applied
    assert applied["summaries"] in ([], ["nowrap"]), applied
    assert page.evaluate(PLACED_AGAIN) == now
    assert problems == []
