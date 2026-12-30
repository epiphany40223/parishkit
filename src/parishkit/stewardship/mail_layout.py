"""The one email-client-safe HTML document around every stewardship email.

Stored and rendered email bodies are sanitized fragments with bare tags. On
their own they display in each mail program's default (often serif, full
width) style. Senders wrap the finished, already sanitized fragment here, just
before MIME construction, so authored content is never re-interpreted and the
retained content, digests and canonical checks stay unchanged.

Mail programs support CSS unevenly: Gmail keeps only a <style> block in the
head and Outlook for Windows ignores max-width, so the layout uses a centered
presentation table (with an Outlook-only fixed-width table), inline styles on
the container and on each bare sanitized tag, and a matching <style> block.

Every email, Admin and Family alike, uses the Admin portal's colours and
shapes from the shared design tokens (:data:`SHARED`, #732). Family mail also
draws its buttons, each a paragraph holding only one bold link, as the
shared email button (:func:`web.buttons.email_button`). Every sender says
whether it sends Family mail, so a new Family-facing sender cannot lose that
button by default.
"""

import re
from dataclasses import dataclass, replace
from html import escape, unescape

from .web.buttons import draw_buttons, email_button
from .web.design_tokens import (
    COLORS,
    EMAIL_SANS,
    PALETTES,
    RADII,
    TEAL,
    current_palette,
    hex6,
    px,
    use_palette,
)

FONT = EMAIL_SANS


@dataclass(frozen=True)
class Look:
    """The colours and shapes one email look inlines (all six-digit hex)."""

    text: str
    page: str
    card_border: str
    card_radius: str
    heading: str
    link: str
    quote_rule: str
    quote_text: str
    notice: str

    def tag_styles(self):
        """Inline styles for the bare tags that sanitized content contains.

        A word wider than a phone, such as the sign-in address in enlarged
        text, breaks instead of widening the whole email (#4199). That is on
        the paragraphs and list items, never on the whole body, where it would
        let a report's table break the words in its cells. Programs that drop
        the rule are helped by the card of Family mail (``_fixed``).
        """
        return {
            "p": "margin:0 0 16px;overflow-wrap:anywhere;",
            "h2": (
                "margin:24px 0 12px;font-size:20px;line-height:1.3;"
                f"color:{self.heading};"
            ),
            "h3": (
                "margin:20px 0 8px;font-size:17px;line-height:1.35;"
                f"color:{self.heading};"
            ),
            "ul": "margin:0 0 16px;padding:0 0 0 24px;",
            "ol": "margin:0 0 16px;padding:0 0 0 24px;",
            "li": "margin:0 0 6px;overflow-wrap:anywhere;",
            "blockquote": (
                f"margin:0 0 16px;padding:0 0 0 14px;border-left:3px solid "
                f"{self.quote_rule};color:{self.quote_text};"
            ),
        }

    def link_style(self):
        """The inline style of every link that has none of its own."""
        return f"color:{self.link};text-decoration:underline;"


def _token(name):
    """One design-token colour as the six-digit hex older mail programs need."""
    return hex6(COLORS[name])


# Every email in teal: the portal's ink, page, panel border and corner radius,
# link colour and warning notice (the portal's .notice, with its thicker
# leading edge), all from web/design_tokens.py.
SHARED = Look(
    text=_token("ink"),
    page=_token("page"),
    card_border=_token("border"),
    card_radius=f"{px(RADII['radius'])}px",
    heading=_token("ink"),
    link=_token("link"),
    quote_rule=_token("border"),
    quote_text=_token("muted"),
    notice=(
        f"background-color:{_token('warning-bg')};"
        f"border:1px solid {_token('warning-border')};"
        f"border-left-width:{px('.35rem')}px;"
        f"border-radius:{px(RADII['radius-small'])}px;"
        f"padding:8px 12px;font-size:14px;line-height:1.4;"
        f"color:{_token('warning-ink')};"
    ),
)


def current_look():
    """The shared look in the current palette (#3012), which sets only the links."""
    return replace(SHARED, link=hex6(current_palette().light["link"]))


def palette_field():
    """The mail helper request's field for the current palette (#3012).

    ``email_document`` runs in the mail helper, a process of its own, which
    a palette lent to this task doesn't reach. Teal, the default, adds no
    field, so its requests are exactly as before.
    """
    palette = current_palette()
    return {} if palette is TEAL else {"palette": palette.code}


