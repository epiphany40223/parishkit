"""The family layer's two optional sheets (#2607), checked as CSS text.

``comfortable.css`` changes sizes and spacing only, and only under its switch
(UI-V-004); ``fallback-light.css`` repeats the light half of every
``light-dark()`` token in ``parishkit.css`` and sets the light scheme, nothing
else. Neither may carry a product's hue. Which of them Sync loads (the
fallback, by its import) is pinned in tests/sync/test_static.py. Also, in
``parishkit.css`` itself, cards read as raised and sunken parts as recessed in
both schemes (#2802, #2812), and a refused field is marked without colour
alone, in forced colours too, and without changing size (#2944).
"""

import re
from pathlib import Path

import pytest

import parishkit.ui as ui

STATIC = Path(ui.__file__).parent / "static" / "parishkit"
FAMILY = (STATIC / "parishkit.css").read_text(encoding="utf-8")
COMFORTABLE = (STATIC / "comfortable.css").read_text(encoding="utf-8")
FALLBACK = (STATIC / "fallback-light.css").read_text(encoding="utf-8")

SWITCH = '[data-density="comfortable"]'
# Where parishkit.css may declare a light-dark() token, and so where
# fallback-light.css gives its light value: :root, and :root with ::backdrop
# for the scrim, which a backdrop does not inherit in every floor browser
# (UI-B-001).
PLACES = (":root", ":root, ::backdrop")
# The tokens only a product layer may set (the product layer contract).
PRODUCT_TOKEN = re.compile(r"--(accent[\w-]*|focus|selection)\b")

# The approved mockup's comfortable section (#2420), as rules() lists it. Two
# recorded differences: ``.segmented button``, which the family styles beside
# the label, is added; a ``.badge`` rule equal to the family's is left out.
APPROVED = [
    (
        [f":root{SWITCH}"],
        [
            ("--text-xs", ".8125rem"),
            ("--text-sm", ".9375rem"),
            ("--text-md", "1rem"),
            ("--text-base", "1.0625rem"),
            ("--text-lg", "1.1875rem"),
            ("--text-xl", "1.375rem"),
            ("--text-2xl", "1.625rem"),
            ("--control-h", "2.75rem"),
            ("--control-h-sm", "2.75rem"),
        ],
    ),
    ([f"{SWITCH} .field"], [("margin-bottom", "var(--s4)")]),
    ([f"{SWITCH} .field:has(> .field-error)"], [("margin-bottom", "var(--s1)")]),
    ([f"{SWITCH} .field-error"], [("min-height", "1.5rem")]),
    (
        [f"{SWITCH} .check"],
        [
            ("min-height", "var(--control-h)"),
            ("align-items", "center"),
            ("gap", "var(--s3)"),
            ("font-size", "var(--text-base)"),
        ],
    ),
    (
        [f"{SWITCH} .check input"],
        [("width", "1.5rem"), ("height", "1.5rem"), ("margin", "0")],
    ),
    ([f"{SWITCH} .check + .check"], [("margin-top", "0")]),
    (
        [f"{SWITCH} .segmented label", f"{SWITCH} .segmented button"],
        [
            ("min-height", "var(--control-h)"),
            ("padding", "0 var(--s4)"),
            ("font-size", "var(--text-md)"),
        ],
    ),
    ([f"{SWITCH} .btn"], [("font-size", "var(--text-base)")]),
]


def strip_comments(css):
    """Return the CSS without its comments."""
    return re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)


def declarations(body):
    """List a rule body's ``(property, value)`` pairs, spaces normalised."""
    pairs = (part.partition(":") for part in body.split(";") if part.strip())
    return [(name.strip(), " ".join(value.split())) for name, _, value in pairs]


def rules(css):
    """List the innermost rules as ``(selector list, declarations)``."""
    return [
        ([part.strip() for part in selector.split(",")], declarations(body))
        for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", strip_comments(css))
    ]


