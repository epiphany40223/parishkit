"""Every stylesheet meets the browser floor (UI-B-001, #2660).

docs/specs/ui-conventions/spec.md, "Supported browsers", names the oldest
browsers every page must work in. ``FLOOR`` holds the same versions, and
``FEATURES`` lists the CSS features worth watching with the first Safari,
Chrome and Firefox versions that have them (from MDN). A feature at or
below the floor may be used freely; one above it is allowed only with its
fallback: inside an ``@supports`` test for it, with the light values of
``light-dark()`` (each property it sets is set again, for the same
selector, inside ``@supports not (color: light-dark(…))``), with the custom
properties a ``::backdrop`` reads set on ``::backdrop`` itself, or, for a
feature whose absence costs only polish, with none. CSS nesting is caught
by the sheets' brace structure, whatever its selectors look like.

The family layer's ``parishkit.css`` is checked once per product that uses
it, against that product's base template: its light values in
``fallback-light.css`` count only where the template loads that sheet after
it.

Both products' test runs collect this file (``SYNC_SHARED_TESTS`` in
tests/conftest.py), so a Sync-only change is checked too.

Moving the floor is a change to ``FLOOR`` and to the rule together; the
last test checks they agree.
"""

import posixpath
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

import parishkit

PACKAGE = Path(parishkit.__file__).parent
SPEC = Path(__file__).parents[1] / "docs/specs/ui-conventions/spec.md"

# The browser floor (UI-B-001). Edge shares Chrome's version numbers, and
# another Chromium browser counts by its Chromium version.
FLOOR = {"Safari": (16, 4), "Chrome": (111,), "Firefox": (121,)}

# What a feature above the floor needs instead of an @supports guard (which
# always serves): "light values" (a light-dark() colour's fallback: the same
# property set again for the same selector inside LIGHT_FALLBACK, as
# fallback-light.css does for parishkit.css), "set on ::backdrop" (each
# custom property a ::backdrop rule reads is set on ::backdrop or on that
# rule's own selector, since before ::backdrop inherited a backdrop saw no
# :root token), or "harmless" for a feature whose absence costs only
# polish, so the browser's dropping the declaration is the fallback.
LIGHT_VALUES = "light values"
ON_BACKDROP = "set on ::backdrop"
HARMLESS = "harmless"


@dataclass(frozen=True)
class Feature:
    """One CSS feature and the first browser versions that have it.

    ``where`` says what ``pattern`` is searched in: "selector" (a style
    rule's selector), "query" (an @media or @container prelude),
    "declaration" (one ``property: value``), "backdrop" (a declaration in
    a ``::backdrop`` rule) or "nesting" (a block opened inside a style
    rule; ``pattern`` is unused). ``first`` maps each
    engine to its first version as a tuple, or None when it has not
    shipped the feature yet.
    """

    name: str
    where: str
    pattern: str
    first: dict
    fallback: str = ""

    def above(self, floor):
        """Whether some browser at ``floor`` lacks this feature."""
        return any(
            version is None or version > floor[engine]
            for engine, version in self.first.items()
        )


def versions(safari, chrome, firefox):
    """The ``first`` mapping from dotted version strings (None: not shipped)."""
    given = {"Safari": safari, "Chrome": chrome, "Firefox": firefox}
    return {
        engine: None if text is None else tuple(map(int, text.split(".")))
        for engine, text in given.items()
    }


