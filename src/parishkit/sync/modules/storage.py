"""Module config: reading, saving, reverting and Undo (modules spec, Storage).

Each module's config is one JSON document, kept as numbered revisions
(``ConfigRevision``); the newest is the config in force. Every write here:

* applies ITS change (the module-level fields, one record, or a bulk change
  to named records) to the newest stored document, re-read inside one
  locked transaction, and never writes back a document read earlier, so
  two administrators saving different records both keep their changes;
* is refused as out of date when the part it changes (the module-level
  fields, or a record) changed since the page showed it, naming who saved
  that part last and when (UI-R-004);
* is refused during the updater's maintenance barrier;
* is refused while the stored document's SHAPE is broken (``Damaged``: a
  group that isn't an object, a collection that isn't a list of records
  with unique ids; ``schema.shape_problem``), which no form save can
  repair, except a whole-document Revert or Reset whose result passes
  today's checks; and is refused when its own result would be damaged.
  Config whose shape is sound but whose values fail today's checks can
  still be fixed part by part (``toward_valid``);
* validates the whole document against the current schema, refusing with
  plain messages keyed by field path, and refuses a document whose record
  ids repeat anywhere in it or that validation changed;
* saves one new revision recording what it touched, and an audit record
  that never holds document contents;
* returns that revision, or ``None`` when the change left the document as
  it was (nothing is saved, so there is nothing to Undo).

A part's "base" is the revision token a page carried for what it showed:
the number of the newest revision that changed that part (``touched``),
from ``module_base(name)`` for the module-level fields and
``record_base(name, id)`` for a record. A change that is later changed
back still moves the token, so a page that showed the first state is out
of date (UI-R-004).
"""

import copy
import hashlib
import json
import logging
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime

from django.db import DatabaseError, transaction
from django.db.models import JSONField, Sum, TextField, Value
from django.db.models.functions import Cast, Length
from pydantic import ValidationError

from parishkit.sync import audit, maintenance

from . import names, needs, references, registry, schema
from .manifest import Manifest
from .models import SYSTEM, ConfigRevision, ModuleState, StateEntry, persisting

log = logging.getLogger(__name__)

NOT_FOUND = "This no longer exists; someone may have deleted it."
NOT_UPGRADED = (
    "This module's settings haven't been upgraded to this version of Sync, "
    "so they can't be used or changed."
)


class Refused(Exception):
    """A change Sync will not make, with a code and plain words for the page."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class Ask(Refused):
    """Turning a module on or off also concerns ``others``, which the person
    hasn't been told of (``needs.question``)."""

    def __init__(self, name: str, on: bool, others: list[Manifest]):
        super().__init__("ask", needs.question(name, on, others)["body"])
        self.others = others


class OutOfDate(Refused):
    """The part being changed was saved by someone else after the page loaded.

    ``who`` and ``when`` name that save, so the page can say so.
    """

    def __init__(self, who: str, when: datetime):
        super().__init__("out_of_date", "Not saved: this page is out of date.")
        self.who = who
        self.when = when


class Invalid(Refused):
    """The document does not pass the schema; ``errors`` maps field paths to
    plain messages (``schema.plain_errors``), and ``types`` maps the same
    paths to each problem's kind (Pydantic's error type, or a record
    identity problem's), which identifies it without its wording. ``also``
    holds the kind of a second problem on a path ``types`` already has (a
    field failing the model's checks whose value another record uses too),
    so neither identity hides the other. ``document`` is the document
    judged, whose records the paths' positions name (``schema.titled``
    names them by their names, never their positions)."""

    def __init__(
        self,
        errors: dict[str, str],
        types: dict[str, str],
        also: dict[str, str] | None = None,
        document: dict | None = None,
    ):
        super().__init__(
            "invalid", "Not saved: fix the problems shown, then save again."
        )
        self.errors = errors
        self.types = types
        self.also = also or {}
        self.document = document

    @classmethod
    def record(cls, problem: tuple[str, str], document=None) -> "Invalid":
        """The refusal for a ``schema.record_problem`` result."""
        path, text = problem
        return cls(
            {path: text},
            {path: schema.RECORD_PROBLEM_TYPES[text]},
            document=document,
        )


class Damaged(Refused):
    """The stored config's shape is broken (``schema.shape_problem``):
    ``problem`` says where, in plain words without stored values, and
    ``revision`` is the revision judged (when one was), so a page shows the
    damage and offers its repair against that same revision."""

    def __init__(self, message: str, problem: str, revision=None):
        super().__init__("damaged", message)
        self.problem = problem
        self.revision = revision


def damaged(problem: str) -> Damaged:
    """The refusal of a change to config whose shape is broken."""
    return Damaged(
        f"Not saved: this module's stored settings are damaged ({problem}). "
        "Repair them first, as the notice at the top of its page says.",
        problem,
    )


def structurally_sound(manifest: Manifest, document) -> str | None:
    """Why a document's shape is broken for module ``manifest``'s current
    schema, in plain words, or ``None`` when it is sound
    (``schema.shape_problem``). Shape, not values: a document that fails
    today's checks in the right shape is sound."""
    return schema.shape_problem(document, registry.tree(manifest.name))


def new_revision(
    manifest: Manifest,
    document,
    refuse: Callable[[str], Exception],
    **fields,
) -> ConfigRevision:
    """Store ``document`` as a new revision of module ``manifest``, in its
    current ``config_version``: the one place config is saved (write(),
    revision 1 from the defaults, an upgrade). ConfigRevision refuses to
    be saved anywhere else, or changed, or written in bulk (models.py).

    The document is final here, normalized as the model dumps it, and its
    shape must be sound: a model's validator or serializer can break it
    after every earlier check (a group dumped as null), so a broken shape
    raises the caller's ``refuse(problem)`` and nothing is saved.

    Everything it refers to has its name kept from now on
    (``names.register``), for as long as the revision is."""
    if (problem := structurally_sound(manifest, document)) is not None:
        raise refuse(problem)
    names.register(schema.references_in(document, registry.tree(manifest.name)))
    # The model refuses every other way to write a revision (models.py).
    with persisting():
        return ConfigRevision.objects.create(
            module=manifest.name,
            config_version=manifest.config_version,
            document=document,
            **fields,
        )


# The public functions that write config, each through ``write`` (whose
# guard refuses changes to damaged config). tests/sync/test_modules_damage.py
# checks every function that calls write() is listed, and that each one
# refuses on damaged config.
WRITERS: list[str] = []


def writer(function):
    """Lists a public function that writes config (``WRITERS``)."""
    WRITERS.append(function.__name__)
    return function


class UpgradeFailed(Exception):
    """A document could not be brought to the current ``config_version``;
    the message is a plain reason without document contents."""


# ---- Reading -----------------------------------------------------------------


def current(name: str, number: int | None = None):
    """Module ``name``'s newest revision and its config as the typed model,
    or revision ``number`` for a job's step, which reads the one that was
    newest as it started, whatever was saved since (#2214).

    A module with no revision yet starts from its model's defaults, saved
    as revision 1 by the system. Refused when the stored config has not
    been upgraded to this version (a module never runs on such config), or
    when it no longer passes the current checks (for example a validator
    tightened without a new ``config_version``), including the record
    identity checks (a validator that filters records or rewrites ids):
    the refusal names the fields by title, never Pydantic's text or the
    stored values, and the settings page can still save the fixes
    (``write``). Refused too (``Damaged``) when its shape is broken: a run
    reads config through here, and #2214's runner records that as a
    failed run with this reason. A copy is validated, so the revision is
    never changed.
    """
    manifest = registry.get(name)
    tree = registry.tree(name)
    revision = newest(name) if number is None else revision_of(name, number)
    check_upgraded(manifest, revision)
    if (problem := structurally_sound(manifest, revision.document)) is not None:
        raise Damaged(
            f"This module's stored settings are damaged ({problem}), so it "
            "can't run until they are repaired on its page.",
            problem,
            revision,
        )
    try:
        return revision, validated(manifest, tree, copy.deepcopy(revision.document))
    except Invalid as error:
        # Named by the schema's titles only, never the document: a run
        # records this reason, and a record's label is config content.
        fields = ", ".join(schema.titled(path, tree) for path in error.errors)
        raise Refused(
            "invalid_config",
            f"This module's settings don't pass the current checks ({fields}). "
            "Fix them on its settings page.",
        ) from None


