"""Union fields and lists of them in the generated pages (#2216 tasks 3.1
and 3.2), against the fake module: what a page draws and a save reads
(UI-R-014), refusals, and how Compare, History and Revert name a variant.

A page is posted as a browser would post it (``sent``): every enabled
input it drew, so each test also holds the two halves, templates and
``forms.parse``, to one naming.
"""

import json
import re
from html.parser import HTMLParser
from typing import Annotated, Literal

import pytest
from pydantic import Field, ValidationError, model_validator

from parishkit.sync.modules import forms, registry, schema, storage
from parishkit.sync.modules.schema import ConfigModel

from .revisions import rewrite_revision
from .test_modules_pages import (
    ADMIN,
    LINK,
    MODULE,
    NAME,
    SOURCES,
    B,
    add_rule,
    region,
    rule_url,
    status_words,
    stored_rule,
)

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fake_module")]

WORKGROUP = {"type": "workgroup", "workgroup": "Readers", "leaders_only": True}
MINISTRY = {"type": "ministry", "ministries": ["Lectors"]}


class Form(HTMLParser):
    """The configuration form's inputs as a browser sends them: in order,
    none in a disabled fieldset or a template; and every id drawn outside
    the templates."""

    def __init__(self, body):
        super().__init__()
        self.pairs, self.ids, self.off, self.templates = [], [], [], 0
        self.inside, self.area, self.select = False, None, None
        self.feed(body)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and attrs.get("id") == "cf-form":
            self.inside = True
        if tag == "template":
            self.templates += 1
        if self.templates:
            return
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag == "fieldset":
            self.off.append("disabled" in attrs)
        if not self.inside or any(self.off):
            return
        if tag == "input" and "name" in attrs:
            if attrs.get("type") != "radio" or "checked" in attrs:
                self.pairs.append((attrs["name"], attrs.get("value", "on")))
        elif tag == "textarea":
            self.area = [attrs["name"], ""]
        elif tag == "select":
            self.select = [attrs["name"], None]
        elif (
            tag == "option"
            and self.select
            and (self.select[1] is None or "selected" in attrs)
        ):
            self.select[1] = attrs["value"]

    def handle_endtag(self, tag):
        if tag == "template":
            self.templates -= 1
        elif self.templates:
            return
        elif tag == "form":
            self.inside = False
        elif tag == "fieldset":
            self.off.pop()
        elif tag == "textarea" and self.area:
            self.pairs.append((self.area[0], self.area[1].removeprefix("\n")))
            self.area = None
        elif tag == "select" and self.select:
            self.pairs.append(tuple(self.select))
            self.select = None

    def handle_data(self, data):
        if self.area:
            self.area[1] += data


def sent(body, drop=(), add=(), **changes):
    """What a page's form posts, as lists by name: without the inputs whose
    names start with one of ``drop``, and with ``changes`` (a field's place
    in the form, "." written "__") and the pairs of ``add``."""
    data = {}
    for name, value in Form(body).pairs:
        if not any(name.startswith(f"cfg:{each}") for each in drop):
            data.setdefault(name, []).append(value)
    for place, value in changes.items():
        data[f"cfg:{place.replace('__', '.')}"] = [value]
    for name, value in add:
        data.setdefault(f"cfg:{name}", []).append(value)
    return data


def page(client, url):
    """A page's HTML."""
    return client.get(url).content.decode()


def post(client, url, data):
    """An in-place save."""
    return client.post(url, data, headers=region("cf-region"))


def delivery():
    """The module-level union as the newest revision stores it."""
    return storage.newest(NAME).document["delivery"]


def save_delivery(value):
    """Save the module-level union as someone else would."""
    return storage.save(
        NAME, {"delivery": value}, actor=B, base=storage.module_base(NAME)
    )


# ---- Drawing and reading ----------------------------------------------------


def test_only_the_chosen_types_fields_are_shown_and_sent(signed_in):
    """Every variant is drawn; all but the chosen one's fieldsets are
    hidden and disabled, so a browser sends none of their inputs
    (UI-R-014)."""
    body = page(signed_in, rule_url(add_rule(sources=SOURCES)))
    assert 'id="v-sources--0--ministry" role="none" data-cf-variant="ministry"' in body
    data = sent(body)
    assert data["cfg:sources"] == ["", "0", "1"]
    assert {name: value for name, value in data.items() if "sources." in name} == {
        "cfg:sources.0.type": ["ministry"],
        "cfg:sources.0.ministry.ministries": ["Lectors"],
        "cfg:sources.1.type": ["workgroup"],
        "cfg:sources.1.workgroup.workgroup": ["Readers"],
        "cfg:sources.1.workgroup.leaders_only": ["on"],
    }


def test_items_have_numbered_titles(signed_in):
    """Each item is a group named by its number, as is its Remove."""
    body = page(signed_in, rule_url(add_rule(sources=SOURCES)))
    for number in (1, 2):
        assert f"data-cf-title>Source {number}</p>" in body
        assert f'aria-label="Remove source {number}"' in body
    assert "Add source</button>" in body


@pytest.mark.parametrize("sources", [[], SOURCES])
def test_an_untouched_form_changes_nothing(signed_in, sources):
    """A page posted as drawn saves no revision, for a record and for the
    module's own union."""
    save_delivery({"type": "folder", "copies": SOURCES})
    record_id = add_rule(sources=sources, link=LINK)
    before = storage.newest(NAME).number
    for url in (rule_url(record_id), MODULE):
        response = post(signed_in, url, sent(page(signed_in, url)))
        assert response.status_code == 200, url
        assert status_words(response).startswith("Nothing changed"), url
    assert storage.newest(NAME).number == before