FEATURES = [
    # At the floor: the features #2660 found the sheets already rely on.
    Feature(
        "range syntax in @media",
        "query",
        r"^@media\b.*[<>]",
        versions("16.4", "104", "63"),
    ),
    Feature("@container", "query", r"^@container\b", versions("16.0", "105", "110")),
    Feature(
        "color-mix()", "declaration", r"\bcolor-mix\(", versions("16.2", "111", "113")
    ),
    Feature(":has()", "selector", r":has\(", versions("15.4", "105", "121")),
    Feature(
        "dvh, svh and lvh units",
        "declaration",
        r"\d(?:[dsl]v(?:h|w|min|max|b|i))\b",
        versions("15.4", "108", "101"),
    ),
    Feature("lh unit", "declaration", r"\dlh\b", versions("16.4", "109", "120")),
    # The shell keeps scrolled-to targets below its sticky top bar (#2708).
    Feature(
        "scroll-padding",
        "declaration",
        r"^scroll-padding(?:-[a-z-]+)?\s*:",
        versions("14.1", "69", "68"),
    ),
    # Above the floor.
    Feature(
        "light-dark()",
        "declaration",
        r"\blight-dark\(",
        versions("17.5", "123", "120"),
        LIGHT_VALUES,
    ),
    Feature("CSS nesting", "nesting", "", versions("16.5", "112", "117")),
    # A ::backdrop inherits from its dialog only from these versions; before
    # them var() there finds no :root token. A product sheet reading a token
    # the family layer sets on ::backdrop would need that sheet's settings
    # passed in, as the family sheet gets fallback-light.css's.
    Feature(
        "custom properties in ::backdrop",
        "backdrop",
        r"\bvar\(",
        versions("17.4", "122", "120"),
        ON_BACKDROP,
    ),
    Feature(
        "::details-content",
        "selector",
        r"::details-content\b",
        versions("18.4", "131", "143"),
    ),
    Feature(
        "text-wrap: balance",
        "declaration",
        r"^text-wrap(?:-style)?\s*:\s*balance\b",
        versions("17.5", "114", "121"),
        HARMLESS,
    ),
    Feature(
        "text-wrap: pretty",
        "declaration",
        r"^text-wrap(?:-style)?\s*:\s*pretty\b",
        versions("26.0", "117", None),
        HARMLESS,
    ),
    Feature(
        "scrollbar-gutter",
        "declaration",
        r"^scrollbar-gutter\s*:",
        versions("18.2", "94", "97"),
        HARMLESS,
    ),
    Feature(
        "field-sizing",
        "declaration",
        r"^field-sizing\s*:",
        versions("26.2", "123", None),
        HARMLESS,
    ),
]

# The family layer, and the sheet with its light-dark() colours' light values.
FAMILY_SHEET = "ui/static/parishkit/parishkit.css"
FAMILY_FALLBACK = "ui/static/parishkit/fallback-light.css"
# Each product that uses the family layer, with the base template all its
# pages extend. The family sheet is checked once per product, labelled
# "sheet@product", with FAMILY_FALLBACK's light values only if that template
# loads it after the family sheet (UI-B-001). Stewardship's entry is the
# base of its classic Admin pages, which load the family sheet and its light
# values through classic-bridge.css (#2662); the base of its converted pages,
# admin-page.html (#2615), links the same two sheets in the same order.
# test_every_product_on_the_family_layer_is_checked keeps this list complete.
FAMILY_PRODUCTS = {
    "stewardship": "stewardship/accounts/templates/stewardship/admin-base.html",
    "sync": "sync/core/templates/sync/base.html",
}
# Known departures, each with the issue that settles it: (label, feature).
KNOWN_GAPS = {}

# A comment or a string, whichever starts first, so a string holding "/*"
# cannot start a comment that swallows the rules after it.
CSS_COMMENT_OR_STRING = re.compile(
    r"/\*.*?\*/|\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'", re.S
)
# The one prelude whose block holds light values (whitespace collapsed).
LIGHT_FALLBACK = re.compile(r"@supports not \( ?color ?: ?light-dark\([^()]*\) ?\)")
# A template's <link rel="stylesheet"> to a static file, and a sheet's
# @import, giving the address.
# A <link> tag, then its rel and href read separately, so the attributes
# may come in either order.
LINK_TAG = re.compile(r"<link\b[^>]*>")
STYLESHEET_REL = re.compile(r"""\brel=["']stylesheet["']""")
STATIC_HREF = re.compile(r"""\bhref=["']\{%\s*static\s+["']([^"']+)["']""")


