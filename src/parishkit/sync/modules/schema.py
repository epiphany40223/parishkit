"""A module's config model, read as a tree of fields (modules spec, Config schema).

A module declares its configuration as a Pydantic model; the core renders
every page from it (modules write no UI code), shows validation errors next
to the fields in plain language, and lists what changed between revisions.
This module is the one place that reads a model:

* ``read(model)`` turns it into ``Node`` objects of a small set of kinds
  (``KINDS``), refusing an annotation the renderer cannot show, so a gap is
  found when the module registers, not when a page is drawn;
* ``plain_errors(error, tree)`` turns a ``ValidationError`` into messages
  keyed by field path, in Sync's words, never Pydantic's or the input's;
* ``diff(old, new, tree)`` lists the changed fields by titled path;
* ``shape_problem(document, tree)`` says why a document's shape is broken
  (a group that isn't an object, a collection that isn't a list of
  records with unique ids, a union whose type isn't a single value), the
  damage no save of the generated form can repair (storage refuses every
  write but a whole-document Revert or Reset to config that passes).

Every reader here takes a document as stored, which may fail today's
checks or have a broken shape: a part not in the shape its field reads is
summarized as "can't be shown (stored as …)" (``fits``), never a failure.

Models derive from ``ConfigModel`` (unknown keys are refused, so a typo in a
form or an upgrade never vanishes silently). The records of a collection
(a top-level list of models, such as rules) derive from ``Record``, whose
``id`` the framework assigns and keeps for the record's whole life.
"""

import copy
import enum
import itertools
import json
import re
import types
import typing
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from pydantic.fields import FieldInfo

from . import references

# What a field can be. A "reference" holds one durable ID
# (``references``); a field that holds several is a list of them.
KINDS = (
    "text",
    "integer",
    "decimal",
    "bool",
    "choice",
    "list",
    "group",
    "collection",
    "union",
    "reference",
)
SCALARS = ("text", "integer", "decimal", "bool", "choice", "reference")
# The separator of a titled path ("Rules › Lectors › Sources › Source 1").
SEPARATOR = " › "


class ConfigModel(BaseModel):
    """The base of every model in a module's configuration.

    Unknown keys are refused rather than dropped, so a misspelled field in
    an upgrade function or a form is an error, not lost data. Defaults are
    validated when Pydantic fills them in (``validate_default``), with the
    field's constraints and the model's own field validators, so a record
    added without a field never stores a value the next read refuses.
    Numbers are finite (``allow_inf_nan=False``): NaN and the infinities
    have no JSON form, so a document holding one could not be stored.
    """

    model_config = ConfigDict(
        extra="forbid", validate_default=True, allow_inf_nan=False
    )


def new_id() -> str:
    """A new record id: random, never derived from what the record holds."""
    return uuid.uuid4().hex


class Record(ConfigModel):
    """One record of a collection (for example one Google Groups rule).

    ``id`` is assigned by the framework when the record is added and never
    changes: saves, reverts and config upgrades carry it through, and a
    duplicate gets a new one. It is never shown or edited. A record model
    may add ``enabled: bool``, which the collection table's Turn on and
    Turn off act on, and a ``label`` (field or property) naming the record
    in History and diffs.
    """

    id: str = Field(default_factory=new_id, json_schema_extra={"hidden": True})


class SchemaError(ValueError):
    """A config model uses something the generated pages cannot show."""


@dataclass
class Node:
    """One field of a config model.

    ``path`` is the field's place in the document (names only; list
    positions are added when a document is walked). ``choices`` holds a
    choice's allowed values; ``item`` a list's or collection's item node;
    ``children`` a group's fields; ``variants`` a union's groups, keyed by
    their ``type`` value. ``nullable`` means the field may be left empty.
    ``unique`` (``json_schema_extra={"unique": True}``) marks a record field
    whose value identifies the record to people, such as a group address:
    Duplicate gives it its default (empty when it has none) rather than
    copying it. ``default`` is in the document's JSON form, as a stored
    value is (a nested model as a dict, an Enum member as its value), so a
    form shows a default exactly as it shows a saved value.
    ``number_type`` tells a "decimal" field's float from its Decimal, and
    ``reference`` is the kind of entity a reference names
    (``references.KINDS``).
    """

    name: str
    path: tuple[str, ...]
    kind: str
    title: str
    help: str = ""
    widget: str = ""
    unique: bool = False
    required: bool = False
    nullable: bool = False
    default: Any = None
    choices: tuple = ()
    number_type: str = ""
    reference: str = ""
    item: "Node | None" = None
    children: tuple["Node", ...] = ()
    variants: dict[str, "Node"] = field(default_factory=dict)
    model: type[BaseModel] | None = None

    def child(self, name: str) -> "Node | None":
        """The group child called ``name``, if there is one."""
        return next((node for node in self.children if node.name == name), None)


def reference_kind(metadata, annotation, path: tuple) -> str:
    """The kind of entity a field refers to (its ``references.Reference``
    mark), or "". The mark is for one ID of its kind's own type, so one on
    a list, say, is refused: its items are marked instead."""
    kind = next(
        (mark.kind for mark in metadata if isinstance(mark, references.Reference)), ""
    )
    if kind and annotation is not references.KINDS[kind].id_type:
        raise SchemaError(
            f"{where(path)}: a {kind} reference is one "
            f"{references.KINDS[kind].id_type.__name__}; for several, mark a "
            "list's items"
        )
    return kind


def humanize(name: str) -> str:
    """A field name as a title: ``group_address`` becomes "Group address"."""
    words = name.replace("_", " ").strip()
    return words[:1].upper() + words[1:]


def model_title(model: type[BaseModel]) -> str:
    """A model's own title: its ``title`` config, else its class name in words."""
    title = model.model_config.get("title")
    if title:
        return title
    return humanize(re.sub(r"(?<!^)(?=[A-Z])", " ", model.__name__).lower())


def read(model: type[BaseModel]) -> Node:
    """Read a config model into its tree; raise ``SchemaError`` on a gap.

    The root is a group. Collections may only be top-level fields, because
    a record is saved, reverted and found by its id within one list.
    """
    return group(model, "", (), top=True)