def test_ids_are_unique_across_items_and_variants(signed_in):
    """UI-A-003: two variants with a field of one name, and a list inside a
    variant, share no id."""
    save_delivery({"type": "folder", "copies": SOURCES})
    for url in (MODULE, rule_url(add_rule(sources=SOURCES))):
        ids = Form(page(signed_in, url)).ids
        assert len(ids) == len(set(ids)), [i for i in ids if ids.count(i) > 1]


def test_a_new_type_drops_the_old_types_fields(signed_in):
    """The new variant is read on its own; nothing of the old one stays,
    even if its inputs are sent, and the revision says what went."""
    record_id = add_rule(sources=[MINISTRY])
    url = rule_url(record_id)
    data = sent(
        page(signed_in, url),
        sources__0__type="workgroup",
        sources__0__workgroup__workgroup="Ushers",
        sources__0__workgroup__leaders_only="off",
    )
    assert post(signed_in, url, data).status_code == 200
    assert stored_rule(record_id)["sources"] == [
        {"type": "workgroup", "workgroup": "Ushers", "leaders_only": False}
    ]
    assert storage.newest(NAME).summary == (
        "Changed Rules › lectors › Sources › Source 1 (Workgroup) › Type,"
        " and 1 more change; dropped Ministries"
    )


def test_hidden_fields_are_not_validated(signed_in):
    """A value only the other type would refuse doesn't block the save."""
    record_id = add_rule(sources=[MINISTRY])
    url = rule_url(record_id)
    data = sent(page(signed_in, url), sources__0__workgroup__workgroup="x" * 99)
    data["cfg:sources.0.ministry.ministries"] = ["Ushers"]
    assert post(signed_in, url, data).status_code == 200
    assert stored_rule(record_id)["sources"][0]["ministries"] == ["Ushers"]


def test_items_are_added_and_removed(signed_in):
    """Removing the first item and adding one: the second keeps its own
    stored value under its own key, and the new one goes last."""
    record_id = add_rule(sources=SOURCES)
    url = rule_url(record_id)
    data = sent(
        page(signed_in, url),
        drop=["sources.0."],
        add=[
            ("sources.n1.type", "ministry"),
            ("sources.n1.ministry.ministries", "Choir\r\nUshers"),
        ],
    )
    data["cfg:sources"] = ["", "1", "n1"]
    assert post(signed_in, url, data).status_code == 200
    assert stored_rule(record_id)["sources"] == [
        WORKGROUP,
        {"type": "ministry", "ministries": ["Choir", "Ushers"]},
    ]


def test_every_item_can_be_removed(signed_in):
    """With only the always-sent empty input left, the list is empty."""
    record_id = add_rule(sources=SOURCES)
    url = rule_url(record_id)
    data = sent(page(signed_in, url), drop=["sources."])
    data["cfg:sources"] = [""]
    assert post(signed_in, url, data).status_code == 200
    assert stored_rule(record_id)["sources"] == []


def test_a_union_that_may_be_empty_offers_not_set(signed_in):
    """The module's own union: chosen, then Not set again."""
    body = page(signed_in, MODULE)
    assert '<option value="" selected>Not set</option>' in body
    data = sent(
        body,
        delivery__type="by-email",
        delivery__by_2d_email__address="office@example.org",
        delivery__by_2d_email__options__when_leaving="keep",
        delivery__by_2d_email__options__tone="plain",
    )
    assert post(signed_in, MODULE, data).status_code == 200
    assert delivery() == {
        "type": "by-email",
        "address": "office@example.org",
        "options": {"when_leaving": "keep", "tone": "plain"},
    }
    data = sent(page(signed_in, MODULE), delivery__type="")
    assert post(signed_in, MODULE, data).status_code == 200
    assert delivery() is None
    assert storage.newest(NAME).summary == (
        "Changed Delivery › Type; dropped Address, When a member leaves"
    )


def test_a_list_inside_a_variant_is_edited_too(signed_in):
    """A union's variant may hold a list of unions of its own."""
    save_delivery({"type": "folder", "copies": SOURCES})
    body = page(signed_in, MODULE)
    data = sent(body, drop=["delivery.folder.copies.0."])
    data["cfg:delivery.folder.copies"] = ["", "1"]
    assert post(signed_in, MODULE, data).status_code == 200
    assert delivery() == {"type": "folder", "address": "reports", "copies": [WORKGROUP]}


def test_what_a_save_would_drop_is_told_to_the_script(signed_in):
    """Each variant says what its fields hold when they hold nothing of
    their own, so the page can name the ones a save drops."""
    found = forms.fields(
        registry.tree(NAME), {"delivery": {"type": "by-email", "address": "a"}}
    )
    (union,) = [item for item in found if item.path == "delivery"]
    email, folder = (json.loads(variant.held) for variant in union.variants)
    assert [item["title"] for item in email] == [
        "Email › Address",
        "Email › Options › When a member leaves",
        "Email › Options › Tone",
    ]
    assert email[0] == {
        "title": "Email › Address",
        "name": "cfg:delivery.by_2d_email.address",
        "value": "",
    }
    assert [item["value"] for item in folder] == ["reports", ""]


# ---- Refusals ----------------------------------------------------------------


