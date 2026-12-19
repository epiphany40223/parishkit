"""Home's and My review work's cards and buttons across engines, widths and
colour schemes (#3418, from the #3078 review's finding A-03).

A link card's name never splits a word (UI-R-021): a narrow card stacks
its count under its name instead, and the counts of a row of cards share a
top. The One at a time pane is an ordinary panel whose one primary button
keeps its label on one line beside the tables, and may wrap between words
when stacked, so enlarged text never scrolls a phone's page sideways; nor
do a Ministry leader's step headings and Step 1's download buttons
(#3447). A Ministry leader's Step 2 has one primary button, Review one
at a time's, and none while nothing waits, which each choice then says in
words (UI-R-020); a count reaching zero in place moves nothing.
"""

import pytest

from .home_steps_components import CLOSED_PATH
from .review_work_components import HOME_PATH, LEADER_EMPTY_PATH, LEADER_PATH, PATH
from .test_family_response import expect
from .waits import same_place

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
WIDTHS = [1366, 768, 320]
# The cards' widths also at 1280 and 1024, where Home's and Staff's cards
# come nearest the width that stacks them (#3418).
CARD_WIDTHS = [1366, 1280, 1024, 768, 320]
SCHEMES = ["light", "dark"]
AXE = """async () => (await axe.run(document, {
  runOnly: {type: 'tag', values: ['wcag2a','wcag2aa','wcag21aa','wcag22aa']}
})).violations.map(({id,impact}) => ({id,impact}))"""
# Every word of each card's name, stages and count: a word drawn on two
# lines is split, one reaching past its card's edge has run out of it, and
# one of the name's words over the count overlaps it. Returns the
# problems found, empty when there are none.
CARD_WORDS = """() => {
  const problems = [];
  const words = node => {
    const found = [];
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    for (let text = walker.nextNode(); text; text = walker.nextNode()) {
      for (const match of text.data.matchAll(/\\S+/g)) {
        const range = document.createRange();
        range.setStart(text, match.index);
        range.setEnd(text, match.index + match[0].length);
        found.push([match[0], range]);
      }
    }
    return found;
  };
  const overlaps = (a, b) => a.left < b.right - 0.5 && b.left < a.right - 0.5
    && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5;
  for (const card of document.querySelectorAll('[data-link-card]')) {
    const edge = card.getBoundingClientRect();
    const count = card.querySelector('.link-card-count');
    const parts = card.querySelectorAll(
      '.link-card-label, .link-card-count, .link-card > a > .link-card-note');
    for (const part of parts) {
      for (const [word, range] of words(part)) {
        const lines = new Set([...range.getClientRects()]
          .filter(r => r.width > 0).map(r => Math.round(r.top)));
        if (lines.size > 1) problems.push(`split: ${word}`);
        const box = range.getBoundingClientRect();
        if (box.left < edge.left - 0.5 || box.right > edge.right + 0.5) {
          problems.push(`outside its card: ${word}`);
        }
        if (count && part.classList.contains('link-card-label')
            && overlaps(box, count.getBoundingClientRect())) {
          problems.push(`over the count: ${word}`);
        }
      }
    }
  }
  return problems;
}"""
# The cards of each grid row, grouped by their top, as lists of their
# counts' tops: a row whose counts' tops differ reads ragged.
COUNT_TOPS = """() => {
  const lists = new Map();
  for (const card of document.querySelectorAll('[data-link-card]')) {
    const count = card.querySelector('.link-card-count');
    if (!count) continue;
    const rows = lists.get(card.parentElement) || new Map();
    lists.set(card.parentElement, rows);
    const top = Math.round(card.getBoundingClientRect().top);
    rows.set(top, [...(rows.get(top) || []), count.getBoundingClientRect().top]);
  }
  return [...lists.values()].flatMap(rows => [...rows.values()]);
}"""
# The distinct line tops of an element's text: one entry is one line.
LINES = """node => {
  const range = document.createRange();
  range.selectNodeContents(node);
  return new Set([...range.getClientRects()].filter(r => r.width > 0)
    .map(r => Math.round(r.top))).size;
}"""
# The boxes of the One at a time pane, its button and every card, in page
# coordinates, to check that hovering or focusing the button moves nothing.
BOXES = """() => [...document.querySelectorAll(
  '[data-review-wizard-card], [data-review-wizard-link], [data-link-card]'
)].map(node => {
  const r = node.getBoundingClientRect();
  return [r.x + scrollX, r.y + scrollY, r.width, r.height];
})"""


