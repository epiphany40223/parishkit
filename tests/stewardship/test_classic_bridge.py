"""The bridge between the family layer and a classic page (#2615, #2662).

``admin-base.html`` loads ``classic-bridge.css`` first on every classic
Admin page. It loads the family layer, the shared shell and Stewardship's
sheets in cascade layers, takes back inside ``.classic-body`` what the family
sets on plain elements and on the names both sheets use, gives
``ui-v1.css``'s tokens the family's values, and keeps ``ui-v1.css``'s rules
off the shell's own markup. These checks fail when either sheet gains
something the bridge does not cover. The shared shell (``parishkit/shell.css``,
#2627) names no class a classic page uses. That the rendered layout stays as
it was, of the classic body and of the shell, is browser/test_admin_shell.py's.
"""

import re
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path

import pytest
from django.template import engines

import parishkit.ui
from parishkit.stewardship.accounts.actor_names import Actor
from parishkit.stewardship.web import buttons
from parishkit.stewardship.web import design_tokens as tokens

from .test_button_guard import TEMPLATES
from .test_converted_pages import (
    BRIDGED_PARTS,
    CONVERTED,
    CONVERTED_PARTS,
    CONVERTED_SHEETS,
    NEW_BASES,
)
from .test_design_tokens import MARKS_ON, TEXT_ON, contrast
from .test_stewardship_accent import (
    ACCENT,
    COLORS,
    FAMILY,
    FAMILY_SHEET,
    NAMES,
    STATIC,
    class_names,
    read,
)

BRIDGE = read(STATIC / "classic-bridge.css")
CLASSIC = read(STATIC / "ui-v1.css")
RULE = re.compile(r"([^{}]+)\{([^{}]*)\}")
TOKEN = re.compile(r"--([a-z][\w-]*):\s*([^;]+);")

# The names both sheets use, as the plan for the revamp counted them. The
# classic sheet's last .field rules went with the schedule pages (#2772);
# classic templates still draw the class, so the bridge still reverts it.
SHARED_CLASSES = {
    "actions",
    "dialog-body",
    "help",
    "js-required",
    "notice",
    "notice-info",
    "nowrap",
    "num",
    "panel",
    "spinner",
    "visually-hidden",
}
# The family's tabs class is gone from this list: the shared tab component
# that carries it (components/tabs.html) is drawn by converted pages alone
# since Ministries converted (#3072), so no classic body holds a tab.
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


IMPORTS = [
    "@layer",
    "classic-first,",
    "parishkit,",
    "shell,",
    "stewardship,",
    "classic-body;",
    "@import",
    'url("../parishkit/parishkit.css")',
    "layer(parishkit);",
    "@import",
    'url("../parishkit/fallback-light.css")',
    "layer(parishkit);",
    "@import",
    'url("../parishkit/shell.css")',
    "layer(shell);",
    # The collapsible menu groups (UI-R-008), in the family's layer, where
    # their print rule's !important meets the family's [hidden] rule.
    "@import",
    'url("../parishkit/nav-groups.css")',
    "layer(parishkit);",
    # The shared help panel (UI-R-006, #3196), outside the classic body.
    "@import",
    'url("../parishkit/help.css")',
    "layer(parishkit);",
    # The pinned row actions (UI-R-033, #3277), as on a converted page.
    "@import",
    'url("../parishkit/pinned-actions.css")',
    "layer(parishkit);",
    "@import",
    'url("stewardship-accent.css")',
    "layer(stewardship);",
    "@import",
    'url("stewardship-admin.css")',
    "layer(stewardship);",
]
# The sheet after its imports.
AFTER_IMPORTS = BRIDGE.split('url("stewardship-admin.css") layer(stewardship);')[1]


