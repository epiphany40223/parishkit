"""Image previews in both colour schemes: the ``themepair`` tag (#3001).

UX conventions, "Image previews": an Admin preview of an uploaded image
Families see on a Family page (the menu logo, the page icons, hosted
images) draws it in a Light and a Dark panel, each labelled for the eye,
each image's alt text naming its panel; any other image (the email banner,
the favicon, the icon and large logo) in one light panel with no label.
These tests pin which images get both panels, render the tag, the shared
chosen-image box and the reviews, guard that every preview template draws
its images inside the tag, and keep the pair's two copies of its rules
equal. The panels' look and placement are checked in the browser
(browser/test_image_scheme_pair.py).
"""

import re
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from django.template import Context, Template, TemplateSyntaxError
from django.template.loader import render_to_string

from parishkit.stewardship.accounts.templatetags.stewardship import (
    FAMILY_PAGE_IMAGES,
)
from parishkit.stewardship.campaigns.configuration import ARTWORK_SLOTS

ACCOUNTS = Path(__file__).parents[2] / "src/parishkit/stewardship/accounts"
TEMPLATES = ACCOUNTS / "templates/stewardship"
STATIC = ACCOUNTS / "static/stewardship"
COMMENT = re.compile(r"{%\s*comment\s*%}.*?{%\s*endcomment\s*%}|{#.*?#}", re.S)
PANEL = re.compile(
    r'<div class="theme-panel" data-scheme="(\w+)">'
    r'<span class="theme-panel-label" aria-hidden="true">(\w+)</span>'
)


def test_only_images_families_see_on_a_family_page_get_both_panels():
    """The menu logo, each page icon and a hosted image (in a page's own
    content) are seen on Family pages, in either scheme; the email banner,
    the favicon, the icon and the large logo are not (#3001). Each paired
    image names the token Families see it on."""
    icons = set(ARTWORK_SLOTS) - {"banner"}
    assert {"menu": "surface", "content": "page"} | dict.fromkeys(
        icons, "page"
    ) == FAMILY_PAGE_IMAGES
    for single in ("banner", "favicon", "icon", "large", "", "unknown"):
        html = render(
            '{% themepair of=name %}<img alt="{{ "Logo"|scheme_alt:scheme }}">'
            "{% endthemepair %}",
            name=single,
        )
        assert html == (
            '<div class="theme-pair" data-on="surface" data-single>'
            '<div class="theme-panel" data-scheme="light"><img alt="Logo"></div></div>'
        )


def render(source, **context):
    """Render a template that loads the stewardship tag library."""
    return Template("{% load stewardship %}" + source).render(Context(context))


def test_the_pair_draws_its_markup_in_a_light_and_a_dark_panel():
    """The markup between the tags is drawn twice, Light then Dark, each in
    a labelled panel, with ``scheme`` naming the panel inside."""
    html = render(
        '{% themepair of="menu" %}<img alt="{{ name|scheme_alt:scheme }}"'
        ' data-key="{{ scheme.key }}">{% endthemepair %}',
        name="Menu logo",
    )
    assert html.startswith('<div class="theme-pair" data-on="surface">')
    assert PANEL.findall(html) == [("light", "Light"), ("dark", "Dark")]
    assert re.findall(r'<img alt="([^"]*)" data-key="(\w+)">', html) == [
        ("Menu logo (Light)", "light"),
        ("Menu logo (Dark)", "dark"),
    ]
    assert html.endswith("</div></div>")
    # A page icon sits on the page's background.
    icon = render('{% themepair of="welcome" %}x{% endthemepair %}')
    assert icon.startswith('<div class="theme-pair" data-on="page">')


def test_the_alt_text_is_escaped():
    """A name from the parish's data is escaped like any other value."""
    html = render(
        '{% themepair of="menu" %}<img alt="{{ name|scheme_alt:scheme }}">'
        "{% endthemepair %}",
        name='"Logo" <b>',
    )
    assert 'alt="&quot;Logo&quot; &lt;b&gt; (Light)"' in html
    assert "<b>" not in html


@pytest.mark.parametrize(
    "value, hidden", [("", True), (None, True), ("/branding/a.png", False)]
)
def test_shown_hides_the_pair_while_false(value, hidden):
    """``shown=`` draws the pair hidden while its value is false, as a
    chosen-image box with no image does; with no argument it is shown."""
    html = render('{% themepair of="menu" shown=src %}x{% endthemepair %}', src=value)
    assert (
        html.startswith('<div class="theme-pair" data-on="surface" hidden>') is hidden
    )
    assert render('{% themepair of="menu" %}x{% endthemepair %}').startswith(
        '<div class="theme-pair" data-on="surface">'
    )


