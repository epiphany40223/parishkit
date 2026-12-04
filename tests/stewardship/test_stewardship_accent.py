"""Stewardship's accent and Admin sheets on the family layer (#2615).

``stewardship-accent.css`` sets the product layer contract's seven accent
tokens and nothing else. This file ties their values to ``design_tokens.py``,
which emails, files and charts keep reading, and checks WCAG AA against every
family surface. ``stewardship-admin.css`` reads only tokens that exist.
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


ACCENT = read(STATIC / "stewardship-accent.css")
FAMILY = read(FAMILY_SHEET)
LIGHT, DARK = schemes(ACCENT)
COLORS = {
    scheme: family | accent
    for scheme, family, accent in zip(
        ("light", "dark"), schemes(FAMILY), (LIGHT, DARK), strict=True
    )
}


def test_the_sheet_sets_the_seven_accent_tokens_and_nothing_else():
    """One :root rule with exactly the contract's tokens, then the light
    values a browser without light-dark() needs, equal to the light halves."""
    rule = re.fullmatch(
        r"\s*:root\s*{([^{}]*)}\s*@supports not \(color: light-dark\(#000, #fff\)\)"
        r"\s*{\s*:root\s*{([^{}]*)}\s*}\s*",
        ACCENT,
    )
    declared = DECLARED.findall(rule[1])
    assert tuple(name for name, _ in declared) == NAMES
    assert set(LIGHT) == set(DARK) == set(NAMES)
    assert DECLARED.findall(rule[2]) == list(LIGHT.items())
    for body in (rule[1], rule[2]):
        assert DECLARED.sub("", body).split() == []


# Each accent token's value in design_tokens.py, by scheme. accent-on's dark
# value is the approved mockups' own (#2420): no token holds it.
TIED = {
    "accent": ("accent", "accent"),
    "accent-hover": ("accent-strong", "accent-strong"),
    "accent-text": ("accent", "accent-strong"),
    "accent-soft": ("accent-soft", "accent-soft"),
    "accent-on": ("paper", None),
    "focus": ("accent", "accent-strong"),
    "selection": ("selection", "selection"),
}


@pytest.mark.parametrize("name", NAMES)
def test_each_accent_value_is_a_design_token(name):
    """A colour changes in design_tokens.py and here together, or fails."""
    light, dark = TIED[name]
    assert LIGHT[name] == tokens.hex6(tokens.COLORS[light])
    wanted = tokens.hex6(tokens.DARK_COLORS[dark]) if dark else "#0b1f1c"
    assert DARK[name] == wanted


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_accent_meets_aa_on_every_family_surface(scheme):
    """UI-A-001: text 4.5:1; the focus ring and the accent's own marks (a
    button's fill, a tab's underline, a progress bar) 3:1."""
    colors = COLORS[scheme]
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


def test_the_admin_sheet_reads_only_tokens_that_exist():
    """No colour and no fallback of its own: family and accent tokens, and
    the shell's two widths. (Literal colours: test_literal_colours.py.)"""
    css = read(STATIC / "stewardship-admin.css")
    own = {name for name, _ in DECLARED.findall(css)}
    assert own == {"sidebar-w", "topbar-h", "logo-plate"}
    known = {name for name, _ in DECLARED.findall(FAMILY)} | set(NAMES)
    assert not own & known
    assert not re.findall(r"var\(--[\w-]+\s*,", css)
    assert set(re.findall(r"var\(--([\w-]+)\)", css)) <= known | own
    # A light-dark() value of the sheet's own has its light value too.
    assert re.findall(r"--([\w-]+): light-dark\(", css) == ["logo-plate"]
    assert ".brand-logo { --logo-plate: transparent; }" in css


def class_names(css):
    """Every class a stylesheet's selectors name."""
    selectors = " ".join(re.findall(r"([^{}]+){", css))
    return set(re.findall(r"\.([a-zA-Z_][\w-]*)", selectors))


def test_the_admin_sheet_names_no_classic_class():
    """The shell can stand round a classic body: neither sheet's class rules
    reach the other's markup, except the family's own names (#2615)."""
    shell = class_names(read(STATIC / "stewardship-admin.css"))
    assert {"shell", "sidebar", "nav-todo", "decisions", "help-slot"} <= shell
    assert shell & class_names(read(STATIC / "ui-v1.css")) == set()
