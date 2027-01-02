"""Sync's shell: sidebar navigation, landmarks, the no-JS panel, the brand.

Sync UI spec, "Sync's layer"; UI-R-001, UI-R-002, UI-A-003, UI-A-005.
"""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

import parishkit.sync.core as core
import parishkit.ui as ui
from parishkit.sync.core import shell, views

# Resolved from the package, so the checks hold from any working directory.
CORE = Path(core.__file__).parent
BASE = CORE / "templates" / "sync" / "base.html"
ICONS = Path(ui.__file__).parent / "static" / "parishkit" / "icons.svg"


class Outline(HTMLParser):
    """Record the sidebar's headings and links in document order."""

    def __init__(self):
        super().__init__()
        self.items = []  # ("heading", text) or ("link", href, current, icon)
        self.capture = None
        self.in_nav = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "nav" and attrs.get("aria-label") == "Main":
            self.in_nav = True
        if not self.in_nav:
            return
        if tag == "h2":
            self.capture = ["heading", ""]
        elif tag == "a":
            self.capture = [
                "link",
                attrs.get("href"),
                attrs.get("aria-current"),
                None,
                "",
            ]
        elif tag == "use" and self.capture and self.capture[0] == "link":
            self.capture[3] = attrs.get("href")

    def handle_data(self, data):
        if self.capture:
            self.capture[-1] += data.strip()

    def handle_endtag(self, tag):
        if tag == "nav":
            self.in_nav = False
        if self.capture and tag in ("h2", "a"):
            self.items.append(tuple(self.capture))
            self.capture = None


def outline(body):
    """The sidebar's headings and links, in order."""
    parser = Outline()
    parser.feed(body)
    return parser.items


def test_navigation_groups_follow_the_spec():
    """Dashboard, Modules, Activity (Runs, Logs, Audit), Administration."""
    assert [group.heading for group in shell.NAV] == [
        None,
        "Modules",
        "Activity",
        "Administration",
    ]
    assert [e.title for e in shell.NAV[2].entries] == ["Runs", "Logs", "Audit"]
    assert [e.title for e in shell.NAV[3].entries] == [
        "Credentials",
        "Settings",
        "About",
    ]
    # UI-R-002: a page lives under one menu entry only.
    names = [name for name, _ in shell.PAGES]
    assert len(names) == len(set(names))
    assert views.PAGES == shell.PAGES


def test_every_navigation_icon_exists_in_the_sprite():
    """Icons come from the one authored sprite, never a glyph or emoji."""
    sprite = ICONS.read_text()
    for group in shell.NAV:
        for entry in group.entries:
            assert f'<symbol id="i-{entry.icon}"' in sprite, entry
    for name in ("menu", "lock", "external", "ok", "warning", "error"):
        assert f'<symbol id="i-{name}"' in sprite, name


@pytest.mark.django_db
def test_the_sidebar_lists_the_groups_with_icons_and_the_current_page(
    signed_in, settings
):
    """UI-R-002: the same groups and entries on every page, the current one
    marked; every link carries its sprite icon (aria-hidden) and its label."""
    settings.SYNC_MODULES = []  # each has an entry of its own
    body = signed_in.get("/logs/").content.decode()
    items = outline(body)
    headings = [text for kind, *rest, text in items if kind == "heading"]
    assert headings == ["Modules", "Activity", "Administration"]
    links = [item for item in items if item[0] == "link"]
    assert [(href, text) for _, href, _, _, text in links] == [
        ("/", "Dashboard"),
        ("/modules/", "Modules"),
        ("/runs/", "Runs"),
        ("/logs/", "Logs"),
        ("/audit/", "Audit"),
        ("/credentials/", "Credentials"),
        ("/settings/administrators/", "Settings"),
        ("/about/", "About"),
    ]
    assert [href for _, href, current, _, _ in links if current == "page"] == ["/logs/"]
    icons = [icon for _, _, _, icon, _ in links]
    assert all(icon.startswith("/static/parishkit/icons.svg#i-") for icon in icons)
    assert icons[0].endswith("#i-dashboard") and icons[-1].endswith("#i-info")
    assert '<svg class="icon" aria-hidden="true">' in body


@pytest.mark.django_db
def test_the_headed_groups_collapse(signed_in):
    """UI-R-008: the navigation opts into the shared collapsible groups as
    product "sync"; each group with a heading has a stable id (its heading,
    slugified) and the unheaded top group none. The heading carries no
    button and no group is hidden in the markup (the script adds both), and
    the script loads without defer right after the navigation, before the
    page below it."""
    body = signed_in.get("/logs/").content.decode()
    assert '<nav class="nav" aria-label="Main" data-nav-collapse="sync">' in body
    ids = re.findall(r'<div class="nav-group"(?: data-nav-group="([^"]*)")?>', body)
    assert ids == ["", "modules", "activity", "administration"]
    nav = body[body.index('<nav class="nav"') : body.index("</nav>")]
    assert "<button" not in nav and re.search(r"\shidden[\s>=]", nav) is None
    after = body[body.index("</nav>") + len("</nav>") :].lstrip()
    assert after.startswith('<script src="/static/parishkit/nav-groups.js"></script>')
    assert body.index("</nav>") < body.index('<main class="main"')


