"""Choosing an upstream entity by name (modules spec, "Pickers"; Sync UI
spec, "Entity picker"; #2217).

A field that holds one reference has a picker where Sync can list its kind
(``lookups.LISTERS``). Its panel asks for the list when it opens
(``of_list``), and for one entity that isn't on it by its ID (``of_one``).

Each entry on the page carries a ``proof``: its ID, its name and when the
service was asked, signed by Sync. The form sends the chosen one's back, so a
save knows that the service really showed the entity, and what it is called,
however long the person took and even after a restart. An ID that no proof
comes with, and that no config ever held, isn't saved (``unknown``). Nor is one
of ParishSoft's that was shown for another organization than the parish's now.
"""

import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import NamedTuple

from django.core import signing
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import salted_hmac
from pydantic import TypeAdapter, ValidationError

from parishkit.sync.secrets import slots

from . import forms, lookups, names, references, schema, table
from .manifest import Manifest

LOGGER = logging.getLogger(__name__)
SALT = "parishkit.sync.reference"
# A proof's input is named so, with its field's place in the form
# (``forms.Field.key``): outside the config's own names.
PROOF_PREFIX = "pick:"
AGAIN = "Choose it again: Sync can't tell that it exists."
ELSEWHERE = "Choose it again: it came from another organization's list."
NO_ID = "Enter the whole ID."
# How long a rename is told beside an entity's new name.
RENAMED = timedelta(days=30)
# What the ID of a kind looks like, and the words for one that doesn't.
# Google takes "primary" for a calendar too, which names another one for each
# account.
SHAPES = {
    "calendar": (
        re.compile(r"[^@\s]+@[^@\s]+"),
        "A calendar's ID looks like an email address, such as "
        "name@example.org. Google Calendar shows it in that calendar's "
        "settings, under “Integrate calendar”.",
    ),
}
# Where a person finds the ID of an entity that isn't on the list. A kind that
# isn't here can't be looked up by its ID: ParishSoft's lists are all there is,
# and its pages don't show the numbers.
WHERE_IDS = {
    "calendar": "Google Calendar shows it in that calendar's settings, under "
    "“Integrate calendar”.",
}
IDS = {
    int: TypeAdapter(references.NumberId),
    str: TypeAdapter(references.TextId),
}


class Pick(NamedTuple):
    """An entity that a service showed when it was ``asked``, and for
    ParishSoft's the number of the organization it was asked for."""

    use: references.Use
    found: names.Found
    asked: datetime
    organization: int | None = None


class Picks(dict):
    """What a form's proofs stand for: by entity, its ``Pick`` and the proof.
    ``refused`` has the same of those shown for another organization."""

    refused: Mapping[references.Use, tuple[Pick, str]] = MappingProxyType({})


def proof(module: str, pick: Pick) -> str:
    """What the page carries of an entry, signed. It holds for ``module``
    alone, as another one's credential may not show the entity, and for its
    organization, as another one's ministry may have the same number."""
    said = [module, *pick.use, *pick.found, pick.asked.isoformat()]
    if pick.organization is not None:
        said.append(pick.organization)
    return signing.dumps(said, salt=SALT)


def read_proof(module: str, text: str) -> Pick | None:
    """The entry that ``proof`` made ``text`` of, or ``None``. However old it
    is: its name then never hides a newer one (``names.saw``)."""
    try:
        said = signing.loads(text, salt=SALT)
    except signing.BadSignature:
        return None
    owner, kind, entity_id, name, detail, asked, *number = said
    if owner != module:
        return None
    use, found = references.Use(kind, entity_id), names.Found(name, detail)
    return Pick(use, found, datetime.fromisoformat(asked), *number)


