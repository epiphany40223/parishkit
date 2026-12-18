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

Only add a token when two places need the same value. Every text and
background pair must keep WCAG AA contrast (see the note at the top of
``ui-v1.css``); re-check it when changing a colour.
"""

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
# line, the gold, the ink) read the tokens above.
CHART_COLORS = {
    # The bar and first series colour; the second and third series.
    "chart-blue": "#26658b",
    "chart-orange": "#8a4f00",
    "chart-navy": "#173d70",
    # The Participation panels' bar fill, outlined in chart-blue.
    "chart-blue-soft": "#9ecae1",
    # The response activity chart's send markers and their names.
    "chart-marker": "#555555",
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
    "gold",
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
# converted page, which declares no classic token (#2759).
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
