"""The brand reserves the parish logo's box before the image loads (#638).

The logo is a stored menu variant: the square 128-pixel one
(``menu_components.LOGO``) or a 4:1 wordmark at the widest stored menu size,
512 x 128 (``WIDE_LOGO``, #1062). Its request is held until the page has
laid out, so the page is first drawn without the image, as on a slow
connection. Releasing it must not move the page: the bottom edge of the
header (the Family portal's) or of the sidebar's brand (an Admin page's, in
the shell since #2662), the heading, a menu entry and the logo's own box (so
the parish name beside it) stay where they were. The Admin sign-in card
(#3153) draws the Family card's brand above its heading: its bottom edge
stands for the header's.
"""

import pytest

from .menu_components import (
    DENIED_LOGO_PATH,
    FAMILY_LOGO_PATH,
    FAMILY_WIDE_PATH,
    LOGO,
    LOGO_PATH,
    WIDE_LOGO,
    WIDE_PATH,
)
from .sign_in_components import NO_ACCESS_LOGO, SIGN_IN_LOGO, SIGN_IN_WORDMARK
from .test_family_maintenance import AXE
from .test_family_response import expect
from .waits import eventually, styled

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

# The page-relative positions of the header's (or brand's) bottom edge, the
# heading, the logo's box and, on a wide Admin window, one menu entry (the
# phone's menu is the closed drawer, and the Family portal has none).
IMG = ".brand img, .sidebar-brand img"
POSITIONS = (
    """() => {
  const top = (node) => node.getBoundingClientRect().top + window.scrollY;
  const entry = [...document.querySelectorAll("#sidebar nav a")].find(
    (node) => node.textContent.trim() === "System logs");
  const logo = document.querySelector('"""
    + IMG
    + """').getBoundingClientRect();
  const header = document.querySelector(".site-header, .sidebar-brand, main .brand");
  return {
    header: header.getBoundingClientRect().bottom + window.scrollY,
    heading: top(document.querySelector("main h1")),
    logo: [logo.left, logo.top + window.scrollY, logo.width, logo.height],
    entry: entry && entry.checkVisibility({visibilityProperty: true})
      ? top(entry) : null,
  };
}"""
)

PAGES = {
    "admin": (LOGO_PATH, LOGO),
    "family": (FAMILY_LOGO_PATH, LOGO),
    "family-denied": (DENIED_LOGO_PATH, LOGO),
    "admin-wide": (WIDE_PATH, WIDE_LOGO),
    "family-wide": (FAMILY_WIDE_PATH, WIDE_LOGO),
    # The Admin sign-in card and a refusal on it (#3153): the Family card's
    # brand, so the Family card's sizes.
    "sign-in": (SIGN_IN_LOGO, LOGO),
    "sign-in-wide": (SIGN_IN_WORDMARK, WIDE_LOGO),
    "sign-in-refusal": (NO_ACCESS_LOGO, LOGO),
}
# The pages whose logo is the Admin menu's, in the sidebar.
SHELL = {"admin", "admin-wide"}


@pytest.mark.parametrize("page_name", list(PAGES))
@pytest.mark.parametrize("width", [1280, 390], ids=["wide", "phone"])
def test_a_late_logo_does_not_shift_the_page(page, component_origin, page_name, width):
    """The page lays out the same before and after a held logo arrives."""
    path, logo = PAGES[page_name]
    held = []
    page.route(f"**{logo}", lambda route: held.append(route))
    page.set_viewport_size({"width": width, "height": 800})
    # The held logo keeps "load" from firing, so the page is opened only to
    # DOMContentLoaded, which on a page without a deferred script (the
    # Family denial page) does not wait for the stylesheets: wait for them
    # too, or "before" can be the unstyled page (#2884).
    page.goto(component_origin + path, wait_until="domcontentloaded")
    styled(page)
    eventually(page, "() => document.fonts.status === 'loaded'")
    eventually(page, f"() => !document.querySelector('{IMG}').complete")
    assert len(held) == 1
    before = page.evaluate(POSITIONS)
    held[0].continue_()
    eventually(page, f"() => document.querySelector('{IMG}').naturalWidth > 0")
    after = page.evaluate(POSITIONS)
    assert after == before, (before, after)
    admin = page_name in SHELL
    assert (after["entry"] is not None) == (admin and width > 1000)
    _left, _top, drawn_width, drawn_height = after["logo"]
    if admin:
        # The shell's logo box is as tall as the initials (2.25rem) and at
        # most twice as wide; a wordmark is scaled down inside it, keeping
        # its shape (object-fit: contain).
        assert (drawn_width, drawn_height) == ((36, 36) if logo == LOGO else (72, 36))
    elif logo == LOGO:
        # The square menu variant fills the reserved 4rem, at its own shape,
        # not squeezed into a smaller strip.
        assert (drawn_width, drawn_height) == (64, 64)
    elif width > 1000:
        # A wordmark is drawn 4rem tall and four times as wide (#1062).
        assert (drawn_width, drawn_height) == (256, 64)
    else:
        # On a phone it takes at most half the width, keeping its shape.
        assert drawn_width <= width / 2
        assert drawn_width == pytest.approx(4 * drawn_height, abs=1)


@pytest.mark.parametrize("width", [320, 1280])
def test_a_wrong_code_page_keeps_the_parish_name_and_logo(
    page, component_origin, axe_source, width
):
    """#2597: the header is the sign-in page's, and the words are unchanged."""
    page.set_viewport_size({"width": width, "height": 800})
    headers = []
    for path in (FAMILY_LOGO_PATH, DENIED_LOGO_PATH):
        page.goto(component_origin + path)
        eventually(page, "() => document.querySelector('.brand img').naturalWidth > 0")
        headers.append(page.locator("header.site-header").inner_html())
    assert headers[0] == headers[1]
    expect(page.locator(".brand")).to_have_text("Saint Example Parish")
    expect(page.get_by_role("heading", level=1)).to_have_text(
        "Family code not accepted"
    )
    expect(
        page.get_by_text("This Family code cannot be found or used.")
    ).to_be_visible()
    page.evaluate(axe_source)
    assert page.evaluate(AXE) == []
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