def test_errors_are_placed_on_an_items_fields(signed_in):
    """A problem in an item is marked on its own field, found by the item's
    key though another was removed before it, and the summary names the
    item (UI-R-015). Nothing typed is lost."""
    record_id = add_rule(sources=SOURCES)
    url = rule_url(record_id)
    data = sent(
        page(signed_in, url),
        drop=["sources.0."],
        sources__1__workgroup__workgroup="x" * 41,
        add=[("sources.n1.type", "nonsense")],
    )
    data["cfg:sources"] = ["", "1", "n1"]
    response = post(signed_in, url, data)
    assert response.status_code == 400
    body = response.content.decode()
    # The item's number is marked as its title's, which may change.
    assert (
        'href="#f-sources--1--workgroup--workgroup"'
        ' data-error-for="f-sources--1--workgroup--workgroup">'
        '<span data-error-item="f-sources--1-title">Source 1</span>'
        " › Workgroup: Enter at most 40 characters." in body
    )
    assert (
        'data-error-for="f-sources--n1--type">'
        '<span data-error-item="f-sources--n1-title">Source 2</span>'
        " › Type: Choose a type." in body
    )
    assert {"f-sources--1-title", "f-sources--n1-title"} <= set(Form(body).ids)
    again = sent(body)
    assert again["cfg:sources"] == ["", "1", "n1"]
    assert again["cfg:sources.1.workgroup.workgroup"] == ["x" * 41]
    # Fixed and sent again, the item still is the one stored second.
    again["cfg:sources.1.workgroup.workgroup"] = ["Readers"]
    again["cfg:sources.n1.type"] = ["ministry"]
    assert post(signed_in, url, again).status_code == 200
    assert stored_rule(record_id)["sources"] == [
        WORKGROUP,
        {"type": "ministry", "ministries": []},
    ]


def test_an_out_of_date_save_keeps_the_items_sent(signed_in):
    """UI-R-004: refused, with the edits still there and nothing saved."""
    record_id = add_rule(sources=SOURCES)
    url = rule_url(record_id)
    data = sent(page(signed_in, url), drop=["sources.0."])
    data["cfg:sources"] = ["", "1"]
    storage.save_record(
        NAME,
        "rules",
        record_id,
        {**stored_rule(record_id), "priority": 9},
        actor=B,
        base=storage.record_base(NAME, record_id),
    )
    response = post(signed_in, url, data)
    assert response.status_code == 409
    assert sent(response.content.decode())["cfg:sources"] == ["", "1"]
    assert stored_rule(record_id)["sources"] == SOURCES


def test_adding_a_record_refused_keeps_its_items(signed_in):
    """Add, refused for its group address: the new items are still there."""
    url = f"{MODULE}rules/new/"
    data = sent(
        page(signed_in, url),
        add=[
            ("sources", "n1"),
            ("sources.n1.type", "workgroup"),
            ("sources.n1.workgroup.workgroup", "Ushers"),
            ("sources.n1.workgroup.leaders_only", "off"),
        ],
    )
    response = post(signed_in, url, data)
    assert response.status_code == 400
    again = sent(response.content.decode(), group="ushers@example.org")
    assert post(signed_in, url, again).status_code == 200
    (rule,) = storage.newest(NAME).document["rules"]
    assert rule["sources"] == [
        {"type": "workgroup", "workgroup": "Ushers", "leaders_only": False}
    ]


def test_a_duplicate_copies_the_items_shown(signed_in):
    """Duplicate shows the sources as fields, and Add saves what it shows."""
    source = add_rule(sources=SOURCES)
    body = page(signed_in, f"{MODULE}rules/new/?from={source}")
    data = sent(body, drop=["sources.0."], group="copy@example.org")
    data["cfg:sources"] = ["", "1"]
    assert post(signed_in, f"{MODULE}rules/new/", data).status_code == 200
    assert storage.newest(NAME).document["rules"][1]["sources"] == [WORKGROUP]


def test_a_type_that_is_no_choice_is_shown_and_can_be_fixed(signed_in):
    """Config failing today's checks, in the right shape: the type is an
    extra choice, kept by a form that doesn't touch it, fixed by choosing."""
    rule = registry.tree(NAME).child("rules").item
    odd = {"type": "retired", "name": "x"}
    shown = forms.fields(rule, {"sources": [odd]})
    (sources,) = [item for item in shown if item.path == "sources"]
    picker = sources.children[0].picker
    assert picker.choices[-1] == ("retired", "Retired (not a valid choice)")
    kept = {"cfg:sources": ["", "0"], "cfg:sources.0.type": "retired"}
    assert forms.parse(rule, kept, {"sources": [odd]})["sources"] == [odd]
    fixed = {**kept, "cfg:sources.0.type": "ministry"}
    assert forms.parse(rule, fixed, {"sources": [odd]})["sources"] == [
        {"type": "ministry", "ministries": []}
    ]


def test_odd_item_keys_are_ignored():
    """Only a stored index or a new item's key names an item, once."""
    rule = registry.tree(NAME).child("rules").item
    data = {
        "cfg:sources": ["", "1", "1", "NEW", "-1", "n1.x", "9" * 9, "7", "2"]
        + ["01", "001", "00", "n01", "n0", "\u0661"],
        "cfg:sources.1.type": "workgroup",
        "cfg:sources.7.type": "ministry",
        "cfg:sources.2.type": "ministry",
    }
    keys = {}
    # Two items are stored: 7 and 2 (the first past the end) are new ones.
    part = forms.parse(rule, data, {"sources": SOURCES}, keys=keys)
    assert keys == {"sources": ["1", "7", "2"]}
    assert [item["type"] for item in part["sources"]] == [
        "workgroup",
        "ministry",
        "ministry",
    ]


