"""What is said when something that config refers to can't be found (modules
spec, Missing references; #2217).

* ``described`` names missing entities and the rules that use them, for the
  reason of a step that failed because of one (``jobs.missing``).
* ``tell`` sends the administrators one message when a service first stops
  showing entities that config uses. ``names.saw`` calls it.

Both name only what the administrator chose: a rule as the pages do, and an
entity with its ID and last name.
"""

import logging
from collections.abc import Collection, Iterable, Mapping

from parishkit.sync import notify

from . import names, references, registry, schema, storage
from .models import ConfigRevision
from .references import Use

# The most entities that one text names, and the most rules for each of them.
NAMED = 5
USERS = 3
# The longest name or ID in such a text: a run's reason has a limit of its own.
LONGEST = 80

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


def described(used: Mapping[Use, Collection[str]], *, named: bool = True) -> str:
    """A sentence or two for each missing entity: what it is, where it is
    missing, and what uses it (``used``, by entity). Without its name unless
    ``named``: that is in the database."""
    found = []
    for use, title in titles(list(used)[:NAMED], named=named).items():
        text = f"{title} is {names.words(use.kind)}."
        if used[use]:
            text += f" It is used by {listed(used[use], USERS)}."
        found.append(text)
    if len(used) > NAMED:
        found.append(f"And {len(used) - NAMED} more can't be found.")
    return " ".join(found)


def in_use(uses: Iterable[Use]) -> dict[Use, list[str]]:
    """Those of ``uses`` that a module's newest config refers to, each with
    what does. What only older revisions hold is left out."""
    uses = list(uses)
    found: dict[Use, list[str]] = {}
    for manifest in registry.all():
        tree = registry.tree(manifest.name)
        kinds = schema.reference_kinds(tree)
        asked = [use for use in uses if use.kind in kinds]
        newest = ConfigRevision.objects.filter(module=manifest.name)
        if not asked or (revision := newest.first()) is None:
            continue
        for use in asked:
            for user in users(revision.document, tree, use):
                found.setdefault(use, []).append(f"{user} ({manifest.title})")
    return found


def tell(uses: Iterable[Use]) -> None:
    """Tell the administrators of entities that a service has just stopped
    showing, if config uses them: one message for all of one answer, as an
    account that loses its access loses them together."""
    if not (used := in_use(uses)):
        return
    if len(used) == 1:
        subject = f"{titles(used)[next(iter(used))]} can't be found"
    else:
        subject = f"{len(used)} things that Sync's settings use can't be found"
    notify.send(logging.WARNING, subject, f"{described(used)} {AFTER}")
