"""Module config storage: saves, records, bulk changes, Undo and revert
(#2216, 1.4 and 1.5), against the fake module."""

import pytest

from parishkit.sync.audit.models import AuditRecord
from parishkit.sync.modules import registry, schema, storage
from parishkit.sync.modules.models import ConfigRevision, StateEntry

from .revisions import plant_revision

NAME = "fake-module"
COLLECTIONS = ["rules"]  # what the fake module stores as collections
A = "a@example.org"
B = "b@example.org"

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("fake_module")]


def newest():
    """The newest revision."""
    return storage.newest(NAME)


def module_base():
    """The module-level base a page would carry now."""
    return storage.module_base(NAME)


def record(record_id, revision=None):
    """A record as stored in a revision (default: the newest)."""
    return storage.find((revision or newest()).document, "rules", record_id)[1]


def base(record_id):
    """A record's base as a page would carry it now."""
    return storage.record_base(NAME, record_id)


def add(group, actor=A, **fields):
    """Add a rule; return its id."""
    _, record_id = storage.add_record(
        NAME, "rules", {"group": group, **fields}, actor=actor
    )
    return record_id


def edit(record_id, actor=A, record_base=None, **fields):
    """Save a rule with some fields changed."""
    current = {k: v for k, v in record(record_id).items() if k != "id"}
    return storage.save_record(
        NAME,
        "rules",
        record_id,
        {**current, **fields},
        actor=actor,
        base=record_base or base(record_id),
    )


def test_the_first_read_creates_revision_1_from_the_defaults():
    """No stored config yet: the defaults become revision 1, by the system."""
    revision, config = storage.current(NAME)
    assert (revision.number, revision.kind, revision.actor) == (1, "create", "system")
    assert revision.config_version == 3
    assert config.display_name == "Example Parish"
    assert storage.current(NAME)[0].number == 1
    assert ConfigRevision.objects.filter(module=NAME).count() == 1


def test_saving_module_fields_makes_a_revision():
    """A save validates, records what it touched and is audited."""
    revision = storage.save(
        NAME, {"display_name": "St. Example"}, actor=A, base=module_base()
    )
    assert (revision.number, revision.kind, revision.actor) == (2, "save", A)
    assert revision.touched == {"module": True, "records": []}
    assert revision.summary == "Changed Display name"
    assert storage.current(NAME)[1].display_name == "St. Example"
    entry = AuditRecord.objects.get(action="module.config.save")
    assert (entry.actor, entry.target, entry.details) == (
        A,
        NAME,
        {"revision": 2, "records": []},
    )


def test_an_invalid_save_is_refused_with_plain_errors():
    """Nothing is saved; each problem is keyed by its field."""
    with pytest.raises(storage.Invalid) as raised:
        storage.save(
            NAME, {"retries": "many", "notify": "maybe"}, actor=A, base=module_base()
        )
    assert raised.value.errors == {
        "retries": "Enter a whole number.",
        "notify": "Choose On or Off.",
    }
    assert newest().number == 1


def test_a_save_that_changes_nothing_writes_nothing():
    """The same values again: no revision, no audit."""
    first = newest()
    assert storage.save(NAME, {"retries": 3}, actor=A, base=module_base()) is None
    assert newest() == first
    assert not AuditRecord.objects.filter(action="module.config.save").exists()


def test_collections_are_not_saved_with_the_module_fields():
    """Records are saved one by one (a programming error otherwise)."""
    with pytest.raises(ValueError, match="record by record"):
        storage.save(NAME, {"rules": []}, actor=A, base=module_base())


def test_records_are_added_edited_duplicated_and_deleted():
    """Each record keeps its id; a duplicate gets a new one."""
    first = add("lectors", sources=[{"type": "ministry", "ministries": ["10"]}])
    edit(first, priority=7)
    assert record(first)["priority"] == 7 and record(first)["id"] == first
    copy = {k: v for k, v in record(first).items() if k != "id"}
    _, second = storage.add_record(
        NAME, "rules", {**copy, "group": "lectors-2"}, actor=A
    )
    assert second != first and record(second)["sources"] == record(first)["sources"]
    revision = storage.delete_records(NAME, "rules", {first: base(first)}, actor=A)
    assert revision.kind == "bulk" and revision.summary == "Deleted lectors"
    assert record(first) is None and record(second) is not None


