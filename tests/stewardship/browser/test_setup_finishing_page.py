"""Finishing setup, every state, on the converted base (#3075).

Each state loads no ui-v1.css, fits 1366 and 320 px with no sideways page
scroll (the UI conventions' "Product facts"), passes axe in light and dark
(UI-A-002), draws no About this page (its help is the setup topic's
Finishing setup section, #3196), shows each notice with its icon
beside its words (UI-R-022), keeps room between every button and the words
above and below it, and has at most one green button (UI-R-020). What the
page does is checked where it was before: test_setup_live_status.py,
test_setup_stage_no_shift.py, test_setup_load_again.py and
test_setup_signout.py.
"""

import pytest

from .conftest import NOW, SETUP_FINISHING_STATUS
from .setup_live_components import (
    CANCELLED,
    CHANGED,
    LIMIT,
    LOAD_AGAIN,
    LOADING_AGAIN,
    OPERATOR,
    finishing_status,
)
from .setup_signout_components import FINISHING
from .test_admin_notices import open_page
from .test_components import axe_violations
from .test_setup_live_status import answer
from .waits import hidden, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

WAITING = "/setup-installation"
INFO, SUCCESS, WARNING, DANGER = (
    ["info", "i-info"],
    ["success", "i-ok"],
    ["warning", "i-warning"],
    ["danger", "i-error"],
)
LOAD = ["Load again", "primary"]
CANCEL = ["Cancel initial setup", "danger"]
SIGN_OUT = ["Sign out", "secondary"]
# Each state: the tone and icon of each notice it shows, and its buttons. The
# last is drawn with the menu setup really has: no sections, only its own
# Sign out.
STATES = {
    WAITING: ([], [CANCEL, SIGN_OUT]),
    "/setup-finalization": ([], [CANCEL, SIGN_OUT]),
    OPERATOR: ([], [CANCEL, SIGN_OUT]),
    "/setup-credential-rejected": ([DANGER], [CANCEL, SIGN_OUT]),
    LOAD_AGAIN: ([DANGER], [LOAD, CANCEL, SIGN_OUT]),
    LIMIT: ([DANGER], [LOAD, CANCEL, SIGN_OUT]),
    CHANGED: ([DANGER], [LOAD, CANCEL, SIGN_OUT]),
    LOADING_AGAIN: ([INFO], [CANCEL, SIGN_OUT]),
    CANCELLED: ([INFO, WARNING], [SIGN_OUT]),
    FINISHING: ([], [CANCEL, SIGN_OUT]),
}

# The page's own layout: whether a classic sheet is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's,
# the heading, whether an About this page panel is drawn (#3196), each shown
# notice's tone and icon (the icon drawn, and beside the words; the state's
# own, so not a caution inside the Cancel setup panel), each shown
# button and its look, and every button closer than 8 px to the words above
# or below it. The invisible reserved copies (.reserve-ghost) are not shown.
LAYOUT = """() => {
  const column = document.querySelector('main .page');
  const box = column.getBoundingClientRect();
  const shown = (el) => el.checkVisibility({visibilityProperty: true});
  const label = (el) => el.textContent.trim().replace(/\\s+/g, ' ');
  const past = [...column.querySelectorAll('*')].filter(shown)
    .filter((el) => el.getBoundingClientRect().right > box.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const notices = [...column.querySelectorAll('.setup-page .notice')].filter(shown)
    .filter((n) => !n.closest('.setup-cancel'))
    .map((n) => {
      const icon = n.querySelector(':scope > .icon');
      const i = icon.getBoundingClientRect();
      const b = n.querySelector(':scope > .notice-body').getBoundingClientRect();
      const beside = i.width > 0 && i.right <= b.left && i.top < b.bottom;
      const use = icon.querySelector('use').getAttribute('href').split('#')[1];
      return [n.className.replace('notice notice-', ''), beside ? use : 'apart'];
    });
  const buttons = [...column.querySelectorAll('.setup-page .btn')].filter(shown);
  const look = (b) => ['primary', 'danger'].find(
    (name) => b.classList.contains('btn-' + name)) || 'secondary';
  const words = [...column.querySelectorAll('.setup-page :is(p, h2)')].filter(shown);
  const touching = buttons.flatMap((button) => {
    const b = button.getBoundingClientRect();
    return words.filter((w) => {
      const r = w.getBoundingClientRect();
      const apart = Math.max(r.top - b.bottom, b.top - r.bottom);
      return r.left < b.right && b.left < r.right && apart < 8;
    }).map((w) => label(button) + ' | ' + label(w));
  });
  const header = column.querySelector('.page-header');
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    heading: label(header.querySelector('h1')),
    about: document.querySelector('details.about-page') !== null,
    notices,
    buttons: buttons.map((b) => [label(b), look(b)]),
    touching,
  };
}"""


def layout(notices, buttons):
    """What ``LAYOUT`` reads on a page with nothing wrong."""
    return {
        "classic": False,
        "sideways": False,
        "past": [],
        "heading": "Finishing setup",
        "about": False,
        "notices": notices,
        "buttons": buttons,
        "touching": [],
    }


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", list(STATES))
def test_each_state_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit and UI-A-002 on the converted base, with the state's
    notices and buttons and room around every button."""
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    assert page.evaluate(LAYOUT) == layout(*STATES[path])
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("path", [LIMIT, CHANGED])
def test_an_unavailable_load_again_says_why_under_the_button(
    page, component_origin, path
):
    """The button stays, unavailable, with its reason on the line after it
    (UI-R-013), which names it."""
    open_page(page, component_origin, path, width=320)
    button = page.get_by_role("button", name="Load again")
    assert button.is_disabled()
    reason = page.locator("#setup-load-again-reason")
    visible(reason)
    assert button.get_attribute("aria-describedby") == "setup-load-again-reason"
    assert reason.bounding_box()["y"] > button.bounding_box()["y"]


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
def test_completion_shows_the_success_notice_and_continue(
    page, component_origin, axe_source, width, scheme
):
    """The status read that finds setup complete swaps the boxes for the
    success notice with Continue at the right, and Cancel setup goes with
    its whole panel, leaving no empty box."""
    page.clock.install(time=NOW)
    answer(page, SETUP_FINISHING_STATUS, [finishing_status({"overall": "completed"})])
    problems = open_page(page, component_origin, WAITING, width=width, scheme=scheme)
    panel = page.locator(".setup-cancel")
    visible(panel)
    page.clock.fast_forward(2000)
    visible(page.get_by_role("heading", name="Setup is complete"))
    hidden(panel)
    styled(page)
    assert page.evaluate(LAYOUT) == layout(
        [SUCCESS], [["Continue", "primary"], SIGN_OUT]
    )
    ends = page.evaluate(
        """() => ['.setup-actions > .btn', '.setup-page'].map(
          (one) => document.querySelector(one).getBoundingClientRect().right)"""
    )
    assert abs(ends[0] - ends[1]) < 1
    assert axe_violations(page, axe_source) == []
    assert problems == []