def test_a_new_type_starts_from_its_own_defaults(signed_in):
    """Two variants with a field of one name ("address"): what the old type
    held there is never drawn in, nor read as, the new type's."""
    tree = registry.tree(NAME)
    stored = {"delivery": {"type": "by-email", "address": "one\ntwo"}}
    (union,) = [item for item in forms.fields(tree, stored) if item.path == "delivery"]
    email, folder = ([each.value for each in v.fields] for v in union.variants)
    assert email[0] == "" and union.variants[0].fields[0].note
    assert folder[0] == "reports" and not union.variants[1].fields[0].note
    post = {
        "cfg:delivery.type": "folder",
        "cfg:delivery.folder.address": "minutes",
        "cfg:delivery.folder.copies": [""],
    }
    assert forms.parse(tree, post, stored)["delivery"] == {
        "type": "folder",
        "address": "minutes",
        "copies": [],
    }


def test_a_refused_module_save_keeps_the_items_sent(signed_in):
    """The items still go by the keys they were sent with, so the one left
    is not taken for the one removed when the form is sent again."""
    save_delivery({"type": "folder", "copies": SOURCES})
    data = sent(
        page(signed_in, MODULE), drop=["delivery.folder.copies.0."], retries="99"
    )
    data["cfg:delivery.folder.copies"] = ["", "1"]
    response = post(signed_in, MODULE, data)
    assert response.status_code == 400
    again = sent(response.content.decode(), retries="3")
    assert again["cfg:delivery.folder.copies"] == ["", "1"]
    assert post(signed_in, MODULE, again).status_code == 200
    assert delivery()["copies"] == [WORKGROUP]


def test_a_refused_duplicate_keeps_the_items_sent(signed_in):
    """Add, from a copy, refused: its items keep their keys too."""
    source = add_rule(sources=SOURCES)
    body = page(signed_in, f"{MODULE}rules/new/?from={source}")
    data = sent(body, drop=["sources.0."], group="")
    data["cfg:sources"] = ["", "1"]
    response = post(signed_in, f"{MODULE}rules/new/", data)
    assert response.status_code == 400
    assert sent(response.content.decode())["cfg:sources"] == ["", "1"]


def test_an_unknown_types_fields_are_shown_and_named_when_dropped(signed_in):
    """A stored type that is no longer a choice: its fields are on the page,
    read-only, the line under Type is told of each that holds something,
    and the save that drops them names them."""
    retired = {"type": "retired", "name": "x", "days": ["Mon"], "note": ""}
    record_id = stuck(sources=[retired])
    url = rule_url(record_id)
    body = page(signed_in, url)
    assert 'id="f-sources--0--retired--days"' in body
    (sources,) = [
        item
        for item in forms.fields(
            registry.tree(NAME).child("rules").item, {"sources": [retired]}
        )
        if item.path == "sources"
    ]
    unknown = sources.children[0].variants[-1]
    assert unknown.chosen and unknown.kind == "retired"
    assert [(each.summary, bool(each.note)) for each in unknown.fields] == [
        ("x", True),
        ("Mon", True),
        ("(blank)", True),
    ]
    assert json.loads(unknown.held) == [
        {"title": "Retired › Name", "kept": True},
        {"title": "Retired › Days", "kept": True},
        {"title": "Retired › Note", "kept": False},
    ]
    data = sent(body, sources__0__type="ministry")
    assert post(signed_in, url, data).status_code == 200
    assert stored_rule(record_id)["sources"] == [{"type": "ministry", "ministries": []}]
    assert storage.newest(NAME).summary.endswith("› Type; dropped Name, Days")


def test_what_is_told_to_the_script_follows_the_lists_and_groups_defaults():
    """A group's own default, not its fields', is what it holds when it
    holds nothing of its own; an item a list has by default says so for
    each of its fields, as its key doesn't change when it is edited; and a
    field with no input says whether it holds something."""

    class Row(ConfigModel):
        """A plain group."""

        word: str = ""

    class Small(ConfigModel):
        """An item's variant."""

        type: Literal["small"] = "small"
        size: int = 1

    class Large(ConfigModel):
        """Another."""

        type: Literal["large"] = "large"

    class Pair(ConfigModel):
        """A group."""

        left: str = "a"
        right: str = "b"

    Size = Annotated[Small | Large, Field(discriminator="type")]

    class Full(ConfigModel):
        """A variant with each kind of default."""

        type: Literal["full"] = "full"
        pair: Pair = Field(default_factory=lambda: Pair(left="c"))
        needed: Pair
        sizes: list[Size] = Field(default_factory=lambda: [Small(size=7)])
        rows: list[Row] = Field(default_factory=list)

    class Empty(ConfigModel):
        """Another."""

        type: Literal["empty"] = "empty"

    class Config(ConfigModel):
        """One union."""

        side: Annotated[Full | Empty, Field(discriminator="type")]

    stored = {"type": "full", "needed": {}, "rows": [{"word": "x"}]}
    (side,) = forms.fields(schema.read(Config), {"side": stored})
    pair, needed, sizes, rows = side.variants[0].fields
    assert [each.value == each.start for each in pair.children] == [True, True]
    assert [each.value == each.start for each in needed.children] == [True, True]
    held = json.loads(side.variants[0].held)
    assert held[-1] == {"title": "Full › Rows", "kept": True}
    (told,) = [each for each in held if each["title"] == "Full › Sizes"]
    assert told["value"] == "0"
    assert [(each["name"], each["value"]) for each in told["inside"]] == [
        ("cfg:side.full.sizes.0.type", "small"),
        ("cfg:side.full.sizes.0.small.size", "7"),
    ]