def stylesheet_links(template):
    """The static names of ``template``'s stylesheet links, in page order."""
    return [
        href.group(1)
        for tag in LINK_TAG.findall(template)
        if STYLESHEET_REL.search(tag) and (href := STATIC_HREF.search(tag))
    ]


CSS_IMPORT = re.compile(r"""@import\s+(?:url\(\s*)?["']?([^"')\s;]+)""")


def plain(css):
    """``css`` without comments, and with every string emptied, so neither a
    comment's words nor a string's contents (a URL's ``&``, a grid area's
    names, a ``/*``) look like a feature."""
    return CSS_COMMENT_OR_STRING.sub(
        lambda match: "" if match[0].startswith("/*") else '""', css
    )


def blocks(css):
    """Yield ``(kind, enclosing, text)`` for each block and declaration.

    ``kind`` is "block" for a prelude (its text is the at-rule or selector
    before ``{``) or "declaration" for one ``property: value``.
    ``enclosing`` is the tuple of preludes around it, outermost first.
    Whitespace is collapsed; ``css`` must already be :func:`plain`.
    """
    stack, text = [], ""
    for token in re.findall(r'""|[{};]|[^{};"]+', css):
        if token == "{":
            prelude = " ".join(text.split())
            yield "block", tuple(stack), prelude
            stack.append(prelude)
            text = ""
        elif token in ";}":
            if text.strip():
                yield "declaration", tuple(stack), " ".join(text.split())
            text = ""
            if token == "}" and stack:
                stack.pop()
        else:
            text += token


def in_style_rule(enclosing):
    """Whether the innermost block around something is a style rule."""
    return bool(enclosing) and not enclosing[-1].startswith("@")


def selector_list(prelude):
    """A style rule's selectors, split at commas outside parentheses."""
    return [part.strip() for part in re.split(r",(?![^()]*\))", prelude)]


def settings(css):
    """``(selector, property, light)`` for each declaration in a style rule,
    once per selector in its list. ``light``: it stands inside a
    ``LIGHT_FALLBACK`` block, so it is a light value."""
    found = set()
    for kind, enclosing, text in blocks(plain(css)):
        if kind == "declaration" and in_style_rule(enclosing):
            light = any(LIGHT_FALLBACK.fullmatch(prelude) for prelude in enclosing)
            name = text.partition(":")[0].strip()
            found |= {
                (selector, name, light) for selector in selector_list(enclosing[-1])
            }
    return found


def uses(feature, kind, enclosing, text):
    """Whether this block or declaration uses ``feature``."""
    if feature.where == "nesting":
        return kind == "block" and in_style_rule(enclosing)
    if feature.where in ("declaration", "backdrop"):
        if kind != "declaration":
            return False
        if feature.where == "backdrop" and not (
            in_style_rule(enclosing) and re.search(r"::backdrop\b", enclosing[-1])
        ):
            return False
        return re.search(feature.pattern, text, re.I)
    if kind != "block":
        return False
    if feature.where == "query":
        return text.startswith(("@media", "@container")) and re.search(
            feature.pattern, text, re.I
        )
    # A selector; an @supports selector(...) test is not a use.
    return not text.startswith("@") and re.search(feature.pattern, text, re.I)


def supports_tests(prelude):
    """The tests of an ``@supports`` prelude that guards all it holds, as
    ``(kind, inner)``: one test, or tests joined by ``and``, each
    ``selector(inner)`` ("selector") or ``(property: value)``
    ("declaration"). None for any other form, such as ``not``, ``or`` or a
    parenthesised ``(not selector(…))``, none of which is a guard."""
    rest, tests = prelude.removeprefix("@supports").strip(), []
    while True:
        if rest.startswith("selector("):
            kind = "selector"
        elif rest.startswith("("):
            kind = "declaration"
        else:
            return None
        start, depth = rest.index("("), 0
        # Find the parenthesis that closes this test.
        for end in range(start, len(rest)):
            depth += {"(": 1, ")": -1}.get(rest[end], 0)
            if depth == 0:
                break
        else:
            return None
        inner = rest[start + 1 : end].strip()
        if kind == "declaration" and not re.match(r"-*[a-z][\w-]* ?:", inner, re.I):
            return None
        tests.append((kind, inner))
        rest = rest[end + 1 :].strip()
        if not rest:
            return tests
        if not rest.startswith("and "):
            return None
        rest = rest.removeprefix("and ").strip()


