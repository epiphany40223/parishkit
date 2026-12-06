"""Static checks for the UI prototypes of both products (#2617).

The prototypes are static pages kept as documentation, so nothing runs them
in CI. These checks hold the rules their specs state
(docs/specs/ui-conventions/spec.md; docs/specs/stewardship/ui/spec.md,
"Prototypes"), using the standard library only:

- every link, script, stylesheet, image and icon reference resolves to a file
  that exists, and that file is the page's own or one of Sync's shared
  reference assets (Stewardship pages reuse them instead of copying them);
  a fragment names an id that exists in its target;
- no inline script, style element, style attribute or event-handler
  attribute, and no ``javascript:`` URL (a strict content security policy
  could then be turned on);
- no external URL, except the SVG namespace (Stewardship: anywhere in its
  pages, styles and scripts; Sync: no external resource is loaded, and its
  anchors to issues and example callbacks are text a person reads);
- each Stewardship page carries the markers its spec describes;
- demo controls live only in static/proto.js and static/proto.css, so the
  pages and components are the design alone.

Sync's own tests (tests/sync/test_prototype_family_script.py, test_static.py)
keep their separate rules (family behaviour lives in the family script);
nothing here replaces them. Each rule has a mutation check below that breaks
a copy of a page and expects the rule to catch it, so a rule that silently
stopped matching would fail.
"""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SYNC = ROOT / "docs" / "specs" / "sync" / "ui" / "prototypes"
STEWARDSHIP = ROOT / "docs" / "specs" / "stewardship" / "ui" / "prototypes"

# The only Sync files a Stewardship page may load: the family layer's
# reference copy and the shared icons and demo logos (no Sync product files).
SHARED_ASSETS = {
    "theme.js",
    "parishkit.css",
    "parishkit.js",
    "icons.svg",
    "demo-logo.svg",
    "demo-logo-wide.svg",
}
SVG_NAMESPACE = "http://www.w3.org/2000/svg"

# Attributes that name another file or address.
REFERENCE_ATTRIBUTES = ("href", "src", "action", "xlink:href", "srcset", "poster")
EXTERNAL = re.compile(r"https?://[^\s\"'<>)]*")

# Demo controls: the prefix and wording the mockup bar uses (static/proto.js).
DEMO_MARKERS = re.compile(r"proto-(?!index\b)|Mockup controls|data-noop")

# What each Stewardship page must load (document order) and say. Scripts and
# stylesheets are the page's own; ``main`` is the skip-link target.
PAGES = {
    "index.html": {
        "title": "Prototypes",
        "scripts": ["theme.js"],
        "demo": False,
    },
    "family-member.html": {
        "title": "Step 3 of 9",
        "scripts": ["parishkit.js", "family-member.js", "proto.js"],
        "demo": True,
    },
    "family-code-refused.html": {
        "title": "Family code not accepted",
        "scripts": ["proto.js"],
        "demo": True,
    },
    "admin-page-help.html": {
        "title": "Ministry requests",
        "scripts": [
            "theme.js",
            "parishkit.js",
            "admin-shell.js",
            "toggletip.js",
            "help-panel.js",
            "ministry-requests.js",
            "proto.js",
        ],
        "demo": True,
    },
    "admin-help-centre.html": {
        "title": "Help",
        "scripts": [
            "theme.js",
            "parishkit.js",
            "admin-shell.js",
            "help-centre.js",
            "proto.js",
        ],
        "demo": True,
    },
    "admin-nav.html": {
        "title": "Navigation sketch",
        "scripts": ["theme.js", "parishkit.js", "admin-shell.js", "proto.js"],
        "demo": True,
    },
}


# The pages that load the demo stylesheet: the family pages (the demo bar),
# and the index (its list). The Admin pages load only proto.js, which just
# toggles the navigation sketch's hub.
PROTO_CSS_PAGES = {"index.html", "family-member.html", "family-code-refused.html"}


