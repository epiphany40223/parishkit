"""Generated plain text and the Welcome default's apostrophe (#385)."""

import hashlib

from parishkit.stewardship.accounts import content_defaults
from parishkit.stewardship.web.content import (
    _legacy_generated,
    _PlainText,
    generated_text_matches,
    prepare_content,
    sanitize_html,
)

INDENTED = "<ul>\n  <li>x</li>\n  <li>y</li>\n</ul>"


def _parts(html):
    """The extracted parts of sanitized HTML, as prepare_content reads them."""
    parser = _PlainText()
    parser.feed(sanitize_html(html))
    return parser.parts


def test_indented_source_leaves_no_whitespace_only_lines():
    """An indented list gives clean lines, as an unindented one does."""
    assert prepare_content(INDENTED).text == "- x\n- y"
    assert prepare_content("<ul><li>x</li><li>y</li></ul>").text == "- x\n- y"


def test_text_from_the_earlier_generator_still_counts_as_generated():
    """Content saved before #385 does not suddenly look hand-edited."""
    legacy = _legacy_generated(_parts(INDENTED))
    assert legacy != prepare_content(INDENTED).text
    assert generated_text_matches(INDENTED, legacy)
    assert generated_text_matches(INDENTED, prepare_content(INDENTED).text)
    assert not generated_text_matches(INDENTED, "Hand-written")


def test_every_default_generates_the_same_text_either_way():
    """The defaults have no indented source, so matches_default is unaffected.

    Covers the current and retired defaults, whose confirmations are with and
    without a pledge.
    """
    retired_emails = [e for es in content_defaults.RETIRED_EMAILS.values() for e in es]
    for html in (
        *content_defaults.PAGES.values(),
        *(email.html for email in content_defaults.EMAILS.values()),
        *(html for pages in content_defaults.RETIRED_PAGES.values() for html in pages),
        *(email.html for email in retired_emails),
    ):
        assert _legacy_generated(_parts(html)) == prepare_content(html).text


def test_the_welcome_heading_uses_a_curly_apostrophe():
    """The heading was curly from #385 until #3091 dropped it; the straight
    one is the earlier retired default."""
    assert "'" not in content_defaults.PAGES["welcome"]
    before_385, before_3091 = content_defaults.retired_data("page", "welcome")
    assert "{{ parish_name }}'s" in before_385["html"]
    assert "{{ parish_name }}’s" in before_3091["html"]


def test_the_retired_welcome_default_is_frozen():
    """The retired Welcome pages are exactly the texts shipped before #385
    and before #3091."""
    digests = [
        hashlib.sha256(retired.encode()).hexdigest()
        for retired in content_defaults.RETIRED_PAGES["welcome"]
    ]
    assert digests == [
        "53673b6a9e0fb83d8d2def926c858ec6f6421accbe9cea669554b1de110a5b9f",
        "2ba21433e20d9081543cb5485037eacf298dbadd95e3727d0ab314c0506a59da",
    ]


def test_the_retired_financial_default_is_frozen():
    """The retired Financial text is exactly the text shipped before #3091."""
    (retired,) = content_defaults.RETIRED_PAGES["financial"]
    digest = hashlib.sha256(retired.encode()).hexdigest()
    assert digest == "7549e4f8c565b116b45272cb6331b3ff3a2a5389ec5b777de36a778a070e2cda"


def test_the_retired_ministry_default_is_frozen():
    """The retired Ministry texts are exactly the texts shipped before #2998
    and before #3090."""
    digests = [
        hashlib.sha256(retired.encode()).hexdigest()
        for retired in content_defaults.RETIRED_PAGES["ministry"]
    ]
    assert digests == [
        "a1d31b6118a38c79982d698964c23e49c66ad7427802f2a75b383b468e394aa9",
        "eacb403045ccf1f700ca6d9d1aa8f0764e4ea87cf0b6dc15de9af9ba5c280ada",
    ]


def test_an_image_is_written_as_its_description():
    """ "[Image: ...]" for an image, nothing for decoration or one with no
    description, and a linked image says where its link goes (#3268)."""
    image = '<img src="{{ file.picnic }}" alt="%s" width="534">'
    html = (
        "<p>Come</p><p>"
        + image % "Lunch &amp;  games"
        + "</p><p>"
        + image % ""
        + '</p><p><a href="https://example.org/">'
        + image % "Our site"
        + '</a></p><p><img src="{{ file.picnic }}"></p><p>Bye</p>'
    )
    assert prepare_content(html).text == (
        "Come\n\n[Image: Lunch & games]\n\n[Image: Our site]: https://example.org/"
        "\n\nBye"
    )


def test_every_link_of_the_editor_is_written_with_its_address():
    """The words, then where they lead: an address, a placeholder that is
    filled in later, or an email address (#3268); words that are the address
    themselves are written once."""
    links = {
        "https://example.org/a?b=1&amp;c=2": "https://example.org/a?b=1&c=2",
        "{{ online_giving_url }}": "{{ online_giving_url }}",
        "{{ parish_website }}": "{{ parish_website }}",
        "{{ file.picnic-form }}": "{{ file.picnic-form }}",
        "mailto:office@example.org": "mailto:office@example.org",
    }
    for href, shown in links.items():
        html = f'<p>See <a href="{href}" rel="noopener noreferrer">this</a>.</p>'
        prepared = prepare_content(html)
        assert prepared.html == html
        assert prepared.text == f"See this: {shown}."
    mail = '<p><a href="mailto:office@example.org">office@example.org</a></p>'
    assert prepare_content(mail).text == "office@example.org"


def test_text_made_before_images_were_written_still_counts_as_made():
    """A text saved with the old plain text doesn't look written by hand."""
    html = '<p>Come</p><p><img src="{{ file.picnic }}" alt="Lunch"></p>'
    assert generated_text_matches(html, "Come")
    assert generated_text_matches(html, "Come\n\n[Image: Lunch]")
    assert not generated_text_matches(html, "Come\n\n[Image: Supper]")


def test_a_sign_in_link_gives_its_address_once():
    """Whether its words are the placeholder or the address typed out (#4400);
    other words stay, with the address after them."""
    link = '<p>Go to <a href="{{ generic_family_url }}">%s</a> now</p>'
    for words in (
        "{{ generic_family_url }}",
        "https://give.example.org/",
        "give.example.org",
        "<strong>GIVE.example.org</strong>",
    ):
        made = prepare_content(link % words).text
        assert made == "Go to {{ generic_family_url }} now", words
    for words in ("the sign-in page", "St.Mary", "Click.here"):
        made = prepare_content(link % words).text
        assert made == f"Go to {words}: {{{{ generic_family_url }}}} now"
    # A text saved while both were written doesn't look written by hand.
    typed = link % "give.example.org"
    before = "Go to give.example.org: {{ generic_family_url }} now"
    assert generated_text_matches(typed, before)
    # Any other link's words are left alone.
    other = '<a href="{{ parish_website }}">www.example.org</a>'
    assert prepare_content(other).text == "www.example.org: {{ parish_website }}"
