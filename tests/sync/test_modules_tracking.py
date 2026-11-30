"""Change tracking across a collection's change of shape (#2216): each
document is read with its own recorded collection keys."""

import pytest

from parishkit.sync.modules import registry, upgrades
from parishkit.sync.modules.models import ConfigRevision

from .fake_module.shapes import DROPPED, DROPPED_PATH, FLAG_PATH, FLAG_TO_COLLECTION

pytestmark = pytest.mark.django_db


def stored(manifest, document, collections):
    """A version 1 revision, recording its own collection keys."""
    return ConfigRevision.objects.create(
        module=manifest.name,
        number=1,
        actor="a@example.org",
        config_version=1,
        document=document,
        kind="save",
        touched={"module": True, "records": []},
        collections=collections,
    )


def test_a_flag_that_became_a_collection_is_tracked_without_error(settings):
    """Version 1's ``rules`` was True, not a list: read with version 1's
    keys (no collections) it is a module-level field that changed."""
    settings.SYNC_MODULES = [FLAG_PATH]
    assert registry.get(FLAG_TO_COLLECTION.name) is FLAG_TO_COLLECTION
    stored(FLAG_TO_COLLECTION, {"rules": True}, [])
    revision = upgrades.upgrade(FLAG_TO_COLLECTION)
    assert revision.document == {"rules": []}
    assert revision.touched == {"module": True, "records": []}
    assert revision.collections == ["rules"]


def test_an_acknowledged_dropped_collection_lists_its_records_as_touched(settings):
    """The dropped records are removed by the upgrade revision, so their
    History shows it."""
    settings.SYNC_MODULES = [DROPPED_PATH]
    assert registry.get(DROPPED.name) is DROPPED
    person = {"id": "person-1", "name": "Pat"}
    stored(
        DROPPED,
        {"people": [person], "extras": [{"id": "extra-1"}, {"id": "extra-2"}]},
        ["extras", "people"],
    )
    revision = upgrades.upgrade(DROPPED)
    assert revision.document == {"people": [person]}
    assert revision.touched == {"module": False, "records": ["extra-1", "extra-2"]}