def sent(module: str, post) -> Picks:
    """The entries whose proof a form of ``module`` sent, with the proof
    itself. One that stands for another entity than its field's is no proof
    of that one: they are found by kind and ID."""
    fields = [post.get(name) for name in post if name.startswith(PROOF_PREFIX)]
    texts = [text for each in fields for text in each.split()]  # one per line
    read = [(read_proof(module, text), text) for text in texts]
    read = [(pick, text) for pick, text in read if pick]
    ours = None
    if any(pick.use.kind in lookups.PARISHSOFT for pick, _ in read):
        ours = lookups.organization()
    picks, refused = Picks(), {}
    for pick, text in read:
        if pick.use.kind in lookups.PARISHSOFT and pick.organization != ours:
            refused[pick.use] = pick, text
        else:
            picks[pick.use] = pick, text
    picks.refused = {use: refused[use] for use in refused.keys() - picks.keys()}
    return picks


def unknown(node: schema.Node, part: dict, keys: dict, picks: Picks) -> dict:
    """The fields of a submitted ``part`` whose ID must be chosen again, by
    their place in it, with the words for each. It is one that nobody ever
    looked up, chosen neither on the page nor in any config before
    (``names.rows_of``, which has a row for each of those). Or it was chosen
    from another organization's list, and then its number may be any other
    entity's here, in an older config too."""
    uses = {
        use
        for use in schema.references_in(part, node)
        if use.kind in lookups.LISTERS and use not in picks
    }
    new = uses - (names.rows_of(uses).keys() - picks.refused.keys())
    if not new:
        return {}
    wrong = {}
    for item in forms.flat(forms.fields(node, part, keys=keys)).values():
        if not forms.has_picker(item.node):
            continue
        mine = schema.references_in(item.stored, item.node)
        mine = [use for use in dict.fromkeys(mine) if use.id and use in new]
        if mine and item.several:
            wrong[item.path] = choose_again(mine, picks)
        elif mine:
            wrong[item.path] = ELSEWHERE if mine[0] in picks.refused else AGAIN
    return wrong


def choose_again(mine: list[references.Use], picks: Picks) -> str:
    """The words for those of a list that must be chosen again. One from
    another organization's list has the name by which the person chose it, and
    may be missing on this list: then only removing it helps."""
    said = []
    if strange := [use for use in mine if use not in picks.refused]:
        which = "; ".join(references.numbered(use) for use in strange[: table.NAMED])
        more = len(strange) - table.NAMED
        which += f" and {more} more" if more > 0 else ""
        they = "it exists" if len(strange) == 1 else "they exist"
        said.append(f"Choose {which} again: Sync can't tell that {they}.")
    if theirs := [use for use in mine if use in picks.refused]:
        named = [
            picks.refused[use][0].found.name or references.numbered(use)
            for use in theirs[: table.NAMED]
        ]
        if (more := len(theirs) - table.NAMED) > 0:
            named.append(f"{more} more")
        *first, last = named
        which = f"{', '.join(first)} and {last}" if first else last
        them, they = ("it", "it") if len(theirs) == 1 else ("them", "they")
        said.append(
            f"Choose {which} again, or remove {them}: {they} came from another "
            "organization's list."
        )
    return " ".join(said)


def remember(node: schema.Node, part: dict, picks: Mapping) -> None:
    """After a save: store what the service calls the entities chosen on the
    page, as of when it was asked, so that no page shows a bare ID.

    The save is done by now, so nothing here may fail it. A proof can be from
    the future, if the server's clock was put back since: it counts as new.
    What came from one list is stored at once, hundreds of names too."""
    now = timezone.now()
    answers: dict[tuple, dict] = {}
    for use in set(schema.references_in(part, node)) & picks.keys():
        pick, _ = picks[use]
        together = answers.setdefault((use.kind, min(pick.asked, now)), {})
        together[use.id] = pick.found
    for (kind, asked), found in answers.items():
        try:
            names.saw(kind, found, asked=asked, complete=False)
        except Exception as error:  # its words could hold a name
            LOGGER.warning(
                "The names of %s %s that were chosen could not be stored (%s). "
                "The choice itself was saved.",
                len(found),
                kind_of(kind, len(found)),
                type(error).__name__,
            )


