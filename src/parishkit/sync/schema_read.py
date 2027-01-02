"""The schema of Sync's database as a fingerprint (``parishkit.schema_fingerprint``,
HT-R-044): what ``parishkit-sync schema-fingerprint`` prints.

It only reads, in one transaction, so that what it gives is of one moment; Sync may
run meanwhile. It gives names and digests: no data, and no definition.

**What a definition means is hashed, never how it is written.** SQLite keeps each
object's SQL as it was typed, and ``ALTER TABLE``, a rename or Django's rebuilding of a
table leave other text in an equal schema. So nearly all comes from the pragmas. They
leave some facts out, and for those alone the SQL is taken apart, each into a form of
its own:

- of a table: its checks, whether each foreign key is deferred, ``AUTOINCREMENT``, and
  each column's collation;
- of an index: the condition of a partial one;
- of the full-text search table, a trigger and a view: the definition.

An expression is kept as its tokens (``tokens``), in which quotes, case, comments and
spaces do not count, unless they mean something.

**What cannot be taken apart is an error that names the object** (``Unreadable``), never
"no difference". So the reader knows only the clauses that Sync's own tables can have:
a migration that uses another (a generated column, an index on an expression) fails the
tests until it is added here.

A change of what is rendered here also raises ``schema_fingerprint.FORMAT_VERSION``;
a test holds the two together.
"""

import contextlib
import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field

from parishkit import schema_fingerprint

from . import dbcopy
from .version import VERSION

PRODUCT, ENGINE = "sync", "sqlite"
# SQLite's own tables, which hold no part of a schema.
INTERNAL = "sqlite_"
# The words that SQLite reserves (its "SQLite Keywords"), and its two truth values. A
# quoted name that is one of these means another thing than the bare word.
RESERVED = """
    abort action add after all alter always analyze and as asc attach autoincrement
    before begin between by cascade case cast check collate column commit conflict
    constraint create cross current current_date current_time current_timestamp
    database default deferrable deferred delete desc detach distinct do drop each else
    end escape except exclude exclusive exists explain fail filter first following for
    foreign from full generated glob group groups having if ignore immediate in index
    indexed initially inner insert instead intersect into is isnull join key last left
    like limit match materialized natural no not nothing notnull null nulls of offset on
    or order others outer over partition plan pragma preceding primary query raise range
    recursive references regexp reindex release rename replace restrict returning right
    rollback row rows savepoint select set table temp temporary then ties to transaction
    trigger unbounded union unique update using vacuum values view virtual when where
    window with without
    true false
"""
KEYWORDS = frozenset(RESERVED.split())
TOKEN = re.compile(
    r"""(?P<space>\s+|--[^\n]*|/\*.*?\*/)
    |(?P<text>[xX]?'(?:[^']|'')*')
    |(?P<quoted>"(?:[^"]|"")*"|`(?:[^`]|``)*`|\[[^\]]*\])
    |(?P<number>(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?(?![\w$]))
    |(?P<word>[\w$]+)
    |(?P<sign>[^\s\w'"`\[\]])""",
    re.VERBOSE | re.DOTALL,
)
PLAIN = re.compile(r"[^\W\d][\w$]*")
# What a foreign key does when its target goes or changes.
ACTIONS = (
    *(("set", "null"), ("set", "default"), ("cascade",), ("restrict",)),
    ("no", "action"),
)


class Unreadable(ValueError):
    """An object whose definition this reader cannot take apart, which it names."""


def identifier(name):
    """A name in the one form that it has here, however it was quoted: a word, unless
    it would then mean something else."""
    lowered = name.lower()
    if PLAIN.fullmatch(name) and lowered not in KEYWORDS:
        return lowered
    return '"' + lowered.replace('"', '""') + '"'


def _unquoted(text):
    """A quoted name's own text."""
    end = {"[": "]"}.get(text[0], text[0])
    return text[1:-1] if end == "]" else text[1:-1].replace(end * 2, end)


