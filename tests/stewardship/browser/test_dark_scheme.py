"""The Admin portal's light and dark schemes (#1264).

With the browser asking for dark (``prefers-color-scheme``) and no Appearance
choice saved, every Admin page,
including sign-in and a setup step, draws from the dark tokens in
``web/design_tokens.py``: no visible element keeps a light surface or the
light ink, and the page has no colour-contrast violation. The Family portal
follows the device on its own (#2754; ``test_family_dark.py`` and
``test_family_shell.py`` check its pages), never the Admin choice; an email
sample preview stays light (a light card). Every Admin page is on the
family's base (#3076), so it draws in the family's tokens (``ADMIN``: each
classic token's name with the family value that draws it) and the page's
backdrop is the family's, on the root element. The Appearance switch at
the sidebar's foot overrides the device in place, is remembered by the
browser, applies before the body is parsed and reaches other tabs; it
works from the keyboard. The token values and their contrast are
unit-tested in ``tests/stewardship/test_design_tokens.py`` and
``test_stewardship_accent.py``; ui-conventions "Colour scheme" is the rule.
"""

import pytest

from parishkit.stewardship.web.design_tokens import COLORS, DARK_COLORS, hex6

from ..test_stewardship_accent import COLORS as FAMILY_COLORS
from .artwork_components import PAGE as ARTWORK
from .comparison_components import PAGE as COMPARISON
from .keyboard import tab_to_next, tab_to_previous
from .system_health_components import PAGE as SYSTEM_HEALTH
from .test_editor_mode import basic_from_saved, toggle
from .timeline_components import ADMIN as TIMELINE
from .timeline_components import HUB_ACTIONS
from .waits import eventually, visible

pytestmark = pytest.mark.parametrize(
    "browser_engine", ["chromium", "webkit"], indirect=True
)

# Each classic colour token a test reads an Admin page's colours by, with
# the family token that draws it: the classic bridge mapped them so on
# classic pages (#2662) until the last page converted (#3076), and
# chart-v1.js names a chart's colours the same way. The other classic
# tokens (gold, the log levels and the like) keep their own values.
FAMILY_TOKENS = {
    "ink": "text",
    "muted": "text-muted",
    "page": "surface",
    "paper": "surface",
    "paper-soft": "surface-subtle",
    "border": "border",
    "control-border": "border-control",
    "accent": "accent",
    "accent-strong": "accent-hover",
    "accent-soft": "accent-soft",
    "link": "accent-text",
    "focus": "focus",
    "warning-bg": "warning-soft",
    "warning-border": "warning-border",
    "warning-ink": "warning",
    "error-bg": "danger-soft",
    "error-border": "danger",
    "error-ink": "danger-hover",
    "selection": "selection",
    "unavailable": "text-subtle",
    "rule-strong": "border",
    "row-hover": "surface-hover",
    "progress-track": "surface-sunken",
}
ADMIN = COLORS | {
    name: FAMILY_COLORS["light"][family] for name, family in FAMILY_TOKENS.items()
}
DARK_ADMIN = DARK_COLORS | {
    name: FAMILY_COLORS["dark"][family] for name, family in FAMILY_TOKENS.items()
}

# Home, a page full of form controls, sign-in, a setup wizard step, the
# System health dashboard, System logs (a shared table) and the Response
# charts (test_chart_scheme.py checks every chart page's drawing); the
# converted Reports pages, whose shared partials stewardship-reports.css
# draws (#2759, #2760), and a Family's Timeline, on its Timeline tab and on
# a census tab with review actions, and a failed export's page (#2761);
# then an email sample preview (Preview and test email's reviewed sample).
ADMIN_PAGES = (
    "/home",
    "/campaign-settings",
    "/login",
    "/setup-mail",
    SYSTEM_HEALTH,
    "/logs",
    "/charts",
    "/response-dashboard",
    COMPARISON,
    "/financial-report",
    "/family-directory",
    TIMELINE,
    HUB_ACTIONS,
    "/report-export-failed",
)
PREVIEWS = ("/campaign-mail",)