def kind_of(kind: str, number: int) -> str:
    """What so many entities of ``kind`` are called."""
    known = references.KINDS[kind]
    return known.called if number == 1 else known.several


def typed(kind: str, text: str):
    """The ID that a person typed, in its kind's own type, or ``None`` when
    it can't be one (``no_id`` has the words)."""
    wanted = references.KINDS[kind].id_type
    text = text.strip()
    if kind in SHAPES and not SHAPES[kind][0].fullmatch(text):
        return None
    try:
        value = int(text) if wanted is int else text
        return IDS[wanted].validate_python(value)
    except (ValueError, ValidationError):
        return None


def no_id(kind: str) -> str:
    """The words for what was typed when it can't be an ID of ``kind``."""
    return SHAPES[kind][1] if kind in SHAPES else NO_ID


def of_list(name: str, kind: str, credential: Callable[[], str]):
    """The lookup of all there is of ``kind``: the one that is out, the one
    whose answer is still held, or a new one."""
    return lookups.start(name, kind, None, credential, about="list", again=lookups.SOON)


def of_one(name: str, kind: str, credential, entity_id):
    """The lookup of one entity, by the ID that a person typed."""
    about = f"one:{names.key_of(kind, entity_id)}"
    return lookups.start(
        name, kind, [entity_id], credential, about=about, again=lookups.SOON
    )


def mark_of(source: lookups.Source) -> str:
    """A mark of what a list is asked for with, for the page: picker.js drops
    the rows that came with another one."""
    return salted_hmac(SALT, repr(tuple(source))).hexdigest()[:16]


def called(owner: str, name: str) -> str:
    """What a slot's credential is called where a lookup needs it."""
    if owner == slots.CORE:
        return "ParishSoft key"  # as in Settings, where it is the core's only one
    return f"{slots.declared(owner, name).label} credential"


def slot_of(owner: str, name: str) -> dict:
    """What a lookup needs that is set up elsewhere, the credential in a slot
    above all: why it can't be used now ("" when it can), and the ``link`` to
    where that is mended, with its ``url``. ParishSoft also needs the parish's
    organization (``lookups.organization``)."""
    state = slots.status(owner, name).state
    link, url, reason = called(owner, name), slots.binding_url(owner, name), ""
    if state == slots.NOT_SET:
        reason = f"Choose the {link} first."
    elif state not in (slots.VALID, slots.EXPIRING_SOON):
        reason = f"The {link} can't be used now."
    elif owner == slots.CORE and lookups.organization() is None:
        reason = lookups.NO_ORGANIZATION
        link, url = "ParishSoft in Settings", reverse("sync:settings-parishsoft")
    return {"link": link, "url": url, "reason": reason}


def none_of(kind: str) -> str:
    """The words for a list that came without anything on it."""
    known = references.KINDS[kind]
    if kind in lookups.PARISHSOFT:
        return f"{known.where} has no {known.several} for your parish."
    return f"The account Sync uses has no {known.several} on its list."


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
                "proof": proof(
                    lookup.module,
                    Pick(use, found, lookup.asked, lookup.source.organization),
                ),
            }
        )
    return sorted(shown, key=lambda each: (each["name"].casefold(), str(each["id"])))


