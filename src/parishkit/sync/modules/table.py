"""The collection table's view (Sync UI spec, "Collection table"; #2216
task 2.4): which records of one collection a module page shows, in which
order, and the words around them.

The server reads the view from the page's address and renders it, so a
reload shows the same view (UI-R-012) and a read is an ordinary GET that
the in-place helper swaps in (UI-R-010):

* ``q``: search, a case-insensitive match on the record's name and the
  values its columns show;
* ``status``: the Show filter, ``all``, ``broken`` (records with a
  reference that Sync can no longer find upstream; only once
  ``references.broken`` can tell) or ``off`` (only for records with an
  ``enabled`` field);
* ``sort``: a column's key, ``-`` before it for descending;
* ``per_page`` (25, 50, 100 or all) and ``p``, the page (from 1).

Nonsense in any of them is read as the default, never a failure. A
module with one collection (every module planned) uses those names as
they are; with several, each table's are prefixed by its collection's
name and a dot (``rules.status=off``), so the views never mix. History's
``rows`` and ``page`` are its own.

The columns come from the record's schema, so modules write no UI code
(modules spec, "Generated UI"): the record's name (its ``label``) as the
row header, then each top-level scalar field except ``id``, ``enabled``
(the Status column) and the fields marked ``unique``, which identify the
record as its name does; then who changed it last and when, and its
Status (On or Off) when records have an ``enabled`` field.
"""

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
from math import isfinite
from urllib.parse import urlencode

from django.urls import NoReverseMatch, reverse

from . import names, references, schema, storage

SIZES = ("25", "50", "100", "all")
# A table's names in the address (each with its prefix, if any).
VIEW_KEYS = ("q", "status", "sort", "per_page", "p")
# Sent only by the search box's hidden default button, so only without
# script (Enter submits the form through it; with script the read clears
# the page instead): a new search starts on the first page, though the
# form still sends the page it showed. Never part of a view's address.
SEARCHED = "search"
# The Show filter's choices; a table offers those that can apply
# (``filters``).
ALL, BROKEN, OFF_ONLY = "all", "broken", "off"
# A search longer than this is cut: nothing a person types is that long.
MAX_SEARCH = 200
# The fixed columns' sort keys. Each has a hyphen, which a field's name
# (a Python identifier) never has, so a column can't take one's place.
NAME, CHANGED, STATUS = "record-name", "last-change", "on-off"
# The record fields shown as columns.
COLUMN_KINDS = ("text", "integer", "decimal", "choice", "bool", "reference")
NUMERIC = ("integer", "decimal")


@dataclass
class View:
    """One table's view, as its part of the address names it."""

    q: str = ""
    status: str = "all"
    sort: str = NAME
    descending: bool = False
    per_page: str = "25"
    page: int = 1

    def sort_value(self) -> str:
        """The sort as the address names it ("" for the default)."""
        if (self.sort, self.descending) == (NAME, False):
            return ""
        return ("-" if self.descending else "") + self.sort

    def query(self, prefix: str = "") -> str:
        """The view's part of the address (defaults left out), without "?"."""
        values = {
            "q": self.q,
            "status": "" if self.status == "all" else self.status,
            "sort": self.sort_value(),
            "per_page": "" if self.per_page == "25" else self.per_page,
            "p": "" if self.page == 1 else str(self.page),
        }
        return urlencode(
            {prefix + key: value for key, value in values.items() if value}
        )


def filters(has_enabled: bool, broken_known: bool) -> tuple[str, ...]:
    """The Show filter's choices for a table: only those that can apply
    (UI-R-014). Just All means no filter is drawn."""
    return (
        ALL,
        *((BROKEN,) if broken_known else ()),
        *((OFF_ONLY,) if has_enabled else ()),
    )


def read_view(params, prefix: str, keys: list[str], offered: tuple) -> View:
    """The view ``params`` (a QueryDict: the page's address, which every
    request from the page carries, writes included) names for one table,
    ignoring nonsense. ``keys`` are the table's sort keys and ``offered``
    its ``filters``."""
    q = " ".join(str(params.get(prefix + "q", "")).split())[:MAX_SEARCH]
    status = params.get(prefix + "status", ALL)
    if status not in offered:
        status = ALL
    sort = str(params.get(prefix + "sort", ""))
    descending = sort.startswith("-")
    sort = sort.removeprefix("-")
    if sort not in keys:
        sort, descending = NAME, False
    per_page = params.get(prefix + "per_page", "25")
    if per_page not in SIZES:
        per_page = "25"
    page = number(params.get(prefix + "p")) or 1
    if prefix + SEARCHED in params:
        page = 1
    return View(q, status, sort, descending, per_page, page)


