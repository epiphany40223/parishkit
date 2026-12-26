"""A parish's own pages and the form parts in a text (#1063), without a database.

``database/test_own_pages_postgresql.py`` has SQL's side and the installer, and
``browser/test_family_own_pages.py`` the form.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.content_forms import ContentForm, sample_render
from parishkit.stewardship.accounts.page_order import order_review, page_list
from parishkit.stewardship.campaigns.configuration import (
    campaign_values,
    validate_campaign_change,
)
from parishkit.stewardship.campaigns.family_pages import (
    KEY,
    own_pages,
    page_order,
    with_order,
)
from parishkit.stewardship.responses import page_content
from parishkit.stewardship.responses.inputs import definition_digest
from parishkit.stewardship.responses.page_content import (
    family_page_slots,
    public_content_dependencies,
    render_pages,
)
from parishkit.stewardship.web.buttons import page_buttons
from parishkit.stewardship.web.content import (
    cut_at_parts,
    prepare_content,
    render_template,
    validate_template,
    without_parts,
)

from . import campaign_factory
from .configuration_factory import configuration_version
from .content_factory import content, content_document
from .family_pages_cases import BUILT_IN, CHANGES, MOVED, ONE, design

PLEDGE = "<p>{{ part.system }}</p>"


def allowed(before, after):
    """Python's answer to one change, by the checks every change passes."""
    row = campaign_factory.campaign()

    def document(value):
        """The campaign with this value, None for none."""
        values = row["values"] | ({} if value is None else {KEY: value})
        return {"sections": {"campaigns": [row | {"values": values}]}}

    try:
        if after is not None:
            campaign_values(document(after)["sections"]["campaigns"][0]["values"])
        validate_campaign_change(document(before), document(after))
    except ConfigError:
        return False
    return True


@pytest.mark.parametrize(("before", "after", "expected"), CHANGES)
def test_which_changes_of_the_pages_are_allowed(before, after, expected):
    """The stored form and the IDs; SQL answers the same list."""
    assert allowed(before, after) is expected


def test_a_reader_passes_over_what_it_cannot_read():
    """No stored value breaks the form: a page unnamed in the order is last."""
    pages = {"own_1": "Our building", "own_10": "Our roof"}
    value = {
        "own": [
            {"id": 1, "title": "Our building"},
            {"id": 10, "title": "Our roof"},
            {"id": "2", "title": "x"},
            {"id": 3},
            7,
        ]
    }
    assert own_pages({KEY: value}) == pages
    assert page_order({KEY: value}) == (*BUILT_IN, *pages)
    named = ["own_10", "own_3", "closing", "own_10", "own_1"]
    assert page_order({KEY: value | {"order": named}}) == (
        "own_10",
        "closing",
        "own_1",
        "people",
        "financial",
        "additional",
    )
    for broken in (None, [], {"own": {}}, {"own": 3}):
        assert own_pages({KEY: broken}) == {}


def test_a_reorder_keeps_the_own_pages_and_the_highest_id():
    """Also in the built-in order with no page left, which then stays stored."""
    order = ["closing", "own_1", "people", "financial", "additional"]
    assert with_order({KEY: ONE}, order) == ONE | {"order": order}
    left = design(last=4, order=MOVED)
    assert with_order({KEY: left}, BUILT_IN) == design(last=4)
    assert with_order({}, BUILT_IN) is None
    assert with_order({KEY: {"order": MOVED}}, BUILT_IN) is None


def test_the_pages_title_text_and_place_change_the_digest():
    """Each in turn, so no form that is open looks up to date. With no page left
    in the built-in order, it is the digest from before there was one."""
    values = campaign_factory.campaign()["values"]
    before = definition_digest(values)
    text = str(uuid4())

    def digest(value, revision=text):
        """The digest with this value and the page's text."""
        versions = values["content_versions"] | {"own_1": revision}
        return definition_digest(values | {KEY: value, "content_versions": versions})

    digests = [
        digest(ONE),
        digest(design(1, last=1, title="Our roof")),
        digest(ONE, str(uuid4())),
        digest(design(1, last=1, order=[*BUILT_IN, "own_1"])),
    ]
    assert len({before, *digests}) == 5
    # Another ID given meanwhile changes nothing that a Family sees.
    assert digest(design(1, last=9)) == digests[0]
    assert digest(design(last=9)) == before