@pytest.mark.parametrize(
    "source",
    [
        "{% themepair %}x{% endthemepair %}",
        "{% themepair shown=src %}x{% endthemepair %}",
        "{% themepair of=a src %}x{% endthemepair %}",
        "{% themepair of=a hidden=src %}x{% endthemepair %}",
        "{% themepair of=a shown=a shown=b %}x{% endthemepair %}",
        "{% themepair of=a of=b %}x{% endthemepair %}",
    ],
)
def test_a_bad_argument_is_refused(source):
    """``of=`` is required, and only one ``of=`` and one ``shown=`` are
    taken."""
    with pytest.raises(TemplateSyntaxError):
        render(source)


def chosen_box(**context):
    """The shared chosen-image box (components/file-preview.html)."""
    return render_to_string(
        "stewardship/components/file-preview.html",
        {
            "preview_id": "logo-preview",
            "chosen_alt": "The logo you chose",
            "empty_text": "No logo chosen yet.",
        }
        | context,
    )


def test_an_empty_chosen_image_box_shows_its_text_once():
    """Before a file is chosen the pair is hidden, its images have no
    source, and each holds the alt text the page script gives a chosen
    file in its panel; the empty text is shown once, outside the pair."""
    html = chosen_box()
    assert '<div class="theme-pair" data-on="surface" hidden>' in html
    assert PANEL.findall(html) == [("light", "Light"), ("dark", "Dark")]
    assert re.findall(r'data-chosen-alt="([^"]*)"', html) == [
        "The logo you chose (Light)",
        "The logo you chose (Dark)",
    ]
    assert "src=" not in html and html.count("<img") == 2
    assert html.count("No logo chosen yet.") == 1
    assert '<p class="file-preview-empty">' in html


def test_a_saved_image_is_drawn_in_both_panels():
    """With a saved image the pair is shown, each image drawn from it with
    its panel's alt text, and the empty text is hidden."""
    html = chosen_box(
        stored_src="/admin/setup/branding/assets/a.png", stored_alt="The saved logo"
    )
    assert '<div class="theme-pair" data-on="surface">' in html
    assert 'data-stored-src="/admin/setup/branding/assets/a.png"' in html
    assert re.findall(r'<img alt="([^"]*)"', html) == [
        "The saved logo (Light)",
        "The saved logo (Dark)",
    ]
    sources = re.findall(r'(?<![\w-])src="([^"]*)"', html)
    assert sources == ["/admin/setup/branding/assets/a.png"] * 2
    assert '<p class="file-preview-empty" hidden>' in html


@pytest.mark.parametrize(
    "size, paired",
    [("favicon", False), ("icon", False), ("menu", True), ("large", False)],
)
def test_an_advanced_size_box_pairs_only_the_menu_logo(size, paired):
    """Each Advanced size's chosen-image box has both panels only for the
    menu logo; another size's has one light panel, its alt text plain."""
    html = chosen_box(logo_size=size, chosen_alt="Chosen")
    assert html.count("<img") == (2 if paired else 1)
    assert ("data-single" in html) is not paired
    assert re.findall(r'data-chosen-alt="([^"]*)"', html) == (
        ["Chosen (Light)", "Chosen (Dark)"] if paired else ["Chosen"]
    )


def test_a_review_draws_only_the_menu_logo_in_both_panels():
    """Parish logos' review draws the menu logo twice, each alt text naming
    its panel; every other generated size once, in one light panel."""
    assets = [
        SimpleNamespace(
            pk=UUID(int=index + 1),
            label=label,
            title=title,
            width=32,
            height=32,
            changed=False,
        )
        for index, (label, title) in enumerate(
            [("favicon", "Favicon"), ("menu", "Menu logo"), ("large", "Large logo")]
        )
    ]
    html = render_to_string(
        "stewardship/branding-review.html",
        {"review": {"bundle": UUID(int=9), "assets": assets, "preview": "signed"}},
    )
    assert html.count('class="branding-preview"') == 4
    assert re.findall(r'alt="([^"]*)"', html) == [
        "Favicon",
        "Menu logo (Light)",
        "Menu logo (Dark)",
        "Large logo",
    ]
    assert html.count(" data-single>") == 2 and len(PANEL.findall(html)) == 2


@pytest.mark.parametrize("slot", ARTWORK_SLOTS)
def test_a_campaign_image_review_pairs_only_a_page_icon(slot):
    """The review of a staged Campaign image draws a page icon in both
    panels and the email banner once, in one light panel."""
    kind = "banner" if slot == "banner" else "section"
    asset = SimpleNamespace(pk=UUID(int=3), label=kind, width=256, height=256)
    html = render_to_string(
        "stewardship/artwork-review.html",
        {
            "review": {
                "removing": False,
                "slot": slot,
                "bundle": UUID(int=9),
                "asset": asset,
                "label": "Slot",
                "preview": "signed",
            }
        },
    )
    alts = re.findall(r'<img[^>]* alt="([^"]*)"', html)
    assert alts == (["Slot"] if slot == "banner" else ["Slot (Light)", "Slot (Dark)"])


