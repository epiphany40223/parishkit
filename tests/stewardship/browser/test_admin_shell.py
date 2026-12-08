"""The Admin shell on the family layer, on a test-only page (#2615).

The shell is the family's shared one (parishkit/shell.css and shell.js,
#2627) with Stewardship's parts. Its behaviour here (the drawer, Appearance,
no sideways scrolling, axe), that the shared button draws in the family's
look there, and that a classic page is untouched. The last test loads the
shell's sheet and the bridge, which nothing loads yet, into classic pages
and compares every box, so the change that brings the shell over every page
starts from a layout known to hold.
"""

import pytest

from parishkit.stewardship.web.design_tokens import COLORS, DARK_COLORS

from .keyboard import tab_to_next, tab_to_previous
from .shell_components import BARE_PATH, HELP, PATH
from .system_health_components import PAGE as SYSTEM_HEALTH
from .test_components import axe_violations
from .test_dark_scheme import rgb
from .waits import eventually, has_attribute, visible

ENGINES = pytest.mark.parametrize(
    "browser_engine", ["chromium", "firefox", "webkit"], indirect=True
)
CHROMIUM = pytest.mark.parametrize("browser_engine", ["chromium"], indirect=True)
FAMILY_SURFACE = {"light": "rgb(255, 255, 255)", "dark": "rgb(27, 30, 36)"}


def style(locator, name):
    """One computed style property of an element."""
    return locator.evaluate("(el, name) => getComputedStyle(el)[name]", name)


def open_page(page, origin, path=PATH, *, width=1366, scheme="light"):
    """Open the test page at a width, the device asking for ``scheme``; its
    errors and refused requests are collected on ``page.problems``."""
    problems = []
    page.on("console", lambda m: m.type == "error" and problems.append(m.text))
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.emulate_media(color_scheme=scheme, reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)
    visible(page.locator("main h1"))
    return problems


@ENGINES
@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1440, 1366, 700, 320])
def test_the_shell_fits_and_is_accessible(
    page, component_origin, axe_source, width, scheme
):
    """No sideways scrolling, no axe violation and no refused asset; the
    scheme follows the device with no choice saved."""
    problems = open_page(page, component_origin, width=width, scheme=scheme)
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    assert style(page.locator("html"), "backgroundColor") == FAMILY_SURFACE[scheme]
    narrow = width < 960
    assert page.locator(".topbar").is_visible() == narrow
    assert page.locator("#sidebar").is_visible() != narrow
    assert axe_violations(page, axe_source) == []
    if narrow:
        page.get_by_role("button", name="Menu").click()
        visible(page.locator("#sidebar"))
        assert axe_violations(page, axe_source) == []
    assert problems == []


@ENGINES
def test_the_shared_button_draws_in_the_family_look(page, component_origin):
    """{% button %} names both class sets: on a page without ui-v1.css each
    variant is the family's, in Stewardship's accent."""
    open_page(page, component_origin)
    save = page.locator("#save")
    assert style(save, "backgroundColor") == rgb(COLORS["accent"])
    assert style(save, "minHeight") == "36px"
    assert style(page.get_by_role("button", name="Delete"), "backgroundColor") == (
        "rgb(180, 32, 32)"
    )
    accept = page.get_by_role("button", name="Accept")
    assert style(accept, "minHeight") == "32px"
    assert style(accept, "backgroundColor") == FAMILY_SURFACE["light"]
    assert style(page.get_by_role("link", name="A link"), "minHeight") == "36px"
    assert page.locator("#gone").is_hidden()
    # The heading and the Help control share one line.
    heading, control = (
        page.locator(selector).bounding_box() for selector in ("main h1", "#help")
    )
    assert control["y"] < heading["y"] + heading["height"]
    assert control["x"] > heading["x"] + heading["width"]
    # The data line is under both, never beside the heading.
    line = page.locator(".data-line").bounding_box()
    assert line["y"] >= max(b["y"] + b["height"] for b in (heading, control))