CONTRAST = """async () => (await axe.run(document, {
    runOnly: {type: 'rule', values: ['color-contrast']}
})).violations.map(({id, nodes}) => ({id, targets: nodes.map(n => n.target)}))"""
# Every visible element's own background and text colour, except an
# uploaded image, an image preview's Light and Dark panels (each keeps its
# own scheme, see IMAGE_PREVIEWS) and an email sample preview's light card.
COLOURS = """() => [...document.querySelectorAll('body, body *')]
    .filter((el) => el.checkVisibility()
        && !el.closest('.brand img, .brand-logo, .branding-preview, '
            + '.hosted-file-thumbnail, .theme-panel, .light-card'))
    .map((el) => {
        const style = getComputedStyle(el);
        return [el.tagName + (el.className && typeof el.className === 'string'
            ? '.' + el.className.split(' ').join('.') : ''),
            style.backgroundColor, style.color];
    })"""


def rgb(color):
    """A token's hex value as the rgb() string getComputedStyle reports."""
    digits = hex6(color).lstrip("#")
    red, green, blue = (int(digits[i : i + 2], 16) for i in (0, 2, 4))
    return f"rgb({red}, {green}, {blue})"


def backdrop(path, scheme):
    """The page's own surface in ``scheme``: sign-in, a card with no menu,
    stands on the family's subtle one (#3076)."""
    if path == "/login":
        return FAMILY_COLORS[scheme]["surface-subtle"]
    return {"light": ADMIN, "dark": DARK_ADMIN}[scheme]["page"]


def dark_page(page, origin, path):
    """Open ``path`` with the browser asking for the dark scheme."""
    page.emulate_media(color_scheme="dark")
    page.goto(origin + path)
    visible(page.locator("main"))


@pytest.mark.parametrize("path", ADMIN_PAGES + PREVIEWS)
def test_admin_page_draws_in_the_dark_tokens(page, component_origin, path):
    """The main surfaces take the dark values and no light colour is left."""
    dark_page(page, component_origin, path)
    assert page_colour(page) == rgb(backdrop(path, "dark"))
    body = page.locator("body")
    assert body.evaluate("el => getComputedStyle(el).color") == rgb(DARK_ADMIN["ink"])
    # The sidebar, where the page has one (sign-in has none), is the
    # family's subtle surface.
    for sidebar in page.locator("#sidebar").all():
        assert sidebar.evaluate("el => getComputedStyle(el).backgroundColor") == rgb(
            DARK_ADMIN["paper-soft"]
        )
    assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == (
        "dark"
    )
    light_surfaces = {
        rgb(colors[name])
        for colors in (COLORS, ADMIN)
        for name in ("page", "paper", "paper-soft")
    }
    light_surfaces.add("rgb(255, 255, 255)")
    light_text = {
        rgb(colors[name])
        for colors in (COLORS, ADMIN)
        for name in ("ink", "muted", "link", "accent")
    }
    leftovers = [
        (element, background, color)
        for element, background, color in page.evaluate(COLOURS)
        if background in light_surfaces or color in light_text
    ]
    assert leftovers == []


@pytest.mark.parametrize("path", ADMIN_PAGES + PREVIEWS)
def test_admin_page_in_dark_has_no_contrast_violation(
    page, component_origin, axe_source, path
):
    """axe finds no text below WCAG AA contrast in the dark scheme."""
    dark_page(page, component_origin, path)
    page.evaluate(axe_source)
    assert page.evaluate(CONTRAST) == []


@pytest.mark.parametrize("path", PREVIEWS)
def test_email_sample_preview_stays_a_light_card(page, component_origin, path):
    """An email preview shows the email as sent: the light surface and
    text. Preview and test email is on the converted base (#2773), so its
    sample takes the family's light values."""
    dark_page(page, component_origin, path)
    cards = page.locator(".light-card")
    assert cards.count() > 0
    for card in cards.all():
        visible(card)
        assert card.evaluate("el => getComputedStyle(el).backgroundColor") == rgb(
            FAMILY_COLORS["light"]["surface"]
        )
        assert card.evaluate("el => getComputedStyle(el).color") == rgb(
            FAMILY_COLORS["light"]["text"]
        )


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_focus_ring_on_the_checked_mode_segment_is_paper(
    page, component_origin, scheme
):
    """The ring inside the checked (accent) Basic segment is drawn in --paper,
    which keeps 3:1 on --accent; orange --focus would not (#1264)."""
    page.emulate_media(color_scheme=scheme)
    basic_from_saved(page, component_origin)
    # The component page is not built from admin-base.html; mark it as one,
    # in the scheme admin-gate-v1.js would choose.
    page.evaluate(
        """(scheme) => {
            document.documentElement.classList.add('admin-document');
            document.documentElement.dataset.theme = scheme;
        }""",
        scheme,
    )
    checked = toggle(page, "Basic")
    page.keyboard.press("Tab")  # A keyboard user: focus-visible.
    checked.focus()
    colors = DARK_COLORS if scheme == "dark" else COLORS
    assert checked.evaluate(
        "el => getComputedStyle(el.parentElement).outlineColor"
    ) == rgb(colors["paper"])


