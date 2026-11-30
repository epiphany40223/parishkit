"""The config schema reader, plain-language errors and diffs (#2216, 1.3)."""

from typing import Literal

import pytest
from pydantic import BaseModel, Field, ValidationError

from parishkit.sync.modules import schema
from parishkit.sync.modules.schema import ConfigModel, Record

from .fake_module import FakeConfig


@pytest.fixture(scope="module")
def tree():
    """The fake module's schema."""
    return schema.read(FakeConfig)


def test_every_field_kind_is_read(tree):
    """Scalars, choices, lists, groups, a collection and a union are each
    read with their title, help and widget hint."""
    kinds = {child.name: child.kind for child in tree.children}
    assert kinds == {
        "display_name": "text",
        "retries": "integer",
        "threshold": "decimal",
        "notify": "bool",
        "report_to": "text",
        "keywords": "list",
        "options": "group",
        "rules": "collection",
    }
    name = tree.child("display_name")
    assert (name.title, name.help, name.widget, name.default) == (
        "Display name",
        "Shown in reports.",
        "wide",
        "Example Parish",
    )
    assert tree.child("report_to").nullable
    assert tree.child("keywords").item.kind == "text"
    options = tree.child("options")
    assert options.child("when_leaving").choices == ("remove", "keep")
    assert options.child("tone").choices == ("plain", "warm")


def test_a_collection_holds_records_and_hides_their_id(tree):
    """A record's id is the framework's: never a field of the page."""
    rule = tree.child("rules").item
    assert [child.name for child in rule.children] == [
        "group",
        "enabled",
        "priority",
        "sources",
    ]
    assert rule.child("group").required


def test_a_union_has_one_group_per_type(tree):
    """A union's variants are keyed by their type, without the type field."""
    source = tree.child("rules").item.child("sources").item
    assert source.kind == "union" and source.title == "Source"
    assert sorted(source.variants) == ["ministry", "workgroup"]
    assert [c.name for c in source.variants["workgroup"].children] == [
        "workgroup",
        "leaders_only",
    ]
    assert source.variants["ministry"].title == "Ministry"


def test_no_annotation_is_a_reference_until_2217():
    """References are a reserved kind; #2217 supplies the types."""
    assert "reference" in schema.KINDS
    assert schema.reference_kind(str) is None


class Loose(BaseModel):
    """A model that would drop unknown keys."""

    name: str = ""


class Sub(Record):
    """A record."""

    name: str = ""


class Plain(ConfigModel):
    """A model that is not a record."""

    name: str = ""


class A(ConfigModel):
    """A variant."""

    type: Literal["a"] = "a"


class B(ConfigModel):
    """Another variant."""

    type: Literal["b"] = "b"


@pytest.mark.parametrize(
    ("annotation", "words"),
    [
        (dict[str, str], "unsupported type"),
        (set[str], "unsupported type"),
        (list[list[str]], "lists of lists"),
        (Loose, "must derive from ConfigModel"),
        (Sub, "top-level list"),
        (A | B, "discriminator"),
    ],
)
def test_unsupported_fields_are_refused_by_name(annotation, words):
    """A gap in the renderer is found at registration, naming the field."""

    class Config(ConfigModel):
        """One field of the shape under test."""

        odd: annotation = None  # type: ignore[valid-type]

    with pytest.raises(schema.SchemaError, match=words) as raised:
        schema.read(Config)
    assert "odd" in str(raised.value)


def test_a_top_level_list_of_models_must_be_records():
    """A collection's records need the framework's id."""

    class Config(ConfigModel):
        """A top-level list of plain models."""

        things: list[Plain] = []

    with pytest.raises(schema.SchemaError, match="derive from Record"):
        schema.read(Config)


def test_records_are_only_top_level():
    """A nested list of records is refused: records are found by id in a
    top-level collection."""

    class Inner(ConfigModel):
        """A group holding records."""

        subs: list[Sub] = []

    class Config(ConfigModel):
        """The root."""

        inner: Inner = Field(default_factory=Inner)

    with pytest.raises(schema.SchemaError, match="top-level"):
        schema.read(Config)


def errors_for(document, tree):
    """The plain errors for an invalid document."""
    with pytest.raises(ValidationError) as raised:
        FakeConfig.model_validate(document)
    return schema.plain_errors(raised.value, tree)


