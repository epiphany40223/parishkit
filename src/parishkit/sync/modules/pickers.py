"""Choosing an upstream entity by name (modules spec, "Pickers"; Sync UI
spec, "Entity picker"; #2217).

A field that holds one reference has a picker where Sync can list its kind
(``lookups.LISTERS``). Its panel asks for the list when it opens
(``of_list``), and for one entity that isn't on it by its ID (``of_one``).

Each entry on the page carries a ``proof``: its ID, its name and when the
service was asked, signed by Sync. The form sends the chosen one's back, so a
save knows that the service really showed the entity, and what it is called,
however long the person took and even after a restart. An ID that no proof
comes with, and that no config ever held, isn't saved (``unknown``).
"""

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from typing import NamedTuple

from django.core import signing
from django.urls import reverse
from pydantic import TypeAdapter, ValidationError

from parishkit.sync.secrets import slots

from . import forms, lookups, names, references, schema, table
from .manifest import Manifest

SALT = "parishkit.sync.reference"
# A proof's input is named so, with its field's place in the form
# (``forms.Field.key``): outside the config's own names.
PROOF_PREFIX = "pick:"
AGAIN = "Choose it again: Sync can't tell that it exists."
NO_ID = "Enter the whole ID."
# Where a person finds the ID of an entity that isn't on the list.
WHERE_IDS = {
    "calendar": "Google Calendar shows it in that calendar's settings, under "
    "“Integrate calendar”.",
}
IDS = {
    int: TypeAdapter(references.NumberId),
    str: TypeAdapter(references.TextId),
}


class Pick(NamedTuple):
    """An entity that a service showed when it was ``asked``."""

    use: references.Use
    found: names.Found
    asked: datetime


def proof(module: str, pick: Pick) -> str:
    """What the page carries of an entry, signed. It holds for ``module``
    alone, as another one's credential may not show the entity."""
    said = [module, *pick.use, *pick.found, pick.asked.isoformat()]
    return signing.dumps(said, salt=SALT)


def read_proof(module: str, text: str) -> Pick | None:
    """The entry that ``proof`` made ``text`` of, or ``None``. However old it
    is: its name then never hides a newer one (``names.saw``)."""
    try:
        owner, kind, entity_id, *found, asked = signing.loads(text, salt=SALT)
    except signing.BadSignature:
        return None
    if owner != module:
        return None
    use = references.Use(kind, entity_id)
    return Pick(use, names.Found(*found), datetime.fromisoformat(asked))


def sent(module: str, post) -> dict[references.Use, tuple[Pick, str]]:
    """The entries whose proof a form of ``module`` sent, with the proof
    itself. One that stands for another entity than its field's is no proof
    of that one: they are found by kind and ID."""
    texts = [post.get(name) for name in post if name.startswith(PROOF_PREFIX)]
    picks = [(read_proof(module, text), text) for text in texts if text]
    return {pick.use: (pick, text) for pick, text in picks if pick}


def unknown(node: schema.Node, part: dict, keys: dict, picks: Mapping) -> dict:
    """The fields of a submitted ``part`` whose ID nobody ever looked up, by
    their place in it, with the words for each: one chosen neither on the
    page nor in any config before (``names.rows_of``, which has a row for
    each of those)."""
    uses = {
        use
        for use in schema.references_in(part, node)
        if use.kind in lookups.LISTERS and use not in picks
    }
    new = uses - names.rows_of(uses).keys()
    if not new:
        return {}
    found = forms.flat(forms.fields(node, part, keys=keys)).values()
    return {
        item.path: AGAIN
        for item in found
        if forms.has_picker(item.node)
        and not item.note
        and item.stored
        and references.Use(item.node.reference, item.stored) in new
    }


def remember(node: schema.Node, part: dict, picks: Mapping) -> None:
    """After a save: store what the service calls the entities chosen on the
    page, as of when it was asked, so that no page shows a bare ID."""
    for use in set(schema.references_in(part, node)) & picks.keys():
        pick, _ = picks[use]
        names.saw(use.kind, {use.id: pick.found}, asked=pick.asked, complete=False)


def typed(kind: str, text: str):
    """The ID that a person typed, in its kind's own type, or ``None``."""
    wanted = references.KINDS[kind].id_type
    text = text.strip()
    try:
        value = int(text) if wanted is int else text
        return IDS[wanted].validate_python(value)
    except (ValueError, ValidationError):
        return None


def of_list(name: str, kind: str, mark: str, credential: Callable[[], str]):
    """The lookup of all there is of ``kind``: the one that is out, the one
    whose answer is still held, or a new one. ``mark`` is the credential's
    (``slots.version``): what another one showed is not this one's list."""
    return lookups.start(
        name, kind, None, credential, about=f"list:{mark}", again=lookups.SOON
    )