def test_admin_page_stays_light_when_the_system_is_light(page, component_origin):
    """The light scheme is unchanged: the light tokens, no dark at all."""
    page.emulate_media(color_scheme="light")
    page.goto(component_origin + "/home")
    assert page_colour(page) == rgb(ADMIN["page"])


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("path", ["/family-login", "/family"])
def test_family_page_follows_the_device(page, component_origin, path, scheme):
    """The Family portal follows the device's scheme, with no switch
    (#2754; the Stewardship UI spec's exception to UI-V-001): its pages, the
    form included, take that scheme's family tokens, native controls too,
    and in dark no visible element keeps a light surface or light text."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + path)
    visible(page.locator("main"))
    assert family_colours(page) == family_colours_of(scheme)
    # Nothing pins a scheme, so the browser's own controls follow it too.
    assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == (
        "light dark"
    )
    if scheme == "dark":
        assert family_leftovers(page) == []


def test_printed_family_page_is_light(page, component_origin):
    """Paper is light: a dark device prints a Family page in the light
    tokens (#2754)."""
    page.emulate_media(color_scheme="dark", media="print")
    page.goto(component_origin + "/family-login")
    visible(page.locator("main"))
    assert family_colours(page)[1] == rgb(FAMILY_COLORS["light"]["text"])


def family_colours(page):
    """The Family page's background and text colour, as drawn."""
    return page.locator("body").evaluate(
        "el => [getComputedStyle(el).backgroundColor, getComputedStyle(el).color]"
    )


def family_colours_of(scheme):
    """The Family page's background and text colour in ``scheme``."""
    colors = FAMILY_COLORS[scheme]
    return [rgb(colors["surface-subtle"]), rgb(colors["text"])]


# The family's light surfaces and text colours, which nothing visible keeps
# in the dark scheme.
FAMILY_LIGHT_SURFACES = {
    rgb(FAMILY_COLORS["light"][name])
    for name in ("surface", "surface-subtle", "surface-sunken", "surface-hover")
    + ("accent-soft",)
}
FAMILY_LIGHT_TEXT = {
    rgb(FAMILY_COLORS["light"][name])
    for name in ("text", "text-muted", "text-subtle", "accent-text")
}


def family_leftovers(page):
    """Visible elements still drawn in a family light surface or text colour."""
    return [
        (element, background, color)
        for element, background, color in page.evaluate(COLOURS)
        if background in FAMILY_LIGHT_SURFACES or color in FAMILY_LIGHT_TEXT
    ]


def printed_light(page):
    """A printed page in the light scheme: its root's colour scheme and its
    backdrop, which an Admin page draws in the family's white."""
    return page.evaluate(
        "getComputedStyle(document.documentElement).colorScheme"
    ) == "light" and page_colour(page) == rgb(ADMIN["page"])


@pytest.mark.parametrize("path", ["/home", "/setup-check-failed"])
def test_printed_admin_page_stays_light(page, component_origin, path):
    """The dark scheme is for screens; a printed Admin page is light: Home
    and a setup wizard step."""
    page.emulate_media(color_scheme="dark", media="print")
    page.goto(component_origin + path)
    visible(page.locator("main"))
    assert printed_light(page)


# Records, when the body element first appears, the scheme admin-gate-v1.js
# set: a page in the saved scheme from the start never flashes the other.
# Also records, as soon as the main content starts (long before the radios
# are checked at DOMContentLoaded), which Appearance segment is drawn as
# selected: the only one with a background.
AT_BODY = """new MutationObserver((records, observer) => {
    if (document.body && !window.__themeAtBody) {
        window.__themeAtBody = document.documentElement.dataset.theme || 'none';
    }
    if (!document.querySelector('main')) return;
    const drawn = [...document.querySelectorAll('.appearance label')]
        .filter((el) => getComputedStyle(el).backgroundColor !== 'rgba(0, 0, 0, 0)');
    window.__choiceAtMain = drawn.map((el) => el.querySelector('input').value)
        .join() || 'none';
    observer.disconnect();
}).observe(document, {childList: true, subtree: true});"""
# A browser that refuses site storage: every Storage call throws.
NO_STORAGE = """for (const name of ['getItem', 'setItem', 'removeItem']) {
    Storage.prototype[name] = () => {
        throw new DOMException('denied', 'SecurityError');
    };
}"""
SAVED = "() => localStorage.getItem('pk-admin-appearance')"


def page_colour(page):
    """The page's backdrop as getComputedStyle reports it: the body's
    background, or the root element's where the body has none (an Admin
    page in the shell, #2662)."""
    return page.evaluate(
        """() => [document.body, document.documentElement]
            .map((el) => getComputedStyle(el).backgroundColor)
            .find((colour) => colour !== 'rgba(0, 0, 0, 0)')"""
    )


NAMES = {"light": "Light", "dark": "Dark", "auto": "Match this device"}


def switch(page):
    """The Appearance radios at the sidebar's foot, a group named by its
    legend."""
    return page.get_by_role("group", name="Appearance")


def checked(page):
    """The value of the checked Appearance radio, or None."""
    return page.evaluate(
        "document.querySelector('input[name=pk-appearance]:checked')?.value ?? null"
    )


def choose(page, value):
    """Click an Appearance icon; the page must not reload or move anything."""
    group = switch(page)
    visible(group)
    page.evaluate("window.__samePage = true")
    before = group.bounding_box()
    main = page.locator("main").bounding_box()
    # The radio itself is invisible (the family's segmented control); its
    # label, which carries its name as a tooltip, takes the click.
    group.get_by_title(NAMES[value], exact=True).click()
    assert page.evaluate("window.__samePage") is True
    assert group.bounding_box() == before
    assert page.locator("main").bounding_box() == main
    assert checked(page) == value


@pytest.mark.parametrize(
    ("device", "chosen", "colors"),
    [("light", "dark", DARK_ADMIN), ("dark", "light", ADMIN)],
)
def test_appearance_choice_overrides_the_device_in_place_and_is_remembered(
    page, component_origin, axe_source, device, chosen, colors
):
    """Dark on a light device, or Light on a dark one, applies at once, stays
    across a reload from the very first paint, and reaches the sign-in page,
    which has no sidebar."""
    page.emulate_media(color_scheme=device)
    page.add_init_script(AT_BODY)
    page.goto(component_origin + "/home")
    assert checked(page) == "auto"
    choose(page, chosen)
    assert page_colour(page) == rgb(colors["page"])
    assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == (
        chosen
    )
    assert page.evaluate(SAVED) == chosen
    page.evaluate(axe_source)
    assert page.evaluate(CONTRAST) == []
    for path in ("/home", "/login"):
        page.goto(component_origin + path)
        visible(page.locator("main"))
        assert page.evaluate("window.__themeAtBody") == chosen
        assert page_colour(page) == rgb(backdrop(path, chosen))
        # Sign-in has the bare shell, with no switch to show the choice.
        if path == "/home":
            assert page.evaluate("window.__choiceAtMain") == chosen
            assert checked(page) == chosen
        else:
            assert checked(page) is None


def test_match_this_device_follows_a_live_device_change(page, component_origin):
    """With nothing saved, the page follows the device as it changes."""
    page.emulate_media(color_scheme="light")
    page.goto(component_origin + "/home")
    choose(page, "dark")
    choose(page, "auto")
    assert page.evaluate(SAVED) is None
    assert page_colour(page) == rgb(ADMIN["page"])
    page.emulate_media(color_scheme="dark")
    eventually(page, "document.documentElement.dataset.theme", "dark")
    assert page_colour(page) == rgb(DARK_ADMIN["page"])
    page.emulate_media(color_scheme="light")
    eventually(page, "document.documentElement.dataset.theme", "light")


def test_another_open_tab_follows_a_change(page, component_origin):
    """A choice made in one Admin tab reaches the others without a reload."""
    page.emulate_media(color_scheme="light")
    page.goto(component_origin + "/home")
    other = page.context.new_page()
    other.emulate_media(color_scheme="light")
    other.goto(component_origin + "/setup-check-failed")
    visible(other.locator("main"))
    choose(page, "dark")
    eventually(other, "document.documentElement.dataset.theme", "dark")
    assert page_colour(other) == rgb(DARK_ADMIN["page"])


def test_saved_dark_leaves_family_pages_and_print_light(page, component_origin):
    """The Family portal shares the browser's storage but never the Admin
    choice: on a light device its pages stay light (#2754: they follow the
    device), and a printed Admin page stays light whatever was chosen."""
    page.emulate_media(color_scheme="light")
    page.goto(component_origin + "/home")
    choose(page, "dark")
    page.goto(component_origin + "/family-login")
    visible(page.locator("main"))
    assert page_colour(page) == rgb(FAMILY_COLORS["light"]["surface-subtle"])
    page.goto(component_origin + "/family")
    visible(page.locator("main"))
    assert page_colour(page) == rgb(FAMILY_COLORS["light"]["surface-subtle"])
    page.emulate_media(color_scheme="light", media="print")
    # A converted page and a classic one (a fixture page on admin-base.html).
    for path in ("/home", "/setup-check-failed"):
        page.goto(component_origin + path)
        visible(page.locator("main"))
        assert page.evaluate("document.documentElement.dataset.theme") == "dark"
        assert printed_light(page), path


def test_refused_storage_keeps_the_choice_for_this_page_only(page, component_origin):
    """Without storage the choice still applies in place, with no script
    error, and the next page follows the device again."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script(NO_STORAGE)
    page.emulate_media(color_scheme="light")
    page.goto(component_origin + "/home")
    choose(page, "dark")
    assert page_colour(page) == rgb(DARK_ADMIN["page"])
    # The OS changing does not undo this page's explicit choice.
    page.emulate_media(color_scheme="dark")
    page.emulate_media(color_scheme="light")
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"
    page.reload()
    visible(page.locator("main"))
    assert page_colour(page) == rgb(ADMIN["page"])
    assert checked(page) == "auto"
    assert errors == []


def test_back_to_a_page_shows_the_latest_choice(page, component_origin):
    """Going back (from the back/forward cache or not) shows the choice made
    on the later page, in the scheme and in the switch."""
    page.emulate_media(color_scheme="light")
    page.goto(component_origin + "/home")
    choose(page, "dark")
    page.goto(component_origin + "/setup-check-failed")
    choose(page, "light")
    page.go_back()
    visible(page.locator("main"))
    eventually(page, "document.documentElement.dataset.theme", "light")
    assert page_colour(page) == rgb(ADMIN["page"])
    assert checked(page) == "light"


def test_appearance_switch_works_from_the_keyboard(page, component_origin):
    """One Tab stop whose focused segment shows the focus ring; the arrow
    keys move the choice in place; each icon's tooltip is its name."""
    page.emulate_media(color_scheme="light")
    page.goto(component_origin + "/home")
    group = switch(page)
    visible(group)
    for value, name in NAMES.items():
        radio = group.get_by_role("radio", name=name)
        assert radio.evaluate("el => el.parentElement.title") == name
        assert radio.evaluate("el => el.value") == value
    # From the checked radio, Tab leaves the group (to Sign out) and
    # Shift+Tab comes back to it: the switch is one stop.
    group.get_by_role("radio", name=NAMES["auto"]).focus()
    tab_to_next(page)
    assert page.evaluate("document.activeElement.name") != "pk-appearance"
    tab_to_previous(page)
    assert page.evaluate("document.activeElement.value") == "auto"
    ring = page.locator(".appearance label:has(input[value=auto])").evaluate(
        "el => [getComputedStyle(el).outlineStyle, getComputedStyle(el).outlineWidth]"
    )
    assert ring == ["solid", "2px"]
    page.keyboard.press("ArrowLeft")
    assert checked(page) == "dark"
    assert page.evaluate("document.activeElement.value") == "dark"
    assert page.evaluate("document.documentElement.dataset.theme") == "dark"
    assert page.evaluate(SAVED) == "dark"


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_appearance_switch_is_accessible_in_both_schemes(
    page, component_origin, axe_source, scheme
):
    """axe finds nothing in the switch, and each segment is a target of at
    least 24px (WCAG 2.5.8; the shared shell's segments are 26px tall)."""
    page.emulate_media(color_scheme=scheme)
    page.goto(component_origin + "/home")
    visible(switch(page))
    for label in page.locator(".appearance label").all():
        box = label.bounding_box()
        assert box["width"] >= 24 and box["height"] >= 24
    page.evaluate(axe_source)
    violations = page.evaluate(
        """async () => (await axe.run({include: [['.appearance']]}))
            .violations.map(({id}) => id)"""
    )
    assert violations == []


# The switch's box, the sidebar's, the menu's and the account's, plus the
# page's horizontal overflow.
GEOMETRY = """() => {
    const box = (el) => el && el.checkVisibility()
        ? el.getBoundingClientRect().toJSON() : null;
    return {
        width: document.documentElement.clientWidth,
        scroll: document.documentElement.scrollWidth,
        sidebar: box(document.querySelector('#sidebar')),
        switch: box(document.querySelector('.appearance')),
        nav: box(document.querySelector('#sidebar .nav')),
        account: box(document.querySelector('#sidebar .account')),
    };
}"""


@pytest.mark.parametrize("width", [320, 390, 1280])
@pytest.mark.parametrize("path", ["/home", "/find-family"])
def test_appearance_switch_sits_at_the_sidebars_foot(
    page, component_origin, path, width
):
    """At phone and laptop widths the switch is in the sidebar (the drawer,
    once opened, on a phone), below the menu and above the account, inside
    the sidebar's width, and the page never scrolls sideways. Sign-in has
    none."""
    page.set_viewport_size({"width": width, "height": 700})
    page.goto(component_origin + path)
    if width < 960:
        page.get_by_role("button", name="Menu").click()
    visible(switch(page))
    shape = page.evaluate(GEOMETRY)
    sidebar, box = shape["sidebar"], shape["switch"]
    assert shape["scroll"] <= shape["width"]
    assert sidebar["left"] <= box["left"] and box["right"] <= sidebar["right"]
    assert shape["nav"]["bottom"] <= box["top"] + 1
    assert box["bottom"] <= shape["account"]["top"] + 1
    page.goto(component_origin + "/login")
    visible(page.locator("main"))
    assert switch(page).count() == 0


# Every Admin page that previews an uploaded image (#1264 slice 4), and the
# schemes of the panels its images are drawn in (#3001): an image Families
# see on a Family page in a Light and a Dark panel, any other (here the
# fixture's one saved logo, the large logo) in one light panel.
IMAGE_PREVIEWS = {
    "/branding-settings": {"light"},
    "/setup-branding-saved": {"light", "dark"},
    ARTWORK: {"light", "dark"},
    "/hosted-files": {"light", "dark"},
}
# Each preview image's panel, background and box.
BACKINGS = """() => [...document.querySelectorAll('.theme-panel img[src]')]
  .map((img) => {
    const box = img.getBoundingClientRect();
    return [img.closest('.theme-panel').dataset.scheme,
        getComputedStyle(img).backgroundColor, box.x, box.y, box.width,
        box.height];
  })"""


@pytest.mark.parametrize("path", sorted(IMAGE_PREVIEWS))
def test_uploaded_images_keep_their_panels_schemes(page, component_origin, path):
    """An uploaded image was drawn for the light Family pages and emails, so
    every Admin preview shows it in both schemes (#3001): in the Dark panel
    on the family's light plate (the dark scheme's text colour, as the
    Family pages' images and the shell's logo have), which keeps a dark logo
    on a transparent background visible, and in the Light panel on none.
    The page's own scheme changes neither, and switching it in place moves
    no image and raises no page error."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.emulate_media(color_scheme="light")
    page.goto(component_origin + path)
    visible(page.locator("main"))
    eventually(page, "() => [...document.images].every((img) => img.complete)")
    light = page.evaluate(BACKINGS)
    plates = {"light": "rgba(0, 0, 0, 0)", "dark": rgb(FAMILY_COLORS["dark"]["text"])}
    assert {panel for panel, *_ in light} == IMAGE_PREVIEWS[path]
    assert all(background == plates[panel] for panel, background, *_ in light)
    # These test pages have no sidebar, so the device turns dark instead of
    # the switch; the page follows it in place all the same.
    page.evaluate("window.__samePage = true")
    page.emulate_media(color_scheme="dark")
    eventually(page, "document.documentElement.dataset.theme", "dark")
    assert page.evaluate("window.__samePage") is True
    assert page.evaluate(BACKINGS) == light
    assert errors == []
