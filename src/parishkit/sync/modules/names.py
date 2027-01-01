"""The current names of what config refers to (modules spec, "Current-names
table", #2217).

Config holds durable IDs alone (``references``). This table remembers, for
each entity that a module's config or any revision kept in its history
refers to, the name it last had, the one before it, when the service last
showed it, and since when the service hasn't. It holds the names of things:
ministries, workgroups, groups, lists, calendars, files. Sync never reads
members' names for it, but a thing's own name, second line or ID may name a
person, as a personal calendar's ID does.

* ``register`` gives an entity its row: ``storage.new_revision`` calls it
  for everything a revision refers to, so a name that nothing refers to has
  no row to be stored in.
* ``saw`` stores what a service answered, and is the only other writer: a
  picker's lookup calls it, and a job for what it has read, through ``ctx``
  alone, as a Preview leaves the names as they are.
* ``current`` and ``checked`` read it, for ``references.names`` and
  ``references.broken``.

**Missing** means that the service no longer shows the entity to the account
that Sync uses. It may be gone, or only no longer shared, and Sync can't
tell which. So no words say "deleted", and nothing is ever removed upstream
because of it: a rule that uses it fails instead.
"""

import logging
from collections.abc import Iterable, Mapping
from datetime import datetime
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
    now = timezone.now()
    EntityName.objects.bulk_create(
        [
            EntityName(kind=kind, key=key, registered_at=now)
            for kind, key in sorted(wanted)
        ],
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


def checked(
    uses: Iterable[references.Use], kinds: Iterable[str]
) -> references.Checked | None:
    """What is known of ``uses`` (``references.broken``), or ``None`` while
    no service has answered for any entity of ``kinds``, not even unclearly."""
    answered = EntityName.objects.filter(kind__in=set(kinds)).exclude(
        answered_at=None, unsure_at=None
    )
    if not answered.exists():
        return None
    uses = set(uses)
    rows = rows_of(uses)
    now = timezone.now()
    times = [time for row in rows.values() if (time := past(row.answered_at, now))]
    unknown = {use for use in uses if use not in rows or not rows[use].answered_at}
    unsure = {use for use in unknown if use in rows and rows[use].unsure_at}
    tried = [time for use in unsure if (time := past(rows[use].unsure_at, now))]
    return references.Checked(
        frozenset(use for use, row in rows.items() if row.missing_since),
        frozenset(unknown - unsure),
        min(times, default=None),
        frozenset(unsure),
        min(tried, default=None),
    )


def saw(
    kind: str,
    found: Mapping[int | str, Found],
    *,
    asked: datetime,
    complete: bool,
    gone: Iterable[int | str] = (),
    unsure: Iterable[int | str] = (),
) -> None:
    """Store what a service answered about entities of ``kind``.

    ``asked`` is when the service was asked, taken before the request was
    sent: an answer can wait long before it is stored, as a download's
    does. An older answer never overrides a newer one, so a row is left
    alone when an answer asked for later has been stored for it, but for an
    empty name, which an older answer may fill. Nor does
    an entity become missing by an answer asked for before its row was made
    (``registered_at``): a ministry may be younger than the list. Of two
    answers asked for at the same time, one that shows an entity wins over
    one that doesn't, and of two that show it, the one stored last. A time
    that is in the future or has no time zone is refused.

    ``found`` maps each ID to what the service calls it; those that no
    config refers to are left out. An entity becomes missing in two ways
    only: ``complete`` says that ``found`` is the service's whole list, and
    the entity isn't in it, or the service itself said that it has no such
    ID (``gone``). So a caller whose answer was cut short, filtered or
    refused must never say ``complete``. A complete list with nothing in it
    is far likelier a fault than a parish without ministries, so it makes
    nothing missing. Of the ``unsure``, about which it was asked and said
    nothing clear, only the time is kept.

    A rename is logged, and so are an entity that goes missing and one that
    is found again, each once however many callers see it at the same time.
    Of those that config uses, the administrators get one message
    (``missing.tell``), and none after it as long as they stay missing.
    """
    from . import missing  # needs this module, and the registry

    names = {
        key_of(kind, entity_id): Found(plain(one.name), plain(one.detail))
        for entity_id, one in found.items()
    }
    lost = {key_of(kind, entity_id) for entity_id in gone}
    unclear = {key_of(kind, entity_id) for entity_id in unsure}
    if timezone.is_naive(asked):
        raise ValueError("The time asked needs a time zone")
    if asked > timezone.now():
        raise ValueError("The time asked is in the future")
    with transaction.atomic():
        # Read and written in one transaction, which holds the database's
        # write lock from its start: two callers never find the same rename.
        # Few entities change, so only those are written in full.
        changed, shown, absent, asked_in_vain = [], [], [], []
        # Read under the lock, so no answer stored meanwhile is after it.
        now = timezone.now()
        every = list(EntityName.objects.filter(kind=kind))
        for row in every:
            answered = past(row.answered_at, now)
            if row.key in names:
                if answered and answered > asked:
                    if not row.name and names[row.key].name:
                        row.name = names[row.key].name
                        changed.append(row)
                    continue
                shown.append(row.pk)
                if notice_found(row, names[row.key], asked):
                    changed.append(row)
            elif row.key in lost or (complete and names):
                since = (answered, past(row.registered_at, now))
                if any(time and time >= asked for time in since):
                    continue
                absent.append(row.pk)
                if not row.missing_since:
                    row.missing_since = asked
                    changed.append(row)
                    say(logging.WARNING, f"{title(row)} is {words(kind)}.")
            elif row.key in unclear:
                before = past(row.unsure_at, now)
                if not before or before < asked:
                    asked_in_vain.append(row.pk)
        EntityName.objects.bulk_update(
            changed,
            [
                "name",
                "detail",
                "previous_name",
                "renamed_at",
                "missing_since",
                "told_at",
            ],
            batch_size=100,
        )
        rows = EntityName.objects
        rows.filter(pk__in=shown).update(answered_at=asked, seen_at=asked)
        rows.filter(pk__in=absent).update(answered_at=asked)
        rows.filter(pk__in=asked_in_vain).update(unsure_at=asked)
        # Also what went missing before: nothing may have used it then, or Sync
        # stopped before it was told.
        if any(row.missing_since and not row.told_at for row in every):
            # Once it is stored. No trouble in it may undo or fail what is.
            transaction.on_commit(lambda: missing.tell(kind), robust=True)


def past(time: datetime | None, now: datetime) -> datetime | None:
    """A stored time, or ``None`` for one later than ``now``: the clock was
    ahead when it was stored, and was put back since. Heeded, it would keep
    out every answer until the clock has caught up with it."""
    return time if time and time <= now else None


def notice_found(row: EntityName, one: Found, asked: datetime) -> bool:
    """Bring ``row`` up to date with what the service showed. An empty name
    replaces none: it says nothing of what the entity is called. Returns
    whether anything but the time it was seen changed."""
    before = (row.name, row.detail, row.missing_since)
    if row.missing_since:
        say(logging.INFO, f"{title(row)} is found again.")
    row.missing_since = row.told_at = None
    if one.name and row.name and one.name != row.name:
        row.previous_name, row.renamed_at = row.name, asked
        say(
            logging.INFO,
            f"{numbered(row)} renamed '{row.name}' to '{one.name}'.",
        )
    row.name = one.name or row.name
    row.detail = one.detail
    return before != (row.name, row.detail, row.missing_since)


def numbered(row: EntityName) -> str:
    """An entity by its ID in the log, on one line: "Ministry 4417"."""
    return f"{references.KINDS[row.kind].title} {plain(row.key)}"


def title(row: EntityName) -> str:
    """An entity in the log: "Ministry 4417 ('Lectors')"."""
    return f"{numbered(row)} ('{row.name}')" if row.name else numbered(row)


def words(kind: str) -> str:
    """What is said of an entity that is missing, after "is"."""
    where = references.KINDS[kind].where
    return f"no longer found in {where}, or no longer shared with Sync's account"


def say(level: int, text: str) -> None:
    """Log once the change is stored, so a change undone is never logged."""
    transaction.on_commit(partial(LOGGER.log, level, "%s", text))