def take_palette(request):
    """Draw a mail helper's next message in the palette its request names.

    Never reset: a helper process only draws the messages it is sent, one at
    a time, and each request sets it again.
    """
    code = request.get("palette", TEAL.code)
    if type(code) is not str or code not in PALETTES:
        raise ValueError("Invalid private delivery palette.")
    use_palette(lambda: code)


# The shared look's styles under their established names.
TAG_STYLES = SHARED.tag_styles()
LINK_STYLE = SHARED.link_style()
NOTICE_STYLE = SHARED.notice
_BARE_TAG = re.compile("<(" + "|".join(TAG_STYLES) + ")>")
_UNSTYLED_LINK = re.compile(r"<a (?![^>]*\bstyle=)")
# Hosted images (#346) fit narrow phone mail clients; the campaign banner
# already carries its own style.
_UNSTYLED_IMAGE = re.compile(
    r'<img (?=[^>]*\bsrc="[^"]*/files/[A-Za-z0-9_-]{43}")(?![^>]*\bstyle=)'
)
IMAGE_STYLE = "max-width:100%;height:auto;border:0;"
# The campaign banner (web.content.email_banner) can be a transparent picture
# with dark lettering, which vanishes when a mail program's dark mode darkens
# the card behind it (#4093). So the picture gets the card's own white, which
# nobody sees in light mode. It is given twice: many programs darken a
# background colour but leave a background image alone, and a gradient of one
# colour is one. The gradient must be in the ``background`` shorthand, never
# ``background-image``, which Gmail for Android is reported to break inline
# (github.com/hteumeuleu/email-bugs, issue 135), and must come last: a program
# that can't read it then keeps the colour. One that ignores or darkens both
# draws as before; Outlook for Windows draws no gradient. With pictures
# blocked, a program that lightens text may show the banner's words white on
# this white; the rest of the email stays readable. It is added here, not in
# email_banner(), so stored emails and the check of their banner
# (web.content.without_email_banner) stay as they are.
_BANNER = re.compile(
    r'(<img src="https://[^"]*/branding/[^"]*"[^>]*'
    r' style="display:block;width:100%;[^">]*)(">)'
)
BANNER_GROUND = ";background-color:#ffffff;background:linear-gradient(#ffffff,#ffffff)"
# The mandatory Testing banner that routing prepends to retained Family,
# receipt and digest mail (and that the database checks), shown as a notice.
_TEST_BANNER = re.compile(r"\A<h2>TEST</h2><p>([^<]*)</p>")


def _buttons(html):
    """Draw each button's paragraph (``draw_buttons``) as the email button.

    The label and link are the sanitized content's own, unescaped once
    because email_button() escapes them again; nothing else in the body
    changes. A link email_button() refuses (no host) stays a plain link.
    """

    def button(label, href):
        try:
            return email_button(unescape(label), href)
        except ValueError:
            return None

    return draw_buttons(html, button)


def _style_block(look):
    """The <style> block for mail programs that keep one, matching the inline styles."""
    return (
        f"body{{margin:0;padding:0;background-color:{look.page};}}"
        f".pk-body{{font-family:{FONT};font-size:16px;line-height:1.5;color:{look.text};}}"
        ".pk-body p{margin:0 0 16px;}"
        ".pk-body h2{margin:24px 0 12px;font-size:20px;line-height:1.3;}"
        ".pk-body h3{margin:20px 0 8px;font-size:17px;line-height:1.35;}"
        ".pk-body ul,.pk-body ol{margin:0 0 16px;padding:0 0 0 24px;}"
        ".pk-body li{margin:0 0 6px;}"
        f".pk-body a{{color:{look.link};text-decoration:underline;}}"
        ".pk-body img{max-width:100%;height:auto;border:0;}"
        "@media only screen and (max-width:620px){"
        ".pk-card{padding:20px 16px !important;}"
        # The report emails' desktop rows restack for a phone (#1844), only
        # in mail programs that keep this block: a Campaign totals label
        # goes above its bar and value, and a day's date moves from its
        # own column to a row above that day's values (report_markup's
        # REPORT_CLASSES). Elsewhere the desktop layout shows.
        ".pk-stack{display:block !important;width:auto !important;"
        "padding-bottom:0 !important;white-space:normal !important;}"
        ".pk-wrap{white-space:normal !important;}"
        ".pk-wide{display:none !important;}"
        ".pk-narrow{display:table-row !important;}}"
    )


