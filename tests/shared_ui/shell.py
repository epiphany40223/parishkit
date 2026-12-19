"""Browser checks of the shared sidebar shell (#2627, UI-R-007).

The pages, ``shell.html`` and ``shell_bare.html``, are static and belong to
no product. Each product's browser job runs every check here in each of its
engines, through a thin test file (``tests/<product>/browser/test_shell*``)
that passes its own browser and its own pinned axe-core. This module imports
no product, and no Playwright: the browser comes from the caller.
"""

import contextlib
import sys
from pathlib import Path

import parishkit.ui

HERE = Path(__file__).parent
STATIC = Path(parishkit.ui.__file__).parent / "static"
ORIGIN = "http://shell.test"
# The narrowest width, a tablet's (still the drawer), and a laptop's.
WIDTHS = (320, 700, 1366)
NARROW = (320, 700)
SCHEMES = ("light", "dark")
# The family's --surface-subtle, which the sidebar and top bar draw on.
SUBTLE = {"light": "rgb(246, 247, 249)", "dark": "rgb(21, 23, 28)"}
# The family's --surface, which a menu group's box draws on.
SURFACE = {"light": "rgb(255, 255, 255)", "dark": "rgb(27, 30, 36)"}
# A parish name with no break in it, wider than the sidebar.
UNBROKEN = "SaintExampleOfTheVeryLongParishNameWithNoSpaceInIt" * 2
# A product's own policy or stricter (UI-S-001).
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "base-uri 'none'; form-action 'none'"
)
TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
}
# Records policy violations, which the page must have none of.
PROBE = """(() => {
  window.violations = [];
  document.addEventListener("securitypolicyviolation",
    (event) => window.violations.push(event.violatedDirective));
})()"""
# The collapsible groups (UI-R-008): the check page's product key and the
# change that puts its current entry in the Settings group.
NAV_KEY = "pk-nav-collapsed:example"
CURRENT_IN_SETTINGS = (
    ('aria-current="page" id="home"', 'id="home"'),
    (
        '<a href="#main" id="settings">',
        '<a href="#main" aria-current="page" id="settings">',
    ),
)
AXE_RUN = """async () => (await axe.run(document, {
    runOnly: {type: 'tag',
              values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']}
})).violations.map(({id, nodes}) => ({id, targets: nodes.map(n => n.target)}))"""


# ---- The page -------------------------------------------------------------


def answer(route):
    """Serve the pages, their stand-in product sheet and the family's files;
    nothing else."""
    path = route.request.url.removeprefix(ORIGIN).partition("?")[0]
    if path == "/current":
        # The check page with the current entry in the Settings group.
        page = (HERE / "shell.html").read_text(encoding="utf-8")
        for old, new in CURRENT_IN_SETTINGS:
            assert page.count(old) == 1, old
            page = page.replace(old, new)
        route.fulfill(
            body=page,
            content_type=TYPES[".html"],
            headers={"Content-Security-Policy": CSP},
        )
        return
    allowed = {
        "/": HERE / "shell.html",
        "/bare": HERE / "shell_bare.html",
        # The family components page (components.py), with no shell.
        "/components": HERE / "components.html",
        "/shell_page.css": HERE / "shell_page.css",
        **{
            f"/parishkit/{name}": STATIC / "parishkit" / name
            for name in (
                "parishkit.css",
                "shell.css",
                "shell.js",
                "nav-groups.css",
                "nav-groups.js",
                "theme.js",
                "icons.svg",
            )
        },
    }
    if path not in allowed:
        route.fulfill(status=404, body="")
        return
    file = allowed[path]
    route.fulfill(
        body=file.read_bytes(),
        content_type=TYPES[file.suffix],
        headers={"Content-Security-Policy": CSP},
    )


@contextlib.contextmanager
def opened(browser, *, path="/", width=1366, height=800, **options):
    """A check page in a context of its own; fails on any page error or
    policy violation. ``init`` is a script run before the page's own (to
    seed its storage), and ``blocked`` names files answered with 404."""
    init = options.pop("init", None)
    blocked = tuple(options.pop("blocked", ()))
    context = browser.new_context(
        viewport={"width": width, "height": height},
        reduced_motion=options.pop("reduced_motion", "no-preference"),
        **options,
    )
    try:
        context.route(
            f"{ORIGIN}/**",
            lambda route: (
                route.fulfill(status=404, body="")
                if blocked and route.request.url.endswith(blocked)
                else answer(route)
            ),
        )
        page = context.new_page()
        page.set_default_timeout(10_000)
        problems = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.add_init_script(PROBE)
        if init:
            page.add_init_script(init)
        page.goto(f"{ORIGIN}{path}")
        yield page
        assert problems == []
        assert page.evaluate("window.violations") == []
    finally:
        context.close()


def until(page, script, arg=None, *, said=None):
    """Wait for the script to be true, asked from here: wait_for_function
    asks in the page with eval, which the policy refuses (#1155). `said` is
    the failure's message, where the script alone would not explain it."""
    for _ in range(200):
        if page.evaluate(script, arg):
            return
        page.wait_for_timeout(50)
    raise AssertionError(said or f"never true: {script}")


def tab(page, back=False):
    """Press Tab (or Shift+Tab). WebKit on macOS skips links and, going back,
    buttons, as Safari does by default; there Option reaches them (#1043)."""
    webkit = page.context.browser.browser_type.name == "webkit"
    key = "Shift+Tab" if back else "Tab"
    page.keyboard.press(f"Alt+{key}" if webkit and sys.platform == "darwin" else key)


def focused(page):
    """What has focus: its id, "toggle" for the menu button, or its tag."""
    return page.evaluate("""() => {
        const el = document.activeElement;
        if (el.hasAttribute('data-nav-toggle')) return 'toggle';
        if (el.hasAttribute('data-skip-link')) return 'skip';
        return el.id || el.tagName;
    }""")


def is_open(page):
    """Whether the drawer is open; the shell's state and the button agree."""
    shown = page.evaluate(
        "document.querySelector('[data-shell]').hasAttribute('data-nav-open')"
    )
    expanded = page.locator("[data-nav-toggle]").get_attribute("aria-expanded")
    assert expanded == ("true" if shown else "false")
    return shown


def inert(page):
    """The elements marked inert: "skip" for the skip link, else ids."""
    return sorted(
        page.evaluate("""[...document.querySelectorAll('[inert]')]
        .map((e) => (e.hasAttribute('data-skip-link') ? 'skip' : e.id || e.tagName))""")
    )


def wait_hidden(page):
    """Wait for the closed drawer to finish sliding out and leave view."""
    until(
        page,
        "getComputedStyle(document.getElementById('sidebar')).visibility === 'hidden'",
    )