class Page(HTMLParser):
    """Collects what the checks need from one page: tags, ids, references."""

    def __init__(self):
        super().__init__()
        self.references = []  # (tag, attribute, value)
        self.ids = set()
        self.problems = []  # inline-content problems
        self.scripts = []  # script src values, in order
        self.has_main = False
        self.title = ""
        self._in_title = False
        self.lang = None
        self.meta = set()

    def handle_starttag(self, tag, attrs):
        """Record references and flag inline script, style and handlers."""
        attrs = {name: value or "" for name, value in attrs}
        if "id" in attrs:
            self.ids.add(attrs["id"])
        if tag == "script":
            if "src" in attrs:
                self.scripts.append(attrs["src"])
            else:
                self.problems.append("inline <script>")
        elif tag == "style":
            self.problems.append("<style> element")
        elif tag == "title":
            self._in_title = True
        elif tag == "html":
            self.lang = attrs.get("lang")
        elif tag == "meta":
            self.meta.update(attrs)
            self.meta.add(attrs.get("name", ""))
        elif tag == "main" and attrs.get("id") == "main":
            self.has_main = True
        for name, value in attrs.items():
            if name == "style":
                self.problems.append("style attribute")
            elif name.startswith("on"):
                self.problems.append(f"event handler {name}")
            elif name in REFERENCE_ATTRIBUTES:
                self.references.append((tag, name, value))
                if value.strip().lower().startswith("javascript:"):
                    self.problems.append("javascript: URL")

    def handle_endtag(self, tag):
        """Stop collecting the title text."""
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        """Collect the title text."""
        if self._in_title:
            self.title += data


def parse(text):
    """The parsed page for ``text``."""
    page = Page()
    page.feed(text)
    return page


def ids_of(path):
    """Every id a file defines (pages and SVG sprites)."""
    return set(re.findall(r'\bid="([^"]+)"', path.read_text()))


def reference_problems(path, page, own, strict):
    """Problems with where ``page``'s references lead.

    ``own`` is the directory a page may load any file from; Sync's shared
    assets are allowed in addition when ``own`` is Stewardship's. ``strict``
    (Stewardship) also rejects external anchors and checks fragments;
    either way an external resource (anything but an anchor) is rejected.
    """
    problems = []
    for tag, attribute, value in page.references:
        value = value.strip()
        if value.startswith(("mailto:", "tel:")):
            continue
        if re.match(r"(?:https?:)?//", value):
            if strict or tag != "a":
                problems.append(f"external {tag} {attribute}={value}")
            continue
        if re.match(r"[a-z][a-z0-9+.-]*:", value, re.I):
            problems.append(f"unexpected scheme in {tag} {attribute}={value}")
            continue
        target_name, _, fragment = value.partition("#")
        target_name = target_name.partition("?")[0]
        if not target_name:
            target = path
        else:
            target = (path.parent / target_name).resolve()
            shared = target.parent == (SYNC / "static") and (
                target.name in SHARED_ASSETS
            )
            if not (target.is_relative_to(own) or (own == STEWARDSHIP and shared)):
                problems.append(f"{value} leaves the page's own files")
                continue
            if not target.is_file():
                problems.append(f"{value} does not exist")
                continue
        # Sync's fragments name JS-driven targets (wizard steps, the drawer);
        # only Stewardship's static pages must carry the id they link to.
        known = ids_of(target) if strict and fragment else {fragment}
        if target.suffix in (".html", ".svg") and fragment not in known:
            problems.append(f"{value}: no id {fragment}")
    return problems


def external_problems(text):
    """External URLs in a file's text, except the SVG namespace."""
    return [url for url in EXTERNAL.findall(text) if url != SVG_NAMESPACE]


def page_problems(path, text, own, strict):
    """Every inline, reference and external-URL problem of one page."""
    page = parse(text)
    problems = list(page.problems)
    problems += reference_problems(path, page, own, strict)
    if strict:
        problems += [f"external URL {url}" for url in external_problems(text)]
    return problems


