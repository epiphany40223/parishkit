"""Record identity (#2216): ids unique across the whole document and
unchanged by validation, upgrades and reverts, checked on the final,
normalized document. Uses the identity fake module."""

import pytest
from pydantic import Field

from parishkit.sync.modules import registry, schema, storage, upgrades
from parishkit.sync.modules.manifest import Manifest, ManifestError, check
from parishkit.sync.modules.models import ConfigRevision
from parishkit.sync.modules.schema import ConfigModel

from .fake_module.identity import MANIFEST, MANIFEST_PATH, Feed, Person

NAME = MANIFEST.name
COLLECTIONS = ["people", "places"]  # what the identity module stores
A = "a@example.org"

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def identity_module(settings):
    """Install the identity module."""
    settings.SYNC_MODULES = [MANIFEST_PATH]
    assert registry.get(NAME) is MANIFEST


def stored(number, version, document):
    """A revision stored directly, as an older version of Sync would have."""
    return ConfigRevision.objects.create(
        module=NAME,
        number=number,
        actor=A,
        config_version=version,
        document=document,
        kind="save",
        touched={"module": True, "records": []},
        collections=COLLECTIONS,
    )


def document(**changes):
    """A version 1 document with one person and the home place."""
    return {
        "renumber": False,
        "people": [{"id": "person-1", "name": "Pat"}],
        "places": [{"id": "place-1", "name": "Home"}],
        "feeds": [],
        **changes,
    }


def test_revision_1_goes_through_the_identity_checks(monkeypatch):
    """The defaults are stored through validate(), like every write."""
    seen = []
    real = storage.validate
    monkeypatch.setattr(
        storage, "validate", lambda name, doc: seen.append(name) or real(name, doc)
    )
    revision = storage.newest(NAME)
    assert seen == [NAME]
    assert revision.document["places"] == [] and revision.collections == COLLECTIONS


def test_an_id_repeated_in_another_collection_is_refused():
    """Ids are unique across the whole document, not per collection."""
    with pytest.raises(storage.Invalid) as raised:
        storage.validate(NAME, document(places=[{"id": "person-1", "name": "X"}]))
    assert raised.value.errors == {"places": schema.DUPLICATE_ID}


def test_a_validator_that_changes_ids_is_refused_on_save():
    """A save whose validation replaced the people's ids saves nothing."""
    storage.add_record(NAME, "people", {"name": "Pat"}, actor=A)
    before = storage.newest(NAME).number
    with pytest.raises(storage.Invalid) as raised:
        storage.save(NAME, {"renumber": True}, actor=A, base=storage.module_base(NAME))
    assert raised.value.errors == {"people": schema.CHANGED_IDS}
    assert storage.newest(NAME).number == before


def test_a_list_of_union_variants_with_their_own_id_is_not_a_collection():
    """``feeds`` items carry an outside entity's ``id``; they are never
    counted as records, so the upgrade and a revert pass."""
    feeds = [{"type": "by-id", "id": "42"}, {"type": "by-name", "name": "x"}]
    assert "feeds" not in schema.record_ids(document(feeds=feeds), registry.tree(NAME))
    stored(1, 1, document(feeds=feeds))
    assert upgrades.upgrade_all() == []
    upgraded = storage.newest(NAME)
    assert upgraded.document["feeds"] == feeds
    reverted = storage.revert(NAME, 1, actor=A, base=upgraded.number)
    assert reverted is None  # the same document: nothing to save


def test_an_upgrade_whose_validation_adds_a_record_fails():
    """A validator that adds a place, a record the document never had.
    (A collection's default can't do it: registration refuses non-empty
    collection defaults.)"""
    stored(1, 1, document(meddle="add"))
    with pytest.raises(storage.UpgradeFailed, match=r"current checks \(Places\)"):
        upgrades.upgrade(MANIFEST)


def test_an_upgrade_whose_validator_changes_ids_fails():
    """Checked on the final, validated document."""
    stored(1, 1, document(renumber=True))
    with pytest.raises(storage.UpgradeFailed, match=r"current checks \(People\)"):
        upgrades.upgrade(MANIFEST)