def test_two_administrators_editing_different_records_both_keep_their_changes():
    """B saves from an older revision: only B's record changes, so A's edit
    to another record survives (each write re-reads the newest document)."""
    one, two = add("lectors"), add("ushers")
    b_base = base(two)  # B's page loads now
    edit(one, actor=A, priority=8)
    edit(two, actor=B, record_base=b_base, priority=2)
    assert record(one)["priority"] == 8
    assert record(two)["priority"] == 2


def test_module_fields_changed_by_someone_else_are_out_of_date():
    """B's page showed the module fields before A saved them: B is refused,
    naming A and when."""
    b_base = module_base()
    saved = storage.save(NAME, {"display_name": "By A"}, actor=A, base=module_base())
    with pytest.raises(storage.OutOfDate) as raised:
        storage.save(NAME, {"retries": 9}, actor=B, base=b_base)
    assert (raised.value.who, raised.value.when) == (A, saved.at)
    assert raised.value.code == "out_of_date"
    assert newest().number == saved.number


def test_a_record_changed_by_someone_else_is_out_of_date():
    """A record's own base guards it; the refusal names who saved it."""
    one = add("lectors")
    b_base = base(one)
    saved = edit(one, actor=A, priority=9)
    add("ushers", actor=B)  # a later change elsewhere does not count
    with pytest.raises(storage.OutOfDate) as raised:
        edit(one, actor=B, record_base=b_base, priority=1)
    assert (raised.value.who, raised.value.when) == (A, saved.at)


def test_module_fields_are_not_out_of_date_after_a_record_change():
    """Module-level saves have their own base: a record edit does not stale them."""
    b_base = module_base()
    add("lectors", actor=A)
    storage.save(NAME, {"retries": 4}, actor=B, base=b_base)
    assert storage.current(NAME)[1].retries == 4


def test_saving_a_deleted_record_says_it_is_gone():
    """Someone deleted it first: refused, not re-created."""
    one = add("lectors")
    b_base = base(one)
    storage.delete_records(NAME, "rules", {one: b_base}, actor=A)
    with pytest.raises(storage.Refused) as raised:
        storage.save_record(NAME, "rules", one, {"group": "x"}, actor=B, base=b_base)
    assert raised.value.code == "not_found"


def test_bulk_turn_on_is_one_revision_and_undo_restores_it():
    """Turn on names the records it changed (one of the two named was on
    already), as touched does; Undo puts back what each was."""
    one, two = add("lectors"), add("ushers", enabled=True)
    bulk = storage.set_enabled(
        NAME, "rules", {one: base(one), two: base(two)}, True, actor=A
    )
    assert bulk.kind == "bulk" and bulk.summary == "Turned on lectors"
    assert bulk.touched == {"module": False, "records": [one]}
    assert record(one)["enabled"] is True
    undone = storage.undo(NAME, bulk.number, actor=B)
    assert (undone.kind, undone.summary) == ("undo", f"Undid revision {bulk.number}")
    assert record(one)["enabled"] is False and record(two)["enabled"] is True


def test_a_bulk_change_is_all_or_none():
    """One stale record refuses the whole change."""
    one, two = add("lectors"), add("ushers")
    stale = base(two)
    edit(two, priority=3)
    before = newest().number
    with pytest.raises(storage.OutOfDate):
        storage.set_enabled(NAME, "rules", {one: base(one), two: stale}, True, actor=B)
    assert newest().number == before and record(one)["enabled"] is False


def test_undo_of_a_delete_puts_records_back_in_place():
    """Deleted records return at their old positions, with their ids."""
    one, two, three = add("a1"), add("a2"), add("a3")
    bulk = storage.delete_records(NAME, "rules", {two: base(two)}, actor=A)
    storage.undo(NAME, bulk.number, actor=A)
    assert [r["id"] for r in newest().document["rules"]] == [one, two, three]


def test_undo_is_refused_when_a_record_changed_since():
    """Undo never overwrites a later edit."""
    one = add("lectors")
    bulk = storage.set_enabled(NAME, "rules", {one: base(one)}, True, actor=A)
    edit(one, actor=B, priority=2)
    with pytest.raises(storage.OutOfDate) as raised:
        storage.undo(NAME, bulk.number, actor=A)
    assert raised.value.who == B