def test_the_family_layer_is_loaded_in_a_layer_below_the_classic_rules():
    """The imports are the sheet's first rules after the layer order, so any
    unlayered ui-v1.css rule outranks every family, shell and Stewardship
    rule; the shell outranks the family, and Stewardship the shell, as the
    links of admin-page.html order them."""
    assert BRIDGE.split("@layer classic-body {")[0].split() == IMPORTS
    assert "@import" not in AFTER_IMPORTS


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
    compound without states. None when it names a class no classic markup
    carries, so it cannot match there.
    """
    if not set(re.findall(r"\.([\w-]+)", selector)) <= SHARED_CLASSES | BUTTONS:
        return None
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
    # A family notice, the irreversible caution among them, keeps the
    # family's softer line there (UI-R-024, #3050; #3100).
    caution = block(f"{BLOCKS[scheme]} .classic-body .notice:has(> .notice-body)")
    assert caution == {"warning-border": COLORS[scheme]["warning-border"]}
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


def test_one_dark_bridged_value_has_one_light_value():
    """chart-v1.js prints in the bridge's light values, turning each dark
    colour a chart drew back into its light one: across the bridge's tokens
    and the chart colours, two that share a dark value must share their light
    value too. (The bridge's link, focus and accent-strong share a dark value
    but not a light one, so this is not automatic.) Only the tokens a chart
    can draw in matter, as in test_design_tokens."""
    light = tokens.COLORS | block(BLOCKS["light"]) | tokens.CHART_COLORS
    dark = tokens.DARK_COLORS | block(BLOCKS["dark"]) | tokens.DARK_CHART_COLORS
    light_of = {}
    for name in (*tokens.CHART_COLORS, *tokens.CHART_PORTAL_TOKENS):
        value = tokens.hex6(light[name])
        assert light_of.setdefault(tokens.hex6(dark[name]), value) == value, name


GREYED_CLASSES = {
    "admin-tip",
    "is-shown",
    "is-tapped",
    "disabled-control",
    "disabled-control-link",
}


def greyed_rules(css):
    """The rules of a greyed control and its tip: ``{selectors: body}``."""
    return {
        " ".join(found.split()): " ".join(body.split())
        for found, body in RULE.findall(css)
        if re.search(r"\.(admin-tip|disabled-control)\b", found)
    }


def test_a_greyed_link_in_the_help_panel_has_the_converted_pages_look():
    """The guard keeps ui-v1.css's greyed control off the help panel, so the
    bridge repeats stewardship-parts.css's rules for it, word for word
    (#3202), in the Stewardship layer, under the classic body's own."""
    layer = BRIDGE.split("@layer stewardship {")[1].split("\n}")[0]
    bridged = greyed_rules(layer)
    assert bridged == greyed_rules(read(STATIC / "stewardship-parts.css"))
    assert len(bridged) == 5
    assert class_names(layer) == GREYED_CLASSES
    # Outside the layer the bridge has no such rule, and in a classic body
    # ui-v1.css sets every property these do, so none shows through.
    assert greyed_rules(BRIDGE.replace(layer, "")) == {}
    classic = greyed_rules(CLASSIC)
    for selectors, body in bridged.items():
        assert properties(body) <= properties(classic[selectors]), selectors


def properties(body):
    """The names of the properties a rule's body sets."""
    return {part.partition(":")[0].strip() for part in body.split(";") if part.strip()}


def test_the_bridge_names_no_class_but_the_shared_ones():
    """It restyles no classic component and, outside its guard, no shell
    part."""
    assert class_names(without_guard(AFTER_IMPORTS)) <= SHARED_CLASSES | BUTTONS | {
        "classic-body",
        "admin-document",
        "chart",
        "chart-summary",
        # Where a classic sheet shows a [hidden] element (below).
        "setup-saved-state",
        "setup-label-switch",
        # The classic gate's panel, shown the same way (#2662).
        "js-required-panel",
        # The family's field, which classic templates still draw, reverted
        # on a classic body (#2772).
        "field",
        # The family's notices classic pages share, drawn as on a converted
        # page (rule 5: UI-R-024's caution, #3100's refusals and failures).
        "notice-body",
        "notice-danger",
        # A help topic's greyed links and their tips (rule 6, #3202).
        *GREYED_CLASSES,
        # A row's actions, which two classic buttons unpin (rule 7, #3277).
        "table-actions",
    }


SHELL = read(Path(parishkit.ui.__file__).parent / "static/parishkit/shell.css")
# A Django template tag or variable inside an attribute's value.
TEMPLATE_TAG = re.compile(r"{%.*?%}|{{.*?}}", re.S)
# The templates that are not classic: the Admin shell and its page-wide
# notices (#2663: the status counts and the banners, outside a classic body,
# drawn in the family's and Stewardship's classes), the Admin bases, the new
# bases and the pages on them. A converted page (such as #2633's Family
# refusals) uses the family layer's own classes, some of which shell.css also
# names (.icon).
NOT_CLASSIC = (
    {
        "admin-base.html",
        "admin-shell.html",
        "admin-notices.html",
        "admin-status.html",
        "admin-banners.html",
        # The shared help panel stands outside the classic body, and the
        # Help control's icon takes the family's size inside one, where no
        # classic rule draws an icon (#3196).
        "help-panel.html",
        "help-control.html",
    }
    | NEW_BASES
    | set(CONVERTED)
)


ADMIN_SHEET = read(STATIC / "stewardship-admin.css")


def test_the_shared_shell_names_no_classic_class():
    """The shared shell (parishkit/shell.css, #2627) and Stewardship's own
    sheet stand round a classic body: no class they style is one ui-v1.css
    styles, and no classic template puts one of their classes on an element,
    so none of their rules reaches a classic page's markup and the page keeps
    its look (the family's own names are the bridge's, above). Converted pages
    are not classic: they share the family layer's classes with the shell."""
    shell = class_names(SHELL) | class_names(ADMIN_SHEET) - SHARED_CLASSES - BUTTONS
    assert {"shell", "sidebar", "topbar", "sidebar-brand", "pk-skip-link"} <= shell
    assert {"find", "nav-todo", "page-foot", "page-notices", "notice-slim"} <= shell
    assert shell & class_names(CLASSIC) == set()
    carried = {
        (str(path.relative_to(TEMPLATES)), name)
        for path in TEMPLATES.rglob("*.html")
        # A converted page (#2756) stands on the family's base, not round a
        # classic body, so it may carry the family's classes, as may the
        # partials only converted pages draw (#2759, #2766). The bridged
        # templates' family notices (#3100) carry .notice-body, which the
        # Stewardship sheet styles only inside .page-notices, outside any
        # classic body; the bridge draws them in one (rule 5).
        if str(path.relative_to(TEMPLATES))
        not in NOT_CLASSIC | CONVERTED_PARTS | BRIDGED_PARTS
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


def test_the_bridge_names_no_shared_shell_class_but_in_its_guard():
    """The bridge restyles no part of the shared shell: it names the shell's
    parts, Stewardship's page-wide notices (#2663) and the shared help panel
    (#3196), only to keep ui-v1.css off them."""
    assert class_names(without_guard(BRIDGE)) & class_names(SHELL) == set()
    named = {"classic-body", "page-notices", "help-panel"}
    assert class_names(guard_text(BRIDGE)) - named <= class_names(SHELL)
    assert "help-panel" in class_names(read(FAMILY_SHEET.parent / "help.css"))
    assert "page-notices" in class_names(ADMIN_SHEET)


def test_a_classic_sheet_that_shows_a_hidden_element_is_bridged():
    """The family hides [hidden] with !important, which a layered rule keeps
    over every classic one, so the bridge's first layer repeats each classic
    rule that shows a hidden element: a new one must be bridged too."""
    found = {}
    # A converted page's sheets never stand round a classic body, so a rule
    # there that shows a hidden element needs no bridging (Edit user's
    # Family pledges lines, stewardship-users.css, #3073).
    skipped = {"classic-bridge.css", "stewardship-admin.css"} | CONVERTED_SHEETS
    for path in sorted(STATIC.glob("*.css")):
        if path.name in skipped:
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
    }
    # Each is shown again inside .classic-body, the way its sheet shows it.
    first = BRIDGE.split("@layer classic-first {")[1].split("\n}")[0]
    bridged = {" ".join(s.split()): b.strip() for s, b in RULE.findall(first)}
    chart = ".chart[data-chart-state=failed] .chart-summary.visually-hidden"
    setup = ":is(.setup-saved-state, .setup-label-switch) > [hidden]"
    assert bridged == {
        f".classic-body {chart}": "position: static !important;",
        f".classic-body {setup}": "display: block !important;",
        "html.js-required .js-required-panel": "display: block !important;",
    }


# ------------------------------------------- 4. ui-v1.css off the shell (#2662)


def top_level(selectors):
    """A selector list split at its top-level commas, each one normalized."""
    parts, depth, start = [], 0, 0
    for at, char in enumerate(selectors):
        depth += {"(": 1, ")": -1}.get(char, 0)
        if char == "," and depth == 0:
            parts.append(selectors[start:at])
            start = at + 1
    return [" ".join(part.split()) for part in [*parts, selectors[start:]]]


def guard_rules(css):
    """The bridge's guard: each rule that reverts every property to the
    layers, as (selector list, body)."""
    return [
        (found, body)
        for found, body in RULE.findall(css)
        if re.search(r"(^|;)\s*all:", body)
    ]


def guard_text(css):
    """The guard's selectors, as text."""
    return " ".join(found for found, _ in guard_rules(css))


def without_guard(css):
    """The sheet with its guard taken out."""
    for found, body in guard_rules(css):
        css = css.replace(f"{found}{{{body}}}", "")
    return css


def guarded(css):
    """What the guard covers: the tags and classes it reverts themselves, and
    the classes whose whole subtree it reverts but for a classic body."""
    (rule,) = guard_rules(css)
    assert rule[1].split() == ["all:", "revert-layer;"]
    selves, subtrees = set(), set()
    for selector in top_level(rule[0]):
        match = re.fullmatch(
            r":is\(([^)]*)\)"
            r"(?::not\(#pk-shell\)|( :not\(#pk-shell, \.classic-body \*\)))",
            selector,
        )
        assert match, selector
        names = {name.strip() for name in match[1].split(",")}
        (subtrees if match[2] else selves).update(names)
    return selves, subtrees


class Tree(HTMLParser):
    """Each element of a page's body as (tag, classes, ancestors' classes)."""

    VOID = {
        "area",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "source",
        "wbr",
    }

    def __init__(self, html):
        super().__init__()
        self.stack, self.found = [], []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        classes = set((dict(attrs).get("class") or "").split())
        above = set().union(*(names for _, names in self.stack))
        self.found.append((tag, classes, above))
        if tag not in self.VOID:
            self.stack.append((tag, classes))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.stack.pop()

    def handle_endtag(self, tag):
        while self.stack:
            if self.stack.pop()[0] == tag:
                break


def unguarded(html, css):
    """The elements of a page's shell the guard misses: outside any classic
    body, in the body (scripts aside), and not reverted to the layers."""
    selves, subtrees = guarded(css)
    missed = []
    for tag, classes, above in Tree(html).found:
        if (
            tag in {"head", "meta", "title", "link", "script"}
            or "classic-body" in classes | above
        ):
            continue
        own = {f".{name}" for name in classes} | {tag}
        if not own & selves and not {f".{name}" for name in classes | above} & subtrees:
            missed.append((tag, sorted(classes)))
    return missed


def classic_page(chrome):
    """A classic page, signed in with ``chrome`` or signed out."""
    page = (
        "{% extends 'stewardship/admin-base.html' %}"
        "{% block content %}<h1>Page</h1>{% endblock %}"
    )
    context = {"admin_chrome": chrome} if chrome else {}
    return engines["django"].from_string(page).render(context)


NOW = datetime(2054, 10, 1, tzinfo=UTC)
# Every page-wide notice on (#2663): the counts, the delivery warning and
# each standing banner, so the guard is checked over all of their markup.
NOTICES = {
    "admin": True,
    "testing": True,
    "testing_recipient": "testing@example.org",
    "debug_in_production": True,
    "restored": True,
    "paused": True,
    "delivery_pause": {
        "inventory": {"held": 3, "submitting": 0, "unknown": 1},
        "reason": "Checking a template",
        "since": NOW,
        "actor": Actor("Example, Pat", "pat@example.org"),
        "url": "/admin/mail/delivery/",
    },
    "family_closed": True,
    "family_portal_url": "/admin/mail/family-portal/",
    "go_live": True,
    "key_changes": [{"label": "Google Workspace", "url": "/admin/system/google/"}],
    "critical_count": 2,
    "critical_events": [
        {"label": "Mail failed", "count": 2, "ended_at": NOW, "tile": "mail"}
    ],
    "critical_shown": "signed",
    "critical_limit": 500,
    "critical_since_day": "2054-09-29",
    "background": {"total": 2, "running": 1},
    "delivery_unknown": {
        "count": 1,
        "other": 2,
        "mode": "production",
        "other_mode": "testing",
    },
}
CHROME = dict.fromkeys(("server_now", "idle_deadline", "absolute_deadline"), NOW) | {
    **NOTICES,
    "home_url": "/admin/",
    "find_family": {"url": "/admin/find-family/"},
    "help_url": "/admin/help/",
    # The page's Help control and the help panel (#3196), outside the body.
    "page_help": "/admin/help/users/",
    "account": {"name": "morgan", "initial": "M", "role": "Administrator"},
    "sections": [
        {
            "key": "one",
            "label": "One",
            "items": [
                {
                    "name": "a",
                    "label": "Here",
                    "url": "/a",
                    "current": "page",
                    "count": 2,
                    "count_words": "To review",
                },
                {"name": "c", "label": "Not yet", "reason": "Load the data first."},
            ],
        }
    ],
}


@pytest.mark.parametrize("chrome", [CHROME, None], ids=["signed-in", "signed-out"])
def test_the_guard_covers_every_element_of_the_shell(chrome):
    """Every element a classic page draws outside its classic body, html and
    body included, is one the guard reverts, so no ui-v1.css rule reaches
    the shell. The page's own content and the classic gate panel are
    classic bodies. Elements only: the guard cannot name a pseudo-element
    (the bridge's comment lists the two ui-v1.css rules that still reach
    the shell that way)."""
    html = classic_page(chrome)
    assert html.count('class="classic-body"') == 1
    if chrome:
        # Every notice kind is drawn, outside the classic body (#2663).
        notices = html.split('class="page-notices"')[1].split('class="classic-body"')[0]
        assert notices.count('class="notice ') == 9
        assert "data-background-indicator" in notices and "Acknowledge" in notices
    assert unguarded(html, BRIDGE) == []


def test_a_shell_element_the_guard_misses_is_named():
    """Mutation check: a part the guard does not name is reported, and so is
    an element added outside every guarded part."""
    html = classic_page(CHROME)
    cut = BRIDGE.replace(".topbar, .sidebar, .page-foot", ".topbar, .page-foot")
    missed = unguarded(html, cut)
    assert ("aside", ["sidebar"]) in missed and ("nav", ["nav"]) in missed
    cut = BRIDGE.replace(".page-foot, .page-notices", ".page-foot")
    missed = unguarded(html, cut)
    assert ("div", ["page-notices"]) in missed and ("ul", []) in missed
    stray = html.replace(
        '<div class="shell', '<aside class="stray"></aside><div class="shell'
    )
    assert unguarded(stray, BRIDGE) == [("aside", ["stray"])]


# Plain-element rules of ui-v1.css (selectors without a class or id) that can
# reach the shell's markup, as #2627 found them: each would beat the layered
# shell where shell.css sets nothing.
CLASSIC_ELEMENT_RULES = {
    "nav ul",
    "nav a",
    "label",
    "fieldset",
    "legend",
    "main",
    "button",
    "h2",
    "p",
    "ul",
    "a",
    "img",
    "body",
    "html",
}


def test_ui_v1_still_styles_the_elements_the_guard_keeps_off_the_shell():
    """The guard is needed: ui-v1.css does style these plain elements (if a
    rule goes, this list shrinks; the guard stays until ui-v1.css goes)."""
    plain = {
        " ".join(selector.split())
        for selectors, _ in RULE.findall(CLASSIC)
        for selector in top_level(selectors)
        if not re.search(r"[.#\[:]", selector)
    }
    assert plain >= CLASSIC_ELEMENT_RULES


# ------------------------- Classic rules that outrank the guard (#2663, item 1)

# The guard's weight is one id and one class (1,1,0). A classic rule
# outranks it on the shell with an id of its own and enough classes, or with
# !important, which no unlayered normal rule beats. Each one here could
# reach the shell and is harmless; a new one fails until it is checked and
# listed, or kept off the shell.
OUTRANKING = {
    # The classic JavaScript gate hides everything but its panel while the
    # page is still marked js-required; admin-gate-v1.js removes the mark
    # before the body is parsed.
    ("ui-v1.css", "html.js-required body > :not(.js-required-panel)"),
    # A hidden element stays hidden, as the family hides it too.
    ("ui-v1.css", "[hidden]"),
    # Reduced motion stops every animation and transition; the shell's
    # drawer does not slide then either (UI-A-007).
    ("ui-v1.css", "*"),
    ("ui-v1.css", "*::before"),
    ("ui-v1.css", "*::after"),
    # A field's box directly holding a date, time or number input; no part
    # of the shell holds one.
    (
        "ui-v1.css",
        ":is(form, fieldset) > div:has(> input:is("
        "[type=date], [type=time], [type=datetime-local], [type=month], "
        "[type=number], [data-time-entry=time])):not(:has(> :is(select, "
        "textarea))):not([hidden])",
    ),
    # Shown again from the bridge's first layer (above).
    ("setup-v1.css", ".setup-saved-state > [hidden]"),
    ("setup-v1.css", ".setup-label-switch > [hidden]"),
}
# Stylesheets drawn in layers by the bridge, or by the shell itself.
LAYERED = {"classic-bridge.css", "stewardship-accent.css", "stewardship-admin.css"}
FUNCTIONAL = re.compile(r":[\w-]+\((?:[^()]|\([^()]*\))*\)")


def compound(selector):
    """A selector's subject, the compound it matches, as (tag, classes, ids):
    states, :is()/:not()/:has() and pseudo-elements left out, so it stands
    for every element the selector could match."""
    plain = selector
    while FUNCTIONAL.search(plain):
        plain = FUNCTIONAL.sub("", plain)
    plain = re.sub(r"\[[^\]]*\]|::?[\w-]+", "", plain)
    last = re.split(r"[\s>+~]+", plain.strip())[-1]
    tag = re.match(r"[a-zA-Z][\w-]*", last)
    return (
        tag[0].lower() if tag else None,
        set(re.findall(r"\.([\w-]+)", last)),
        set(re.findall(r"#([\w-]+)", last)),
    )


def shell_parts(html):
    """Each element of a page outside its classic body, as (tag, classes,
    id), the head's aside."""
    ids = []

    class Parts(Tree):
        """``Tree``, keeping each element's id too."""

        def handle_starttag(self, tag, attrs):
            ids.append(dict(attrs).get("id"))
            super().handle_starttag(tag, attrs)

    tree = Parts(html)
    return [
        (tag, classes, found)
        for (tag, classes, above), found in zip(tree.found, ids, strict=True)
        if tag not in {"head", "meta", "title", "link", "script"}
        and "classic-body" not in classes | above
    ]


def outweighs_the_guard(selector):
    """Whether ``selector`` weighs at least the guard's one id and one class
    (later in the cascade, a classic rule wins a tie). Counted generously:
    an attribute or a state counts as a class, and :is(), :not() and :has()
    as all they hold; :where() weighs nothing."""
    plain = re.sub(r":where\((?:[^()]|\([^()]*\))*\)", "", selector)
    plain = re.sub(r"\[[^\]]*\]", ".attribute", plain)
    plain = re.sub(r"::[\w-]+|:(is|not|has)\(", " ", plain)
    ids = plain.count("#")
    classes = len(re.findall(r"\.[\w-]|:[\w-]", plain))
    return ids > 1 or (ids == 1 and classes > 0)


def outranking(sheets, parts):
    """Each (sheet, selector) of ``sheets`` ({name: css}) that outranks the
    guard and whose subject could match one of ``parts``."""
    found = set()
    for name, css in sheets.items():
        for selectors, body in RULE.findall(css):
            for selector in top_level(selectors):
                if not re.search(
                    r"!\s*important", body, re.I
                ) and not outweighs_the_guard(selector):
                    continue
                tag, classes, own = compound(selector)
                if any(
                    tag in (None, part_tag)
                    and classes <= part_classes
                    and own <= {part_id}
                    for part_tag, part_classes, part_id in parts
                ):
                    found.add((name, selector))
    return found


def classic_sheets():
    """Every classic stylesheet, by name, without its comments: neither a
    layered one nor one only converted pages load (#2756)."""
    return {
        path.name: read(path)
        for path in sorted(STATIC.glob("*.css"))
        if path.name not in LAYERED | CONVERTED_SHEETS
    }


def test_no_classic_rule_outranks_the_guard_on_the_shell():
    """No classic !important or id rule reaches a part of the shell (every
    page-wide notice on) but the harmless ones listed: an unlayered rule
    that outranks the guard would restyle the shell over its layers."""
    parts = shell_parts(classic_page(CHROME))
    assert {"ui-v1.css", "setup-v1.css", "chart-v1.css"} <= set(classic_sheets())
    assert outranking(classic_sheets(), parts) == OUTRANKING


def test_a_rule_that_outranks_the_guard_is_named():
    """Mutation check: an !important or id rule whose subject is a part of
    the shell is reported, through :is() and states; one whose subject no
    part of the shell has is not."""
    parts = shell_parts(classic_page(CHROME))
    assert ("aside", {"sidebar"}, "sidebar") in parts
    assert ("div", {"page-notices"}, None) in parts
    sheet = (
        ".sidebar a:hover { color: red !important; }"
        " #main .nav a { color: red; }"
        " #sidebar:hover { color: red; }"
        " :is(.page-notices) p { margin: 0 !important; }"
        # Below the guard's weight, or a subject no part of the shell has.
        " #vg-tooltip-element h2 { margin: 0; }"
        " :where(#main) .nav a { color: red; }"
        " #table-filters .filter-actions { margin: 0; }"
        " a[href='#top'] { color: red; }"
        " .export-state-ready::before { content: none !important; }"
    )
    assert outranking({"new.css": sheet}, parts) == {
        ("new.css", ".sidebar a:hover"),
        ("new.css", "#main .nav a"),
        ("new.css", "#sidebar:hover"),
        ("new.css", ":is(.page-notices) p"),
    }
    assert outweighs_the_guard("main:has(> #family-actions > .family-nav)")
    assert not outweighs_the_guard("#family-flow > h2")


def test_a_family_notices_icon_keeps_the_familys_offset():
    """ui-v1.css's unlayered .notice > :first-child takes the family's top
    offset off a family notice's icon on a classic page (the irreversible
    caution's, an error page's refusal's); the bridge gives back the
    family's own value (UI-R-024, #3050; #3100). That the icon then sits as
    it does on a converted page is browser/test_irreversible_caution.py's
    and browser/test_refusal_notices.py's."""

    def offset(css, selector):
        """The margin-top of ``css``'s one rule for ``selector``."""
        (value,) = [
            re.search(r"margin-top:\s*([^;]+)", body)[1].strip()
            for found, body in RULE.findall(css)
            if found.split("*/")[-1].strip() == selector
        ]
        return value

    notice = ".classic-body .notice:has(> .notice-body) > svg"
    assert offset(BRIDGE, notice) == offset(FAMILY, ".notice > .icon")
