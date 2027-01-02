"""Manifests and the registry of installed modules (#2216, 1.1 and 1.2)."""

import dataclasses
import re
from typing import Annotated, Literal

import pytest
from pydantic import (
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from parishkit.sync.modules import checks, registry
from parishkit.sync.modules.manifest import (
    Job,
    Manifest,
    ManifestError,
    check,
    check_datasets,
)
from parishkit.sync.modules.schema import ConfigModel, Record
from parishkit.sync.secrets.slots import Slot

from .fake_module import MANIFEST, MANIFEST_PATH


def variant(**changes) -> Manifest:
    """The fake manifest with some fields replaced."""
    return dataclasses.replace(MANIFEST, **changes)


SLOT = Slot(("api_key",), "API key")


def job(**changes) -> Job:
    """A good job, or one with some fields replaced."""
    good = Job("ab", "A", "every 1h", 60, 60, "fake.jobs.sync")
    return dataclasses.replace(good, **changes)


def test_the_fake_manifest_passes_and_yields_its_schema():
    """A good manifest's check returns the config schema."""
    assert check(MANIFEST).child("rules").kind == "collection"


def test_a_producers_job_has_no_schedule():
    """It runs when another job needs its data."""
    assert check(variant(produces=("a.b",), jobs=(job(schedule=None),)))


class NeedsValue(ConfigModel):
    """A model whose defaults are not a valid document."""

    address: str = Field(title="Address")


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"name": "Fake Module"}, "lowercase"),
        ({"name": "x"}, "lowercase"),
        # The core owns Sync's own credential slots (secrets.slots.CORE).
        ({"name": "core"}, "reserved for Sync itself"),
        ({"title": ""}, "title and version"),
        ({"config_version": 0}, "at least 1"),
        ({"upgrades": {1: lambda d: d}}, r"versions \[1, 2\]"),
        (
            {"upgrades": {1: lambda d: d, 2: lambda d: d, 3: lambda d: d}},
            r"versions \[1, 2\]",
        ),
        ({"upgrades": {1: "nope", 2: lambda d: d}}, "must be functions"),
        ({"jobs": (job(), job())}, "same name"),
        ({"jobs": ("sync",)}, "not a Job"),
        ({"jobs": (job(schedule=""),)}, "a name, a title and a schedule"),
        ({"jobs": (job(title=""),)}, "a name, a title and a schedule"),
        ({"jobs": (job(schedule="hourly"),)}, "job 'ab': 'hourly' is not a schedule"),
        ({"jobs": (job(schedule="every 90m"),)}, "is not a schedule, such as every"),
        ({"jobs": (job(timeout=0),)}, "1 to 86400 whole seconds"),
        ({"jobs": (job(timeout=86_401),)}, "1 to 86400 whole seconds"),
        ({"jobs": (job(timeout=90.5),)}, "1 to 86400 whole seconds"),
        ({"jobs": (job(stall_timeout=True),)}, "1 to 86400 whole seconds"),
        ({"jobs": (job(stall_timeout=61),)}, "stall timeout longer"),
        ({"jobs": (job(run=""),)}, "dotted path"),
        ({"jobs": (job(run="sync"),)}, "dotted path"),
        ({"jobs": (job(run="fake.jobs:sync"),)}, "dotted path"),
        ({"jobs": (job(run=print),)}, "dotted path"),
        # A bare string is not a tuple of names, and no name is a path.
        ({"consumes": "fake.people"}, "consumes must be a tuple"),
        ({"produces": ("../people",)}, "produces must be a tuple"),
        ({"consumes": ("a.b", "a.b")}, "same dataset twice"),
        ({"produces": ("a.b",)}, "exactly one job"),
        (
            {"produces": ("a.b",), "jobs": (job(),)},
            "job 'ab' makes a dataset, so it can't have a schedule",
        ),
        ({"jobs": (job(schedule=None),)}, "job 'ab' needs a schedule"),
        ({"jobs": ()}, "a tuple of at least one Job"),
        ({"jobs": None}, "a tuple of at least one Job"),
        ({"jobs": job()}, "a tuple of at least one Job"),
        ({"jobs": {"sync": job()}}, "a tuple of at least one Job"),
        ({"jobs": (job(title="  "),)}, "a name, a title and a schedule"),
        ({"jobs": (job(title=7),)}, "a name, a title and a schedule"),
        ({"jobs": (job(schedule=60),)}, "a name, a title and a schedule"),
        ({"jobs": (job(run="fake.import.sync"),)}, "dotted path"),
        ({"name": "fake-module\n"}, "lowercase"),
        ({"credentials": [SLOT]}, "map each slot's name"),
        ({"credentials": None}, "map each slot's name"),
        ({"credentials": {"api": Slot(("api_key",), " ")}}, "credential slot 'api'"),
        ({"core_credentials": "parishsoft"}, "core_credentials must be a tuple"),
        ({"core_credentials": ("google",)}, "Sync itself has no .* 'google'"),
        ({"core_credentials": (["parishsoft"],)}, "Sync itself has no"),
        ({"core_credentials": ("parishsoft",) * 2}, "same slot twice"),
        (
            {"core_credentials": ("parishsoft",), "credentials": {"parishsoft": SLOT}},
            "both its own and Sync's",
        ),
        ({"credentials": {"Google Key": SLOT}}, "credential slot 'Google Key'"),
        ({"credentials": {"api": "api_key"}}, "credential slot 'api'"),
        ({"credentials": {"api": Slot(("api_key",), "")}}, "credential slot 'api'"),
        ({"credentials": {"a" * 101: SLOT}}, "credential slot"),
        ({"config_model": NeedsValue, "config_version": 1, "upgrades": {}}, "defaults"),
    ],
)
def test_bad_manifests_are_refused_naming_the_module(changes, words):
    """Each problem is reported with the module's name."""
    with pytest.raises(ManifestError, match=words) as raised:
        check(variant(**changes))
    assert "Module" in str(raised.value)