def marker_problems(name, text):
    """What a Stewardship page lacks of the markers its spec describes."""
    expected = PAGES[name]
    page = parse(text)
    problems = []
    if page.lang != "en":
        problems.append("html lang")
    if "charset" not in page.meta or "viewport" not in page.meta:
        problems.append("meta charset or viewport")
    if expected["title"] not in page.title:
        problems.append(f"title lacks {expected['title']}")
    if not page.has_main:
        problems.append('main id="main"')
    if "<h1" not in text:
        problems.append("heading")
    scripts = [Path(src).name for src in page.scripts]
    if scripts != expected["scripts"]:
        problems.append(f"scripts {scripts}")
    # Demo pages load the demo bar's files, and only they do.
    css = re.findall(r'<link rel="stylesheet" href="([^"]+)"', text)
    if ("static/proto.css" in css) != (name in PROTO_CSS_PAGES):
        problems.append("proto.css")
    if ("static/proto.js" in page.scripts) != expected["demo"]:
        problems.append("proto.js")
    return problems


def demo_problems(path, text):
    """Demo markup in a file that is not proto.js or proto.css."""
    return DEMO_MARKERS.findall(text)


def stewardship_pages():
    """Stewardship's pages."""
    return sorted(STEWARDSHIP.glob("*.html"))


def stewardship_files():
    """Every Stewardship file a person or browser reads as text."""
    kinds = {".html", ".css", ".js", ".svg"}
    return sorted(p for p in STEWARDSHIP.rglob("*") if p.suffix in kinds)


def sync_pages():
    """Sync's pages."""
    return sorted(SYNC.glob("*.html"))


def test_the_page_list_matches_the_files():
    """PAGES names exactly the pages on disk, so a new page gets markers."""
    assert sorted(PAGES) == [p.name for p in stewardship_pages()]


def test_sync_pages_are_found():
    """Sync's pages are on disk, so their checks below never skip as NOTSET.

    An empty parameter list only skips, and Stewardship's host run does not
    fail on skips; a missing or unmounted directory fails here instead.
    """
    assert sync_pages()


@pytest.mark.parametrize("page", stewardship_pages(), ids=lambda p: p.name)
def test_stewardship_page_is_clean(page):
    """Inline content, links and external URLs, per Stewardship page."""
    assert page_problems(page, page.read_text(), STEWARDSHIP, True) == []


@pytest.mark.parametrize("page", sync_pages(), ids=lambda p: p.name)
def test_sync_page_is_clean(page):
    """The same no-inline and link rules hold for Sync's pages."""
    assert page_problems(page, page.read_text(), SYNC, False) == []


@pytest.mark.parametrize("path", stewardship_files(), ids=lambda p: p.name)
def test_stewardship_files_have_no_external_url(path):
    """Styles, scripts and sprites too: only the SVG namespace appears."""
    assert external_problems(path.read_text()) == []


@pytest.mark.parametrize("page", stewardship_pages(), ids=lambda p: p.name)
def test_stewardship_page_has_its_markers(page):
    """Each page carries the markers its spec describes."""
    assert marker_problems(page.name, page.read_text()) == []


@pytest.mark.parametrize(
    "path",
    [
        p
        for p in stewardship_files()
        if p.parent != STEWARDSHIP / "static" or p.stem != "proto"
    ],
    ids=lambda p: p.name,
)
def test_demo_controls_live_only_in_proto_files(path):
    """Only static/proto.js and static/proto.css hold demo controls."""
    assert demo_problems(path, path.read_text()) == []


def test_proto_files_hold_the_demo_controls():
    """The demo bar is where the rules say it is, so the rule has a subject."""
    script = (STEWARDSHIP / "static" / "proto.js").read_text()
    assert "Mockup controls" in script
    assert (STEWARDSHIP / "static" / "proto.css").is_file()


# Mutation checks: break a copy (in memory; the path stays real so relative
# links still resolve) and expect the matching rule to report it.


def mutated(name, old, new, product=STEWARDSHIP):
    """A page's text with one change, and its path."""
    path = product / name
    text = path.read_text()
    assert old in text, old
    return path, text.replace(old, new, 1)


