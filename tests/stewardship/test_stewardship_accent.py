"""Stewardship's accent and Admin sheets on the family layer (#2615).

``stewardship-accent.css`` sets the product layer contract's seven accent
tokens and nothing else; ``palettes/accent-CODE.css`` sets them in each other
palette (#3012). This file ties their values to ``design_tokens.py``, which
emails, files and charts keep reading, and checks WCAG AA against every
family surface. ``palettes/charts-editor-CODE.css`` holds the rest of a
palette's colours. ``stewardship-admin.css`` reads only tokens that exist.
"""

import re
from pathlib import Path

import pytest

import parishkit.ui
from parishkit.stewardship.web import design_tokens as tokens

from .test_design_tokens import contrast

ROOT = Path(__file__).parents[2] / "src/parishkit"
STATIC = ROOT / "stewardship/accounts/static/stewardship"
FAMILY_SHEET = Path(parishkit.ui.__file__).parent / "static/parishkit/parishkit.css"
COMMENT = re.compile(r"/\*.*?\*/", re.S)
DECLARED = re.compile(r"--([a-z][\w-]*):\s*([^;]+);")
PAIR = re.compile(r"light-dark\((#[0-9a-f]{6}), (#[0-9a-f]{6})\)")
NAMES = (
    "accent",
    "accent-hover",
    "accent-text",
    "accent-soft",
    "accent-on",
    "focus",
    "selection",
)
SURFACES = ("surface", "surface-subtle", "surface-sunken", "surface-hover")


def read(path):
    """A stylesheet without its comments."""
    return COMMENT.sub("", path.read_text(encoding="utf-8"))


def schemes(css):
    """``css``'s light-dark() hex tokens as a light and a dark mapping."""
    pairs = {
        name: PAIR.fullmatch(value)
        for name, value in DECLARED.findall(css)
        if PAIR.fullmatch(value)
    }
    return [{name: pair[half] for name, pair in pairs.items()} for half in (1, 2)]


FAMILY = read(FAMILY_SHEET)
CODES = tuple(tokens.PALETTES)
OTHERS = tuple(code for code in CODES if code != "teal")
# Each palette's accent sheet, and the family's colours with it in each scheme.
ACCENTS = {"teal": read(STATIC / "stewardship-accent.css")} | {
    code: read(STATIC / f"palettes/accent-{code}.css") for code in OTHERS
}
PALETTE_COLORS = {
    code: {
        scheme: family | accent
        for scheme, family, accent in zip(
            ("light", "dark"), schemes(FAMILY), schemes(css), strict=True
        )
    }
    for code, css in ACCENTS.items()
}
COLORS = PALETTE_COLORS["teal"]


def test_every_palette_but_teal_has_its_two_sheets():
    """Teal's values are in the sheets every page loads. Beside them is only
    the sheet of the previews in Parish settings."""
    assert {path.name for path in (STATIC / "palettes").iterdir()} == {
        f"{part}-{code}.css" for part in ("accent", "charts-editor") for code in OTHERS
    } | {"previews.css"}


def test_the_previews_have_each_palettes_own_colours():
    """Whole file: every palette, teal too, in both schemes, set on its own
    preview in plain values, so none depends on the palette in force."""
    names = [name for name in TIED if name != "focus"]
    assert (
        read(STATIC / "palettes/previews.css").split()
        == "".join(
            f'[data-palette="{code}"] > [data-scheme="{scheme}"] {{\n'
            + "".join(f"  --{n}: {values[TIED[n][half]]};\n" for n in names)
            + "}\n"
            for code, palette in tokens.PALETTES.items()
            for half, (scheme, values) in enumerate(
                (("light", palette.light), ("dark", palette.dark))
            )
        ).split()
    )


@pytest.mark.parametrize("code", CODES)
def test_the_sheet_sets_the_seven_accent_tokens_and_nothing_else(code):
    """One :root rule with exactly the contract's tokens, then the light
    values a browser without light-dark() needs, equal to the light halves."""
    light, dark = schemes(ACCENTS[code])
    rule = re.fullmatch(
        r"\s*:root\s*{([^{}]*)}\s*@supports not \(color: light-dark\(#000, #fff\)\)"
        r"\s*{\s*:root\s*{([^{}]*)}\s*}\s*",
        ACCENTS[code],
    )
    declared = DECLARED.findall(rule[1])
    assert tuple(name for name, _ in declared) == NAMES
    assert set(light) == set(dark) == set(NAMES)
    assert DECLARED.findall(rule[2]) == list(light.items())
    for body in (rule[1], rule[2]):
        assert DECLARED.sub("", body).split() == []


