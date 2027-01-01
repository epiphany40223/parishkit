"""The current names of what config refers to (modules spec, "Current-names
table", #2217).

Config holds durable IDs alone (``references``). This table remembers, for
each entity that a module's config or any revision kept in its history
refers to, the name it last had, the one before it, when the service last
showed it, and since when the service hasn't. It holds the names of things
(ministries, workgroups, groups, lists, calendars, files), never of people.

* ``register`` gives an entity its row: ``storage.new_revision`` calls it
  for everything a revision refers to, so a name that nothing refers to has
  no row to be stored in.
* ``saw`` stores what a service just answered, and is the only other writer:
  a picker's lookup calls it, and a job for what it has read, unless it runs
  in a Preview (``ctx.preview``), which leaves the names alone.
* ``current`` and ``missing`` read it, for ``references.names`` and
  ``references.broken``.

**Missing** means that the service no longer shows the entity to the account
that Sync uses. It may be gone, or only no longer shared, and Sync can't
tell which. So no words say "deleted", and nothing is ever removed upstream
because of it: a rule that uses it fails instead.
"""

import logging
from collections.abc import Iterable, Mapping
from functools import partial
from typing import NamedTuple

from django.db import transaction
from django.utils import timezone

from . import references
from .models import EntityName

LOGGER = logging.getLogger(__name__)
# The longest name kept: no service allows one as long.
MAX_NAME = 500


class Found(NamedTuple):
    """What a service calls an entity: its name, and a second line where
    one helps (a Google Group goes by its address, with its name as the
    detail)."""

    name: str
    detail: str = ""


def key_of(kind: str, entity_id) -> str:
    """An entity's key in the table: its ID as text, in the form its kind
    compares IDs by (``references.Kind.key``). An ID of another type than
    its kind's is a mistake in the caller, which would otherwise make every
    entity look missing."""
    wanted = references.KINDS[kind]
    if type(entity_id) is not wanted.id_type:
        raise TypeError(f"A {kind} ID must be of type {wanted.id_type.__name__}")
    return str(wanted.key(entity_id))


def plain(text) -> str:
    """A name on one line, as it is kept: no control characters or line
    breaks, which would forge a line of the log, and not too long."""
    if not isinstance(text, str):
        raise TypeError("A name must be text")
    shown = "".join(char if char.isprintable() else " " for char in text)
    return " ".join(shown.split())[:MAX_NAME]


def register(uses: Iterable[references.Use]) -> None:
    """Give each of ``uses`` a row, so that its name is kept from now on.
    One that has a row keeps what it holds."""
    wanted = {(use.kind, key_of(use.kind, use.id)) for use in uses}
    EntityName.objects.bulk_create(
        [EntityName(kind=kind, key=key) for kind, key in sorted(wanted)],
        ignore_conflicts=True,
    )


def rows_of(uses: Iterable[references.Use]) -> dict[references.Use, EntityName]:
    """The rows of ``uses``, by use, in one query: all rows of their kinds,
    as an ID for each would soon be more than a query can hold."""
    uses = set(uses)
    if not uses:
        return {}
    rows = {
        (row.kind, row.key): row
        for row in EntityName.objects.filter(kind__in={use.kind for use in uses})
    }
    found = {use: rows.get((use.kind, key_of(use.kind, use.id))) for use in uses}
    return {use: row for use, row in found.items() if row is not None}


def current(uses: Iterable[references.Use]) -> dict[references.Use, str]:
    """The names of ``uses`` (``references.names``): the last one each had,
    for one that is missing too. One never seen is left out."""
    return {use: row.name for use, row in rows_of(uses).items() if row.name}


def missing(
    uses: Iterable[references.Use], kinds: Iterable[str]
) -> frozenset[references.Use] | None:
    """Which of ``uses`` are missing (``references.broken``), or ``None``
    while no service has answered for any entity of ``kinds``."""
    checked = EntityName.objects.filter(kind__in=set(kinds)).exclude(
        seen_at=None, missing_since=None
    )
    if not checked.exists():
        return None
    return frozenset(use for use, row in rows_of(uses).items() if row.missing_since)


def saw(
    kind: str,
    found: Mapping[int | str, Found],
    *,
    complete: bool,
    gone: Iterable[int | str] = (),
) -> None:
    """Store what a service just answered about entities of ``kind``.

    ``found`` maps each ID to what the service calls it; those that no
    config refers to are left out. An entity becomes missing in two ways
    only: ``complete`` says that ``found`` is the service's whole list, and
    the entity isn't in it, or the service itself said that it has no such
    ID (``gone``). So a caller whose answer was cut short, filtered or
    refused must never say ``complete``. A complete list with nothing in it
    is far likelier a fault than a parish without ministries, so it makes
    nothing missing.

    A rename is logged, and so are an entity that goes missing and one that
    is found again, each once however many callers see it at the same time.
    """
    now = timezone.now()
    names = {
        key_of(kind, entity_id): Found(plain(one.name), plain(one.detail))
        for entity_id, one in found.items()
    }
    lost = {key_of(kind, entity_id) for entity_id in gone}
    with transaction.atomic():
        # Read and written in one transaction, which holds the database's
        # write lock from its start: two callers never find the same rename.
        changed = []
        for row in EntityName.objects.filter(kind=kind):
            if row.key in names:
                notice_found(row, names[row.key], now)
            elif not row.missing_since and (row.key in lost or (complete and names)):
                row.missing_since = now
                say(logging.WARNING, f"{title(row)} is {words(kind)}.")
            else:
                continue
            changed.append(row)
        EntityName.objects.bulk_update(
            changed,
            [
                "name",
                "detail",
                "previous_name",
                "renamed_at",
                "seen_at",
                "missing_since",
            ],
            batch_size=100,
        )


def notice_found(row: EntityName, one: Found, now) -> None:
    """Bring ``row`` up to date with what the service just showed. An empty
    name replaces none: it says nothing of what the entity is called."""
    if row.missing_since:
        say(logging.INFO, f"{title(row)} is found again.")
    row.seen_at, row.missing_since = now, None
    if one.name and row.name and one.name != row.name:
        row.previous_name, row.renamed_at = row.name, now
        numbered = references.KINDS[row.kind].title
        say(
            logging.INFO,
            f"{numbered} {row.key} renamed '{row.name}' to '{one.name}'.",
        )
    row.name = one.name or row.name
    row.detail = one.detail


def title(row: EntityName) -> str:
    """An entity in the log: "Ministry 4417 ('Lectors')"."""
    shown = f"{references.KINDS[row.kind].title} {row.key}"
    return f"{shown} ('{row.name}')" if row.name else shown


def words(kind: str) -> str:
    """What is said of an entity that is missing, after "is"."""
    where = references.KINDS[kind].where
    return f"no longer found in {where}, or no longer shared with Sync's account"


def say(level: int, text: str) -> None:
    """Log once the change is stored, so a change undone is never logged."""
    transaction.on_commit(partial(LOGGER.log, level, "%s", text))