class BadDefault(ConfigModel):
    """A default its own constraint refuses (Pydantic does not check it)."""

    retries: int = Field(-1, title="Retries", ge=0)


class Inner(ConfigModel):
    """A nested group with a bad default."""

    size: int = Field(0, title="Size", ge=1)


class BadNestedDefault(ConfigModel):
    """The root, whose nested group's default is invalid."""

    inner: Inner = Field(default_factory=Inner, title="Inner")


class Order(Record):
    """A record whose default its own constraint refuses."""

    quantity: int = Field(0, title="Quantity", ge=1)


class EmptyOrders(ConfigModel):
    """No record at first, so the dumped defaults never show the bad one."""

    orders: list[Order] = Field(default_factory=list, title="Orders")


class Plain(ConfigModel):
    """A valid union variant."""

    type: Literal["plain"] = "plain"


class Counted(ConfigModel):
    """A union variant whose default its constraint refuses."""

    type: Literal["counted"] = "counted"
    count: int = Field(-1, title="Count", ge=0)


class UnusedVariant(ConfigModel):
    """The bad variant is not chosen by the defaults."""

    choice: Annotated[Plain | Counted, Field(discriminator="type")] = Field(
        default_factory=Plain, title="Choice"
    )


@pytest.mark.parametrize(
    ("model", "words"),
    [
        (BadDefault, "retries: its default is not a valid value"),
        (BadNestedDefault, "inner.size: its default is not a valid value"),
        (EmptyOrders, "orders.quantity: its default is not a valid value"),
        (UnusedVariant, "choice.count: its default is not a valid value"),
    ],
)
def test_defaults_are_validated_at_registration(model, words):
    """Every field's default, in every model the schema reaches, must be
    valid, including a record's when the collection starts empty and an
    unchosen union variant's: Pydantic fills defaults in without checking
    them, so a record added later would store a value the next read
    refuses."""
    with pytest.raises(ManifestError, match=words) as raised:
        check(variant(config_model=model, config_version=1, upgrades={}))
    assert "Module 'fake-module'" in str(raised.value)


@pytest.mark.parametrize(
    ("path", "words"),
    [
        ("sync.fake_module.broken.name_error.MANIFEST", "imported (NameError)"),
        (
            "sync.fake_module.broken.schema_error.MANIFEST",
            "imported (PydanticSchemaGenerationError)",
        ),
        ("sync.fake_module.broken.crashing.MANIFEST", "checked (RuntimeError)"),
    ],
)
def test_a_module_that_crashes_is_a_manifest_error(settings, path, words):
    """Any exception from a module's own code (at import, or while its
    defaults are built) is reported as E001 naming the path and the
    exception's type, never its text, and never as a traceback."""
    settings.SYNC_MODULES = [path]
    with pytest.raises(ManifestError, match=re.escape(words)) as raised:
        registry.load()
    assert path in str(raised.value)
    assert "synthetic-private-value" not in str(raised.value)
    (error,) = checks.manifests(None)
    assert error.id == "sync_modules.E001" and words in error.msg


class Item(Record):
    """A record for the collection-default models."""

    name: str = Field("", title="Name")


SHARED = Item(name="shared")