def tokens(sql, what):
    """The SQL of the object ``what`` as its tokens, each in one form: a text and a
    number as written, a name as ``identifier`` has it, any other word in lower case."""
    found, at = [], 0
    while at < len(sql):
        each = TOKEN.match(sql, at)
        if each is None:
            raise Unreadable(f"the definition of {what} cannot be read at {at}")
        at, kind = each.end(), each.lastgroup
        if kind == "quoted":
            found.append(identifier(_unquoted(each[0])))
        elif kind != "space":
            found.append(each[0] if kind == "text" else each[0].lower())
    return found


class Clauses:
    """The tokens of the object ``what``, taken from the front."""

    def __init__(self, found, what):
        self.left, self.what = list(found), what

    def unknown(self):
        """What is next has no meaning that is known here."""
        word = self.left[0] if self.left else "its end"
        return Unreadable(
            f"the definition of {self.what} has something at {word} that is not known"
        )

    def take(self, *words):
        """Whether ``words`` are next, and take them."""
        there = tuple(self.left[: len(words)]) == words
        if there:
            del self.left[: len(words)]
        return there

    def need(self, *words):
        """Take ``words``, which must be next."""
        if not self.take(*words):
            raise self.unknown()

    def one(self):
        """Take the next token."""
        if not self.left:
            raise self.unknown()
        return self.left.pop(0)

    def name(self):
        """Take a name."""
        if not self.left or not (
            self.left[0].startswith('"')
            or (PLAIN.fullmatch(self.left[0]) and self.left[0] not in KEYWORDS)
        ):
            raise self.unknown()
        return self.one()

    def group(self):
        """Take what is in the parentheses that are next."""
        self.need("(")
        depth, found = 1, []
        while True:
            each = self.one()
            depth += {"(": 1, ")": -1}.get(each, 0)
            if not depth:
                return found
            found.append(each)

    def parts(self):
        """The parts between the commas of ``group``, each as ``Clauses``."""
        depth, found = 0, [[]]
        for each in self.group():
            depth += {"(": 1, ")": -1}.get(each, 0)
            if each == "," and not depth:
                found.append([])
            else:
                found[-1].append(each)
        return [Clauses(each, self.what) for each in found]

    def names(self):
        """The names between the commas of ``group``."""
        found = self.parts()
        named = tuple(each.name() for each in found)
        for each in found:
            each.end()
        return named

    def end(self):
        """Nothing may be left."""
        if self.left:
            raise self.unknown()


@dataclass
class Table:
    """What only a table's SQL says, every name as ``identifier`` has it."""

    columns: list = field(default_factory=list)
    autoincrement: bool = False
    collations: dict = field(default_factory=dict)
    # Each check's expressions: of a named one under its name, of the others under
    # their column, or under "".
    named: dict = field(default_factory=dict)
    unnamed: dict = field(default_factory=dict)
    # Whether each foreign key is deferred, by its columns and its target.
    deferred: dict = field(default_factory=dict)

    def check(self, clauses, name, column):
        """Take a check's expression."""
        found, key = (self.unnamed, column) if name is None else (self.named, name)
        found.setdefault(key, []).append(clauses.group())

    def reference(self, clauses, columns):
        """Take what follows ``REFERENCES``; the pragma has all but its deferral."""
        target, deferred = clauses.name(), False
        if clauses.left[:1] == ["("]:
            clauses.names()
        while True:
            if clauses.take("on"):
                if not (clauses.take("delete") or clauses.take("update")):
                    raise clauses.unknown()
                if not any(clauses.take(*each) for each in ACTIONS):
                    raise clauses.unknown()
            elif clauses.take("not", "deferrable"):
                _initially(clauses)  # Which then means nothing.
                deferred = False
            elif clauses.take("deferrable"):
                deferred = _initially(clauses)
            else:
                break
        if (columns, target) in self.deferred:
            raise Unreadable(f"{clauses.what} has a foreign key twice")
        self.deferred[columns, target] = deferred


def _initially(clauses):
    """Whether a foreign key is first deferred."""
    if not clauses.take("initially"):
        return False
    if clauses.take("deferred"):
        return True
    clauses.need("immediate")
    return False


def table(sql, what):
    """What the SQL of the table ``what`` says beyond the pragmas (``Table``)."""
    found, clauses = Table(), Clauses(tokens(sql, what), what)
    clauses.need("create", "table")
    clauses.name()
    for part in clauses.parts():
        _part(found, part)
    # Both are ``table_list``'s to say.
    while clauses.take("without", "rowid") or clauses.take("strict"):
        clauses.take(",")
    clauses.end()
    return found


