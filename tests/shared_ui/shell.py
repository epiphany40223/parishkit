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
AXE_RUN = """async () => (await axe.run(document, {
    runOnly: {type: 'tag',
              values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa']}
})).violations.map(({id, nodes}) => ({id, targets: nodes.map(n => n.target)}))"""


# ---- The page -------------------------------------------------------------


def answer(route):
    """Serve the pages, their stand-in product sheet and the family's files;
    nothing else."""
    path = route.request.url.removeprefix(ORIGIN).partition("?")[0]
    allowed = {
        "/": HERE / "shell.html",
        "/bare": HERE / "shell_bare.html",
        "/shell_page.css": HERE / "shell_page.css",
        **{
            f"/parishkit/{name}": STATIC / "parishkit" / name
            for name in (
                "parishkit.css",
                "shell.css",
                "shell.js",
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
    policy violation."""
    context = browser.new_context(
        viewport={"width": width, "height": height},
        reduced_motion=options.pop("reduced_motion", "no-preference"),
        **options,
    )
    try:
        context.route(f"{ORIGIN}/**", answer)
        page = context.new_page()
        page.set_default_timeout(10_000)
        problems = []
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.add_init_script(PROBE)
        page.goto(f"{ORIGIN}{path}")
        yield page
        assert problems == []
        assert page.evaluate("window.violations") == []
    finally:
        context.close()


def until(page, script, arg=None):
    """Wait for the script to be true, asked from here: wait_for_function
    asks in the page with eval, which the policy refuses (#1155)."""
    for _ in range(200):
        if page.evaluate(script, arg):
            return
        page.wait_for_timeout(50)
    raise AssertionError(f"never true: {script}")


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
        page.locator(".nav-heading").click()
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
            page.locator("#further-link").focus()
            assert page.evaluate(top, "#further-link") >= bar - 1, width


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
)