def _styled(html, look):
    """Add the inline style of each bare sanitized tag, unstyled link and image,
    and the banner's light ground."""
    styles = look.tag_styles()
    html = _BARE_TAG.sub(lambda match: f'<{match[1]} style="{styles[match[1]]}">', html)
    html = _UNSTYLED_IMAGE.sub(f'<img style="{IMAGE_STYLE}" ', html)
    html = _BANNER.sub(rf"\1{BANNER_GROUND}\2", html, count=1)
    return _UNSTYLED_LINK.sub(f'<a style="{look.link_style()}" ', html)


def notice_html(text):
    """One small line, in the shared warning style, at the top of a test message."""
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'border="0" style="margin:0 0 20px;"><tr><td style="'
        + SHARED.notice
        + '">'
        + escape(text, quote=False)
        + "</td></tr></table>"
    )


# Family and operational mail keep the common 600px column. The Admin report
# emails are read at a desk and lead with charts and bars, so they use this
# desktop width instead (#720); a narrower window still shrinks them to fit.
REPORT_WIDTH = 960


def _fixed(card):
    """Family mail's card, whose width never comes from its longest word (#4304).

    By "Can I email", Gmail, Outlook.com, Outlook's phone apps and Yahoo ignore
    ``overflow-wrap``, so there a long address still widened the card, and with
    it the email. A table of fixed columns takes the window's width instead, and
    the older ``word-wrap``, which everything in the card inherits, breaks the
    address. Gmail sets that itself; Outlook.com, Outlook for iPhone and Yahoo
    on the web know it, but Outlook for Android doesn't. Admin mail gets neither:
    a report's columns need the width of their words.

    Outlook for Windows reads the first tag, which is as it was, so nothing can
    change there: it is said to ignore both rules, and has a table of a fixed
    width around the card already. Every other program reads the second.
    """
    fixed = card.replace(
        'style="', 'style="table-layout:fixed;word-wrap:break-word;', 1
    )
    return f"<!--[if mso]>{card}<![endif]--><!--[if !mso]><!-->{fixed}<!--<![endif]-->"


def email_document(html, *, family, notice=None, width=600):
    """Return the complete HTML part for one already sanitized email body.

    ``width`` is the column's largest width in CSS pixels, and Outlook for
    Windows' fixed width. ``notice`` is plain text for a small test notice
    above the content. A
    leading routed Testing banner (``<h2>TEST</h2><p>…</p>``) becomes that
    notice instead of a large heading. Every email uses the shared design
    tokens (:data:`SHARED`). ``family`` is required: True for Family mail
    and its readiness and test-send samples, whose buttons' paragraphs
    become the shared email button and whose card has fixed columns
    (:func:`_fixed`), and False for Admin mail, which is left as compiled. The
    plain-text alternative is built separately by each sender and is not
    affected.
    """
    look = current_look()
    if family:
        html = _buttons(html)
    banner = _TEST_BANNER.match(html)
    if banner is not None:
        html = html[banner.end() :]
        notice = unescape(banner[1]) if notice is None else notice
    top = notice_html(notice) if notice else ""
    card = (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'border="0" style="max-width:{width}px;background-color:#ffffff;'
        f"border:1px solid {look.card_border};border-radius:{look.card_radius};"
        '">'
    )
    if family:
        card = _fixed(card)
    return (
        "<!DOCTYPE html>"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="x-apple-disable-message-reformatting">'
        f"<style>{_style_block(look)}</style></head>"
        f'<body style="margin:0;padding:0;background-color:{look.page};">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'border="0" style="background-color:{look.page};"><tr>'
        '<td align="center" style="padding:24px 12px;">'
        # Outlook for Windows ignores max-width; fix its width instead.
        f'<!--[if mso]><table role="presentation" width="{width}" cellpadding="0" '
        'cellspacing="0" border="0"><tr><td><![endif]-->' + card + "<tr>"
        '<td class="pk-body pk-card" style="padding:28px 32px;text-align:left;'
        f"font-family:{FONT};font-size:16px;line-height:1.5;color:{look.text};"
        '">' + top + _styled(html, look) + "</td></tr></table>"
        "<!--[if mso]></td></tr></table><![endif]-->"
        "</td></tr></table></body></html>"
    )