def test_an_upgrade_that_repeats_an_id_across_collections_fails():
    """The upgrade functions' result is checked across the whole document."""
    stored(1, 1, document(places=[{"id": "person-1", "name": "Home"}]))
    with pytest.raises(storage.UpgradeFailed, match="didn't keep the records' ids"):
        upgrades.upgrade(MANIFEST)


@pytest.mark.parametrize(
    ("version", "old", "words"),
    [
        (2, document(renumber=True), "People: The records here"),
        (1, document(meddle="add"), "Places: The"),
    ],
)
def test_a_revert_whose_validation_changes_the_records_is_refused(version, old, words):
    """Reverts run the same checks on the final document: a validator that
    renumbers, or one that adds a record."""
    stored(1, version, old)
    stored(2, 2, document())
    with pytest.raises(storage.Refused, match=words) as raised:
        storage.revert(NAME, 1, actor=A, base=2)
    assert raised.value.code == "unrevertable"
    assert storage.newest(NAME).number == 2


@pytest.mark.parametrize("meddle", ["clear", "rewrite"])
def test_a_before_validator_changing_the_input_in_place_is_refused_on_save(meddle):
    """The ids are read before validating, so a "before" validator that
    empties a collection or rewrites ids in the given dict is still seen."""
    storage.add_record(NAME, "people", {"name": "Pat"}, actor=A)
    before = storage.newest(NAME).number
    with pytest.raises(storage.Invalid) as raised:
        storage.save(NAME, {"meddle": meddle}, actor=A, base=storage.module_base(NAME))
    assert raised.value.errors == {"people": schema.CHANGED_IDS}
    assert storage.newest(NAME).number == before


@pytest.mark.parametrize("meddle", ["clear", "rewrite"])
def test_an_upgrade_whose_before_validator_changes_ids_in_place_fails(meddle):
    """Upgrades read the ids before validating too."""
    stored(1, 1, document(meddle=meddle))
    with pytest.raises(storage.UpgradeFailed, match=r"current checks \(People\)"):
        upgrades.upgrade(MANIFEST)


def test_a_revert_whose_before_validator_changes_ids_in_place_is_refused():
    """And so do reverts."""
    stored(1, 2, document(meddle="rewrite"))
    stored(2, 2, document())
    with pytest.raises(storage.Refused, match="People: The records here"):
        storage.revert(NAME, 1, actor=A, base=2)
    assert storage.newest(NAME).number == 2


# ---- Collections a later version removed -----------------------------------
#
# Which keys held records comes from the revision's recorded
# ``collections``, never from a list's shape.


class Flagged(ConfigModel):
    """Version 2 of a made-up module: version 1's ``rules`` collection is
    now a flag, and its ``feeds`` (by-id union variants) are gone."""

    people: list[Person] = Field(default_factory=list, title="People")
    rules: bool = Field(False, title="Use rules")
    sources: list[Feed] = Field(default_factory=list, title="Sources")


def rules_to_flag(document):
    """The version 1 to 2 upgrade: the rules become a flag; ``feeds`` is
    removed, or renamed to ``sources`` when ``rename`` is set."""
    document["rules"] = bool(document.get("rules"))
    feeds = document.pop("feeds", [])
    if document.pop("rename", False):
        document["sources"] = feeds
    return document


def flagging(**changes) -> Manifest:
    """A manifest whose version 2 turned ``rules`` into a flag."""
    return Manifest(
        name="flagging-module",
        title="Flagging module",
        version="1.0.0",
        description="Turns a collection into a flag in config version 2.",
        config_model=Flagged,
        config_version=2,
        upgrades={1: rules_to_flag},
        **changes,
    )


def version_1_of_flagging(**changes):
    """A version 1 document: two rules, and a by-id feed."""
    return {
        "people": [{"id": "person-1", "name": "Pat"}],
        "rules": [{"id": "rule-1"}, {"id": "rule-2"}],
        "feeds": [{"type": "by-id", "id": "42"}],
        **changes,
    }


