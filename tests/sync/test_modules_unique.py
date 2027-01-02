"""Unique fields on module records (#2216; modules spec, "Unique fields"),
against the fake module's rules, whose group address is unique: how
values compare, every write that could add a duplicate refusing it as a
value problem naming the record and the field, and config that holds
duplicates already staying editable and repairable."""

import pytest

from parishkit.sync.modules import registry, schema, storage

from .revisions import plant_revision
from .test_modules_storage import NAME, A, B, add, base, edit, newest, record
from .test_modules_table import TABLE, UNDO, words

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fake_module")]

TAKEN = "Another rule already uses the group address 'choir@example.org'."


def problems(refused) -> dict:
    """A refusal's problems, by field path."""
    assert isinstance(refused.value, storage.Invalid)
    return refused.value.errors


@pytest.mark.parametrize(
    ("one", "other", "same"),
    [
        ("choir", "Choir", True),
        ("  choir ", "choir", True),
        ("choir  loft", "Choir Loft", True),
        ("choir\tloft", "choir loft", True),
        ("choir", "choirs", False),
        (1, 1, True),
        (1, "1", False),
        (True, 1, False),
        ({"list": "a"}, {"list": "a"}, True),
        ({"list": "a"}, {"list": "A"}, False),
    ],
)
def test_values_compare_without_case_or_extra_spaces_text_only(one, other, same):
    """Text compares without case, outer spaces or runs of inner spaces;
    every other value exactly, kinds included."""
    node = schema.Node("group", ("group",), "text", "Group")
    assert (schema.unique_key(one, node) == schema.unique_key(other, node)) is same


@pytest.mark.parametrize(
    ("kind", "one", "other", "same"),
    [
        ("drive_file", "1aB", "1aB", True),
        ("drive_file", "1aB", "1ab", False),  # two files may be this alike
        ("cc_list", "a-1", "A-1", False),
        ("google_group", "01aB", "01ab", False),
        # An address names one group, whatever its case.
        ("google_group", "Choir@example.org", "choir@example.org", True),
        ("calendar", "Hall@resource.example.org", "hall@resource.example.org", True),
        ("calendar", "Hall", "hall", True),
        ("calendar", "hall", "office", False),
        ("ps_ministry", 12, 12, True),
        ("ps_ministry", 12, "12", False),
    ],
)
def test_reference_ids_compare_as_their_kind_says(kind, one, other, same):
    """Whether two IDs name the same entity is the kind's own rule."""
    node = schema.Node("held", ("held",), "reference", "Held", reference=kind)
    assert (schema.unique_key(one, node) == schema.unique_key(other, node)) is same


def test_adding_a_duplicate_is_refused_naming_the_record_and_field():
    """The new record's field and the one it repeats are both named."""
    add("choir@example.org")
    before = newest().number
    with pytest.raises(storage.Refused) as refused:
        add("Choir@Example.org")
    assert problems(refused) == {
        "rules.0.group": TAKEN.replace("choir@example.org", "Choir@Example.org"),
        "rules.1.group": TAKEN,
    }
    assert newest().number == before


def test_duplicate_with_the_same_value_is_refused():
    """Duplicate (a copy of another record) may not keep its unique value."""
    source = add("choir@example.org", priority=3)
    with pytest.raises(storage.Invalid):
        storage.add_record(
            NAME,
            "rules",
            {"group": "choir@example.org", "priority": 3},
            actor=A,
            source=(source, base(source)),
        )


def test_saving_a_record_onto_a_used_value_is_refused():
    """A rename onto a value another record uses is refused."""
    add("choir@example.org")
    other = add("youth@example.org")
    with pytest.raises(storage.Invalid) as refused:
        edit(other, group="CHOIR@example.org")
    assert set(problems(refused)) == {"rules.0.group", "rules.1.group"}
    assert record(other)["group"] == "youth@example.org"


def test_undo_re_adding_a_used_value_is_refused():
    """Undo of a delete whose value a record added since uses."""
    gone = add("choir@example.org")
    bulk = storage.delete_records(NAME, "rules", {gone: base(gone)}, actor=A)
    add("choir@example.org")
    with pytest.raises(storage.Invalid):
        storage.undo(NAME, bulk.number, actor=B)
    assert record(gone) is None


def test_a_record_revert_onto_a_used_value_is_refused():
    """Reverting one record to a revision where it held a value another
    record has taken since."""
    one = add("choir@example.org")
    earlier = newest().number
    edit(one, group="youth@example.org")
    add("choir@example.org")
    with pytest.raises(storage.Refused) as refused:
        storage.revert(NAME, earlier, actor=B, base=base(one), record=("rules", one))
    assert refused.value.code == "unrevertable" and TAKEN in refused.value.message, (
        refused.value.message
    )
    assert record(one)["group"] == "youth@example.org"


def plant_duplicates():
    """Config that already holds two rules using the same group (saved
    before unique fields were enforced); return their ids."""
    return plant_rules_with_groups("choir@example.org", "Choir@example.org")


def plant_rules_with_groups(*groups):
    """Plant config holding a rule for each of ``groups`` as stored, which
    may fail today's checks; return their ids."""
    latest = newest()
    rules = [
        {"id": f"{n:032x}", "group": group, "enabled": False, "priority": 5}
        for n, group in enumerate(groups, 1)
    ]
    plant_revision(
        module=NAME,
        number=latest.number + 1,
        actor=B,
        config_version=latest.config_version,
        document={**storage.defaults(NAME), "rules": rules},
        kind="save",
        touched={"module": False, "records": [rule["id"] for rule in rules]},
        collections=["rules"],
    )
    return [rule["id"] for rule in rules]


