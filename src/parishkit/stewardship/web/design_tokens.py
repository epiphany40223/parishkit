"""The one source of the stewardship visual style (#732).

The classic stylesheet (``ui-v1.css``) declares these values as CSS custom
properties on ``:root``, and a unit test (``test_design_tokens.py``) fails if
the stylesheet and this module ever disagree. Email cannot load the
stylesheet, so email components read the same values here and inline them.

``DARK_COLORS`` is the classic tokens' dark scheme (#1264; ui-conventions
"Colour scheme"). ``ui-v1.css`` declared it for classic Admin pages until the
last one converted (#3076); a chart still draws in it on a dark Admin page
(``CHART_PORTAL_VALUES``). Email and downloaded files
never read it; they stay light. ``CHART_COLORS`` and ``DARK_CHART_COLORS``
are the chart palette in the same two schemes, declared by ``chart-v1.css``:
chart specifications name the light values, and the page draws each in its
scheme (#1264 slice 2).

Those are the colours in teal, the default. ``PALETTES`` holds all six
(#3012), each as a :class:`Palette`: what draws an email, a file or an
email's chart looks its colours up in the current one (``current_palette``),
lent as the date format is (``web/dates.py``). The style sheets repeat the values:
``stewardship-accent.css`` and the classic sheets in teal, those in
``static/stewardship/palettes/`` in the others
(``test_stewardship_accent.py`` holds each to this module).

Only add a token when two places need the same value. Every text and
background pair must keep WCAG AA contrast (see the note at the top of
``ui-v1.css``); re-check it when changing a colour.
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

# Colours, keyed by their CSS custom property name without the leading "--".
COLORS = {
    "ink": "#1b2a31",
    "muted": "#4f5e66",
    "page": "#f6f5f1",
    "paper": "#fff",
    "paper-soft": "#f3f6f5",
    "border": "#dfe3e2",
    # The unfilled part of a progress track (setup stepper, Family step bar).
    "track": "#d3dbd9",
    "control-border": "#7a8a90",
    "accent": "#115e56",
    "accent-strong": "#0c4a44",
    "accent-soft": "#e4f0ee",
    "gold": "#b5862e",
    "link": "#155a8a",
    "focus": "#b45309",
    "warning-bg": "#fdf5e1",
    "warning-border": "#a86f00",
    "warning-ink": "#7a4f00",
    "error-bg": "#fcebe8",
    "error-border": "#b42318",
    "error-ink": "#8f1d12",
    # The log level icons that have no status colour of their own (#601);
    # warnings and errors take the status borders above.
    "level-info": "#1d5fbf",
    "level-critical": "#7f0000",
    "level-audit": "#5b3fa0",
    # Chrome details that have a separate value in the dark scheme (#1264):
    # selected text, an unavailable menu entry or control link, the teal
    # hairline round accent-soft boxes, the rule under table headings, a
    # table row under the pointer, and a progress bar's empty track.
    "selection": "#cfe6e2",
    "unavailable": "#646e73",
    "accent-line": "#b9d7d2",
    "rule-strong": "#c9d1cf",
    "row-hover": "#f8faf9",
    "progress-track": "#e3e8e7",
}

# The Admin portal's dark scheme (#1264), with the same keys as COLORS. Text
# keeps 4.5:1 on every surface, and control borders, the focus ring and the
# status icons 3:1 (test_design_tokens.py checks both schemes). The accent
# is a light teal here, so a primary button's --paper label (now dark) keeps
# its contrast on it.
DARK_COLORS = {
    "ink": "#e4eaeb",
    "muted": "#a8b5ba",
    "page": "#121a1d",
    "paper": "#1b2529",
    "paper-soft": "#222e33",
    "border": "#34434a",
    "track": "#3b4b52",
    "control-border": "#80929a",
    "accent": "#5cc0b2",
    "accent-strong": "#86d5ca",
    "accent-soft": "#173c38",
    "gold": "#d2a54e",
    "link": "#84bdf0",
    "focus": "#f0a34a",
    "warning-bg": "#2f2611",
    "warning-border": "#d09a2c",
    "warning-ink": "#f2c66e",
    "error-bg": "#3b1c19",
    "error-border": "#f07a6a",
    "error-ink": "#ffb3a7",
    "level-info": "#7eaaf2",
    "level-critical": "#ff8f86",
    "level-audit": "#bba5ee",
    "selection": "#245a53",
    "unavailable": "#8d9ba1",
    "accent-line": "#2f6a62",
    "rule-strong": "#45555c",
    "row-hover": "#202b30",
    "progress-track": "#34434a",
}

# The chart palette (#477, #720, #1018): the marks the chart engine draws
# that no portal token above names. Their own set, declared by chart-v1.css
# (which only chart pages load) for the same two schemes as COLORS, so the
# email and every rendering on the server keep these light values. Axis,
# legend and title text, and marks drawn in a portal colour (the accent
# line, the ink) read the tokens above.
CHART_COLORS = {
    # The bar and first series colour; the second and third series.
    "chart-blue": "#26658b",
    "chart-orange": "#8a4f00",
    "chart-navy": "#173d70",
    # The Participation panels' bar fill, outlined in chart-blue.
    "chart-blue-soft": "#9ecae1",
    # The response activity chart's send markers and their names.
    "chart-marker": "#555555",
    # Last year's line in the Campaign comparison (#3012): the gold, except
    # in a palette whose accent is too near it.
    "chart-last-year": "#b5862e",
    # The unfilled part of a progress bar (the statistics, the follow-up).
    "chart-track": "#e4e7ec",
    # Campaign comparison's pledge bands, smallest pledges first. Each
    # band's label is ink on bands 1-4 and paper on bands 5-8, so the
    # dark scheme turns the ramp round: dark bands under light ink, bright
    # bands under dark paper. Band 7 is the accent in both schemes.
    "chart-band-1": "#bfe0d9",
    "chart-band-2": "#a1d1c7",
    "chart-band-3": "#7ebfb2",
    "chart-band-4": "#55a898",
    "chart-band-5": "#2b8273",
    "chart-band-6": "#1d7667",
    "chart-band-7": "#115e56",
    "chart-band-8": "#0a3f3a",
}

# The portal tokens a chart may draw in besides CHART_COLORS: its
# background, text, gridlines, axis lines and the comparison lines. Within
# these and CHART_COLORS, two tokens that differ in light differ in dark
# too, so a printed chart can turn each dark colour back into its light
# one (chart-v1.js; test_design_tokens.py checks it).
CHART_PORTAL_TOKENS = (
    "paper",
    "ink",
    "muted",
    "border",
    "control-border",
    "accent",
)

# The chart palette in the Admin dark scheme (#1264 slice 2), same keys.
# Lines, bars and markers keep 3:1 on --paper and the markers' names 4.5:1
# (test_design_tokens.py checks them).
DARK_CHART_COLORS = {
    "chart-blue": "#5fa8d6",
    "chart-orange": "#e5a158",
    "chart-navy": "#a9c1f2",
    "chart-blue-soft": "#244a62",
    "chart-marker": "#b3c0c5",
    "chart-last-year": "#d2a54e",
    "chart-track": "#3a4a51",
    "chart-band-1": "#173c38",
    "chart-band-2": "#1c4a45",
    "chart-band-3": "#215a53",
    "chart-band-4": "#276a61",
    "chart-band-5": "#3c9d8f",
    "chart-band-6": "#4aaea0",
    "chart-band-7": "#5cc0b2",
    "chart-band-8": "#86d5ca",
}

# Each portal token a chart draws in, as a custom property with its light
# and dark value: chart-v1.js names a specification's colours from it on a
# converted page, which declares no classic token (#2759). Teal's in every
# palette: a specification names its colours by teal's light values
# (``repaint``), and the page draws each in the family's token.
CHART_PORTAL_VALUES = {
    f"--{name}": [COLORS[name], DARK_COLORS[name]] for name in CHART_PORTAL_TOKENS
}

# Corner radii: panels and cards, then controls, notices and buttons.
RADII = {"radius": ".75rem", "radius-small": ".5rem"}

FONTS = {
    "serif": (
        '"Iowan Old Style", "Palatino Linotype", Palatino, "Book Antiqua", '
        "Georgia, serif"
    ),
    "mono": "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
}
# The portal's body text (the :root font shorthand). Mail programs ignore
# system-ui, so email starts from fonts every client has.
SANS = 'system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif'
EMAIL_SANS = "Arial, Helvetica, sans-serif"

# Button shape, shared by every variant: the portal's "button, .button" rule
# reads these custom properties.
BUTTON = {
    "button-border-width": "2px",
    "button-padding": ".6rem 1.25rem",
    "button-weight": "650",
    "button-min-height": "44px",
}

# The soft shadow under a panel; the maintenance page's card draws it too.
SHADOW = {"shadow": "0 1px 2px rgb(16 24 40 / 5%), 0 4px 16px rgb(16 24 40 / 6%)"}

# Section and card heading sizes (ui-conventions "Shared visual style"): a
# section heading (h2, a card fieldset's legend, a dialog's title), a
# subsection heading (h3, a notice's heading, a report email's heading) and
# the smaller title of a plain fieldset or a table card's caption. The h1
# page title has its own fluid size.
HEADINGS = {
    "heading-2": "1.3rem",
    "heading-3": "1.1rem",
    "card-heading": "1.05rem",
    "heading-weight": "650",
}

# Every custom property ui-v1.css declares on :root from this module.
CSS_PROPERTIES = {**COLORS, **RADII, **FONTS, **BUTTON, **SHADOW, **HEADINGS}

# The rem base for email, which has no root font size to inherit.
REM_PX = 16


def px(length):
    """A CSS length from this module ("2px", ".5rem") in whole email pixels."""
    if length.endswith("rem"):
        return round(float(length[:-3]) * REM_PX)
    if length.endswith("px"):
        return int(length[:-2])
    raise ValueError(f"not a px or rem length: {length!r}")


def hex6(color):
    """A colour token as six-digit hex, which older mail programs need."""
    digits = color.lstrip("#")
    if len(digits) == 3:
        digits = "".join(digit * 2 for digit in digits)
    return "#" + digits.lower()


# Colours only the pages' own sheets hold: the text on an accent button, and
# the tint behind a placeholder in the content editor, whose sheet is white
# in both schemes.
PAGE_COLORS = {"accent-on": "#ffffff", "placeholder-bg": "#dcebe8"}
DARK_PAGE_COLORS = {"accent-on": "#0b1f1c", "placeholder-bg": "#dcebe8"}


@dataclass(frozen=True, eq=False)
class Palette:
    """One of the colour palettes a parish can have (#3012).

    ``light`` and ``dark`` map every colour token to its value: COLORS,
    CHART_COLORS and PAGE_COLORS with this palette's own in their place.
    ``code`` names it in the code and the sheets' file names, ``name`` to
    people. Emails and files read only ``light``. Compared by identity, so
    it can key a cache.
    """

    code: str
    name: str
    light: dict = field(repr=False)
    dark: dict = field(repr=False)


# The tokens a palette sets, in the order ``_palette`` takes their values.
# Everything else stays as it is: the neutrals, the status colours and the
# other chart colours, which tell data apart and are not branding.
_ACCENTS = (
    *("accent", "accent-strong", "accent-soft"),
    *("accent-on", "selection", "accent-line"),
)
_BANDS = tuple(f"chart-band-{band}" for band in range(1, 9))


def _palette(code, name, *, light, dark, bands, dark_bands, placeholder, last_year=()):
    """A palette from its values, each argument a line of hex colours.

    A link is the accent (only teal's are blue). ``placeholder`` is one
    value for both schemes; ``last_year`` a light and a dark one, only where
    the accent is too near the gold.
    """

    def scheme(base, accents, ramp, last):
        """One scheme's tokens: ``base`` with the palette's in their place."""
        own = dict(zip(_ACCENTS, accents.split(), strict=True))
        own |= dict(zip(_BANDS, ramp.split(), strict=True))
        own |= {"link": own["accent"], "placeholder-bg": placeholder}
        return base | own | ({"chart-last-year": last} if last else {})

    year, dark_year = last_year or (None, None)
    return Palette(
        code,
        name,
        scheme(TEAL.light, light, bands, year),
        scheme(TEAL.dark, dark, dark_bands, dark_year),
    )


TEAL = Palette(
    "teal",
    "Teal",
    COLORS | CHART_COLORS | PAGE_COLORS,
    DARK_COLORS | DARK_CHART_COLORS | DARK_PAGE_COLORS,
)

# Every palette by its code, in the order they are offered (Administrator
# decision, 2026-12-25, #3012).
PALETTES = {
    palette.code: palette
    for palette in (
        TEAL,
        _palette(
            "blue",
            "Deep blue",
            light="#21458b #17346c #e7edf8 #ffffff #d4e0f6 #c1d0ec",
            dark="#85a9ec #a3c2f8 #243453 #131a25 #374f7a #445e8f",
            bands="#c7d9f9 #adc6f4 #90b1ec #6f96dd #4a6fb3 #3d60a2 #21458b #152f60",
            dark_bands="#243453 #31415f #3b4f73 #465d88 #6d90ce #7a9ee0 #85a9ec "
            "#a3c2f8",
            placeholder="#dee7f7",
        ),
        _palette(
            "burgundy",
            "Burgundy",
            light="#701c3c #55122c #f1eaef #ffffff #e9d8e4 #dcc7d5",
            dark="#dcacc5 #efc7dc #422d3c #22151c #63445a #75516a",
            bands="#f5cbd5 #edb3c2 #e297ab #d07791 #a5516b #94435d #701c3c #4b1127",
            dark_bands="#422d3c #4f3a45 #604654 #715363 #ad8098 #bd8ea7 #dcacc5 "
            "#efc7dc",
            placeholder="#ede1ea",
        ),
        _palette(
            "green",
            "Forest green",
            light="#2f5619 #234211 #ebeee0 #ffffff #dce1c7 #ccd2b1",
            dark="#abc58a #c6dcac #333820 #161c10 #4d5430 #5b633b",
            bands="#cae0c0 #b1d0a3 #95be83 #76a75e #507f37 #427029 #2f5619 #203b11",
            dark_bands="#333820 #3a462c #475535 #53643e #819a63 #8fa96f #abc58a "
            "#c6dcac",
            placeholder="#e4e8d4",
        ),
        _palette(
            "purple",
            "Purple",
            light="#5f308f #492470 #efebf7 #ffffff #e4dbf3 #d5c9e7",
            dark="#bf9ee8 #d4baf6 #3b2d4d #1c1723 #594472 #695285",
            bands="#ded1f3 #cebbec #bca2e1 #a585d1 #7e5ea7 #6f5096 #5f308f #422264",
            dark_bands="#3b2d4d #48395b #57456e #675282 #9e7fc5 #ad8dd6 #bf9ee8 "
            "#d4baf6",
            placeholder="#eae3f5",
        ),
        _palette(
            "brown",
            "Bronze brown",
            light="#573e27 #422d1b #f3ece6 #ffffff #ebddd1 #deccbe",
            dark="#c9b195 #decab3 #3d3328 #1d1813 #5b4d3c #6b5c49",
            bands="#e4d5c8 #d7c1ae #c7aa92 #b28f72 #89694c #7a5a3f #573e27 #3a2819",
            dark_bands="#3d3328 #4a3f33 #5a4d3d #6a5a48 #a28c71 #b19a7e #c9b195 "
            "#decab3",
            placeholder="#efe5dc",
            last_year=("#3a6ea5", "#7fb2e5"),
        ),
    )
}


def palette_for(code):
    """The palette with ``code``; teal when none, or none known, is chosen."""
    return PALETTES.get(code, TEAL)


# A request or a worker task lends a zero-argument callable that returns the
# parish's palette code, as it lends the date format (``web/dates.py``): it
# is only called when something looks up a colour. Everything else, such as a
# command, draws in teal; a mail helper is told by its request
# (``mail_layout.palette_field``).
_lent = ContextVar("stewardship_palette", default=None)


def use_palette(resolver):
    """Install a lazy palette resolver for this context; returns a reset token."""
    return _lent.set(resolver)


def reset_palette(token):
    """Undo :func:`use_palette`, so one task's palette never colours the next's."""
    _lent.reset(token)


@contextmanager
def using_palette(code):
    """Draw in the palette with ``code`` for the duration of a block."""
    token = use_palette(lambda: code)
    try:
        yield
    finally:
        reset_palette(token)


def current_palette():
    """The palette to draw in: teal when none is lent."""
    resolver = _lent.get()
    return palette_for(resolver() if resolver is not None else None)


_HEX = re.compile(r"#(?:[0-9a-fA-F]{3}){1,2}")


def repaint(spec, palette):
    """A chart specification's JSON with its colours in ``palette``.

    A specification names each colour by teal's light value, whatever the
    palette: one saved with a sent report is still drawn in the colours of
    the day, on the page by ``chart-v1.js`` from the style sheets and in an
    email's image by this. Two tokens a chart may draw in that share a teal
    value share their value in every palette (tested).
    """
    values = {
        hex6(TEAL.light[name]): hex6(palette.light[name])
        for name in (*CHART_COLORS, *CHART_PORTAL_TOKENS)
        if TEAL.light[name] != palette.light[name]
    }

    def paint(value):
        """``value`` with every colour in it replaced; ``spec`` is not touched."""
        if isinstance(value, dict):
            return {key: paint(part) for key, part in value.items()}
        if isinstance(value, list):
            return [paint(part) for part in value]
        if isinstance(value, str) and _HEX.fullmatch(value):
            return values.get(hex6(value), value)
        return value

    return paint(spec) if values else spec