def test_only_a_bulk_change_can_be_undone():
    """A plain save is reverted, not undone."""
    revision = storage.save(NAME, {"retries": 5}, actor=A, base=module_base())
    with pytest.raises(storage.Refused) as raised:
        storage.undo(NAME, revision.number, actor=A)
    assert raised.value.code == "not_undoable"


def test_a_whole_revert_restores_the_document_as_a_new_revision():
    """Revert copies an old revision forward; it never rewrites history."""
    storage.save(NAME, {"display_name": "Second"}, actor=A, base=module_base())
    add("lectors")
    reverted = storage.revert(NAME, 2, actor=B, base=newest().number)
    assert reverted.kind == "revert" and reverted.summary == "Reverted to revision 2"
    assert (
        reverted.document == ConfigRevision.objects.get(module=NAME, number=2).document
    )
    assert ConfigRevision.objects.filter(module=NAME).count() == 4


def test_a_whole_revert_from_an_older_page_is_out_of_date():
    """The page showed revision 1; a later save makes the revert stale."""
    storage.newest(NAME)
    storage.save(NAME, {"retries": 6}, actor=A, base=module_base())
    with pytest.raises(storage.OutOfDate) as raised:
        storage.revert(NAME, 1, actor=B, base=1)
    assert raised.value.who == A


def test_a_record_revert_changes_only_that_record():
    """A new revision restores one record and never rewinds another."""
    one, two = add("lectors"), add("ushers")
    edit(one, priority=2)
    earlier = newest().number
    edit(one, priority=8)
    edit(two, priority=9)
    reverted = storage.revert(
        NAME, earlier, actor=B, base=base(one), record=("rules", one)
    )
    assert record(one)["priority"] == 2 and record(one)["id"] == one
    assert record(two)["priority"] == 9
    assert reverted.touched == {"module": False, "records": [one]}
    assert reverted.summary == f"Reverted to revision {earlier} for lectors"


def test_a_record_revert_brings_back_a_deleted_record():
    """The page showed it deleted (its base is the deleting revision);
    revert re-adds it in place."""
    one, two = add("lectors"), add("ushers")
    kept = newest().number
    storage.delete_records(NAME, "rules", {one: base(one)}, actor=A)
    storage.revert(NAME, kept, actor=A, base=base(one), record=("rules", one))
    assert [r["id"] for r in newest().document["rules"]] == [one, two]


def test_a_record_that_did_not_exist_then_cannot_be_reverted():
    """Refused with the reason."""
    early = newest().number
    one = add("lectors")
    with pytest.raises(storage.Refused, match="didn't exist then") as raised:
        storage.revert(NAME, early, actor=A, base=base(one), record=("rules", one))
    assert raised.value.code == "unrevertable"


def stored(number, version, document, kind="save"):
    """Store a revision directly, as an older version of Sync would have."""
    return plant_revision(
        module=NAME,
        number=number,
        actor=A,
        config_version=version,
        document=document,
        kind=kind,
        touched={"module": True, "records": []},
        collections=COLLECTIONS,
    )


def version_1(**changes):
    """A config_version 1 document: ``name``, and rules without priority."""
    document = {
        "name": "Old Parish",
        "retries": 3,
        "threshold": "0.5",
        "notify": True,
        "report_to": None,
        "keywords": [],
        "options": {"when_leaving": "remove", "tone": "plain"},
        "rules": [{"id": "r1", "group": "lectors", "enabled": True, "sources": []}],
    }
    document.update(changes)
    return document


def upgraded(document):
    """A version 1 document as the current version stores it."""
    manifest = registry.get(NAME)
    return storage.validate(
        NAME,
        storage.upgrade_document(manifest, registry.tree(NAME), document, 1, ["rules"]),
    )


def test_reverting_to_an_older_config_version_upgrades_it_first():
    """Revision 1 is version 1: it is upgraded, validated, and keeps ids."""
    stored(1, 1, version_1())
    stored(2, 3, upgraded(version_1(name="Now")))
    reverted = storage.revert(NAME, 1, actor=A, base=2)
    assert reverted.document["display_name"] == "Old Parish"
    assert reverted.document["rules"][0] == {
        "id": "r1",
        "group": "lectors",
        "enabled": True,
        "priority": 5,
        "handling": {"when_leaving": "keep", "tone": "warm"},
        "link": None,
        "sources": [],
    }
    assert reverted.config_version == 3