def state(
    kind: str, lookup: lookups.Lookup | None, source: lookups.Source, *, one: bool
) -> dict:
    """How a picker's lookup stands: its ``state``, the ``words`` for the
    panel's line, and once it is done the ``entries`` it found. One that this
    process doesn't know, or no longer holds, failed, and so did one that
    asked with something else than the kind's ``source`` now: ``one`` says
    whether it was for one entity."""
    where = references.KINDS[kind].where
    title = references.KINDS[kind].title.lower()
    failed = "The ID couldn't be looked up" if one else "The list couldn't be loaded"
    if lookup is not None and lookup.source != source:
        words = lookups.CHANGED.format(where=where)
        return {"state": lookups.FAILED, "words": words, "entries": []}
    if lookup is not None and not lookup.over:
        several = references.KINDS[kind].several
        words = f"Asking {where}…" if one else f"Loading {several} from {where}…"
        return {"state": lookups.RUNNING, "words": words, "entries": []}
    if lookup is not None and lookup.state == lookups.FAILED:
        words = lookup.words
        if words == lookups.BROKEN:
            words = f"{failed} because of an error in Sync."
        return {"state": lookups.FAILED, "words": words, "entries": []}
    answer = lookup.answer if lookup else None
    if answer is None:
        words = f"{failed}. Try again."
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
    return {
        "state": lookups.DONE,
        "words": "",
        "entries": entries(answer, lookup),
        # A number has room beside its name, and a list of hundreds needs it.
        "brief": references.KINDS[kind].id_type is int,
    }


def chip(use: references.Use, row, picks: Picks) -> dict:
    """One of several references as its field shows it, from its ``row`` of
    the current names, if it has one, or from what was just chosen: its name
    and its second line, that Sync can no longer find it (``missing``), the
    name it had until lately (``was``), and the ``proof`` that came with it. A
    refused one keeps its own, so that a second Save is refused too, and the
    name by which it was chosen: its number may be another entity's here."""
    if use in picks.refused:
        row = None
    pick, text = picks.get(use) or picks.refused.get(use, (None, ""))
    known = pick.found if pick else row or names.Found("")
    return {
        "id": use.id,
        **lines(use, known.name, known.detail),
        "missing": bool(row and row.missing_since and not pick),
        "was": formerly(row, known.name),
        "proof": text,
    }


def formerly(row, name: str) -> str:
    """The name an entity had until it became ``name``, for ``RENAMED``
    after that, or ""."""
    if not row or not row.renamed_at or row.previous_name == name:
        return ""
    lately = timezone.now() - RENAMED < row.renamed_at
    return row.previous_name if lately else ""


def chips(mine: Iterable[references.Use], rows: Mapping, picks: Picks) -> list:
    """The references of a list (``chip``), by name, each entity once
    (``forms.distinct``). Those of one name show their second lines
    (``twin``)."""
    first: dict[str, references.Use] = {}
    for use in mine:
        first.setdefault(names.key_of(*use), use)
    found = [chip(use, rows.get(use), picks) for use in first.values()]
    bearers = Counter(each["name"] for each in found)
    for each in found:
        each["twin"] = bearers[each["name"]] > 1
    return sorted(found, key=lambda each: (each["name"].casefold(), str(each["id"])))


def dress(found: Iterable[forms.Field], manifest: Manifest, picks: Picks) -> None:
    """Give a form's reference fields, in variants that aren't chosen too,
    what only the page knows: the credential a picker needs, what a refused
    form had chosen, and what Sync can no longer find."""
    fields = [item for item in forms.every(found) if forms.is_reference(item.node)]
    held = [  # without what a refused form left empty
        [use for use in schema.references_in(item.stored, item.node) if use.id]
        for item in fields
    ]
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
        kind = item.reference
        shown = chips(mine, rows, picks)
        if any(each["missing"] for each in shown):
            # A single one's name stands above these words, several's below.
            words = names.words(kind)
            item.missing = f"{words[0].upper()}{words[1:]}"
        if item.several:
            item.entries = shown
        elif shown:
            item.was = shown[0]["was"]
        if item.note or not forms.has_picker(item.node):
            continue
        item.slot = {
            **credentials[kind],
            "by_id": kind in WHERE_IDS,
            "ids": WHERE_IDS.get(kind, ""),
            "none": none_of(kind),
            "action": reverse("sync:reference-choices", args=[manifest.name]),
        }
        item.proof = "\n".join(each["proof"] for each in shown if each["proof"])
        if shown and not item.several:
            item.summary, item.detail = shown[0]["name"], shown[0]["detail"]