@ENGINES
def test_appearance_still_sets_data_theme(page, component_origin):
    """The gate script's choice is kept in this browser and redraws the page
    in place; Match this device follows the device again."""
    open_page(page, component_origin, scheme="light")
    page.evaluate("window.kept = true")
    root = page.locator("html")
    has_attribute(root, "data-theme", "light")
    choices = page.locator('input[name="pk-appearance"]')
    assert choices.nth(2).is_checked()
    page.get_by_title("Dark", exact=True).click()
    has_attribute(root, "data-theme", "dark")
    assert style(root, "backgroundColor") == FAMILY_SURFACE["dark"]
    assert style(page.locator("#save"), "backgroundColor") == rgb(DARK_COLORS["accent"])
    assert page.evaluate("window.kept") is True
    page.reload()
    has_attribute(root, "data-theme", "dark")
    assert choices.nth(1).is_checked()
    page.get_by_title("Match this device", exact=True).click()
    has_attribute(root, "data-theme", "light")
    page.emulate_media(color_scheme="dark")
    has_attribute(root, "data-theme", "dark")
    # A printed page is always light.
    page.emulate_media(media="print")
    assert style(root, "colorScheme") == "light"
    assert page.locator("#sidebar").is_hidden()


@ENGINES
def test_the_drawer_holds_focus_and_gives_it_back(page, component_origin):
    """Below 60rem the menu is a drawer: closed, it is out of the tab order;
    open, the page behind and the skip link are inert. The button, Escape,
    the scrim and a wider window close it, and nothing in the page moves."""
    open_page(page, component_origin, width=390)
    toggle = page.get_by_role("button", name="Menu")
    sidebar, main = page.locator("#sidebar"), page.locator("#main")
    has_attribute(toggle, "aria-expanded", "false")
    before = page.locator("main h1").bounding_box()
    toggle.focus()
    toggle.press("Enter")
    has_attribute(toggle, "aria-expanded", "true")
    visible(sidebar)
    eventually(page, "document.activeElement.className", "sidebar-brand")
    assert main.get_attribute("inert") is not None
    assert page.locator("main h1").bounding_box() == before
    # The skip link would lead to the inert page, so it is inert too: back
    # from the menu button, the first control of the shell, focus never
    # reaches it.
    skip = page.locator("[data-skip-link]")
    assert skip.get_attribute("inert") is not None
    toggle.focus()
    tab_to_previous(page)
    assert not page.evaluate("document.activeElement.hasAttribute('data-skip-link')")
    page.keyboard.press("Escape")
    has_attribute(toggle, "aria-expanded", "false")
    assert page.evaluate("document.activeElement.hasAttribute('data-nav-toggle')")
    assert main.get_attribute("inert") is None
    assert skip.get_attribute("inert") is None
    # Closed, Tab goes on to the page, never to the hidden menu.
    tab_to_next(page)
    assert not page.evaluate("document.activeElement.closest('#sidebar') !== null")
    toggle.click()
    visible(sidebar)
    page.mouse.click(340, 500)
    has_attribute(toggle, "aria-expanded", "false")
    toggle.click()
    visible(sidebar)
    page.set_viewport_size({"width": 1366, "height": 900})
    eventually(page, "document.getElementById('main').inert", False)
    visible(sidebar)


@ENGINES
@pytest.mark.parametrize("width", [1366, 320])
def test_the_shared_skip_link_comes_first(page, component_origin, width):
    """UI-A-005 with the shared shell's .pk-skip-link (#2627): out of view
    until Tab reaches it first, then in view, and Enter leads to main."""
    open_page(page, component_origin, width=width)
    skip = page.locator("[data-skip-link]")
    assert skip.get_attribute("class") == "pk-skip-link"
    box = skip.bounding_box()
    assert box["y"] + box["height"] <= 0, box
    tab_to_next(page)
    eventually(page, "document.activeElement.hasAttribute('data-skip-link')", True)
    box = skip.bounding_box()
    assert box["y"] >= 0 and box["x"] >= 0, box
    page.keyboard.press("Enter")
    eventually(page, "location.hash", "#main")


@CHROMIUM
def test_the_shell_shows_the_menu_as_it_is(page, component_origin):
    """The current entry, its count in words, an unavailable entry with its
    reason in view, and Help and the account at the foot."""
    open_page(page, component_origin)
    nav = page.get_by_role("navigation", name="Administration")
    current = nav.locator("[aria-current=page]")
    assert current.count() == 1 and "Additional information" in current.inner_text()
    visible(nav.get_by_role("link", name="Additional information (").first)
    off = nav.locator('[aria-disabled="true"]').first
    visible(off.locator(".nav-reason"))
    assert off.get_attribute("href") is None
    foot = page.get_by_role("navigation", name="Help")
    assert foot.get_by_role("link", name="Help").get_attribute("href") == HELP
    visible(page.get_by_text("Morgan Lee"))


@ENGINES
def test_signed_out_there_is_one_column(page, component_origin, axe_source):
    """The base without the Admin chrome: no sidebar, no top bar, one column."""
    problems = open_page(page, component_origin, BARE_PATH, width=320)
    assert page.locator("#sidebar, .topbar").count() == 0
    assert axe_violations(page, axe_source) == []
    assert problems == []