def test_config_holding_duplicates_stays_editable_and_repairable():
    """Another field of a duplicate saves; so does a module-level field and
    a bulk change; renaming one repairs it; a third use, or a rename onto
    the used value, is refused."""
    one, two = plant_duplicates()
    edit(two, priority=7)
    assert record(two)["priority"] == 7
    storage.save(NAME, {"retries": 4}, actor=A, base=storage.module_base(NAME))
    storage.set_enabled(NAME, "rules", {one: base(one)}, True, actor=A)
    with pytest.raises(storage.Invalid):
        add("CHOIR@example.org")
    edit(two, group="youth@example.org")
    assert not schema.duplicates(newest().document, registry.tree(NAME))[0]
    with pytest.raises(storage.Invalid):
        edit(two, group="choir@example.org")


def test_a_table_undo_refusal_names_the_used_value(signed_in):
    """On the table's line: what was refused and the value's other use,
    each record by its name (the table never shows positions), said
    once."""
    add("altar@example.org")
    gone = add("choir@example.org")
    bulk = storage.delete_records(NAME, "rules", {gone: base(gone)}, actor=A)
    add("choir@example.org")
    response = signed_in.post(UNDO, {"number": bulk.number}, headers=TABLE)
    assert response.status_code == 400
    message = response.json()["message"]
    assert message == (
        f"Not saved: undoing revision {bulk.number} (Deleted choir@example.org)"
        " would break this module's checks. Rules › choir@example.org ›"
        f" Group address: {TAKEN}"
    )
    assert words(response) == ""


def test_a_record_failing_its_checks_is_named_by_its_unique_value():
    """A record whose label can't be read (it fails the model's checks) is
    named by its unique text, never by its position."""
    tree = registry.tree(NAME)
    document = {"rules": [{"id": "a" * 32, "group": "choir  loft"}]}
    assert schema.titled("rules.0.group", tree, document) == (
        "Rules › Rule 'choir loft' › Group address"
    )
    document["rules"][0]["group"] = " "
    assert schema.titled("rules.0.group", tree, document) == (
        "Rules › a rule with no name › Group address"
    )


def test_a_record_failing_its_checks_has_one_name_everywhere(signed_in):
    """The table's row, a bulk change's outcome, History's changes and a
    refusal name a record failing its checks the same way
    (``schema.label``), never by its position."""
    _, loft = plant_rules_with_groups("altar@example.org", "choir  loft")
    name = "Rule 'choir loft'"
    page = signed_in.get("/modules/fake-module/").content.decode()
    assert f">{name}</a>" in page.replace("&#x27;", "'")
    before = newest().document
    gone = storage.delete_records(NAME, "rules", {loft: base(loft)}, actor=A)
    assert gone.summary == f"Deleted {name}"
    changes = schema.diff(before, gone.document, registry.tree(NAME))
    assert [c.where for c in changes if c.record == loft] == [f"Rules › {name}"]
    assert schema.titled("rules.1.group", registry.tree(NAME), before) == (
        f"Rules › {name} › Group address"
    )


def test_a_duplicate_of_a_value_failing_its_checks_is_refused():
    """Two rules whose groups both fail the module's own check: changing
    one to the other's value adds a duplicate (a second problem on a field
    that already has one), which is refused like any other new problem."""
    one, two = plant_rules_with_groups("choir loft", "youth group")
    with pytest.raises(storage.Invalid) as refused:
        edit(two, group="Choir  Loft")
    stored = {"rules": [{"id": one}, {"id": two}]}
    stable = storage.stable_errors(refused.value, stored, registry.tree(NAME))
    assert ("rules", f"#{two}", "group") in {path for path, _ in stable}
    assert set(refused.value.also) == {"rules.0.group", "rules.1.group"}
    assert record(two)["group"] == "youth group"
    edit(two, group="youth  group", priority=7)  # no new problem: saved
    assert record(two)["priority"] == 7


def test_the_record_form_marks_the_field(signed_in):
    """Adding through the new-record page marks the group field."""
    add("choir@example.org")
    page = signed_in.post(
        "/modules/fake-module/rules/new/",
        {"cfg:group": "choir@example.org", "cfg:priority": "5"},
    )
    assert page.status_code == 400
    assert TAKEN in page.content.decode().replace("&#x27;", "'")


# How each config writer meets unique fields: through write(), which
# validates its whole result (storage.validated checks schema.duplicates),
# with the test that pins it, or why it can't add a duplicate.
UNIQUE_COVERAGE = {
    "save": "module-level fields only (no records)",
    "save_record": test_saving_a_record_onto_a_used_value_is_refused,
    "add_record": test_adding_a_duplicate_is_refused_naming_the_record_and_field,
    "delete_records": "removes records only",
    "set_enabled": "changes enabled only",
    "undo": test_undo_re_adding_a_used_value_is_refused,
    "revert": test_a_record_revert_onto_a_used_value_is_refused,
    "reset": "writes the defaults, which hold no records",
}


def test_every_writer_is_covered_by_the_one_check():
    """The trip-wire (with test_modules_damage's WRITERS one): every config
    writer is listed above, and the one check sits in the validation every
    write's result passes, so a new writer can't skip it."""
    import inspect

    assert set(UNIQUE_COVERAGE) == set(storage.WRITERS)
    assert "schema.duplicates" in inspect.getsource(storage.validated)
    assert "applied(" in inspect.getsource(storage.write)
    assert "validate(name, changed)" in inspect.getsource(storage.applied)
    assert "normalize(" in inspect.getsource(storage.upgrade_document)
