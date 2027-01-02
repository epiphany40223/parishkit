"""Reading the log and audit tables for the Logs and Audit pages (#2215).

One filter object, ``Filters``, serves both pages. It is read from the page
address (``Filters.from_query``) and written back to it (``to_query``), so
filters survive a reload and a shared link. A bad value never raises: it
becomes a field error in ``Filters.errors``, in words the page can show.

* ``page()``: one page, newest first, by keyset on ``id`` (a ``before`` or
  ``after`` cursor, never an offset), with the count for "Showing 1–50 of
  N", all in one short read.
* ``tail()``: the records after a given ``id``, oldest first (the Logs
  page's "Newer records").
* ``export()``: the count, then a lazy generator of chunks of ``CHUNK``
  rows, one short read per chunk.

**Reads are short.** A read transaction pins the WAL: no checkpoint can
pass the snapshot it holds. So each page, tail and chunk is one read
transaction of its own (``short_read``), and nothing holds one between
chunks while an export streams. ``transaction.atomic()`` would not do:
Sync's connections begin every transaction ``IMMEDIATE`` (see
``settings.base.sqlite_database``), which takes the write lock, so a read
would wait for (and then block) every writer.

**Custom ranges.** ``from`` and ``to`` are ISO 8601 date-times with the
browser's UTC offset (``2026-11-28T13:05-05:00``) or ``Z``: the
``datetime-local`` input's value plus the offset the browser has for that
date. A value without an offset is refused, since only the browser knows
its zone (UI-R-018). Both ends are inclusive; either may be left out.

Logging spec, Search and export.
"""

import logging
import re
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

from django.db import OperationalError, connections
from django.db.models import Count, Max, Q, QuerySet
from django.db.models.expressions import RawSQL
from django.utils import timezone

from . import search

log = logging.getLogger(__name__)

LOGS, AUDIT = "logs", "audit"
# Time presets and how far back each reaches; "all" is everything kept.
PRESETS = {
    "1h": timedelta(hours=1),
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
    "all": None,
}
CUSTOM = "custom"
DEFAULT_RANGE = {LOGS: "24h", AUDIT: "7d"}
# "And above": each word's lowest level number.
LEVELS = {"debug": 10, "info": 20, "warning": 30, "error": 40}
DEFAULT_LEVEL = "info"
SIZES = (25, 50, 100)
DEFAULT_SIZE = 50
# The module filter's value for records about no module ("Sync itself").
# No module may take the name (``modules.manifest.RESERVED``).
SYNC_ITSELF = "core"
# The Actor filter's choice for what no administrator did, and who that is:
# the scheduler, a module's upgrade or repair, the commands on the host, the
# key's change, and the first setup, which a token from the host opens.
BY_SYNC = "sync"
SYNCS_ACTORS = (
    "schedule",
    "system",
    "host",
    "host recovery",
    "re-encryption",
    "setup wizard",
)
CHUNK = 1000
TAIL_LIMIT = 200
# Filters each kind reads from the address; the others are ignored.
KIND_FIELDS = {
    LOGS: ("level", "module", "job", "run", "step"),
    AUDIT: ("actor", "module"),
}
# "+05:00" arrives as " 05:00" when a hand-typed address leaves the plus
# unencoded; put it back.
_UNENCODED_PLUS = re.compile(r" (\d\d:?\d\d)$")


class SearchFailed(Exception):
    """SQLite refused a search; ``str()`` is ``search.FAILED``."""