def test_errors_are_plain_and_keyed_by_field_path(tree):
    """Sync's words, by path without Pydantic's union tags."""
    errors = errors_for(
        {
            "retries": "x",
            "threshold": "q",
            "notify": "maybe",
            "options": {"tone": "loud"},
            "rules": [
                {"group": "a b"},
                {"group": "", "priority": 20, "sources": [{"type": "bogus"}]},
                {"group": "ok", "sources": [{"type": "ministry", "ministries": [1]}]},
            ],
            "typo": 1,
        },
        tree,
    )
    assert errors == {
        "retries": "Enter a whole number.",
        "threshold": "Enter a number.",
        "notify": "Choose On or Off.",
        "options.tone": "Choose one of: plain, warm.",
        "rules.0.group": "A group address has no spaces.",
        "rules.1.group": "This field is required.",
        "rules.1.priority": "Enter 9 or less.",
        "rules.1.sources.0": "Choose a type.",
        "rules.2.sources.0.ministries.0": "Enter a valid value.",
        "typo": "This isn't one of these settings.",
    }


def test_errors_never_repeat_the_input(tree):
    """What was typed is not echoed (it could be anything)."""
    errors = errors_for({"display_name": 12345678, "retries": "secret-ish"}, tree)
    assert "secret-ish" not in str(errors) and "12345678" not in str(errors)


def test_titled_paths(tree):
    """An error path as people read it, through collections and unions."""
    assert schema.titled("rules.1.group", tree) == "Rules › Rule 2 › Group address"
    assert schema.titled("options.tone", tree) == "Options › Tone"
    assert (
        schema.titled("rules.0.sources.1.workgroup", tree)
        == "Rules › Rule 1 › Sources › Source 2 › Workgroup"
    )
    assert schema.titled("", tree) == "the settings"


def test_titled_paths_never_repeat_an_unknown_key(tree):
    """A key the schema does not define could be anything the document
    held: it is described, never quoted."""
    assert schema.titled("private-token-abc", tree) == "an unexpected field"
    assert (
        schema.titled("rules.0.private-token-abc.deeper", tree)
        == "Rules › Rule 1 › an unexpected field"
    )


def test_a_nullable_collection_is_refused():
    """A collection is a list, never None, so records can always be added."""

    class Config(ConfigModel):
        """A collection that may be None."""

        subs: list[Sub] | None = None

    with pytest.raises(schema.SchemaError, match="subs: a collection can't be None"):
        schema.read(Config)


def document(**changes):
    """A valid fake document with changes."""
    base = FakeConfig().model_dump(mode="json")
    base["rules"] = [
        {"id": "r1", "group": "lectors", "enabled": True, "priority": 5, "sources": []},
        {
            "id": "r2",
            "group": "ushers",
            "enabled": False,
            "priority": 5,
            "sources": [{"type": "ministry", "ministries": ["10"]}],
        },
    ]
    base.update(changes)
    return FakeConfig.model_validate(base).model_dump(mode="json")


def test_diff_names_changed_fields_by_title(tree):
    """Module-level fields, a nested group and a list of scalars."""
    old = document()
    new = document(display_name="Other", notify=False, keywords=["a", "b"])
    new["options"]["tone"] = "warm"
    changes = schema.diff(old, new, tree)
    assert [(c.where, c.action, c.old, c.new) for c in changes] == [
        ("Display name", "changed", "Example Parish", "Other"),
        ("Send reports", "changed", "On", "Off"),
        ("Keywords", "changed", "", "a, b"),
        ("Options › Tone", "changed", "plain", "warm"),
    ]
    assert all(c.record is None for c in changes)


def test_diff_follows_records_by_id_and_label(tree):
    """A reordered record is not a change; records are named by label."""
    old = document()
    new = document()
    new["rules"] = [dict(new["rules"][1], priority=7), new["rules"][0]]
    new["rules"].append(
        {"id": "r3", "group": "choir", "enabled": False, "priority": 5, "sources": []}
    )
    del new["rules"][1]  # r1 removed
    changes = schema.diff(old, new, tree)
    assert [(c.where, c.action, c.record) for c in changes] == [
        ("Rules › ushers › Priority", "changed", "r2"),
        ("Rules › choir", "added", "r3"),
        ("Rules › lectors", "removed", "r1"),
    ]


def test_diff_names_sources_by_position_and_variant(tree):
    """A union item's title carries its variant; a new type is one change."""
    old = document()
    new = document()
    new["rules"][1]["sources"] = [
        {"type": "workgroup", "workgroup": "w1", "leaders_only": False},
        {"type": "ministry", "ministries": ["11"]},
    ]
    changes = schema.diff(old, new, tree)
    assert [(c.where, c.action, c.old, c.new) for c in changes] == [
        (
            "Rules › ushers › Sources › Source 1 (Workgroup) › Type",
            "changed",
            "Ministry",
            "Workgroup",
        ),
        (
            "Rules › ushers › Sources › Source 2 (Ministry)",
            "added",
            None,
            "Source 2 (Ministry)",
        ),
    ]