def _open(page, origin, path, width, scheme):
    """Open ``path`` at ``width`` in ``scheme``, its own fonts loaded."""
    page.set_viewport_size({"width": width, "height": 768})
    page.emulate_media(color_scheme=scheme)
    page.goto(origin + path)
    # Measure with the page's own fonts, not a fallback still showing.
    page.evaluate("document.fonts.ready.then(() => true)")


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", CARD_WIDTHS)
@pytest.mark.parametrize("path", [HOME_PATH, PATH, CLOSED_PATH])
def test_card_names_never_split_a_word(
    page, component_origin, axe_source, path, width, scheme
):
    """On Home's Review work and Next steps and on Staff's My review work, no
    card splits a word of its name or runs past its edge, and no name runs
    over its count: a narrow card drops its count under its name. No
    sideways scroll, and the page is axe-clean in either scheme."""
    _open(page, component_origin, path, width, scheme)
    expect(page.locator("[data-link-card]").first).to_be_visible()
    assert page.evaluate(CARD_WORDS) == []
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("width", CARD_WIDTHS)
@pytest.mark.parametrize("path", [HOME_PATH, PATH, CLOSED_PATH])
def test_counts_in_a_row_of_cards_share_a_top(page, component_origin, path, width):
    """However many lines their names take, the counts of one row of cards
    start at the same height, wide cards and narrow stacked ones alike, so
    the row reads as one line of figures."""
    _open(page, component_origin, path, width, "light")
    expect(page.locator("[data-link-card]").first).to_be_visible()
    rows = page.evaluate(COUNT_TOPS)
    assert rows
    for tops in rows:
        assert max(tops) - min(tops) < 0.5, tops


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
def test_each_area_has_one_primary_button(page, component_origin, width, scheme):
    """Home's Review work and Staff's My review work have one primary
    button, the pane's Review one at a time; a leader's Step 2 has one,
    Review one at a time's, with Review in bulk's secondary at the same
    size, and Step 1's downloads none (UI-R-020)."""
    _open(page, component_origin, HOME_PATH, width, scheme)
    primary = page.get_by_role("region", name="Review work").locator(".btn-primary")
    expect(primary).to_have_count(1)
    expect(primary).to_have_text("Review one at a time")
    _open(page, component_origin, PATH, width, scheme)
    # The page's review work: the pane and the stream panels.
    primary = page.locator(".review-work-split .btn-primary")
    expect(primary).to_have_count(1)
    expect(primary).to_have_text("Review one at a time")
    _open(page, component_origin, LEADER_PATH, width, scheme)
    expect(page.locator("[data-leader-step='1'] .btn-primary")).to_have_count(0)
    step = page.locator("[data-leader-step='2']")
    expect(step.locator(".btn-primary")).to_have_count(1)
    one = step.locator("[data-leader-choice=one] .btn")
    bulk = step.locator("[data-leader-choice=bulk] .btn")
    expect(one).to_have_class("button button-large btn btn-primary")
    expect(bulk).to_have_class("button button-secondary btn")
    first, second = one.bounding_box(), bulk.bounding_box()
    assert abs(first["width"] - second["width"]) < 0.5
    assert abs(first["height"] - second["height"]) < 0.5


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
def test_nothing_waiting_has_no_primary_and_says_so(
    page, component_origin, axe_source, width, scheme
):
    """With nothing To review a leader's Step 2 has no primary button, both
    choices stay open and each says "Nothing to review" in words. Redrawn
    in place, as the page's live read does when the count reaches zero,
    Step 2's line, the choices, their buttons and their count lines stay
    exactly where they were, so nothing moves."""
    places = """() => [...document.querySelectorAll(
      '.leader-choices-help, [data-leader-choice], [data-leader-choice] .btn,'
      + ' .leader-choice-count'
    )].map(node => {
      const r = node.getBoundingClientRect();
      return [r.x + scrollX, r.y + scrollY, r.width, r.height];
    })"""
    # The page's live redraw: the item swapped for the empty page's own.
    redraw = """async path => {
      const html = await (await fetch(path)).text();
      const fresh = new DOMParser().parseFromString(html, 'text/html')
        .querySelector('.leader-choices');
      document.querySelector('.leader-choices').replaceWith(fresh);
    }"""
    _open(page, component_origin, LEADER_PATH, width, scheme)
    step = page.locator("[data-leader-step='2']")
    expect(step.locator(".leader-choice-number")).to_have_count(2)
    waiting = page.evaluate(places)
    page.evaluate(redraw, LEADER_EMPTY_PATH)
    expect(step.locator(".leader-choice-number")).to_have_count(0)
    assert same_place(page.evaluate(places), waiting)
    expect(step.locator(".btn-primary")).to_have_count(0)
    line = step.locator(".leader-choices-help")
    expect(line.locator("span:not(.leader-help-spare)")).to_have_text(
        "Nothing is waiting for you to review right now. Either one still shows "
        "the requests already decided."
    )
    # The usual sentence keeps its place, unseen and unread.
    spare = line.locator(".leader-help-spare")
    expect(spare).to_be_hidden()
    expect(spare).to_have_attribute("aria-hidden", "true")
    expect(spare).to_have_text(
        "Either one is enough for the whole review: both show the same requests "
        "and details."
    )
    for key, name in (("one", "Review one at a time"), ("bulk", "Review in bulk")):
        choice = step.locator(f"[data-leader-choice={key}]")
        expect(choice.get_by_role("link", name=name)).to_be_visible()
        expect(choice.locator(".leader-choice-count")).to_have_text("Nothing to review")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("path", [HOME_PATH, PATH])