# Revision numbers and pages are far shorter; a longer string is nonsense
# (and past SQLite's integer range, or Python's int() digit limit).
MAX_DIGITS = 9


def number(text) -> int | None:
    """A posted or asked-for whole number, or ``None`` for anything else.
    ASCII only: ``isdigit()`` also accepts digits ``int()`` refuses ("²")."""
    text = str(text or "")
    if text.isascii() and text.isdigit() and len(text) <= MAX_DIGITS:
        return int(text)
    return None


def columns(item: schema.Node) -> list[schema.Node]:
    """The record fields shown as columns (see the module docstring)."""
    return [
        child
        for child in item.children
        if child.kind in COLUMN_KINDS
        and child.name not in ("id", "enabled")
        and not child.unique
    ]


def has_enabled(item: schema.Node) -> bool:
    """Whether records have an On/Off ``enabled`` field (Turn on, Turn off
    and the Show filter act on it)."""
    enabled = item.child("enabled")
    return enabled is not None and enabled.kind == "bool"


def sort_keys(item: schema.Node) -> list[str]:
    """Every sort key the table offers."""
    keys = [NAME] + [column.name for column in columns(item)] + [CHANGED]
    return keys + [STATUS] if has_enabled(item) else keys


def plural(count: int, noun: str) -> str:
    """ "1 rule", "3 rules"."""
    return f"{count} {noun}{'' if count == 1 else 's'}"


# A row's On/Off state (``Row.state``): already on, already off, or a
# stored value that is neither ("maybe", nothing), which both Turn on and
# Turn off change; "" for records without an ``enabled`` field.
ON, OFF, INVALID = "on", "off", "invalid"


@dataclass
class Row:
    """One record as its row shows it. ``state`` is ``ON``, ``OFF`` or
    ``INVALID`` (``storage.enabled_is``, the test Turn on and Turn off
    change a record by), and ``status`` the On/Off as stored, in words:
    "On", "Off" or "<value> (not a valid choice)". ``broken`` is its
    references that Sync can no longer find, and ``missing`` the same in
    words (``missing_words``); ``unchecked`` says that no service has
    been asked yet about one of them, and ``unsure`` that one was, but gave
    no clear answer."""

    id: str
    label: str
    url: str
    duplicate: str
    state: str
    status: str
    cells: list[dict]
    base: int
    who: str
    at: datetime | None
    index: int
    search: str = field(repr=False, default="")
    broken: tuple[references.Use, ...] = ()
    missing: str = ""
    unchecked: bool = False
    unsure: bool = False


def broken_uses(
    document, key: str, node: schema.Node, *, can_check: bool = False
) -> references.Checked | None:
    """What is known of the references of collection ``key``'s records,
    asked once for them all (``references.broken``). ``None`` when the
    records can't hold a reference, or nobody knows yet and the page can't
    ask either. With Check now beside it (``can_check``), the notice says
    that they are unchecked instead."""
    kinds = schema.reference_kinds(node.item)
    if not kinds:
        return None
    uses = {
        use
        for record in storage.items_of(document, key)
        for use in schema.references_in(record, node.item)
    }
    unchecked = references.Checked(unchecked=frozenset(uses)) if can_check else None
    return references.broken(uses, kinds) or unchecked


def broken_notice(
    rows: list[Row], noun: str, item: schema.Node, checked: references.Checked
) -> dict:
    """The notice above a table whose references are known: how many
    records use one that Sync can no longer find; else how many use one not
    checked yet, or one that no service gave a clear answer about; and that
    none is broken only when all were checked (``good``; ``none`` are its
    words after a count of them). It never says that one was deleted
    (``names``). ``as_of`` is when the oldest answer it rests on was asked
    for (``references.Checked``), and ``tried`` when there was none that is
    clear; what wasn't checked has no such time.

    Where the record is itself what is missing (``stands_for_one``), as a
    calendar to audit is, it isn't said to use it."""
    count = sum(1 for row in rows if row.broken)
    unchecked = sum(1 for row in rows if row.unchecked)
    unsure = sum(1 for row in rows if row.unsure)
    itself = stands_for_one(item)
    none = (
        "None is missing."
        if itself
        else "None uses anything that Sync can no longer find."
    )
    if count:
        text = (
            f"{plural(count, noun)} can no longer be found."
            if itself
            else f"{using(count, noun)} something that Sync can no longer find."
        )
    elif unchecked:
        has = "hasn't" if unchecked == 1 else "haven't"
        text = (
            f"{plural(unchecked, noun)} {has} been checked yet."
            if itself
            else f"{using(unchecked, noun)} something that Sync hasn't checked yet."
        )
    elif unsure:
        text = "Sync couldn't tell whether " + (
            f"{plural(unsure, noun)} still {'exists' if unsure == 1 else 'exist'}."
            if itself
            else f"everything that {using(unsure, noun)} still exists."
        )
    else:
        text = none.replace("None", f"No {noun}", 1)
    good = not count and not unchecked and not unsure
    return {
        "count": count,
        "text": text,
        "good": good,
        "none": none,
        "as_of": checked.as_of if count or good else None,
        "tried": None if count or unchecked else checked.tried,
    }


