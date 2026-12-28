"""Admin sign-in, its refusals and Open form's two pages on the converted
base (#3076).

Each state loads no ui-v1.css, fits 1366 and 320 px with no sideways page
scroll (the UI conventions' "Product facts"), passes axe in light and dark
(UI-A-002), and shows each notice with its icon beside its words (UI-R-022).
With no one signed in the page column is one centred card with a full-width
button; Open form's pages keep the menu and the ordinary column for a
signed-in person. Once setup has saved a parish, the card's top is its logo
and name (#3153), centred above the heading, the name the Family sign-in
card's size; a late logo moves nothing
(test_header_logo.py). What each page does is checked where it was before:
test_components.py (the sign-in form), test_automation.py (the local link)
and test_directories.py (the hand-off posting itself).
"""

import re

import pytest

from . import sign_in_components as pages
from .menu_components import FAMILY_LOGO_PATH
from .test_admin_notices import open_page
from .test_components import axe_violations
from .waits import eventually, recorded, styled, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)

INFO, WARNING, DANGER = (
    ("info", "i-info"),
    ("warning", "i-warning"),
    ("danger", "i-error"),
)
# Each state: its heading, and the tone and icon of each notice it shows.
STATES = (
    {
        pages.PLAIN: (pages.SIGN_IN, []),
        pages.ENDED: (pages.SIGN_IN, [INFO]),
        pages.CANCELLED: (pages.SIGN_IN, [INFO]),
        pages.UNFINISHED: (pages.SIGN_IN, [WARNING]),
        pages.FINISHING: (pages.SIGN_IN, [INFO, WARNING]),
        pages.LAPTOP: (pages.SIGN_IN, []),
        pages.LAPTOP_GOOGLE: (pages.SIGN_IN, []),
        pages.LOCAL_LINK: (pages.LOCAL, [WARNING]),
        pages.HANDOFF_SIGNED_IN: (pages.HANDOFF, []),
        pages.HANDOFF_SIGNED_OUT: (pages.HANDOFF, []),
        pages.REFUSED_SIGNED_IN: (pages.REFUSED, [DANGER]),
        pages.REFUSED_SIGNED_OUT: (pages.REFUSED, [DANGER]),
        pages.PARISH_TEXT: ("Access unavailable", [DANGER]),
    }
    | {
        path: (
            heading,
            [WARNING if kind in {"unavailable", "busy", "rate_limited"} else DANGER],
        )
        for kind, (path, heading) in pages.DENIED.items()
    }
    | {
        pages.SIGN_IN_LOGO: (pages.SIGN_IN, []),
        pages.SIGN_IN_WORDMARK: (pages.SIGN_IN, []),
        pages.SIGN_IN_NAME: (pages.SIGN_IN, []),
        pages.NO_ACCESS_LOGO: ("No access with this account", [DANGER]),
        pages.LOCAL_LOGO: (pages.LOCAL, [WARNING]),
        pages.REFUSED_LOGO_SIGNED_OUT: (pages.REFUSED, [DANGER]),
        pages.REFUSED_LOGO_SIGNED_IN: (pages.REFUSED, [DANGER]),
    }
)
SIGNED_IN = {
    pages.HANDOFF_SIGNED_IN,
    pages.REFUSED_SIGNED_IN,
    pages.REFUSED_LOGO_SIGNED_IN,
}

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