def test_a_revision_that_no_longer_validates_is_refused_with_the_reason():
    """It upgrades, but fails the current checks: refused, nothing saved."""
    stored(1, 1, version_1(retries="lots"))
    stored(2, 3, upgraded(version_1()))
    with pytest.raises(storage.Refused) as raised:
        storage.revert(NAME, 1, actor=A, base=2)
    assert raised.value.code == "unrevertable"
    assert raised.value.message == (
        "Revision 1 can't be restored: it doesn't pass the current checks "
        "(Retries: Enter a whole number.)"
    )
    assert newest().number == 2


def test_a_revision_whose_upgrade_fails_is_refused_with_the_reason(
    monkeypatch, fake_module
):
    """The upgrade function raised: refused, naming the step."""

    def broken(document):
        """An upgrade that fails."""
        raise KeyError("name")

    monkeypatch.setitem(fake_module.upgrades, 1, broken)
    stored(1, 1, version_1())
    stored(2, 3, fake_module.config_model().model_dump(mode="json"))
    with pytest.raises(
        storage.Refused, match="upgrade from configuration version 1 failed"
    ):
        storage.revert(NAME, 1, actor=A, base=2)


@pytest.mark.parametrize("upgrade_fails", [False, True])
def test_no_revert_while_the_newest_config_is_not_upgraded(
    monkeypatch, fake_module, upgrade_fails
):
    """Every revert waits for the upgrade, whatever the revision reverted
    to (storage.can_revert, the reason the History page shows): refused
    plainly, nothing saved."""
    if upgrade_fails:
        monkeypatch.setitem(fake_module.upgrades, 1, lambda document: {}["x"])
    stored(1, 1, version_1())
    stored(2, 1, version_1(retries=4))
    with pytest.raises(storage.Refused) as refused:
        storage.revert(NAME, 1, actor=A, base=2)
    assert (refused.value.code, refused.value.message) == (
        "not_upgraded",
        storage.NOT_UPGRADED,
    )
    assert ConfigRevision.objects.filter(module=NAME).count() == 2


def test_changes_are_refused_during_maintenance(maintenance_flag):
    """The barrier refuses every write with its words; nothing is saved."""
    revision = newest()
    maintenance_flag.write_text("Updating to 9.9.9\n")
    with pytest.raises(storage.Refused) as raised:
        storage.save(NAME, {"retries": 1}, actor=A, base=module_base())
    assert raised.value.code == "maintenance"
    assert "Updating to 9.9.9" in raised.value.message
    with pytest.raises(storage.Refused):
        storage.set_module_enabled(NAME, True, actor=A)
    assert newest() == revision


def test_config_from_an_older_version_is_not_used_until_upgraded():
    """A module never runs (or is edited) on config it has not upgraded."""
    stored(1, 2, {"display_name": "x"})
    with pytest.raises(storage.Refused) as raised:
        storage.current(NAME)
    assert raised.value.code == "not_upgraded"
    with pytest.raises(storage.Refused):
        storage.save(NAME, {"retries": 1}, actor=A, base=0)
    with pytest.raises(storage.Refused):
        storage.set_module_enabled(NAME, True, actor=A)


def test_a_module_starts_off_and_turning_it_on_is_audited():
    """Off until an administrator turns it on; each switch is audited once."""
    assert not storage.is_enabled(NAME)
    storage.set_module_enabled(NAME, True, actor=A)
    storage.set_module_enabled(NAME, True, actor=A)
    assert storage.is_enabled(NAME)
    storage.set_module_enabled(NAME, False, actor=B)
    assert not storage.is_enabled(NAME)
    actions = list(
        AuditRecord.objects.filter(target=NAME).values_list("action", "actor")
    )
    assert ("module.enable", A) in actions and ("module.disable", B) in actions
    assert actions.count(("module.enable", A)) == 1


def test_a_records_history_lists_only_the_revisions_that_changed_it():
    """Revision numbers are shared by the whole module, so they have gaps."""
    one = add("lectors")  # revision 2
    add("ushers")  # revision 3
    edit(one, priority=4)  # revision 4
    revisions = storage.record_history(NAME, "rules", one)
    assert [r.number for r in revisions] == [4, 2]
    # Each revision holds the whole config: the list never loads them.
    assert all(r.get_deferred_fields() == {"document"} for r in revisions)


