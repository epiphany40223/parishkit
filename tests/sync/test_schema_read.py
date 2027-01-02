"""``parishkit-sync schema-fingerprint`` and the reader under it (HT-R-044).

The real databases here are made by the real commands, each in a process of its own,
in a temporary directory. The others are a few tables that show one thing each.
"""

import contextlib
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import CommandError, call_command

from parishkit import schema_fingerprint
from parishkit.sync import dbcopy, runtime, schema_read
from parishkit.sync.version import VERSION

SOURCE = Path(schema_read.__file__).parents[2]
RUN = (
    f"import sys; sys.path.insert(0, {str(SOURCE)!r}); from parishkit.sync import cli; "
)
COMMAND = RUN + "sys.exit(cli.main(sys.argv[1:]))"
# As ``migrate``, but one migration at a time.
STEPS = (
    RUN
    + """
from parishkit.sync import runtime
runtime.install(runtime.load(sys.argv[2], overrides={}))
runtime.initialize_database(runtime.current().database)
import os
os.environ["DJANGO_SETTINGS_MODULE"] = cli.SETTINGS
import django
django.setup()
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
plan = MigrationExecutor(connection)
for migration, _ in plan.migration_plan(plan.loader.graph.leaf_nodes()):
    call_command("migrate", migration.app_label, migration.name, verbosity=0)
"""
)


