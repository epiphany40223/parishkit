"""The config schema reader, plain-language errors and diffs (#2216, 1.3)."""

from typing import Annotated, Literal

import pytest
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from parishkit.sync.modules import references, schema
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
        "ratio": "decimal",
        "notify": "bool",
        "digest": "bool",
        "report_to": "text",
        "notes": "text",
        "keywords": "list",
        "options": "group",
        "delivery": "union",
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
        "handling",
        "link",
        "sources",
    ]
    assert rule.child("group").required


def test_unique_marks_the_fields_duplicate_leaves_empty(tree):
    """``json_schema_extra={"unique": True}`` marks a field Duplicate must
    not copy (a rule's group address, its linked list); every other field
    copies."""
    rule = tree.child("rules").item
    assert [child.name for child in rule.children if child.unique] == [
        "group",
        "link",
    ]
    assert not any(child.unique for child in tree.children)


def test_defaults_are_in_the_documents_json_form(tree):
    """A default reads as a stored value does: a factory's model as a dict
    of its values, an Enum member as its value, a Decimal as text."""
    rule = tree.child("rules").item
    assert rule.child("handling").default == {"when_leaving": "keep", "tone": "warm"}
    assert tree.child("options").child("tone").default == "plain"
    assert tree.child("threshold").default == "0.5"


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


@pytest.mark.parametrize("kind", references.KINDS)
def test_every_reference_type_is_read_alone_optional_and_in_a_list(kind):
    """One reference, one that may be empty, and several, for each type."""
    of_type = {
        mark.kind: value
        for name, value in vars(references).items()
        if name.endswith("Ref")
        for mark in value.__metadata__
        if isinstance(mark, references.Reference)
    }[kind]

    class Held(ConfigModel):
        """The three ways to hold one."""

        one: of_type = Field(title="One")
        maybe: of_type | None = Field(None, title="Maybe")
        several: list[of_type] = Field(default_factory=list, title="Several")

    tree = schema.read(Held)
    one, maybe, several = tree.children
    assert (one.kind, one.reference, one.required) == ("reference", kind, True)
    assert (maybe.kind, maybe.reference, maybe.nullable) == ("reference", kind, True)
    assert (several.kind, several.item.kind) == ("list", "reference")
    assert several.item.reference == kind


def test_a_reference_mark_goes_on_one_id_of_its_kinds_type():
    """On a list, on the wrong type or of an unknown kind, it is refused
    when the module registers, naming the field."""

    class OnAList(ConfigModel):
        """The list is marked, not its items."""

        groups: Annotated[list[str], references.Reference("google_group")] = []

    class OnText(ConfigModel):
        """A ministry's ID is a number."""

        ministry: Annotated[str, references.Reference("ps_ministry")] = ""

    with pytest.raises(schema.SchemaError, match="groups: .*mark a list's items"):
        schema.read(OnAList)
    with pytest.raises(schema.SchemaError, match="ministry: .* is one int"):
        schema.read(OnText)
    with pytest.raises(ValueError, match="kind must be one of"):
        references.Reference("parish")


@pytest.mark.parametrize(
    ("value", "words"),
    [
        ("", schema.REQUIRED),
        ("  ", "An ID can't be blank or have spaces around it."),
        (" 1aB", "An ID can't be blank or have spaces around it."),
        ("1aB\n", "An ID can't be blank or have spaces around it."),
        ("1aB", None),
        ("a calendar", None),
    ],
)
def test_a_text_id_is_neither_blank_nor_padded(value, words):
    """Such an ID would name nothing, and hide that two are the same."""

    class Held(ConfigModel):
        """A reference whose ID is text."""

        file: references.DriveFileRef = Field(title="File")

    try:
        Held(file=value)
        found = None
    except ValidationError as error:
        found = schema.plain_errors(error, schema.read(Held))["file"]
    assert found == words


def asked(monkeypatch, **known):
    """Answer for names as #2217 will; return the questions asked."""
    questions = []

    def names(uses):
        """Note the question; only ``known`` ministries have names."""
        questions.append(set(uses))
        return {use: known[key] for use in uses if (key := f"m{use.id}") in known}

    monkeypatch.setattr(references, "names", names)
    return questions


