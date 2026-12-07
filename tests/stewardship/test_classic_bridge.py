"""The bridge that will stand between the family layer and a classic page (#2615).

``classic-bridge.css`` is loaded nowhere yet (test_converted_pages.py). It
loads the family layer in a cascade layer, takes back inside ``.classic-body``
what the family sets on plain elements and on the names both sheets use, and
gives ``ui-v1.css``'s tokens the family's values. These checks fail when
either sheet gains something the bridge does not cover. The shared shell
(``parishkit/shell.css``, #2627) that will frame a classic page names no
class a classic page uses. That the rendered layout stays as it was is
browser/test_admin_shell.py's.
"""

import re
from pathlib import Path

import pytest

import parishkit.ui
from parishkit.stewardship.web import buttons
from parishkit.stewardship.web import design_tokens as tokens

from .test_button_guard import TEMPLATES
from .test_converted_pages import CONVERTED, NEW_BASES
from .test_design_tokens import MARKS_ON, TEXT_ON, contrast
from .test_stewardship_accent import (
    ACCENT,
    COLORS,
    FAMILY,
    NAMES,
    STATIC,
    class_names,
    read,
)

BRIDGE = read(STATIC / "classic-bridge.css")
CLASSIC = read(STATIC / "ui-v1.css")
RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
TOKEN = re.compile(r"--([a-z][\w-]*):\s*([^;]+);")

# The names both sheets use, as the plan for the revamp counted them.
SHARED_CLASSES = {
    "actions",
    "dialog-body",
    "field",
    "help",
    "js-required",
    "notice",
    "notice-info",
    "nowrap",
    "num",
    "panel",
    "spinner",
    "tabs",
    "visually-hidden",
}
SHARED_TOKENS = {"border", "radius", "warning-border"}
# The classes {% button %} adds to a classic page's buttons.
BUTTONS = {
    name
    for group in (
        buttons.FAMILY_VARIANTS,
        buttons.FAMILY_EXTRAS,
        buttons.FAMILY_SIZES,
    )
    for value in group.values()
    for name in value.split()
}
# Family rules that reach the whole page on purpose, or cannot differ there:
# the page's box and scheme, the family's focus ring and selection colour,
# and the no-JavaScript panel, which a classic page does not draw.
PAGE_WIDE = re.compile(
    r":root(\[data-theme=\"(light|dark)\"\])?|html|body|\*(::before|::after)?"
    r"|::selection|:focus-visible|:focus:not\(:focus-visible\)"
    r"|html\.js \.(no-js-panel|js-required)"
)
# A layered !important cannot be taken back by a later layer. Both sheets hide
# such text with the same position, and a [hidden] element with the same
# display; the bridge's first layer shows again what chart-v1.css and
# setup-v1.css show.
SAME = {(".visually-hidden", "position"), ("[hidden]", "display")}


def test_the_sheets_share_exactly_the_known_names():
    """A new shared class or token name must be bridged before it ships."""
    assert class_names(FAMILY) & class_names(CLASSIC) == SHARED_CLASSES
    family = {name for name, _ in TOKEN.findall(FAMILY)}
    classic = {name for name, _ in TOKEN.findall(CLASSIC)}
    assert family & classic == SHARED_TOKENS
    assert class_names(FAMILY) >= BUTTONS
    assert BUTTONS & class_names(CLASSIC) == set()


def test_the_family_layer_is_loaded_in_a_layer_below_the_classic_rules():
    """The import is the sheet's first rule after the layer order, so any
    unlayered ui-v1.css rule outranks every family rule."""
    assert BRIDGE.split("@layer classic-body {")[0].split() == [
        "@layer",
        "classic-first,",
        "parishkit,",
        "classic-body;",
        "@import",
        'url("../parishkit/parishkit.css")',
        "layer(parishkit);",
    ]
    assert "@import" not in BRIDGE.split("layer(parishkit);", 1)[1]


def resets(css):
    """What the bridge takes back: ``{selector in the body: {property, …}}``."""
    found = {}
    for selector, body in RULE.findall(css):
        match = re.fullmatch(r"\s*\.classic-body :where\((.*)\)\s*", selector, re.S)
        if not match:
            continue
        properties = {
            part.partition(":")[0].strip() for part in body.split(";") if part.strip()
        }
        for part in match[1].split(","):
            found.setdefault(part.strip(), set()).update(properties)
    return found


def subject(selector):
    """The bridged selector that stands for a family ``selector``: its last
    compound without states, or the two a tab needs. None when it names a
    class no classic markup carries, so it cannot match there.
    """
    if not set(re.findall(r"\.([\w-]+)", selector)) <= SHARED_CLASSES | BUTTONS:
        return None
    if selector.startswith(".tabs "):
        # A tab is a link or has the role; a state of it is one of the two.
        return ".tabs a" if selector.startswith(".tabs a") else '.tabs [role="tab"]'
    plain = re.sub(r":[\w-]+(\([^)]*\))?", "", selector)
    parts = re.split(r"[\s>+]+", plain.strip())
    last = parts[-1]
    return ".btn" if last.startswith(".btn") else last