def no_sideways_scroll(page):
    """Nothing scrolls sideways."""
    return page.evaluate(
        "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    )


# ---- The checks -----------------------------------------------------------


def check_the_wide_layout(browser):
    """At a laptop's width the sidebar stands in place beside the page; the
    top bar and its menu button are not drawn and nothing is inert."""
    with opened(browser, width=1366) as page:
        assert not page.locator("[data-nav-toggle]").is_visible()
        assert not page.locator(".topbar").is_visible()
        side = page.locator("#sidebar").bounding_box()
        main = page.locator("#main").bounding_box()
        assert side["x"] == 0 and side["width"] == 240, side
        assert side["height"] == 800, side
        assert main["x"] >= 240, main
        assert inert(page) == []
        assert not is_open(page)
        assert no_sideways_scroll(page)


def check_the_closed_drawer_is_out_of_the_way(browser):
    """Below 60rem the closed drawer is off screen and out of the tab order:
    Tab goes from the skip link to the menu button, then into the page."""
    for width in NARROW:
        with opened(browser, width=width) as page:
            assert not page.locator("#sidebar").is_visible(), width
            toggle = page.locator("[data-nav-toggle]")
            assert toggle.is_visible(), width
            assert not is_open(page)
            assert page.locator(".topbar").bounding_box()["height"] == 52, width
            reached = []
            for _ in range(3):
                tab(page)
                reached.append(focused(page))
            assert reached == ["skip", "toggle", "content-link"], (width, reached)
            assert no_sideways_scroll(page), width


def check_opening_moves_focus_in_and_makes_the_page_inert(browser):
    """The menu button opens the drawer under the top bar; focus moves to its
    first control; the page and the skip link are inert, the top bar and the
    drawer are not; Tab stays in the menu button and the drawer."""
    for width in NARROW:
        with opened(browser, width=width) as page:
            page.locator("[data-nav-toggle]").focus()
            page.keyboard.press("Enter")
            assert is_open(page), width
            assert focused(page) == "brand", width
            assert inert(page) == ["main", "skip"], width
            until(
                page,
                "document.getElementById('sidebar').getBoundingClientRect().x === 0",
            )
            side = page.locator("#sidebar").bounding_box()
            assert round(side["y"]) == 52, side
            assert round(side["width"]) == min(288, round(width * 0.85)), side
            # Shift+Tab from the first control reaches the menu button: the
            # skip link before it is inert.
            tab(page, back=True)
            assert focused(page) == "toggle", width
            tab(page)
            assert focused(page) == "brand", width
            reached = set()
            for _ in range(24):
                tab(page)
                reached.add(
                    page.evaluate("""() => {
                    const el = document.activeElement;
                    if (el.closest('#sidebar')) return 'drawer';
                    if (el.hasAttribute('data-nav-toggle')) return 'toggle';
                    if (el === document.body) return 'BODY';
                    return el.id || el.tagName;
                }""")
                )
            # Past the drawer's end focus leaves the page for the browser's
            # own controls (BODY; Firefox keeps the last control as active),
            # never for the page behind.
            assert "drawer" in reached, (width, reached)
            assert reached <= {"drawer", "toggle", "BODY"}, (width, reached)
            assert no_sideways_scroll(page), width


def check_escape_closes_and_focus_returns(browser):
    """Escape closes the drawer, puts focus back on the menu button and the
    page is no longer inert; with the drawer closed, Escape does nothing."""
    with opened(browser, width=320) as page:
        page.locator("[data-nav-toggle]").click()
        assert is_open(page)
        page.keyboard.press("Tab")
        page.keyboard.press("Escape")
        assert not is_open(page)
        assert focused(page) == "toggle"
        assert inert(page) == []
        wait_hidden(page)
        page.keyboard.press("Escape")
        assert not is_open(page)
        assert focused(page) == "toggle"


def check_an_escape_used_inside_the_drawer_keeps_it_open(browser):
    """An Escape that something in the drawer already used (it called
    preventDefault, closing a popup of its own) leaves the drawer open."""
    with opened(browser, width=320) as page:
        page.locator("[data-nav-toggle]").click()
        page.evaluate("""() => document.getElementById('sidebar')
            .addEventListener('keydown', (event) => event.preventDefault())""")
        page.keyboard.press("Escape")
        assert is_open(page)
        assert focused(page) == "brand"


def check_escape_closing_the_drawer_is_used_up(browser):
    """The Escape that closes the drawer is marked used (defaultPrevented),
    so another panel that skips a used Escape (a Help panel) stays open; a
    closed drawer leaves Escape unused."""
    with opened(browser, width=320) as page:
        page.evaluate("""() => {
            window.seen = [];
            window.addEventListener('keydown', (event) => {
                if (event.key === 'Escape') window.seen.push(event.defaultPrevented);
            });
        }""")
        page.locator("[data-nav-toggle]").click()
        page.keyboard.press("Escape")
        assert not is_open(page)
        page.keyboard.press("Escape")
        assert page.evaluate("window.seen") == [True, False]


def check_escape_in_a_dialog_closes_only_the_dialog(browser):
    """A modal dialog owns its Escape: the browser closes the dialog and the
    drawer stays open, whether focus is in the dialog or on the page's body,
    and whether the dialog's markup is in the drawer or elsewhere on the
    page. The next Escape closes the drawer."""
    open_dialog = """([where, focusable]) => {
        const dialog = document.createElement('dialog');
        dialog.setAttribute('aria-label', 'A question');
        const part = document.createElement(focusable ? 'button' : 'p');
        part.textContent = 'Keep';
        dialog.append(part);
        document.querySelector(where).append(dialog);
        dialog.showModal();
        if (!focusable) document.activeElement.blur();
        window.dialog = dialog;
    }"""
    for case in (("#sidebar", True), ("#sidebar", False), ("body", True)):
        with opened(browser, width=320) as page:
            page.locator("[data-nav-toggle]").click()
            page.evaluate(open_dialog, list(case))
            assert focused(page) == ("BUTTON" if case[1] else "BODY"), case
            page.keyboard.press("Escape")
            until(page, "!window.dialog.open")
            assert is_open(page), case
            assert inert(page) == ["main", "skip"], case
            page.keyboard.press("Escape")
            assert not is_open(page), case
            assert focused(page) == "toggle", case


def check_the_button_and_the_scrim_close(browser):
    """The menu button stays above the scrim and closes the drawer; so does a
    press on the scrim; a press inside the drawer does not. Each puts focus
    back on the button."""
    with opened(browser, width=320, height=640) as page:
        toggle = page.locator("[data-nav-toggle]")
        toggle.click()
        at = toggle.bounding_box()
        hit = page.evaluate(
            "([x, y]) => !!document.elementFromPoint(x, y)"
            ".closest('[data-nav-toggle]')",
            [at["x"] + at["width"] / 2, at["y"] + at["height"] / 2],
        )
        assert hit
        toggle.click()
        assert not is_open(page)
        assert focused(page) == "toggle"
        assert inert(page) == []
        wait_hidden(page)

        toggle.click()
        # A press on plain drawer content (the navigation's own padding,
        # left of the entries), not on a control.
        page.locator(".nav").click(position={"x": 4, "y": 4})
        assert is_open(page)
        side = page.locator("#sidebar").bounding_box()
        # Right of the drawer, left of any reserved scrollbar gutter.
        page.mouse.click(side["x"] + side["width"] + 20, 500)
        assert not is_open(page)
        assert focused(page) == "toggle"
        assert inert(page) == []


def check_widening_closes_without_moving_focus(browser):
    """A window widened past 60rem with the drawer open closes it: the
    sidebar stands in place, nothing is inert and focus stays where it was."""
    with opened(browser, width=700) as page:
        page.locator("[data-nav-toggle]").click()
        assert focused(page) == "brand"
        page.set_viewport_size({"width": 1366, "height": 800})
        # The media query's change event comes later; wait for it.
        until(
            page,
            "!document.querySelector('[data-shell]').hasAttribute('data-nav-open')",
        )
        assert not is_open(page)
        assert inert(page) == []
        assert focused(page) == "brand"
        assert page.locator("#sidebar").is_visible()
        assert not page.locator("[data-nav-toggle]").is_visible()


def check_the_skip_link(browser):
    """UI-A-005: at every width Tab reaches the skip link first, in view; it
    is out of view otherwise, and leads to the page's content."""
    for width in WIDTHS:
        with opened(browser, width=width) as page:
            skip = page.locator("[data-skip-link]")
            box = skip.bounding_box()
            assert box["y"] + box["height"] <= 0, (width, box)
            tab(page)
            assert focused(page) == "skip", width
            box = skip.bounding_box()
            assert box["y"] >= 0 and box["x"] >= 0, (width, box)
            on_top = page.evaluate(
                "([x, y]) => document.elementFromPoint(x, y)"
                ".closest('[data-skip-link]') !== null",
                [box["x"] + box["width"] / 2, box["y"] + box["height"] / 2],
            )
            assert on_top, width
            page.keyboard.press("Enter")
            assert page.evaluate("location.hash") == "#main", width


def check_scrolled_to_targets_clear_the_top_bar(browser):
    """Below 60rem the sticky top bar never covers what the page scrolls to:
    an in-page link's target, a control focused above the view, or one a
    script scrolls into view stops just below the bar. At a laptop's width,
    with no top bar, each reaches the top. (A focused control may be
    centred instead, as Chromium does, but never under the bar.)"""
    top = "(s) => document.querySelector(s).getBoundingClientRect().top"
    for width in WIDTHS:
        with opened(browser, path="/#further", width=width) as page:
            bar = 52 if width in NARROW else 0
            until(page, "window.scrollY > 0")
            landed = [page.evaluate(top, "#further")]
            page.evaluate("document.getElementById('further').scrollIntoView()")
            landed.append(page.evaluate(top, "#further"))
            # Within a pixel: a heading's box can sit half a pixel off.
            for each in landed:
                assert bar - 1 <= each <= bar + 16, (width, landed)
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            # The link starts above the view, and WebKit may scroll to it a
            # moment after the focus (#3462).
            assert page.evaluate(top, "#further-link") < 0, width
            page.locator("#further-link").focus()
            until(
                page,
                "([s, least]) =>"
                " document.querySelector(s).getBoundingClientRect().top >= least",
                ["#further-link", bar - 1],
                said=f"at {width} px the focused link never cleared the top bar",
            )


def check_reduced_motion(browser):
    """UI-A-007: under the reduced-motion preference the drawer does not
    slide: open, it is in place at once; closed, it is gone at once.
    Otherwise it slides."""
    with opened(browser, width=320, reduced_motion="reduce") as page:
        page.locator("[data-nav-toggle]").click()
        style = page.evaluate("""() => {
            const s = getComputedStyle(document.getElementById('sidebar'));
            return [s.transitionDuration, s.transform, s.visibility];
        }""")
        assert style[0].split(", ") == ["0s"] * len(style[0].split(", ")), style
        assert style[1] == "none" and style[2] == "visible", style
        page.keyboard.press("Escape")
        assert (
            page.evaluate(
                "getComputedStyle(document.getElementById('sidebar')).visibility"
            )
            == "hidden"
        )
    with opened(browser, width=320) as page:
        duration = page.evaluate(
            "getComputedStyle(document.getElementById('sidebar')).transitionDuration"
        )
        assert "0.2s" in duration, duration


def check_light_and_dark(browser):
    """Both schemes: the sidebar and the top bar draw on the subtle surface,
    and the scrim dims the page behind the open drawer."""
    for scheme in SCHEMES:
        with opened(browser, width=1366, color_scheme=scheme) as page:
            background = page.evaluate(
                "getComputedStyle(document.getElementById('sidebar')).backgroundColor"
            )
            assert background == SUBTLE[scheme], (scheme, background)
        with opened(browser, width=320, color_scheme=scheme) as page:
            topbar = page.evaluate(
                "getComputedStyle(document.querySelector('.topbar')).backgroundColor"
            )
            assert topbar == SUBTLE[scheme], (scheme, topbar)
            page.locator("[data-nav-toggle]").click()
            scrim = page.evaluate(
                "getComputedStyle(document.querySelector('[data-shell]'), '::after')"
                ".backgroundColor"
            )
            assert scrim not in ("rgba(0, 0, 0, 0)", "transparent", ""), scrim


def check_a_long_parish_name(browser):
    """At 320 px the top bar keeps one line: a long name ends in an ellipsis;
    in the sidebar it wraps, and nothing scrolls sideways. A name with no
    break in it wraps in the sidebar too, at every width."""
    with opened(browser, width=320) as page:
        name = page.locator(".topbar .brand-name")
        assert name.evaluate("(n) => n.scrollWidth > n.clientWidth")
        assert name.evaluate("(n) => getComputedStyle(n).textOverflow") == "ellipsis"
        page.locator("[data-nav-toggle]").click()
        assert page.locator("#sidebar").evaluate(
            "(n) => n.scrollWidth <= n.clientWidth"
        )
        assert no_sideways_scroll(page)
    for width in WIDTHS:
        with opened(browser, width=width) as page:
            page.evaluate(
                """(name) => document.querySelectorAll('.brand-name')
                .forEach((n) => { n.textContent = name; })""",
                UNBROKEN,
            )
            if width in NARROW:
                page.locator("[data-nav-toggle]").click()
            assert page.locator("#sidebar").evaluate(
                "(n) => n.scrollWidth <= n.clientWidth"
            ), width
            assert no_sideways_scroll(page), width


def check_the_current_entry(browser):
    """The current entry looks the same whether it is the page's own
    (aria-current="page") or the one a shown sub-page belongs to ("true"),
    in the navigation and the foot navigation; an unavailable entry marked
    current keeps its grey text."""
    look = """(n) => { const s = getComputedStyle(n);
        return [s.backgroundColor, s.color, s.fontWeight]; }"""
    with opened(browser) as page:
        home = page.locator("#home").evaluate(look)
        grey = page.locator("#reports").evaluate(look)[1]
        for entry in ("#home", "#settings", "#help"):
            page.locator(entry).evaluate(
                "(n) => n.setAttribute('aria-current', 'true')"
            )
            assert page.locator(entry).evaluate(look) == home, entry
        page.locator("#reports").evaluate(
            "(n) => n.setAttribute('aria-current', 'true')"
        )
        current = page.locator("#reports").evaluate(look)
        assert current[0] == home[0] and current[1] == grey, (current, home, grey)


def check_print(browser):
    """Printing shows the page's content only: no sidebar, top bar or skip
    link, and the content takes the whole width."""
    for width in (320, 1366):
        with opened(browser, width=width) as page:
            page.emulate_media(media="print")
            hidden = page.evaluate("""() => ['#sidebar', '.topbar', '[data-skip-link]']
                .map((s) => getComputedStyle(document.querySelector(s)).display)""")
            assert hidden == ["none"] * 3, (width, hidden)
            assert (
                page.evaluate(
                    "getComputedStyle(document.querySelector('[data-shell]')).display"
                )
                == "block"
            )
    # A drawer left open prints no scrim either.
    with opened(browser, width=320) as page:
        page.locator("[data-nav-toggle]").click()
        assert is_open(page)
        page.emulate_media(media="print")
        scrim = page.evaluate(
            "getComputedStyle(document.querySelector('[data-shell]'), '::after')"
            ".content"
        )
        assert scrim in ("none", "normal"), scrim


def check_the_bare_shell(browser):
    """A shell with no sidebar (sign-in) is the content column alone; the
    script wires nothing there and Escape and presses do nothing."""
    for width in WIDTHS:
        with opened(browser, path="/bare", width=width) as page:
            main = page.locator("#main").bounding_box()
            assert main["x"] == 0, (width, main)
            assert main["width"] >= width - 20, (width, main)
            tab(page)
            assert focused(page) == "skip"
            page.keyboard.press("Escape")
            page.locator("#sign-in").click()
            assert inert(page) == []
            assert not page.evaluate(
                "document.querySelector('[data-shell]').hasAttribute('data-nav-open')"
            )
            assert no_sideways_scroll(page), width


# ---- The box round each menu group (#3263) --------------------------------

# Reads colours as the page paints them: each is drawn on a canvas, so any
# notation comes back as numbers. ``over`` is the first painted background
# under an element (or its own), and ``ratio`` WCAG's contrast ratio.
COLOURS = """
    const pen = Object.assign(document.createElement('canvas'),
        {width: 1, height: 1}).getContext('2d', {willReadFrequently: true});
    const paint = (colour) => {
        pen.clearRect(0, 0, 1, 1);
        pen.fillStyle = colour;
        pen.fillRect(0, 0, 1, 1);
        return [...pen.getImageData(0, 0, 1, 1).data];
    };
    const over = (el) => {
        for (let node = el; node; node = node.parentElement) {
            const colour = paint(getComputedStyle(node).backgroundColor);
            if (colour[3] === 255) return colour;
        }
        return paint('white');
    };
    const light = (colour) => colour.slice(0, 3).map((n) => n / 255)
        .map((n) => (n <= .04045 ? n / 12.92 : ((n + .055) / 1.055) ** 2.4))
        .reduce((sum, n, i) => sum + n * [.2126, .7152, .0722][i], 0);
    const ratio = (one, two) => {
        const [low, high] = [light(one), light(two)].sort((a, b) => a - b);
        return (high + .05) / (low + .05);
    };
"""


def text_contrast(page, selector):
    """The contrast ratio of an element's text on what is painted under it."""
    return page.evaluate(
        f"""(selector) => {{ {COLOURS}
        const el = document.querySelector(selector);
        return ratio(paint(getComputedStyle(el).color), over(el)); }}""",
        selector,
    )


def backgrounds(page, *selectors):
    """What is painted under each element's text, as [r, g, b, alpha]."""
    return page.evaluate(
        f"""(selectors) => {{ {COLOURS}
        return selectors.map((s) => over(document.querySelector(s))); }}""",
        list(selectors),
    )


def group_boxes(page):
    """How each menu group is drawn, in order: its id (None for one with no
    heading), its surface, edge, corners, padding and shadow, its place in
    the sidebar, and the space above it."""
    return page.evaluate("""() => {
        const bar = document.getElementById('sidebar');
        const left = bar.getBoundingClientRect().left + bar.clientLeft;
        let before = null;
        return [...document.querySelectorAll('.nav > *')].map((el) => {
            const s = getComputedStyle(el);
            const at = el.getBoundingClientRect();
            const above = before === null ? null : Math.round(at.top - before);
            before = at.bottom;
            return {
                id: el.getAttribute('data-nav-group'),
                surface: s.backgroundColor,
                edge: ['Top', 'Right', 'Bottom', 'Left'].map(
                    (side) => s[`border${side}Width`] + ' ' + s[`border${side}Style`]),
                corner: s.borderTopLeftRadius,
                padding: s.padding,
                shadow: s.boxShadow,
                start: at.left - left,
                end: left + bar.clientWidth - at.right,
                height: at.height,
                above,
            };
        });
    }""")


def open_menu(page, width):
    """Opens the drawer where there is one."""
    if width in NARROW:
        page.locator("[data-nav-toggle]").click()


def check_each_group_with_a_heading_has_a_box(browser):
    """Each group with a heading stands in a box: the work surface on the
    sidebar's subtle one, a one-pixel edge, 8 px corners, 8 px of padding
    above and below and 4 px at the sides, 12 px apart, with no shadow; with
    or without the collapse script, in both schemes, in the sidebar and the
    drawer. A group with no heading has none."""
    for width, scheme, blocked in (
        (1366, "light", ()),
        (1366, "dark", ("nav-groups.js",)),
        (320, "dark", ()),
        (320, "light", ("nav-groups.js",)),
    ):
        with opened(
            browser,
            width=width,
            color_scheme=scheme,
            blocked=blocked,
            reduced_motion="reduce",
        ) as page:
            open_menu(page, width)
            at = (width, scheme)
            plain, *boxed = group_boxes(page)
            assert plain["id"] is None, at
            assert plain["surface"] == "rgba(0, 0, 0, 0)", (at, plain)
            assert plain["edge"] == ["0px none"] * 4, (at, plain)
            assert [each["id"] for each in boxed] == ["settings", "records"], at
            for each in boxed:
                assert each["surface"] == SURFACE[scheme], (at, each)
                assert each["edge"] == ["1px solid"] * 4, (at, each)
                assert each["corner"] == "8px", (at, each)
                assert each["padding"] == "8px 4px", (at, each)
                assert each["shadow"] == "none", (at, each)
                assert each["above"] == 12, (at, each)
                assert each["start"] == each["end"] > 0, (at, each)


def check_a_box_takes_no_width_from_its_entries(browser):
    """An entry in a box is as wide as one outside it and starts level with
    it, so the box makes no label wrap that fitted before; and the heading
    is one line, in the entries' colour, smaller and bolder than they are."""
    for width in (320, 1366):
        with opened(browser, width=width, reduced_motion="reduce") as page:
            open_menu(page, width)
            home = box(page, "#home")
            for entry in ("#settings", "#reports", "#people"):
                found = box(page, entry)
                assert (found["x"], found["width"]) == (home["x"], home["width"]), (
                    width,
                    entry,
                )
            look = """(n) => { const s = getComputedStyle(n);
                return [s.color, parseFloat(s.fontSize), Number(s.fontWeight)]; }"""
            heading = page.locator(".nav-heading").first.evaluate(look)
            entry = page.locator("#settings").evaluate(look)
            assert heading[0] == entry[0], (heading, entry)
            assert heading[1:] == [13, 650] and entry[1:] == [14, 400]


def check_words_and_states_show_on_a_box(browser):
    """UI-A-001 on the box's surface, in both schemes: the heading, an entry
    at rest, pointed at and current, and an unavailable entry's name and
    reason each have 4.5:1; pointing at an entry, and being the current one,
    paint a pill that differs from the box and from each other."""
    for scheme in SCHEMES:
        with opened(browser, color_scheme=scheme, reduced_motion="reduce") as page:
            page.locator("#people").evaluate(
                "(n) => n.setAttribute('aria-current', 'page')"
            )
            page.locator("#settings").hover()
            words = {
                name: text_contrast(page, name)
                for name in (
                    ".nav-heading button",
                    "#families",
                    "#settings",
                    "#people",
                    "#reports .nav-label",
                    "#reports .nav-reason",
                )
            }
            assert min(words.values()) >= 4.5, (scheme, words)
            rest, pointed, current = backgrounds(
                page, "#families", "#settings", "#people"
            )
            assert len({tuple(each) for each in (rest, pointed, current)}) == 3, scheme


def check_focus_rings_on_a_box_are_whole(browser):
    """UI-A-005: the focus ring of each entry at a box's edge is inside the
    sidebar and nothing between the two clips it; the heading's ring is
    inside its row."""
    for width in (320, 1366):
        with opened(browser, width=width, reduced_motion="reduce") as page:
            if width in NARROW:
                # By key: after a press, focus moved by script draws no ring.
                page.locator("[data-nav-toggle]").press("Enter")
            for entry in ("#settings", "#reports", "#people", "#families"):
                page.locator(entry).focus()
                ring = page.evaluate("""() => {
                    const el = document.activeElement;
                    const s = getComputedStyle(el);
                    const reach = parseFloat(s.outlineOffset)
                        + parseFloat(s.outlineWidth);
                    const at = el.getBoundingClientRect();
                    const bar = document.getElementById('sidebar');
                    const edge = bar.getBoundingClientRect().left + bar.clientLeft;
                    const clips = [];
                    for (let n = el.parentElement; n !== bar; n = n.parentElement) {
                        const c = getComputedStyle(n);
                        if (c.overflow !== 'visible' || c.clipPath !== 'none'
                            || c.contain !== 'none') clips.push(n.className);
                    }
                    return {id: el.id, style: s.outlineStyle, reach, clips,
                        start: at.left - edge,
                        end: edge + bar.clientWidth - at.right};
                }""")
                assert ring["id"] == entry[1:] and ring["style"] == "solid", ring
                assert ring["clips"] == [], (width, ring)
                assert min(ring["start"], ring["end"]) >= ring["reach"] > 0, ring
            toggle = group_toggle(page, "settings")
            toggle.focus()
            assert (
                toggle.evaluate("(n) => parseFloat(getComputedStyle(n).outlineOffset)")
                == -2
            )


def check_a_collapsed_group_is_a_box_round_its_heading(browser):
    """A collapsed group is still a box, drawn as before, as tall as its
    heading's row; the box after it stays 12 px below."""
    with opened(browser) as page:
        before = {each["id"]: each for each in group_boxes(page)}
        group_toggle(page, "settings").click()
        after = {each["id"]: each for each in group_boxes(page)}
        # 8 + 24 + 4 + 8 px, and the edge.
        assert after["settings"]["height"] == 46, after
        for group in ("settings", "records"):
            same = {k: v for k, v in before[group].items() if k != "height"}
            assert {k: after[group][k] for k in same} == same, group
        assert after["records"]["height"] == before["records"]["height"]


def check_a_box_under_forced_colours_and_right_to_left(browser):
    """In forced colours, which repaint every surface, the box's edge still
    stands out. Right to left, the box and its entries keep their places.
    A long label wraps inside its box."""
    with opened(browser, forced_colors="active") as page:
        assert group_boxes(page)[1]["edge"] == ["1px solid"] * 4
        edge = page.evaluate(f"""() => {{ {COLOURS}
            const group = document.querySelector('[data-nav-group]');
            return ratio(paint(getComputedStyle(group).borderTopColor),
                over(group)); }}""")
        # WebKit answers the media query but repaints nothing.
        assert edge >= 3 or browser.browser_type.name == "webkit", edge
    with opened(browser, width=320, reduced_motion="reduce") as page:
        open_menu(page, 320)
        before = [group_boxes(page), box(page, "#people")]
        page.evaluate("document.querySelector('.nav').dir = 'rtl'")
        assert [group_boxes(page), box(page, "#people")] == before
        page.locator("#people").evaluate(
            "(n) => n.append(' ' + 'and their households '.repeat(6))"
        )
        people, records = box(page, "#people"), box(page, '[data-nav-group="records"]')
        assert people["width"] == before[1]["width"]
        assert people["height"] > before[1]["height"]
        assert records["y"] + records["height"] > people["y"] + people["height"]
        assert page.locator("#sidebar").evaluate(
            "(n) => n.scrollWidth <= n.clientWidth"
        )


# ---- Collapsible groups (UI-R-008) ----------------------------------------


def seed(raw):
    """An init script that stores ``raw`` as the groups' remembered value."""
    return f"localStorage.setItem({NAV_KEY!r}, {raw!r})"


def stored(page):
    """The groups' remembered value, as stored (None when there is none)."""
    return page.evaluate("(key) => localStorage.getItem(key)", NAV_KEY)


def groups(page):
    """{group id: whether its list shows}; each button's aria-expanded, its
    aria-controls and its list's hidden state agree."""
    return page.evaluate("""() => Object.fromEntries(
        [...document.querySelectorAll('[data-nav-group]')].map((group) => {
            const id = group.getAttribute('data-nav-group');
            const button = group.querySelector('[data-nav-group-toggle]');
            const list = document.getElementById(button.getAttribute('aria-controls'));
            if (list.parentElement !== group) throw new Error('aria-controls: ' + id);
            if ((button.getAttribute('aria-expanded') === 'true') === list.hidden) {
                throw new Error('aria-expanded and hidden disagree: ' + id);
            }
            return [id, !list.hidden];
        }))""")


def group_toggle(page, group):
    """The button in a group's heading."""
    return page.locator(f'[data-nav-group="{group}"] [data-nav-group-toggle]')


def text_box(page, group):
    """Where a group heading's text is drawn: [x, y, width, height]."""
    return page.evaluate(
        """(id) => {
        const heading = document.querySelector(
            `[data-nav-group="${id}"] > :first-child`);
        const range = document.createRange();
        range.selectNodeContents(
            document.createTreeWalker(heading, NodeFilter.SHOW_TEXT).nextNode());
        const box = range.getBoundingClientRect();
        return [box.x, box.y, box.width, box.height].map((n) => Math.round(n * 2) / 2);
    }""",
        group,
    )


def box(page, selector):
    """An element's box, rounded to half a pixel (engines differ below)."""
    found = page.locator(selector).bounding_box()
    return {k: round(v * 2) / 2 for k, v in found.items()}


def check_groups_collapse_and_are_remembered(browser):
    """Each group heading stays a heading and holds a button named for the
    group, with aria-expanded and aria-controls naming the group's list.
    Every group starts open; a press collapses the group, hides its entries
    and is remembered in this browser across pages; a second press opens it
    and forgets it."""
    with opened(browser) as page:
        assert page.get_by_role("heading", name="Settings").count() == 1
        heading_buttons = page.locator("h2.nav-heading > button[data-nav-group-toggle]")
        assert heading_buttons.count() == 2
        assert groups(page) == {"settings": True, "records": True}
        assert stored(page) is None
        button = page.get_by_role("button", name="Records")
        assert button.get_attribute("aria-expanded") == "true"
        button.click()
        assert groups(page) == {"settings": True, "records": False}
        assert not page.locator("#people").is_visible()
        assert stored(page) == '{"records":true}'
        page.reload()
        assert groups(page) == {"settings": True, "records": False}
        group_toggle(page, "records").click()
        assert groups(page) == {"settings": True, "records": True}
        assert page.locator("#people").is_visible()
        assert stored(page) is None


def check_enter_and_space_toggle(browser):
    """The button is a real button: Enter and Space each toggle the group,
    and focus stays on it."""
    with opened(browser) as page:
        group_toggle(page, "settings").focus()
        page.keyboard.press("Enter")
        assert groups(page)["settings"] is False
        page.keyboard.press("Space")
        assert groups(page)["settings"] is True
        assert page.evaluate(
            "document.activeElement.hasAttribute('data-nav-group-toggle')"
        )


def check_collapsing_shifts_nothing_outside_the_group(browser):
    """UI-R-011: collapsing a group moves nothing above it and leaves its
    button under the pointer; only what follows the group moves up. Adding
    the button moved nothing either: the heading's text sits where it does
    without the script."""
    with opened(browser, blocked=("nav-groups.js",)) as page:
        plain = [text_box(page, group) for group in ("settings", "records")]
    with opened(browser) as page:
        assert [text_box(page, group) for group in ("settings", "records")] == plain
        parts = ("#sidebar", "#home", '[data-nav-group="settings"]')
        before = [box(page, part) for part in parts]
        button = '[data-nav-group="records"] [data-nav-group-toggle]'
        at = box(page, button)
        page.locator(button).click()
        assert box(page, button) == at
        assert [box(page, part) for part in parts] == before
        # Collapsing the group above moves only what follows it.
        settings = '[data-nav-group="settings"] [data-nav-group-toggle]'
        at, below = box(page, settings), box(page, button)
        page.locator(settings).click()
        assert box(page, settings) == at
        assert box(page, "#home") == before[1]
        assert box(page, "#sidebar")["width"] == before[0]["width"]
        assert box(page, button)["y"] < below["y"]


def check_a_menu_scrolled_to_its_end_keeps_the_button_in_place(browser):
    """UI-R-011 where the browser would pull a shorter menu back: in the
    drawer, and in a short window's sidebar, scrolled to the menu's end,
    collapsing the last group leaves its button where it was; opening it
    again takes the added room away."""
    for width, height in ((320, 480), (1366, 480)):
        with opened(browser, width=width, height=height) as page:
            if width in NARROW:
                page.locator("[data-nav-toggle]").click()
                until(
                    page,
                    "document.getElementById('sidebar')"
                    ".getBoundingClientRect().x === 0",
                )
            sidebar = page.locator("#sidebar")
            assert sidebar.evaluate("(s) => s.scrollHeight > s.clientHeight + 60")
            sidebar.evaluate("(s) => { s.scrollTop = s.scrollHeight; }")
            button = '[data-nav-group="records"] [data-nav-group-toggle]'
            at = box(page, button)
            page.locator(button).click()
            assert groups(page)["records"] is False, width
            assert box(page, button) == at, width
            page.locator(button).click()
            assert groups(page)["records"] is True, width
            assert page.locator(".nav").evaluate("(n) => n.style.marginBottom") == ""


def check_a_menu_that_fits_once_collapsed_keeps_the_button_in_place(browser):
    """UI-R-011 at the window heights between: the menu scrolls, and once the
    group is collapsed it would fit, so the shell stretches the navigation
    to fill the sidebar. Scrolled to its end, collapsing either group still
    leaves its button where it was (#3263: it moved by up to the slack)."""
    with opened(browser, width=1366, height=480) as page:
        sidebar = page.locator("#sidebar")
        whole = sidebar.evaluate("(s) => s.scrollHeight")
        for group in ("settings", "records"):
            button = f'[data-nav-group="{group}"] [data-nav-group-toggle]'
            list_height = box(page, f'[data-nav-group="{group}"] > ul')["height"]
            # From a menu a little too tall to one that only just scrolls.
            for over in (list_height - 10, list_height / 2, 10, 2):
                page.set_viewport_size({"width": 1366, "height": int(whole - over)})
                sidebar.evaluate("(s) => { s.scrollTop = s.scrollHeight; }")
                assert sidebar.evaluate("(s) => s.scrollTop") > 0, (group, over)
                at = page.locator(button).bounding_box()["y"]
                page.locator(button).click()
                assert groups(page)[group] is False
                moved = page.locator(button).bounding_box()["y"] - at
                assert abs(moved) <= 0.5, (group, over, moved)
                # No more room than that takes, within the rounding.
                spare = sidebar.evaluate(
                    "(s) => s.scrollHeight - s.clientHeight - s.scrollTop"
                )
                assert spare <= 2, (group, over, spare)
                page.locator(button).click()
                assert (
                    page.locator(".nav").evaluate("(n) => n.style.marginBottom") == ""
                )


def margin_below(page):
    """The room added below the menu (its inline margin), "" when none."""
    return page.locator(".nav").evaluate("(n) => n.style.marginBottom")


def check_room_is_never_negative_when_focus_scrolls_a_heading_into_view(browser):
    """UI-R-011: focus in a group's list, its heading partly scrolled off the
    top, and the heading pressed without taking focus (Safari and Firefox on
    macOS; a scripted click does too). Collapsing moves focus to the button,
    which scrolls the half-hidden heading down into view: that is not the
    menu getting shorter, and no room is needed (#3263: the room went
    negative and drew the foot over the menu)."""
    with opened(browser, width=1366, height=300) as page:
        sidebar = page.locator("#sidebar")
        assert sidebar.evaluate("(s) => s.scrollHeight > s.clientHeight + 60")
        button = '[data-nav-group="settings"] [data-nav-group-toggle]'
        # The heading 12 px above the sidebar's top, focus in its list.
        sidebar.evaluate(
            """(s) => {
            const heading = document.querySelector(
                '[data-nav-group="settings"] > :first-child');
            const top = heading.getBoundingClientRect().top;
            s.scrollTop += top - s.getBoundingClientRect().top + 12;
            document.getElementById('settings').focus({preventScroll: true});
        }"""
        )
        assert page.locator(button).bounding_box()["y"] < sidebar.bounding_box()["y"]
        page.locator(button).dispatch_event("click")
        assert groups(page)["settings"] is False
        assert margin_below(page) == ""


def check_opening_a_group_at_the_menus_end_keeps_the_button_in_place(browser):
    """UI-R-011: with both groups collapsed in a menu scrolled to its end,
    opening one still leaves its button where it was, as the other group
    still needs the room it had; and once every group is open again no room
    is left, also after a resize (#3263)."""
    with opened(browser, width=1366, height=480) as page:
        sidebar = page.locator("#sidebar")
        whole = sidebar.evaluate("(s) => s.scrollHeight")
        records = '[data-nav-group="records"] [data-nav-group-toggle]'
        settings = '[data-nav-group="settings"] [data-nav-group-toggle]'
        # From a menu a little too tall for the window to a just-fitting one.
        for over in (120, 60, 20):
            page.set_viewport_size({"width": 1366, "height": int(whole - over)})
            for first, second in ((records, settings), (settings, records)):
                end = "(s) => { s.scrollTop = s.scrollHeight; }"
                for toggle in (first, second):
                    sidebar.evaluate(end)
                    page.locator(toggle).click()
                assert not any(groups(page).values())
                # Opening the first: its button stays, the second's room too.
                sidebar.evaluate(end)
                at = page.locator(first).bounding_box()["y"]
                page.locator(first).click()
                moved = page.locator(first).bounding_box()["y"] - at
                assert abs(moved) <= 0.5, (over, first, moved)
                # Opening the last takes the room away, also after a resize.
                # From the whole menu's own end: the room each press leaves
                # (a pixel or so) may let the scroll go a little beyond it.
                sidebar.evaluate(
                    "(s, whole) => { s.scrollTop = whole - s.clientHeight; }", whole
                )
                at = page.locator(second).bounding_box()["y"]
                page.locator(second).click()
                moved = page.locator(second).bounding_box()["y"] - at
                assert abs(moved) <= 0.5, (over, second, moved)
                assert all(groups(page).values())
                assert margin_below(page) == "", (over, first)
                for height in (480, 800, int(whole - over)):
                    page.set_viewport_size({"width": 1366, "height": height})
                    assert margin_below(page) == "", (over, height)
                    # No empty scroll beyond the whole menu's own height.
                    assert sidebar.evaluate(
                        "(s, whole) => s.scrollHeight"
                        " <= Math.max(whole, s.clientHeight)",
                        whole,
                    ), (over, height)


def check_loading_the_script_twice_changes_nothing(browser):
    """A second copy of the script leaves each group with its one button."""
    with opened(browser) as page:
        page.add_script_tag(url="/parishkit/nav-groups.js")
        assert page.locator("[data-nav-group-toggle]").count() == 2
        assert (
            page.locator("[data-nav-group-toggle] [data-nav-group-toggle]").count() == 0
        )
        group_toggle(page, "records").click()
        assert groups(page)["records"] is False


def check_stale_and_corrupt_values_are_ignored(browser):
    """A remembered value that is not an object of true flags is ignored
    (every group starts open) and left as it is until the person next
    toggles a group; an id no group has changes nothing and is kept then; a
    group not stored starts open. With storage refused, every group starts
    open and the buttons still work."""
    for raw in (
        "{not json",
        '["records"]',
        '{"records": "yes"}',
        "null",
        "42",
        '"records"',
    ):
        with opened(browser, init=seed(raw)) as page:
            assert groups(page) == {"settings": True, "records": True}, raw
            assert stored(page) == raw
    with opened(browser, init=seed('{"records": true, "gone": true}')) as page:
        assert groups(page) == {"settings": True, "records": False}
        group_toggle(page, "settings").click()
        assert page.evaluate(
            "(key) => JSON.parse(localStorage.getItem(key))", NAV_KEY
        ) == {"records": True, "gone": True, "settings": True}
    refuse = """Object.defineProperty(window, 'localStorage', {
        get() { throw new DOMException('refused', 'SecurityError'); }})"""
    with opened(browser, init=refuse) as page:
        assert groups(page) == {"settings": True, "records": True}
        group_toggle(page, "records").click()
        assert groups(page) == {"settings": True, "records": False}


def check_the_current_pages_group_is_open(browser):
    """The group holding the current entry starts open even when it is
    remembered as collapsed, and the remembered value is not rewritten; the
    other remembered group stays collapsed."""
    raw = '{"settings":true,"records":true}'
    with opened(browser, path="/current", init=seed(raw)) as page:
        assert page.locator('#settings[aria-current="page"]').count() == 1
        assert groups(page) == {"settings": True, "records": False}
        assert page.locator("#settings").is_visible()
        assert stored(page) == raw


def check_collapsing_in_the_drawer(browser):
    """Below 60rem the drawer's groups behave the same, and collapsing the
    group that holds focus moves focus to its button (a press that leaves
    focus where it was, as Safari's does, is a script click here); focus
    elsewhere stays. The drawer stays open throughout."""
    with opened(browser, width=320, height=640) as page:
        page.locator("[data-nav-toggle]").click()
        page.locator("#people").focus()
        group_toggle(page, "records").evaluate("(button) => button.click()")
        assert groups(page)["records"] is False
        assert page.evaluate(
            "document.activeElement === document.querySelector("
            "'[data-nav-group=\"records\"] [data-nav-group-toggle]')"
        )
        assert is_open(page)
        assert inert(page) == ["main", "skip"]
        page.keyboard.press("Enter")
        assert groups(page)["records"] is True
        page.locator("#settings").focus()
        group_toggle(page, "records").evaluate("(button) => button.click()")
        assert focused(page) == "settings"
        assert is_open(page)
        page.keyboard.press("Escape")
        assert not is_open(page)
        assert focused(page) == "toggle"


def check_the_chevron_and_reduced_motion(browser):
    """The chevron turns by a transition, which the reduced-motion
    preference stops (UI-A-007); collapsing animates nothing else."""
    turn = """(button) => getComputedStyle(button, '::after').transitionDuration"""
    with opened(browser, reduced_motion="reduce") as page:
        assert group_toggle(page, "settings").evaluate(turn) == "0s"
    with opened(browser) as page:
        assert group_toggle(page, "settings").evaluate(turn) == "0.15s"
        lists = page.evaluate("""[...document.querySelectorAll('[data-nav-group] > ul')]
            .map((list) => getComputedStyle(list).transitionDuration)""")
        assert set(lists) == {"0s"}, lists


def check_print_shows_every_group(browser):
    """Printing shows every group open, without chevrons."""
    with opened(browser, init=seed('{"records":true}')) as page:
        assert groups(page)["records"] is False
        page.emulate_media(media="print")
        # Loaded as printed: WebKit keeps a stale computed style inside the
        # sidebar, which print hides, when only the media changes.
        page.reload()
        assert groups(page)["records"] is False
        shown = page.evaluate(
            "getComputedStyle(document.querySelector("
            "'[data-nav-group=\"records\"] > ul')).display"
        )
        assert shown == "block", shown
        assert group_toggle(page, "records").evaluate(
            "(button) => getComputedStyle(button, '::after').content"
        ) in ("none", "normal")


def check_without_the_script_every_group_is_open(browser):
    """Without the script there is no button and every group shows: the
    markup collapses nothing, whatever is remembered."""
    with opened(
        browser, blocked=("nav-groups.js",), init=seed('{"records":true}')
    ) as page:
        assert page.locator("[data-nav-group-toggle]").count() == 0
        assert page.locator("[data-nav-group] [hidden]").count() == 0
        assert page.locator("#people").is_visible()
        assert page.get_by_role("heading", name="Records").count() == 1


def check_no_axe_violations(browser, axe_source):
    """UI-A-002: WCAG 2.2 AA at every width in light and dark, and with the
    drawer open where there is one."""
    for width in WIDTHS:
        for scheme in SCHEMES:
            for path in ("/", "/bare"):
                with opened(
                    browser,
                    path=path,
                    width=width,
                    color_scheme=scheme,
                    reduced_motion="reduce",
                ) as page:
                    page.evaluate(axe_source)
                    at = (path, width, scheme)
                    assert page.evaluate(AXE_RUN) == [], at
                    if path == "/" and width in NARROW:
                        page.locator("[data-nav-toggle]").click()
                        assert page.evaluate(AXE_RUN) == [], (*at, "open")
                    if path == "/":
                        # A collapsed group (UI-R-008), in the open drawer
                        # where there is one.
                        group_toggle(page, "records").click()
                        assert page.evaluate(AXE_RUN) == [], (*at, "collapsed")


CHECKS = (
    check_the_wide_layout,
    check_the_closed_drawer_is_out_of_the_way,
    check_opening_moves_focus_in_and_makes_the_page_inert,
    check_escape_closes_and_focus_returns,
    check_an_escape_used_inside_the_drawer_keeps_it_open,
    check_escape_closing_the_drawer_is_used_up,
    check_escape_in_a_dialog_closes_only_the_dialog,
    check_the_button_and_the_scrim_close,
    check_widening_closes_without_moving_focus,
    check_the_skip_link,
    check_scrolled_to_targets_clear_the_top_bar,
    check_reduced_motion,
    check_light_and_dark,
    check_a_long_parish_name,
    check_the_current_entry,
    check_print,
    check_the_bare_shell,
    check_each_group_with_a_heading_has_a_box,
    check_a_box_takes_no_width_from_its_entries,
    check_words_and_states_show_on_a_box,
    check_focus_rings_on_a_box_are_whole,
    check_a_collapsed_group_is_a_box_round_its_heading,
    check_a_box_under_forced_colours_and_right_to_left,
    check_groups_collapse_and_are_remembered,
    check_enter_and_space_toggle,
    check_collapsing_shifts_nothing_outside_the_group,
    check_a_menu_scrolled_to_its_end_keeps_the_button_in_place,
    check_a_menu_that_fits_once_collapsed_keeps_the_button_in_place,
    check_room_is_never_negative_when_focus_scrolls_a_heading_into_view,
    check_opening_a_group_at_the_menus_end_keeps_the_button_in_place,
    check_loading_the_script_twice_changes_nothing,
    check_stale_and_corrupt_values_are_ignored,
    check_the_current_pages_group_is_open,
    check_collapsing_in_the_drawer,
    check_the_chevron_and_reduced_motion,
    check_print_shows_every_group,
    check_without_the_script_every_group_is_open,
)