# The card's brand, if any: its words, whether it stands above the heading
# as the column's first visible part, whether it and its logo are centred in
# the column, the logo's drawn size and the size its attributes reserve, the
# logo's dark-scheme plate, and whether the column's first part is the
# brand.
BRAND = """() => {
  const column = document.querySelector('main .page');
  const brand = column.querySelector('.brand');
  if (!brand) return null;
  const box = column.getBoundingClientRect();
  const middle = (r) => r.left + r.width / 2;
  const b = brand.getBoundingClientRect();
  const heading = column.querySelector('.page-header h1').getBoundingClientRect();
  const logo = brand.querySelector('img');
  const l = logo && logo.getBoundingClientRect();
  const first = [...column.children].find((el) => el.checkVisibility());
  return {
    words: brand.textContent.trim(),
    above: b.bottom <= heading.top,
    first: first === brand,
    centred: Math.abs(middle(b) - middle(box)) < 1
      && (!logo || Math.abs(middle(l) - middle(box)) < 1),
    logo: logo && [Math.round(l.width), Math.round(l.height)],
    reserved: logo && [logo.width, logo.height],
    attributes: logo && [+logo.getAttribute('width'), +logo.getAttribute('height')],
    plate: logo && getComputedStyle(logo).backgroundColor,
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


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("path", sorted(pages.BRANDED))
def test_the_card_names_the_parish_at_its_top(
    page, component_origin, path, width, scheme
):
    """#3153: once setup has saved a parish, the card's first part is its
    logo and name, centred above the heading, as on the Family sign-in
    card; the logo at its reserved size (at most half a phone's width,
    keeping its shape), on a light plate in the dark scheme. A signed-in
    person's page has the menu instead, and no card brand."""
    open_page(page, component_origin, path, width=width, scheme=scheme)
    styled(page)
    heading, words = pages.BRANDED[path]
    visible(page.get_by_role("heading", name=heading, level=1))
    found = page.evaluate(BRAND)
    if words is None:
        assert found is None
        return
    if path == pages.SIGN_IN_NAME:
        assert found == {
            "words": words,
            "above": True,
            "first": True,
            "centred": True,
            "logo": None,
            "reserved": None,
            "attributes": None,
            "plate": None,
        }
        return
    # Wait for the file, so the drawn size is the logo's own.
    eventually(page, "document.querySelector('main .brand img').naturalWidth > 0")
    found = page.evaluate(BRAND)
    assert found["words"] == words
    assert found["above"] and found["first"] and found["centred"]
    drawn_width, drawn_height = found["logo"]
    attr_width, attr_height = found["attributes"]
    assert found["reserved"] == found["logo"]
    if width > 1000:
        assert (drawn_width, drawn_height) == (attr_width, attr_height)
    else:
        assert drawn_width <= min(attr_width, width / 2)
        assert drawn_width * attr_height == pytest.approx(
            drawn_height * attr_width, abs=attr_width
        )
    transparent = "rgba(0, 0, 0, 0)"
    assert (found["plate"] == transparent) is (scheme == "light")


# The parish's name's drawn size on the page's card.
NAME_SIZE = "() => getComputedStyle(document.querySelector('.brand')).fontSize"


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(
    "path",
    [pages.SIGN_IN_LOGO, pages.SIGN_IN_NAME, pages.NO_ACCESS_LOGO, FAMILY_LOGO_PATH],
)
def test_the_parish_name_is_one_size_on_both_sign_in_cards(
    page, component_origin, path, scheme
):
    """#3153, the Administrator's decision: the parish's name is 19 px on
    the Admin sign-in card, with or without the logo, as on the Family
    sign-in card, though the Admin card keeps the standard size: one shared
    card rule in stewardship-brand.css sizes both."""
    open_page(page, component_origin, path, width=390, scheme=scheme)
    styled(page)
    assert page.evaluate(NAME_SIZE) == "19px"


