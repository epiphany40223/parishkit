"""The Family form's "cannot" boxes on the Admin pages (#1063), without a database.

The stored rule and the form's side are in ``test_family_boxes.py``, the requests in
``database/test_page_boxes_postgresql.py`` and the tab in
``browser/test_page_order_list.py``.
"""

from uuid import uuid4

import pytest
from django.http import QueryDict

from parishkit.stewardship.accounts.campaign_forms import HOLDS_BOX, initial_fields
from parishkit.stewardship.accounts.content_editor import editor_tools
from parishkit.stewardship.accounts.content_forms import (
    ContentForm,
    page_slots,
    sample_render,
)
from parishkit.stewardship.accounts.page_boxes import (
    attend_pages,
    box_changes,
    posted_boxes,
)
from parishkit.stewardship.accounts.page_order import NAMES, page_list, shown_order
from parishkit.stewardship.campaigns.configuration import campaign_values
from parishkit.stewardship.campaigns.family_pages import (
    BOXES,
    KEY,
    own_pages,
    with_boxes,
)
from parishkit.stewardship.web.content import prepare_content, without_part
from parishkit.stewardship.web.refusals import UserFacingError, UserFacingStale

from . import campaign_factory
from .content_factory import content
from .family_pages_cases import ONE
from .test_campaign_forms import form_for

EVERY = campaign_factory.campaign(
    modules=["census", "financial", "ministry"], financial=campaign_factory.financial()
)["values"] | {KEY: ONE}
MASS = "<p>{{ part.mass }}</p>"
SYSTEM = "<p>{{ part.system }}</p>"
ASKED = ["cannot_attend", "cannot_serve", "cannot_give"]


def boxed(*off, page="welcome", **values):
    """The campaign with these boxes off, and "cannot attend Mass" on ``page``."""
    return EVERY | {BOXES: with_boxes(off, page)} | values


def rows_of(values, **unseen):
    """The texts' rows of a campaign, as ``catalog_entries`` lists them."""
    return [{"slot": slot, "unseen": unseen.get(slot)} for slot in page_slots(values)]


def listed(values, *, locked=False, **unseen):
    """The Family form tab."""
    return page_list(values, rows_of(values, **unseen), movable=True, locked=locked)


def offered(values, **unseen):
    """The pages offered for "cannot attend Mass"."""
    rows = rows_of(values, **unseen)
    return attend_pages(values, rows, shown_order(values, rows))


def test_only_pages_that_every_family_has_are_offered():
    """In the form's order: no Member's page, none that is off, and no Closing page
    without words."""
    assert offered(EVERY) == [
        *("welcome", "own_1", "census", "financial", "closing", "additional")
    ]
    assert "closing" not in offered(EVERY, closing=True)
    some = EVERY | {"modules": ["ministry"], "additional_information": False}
    assert offered(some) == ["welcome", "own_1", "closing"]
    for page in offered(EVERY):
        campaign_values(boxed(page=page) if page != "welcome" else EVERY)


def test_a_box_whose_module_is_off_has_no_row():
    """Its page and its switch mean nothing then. An ended campaign's are greyed."""
    boxes = listed(EVERY)["boxes"]
    assert [(row["key"], row["on"]) for row in boxes["rows"]] == [
        (name, True) for name in ASKED
    ]
    assert not boxes["locked"]
    ended = page_list(EVERY, rows_of(EVERY), movable=False)
    assert ended["boxes"]["locked"]
    boxes = listed(boxed("cannot_give", modules=["census"]))["boxes"]
    assert [row["key"] for row in boxes["rows"]] == ["cannot_attend"]


def test_the_menu_shows_the_boxs_page_or_welcome_when_that_is_gone():
    """Only a box that is off can name a page that isn't there."""

    def chosen(values):
        """The page the menu shows."""
        pages = listed(values)["boxes"]["pages"]
        return [page["slot"] for page in pages if page["chosen"]]

    assert chosen(EVERY) == ["welcome"]
    assert chosen(boxed(page="own_1")) == ["own_1"]
    assert chosen(boxed("cannot_attend", page="own_7")) == ["welcome"]