@ENGINES
def test_the_js_panel_shows_without_javascript(browser_engine, component_origin):
    """UI-R-001: only the panel that says so shows."""
    context = browser_engine.new_context(java_script_enabled=False)
    page = context.new_page()
    page.goto(component_origin + PATH)
    visible(page.get_by_text("The Admin portal needs JavaScript."))
    assert page.locator("#sidebar").is_hidden() and page.locator("main").is_hidden()
    context.close()


# Classic pages of different kinds: the home page, a form, a dense table, a
# dashboard, and a confirmation dialog's worth of buttons.
CLASSIC = ("/home", "/campaign-settings", "/logs", SYSTEM_HEALTH, "/users")

# Every element's layout in the classic body. Colours, shadows and the corner
# radius change by design, so they are left out; the fonts are pinned alike.
LAYOUT = """() => {
  const names = ['display', 'position', 'boxSizing', 'marginTop', 'marginRight',
    'marginBottom', 'marginLeft', 'paddingTop', 'paddingRight', 'paddingBottom',
    'paddingLeft', 'borderTopWidth', 'borderRightWidth', 'borderBottomWidth',
    'borderLeftWidth', 'borderTopStyle', 'fontSize', 'fontWeight', 'lineHeight',
    'letterSpacing', 'textAlign', 'textWrap', 'whiteSpace', 'maxWidth',
    'minHeight', 'gap', 'alignItems', 'justifyContent', 'flexWrap', 'overflowX',
    'overflowY', 'cursor', 'textDecorationLine'];
  return [...document.querySelectorAll('body *')].map((el) => {
    const style = getComputedStyle(el);
    const box = el.getBoundingClientRect();
    return [el.tagName + '#' + el.id + '.' + el.getAttribute('class'),
      ...names.map((name) => name + ': ' + style[name]),
      ...['x', 'y', 'width', 'height'].map((k) => k + ': ' + Math.round(box[k]))];
  });
}"""
# Both readings draw in one font, so only the bridge can move anything.
PIN = """() => {
  const root = document.documentElement.style;
  root.setProperty('--serif', 'sans-serif');
  root.setProperty('--mono', 'monospace');
  root.setProperty('font-family', 'sans-serif');
}"""
BRIDGE = """async () => {
  document.body.classList.add('classic-body');
  const first = document.querySelector('link[rel=stylesheet]');
  for (const name of ['parishkit/shell', 'stewardship/stewardship-accent',
    'stewardship/classic-bridge']) {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = '/static/' + name + '.css';
    const loaded = new Promise((done, fail) => {
      link.onload = done;
      link.onerror = fail;
    });
    first.before(link);
    await loaded;
  }
}"""


@CHROMIUM
@pytest.mark.parametrize("width", [1366, 320])
@pytest.mark.parametrize("path", CLASSIC)
def test_the_bridge_keeps_a_classic_pages_layout(page, component_origin, path, width):
    """With the family layer, the shared shell's sheet and the bridge, every
    element of a classic page has the box and the layout it has without
    them; its colours change."""
    page.emulate_media(color_scheme="light", reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(component_origin + path)
    visible(page.locator("main"))
    page.evaluate(PIN)
    before = page.evaluate(LAYOUT)
    assert len(before) > 80 and page.locator(".btn").count() > 0
    paper = style(page.locator("body"), "backgroundColor")
    page.evaluate(BRIDGE)
    after = page.evaluate(LAYOUT)
    changed = [
        (old[0], sorted(set(old) ^ set(new)))
        for old, new in zip(before, after, strict=True)
        if old != new
    ]
    assert changed == [], "\n".join(str(item) for item in changed[:8])
    assert paper == rgb(COLORS["page"])
    assert style(page.locator("body"), "backgroundColor") == FAMILY_SURFACE["light"]


@CHROMIUM
@pytest.mark.parametrize("path", CLASSIC)
def test_a_classic_page_loads_nothing_new(page, component_origin, path):
    """No family sheet, shell or bridge is requested by a classic page."""
    requested = []
    page.on("request", lambda request: requested.append(request.url))
    page.goto(component_origin + path)
    visible(page.locator("main"))
    new = ("/static/parishkit/", "stewardship-a", "classic-bridge", "admin-shell")
    assert [url for url in requested if any(part in url for part in new)] == []
    assert page.locator(".shell, .classic-body").count() == 0