def light_half(value):
    """Replace each ``light-dark(light, dark)`` in a value with its light half.

    The halves may hold functions of their own, such as ``rgb()``, so the
    comma and the closing parenthesis are found by nesting depth.
    """
    before, found, rest = value.partition("light-dark(")
    if not found:
        return value
    depth, comma = 0, None
    for index, char in enumerate(rest):
        if char == "," and depth == 0:
            comma = index
        elif char == "(":
            depth += 1
        elif char == ")" and depth == 0:
            return before + rest[:comma].strip() + light_half(rest[index + 1 :])
        elif char == ")":
            depth -= 1
    raise AssertionError(f"unbalanced light-dark() in {value!r}")


def light_dark_tokens(css):
    """List ``(place, token, value)`` for each declaration that uses
    ``light-dark()``, ``place`` being its rule's selector list.

    Each must be a token in one of ``PLACES`` and none may be missed, since
    the fallback can only stand in for those.
    """
    found = [
        (", ".join(selectors), name, value)
        for selectors, pairs in rules(css)
        for name, value in pairs
        if "light-dark(" in value
    ]
    for place, name, _ in found:
        assert place in PLACES, name
        assert name.startswith("--"), name
    uses = sum(value.count("light-dark(") for _, _, value in found)
    assert uses == strip_comments(css).count("light-dark(")
    return found


def fallback_tokens(css):
    """The fallback's tokens as ``(place, token, value)``; the sheet holds
    one block of exactly three rules, one per place and the scheme.

    The last makes ``color-scheme`` light, pinned choices included, so
    native parts match the light tokens.
    """
    block = re.fullmatch(
        r"\s*@supports not \(color: light-dark\(#000, #fff\)\) \{"
        r"\s*:root \{([^{}]*)\}"
        r"\s*:root, ::backdrop \{([^{}]*)\}"
        r"\s*:root, :root\[data-theme\] \{ color-scheme: light; \}\s*\}\s*",
        strip_comments(css),
    )
    assert block, "fallback-light.css is not its one @supports block of three rules"
    return [
        (place, name, value)
        for place, body in zip(PLACES, block.groups(), strict=True)
        for name, value in declarations(body)
    ]


def mismatches(family, fallback):
    """Name each token the fallback lacks, repeats, adds, gives another
    value or declares in another place (a token not on ``:root`` alone is
    named with its place)."""
    tokens = {(place, name): value for place, name, value in light_dark_tokens(family)}
    entries = fallback_tokens(fallback)

    def label(place, name):
        return name if place == ":root" else f"{name} on {place}"

    problems = []
    for (place, name), value in tokens.items():
        want = light_half(value)
        got = [
            entry for where, token, entry in entries if (where, token) == (place, name)
        ]
        if got != [want]:
            problems.append(
                f"{label(place, name)}: fallback has {got}, light half is {want!r}"
            )
    for place, name, _ in entries:
        if (place, name) not in tokens:
            problems.append(
                f"{label(place, name)}: not a light-dark() token there in parishkit.css"
            )
    return problems


def test_the_fallback_gives_every_light_dark_token_its_light_value():
    """One fallback entry per token, equal to the light half in parishkit.css."""
    assert mismatches(FAMILY, FALLBACK) == []
    # The count keeps a parser that stops finding tokens from passing.
    assert len(light_dark_tokens(FAMILY)) >= 22


def test_a_drifted_fallback_is_named_token_by_token():
    """Mutation check: each kind of drift fails and names its token."""
    assert light_half(
        "0 1px light-dark(rgb(1 2 3 / 6%), #000), 0 2px light-dark(#fff, rgb(0 0 0))"
    ) == ("0 1px rgb(1 2 3 / 6%), 0 2px #fff")
    changed = FALLBACK.replace("--text: #111827;", "--text: #222222;")
    (problem,) = mismatches(FAMILY, changed)
    assert problem.startswith("--text: fallback has ['#222222']")
    # A var() is refused where parishkit.css has a literal.
    changed = FALLBACK.replace("--text: #111827;", "--text: var(--accent-text);")
    (problem,) = mismatches(FAMILY, changed)
    assert problem.startswith("--text: fallback has ['var(--accent-text)']")
    (problem,) = mismatches(FAMILY, FALLBACK.replace("--text: #111827;", ""))
    assert problem.startswith("--text: fallback has []")
    line = "--text: #111827;"
    (problem,) = mismatches(FAMILY, FALLBACK.replace(line, line + line))
    assert problem.startswith("--text: fallback has ['#111827', '#111827']")
    (problem,) = mismatches(FAMILY, FALLBACK.replace(line, line + "--x: #fff;"))
    assert problem.startswith("--x: not a light-dark() token")