def posted(values, *on, asked=ASKED, locked=False, **fields):
    """What the tab's fields make of the boxes' value."""
    data = QueryDict(mutable=True)
    data.setlist("box_offered", asked)
    data.setlist("box", on)
    data.update(fields)
    return posted_boxes(data, values, offered(values), locked=locked)


def test_the_switches_make_the_one_stored_value():
    """Sorted, and none for what always was."""
    assert posted(EVERY, *ASKED, attend_page="welcome") is None
    assert posted(EVERY, "cannot_attend", attend_page="own_1") == {
        "off": ["cannot_give", "cannot_serve"],
        "attend_page": "own_1",
    }
    assert posted(boxed(page="own_1"), *ASKED, attend_page="welcome") is None
    # A box that is off keeps its page, whatever a request says.
    off = {"off": ["cannot_attend"], "attend_page": "own_1"}
    kept = posted(boxed(page="own_1"), *ASKED[1:], attend_page="closing")
    assert kept == off
    # On again without a page: the one it had, or Welcome if that is gone.
    assert (
        posted(boxed("cannot_attend", page="own_1"), *ASKED)
        == boxed(page="own_1")[BOXES]
    )
    assert posted(boxed("cannot_attend", page="own_7"), *ASKED) is None


def test_a_box_that_was_not_drawn_keeps_its_switch():
    """Its module is off, so the tab says nothing of it."""
    values = boxed("cannot_give", modules=["census"])
    assert posted(values, asked=["cannot_attend"]) == {
        "off": ["cannot_attend", "cannot_give"],
        "attend_page": "welcome",
    }
    # Without the fields, as an order alone is posted, nothing changes.
    assert posted_boxes(QueryDict(), values, [], locked=True) == values[BOXES]


@pytest.mark.parametrize("page", ["own_7", "ministry", "member_census", "people", "x"])
def test_no_other_page_is_taken(page):
    """One that isn't there, or that not every Family has."""
    with pytest.raises(UserFacingError):
        posted(EVERY, *ASKED, attend_page=page)


def test_an_incomplete_or_late_list_of_boxes_is_refused():
    """A box doubled, unknown or left out, and any once go-live locked them."""
    for asked, on in (
        (ASKED[:2], ASKED[:2]),
        (ASKED, [*ASKED, "cannot_sing"]),
        (ASKED, ["cannot_give", "cannot_give"]),
        ([], ASKED),
    ):
        with pytest.raises(UserFacingError):
            posted(EVERY, *on, asked=asked)
    with pytest.raises(UserFacingStale):
        posted(EVERY, *ASKED, locked=True)


def said(before, after, *, left_text=False):
    """The review's sentences."""
    names = NAMES | own_pages(before)
    return " ".join(map(str, box_changes(before, after, names, left_text=left_text)))


def test_the_review_says_what_each_change_means():
    """The pages by their names, and what becomes of the texts."""
    assert said(EVERY, EVERY) == ""
    words = said(EVERY, boxed("cannot_give"))
    assert "fill in a pledge" in words and "deletes all Testing answers" in words
    assert "mentions a box that is now off" in words and "Privacy policy" in words
    assert "nobody can skip the question" in said(EVERY, boxed("cannot_serve"))
    moved = said(EVERY, boxed(page="own_1"), left_text=True)
    assert "goes from “Welcome” to “Our building”" in moved
    assert "taken out of the text of “Welcome”" in moved
    assert "edit them after you save" in moved
    assert "Testing" not in moved and "Privacy policy" not in moved
    assert "taken out" not in said(EVERY, boxed(page="census"))
    back = said(boxed("cannot_attend", page="own_1"), EVERY)
    assert "is switched on" in back and "to “Welcome”" in back
    assert "Privacy policy" in back and "now off" not in back
    away = box_changes(
        boxed("cannot_attend", page="census"),
        EVERY,
        NAMES,
        left_text=True,
        left_shown=False,
    )
    [line] = [str(line) for line in away if "taken out" in str(line)]
    assert "“Family information”, a page that is not in the form" in line
    assert "edit" not in line