def group(model, name: str, path: tuple, *, top=False, title=None) -> Node:
    """Read one model (the root, a nested group, a record or a union
    variant)."""
    check_model(model, path)
    children = tuple(
        node(model, field_name, info, path + (field_name,), top=top)
        for field_name, info in model.model_fields.items()
        if not hidden(info)
    )
    # After the children, so a nested model's own bad default is named at
    # its own field.
    check_defaults(model, path)
    return Node(
        name=name,
        path=path,
        kind="group",
        title=title or model_title(model),
        children=children,
        model=model,
    )


def check_model(model, path: tuple) -> None:
    """Refuse a model that would drop unknown keys, or accept a number
    the document can't hold (NaN, infinity: ConfigModel refuses both)."""
    if not (isinstance(model, type) and issubclass(model, BaseModel)):
        raise SchemaError(f"{where(path)}: not a Pydantic model")
    if model.model_config.get("extra") != "forbid":
        raise SchemaError(
            f"{where(path)}: {model.__name__} must derive from ConfigModel "
            "(unknown keys must be refused)"
        )
    if model.model_config.get("allow_inf_nan", True) is not False:
        raise SchemaError(
            f"{where(path)}: {model.__name__} must refuse NaN and infinite "
            "numbers (allow_inf_nan can't be turned on)"
        )


def hidden(info: FieldInfo) -> bool:
    """Whether a field is the framework's own (a record's ``id``)."""
    extra = info.json_schema_extra
    return isinstance(extra, dict) and bool(extra.get("hidden"))


def where(path: tuple) -> str:
    """A field path for an error message."""
    return ".".join(path) or "the config model"


def extra_of(info: FieldInfo) -> dict:
    """A field's ``json_schema_extra`` as a dict (widget hints, item titles)."""
    extra = info.json_schema_extra
    return extra if isinstance(extra, dict) else {}


def node(model, name: str, info: FieldInfo, path: tuple, *, top: bool) -> Node:
    """Read one field of ``model``."""
    extra = extra_of(info)
    annotation, nullable = unwrap_optional(info.annotation, path)
    # The shape first: a nested model's own defaults are checked there
    # (``check_defaults``), before this field's default is built from it.
    discriminator = info.discriminator
    built = shape(
        annotation, path, discriminator, top=top, extra=extra, marks=info.metadata
    )
    check_finite(info.metadata, path)
    try:
        default = (
            None if info.is_required() else info.get_default(call_default_factory=True)
        )
    except ValidationError:
        raise SchemaError(f"{where(path)}: its default is not a valid value") from None
    # The JSON form, as storage saves it (model_dump(mode="json")): a raw
    # model instance or Enum member would match no stored-value shape.
    default = TypeAdapter(info.annotation).dump_python(default, mode="json")
    if built["kind"] == "collection" and default:
        # Records are added (with framework ids), never defaulted: a
        # default record would appear in every document that lacks the
        # key, as a record nobody added.
        raise SchemaError(
            f"{where(path)}: a collection's default must be empty; records "
            "are added, never defaulted"
        )
    base = dict(
        name=name,
        path=path,
        title=info.title or humanize(name),
        help=info.description or "",
        widget=str(extra.get("widget", "")),
        unique=bool(extra.get("unique")),
        required=info.is_required(),
        nullable=nullable,
        default=default,
    )
    if built["kind"] == "collection" and nullable:
        raise SchemaError(
            f"{where(path)}: a collection can't be None; default it to an empty list"
        )
    built.update(base)
    return Node(**built)


def check_defaults(model: type[BaseModel], path: tuple) -> None:
    """Refuse a default the model's own rules refuse.

    A record added later, or a union variant chosen later, is filled in
    from its defaults, so every model the schema reaches (records and
    variants included, even with no record or variant in the module's
    defaults) is checked when the module registers. The model validates
    an empty input: with ``validate_default`` each default goes through
    the field's constraints and the model's own field validators. Errors
    for required fields (missing here) are not the defaults' fault and are
    ignored. The message names the field, never the value.

    So every defaulted field must keep default validation on: a field's
    ``validate_default=False``, or a model that turns it off in its
    ``model_config``, would let an unchecked default be stored.
    """
    defaulted = {
        name for name, info in model.model_fields.items() if not info.is_required()
    }
    model_wide = model.model_config.get("validate_default", False)
    for name in sorted(defaulted):
        own = model.model_fields[name].validate_default
        if not (model_wide if own is None else own):
            raise SchemaError(
                f"{where(path + (name,))}: its default must be validated "
                "(validate_default can't be turned off)"
            )
    try:
        model.model_validate({})
    except ValidationError as error:
        for item in error.errors():
            if item["loc"] and item["loc"][0] in defaulted:
                raise SchemaError(
                    f"{where(path + (item['loc'][0],))}: its default is not a "
                    "valid value"
                ) from None


def unwrap_optional(annotation, path: tuple):
    """Split ``X | None`` into ``X`` and nullable; refuse other plain unions
    that are not discriminated unions of models."""
    if is_union(annotation):
        args = typing.get_args(annotation)
        others = [arg for arg in args if arg is not type(None)]
        if len(others) < len(args) and len(others) == 1:
            return others[0], True
    return annotation, False


def is_union(annotation) -> bool:
    """Whether an annotation is ``A | B`` or ``Union[A, B]``."""
    return typing.get_origin(annotation) in (typing.Union, types.UnionType)


def check_finite(metadata, path: tuple) -> None:
    """Refuse a constraint that turns ConfigModel's finite-numbers rule off
    (``allow_inf_nan=True``), on a field or inside an ``Annotated`` type
    such as a list's items: NaN and infinity have no JSON form."""
    for meta in metadata:
        inner = meta.metadata if isinstance(meta, FieldInfo) else [meta]
        if any(getattr(item, "allow_inf_nan", None) for item in inner):
            raise SchemaError(
                f"{where(path)}: a number must be finite (allow_inf_nan can't "
                "be turned on)"
            )