def guarded(feature, enclosing):
    """Whether an enclosing ``@supports`` guard tests for ``feature``."""
    if feature.where not in ("selector", "declaration"):
        return False
    return any(
        kind == feature.where and re.search(feature.pattern, inner, re.I)
        for prelude in enclosing
        if prelude.startswith("@supports ")
        for kind, inner in supports_tests(prelude) or ()
    )


def covered(feature, enclosing, text, known):
    """Whether declaration ``text`` has the fallback ``feature`` names among
    ``known`` (from :func:`settings`): the same property's light value for
    each of its selectors, or each custom property it reads set on
    ``::backdrop`` or its own selector."""
    if not in_style_rule(enclosing):
        return False
    selectors = selector_list(enclosing[-1])
    if feature.fallback == LIGHT_VALUES:
        name = text.partition(":")[0].strip()
        return all((selector, name, True) in known for selector in selectors)
    if feature.fallback == ON_BACKDROP:
        return all(
            any(
                (selector, name, light) in known
                for selector in ("::backdrop", *selectors)
                for light in (False, True)
            )
            # A var() with its own fallback value needs no declaration.
            for name in re.findall(r"var\(\s*(--[\w-]+)\s*\)", text)
        )
    return False


def violations(css, floor=FLOOR, elsewhere=frozenset()):
    """``(feature name, where)`` for each use above ``floor`` without its
    fallback. ``elsewhere``: :func:`settings` of a sheet loaded after this
    one, whose light values count too."""
    css = plain(css)
    known = settings(css) | elsewhere
    found = []
    for kind, enclosing, text in blocks(css):
        for feature in FEATURES:
            if not feature.above(floor) or not uses(feature, kind, enclosing, text):
                continue
            if feature.fallback == HARMLESS or guarded(feature, enclosing):
                continue
            if covered(feature, enclosing, text, known):
                continue
            found.append((feature.name, " { ".join((*enclosing, text))[:160]))
    return found


def sheets():
    """Each stylesheet the package ships, by its path inside the package."""
    return {
        path.relative_to(PACKAGE).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(PACKAGE.rglob("*.css"))
    }


def static_name(path):
    """A packaged file's address under STATIC_URL: what follows ``static/``."""
    return path.partition("/static/")[2]


def loaded_sheets(template, all_sheets):
    """The static addresses of the sheets a template's links load, in
    cascade order: each linked sheet after the sheets it @imports."""
    by_address = {static_name(path): css for path, css in all_sheets.items()}

    def expand(address, seen):
        """``address`` after its imports, depth first, skipping a cycle."""
        css = re.sub(r"/\*.*?\*/", "", by_address.get(address, ""), flags=re.S)
        imported = [
            posixpath.normpath(posixpath.join(posixpath.dirname(address), url))
            for url in CSS_IMPORT.findall(css)
        ]
        return [
            name
            for each in imported
            if each not in seen
            for name in expand(each, seen | {address})
        ] + [address]

    return [name for link in stylesheet_links(template) for name in expand(link, set())]


def loads_light_values(order):
    """Whether ``order`` (from :func:`loaded_sheets`) loads FAMILY_FALLBACK
    after the last FAMILY_SHEET."""
    family = [i for i, name in enumerate(order) if name == static_name(FAMILY_SHEET)]
    return bool(family) and static_name(FAMILY_FALLBACK) in order[family[-1] + 1 :]