def test_the_page_of_the_box_says_why_it_stays():
    """Only while the box is on, and not to choose another page once it is locked."""

    def row(values, key="own_1", **options):
        """One page's row."""
        return next(
            row for row in listed(values, **options)["rows"] if row["key"] == key
        )

    held = row(boxed(page="own_1"))
    assert held["own"] and not held["deletable"]
    assert "choose another page for that box" in str(held["required"])
    late = row(boxed(page="own_1"), locked=True)
    assert "choose another" not in str(late["required"])
    assert "You can still move it and edit its text" in str(late["required"])
    assert row(boxed(page="closing"), "closing")["required"]
    for free in (EVERY, boxed("cannot_attend", page="own_1")):
        assert row(free)["deletable"] and not row(free)["required"]


@pytest.mark.parametrize(
    ("page", "name"),
    [
        ("census", "census"),
        ("financial", "financial_enabled"),
        ("additional", "additional_information"),
    ],
)
def test_campaign_settings_keep_the_page_of_the_box(page, name):
    """Said at the setting that asks for the page; not while the box is off."""

    def errors(values):
        """What the form says at that setting once it is switched off."""
        fields = initial_fields(values, digest="a" * 64) | {name: False}
        form = form_for(fields, previous=values)
        form.is_valid()
        return form.errors.get(name, [])

    assert errors(boxed(page=page)) == [str(HOLDS_BOX)]
    assert errors(boxed("cannot_attend", page=page)) == []
    assert errors(EVERY) == []


def test_one_part_leaves_a_text_and_the_others_stay():
    """Nothing else changes, and a list's words that look like one stay."""
    text = f"<p>a</p>{MASS}<p>b</p>{SYSTEM}<ul><li>c</li></ul>"
    assert without_part(text, "mass") == f"<p>a</p><p>b</p>{SYSTEM}<ul><li>c</li></ul>"
    assert without_part("<p>a</p>", "mass") == "<p>a</p>"
    assert without_part(MASS, "mass") == ""


def edited(html, slot, values):
    """The content editor's form for one page's text."""
    data = {"base_digest": "0" * 64, "html": html}
    return ContentForm(data, kind="page", slot=slot, campaign=values)


def test_the_editor_has_the_box_on_its_own_page_only():
    """Its tool, its picture and what Save takes."""
    values = boxed(page="financial")
    for slot, parts in (("financial", ["system", "mass"]), ("welcome", [])):
        form = edited("<p>a</p>", slot, values)
        assert [part.name for part in form.tools.parts] == parts
    assert edited(f"<p>a</p>{MASS}{SYSTEM}", "financial", values).is_valid()
    refused = edited(f"<p>a</p>{MASS}", "welcome", values)
    assert "can't be used in this text" in refused.errors["html"][0]
    assert edited(f"<p>a</p>{MASS}", "own_1", boxed(page="own_1")).is_valid()
    # An own page and Closing need words beside it.
    for slot in ("own_1", "closing"):
        assert not edited(MASS, slot, boxed(page=slot)).is_valid()


def test_a_box_that_is_off_shows_only_where_a_text_places_it():
    """In the editor, so that its place isn't lost unseen; a sample draws nothing."""
    values = boxed("cannot_attend")
    assert editor_tools("page", "welcome", values, "<p>a</p>").parts == ()
    [part] = editor_tools("page", "welcome", values, f"<p>a</p>{MASS}").parts
    assert part.name == "mass" and "switched off" in str(part.label)
    form = edited(f"<p>a</p>{MASS}", "welcome", values)
    assert form.is_valid(), form.errors

    def sample(campaign, slot):
        """One sample's HTML."""
        text = f"<p>a</p>{MASS}"
        value = content(str(uuid4()), slot=slot, html=text)["values"]
        return sample_render(
            value | {"text": prepare_content(text).text},
            parish={"name": "Sample Parish"},
            campaign=campaign,
        )["html"]

    assert sample(values, "welcome") == "<p>a</p>"
    assert "mass.svg" in sample(EVERY, "welcome")
    assert "mass.svg" in sample(boxed(page="own_1"), "own_1")