def _part(found, part):
    """One part of a table: a column, or a constraint of its own."""
    name = part.name() if part.take("constraint") else None
    if part.take("primary", "key") or part.take("unique"):
        part.names()  # Its index has the rest.
    elif part.take("check"):
        found.check(part, name, "")
    elif part.take("foreign", "key"):
        columns = part.names()
        part.need("references")
        found.reference(part, columns)
    elif name is None:
        _column(found, part)
    part.end()


def _column(found, part):
    """A column: its name, its type, and its constraints in any order."""
    column, name = part.name(), None
    found.columns.append(column)
    while part.left and part.left[0] not in KEYWORDS:
        if part.left[0] == "(":
            part.group()
        else:
            part.name()
    while part.left:
        if part.take("constraint"):
            name = part.name()
            continue
        if part.take("primary", "key"):
            part.take("asc")
            found.autoincrement |= part.take("autoincrement")
        elif part.take("check"):
            found.check(part, name, column)
        elif part.take("default"):
            _default(part)
        elif part.take("collate"):
            found.collations[column] = part.name()
        elif part.take("references"):
            found.reference(part, (column,))
        elif not (part.take("not", "null") or part.take("null") or part.take("unique")):
            raise part.unknown()
        name = None


def _default(part):
    """A default, which the pragma has."""
    if part.left[:1] == ["("]:
        part.group()
    else:
        _ = part.take("-") or part.take("+")
        part.one()


def condition(sql, what):
    """The condition of the partial index ``what``."""
    clauses = Clauses(tokens(sql, what), what)
    clauses.need("create")
    clauses.take("unique")
    clauses.need("index")
    clauses.name()
    clauses.need("on")
    clauses.name()
    clauses.group()
    clauses.need("where")
    if not clauses.left:
        raise clauses.unknown()
    return clauses.left


def virtual(sql, what):
    """The module of the virtual table ``what``, and what it is given."""
    clauses = Clauses(tokens(sql, what), what)
    clauses.need("create", "virtual", "table")
    clauses.name()
    clauses.need("using")
    module, given = clauses.name(), clauses.group()
    clauses.end()
    return [module, given]