def test_names_are_asked_for_once_and_then_known(monkeypatch):
    """A block asks for all at once, one inside it only for what is new,
    and nothing is remembered after it."""
    questions = asked(monkeypatch, m1="Choir", m2="Ushers")
    one, two, lost = (references.Use("ps_ministry", number) for number in (1, 2, 3))
    with references.naming([one, lost, one]):
        assert references.name(one) == "Choir"
        assert references.name(lost) == "Ministry 3"
        with references.naming([one, two]):
            assert references.name(two) == "Ushers"
        with references.naming([one]):
            assert references.name(one) == "Choir"
    assert questions == [{one, lost}, {two}]
    assert references.name(two) == "Ushers"
    assert questions[2:] == [{two}]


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


@pytest.mark.parametrize("number", [float("inf"), float("-inf"), float("nan"), "1e400"])
def test_numbers_must_be_finite(number, tree):
    """NaN and the infinities have no JSON form: ConfigModel refuses them
    in Sync's words, typed ("1e400" overflows to infinity) or not."""
    assert errors_for({"ratio": number}, tree) == {"ratio": "Enter a finite number."}


def test_a_model_or_field_allowing_infinite_numbers_is_refused():
    """Registration refuses turning ConfigModel's finite rule off, for a
    whole model or one field, naming where."""

    class Loud(ConfigModel):
        """A model that takes NaN."""

        model_config = ConfigDict(allow_inf_nan=True)
        ratio: float = 0.5

    class Config(ConfigModel):
        """One field that takes NaN, beside a finite one."""

        fine: float = 0.5
        ratio: float = Field(0.5, allow_inf_nan=True)

    class Items(ConfigModel):
        """A list whose items take NaN."""

        ratios: list[Annotated[float, Field(allow_inf_nan=True)]] = []

    with pytest.raises(schema.SchemaError, match="ratios: a number must be finite"):
        schema.read(Items)
    with pytest.raises(schema.SchemaError, match="Loud must refuse NaN"):
        schema.read(Loud)
    with pytest.raises(schema.SchemaError, match="ratio: a number must be finite"):
        schema.read(Config)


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
        ("Options › Tone", "changed", "Plain", "Warm"),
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


def test_diff_sees_a_record_changed_only_in_kind(tree):
    """A record whose only change is a stored 0 now false (a flag) is
    changed, as ``same`` says, so History shows what the save changed."""
    old = document()
    new = document()
    old["rules"][0]["enabled"] = 0
    new["rules"][0]["enabled"] = False
    changes = schema.diff(old, new, tree)
    assert [(c.where, c.record) for c in changes] == [("Rules › lectors › On", "r1")]
    old["rules"][0]["enabled"] = new["rules"][0]["enabled"]
    assert schema.diff(old, new, tree) == []


def delivery_changes(tree, old, new):
    """The differences between two values of the module's own union."""
    return [
        (change.where, change.action, change.old, change.new)
        for change in schema.diff({"delivery": old}, {"delivery": new}, tree)
    ]


def test_diff_names_what_an_unknown_type_held(tree):
    """A stored type that is no longer a variant (config failing today's
    checks): its fields are named when a new type drops them, and a change
    inside it is a change too, whatever it holds."""
    odd = {"type": "fax", "phone_number": "555", "urgent": True, "to": ["a", "b"]}
    assert delivery_changes(tree, odd, {"type": "folder", "address": "reports"}) == [
        (
            "Delivery (Folder) › Type",
            "changed",
            "Fax (not a valid choice)",
            "Folder",
        ),
        ("Delivery (Fax) › Phone number", "dropped", "555", None),
        ("Delivery (Fax) › Urgent", "dropped", "On", None),
        ("Delivery (Fax) › To", "dropped", "a, b", None),
    ]
    changed = {"type": "fax", "phone_number": "556", "to": ["a", "b"]}
    assert delivery_changes(tree, odd, changed) == [
        ("Delivery (Fax) › Phone number", "changed", "555", "556"),
        ("Delivery (Fax) › Urgent", "changed", "On", ""),
    ]
    assert delivery_changes(tree, {"note": "a"}, {"note": {"b": 1}}) == [
        (
            "Delivery › Note",
            "changed",
            "a",
            "can't be shown (stored as a group of fields)",
        )
    ]