def test_the_audit_never_holds_document_contents():
    """Only revision numbers and record ids, never names or values."""
    one = add("secret-group-name")
    edit(one, priority=3)
    storage.save(NAME, {"display_name": "Private words"}, actor=A, base=module_base())
    storage.delete_records(NAME, "rules", {one: base(one)}, actor=A)
    text = str(list(AuditRecord.objects.values_list("details", flat=True)))
    assert "secret-group-name" not in text and "Private words" not in text


def test_the_state_store_keeps_values_per_module():
    """Operational state that is not config."""
    assert storage.state.get(NAME, "last_report") is None
    storage.state.set(NAME, "last_report", "2026-11-01")
    storage.state.set(NAME, "last_report", {"date": "2026-11-08"})
    assert storage.state.get(NAME, "last_report") == {"date": "2026-11-08"}
    assert StateEntry.objects.count() == 1
    with pytest.raises(registry.UnknownModule):
        storage.state.set("no-such-module", "x", 1)


def test_undo_of_a_multi_record_delete_keeps_the_old_order(monkeypatch):
    """Two deleted records whose ids sort opposite to their positions come
    back exactly where they were."""
    ids = iter(["id-4", "id-3", "id-2", "id-1"])
    monkeypatch.setattr(schema, "new_id", lambda: next(ids))
    for group in ("a1", "a2", "a3", "a4"):
        add(group)
    bulk = storage.delete_records(
        NAME, "rules", {"id-3": base("id-3"), "id-2": base("id-2")}, actor=A
    )
    storage.undo(NAME, bulk.number, actor=A)
    order = [r["id"] for r in newest().document["rules"]]
    assert order == ["id-4", "id-3", "id-2", "id-1"]


def test_a_duplicate_record_id_is_never_stored():
    """The guard behind find() and Undo: ids are unique in a collection."""
    rule = {"id": "same", "group": "lectors"}
    with pytest.raises(storage.Invalid) as raised:
        storage.validate(NAME, {"rules": [rule, {**rule, "group": "ushers"}]})
    assert raised.value.errors == {"rules": "Two records have the same id."}


def upgrade_with(fake_module, monkeypatch, step):
    """Run the fake module's upgrades from version 2 with ``step`` as the
    2 to 3 upgrade, on a document with two rules."""
    monkeypatch.setitem(fake_module.upgrades, 2, step)
    document = {
        "display_name": "x",
        "rules": [
            {"id": "r1", "group": "lectors", "sources": []},
            {"id": "r2", "group": "ushers", "sources": []},
        ],
    }
    return storage.upgrade_document(
        fake_module, registry.tree(NAME), document, 2, ["rules"]
    )


@pytest.mark.parametrize(
    ("step", "words"),
    [
        (lambda d: {**d, "rules": d["rules"][:1]}, "keep the records' ids"),
        (lambda d: {**d, "rules": []}, "keep the records' ids"),
        (
            lambda d: {k: v for k, v in d.items() if k != "rules"},
            "keep the records' ids",
        ),
        (
            lambda d: {**d, "rules": d["rules"] + d["rules"][:1]},
            "keep the records' ids",
        ),
        (lambda d: {**d, "rules": ["oops"]}, "left Rules malformed"),
        (lambda d: {**d, "rules": "oops"}, "left Rules malformed"),
        (lambda d: {**d, "rules": [{**r, "id": 7} for r in d["rules"]]}, "malformed"),
    ],
    ids=[
        "dropped",
        "emptied",
        "removed",
        "duplicated",
        "item",
        "not-a-list",
        "id-type",
    ],
)
def test_an_upgrade_keeps_every_record_exactly_once(
    fake_module, monkeypatch, step, words
):
    """No record dropped, repeated or malformed: each is a plain refusal."""
    with pytest.raises(storage.UpgradeFailed, match=words):
        upgrade_with(fake_module, monkeypatch, step)


def test_an_upgrade_that_keeps_the_records_passes(fake_module, monkeypatch):
    """The same ids, each once, in any order."""
    document = upgrade_with(
        fake_module, monkeypatch, lambda d: {**d, "rules": d["rules"][::-1]}
    )
    assert [r["id"] for r in document["rules"]] == ["r2", "r1"]


def test_a_failing_upgrade_never_logs_its_exception(fake_module, monkeypatch, caplog):
    """The exception could hold config values: only the module, the version
    and the exception's type are logged, and the cause is not chained."""

    def leaky(document):
        """An upgrade whose error quotes the config."""
        raise ValueError("synthetic-private-value")

    with pytest.raises(storage.UpgradeFailed) as raised:
        upgrade_with(fake_module, monkeypatch, leaky)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    assert "synthetic-private-value" not in caplog.text
    assert "fake-module" in caplog.text and "ValueError" in caplog.text