def checks():
    """Yield ``(label, css, elsewhere)`` for each check :func:`violations`
    makes: each sheet once, labelled by its path, except the family sheet,
    checked once per product present (``FAMILY_PRODUCTS``)."""
    all_sheets = sheets()
    fallback = frozenset(settings(all_sheets.get(FAMILY_FALLBACK, "")))
    for name, css in all_sheets.items():
        if name != FAMILY_SHEET:
            yield name, css, frozenset()
            continue
        for product, template in FAMILY_PRODUCTS.items():
            path = PACKAGE / template
            if path.is_file():
                order = loaded_sheets(path.read_text(encoding="utf-8"), all_sheets)
                light = fallback if loads_light_values(order) else frozenset()
                yield f"{name}@{product}", css, light


def sheet_violations():
    """Every check's violations, keyed by its label."""
    found = {}
    for label, css, elsewhere in checks():
        result = violations(css, elsewhere=elsewhere)
        if result:
            found[label] = result
    return found


def floor_text(floor):
    """The floor as UI-B-001 words it, for a failure message."""
    return ", ".join(
        f"{engine} {'.'.join(map(str, version))}" for engine, version in floor.items()
    )


def test_every_stylesheet_meets_the_floor():
    """UI-B-001: no stylesheet uses a feature above the floor without its
    fallback, apart from the known gaps, each tracked by an issue."""
    assert "ui/static/parishkit/parishkit.css" in sheets()
    problems = [
        f"{name}: {feature} in `{where}`"
        for name, found in sheet_violations().items()
        for feature, where in found
        if (name, feature) not in KNOWN_GAPS
    ]
    assert problems == [], (
        f"Above the browser floor ({floor_text(FLOOR)}) with no fallback "
        "(UI-B-001; add an @supports test or see FEATURES):\n" + "\n".join(problems)
    )


def test_known_gaps_are_still_gaps():
    """A gap whose issue has been fixed leaves ``KNOWN_GAPS`` with the fix.

    A sheet or product missing from this tree (an image that ships only
    one product) is skipped rather than reported.
    """
    present = {label for label, _, _ in checks()}
    found = sheet_violations()
    stale = [
        (name, feature, issue)
        for (name, feature), issue in KNOWN_GAPS.items()
        if name in present and feature not in {f for f, _ in found.get(name, [])}
    ]
    assert stale == []


@pytest.mark.skipif(
    not SPEC.is_file(), reason="the UI conventions spec is in a checkout only"
)
def test_the_rule_names_the_floor():
    """UI-B-001 names the versions ``FLOOR`` holds, Edge's as Chrome's."""
    text = SPEC.read_text(encoding="utf-8")
    rule = text[text.index("**UI-B-001") : text.index("## Accessibility")]
    words = " ".join(rule.split())
    safari = ".".join(map(str, FLOOR["Safari"]))
    assert f"Safari {safari} (iOS and iPadOS {safari}" in words
    assert f"Chrome {FLOOR['Chrome'][0]} and Edge {FLOOR['Chrome'][0]}" in words
    assert f"Firefox {FLOOR['Firefox'][0]}" in words


# ---- The checker itself -------------------------------------------------


DETAILS = "a::details-content { grid-area: x; }"


