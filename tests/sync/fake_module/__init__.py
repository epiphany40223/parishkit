"""A made-up module that exercises every kind of config field (#2216).

Its data is fake (``example.org`` addresses, invented names). Config
version 3 has two upgrades: version 1 called the parish's display name
``name``; version 2 added each rule's ``priority`` (it appears with its
default). Both carry every record's ``id`` through, as upgrades must.

Tests list it with ``settings.SYNC_MODULES = [MANIFEST_PATH]``.
"""

from decimal import Decimal
from enum import Enum
from typing import Annotated, Literal

from pydantic import Field, field_validator

from parishkit.sync.modules.manifest import Job, Manifest
from parishkit.sync.modules.schema import ConfigModel, Record

MANIFEST_PATH = "sync.fake_module.MANIFEST"
# A job for the made-up modules, as each needs one. There is no such
# function: nothing but a job's own process may import it.
SYNC_JOB = Job("sync", "Sync", "every 1h", 600, 120, "fake.jobs.sync")


class Tone(Enum):
    """A choice from an Enum."""

    PLAIN = "plain"
    WARM = "warm"


class Options(ConfigModel):
    """A nested group of options."""

    model_config = {"title": "Options"}

    when_leaving: Literal["remove", "keep"] = Field(
        "remove", title="When a member leaves", description="What happens to them."
    )
    tone: Tone = Field(Tone.PLAIN, title="Tone")


def kept_warmly() -> Options:
    """A rule's own handling: not the Options defaults, and an Enum member
    that is not the first, so a form must show the factory's values."""
    return Options(when_leaving="keep", tone=Tone.WARM)


class ListLink(ConfigModel):
    """An outside list a rule is tied to: a nullable group (read-only)."""

    model_config = {"title": "Linked list"}

    address: str = Field("", title="List address")


class MinistrySource(ConfigModel):
    """A union variant: members of ministries."""

    model_config = {"title": "Ministry"}

    type: Literal["ministry"] = "ministry"
    ministries: list[str] = Field(default_factory=list, title="Ministries")


class WorkgroupSource(ConfigModel):
    """Another union variant: a workgroup and its leaders."""

    model_config = {"title": "Workgroup"}

    type: Literal["workgroup"] = "workgroup"
    workgroup: str = Field("", title="Workgroup", max_length=40)
    leaders_only: bool = Field(False, title="Leaders only")


Source = Annotated[MinistrySource | WorkgroupSource, Field(discriminator="type")]


class EmailDelivery(ConfigModel):
    """A union variant with a required field and a nested group."""

    model_config = {"title": "Email"}

    type: Literal["by-email"] = "by-email"
    address: str = Field(title="Address", min_length=1)
    options: Options = Field(default_factory=Options, title="Options")


class FolderDelivery(ConfigModel):
    """A variant with a field of the same name as another's, and a list of
    unions of its own."""

    model_config = {"title": "Folder"}

    type: Literal["folder"] = "folder"
    address: str = Field("reports", title="Folder name")
    copies: list[Source] = Field(default_factory=list, title="Copies")


Delivery = Annotated[EmailDelivery | FolderDelivery, Field(discriminator="type")]


class Rule(Record):
    """One record of the ``rules`` collection."""

    model_config = {"title": "Rule"}

    group: str = Field(
        title="Group address",
        description="The group this rule keeps in step.",
        min_length=1,
        max_length=60,
        json_schema_extra={"unique": True},
    )
    enabled: bool = Field(False, title="On")
    priority: int = Field(5, title="Priority", ge=1, le=9)
    handling: Options = Field(default_factory=kept_warmly, title="Handling")
    link: ListLink | None = Field(
        None,
        title="Linked list",
        description="Each rule is tied to its own list.",
        json_schema_extra={"unique": True},
    )
    sources: list[Source] = Field(
        default_factory=list,
        title="Sources",
        json_schema_extra={"item_title": "Source"},
    )

    @property
    def label(self) -> str:
        """A rule goes by its group address."""
        return self.group

    @field_validator("group")
    @classmethod
    def no_spaces(cls, value: str) -> str:
        """A module's own check, with its own plain words."""
        if " " in value:
            raise ValueError("A group address has no spaces.")
        return value


class FakeConfig(ConfigModel):
    """The fake module's whole config."""

    display_name: str = Field(
        "Example Parish",
        title="Display name",
        description="Shown in reports.",
        json_schema_extra={"widget": "wide"},
    )
    retries: int = Field(3, title="Retries", ge=0, le=10)
    threshold: Decimal = Field(Decimal("0.5"), title="Threshold")
    ratio: float = Field(0.25, title="Match ratio")
    notify: bool = Field(True, title="Send reports")
    digest: bool | None = Field(None, title="Send a digest")
    report_to: str | None = Field(None, title="Report address")
    notes: str = Field("", title="Notes", json_schema_extra={"widget": "textarea"})
    keywords: list[str] = Field(default_factory=list, title="Keywords")
    options: Options = Field(default_factory=Options, title="Options")
    delivery: Delivery | None = Field(
        None, title="Delivery", description="Where reports go."
    )
    rules: list[Rule] = Field(default_factory=list, title="Rules")


def upgrade_1(document: dict) -> dict:
    """Version 1 called the display name ``name``."""
    document = dict(document)
    document["display_name"] = document.pop("name", "Example Parish")
    return document


def upgrade_2(document: dict) -> dict:
    """Version 2 had no rule priorities; give each the default."""
    document = dict(document)
    document["rules"] = [{**rule, "priority": 5} for rule in document.get("rules", [])]
    return document


MANIFEST = Manifest(
    name="fake-module",
    title="Fake module",
    version="0.1.0",
    description="A made-up module for the framework's tests.",
    config_model=FakeConfig,
    config_version=3,
    upgrades={1: upgrade_1, 2: upgrade_2},
    jobs=(
        SYNC_JOB,
        Job("report", "Weekly report", "weekly mon 06:00", 300, 60, "fake.jobs.report"),
    ),
)
