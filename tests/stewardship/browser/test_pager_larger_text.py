"""The shared table navigator with larger text on a phone (#3210).

At 150% and 200% text on a 320 or 375 px phone the navigator's parts keep
to its panel (UI-A-001: WCAG 2.2 AA's Reflow and Resize text; the UI
conventions' "Desktop first, phone usable"): "Page N of M" takes the line
under the count whole rather than break after "Page N", and "Rows per
page" and "Page" put their field under their words when both do not fit
one line. Where the count and "Page N of M" do not share a line (larger
text, or a long count in a narrow window) "Page N of M" moves whole to the
next line, but the line keeps its height, so nothing below the navigator
moves (UI-R-011). With short counts at normal text size neither rule binds
and every part keeps its exact box.

Three paged tables stand for them all: a user's Timeline, whose panel has
its own padding, Ministries' Catalog, inside its tabs, and Background
work. The navigator is one template and one set of rules for every table.
"""

import pytest

from .in_place_components import BACKGROUND_LONG, BACKGROUND_THOUSANDS
from .test_admin_notices import open_page
from .user_timeline_components import PAGE as USER_TIMELINE
from .waits import styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

PAGES = [USER_TIMELINE, "/ministries-long", BACKGROUND_LONG]

# The root font size each larger text gives, from the browser's 16 px.
ROOT_SIZE = {"150%": "24px", "200%": "32px"}

# The reader's larger text, as a browser's text-size setting gives it: the
# root font size is set as soon as the root element exists, before any page
# script runs (as in test_filter_bar_larger_text.py, #3135).
LARGER_TEXT = """(() => {
  const set = () => document.documentElement
    && (document.documentElement.style.fontSize = 'SIZE');
  if (!set()) {
    new MutationObserver((_, observer) => set() && observer.disconnect())
      .observe(document, {childList: true});
  }
})();"""

# For every shown navigator: each shown part of it that passes the
# navigator's own right edge, its panel's or the window's, and how many
# lines "Page N of M" takes. For the page: whether it scrolls sideways,
# and each shown element past the window's edge that no scrolling or
# clipping box holds, with whether it is part of a filter bar (whose own
# fix is #3135's).
FIT = """() => {
  const box = (el) => el.getBoundingClientRect();
  const shown = (el) => el.checkVisibility() && box(el).height > 0;
  const name = (el) => `${el.tagName}.${el.className}`;
  const width = document.documentElement.clientWidth;
  // Whether a box between the element and the page scrolls or clips it.
  const held = (el) => {
    for (let up = el.parentElement; up && up !== document.body; up = up.parentElement) {
      if (getComputedStyle(up).overflowX !== 'visible') return true;
    }
    return false;
  };
  const lines = (el) => {
    const range = document.createRange();
    range.selectNodeContents(el);
    return new Set([...range.getClientRects()].map((r) => Math.round(r.top))).size;
  };
  const navs = [...document.querySelectorAll('main .table-nav')].filter(shown);
  return {
    navs: navs.length,
    past: navs.flatMap((nav) => {
      const panel = nav.closest('.panel') || nav.parentElement;
      const edge = Math.min(box(nav).right, box(panel).right, width);
      return [nav, ...nav.querySelectorAll('*')].filter(shown)
        .filter((el) => box(el).right > edge + 0.5).map(name);
    }).slice(0, 5),
    positions: navs.map((nav) => lines(nav.querySelector('[data-page-position]'))),
    sideways: document.documentElement.scrollWidth > width,
    wide: [...document.querySelectorAll('body *')].filter(shown)
      .filter((el) => box(el).right > width + 0.5 && !held(el))
      .map((el) => [name(el), Boolean(el.closest('.filter-bar'))]),
  };
}"""

# The box of every shown part of every navigator, rounded to a tenth of a
# pixel. "Page N of M" is measured by its words, since an inline box is
# only as tall as its font and an inline block as tall as its line: the
# words show where it sits, and they move only if the layout does.
BOXES = """() => [...document.querySelectorAll('main .table-nav, main .table-nav *')]
  .filter((el) => el.checkVisibility())
  .map((el) => {
    const words = document.createRange();
    words.selectNodeContents(el);
    const r = (el.matches('[data-page-position]') ? words : el).getBoundingClientRect();
    return [r.x, r.y, r.width, r.height].map((v) => Math.round(v * 10) / 10);
  })"""

