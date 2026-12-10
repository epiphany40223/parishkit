"""Axe's target-size leaves out controls straddling the sticky top bar (#2952).

Below 60rem the shell's top bar stays over the page's top (UI conventions,
"The shell"). Scrolled so that a small selection box straddles the bar's
lower edge with a sliver showing below it, or lies under the bar with its
top above the window, axe's target-offset measures from the part the bar
leaves uncovered, even the part nobody can see or tap, to the bar's menu
button and reports it within 24 px. WCAG's Understanding of 2.5.8 exempts
a target while content obscures it after a user interaction, so the
``axe_source`` fixture's ``axe.run`` runs target-size with such controls
excluded, and every other rule as usual. Nothing moves while it scans, so
a tip shown by focus stays shown. Checked in all three engines.
"""

import pytest

from .review_worklist_components import PATH
from .test_bulk_bar import assert_accessible
from .test_review_worklist import icon, name
from .waits import focused, has_text, painted, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# Scroll the select-all box until it straddles the top bar: "sliver"
# leaves about a pixel of it below the bar's lower edge, "above" puts its
# top about two pixels above the window, the rest of it under the bar.
STRADDLE = """(where) => {
  const box = document.querySelector('input[data-select-all]');
  const edge = document.querySelector('.topbar').getBoundingClientRect().bottom;
  const rect = box.getBoundingClientRect();
  window.scrollBy(0, where === 'sliver' ? rect.bottom - (edge + 1) : rect.top + 2);
  return window.scrollY;
}"""

# The target-size findings of a scan of every control, the straddling ones
# too.
PLAIN = """async () => (await axe.runPlain(document, {runOnly: {type:
  'rule', values: ['target-size']}})).violations.flatMap(({nodes}) =>
  nodes.map((node) => node.target.join(' ')))"""

SELECT_ALL = 'input[data-select-all=""]'

# A point just above where the button starts to take hits, checked to be
# on no control.
ABOVE = """(button) => {
  const box = button.getBoundingClientRect();
  const x = box.left + box.width / 2;
  let y = box.top + box.height / 2;
  while (button.contains(document.elementFromPoint(x, y))) y -= 0.25;
  const there = document.elementFromPoint(x, y);
  if (!there || there.closest('a, button, summary, input, select, textarea')) {
    throw new Error('a control sits just above the button');
  }
  return [x, y];
}"""


def straddle(page, axe_source, where):
    """Place the select-all box across the bar; check axe.runPlain flags it.

    Returns the window's scroll position.
    """
    page.evaluate(axe_source)
    placed = page.evaluate(STRADDLE, where)
    assert SELECT_ALL in page.evaluate(PLAIN)
    return placed


@pytest.mark.parametrize("where", ["sliver", "above"])
@pytest.mark.parametrize("width", [320, 700])
def test_a_box_straddling_the_top_bar_does_not_fail_the_scan(
    page, component_origin, axe_source, width, where
):
    """A plain scan flags the straddling box; axe.run finds no violation,
    still runs target-size on the rest of the page, leaves the window where
    it was and refuses a callback."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PATH)
    visible(icon(page, 2, "Ignore"))
    placed = straddle(page, axe_source, where)
    assert_accessible(page, axe_source)
    # The merged result has the rules a plain scan has, with target-size
    # run over the rest of the page, at most once in each list.
    ran = page.evaluate(
        """async () => {
          const options = {runOnly: {type: 'tag',
            values: ['wcag2a', 'wcag2aa', 'wcag21aa', 'wcag22aa']}};
          const lists = (r) => [r.violations, r.passes, r.incomplete,
            r.inapplicable];
          const ids = (r) => [...new Set(lists(r).flat().map(({id}) => id))]
            .sort();
          const merged = await axe.run(document, options);
          const plain = await axe.runPlain(document, options);
          const sized = lists(merged).map((list) =>
            list.filter(({id}) => id === 'target-size'));
          return {same: JSON.stringify(ids(merged)) === JSON.stringify(ids(plain)),
            once: sized.every((list) => list.length <= 1),
            target: sized.flat().flatMap(({nodes}) =>
              nodes.map((n) => n.target.join(' ')))};
        }"""
    )
    assert ran["same"] and ran["once"]
    assert ran["target"] and SELECT_ALL not in ran["target"]
    assert page.evaluate("window.scrollY") == placed
    # The wrapper refuses a callback rather than dropping it.
    assert page.evaluate(
        """async () => axe.run(document, {}, () => {}).then(() => false,
          (error) => error instanceof TypeError)"""
    )


@pytest.mark.parametrize("width", [320, 700])
def test_a_tip_shown_by_focus_stays_shown_across_the_scan(
    page, component_origin, axe_source, width
):
    """With an unavailable icon's reason shown by focus and the pointer
    resting just above another icon, a scan with a box across the
    bar moves nothing: the pointer never reaches the icon, so the tip stays
    shown, focus stays put and the window keeps its place."""
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + PATH)
    ignore = icon(page, 2, "Ignore")
    visible(ignore)
    ignore.focus()
    tip = page.locator(".admin-tip.is-shown")
    reason = f"Ignore {name(2)}; send it back to review first"
    has_text(tip, reason)
    placed = straddle(page, axe_source, "sliver")
    # Rest the pointer a quarter pixel above where Accept starts to take
    # hits (engines differ), on the row, not a control: scrolling the page
    # by any part of a pixel would bring Accept under it, and a pointer
    # reaching another control hides the tip.
    x, y = icon(page, 2, "Accept").evaluate(ABOVE)
    page.mouse.move(x, y)
    painted(page)
    has_text(tip, reason)
    assert_accessible(page, axe_source)
    painted(page)
    has_text(tip, reason)
    focused(ignore)
    assert page.evaluate("window.scrollY") == placed