def strip_annotated(annotation):
    """Return the bare type and the discriminator ``Annotated`` metadata names."""
    discriminator = None
    if typing.get_origin(annotation) is typing.Annotated:
        args = typing.get_args(annotation)
        annotation = args[0]
        for meta in args[1:]:
            if isinstance(meta, FieldInfo) and meta.discriminator:
                discriminator = meta.discriminator
    return annotation, discriminator


def shape(
    annotation, path, discriminator=None, *, top=False, extra=None, marks=()
) -> dict:
    """The kind-specific parts of a node for ``annotation``.

    Scalars, references, lists (of scalars, references, groups or union
    variants), nested groups, top-level collections of ``Record`` models and
    discriminated unions are supported; anything else raises ``SchemaError``
    naming the field. ``marks`` is a field's own metadata: Pydantic moves
    what its ``Annotated`` type holds there.
    """
    extra = extra or {}
    if typing.get_origin(annotation) is typing.Annotated:
        inside = typing.get_args(annotation)[1:]
        check_finite(inside, path)
        marks = (*marks, *inside)
    annotation, inner = strip_annotated(annotation)
    discriminator = discriminator or inner
    reference = reference_kind(marks, annotation, path)
    if reference:
        return {"kind": "reference", "reference": reference}
    if annotation is bool:
        return {"kind": "bool"}
    if annotation is int:
        return {"kind": "integer"}
    if annotation in (float, Decimal):
        # One kind of field for both, but stored apart: a float as a JSON
        # number, a Decimal as its text (model_dump(mode="json")).
        return {
            "kind": "decimal",
            "number_type": "float" if annotation is float else "decimal",
        }
    if annotation is str:
        return {"kind": "text"}
    if typing.get_origin(annotation) is Literal:
        return {"kind": "choice", "choices": typing.get_args(annotation)}
    if isinstance(annotation, type) and issubclass(annotation, enum.Enum):
        return {"kind": "choice", "choices": tuple(item.value for item in annotation)}
    if is_union(annotation):
        return union(annotation, path, discriminator)
    if typing.get_origin(annotation) is list:
        (item,) = typing.get_args(annotation) or (None,)
        return listing(item, path, top=top, extra=extra)
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if issubclass(annotation, Record):
            raise SchemaError(f"{where(path)}: a Record belongs in a top-level list")
        sub = group(annotation, path[-1], path)
        return {"kind": "group", "children": sub.children, "model": annotation}
    raise SchemaError(f"{where(path)}: unsupported type {annotation!r}")


def listing(item, path, *, top: bool, extra: dict) -> dict:
    """A list field: a collection when it is a top-level list of records,
    otherwise a list of scalars, groups or union variants."""
    if item is None:
        raise SchemaError(f"{where(path)}: a list must say what it holds")
    bare, _ = strip_annotated(item)
    title = extra.get("item_title")
    if isinstance(bare, type) and issubclass(bare, BaseModel):
        if top:
            if not issubclass(bare, Record):
                raise SchemaError(
                    f"{where(path)}: a collection's records must derive from "
                    "Record, which gives each one its id"
                )
            sub = group(bare, path[-1], path, title=title)
            return {"kind": "collection", "item": sub, "model": bare}
        if issubclass(bare, Record):
            raise SchemaError(
                f"{where(path)}: collections of records must be top-level fields"
            )
    item_node = Node(
        name=path[-1], path=path, title=title or "", kind="", required=True
    )
    parts = shape(item, path)
    if parts["kind"] in ("list", "collection"):
        raise SchemaError(f"{where(path)}: lists of lists are not supported")
    for key, value in parts.items():
        setattr(item_node, key, value)
    if not item_node.title:
        item_node.title = model_title(item_node.model) if item_node.model else "Item"
    return {"kind": "list", "item": item_node}


def union(annotation, path, discriminator) -> dict:
    """A discriminated union: models told apart by their ``type`` field."""
    args = typing.get_args(annotation)
    if discriminator != "type" or not all(
        isinstance(arg, type) and issubclass(arg, BaseModel) for arg in args
    ):
        raise SchemaError(
            f'{where(path)}: a union must be of models with Field(discriminator="type")'
        )
    variants = {}
    for model in args:
        if issubclass(model, Record):
            # Only a top-level list of one Record model is a collection,
            # whose records' ids are tracked, saved, reverted and kept.
            raise SchemaError(
                f"{where(path)}: a union variant can't be a Record; records "
                "belong in a top-level list of one Record model"
            )
        info = model.model_fields.get("type")
        values = typing.get_args(info.annotation) if info else ()
        if (
            not info
            or typing.get_origin(info.annotation) is not Literal
            or len(values) != 1
        ):
            raise SchemaError(
                f"{where(path)}: {model.__name__} needs a type field "
                "that is a Literal of one value"
            )
        if str(values[0]) in map(str, variants):
            # The Type select sends a type as text.
            raise SchemaError(
                f"{where(path)}: two variants have the type {values[0]!r}"
            )
        variants[values[0]] = group(model, path[-1], path)
        # The type field is the picker, not a field of the variant's own.
        variants[values[0]].children = tuple(
            child for child in variants[values[0]].children if child.name != "type"
        )
    return {"kind": "union", "variants": variants}


def collections(tree: Node) -> dict[str, Node]:
    """The root's collection fields, by name."""
    return {child.name: child for child in tree.children if child.kind == "collection"}


# ---- References ----------------------------------------------------------------


def reference_kinds(node: Node) -> frozenset[str]:
    """The kinds of reference that ``node`` can hold, however deep."""
    inside = [*node.children, *node.variants.values()]
    if node.item is not None:
        inside.append(node.item)
    own = {node.reference} if node.kind == "reference" else set()
    return frozenset(own.union(*map(reference_kinds, inside)))