def test_a_record_changed_and_changed_back_is_still_out_of_date():
    """Bases are revision tokens, not contents: B's page showed the record
    before A's two saves, so B's save is refused although the record reads
    the same again (UI-R-004)."""
    one = add("lectors")
    b_base = base(one)
    edit(one, priority=3)
    edit(one, priority=5)
    assert record(one)["priority"] == 5
    with pytest.raises(storage.OutOfDate) as raised:
        edit(one, actor=B, record_base=b_base, enabled=True)
    assert raised.value.who == A


def test_module_fields_changed_and_changed_back_are_still_out_of_date():
    """The module-level token moves with every save of those fields."""
    b_base = module_base()
    storage.save(NAME, {"retries": 4}, actor=A, base=module_base())
    storage.save(NAME, {"retries": 3}, actor=A, base=module_base())
    with pytest.raises(storage.OutOfDate):
        storage.save(NAME, {"notify": False}, actor=B, base=b_base)


def test_a_record_base_is_the_last_revision_that_changed_it():
    """Other records' saves leave a record's base alone."""
    one, two = add("lectors"), add("ushers")
    edited = edit(one, priority=2)
    edit(two, priority=3)
    assert base(one) == edited.number
    assert base("never-existed") == 0


def test_undo_is_refused_after_a_change_and_change_back():
    """A turns a record on; B turns it off and on again. A's Undo would
    reverse B's latest choice, so it is refused, naming B."""
    one = add("lectors")
    bulk = storage.set_enabled(NAME, "rules", {one: base(one)}, True, actor=A)
    storage.set_enabled(NAME, "rules", {one: base(one)}, False, actor=B)
    storage.set_enabled(NAME, "rules", {one: base(one)}, True, actor=B)
    before = newest().number
    with pytest.raises(storage.OutOfDate) as raised:
        storage.undo(NAME, bulk.number, actor=A)
    assert raised.value.who == B and newest().number == before


def test_a_bulk_change_that_changes_nothing_returns_none():
    """Turn on for records already on (or for none) saves nothing and
    returns None, never the newest revision, which here is B's bulk
    change: a page must not offer Undo for someone else's revision."""
    one, two = add("lectors", enabled=True), add("ushers")
    theirs = storage.set_enabled(NAME, "rules", {two: base(two)}, True, actor=B)
    assert storage.set_enabled(NAME, "rules", {one: base(one)}, True, actor=A) is None
    assert storage.set_enabled(NAME, "rules", {}, True, actor=A) is None
    assert storage.delete_records(NAME, "rules", {}, actor=A) is None
    assert newest() == theirs


def test_undo_and_revert_that_change_nothing_return_none():
    """Reverting to the revision in force saves nothing."""
    storage.save(NAME, {"retries": 4}, actor=A, base=module_base())
    latest = newest()
    assert storage.revert(NAME, latest.number, actor=A, base=latest.number) is None
    assert newest() == latest


def test_a_record_revert_is_not_blocked_by_the_rest_of_the_old_revision():
    """Revision 1's Retries fails today's checks, but restoring only its
    rule never validates Retries from it: the saved document is the
    current one with that rule, and Retries stays as it is now."""
    stored(1, 1, version_1(retries="lots"))
    current = upgraded(version_1())
    current["rules"][0]["group"] = "ushers"
    stored(2, 3, current)
    with pytest.raises(storage.Refused, match="Retries"):
        storage.revert(NAME, 1, actor=A, base=2)  # the whole document fails
    reverted = storage.revert(NAME, 1, actor=A, base=base("r1"), record=("rules", "r1"))
    assert record("r1")["group"] == "lectors" and newest().document["retries"] == 3
    assert reverted.touched == {"module": False, "records": ["r1"]}


def additive_change():
    """Store config as an earlier build of the same config_version wrote it,
    before the model gained fields with defaults: no Keywords, and rules
    without Priority. Returns the stored revision."""
    document = upgraded(version_1())
    document["rules"].append({**document["rules"][0], "id": "r2", "group": "ushers"})
    del document["keywords"]
    for rule in document["rules"]:
        del rule["priority"]
    return stored(1, 3, document)