def test_a_type_named_type_shares_no_id(signed_in):
    """UI-A-003: the fields of a variant whose type is the word "type" are
    not its select."""
    from django.template.loader import render_to_string

    class Word(ConfigModel):
        """The variant."""

        type: Literal["type"] = "type"
        drops: str = ""

    class Other(ConfigModel):
        """Another."""

        type: Literal["other"] = "other"

    class Config(ConfigModel):
        """One union."""

        side: Annotated[Word | Other, Field(discriminator="type")]

    (side,) = forms.fields(schema.read(Config), {"side": {"type": "type"}})
    ids = Form(render_to_string(side.template, {"field": side})).ids
    assert len(ids) == len(set(ids)), [i for i in ids if ids.count(i) > 1]


def test_a_union_that_must_be_set_asks_for_a_type():
    """A required union starts with no type; saving so is refused on its
    Type."""

    class Left(ConfigModel):
        """A variant."""

        type: Literal["left"] = "left"

    class Right(ConfigModel):
        """Another."""

        type: Literal["right"] = "right"

    class Config(ConfigModel):
        """One required union."""

        side: Annotated[Left | Right, Field(discriminator="type")]

    tree = schema.read(Config)
    (side,) = forms.fields(tree, {})
    assert side.picker.value == "" and side.picker.choices == [
        ("left", "Left"),
        ("right", "Right"),
    ]
    assert forms.parse(tree, {"cfg:side.type": ""}, {}) == {"side": {}}
    marks = forms.place({"side": "Choose a type."}, forms.flat([side]), "", tree)
    assert forms.mark([side], marks) == [
        {
            "href": "#f-side--type",
            "id": "f-side--type",
            "crumbs": (("Side", ""),),
            "text": "Type: Choose a type.",
        }
    ]


def test_a_problem_with_no_field_of_its_own_is_listed_by_name(signed_in):
    """An unknown key inside a union isn't about its type: it is listed in
    the summary, never marked on the Type select, whose union it goes
    with."""
    tree = registry.tree(NAME)
    copies = [{"type": "ministry"}]
    stored = {"delivery": {"type": "folder", "copies": copies}}
    wrong = "This isn't one of these settings."
    marks = forms.place(
        {"delivery.bogus": wrong, "delivery.copies.0.bogus": wrong},
        forms.flat(forms.fields(tree, stored)),
        "",
        tree,
        stored,
    )
    assert marks.fields == {}
    assert marks.general == [
        {
            "crumbs": (("Delivery", ""),),
            "text": f"an unexpected field: {wrong}",
            "inside": "f-delivery--type",
        },
        {
            "crumbs": (("Item 1", "f-delivery--folder--copies--0-title"),),
            "text": f"an unexpected field: {wrong}",
            "inside": "f-delivery--folder--copies--0--type",
        },
    ]


def test_types_that_read_alike_are_refused_at_registration():
    """A Type select sends text, so 1 and "1" can't both be types."""

    class Text(ConfigModel):
        """A type that is text."""

        type: Literal["1"] = "1"

    class Number(ConfigModel):
        """A type that is a number."""

        type: Literal[1] = 1

    class Config(ConfigModel):
        """Both."""

        side: Annotated[Text | Number, Field(discriminator="type")]

    with pytest.raises(schema.SchemaError, match="side: two variants have the type 1"):
        schema.read(Config)


def test_duplicate_blanks_unique_fields_inside_unions():
    """A variant's field marked unique isn't copied either, in a union or
    in a list of them."""

    class Named(ConfigModel):
        """A variant with a unique field."""

        type: Literal["named"] = "named"
        code: str = Field("", json_schema_extra={"unique": True})
        note: str = ""

    class Other(ConfigModel):
        """Another variant."""

        type: Literal["other"] = "other"

    Both = Annotated[Named | Other, Field(discriminator="type")]

    class Config(ConfigModel):
        """A union and a list of them."""

        one: Both = Field(default_factory=Other)
        many: list[Both] = Field(default_factory=list)

    named = {"type": "named", "code": "a", "note": "b"}
    values = {"one": named, "many": [named, {"type": "other"}]}
    assert forms.blank_unique(schema.read(Config), values) == {
        "one": {"type": "named", "note": "b"},
        "many": [{"type": "named", "note": "b"}, {"type": "other"}],
    }


# ---- Compare, History and Revert (3.2) ---------------------------------------


def changes(old, new):
    """The differences between two lists of sources, after the record."""
    tree = registry.tree(NAME)
    before, after = (
        {"rules": [{"id": "r", "group": "g", "sources": sources}]}
        for sources in (old, new)
    )
    return [
        (schema.SEPARATOR.join(change.path[3:]), change.action, change.old, change.new)
        for change in schema.diff(before, after, tree)
    ]


def test_removing_an_item_is_one_change():
    """The items after it moved up, which is no change of theirs; an item
    edited in the same save is compared with itself."""
    choir = {"type": "ministry", "ministries": ["Choir"]}
    assert changes([MINISTRY, WORKGROUP, choir], [WORKGROUP, choir]) == [
        ("Source 1 (Ministry)", "removed", "Source 1 (Ministry)", None)
    ]
    assert changes([MINISTRY, WORKGROUP], [{**WORKGROUP, "workgroup": "Ushers"}]) == [
        ("Source 1 (Ministry)", "removed", "Source 1 (Ministry)", None),
        ("Source 1 (Workgroup) › Workgroup", "changed", "Readers", "Ushers"),
    ]
    assert changes([WORKGROUP], [WORKGROUP, MINISTRY]) == [
        ("Source 2 (Ministry)", "added", None, "Source 2 (Ministry)")
    ]