def newest(name: str) -> ConfigRevision:
    """The newest revision, creating revision 1 from the defaults if none."""
    revision = ConfigRevision.objects.filter(module=name).first()
    if revision is not None:
        return revision
    manifest = registry.get(name)
    with transaction.atomic():
        revision = ConfigRevision.objects.filter(module=name).first()
        if revision is None:
            # Through validate() like every write, so the defaults meet the
            # same record identity rules (registration already refuses
            # defaults that do not).
            document = validate(name, manifest.config_model().model_dump(mode="json"))
            revision = new_revision(
                manifest,
                document,
                lambda problem: Refused(
                    "damaged",
                    f"The module's defaults are damaged ({problem}).",
                ),
                number=1,
                actor=SYSTEM,
                kind="create",
                summary="Created from the module's defaults",
                touched=touched({}, document, registry.tree(name)),
                collections=sorted(schema.collections(registry.tree(name))),
            )
            audit.record(
                "module.config.create",
                actor=SYSTEM,
                target=name,
                details={"revision": 1},
                module=name,
            )
    return revision


def upgrade_problem(manifest: Manifest, revision: ConfigRevision) -> Refused | None:
    """The refusal of any change to config stored in another
    ``config_version`` than the module's, or ``None``."""
    if revision.config_version != manifest.config_version:
        return Refused("not_upgraded", NOT_UPGRADED)
    return None


def check_upgraded(manifest: Manifest, revision: ConfigRevision) -> None:
    """Refuse config stored in another ``config_version`` than the module's."""
    if (refusal := upgrade_problem(manifest, revision)) is not None:
        raise refusal


def module_part(document: dict, collections: Iterable[str]) -> dict:
    """The module-level fields of a document: everything but its
    collections (none, for a document that isn't an object)."""
    names = set(collections)
    return {
        key: value
        for key, value in schema.fields_of(document).items()
        if key not in names
    }


# The part name of the module-level fields in ``last_touches`` and the
# stale checks; every other part is a record id.
MODULE = "module"


def last_touches(
    name: str, upto: int | None = None
) -> dict[str, tuple[int, str, datetime]]:
    """For each part of module ``name``, the newest revision that changed
    it, as ``(number, actor, at)``: ``MODULE`` for the module-level fields,
    else a record id (a deleted record's is the revision that deleted it).
    ``upto`` limits it to revisions up to that number: as of the revision
    a page shows. One read of the revisions' ``touched``, newest first."""
    found = {}
    revisions = ConfigRevision.objects.filter(module=name)
    if upto is not None:
        revisions = revisions.filter(number__lte=upto)
    revisions = revisions.values_list("number", "actor", "at", "touched")
    for number, actor, at, changed in revisions:
        changed = changed or {}
        parts = list(changed.get("records", []))
        if changed.get("module"):
            parts.append(MODULE)
        for part in parts:
            found.setdefault(part, (number, actor, at))
    return found


def module_base(name: str, upto: int | None = None) -> int:
    """The base a page carries for the module-level fields (revision 1 is
    created first, as reading the config would). A page passes the number
    of the revision it shows as ``upto``, so a save made since cannot give
    its old values a newer token (UI-R-004)."""
    newest(name)
    return last_touches(name, upto).get(MODULE, (0,))[0]


def record_base(name: str, record_id: str, upto: int | None = None) -> int:
    """The base a page carries for a record (0 for one that never existed);
    ``upto`` as for ``module_base``."""
    newest(name)
    return last_touches(name, upto).get(record_id, (0,))[0]


def require_base(name: str, part: str, base: int, touches: dict | None = None):
    """Refuse as out of date when ``part`` was last changed by another
    revision than ``base``, the one the page showed, naming who made that
    change and when. ``touches`` is a ``last_touches`` result to reuse."""
    touches = last_touches(name) if touches is None else touches
    number, who, when = touches.get(part) or (0, None, None)
    if number != base:
        if who is None:
            who, when = last_change(name)
        raise OutOfDate(who, when)


def items_of(document: dict, collection: str) -> list:
    """A collection's items, or none when what is stored there isn't a list
    (an old-shape document not upgraded yet, where it may be a flag)."""
    value = schema.fields_of(document).get(collection)
    return value if isinstance(value, list) else []


def find(document: dict, collection: str, record_id: str):
    """``(index, record)`` of a record in a collection, or ``(None, None)``.

    The document may be in an old shape (not upgraded yet) or fail
    today's checks, so a collection that isn't a list, and an item that
    isn't a record, are passed over rather than read."""
    for index, record in enumerate(items_of(document, collection)):
        if isinstance(record, dict) and record.get("id") == record_id:
            return index, record
    return None, None


def touched(
    old: dict, new: dict, tree: schema.Node, old_collections: Iterable[str] = None
) -> dict:
    """What changed between two documents: the module-level fields, and the
    ids of the records added, removed or changed.

    Each document is read with its OWN collection keys: ``new`` with the
    current schema's, ``old`` with ``old_collections`` (the collections its
    revision recorded; the current schema's when omitted), so an upgrade
    that turned a flag into a collection, or dropped a collection, is read
    correctly (the dropped collection's records count as removed).
    """
    new_keys = list(schema.collections(tree))
    old_keys = new_keys if old_collections is None else list(old_collections)
    before, after = records_by_id(old, old_keys), records_by_id(new, new_keys)
    return {
        "module": not schema.same(
            module_part(old, old_keys), module_part(new, new_keys)
        ),
        "records": sorted(
            i
            for i in before.keys() | after.keys()
            if not schema.same(before.get(i), after.get(i))
        ),
    }


def records_by_id(document: dict, collections: Iterable[str]) -> dict:
    """Each record of the named collections, by id, with its collection.
    An item without a text id (damaged config) is no record: left out."""
    found = {}
    for collection in collections:
        items = schema.fields_of(document).get(collection)
        for item in items if isinstance(items, list) else []:
            if (record_id := schema.id_of(item)) is not None:
                found[record_id] = (collection, item)
    return found


def last_change(name: str, part: str | None = None) -> tuple[str, datetime]:
    """Who last changed a part of module ``name``, and when.

    ``part`` is a record id, ``"module"`` for the module-level fields, or
    ``None`` for any change. Falls back to the newest revision.
    """
    revisions = ConfigRevision.objects.filter(module=name).values_list(
        "actor", "at", "touched"
    )
    newest_one = None
    for actor, at, changed in revisions:
        newest_one = newest_one or (actor, at)
        changed = changed or {}
        if part is None or (
            changed.get("module")
            if part == "module"
            else part in changed.get("records", [])
        ):
            return actor, at
    if newest_one is None:
        raise registry.UnknownModule(name)
    return newest_one


def record_history(name: str, collection: str, record_id: str) -> list[ConfigRevision]:
    """The revisions that changed one record, newest first.

    Revision numbers are shared by the whole module, so this list has gaps.
    Only ``touched`` is read to choose them, so the documents (a whole
    config each) are left unloaded.
    """
    collection_of(name, collection)
    return [
        revision
        for revision in ConfigRevision.objects.filter(module=name).defer("document")
        if record_id in (revision.touched or {}).get("records", [])
    ]