@dataclass(frozen=True)
class Filters:
    """The filters of one Logs or Audit view.

    ``kind`` is ``LOGS`` or ``AUDIT``; audit filters have no level, job,
    run or step, and only audit filters have an actor. ``start`` and
    ``end`` (aware, UTC) apply only to the custom range. ``match`` is the
    search text as an FTS5 expression (``search.to_match``), empty when
    there is none. ``errors`` maps a query-string name to its message; a
    field in error keeps its default.
    """

    kind: str = LOGS
    range: str = ""
    start: datetime | None = None
    end: datetime | None = None
    level: str = DEFAULT_LEVEL
    module: str = ""
    job: str = ""
    run: str = ""
    step: str = ""
    actor: str = ""
    q: str = ""
    size: int = DEFAULT_SIZE
    match: str = field(default="", compare=False, repr=False)
    errors: dict[str, str] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        """Fill the kind's default range and turn ``q`` into ``match``."""
        if self.kind not in DEFAULT_RANGE:
            raise ValueError(f"Unknown kind: {self.kind!r}")
        if not self.range:
            object.__setattr__(self, "range", DEFAULT_RANGE[self.kind])
        if self.q and not self.match:
            try:
                object.__setattr__(self, "match", search.to_match(self.q))
            except search.SearchError as error:
                self.errors["q"] = str(error)

    @classmethod
    def from_query(cls, query, kind: str = LOGS) -> "Filters":
        """Read the filters from a ``QueryDict`` (or any mapping of strings).

        Never raises for what a person or a hand-edited address can send:
        each bad value is a field error, and the field keeps its default.
        """
        errors: dict[str, str] = {}
        values: dict = {"kind": kind}

        def text(name: str) -> str:
            """The value of ``name``, trimmed; empty when absent."""
            return str(query.get(name, "") or "").strip()

        chosen = text("range") or DEFAULT_RANGE[kind]
        if chosen in PRESETS or chosen == CUSTOM:
            values["range"] = chosen
        else:
            errors["range"] = "Choose a time range."
        if values.get("range") == CUSTOM:
            for name, key in (("from", "start"), ("to", "end")):
                if text(name):
                    values[key] = parse_time(text(name))
                    if values[key] is None:
                        errors[name] = "Enter a date and time."
            start, end = values.get("start"), values.get("end")
            if start and end and end < start:
                errors["to"] = "Choose a time after From."
                del values["end"]
        wanted = KIND_FIELDS[kind]
        if "level" in wanted:
            level = text("level") or DEFAULT_LEVEL
            if level in LEVELS:
                values["level"] = level
            else:
                errors["level"] = "Choose a level."
        for name in ("module", "job", "step", "actor"):
            if name in wanted:
                values[name] = text(name)
        if "run" in wanted and text("run"):
            if text("run").isascii() and text("run").isdigit():
                values["run"] = text("run").lstrip("0") or "0"
            else:
                errors["run"] = "Enter a run number, such as 42."
        values["q"] = str(query.get("q", "") or "")
        size = text("size")
        if size:
            if size in {str(s) for s in SIZES}:
                values["size"] = int(size)
            else:
                errors["size"] = "Choose 25, 50 or 100 rows per page."
        made = cls(**values)
        made.errors.update(errors)
        return made

    def to_query(self) -> str:
        """These filters as a query string, for the page address and the
        export's audit record.

        The range (and, for logs, the level) is always written, so the
        string says what was chosen; other filters only when set. The
        custom range is written in UTC.
        """
        pairs = [("range", self.range)]
        if self.range == CUSTOM:
            for name, value in (("from", self.start), ("to", self.end)):
                if value is not None:
                    pairs.append((name, value.isoformat().replace("+00:00", "Z")))
        for name in KIND_FIELDS[self.kind]:
            value = getattr(self, name)
            if value or name == "level":
                pairs.append((name, value))
        if self.q:
            pairs.append(("q", self.q))
        if self.size != DEFAULT_SIZE:
            pairs.append(("size", str(self.size)))
        return urlencode(pairs)


def parse_time(value: str) -> datetime | None:
    """``value`` (ISO 8601 with an offset or ``Z``) in UTC, or ``None``.

    A value without an offset is ``None``: the browser must say its zone.
    So is one that leaves the calendar in UTC (``0001-01-01T00:00+05:00``).
    """
    value = _UNENCODED_PLUS.sub(r"+\1", value)
    try:
        parsed = datetime.fromisoformat(value)
        return None if parsed.tzinfo is None else parsed.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def model(kind: str):
    """The model ``kind`` reads."""
    if kind == AUDIT:
        from parishkit.sync.audit.models import AuditRecord

        return AuditRecord
    from .models import LogRecord

    return LogRecord


