"""The Administrator's side of own pages (#1063), without a database.

``test_own_pages.py`` has the stored rule and the Family form's side,
``database/test_page_order_postgresql.py`` the requests, and
``browser/test_page_order_list.py`` the list. Form parts are in
``test_form_parts.py``.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest

from parishkit.stewardship.accounts import content_views
from parishkit.stewardship.accounts.content_forms import (
    OWN_TEXT,
    OWN_TEXT_STAYS,
    ContentForm,
    applicable_slots,
    matches_default,
    page_slots,
)
from parishkit.stewardship.accounts.content_views import (
    catalog_entries,
    editor_content,
    removal_reason,
)
from parishkit.stewardship.accounts.page_boxes import attend_pages
from parishkit.stewardship.accounts.page_order import (
    NewPageForm,
    RenameForm,
    page_list,
    pages_changeable,
    shown_order,
    taken_titles,
)
from parishkit.stewardship.campaigns.family_pages import (
    KEY,
    own_pages,
    page_order,
    validate,
    with_page,
    with_title,
    without_page,
)

from . import campaign_factory
from .content_factory import content
from .family_pages_cases import BUILT_IN, ONE, design

OWN_VALUES = campaign_factory.campaign()["values"] | {KEY: ONE}


def edited(html, kind="page", slot="financial", **more):
    """The content editor's form for one text."""
    data = {"base_digest": "0" * 64, "html": html, "subject": "Hi"} | more
    return ContentForm(data, kind=kind, slot=slot)


def test_a_new_page_takes_an_id_that_was_never_given():
    """Also after the newest page is deleted; each value is one Python accepts."""
    values, names = {}, []
    for title in ("First", "Second"):
        name, value = with_page(values, title)
        validate(value)
        names.append(name)
        values = {KEY: value}
    values = {KEY: without_page(values, "own_2")}
    validate(values[KEY])
    name, value = with_page(values, "Third")
    validate(value)
    assert [*names, name] == ["own_1", "own_2", "own_3"]
    assert own_pages({KEY: value}) == {"own_1": "First", "own_3": "Third"}
    assert page_order({KEY: value}) == (*BUILT_IN, "own_1", "own_3")
    renamed = with_title({KEY: value}, "own_1", "Our hall")
    validate(renamed)
    assert renamed == value | {
        "own": [{"id": 1, "title": "Our hall"}, {"id": 3, "title": "Third"}]
    }


@pytest.mark.parametrize(
    "value", [design(1, 2, 3, 4, 5, last=5), design(1, last=999_999)]
)
def test_a_sixth_page_and_an_id_past_the_last_are_refused(value):
    """Either would be refused by the configuration."""
    with pytest.raises(ValueError, match="No page"):
        with_page({KEY: value}, "One more")


@pytest.mark.parametrize(
    ("title", "code"),
    [
        ("", "required"),
        ("  ", "required"),
        ("\u200b", "required"),
        ("x" * 101, "max_length"),
        ("Dear {{ family_name }}", "invalid_title"),
        ("Our\x07hall", "invalid_title"),
        ("welcome", "title_taken"),
        ("Family  Information", "title_taken"),
        ("Thank you!", "title_taken"),
        ("closing", "title_taken"),
        ("our BUILDING", "title_taken"),
    ],
)
def test_a_title_that_cannot_be_used_says_why(title, code):
    """In words, before the configuration would refuse it."""
    taken = taken_titles(OWN_VALUES, ["closing"])
    form = RenameForm({"title": title}, taken=taken)
    assert not form.is_valid()
    assert [error.code for error in form.errors.as_data()["title"]] == [code]


def test_a_new_page_has_the_editor_and_its_rules():
    """All of its tools, no form part, and both refusals said at once."""

    def added(html, title="Our hall"):
        """The page's form for one title and text."""
        data = {"base_digest": "0" * 64, "title": title, "html": html}
        form = NewPageForm(data, slot="own_1", taken=["Our building"])
        return form, form.is_valid()

    form, good = added("<h2>Hi</h2><p>See <strong>it</strong>.</p><script>x</script>")
    assert good
    values = form.values(campaign_id=uuid4(), slot="own_1")
    assert values["html"] == "<h2>Hi</h2><p>See <strong>it</strong>.</p>"
    assert (values["kind"], values["slot"]) == ("page", "own_1")
    tools = form.tools
    assert tools.button and tools.sizes and tools.groups and not tools.parts
    for empty in ("", "<p><br></p>", "<p>\u200b</p>"):
        form, good = added(empty, "our building")
        assert not good and form.errors["html"] == [str(OWN_TEXT)]
        assert form.errors.as_data()["title"][0].code == "title_taken"
    form, good = added("<p>{{ part.system }}</p>")
    assert not good and "can't be used in this text" in form.errors["html"][0]