def stands_for_one(item: schema.Node) -> bool:
    """Whether a record is one upstream entity with its settings, as a
    calendar to audit is: it holds one reference only, which no other
    record may hold (``unique``)."""
    holding = [child for child in item.children if schema.reference_kinds(child)]
    return [(one.kind, one.unique) for one in holding] == [("reference", True)]


def using(count: int, noun: str) -> str:
    """ "1 rule uses", "2 rules use"."""
    return f"{plural(count, noun)} {'uses' if count == 1 else 'use'}"


# How many missing entities a record's row names for each service.
NAMED = 5


def missing_words(
    missing: Iterable[references.Use], held: Iterable[references.Use]
) -> str:
    """What a row says of its ``missing`` references: for each service, the
    sentence once and then the names, the first ``NAMED`` of them, so that
    a record that lost many still fits a phone. A name that another of the
    references it has ``held`` bears too is told apart by kind and ID:
    "Lectors (Ministry 4417)"."""
    bearers = Counter(references.name(use) for use in held)

    def shown(use: references.Use) -> str:
        """One missing reference."""
        name = references.name(use)
        return name if bearers[name] < 2 else f"{name} ({references.numbered(use)})"

    services: dict[str, list[references.Use]] = {}
    for use in missing:
        services.setdefault(names.words(use.kind), []).append(use)
    said = []
    for words, lost in services.items():
        listed = "; ".join(shown(use) for use in lost[:NAMED])
        more = f" and {len(lost) - NAMED} more" if len(lost) > NAMED else ""
        said.append(f"{words[0].upper()}{words[1:]}: {listed}{more}.")
    return " ".join(said)


def rows_of(
    name: str,
    key: str,
    node: schema.Node,
    document: dict,
    touches: dict,
    who,
    checked: references.Checked | None = None,
) -> list[Row]:
    """Every record of collection ``key`` the table can list, in stored
    order. An item without a text id that an address can hold (config
    failing today's checks) is left out, as the record pages can't open
    it. ``touches`` is ``storage.last_touches`` as of the revision shown:
    each record's revision token and its last change; ``who`` names an
    actor as the pages do; ``checked`` is ``broken_uses``. The page asked
    for the names of every reference first (``references.naming``)."""
    checked = checked or references.Checked()
    shown = columns(node.item)
    found = []
    for index, record in enumerate(storage.items_of(document, key)):
        record_id = schema.id_of(record)
        if record_id is None:
            continue
        try:
            url = reverse("sync:record", args=[name, key, record_id])
        except NoReverseMatch:  # an id no address can hold ("", "a/b")
            continue
        label = schema.label(record, node)
        cells = [
            {
                "key": column.name,
                "text": schema.display(record.get(column.name), column),
                "numeric": column.kind in NUMERIC,
                "order": cell_order(record.get(column.name), column),
            }
            for column in shown
        ]
        base, actor, at = touches.get(record_id, (0, None, None))
        state, status = on_off(record, node.item)
        # Each once, however many of the record's fields hold it.
        held = dict.fromkeys(schema.references_in(record, node.item))
        gone = tuple(use for use in held if use in checked.missing)
        found.append(
            Row(
                id=record_id,
                label=label,
                url=url,
                duplicate=reverse("sync:record-new", args=[name, key])
                + "?"
                + urlencode({"from": record_id}),
                state=state,
                status=status,
                cells=cells,
                base=base,
                who=who(actor) if actor else "",
                at=at,
                index=index,
                search=" ".join([label] + [cell["text"] for cell in cells]).casefold(),
                broken=gone,
                missing=missing_words(gone, held),
                unchecked=not checked.unchecked.isdisjoint(held),
                unsure=not checked.unsure.isdisjoint(held),
            )
        )
    return found