def collection_of(name: str, collection: str) -> schema.Node:
    """The node of one of module ``name``'s collections (a programming error
    to name another)."""
    node = schema.collections(registry.tree(name)).get(collection)
    if node is None:
        raise ValueError(f"Module {name!r} has no collection {collection!r}")
    return node


# ---- Writing -----------------------------------------------------------------


def normalize(manifest: Manifest, tree: schema.Node, document: dict) -> dict:
    """A document validated against the schema and dumped as the model
    dumps it; raise ``Invalid`` with plain messages otherwise.

    The FINAL document's records are checked too (never a page's fault:
    ids are the framework's): refused when an id repeats anywhere in it,
    or when validation changed the records, as a default that fills an
    omitted collection or a validator that replaces an id would. Ids must
    stay stable, and find(), History and Undo name a record by id alone.
    A copy is validated, never the given document: a "before" validator
    may change what it is given in place, and a caller that keeps the
    document after a refusal (``toward_valid`` saves it as written) must
    get it back unchanged.
    """
    return validated(manifest, tree, document).model_dump(mode="json")


def validated(manifest: Manifest, tree: schema.Node, document: dict):
    """The typed model of a document, with ``normalize``'s checks; raise
    ``Invalid`` otherwise.

    ``unique`` fields are checked here too (``schema.duplicates``), on the
    normalized document, so every write (``write`` validates its result
    whole), revert, reset and upgrade refuses a record whose value another
    already uses, as one more value problem. A document failing the
    model's checks is refused with its duplicates as well, so config with
    both kinds of problem can be fixed one at a time (``toward_valid``)."""
    before = schema.record_ids(document, tree)
    try:
        model = manifest.config_model.model_validate(copy.deepcopy(document))
    except ValidationError as error:
        errors = schema.plain_errors(error, tree)
        kinds = schema.error_types(error, tree)
        also: dict[str, str] = {}
        taken, taken_kinds = schema.duplicates(document, tree)
        for path, kind in taken_kinds.items():
            if path in kinds:
                also[path] = kind  # the field's own problem is said first
            else:
                errors[path], kinds[path] = taken[path], kind
        raise Invalid(errors, kinds, also, document) from None
    dumped = model.model_dump(mode="json")
    problem = schema.record_problem(before, schema.record_ids(dumped, tree))
    if problem is not None:
        raise Invalid.record(problem, dumped)
    errors, kinds = schema.duplicates(dumped, tree)
    if errors:
        raise Invalid(errors, kinds, document=dumped)
    return model


def validate(name: str, document: dict) -> dict:
    """Validate a document against module ``name``'s schema; return it
    normalized, or raise ``Invalid`` (``normalize``)."""
    return normalize(registry.get(name), registry.tree(name), document)


def write(
    name: str,
    apply: Callable[[dict, ConfigRevision], dict],
    *,
    actor: str,
    kind: str,
    summary: str | Callable[[list[schema.Change]], str] | None = None,
    action: str | None = None,
    items: tuple[str, dict[str, list[str]]] | None = None,
) -> ConfigRevision | None:
    """Apply one change to the newest document and save it as a revision.

    ``apply(document, newest)`` gets a copy of the newest document (read
    inside the locked transaction) and returns the changed one, or raises
    ``Refused``. Returns the new revision, or ``None`` when the change left
    the document as it was: nothing is saved, and a caller must not offer
    Undo (the newest revision may be someone else's). ``items`` is the
    part a form changed and its list items' keys (``stable_errors``). See
    the module docstring for the rest.

    This is the one guard every write passes (``WRITERS``): config whose
    shape is broken (``structurally_sound``) is refused (``damaged``)
    before ``apply`` sees it, unless ``kind`` is a whole repair (a revert
    or reset), whose result must then pass today's checks in full; and
    no write may leave a broken shape behind.
    """
    manifest = registry.get(name)
    tree = registry.tree(name)
    with transaction.atomic():
        latest, current_document, document, its_collections = applied(
            name, apply, kind=kind, items=items
        )
        if schema.same(document, current_document):
            return None
        changes = schema.diff(current_document, document, tree)
        if callable(summary) or summary is None:
            summary = (summary or summarize)(changes)
        what = touched(current_document, document, tree, its_collections)
        revision = new_revision(
            manifest,
            document,
            lambda problem: Refused(
                "damaged",
                f"Not saved: the change would damage the stored settings ({problem}).",
            ),
            number=latest.number + 1,
            actor=actor,
            kind=kind,
            summary=summary[:300],
            touched=what,
            collections=sorted(schema.collections(tree)),
        )
        RESTORABLE.pop(name, None)  # judged against the old newest revision
        audit.record(
            action or f"module.config.{kind}",
            actor=actor,
            target=name,
            details={"revision": revision.number, "records": what["records"]},
            module=name,
        )
    return revision


def applied(
    name: str,
    apply: Callable[[dict, ConfigRevision], dict],
    *,
    kind: str,
    items: tuple[str, dict[str, list[str]]] | None = None,
) -> tuple[ConfigRevision, dict, dict, list[str] | None]:
    """Everything of a ``write`` but the saving, in the caller's transaction:
    the newest revision, its document as it is now, the changed one, checked,
    and the collections to read the first with. What a save refuses is
    refused here, so a Preview (``draft``) is refused the same."""
    if maintenance.active():
        raise Refused("maintenance", maintenance.refusal_text())
    manifest = registry.get(name)
    tree = registry.tree(name)
    latest = newest(name)
    damage = structurally_sound(manifest, latest.document)
    if kind in REPAIRS:
        check_upgraded(manifest, latest)
    elif (refusal := can_change(name, latest)) is not None:
        raise refusal
    if damage is None:
        current_document, its_collections, stored_errors = renormalized(
            manifest, tree, latest
        )
    else:
        # A repair is compared with what is stored, never its
        # normalized form: a validator may normalize the damage away
        # (a collection stored as null read as []), and the repair
        # must still be written.
        current_document, its_collections, stored_errors = (
            copy.deepcopy(latest.document),
            latest.collections,
            None,
        )
    changed = apply(copy.deepcopy(current_document), latest)
    try:
        document = validate(name, changed)
    except Invalid as error:
        if damage is not None:
            raise  # a repair must pass today's checks, not part-fix
        document = toward_valid(
            tree, changed, error, stored_errors, current_document, items
        )
    return latest, current_document, document, its_collections


# The kinds of write allowed on damaged config: each replaces the whole
# document (a record revert only one record, which may be the damage).
REPAIRS = ("revert", "reset")


def renormalized(manifest: Manifest, tree: schema.Node, latest: ConfigRevision):
    """The newest document as the current model normalizes it, and the
    collection keys to read it with.

    It is already in the current ``config_version``, but an additive model
    change (a new optional field, or a new collection, with a default)
    fills new defaults in; comparing and diffing against this keeps a
    write from marking every record or the module-level fields as changed,
    or saving a revision that changes nothing. Normalized, it is in the
    current shape, so it is read with the current schema's collections
    (``None``). A stored document the current checks refuse is used as
    stored, with the collections its revision recorded and its problems
    (``stable_errors``), so the saves that fix it can still be made
    (``toward_valid``). Normalizing works on a copy: a validator that
    changes its input in place never alters that fallback.
    """
    try:
        return normalize(manifest, tree, copy.deepcopy(latest.document)), None, None
    except Invalid as error:
        stored = copy.deepcopy(latest.document)
        return stored, latest.collections, stable_errors(error, stored, tree)