# Each accent token's value in design_tokens.py, by scheme.
TIED = {
    "accent": ("accent", "accent"),
    "accent-hover": ("accent-strong", "accent-strong"),
    "accent-text": ("accent", "accent-strong"),
    "accent-soft": ("accent-soft", "accent-soft"),
    "accent-on": ("accent-on", "accent-on"),
    "focus": ("accent", "accent-strong"),
    "selection": ("selection", "selection"),
}


@pytest.mark.parametrize("code", CODES)
def test_each_accent_value_is_a_design_token(code):
    """A colour changes in design_tokens.py and in its sheet together, or fails."""
    palette = tokens.PALETTES[code]
    light, dark = schemes(ACCENTS[code])
    assert light == {name: palette.light[tied] for name, (tied, _) in TIED.items()}
    assert dark == {name: palette.dark[tied] for name, (_, tied) in TIED.items()}


@pytest.mark.parametrize("code", OTHERS)
def test_a_palettes_other_sheet_sets_the_chart_and_editor_colours(code):
    """Every chart token whose value is not teal's, in the light rule that
    chart-v1.js reads and in the dark one, then the content editor's, and
    nothing else: a palette's values change in design_tokens.py and here
    together. The selectors are chart-v1.css's own, which it comes after."""
    palette, teal = tokens.PALETTES[code], tokens.TEAL
    own = [n for n in tokens.CHART_COLORS if palette.light[n] != teal.light[n]]
    assert own == [n for n in tokens.CHART_COLORS if palette.dark[n] != teal.dark[n]]

    def block(values, indent):
        """The declarations a rule should hold."""
        return "".join(f"{indent}--{name}: {values[name]};\n" for name in own)

    editor = {
        "mail-link": palette.light["link"],
        "mail-accent": palette.light["accent"],
        "page-link": palette.light["accent"],
        "placeholder-bg": palette.light["placeholder-bg"],
    }
    assert (
        read(STATIC / f"palettes/charts-editor-{code}.css").split()
        == (
            f":root, .light-card {{\n{block(palette.light, '  ')}}}\n"
            f'@media screen {{\n  html[data-theme="dark"] {{\n'
            f"{block(palette.dark, '    ')}  }}\n}}\n"
            ":root {\n"
            + "".join(f"  --{name}: {value};\n" for name, value in editor.items())
            + "}\n"
        ).split()
    )
    classic = read(STATIC / "chart-v1.css")
    assert ":root, .light-card {" in classic and 'html[data-theme="dark"] {' in classic
    text = palette.light | {"placeholder": editor["placeholder-bg"]}
    assert contrast("ink", "placeholder", text) >= 4.5


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("code", CODES)
def test_the_accent_meets_aa_on_every_family_surface(code, scheme):
    """UI-A-001: text 4.5:1; the focus ring and the accent's own marks (a
    button's fill, a tab's underline, a progress bar) 3:1."""
    colors = PALETTE_COLORS[code][scheme]
    surfaces = (*SURFACES, "accent-soft")
    assert set(surfaces) <= set(colors)
    text = [("accent-text", surface) for surface in surfaces]
    text += [("text", "accent-soft"), ("text-muted", "accent-soft")]
    text += [("text", "selection")]
    text += [("accent-on", "accent"), ("accent-on", "accent-hover")]
    marks = [(name, s) for name in ("accent", "focus") for s in surfaces]
    low = [pair for pair in text if contrast(*pair, colors) < 4.5]
    low += [pair for pair in marks if contrast(*pair, colors) < 3]
    assert low == []


