"""System health on the converted base (#3074).

A8 of #2420, slice 2: the dashboard stands on admin-page.html in the family
look. Each state here, with every tile open, loads no ui-v1.css, fits 1366
and 320 px with no sideways page scroll (the UI conventions' "Product facts";
a wide table scrolls inside its own region, UI-R-030), passes axe in light
and dark (UI-A-002), and keeps the heading the base draws. Every problem
has its own level's icon beside its sentence, and each tile its level's look
(UI-R-022). The page's behaviour is
test_system_health.py's and test_system_health_clear_halt.py's, unchanged.
"""

import pytest

from . import system_health_components as health
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# What each refusal of Accept this change once says.
REFUSALS = {
    "denied": "The server refused this acceptance",
    "invalid": "That request could not be read",
    "signed_out": "Your sign-in has ended",
}
# Each page state, and words only that state says, so a fixture that stops
# drawing its state fails here rather than passing without it.
PAGES = {
    health.HEALTHY: "All working",
    health.PAGE: "What the refused refresh counted",
    health.ACCEPT_PREVIEW: "Examples to check in ParishSoft:",
    health.ACCEPT_DONE: "Change accepted once.",
    health.ACCEPT_CHANGED: "Nothing was accepted.",
    health.NOTICES: "Check these numbers in ParishSoft first.",
    health.SLACK: "The newest alert to Slack failed at",
    health.SPEED + "slow": "most Families waited longer than 5 seconds",
    health.UPDATE_SETTINGS + "copy": "Save good settings on Updates.",
    health.UPDATE_SETTINGS + "barred": "Ask IT: Follow “The update policy”",
    health.DISK + "low": "The server's disk is filling up: 9 GB free of 80 GB.",
    health.DISK + "full": "The server's disk is nearly full: 2 GB free of 80 GB.",
    **{health.ACCEPT_REFUSED + reason: text for reason, text in REFUSALS.items()},
    health.ACCEPT_LAPSED: "The next full refresh will use it",
    health.BACKUP_HELD: "A backup was requested at",
    health.DEBUG_PAGE: "Turn off debug logging",
    health.ALLOW_PAGE: "Allow debug logging again",
    health.CLEAR_PREVIEW: "Confirm: clear the halt",
    health.CLEAR_STUCK_PAGE: "Clear the halt",
    health.MAIL + "stopped": "not running",
    health.TILE_PAGES + "error": "cannot be sent until",
}

# Opens every closed tile through its own toggle.
OPEN_ALL = """() => document.querySelectorAll(
  '[data-health-toggle][aria-expanded="false"]').forEach((b) => b.click())"""