@pytest.mark.parametrize(
    "css",
    [
        pytest.param("@media (width < 60rem) { a { b: c; } }", id="range"),
        pytest.param("@container x (width >= 34rem) { a { b: c; } }", id="container"),
        pytest.param("a { b: color-mix(in srgb, red 20%, blue); }", id="color-mix"),
        pytest.param("a:has(> img) { display: block; }", id="has"),
        pytest.param("a { min-height: 100dvh; max-height: 12lh; }", id="units"),
        pytest.param("html { scroll-padding-top: 3rem; }", id="scroll-padding"),
        pytest.param(
            "a { text-wrap: balance; scrollbar-gutter: stable;"
            " field-sizing: content; }",
            id="harmless",
        ),
        pytest.param(
            "a { --x: light-dark(#000, #fff); }"
            " @supports not (color: light-dark(#000, #fff)) { a { --x: #000; } }",
            id="light-values",
        ),
        pytest.param(
            f"@supports selector(::details-content) {{ {DETAILS} }}", id="guard"
        ),
        pytest.param(
            "@supports selector(a) { @media (max-width: 40rem) { a { b: c; } } }",
            id="nested-at-rules",
        ),
        pytest.param(
            '/* a { b { } } light-dark( */ a::after { content: "a { b { light-dark(" }',
            id="comments-and-strings",
        ),
        pytest.param(
            "@keyframes spin { from { rotate: 0; } to { rotate: 1turn; } }",
            id="keyframes",
        ),
        pytest.param(
            ":root, ::backdrop { --x: light-dark(#000, #fff); }"
            " @supports not (color: light-dark(#000, #fff))"
            " { :root, ::backdrop { --x: #000; } }",
            id="light-values-per-selector",
        ),
        pytest.param(
            f"@supports (text-wrap: balance) and selector(::details-content)"
            f" {{ {DETAILS} }}",
            id="guards-joined-by-and",
        ),
        pytest.param(
            ":root, ::backdrop { --s: #000; } .d::backdrop { background: var(--s); }",
            id="backdrop-token",
        ),
        pytest.param(
            ".d::backdrop { --s: #000; background: var(--s); }", id="backdrop-own"
        ),
        pytest.param(
            ".d::backdrop { background: var(--s, currentcolor); }",
            id="backdrop-inline-fallback",
        ),
    ],
)
def test_the_checker_allows(css):
    """Features at the floor, fallbacks, nested at-rules, comments and strings."""
    assert violations(css) == []


@pytest.mark.parametrize(
    "css,feature",
    [
        pytest.param("a { --x: light-dark(#000, #fff); }", "light-dark()", id="light"),
        pytest.param(DETAILS, "::details-content", id="unguarded"),
        pytest.param(
            f"@supports not selector(::details-content) {{ {DETAILS} }}",
            "::details-content",
            id="negative-guard",
        ),
        pytest.param(".a { & .b { b: c; } }", "CSS nesting", id="ampersand"),
        pytest.param(".a { .b { b: c; } }", "CSS nesting", id="relaxed"),
        pytest.param(
            ".a { @media (max-width: 1rem) { b: c; } }", "CSS nesting", id="at"
        ),
        pytest.param(
            f"@supports (not selector(::details-content)) {{ {DETAILS} }}",
            "::details-content",
            id="parenthesised-negative-guard",
        ),
        pytest.param(
            f"@supports (display: grid) or selector(::details-content) {{ {DETAILS} }}",
            "::details-content",
            id="or-guard",
        ),
        pytest.param(
            'a::after { content: "/*"; } a { --x: light-dark(#000, #fff); }'
            ' b::after { content: "*/"; }',
            "light-dark()",
            id="comment-opener-in-a-string",
        ),
        pytest.param(
            "a { --x: light-dark(#000, #fff); }"
            " @supports not (color: light-dark(#000, #fff)) { a { --y: #000; } }",
            "light-dark()",
            id="light-values-for-another-property",
        ),
        pytest.param(
            "a { --x: light-dark(#000, #fff); }"
            " @supports not (color: light-dark(#000, #fff)) { b { --x: #000; } }",
            "light-dark()",
            id="light-values-for-another-selector",
        ),
        pytest.param(
            "a { --x: light-dark(#000, #fff); }"
            " @supports not (color: light-dark(#000, #fff)) or (x: y)"
            " { a { --x: #000; } }",
            "light-dark()",
            id="light-values-under-another-test",
        ),
        pytest.param(
            ":root { --s: #000; } .d::backdrop { background: var(--s); }",
            "custom properties in ::backdrop",
            id="backdrop-reads-root",
        ),
    ],
)
def test_the_checker_flags(css, feature):
    """A feature above the floor without its fallback, and nesting of any form."""
    assert [name for name, _ in violations(css)] == [feature]