# The status indicators' looks (ui-conventions "Status indicators", #1214)
# on the Admin pages: each state's text (its word, and its icon, drawn in
# the text colour), its line (a box's border) and its background, in the
# family's tokens. A stage chip (stewardship-parts.css) draws the word on
# the background; System health's boxes (stewardship-health.css) draw the
# line too. A stage chip's own edge (--warning-border, --danger-border) is
# a soft edge, not a mark: the word and icon carry the state.
STATUS_LOOKS = {
    "working": ("accent-text", "accent", "accent-soft"),
    "warning": ("warning", "warning", "warning-soft"),
    "error": ("danger", "danger", "danger-soft"),
    "unknown": ("text-muted", "border-control", "surface-subtle"),
}


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("state", sorted(STATUS_LOOKS))
def test_each_status_look_meets_the_contrast_minimums(state, scheme):
    """Text meets 4.5:1 and the line 3:1 on the state's background, in the
    light and the dark scheme (UI-A-001) of every palette, in the tokens the
    sheets draw it with."""
    text, line, background = STATUS_LOOKS[state]
    for code, colors in PALETTE_COLORS.items():
        assert contrast(text, background, colors[scheme]) >= 4.5, code
        assert contrast(line, background, colors[scheme]) >= 3, code
    health = read(STATIC / "stewardship-health.css")
    box = re.search(rf"\.health-box\.status-{state} {{([^}}]*)}}", health)[1]
    assert f"background: var(--{background});" in box
    assert f"border-color: var(--{line});" in box
    if state != "unknown":
        parts = read(STATIC / "stewardship-parts.css")
        chip = re.search(rf"\.stage-chip\.status-{state} {{([^}}]*)}}", parts)[1]
        assert f"background: var(--{background});" in chip
        assert f"color: var(--{text});" in chip


def test_the_admin_sheet_reads_only_tokens_that_exist():
    """No colour, no fallback and no token of its own: family, accent and
    shared shell tokens. (Literal colours: test_literal_colours.py.)"""
    css = read(STATIC / "stewardship-admin.css")
    assert DECLARED.findall(css) == []
    known = {name for name, _ in DECLARED.findall(FAMILY)} | set(NAMES)
    known |= {name for name, _ in DECLARED.findall(SHELL)}
    assert not re.findall(r"var\(--[\w-]+\s*,", css)
    assert set(re.findall(r"var\(--([\w-]+)\)", css)) <= known
    assert "light-dark(" not in css


def test_the_overview_sheet_reads_only_tokens_that_exist():
    """stewardship-overview.css, which converted pages link (#2757), is
    built the same way: family and accent tokens only, none of its own."""
    css = read(STATIC / "stewardship-overview.css")
    assert DECLARED.findall(css) == []
    known = {name for name, _ in DECLARED.findall(FAMILY)} | set(NAMES)
    assert not re.findall(r"var\(--[\w-]+\s*,", css)
    assert set(re.findall(r"var\(--([\w-]+)\)", css)) <= known
    assert "light-dark(" not in css


def class_names(css):
    """Every class a stylesheet's selectors name."""
    selectors = " ".join(re.findall(r"([^{}]+){", css))
    return set(re.findall(r"\.([a-zA-Z_][\w-]*)", selectors))


# ------------------------------------------------- the shared shell (#2627)

SHELL = read(FAMILY_SHEET.parent / "shell.css")
# Stewardship's rules on a part of the shared shell (UI-R-007: its own
# entries and counts, never a copy of the shell's layout). Each is
# (media, selector); a new one is added here, in review.
OWN_SHELL_RULES = {
    ("", ".main:focus"),
    # A word longer than its line breaks (#3899): a behaviour the shell does
    # not have, for Stewardship's pages only.
    ("", ".page"),
    ("", ".page > * + .page-header"),
    # The review wizard's pinned row ends the page: no footer, no room
    # (#2354, #2662).
    ("", '.page:has([data-review-nav="bottom"])'),
    ("", '.page:has([data-review-nav="bottom"]) > .page-foot'),
    ("", '.nav a[aria-disabled="true"]'),
    ("", ".nav a[aria-current] .nav-todo"),
    # The room under an Administrator's sidebar, and at the top bar's end, for
    # the notice of a new critical problem (#3766).
    ("min-width: 60rem", ".shell-critical > .sidebar"),
    ("max-width: 59.99rem", ".shell-critical[data-critical-shown] > .topbar"),
    (
        "max-width: 59.99rem",
        ".shell-critical[data-critical-shown] > .topbar .brand-name",
    ),
}
# The shell's hooks, which name a part of it as surely as a class does: the
# drawer's id and the data attributes shell.js reads and sets.
SHELL_HOOKS = re.compile(
    r"#sidebar(?![\w-])|\[data-(?:shell|nav-toggle|skip-link|nav-open)(?![\w-])"
)


