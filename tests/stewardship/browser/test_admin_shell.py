"""The Admin shell on the family layer (#2615, #2662).

The shell is the family's shared one (parishkit/shell.css and shell.js,
#2627) with Stewardship's parts. On a test-only page on admin-page.html: its
behaviour (the drawer, Appearance, no sideways scrolling, axe) and that the
shared button draws in the family's look. On classic pages, which stand in
it since #2662: that each fits and is accessible at 1366 and 320 px, that
ui-v1.css does not reach the shell's markup, that a classic body keeps
the layout ui-v1.css alone gives it (but for parts the bridge restyles on
purpose), and that a target brought into view below 60rem clears the
sticky top bar.
"""

import pytest

from parishkit.stewardship.web.design_tokens import COLORS, DARK_COLORS

from .hosted_file_components import CLASSIC as HOSTED_CLASSIC
from .keyboard import tab_to_next, tab_to_previous
from .settings_components import PARISH_CLASSIC
from .shell_components import BARE_PATH, HELP, PATH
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
    """UI-A-005 with the family's .pk-skip-link (#2627, #2643): out of view
    until Tab reaches it first, then in view at the top left, on top, a
    24 px target and a control's height (UI-A-004), and Enter leads to
    main."""
    open_page(page, component_origin, width=width)
    skip = page.locator("[data-skip-link]")
    assert skip.get_attribute("class") == "pk-skip-link"
    box = skip.bounding_box()
    assert box["y"] + box["height"] <= 0, box
    tab_to_next(page)
    eventually(page, "document.activeElement.hasAttribute('data-skip-link')", True)
    box = skip.bounding_box()
    assert 0 <= box["x"] <= 16 and 0 <= box["y"] <= 16, box
    # The family's standard control height, 2.25rem.
    assert box["width"] >= 24 and box["height"] >= 36, box
    assert page.evaluate(
        "([x, y]) => document.elementFromPoint(x, y).closest('[data-skip-link]')"
        " !== null",
        [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2],
    )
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


# Classic pages of different kinds, each now in the shell (#2662): a form
# and an action table with its dialog. Each real classic sample was swapped
# for a page still classic when the revamp's group that held it converted
# (#2420): the Integration settings pages (the list, the dense table and
# the secret field's first sample) in A8 (#3074), the Parish settings pages
# in A6 (#3072), and the setup wizard's steps (the last setup step and
# secret field samples) in A9 (#3075). The pages left classic draw parts
# the bridge restyles on purpose (Past campaigns' irreversible caution), so
# fixture pages on admin-base.html, which stay classic as long as the
# classic base and the bridge do, stand for the classic body.
CLASSIC = (
    # Parish settings' form on admin-base.html, a fixture page that stays
    # classic (settings_components). It took the real page's place once
    # Parish settings converted (#3072), which had taken Share options'
    # (#2774).
    PARISH_CLASSIC,
    # Hosted files' action table and its Delete dialog on admin-base.html,
    # a fixture page that stays classic (hosted_file_components). It took
    # the setup steps' place once the setup wizard converted (A9, #3075).
    HOSTED_CLASSIC,
)
# The samples whose classic body the bridge leaves as ui-v1.css draws it.
# Not Hosted files': the bridge pins its action column on purpose (the
# shared pinned-actions.css, UI-R-033), which moves that column's cells.
UNCHANGED = (PARISH_CLASSIC,)

# The layout of each element of the classic body, its box measured from the
# body's own corner. Colours, shadows and the corner radius change by design,
# so they are left out; the fonts are pinned alike.
NAMES = """['display', 'position', 'boxSizing', 'marginTop', 'marginRight',
  'marginBottom', 'marginLeft', 'paddingTop', 'paddingRight', 'paddingBottom',
  'paddingLeft', 'borderTopWidth', 'borderRightWidth', 'borderBottomWidth',
  'borderLeftWidth', 'borderTopStyle', 'fontSize', 'fontWeight', 'lineHeight',
  'letterSpacing', 'textAlign', 'textWrap', 'whiteSpace', 'maxWidth',
  'minHeight', 'gap', 'alignItems', 'justifyContent', 'flexWrap', 'overflowX',
  'overflowY', 'cursor', 'textDecorationLine', 'overflowWrap']"""