def records(
    filters: Filters,
    *,
    using: str = "default",
    now=None,
    above: int | None = None,
    search: bool = True,
) -> QuerySet:
    """Every record ``filters`` matches, unordered; nothing is read yet.

    ``now`` anchors the time presets (default: the current time).
    ``above`` limits the full-text lookup itself to ids above it (the
    tail), so FTS5 reads only the newest matches instead of all of them.
    ``search=False`` leaves the search text out, for callers that look the
    matches up themselves (``chunks``).
    """
    found = model(filters.kind).objects.using(using).all()
    reach = PRESETS.get(filters.range)
    if reach is not None:
        found = found.filter(at__gte=(now or timezone.now()) - reach)
    if filters.range == CUSTOM:
        if filters.start is not None:
            found = found.filter(at__gte=filters.start)
        if filters.end is not None:
            found = found.filter(at__lte=filters.end)
    if filters.kind == LOGS:
        found = found.filter(level__gte=LEVELS[filters.level])
        for name in ("job", "run", "step"):
            if getattr(filters, name):
                found = found.filter(**{name: getattr(filters, name)})
    elif filters.actor == BY_SYNC:
        found = found.filter(actor__in=SYNCS_ACTORS)
    elif filters.actor:
        found = found.filter(actor=filters.actor)
    if filters.module == SYNC_ITSELF:
        found = found.filter(Q(module="") | Q(module=SYNC_ITSELF))
    elif filters.module:
        found = found.filter(module=filters.module)
    if filters.match and search:
        sql, params = (
            f"SELECT rowid FROM {_fts(filters)} WHERE {_fts(filters)} MATCH %s",
            [filters.match],
        )
        if above is not None:
            sql, params = sql + " AND rowid > %s", [*params, above]
        found = found.filter(id__in=RawSQL(sql, params))
    return found


def _fts(filters: Filters) -> str:
    """The full-text index table of ``filters``'s kind."""
    return f"{model(filters.kind)._meta.db_table}_fts"


def matches_below(filters: Filters, below: int, limit: int, using: str) -> list[int]:
    """Up to ``limit`` ids the search text matches below ``below``, newest
    first, straight from the full-text index.

    FTS5 walks its own index by rowid in either direction and stops at the
    limit, so a chunk's lookup costs about ``limit`` entries however many
    records match; an ``IN`` over the whole match would cost every match,
    on every chunk.
    """
    fts = _fts(filters)
    with connections[using].cursor() as cursor:
        cursor.execute(
            f"SELECT rowid FROM {fts} WHERE {fts} MATCH %s AND rowid < %s "
            "ORDER BY rowid DESC LIMIT %s",
            [filters.match, below, limit],
        )
        return [row[0] for row in cursor.fetchall()]


@contextmanager
def short_read(using: str = "default") -> Iterator[None]:
    """Run the body's queries as one read transaction (``BEGIN DEFERRED``).

    A deferred transaction takes no lock until it reads, and only a read
    lock then, so it never waits for a writer; its snapshot keeps the
    body's queries consistent (a count and its rows agree). Inside an
    existing transaction (an ``atomic()`` block, a test's, Django's manual
    ``set_autocommit(False)`` or an outer ``short_read``) the body simply
    joins it, and only a transaction this call began is committed here.
    """
    connection = connections[using]
    connection.ensure_connection()
    if (
        connection.in_atomic_block
        or not connection.get_autocommit()
        or connection.connection.in_transaction
    ):
        yield
        return
    with connection.cursor() as cursor:
        cursor.execute("BEGIN DEFERRED")
        try:
            yield
        finally:
            # A read has nothing to keep or undo; SQLite may already have
            # ended the transaction after an error.
            if connection.connection.in_transaction:
                cursor.execute("COMMIT")