def on_off(record: dict, item: schema.Node) -> tuple[str, str]:
    """A record's ``Row.state`` and its On/Off in words: ``schema.display``
    (On or Off only for a stored true or false; anything else, nothing
    included, "<value> (not a valid choice)", as the form says it)."""
    if not has_enabled(item):
        return "", ""
    value = record.get("enabled")
    if storage.enabled_is(record, True):
        state = ON
    elif storage.enabled_is(record, False):
        state = OFF
    else:
        state = INVALID
    words = (
        schema.display(value, item.child("enabled"))
        if value is not None
        else schema.not_a_choice("")
    )
    return state, words


# A sort key's groups. Each group holds one type only, so keys never
# compare a number with text: values of the column's own kind, by value;
# values stored in another kind (config failing today's checks), as text;
# nothing, which stays last whichever way the column is sorted.
VALID, OTHER, NOTHING = 0, 1, 2


def cell_order(value, column: schema.Node) -> tuple:
    """A cell's place in a sort by its column: a reference's by the name
    shown, as its ID means nothing to a person; any other's by ``order``."""
    if column.kind == "reference":
        return order(schema.display(value, column), "text")
    return order(value, column.kind)


def order(value, kind: str) -> tuple:
    """A value's place in a sort by a column of ``kind`` (``schema.Node``
    kinds; a record's name is "text"), as ``(group, key)``. Numbers sort
    by value only in a number column, and only finite ones: Decimal reads
    "NaN" (and compares it with nothing), "1_000" and " 7 " too, which in
    a name or a text column are text. Text sorts without case; On/Off as
    Off before On."""
    if value is None or value == "":
        return (NOTHING, "")
    if kind in NUMERIC:
        number = numeric(value, kind)
        if number is not None:
            return (VALID, number)
    elif kind == "bool":
        if isinstance(value, bool):
            return (VALID, str(int(value)))
    elif isinstance(value, str):
        return (VALID, value.casefold())
    return (OTHER, str(value).casefold())


def numeric(value, kind: str) -> Decimal | None:
    """A number column's value as a finite Decimal, or None when it is
    stored as something else (a decimal is stored as its text, "0.5")."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    if isinstance(value, str) and kind != "decimal":
        return None
    if isinstance(value, float) and not isfinite(value):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def sorted_rows(rows: list[Row], view: View) -> list[Row]:
    """The rows in the view's order, ties by name then stored order:
    values of the column's kind in the view's direction, then values
    stored in another kind (as text, A to Z), then nothing."""

    def key(row: Row) -> tuple:
        """The row's ``(group, key)`` for the view's column."""
        if view.sort == NAME:
            return order(row.label, "text")
        if view.sort == CHANGED:
            return (VALID, row.at.timestamp()) if row.at else (NOTHING, 0)
        if view.sort == STATUS:
            if row.state == INVALID:
                return (OTHER, row.status.casefold())
            return (VALID, 0 if row.state == ON else 1)
        return next(c["order"] for c in row.cells if c["key"] == view.sort)

    ordered = sorted(rows, key=lambda row: (order(row.label, "text"), row.index))
    groups = {VALID: [], OTHER: [], NOTHING: []}
    for row in ordered:
        groups[key(row)[0]].append(row)
    groups[VALID].sort(key=lambda row: key(row)[1], reverse=view.descending)
    groups[OTHER].sort(key=lambda row: key(row)[1])
    return groups[VALID] + groups[OTHER] + groups[NOTHING]


def matching(rows: list[Row], view: View) -> list[Row]:
    """The rows the search and the Show filter leave."""
    words = view.q.casefold()
    return [
        row
        for row in rows
        if (not words or words in row.search)
        and (view.status != OFF_ONLY or row.state == OFF)
        and (view.status != BROKEN or row.broken)
    ]


@dataclass
class Page:
    """One page of the matching rows, and where it sits among them."""

    rows: list[Row]
    page: int
    pages: int
    first: int
    last: int


def paged(rows: list[Row], view: View) -> Page:
    """The view's page of ``rows`` (a page past the end shows the last)."""
    size = None if view.per_page == "all" else int(view.per_page)
    pages = max(1, -(-len(rows) // size)) if size else 1
    page = min(view.page, pages)
    start = (page - 1) * size if size else 0
    shown = rows[start : start + size] if size else rows
    return Page(shown, page, pages, start + 1 if shown else 0, start + len(shown))