def test_one_at_a_time_button_stays_on_one_line(
    page, component_origin, path, width, scheme
):
    """The One at a time pane is an ordinary panel (no fill), as tall as
    what it holds beside the tables; its button's label is one line inside
    the pane, and pointing at or focusing it moves nothing (no layout
    shift). A leader's two buttons keep their labels on one line too."""
    _open(page, component_origin, path, width, scheme)
    pane = page.locator("[data-review-wizard-card]")
    button = pane.locator("[data-review-wizard-link]")
    expect(button).to_have_text("Review one at a time")
    assert button.evaluate(LINES) == 1
    outer, inner = pane.bounding_box(), button.bounding_box()
    assert inner["x"] >= outer["x"] and (
        inner["x"] + inner["width"] <= outer["x"] + outer["width"] + 0.5
    )
    assert outer["x"] >= 0 and outer["x"] + outer["width"] <= width
    # No fill: the pane is drawn as the panels around it are.
    assert pane.evaluate("node => getComputedStyle(node).backgroundColor") == (
        page.locator(".panel").first.evaluate(
            "node => getComputedStyle(node).backgroundColor"
        )
    )
    tables = page.locator("[data-review-work-tables]").bounding_box()
    if tables["y"] < outer["y"] + outer["height"]:
        # Beside the tables, the pane ends after its button, not with them.
        assert outer["height"] < tables["height"]
    # Within half a pixel: hovering scrolls the button into view, and Linux
    # Firefox's fractional scroll offset adds float noise to unmoved boxes.
    before = page.evaluate(BOXES)
    button.hover()
    assert same_place(page.evaluate(BOXES), before)
    button.focus()
    assert same_place(page.evaluate(BOXES), before)
    _open(page, component_origin, LEADER_PATH, width, scheme)
    for key in ("one", "bulk"):
        assert page.locator(f"[data-leader-choice={key}] .btn").evaluate(LINES) == 1


# Per page, its panels and the parts of them that enlarged text must wrap
# inside them: the One at a time pane's button, and a leader's step
# headings and Step 1's download buttons (#3447).
ENLARGED = {
    HOME_PATH: ("[data-review-wizard-card]", "[data-review-wizard-link]"),
    PATH: ("[data-review-wizard-card]", "[data-review-wizard-link]"),
    LEADER_PATH: (
        "[data-leader-step]",
        "[data-leader-step] .leader-step-heading,"
        " [data-leader-step='1'] .export-buttons .btn",
    ),
}
# Every part ``parts`` names, and each word of its text, inside its
# ``panel``, and no word drawn on two lines. Returns the problems found,
# empty when there are none.
WRAPPED_INSIDE = """([panel, parts]) => {
  const problems = [];
  const nodes = document.querySelectorAll(parts);
  if (!nodes.length) problems.push(`none: ${parts}`);
  for (const node of nodes) {
    const edge = node.closest(panel).getBoundingClientRect();
    const outside = box => box.left < edge.left - 0.5 || box.right > edge.right + 0.5;
    if (outside(node.getBoundingClientRect())) {
      problems.push(`outside its panel: ${node.textContent.trim()}`);
    }
    const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
    for (let text = walker.nextNode(); text; text = walker.nextNode()) {
      for (const match of text.data.matchAll(/\\S+/g)) {
        const range = document.createRange();
        range.setStart(text, match.index);
        range.setEnd(text, match.index + match[0].length);
        const lines = new Set([...range.getClientRects()]
          .filter(r => r.width > 0).map(r => Math.round(r.top)));
        if (lines.size > 1) problems.push(`split: ${match[0]}`);
        if (outside(range.getBoundingClientRect())) {
          problems.push(`outside its panel: ${match[0]}`);
        }
      }
    }
  }
  return problems;
}"""


@pytest.mark.parametrize("size", ["150%", "200%"])
@pytest.mark.parametrize("path", [HOME_PATH, PATH, LEADER_PATH])
def test_enlarged_text_never_scrolls_a_phone_sideways(
    page, component_origin, path, size
):
    """At 320 px with the text enlarged to 150% and 200% (WCAG 1.4.4 and
    1.4.10), Home and Staff's and a leader's My review work never scroll
    sideways: the stacked One at a time pane's button, a leader's step
    headings and Step 1's download buttons wrap between words, never inside
    one (UI-R-021), and stay inside their panels, the buttons keeping their
    words, and the streams' names wrap within their panels."""
    _open(page, component_origin, path, 320, "light")
    page.evaluate("size => { document.documentElement.style.fontSize = size; }", size)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert page.evaluate(WRAPPED_INSIDE, list(ENLARGED[path])) == []
    if path == LEADER_PATH:
        buttons = page.locator("[data-leader-step='1'] .export-buttons .btn")
        expect(buttons).to_have_text(["Download spreadsheet (XLSX)", "Download PDF"])