# The page's own layout: whether a classic sheet is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's
# (outside a table's own scroll region and a tile's cut summary), every
# button that passes its panel's, the heading, each problem whose level's
# icon is not beside its sentence, and each part of a notice that sits
# against the part above it.
LAYOUT = """() => {
  const column = document.querySelector('main .page').getBoundingClientRect();
  const past = [...document.querySelectorAll('main .page *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => !el.closest('.table-scroll, .visually-hidden, .health-said'))
    .filter((el) => el.getBoundingClientRect().right > column.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const right = (el) => el.getBoundingClientRect().right;
  const over = [...document.querySelectorAll('.health-band .panel .btn')]
    .filter((b) => b.checkVisibility() && right(b) > right(b.closest('.panel')) - 8)
    .map((b) => b.textContent.trim());
  const header = document.querySelector('main .page-header');
  const apart = [...document.querySelectorAll('.health-problems > li')]
    .filter((n) => n.checkVisibility())
    .filter((n) => {
      const level = n.matches('.notice-danger') ? 'error' : 'warning';
      const icon = n.querySelector(`:scope > .level-icon-${level}`);
      const body = n.querySelector(':scope > .notice-body');
      if (!icon || !body) return true;
      const i = icon.getBoundingClientRect();
      const b = body.getBoundingClientRect();
      return !(i.right <= b.left && i.top < b.bottom);
    })
    .map((n) => n.textContent.trim().slice(0, 30));
  const tight = [...document.querySelectorAll('.health-band div.notice-body > * + *')]
    .filter((el) => el.checkVisibility())
    .filter((el) => el.getBoundingClientRect().top
      - el.previousElementSibling.getBoundingClientRect().bottom < 7.5)
    .map((el) => el.textContent.trim().slice(0, 30));
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    over,
    heading: header.querySelector('h1').textContent.trim(),
    apart,
    tight,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(PAGES))
def test_system_health_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit and UI-A-002 on the converted base, every tile open: no
    classic sheet, nothing past the page column or its panel, no axe
    violation, the base's heading, each problem with its icon, and 8 px
    (--s2) between a notice's parts."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    page.evaluate(OPEN_ALL)
    assert page.evaluate(LAYOUT) == {
        "classic": False,
        "sideways": False,
        "past": [],
        "over": [],
        "heading": "System health",
        "apart": [],
        "tight": [],
    }
    assert PAGES[path] in page.locator(".health-dashboard").inner_text()
    assert axe_violations(page, axe_source) == []
    assert problems == []


# Each tile's drawn look: its state, its box's border and background, and its
# state word's weight, then the border of its open details.
LOOKS = """() => [...document.querySelectorAll('.health-tile')].map((tile) => {
  const box = tile.querySelector('.health-counted');
  const style = getComputedStyle(box);
  return {
    state: [...box.classList].find((c) => c.startsWith('status-')),
    border: style.borderTopColor,
    background: style.backgroundColor,
    thick: style.boxShadow !== 'none',
    weight: Number(getComputedStyle(box.querySelector('.status-word')).fontWeight),
    band: getComputedStyle(tile.nextElementSibling).borderTopColor,
  };
})"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_error_tile_stands_out_most(page, component_origin, scheme):
    """Each state has its own border and background, an error alone has the
    thicker border and the boldest state word, and a tile's details carry its
    border colour, with no start bar (UI-R-022; the family draws no side
    bar)."""
    open_page(page, component_origin, health.PAGE, width=1366, scheme=scheme)
    styled(page)
    page.evaluate(OPEN_ALL)
    looks = page.evaluate(LOOKS)
    drawn = {look["state"]: look for look in looks}
    assert set(drawn) == {"status-working", "status-warning", "status-error"}
    assert len({look["border"] for look in drawn.values()}) == 3
    assert len({look["background"] for look in drawn.values()}) == 3
    assert drawn["status-error"]["weight"] > drawn["status-warning"]["weight"]
    assert [state for state in drawn if drawn[state]["thick"]] == ["status-error"]
    assert all(look["band"] == look["border"] for look in looks)


def test_an_error_tile_keeps_its_thicker_border_in_forced_colours(
    page, component_origin
):
    """Forced colours drop the error tile's shadow, so an outline inside its
    border keeps it thicker than a warning's there. All three engines emulate
    forced colours at the pinned Playwright (1.65.3), so the check asserts
    the emulation is on and cannot pass without it (#3239)."""
    open_page(page, component_origin, health.PAGE, width=1366)
    styled(page)
    page.emulate_media(forced_colors="active")
    assert page.evaluate("matchMedia('(forced-colors: active)').matches")
    outline = """(state) => {
      const style = getComputedStyle(
        document.querySelector(`.health-box.health-counted.status-${state}`));
      return [style.outlineStyle, style.outlineWidth, style.outlineOffset];
    }"""
    assert page.evaluate(outline, "error") == ["solid", "1px", "-2px"]
    assert page.evaluate(outline, "warning")[0] == "none"


@pytest.mark.parametrize("width", [320, 390, 700, 1366])
def test_take_a_backup_nows_line_keeps_its_room(page, component_origin, width):
    """In every state the line takes no more room than it keeps while empty, so
    a request that starts, waits or ends moves nothing below it (UI-R-011)."""
    heights = {}
    for path in (
        health.HEALTHY,
        health.BACKUP_HELD,
        *(health.BACKUP_LINE + state for state in health.BACKUP_LINES),
    ):
        open_page(page, component_origin, path, width=width)
        styled(page)
        page.evaluate(OPEN_ALL)
        heights[path] = page.locator("#backup-now").bounding_box()["height"]
    empty = heights[health.HEALTHY]
    assert heights == {path: pytest.approx(empty, abs=0.5) for path in heights}