def stable_errors(
    error: Invalid,
    document: dict,
    tree: schema.Node,
    stored: dict | None = None,
    items: tuple[str, dict[str, list[str]]] | None = None,
) -> set:
    """Each problem's stable identity: its field path (``stable_path``) and
    its kind (``Invalid.types``, and ``also``), never its message text. The
    same path with a different kind is a different problem.

    ``document`` is what a write would store over ``stored`` (itself, when
    not given); ``items`` is the part a form changed (``MODULE`` or a
    record's id) and the keys of its list items (``forms.parse``)."""
    stored = document if stored is None else stored
    return {
        (stable_path(path.split("."), document, stored, tree, items), kind)
        for path, kind in [*error.types.items(), *error.also.items()]
    }


def stable_path(parts: list[str], document, stored, tree: schema.Node, items) -> tuple:
    """A problem's path with nothing in it that another write can shift:

    * a record is named by its id, not its position, so the problems
      before and after records come or go can be compared;
    * a list's item by the stored item it is (``stored_index``), so one
      moved up by a removal keeps its problem, and never gets the problem
      of the one that stood there; an item that is no stored one is new;
    * a union, and a field of one, has the union's type too: another
      variant's own problem, or its field of that name, is another one.
    """
    part, keys = items or (None, {})
    keyed, place = part == MODULE, ""  # the form's keys apply; where it is
    node, value, old = tree, document, stored
    found: list[str] = []
    for step in [*parts, None]:  # None: the path's end, which may be a union
        if node is not None and node.kind == "union":
            kind = value.get("type") if isinstance(value, dict) else None
            found.append(f"<{json.dumps(kind)}>")
            place += f".{schema.segment(kind)}"
            node = schema.variant_of(node, value)
        if step is None:
            break
        if node is not None and node.item is not None and step.isdigit():
            index = int(step)
            now = value if isinstance(value, list) else []
            before = old if isinstance(old, list) else []
            value = now[index] if index < len(now) else None
            if node.kind == "collection":
                own = value.get("id") if isinstance(value, dict) else index
                found.append(f"#{own}")
                old = next((each for each in before if schema.id_of(each) == own), None)
                keyed, place = part == own, ""
            else:
                sent = keys.get(place) if keyed else None
                origin = stored_index(now, index, before, sent)
                found.append(f"new {index}" if origin is None else str(origin))
                old = None if origin is None else before[origin]
                place += f".{sent[index] if sent else step}"
            node = node.item
            continue
        found.append(step)
        place = f"{place}.{step}" if place else step
        node = node.child(step) if node is not None else None
        value, old = (
            each.get(step) if isinstance(each, dict) else None for each in (value, old)
        )
    return tuple(found)


def stored_index(now: list, index: int, stored: list, keys: list | None) -> int | None:
    """Which item of a ``stored`` list the item at ``index`` of the list
    ``now`` is, or ``None`` for a new one. A form's ``keys`` say so
    (``forms.ITEM_KEY``; one for each item of ``now``). Without them (a list
    of lines, or a caller that is no form) an item is only what it holds:
    the stored one equal to it, repeated ones counted in order, and a
    changed one is new."""
    if keys is not None:
        key = keys[index]
        return int(key) if key.isdigit() and int(key) < len(stored) else None
    whole = [json.dumps(each, sort_keys=True) for each in stored]
    wanted = [json.dumps(each, sort_keys=True) for each in now[: index + 1]]
    equal = [at for at, each in enumerate(whole) if each == wanted[index]]
    nth = wanted.count(wanted[index]) - 1
    return equal[nth] if nth < len(equal) else None


def toward_valid(
    tree, changed: dict, error: Invalid, stored_errors, stored=None, items=None
) -> dict:
    """Accept a write to config that already failed the current checks
    when it adds no new problem: its problems (``stable_errors``: path and
    kind, its list items matched to those of ``stored`` with ``items``) are
    a subset of the stored document's (equal allowed). Each write changes
    one part, so config broken in several parts is fixed one part at a
    time, and a part already fixed (or never broken) can still be edited
    meanwhile; the write that fixes the last problem is a normal valid
    save. Otherwise (valid config, or a write that adds a problem) the
    plain ``Invalid`` refusal stands. Accepted config is saved as written,
    after the id-uniqueness check.
    """
    if stored_errors is None:
        raise error
    if not stable_errors(error, changed, tree, stored, items) <= stored_errors:
        raise error
    ids = schema.record_ids(changed, tree)
    if (problem := schema.record_problem(ids, ids)) is not None:
        raise Invalid.record(problem, changed)
    return changed


def summarize(changes: list[schema.Change]) -> str:
    """A revision's one-line summary from its changes. Dropped fields (gone
    with their variant when a union's type changed, or unknown to the
    schema) are named, not counted
    ("Changed Sources › Source 1 (Workgroup) › Type; dropped Ministries")."""
    if not changes:
        return "No changes"
    made = [change for change in changes if change.action != "dropped"]
    if not made:
        others = dict.fromkeys(change.path[-1] for change in changes[1:])
        return ", ".join([f"Dropped {changes[0].where}", *others])
    first = made[0]
    words = {"added": "Added", "removed": "Removed"}.get(first.action, "Changed")
    text = f"{words} {first.where}"
    if len(made) > 1:
        more = len(made) - 1
        text += f", and {more} more change{'s' if more > 1 else ''}"
    dropped = [change.path[-1] for change in changes if change.action == "dropped"]
    if dropped:
        text += f"; dropped {', '.join(dict.fromkeys(dropped))}"
    return text


@dataclass(frozen=True)
class Edit:
    """One form's change, to be saved (``write``) or tried (``draft``): how to
    apply it, its kind of revision, the part a form changed and its list
    items' keys, and the id of the record, empty for the module's own
    fields."""

    name: str
    apply: Callable[[dict, ConfigRevision], dict]
    kind: str
    items: tuple[str, dict[str, list[str]]] | None = None
    record: str = ""


def edit_module(name: str, data: dict, *, base: int, keys: dict | None = None) -> Edit:
    """The change that ``save`` makes."""
    tree = registry.tree(name)
    if set(data) & set(schema.collections(tree)):
        raise ValueError("collections are saved record by record")

    def apply(document, latest):
        """Replace the module-level fields; keep the records as stored now."""
        require_base(name, MODULE, base)
        return {**document, **data}

    return Edit(name, apply, "save", (MODULE, keys or {}))


def edit_record(
    name: str,
    collection: str,
    record_id: str,
    data: dict,
    *,
    base: int,
    keys: dict | None = None,
) -> Edit:
    """The change that ``save_record`` makes."""
    collection_of(name, collection)

    def apply(document, latest):
        """Replace this record only."""
        index, record = find(document, collection, record_id)
        if record is None:
            raise Refused("not_found", NOT_FOUND)
        require_base(name, record_id, base)
        document[collection][index] = {**data, "id": record_id}
        return document

    return Edit(name, apply, "record", (record_id, keys or {}), record_id)


def edit_new(
    name: str,
    collection: str,
    data: dict,
    *,
    record_id: str,
    source: tuple[str, int] | None = None,
) -> Edit:
    """The change that ``add_record`` makes, of a record that gets this id.
    Refused if a stored record has it, as an Add page makes the id for its
    Previews."""
    collection_of(name, collection)
    tree = registry.tree(name)

    def apply(document, latest):
        """Append the new record, once its source is known unchanged."""
        if any(record_id in ids for ids in schema.record_ids(document, tree).values()):
            raise Refused(
                "exists", "This has been added already. Open it to change it."
            )
        if source is not None:
            if find(document, collection, source[0])[1] is None:
                raise Refused("not_found", NOT_FOUND)
            require_base(name, source[0], source[1])
        document.setdefault(collection, []).append({**data, "id": record_id})
        return document

    return Edit(name, apply, "record", record=record_id)