# A long name's brand: whether the page scrolls sideways, whether the brand
# stays inside the card, and how its words break.
WRAP = """() => {
  const root = document.documentElement;
  const brand = document.querySelector('.brand');
  const card = document.querySelector('main .page, .fam-frame');
  return {
    sideways: root.scrollWidth > root.clientWidth,
    inside: brand.getBoundingClientRect().right
      <= card.getBoundingClientRect().right + 0.5,
    wrap: getComputedStyle(brand).overflowWrap,
  };
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("path", sorted(pages.LONG_NAMES))
def test_a_long_unbroken_parish_name_wraps_inside_the_card(
    page, component_origin, axe_source, path, scheme
):
    """#3153 review: a parish name with nowhere to break wraps inside the
    Admin sign-in card at 320 px, with or without the logo, as it does on
    the Family sign-in card (the shared .brand rule breaks it anywhere), so
    the page never scrolls sideways; axe stays clean."""
    problems = open_page(page, component_origin, path, width=320, scheme=scheme)
    styled(page)
    assert page.evaluate(WRAP) == {
        "sideways": False,
        "inside": True,
        "wrap": "anywhere",
    }
    assert axe_violations(page, axe_source) == []
    assert problems == []


@pytest.mark.parametrize("width", [320, 1366])
@pytest.mark.parametrize("admin", [False, True], ids=["Family", "Admin"])
def test_a_sign_out_that_met_an_update_ends_on_the_sign_in_page(
    page, component_origin, axe_source, width, admin
):
    """The update page (runtime_ingress.py) loads itself again by GET, at the
    address the button posted to; the sign-in page then offers to finish (#4011)."""
    from playwright.sync_api import expect

    from parishkit.stewardship.runtime_ingress import MAINTENANCE_PAGE

    address = "/admin/logout" if admin else "/family/logout"
    signed_out = pages.UNFINISHED if admin else pages.FAMILY_UNFINISHED
    asked = []

    def answer(route):
        """Web is stopped for the POST and back for the page's own visit."""
        asked.append(route.request.method)
        if route.request.method == "POST":
            body = MAINTENANCE_PAGE.replace('content="60"', 'content="0"')
            route.fulfill(status=503, content_type="text/html", body=body)
        else:
            script = f"<script>location.replace('{signed_out}')</script>"
            route.fulfill(content_type="text/html", body=script)

    page.set_viewport_size({"width": width, "height": 800})
    page.route("**" + address, answer)
    page.goto(component_origin + signed_out)
    button = page.get_by_role("button", name="Sign out")
    button.click()
    recorded(page, asked, 2)
    assert asked == ["POST", "GET"]
    page.wait_for_url("**" + signed_out)
    expect(page.locator(".notice-warning[role=status]")).to_contain_text(
        "Signing out didn't finish, so you may still be signed in."
    )
    expect(button).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    for scheme in ("light", "dark"):
        page.emulate_media(color_scheme=scheme)
        assert axe_violations(page, axe_source) == []


CALLBACK = "/admin/oauth/callback?state=synthetic&code=synthetic"


def answering(page, origin, answers):
    """Answer the sign-in's own addresses with ``answers``, one page's path
    after another (the last one stays); return the requests as they come."""
    asked = []

    def answer(route):
        """The next page, as the component server draws it."""
        request = route.request
        asked.append((request.method, request.url.removeprefix(origin)))
        path = answers.pop(0) if len(answers) > 1 else answers[0]
        route.fulfill(response=route.fetch(url=origin + path, method="GET"))

    page.route("**/admin/oauth/callback?**", answer)
    page.route(re.compile(r"/admin/login(\?.*)?$"), answer)
    return asked


@pytest.mark.parametrize("address", [CALLBACK, "/admin/login?next=/admin/users"])
def test_a_busy_pages_link_loads_its_own_address_again(page, component_origin, address):
    """#4017: a refused callback goes on with the sign-in it has, a refused
    sign-in page keeps its way on, and Back leads to no second copy."""
    busy = pages.DENIED["busy"][0]
    asked = answering(page, component_origin, [busy, pages.PLAIN])
    page.goto(component_origin + address)
    link = page.get_by_role("link", name="Try signing in again")
    visible(link)
    before = page.evaluate("history.length")
    link.click()
    visible(page.get_by_role("heading", name=pages.SIGN_IN, level=1))
    assert asked == [("GET", address)] * 2
    assert page.evaluate("history.length") == before


def test_a_busy_starts_link_opens_the_sign_in_page(page, component_origin):
    """#4017: the button's POST is never sent again, only its address visited."""
    busy = pages.DENIED["busy"][0]
    asked = answering(page, component_origin, [pages.PLAIN, busy, pages.PLAIN])
    page.goto(component_origin + "/admin/login?next=/admin/users")
    page.get_by_role("button", name="Sign in with Google").click()
    page.get_by_role("link", name="Try signing in again").click()
    visible(page.get_by_role("button", name="Sign in with Google"))
    assert asked[1:] == [("POST", "/admin/login"), ("GET", "/admin/login")]


@pytest.mark.parametrize("kind", ["no_access", "unfinished", "clock", "rate_limited"])
def test_a_refused_pages_reload_never_sends_the_callback_again(
    page, component_origin, kind
):
    """#4017: Reload and Back open the sign-in page, not Google's spent
    callback, which would count against everybody on the network."""
    refused, heading = pages.DENIED[kind]
    asked = answering(page, component_origin, [refused, pages.PLAIN])
    page.goto(component_origin + pages.ENDED)
    page.goto(component_origin + CALLBACK)
    visible(page.get_by_role("heading", name=heading, level=1))
    page.wait_for_url(component_origin + "/admin/login")
    # Away, as to Google, and Back.
    page.goto(component_origin + pages.LAPTOP)
    page.go_back()
    page.wait_for_url(component_origin + "/admin/login")
    page.reload()
    visible(page.get_by_role("button", name="Sign in with Google"))
    assert asked[0] == ("GET", CALLBACK)
    assert set(asked[1:]) == {("GET", "/admin/login")}


def test_another_account_can_be_chosen_after_the_address_changed(
    page, component_origin
):
    """#4017: the "No access" page's button still posts the sign-in."""
    refused = pages.DENIED["no_access"][0]
    asked = answering(page, component_origin, [refused, pages.PLAIN])
    page.goto(component_origin + CALLBACK)
    page.wait_for_url(component_origin + "/admin/login")
    page.get_by_role("button", name="Sign in with a different account").click()
    visible(page.get_by_role("button", name="Sign in with Google"))
    assert asked == [("GET", CALLBACK), ("POST", "/admin/login")]