def test_a_hosted_thumbnail_stays_decorative_in_both_panels():
    """Hosted files' thumbnails are drawn in both panels, each with empty
    alt text, as the row's header names the file; the panels' labels are
    hidden from screen readers (#3001)."""
    source = (TEMPLATES / "hosted-files.html").read_text(encoding="utf-8")
    pair = PAIRED.search(COMMENT.sub("", source)).group(0)
    assert pair.startswith('{% themepair of="content" %}')
    assert re.findall(r"<img\b[^>]*>", pair) == [
        '<img src="{{ row.link }}" alt="" width="{{ row.file.width }}"'
        ' height="{{ row.file.height }}" class="hosted-file-thumbnail">'
    ]


# Every template that previews an uploaded image, and how its images are
# marked.
PREVIEWS = {
    "artwork-settings.html": 'class="branding-preview"',
    "artwork-review.html": 'class="branding-preview',
    "branding-settings.html": 'class="branding-preview"',
    "branding-review.html": 'class="branding-preview"',
    "components/file-preview.html": "<img",
    "hosted-files.html": 'class="hosted-file-thumbnail"',
}
PAIRED = re.compile(r"{%\s*themepair\b.*?{%\s*endthemepair\s*%}", re.S)


@pytest.mark.parametrize("name", sorted(PREVIEWS))
def test_every_image_preview_is_drawn_in_both_schemes(name):
    """Each preview template draws every uploaded image inside a
    {% themepair %} that names it, so no preview of an image Families see
    on a Family page shows one scheme alone."""
    source = COMMENT.sub("", (TEMPLATES / name).read_text(encoding="utf-8"))
    images = re.findall(r"<img\b[^>]*>", source)
    assert images and all(PREVIEWS[name] in tag for tag in images)
    assert "<img" not in PAIRED.sub("", source)
    assert all(" of=" in pair for pair in PAIRED.findall(source))


def campaign_slots(**assets):
    """Campaign images' slots, each with the asset named for it or none."""
    return [
        {
            "slot": slot,
            "label": slot.capitalize(),
            "asset": assets.get(slot),
            "unavailable": None,
            "form": "",
        }
        for slot in ARTWORK_SLOTS
    ]


def test_campaign_images_pairs_the_page_icons_and_not_the_banner():
    """Campaign images draws each page icon's current image in a Light and
    a Dark panel and the email banner's in one light panel; an empty slot
    draws one empty box holding "No image is set.", with no panels, sized
    for its kind (#3001)."""
    banner = SimpleNamespace(pk=UUID(int=1), width=1024, height=217)
    icon = SimpleNamespace(pk=UUID(int=2), width=64, height=64)
    html = render_to_string(
        "stewardship/artwork-settings.html",
        {
            "slots": campaign_slots(banner=banner, welcome=icon),
            "campaign": SimpleNamespace(active_configuration=SimpleNamespace(name="A")),
            "admin_chrome": {},
            "page_url": "/p",
            "refresh_url": "/r",
        },
    )
    assert re.findall(r'<img[^>]* alt="([^"]*)"', html) == [
        "Banner",
        "Welcome (Light)",
        "Welcome (Dark)",
    ]
    empty = re.findall(
        r'<p class="artwork-empty artwork-empty-(\w+)">([^<]*)</p>', html
    )
    assert empty == [("section", "No image is set.")] * 3
    assert html.count('class="theme-pair"') == 2


def pair_block(text):
    """The pair's rules in one stylesheet's ``text``: the block between its
    markers, which must appear once."""
    found = re.findall(
        r"/\* ---- themepair: begin.*?/\* ---- themepair: end \*/", text, re.S
    )
    assert len(found) == 1
    return found[0]


SHEETS = {
    name: (STATIC / name).read_text(encoding="utf-8")
    for name in ("ui-v1.css", "stewardship-parts.css")
}


def test_the_pairs_rules_are_the_same_on_both_page_kinds():
    """A classic page (ui-v1.css) and a converted one (stewardship-parts.css)
    draw the pair from one block of rules, kept equal here so the two
    cannot drift (#3001)."""
    classic = pair_block(SHEETS["ui-v1.css"])
    assert classic == pair_block(SHEETS["stewardship-parts.css"])
    assert ".theme-panel-label" in classic and "light-dark(" in classic


def test_a_drifted_block_is_caught():
    """Mutation check of pair_block: a block that differs is told apart."""
    text = SHEETS["ui-v1.css"]
    drifted = text.replace(
        "font-weight: 600; line-height: 1.25rem",
        "font-weight: 650; line-height: 1.25rem",
    )
    assert drifted != text
    assert pair_block(drifted) != pair_block(SHEETS["stewardship-parts.css"])
