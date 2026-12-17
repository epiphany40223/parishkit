"""Buttons in the parish's own text (#3357): the one rule of which they are.

A paragraph holding only one bold link is the button, drawn as the email
button in an email and as the portal's on a page, from one pattern
(``web.buttons.draw_buttons``). The browser tests
(``browser/test_editor_buttons.py``) cover the editor's Button tool and how a
page's button looks.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.template.loader import render_to_string

from parishkit.stewardship.accounts import hosted_file_content, hosted_files
from parishkit.stewardship.accounts.content_forms import sample_render
from parishkit.stewardship.family_delivery import FamilyDeliveryMail
from parishkit.stewardship.mail_layout import email_document
from parishkit.stewardship.responses import page_content
from parishkit.stewardship.web.buttons import page_buttons
from parishkit.stewardship.web.content import prepare_content, sanitize_html

from .test_content_defaults import CAMPAIGN, PARISH

REL = 'rel="noopener noreferrer"'
PORTAL = 'class="button btn-wrap btn btn-primary"'


def button(href, words="Give online"):
    """A button as it is stored."""
    return f'<p><strong><a href="{href}" {REL}>{words}</a></strong></p>'


def in_email(html):
    """Whether an email draws exactly one button for this text."""
    return email_document(html, family=True).count("border-collapse:separate") == 1


@pytest.mark.parametrize(
    "href",
    [
        "https://example.org/give?a=1&amp;b=2",
        "http://example.org",
        "mailto:office@example.org",
        "tel:+12025550100",
        "tel:(202) 555-0100",
    ],
)
def test_every_address_the_dialog_takes_is_a_button_in_both(href):
    """An email address and a phone number too (#3357), each with its own
    address, unchanged."""
    html = button(href)
    assert sanitize_html(html) == html
    assert in_email(html) and f'href="{href}"' in email_document(html, family=True)
    assert page_buttons(html) == (
        f'<p><a {PORTAL} href="{href}" {REL}><span>Give online</span></a></p>'
    )


@pytest.mark.parametrize(
    "html",
    [
        # Beside other words, or with markup of its own, it is a bold link.
        f'<p>Please <strong><a href="https://a.example" {REL}>give</a></strong></p>',
        f'<p><strong><a href="https://a.example" {REL}>give</a></strong> now</p>',
        f'<p><strong>To <a href="https://a.example" {REL}>give</a></strong></p>',
        button("https://a.example", "<em>give</em>"),
        button("https://a.example", "give<br>now"),
        button("https://a.example", "&nbsp; "),
        # What the Link tool writes, and a heading or a list item.
        f'<p><a href="https://a.example" {REL}><strong>give</strong></a></p>',
        f'<h2><strong><a href="https://a.example" {REL}>give</a></strong></h2>',
        f'<ul><li><strong><a href="https://a.example" {REL}>a</a></strong></li></ul>',
        f'<p><strong><a href="https://a.example" title="T" {REL}>give</a></strong></p>',
        # Addresses that open nothing.
        *(button(href) for href in ("", "https:///x", "mailto:", "tel:", "give", "#a")),
        button("//a.example"),
    ],
)
def test_nothing_else_is_a_button_in_either(html):
    """A page leaves it exactly as it is, and an email draws a link."""
    assert sanitize_html(html) == html
    assert not in_email(html)
    assert page_buttons(html) == html


@pytest.mark.parametrize(
    "start,end",
    [("<p>\n  <strong>", "</strong>\n</p>"), ("<p><strong> ", " </strong></p>")],
    ids=["paragraph", "bold"],
)
def test_spaces_at_the_edges_are_nothing(start, end):
    """Someone's own HTML with spaces or line breaks in it is the same
    button, as the editor draws it."""
    html = button("https://a.example")
    html = html.replace("<p><strong>", start).replace("</strong></p>", end)
    assert sanitize_html(html) == html
    assert in_email(html) and PORTAL in page_buttons(html)


def test_only_a_page_leads_to_its_own_site_by_path():
    """{{ family_url }} on a page is a path, which no email program opens."""
    html = button("/family/")
    assert PORTAL in page_buttons(html) and not in_email(html)


def test_the_plain_text_gives_the_words_and_the_address():
    """As for a link."""
    for href in ("https://example.org/give", "mailto:office@example.org"):
        assert prepare_content(button(href)).text == f"Give online: {href}"


def test_an_email_kept_from_before_is_sent_with_its_button():
    """What an email holds has no drawn button in it, so one made before the
    change passes the delivery check as it is, and is drawn as it is sent."""
    body = prepare_content(button("mailto:office@example.org"))
    mail = FamilyDeliveryMail(
        uuid4(),
        "stewardship@example.org",
        "office@example.org",
        ("family@example.org",),
        "Renewal",
        body.html,
        body.text,
    )
    text, html = FamilyDeliveryMail.from_payload(mail.payload()).message().iter_parts()
    assert text.get_content().strip() == body.text
    assert html.get_content().rstrip("\n") == email_document(body.html, family=True)
    assert in_email(body.html)


def test_every_page_a_family_sees_has_its_buttons_drawn(monkeypatch):
    """The form and each page shown before sign-in take their text from
    render_pages, with the placeholders filled in first."""
    rows = [
        SimpleNamespace(
            slot=slot,
            html=f"<p>Hello</p>{button('{{ online_giving_url }}', words)}",
            text="",
        )
        for slot, words in (("thank_you", "Give online"), ("access_denied", "Give"))
    ]
    fake = SimpleNamespace(objects=SimpleNamespace(filter=lambda *a, **k: rows))
    monkeypatch.setattr(page_content, "ContentVersion", fake)
    monkeypatch.setattr(hosted_file_content, "links_for", lambda *a, **k: None)
    monkeypatch.setattr(hosted_files, "public_origin", lambda: "")
    campaign = SimpleNamespace(record_id=uuid4(), values={"content_versions": {}})
    pages = page_content.render_pages(
        1,
        campaign,
        {"thank_you", "access_denied"},
        {"online_giving_url": "https://give.example.org"},
    )
    for slot, words in (("thank_you", "Give online"), ("access_denied", "Give")):
        assert pages[slot] == (
            f'<p>Hello</p><p><a {PORTAL} href="https://give.example.org" {REL}>'
            f"<span>{words}</span></a></p>"
        )


@pytest.mark.parametrize(("kind", "slot"), [("page", "welcome"), ("email", "reminder")])
def test_an_admin_sample_draws_the_button_its_marks_too(kind, slot):
    """What the review, history and Preview and test email show, for a page and
    an email; the sample itself, which a test sends, stays as it is stored."""
    value = {
        "kind": kind,
        "slot": slot,
        "subject": "Hello" if kind == "email" else None,
        "html": button("{{ family_url }}")
        + button("mailto:{{ parish_email }}", "Write, {{ family_name }}"),
        "text": "",
    }
    sample = sample_render(value, parish=PARISH, campaign=CAMPAIGN, mark=True)
    assert "btn" not in sample["html"] and sample["marked"]
    drawn = render_to_string("stewardship/content-sample.html", {"sample": sample})
    assert drawn.count(PORTAL) == 2
    assert "<span><mark title=" in drawn