class Inventory:
    """Every object of the open database ``connection``, by kind and name, as the
    definition that its digest is taken of."""

    def __init__(self, connection):
        self.connection = connection
        self.found = {
            kind: {}
            for kind in ("relations", "columns", "constraints", "indexes", "triggers")
        }
        self.sql = {}
        for kind, name, on, sql in self.rows(
            "SELECT type, name, tbl_name, sql FROM sqlite_master"
        ):
            self.sql[kind, name] = (on, sql)
        for name, kind, without_rowid, strict in self.rows(
            "SELECT name, type, wr, strict FROM pragma_table_list "
            "WHERE schema = 'main' ORDER BY name"
        ):
            if name.startswith(INTERNAL):
                continue
            if kind == "table":
                self.table(name, [bool(without_rowid), bool(strict)])
            elif kind == "virtual":
                self.add(
                    "relations", name, [kind, *virtual(self.text(kind, name), name)]
                )
            elif kind == "view":
                self.add("relations", name, [kind, tokens(self.text(kind, name), name)])
            else:
                # A full-text table's own: that table's definition decides what it is.
                self.add("relations", name, [kind])
        for (kind, name), (on, sql) in self.sql.items():
            if kind == "trigger":
                what = f"{on}.{name}"
                self.add("triggers", what, tokens(sql, what))

    def rows(self, query, *given):
        """All that ``query`` gives."""
        return self.connection.execute(query, given).fetchall()

    def text(self, kind, name):
        """The SQL of an object, as ``sqlite_master`` has it."""
        kind = "view" if kind == "view" else kind if kind == "index" else "table"
        sql = self.sql.get((kind, name), (None, None))[1]
        if not sql:
            raise Unreadable(f"{name} has no definition")
        return sql

    def add(self, kind, name, definition):
        """Note an object."""
        if name in self.found[kind]:
            raise Unreadable(f"{name} is there twice")
        self.found[kind][name] = definition

    def table(self, name, options):
        """A plain table, with its columns, constraints and indexes."""
        said = table(self.text("table", name), name)
        self.add("relations", name, ["table", *options, said.autoincrement])
        columns = self.rows(
            'SELECT cid, name, type, "notnull", dflt_value, pk, hidden '
            "FROM pragma_table_xinfo(?) ORDER BY cid",
            name,
        )
        if [identifier(each[1]) for each in columns] != said.columns:
            raise Unreadable(f"the definition of {name} has other columns than it")
        for at, column, kind, not_null, default, key, hidden in columns:
            what = f"{name}.{column}"
            default = None if default is None else tokens(default, what)
            collation = said.collations.get(identifier(column), "binary")
            definition = [at, kind.lower(), not_null, default, key, hidden, collation]
            self.add("columns", what, definition)
        for check, expressions in said.named.items():
            self.add("constraints", f"{name} check {check}", expressions)
        for column, expressions in said.unnamed.items():
            what = f"{name}.{column}" if column else name
            self.add("constraints", f"{what} check", sorted(expressions))
        self.references(name, said.deferred)
        self.indexes(name)

    def references(self, name, deferred):
        """A table's foreign keys."""
        keys = {}
        for number, target, *pair, on_update, on_delete in self.rows(
            'SELECT id, "table", "from", "to", on_update, on_delete '
            "FROM pragma_foreign_key_list(?) ORDER BY id, seq",
            name,
        ):
            key = keys.setdefault(number, (target, on_update, on_delete, []))
            key[3].append(pair)
        seen = set()
        for target, on_update, on_delete, pairs in keys.values():
            columns = [column for column, _ in pairs]
            key = (tuple(map(identifier, columns)), identifier(target))
            what = f"{name} ({', '.join(columns)}) references {target}"
            if key not in deferred:
                raise Unreadable(f"the definition of {name} lacks {what}")
            seen.add(key)
            definition = [pairs, on_update, on_delete, deferred[key]]
            self.add("constraints", what, definition)
        if seen != deferred.keys():
            raise Unreadable(f"{name} lacks a foreign key of its definition")

    def indexes(self, name):
        """A table's indexes. Those that SQLite makes for a key are constraints, as
        their names only count them."""
        for index, unique, origin, partial in self.rows(
            'SELECT name, "unique", origin, partial FROM pragma_index_list(?)', name
        ):
            parts = self.rows(
                'SELECT name, "desc", coll FROM pragma_index_xinfo(?) '
                "WHERE key = 1 ORDER BY seqno",
                index,
            )
            columns = [part[0] for part in parts]
            if None in columns:
                raise Unreadable(f"the index {index} is on an expression")
            parts = [[column, desc, coll.lower()] for column, desc, coll in parts]
            if origin == "c":
                where = condition(self.text("index", index), index) if partial else None
                self.add("indexes", index, [name, unique, parts, where])
            else:
                key = {"u": "unique", "pk": "primary key"}[origin]
                self.add("constraints", f"{name} {key} ({', '.join(columns)})", parts)


def definitions(connection):
    """Each object's definition, by kind and name; the migrations by name alone.
    Tests show it to explain a difference; it never leaves them."""
    found = Inventory(connection).found
    ran = connection.execute(
        "SELECT DISTINCT app || '.' || name FROM django_migrations"
    ).fetchall()
    return {"migrations": {name: [] for (name,) in ran}, **found}


def digest(definition):
    """The SHA-256 of a definition."""
    text = json.dumps(definition, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def fingerprint(path):
    """The fingerprint document of Sync's database at ``path``. ``Unreadable``, or
    ``dbcopy.CopyError`` if that is no database of Sync's."""
    with contextlib.closing(dbcopy.connect(path, "ro")) as connection:
        connection.isolation_level = None
        connection.execute("BEGIN")
        if problem := dbcopy.not_sync(connection):
            raise dbcopy.CopyError(f"{path} is no database of Sync's: {problem}")
        found = definitions(connection)
    return schema_fingerprint.build(
        product=PRODUCT,
        release=VERSION,
        engine=ENGINE,
        engine_version=sqlite3.sqlite_version,
        objects={
            kind: {name: digest(each) for name, each in objects.items()}
            for kind, objects in found.items()
        },
    )