def test_after_an_additive_model_change_a_save_touches_only_its_record():
    """The stored document is normalized by the current model before the
    comparison: the filled-in defaults are not changes."""
    additive_change()
    revision = edit("r1", group="readers")
    assert revision.touched == {"module": False, "records": ["r1"]}
    assert revision.summary.startswith("Changed")
    assert "Priority" not in revision.summary and "Keywords" not in revision.summary


def test_after_an_additive_model_change_a_save_of_nothing_returns_none():
    """Saving the same values again changes nothing: no revision, no Undo."""
    first = additive_change()
    assert storage.save(NAME, {"retries": 3}, actor=A, base=module_base()) is None
    assert newest() == first


def test_stored_config_the_current_checks_refuse_is_a_plain_refusal():
    """A validator tightened without a new config_version: reading the
    config is refused naming the field by title, never Pydantic's text or
    the stored value."""
    stored(1, 3, upgraded(version_1()) | {"retries": 99})
    with pytest.raises(storage.Refused) as raised:
        storage.current(NAME)
    assert raised.value.code == "invalid_config"
    assert raised.value.message == (
        "This module's settings don't pass the current checks (Retries). "
        "Fix them on its settings page."
    )
    assert "99" not in raised.value.message and "pydantic" not in str(raised.value)


def test_a_refused_read_names_a_record_by_titles_never_its_label():
    """A run records the refusal's reason: a record failing the current
    checks is named by the schema's titles and its position, never by its
    label (a group address, config content)."""
    rules = [{"id": "r1", "group": "lectors", "enabled": True, "sources": []}]
    document = upgraded(version_1(rules=rules))
    document["rules"][0]["group"] = "synthetic private@example.org"
    stored(1, 3, document)
    with pytest.raises(storage.Refused) as raised:
        storage.current(NAME)
    assert raised.value.message == (
        "This module's settings don't pass the current checks "
        "(Rules \u203a Rule 1 \u203a Group address). Fix them on its settings page."
    )
    assert "private@example.org" not in raised.value.message


def test_the_state_store_keeps_none_as_json_null():
    """None is stored as JSON null: it round-trips, on create and on
    update, and a stored null is not the missing key's fallback."""
    storage.state.set(NAME, "cleared", None)
    assert storage.state.get(NAME, "cleared", "fallback") is None
    assert storage.state.get(NAME, "missing", "fallback") == "fallback"
    storage.state.set(NAME, "last", "2026-11-30")
    storage.state.set(NAME, "last", None)
    assert storage.state.get(NAME, "last", "fallback") is None
    assert StateEntry.objects.get(module=NAME, key="last").value is None


def stuck():
    """Config a tightened check now refuses in two records (Priority is
    at most 9), stored at the current config_version."""
    document = upgraded(version_1())
    document["rules"] = [
        {**document["rules"][0], "id": "r1", "priority": 99},
        {**document["rules"][0], "id": "r2", "group": "ushers", "priority": 99},
    ]
    return stored(1, 3, document)


def test_config_broken_in_two_records_is_fixed_one_at_a_time():
    """Each write changes one part, so a write is accepted when it adds no
    new problem; the write that fixes the last one is a normal valid
    save."""
    stuck()
    first = edit("r1", priority=5)
    assert first.touched == {"module": False, "records": ["r1"]}
    with pytest.raises(storage.Refused, match="Priority"):
        storage.current(NAME)  # r2 still fails
    edit("r2", priority=6)
    _, config = storage.current(NAME)
    assert [rule.priority for rule in config.rules] == [5, 6]


@pytest.mark.parametrize(
    "write",
    [
        # A new problem (Retries), while both records still fail.
        lambda: storage.save(NAME, {"retries": 99}, actor=A, base=module_base()),
        # Fixing r1's Priority while breaking its Group: a new problem.
        lambda: edit("r1", priority=5, group="has spaces"),
        # r1's Priority still fails, but as a different kind of error (not
        # a number, rather than too large): a problem is its path AND its
        # Pydantic error type, so this swap is a new problem.
        lambda: edit("r1", priority="lots"),
    ],
)
def test_a_write_that_adds_a_problem_is_refused(write):
    """On stuck config a write may not add a problem."""
    stuck()
    with pytest.raises(storage.Invalid):
        write()
    assert newest().number == 1