def of_one(name: str, kind: str, mark: str, credential, entity_id):
    """The lookup of one entity, by the ID that a person typed."""
    about = f"one:{mark}:{names.key_of(kind, entity_id)}"
    return lookups.start(
        name, kind, [entity_id], credential, about=about, again=lookups.SOON
    )


def slot_of(owner: str, name: str) -> dict:
    """The credential in a slot that a lookup needs: what it is called,
    where it is chosen, and why it can't be used now ("" when it can)."""
    label = slots.declared(owner, name).label
    state = slots.status(owner, name).state
    reason = ""
    if state == slots.NOT_SET:
        reason = f"Choose the {label} credential first."
    elif state not in (slots.VALID, slots.EXPIRING_SOON):
        reason = f"The {label} credential can't be used now."
    return {"label": label, "url": slots.binding_url(owner, name), "reason": reason}


def lines(use: references.Use, name: str, detail: str) -> dict:
    """An entity's ``name`` and, under it, what tells two of a name apart:
    its ``detail``, else its ID. One without a name shows its ID alone."""
    if not name:
        return {"name": references.numbered(use), "detail": detail}
    return {"name": name, "detail": detail or str(use.id)}


def entries(answer: lookups.Answer, lookup: lookups.Lookup) -> list[dict]:
    """What a finished lookup found, by name, as the panel lists it."""
    shown = []
    for entity_id, found in answer.found.items():
        if typed(lookup.kind, str(entity_id)) != entity_id:
            continue  # it couldn't be stored
        use = references.Use(lookup.kind, entity_id)
        found = names.Found(names.plain(found.name), names.plain(found.detail))
        shown.append(
            {
                "id": entity_id,
                **lines(use, found.name, found.detail),
                "proof": proof(lookup.module, Pick(use, found, lookup.asked)),
            }
        )
    return sorted(shown, key=lambda each: (each["name"].casefold(), str(each["id"])))


def state(kind: str, lookup: lookups.Lookup | None) -> dict:
    """How a picker's lookup stands: its ``state``, the ``words`` for the
    panel's line, and once it is done the ``entries`` it found. One that this
    process doesn't know, or whose answer is no longer held, was
    interrupted."""
    where = references.KINDS[kind].where
    title = references.KINDS[kind].title.lower()
    if lookup is not None and not lookup.over:
        one = lookup.about.startswith("one:")
        words = f"Asking {where}…" if one else f"Loading {title}s from {where}…"
        return {"state": lookups.RUNNING, "words": words, "entries": []}
    if lookup is not None and lookup.state == lookups.FAILED:
        return {"state": lookups.FAILED, "words": lookup.words, "entries": []}
    answer = lookup.answer if lookup else None
    if answer is None:
        words = lookups.INTERRUPTED
        return {"state": lookups.FAILED, "words": words, "entries": []}
    if answer.unsure:
        words = f"{where} gave no clear answer. Try again later."
        return {"state": lookups.FAILED, "words": words, "entries": []}
    if answer.gone:
        words = (
            f"{where} shows no {title} with this ID to the account Sync uses. "
            "Check the ID, and that it is shared with the account."
        )
        return {"state": lookups.FAILED, "words": words, "entries": []}
    return {"state": lookups.DONE, "words": "", "entries": entries(answer, lookup)}


def dress(found: Iterable[forms.Field], manifest: Manifest, picks: Mapping) -> None:
    """Give a form's reference fields, in variants that aren't chosen too,
    what only the page knows: the credential a picker needs, what a refused
    form had chosen, and what Sync can no longer find."""
    fields = [item for item in forms.every(found) if forms.is_reference(item.node)]
    held = [list(schema.references_in(item.stored, item.node)) for item in fields]
    uses = {use for each in held for use in each}
    rows = names.rows_of(uses)
    # Each credential's state is asked for once: that opens it.
    used = {
        slot
        for item in fields
        if forms.has_picker(item.node)
        for slot in lookups.kinds_for(manifest, item.node)
    }
    credentials = {kind: slot_of(owner, name) for kind, owner, name in used}
    for item, mine in zip(fields, held, strict=True):
        gone = [
            use
            for use in mine
            if use in rows and rows[use].missing_since and use not in picks
        ]
        if gone and item.node.kind == "reference":
            words = names.words(item.node.reference)  # its name stands above
            item.missing = f"{words[0].upper()}{words[1:]}."
        elif gone:
            item.missing = table.missing_words(gone, mine)
        if item.note or not forms.has_picker(item.node):
            continue
        kind = item.node.reference
        item.slot = {
            **credentials[kind],
            "ids": WHERE_IDS.get(kind, ""),
            "action": reverse("sync:reference-choices", args=[manifest.name]),
        }
        for use in mine:
            known = rows.get(use) or names.Found("")
            if use in picks:
                pick, item.proof = picks[use]
                known = pick.found
            shown = lines(use, known.name, known.detail)
            item.summary, item.detail = shown["name"], shown["detail"]