class DefaultRecord(ConfigModel):
    """A collection that starts with a record."""

    items: list[Item] = Field(default_factory=lambda: [Item()], title="Items")


class SameRecordTwice(ConfigModel):
    """Defaults that list the same record twice (so its id twice)."""

    items: list[Item] = Field(default_factory=lambda: [SHARED, SHARED], title="Items")


@pytest.mark.parametrize("model", [DefaultRecord, SameRecordTwice])
def test_a_collection_default_must_be_empty(model):
    """Records are added, with framework ids, never defaulted: a default
    record would appear, as a record nobody added, in any document that
    lacks the key (an additive model change)."""
    with pytest.raises(ManifestError, match="items: a collection's default must be"):
        check(variant(config_model=model, config_version=1, upgrades={}))


class SeedsWhenEmpty(ConfigModel):
    """An idempotent "after" validator that adds a record only when the
    collection is empty: the field's own default is empty, and validating
    the built defaults again changes nothing."""

    items: list[Item] = Field(default_factory=list, title="Items")

    @model_validator(mode="after")
    def seed(self):
        """Add one record if there is none."""
        if not self.items:
            self.items.append(Item(id="seeded", name="x"))
        return self


class SeedsInPlace(ConfigModel):
    """A "before" validator that seeds the given dict in place."""

    items: list[Item] = Field(default_factory=list, title="Items")

    @model_validator(mode="before")
    @classmethod
    def seed(cls, data):
        """Change the input dict itself."""
        if isinstance(data, dict) and not data.get("items"):
            data["items"] = [{"id": "seeded", "name": "x"}]
        return data


@pytest.mark.parametrize("model", [SeedsWhenEmpty, SeedsInPlace])
def test_defaults_a_validator_seeds_with_records_are_refused(model):
    """The built defaults must hold no records either, whatever adds them."""
    with pytest.raises(ManifestError, match=r"defaults hold records \(Items\)"):
        check(variant(config_model=model, config_version=1, upgrades={}))


class FieldSkipsDefaultValidation(Record):
    """A record field that turns default validation off."""

    quantity: int = Field(0, ge=1, validate_default=False, title="Quantity")


class ModelSkipsDefaultValidation(Record):
    """A record model that turns default validation off for all fields."""

    model_config = ConfigDict(validate_default=False)

    quantity: int = Field(1, ge=1, title="Quantity")


@pytest.mark.parametrize(
    "record", [FieldSkipsDefaultValidation, ModelSkipsDefaultValidation]
)
def test_turning_default_validation_off_is_refused(record):
    """Either form would let a record added later store an unchecked
    default, so registration refuses it (even for a valid default)."""

    class Orders(ConfigModel):
        """An initially empty collection of such records."""

        orders: list[record] = Field(default_factory=list, title="Orders")

    with pytest.raises(ManifestError, match=r"orders\.\w+: its default must be"):
        check(variant(config_model=Orders, config_version=1, upgrades={}))


class NoSpaces(Record):
    """A record whose default its own field validator refuses."""

    group: str = Field("a b", title="Group")

    @field_validator("group")
    @classmethod
    def no_spaces(cls, value):
        """Groups have no spaces."""
        if " " in value:
            raise ValueError("no spaces")
        return value


class RecordValidatorDefault(ConfigModel):
    """No record at first, so only the schema-wide check sees it."""

    groups: list[NoSpaces] = Field(default_factory=list, title="Groups")


class Positive(ConfigModel):
    """A union variant whose default its own field validator refuses."""

    type: Literal["positive"] = "positive"
    n: int = Field(0, title="N")

    @field_validator("n")
    @classmethod
    def positive(cls, value):
        """N must be positive."""
        if value < 1:
            raise ValueError("positive")
        return value


class VariantValidatorDefault(ConfigModel):
    """The bad variant is not chosen by the defaults."""

    choice: Annotated[Plain | Positive, Field(discriminator="type")] = Field(
        default_factory=Plain, title="Choice"
    )


@pytest.mark.parametrize(
    ("model", "words"),
    [
        (RecordValidatorDefault, "groups.group: its default"),
        (VariantValidatorDefault, "choice.n: its default"),
    ],
)
def test_defaults_refused_by_a_field_validator_are_refused(model, words):
    """The model's own field validators run on its defaults too, for a
    record in an initially empty collection and an unselected variant."""
    with pytest.raises(ManifestError, match=words):
        check(variant(config_model=model, config_version=1, upgrades={}))


def test_a_record_added_without_a_field_validates_its_default():
    """validate_default: a filled-in default goes through the field's
    validators at runtime too, so a record without the field is refused
    rather than stored with a value the next read refuses."""
    with pytest.raises(ValidationError):
        NoSpaces.model_validate({})