def covered(name, properties):
    """Whether a reset of ``properties`` takes back ``name`` (a shorthand
    covers its longhands)."""
    parts = name.split("-")
    return any("-".join(parts[:n]) in properties for n in range(1, len(parts) + 1))


def leaks(family, bridge):
    """Each family declaration a classic body would still show."""
    taken = resets(bridge)
    found = []
    for selectors, body in RULE.findall(family):
        if "@" in selectors:
            continue
        for selector in (" ".join(s.split()) for s in selectors.split(",")):
            key = None if PAGE_WIDE.fullmatch(selector) else subject(selector)
            if key is None or re.fullmatch(r"to|from|\d+%", selector):
                continue
            properties = taken.get(key, set())
            for part in body.split(";"):
                name = part.partition(":")[0].strip()
                if name and not name.startswith("--") and not covered(name, properties):
                    found.append((selector, name))
    return found


def test_every_family_property_stops_at_the_classic_body():
    """Plain elements, the shared names and the button classes, whole."""
    # Keyframes and media blocks hold rules of their own; they set nothing
    # on a classic element but the page-wide reduced motion.
    family = re.sub(r"@(keyframes|media)[^{]*{(?:[^{}]*{[^{}]*})*[^{}]*}", "", FAMILY)
    assert set(leaks(family, BRIDGE)) == SAME
    # The scan sees what it must: without the bridge, each kind leaks.
    bare = leaks(family, "")
    for expected in (
        ("p", "max-width"),
        ("p:last-child", "margin-bottom"),
        (".panel", "border-radius"),
        (".btn-primary", "background"),
        (".notice + .notice", "margin-top"),
        ("fieldset", "min-width"),
    ):
        assert expected in bare


def test_a_missing_reset_is_caught():
    """Mutation check: dropping a reset names the rules that leak."""
    family = "p { max-width: 70ch; } .nowrap { white-space: nowrap; }"
    assert leaks(family, BRIDGE) == []
    cut = BRIDGE.replace(":where(p)", ":where(q)").replace("where(.nowrap)", "where(q)")
    assert leaks(family, cut) == [("p", "max-width"), (".nowrap", "white-space")]