def test_diff_tells_types_apart_by_kind(tree):
    """A stored type of 0 that becomes false is another type, as anywhere
    else (``same``), though Python calls them equal."""
    assert delivery_changes(tree, {"type": 0}, {"type": False}) == [
        ("Delivery (False) › Type", "changed", "0 (not a valid choice)")
        + ("False (not a valid choice)",)
    ]


def test_keys_the_schema_does_not_know_are_named(tree):
    """In the settings, a record, a group and a union's variant: dropped,
    changed or brought back (a revert), even when empty. The summary names
    what only went."""
    from parishkit.sync.modules import storage

    old = document() | {"old_top": [1, 2]}
    rule = old["rules"][0]
    rule |= {"old_rule": None, "handling": {"old_group": {"a": 1}}}
    rule["sources"] = [{"type": "ministry", "old_note": "keep me"}]
    new = document()
    new["rules"][0] |= {"handling": {}, "sources": [{"type": "ministry"}]}
    name = schema.label(new["rules"][0], tree.child("rules"))
    changes = schema.diff(old, new, tree)
    assert {(c.where, c.action, c.old, c.new) for c in changes} == {
        ("Old top", "dropped", "1, 2", None),
        (f"Rules › {name} › Old rule", "dropped", "", None),
        (f"Rules › {name} › Handling › Old group", "dropped")
        + ("can't be shown (stored as a group of fields)", None),
        (f"Rules › {name} › Sources › Source 1 (Ministry) › Old note", "dropped")
        + ("keep me", None),
    }
    summary = storage.summarize(changes)
    assert summary.startswith(f"Dropped Rules › {name} › ")
    for title in ("Old group", "Old note", "Old rule", "Old top"):
        assert title in summary
    back = schema.diff({}, {"old_top": "a"}, tree)
    assert [(c.where, c.action, c.old, c.new) for c in back] == [
        ("Old top", "changed", None, "a")
    ]
    assert storage.summarize(back) == "Changed Old top"
    edited = schema.diff({"old_top": 0}, {"old_top": False}, tree)
    assert [c.action for c in edited] == ["changed"]
    assert schema.diff({"old_top": 0, "retries": 1}, {"old_top": 0}, tree)[1:] == []


def test_diff_leaves_out_defaults_in_a_variants_required_group():
    """A group a variant must be given has no default of its own: its
    fields still at theirs were never set, so a new type drops nothing."""

    class Hours(ConfigModel):
        """A group with defaults inside."""

        start: int = 9
        end: int = 17

    class Open(ConfigModel):
        """A variant that must be given its hours."""

        type: Literal["open"] = "open"
        hours: Hours

    class Closed(ConfigModel):
        """A variant with nothing."""

        type: Literal["closed"] = "closed"

    class Config(ConfigModel):
        """The union."""

        door: Annotated[Open | Closed, Field(discriminator="type")]

    tree = schema.read(Config)
    old = {"door": {"type": "open", "hours": {"start": 9, "end": 20}}}
    changes = schema.diff(old, {"door": {"type": "closed"}}, tree)
    assert [(c.where, c.action, c.old) for c in changes] == [
        ("Door (Closed) › Type", "changed", "Open"),
        ("Door (Open) › Hours › End", "dropped", "20"),
    ]


def test_titles_follow_the_stored_variant(tree):
    """Two variants with a field of one name: a path in a given document
    has the title of the one stored there."""
    for stored, title in (("by-email", "Address"), ("folder", "Folder name")):
        document = {"delivery": {"type": stored}}
        assert (
            schema.titled("delivery.address", tree, document) == f"Delivery › {title}"
        )


def test_diff_names_sources_by_position_and_variant(tree):
    """A union item's title carries its variant. A new type is a change,
    followed by what the old variant held, dropped with it, and what the
    new one holds (not a field at its default: Leaders only)."""
    old = document()
    new = document()
    new["rules"][1]["sources"] = [
        {"type": "workgroup", "workgroup": "w1", "leaders_only": False},
        {"type": "workgroup", "workgroup": "w2", "leaders_only": False},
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
            "Rules › ushers › Sources › Source 1 (Ministry) › Ministries",
            "dropped",
            "10",
            None,
        ),
        (
            "Rules › ushers › Sources › Source 1 (Workgroup) › Workgroup",
            "changed",
            None,
            "w1",
        ),
        (
            "Rules › ushers › Sources › Source 2 (Workgroup)",
            "added",
            None,
            "Source 2 (Workgroup)",
        ),
    ]