def references_in(value, node: Node) -> Iterator[references.Use]:
    """Every reference a stored value holds, in groups, lists and a union's
    chosen variant too. A part not in its field's shape holds none, but a
    bad item of a collection doesn't hide the other records'."""
    if value is None:
        return
    if node.kind == "collection" and isinstance(value, list):
        for item in value:
            yield from references_in(item, node.item)
        return
    if not fits(value, node):
        return
    if node.kind == "reference":
        if type(value) is references.KINDS[node.reference].id_type:
            yield references.Use(node.reference, value)
    elif node.kind == "list":
        for item in value:
            yield from references_in(item, node.item)
    elif node.kind in ("group", "union"):
        held = variant_of(node, value) if node.kind == "union" else node
        for child in held.children if held else ():
            yield from references_in(value.get(child.name), child)


# ---- Unique fields -------------------------------------------------------------


def unique_key(value, node: Node) -> str:
    """What a ``unique`` field's value is compared by: text without case,
    leading or trailing spaces, or runs of spaces inside ("Choir  Loft "
    and "choir loft" are the same group); a reference as its kind says
    (``references.Kind.key``: Google Drive's IDs exactly, an address
    without case); any other value exactly, kinds included (its JSON)."""
    if node.kind == "reference":
        value = references.KINDS[node.reference].key(value)
    elif isinstance(value, str):
        return "text:" + " ".join(value.split()).casefold()
    return "json:" + json.dumps(value, sort_keys=True)


def duplicates(document, tree: Node) -> tuple[dict[str, str], dict[str, str]]:
    """The records whose ``unique`` field (``Node.unique``) holds a value
    another record of the same collection holds too, as ``Invalid``'s
    errors and types: each such record's field path ("rules.3.group") with
    plain words naming the other record's value, and the problem's stable
    kind, "unique:<compared value>" (``unique_key``). A record is named by
    its own path, and the value is part of its kind, so config that holds
    duplicates already stays editable (storage's ``toward_valid``: no write
    may add a problem), while no write can add a record to a duplicate,
    or move one onto another value already used. Empty values (nothing,
    or only spaces) are no use of a value. The document may fail today's
    checks: anything not shaped as records is skipped."""
    errors: dict[str, str] = {}
    kinds: dict[str, str] = {}
    for name, node in collections(tree).items():
        items = fields_of(document).get(name)
        if not isinstance(items, list):
            continue
        for child in node.item.children:
            if not child.unique:
                continue
            uses: dict[str, list[int]] = {}
            for index, item in enumerate(items):
                value = item.get(child.name) if isinstance(item, dict) else None
                if value is None or (isinstance(value, str) and not value.strip()):
                    continue
                uses.setdefault(unique_key(value, child), []).append(index)
            for key, indexes in uses.items():
                if len(indexes) < 2:
                    continue
                for index in indexes:
                    other = next(each for each in indexes if each != index)
                    path = f"{name}.{index}.{child.name}"
                    errors[path] = taken(items[other][child.name], node, child)
                    kinds[path] = f"unique:{key}"
    return errors, kinds


def taken(value, node: Node, child: Node) -> str:
    """The plain words for a value another record already uses: "Another
    rule already uses the group address 'choir'." (the other record's
    text as stored, its spaces folded), or without the value when it
    isn't text, or is a reference's ID, which says nothing to a person."""
    other = f"Another {node.item.title.lower()} already uses"
    if isinstance(value, str) and child.kind != "reference":
        return f"{other} the {child.title.lower()} '{' '.join(value.split())}'."
    return f"{other} the same {child.title.lower()}."


# ---- Record identity ---------------------------------------------------------

DUPLICATE_ID = "Two records have the same id."
CHANGED_IDS = "The records here are not the same ones as before."
# The kind of each record identity problem, like a Pydantic error type.
RECORD_PROBLEM_TYPES = {DUPLICATE_ID: "duplicate_id", CHANGED_IDS: "changed_ids"}


def record_ids(document: dict, tree: Node) -> dict[str, list]:
    """The record ids in a document, by the current schema's collections.

    A top-level field that is not a collection (such as a list of union
    variants that carry their own ``id``) never counts.
    """
    return ids_in(document, collections(tree))


def ids_in(document: dict, keys: Iterable[str]) -> dict[str, list]:
    """The record ids under each of ``keys`` (collection names), by key.
    A missing key has none; an item that is not a record, or whose id is
    not text, gives ``None`` (no record identity at all)."""
    fields = fields_of(document)
    return {
        key: [id_of(item) for item in value]
        for key in keys
        if isinstance(value := fields.get(key, []), list)
    }


def fields_of(document) -> dict:
    """A stored document's fields: the document itself, or none when it
    isn't an object at all (damaged config, ``shape_problem``), so every
    reader of a stored document can read any JSON value without failing."""
    return document if isinstance(document, dict) else {}


def id_of(item) -> str | None:
    """A collection item's id: its text ``id``, else ``None``."""
    found = item.get("id") if isinstance(item, dict) else None
    return found if isinstance(found, str) else None


def record_problem(before: dict, after: dict) -> tuple[str, str] | None:
    """Why ``after`` does not hold exactly the records of ``before``, or None.

    Both are ``record_ids`` results. Ids are unique across the whole
    document (touched records, History and Undo name a record by id
    alone), and each collection must keep exactly its records: none
    dropped, added, repeated or moved. Returns the collection and a plain
    message. Items without an id (``None``) are not records, so never
    the same id as each other; they still count as items here.
    """
    seen = set()
    for key, ids in after.items():
        for record_id in ids:
            if record_id is None:
                continue  # not a record: it shares no id with anything
            if record_id in seen:
                return key, DUPLICATE_ID
            seen.add(record_id)
    for key in sorted(before.keys() | after.keys()):
        if Counter(before.get(key, [])) != Counter(after.get(key, [])):
            return key, CHANGED_IDS
    return None


# ---- Plain-language errors (UI-R-015) -------------------------------------

REQUIRED = "This field is required."
FALLBACK = "Enter a valid value."