def test_a_write_that_keeps_the_same_problems_is_accepted():
    """r1 changes but its Priority still fails, like r2's: no new problem,
    so it is saved (stuck config never blocks other edits); the same
    values again change nothing and save nothing."""
    stuck()
    revision = edit("r1", group="readers")
    assert revision.touched == {"module": False, "records": ["r1"]}
    assert record("r1")["group"] == "readers" and record("r1")["priority"] == 99
    assert edit("r1", group="readers") is None
    assert newest() == revision


def test_a_part_already_fixed_can_be_edited_while_another_still_fails():
    """r1 is fixed and r2 still fails: editing r1 again is accepted."""
    stuck()
    edit("r1", priority=5)
    again = edit("r1", priority=4)
    assert again.touched == {"module": False, "records": ["r1"]}
    assert record("r1")["priority"] == 4
    with pytest.raises(storage.Refused, match="Priority"):
        storage.current(NAME)  # r2 still fails


def test_a_step_toward_valid_config_is_still_refused_when_out_of_date():
    """B's page showed r1 before A fixed it: B's own fix of r1, which would
    also remove a problem, is refused as out of date, naming A."""
    stuck()
    b_base, b_page = base("r1"), dict(record("r1"))
    edit("r1", priority=5)
    with pytest.raises(storage.OutOfDate) as raised:
        storage.save_record(
            NAME, "rules", "r1", {**b_page, "priority": 4}, actor=B, base=b_base
        )
    assert raised.value.who == A
    assert record("r1")["priority"] == 5 and newest().number == 2


def test_a_step_toward_valid_config_is_refused_during_maintenance(maintenance_flag):
    """The barrier refuses it like any write; nothing is saved."""
    stuck()
    maintenance_flag.write_text("Updating to 9.9.9\n")
    with pytest.raises(storage.Refused) as raised:
        edit("r1", priority=5)
    assert raised.value.code == "maintenance"
    assert newest().number == 1


def test_a_step_toward_valid_config_is_audited_like_any_save():
    """The accepted step and the save that then makes the config valid
    leave the same kind of audit record: action, actor, target, outcome,
    and the revision and records, never document contents."""
    stuck()
    step = edit("r1", priority=5)
    valid = edit("r2", actor=B, priority=6)
    audits = list(
        AuditRecord.objects.filter(action="module.config.record").order_by("pk")
    )
    assert [(a.actor, a.target, a.outcome, a.details) for a in audits] == [
        (A, NAME, "ok", {"revision": step.number, "records": ["r1"]}),
        (B, NAME, "ok", {"revision": valid.number, "records": ["r2"]}),
    ]


def test_every_config_write_is_audited_under_its_module(fake_module):
    """Each audit record of a config write names the module (``module``,
    the Audit page's module filter): create, save, record writes, bulk
    changes and Undo, revert, reset, and turning the module on and off."""
    storage.newest(NAME)
    storage.save(NAME, {"retries": 4}, actor=A, base=storage.module_base(NAME))
    _, rule = storage.add_record(NAME, "rules", {"group": "lectors"}, actor=A)
    on = storage.set_enabled(
        NAME, "rules", {rule: storage.record_base(NAME, rule)}, True, actor=A
    )
    storage.undo(NAME, on.number, actor=A)
    storage.delete_records(
        NAME, "rules", {rule: storage.record_base(NAME, rule)}, actor=A
    )
    newest = storage.newest(NAME)
    storage.revert(NAME, 1, actor=A, base=newest.number)
    newest = storage.newest(NAME)
    plant_revision(  # damaged config, which only a repair such as Reset changes
        module=NAME,
        number=newest.number + 1,
        actor=B,
        config_version=newest.config_version,
        document={**newest.document, "options": True},
        kind="save",
        touched={"module": True, "records": []},
        collections=COLLECTIONS,
    )
    storage.reset(NAME, actor=A, base=newest.number + 1)
    storage.set_module_enabled(NAME, True, actor=A)
    storage.set_module_enabled(NAME, False, actor=A)
    audited = list(AuditRecord.objects.values_list("action", "module"))
    assert {action for action, _ in audited} == {
        "module.config.create",
        "module.config.save",
        "module.config.record",
        "module.config.bulk",
        "module.config.undo",
        "module.config.revert",
        "module.config.reset",
        "module.enable",
        "module.disable",
    }
    assert {module for _, module in audited} == {NAME}