def test_the_scrim_falls_back_on_the_backdrop_too():
    """Mutation check: the scrim's light value must stand on ::backdrop as
    parishkit.css declares it, or a dialog below ::backdrop inheritance
    opens over an undimmed page."""
    assert (":root, ::backdrop", "--scrim") in {
        (place, name) for place, name, _ in light_dark_tokens(FAMILY)
    }
    scrim = "--scrim: rgb(15 18 24 / 45%);"
    moved = FALLBACK.replace(f"::backdrop {{ {scrim} }}", "::backdrop { }").replace(
        "--danger-on: #ffffff;", "--danger-on: #ffffff;" + scrim
    )
    assert mismatches(FAMILY, moved) == [
        "--scrim on :root, ::backdrop: fallback has [], light half is "
        "'rgb(15 18 24 / 45%)'",
        "--scrim: not a light-dark() token there in parishkit.css",
    ]


@pytest.mark.parametrize(
    "scheme",
    [
        "",
        ":root { color-scheme: light; }",
        ":root, :root[data-theme] { color-scheme: dark; }",
        ":root, :root[data-theme] { color-scheme: light; color: #000; }",
        ":root, :root[data-theme] { color-scheme: light; } a { color: #000; }",
    ],
)
def test_the_fallback_sets_the_light_scheme_and_nothing_else(scheme):
    """Mutation check: the scheme rule is required exactly as it stands."""
    rule = ":root, :root[data-theme] { color-scheme: light; }"
    assert FALLBACK.count(rule) == 1
    with pytest.raises(AssertionError, match="three rules"):
        fallback_tokens(FALLBACK.replace(rule, scheme))


def test_neither_sheet_sets_a_product_token():
    """Hue neutrality: the accent, focus and selection stay the product's."""
    for css in (COMFORTABLE, FALLBACK):
        assert PRODUCT_TOKEN.search(strip_comments(css)) is None


def stray_comfortable(css):
    """List what in a comfortable sheet is not a size or spacing under its switch.

    Every value must be a length, a size token or ``center``, so no colour
    fits. The type steps are named because ``--text-muted`` and
    ``--text-subtle`` are colours. Tokens are only overridden, never added.
    """
    sizes = r"text-(xs|sm|md|base|lg|xl|2xl)|control-h(-sm)?"
    properties = re.compile(
        r"font-size|(min-)?height|width|gap|align-items|(margin|padding)(-[a-z-]+)?"
        rf"|--({sizes})"
    )
    values = re.compile(rf"0|\d*\.?\d+rem|center|var\(--({sizes}|s\d+)\)")
    known = {name for _, pairs in rules(FAMILY) for name, _ in pairs}
    stray = ["@"] if "@" in strip_comments(css) else []
    for selectors, pairs in rules(css):
        stray += [
            s for s in selectors if not s.removeprefix(":root").startswith(SWITCH)
        ]
        for name, value in pairs:
            token = name.startswith("--")
            if (
                not properties.fullmatch(name)
                or not all(values.fullmatch(part) for part in value.split())
                or (token and (name not in known or selectors != [f":root{SWITCH}"]))
            ):
                stray.append(f"{name}: {value}")
    return stray


def test_comfortable_changes_only_sizes_and_spacing_under_its_switch():
    """UI-V-004: sizes and spacing, never a colour, and only when switched on."""
    assert rules(COMFORTABLE)
    assert stray_comfortable(COMFORTABLE) == []