@pytest.mark.parametrize(
    "old,new,expected",
    [
        ("<body", '<body onload="x()"', "event handler onload"),
        ("<body", '<body style="color:red"', "style attribute"),
        ("</head>", "<style>a{}</style></head>", "<style> element"),
        ("</head>", "<script>go()</script></head>", "inline <script>"),
        ('href="static/proto.css"', 'href="javascript:go()"', "javascript: URL"),
        ('href="static/proto.css"', 'href="static/gone.css"', "does not exist"),
        (
            'href="static/proto.css"',
            'href="../../../sync/ui/prototypes/static/sync.css"',
            "leaves the page's own files",
        ),
        (
            'href="static/proto.css"',
            'href="../../../sync/ui/prototypes/shell.html"',
            "leaves the page's own files",
        ),
        ('href="static/proto.css"', 'href="family-member.html#nope"', "no id nope"),
        (
            'href="static/proto.css"',
            'href="https://example.org/x.css"',
            "external",
        ),
        ("</head>", "<!-- https://example.org/a --></head>", "external URL"),
    ],
)
def test_stewardship_rules_catch_each_failure(old, new, expected):
    """Every Stewardship page rule fails on a page broken that way."""
    path, text = mutated("family-member.html", old, new)
    found = page_problems(path, text, STEWARDSHIP, True)
    assert any(expected in problem for problem in found), found


def test_the_svg_namespace_is_the_one_allowed_url():
    """The namespace passes; any other address in an SVG does not."""
    assert external_problems(f'<svg xmlns="{SVG_NAMESPACE}">') == []
    assert external_problems('<svg xmlns="http://www.w3.org/1999/xlink">')


@pytest.mark.parametrize(
    "old,new,expected",
    [
        ("<body", '<body onclick="x()"', "event handler onclick"),
        ("</head>", "<script>go()</script></head>", "inline <script>"),
        ('href="static/sync.css"', 'href="static/gone.css"', "does not exist"),
        ('href="static/sync.css"', 'href="https://example.org/x.css"', "external"),
    ],
)
def test_sync_rules_catch_each_failure(old, new, expected):
    """The no-inline, link and external-resource rules fail on Sync pages."""
    path, text = mutated("shell.html", old, new, SYNC)
    found = page_problems(path, text, SYNC, False)
    assert any(expected in problem for problem in found), found


def test_sync_may_not_reach_into_stewardship():
    """Sync's pages load only their own files."""
    path, text = mutated(
        "shell.html",
        'href="static/sync.css"',
        'href="../../../stewardship/ui/x.css"',
        SYNC,
    )
    assert any("leaves" in p for p in page_problems(path, text, SYNC, False))


@pytest.mark.parametrize(
    "old,new,expected",
    [
        ('lang="en"', 'lang="fr"', "html lang"),
        ("Step 3 of 9", "Step 4 of 9", "title lacks"),
        ('id="main"', 'id="content"', 'main id="main"'),
        ('src="static/proto.js"', 'src="static/components/toggletip.js"', "scripts"),
        ('href="static/proto.css"', 'href="static/family-shell.css"', "proto.css"),
        ('<meta name="viewport"', '<meta name="x"', "meta charset or viewport"),
    ],
)
def test_marker_rules_catch_each_failure(old, new, expected):
    """A page missing a marker, or loading a wrong script, is reported."""
    _, text = mutated("family-member.html", old, new)
    found = marker_problems("family-member.html", text)
    assert any(expected in problem for problem in found), found


def test_demo_rule_catches_demo_markup_in_a_page():
    """Demo controls, a demo class or data-noop in a page are reported."""
    path, text = mutated("family-member.html", "<body", '<body data-noop="1"')
    assert demo_problems(path, text) == ["data-noop"]
    assert demo_problems(path, '<div class="proto-row">') == ["proto-"]
    assert demo_problems(path, "<b>Mockup controls</b>") == ["Mockup controls"]
    assert demo_problems(path, '<ul class="proto-index">') == []