class RecordA(Record):
    """A record variant."""

    type: Literal["a"] = "a"


class RecordB(Record):
    """Another record variant."""

    type: Literal["b"] = "b"


RecordUnion = Annotated[RecordA | RecordB, Field(discriminator="type")]


class TopLevelRecordUnion(ConfigModel):
    """A top-level list of record variants: not a collection."""

    rules: list[RecordUnion] = Field(default_factory=list, title="Rules")


class NestedRecordUnion(ConfigModel):
    """A nested union field whose variants are records."""

    rule: RecordUnion = Field(default_factory=RecordA, title="Rule")


@pytest.mark.parametrize("model", [TopLevelRecordUnion, NestedRecordUnion])
def test_a_union_of_records_is_refused(model):
    """Only a top-level list of one Record model is a collection; records
    reached through a union would get ids nobody tracks."""
    with pytest.raises(ManifestError, match="a union variant can't be a Record"):
        check(variant(config_model=model, config_version=1, upgrades={}))


def test_an_unsupported_field_is_refused_at_registration():
    """The schema reader's refusal becomes the manifest's."""

    class Odd(ConfigModel):
        """A field the renderer cannot show."""

        mapping: dict[str, str] = {}

    with pytest.raises(ManifestError, match="'fake-module'.*mapping"):
        check(variant(config_model=Odd, config_version=1, upgrades={}))


def test_registration_never_imports_a_jobs_code():
    """A job's function is a name: only its form is checked here, as the
    portal must never load a module's client libraries (PS-R-002)."""
    check(variant(jobs=(job(run="no.such.module.at_all"),)))


def module(name, **declared) -> Manifest:
    """A made-up module with one job."""
    return variant(name=name, jobs=(job(),), **declared)


def test_datasets_have_one_installed_producer_and_no_loop():
    """Modules that fit together pass, in any order."""
    people = module("people", produces=("ps.core",))
    lists = module("lists", consumes=("ps.core",), produces=("lists.all",))
    report = module("report", consumes=("ps.core", "lists.all"))
    check_datasets([report, lists, people])


@pytest.mark.parametrize(
    ("modules", "words"),
    [
        ([module("aa", consumes=("x",))], "'aa': no installed module produces .* 'x'"),
        (
            [module("aa", produces=("x",)), module("bb", produces=("x",))],
            "'aa' and 'bb' both produce the dataset 'x'",
        ),
        ([module("aa", produces=("x",), consumes=("x",))], "aa -> aa"),
        (
            [
                module("aa", produces=("x",), consumes=("y",)),
                module("bb", produces=("y",), consumes=("x",)),
            ],
            "(aa -> bb -> aa|bb -> aa -> bb)",
        ),
    ],
)
def test_datasets_that_cant_be_made_are_refused(modules, words):
    """Nobody to make one, two who would, or modules waiting for each
    other, themselves included: each names the modules."""
    with pytest.raises(ManifestError, match=words):
        check_datasets(modules)


def test_only_manifests_are_accepted():
    """Something that is not a Manifest is refused outright."""
    with pytest.raises(ManifestError, match="not a Manifest"):
        check(object())


def test_the_modules_that_sync_has(settings):
    """Each module's own issue adds its line to the base settings."""
    assert [one.name for one in registry.all()] == ["calendar-reservations"]
    with pytest.raises(registry.UnknownModule):
        registry.get("fake-module")


def test_installed_modules_are_found_by_name(fake_module):
    """``SYNC_MODULES`` names the manifests; get and all find them."""
    assert registry.all() == [MANIFEST]
    assert registry.get("fake-module") is MANIFEST
    assert registry.tree("fake-module").child("display_name").title == "Display name"


def test_changing_the_setting_reloads(settings, fake_module):
    """A test that changes ``SYNC_MODULES`` sees the new list at once."""
    settings.SYNC_MODULES = []
    assert registry.all() == []


@pytest.mark.parametrize(
    ("paths", "words"),
    [
        (["sync.fake_module.NOPE"], "cannot be imported"),
        ([MANIFEST_PATH, MANIFEST_PATH], "listed twice"),
    ],
)
def test_the_system_check_reports_a_bad_list(settings, paths, words):
    """``sync_modules.E001`` stops the portal with the reason."""
    settings.SYNC_MODULES = paths
    errors = checks.manifests()
    assert [error.id for error in errors] == ["sync_modules.E001"]
    assert words in errors[0].msg


def test_the_system_check_passes_good_modules(fake_module):
    """No error for the fake module."""
    assert checks.manifests() == []