def process(script, *arguments):
    """Run ``script`` with this Python and Sync's own settings, not the tests', whose
    database is in memory; return what it wrote."""
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("DJANGO_", "PARISHKIT_"))
    }
    done = subprocess.run(
        [sys.executable, "-c", script, *map(str, arguments)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.fixture(scope="module")
def sites(tmp_path_factory):
    """Each way to get a database of this release: its file, and its fingerprint."""
    found = {}
    for name in ("fresh", "another", "by steps"):
        data = tmp_path_factory.mktemp("site") / "data"
        data.mkdir()
        config = data.parent / "sync.yaml"
        config.write_text(f"data_dir: {data}\n")
        if name == "by steps":
            process(STEPS, "--config", config)
        else:
            process(COMMAND, "--config", config, "migrate", "--verbosity", 0)
        text = process(COMMAND, "--config", config, "schema-fingerprint")
        found[name] = (data / "sync.sqlite3", text)
    return found


def test_every_way_to_this_release_gives_the_same_bytes(sites):
    """Two installs, and one that took each migration by itself (HT-R-045)."""
    assert sites["fresh"][1] == sites["another"][1] == sites["by steps"][1]


def test_the_command_prints_a_fingerprint_of_all_that_sync_has(sites):
    path, text = sites["fresh"]
    document = schema_fingerprint.parse(text)
    header = {key: document[key] for key in schema_fingerprint.HEADER}
    assert header == {
        "format": schema_fingerprint.FORMAT,
        "format_version": schema_fingerprint.FORMAT_VERSION,
        "product": "sync",
        "release": VERSION,
        "engine": "sqlite",
        "engine_version": sqlite3.sqlite_version,
    }
    assert text == schema_fingerprint.render(document)
    found = document["objects"]
    assert set(found) <= set(schema_fingerprint.KIND_ORDER) and all(found.values())
    assert "sync_core.0001_initial" in found["migrations"]
    assert (
        "sync_audit_auditrecord.sync_audit_auditrecord_no_delete" in found["triggers"]
    )
    with contextlib.closing(sqlite3.connect(path)) as connection:
        made = schema_read.definitions(connection)
        named = {
            (kind, name)
            for kind, name in connection.execute("SELECT type, name FROM sqlite_master")
            if not name.startswith("sqlite_")
        }
    # Nothing of the database is left out.
    assert {name for kind, name in named if kind in ("table", "view")} == set(
        found["relations"]
    )
    assert {name for kind, name in named if kind == "index"} == set(found["indexes"])
    assert len([1 for kind, _ in named if kind == "trigger"]) == len(found["triggers"])
    # Each of the facts that no pragma has is in Sync's own schema, but a collation.
    relations = made["relations"]
    assert ["table", False, False, True] in relations.values()
    assert ["virtual", "fts5"] in [each[:2] for each in relations.values()]
    assert any(each[3] for each in made["indexes"].values())
    foreign = [each for name, each in made["constraints"].items() if "refer" in name]
    assert foreign and all(each[3] is True for each in foreign)
    assert any(name.endswith(" check sync_job_timeout") for name in made["constraints"])


def test_a_live_database_is_read_as_it_is_and_left_as_it_is(sites, tmp_path):
    """With its write-ahead log, while another connection writes."""
    path = tmp_path / "sync.sqlite3"
    dbcopy.backup(sites["fresh"][0], path)
    with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as other:
        assert other.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        before = schema_read.fingerprint(path)
        assert schema_fingerprint.render(before) == sites["fresh"][1]
        other.execute("CREATE TABLE mine (a text)")
        other.execute("BEGIN IMMEDIATE")
        other.execute("CREATE TABLE later (a text)")
        kept = path.read_bytes()
        after = schema_read.fingerprint(path)
        assert path.read_bytes() == kept
        other.execute("ROLLBACK")
    assert [each.line().split(" expected")[0] for each in compared(before, after)] == [
        "extra relations mine",
        "extra columns mine.a",
    ]


def test_what_changes_while_it_reads_is_not_in_it(sites, tmp_path, monkeypatch):
    """All of it is of one moment."""
    path, real = tmp_path / "sync.sqlite3", schema_read.definitions
    dbcopy.backup(sites["fresh"][0], path)
    with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("PRAGMA journal_mode=WAL")

        def late(connection):
            other.execute("CREATE TABLE mine (a text)")
            return real(connection)

        monkeypatch.setattr(schema_read, "definitions", late)
        found = schema_read.fingerprint(path)
    assert schema_fingerprint.render(found) == sites["fresh"][1]


def compared(before, after):
    """What differs between two fingerprints."""
    return schema_fingerprint.compare(before, after)


# What changes a digest, and what does not.

PEOPLE = """
    CREATE TABLE "people" (
        "id" integer NOT NULL PRIMARY KEY AUTOINCREMENT,
        "name" varchar(40) NOT NULL COLLATE NOCASE,
        "age" integer unsigned NULL CHECK ("age" >= 0),
        "state" text DEFAULT 'new' NOT NULL,
        "group_id" bigint NOT NULL REFERENCES "groups" ("id")
            ON DELETE CASCADE DEFERRABLE INITIALLY DEFERRED,
        CONSTRAINT "grown" CHECK (("age" > 17 OR "state" = 'Child')),
        CONSTRAINT "once" UNIQUE ("name", "group_id")
    )"""
OTHERS = {
    "groups": 'CREATE TABLE "groups" ("id" integer NOT NULL PRIMARY KEY)',
    "by_age": 'CREATE INDEX "by_age" ON "people" ("age" DESC)',
    "one": 'CREATE UNIQUE INDEX "one" ON "people" ("state") '
    'WHERE ("state" = \'running\' AND NOT "age")',
    "words": "CREATE VIRTUAL TABLE words USING fts5(name, content='people')",
    "added": "CREATE TRIGGER added AFTER INSERT ON people BEGIN "
    "SELECT RAISE(ABORT, 'No  more'); END",
    "old": "CREATE VIEW old AS SELECT name FROM people WHERE age > 64",
}


def read(*statements):
    """The digests of a database that these make, by kind and name."""
    with contextlib.closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("CREATE TABLE django_migrations (app text, name text)")
        connection.execute("INSERT INTO django_migrations VALUES ('a', '0001')")
        for statement in statements:
            connection.execute(statement)
        found = schema_read.definitions(connection)
    return {
        (kind, name): schema_read.digest(each)
        for kind, objects in found.items()
        for name, each in objects.items()
    }


def changed(before, after):
    """The objects that differ."""
    return {
        each for each in before.keys() | after if before.get(each) != after.get(each)
    }


def made(people=PEOPLE, **others):
    """That database, with some of its statements in place of its own."""
    return read(people, *(OTHERS | others).values())


GROUP = ("constraints", "people (group_id) references groups")


@pytest.mark.parametrize(
    ("old", "new", "names"),
    [
        ("varchar(40)", "varchar(41)", {("columns", "people.name")}),
        (" NULL CHECK", " NOT NULL CHECK", {("columns", "people.age")}),
        ("'new'", "'New'", {("columns", "people.state")}),
        ("DEFAULT 'new' ", "", {("columns", "people.state")}),
        (" COLLATE NOCASE", "", {("columns", "people.name"), "once"}),
        (" AUTOINCREMENT", "", {("relations", "people")}),
        ("DEFERRED", "IMMEDIATE", {GROUP}),
        ("DEFERRABLE INITIALLY DEFERRED", "", {GROUP}),
        ("DEFERRABLE INIT", "NOT DEFERRABLE INIT", {GROUP}),
        ("CASCADE", "SET NULL", {GROUP}),
        ('"age" >= 0', '"age" >= 1', {("constraints", "people.age check")}),
        ("'Child'", "'child'", {("constraints", "people check grown")}),
        ('"age" > 17', '"age" > 1.7', {("constraints", "people check grown")}),
        ('"grown"', '"adult"', {"grown", "adult"}),
        ('UNIQUE ("name", "group_id")', 'UNIQUE ("name")', {"once", "once by name"}),
        (")\n    )", ")\n    ) STRICT", None),
    ],
)
def test_a_changed_table_changes_what_it_is_about_alone(old, new, names):
    short = {
        "once": ("constraints", "people unique (name, group_id)"),
        "once by name": ("constraints", "people unique (name)"),
        "grown": ("constraints", "people check grown"),
        "adult": ("constraints", "people check adult"),
    }
    assert old in PEOPLE
    people = PEOPLE.replace(old, new, 1)
    if names is None:  # STRICT, which has types of its own.
        names = {("relations", "people")}
        types = [("varchar(40)", "text"), ("integer unsigned", "integer")]
        types += [("bigint", "integer")]
        base = PEOPLE
        for was, is_now in types:
            base, people = base.replace(was, is_now), people.replace(was, is_now)
        assert changed(made(base), made(people)) == names
        return
    wanted = {short.get(each, each) for each in names}
    assert changed(made(), made(people)) == wanted


@pytest.mark.parametrize(
    ("which", "old", "new", "name"),
    [
        ("by_age", " DESC", "", ("indexes", "by_age")),
        ("by_age", "CREATE", "CREATE UNIQUE", ("indexes", "by_age")),
        ("one", "'running'", "'Running'", ("indexes", "one")),
        ("one", "AND NOT", "AND", ("indexes", "one")),
        ("words", "'people'", "'groups'", ("relations", "words")),
        ("added", "No  more", "No more", ("triggers", "people.added")),
        ("added", "AFTER", "BEFORE", ("triggers", "people.added")),
        ("old", "64", "65", ("relations", "old")),
    ],
)
def test_each_other_change_changes_its_object_alone(which, old, new, name):
    assert old in OTHERS[which]
    after = made(**{which: OTHERS[which].replace(old, new, 1)})
    assert changed(made(), after) == {name}


def test_a_condition_that_is_gone_is_a_change():
    whole = OTHERS["one"].partition(" WHERE")[0]
    assert changed(made(), made(one=whole)) == {("indexes", "one")}


def test_a_missing_migration_and_another_order_of_columns_are_seen():
    after = made() | read("DELETE FROM django_migrations")
    assert changed(made(), after) == set()  # It has none to compare here.
    gone = read(PEOPLE, *OTHERS.values(), "DELETE FROM django_migrations")
    assert changed(made(), gone) == {("migrations", "a.0001")}
    one, other = "CREATE TABLE t (a text, b text)", "CREATE TABLE t (b text, a text)"
    assert changed(read(one), read(other)) == {("columns", "t.a"), ("columns", "t.b")}


@pytest.mark.parametrize(
    ("one", "other"),
    [
        # Quotes, case, spaces and comments.
        (
            ["CREATE TABLE t (a text CHECK (a <> ''), b int)"],
            ['create table "T" ([a] TEXT check(`A`<>/* no */\'\'), -- b\n"b" int)'],
        ),
        # A column added later, and a renamed one.
        (
            ["CREATE TABLE t (a text, b text DEFAULT 'x' CHECK (b <> ''))"],
            [
                "CREATE TABLE t (a text)",
                "ALTER TABLE t ADD COLUMN c text DEFAULT 'x' CHECK (c <> '')",
                "ALTER TABLE t RENAME COLUMN c TO b",
            ],
        ),
        # A table that Django built anew under another name.
        (
            [
                "CREATE TABLE u (id integer PRIMARY KEY)",
                "CREATE TABLE t (a int "
                "REFERENCES u (id) DEFERRABLE INITIALLY DEFERRED)",
                "CREATE UNIQUE INDEX i ON t (a) WHERE a > 0",
                "CREATE TRIGGER g AFTER INSERT ON t BEGIN DELETE FROM t; END",
            ],
            [
                "CREATE TABLE u (id integer PRIMARY KEY)",
                'CREATE TABLE "new__t" ("a" int '
                'REFERENCES "u" ("id") DEFERRABLE INITIALLY DEFERRED)',
                'CREATE UNIQUE INDEX "i" ON "new__t" ("a") WHERE "a" > 0',
                "CREATE TRIGGER g AFTER INSERT ON new__t BEGIN DELETE FROM new__t; END",
                'ALTER TABLE "new__t" RENAME TO "t"',
            ],
        ),
        # The same constraints, at the column or at the table.
        (
            [
                "CREATE TABLE u (id integer PRIMARY KEY)",
                "CREATE TABLE t (a int COLLATE BINARY UNIQUE REFERENCES u (id))",
            ],
            [
                "CREATE TABLE u (id integer PRIMARY KEY)",
                "CREATE TABLE t (a int, CONSTRAINT x UNIQUE (a), "
                "FOREIGN KEY (a) REFERENCES u (id) NOT DEFERRABLE INITIALLY DEFERRED)",
            ],
        ),
    ],
    ids=["writing", "added", "built anew", "placed"],
)
def test_an_equal_schema_written_otherwise_is_equal(one, other):
    before, after = read(*one), read(*other)
    if "T" in other[0].split('"'):  # A table's name keeps its case.
        after = {
            (kind, name.replace("T", "t")): each for (kind, name), each in after.items()
        }
    assert changed(before, after) == set()


def test_a_quoted_keyword_is_no_keyword():
    """``"null"`` names a column, and ``null`` is none."""
    bare, quoted = (
        f'CREATE TABLE t (a text, "null" text, CHECK (a IS NOT {word}))'
        for word in ("null", '"null"')
    )
    assert changed(read(bare), read(quoted)) == {("constraints", "t check")}


@pytest.mark.parametrize(
    ("statements", "names"),
    [
        (
            ["CREATE TABLE t (a int, b int GENERATED ALWAYS AS (a + 1))"],
            "t has .* gene",
        ),
        (["CREATE TABLE t (a int, b int AS (a + 1) STORED)"], "t has"),
        (["CREATE TABLE t (a int NOT NULL ON CONFLICT IGNORE)"], "t has"),
        (["CREATE TABLE t (a int, UNIQUE (a) ON CONFLICT IGNORE)"], "t has"),
        (["CREATE TABLE t AS SELECT 1 AS a", "CREATE INDEX i ON t (a + 1)"], "index i"),
        (
            [
                "CREATE TABLE t (a int REFERENCES u (b), "
                "FOREIGN KEY (a) REFERENCES u (b))"
            ],
            "t has a foreign key twice",
        ),
    ],
)
def test_what_it_does_not_know_is_an_error_that_names_the_object(statements, names):
    with pytest.raises(schema_read.Unreadable, match=names):
        read(*statements)


@pytest.mark.parametrize(
    ("sql", "names"),
    [
        ("CREATE TABLE t (a text, b text)", "other columns"),
        ("CREATE TABLE t (a text", "t has .* its end"),
        ("CREATE TABLE t (a text DEFAULT 'x)", "t cannot be read at 31"),
        ("CREATE TABLE t (a text REFERENCES u)", "t lacks a foreign key"),
        ("CREATE TEMP TABLE t (a text)", "t has .* create"),
        ("CREATE TABLE t (a text) AND MORE", "t has .* and"),
        ("CREATE TABLE t (a text CHECK (", "t has .* its end"),
        ("CREATE TABLE t (a text DEFAULT)", "t has .* its end"),
        ("CREATE TABLE t (a text ON)", "t has .* on"),
        ("CREATE TABLE t (a text REFERENCES u ON DELETE MAYBE)", "t has .* maybe"),
        ("CREATE TABLE t (a text REFERENCES u ON MONDAY)", "t has .* monday"),
        ("CREATE TABLE t (a text REFERENCES u DEFERRABLE INITIALLY NOT)", "t has"),
        ("", "t has no definition"),
        (None, "t has no definition"),
    ],
)
def test_a_text_that_does_not_fit_its_table_is_an_error(sql, names):
    """As a damaged ``sqlite_master`` would have it, or a later SQLite."""
    with contextlib.closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("CREATE TABLE t (a text)")
        rows = [("table", "t", "t", sql)]
        reader = schema_read.Inventory.__new__(schema_read.Inventory)
        plain = reader.rows
        reader.rows = lambda query, *given: (
            rows if "sqlite_master" in query else plain(query, *given)
        )
        with pytest.raises(schema_read.Unreadable, match=names):
            reader.__init__(connection)


def test_a_changed_rendering_raises_the_format_version():
    """Two files made differently must never be compared as if alike.

    If this fails, the reader changed: raise ``schema_fingerprint.FORMAT_VERSION``
    and put the new number and digest here. Until a release of Sync has published a
    fingerprint, the digest may be replaced without a new number.
    """
    found = json.dumps(sorted([*name, each] for name, each in made().items()))
    digest = hashlib.sha256(found.encode()).hexdigest()
    assert (schema_fingerprint.FORMAT_VERSION, digest) == RENDERING


RENDERING = (1, "967832bbb28a8978814fdd35abb1f5862f80e24b600b4a742f1c4c431e09c0a8")


# The command's failures.


@pytest.mark.parametrize("how", ["missing", "another program's", "unknown clause"])
def test_a_database_that_cannot_be_read_gives_no_fingerprint(
    tmp_path, sites, monkeypatch, capsys, how
):
    path = tmp_path / "sync.sqlite3"
    words = "the schema was not read: .*"
    if how == "another program's":
        sqlite3.connect(path).close()
        words += "is no database of Sync's"
    elif how == "unknown clause":
        dbcopy.backup(sites["fresh"][0], path)
        with contextlib.closing(sqlite3.connect(path)) as connection:
            connection.execute("CREATE TABLE odd (a int, b int AS (a) STORED)")
        words += "odd has something at as"
    monkeypatch.setattr(runtime, "current", lambda: SimpleNamespace(database=path))
    with pytest.raises(CommandError, match=words):
        call_command("schema_fingerprint")
    assert capsys.readouterr().out == ""
    assert path.exists() is (how != "missing")
