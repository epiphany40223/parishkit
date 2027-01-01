"""A second made-up module, for the record identity rules (#2216).

* Two collections (``people`` and ``places``), so record ids can be
  checked across the whole document.
* ``feeds`` is a top-level list of union variants that is NOT a
  collection, and one variant has its own ``id`` field (an outside
  entity's id): it must never count as a record.
* ``renumber`` makes an "after" validator replace the people's ids, and
  ``only_first`` one that keeps only the first person (filters records);
  ``meddle`` makes a "before" validator change the given document IN
  PLACE ("clear" empties ``people``, "rewrite" replaces their ids, "add"
  adds a place: a record nobody added).

Config version 2; the upgrade from version 1 changes nothing. Tests list
it with ``settings.SYNC_MODULES = [MANIFEST_PATH]``.
"""

from typing import Annotated, Literal

from pydantic import Field, model_validator

from parishkit.sync.modules.manifest import Manifest
from parishkit.sync.modules.schema import ConfigModel, Record

from . import SYNC_JOB

MANIFEST_PATH = "sync.fake_module.identity.MANIFEST"


class Person(Record):
    """A record of the first collection. A ``legacy`` key (from an older
    document) makes a "before" validator consume it and replace the id IN
    PLACE, which Sync must refuse."""

    name: str = Field("", title="Name")

    @model_validator(mode="before")
    @classmethod
    def consume_legacy(cls, data):
        """Change the given record dict itself."""
        if isinstance(data, dict) and data.pop("legacy", False):
            data["id"] = f"replaced-{data['id']}"
        return data


class Place(Record):
    """A record of the second collection."""

    name: str = Field("", title="Name")


class ById(ConfigModel):
    """A feed that names an outside entity by its own ``id``."""

    type: Literal["by-id"] = "by-id"
    id: str = Field(title="Entity")


class ByName(ConfigModel):
    """A feed named by a plain name."""

    type: Literal["by-name"] = "by-name"
    name: str = Field("", title="Name")


Feed = Annotated[ById | ByName, Field(discriminator="type")]


class IdentityConfig(ConfigModel):
    """The identity module's settings."""

    renumber: bool = Field(False, title="Renumber")
    only_first: bool = Field(False, title="Only first")
    meddle: Literal["", "clear", "rewrite", "add"] = Field("", title="Meddle")
    people: list[Person] = Field(default_factory=list, title="People")
    places: list[Place] = Field(default_factory=list, title="Places")
    feeds: list[Feed] = Field(default_factory=list, title="Feeds")

    @model_validator(mode="before")
    @classmethod
    def meddle_in_place(cls, data):
        """A validator that changes the input dict itself (which Sync must
        still see: it reads the ids before validating)."""
        if isinstance(data, dict) and data.get("meddle") == "clear":
            data.get("people", []).clear()
        elif isinstance(data, dict) and data.get("meddle") == "rewrite":
            for person in data.get("people", []):
                person["id"] = f"rewritten-{person['id']}"
        elif isinstance(data, dict) and data.get("meddle") == "add":
            data.setdefault("places", []).append({"id": "added", "name": "Added"})
        return data

    @model_validator(mode="after")
    def renumber_people(self):
        """A validator that changes record ids (which Sync must refuse)."""
        if self.renumber:
            for person in self.people:
                person.id = f"new-{person.id}"
        if self.only_first:
            del self.people[1:]
        return self


MANIFEST = Manifest(
    name="identity-module",
    title="Identity module",
    version="1.0.0",
    description="A made-up module for the record identity tests.",
    config_model=IdentityConfig,
    config_version=2,
    upgrades={1: lambda document: document},
    jobs=(SYNC_JOB,),
)
