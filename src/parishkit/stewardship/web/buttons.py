"""The shared button: one definition, a portal rendering and an email rendering.

Portal templates use the ``{% button %}`` tag (templatetags/stewardship.py),
which renders a ``<button>`` (or, with ``href``, a link styled as one) with
the stylesheet's classes; ``test_button_guard.py`` keeps templates on it. It
names the classic classes (ui-v1.css) and the family's (parishkit.css) at
once, so a partial works on a classic and a converted page alike (#2615).
Emails cannot load the stylesheet, so :func:`email_button` builds the same
button from the design tokens with inline styles (#732).
"""

from html import escape
from urllib.parse import urlsplit

from .design_tokens import BUTTON, COLORS, EMAIL_SANS, RADII, hex6, px

# Each variant's portal class. A primary <button> needs no class: the
# stylesheet styles every button as primary unless a class says otherwise.
VARIANTS = {
    "primary": "",
    "secondary": "button-secondary",
    "large": "button-large",
    "link": "link-button",
}
# A link styled as a button always carries "button"; it cannot look like a
# plain link (use a plain <a> for that).
LINK_VARIANTS = {"primary", "secondary", "large"}

# The family's classes for each variant. ui-v1.css has no rule for any of
# them, so a classic page draws its buttons as before.
#
# Buttons a script builds do not come through here, so they get no family
# class, and the button guard keeps every classic script from naming one.
# The page conversions (#2420, A1 on) give these the family's classes as
# their page converts:
# - ui-v1.js, offerAgain: a review step's offer to run again, such as
#   "Email them now" (link-button)
# - ui-v1.js, StewardshipToggletip.create (toggletip-button, a look of its
#   own, like the server-drawn toggletip)
# - calendar-v1.js, moveButton (calendar-move)
# - report-email-editor-v1.js, a recipient chip's Remove (button-secondary)
FAMILY_VARIANTS = {
    "primary": "btn btn-primary",
    "secondary": "btn",
    "large": "btn btn-primary",
    "link": "btn btn-quiet",
}
# The extra classes that name another family button, whatever the variant.
FAMILY_EXTRAS = {
    "button-danger": "btn btn-danger",
    "icon-button": "btn btn-icon",
}
# The extra classes that only change a button's size.
FAMILY_SIZES = {"button-small": "btn-sm"}
# Controls drawn in a look of their own, never as portal buttons.
OWN_LOOKS = {"health-toggle", "recipient-link", "toggletip-button"}


def family_classes(variant, extra=()):
    """The family's class names for one button, from its variant and extras."""
    if OWN_LOOKS.intersection(extra):
        return []
    named = [FAMILY_EXTRAS[name] for name in extra if name in FAMILY_EXTRAS]
    look = named[0] if named else FAMILY_VARIANTS[variant]
    sizes = [FAMILY_SIZES[name] for name in extra if name in FAMILY_SIZES]
    return [*look.split(), *sizes]


def portal_classes(variant, extra="", *, link=False):
    """The class attribute value for one portal button.

    The classic classes come first: the variant's, then ``extra``, which
    holds a template's own classes (layout hooks such as ``sort-link``).
    The family's follow. A <button> never gains the ``button`` class, which
    would raise the classic rules' specificity.
    """
    if variant not in (LINK_VARIANTS if link else VARIANTS):
        raise ValueError(f"unknown button variant: {variant!r}")
    extras = str(extra or "").split()
    names = ["button"] if link else []
    names += [VARIANTS[variant], *extras, *family_classes(variant, extras)]
    return " ".join(name for name in names if name)


def _email_colors(variant):
    """(background, text) for an email button variant."""
    if variant == "primary":
        return hex6(COLORS["accent"]), hex6(COLORS["paper"])
    if variant == "secondary":
        return hex6(COLORS["paper"]), hex6(COLORS["accent"])
    raise ValueError(f"unknown email button variant: {variant!r}")


# The email button's outer table: space above and below, and separate
# borders so the cell's rounded corners draw.
EMAIL_TABLE_STYLE = "border-collapse:separate;margin:24px 0;"


def email_button_styles(variant="primary"):
    """(bgcolor, cell style, link style) of one email button variant.

    The report validators (``report_markup``) admit exactly these values, so
    they are built here once rather than copied.
    """
    background, text = _email_colors(variant)
    border = f"{BUTTON['button-border-width']} solid {hex6(COLORS['accent'])}"
    radius = f"{px(RADII['radius-small'])}px"
    block, inline = (f"{px(part)}px" for part in BUTTON["button-padding"].split())
    # The 44px minimum height: two borders, two paddings and the line.
    line = px(BUTTON["button-min-height"]) - 2 * (
        px(block) + px(BUTTON["button-border-width"])
    )
    cell = (
        f"background-color:{background};border:{border};border-radius:{radius};"
        f"mso-padding-alt:{block} {inline};"
    )
    link = (
        f"display:inline-block;padding:{block} {inline};color:{text};"
        f"font-family:{EMAIL_SANS};font-size:{px('1rem')}px;font-weight:bold;"
        f"line-height:{line}px;text-decoration:none;border-radius:{radius};"
    )
    return background, cell, link


def email_button(label, href, *, variant="primary"):
    """One bulletproof email button: a link in a one-cell presentation table.

    Mail programs keep inline styles only, so every value is inlined from
    the design tokens. The cell carries the colour, border and corner radius
    (``bgcolor`` too, for clients that drop CSS backgrounds) and
    ``mso-padding-alt`` gives Outlook for Windows, which ignores padding on
    links, the same size; there the corners are square but the button keeps
    its colour, size and real-text label. There is no VML: its fixed pixel
    width cannot fit a label of unknown length. The label is real text, so
    the button reads with images off, and the light-on-dark (or dark-on-
    light) pair stays legible when a dark mode inverts both colours.

    The markup is already in the HTML sanitizer's canonical form (an explicit
    ``<tbody>`` and the ``rel`` it adds to links), so a validator that
    re-sanitizes a compiled email and requires it unchanged admits it.
    """
    parts = urlsplit(href)
    # A host is required too: "https:foo" and "http:///x" parse with an
    # http(s) scheme but are not absolute addresses any mail program opens.
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError("an email button must link to an absolute http(s) address")
    background, cell, link = email_button_styles(variant)
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        f'style="{EMAIL_TABLE_STYLE}"><tbody><tr>'
        f'<td bgcolor="{background}" style="{cell}">'
        f'<a href="{escape(href)}" style="{link}" rel="noopener noreferrer">'
        f"{escape(label, quote=False)}</a>"
        "</td></tr></tbody></table>"
    )
