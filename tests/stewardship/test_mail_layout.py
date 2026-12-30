"""The shared email document around sanitized stewardship email bodies."""

import re
from uuid import uuid4

import pytest

from parishkit.stewardship.family_delivery import FamilyDeliveryMail
from parishkit.stewardship.mail_layout import (
    BANNER_GROUND,
    FONT,
    LINK_STYLE,
    NOTICE_STYLE,
    REPORT_WIDTH,
    SHARED,
    TAG_STYLES,
    email_document,
)
from parishkit.stewardship.web.buttons import email_button
from parishkit.stewardship.web.content import email_banner, prepare_content
from parishkit.stewardship.web.design_tokens import COLORS, PALETTES, using_palette

BODY = prepare_content(
    "<h2>Welcome</h2><p>Dear Alex,</p><ul><li>One</li></ul>"
    '<p><a href="https://example.org/">Begin</a></p><blockquote>Q</blockquote>'
)
# Family mail's colours before #732, which no email uses any more.
OLD_FAMILY = ("#1f2933", "#f4f5f7", "#e4e7ec", "#111827", "#1a56db", "#fff8db")


def test_document_is_a_complete_centered_readable_page():
    """Charset, font stack, size, line height and a 600px centered container."""
    page = email_document(BODY.html, family=False)
    assert page.startswith("<!DOCTYPE html>")
    assert '<meta charset="utf-8">' in page
    assert f"font-family:{FONT};font-size:16px;line-height:1.5;" in page
    assert "max-width:600px" in page and 'align="center"' in page
    assert '<table role="presentation" width="600"' in page  # Outlook width
    assert page.endswith("</body></html>")
    assert "<style>" in page and ".pk-body p{margin:0 0 16px;}" in page


@pytest.mark.parametrize("family", [False, True])
def test_a_long_address_breaks_in_words_but_never_in_a_report_table(family):
    """Paragraphs and list items break a word wider than the phone (#4199); the
    body and a table's cells don't, so a report's columns keep their width."""
    table = "<table><tr><td>Extraordinary Ministers</td></tr></table>"
    page = email_document(BODY.html + table, family=family)
    wraps = re.findall(r'<(\w+)[^>]*style="[^"]*overflow-wrap:anywhere', page)
    assert set(wraps) == {"p", "li"}
    assert table in page


def as_outlook(page):
    """The page as Outlook for Windows reads it: with its own part of each
    conditional comment and without the part for every other program."""
    page = re.sub(r"<!--\[if !mso\]><!-->.*?<!--<!\[endif\]-->", "", page, flags=re.S)
    return re.sub(r"<!--\[if mso\]>(.*?)<!\[endif\]-->", r"\1", page, flags=re.S)


def as_others(page):
    """The page as every other mail program reads it: comments mean nothing."""
    return re.sub(r"<!--.*?-->", "", page, flags=re.S)


FIXED = "table-layout:fixed;word-wrap:break-word;"
CARD = (
    '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
    'border="0" style="{}max-width:{}px;background-color:#ffffff;'
    f"border:1px solid {SHARED.card_border};border-radius:{SHARED.card_radius};"
    '"><tr><td class="pk-body pk-card"'
)


@pytest.mark.parametrize("width", [600, REPORT_WIDTH])
def test_only_family_mail_has_a_card_of_fixed_columns(width):
    """Many programs ignore ``overflow-wrap`` (#4304), so Family mail's card takes
    its width from the window, not from its longest word, and lets every part of
    the text break one. Admin mail's stays as it was, since a report's columns
    need the width of their words."""
    family, admin = (
        email_document(BODY.html, family=family, width=width)
        for family in (True, False)
    )
    assert CARD.format(FIXED, width) in as_others(family)
    assert as_others(family).replace(FIXED, "") == as_others(admin)
    # Every other byte of an Admin email is outside the card's opening tag.
    assert not re.search(r"table-layout|word-wrap|\[if !mso\]", admin)
    outlook = '<!--[if mso]><table role="presentation" width="{}" cellpadding="0" '
    assert (
        outlook.format(width) + 'cellspacing="0" border="0"><tr><td><![endif]-->'
        f"{CARD.format('', width)}" in admin
    )


def test_outlook_for_windows_gets_family_mails_card_as_before():
    """It ignores both rules, and has a table of 600 pixels around the card, so it
    reads the tag it always did."""
    page = as_outlook(email_document(BODY.html, family=True))
    assert page == as_outlook(email_document(BODY.html, family=False))
    assert page.count("<table") == page.count("</table>") == 3
    assert "<!--" not in page and "table-layout" not in page


def test_report_mail_uses_the_wider_desktop_column():
    """Admin report emails are desktop-first (#720); Outlook gets the same width."""
    page = email_document(BODY.html, family=False, width=REPORT_WIDTH)
    assert REPORT_WIDTH == 960
    assert "max-width:960px" in page and "max-width:600px" not in page
    assert '<table role="presentation" width="960"' in page


