"""What is said when something that config refers to can't be found (modules
spec, Missing references; #2217).

* ``described`` names missing entities and the rules that use them, for the
  reason of a step that failed because of one (``jobs.missing``).
* ``tell`` sends the administrators one message about entities that config
  uses and that a service no longer shows. ``names.saw`` calls it.
* ``standing`` says what is missing now, for as long as it is.

Both name only what the administrator chose: a rule as the pages do, and an
entity with its ID and last name.
"""

import logging
import threading
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from datetime import datetime
from functools import partial

from django.utils import timezone

from parishkit.sync import notify

from . import names, references, registry, schema, storage
from .manifest import Manifest
from .models import ConfigRevision, EntityName
from .references import Use

# The most entities that one text names, and the most rules for each of them.
NAMED = 5
USERS = 3
# The longest name or ID in such a text: a run's reason has a limit of its own.
LONGEST = 80
_telling = threading.Lock()  # held by the thread that tells the administrators

AFTER = (
    "As long as something it uses can't be found, a rule fails and removes "
    "nothing. Choose something else there, unless Sync finds it again. Sync "
    "sends no other message about this."
)


def cut(text: str) -> str:
    """A name or an ID on one line, shortened if it is very long."""
    text = names.plain(text)
    return text if len(text) <= LONGEST else text[: LONGEST - 1] + "…"


def titles(uses: Iterable[Use], *, named: bool = True) -> dict[Use, str]:
    """Each of ``uses`` by its kind and ID and, if ``named``, the last name
    it had: "Ministry 4417 ('Lectors')"."""
    uses = list(uses)
    known = names.current(uses) if named else {}
    found = {}
    for use in uses:
        title = f"{references.KINDS[use.kind].title} {cut(str(use.id))}"
        found[use] = f"{title} ('{cut(known[use])}')" if use in known else title
    return found


def users(
    document, tree: schema.Node, wanted: Use, record: str | None = None
) -> list[str]:
    """What in a module's ``document`` refers to ``wanted``: each record, as
    "rule 'Choir'", and "the module's settings". Only the record with the id
    ``record``, if one is given."""
    key = names.key_of(*wanted)

    def holds(value, node: schema.Node) -> bool:
        """Whether a part of the document refers to it."""
        return any(
            use.kind == wanted.kind and names.key_of(*use) == key
            for use in schema.references_in(value, node)
        )

    found = []
    for child in tree.children:
        if child.kind != "collection":
            value = schema.fields_of(document).get(child.name)
            if "the module's settings" not in found and holds(value, child):
                found.append("the module's settings")
            continue
        for item in storage.items_of(document, child.name):
            if record is not None and schema.id_of(item) != record:
                continue
            if holds(item, child.item):
                found.append(called(item, child))
    return found


def called(record: dict, node: schema.Node) -> str:
    """A record in the middle of a sentence: "rule 'Choir'"."""
    title, label = node.item.title, schema.label(record, node)
    # ``label`` has the kind of record in it when nothing names the record.
    if label.startswith((f"{title} '", f"a {title.lower()} ")):
        return cut(label[0].lower() + label[1:])
    return f"{title.lower()} '{cut(label)}'"


def listed(parts: Collection[str], most: int) -> str:
    """The first ``most`` of ``parts``, and how many more there are."""
    shown = ", ".join(list(parts)[:most])
    more = len(parts) - most
    return f"{shown} and {more} more" if more > 0 else shown


def described(
    uses: Sequence[Use],
    used_by: Callable[[Use], Collection[str]],
    *,
    why: Mapping[Use, str] | None = None,
    named: bool = True,
) -> str:
    """A sentence or two for each missing entity: what it is, where it is
    missing, and what uses it (``used_by``, asked only of those that are
    named). ``why`` has other words for one that is there and can't be used.
    Without its name unless ``named``: that is in the database."""
    why = why or {}
    found = []
    for use, title in titles(uses[:NAMED], named=named).items():
        text = f"{title} {why.get(use) or f'is {names.words(use.kind)}'}."
        if users := used_by(use):
            text += f" It is used by {listed(users, USERS)}."
        found.append(text)
    if len(uses) > NAMED:
        verb = "used" if any(why.get(use) for use in uses[NAMED:]) else "found"
        found.append(f"And {len(uses) - NAMED} more can't be {verb}.")
    return " ".join(found)