def document_with(value, *texts):
    """A whole configuration whose campaign has ``value`` and page ``texts``."""
    document = content_document()
    row = document["sections"]["campaigns"][0]
    row["values"][KEY] = value
    document["sections"]["content"] += [
        content(row["id"], slot=slot, html=html, text=prepare_content(html).text)
        for slot, html in texts
    ]
    return document


def test_each_own_page_has_one_text_with_words_of_its_own():
    """A page without its text, a text without its page and an empty one are
    refused, and the page's name counts whole."""
    words = "<p>Our roof</p>"
    configuration_version(document_with(ONE, ("own_1", words)))
    for value, texts in (
        (ONE, ()),
        (ONE, (("own_1", words), ("own_1", words))),
        (ONE, (("own_1", "<p></p>"),)),
        (ONE, (("own_1", "<p>\u200b</p>"),)),
        (ONE, (("own_10", words),)),
        (ONE, (("own_1", words), ("own_2", words))),
        (design(last=1), (("own_1", words),)),
    ):
        with pytest.raises(ConfigError):
            configuration_version(document_with(value, *texts))


@pytest.mark.parametrize(
    ("slot", "html", "valid"),
    [
        ("financial", f"<p>Above</p>{PLEDGE}<p>Below</p>", True),
        ("census", PLEDGE, True),
        ("additional", "<p>{{part.system}}</p>", True),
        # Another page's, a second one, an unknown one, and one on a page that
        # takes none.
        ("financial", "<p>{{ part.mass }}</p>", False),
        ("financial", PLEDGE * 2, False),
        ("financial", "<p>{{ part.question_3 }}</p>", False),
        ("closing", PLEDGE, False),
        ("review", PLEDGE, False),
        ("member_census", PLEDGE, False),
        ("own_1", f"<p>Words</p>{PLEDGE}", False),
        # Not alone in a paragraph, or in a list or a quotation.
        ("financial", "<p>Your {{ part.system }}</p>", False),
        ("financial", "{{ part.system }}", False),
        ("financial", "<h2>{{ part.system }}</h2>", False),
        ("financial", f"<ul><li>{PLEDGE}</li></ul>", False),
        ("financial", f"<blockquote>{PLEDGE}</blockquote>", False),
        ("financial", "<p><strong>{{ part.system }}</strong></p>", False),
    ],
)
def test_where_a_text_may_place_a_form_part(slot, html, valid):
    """A form part is accepted on its own page, once, in its own paragraph."""
    own = [("own_1", "<p>Words</p>")] if slot != "own_1" else []
    document = document_with(ONE, *own, (slot, html))
    if valid:
        configuration_version(document)
    else:
        with pytest.raises(ConfigError):
            configuration_version(document)


def test_welcome_may_place_its_box_and_an_email_nothing():
    """The welcome text exists once, so it is changed here in place."""
    document = content_document()
    record = document["sections"]["content"][0]["values"]
    record["html"] = "<p>Hi</p><p>{{ part.mass }}</p>"
    record["text"] = prepare_content(record["html"]).text
    configuration_version(document)
    owner = record["campaign_id"]
    document["sections"]["content"].append(
        content(owner, kind="email", slot="confirmation", html=PLEDGE, text="Hi")
    )
    with pytest.raises(ConfigError):
        configuration_version(document)