@pytest.mark.parametrize("family", [False, True])
def test_bare_sanitized_tags_get_inline_styles_and_text_is_unchanged(family):
    """Mail programs that drop <style> still show spacing, sizes and links."""
    page = email_document(BODY.html, family=family)
    for tag in ("p", "h2", "ul", "li", "blockquote"):
        assert f'<{tag} style="{TAG_STYLES[tag]}">' in page
        assert f"<{tag}>" not in page
    assert f'<a style="{LINK_STYLE}" href="https://example.org/"' in page
    for words in ("Welcome", "Dear Alex,", "One", "Begin", ">Q<"):
        assert words in page


@pytest.mark.parametrize("family", [False, True])
def test_every_email_uses_the_portal_design_tokens(family):
    """Admin and Family mail share the portal's colours and shapes (#732)."""
    assert SHARED.text == SHARED.heading == COLORS["ink"]
    assert SHARED.page == COLORS["page"] and SHARED.link == COLORS["link"]
    assert SHARED.card_border == COLORS["border"] and SHARED.card_radius == "12px"
    assert SHARED.quote_text == COLORS["muted"]
    assert (SHARED.tag_styles(), SHARED.link_style()) == (TAG_STYLES, LINK_STYLE)
    # The portal's warning notice: its colours, thick leading edge and radius.
    assert SHARED.notice == NOTICE_STYLE
    assert SHARED.notice.startswith(
        f"background-color:{COLORS['warning-bg']};"
        f"border:1px solid {COLORS['warning-border']};"
        "border-left-width:6px;border-radius:8px;"
    )
    assert f"color:{COLORS['warning-ink']};" in SHARED.notice
    page = email_document("<h2>TEST</h2><p>Routed.</p>" + BODY.html, family=family)
    assert not [colour for colour in OLD_FAMILY if colour in page]
    assert f"background-color:{COLORS['page']};" in page


CTA = prepare_content(
    '<p>Dear Alex,</p><p><strong><a href="https://example.org/f?a=1&amp;b=2">'
    "Begin your household’s renewal &amp; more</a></strong></p>"
    '<p>Or <a href="https://example.org/give">please click here</a>.</p>'
    '<p><a href="https://example.org/plain">A plain standalone link</a></p>'
).html


def test_family_call_to_action_is_the_shared_email_button():
    """A paragraph holding only one bold link becomes email_button() (#732)."""
    page = email_document(CTA, family=True)
    button = email_button(
        "Begin your household’s renewal & more", "https://example.org/f?a=1&b=2"
    )
    assert button in page
    assert page.count('<table role="presentation" cellpadding') == 1
    # The words and link are the content's own; inline and plain links stay.
    assert "Begin your household’s renewal &amp; more</a>" in page
    assert 'href="https://example.org/f?a=1&amp;b=2"' in page
    assert f'<a style="{LINK_STYLE}" href="https://example.org/give"' in page
    assert f'<a style="{LINK_STYLE}" href="https://example.org/plain"' in page


def test_admin_mail_keeps_bold_links_as_links():
    """Only Family mail draws call-to-action buttons; Admin mail is as compiled."""
    page = email_document(CTA, family=False)
    assert "border-collapse:separate" not in page
    assert (
        f'<strong><a style="{LINK_STYLE}" href="https://example.org/f?a=1&amp;b=2"'
        in page
    )


@pytest.mark.parametrize(
    "href",
    ["mailto:", "https:///no-host", "{{ family_url }}", "/family/"],
)
def test_a_bold_link_that_opens_nothing_stays_a_link(href):
    """email_button() links only to an address that opens wherever it is read."""
    html = f'<p><strong><a href="{href}" rel="noopener noreferrer">Go</a></strong></p>'
    page = email_document(html, family=True)
    assert "border-collapse:separate" not in page and "<strong><a style=" in page


@pytest.mark.parametrize(
    "html",
    [
        # A bold link with other words in its paragraph is inline.
        '<p>See <strong><a href="https://example.org/a">here</a></strong> now.</p>',
        # Two links in one bold paragraph are not one call to action.
        '<p><strong><a href="https://example.org/a">One</a> and '
        '<a href="https://example.org/b">two</a></strong></p>',
        # A label with its own markup, or only a space, is not a button label.
        '<p><strong><a href="https://example.org/a"><em>Go</em></a></strong></p>',
        '<p><strong><a href="https://example.org/a">&nbsp;</a></strong></p>',
    ],
)
def test_only_a_lone_bold_link_paragraph_is_a_call_to_action(html):
    """Parish-written bold links that are not a lone call to action stay links."""
    body = prepare_content(html).html
    page = email_document(body, family=True)
    assert "border-collapse:separate" not in page
    assert as_outlook(page) == as_outlook(email_document(body, family=False))