def test_a_single_unions_changes_name_its_variant():
    """A union that isn't in a list is named by its variant too."""
    tree = registry.tree(NAME)
    old = {"delivery": {"type": "folder", "address": "a", "copies": []}}
    new = {"delivery": {"type": "folder", "address": "b", "copies": []}}
    (change,) = schema.diff(old, new, tree)
    assert change.where == "Delivery (Folder) › Folder name"
    (kind, held) = schema.diff({"delivery": None}, new, tree)
    assert (kind.where, kind.old, kind.new) == (
        "Delivery (Folder) › Type",
        "",
        "Folder",
    )
    assert (held.where, held.old, held.new) == (
        "Delivery (Folder) › Folder name",
        None,
        "b",
    )


def test_compare_shows_what_a_new_type_dropped(signed_in):
    """Compare names the variants and each field that went or came."""
    record_id = add_rule(sources=[MINISTRY])
    url = rule_url(record_id)
    data = sent(
        page(signed_in, url),
        sources__0__type="workgroup",
        sources__0__workgroup__workgroup="Ushers",
        sources__0__workgroup__leaders_only="off",
    )
    assert post(signed_in, url, data).status_code == 200
    number = storage.newest(NAME).number
    body = page(signed_in, f"{url}?tab=history&compare={number}")
    for where in (
        "Sources › Source 1 (Workgroup) › Type",
        "Sources › Source 1 (Ministry) › Ministries",
        "Sources › Source 1 (Workgroup) › Workgroup",
    ):
        assert f"<h4>{where}</h4>" in body
    assert "dropped Ministries" in body


def test_a_revert_restores_the_whole_variant(signed_in):
    """Reverting across a change of type puts back the old type and its
    fields together, with none of the newer one's."""
    record_id = add_rule(sources=[MINISTRY])
    first = storage.newest(NAME).number
    storage.save_record(
        NAME,
        "rules",
        record_id,
        {**stored_rule(record_id), "sources": [WORKGROUP]},
        actor=B,
        base=storage.record_base(NAME, record_id),
    )
    response = post(
        signed_in,
        rule_url(record_id, "revert/"),
        {"number": first, "base": storage.record_base(NAME, record_id)},
    )
    assert response.status_code == 200
    assert stored_rule(record_id)["sources"] == [MINISTRY]


@pytest.mark.parametrize("whole", [True, False], ids=["module", "record"])
def test_a_revert_to_a_variant_failing_the_checks_is_refused(monkeypatch, whole):
    """The result is validated as a whole: a variant that no longer passes
    refuses the revert, named by its variant, and nothing is saved."""
    long = {**WORKGROUP, "workgroup": "x" * 41}
    record_id = add_rule(sources=[WORKGROUP])
    first = storage.newest(NAME)
    document = json.loads(json.dumps(first.document))
    document["rules"][0]["sources"] = [long]
    original = storage.revision_of

    def older(name, number):
        """The first revision as an older Sync, with no limit, saved it."""
        revision = original(name, number)
        if number == first.number:
            revision.document = document
        return revision

    storage.save_record(
        NAME,
        "rules",
        record_id,
        {**stored_rule(record_id), "sources": [MINISTRY]},
        actor=B,
        base=storage.record_base(NAME, record_id),
    )
    monkeypatch.setattr(storage, "revision_of", older)
    newest = storage.newest(NAME).number
    with pytest.raises(storage.Refused) as refused:
        storage.revert(
            NAME,
            first.number,
            actor=ADMIN,
            base=newest if whole else storage.record_base(NAME, record_id),
            record=None if whole else ("rules", record_id),
        )
    assert (
        "Sources › Source 1 (Workgroup) › Workgroup: Enter at most 40 characters."
        in refused.value.message
    )
    assert storage.newest(NAME).number == newest


# ---- Config that fails today's checks, fixed a part at a time ----------------


LONG = {"type": "workgroup", "workgroup": "x" * 41, "leaders_only": True}


def stuck(**fields):
    """A rule whose sources (``fields``) an older Sync, with no limit on a
    workgroup's length, saved; its id."""
    record_id = add_rule()
    revision = storage.newest(NAME)
    revision.document["rules"][0].update(fields)
    rewrite_revision(revision)
    return record_id


def submit(client, record_id, keys, **changes):
    """A rule's page saved with only the items of ``keys``, and changes."""
    url = rule_url(record_id)
    data = sent(page(client, url), **changes)
    data["cfg:sources"] = ["", *keys]
    return post(client, url, data)


@pytest.mark.parametrize(
    ("sources", "keys"),
    [
        ([MINISTRY, LONG], ["1"]),
        ([LONG, MINISTRY, LONG], ["0", "2"]),
        ([LONG, LONG], ["1"]),
        ([LONG, LONG, LONG], ["0", "2"]),
    ],
)
def test_an_item_keeps_its_problem_when_another_is_removed(signed_in, sources, keys):
    """Removing one item moves the others up, which adds no problem."""
    record_id = stuck(sources=sources)
    response = submit(signed_in, record_id, keys)
    assert response.status_code == 200, response.content.decode()
    assert stored_rule(record_id)["sources"] == [sources[int(key)] for key in keys]


def test_an_items_own_problem_can_stay_while_it_is_edited(signed_in):
    """An edit beside the problem, in the item it is in, adds none."""
    record_id = stuck(sources=[MINISTRY, LONG])
    changes = {"sources__1__workgroup__leaders_only": "off"}
    assert submit(signed_in, record_id, ["1"], **changes).status_code == 200
    assert stored_rule(record_id)["sources"] == [{**LONG, "leaders_only": False}]