BODY_LAYOUT = (
    """() => {
  const names = """
    + NAMES
    + """;
  const body = document.querySelector('main .classic-body');
  const corner = body.getBoundingClientRect();
  return [body, ...body.querySelectorAll('*')].map((el) => {
    const style = getComputedStyle(el);
    const box = el.getBoundingClientRect();
    // An element with no box (display: none) has no place to compare.
    const place = el.getClientRects().length ? [
      'x: ' + Math.round(box.x - corner.x), 'y: ' + Math.round(box.y - corner.y),
      'width: ' + Math.round(box.width), 'height: ' + Math.round(box.height)] : [];
    return [el.tagName + '#' + el.id + '.' + el.getAttribute('class'),
      ...names.map((name) => name + ': ' + style[name]), ...place];
  });
}"""
)
# Both readings draw in one font, and the classic body keeps its width, so
# only the bridge and the shell's sheets can move anything inside it.
PIN = """() => {
  const root = document.documentElement.style;
  for (const name of ['--serif', '--font']) root.setProperty(name, 'sans-serif');
  for (const name of ['--mono', '--font-mono']) root.setProperty(name, 'monospace');
  root.setProperty('font-family', 'sans-serif');
  const body = document.querySelector('main .classic-body');
  body.style.width = body.getBoundingClientRect().width + 'px';
}"""
# The page as ui-v1.css alone draws it: no bridge, so no family layer, shell
# or Stewardship sheet either.
UNBRIDGE = """() => {
  document.querySelector('link[href$="/classic-bridge.css"]').remove();
}"""


def open_classic(page, origin, path, width):
    """A classic page at ``width``, light, with its errors and refused
    requests collected (each refused request by its address)."""
    problems = []
    page.on(
        "console",
        lambda m: (
            m.type == "error"
            and not m.text.startswith("Failed to load resource")
            and problems.append(m.text)
        ),
    )
    page.on(
        "response",
        lambda r: r.status >= 400 and problems.append(f"{r.status} {r.url}"),
    )
    page.on("pageerror", lambda error: problems.append(str(error)))
    page.emulate_media(color_scheme="light", reduced_motion="reduce")
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(origin + path)
    visible(page.locator("main .classic-body"))
    return problems


@CHROMIUM
@pytest.mark.parametrize("width", [1366, 320])
@pytest.mark.parametrize("path", UNCHANGED)
def test_the_bridge_keeps_a_classic_pages_layout(page, component_origin, path, width):
    """In the shell, with the family layer, the shell's and Stewardship's
    sheets and the bridge, every element of a classic body has the box and
    the layout ui-v1.css alone gives it in a column of the same width; its
    colours change."""
    open_classic(page, component_origin, path, width)
    page.evaluate(PIN)
    after = page.evaluate(BODY_LAYOUT)
    # Every sample is sizeable and holds a button; the Testing banner stands
    # among the page-wide notices outside the classic body (#2663).
    assert len(after) > 30 and page.locator("main .classic-body .btn").count() > 0
    assert style(page.locator("html"), "backgroundColor") == FAMILY_SURFACE["light"]
    page.evaluate(UNBRIDGE)
    before = page.evaluate(BODY_LAYOUT)
    changed = [
        (old[0], sorted(set(old) ^ set(new)))
        for old, new in zip(before, after, strict=True)
        if old != new
    ]
    assert changed == [], "\n".join(str(item) for item in changed[:8])
    assert style(page.locator("body"), "backgroundColor") == rgb(COLORS["page"])