@pytest.mark.parametrize(
    "html",
    [
        # The content editor's links (#3268), each alone in its paragraph: its
        # words, bold words, and an image.
        '<p><a href="https://example.org/a">Go</a></p>',
        '<p><a href="https://example.org/a"><strong>Go</strong></a></p>',
        '<p><a href="https://example.org/a">'
        f'<img src="https://example.org/files/{"a" * 43}" alt="Our site"></a></p>',
    ],
)
def test_a_link_from_the_editor_is_never_the_button(html):
    """It stays a link, and an image in one keeps its fluid style."""
    body = prepare_content(html, origin="https://example.org").html
    page = email_document(body, family=True)
    assert "border-collapse:separate" not in page
    assert f'<a style="{LINK_STYLE}" href="https://example.org/a"' in page
    assert ("<img" in html) == ('<img style="max-width:100%;' in page)


def test_admin_mail_body_is_exactly_as_compiled():
    """Admin mail's body is the compiled content with only inline styles added."""
    page = email_document(CTA, family=False)
    styled = CTA.replace("<p>", f'<p style="{TAG_STYLES["p"]}">').replace(
        "<a ", f'<a style="{LINK_STYLE}" '
    )
    assert styled in page
    # Outside the call to action and the card's opening tag, Family and Admin
    # pages are identical.
    family = as_outlook(email_document(CTA, family=True))
    assert family.replace(
        email_button(
            "Begin your household’s renewal & more", "https://example.org/f?a=1&b=2"
        ),
        f'<p style="{TAG_STYLES["p"]}"><strong><a style="{LINK_STYLE}" '
        'href="https://example.org/f?a=1&amp;b=2" rel="noopener noreferrer">'
        "Begin your household’s renewal &amp; more</a></strong></p>",
    ) == as_outlook(page)


def test_every_sender_names_whether_it_is_family_mail():
    """No default: a new sender must say whether it sends Family mail."""
    with pytest.raises(TypeError):
        email_document(BODY.html)  # the missing family= is the point


def test_compiler_markup_with_attributes_is_left_alone():
    """Digest tables, images and already styled links keep their own markup."""
    digest = (
        '<table class="report"><tr><td>1,234</td></tr></table>'
        '<img src="cid:chart" alt="Chart"><a style="color:red" href="x">x</a>'
    )
    assert digest in email_document(digest, family=False)


@pytest.mark.parametrize("family", [False, True])
def test_routed_testing_banner_becomes_one_small_notice(family):
    """The retained <h2>TEST</h2> banner shows as a notice, not a big heading."""
    notice = SHARED.notice
    html = (
        "<h2>TEST</h2><p>TEST — sent to test@example.org instead of Alex &amp; "
        "Sam (a@example.org).</p><p>Body</p>"
    )
    page = email_document(html, family=family)
    assert "<h2" not in page
    assert notice in page
    assert "instead of Alex &amp; Sam (a@example.org).</td>" in page
    assert page.index(notice) < page.index("Body")
    plain = email_document("<p>Body</p>", notice="Test <only>", family=family)
    assert "Test &lt;only&gt;</td>" in plain


@pytest.mark.parametrize("code", sorted(PALETTES))
@pytest.mark.parametrize(
    "test", ["", "<h2>TEST</h2><p>Routed.</p>"], ids=["live", "testing"]
)
def test_the_banner_stands_on_the_cards_white_in_every_palette(code, test):
    """Dark lettering on a transparent banner stays readable in a mail program's
    dark mode, and nothing but the banner's own style differs (#4093)."""
    banner = email_banner(
        {"url": "https://example.org/branding/a.png", "width": 1200, "height": 300},
        "Our campaign",
    )
    with using_palette(code):
        page = email_document(test + banner + BODY.html, family=True)
    assert page.count(BANNER_GROUND) == 1
    (image,) = re.findall(r"<img [^>]*>", page)
    assert image == re.search(r"<img [^>]*>", banner)[0].replace(
        'border:0">', f'border:0{BANNER_GROUND}">'
    )
    # The same white as the card, so light mode looks as it did.
    assert "max-width:600px;background-color:#ffffff;" in page
    assert set(re.findall(r"#[0-9a-f]{6}", BANNER_GROUND)) == {"#ffffff"}
    # Gmail for Android breaks an inline background-image; the colour comes
    # first, for a program that drops the gradient.
    assert "background-image" not in BANNER_GROUND
    assert BANNER_GROUND.index("background-color:") < BANNER_GROUND.index("background:")
    assert BANNER_GROUND not in email_document(test + BODY.html, family=True)


def test_family_message_wraps_only_the_html_alternative():
    """Plain text stays first and unchanged; the HTML part is Family's document."""
    mail = FamilyDeliveryMail(
        uuid4(),
        "stewardship@example.org",
        "office@example.org",
        ("family@example.org",),
        "Renewal",
        BODY.html,
        BODY.text,
    )
    message = mail.message()
    assert message.get_content_type() == "multipart/alternative"
    text, html = message.iter_parts()
    assert text.get_content_type() == "text/plain"
    assert text.get_content().rstrip("\n") == BODY.text
    assert html.get_content_type() == "text/html"
    assert html.get_content().rstrip("\n") == email_document(BODY.html, family=True)