def test_an_item_inside_a_variant_keeps_its_problem_too(signed_in):
    """The module's own settings, whose list is inside a union's variant:
    the same, by the keys its form sends."""
    save_delivery({"type": "folder", "copies": SOURCES})
    revision = storage.newest(NAME)
    revision.document["delivery"]["copies"] = [MINISTRY, LONG, WORKGROUP]
    rewrite_revision(revision)
    place = "delivery__folder__copies__{}__workgroup__{}"
    data = sent(page(signed_in, MODULE), **{place.format(1, "leaders_only"): "off"})
    data["cfg:delivery.folder.copies"] = ["", "1", "2"]
    spread = {
        **data,
        f"cfg:{place.format(2, 'workgroup').replace('__', '.')}": "y" * 41,
    }
    assert post(signed_in, MODULE, spread).status_code == 400
    assert post(signed_in, MODULE, data).status_code == 200
    assert delivery()["copies"] == [{**LONG, "leaders_only": False}, WORKGROUP]


@pytest.mark.parametrize("sources", [[LONG, WORKGROUP], [LONG, LONG, WORKGROUP]])
def test_an_item_never_inherits_a_removed_ones_problem(signed_in, sources):
    """The same problem typed into another item is a new one, though that
    item now stands where the one with the problem stood."""
    record_id = stuck(sources=sources)
    last = str(len(sources) - 1)
    changes = {f"sources__{last}__workgroup__workgroup": "y" * 41}
    response = submit(signed_in, record_id, [last], **changes)
    assert response.status_code == 400
    assert stored_rule(record_id)["sources"] == sources


def test_an_added_item_never_inherits_a_problem(signed_in):
    """Nor does a new item take over a removed one's."""
    record_id = stuck(sources=[LONG])
    changes = {
        "sources__n1__type": "workgroup",
        "sources__n1__workgroup__workgroup": "y" * 41,
        "sources__n1__workgroup__leaders_only": "off",
    }
    assert submit(signed_in, record_id, ["n1"], **changes).status_code == 400
    assert stored_rule(record_id)["sources"] == [LONG]


def checks(tree, old, new, items=None):
    """Whether a write of ``new`` over ``old``, which fails the checks of
    ``tree``'s model, is accepted (as adding no problem)."""

    def refused(document):
        """The refusal of a document."""
        with pytest.raises(ValidationError) as caught:
            tree.model.model_validate(document)
        kinds = schema.error_types(caught.value, tree)
        return storage.Invalid(schema.plain_errors(caught.value, tree), kinds)

    before = storage.stable_errors(refused(old), old, tree)
    try:
        storage.toward_valid(tree, new, refused(new), before, old, items)
    except storage.Invalid:
        return False
    return True


def test_a_variants_own_problem_is_not_anothers():
    """A problem of the whole variant (its model's own check) goes with its
    type: another variant failing its own check is a new problem, and so
    is another type that is no choice."""

    class Checked(ConfigModel):
        """A variant that refuses a name of "bad"."""

        name: str = ""
        other: int = 0

        @model_validator(mode="after")
        def not_bad(self):
            """The check of the whole variant."""
            if self.name == "bad":
                raise ValueError("The name is bad.")
            return self

    class One(Checked):
        """A variant."""

        type: Literal["one"] = "one"

    class Two(Checked):
        """Another, with the same check."""

        type: Literal["two"] = "two"

    Either = Annotated[One | Two, Field(discriminator="type")]

    class Config(ConfigModel):
        """One union and a list of them."""

        side: Either = Field(default_factory=One)
        many: list[Either] = Field(default_factory=list)

    tree = schema.read(Config)
    bad, other = {"type": "one", "name": "bad"}, {"type": "two", "name": "bad"}
    assert checks(tree, {"side": bad}, {"side": {**bad, "other": 1}})
    assert not checks(tree, {"side": bad}, {"side": other})
    assert not checks(tree, {"side": {"type": "x"}}, {"side": {"type": "y"}})
    assert checks(tree, {"side": {"type": "x"}}, {"side": {"type": "x"}, "many": []})
    keyed = (storage.MODULE, {"many": ["0"]})
    assert checks(tree, {"many": [bad]}, {"many": [{**bad, "other": 1}]}, keyed)
    assert not checks(tree, {"many": [bad]}, {"many": [other]}, keyed)


def test_a_key_past_the_stored_items_is_a_new_item(signed_in):
    """A key that names no stored item gives its item no stored problem."""
    record_id = stuck(sources=[LONG])
    changes = {
        "sources__5__type": "workgroup",
        "sources__5__workgroup__workgroup": "x" * 41,
        "sources__5__workgroup__leaders_only": "on",
    }
    assert submit(signed_in, record_id, ["5"], **changes).status_code == 400
    assert stored_rule(record_id)["sources"] == [LONG]


def test_the_keys_sent_are_the_edited_records_only(signed_in):
    """Another record's failing items are compared as stored, not by the
    keys the edited one's form sent, though its list is as long."""
    stuck_id = stuck(sources=[LONG])
    record_id = add_rule(group="ushers@example.org", sources=SOURCES)
    assert submit(signed_in, record_id, ["1"]).status_code == 200
    assert stored_rule(record_id)["sources"] == [WORKGROUP]
    assert stored_rule(stuck_id)["sources"] == [LONG]