# Each element of the shell, outside the classic body: what it looks like,
# and for the sidebar's and top bar's parts where it is.
SHELL_LOOK = (
    """() => {
  const names = """
    + NAMES
    + """.concat(['color', 'backgroundColor', 'fontFamily', 'listStyleType',
      'float', 'clear', 'width', 'height', 'opacity', 'visibility', 'transform']);
  const parts = ['html', 'body', '.pk-skip-link', '.shell', 'main', '.page',
    '.page-foot', '.page-foot *', '.topbar', '.topbar *', '.sidebar', '.sidebar *',
    '.page-notices', '.page-notices *'];
  return [...document.querySelectorAll(parts.join(', '))].map((el) => {
    const style = getComputedStyle(el);
    const fixed = el.closest('.topbar, .sidebar, .pk-skip-link');
    const box = el.getBoundingClientRect();
    return [el.tagName + '#' + el.id + '.' + el.getAttribute('class'),
      ...names.filter((name) => fixed || !['width', 'height'].includes(name))
        .map((name) => name + ': ' + style[name]),
      ...(fixed ? ['x', 'y', 'width', 'height'] : [])
        .map((k) => k + ': ' + Math.round(box[k]))];
  });
}"""
)
# Every classic sheet off: ui-v1.css and the page's own; the bridge, which
# carries the family layer, the shell and Stewardship's sheets, stays.
CLASSIC_OFF = """() => {
  for (const link of document.querySelectorAll('link[rel=stylesheet]')) {
    if (!link.href.endsWith('/classic-bridge.css')) link.disabled = true;
  }
}"""


@ENGINES
@pytest.mark.parametrize("width", [1366, 390])
@pytest.mark.parametrize("path", CLASSIC[:2])
def test_ui_v1_does_not_reach_the_shell(page, component_origin, path, width):
    """#2627's open item: ui-v1.css styles plain elements (nav ul, label,
    fieldset, legend, main, button and more). With it and the page's classic
    sheets loaded, every part of the shell looks and sits exactly as with
    them off, which is how a converted page draws it."""
    open_classic(page, component_origin, path, width)
    if width < 960:
        page.get_by_role("button", name="Menu").click()
        visible(page.locator("#sidebar"))
    loaded = page.evaluate(SHELL_LOOK)
    assert len(loaded) > 40
    page.evaluate(CLASSIC_OFF)
    off = page.evaluate(SHELL_LOOK)
    changed = [
        (old[0], sorted(set(old) ^ set(new)))
        for old, new in zip(off, loaded, strict=True)
        if old != new
    ]
    assert changed == [], "\n".join(str(item) for item in changed[:8])


@ENGINES
@pytest.mark.parametrize("width", [1366, 320])
@pytest.mark.parametrize("path", CLASSIC)
def test_a_classic_page_stands_in_the_shell(
    page, component_origin, axe_source, path, width
):
    """The sidebar (or the top bar below 60rem) round the classic body, no
    sideways scrolling, no axe violation and no error; the drawer opens."""
    problems = open_classic(page, component_origin, path, width)
    assert page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )
    narrow = width < 960
    assert page.locator(".topbar").is_visible() == narrow
    assert page.locator("#sidebar").is_visible() != narrow
    assert page.locator("main .classic-body").count() == 1
    assert page.locator(".site-header, .admin-sidebar, .skip-link").count() == 0
    if narrow:
        page.get_by_role("button", name="Menu").click()
        visible(page.locator("#sidebar"))
        assert page.locator("#main").get_attribute("inert") is not None
        page.keyboard.press("Escape")
    # Checked before axe, whose stylesheet reading refetches the bridge's
    # imports from the page's address and trips the CSP itself.
    assert problems == []
    assert axe_violations(page, axe_source) == []


@ENGINES
@pytest.mark.parametrize("width", [390, 1366])
def test_a_target_brought_into_view_clears_the_top_bar(page, component_origin, width):
    """Below 60rem the top bar stays over the page's top, so a target that
    scrollIntoView (or focus, or a fragment) brings into view stops below
    it, never under it (scroll-padding-top); wider, with no bar, it reaches
    the window's top."""
    open_classic(page, component_origin, PARISH_CLASSIC, width)
    page.evaluate("document.querySelector('main').style.minHeight = '4000px'")
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    heading = page.locator("main h1")
    assert heading.evaluate("h => h.getBoundingClientRect().bottom < 0")
    heading.evaluate("h => h.scrollIntoView({block: 'nearest'})")
    top = heading.evaluate("h => h.getBoundingClientRect().top")
    # The page did not just stop at its top, which would hide no target.
    assert page.evaluate("window.scrollY") > 0
    if width < 960:
        bar = page.locator(".topbar").bounding_box()
        assert top >= bar["y"] + bar["height"], (top, bar)
    else:
        assert abs(top) <= 1, top