@pytest.mark.parametrize(
    "added",
    [
        "--text-muted: var(--text-subtle);",
        "--text-xs: var(--text-muted);",
        "--text-sm: #111827;",
        "--new: 1rem;",
        "color: var(--text);",
    ],
)
def test_a_colour_or_new_token_in_comfortable_is_caught(added):
    """Mutation check: the declaration is named when the switch rule gains it."""
    first = "--text-xs: .8125rem;"
    assert COMFORTABLE.count(first) == 1
    changed = COMFORTABLE.replace(first, first + added)
    assert stray_comfortable(changed) == [added.removesuffix(";")]


def test_comfortable_holds_exactly_the_approved_values():
    """The approved mockup's numbers (#2420): 17 px body, 16 px fields, 44 px
    controls, rows and segments, 24 px boxes. Any change needs approval."""
    assert rules(COMFORTABLE) == APPROVED


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("--text-xs: .8125rem", "--text-xs: .5rem"),
        ("--text-lg: 1.1875rem", "--text-lg: 9rem"),
        (".check { min-height: var(--control-h)", ".check { min-height: 0"),
        (
            "{ min-height: var(--control-h); padding: 0 var(--s4);",
            "{ min-height: 1rem; padding: 0;",
        ),
        (f",\n{SWITCH} .segmented button", ""),
    ],
)
def test_a_changed_comfortable_value_is_caught(old, new):
    """Mutation check: each approved value is pinned, not only the headline ones."""
    assert COMFORTABLE.count(old) == 1
    assert rules(COMFORTABLE.replace(old, new)) != APPROVED


def test_the_family_keeps_a_hidden_element_hidden():
    """UI-R-014: a component's display (.field, .actions, .notice) never
    shows what a page hides, in every product (#2615)."""
    selectors = (".field", ".actions", ".notice")
    shown = [rule for rule in rules(FAMILY) if set(rule[0]) & set(selectors)]
    assert any(
        ("display", "flex") in body or ("display", "grid") in body for _, body in shown
    )
    assert (["[hidden]"], [("display", "none !important")]) in rules(FAMILY)


