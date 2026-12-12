"""Admin sign-in, its refusals and Open form's two pages on the converted
base (#3076).

Each state loads no ui-v1.css, fits 1366 and 320 px with no sideways page
scroll (the UI conventions' "Product facts"), passes axe in light and dark
(UI-A-002), and shows each notice with its icon beside its words (UI-R-022).
With no one signed in the page column is one centred card with a full-width
button; Open form's pages keep the menu and the ordinary column for a
signed-in person. What each page does is checked where it was before:
test_components.py (the sign-in form), test_automation.py (the local link)
and test_directories.py (the hand-off posting itself).
"""

import pytest

from . import sign_in_components as pages
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

INFO, WARNING, DANGER = (
    ("info", "i-info"),
    ("warning", "i-warning"),
    ("danger", "i-error"),
)
# Each state: its heading, and the tone and icon of each notice it shows.
STATES = {
    pages.PLAIN: (pages.SIGN_IN, []),
    pages.ENDED: (pages.SIGN_IN, [INFO]),
    pages.CANCELLED: (pages.SIGN_IN, [INFO]),
    pages.FINISHING: (pages.SIGN_IN, [INFO, WARNING, WARNING]),
    pages.LAPTOP: (pages.SIGN_IN, []),
    pages.LAPTOP_GOOGLE: (pages.SIGN_IN, []),
    pages.LOCAL_LINK: (pages.LOCAL, [WARNING]),
    pages.HANDOFF_SIGNED_IN: (pages.HANDOFF, []),
    pages.HANDOFF_SIGNED_OUT: (pages.HANDOFF, []),
    pages.REFUSED_SIGNED_IN: (pages.REFUSED, [DANGER]),
    pages.REFUSED_SIGNED_OUT: (pages.REFUSED, [DANGER]),
    pages.PARISH_TEXT: ("Access unavailable", [DANGER]),
} | {
    path: (heading, [WARNING if kind in {"unavailable", "rate_limited"} else DANGER])
    for kind, (path, heading) in pages.DENIED.items()
}
SIGNED_IN = {pages.HANDOFF_SIGNED_IN, pages.REFUSED_SIGNED_IN}

# The page's own layout: whether a classic sheet is loaded, whether the page
# scrolls sideways, every element whose right edge passes the page column's,
# the heading, each notice's tone and icon (the icon drawn, and beside the
# words), whether the menu shows, and whether the column is a centred card
# whose button is as wide as its content, on the subtle surface that fills
# the window; and the words of every button with less than 8 px between them
# and its top or bottom edge, however they wrap.
LAYOUT = """() => {
  const column = document.querySelector('main .page');
  const box = column.getBoundingClientRect();
  const past = [...column.querySelectorAll('*')]
    .filter((el) => el.checkVisibility())
    .filter((el) => el.getBoundingClientRect().right > box.right + 0.5)
    .map((el) => el.tagName + '.' + el.className);
  const notices = [...document.querySelectorAll('.sign-in-page > .notice')]
    .filter((n) => n.checkVisibility())
    .map((n) => {
      const icon = n.querySelector(':scope > .icon');
      const i = icon.getBoundingClientRect();
      const b = n.querySelector(':scope > .notice-body').getBoundingClientRect();
      const beside = i.width > 0 && i.right <= b.left && i.top < b.bottom;
      const use = icon.querySelector('use').getAttribute('href').split('#')[1];
      return [n.className.replace('notice notice-', ''), beside ? use : 'apart'];
    });
  const style = getComputedStyle(column);
  const room = box.width - parseFloat(style.paddingLeft)
    - parseFloat(style.paddingRight) - 2 * parseFloat(style.borderLeftWidth);
  const outer = column.parentElement.getBoundingClientRect();
  const centred = Math.abs((box.left - outer.left) - (outer.right - box.right)) < 1;
  const probe = document.createElement('span');
  probe.style.color = 'var(--surface-subtle)';
  column.append(probe);
  const subtle = getComputedStyle(probe).color;
  probe.remove();
  const root = getComputedStyle(document.documentElement).backgroundColor;
  const buttons = [...document.querySelectorAll('.sign-in-page .btn')]
    .filter((el) => el.checkVisibility());
  const cramped = buttons.filter((b) => {
    const words = document.createRange();
    words.selectNodeContents(b);
    const w = words.getBoundingClientRect();
    const edge = b.getBoundingClientRect();
    return Math.min(w.top - edge.top, edge.bottom - w.bottom) < 8;
  }).map((b) => b.textContent.trim());
  return {
    classic: [...document.styleSheets].some((s) => /ui-v1\\.css/.test(s.href || '')),
    sideways: document.documentElement.scrollWidth > window.innerWidth,
    past: past.slice(0, 5),
    cramped,
    heading: document.querySelector('main .page-header h1').textContent.trim(),
    notices,
    menu: document.querySelector('#sidebar') !== null,
    card: centred && root === subtle && box.width <= 448
      && parseFloat(style.borderLeftWidth) === 1
      && buttons.every((b) => Math.abs(b.getBoundingClientRect().width - room) < 1),
  };
}"""


def hold(page):
    """Refuse the hand-off's script, so its page waits at its button."""
    page.route("**/open-form-v1.js", lambda route: route.abort())


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(STATES))
def test_each_state_fits_and_passes_axe_on_the_family_base(
    page, component_origin, axe_source, path, width, scheme
):
    """The 320 px fit and UI-A-002 on the converted base: no classic sheet,
    nothing past the page column, room around a button's words, no axe
    violation, the base's heading, each notice at its level with its icon
    beside its words, and the card exactly when no one is signed in."""
    hold(page)
    problems = open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    heading, notices = STATES[path]
    assert page.evaluate(LAYOUT) == {
        "classic": False,
        "sideways": False,
        "past": [],
        "cramped": [],
        "heading": heading,
        "notices": [list(notice) for notice in notices],
        "menu": path in SIGNED_IN,
        "card": path not in SIGNED_IN,
    }
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("path", [pages.HANDOFF_SIGNED_IN, pages.HANDOFF_SIGNED_OUT])
def test_the_hand_offs_button_posts_it_when_the_script_cannot(
    page, component_origin, path
):
    """The fallback on the new base: pressed, Open the Family form posts the
    same hand-off in the body and lands on the Family form (#529)."""
    hold(page)
    posts = []
    page.on("request", lambda r: r.method == "POST" and posts.append(r.post_data))
    open_page(page, component_origin, path, width=320)
    page.get_by_role("button", name="Open the Family form").click()
    page.wait_for_url(component_origin + "/family/")
    visible(page.get_by_role("heading", name="Family form"))
    assert posts == ["handoff=" + "A" * 43]