V1_COLLECTIONS = ["people", "rules"]  # feeds was never a collection


def upgrade_flagging(manifest, document):
    """Upgrade a version 1 document of the flagging module."""
    return storage.upgrade_document(
        manifest, check(manifest), document, 1, V1_COLLECTIONS
    )


def test_a_collection_that_became_a_flag_must_keep_its_records():
    """``rules`` is still a field, but no longer a collection: its records
    would vanish, so the upgrade fails without an acknowledgement."""
    with pytest.raises(storage.UpgradeFailed, match="didn't keep the records' ids"):
        upgrade_flagging(flagging(), version_1_of_flagging())


def test_an_acknowledged_collection_may_become_a_flag():
    """``dropped_collections`` names it and the version that changed it."""
    manifest = flagging(dropped_collections={"rules": 2})
    upgraded = upgrade_flagging(manifest, version_1_of_flagging())
    assert upgraded["rules"] is True and upgraded["people"][0]["id"] == "person-1"


@pytest.mark.parametrize("rename", [False, True])
def test_a_removed_or_renamed_list_of_by_id_variants_never_counts(rename):
    """``feeds`` was never recorded as a collection, so removing or
    renaming it needs no acknowledgement, although its items carry ids."""
    manifest = flagging(dropped_collections={"rules": 2})
    upgraded = upgrade_flagging(manifest, version_1_of_flagging(rename=rename))
    assert upgraded["sources"] == ([{"type": "by-id", "id": "42"}] if rename else [])


def test_a_dropped_collection_is_counted_in_a_revert_too():
    """A whole revert of a stored version 1 revision reads its recorded
    collections: the identity module's version 1 recorded ``extras``,
    which version 2 does not have, so it is refused."""
    ConfigRevision.objects.create(
        module=NAME,
        number=1,
        actor=A,
        config_version=1,
        document={**document(), "extras": [{"id": "extra-1"}]},
        kind="save",
        touched={"module": True, "records": []},
        collections=[*COLLECTIONS, "extras"],
    )
    stored(2, 2, document())
    with pytest.raises(storage.Refused, match="didn't keep the records' ids"):
        storage.revert(NAME, 1, actor=A, base=2)


@pytest.mark.parametrize(
    ("dropped", "words"),
    [
        ({"people": 2}, "'people' is still a collection"),
        ({"rules": 1}, "config_version that removed it"),
        ({"rules": 3}, "config_version that removed it"),
    ],
)
def test_bad_dropped_collections_are_refused_at_registration(dropped, words):
    """The acknowledgement must name a key that is no longer a collection
    and a version from 2 to config_version."""
    with pytest.raises(ManifestError, match=words):
        check(flagging(dropped_collections=dropped))


def test_a_record_revert_never_lets_its_label_change_the_record():
    """The revert's summary names the record by validating it; that runs on
    a copy, so a validator that consumes a legacy key and replaces the id
    in place cannot slip the replaced id past the identity check."""
    stored(1, 2, document(people=[{"id": "person-1", "name": "Pat", "legacy": True}]))
    stored(2, 2, document())
    with pytest.raises(storage.Refused, match="People: The records here"):
        storage.revert(
            NAME,
            1,
            actor=A,
            base=storage.record_base(NAME, "person-1"),
            record=("people", "person-1"),
        )
    assert [p["id"] for p in storage.newest(NAME).document["people"]] == ["person-1"]