def plain_errors(error: ValidationError, tree: Node) -> dict[str, str]:
    """Map each error to its field's dotted path and a plain message.

    The path uses field names and list positions (``rules.2.sources.0.name``),
    without the union tags Pydantic adds, so a form can mark the field. An
    error about the whole document has the path ``""``. The first message
    for a field wins. Messages never repeat what was typed.
    """
    found: dict[str, str] = {}
    for item in error.errors(include_input=False, include_url=False):
        found.setdefault(locate(item["loc"], tree), message(item))
    return found


def error_types(error: ValidationError, tree: Node) -> dict[str, str]:
    """Each field path's Pydantic error type (such as ``int_parsing`` or
    ``less_than_equal``), keyed like ``plain_errors`` (the first wins): a
    problem's stable identity, which never depends on message wording."""
    found: dict[str, str] = {}
    for item in error.errors(include_input=False, include_url=False):
        found.setdefault(locate(item["loc"], tree), item["type"])
    return found


def locate(loc: tuple, tree: Node) -> str:
    """The dotted path of an error location, with union tags removed."""
    parts: list[str] = []
    current: Node | None = tree
    rest = list(loc)
    while rest:
        step = rest.pop(0)
        parts.append(str(step))
        if current is None:
            continue
        if current.kind in ("group", "collection") and isinstance(step, str):
            target = current if current.kind == "group" else current.item
            current = target.child(step) if target else None
        elif current.kind in ("list", "collection") and isinstance(step, int):
            current = current.item
        else:
            current = None
        if current is not None and current.kind == "union" and rest:
            variant = current.variants.get(rest[0])
            if variant is not None:
                rest.pop(0)  # the tag Pydantic inserts for the variant
                current = variant
    return ".".join(parts)


def titled(path: str, tree: Node, document=None) -> str:
    """A dotted error path as people read it: "rules.1.group" becomes
    "Rules › Rule 2 › Group address" (list positions count from 1).

    Given the ``document`` the path is in, a collection's record is named
    as the table and History name it ("Rules › lectors@example.org ›
    Group address", ``label``), never by its position, which the table
    (sorted, filtered and paged) never shows, and a union in a list by its
    variant too ("Source 1 (Ministry)"). Only the schema's own titles
    are used otherwise. A name the schema does not know (an unexpected key,
    which could be anything a document held) is never repeated: it reads
    "an unexpected field", and the path ends there.
    """
    words: list[str] = []
    current: Node | None = tree
    value = document
    for step in path.split(".") if path else []:
        if step.isdigit() and current is not None and current.item is not None:
            index = int(step)
            item = (
                value[index] if isinstance(value, list) and index < len(value) else None
            )
            if current.kind == "collection" and isinstance(item, dict):
                words.append(label(item, current))
            else:
                words.append(item_title(item, current, index))
            value, current = item, current.item
            continue
        if current is not None and current.kind == "union":
            # The stored variant's own field: another may share its name.
            current = variant_of(current, value) or current
        child = known_child(current, step)
        if child is None:
            words.append(UNEXPECTED)
            break
        words.append(child.title)
        value = value.get(step) if isinstance(value, dict) else None
        current = child
    return SEPARATOR.join(words) or "the settings"


UNEXPECTED = "an unexpected field"


def known_child(node: Node | None, name: str) -> Node | None:
    """The schema's field ``name`` under ``node`` (a group, a collection's
    record, or any variant of a union), or ``None``."""
    if node is None:
        return None
    if node.kind == "collection":
        node = node.item
    groups = list(node.variants.values()) if node.kind == "union" else [node]
    for group_node in groups:
        if group_node.kind == "group" and group_node.child(name) is not None:
            return group_node.child(name)
    return None


def message(item: dict) -> str:
    """Sync's words for one Pydantic error."""
    kind = item["type"]
    ctx = item.get("ctx") or {}
    if kind == "missing":
        return REQUIRED
    if kind in ("int_parsing", "int_type", "int_from_float"):
        return "Enter a whole number."
    if kind in ("float_parsing", "float_type", "decimal_parsing", "decimal_type"):
        return "Enter a number."
    if kind == "finite_number":
        return "Enter a finite number."
    if kind in ("bool_parsing", "bool_type"):
        return "Choose On or Off."
    if kind in ("literal_error", "enum"):
        expected = str(ctx.get("expected", "")).replace("'", "").replace(" or ", ", ")
        return f"Choose one of: {expected}." if expected else FALLBACK
    if kind == "extra_forbidden":
        return "This isn't one of these settings."
    if kind in ("union_tag_invalid", "union_tag_not_found"):
        return "Choose a type."
    if kind == "string_too_short":
        least = ctx.get("min_length", 1)
        return REQUIRED if least == 1 else f"Enter at least {least} characters."
    if kind == "string_too_long":
        return f"Enter at most {ctx.get('max_length')} characters."
    if kind == "too_short":
        return f"Add at least {ctx.get('min_length')}."
    if kind == "too_long":
        return f"Add at most {ctx.get('max_length')}."
    bounds = {
        "greater_than_equal": ("ge", "Enter {} or more."),
        "less_than_equal": ("le", "Enter {} or less."),
        "greater_than": ("gt", "Enter more than {}."),
        "less_than": ("lt", "Enter less than {}."),
    }
    if kind in bounds:
        key, words = bounds[kind]
        return words.format(ctx.get(key))
    if kind == "value_error" and ctx.get("error"):
        # A module's own validator: its message is written for people.
        return str(ctx["error"])
    return FALLBACK


# ---- Shapes ---------------------------------------------------------------

# What a union's type may be: a single value (a Literal's), never a list
# or an object, which could not even be looked up.
DISCRIMINATORS = (str, int, float, bool)


def stored_kind(value) -> str:
    """What kind of value is stored, in words, never the value itself."""
    if value is None:
        return "nothing"
    if isinstance(value, bool):
        return "On or Off"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "text"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, dict):
        return "a group of fields"
    return "something else"


def unreadable(value) -> str:
    """How a value in the wrong shape is shown."""
    return f"can't be shown (stored as {stored_kind(value)})"