def test_the_family_light_values_are_checked_token_by_token():
    """Mutation check on the real sheets: fallback-light.css clears
    parishkit.css's light-dark() tokens only one by one, each for every
    selector it is declared on (the scrim on ``::backdrop`` too)."""
    family, fallback = sheets()[FAMILY_SHEET], sheets()[FAMILY_FALLBACK]
    assert violations(family, elsewhere=settings(fallback)) == []
    dropped = fallback.replace("--text-muted: #4b5563;", "")
    ((feature, where),) = violations(family, elsewhere=settings(dropped))
    assert feature == "light-dark()"
    assert where.startswith(":root { --text-muted:")
    on_root = fallback.replace(":root, ::backdrop { --scrim", ":root { --scrim")
    ((feature, where),) = violations(family, elsewhere=settings(on_root))
    assert where.startswith(":root, ::backdrop { --scrim:")
    # With the scrim on :root alone in both sheets, the dialog's backdrop
    # reads a token it does not inherit below the versions FEATURES names.
    unscoped = family.replace(":root, ::backdrop {", ":root {")
    assert violations(unscoped, elsewhere=settings(on_root)) == [
        (
            "custom properties in ::backdrop",
            ".dialog::backdrop { background: var(--scrim)",
        )
    ]


def test_the_family_fallback_counts_only_after_the_family_sheet():
    """A product's pages get the family's light values only when its base
    template loads fallback-light.css after parishkit.css, which a
    product sheet may bring in by ``@import``."""
    all_sheets = {
        "x/static/x/x.css": '@import url("../parishkit/parishkit.css");',
        FAMILY_SHEET: "",
        FAMILY_FALLBACK: "",
    }

    def link(address):
        """A template's link to the static sheet at ``address``."""
        return f'<link rel="stylesheet" href="{{% static \'{address}\' %}}">'

    product, fallback = link("x/x.css"), link("parishkit/fallback-light.css")
    order = loaded_sheets(product + fallback, all_sheets)
    assert order == [
        "parishkit/parishkit.css",
        "x/x.css",
        "parishkit/fallback-light.css",
    ]
    assert loads_light_values(order)
    assert not loads_light_values(loaded_sheets(fallback + product, all_sheets))
    assert not loads_light_values(loaded_sheets(product, all_sheets))


def test_a_stylesheet_link_is_read_in_either_attribute_order():
    """rel and href may come in either order; other links are not sheets."""
    href = "href=\"{% static 'a/a.css' %}\""
    assert stylesheet_links(f'<link rel="stylesheet" {href}>') == ["a/a.css"]
    assert stylesheet_links(f'<link {href} rel="stylesheet">') == ["a/a.css"]
    assert stylesheet_links(f'<link rel="preload" {href}>') == []


def test_every_product_on_the_family_layer_is_checked():
    """Each product whose templates load parishkit.css is in
    ``FAMILY_PRODUCTS``, and each listed base template loads it, so the
    family sheet is checked against every product's pages."""
    all_sheets = sheets()
    family = static_name(FAMILY_SHEET)
    users = {
        path.relative_to(PACKAGE).parts[0]
        for path in PACKAGE.rglob("*.html")
        if family in loaded_sheets(path.read_text(encoding="utf-8"), all_sheets)
    }
    assert users <= set(FAMILY_PRODUCTS)
    for template in FAMILY_PRODUCTS.values():
        path = PACKAGE / template
        if path.is_file():
            assert family in loaded_sheets(path.read_text(encoding="utf-8"), all_sheets)


def test_moving_the_floor_is_one_line():
    """Below Safari 16.4 range syntax is flagged, and at a floor past
    light-dark() it needs no fallback: the verdicts follow ``FLOOR`` alone."""
    lower = {"Safari": (15, 4), "Chrome": (111,), "Firefox": (121,)}
    assert [
        name for name, _ in violations("@media (width < 60rem) { a { b: c; } }", lower)
    ] == ["range syntax in @media"]
    higher = {"Safari": (17, 5), "Chrome": (123,), "Firefox": (121,)}
    assert violations("a { --x: light-dark(#000, #fff); }", higher) == []