# How SQLite's FTS5 begins the message when it refuses a query expression:
# its syntax errors, and an unterminated quoted string.
FTS_REFUSALS = ("fts5:", "unterminated string", "unknown special query")


@contextmanager
def searching(filters: Filters) -> Iterator[None]:
    """Turn SQLite refusing a search into ``SearchFailed``, and log it.

    Every term is quoted, so this should not happen; when it does, the
    person is told ``search.FAILED``, never shown a server error. Only
    FTS5's own refusals of a query (``FTS_REFUSALS``) are about the search
    text: any other ``OperationalError`` (a locked or damaged database, a
    missing index) is a real failure, with or without search text, and
    propagates rather than telling the person to change their words.
    """
    try:
        yield
    except OperationalError as error:
        if not filters.match or not str(error).startswith(FTS_REFUSALS):
            raise
        log.warning(
            "SQLite refused a %s search: %s",
            filters.kind,
            error,
            extra={"fields": {"kind": filters.kind, "error": str(error)}},
        )
        raise SearchFailed(search.FAILED) from error


@dataclass
class Page:
    """One page of records, newest first.

    ``count`` is every matching record; ``start`` the 1-based position of
    the first row (0 when there are none), for "Showing 1–50 of N". To move,
    ask for ``page(filters, after=previous_after)`` (newer) or
    ``page(filters, before=next_before)`` (older); each is ``None`` at that
    end. ``error`` is ``search.FAILED`` when SQLite refused the search.
    """

    rows: list
    count: int = 0
    start: int = 0
    previous_after: int | None = None
    next_before: int | None = None
    error: str = ""

    @property
    def has_previous(self) -> bool:
        """Whether newer records come before this page."""
        return self.previous_after is not None

    @property
    def has_next(self) -> bool:
        """Whether older records come after this page."""
        return self.next_before is not None

    @property
    def end(self) -> int:
        """The position of the last row, for "Showing 1–50 of N"."""
        return self.start + len(self.rows) - 1 if self.rows else 0


def page(
    filters: Filters,
    *,
    before: int | None = None,
    after: int | None = None,
    using: str = "default",
    now=None,
) -> Page:
    """One page of ``filters``'s records, newest first, in one short read.

    ``before`` asks for the records older than that ``id`` (Next),
    ``after`` for the newer ones (Previous). Keyset pages stay put while
    records are added. A cursor page that would come back empty, or
    ``after`` with less than a page left above it, gives the first page
    instead. Filters in error must be shown, not searched: the caller
    checks ``filters.errors`` first.
    """
    found = records(filters, using=using, now=now)
    size = filters.size
    newest = found.order_by("-id")
    try:
        with short_read(using), searching(filters):
            count = found.count()
            rows = None
            if after is not None:
                rows = list(found.filter(id__gt=after).order_by("id")[:size])[::-1]
            elif before is not None:
                rows = list(newest.filter(id__lt=before)[:size])
            if not rows or (after is not None and len(rows) < size):
                rows = list(newest[:size])
            newer = found.filter(id__gt=rows[0].id).count() if rows else 0
    except SearchFailed as error:
        return Page(rows=[], error=str(error))
    shown = newer + len(rows)
    return Page(
        rows=rows,
        count=count,
        start=newer + 1 if rows else 0,
        previous_after=rows[0].id if newer else None,
        next_before=rows[-1].id if rows and shown < count else None,
    )


def tail(
    filters: Filters,
    after_id: int,
    limit: int = TAIL_LIMIT,
    *,
    using: str = "default",
    now=None,
) -> list:
    """Up to ``limit`` of ``filters``'s records after ``after_id``, oldest first.

    One short read. Raises ``SearchFailed`` when SQLite refuses the search.
    """
    found = records(filters, using=using, now=now, above=after_id)
    with short_read(using), searching(filters):
        return list(found.filter(id__gt=after_id).order_by("id")[:limit])


# How far back a run's records are looked for when its start doesn't say where.
NEAR = 10_000