@pytest.mark.parametrize("slot", ["own_1", "closing"])
def test_the_editor_wants_words_where_the_page_goes_without_them(slot):
    """An own page's configuration is refused without them, and Closing would be
    gone: either is deleted in the list."""
    assert edited("<p>Words</p>", slot=slot).is_valid()
    empty = edited("<p><br></p>", slot=slot)
    assert not empty.is_valid() and str(OWN_TEXT) in empty.errors["html"]
    cleared = edited("<p>Words</p>", slot=slot, clear="yes")
    assert not cleared.is_valid()
    assert cleared.non_field_errors() == [str(OWN_TEXT_STAYS)]


@pytest.mark.parametrize(
    ("html", "there", "seen"),
    [
        (None, False, False),
        ("<p>&nbsp;</p>", False, False),
        # From an older release: no Family sees it, but it can still be deleted.
        ('<p><img src="{{ file.roof }}" alt="Roof"></p>', True, False),
        ("<p>Bye</p>", True, True),
    ],
)
def test_nothing_offers_an_empty_closing_page(monkeypatch, html, there, seen):
    """However it lost its text: no row, no editor, no default text to start from, and
    its name is free for an own page."""
    monkeypatch.setattr(content_views, "creation_order", lambda *args: args[-1])
    owner = uuid4()
    rows = [content(str(owner), slot="closing", html=html)] if html else []
    document = {"sections": {"content": rows, "schedules": []}}
    configuration = SimpleNamespace(
        active_configuration=SimpleNamespace(canonical_document=document)
    )
    campaign = SimpleNamespace(
        pk=owner, active_configuration=SimpleNamespace(values=OWN_VALUES)
    )
    pages, _emails = catalog_entries(configuration, campaign)
    assert ("closing" in [page["slot"] for page in pages]) is there
    # One with only a picture is listed, but can't hold "cannot attend Mass".
    unseen = [page["slot"] for page in pages if page["unseen"]]
    assert unseen == (["closing"] if there and not seen else [])
    order = shown_order(OWN_VALUES, pages)
    assert ("closing" in attend_pages(OWN_VALUES, pages, order)) is seen
    listed = page_list(OWN_VALUES, pages, movable=True)
    assert ("closing" in [row["key"] for row in listed["rows"]]) is there
    assert "closing" not in [page["key"] for page in listed["hidden"]]
    assert "closing" not in [page["slot"] for page in listed["others"]]
    assert ("Closing" in taken_titles(OWN_VALUES, listed["order"].split())) is there
    if there:
        assert editor_content(configuration, campaign, "page", "closing")[1]
    else:
        with pytest.raises(LookupError):
            editor_content(configuration, campaign, "page", "closing")


def test_an_own_page_has_no_default_and_keeps_its_text():
    """Every page that lists texts reads a campaign with one."""
    saved = content(str(uuid4()), slot="own_1", html="<p>Words</p>")["values"]
    assert page_slots(OWN_VALUES)["own_1"] == "Our building"
    assert ("page", "own_1") not in applicable_slots(OWN_VALUES)
    assert not matches_default(saved)
    previous = {"id": str(uuid4()), "values": saved}
    assert removal_reason(None, None, previous, None) == OWN_TEXT_STAYS


@pytest.mark.parametrize(
    ("state", "answer"),
    [("draft", True), ("scheduled", True), ("active", True), ("closed", False)],
)
def test_the_pages_change_until_the_campaign_has_ended(state, answer):
    """Also while it is live."""
    assert pages_changeable(SimpleNamespace(state=state)) is answer


def test_the_list_marks_own_pages_and_says_when_it_is_full():
    """Rename and Delete are drawn for these rows alone."""
    listed = page_list(OWN_VALUES, [], movable=True)
    assert [row["key"] for row in listed["rows"] if row["own"]] == ["own_1"]
    assert (listed["own_count"], listed["is_full"]) == (1, False)
    full = OWN_VALUES | {KEY: design(1, 2, 3, 4, 5, last=5)}
    assert page_list(full, [], movable=True)["is_full"]