@pytest.mark.django_db
def test_landmarks_skip_link_and_heading(signed_in):
    """A skip link to main, header/nav/main landmarks, and an h1 that is the
    menu label (UI-R-002, UI-A-005). The skip link and the shell carry the
    shared shell's markup contract (UI-R-007, "The shell")."""
    body = signed_in.get("/audit/").content.decode()
    assert "<title>Audit · ParishKit Sync</title>" in body
    skip = '<a class="pk-skip-link" data-skip-link href="#main">Skip to content</a>'
    assert skip in body
    assert '<div class="shell" data-shell>' in body
    assert '<main class="main" id="main" tabindex="-1">' in body
    assert '<header class="topbar">' in body
    assert '<nav class="nav" aria-label="Main" data-nav-collapse="sync">' in body
    assert "<h1>Audit</h1>" in body
    assert body.index('class="pk-skip-link"') < body.index('class="shell')


@pytest.mark.django_db
def test_the_top_bar_has_the_menu_button_for_the_drawer(signed_in):
    """Below 60rem the sidebar is a drawer behind this button (UI-A-003:
    an icon button with an accessible name)."""
    body = signed_in.get("/").content.decode()
    assert 'data-nav-toggle aria-expanded="false" aria-controls="sidebar"' in body
    assert '<span class="visually-hidden">Menu</span>' in body
    assert '<aside class="sidebar" id="sidebar">' in body


@pytest.mark.django_db
def test_the_brand_is_the_product_until_the_parish_name_is_set(signed_in):
    """The brand block: an initials mark and the name, linking home."""
    body = signed_in.get("/").content.decode()
    assert '<a class="sidebar-brand" href="/">' in body
    assert '<span class="brand-mark" aria-hidden="true">PK</span>' in body
    assert '<span class="brand-name">ParishKit Sync</span>' in body


@pytest.mark.django_db
@pytest.mark.parametrize("url", ["/", "/sign-in/"])
def test_pages_wait_for_javascript(signed_in, url):
    """UI-R-001: the no-JS panel, then everything else inside .js-required."""
    body = signed_in.get(url).content.decode()
    assert '<div class="panel no-js-panel">' in body
    assert "<h1>Sync needs JavaScript</h1>" in body
    assert "Turn it on in your browser settings, then reload this page." in body
    assert '<div class="js-required">' in body
    assert body.index("no-js-panel") < body.index("js-required")
    # The marker script is a same-origin file loaded before the stylesheet.
    assert body.index('src="/static/parishkit/theme.js"') < body.index(
        'href="/static/sync/sync.css"'
    )


@pytest.mark.django_db
def test_the_sign_in_page_has_no_sidebar(client):
    """A page without a signed-in administrator is the bare shell."""
    body = client.get("/sign-in/").content.decode()
    assert 'class="shell shell-bare"' in body
    assert "<aside" not in body and 'aria-label="Main"' not in body
    assert "<h1>Sign in to ParishKit Sync</h1>" in body


@pytest.mark.django_db
def test_the_body_carries_what_the_script_needs(signed_in):
    """UI-S-001: no inline script, so the sprite, sign-in, token and state
    addresses and the account's mark are data attributes the helper reads."""
    body = signed_in.get("/").content.decode()
    assert re.search(
        r'<body data-icons="/static/parishkit/icons\.svg" data-sign-in-url="/sign-in/" '
        r'data-csrf-url="/session/csrf-token" data-state-url="/session/state" '
        r'data-account="[0-9a-f]{64}">',
        body,
    )


@pytest.mark.django_db
def test_signed_out_pages_carry_no_session_addresses(client):
    """A page rendered without a session (sign-in, a signed-out not-found)
    has no token or state address, so a copy restored from the cache never
    asks about a session it does not have."""
    for url in ("/sign-in/", "/no-such-page/"):
        body = client.get(url).content.decode()
        assert "data-csrf-url" not in body and "data-state-url" not in body
        assert "data-account" not in body
        assert 'data-sign-in-url="/sign-in/"' in body


def test_the_sidebar_foot_follows_the_navigation():
    """Sync UI spec, "Shell": after the navigation come the appearance switch
    and the account with Sign out (test_appearance pins their markup)."""
    text = BASE.read_text()
    foot = text.index("{% block sidebar_foot %}")
    assert text.index("</nav>") < foot < text.index("</aside>")
    assert foot < text.index("data-appearance") < text.index('class="account"')
    assert "data-theme" in text  # UI-V-002: the server renders the theme.