def test_a_list_inside_an_item_is_matched_by_its_items_keys():
    """An item's own list goes by the keys sent under the item's key, not
    under its new position."""

    class Leaf(ConfigModel):
        """An inner item."""

        type: Literal["leaf"] = "leaf"
        name: str = Field("", max_length=3)

    class Bud(ConfigModel):
        """Another."""

        type: Literal["bud"] = "bud"

    class Branch(ConfigModel):
        """An item with a list of its own."""

        type: Literal["branch"] = "branch"
        leaves: list[Annotated[Leaf | Bud, Field(discriminator="type")]] = []

    class Stump(ConfigModel):
        """An item without."""

        type: Literal["stump"] = "stump"

    class Config(ConfigModel):
        """The list."""

        parts: list[Annotated[Branch | Stump, Field(discriminator="type")]] = []

    tree = schema.read(Config)

    def branch(*names):
        """An item with these inner items."""
        leaves = [{"type": "leaf", "name": name} for name in names]
        return {"type": "branch", "leaves": leaves}

    old = {"parts": [{"type": "stump"}, branch("a", "long")]}
    keys = {"parts": ["1"], "parts.1.branch.leaves": ["1"]}
    new = {"parts": [branch("longer")]}
    assert checks(tree, old, new, (storage.MODULE, keys))
    keys["parts.1.branch.leaves"] = ["0"]
    assert not checks(tree, old, new, (storage.MODULE, keys))


def test_a_save_that_drops_an_unknown_key_says_so(signed_in):
    """A page posted as drawn has no input for a key the schema doesn't
    know, so the save drops it: the revision names it."""
    record_id = stuck(sources=[{**MINISTRY, "old_note": "keep me"}], old_rule="x")
    url = rule_url(record_id)
    assert post(signed_in, url, sent(page(signed_in, url))).status_code == 200
    assert stored_rule(record_id)["sources"] == [MINISTRY]
    assert storage.newest(NAME).summary == (
        "Dropped Rules › lectors › Sources › Source 1 (Ministry) › Old note, Old rule"
    )


def test_a_union_in_the_wrong_shape_is_shown_and_kept():
    """A stored value that is no union at all is never drawn as Not set,
    which a save would then store in its place."""
    tree = registry.tree(NAME)
    stored = {"delivery": "text"}
    (union,) = [item for item in forms.fields(tree, stored) if item.path == "delivery"]
    assert (union.summary, union.note) == (
        "can't be shown (stored as text)",
        forms.KIND,
    )
    sent_form = {"cfg:delivery.type": ""}
    assert forms.parse(tree, sent_form, stored)["delivery"] == "text"
    assert schema.shape_problem(stored, tree) == (
        "Delivery is stored as text, not a group of fields"
    )


def test_the_blank_item_goes_by_the_key_the_script_replaces(signed_in):
    """Add copies the list's blank item and puts a new key wherever NEW
    stands (config-form.js), so each of its names and ids has it."""
    body = page(signed_in, rule_url(add_rule(sources=SOURCES)))
    blank = body.split("<template data-cf-blank>")[1].split("</template>")[0]
    assert 'value="NEW" data-cf-key' in blank
    names = re.findall(r' name="([^"]*)"', blank)
    ids = re.findall(r' id="([^"]*)"', blank)
    assert names.count("cfg:sources") == 1 and "cfg:sources.NEW.type" in names
    assert all("sources.NEW." in name for name in names if name != "cfg:sources")
    assert ids and all("sources--NEW" in each for each in ids)


def test_problems_follow_items_in_groups_variants_and_plain_lists():
    """The same rule for a list in a group, one in a variant, and a list of
    lines, whose lines are only what they hold: one that is no longer a
    stored line is a new one. A new type's field is new too, though the old
    type had one of its name with the same problem."""

    class One(ConfigModel):
        """A variant."""

        type: Literal["one"] = "one"
        name: str = Field("", max_length=3)

    class Two(ConfigModel):
        """One with a field of the same name, and lines."""

        type: Literal["two"] = "two"
        name: str = Field("", max_length=3)
        lines: list[Annotated[str, Field(max_length=3)]] = Field(default_factory=list)

    Either = Annotated[One | Two, Field(discriminator="type")]

    class Team(ConfigModel):
        """A group with a list of unions."""

        parts: list[Either] = Field(default_factory=list)

    class Config(ConfigModel):
        """The group and a union."""

        team: Team = Field(default_factory=Team)
        side: Either = Field(default_factory=One)

    tree = schema.read(Config)
    good, bad = {"type": "one", "name": "a"}, {"type": "one", "name": "long"}

    def parts(*items):
        """A document with these parts."""
        return {"team": {"parts": list(items)}}

    def keyed(*keys):
        """The keys a form sent for them."""
        return (storage.MODULE, {"team.parts": list(keys)})

    assert checks(tree, parts(good, bad), parts(bad), keyed("1"))
    assert checks(tree, parts(good, bad), parts(bad))
    assert checks(tree, parts(bad, bad), parts(bad))
    assert not checks(tree, parts(bad, good), parts(bad, bad), keyed("0", "1"))
    assert not checks(tree, parts(bad, good), parts(bad, bad))
    worse = {"type": "one", "name": "longer"}
    assert checks(tree, parts(bad, good), parts(worse), keyed("0"))
    assert not checks(tree, parts(bad, good), parts(worse), keyed("1"))
    retyped = {"type": "two", "name": "long"}
    assert not checks(tree, parts(bad), parts(retyped), keyed("0"))
    assert not checks(tree, {"side": bad}, {"side": retyped})

    def lines(*held):
        """A document whose side holds these lines."""
        return {"side": {"type": "two", "lines": list(held)}}

    assert checks(tree, lines("a", "long"), lines("long"))
    assert checks(tree, lines("long", "a", "long"), lines("long", "long", "b"))
    assert not checks(tree, lines("long", "a"), lines("other"))
    assert not checks(tree, lines("long", "a"), lines("long", "long"))