def rules(css):
    """Each ``(media, selector)`` of a sheet without comments, with its
    declarations (``{property: value}``, merged in order). Grouped selectors
    are split; ``media`` is the @media condition, or "" outside one."""
    found = {}

    def add(media, body):
        """Record the rules of one block of the sheet."""
        for selectors, block in re.findall(r"([^{}]+)\{([^{}]*)\}", body):
            declared = dict(
                (name.strip(), value.strip())
                for name, value in re.findall(r"([\w-]+)\s*:\s*([^;]+)", block)
            )
            for selector in selectors.split(","):
                found.setdefault((media, " ".join(selector.split())), {}).update(
                    declared
                )

    rest = css
    while (at := rest.find("@media")) >= 0:
        add("", rest[:at])
        opening = rest.index("{", at)
        depth = 0
        for end in range(opening, len(rest)):
            depth += {"{": 1, "}": -1}.get(rest[end], 0)
            if depth == 0:
                break
        media = rest[at + len("@media") : opening].strip().strip("()")
        add(media, rest[opening + 1 : end])
        rest = rest[end + 1 :]
    add("", rest)
    return found


def shell_copies(css):
    """What a Stewardship sheet adds to the shared shell beyond its recorded
    own rules: a rule on a shell part not in OWN_SHELL_RULES, a declaration
    that repeats the shell's own (a copy), or a shell token declared again."""
    shell = rules(SHELL)
    parts = {re.match(r"\.([\w-]+)", key[1]) for key in shell} - {None}
    # Stewardship's old name for the skip link counts as a part too.
    parts = {match[1] for match in parts} | {"skip"}
    problems = []
    for key, declared in rules(css).items():
        # Any class in the selector, not only its leading one, so
        # aside.sidebar, :where(.sidebar) and .js-required .page count too;
        # and the drawer's id or a shell hook.
        named = set(re.findall(r"\.([a-zA-Z_][\w-]*)", key[1])) & parts
        hooked = SHELL_HOOKS.search(key[1]) is not None
        if (named or hooked) and key not in OWN_SHELL_RULES:
            problems.append(f"{key}: a rule on the shell")
        same = set(declared.items()) & set(shell.get(key, {}).items())
        problems += [f"{key}: repeats {name}" for name, _ in sorted(same)]
    tokens = {name for name, _ in DECLARED.findall(SHELL)}
    problems += [
        f"--{name}: the shell's token"
        for name, _ in DECLARED.findall(css)
        if name in tokens
    ]
    return problems


def test_the_admin_sheet_keeps_no_copy_of_the_shared_shell():
    """UI-R-007 (step 3 of #2627): stewardship-admin.css adds Stewardship's
    parts to parishkit/shell.css and copies none of it."""
    css = read(STATIC / "stewardship-admin.css")
    assert set(rules(css)) >= OWN_SHELL_RULES
    assert shell_copies(css) == []


@pytest.mark.parametrize(
    "copy",
    [
        ".sidebar { position: sticky; }",
        ".pk-skip-link:focus-visible { transform: none; }",
        "@media (max-width: 59.99rem) { .topbar { display: flex; } }",
        ".brand-name { font-weight: 600; }",
        ":root { --sidebar-w: 16rem; }",
        ".skip { top: 0; }",
        # A shell part that is not the selector's leading class, or a hook.
        "[data-shell] .sidebar { color: red; }",
        "aside.sidebar { color: red; }",
        "header.topbar { color: red; }",
        "#sidebar { color: red; }",
        ":where(.sidebar) { color: red; }",
        ".js-required .page { color: red; }",
        # The four rules shell.css now holds, copied back.
        ".brand-name { overflow-wrap: anywhere; }",
        ".nav > ul + .nav-group { margin-top: var(--s3); }",
        ".nav-group:has(> .nav-heading) { border: 0; }",
        '.nav a[aria-current="true"] { font-weight: 600; }',
        ".account > .account-signout:first-child { margin-inline-start: 0; }",
    ],
)
def test_each_copy_of_the_shell_is_named(copy):
    """Mutation check of shell_copies()."""
    assert shell_copies(read(STATIC / "stewardship-admin.css") + "\n" + copy) != []