# Each classic token's family token; warning-border is the classic body's
# own, below. Tokens not listed keep their classic value: no family token
# stands for them.
MAPPED = {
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
KEPT = {"gold", "track", "accent-line", "level-info", "level-critical", "level-audit"}
ROOT = "html.admin-document.admin-document"
BLOCKS = {"light": ROOT, "dark": f'{ROOT}[data-theme="dark"]'}


def block(selector):
    """The tokens one of the bridge's blocks declares."""
    (body,) = [
        body
        for found, body in RULE.findall(BRIDGE)
        if found.split("{")[-1].strip() == selector
    ]
    return dict(TOKEN.findall(body))


@pytest.mark.parametrize("scheme", sorted(BLOCKS))
def test_the_classic_tokens_take_the_familys_values(scheme):
    """Every colour token is mapped or kept, with its family token's value
    (and the seven accent tokens' where the names are the same)."""
    assert set(MAPPED) | KEPT == set(tokens.COLORS)
    declared = block(BLOCKS[scheme])
    other = {name for name in declared if name not in MAPPED}
    assert other == (
        {"radius", "radius-small", "serif", "mono"} if scheme == "light" else set()
    )
    for name, family in MAPPED.items():
        assert declared[name] == COLORS[scheme][family], name
    inside = block(f"{BLOCKS[scheme]} .classic-body")
    assert inside == {"warning-border": COLORS[scheme]["warning"]}
    assert set(NAMES) & set(declared) == {"accent", "accent-soft", "focus", "selection"}
    assert "--accent-text" in ACCENT


def test_the_shape_and_type_tokens_are_the_familys():
    """The family's control radius, and its fonts in place of the serif."""
    declared = block(ROOT)
    family = dict(TOKEN.findall(FAMILY))
    assert declared["radius"] == declared["radius-small"] == family["radius"]
    assert declared["serif"] == "var(--font)"
    assert declared["mono"] == "var(--font-mono)"


@pytest.mark.parametrize("scheme", sorted(BLOCKS))
def test_the_bridged_classic_pairs_meet_the_contrast_minimums(scheme):
    """Every pair test_design_tokens.py checks, with the bridge's values."""
    base = tokens.COLORS if scheme == "light" else tokens.DARK_COLORS
    colors = base | block(BLOCKS[scheme]) | block(f"{BLOCKS[scheme]} .classic-body")
    low = [
        (text, surface)
        for pairs, minimum in ((TEXT_ON, 4.5), (MARKS_ON, 3))
        for text, surfaces in pairs.items()
        for surface in surfaces
        if contrast(text, surface, colors) < minimum
    ]
    assert low == []


def test_a_chart_still_tells_its_colours_apart():
    """chart-v1.js reads these tokens' values, so each is a plain hex colour,
    and the ones a chart draws in stay distinct in each scheme."""
    for scheme, chart in (
        ("light", tokens.CHART_COLORS),
        ("dark", tokens.DARK_CHART_COLORS),
    ):
        declared = block(BLOCKS[scheme])
        base = tokens.COLORS if scheme == "light" else tokens.DARK_COLORS
        drawn = {name: base[name] for name in tokens.CHART_PORTAL_TOKENS}
        drawn |= {name: declared[name] for name in drawn if name in declared}
        assert all(re.fullmatch(r"#[0-9a-f]{6}", value) for value in drawn.values())
        assert len(set(drawn.values())) == len(drawn)
        # Band 7 is the accent in both schemes, as without the bridge.
        shared = set(drawn.values()) & set(chart.values())
        assert shared <= {chart["chart-band-7"]}


def test_the_bridge_names_no_class_but_the_shared_ones():
    """It restyles no classic component and no shell part."""
    assert class_names(
        BRIDGE.split("layer(parishkit);")[1]
    ) <= SHARED_CLASSES | BUTTONS | {
        "classic-body",
        "admin-document",
        "chart",
        "chart-summary",
        # Where a classic sheet shows a [hidden] element (below).
        "setup-saved-state",
        "setup-label-switch",
        "backup-key-clear",
    }


SHELL = read(Path(parishkit.ui.__file__).parent / "static/parishkit/shell.css")
# A Django template tag or variable inside an attribute's value.
TEMPLATE_TAG = re.compile(r"{%.*?%}|{{.*?}}", re.S)
# The templates that are not classic: the Admin shell, the new bases and the
# pages on them. A converted page (such as #2633's Family refusals) uses the
# family layer's own classes, some of which shell.css also names (.icon).
NOT_CLASSIC = {"admin-shell.html"} | NEW_BASES | set(CONVERTED)


def test_the_shared_shell_names_no_classic_class():
    """The shared shell (parishkit/shell.css, #2627) stands round a classic
    body: no class it styles is one ui-v1.css styles, and no classic template
    puts one of its classes on an element, so none of its rules reaches a
    classic page's markup and the page keeps its look. Converted pages are
    not classic: they share the family layer's classes with the shell."""
    shell = class_names(SHELL)
    assert {"shell", "sidebar", "topbar", "sidebar-brand", "pk-skip-link"} <= shell
    assert shell & class_names(CLASSIC) == set()
    carried = {
        (str(path.relative_to(TEMPLATES)), name)
        for path in TEMPLATES.rglob("*.html")
        if str(path.relative_to(TEMPLATES)) not in NOT_CLASSIC
        for value in re.findall(r'class="([^"]*)"', path.read_text(encoding="utf-8"))
        for name in template_classes(value)
        if name in shell
    }
    assert carried == set()


def template_classes(value):
    """The class names a template's class="…" can carry: its template tags
    ({% … %}, {{ … }}) become spaces first, so a name written next to one
    (``{% if x %}page{% endif %}``) is still a name of its own."""
    return TEMPLATE_TAG.sub(" ", value).split()


def test_a_class_next_to_a_template_tag_is_read():
    """Mutation check of template_classes()."""
    assert template_classes("{% if x %}page{% endif %} a{{ y }}shell") == [
        "page",
        "a",
        "shell",
    ]


def test_the_bridge_names_no_shared_shell_class():
    """The bridge restyles no part of the shared shell either."""
    assert class_names(BRIDGE) & class_names(SHELL) == set()


def test_a_classic_sheet_that_shows_a_hidden_element_is_bridged():
    """The family hides [hidden] with !important, which a layered rule keeps
    over every classic one, so the bridge's first layer repeats each classic
    rule that shows a hidden element: a new one must be bridged too."""
    found = {}
    for path in sorted(STATIC.glob("*.css")):
        if path.name in {"classic-bridge.css", "stewardship-admin.css"}:
            continue
        for selectors, body in RULE.findall(read(path)):
            shown = re.search(r"display:\s*([\w-]+)", body)
            if "!important" not in body or not shown or shown[1] == "none":
                continue
            for selector in selectors.split(","):
                # :not([hidden]) matches a shown element, not a hidden one.
                if "[hidden]" in re.sub(r":not\([^)]*\)", "", selector):
                    found[" ".join(selector.split())] = shown[1]
    assert found == {
        ".setup-saved-state > [hidden]": "block",
        ".setup-label-switch > [hidden]": "block",
        ".backup-key-clear[hidden]": "inline-block",
    }
    # Each is shown again inside .classic-body, the way its sheet shows it.
    first = BRIDGE.split("@layer classic-first {")[1].split("\n}")[0]
    bridged = {" ".join(s.split()): b.strip() for s, b in RULE.findall(first)}
    chart = ".chart[data-chart-state=failed] .chart-summary.visually-hidden"
    setup = ":is(.setup-saved-state, .setup-label-switch) > [hidden]"
    assert bridged == {
        f".classic-body {chart}": "position: static !important;",
        f".classic-body {setup}": "display: block !important;",
        ".classic-body .backup-key-clear[hidden]": "display: inline-block !important;",
    }