def variant_of(node: Node, value) -> Node | None:
    """The union variant a stored value names by its type, or ``None``
    (not an object, no such type, or a type that isn't a single value)."""
    kind = value.get("type") if isinstance(value, dict) else None
    return node.variants.get(kind) if isinstance(kind, DISCRIMINATORS) else None


def segment(kind) -> str:
    """A variant's part of its fields' keys: its type, with every character
    but a letter or digit written as "_<hex>_", so neither a "." nor a "-"
    in it can be taken for the end of a part (forms' ``Field.id``)."""
    return re.sub(r"[^A-Za-z0-9]", lambda found: f"_{ord(found[0]):x}_", str(kind))


def fits(value, node: Node) -> bool:
    """Whether ``value`` has the shape ``node`` reads, one level down,
    which every reader here relies on: a group or union an object (a
    union's type a single value), a collection a list of objects with a
    text id, any other list a list (of objects, for groups and unions).
    Nothing (``None``) fits all but a collection; a scalar field fits
    anything, shown as text."""
    if value is None:
        return node.kind != "collection"
    if node.kind == "group":
        return isinstance(value, dict)
    if node.kind == "union":
        kind = value.get("type") if isinstance(value, dict) else []
        return kind is None or isinstance(kind, DISCRIMINATORS)
    if node.kind == "collection":
        return isinstance(value, list) and all(id_of(item) for item in value)
    if node.kind == "list":
        if not isinstance(value, list):
            return False
        if node.item.kind in ("group", "union"):
            return all(item is not None and fits(item, node.item) for item in value)
    return True


def shown(value, node: Node) -> str:
    """A value as a change shows it: as text when it fits its field,
    "Set" for a group, union or list of them, else "can't be shown"."""
    if not fits(value, node):
        return unreadable(value)
    if value is None:
        return ""
    if node.kind in ("group", "union", "collection") or (
        node.kind == "list" and node.item.kind in ("group", "union")
    ):
        return "Set"
    return display(value, node)


def shape_problem(document, tree: Node) -> str | None:
    """Why a document's shape is broken, in plain words, or ``None``.

    The shape is what each field holds, not its value: a group (or a
    required union or list) is an object (a list), never nothing; a
    collection is a list of records, each an object with a text id unique
    in the whole document; a union's type is a single value; nested
    groups, union variants and records are checked the same way. A wrong
    value in the right shape (text in a number field, an unknown choice)
    is not a broken shape: the form can still change it. The words name
    the field by its titles and a record by its position, never a stored
    value or id.
    """
    if not isinstance(document, dict):
        return "the settings aren't stored as a group of fields"
    return group_problem(document, tree, (), set())


def group_problem(value: dict, node: Node, path: tuple, ids: set) -> str | None:
    """The first broken shape among a group's fields (absent ones are
    fine: their defaults fill in)."""
    for child in node.children:
        if child.name in value:
            where = path + (child.title,)
            problem = field_problem(value[child.name], child, where, ids)
            if problem:
                return problem
    return None


def field_problem(value, node: Node, path: tuple, ids: set) -> str | None:
    """The first broken shape in one field's value (``shape_problem``)."""
    where = SEPARATOR.join(path)
    expected = "a list" if node.kind in ("list", "collection") else "a group of fields"
    if node.kind in SCALARS:
        return None
    if value is None:
        if node.kind == "collection" or not node.nullable:
            return f"{where} is stored as nothing, not {expected}"
        return None
    if node.kind == "union":
        if not isinstance(value, dict):
            return f"{where} is stored as {stored_kind(value)}, not {expected}"
        if not fits(value, node):
            return f"{where} has a type that isn't a single value"
        variant = variant_of(node, value)
        return group_problem(value, variant, path, ids) if variant else None
    if node.kind == "group":
        if not isinstance(value, dict):
            return f"{where} is stored as {stored_kind(value)}, not {expected}"
        return group_problem(value, node, path, ids)
    if not isinstance(value, list):
        return f"{where} is stored as {stored_kind(value)}, not {expected}"
    for index, item in enumerate(value):
        place = path + (f"{node.item.title or 'Item'} {index + 1}",)
        if node.kind == "collection":
            problem = record_shape(item, node, place, ids)
        elif node.item.kind in ("group", "union"):
            if item is None:
                problem = f"{SEPARATOR.join(place)} is stored as nothing"
            else:
                problem = field_problem(item, node.item, place, ids)
        else:
            problem = None
        if problem:
            return problem
    return None


def record_shape(item, node: Node, place: tuple, ids: set) -> str | None:
    """A collection item's broken shape: not an object, no text id, an id
    another record has, or a broken shape inside it."""
    where = SEPARATOR.join(place)
    if not isinstance(item, dict):
        return f"{where} is stored as {stored_kind(item)}, not a record"
    record_id = id_of(item)
    if not record_id:
        return f"{where} has no id"
    if record_id in ids:
        return f"{where} has the same id as another record"
    ids.add(record_id)
    return group_problem(item, node.item, place, ids)