# The rules as they stood before #3210, put back over the page's own at
# their selectors' weight: the page position inline, and each label's words
# and field kept on one line. The page's CSP (style-src 'self') blocks an
# inline <style>, so they go in through the CSSOM as a constructed sheet,
# which the cascade takes after the page's own. Returned: the computed
# values they set, so the test can tell that they took hold.
OLD_RULES = """() => {
  const sheet = new CSSStyleSheet();
  sheet.replaceSync(`
    .table-count [data-page-position] { display: inline; }
    .table-nav label { flex-wrap: nowrap; }`);
  document.adoptedStyleSheets = [...document.adoptedStyleSheets, sheet];
  // The distinct computed values of one property over every match.
  const style = (selector, name) => [...new Set([...document.querySelectorAll(selector)]
    .map((el) => getComputedStyle(el)[name]))];
  return {
    positions: style('main .table-count [data-page-position]', 'display'),
    labels: style('main .table-nav label', 'flexWrap'),
  };
}"""


@pytest.mark.parametrize("font", ["150%", "200%"])
@pytest.mark.parametrize("width", [320, 375])
@pytest.mark.parametrize("path", PAGES)
def test_larger_text_on_a_phone_keeps_the_navigator_in_its_panel(
    page, component_origin, path, width, font
):
    """Every part of both navigators keeps to the navigator, its panel and
    the window, "Page N of M" takes one line, and nothing but a filter bar
    (#3135) widens the page (UI-A-001)."""
    page.add_init_script(LARGER_TEXT.replace("SIZE", font))
    problems = open_page(page, component_origin, path, width=width)
    styled(page)
    # The text really is larger, not only asked to be.
    assert (
        page.evaluate("getComputedStyle(document.documentElement).fontSize")
        == ROOT_SIZE[font]
    )
    fit = page.evaluate(FIT)
    assert fit["navs"] == 2, fit
    assert fit["past"] == [], fit
    assert fit["positions"] == [1, 1], fit
    # Anything past the window's edge is a filter bar's, which #3135 fixes;
    # with nothing past it the page does not scroll sideways. TODO: this
    # exemption exists only until PR #3213 (#3135) is merged; then tighten
    # it to no sideways scroll at all (fit["wide"] == [] and
    # not fit["sideways"]).
    assert all(in_bar for _, in_bar in fit["wide"]), fit
    assert fit["sideways"] == bool(fit["wide"]), fit
    assert problems == []


@pytest.mark.parametrize("width", [320, 375, 1366])
@pytest.mark.parametrize("path", PAGES)
def test_normal_text_lays_the_navigator_out_as_before(
    page, component_origin, path, width
):
    """At normal text size, with these short counts, the new rules never
    bind: with the old ones put back, every part of both navigators keeps
    its exact box."""
    problems = open_page(page, component_origin, path, width=width)
    styled(page)
    now = page.evaluate(BOXES)
    assert len(now) > 10
    assert page.evaluate(OLD_RULES) == {
        "positions": ["inline"],
        "labels": ["nowrap"],
    }
    assert page.evaluate(BOXES) == now
    assert problems == []


# Where each shown navigator ends: the line above the table, so a change in
# its height moves everything under it.
BOTTOMS = """() => [...document.querySelectorAll('main .table-nav')]
  .filter((el) => el.checkVisibility())
  .map((el) => Math.round(el.getBoundingClientRect().bottom * 10) / 10)"""


@pytest.mark.parametrize("width", [320, 375])
def test_a_long_count_at_normal_text_moves_nothing_below(page, component_origin, width):
    """With a count of thousands at normal text size "Page N of M" may take
    the next line whole, but the navigator ends where it did with the old
    rules, so nothing below it moves (UI-R-011)."""
    problems = open_page(page, component_origin, BACKGROUND_THOUSANDS, width=width)
    styled(page)
    fit = page.evaluate(FIT)
    assert fit["navs"] == 2, fit
    assert fit["past"] == [], fit
    assert fit["positions"] == [1, 1], fit
    now = page.evaluate(BOTTOMS)
    assert len(now) == 2
    assert page.evaluate(OLD_RULES) == {
        "positions": ["inline"],
        "labels": ["nowrap"],
    }
    assert page.evaluate(BOTTOMS) == now
    assert problems == []