def test_a_text_is_cut_at_its_parts_only():
    """Each piece is whole HTML; what only looks like a part stays inside one."""
    image = '<img src="{{ file.roof }}" alt="<p>{{ part.system }}</p>">'
    html = f"<p>{image}</p>\n{PLEDGE}\n<ul><li>{PLEDGE}</li></ul>"
    assert cut_at_parts(html) == [
        f"<p>{image}</p>\n",
        "system",
        f"\n<ul><li>{PLEDGE}</li></ul>",
    ]
    assert cut_at_parts("<p>Hi</p>") == ["<p>Hi</p>"]
    assert cut_at_parts("") == [""]
    # The sanitizer keeps a token and where it stands.
    assert prepare_content(f"<p>a</p>{PLEDGE}").html == f"<p>a</p>{PLEDGE}"
    # Only a part that was cut out leaves the plain text.
    assert without_parts(PLEDGE, "{{ part.system }} {{ part.mass }}")[1].strip() == (
        "{{ part.mass }}"
    )
    for text in (PLEDGE, "{{ part.system }}"):
        with pytest.raises(ValueError):
            validate_template(text)


def test_no_editor_saves_a_form_part_yet():
    """The settings can't be saved before the slice's last part is in."""
    for kind, slot in (("page", "financial"), ("email", "confirmation")):
        data = {"base_digest": "0" * 64, "html": PLEDGE, "subject": "Hi"}
        form = ContentForm(data, kind=kind, slot=slot)
        assert not form.is_valid() and "html" in form.errors


def test_an_own_page_is_drawn_and_its_public_values_are_pinned():
    """Its slot is one the form reads, and so are the values its text names."""
    document = document_with(
        ONE, ("own_1", "<p>{{ campaign_name }}</p>"), ("census", PLEDGE)
    )
    row = document["sections"]["campaigns"][0]
    values = row["values"]
    assert "own_1" in family_page_slots(values)
    assert public_content_dependencies(document, values, row["id"]).keys() == {
        "campaign_name",
        "parish_name",
    }


def test_a_text_is_cut_before_its_placeholders_are_filled(monkeypatch):
    """So a value that looks like a part stays words, and every piece is finished
    as a whole text is, buttons too."""
    html = (
        "<p>{{ parish_name }}</p><p>{{ part.system }}</p>"
        '<p><strong><a href="{{ online_giving_url }}">{{ parish_name }}</a>'
        "</strong></p>"
    )
    row = SimpleNamespace(slot="census", html=html, text="")
    monkeypatch.setattr(
        page_content.ContentVersion,
        "objects",
        SimpleNamespace(filter=lambda *_, **__: [row]),
    )
    campaign = SimpleNamespace(record_id="c", values={"content_versions": {}})
    values = {
        "parish_name": "{{ part.system }}",
        "online_giving_url": "https://give.example.org/",
    }
    above, part, below = render_pages("v", campaign, {"census"}, values)["census"]
    assert (above, part) == ("<p>{{ part.system }}</p>", "system")
    whole = render_template(html.split("</p>")[2] + "</p>", values, html=True)
    assert below == page_buttons(whole) != whole


def test_a_sample_of_a_page_leaves_its_form_parts_out():
    """History can show a text that places one."""
    value = content(str(uuid4()), slot="financial", html=f"<p>a</p>{PLEDGE}<p>b</p>")
    sample = sample_render(
        value["values"] | {"text": "a\n\n{{ part.system }}\n\nb"},
        parish={"name": "Sample Parish"},
        campaign=campaign_factory.campaign()["values"],
        mark=True,
    )
    assert sample["html"] == "<p>a</p><p>b</p>"


def test_the_list_and_its_review_name_an_own_page_by_its_title():
    """A campaign with own pages, however it came by them, keeps its list."""
    value = design(1, last=1, order=["closing", "own_1", *BUILT_IN[:2], "additional"])
    values = campaign_factory.campaign()["values"] | {KEY: value}
    listed = page_list(values, [], movable=True)
    assert [str(row["name"]) for row in listed["rows"]][1:4] == [
        "Closing page",
        "Our building",
        "Family information and people",
    ]
    assert listed["rows"][2]["off"] is None
    assert listed["usual"].split() == [*BUILT_IN, "own_1"]
    review = order_review(value["order"], BUILT_IN, set(), own_pages(values))
    assert str(review["now"][2]["name"]) == "Our building"
