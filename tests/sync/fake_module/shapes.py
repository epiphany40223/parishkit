"""Made-up modules whose collections change shape between versions (#2216).

* ``FLAG_TO_COLLECTION``: version 1's ``rules`` was a flag; version 2 makes
  it a collection (the upgrade turns the flag into an empty list).
* ``DROPPED``: version 1 had an ``extras`` collection; version 2 removes it,
  acknowledged in ``dropped_collections``.

Tests list one with ``settings.SYNC_MODULES = [FLAG_PATH]`` or
``[DROPPED_PATH]``.
"""

from pydantic import Field

from parishkit.sync.modules.manifest import Manifest
from parishkit.sync.modules.schema import ConfigModel, Record

from . import SYNC_JOB

FLAG_PATH = "sync.fake_module.shapes.FLAG_TO_COLLECTION"
DROPPED_PATH = "sync.fake_module.shapes.DROPPED"


class Item(Record):
    """A record of either module."""

    name: str = Field("", title="Name")


class WithRules(ConfigModel):
    """Version 2 of the flag module: ``rules`` is now a collection."""

    rules: list[Item] = Field(default_factory=list, title="Rules")


def flag_to_rules(document):
    """The version 1 to 2 upgrade: the flag becomes an empty collection."""
    document["rules"] = []
    return document


FLAG_TO_COLLECTION = Manifest(
    name="flag-module",
    title="Flag module",
    version="1.0.0",
    description="Turns a flag into a collection in config version 2.",
    config_model=WithRules,
    config_version=2,
    upgrades={1: flag_to_rules},
    jobs=(SYNC_JOB,),
)


class WithoutExtras(ConfigModel):
    """Version 2 of the dropped module: ``extras`` is gone."""

    people: list[Item] = Field(default_factory=list, title="People")


def drop_extras(document):
    """The version 1 to 2 upgrade: removes the extras."""
    document.pop("extras", None)
    return document


DROPPED = Manifest(
    name="dropped-module",
    title="Dropped module",
    version="1.0.0",
    description="Drops a collection in config version 2.",
    config_model=WithoutExtras,
    config_version=2,
    upgrades={1: drop_extras},
    dropped_collections={"extras": 2},
    jobs=(SYNC_JOB,),
)