def test_a_record_revert_is_not_blocked_by_another_collections_records():
    """Revision 1 recorded an ``extras`` collection that version 2 removed
    without acknowledging it (legitimately: the live document's was empty
    by then). Reverting one person from revision 1 only checks people."""
    ConfigRevision.objects.create(
        module=NAME,
        number=1,
        actor=A,
        config_version=1,
        document={**document(), "extras": [{"id": "extra-1"}]},
        kind="save",
        touched={"module": True, "records": []},
        collections=[*COLLECTIONS, "extras"],
    )
    stored(2, 2, document(people=[{"id": "person-1", "name": "Renamed"}]))
    reverted = storage.revert(
        NAME,
        1,
        actor=A,
        base=storage.record_base(NAME, "person-1"),
        record=("people", "person-1"),
    )
    assert storage.newest(NAME).document["people"] == [
        {"id": "person-1", "name": "Pat"}
    ]
    assert reverted.touched == {"module": False, "records": ["person-1"]}


def test_a_record_revert_still_fails_when_the_upgrade_functions_fail(monkeypatch):
    """The scope narrows the record checks only: an upgrade function that
    raises still refuses the revert."""

    def broken(old):
        """An upgrade that fails."""
        raise KeyError("people")

    monkeypatch.setitem(MANIFEST.upgrades, 1, broken)
    stored(1, 1, document())
    stored(2, 2, document())
    with pytest.raises(storage.Refused, match="version 1 failed"):
        storage.revert(
            NAME,
            1,
            actor=A,
            base=storage.record_base(NAME, "person-1"),
            record=("people", "person-1"),
        )


def test_an_added_empty_collection_is_not_a_module_level_change():
    """Config written before ``people`` existed (same config_version; it
    was added with an empty default). Read with the current schema, the
    renormalized document's new empty collection is a collection, so a
    save of one place leaves the module-level fields and their base alone."""
    home = {"id": "place-1", "name": "Home"}
    ConfigRevision.objects.create(
        module=NAME,
        number=1,
        actor=A,
        config_version=2,
        document={"renumber": False, "meddle": "", "places": [home], "feeds": []},
        kind="save",
        touched={"module": True, "records": ["place-1"]},
        collections=["places"],
    )
    module_base = storage.module_base(NAME)
    revision = storage.save_record(
        NAME,
        "places",
        "place-1",
        {"name": "House"},
        actor=A,
        base=storage.record_base(NAME, "place-1"),
    )
    assert revision.touched == {"module": False, "records": ["place-1"]}
    assert storage.module_base(NAME) == module_base


def test_renormalizing_never_changes_the_stored_baseline():
    """The newest revision holds a record whose validator would replace its
    id in place. Normalizing it fails the identity check, and the fallback
    is the document as stored, so an unrelated save cannot slip the
    replaced id in. That save keeps the stored problem and adds none, so
    it is accepted as written (stuck config can still be edited), and the
    id stays as stored."""
    legacy = {"id": "person-1", "name": "Pat", "legacy": True}
    stored(1, 2, document(people=[legacy]))
    with pytest.raises(storage.Invalid) as raised:
        storage.validate(NAME, storage.newest(NAME).document)
    assert raised.value.errors == {"people": schema.CHANGED_IDS}
    revision = storage.save(
        NAME,
        {"feeds": [{"type": "by-name", "name": "x"}]},
        actor=A,
        base=storage.module_base(NAME),
    )
    assert revision.number == 2
    assert revision.document["feeds"] == [{"type": "by-name", "name": "x"}]
    assert revision.document["people"] == [legacy]


@pytest.mark.parametrize(
    "changes",
    [
        # An "after" validator that filters records out.
        {
            "only_first": True,
            "people": [
                {"id": "person-1", "name": "Pat"},
                {"id": "person-2", "name": "Sam"},
            ],
        },
        # A "before" validator that empties the given dict in place.
        {"meddle": "clear"},
    ],
)
def test_reading_config_whose_validation_changes_the_records_is_refused(changes):
    """current() applies the same record identity checks as a write, on a
    copy: the plain invalid_config refusal, and the stored revision is
    left as it was."""
    revision = stored(1, 2, document(**changes))
    with pytest.raises(storage.Refused) as raised:
        storage.current(NAME)
    assert raised.value.code == "invalid_config"
    assert "(People)" in raised.value.message
    revision.refresh_from_db()
    assert revision.document == document(**changes)