def luminance(colour):
    """Return a ``#rrggbb`` colour's WCAG relative luminance."""
    channels = [int(colour[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [
        value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        for value in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


# Each layer that must be darker than ``--surface``, the work area and its
# cards: the chrome layer, so a card on it reads as raised (#2802), and the
# sunken layer, so an unavailable control, neutral badge, skeleton or
# progress track inside a card reads as recessed (#2812).
DARKER_THAN_SURFACE = ("--surface-subtle", "--surface-sunken")


def surface_luminances(css):
    """Map each surface token to its ``(light, dark)`` WCAG luminances."""
    return {
        name: tuple(
            luminance(half)
            for half in re.search(
                rf"{name}: light-dark\((#\w{{6}}), (#\w{{6}})\);", css
            ).groups()
        )
        for name in ("--surface", *DARKER_THAN_SURFACE)
    }


def depth_inversions(css):
    """Name each ``(token, scheme)`` in which a ``DARKER_THAN_SURFACE``
    token is not darker than ``--surface``."""
    found = surface_luminances(css)
    return [
        (name, scheme)
        for name in DARKER_THAN_SURFACE
        for scheme, index in (("light", 0), ("dark", 1))
        if found[name][index] >= found["--surface"][index]
    ]


def dark_sunken_is_between(css):
    """Whether dark ``--surface-sunken`` lies strictly between the chrome
    layer and the work area, as the UI conventions' Tokens section says."""
    found = surface_luminances(css)
    return (
        found["--surface-subtle"][1]
        < found["--surface-sunken"][1]
        < found["--surface"][1]
    )


def test_cards_read_as_raised_and_sunken_parts_as_recessed_in_both_schemes():
    """The chrome and sunken layers are darker than the work area in light
    and dark, so a card is raised and a sunken part in it recessed (#2802,
    #2812)."""
    assert depth_inversions(FAMILY) == []


def test_dark_sunken_lies_between_the_chrome_and_the_work_area():
    """In dark the sunken layer is above the chrome layer and below the
    work area (#2812), and a value below the chrome layer is caught."""
    assert dark_sunken_is_between(FAMILY)
    below = FAMILY.replace(
        "--surface-sunken: light-dark(#f1f3f6, #17191e);",
        "--surface-sunken: light-dark(#f1f3f6, #121418);",
    )
    assert below != FAMILY
    assert depth_inversions(below) == []
    assert not dark_sunken_is_between(below)


def test_an_inverted_dark_depth_is_caught():
    """Mutation check: the dark values before #2802 fail, and today's
    sunken value with them, since it sits above the old work area."""
    old = FAMILY.replace(
        "--surface: light-dark(#ffffff, #1b1e24);",
        "--surface: light-dark(#ffffff, #15171c);",
    ).replace(
        "--surface-subtle: light-dark(#f6f7f9, #15171c);",
        "--surface-subtle: light-dark(#f6f7f9, #1b1e24);",
    )
    assert old != FAMILY
    assert depth_inversions(old) == [
        ("--surface-subtle", "dark"),
        ("--surface-sunken", "dark"),
    ]


def test_a_raised_dark_sunken_layer_is_caught():
    """Mutation check: the dark sunken value before #2812, lighter than the
    work area, fails, and only in dark."""
    old = FAMILY.replace(
        "--surface-sunken: light-dark(#f1f3f6, #17191e);",
        "--surface-sunken: light-dark(#f1f3f6, #20242b);",
    )
    assert old != FAMILY
    assert depth_inversions(old) == [("--surface-sunken", "dark")]


def halves(css, name):
    """The ``(light, dark)`` hex values of the colour token ``name``."""
    return re.search(rf"{name}: light-dark\((#\w{{6}}), (#\w{{6}})\);", css).groups()


def contrast(first, second):
    """The WCAG contrast ratio of two hex colours."""
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def unavailable_edge_problems(css):
    """Name what is wrong with the unavailable field's edge (#3094): it must
    be the control edge in light, whose sunken fill already reads as
    unavailable, and the divider in dark, as an unavailable button's edge
    is, since there the sunken fill is barely darker than the work area."""
    light, dark = halves(css, "--border-unavailable")
    problems = []
    if light != halves(css, "--border-control")[0]:
        problems.append("light")
    if dark != halves(css, "--border")[1]:
        problems.append("dark")
    return problems


def test_an_unavailable_field_fades_its_edge_in_dark_only():
    """The unavailable edge keeps light as it was and fades in dark, where
    the sunken fill alone left an unavailable field looking available."""
    assert unavailable_edge_problems(FAMILY) == []
    kept = FAMILY.replace(
        "--border-unavailable: light-dark(#878e99, #2c313a);",
        "--border-unavailable: light-dark(#878e99, #6c7481);",
    )
    assert kept != FAMILY
    assert unavailable_edge_problems(kept) == ["dark"]


def test_unavailable_text_meets_text_contrast_on_its_fill_in_both_schemes():
    """WCAG exempts an unavailable control from text contrast, but UI-A-001
    asks 4.5:1 of all text; unavailable words on the sunken fill meet it."""
    text = halves(FAMILY, "--text-subtle")
    fill = halves(FAMILY, "--surface-sunken")
    assert min(contrast(t, f) for t, f in zip(text, fill, strict=True)) >= 4.5


# The family's field classes, each of which marks a refused field (#2944).
FIELD_CLASSES = (".input", ".select", ".textarea")
FORCED = "@media (forced-colors: active)"
# What a refused field must never set: each would change its size, so a
# refusal coming or going would move what follows (UI-R-011).
SIZE_PROPERTIES = re.compile(
    r"(border(-\w+)*-width|border(-(top|right|bottom|left|block|inline))?"
    r"|padding.*|(min-|max-)?(width|height)|margin.*)"
)


def split_media(css, query):
    """Return ``(outside, inside)``: the CSS with each ``query { … }`` block
    taken out, and the blocks' bodies joined. Braces are matched by depth,
    so a block may hold any number of rules."""
    css = strip_comments(css)
    outside, inside, rest = [], [], css
    while query in rest:
        before, _, after = rest.partition(query)
        outside.append(before)
        start = after.index("{") + 1
        depth = 1
        for index in range(start, len(after)):
            depth += {"{": 1, "}": -1}.get(after[index], 0)
            if depth == 0:
                break
        inside.append(after[start:index])
        rest = after[index + 1 :]
    outside.append(rest)
    return "".join(outside), "".join(inside)


def refused_marks(css):
    """Map each field class to the declarations a refused field of it gets
    (``aria-invalid="true"``): ``plain``, ``focused`` (under keyboard focus)
    and ``forced`` (not focused, in forced colours). A rule counts for a
    class when its selector list names exactly that selector."""
    outside, inside = split_media(css, FORCED)
    marks = {}
    for name in FIELD_CLASSES:
        refused = f'{name}[aria-invalid="true"]'
        wanted = {
            "plain": (outside, refused),
            "focused": (outside, f"{refused}:focus-visible"),
            "forced": (inside, f"{refused}:not(:focus-visible)"),
        }
        marks[name] = {
            kind: dict(
                pair
                for selectors, body in rules(sheet)
                if selector in selectors
                for pair in body
            )
            for kind, (sheet, selector) in wanted.items()
        }
    return marks


def marking_problems(css):
    """Name each way a refused field's mark falls short of UI-A-006 (never
    colour alone, in forced colours too) or UI-R-011 (no size change)."""
    problems = []
    for name, marks in refused_marks(css).items():
        plain, focused, forced = marks["plain"], marks["focused"], marks["forced"]
        if plain.get("box-shadow") != "inset 0 0 0 1px var(--danger)":
            problems.append(f"{name}: no doubled edge")
        if focused.get("outline-offset") != "2px":
            problems.append(f"{name}: focus ring not outside the edge")
        if forced.get("outline") != "1px solid CanvasText":
            problems.append(f"{name}: no outline in forced colours")
        if forced.get("outline-offset") != "-2px":
            problems.append(f"{name}: forced-colours outline not inside the border")
        for kind, body in marks.items():
            problems += [
                f"{name}: {kind} sets {prop}"
                for prop in body
                if SIZE_PROPERTIES.fullmatch(prop)
            ]
    return problems


def test_a_refused_field_is_marked_without_colour_alone_also_in_forced_colours():
    """UI-A-006, UI-R-022: a refused .input, .select or .textarea doubles
    its edge with an inset shadow and, in forced colours (which drop shadows
    and repaint borders), shows an outline inside its border unless focused;
    focused, the ring stands outside the edge. UI-R-011: none of it changes
    the field's size (#2944)."""
    assert marking_problems(FAMILY) == []


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        (
            "box-shadow: inset 0 0 0 1px var(--danger); }",
            "}",
            ".input: no doubled edge",
        ),
        (
            "outline: 1px solid CanvasText;",
            "",
            ".select: no outline in forced colours",
        ),
        (
            '.textarea[aria-invalid="true"]:focus-visible { outline-offset: 2px; }',
            '.textarea[aria-invalid="true"]:focus-visible { outline-offset: 0; }',
            ".textarea: focus ring not outside the edge",
        ),
        (
            "box-shadow: inset 0 0 0 1px var(--danger); }",
            "box-shadow: inset 0 0 0 1px var(--danger); border-width: 2px; }",
            ".input: plain sets border-width",
        ),
    ],
)
def test_a_missing_refused_mark_is_caught(old, new, problem):
    """Mutation check: a dropped shadow, forced-colours outline or focus
    offset, or a size-changing mark, is named."""
    assert FAMILY.count(old) == 1
    assert problem in marking_problems(FAMILY.replace(old, new))


def test_the_forced_colours_mark_is_read_only_inside_its_media_block():
    """Mutation check: the outline outside forced colours does not count."""
    outside, inside = split_media(FAMILY, FORCED)
    assert "CanvasText" in inside and "CanvasText" not in outside
    moved = FAMILY.replace(FORCED, "@media (min-width: 0)")
    assert ".input: no outline in forced colours" in marking_problems(moved)