@dataclass(frozen=True)
class Draft:
    """A document with a form's edits in it, which a Preview runs with: what a
    save would store now, and nothing is stored. ``number`` is the revision
    that it was made from, and ``mark`` its ``fingerprint``."""

    name: str
    record: str
    document: dict
    number: int
    mark: str


def draft(edit: Edit) -> Draft:
    """What a save of this change would store. Refused as the save would be,
    and also where a save may leave problems that were there before
    (``toward_valid``), as no job runs with those: what the form shows is
    marked there, as an edit of its own would be, and the rest is named."""
    with transaction.atomic():
        latest, _, document, _ = applied(
            edit.name, edit.apply, kind=edit.kind, items=edit.items
        )
    manifest, tree = registry.get(edit.name), registry.tree(edit.name)
    try:
        validated(manifest, tree, copy.deepcopy(document))
    except Invalid as error:
        own = of_part(error, document, tree, edit.record)
        if own:
            raise Invalid(
                {path: error.errors[path] for path in own},
                {path: error.types[path] for path in own},
                document=error.document,
            ) from None
        fields = ", ".join(schema.titled(path, tree) for path in error.errors)
        raise Refused(
            "invalid_config",
            f"Other settings of this module don't pass the current checks ({fields}). "
            "Fix them first.",
        ) from None
    mark = fingerprint(edit.name, document, edit.record)
    return Draft(edit.name, edit.record, document, latest.number, mark)


def of_part(error: Invalid, document: dict, tree: schema.Node, record: str) -> list:
    """The paths of the problems in one record, or in the module-level fields
    if it is empty: what one form shows."""
    collections = schema.collections(tree)
    own = []
    for path in error.errors:
        name, _, rest = path.partition(".")
        if name not in collections:
            if not record:
                own.append(path)
            continue
        place = rest.partition(".")[0]
        if record and place.isdigit():
            items = items_of(document, name)
            if int(place) < len(items) and schema.id_of(items[int(place)]) == record:
                own.append(path)
    return own


def saved_mark(name: str, record: str = "") -> str:
    """The ``fingerprint`` of what is saved now, read as a save reads it: with
    the defaults of fields that an update has added since (``renormalized``).
    A document whose shape is broken has the mark of what is stored."""
    manifest, tree, latest = registry.get(name), registry.tree(name), newest(name)
    document = latest.document
    if structurally_sound(manifest, document) is None:
        document, _, _ = renormalized(manifest, tree, latest)
    return fingerprint(name, document, record)