def of_runs(
    after_id: int | None,
    since: datetime | None,
    limit: int,
    runs: Collection[int] = (),
) -> tuple[list, int]:
    """The newest ``limit`` records of job runs, oldest first, at Info and
    above: those after ``after_id``, or else from ``since`` on (``None``:
    none). With them, the id to ask after next time.

    ``runs``, if their start is later than what they logged, as the clock was
    put back: those of them among the newest ``NEAR`` records, not ``since``.

    That is the log's newest id, whoever's record it is, so what was looked
    through once is not again: a read every 2 s costs what has been logged
    since the last. One short read, so nothing is between the two.
    """
    table = model(LOGS).objects
    with short_read():
        newest = table.aggregate(top=Max("id"))["top"] or 0
        if after_id is None and runs:
            after_id = newest - NEAR
            table = table.filter(run__in=[str(run) for run in runs])
        elif after_id is None:
            if since is None:
                return [], newest
            # Where its time begins: ids rise with time.
            first = table.filter(at__gte=since).order_by("at", "id").first()
            after_id = first.id - 1 if first else newest
        found = table.filter(id__gt=after_id, level__gte=LEVELS["info"])
        rows = list(found.exclude(run="").order_by("-id")[:limit])
    return rows[::-1], newest


def export(
    filters: Filters, *, using: str = "default", now=None
) -> tuple[int, Iterator[list]]:
    """The number of records to export, and a lazy generator of their chunks.

    The count and the newest ``id`` are read first, in one short read, which
    also lets a refused search raise ``SearchFailed`` before anything is
    sent. The chunks then hold exactly the records matching at that moment
    (newer ones are left out), less any that retention deletes meanwhile.
    ``now`` is fixed too, so a preset's start does not move mid-export.
    """
    now = now or timezone.now()
    found = records(filters, using=using, now=now)
    with short_read(using), searching(filters):
        totals = found.aggregate(count=Count("id"), top=Max("id"))
    plain = records(filters, using=using, now=now, search=False)
    return totals["count"], chunks(filters, plain, totals["top"], using)


def chunks(filters: Filters, plain: QuerySet, top: int | None, using: str):
    """Yield the matching records up to ``top``, newest first, at most
    ``CHUNK`` at a time, each chunk read in its own short read.

    ``plain`` is the records matching every filter but the search text.
    Without search text a chunk is ``plain``'s next ``CHUNK`` below the
    last. With it, a chunk is the next ``CHUNK`` matches from the full-text
    index (``matches_below``), less those the other filters leave out (so
    a chunk may be short, or empty and skipped), and the walk goes on below
    the last match looked at. Either way each read costs about ``CHUNK``
    rows, so an export takes time in proportion to its size.

    A generator, so a chunk is read only when the response asks for it,
    and no read transaction is open while a chunk is being sent.
    """
    if top is None:
        return
    before = top + 1
    while True:
        with short_read(using), searching(filters):
            if filters.match:
                ids = matches_below(filters, before, CHUNK, using)
                rows = list(plain.filter(id__in=ids).order_by("-id")) if ids else []
            else:
                rows = list(plain.filter(id__lt=before).order_by("-id")[:CHUNK])
                ids = [row.id for row in rows]
        if rows:
            yield rows
        if len(ids) < CHUNK:
            return
        before = ids[-1]


def as_dict(kind: str, record) -> dict:
    """A record as the tail and the exports give it: the time as ISO 8601
    UTC with ``Z``, and a log record's level by name (``INFO``)."""
    at = record.at.astimezone(UTC).isoformat().replace("+00:00", "Z")
    if kind == AUDIT:
        return {
            "id": record.id,
            "at": at,
            "actor": record.actor,
            "action": record.action,
            "target": record.target,
            "outcome": record.outcome,
            "module": record.module,
            "details": record.details,
        }
    return {
        "id": record.id,
        "at": at,
        "level": logging.getLevelName(record.level),
        "logger": record.logger,
        "module": record.module,
        "job": record.job,
        "run": record.run,
        "step": record.step,
        "source": record.source,
        "message": record.message,
        "fields": record.fields,
    }