def newest(kind: str) -> list[tuple[Manifest, schema.Node, dict]]:
    """The newest config of each module that can refer to a ``kind``, with the
    module and its tree. What only older revisions hold is in no use."""
    found = []
    for manifest in registry.all():
        tree = registry.tree(manifest.name)
        if kind in schema.reference_kinds(tree):
            revision = ConfigRevision.objects.filter(module=manifest.name).first()
            if revision is not None:
                found.append((manifest, tree, revision.document))
    return found


def in_use(kinds: Iterable[str]) -> set[Use]:
    """All of ``kinds`` that the modules' newest configs refer to."""
    return {
        use
        for kind in kinds
        for _, tree, document in newest(kind)
        for use in schema.references_in(document, tree)
        if use.kind == kind
    }


def without_off(document: dict, tree: schema.Node) -> dict:
    """A module's document without the records that are turned off: no job
    runs them, so nothing that they use is in the way."""
    kept = dict(document)
    for name, node in schema.collections(tree).items():
        if node.item.child("enabled"):
            kept[name] = [
                item
                for item in storage.items_of(document, name)
                if not storage.enabled_is(item, False)
            ]
    return kept


def standing() -> list[tuple[Manifest, str]]:
    """Each module whose newest config uses anything that is missing now, with
    what and who uses it in words (``described``), for the Dashboard. What is
    turned off doesn't count."""
    found = []
    for manifest in registry.all():
        tree = registry.tree(manifest.name)
        if not schema.reference_kinds(tree):
            continue
        revision = ConfigRevision.objects.filter(module=manifest.name).first()
        document = without_off(revision.document, tree) if revision else {}
        uses = list(dict.fromkeys(schema.references_in(document, tree)))
        checked = references.broken(uses)
        if gone := [use for use in uses if checked and use in checked.missing]:
            used_by = partial(users, document, tree)
            found.append((manifest, described(gone, used_by)))
    return found


def tell(kind: str) -> None:
    """Tell the administrators of each entity of ``kind`` that is missing, in
    use, and that they weren't told of yet: one message for all of them, as an
    account that loses its access loses them together.

    ``told_at`` is stored once the message is handed over. If Sync stops
    between the two, the next answer makes the message again: it may come
    twice, but is never lost. Two threads never send the same one.
    """
    with _telling:
        rows = EntityName.objects.filter(kind=kind, told_at=None)
        rows = list(rows.exclude(missing_since=None).order_by("pk"))
        documents = newest(kind) if rows else []
        held = {
            names.key_of(*use)
            for _, tree, document in documents
            for use in schema.references_in(document, tree)
            if use.kind == kind
        }
        if not (rows := [row for row in rows if row.key in held]):
            return

        def used_by(use: Use) -> list[str]:
            """What refers to it, each with its module."""
            return [
                f"{user} ({manifest.title})"
                for manifest, tree, document in documents
                for user in users(document, tree, use)
            ]

        id_type = references.KINDS[kind].id_type
        uses = [Use(kind, id_type(row.key)) for row in rows]
        if len(uses) == 1:
            subject = f"{titles(uses)[uses[0]]} can't be found"
        else:
            subject = f"{len(uses)} things that Sync's settings use can't be found"
        notify.send(logging.WARNING, subject, f"{described(uses, used_by)} {AFTER}")
        now = timezone.now()
        by_time: dict[datetime, list[int]] = {}
        for row in rows:
            by_time.setdefault(row.missing_since, []).append(row.pk)
        for since, pks in by_time.items():
            # Not one that was found meanwhile: if it goes missing again, that
            # is another message.
            found = EntityName.objects.filter(pk__in=pks, missing_since=since)
            found.update(told_at=now)