def fingerprint(name: str, document: dict, record: str = "") -> str:
    """A mark of what a Preview of ``record`` goes by: that record and the
    module-level fields, or without one the whole document. So another
    record's change makes none out of date, nor does how a form spells the
    same value."""
    if record:
        collections = schema.collections(registry.tree(name))
        own = [
            item
            for key in collections
            for item in items_of(document, key)
            if isinstance(item, dict) and item.get("id") == record
        ]
        document = [module_part(document, collections), own]
    text = json.dumps(document, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


@writer
def save(
    name: str, data: dict, *, actor: str, base: int, keys: dict | None = None
) -> ConfigRevision | None:
    """Save the module-level fields ``data`` (collections are saved record by
    record). Refused as out of date when they changed since ``base``.
    ``keys`` are a form's list items (``forms.parse``)."""
    edit = edit_module(name, data, base=base, keys=keys)
    return write(name, edit.apply, actor=actor, kind=edit.kind, items=edit.items)


@writer
def save_record(
    name: str,
    collection: str,
    record_id: str,
    data: dict,
    *,
    actor: str,
    base: int,
    keys: dict | None = None,
) -> ConfigRevision | None:
    """Save one record of a collection, keeping its id. Refused as out of
    date when that record changed since ``base``, and as gone when it was
    deleted. ``keys`` are a form's list items (``forms.parse``)."""
    edit = edit_record(name, collection, record_id, data, base=base, keys=keys)
    return write(name, edit.apply, actor=actor, kind=edit.kind, items=edit.items)


@writer
def add_record(
    name: str,
    collection: str,
    data: dict,
    *,
    actor: str,
    source: tuple[str, int] | None = None,
    record_id: str = "",
):
    """Add a record with a new id (Add, and Duplicate with a copy of another
    record's fields); return the revision and the new id. ``record_id`` is the
    id that an Add page made for it, which its Previews have.

    Duplicate passes ``source``, the copied record's id and the base its
    page showed: the copy is refused as out of date when that record has
    changed since (UI-R-004), or as gone when it was deleted, rather than
    silently copying what the page never showed, such as a field the form
    can't edit yet."""
    record_id = record_id or schema.new_id()
    edit = edit_new(name, collection, data, record_id=record_id, source=source)
    return write(name, edit.apply, actor=actor, kind=edit.kind), record_id


def checked(document: dict, collection: str, bases: dict[str, int], name: str):
    """The records a bulk change names, each still there and unchanged since
    its base; raise ``Refused`` (gone) or ``OutOfDate`` otherwise."""
    found = {}
    touches = last_touches(name)
    for record_id, base in bases.items():
        index, record = find(document, collection, record_id)
        if record is None:
            raise Refused("not_found", NOT_FOUND)
        require_base(name, record_id, base, touches)
        found[record_id] = index
    return found


def labels(records: list[dict], node: schema.Node) -> str:
    """The records' names (``schema.label``), joined, for a bulk summary."""
    with references.naming(schema.references_in(records, node)):
        return ", ".join(schema.label(r, node) for r in records)


@writer
def delete_records(
    name: str, collection: str, bases: dict[str, int], *, actor: str
) -> ConfigRevision | None:
    """Delete records (by id, each with its base) as one revision, which
    Undo can restore. All or none: one stale or missing record refuses all."""
    node = collection_of(name, collection)

    def apply(document, latest):
        """Remove the named records."""
        checked(document, collection, bases, name)
        gone = [r for r in document[collection] if r.get("id") in bases]
        apply.summary = f"Deleted {labels(gone, node)}"
        document[collection] = [
            r for r in document[collection] if r.get("id") not in bases
        ]
        return document

    return write(
        name, apply, actor=actor, kind="bulk", summary=lambda changes: apply.summary
    )


def enabled_is(record: dict, on: bool) -> bool:
    """Whether a record's ``enabled`` is stored as exactly ``on`` (true or
    false, as ``schema.display`` shows On or Off). Anything else (0, 1,
    "maybe", nothing) is neither, and Turn on and Turn off both change it;
    ``write`` finds that a change (``schema.same``: 0 is not false).
    ``set_enabled`` changes exactly the records this says aren't so, and
    the collection table offers each action by the same test."""
    value = record.get("enabled") if isinstance(record, dict) else None
    return isinstance(value, bool) and value is on


@writer
def set_enabled(
    name: str, collection: str, bases: dict[str, int], on: bool, *, actor: str
) -> ConfigRevision | None:
    """Turn records on or off (Turn on, Turn off) as one revision, which
    Undo can restore. All or none, like ``delete_records``. ``None`` when
    every record was already so (or none was named): nothing to Undo."""
    node = collection_of(name, collection)
    if not node.item.child("enabled") or node.item.child("enabled").kind != "bool":
        raise ValueError(f"{collection!r} records have no enabled field")

    def apply(document, latest):
        """Set ``enabled`` on the named records that aren't so already; the
        summary names only those, as ``touched`` and the outcome count."""
        found = checked(document, collection, bases, name)
        named = [document[collection][index] for index in found.values()]
        changed = [record for record in named if not enabled_is(record, on)]
        for record in changed:
            record["enabled"] = on
        words = "Turned on" if on else "Turned off"
        apply.summary = f"{words} {labels(changed, node)}"
        return document

    return write(
        name, apply, actor=actor, kind="bulk", summary=lambda changes: apply.summary
    )


def revision_of(name: str, number: int) -> ConfigRevision:
    """Revision ``number`` of module ``name``, or a "doesn't exist" refusal."""
    revision = ConfigRevision.objects.filter(module=name, number=number).first()
    if revision is None:
        raise Refused("not_found", f"Revision {number} doesn't exist.")
    return revision


def locate(document: dict, tree: schema.Node, record_id: str):
    """``(collection, index, record)`` for a record id in any collection."""
    for collection in schema.collections(tree):
        index, record = find(document, collection, record_id)
        if record is not None:
            return collection, index, record
    return None, None, None


@writer
def undo(name: str, number: int, *, actor: str) -> ConfigRevision | None:
    """Undo bulk revision ``number``: put back the records it changed as they
    were before it, as a new revision. Refused as out of date when any
    later revision changed any of them, even one that changed it back."""
    manifest = registry.get(name)
    tree = registry.tree(name)
    target = revision_of(name, number)
    if target.kind != "bulk":
        raise Refused("not_undoable", "Only a bulk change can be undone.")
    previous = revision_of(name, number - 1)
    if {target.config_version, previous.config_version} != {manifest.config_version}:
        raise Refused(
            "not_undoable",
            "This change was made before a configuration upgrade, so it "
            "can't be undone. Revert to an earlier revision instead.",
        )

    def apply(document, latest):
        """Restore each touched record to its state before the bulk change.

        Records still present are put back first; then the deleted ones are
        re-added in their old order, so each lands at its old position
        (``touched`` lists ids sorted by id, not by position).
        """
        touches = last_touches(name)
        present, missing = [], []
        for record_id in target.touched.get("records", []):
            # The bulk revision must still be the last to change it.
            require_base(name, record_id, number, touches)
            _, _, now = locate(document, tree, record_id)
            collection, index, before = locate(previous.document, tree, record_id)
            (missing if now is None else present).append(
                (record_id, collection, index, before)
            )
        missing.sort(key=lambda item: (item[1] or "", item[2] or 0))
        for record_id, collection, index, before in present + missing:
            restore(document, tree, record_id, collection, index, before)
        return document

    return write(
        name, apply, actor=actor, kind="undo", summary=f"Undid revision {number}"
    )


def restore(document, tree, record_id, collection, index, record) -> None:
    """Put one record back as ``record`` (``None`` removes it), at its old
    position when it has to be re-added."""
    found_in, at, _ = locate(document, tree, record_id)
    if found_in is not None:
        if record is None:
            del document[found_in][at]
        else:
            document[found_in][at] = record
    elif record is not None:
        items = (
            document.setdefault(collection, []) if isinstance(document, dict) else None
        )
        if not isinstance(items, list):
            # Only a record revert on damaged config gets here (write's
            # guard): it can't repair a collection that isn't a list, or a
            # document that isn't an object.
            raise damaged(schema.shape_problem(document, tree))
        items.insert(min(index, len(items)), record)


def upgrade_document(
    manifest: Manifest,
    tree: schema.Node,
    document: dict,
    version: int,
    collections: Iterable[str],
) -> dict:
    """Bring a document from ``version`` to the module's ``config_version``,
    validated and normalized: ``run_upgrades``, then ``normalize``, which
    raises ``Invalid`` when the result does not pass the current schema,
    including when validating it changed the records (a default or a
    validator adding, replacing or removing one). A result whose shape is
    broken (``schema.shape_problem``) is an ``UpgradeFailed``, under the
    usual rules for a failed upgrade (``upgrades.fail``). As ``normalize``
    checks the final records against the upgraded ones, together the
    final records are exactly the ones before."""
    upgraded = run_upgrades(manifest, tree, document, version, collections)
    if (problem := schema.shape_problem(upgraded, tree)) is not None:
        raise UpgradeFailed(f"the upgrade left the settings damaged ({problem})")
    normalized = normalize(manifest, tree, upgraded)
    # The model's own validators and serializers can break it too. Saving
    # checks that again (new_revision); checking here as well keeps Revert's
    # and Reset's offers (can_revert, restorable) honest about it.
    if (problem := schema.shape_problem(normalized, tree)) is not None:
        raise UpgradeFailed(f"the upgrade left the settings damaged ({problem})")
    return normalized


def old_record_ids(
    manifest: Manifest, document: dict, version: int, collections: Iterable[str]
) -> dict[str, list]:
    """The records an upgrade of a ``version`` document must keep: those
    of exactly the collections its revision recorded when it was written
    (``ConfigRevision.collections``), never guessed from a list's shape.

    A recorded collection keeps counting when the current schema no longer
    has it, or now holds that key as another kind of field, unless the
    manifest's ``dropped_collections`` acknowledges its removal for a
    document this old. A list that was never recorded as a collection
    (such as union variants with their own ``id``) never counts.
    """
    keep = [
        key
        for key in collections
        if not version < manifest.dropped_collections.get(key, 0)
    ]
    return schema.ids_in(document, keep)


def run_upgrades(
    manifest: Manifest,
    tree: schema.Node,
    document: dict,
    version: int,
    collections: Iterable[str],
    scope: str | None = None,
) -> dict:
    """Run the upgrade functions from ``version`` to ``config_version`` on a
    copy of ``document``, without validating the result. ``collections``
    are the collection keys its revision recorded.

    Raises ``UpgradeFailed`` with a plain reason when one fails or returns
    something else than a document, when the document is from a newer
    version, when a collection comes back malformed, or when the upgrade
    functions did not keep exactly the records before (``old_record_ids``
    and ``schema.record_problem``): ids must survive upgrades. Nothing
    from the document or the failing function's exception reaches the
    reason or the log, which name only the module and the versions.

    ``scope`` (one current collection) limits the malformed and identity
    checks to that collection, for a record revert, which takes only one
    record from the result: nothing else in the old document can block
    it, though the upgrade functions failing still does. A database error
    inside an upgrade function is not the module's failure: it propagates.
    """
    if version > manifest.config_version:
        raise UpgradeFailed("it was saved by a newer version of Sync")
    document = copy.deepcopy(document)
    keys = list(collections) if scope is None else [scope]
    current = schema.collections(tree)
    if scope is not None:
        current = {scope: current[scope]}
    before = old_record_ids(manifest, document, version, keys)
    for step in range(version, manifest.config_version):
        try:
            document = manifest.upgrades[step](document)
        except DatabaseError:
            raise
        except Exception as error:
            log.error(
                "Module %s: the upgrade from configuration version %s failed (%s)",
                manifest.name,
                step,
                type(error).__name__,
            )
            raise UpgradeFailed(
                f"the upgrade from configuration version {step} failed"
            ) from None
        if not isinstance(document, dict):
            raise UpgradeFailed(
                f"the upgrade from configuration version {step} returned no document"
            )
    for collection, node in current.items():
        items = schema.fields_of(document).get(collection, [])
        if not isinstance(items, list) or not all(
            isinstance(item, dict) and isinstance(item.get("id"), str) for item in items
        ):
            raise UpgradeFailed(f"the upgrade left {node.title} malformed")
    if schema.record_problem(before, schema.ids_in(document, current)):
        raise UpgradeFailed("the upgrade didn't keep the records' ids")
    return document


@writer
def revert(
    name: str,
    number: int,
    *,
    actor: str,
    base: int,
    record: tuple[str, str] | None = None,
) -> ConfigRevision | None:
    """Restore revision ``number`` as a new revision.

    The revision is upgraded to the current ``config_version`` first, and
    the document it would save is validated; one that cannot be is refused
    with the reason. Without ``record`` the whole document is restored
    (and validated whole), and ``base`` is the revision number the page
    showed (any later save makes it out of date). With
    ``record=(collection, id)`` only that record is restored and every
    other record stays as it is now, so only the upgrade steps run on the
    old document: what is validated is the current document with the old
    record, and nothing else in the old revision can block it. ``base`` is
    then the record's base (``record_base``, which a deleted record has
    too).
    """
    manifest = registry.get(name)
    tree = registry.tree(name)
    if (refusal := can_revert(name, newest(name))) is not None:
        raise refusal
    target = revision_of(name, number)
    if record is not None:
        collection, record_id = record
        collection_of(name, collection)
    try:
        if record is None:
            old = upgrade_document(
                manifest,
                tree,
                target.document,
                target.config_version,
                target.collections,
            )
        else:
            old = run_upgrades(
                manifest,
                tree,
                target.document,
                target.config_version,
                target.collections,
                scope=collection,
            )
    except UpgradeFailed as error:
        raise Refused(
            "unrevertable", f"Revision {number} can't be restored: {error}."
        ) from None
    except Invalid as error:
        raise failing_checks(number, error, tree) from None
    if record is not None:
        old_index, old_record = find(old, collection, record_id)
        if old_record is None:
            raise Refused(
                "unrevertable",
                f"Revision {number} can't be restored here: this didn't exist then.",
            )

    def apply(document, latest):
        """Take the whole old document, or only the one record from it."""
        if record is None:
            if latest.number != base:
                raise OutOfDate(latest.actor, latest.at)
            result = old
        else:
            require_base(name, record_id, base)
            restore(document, tree, record_id, collection, old_index, old_record)
            result = document
        try:
            return validate(name, result)
        except Invalid as error:
            raise failing_checks(number, error, tree) from None

    summary = f"Reverted to revision {number}"
    if record is not None:
        node = collection_of(name, collection)
        summary += f" for {schema.label(old_record, node)}"
    return write(name, apply, actor=actor, kind="revert", summary=summary)


def failing_checks(number: int, error: Invalid, tree: schema.Node) -> Refused:
    """The refusal of a revert whose result fails the current checks,
    naming the first problem by its field's title."""
    where, words = next(iter(error.errors.items()))
    return Refused(
        "unrevertable",
        f"Revision {number} can't be restored: it doesn't pass the current "
        f"checks ({schema.titled(where, tree, error.document)}: {words})",
    )


# ---- Repairing damaged config ---------------------------------------------


def defaults(name: str) -> dict | None:
    """Module ``name``'s defaults as a document that passes today's checks,
    or ``None`` when they don't (a model validator that needs a value the
    defaults leave empty): then Reset is not offered."""
    manifest = registry.get(name)
    try:
        return validate(name, manifest.config_model().model_dump(mode="json"))
    except (ValidationError, Invalid):
        return None


@writer
def reset(name: str, *, actor: str, base: int) -> ConfigRevision | None:
    """Replace the whole config with the module's defaults, as a new
    revision of kind "reset" (audited as module.config.reset): every
    record and setting goes, which the page's confirmation names. The
    repair for damaged config, and only for it (``can_reset``); Revert can
    bring an earlier revision back afterwards. Refused as out of date when
    any revision was saved after ``base``, the one the page showed."""

    def apply(document, latest):
        """The defaults, once the page is known current and Reset is
        allowed on what it holds (``can_reset``)."""
        if latest.number != base:
            raise OutOfDate(latest.actor, latest.at)
        if (refusal := can_reset(name, latest)) is not None:
            raise refusal
        return defaults(name)

    return write(
        name,
        apply,
        actor=actor,
        kind="reset",
        summary="Reset to the module's defaults",
    )


# Each action a page offers has one predicate here, which the page uses to
# show it available or unavailable with the reason (UI-R-013) and storage
# uses to refuse it, so the two never disagree. Each returns the refusal,
# or None when the action is allowed.

NOT_DAMAGED = (
    "Not reset: this module's stored settings aren't damaged. Change them on "
    "its page, or revert to an earlier revision, instead."
)
UNRESETTABLE = (
    "Not reset: this module's defaults don't pass the current checks, so its "
    "settings can't be reset to them."
)
DAMAGED_ON = (
    "This module's stored settings are damaged. Revert or reset them before "
    "turning it on."
)


def can_change(name: str, revision: ConfigRevision) -> Refused | None:
    """Whether a change that isn't a repair (a save, Add, Duplicate, a
    bulk change) can be made to module ``name``'s config as of its newest
    ``revision``: not while it isn't upgraded, nor while its shape is
    damaged (only a Revert or Reset repairs that). ``write`` refuses every
    such change with it, and the pages show Add and Duplicate unavailable
    with its reason."""
    manifest = registry.get(name)
    if (refusal := upgrade_problem(manifest, revision)) is not None:
        return refusal
    if (problem := structurally_sound(manifest, revision.document)) is not None:
        return damaged(problem)
    return None


def can_revert(name: str, revision: ConfigRevision) -> Refused | None:
    """Whether a revert (of the module or of one record) can be made on
    module ``name`` as of its newest ``revision``: not while that revision
    isn't upgraded. Damaged config can be reverted: that is its repair."""
    return upgrade_problem(registry.get(name), revision)


def can_reset(name: str, revision: ConfigRevision) -> Refused | None:
    """Whether module ``name``'s config, as of its newest ``revision``, can
    be reset to its defaults: only when it is upgraded and damaged (Reset
    repairs damage, and is never a way to wipe healthy config), and the
    defaults pass today's checks."""
    manifest = registry.get(name)
    if (refusal := upgrade_problem(manifest, revision)) is not None:
        return refusal
    if structurally_sound(manifest, revision.document) is None:
        return Refused("not_damaged", NOT_DAMAGED)
    if defaults(name) is None:
        return Refused("unresettable", UNRESETTABLE)
    return None


# Why a module that another needs can't be turned on, by the code of its refusal.
NEED_REFUSED = {
    "damaged": "its stored settings are damaged",
    "not_upgraded": "its settings haven't been upgraded to this version of Sync",
}


def can_enable(name: str) -> Refused | None:
    """Whether module ``name`` can be turned on now, with what it needs: not
    while its own config can't be used (``usable``), or that of a module that
    it needs and that is off."""
    if (refusal := usable(name)) is not None:
        return refusal
    for each in needs.off(name):
        if (refusal := usable(each.name)) is not None:
            return Refused(
                "need_refused",
                f"{registry.get(name).title} needs {each.title}, which can't be "
                f"turned on: {NEED_REFUSED[refusal.code]}.",
            )
    return None


def usable(name: str) -> Refused | None:
    """Whether module ``name`` could run with its config: not while the newest
    isn't upgraded or is damaged. A recorded
    upgrade failure is no reason here: turning on retries the upgrade
    first (``set_module_enabled``), which clears it or refuses. Turning
    off is always allowed. Reads only: a module with no revision yet starts
    from defaults, which pass."""
    manifest = registry.get(name)
    state = ModuleState.objects.filter(module=name).first()
    if state is not None and state.upgrade_error:
        return None
    revision = ConfigRevision.objects.filter(module=name).first()
    if revision is None:
        return None
    if (refusal := upgrade_problem(manifest, revision)) is not None:
        return refusal
    if structurally_sound(manifest, revision.document) is not None:
        return Refused("damaged", DAMAGED_ON)
    return None


# restorable()'s answers, per module: (key, answer). Revisions are never
# changed once saved, so the answer holds while the newest revision and
# the code judging the older ones (restorable_key) stay the same; any
# write here drops it anyway (write()).
RESTORABLE: dict[str, tuple[tuple, int | None]] = {}


def code_identity(function) -> tuple:
    """What identifies a function's code across calls: its name and, when
    it has one, a hash of its compiled code."""
    code = getattr(function, "__code__", None)
    return (
        getattr(function, "__module__", None),
        getattr(function, "__qualname__", repr(function)),
        hash(code.co_code) if code is not None else id(function),
    )


def restorable_key(manifest: Manifest, latest: ConfigRevision | None) -> tuple:
    """What restorable()'s answer for a module depends on: its newest
    revision (by id, number and time: a test database may reuse a number)
    and the code that judges the older ones: the config version, the
    upgrade functions and the model."""
    model = manifest.config_model
    return (
        (latest.pk, latest.number, latest.at) if latest else None,
        manifest.config_version,
        tuple(
            (step, code_identity(function))
            for step, function in sorted(manifest.upgrades.items())
        ),
        (model.__module__, model.__qualname__, id(model)),
    )


def restorable(name: str) -> int | None:
    """The newest revision before the current one that a whole Revert
    could restore (it upgrades and passes today's checks), or ``None``.
    Read only for damaged config, to name its repair.

    Every page of a damaged module asks, and the answer may mean upgrading
    and validating its whole history, so it is kept per process until the
    module's newest revision or its code changes (``restorable_key``)."""
    manifest = registry.get(name)
    key = restorable_key(manifest, ConfigRevision.objects.filter(module=name).first())
    cached = RESTORABLE.get(name)
    if cached is not None and cached[0] == key:
        return cached[1]
    answer = find_restorable(manifest)
    RESTORABLE[name] = (key, answer)
    return answer


def find_restorable(manifest: Manifest) -> int | None:
    """``restorable``'s answer, worked out: each older revision, newest
    first, until one upgrades and passes today's checks."""
    tree = registry.tree(manifest.name)
    revisions = ConfigRevision.objects.filter(module=manifest.name)[1:]
    for revision in revisions.iterator():
        try:
            upgrade_document(
                manifest,
                tree,
                revision.document,
                revision.config_version,
                revision.collections,
            )
        except (UpgradeFailed, Invalid):
            continue
        return revision.number
    return None


# ---- The module itself -----------------------------------------------------


def is_enabled(name: str) -> bool:
    """Whether module ``name`` is on (a module starts off)."""
    return ModuleState.objects.filter(module=name, enabled=True).exists()


def unasked(name: str, on: bool, told: Collection[str]) -> list[Manifest]:
    """The other modules that turning ``name`` on or off concerns: those that
    it needs and that are off, which go on with it, or those that are on and
    need it. Raises ``Ask`` if one isn't among those the person was ``told``
    of. One that is off already concerns nobody. One that is on already may
    still need others: somebody turned them off since the person was asked."""
    if not on and not is_enabled(name):
        return []
    others = needs.off(name) if on else needs.using(name)
    if any(each.name not in told for each in others):
        raise Ask(name, on, others)
    return others


@dataclass(frozen=True)
class Switched:
    """What turning a module on or off did: the modules it really ``changed``,
    in order, none that was so already. ``upgraded`` says whether a retried
    upgrade was saved as a new revision of the module itself: a page showing its
    settings then shows what is no longer stored."""

    changed: tuple[Manifest, ...]
    upgraded: bool


def set_module_enabled(
    name: str, on: bool, *, actor: str, told: Collection[str] = ()
) -> Switched:
    """Turn a module on or off; audited. Refused during maintenance.

    Turning one on turns on what it needs as well, in one transaction, so
    either all are on or nothing has changed. One that others need can be
    turned off, and they stay on. In both cases the others must be among those
    the person was ``told`` of, or ``Ask`` is raised (``unasked``).

    Turning on a module with a recorded upgrade failure first retries its
    upgrade (``retry_upgrade``), and is refused, naming the failure, when
    it still fails; then turning on is refused for the reason
    ``can_enable`` gives (config not upgraded, or damaged), the same one
    the switch shows beforehand. Turning off is always allowed.
    """
    if maintenance.active():
        raise Refused("maintenance", maintenance.refusal_text())
    manifest = registry.get(name)
    upgraded = False
    others = unasked(name, on, told)
    if on:
        before = newest_number(name)
        for each in [*others, manifest]:
            if (reason := retry_upgrade(each, actor)) is not None:
                who = "This module" if each is manifest else each.title
                raise Refused(
                    "upgrade_failed",
                    f"{who} can't be turned on: its configuration upgrade "
                    f"still fails ({reason}).",
                )
        upgraded = newest_number(name) != before
    changed = []
    with transaction.atomic():
        others = unasked(name, on, told)  # as it is now that nothing else writes
        if on and (refusal := can_enable(name)) is not None:
            raise refusal
        for each in [*(others if on else []), manifest]:
            state, _ = ModuleState.objects.get_or_create(module=each.name)
            if state.enabled != on:
                state.enabled = on
                state.save(update_fields=["enabled"])
                audit.record(
                    "module.enable" if on else "module.disable",
                    actor=actor,
                    target=each.name,
                    module=each.name,
                )
                changed.append(each)
    return Switched(tuple(changed), upgraded)


def newest_number(name: str) -> int | None:
    """The number of module ``name``'s newest revision (None before any)."""
    return (
        ConfigRevision.objects.filter(module=name)
        .values_list("number", flat=True)
        .first()
    )


def retry_upgrade(manifest: Manifest, actor: str) -> str | None:
    """Retry the upgrade of a module with a recorded failure; return why it
    still fails, or None (also when no failure is recorded).

    On success the upgrade is saved as a system revision and the failure
    is cleared; on failure the new reason is recorded and audited (the
    administrator trying is told directly, so nothing is sent).
    """
    from . import upgrades  # upgrades imports this module

    state = ModuleState.objects.filter(module=manifest.name).first()
    if state is None or not state.upgrade_error:
        return None
    reason = upgrades.attempt(manifest)
    if reason is None:
        upgrades.clear(manifest.name)
        return None
    ModuleState.objects.filter(module=manifest.name).update(upgrade_error=reason)
    audit.record(
        "module.config.upgrade",
        actor=actor,
        target=manifest.name,
        outcome="failed",
        details={"reason": reason, "retried": True},
        module=manifest.name,
    )
    return reason


class StateStore:
    """Each module's key-value state store: operational state that is not
    config (for example the date a report was last sent). Values are JSON."""

    def get(self, name: str, key: str, default=None):
        """The value stored under ``key`` for module ``name``, else ``default``."""
        registry.get(name)
        entry = StateEntry.objects.filter(module=name, key=key).first()
        return default if entry is None else entry.value

    def set(self, name: str, key: str, value) -> None:
        """Store ``value`` under ``key`` for module ``name``. ``None`` is
        stored as JSON null (a plain ``None`` would be SQL NULL, which the
        column refuses), so ``get`` returns it rather than the default."""
        registry.get(name)
        stored = Value(None, output_field=JSONField()) if value is None else value
        StateEntry.objects.update_or_create(
            module=name, key=key, defaults={"value": stored}
        )

    def delete(self, name: str, key: str) -> None:
        """Forget ``key`` for module ``name``, if it was set."""
        registry.get(name)
        StateEntry.objects.filter(module=name, key=key).delete()

    def keys(self, name: str) -> list[str]:
        """Module ``name``'s keys, in order."""
        registry.get(name)
        found = StateEntry.objects.filter(module=name).order_by("key")
        return list(found.values_list("key", flat=True))

    def size(self, name: str, without: Iterable[str] = ()) -> int:
        """What module ``name``'s keys and values take, in characters, but for
        those of the keys ``without``. Django writes JSON as ASCII, so a
        value's characters are its bytes."""
        value = Length(Cast("value", TextField()))
        found = StateEntry.objects.filter(module=name).exclude(key__in=list(without))
        return found.aggregate(size=Sum(Length("key") + value))["size"] or 0


state = StateStore()
