"""Refresh from ParishSoft on the converted base (#3071).

The page stands on admin-page.html in the family look, inside the Campaign
setup wizard (its Load ParishSoft data step) and outside it (the
stand-alone full refresh). Each state here loads no ui-v1.css or
stepper-v1.css, fits 1366 and 320 px with no sideways page scroll (the
UI conventions' "Product facts": every page works at 320 px), passes axe
in light and dark (UI-A-002), and keeps the heading the base draws.
Inside the wizard the
step bar is drawn by stewardship-stepper.css with the family accent, the
same colours as on the other converted step pages (the Administrator's
report: it was gold here and green everywhere else), and the action row's
reserved Continue copy is as tall as Continue, so the row keeps its height
when the load ends (UI-R-011). The invisible copies that reserve the
Load step's lines and slots stay invisible, out of the accessibility tree
and out of the Tab order. The Load step's live updates, reserved
lines and in-place answers are test_campaign_stepper.py's; the stand-alone
page's are test_source_refresh.py's and the live status tests'.
"""

import pytest

from . import live_status_components as live
from . import stepper_components as stepper
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The Load step in each state the wizard draws: not loaded, loading (with
# and without its run yet), loaded, refreshing after that and with that
# refresh failed (#4192), loaded with no Families, failed, and
# failed because ParishSoft's data changed while it was read.
INSIDE = (
    stepper.LOAD,
    stepper.LOADING,
    stepper.LOAD_AWAITED,
    stepper.LOADED,
    stepper.LOADED_LOSS,
    stepper.REFRESHING,
    stepper.REFRESH_FAILED,
    stepper.REFRESH_FAILED_CHANGED,
    stepper.LOAD_EMPTY,
    stepper.LOAD_FAILED,
    stepper.LOAD_FAILED_CHANGED,
)
# The stand-alone full refresh: idle, with a run waiting, late with
# ParishSoft failing, after a refresh that lost many Families (#4052), with
# this sign-in's run requested, and finished.
OUTSIDE = (
    "/source-refresh",
    "/source-refresh-running",
    "/source-refresh-late",
    "/source-refresh-families-lost",
    live.REFRESH_REQUESTED,
    "/live-refresh-finished",
)

# The page's own layout, as test_schedule_pages.py reads it: whether a
# classic sheet is loaded, whether the page scrolls sideways, every element
# whose right edge passes the page column's, the heading, how many step
# bars it draws, and, with the stepper, whether its action row's primary sits
# at the row's end. Last, the Load step's invisible copies (the button and
# Continue slots' campaign-load-ghost, the summary and count lines' summary
# ghosts): whether there are any, and the first few that are drawn visibly,
# exposed to assistive technology or focusable. Their text is ::before
# content or plain text under visibility: hidden, which neither inner_text
# nor axe notices, so this is what catches a rule that stops hiding them.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.visually-hidden, .setup-sr-only'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const header = document.querySelector('main .page-header');
  const row = document.querySelector('#campaign-step-actions');
  const next = row?.querySelector(':scope > [data-nav-slot="next"]');
  const ghosts = [...document.querySelectorAll(
    '.campaign-load-ghost, .campaign-load-summary-ghost'
  )];
  return {
    classic: [...document.styleSheets]
      .some((s) => /ui-v1\\.css|stepper-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: header.querySelector('h1').textContent.trim(),
    bars: document.querySelectorAll('.setup-track').length,
    primaryAtEnd: !next || Math.abs(
      next.getBoundingClientRect().right - row.getBoundingClientRect().right
    ) < 1,
    ghosts: ghosts.length > 0,
    shownGhosts: ghosts
      .filter((el) => getComputedStyle(el).visibility !== 'hidden'
        || el.getAttribute('aria-hidden') !== 'true'
        || el.tabIndex >= 0)
      .map((el) => el.tagName + '.' + el.className)
      .slice(0, 5),
  };
}"""

EXPECTED = {
    "classic": False,
    "sideways": False,
    "past": [],
    "heading": "Refresh from ParishSoft",
    "primaryAtEnd": True,
    "shownGhosts": [],
}

# The step bar's colours: the current and a done segment's bar (each
# segment draws its bar in ::before), and the family accent the page
# resolves, read from a probe so the comparison is in the browser's own
# colour syntax.
BAR = """() => {
  const bar = (selector) => {
    const style = getComputedStyle(document.querySelector(selector), '::before');
    return [style.backgroundColor, style.boxShadow];
  };
  const probe = document.createElement('span');
  probe.style.color = 'var(--accent)';
  document.querySelector('.setup-track').append(probe);
  const accent = getComputedStyle(probe).color;
  probe.remove();
  return {
    current: bar('.setup-track a.setup-track-current'),
    done: bar('.setup-track a.setup-track-done:not(.setup-track-current)'),
    accent,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", INSIDE + OUTSIDE)
def test_the_refresh_page_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit (the UI conventions' "Product facts") and UI-A-002 on
    the converted base, inside the wizard and outside it: no classic sheet,
    no sideways scroll, nothing past the page column, no axe violation, the
    base's heading, one step bar inside
    the wizard and none outside, the stepper's primary at the action row's
    end (UI-R-040), and inside the wizard the reserving copies present but
    invisible, aria-hidden and unfocusable (UI-R-011)."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    inside = path in INSIDE
    assert page.evaluate(LAYOUT) == EXPECTED | {"bars": int(inside), "ghosts": inside}
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_load_steps_bar_has_the_converted_steps_accent(
    page, component_origin, scheme
):
    """The Load step's step bar is drawn in the same colours as another
    converted step's (Dates and mail schedules, also not done, after a done
    step): the done segment filled with the family accent and the current
    one outlined in it, never the classic gold (#3071)."""

    def colours(path):
        """The step bar's colours on ``path`` at 1366 px."""
        open_page(page, component_origin, path, width=1366, scheme=scheme)
        styled(page)
        return page.evaluate(BAR)

    load = colours(stepper.LOAD)
    assert load == colours(stepper.SCHEDULES)
    assert load["done"][0] == load["accent"]
    assert load["accent"] in load["current"][1]


@pytest.mark.parametrize("width", [320, 1366])
def test_the_action_row_keeps_its_height_when_continue_comes(
    page, component_origin, width
):
    """Until the load ends, the action row holds an invisible copy of
    Continue (campaign-load-ghost) as tall as Continue itself, so the row
    and the footer below keep their place when Continue comes (UI-R-011)."""

    def row(path):
        """The action row's height and its next slot's on ``path``."""
        open_page(page, component_origin, path, width=width)
        styled(page)
        return page.evaluate(
            """() => {
              const row = document.querySelector('#campaign-step-actions');
              const next = row.querySelector(':scope > [data-nav-slot="next"]');
              return [row.getBoundingClientRect().height,
                      next.getBoundingClientRect().height];
            }"""
        )

    waiting = row(stepper.LOAD)
    assert waiting[1] > 0
    assert waiting == pytest.approx(row(stepper.LOADED), abs=0.5)
