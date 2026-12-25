"""The shared button: one definition, a portal rendering and an email rendering.

Portal templates use the ``{% button %}`` tag (templatetags/stewardship.py),
which renders a ``<button>`` (or, with ``href``, a link styled as one) with
the stylesheet's classes; ``test_button_guard.py`` keeps templates on it. It
names the classic classes and the family's (parishkit.css) at once, from
when a partial had to work on a classic and a converted page alike (#2615;
the classic Admin pages went with #3076).
Emails cannot load the stylesheet, so :func:`email_button` builds the same
button from the design tokens with inline styles (#732).

In the parish's own text a paragraph that holds only one bold link is a
button (#3357). :func:`draw_buttons` is the one rule of which paragraphs
those are: an email draws each as the email button (``mail_layout``), and a
page as the portal's (:func:`page_buttons`).
"""

import re
from html import escape, unescape
from urllib.parse import urlsplit

from .design_tokens import BUTTON, EMAIL_SANS, RADII, current_palette, hex6, px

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

# The family's classes for each variant (parishkit.css).
#
# Buttons a script builds do not come through here, so they get no family
# class, and the button guard keeps every classic script from naming one.
# The page conversions (#2420, A1 on) give these the family's classes as
# their page converts:
# - ui-v1.js, offerAgain: a review step's offer to run again, such as
#   "Email them now" (link-button)
# - calendar-v1.js, moveButton (calendar-move)
# (report-email-editor-v1.js's chip Remove took them when New and Edit
# report email converted, #2771.)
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
OWN_LOOKS = {"health-toggle", "recipient-link", "tip-toggle"}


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


def _email_colors(variant, palette):
    """(background, text) for an email button variant."""
    accent, paper = (hex6(palette.light[name]) for name in ("accent", "paper"))
    if variant == "primary":
        return accent, paper
    if variant == "secondary":
        return paper, accent
    raise ValueError(f"unknown email button variant: {variant!r}")


# The email button's outer table: space above and below, and separate
# borders so the cell's rounded corners draw.
EMAIL_TABLE_STYLE = "border-collapse:separate;margin:24px 0;"


def email_button_styles(variant="primary", palette=None):
    """(bgcolor, cell style, link style) of one email button variant.

    The report validators (``report_markup``) admit exactly these values, so
    they are built here once rather than copied; they name each ``palette``,
    which is otherwise the current one.
    """
    palette = palette or current_palette()
    background, text = _email_colors(variant, palette)
    accent = hex6(palette.light["accent"])
    border = f"{BUTTON['button-border-width']} solid {accent}"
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


def _opens(href):
    """Whether an address opens by itself, wherever it is read.

    A web address needs its host too: "https:foo" and "http:///x" parse with
    an http(s) scheme but are not absolute addresses any mail program opens.
    """
    try:
        parts = urlsplit(href)
        web = parts.scheme in ("https", "http") and bool(parts.hostname)
    except ValueError:
        return False
    return web or (parts.scheme in ("mailto", "tel") and bool(parts.path.strip()))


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
    if not _opens(href):
        raise ValueError("an email button needs a web, email or phone address")
    background, cell, link = email_button_styles(variant)
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        f'style="{EMAIL_TABLE_STYLE}"><tbody><tr>'
        f'<td bgcolor="{background}" style="{cell}">'
        f'<a href="{escape(href)}" style="{link}" rel="noopener noreferrer">'
        f"{escape(label, quote=False)}</a>"
        "</td></tr></tbody></table>"
    )


# A paragraph that holds only one bold link, in the sanitizer's canonical form:
# what the editor's Button tool writes, and the default invitation's and
# reminder's link to the Family's form. A link among other words never matches,
# nor does one with a title. Spaces at the edges of the paragraph or of the
# bold mean nothing in HTML. An Admin sample may hold its marks
# (content_forms) round the words.
# content-editor-v1.js (buttonLink) draws the same paragraphs while editing.
_BUTTON_PARAGRAPH = re.compile(
    r'<p>[ \t\r\n]*<strong>[ \t\r\n]*<a href="([^"]*)" rel="noopener noreferrer">'
    r"((?:[^<]|</?mark\b[^>]*>)+)</a>[ \t\r\n]*</strong>[ \t\r\n]*</p>"
)
_MARK = re.compile(r"</?mark\b[^>]*>")


def draw_buttons(html, draw):
    """Sanitized text with each button's paragraph replaced by ``draw``'s.

    ``draw(label, href)`` gets the link's words, as HTML, and its address, as
    text, and returns the markup to put in the paragraph's place, or None to
    leave it a bold link. One whose words are only spaces, which would draw an
    empty coloured box, is left so without asking.
    """

    def button(match):
        label, href = match[2], unescape(match[1])
        words = unescape(_MARK.sub("", label)).strip()
        return (words and draw(label, href)) or match[0]

    return _BUTTON_PARAGRAPH.sub(button, html)


def page_buttons(html):
    """Sanitized page text, as a page shows it: its buttons drawn (#3357).

    Each is a link in the portal's primary look; ``btn-wrap`` lets its words,
    which are the parish's own, wrap inside it. Only for a copy that is
    shown, like the email button: stored content never holds it, and the
    sanitizer would drop the class. A page may lead to its own site by path
    ({{ family_url }}), which an email can't.
    """
    classes = portal_classes("primary", "btn-wrap", link=True)

    def draw(label, href):
        if not _opens(href) and not re.match(r"/(?![/\\])", href):
            return None
        return (
            f'<p><a class="{classes}" href="{escape(href)}" '
            f'rel="noopener noreferrer"><span>{label}</span></a></p>'
        )

    return draw_buttons(html, draw)