# ---- Diffs ----------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    """One difference between two documents.

    ``path`` is the titled path ("Rules", "Lectors", "Sources", "Source 1
    (Ministry)", "Name"); ``action`` is ``changed``, ``added``,
    ``removed`` or ``dropped`` (a field that went with its variant when the
    type changed, or a key the schema doesn't know); ``old`` and ``new``
    are display text (``None`` for a side the item or field isn't on).
    ``record`` is the id of the collection record the change is in, if any.
    """

    path: tuple[str, ...]
    action: str
    old: str | None
    new: str | None
    record: str | None = None

    @property
    def where(self) -> str:
        """The path as one line of text."""
        return SEPARATOR.join(self.path)


def display(value, node: Node) -> str:
    """A stored scalar (or list of scalars) in words, the same wherever a
    value is read back: Compare and History's changes, the read-only view
    and its summaries. On or Off only for a stored true or false, a choice
    by its label, and any other value of an On/Off or a choice "<value>
    (not a valid choice)", as the form says it (never a confident On for
    "maybe" or Off for 0); an object or list where one value belongs is
    "can't be shown (stored as …)", never Python's text for it. Nothing is
    "" (an item of a list is "can't be shown (stored as nothing)")."""
    if value is None:
        return ""
    if node.kind == "list":
        if not isinstance(value, list):
            return unreadable(value)
        return ", ".join(
            unreadable(item) if item is None else display(item, node.item)
            for item in value
        )
    if isinstance(value, (dict, list)):
        return unreadable(value)
    if node.kind == "bool":
        if isinstance(value, bool):
            return "On" if value else "Off"
        return not_a_choice(value)
    if node.kind == "choice":
        known = any(
            type(choice) is type(value) and choice == value for choice in node.choices
        )
        return choice_label(value) if known else not_a_choice(value)
    if node.kind == "reference":
        if type(value) is not references.KINDS[node.reference].id_type:
            return unreadable(value)  # no row can hold it, so it has no name
        return references.name(references.Use(node.reference, value))
    return str(value)


def choice_label(value) -> str:
    """A choice's value as people read it: "remove" becomes "Remove"."""
    return humanize(str(value))


def not_a_choice(value) -> str:
    """An On/Off's or a choice's stored value that is none of its choices,
    as the form says it."""
    return f"{choice_label(value) if value != '' else 'Not set'} (not a valid choice)"


def label(record: dict, node: Node) -> str:
    """The name a record goes by, the one everywhere (its row in the
    table, a bulk change's outcome, History's changes, its own page and a
    refusal), never its position, which the table (sorted, filtered and
    paged) never shows: its model's ``label``; without one (a record
    failing its checks, or a model that can't name its records, as its
    config holds only IDs), its first unique field: a reference as it is
    shown everywhere (``references.name``), text as stored ("Rule 'choir
    loft'", its spaces folded); else its first reference (a mapping whose
    list is missing goes by its workgroup); else "a rule with no name"."""
    if name := own_label(record, node):
        return name
    for child in node.item.children:
        value = record.get(child.name)
        if child.unique and child.kind == "reference":
            if held := next(references_in(value, child), None):
                return references.name(held)
        elif child.unique and isinstance(value, str) and value.strip():
            return f"{node.item.title} '{' '.join(value.split())}'"
    for child in node.item.children:
        value = record.get(child.name) if child.kind == "reference" else None
        if held := next(references_in(value, child), None):
            return references.name(held)
    return f"a {node.item.title.lower()} with no name"


def own_label(record: dict, node: Node) -> str | None:
    """A record's model's ``label``, or ``None`` (no label, or a record
    failing its model's checks)."""
    model = node.item.model if node.item else None
    try:
        # A copy: a validator may change what it is given in place, and
        # this record may be the one about to be saved.
        name = (
            getattr(model.model_validate(copy.deepcopy(record)), "label", None)
            if model
            else None
        )
    except ValidationError:
        name = None
    return str(name) if name else None


def same(a, b) -> bool:
    """Whether two stored values are the same, kinds included: Python's
    equality calls 0 and false (and 1 and true) equal, but a stored 0
    where a flag belongs is not the flag, and replacing it is a change.
    Numbers otherwise compare by value (1 and 1.0 are the same)."""
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[key], b[key]) for key in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(map(same, a, b))
    return a == b


def diff(old: dict, new: dict, tree: Node) -> list[Change]:
    """List what changed from ``old`` to ``new``.

    Either may fail today's checks, or have a broken shape (stored config
    being repaired, an old revision compared): a part not stored in the
    shape its field reads (``fits``) is one change, each side shown as it
    is or as "can't be shown (stored as …)", never a failure; so is a whole
    document that isn't an object (any JSON value, ``null`` included).
    """
    changes: list[Change] = []
    if not same(old, new) and not (isinstance(old, dict) and isinstance(new, dict)):
        sides = (
            "Set" if isinstance(side, dict) else unreadable(side) for side in (old, new)
        )
        return [Change(("The settings",), "changed", *sides)]
    with references.naming(
        use for side in (old, new) for use in references_in(side, tree)
    ):
        walk(old, new, tree, (), None, changes)
    return changes


def walk_group(old, new, node, path, record, changes) -> None:
    """Compare one group's fields."""
    for child in node.children:
        walk(
            old.get(child.name),
            new.get(child.name),
            child,
            path + (child.title,),
            record,
            changes,
        )
    walk_strays(old, new, node, path, record, changes)


def walk_strays(old, new, node, path, record, changes) -> None:
    """Compare the keys a group holds that its model doesn't know (config
    that fails today's checks). A form reads only the fields it knows, so
    a save drops them, which must not go unsaid."""
    if node.model is None:
        return  # unknown_variant's stand-in, whose children are every key
    known = node.model.model_fields
    sides = [
        {name: value for name, value in side.items() if name not in known}
        for side in (old, new)
    ]
    for child in stand_ins(*sides):
        if all(child.name in side for side in sides) and same(
            old[child.name], new[child.name]
        ):
            continue
        texts = (
            display(side[child.name], child) if child.name in side else None
            for side in sides
        )
        action = "changed" if child.name in new else "dropped"
        changes.append(Change(path + (child.title,), action, *texts, record))


def walk(old, new, node, path, record, changes) -> None:
    """Compare one field's values and append the differences."""
    if same(old, new):
        return
    if not (fits(old, node) and fits(new, node)):
        where = path or ("The settings",)
        changes.append(
            Change(where, "changed", shown(old, node), shown(new, node), record)
        )
        return
    if node.kind == "group":
        walk_group(old or {}, new or {}, node, path, record, changes)
    elif node.kind == "collection":
        walk_collection(old or [], new or [], node, path, changes)
    elif node.kind == "list" and node.item.kind in ("group", "union"):
        walk_items(old or [], new or [], node, path, record, changes)
    elif node.kind == "union":
        walk_variant(old, new, node, path, record, changes)
    else:
        changes.append(
            Change(path, "changed", display(old, node), display(new, node), record)
        )


def item_title(value, node: Node, index: int) -> str:
    """ "Source 2 (Ministry)": a list item's position, and its variant's title."""
    title = f"{node.item.title or 'Item'} {index + 1}"
    variant = variant_of(node.item, value) if node.item.kind == "union" else None
    if variant is not None:
        title += f" ({variant.title})"
    return title


def walk_items(old, new, node, path, record, changes) -> None:
    """Compare a list of groups or union variants, items paired by what
    they hold (``paired``). Each is named by its place in the new list, or
    in the old one when it was removed."""
    for before, after in paired(old, new):
        index = before if after is None else after
        title = item_title((old if after is None else new)[index], node, index)
        if before is None:
            changes.append(Change(path + (title,), "added", None, title, record))
        elif after is None:
            changes.append(Change(path + (title,), "removed", title, None, record))
        else:
            base = f"{node.item.title or 'Item'} {index + 1}"
            walk(old[before], new[after], node.item, path + (base,), record, changes)


def paired(old: list, new: list) -> list[tuple[int | None, int | None]]:
    """Which item of ``old`` became which of ``new``, by index (``None``:
    added, or removed). Removing one item mustn't read as a change of every
    item after it, so equal items pair first; between them, items of the
    same type, in order; then whatever is left, in order."""
    whole = [[json.dumps(item, sort_keys=True) for item in side] for side in (old, new)]
    kinds = [[repr(item.get("type")) for item in side] for side in (old, new)]
    found: list[tuple[int | None, int | None]] = []
    for _, old_from, old_to, new_from, new_to in opcodes(*whole):
        # An equal run is one run of equal types too, so it pairs in order.
        for _, a, b, c, d in opcodes(
            kinds[0][old_from:old_to], kinds[1][new_from:new_to]
        ):
            gone = range(old_from + a, old_from + b)
            come = range(new_from + c, new_from + d)
            found += itertools.zip_longest(gone, come)
    return found


def opcodes(old: list[str], new: list[str]):
    """How ``old`` becomes ``new``: runs kept, replaced, removed or added."""
    return SequenceMatcher(None, old, new, autojunk=False).get_opcodes()


def walk_variant(old, new, node, path, record, changes) -> None:
    """Compare a union value, its variant named in the path ("Source 1
    (Ministry)"). The same type: its fields. A new type: that change, then
    each field the old variant held, which went with it (``dropped``), and
    each the new one holds, leaving out those empty or at their default. A
    type that is none of the variants still has its stored fields named
    (``unknown_variant``)."""
    # fits() made both an object (or nothing) with a single-value type.
    old, new = old or {}, new or {}
    if same(old.get("type"), new.get("type")):
        variant = variant_of(node, new) or unknown_variant(old, new)
        walk_group(old, new, variant, named(path, variant), record, changes)
        return
    before = variant_of(node, old) or unknown_variant(old)
    after = variant_of(node, new) or unknown_variant(new)
    changes.append(
        Change(
            named(path, after) + ("Type",),
            "changed",
            type_title(old, node),
            type_title(new, node),
            record,
        )
    )
    for variant, value, action in ((before, old, "dropped"), (after, new, "changed")):
        held: list[Change] = []
        here = named(path, variant)
        walk_group(defaults_of(variant), value, variant, here, record, held)
        for change in held:
            if change.new:
                sides = (
                    (change.new, None) if action == "dropped" else (None, change.new)
                )
                changes.append(Change(change.path, action, *sides, record))


def defaults_of(group_node: Node) -> dict:
    """A group's fields as a new one starts: a group that must be given
    (no default of its own) starts from its fields' defaults."""
    return {
        child.name: defaults_of(child)
        if child.kind == "group" and child.default is None and not child.nullable
        else child.default
        for child in group_node.children
    }


def unknown_variant(*values: dict) -> Node:
    """A stand-in for the variant of a stored union whose type is none of
    its schema's (config that fails today's checks), made from the fields
    the values hold, so they can be named and shown."""
    kind = next((each["type"] for each in values if each.get("type") is not None), None)
    title = "" if kind is None else choice_label(kind)
    children = tuple(child for child in stand_ins(*values) if child.name != "type")
    return Node(name="", path=(), kind="group", title=title, children=children)


def stand_ins(*values: dict) -> list[Node]:
    """Stand-ins for the fields of values no schema describes, by what they
    hold. Their titles are their names in words, as a field without a title
    gets; only pages that show config's contents use them."""
    children = []
    for name in dict.fromkeys(name for each in values for name in each):
        held = [each[name] for each in values if each.get(name) is not None]
        text = Node(name=name, path=(name,), kind="text", title=humanize(name))
        if held and all(isinstance(each, bool) for each in held):
            text.kind = "bool"
        elif held and all(isinstance(each, list) for each in held):
            text.kind, text.item = "list", Node(name, (name,), "text", "Item")
        children.append(text)
    return children


def named(path: tuple, variant: Node) -> tuple:
    """A union's titled path with its variant: "Source 1 (Ministry)"."""
    if not variant.title or not path:
        return path
    return path[:-1] + (f"{path[-1]} ({variant.title})",)


def type_title(value, node: Node) -> str:
    """A union value's type as people read it: its variant's title, a type
    that is none of them as the form says it, or "" for none."""
    kind = value.get("type") if isinstance(value, dict) else None
    variant = variant_of(node, value)
    if variant is not None:
        return variant.title
    return "" if kind is None else not_a_choice(kind)


def walk_collection(old, new, node, path, changes) -> None:
    """Compare a collection by record id: added, removed and changed
    records (``fits`` made each a list of objects with a text id), each
    named by ``label``. A record changed only in kind (a stored 0 where a
    flag belongs, now false) is changed (``same``)."""
    before = {item["id"]: item for item in old}
    after = {item["id"]: item for item in new}
    for record_id, item in after.items():
        name = label(item, node)
        if record_id not in before:
            changes.append(Change(path + (name,), "added", None, name, record_id))
        elif not same(before[record_id], item):
            walk_group(
                before[record_id], item, node.item, path + (name,), record_id, changes
            )
    for record_id, item in before.items():
        if record_id not in after:
            name = label(item, node)
            changes.append(Change(path + (name,), "removed", name, None, record_id))
