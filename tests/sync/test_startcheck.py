"""``parishkit.sync.startcheck``: Sync starts, and writes, only on a database it knows.

The whole databases here are made by the real program, and asked by it, each time in a
process of its own on files of a temporary directory. The others are a few tables that
show one thing each. Nothing here starts a portal: each ``serve`` is refused.
"""

import contextlib
import hashlib
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.core.management import get_commands

from parishkit.sync import cli, dbcopy, maintenance_flag, startcheck

SOURCE = Path(startcheck.__file__).parents[2]
PROGRAM = "import sys; from parishkit.sync.cli import main; sys.exit(main())"
NEWER = ("sync_audit", "9999_newer")
# Each command that writes the database, as the host gives it.
WRITERS = {
    "migrate": [],
    "recover": ["setup-token"],
    "setup": [],
    "rotate-key": [],
    "delete-key": ["k1"],
    "host-event": [],
}
# Sync's other commands, and why each may meet any database.
OTHERS = {
    "backup": "saves it as it is",
    "restore": "replaces it, and looks at the copy itself",
    "schema_fingerprint": "only reads it",
    "check_database": "only reads it, and is this very question",
}


def run(site, *command):
    """Run the real program on the directory ``site``."""
    return subprocess.run(
        [
            *(sys.executable, "-c", PROGRAM),
            *("--data-dir", str(site), "--keyring-dir", str(site / "keys")),
            *("--static-root", str(site / "static"), *command),
        ],
        env={"PYTHONPATH": str(SOURCE), "PARISHKIT_ROOT": str(site)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    """A whole site of this release, with its static files, which ``serve`` needs."""
    site = tmp_path_factory.mktemp("made")
    for command in (["migrate"], ["collectstatic", "--noinput"]):
        done = run(site, *command)
        assert done.returncode == 0, done.stderr
    return site


@pytest.fixture
def site(made, tmp_path):
    """A copy of that site, to spoil."""
    return Path(shutil.copytree(made, tmp_path / "site"))


def change(path, *statements):
    """Run SQL on a database, and close it."""
    with contextlib.closing(sqlite3.connect(path)) as connection, connection:
        for statement in statements:
            connection.execute(*statement)


def ran(app, name):
    """The statement that says a migration has run."""
    return (
        "INSERT INTO django_migrations (app, name, applied) VALUES (?, ?, 'now')",
        (app, name),
    )


def held(database):
    """What the database's files hold. An empty write-ahead log is none; the file of
    shared memory holds nothing of the database."""
    found = {}
    for end in ("", "-wal", "-journal"):
        path = Path(f"{database}{end}")
        if path.exists() and (not end or path.stat().st_size):
            found[end] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def refused(done, status):
    """The one line with which the program refused."""
    assert done.returncode == status, done.stderr
    lines = done.stderr.splitlines()
    assert len(lines) == 1 and done.stdout == "", done
    return lines[0]


# Which commands ask.


def test_every_command_that_writes_asks_and_the_others_have_a_reason():
    """A new command of Sync's must be put into one of the two."""
    ours = {
        name for name, app in get_commands().items() if app.startswith("parishkit.sync")
    }
    assert ours == (startcheck.WRITES - {"migrate"}) | OTHERS.keys()
    assert {cli.HYPHENATED.get(name, name) for name in WRITERS} == startcheck.WRITES


# The real program on a whole database.


def test_a_database_of_this_release_is_good(site):
    database = site / "sync.sqlite3"
    before = held(database)
    done = run(site, "check-database")
    assert (done.returncode, done.stdout) == (0, "")
    assert done.stderr == "This release can use the database.\n"
    assert held(database) == before


@pytest.mark.parametrize("command", ["serve", "check-database", *WRITERS])
def test_a_newer_releases_database_is_refused_and_left_as_it_is(site, command):
    """``serve`` ends with 2, as with all that stops it from starting; the others with
    a status of their own."""
    database = site / "sync.sqlite3"
    change(database, ran(*NEWER))
    before = held(database)
    line = refused(
        run(site, command, *WRITERS.get(command, [])),
        2 if command == "serve" else maintenance_flag.NEWER,
    )
    assert "a newer release, or one with other parts, used it last" in line
    assert "Nothing was changed." in line and startcheck.HELP in line
    assert line.endswith("This release does not know: sync_audit.9999_newer.")
    assert held(database) == before


@pytest.mark.parametrize("command", ["serve", "check-database", *WRITERS])
def test_a_database_that_lacks_migrations_waits_for_migrate(site, command):
    database = site / "sync.sqlite3"
    last = "DELETE FROM django_migrations WHERE app = 'sync_audit'"
    change(database, (last,))
    before = held(database)
    done = run(site, command, *WRITERS.get(command, []))
    if command == "migrate":
        # It is let in; its tables are there already, so it then fails by itself.
        assert done.returncode == 1 and "already exists" in done.stderr
        return
    line = refused(done, 2 if command == "serve" else maintenance_flag.MIGRATE_FIRST)
    assert "of its migrations have not run. Nothing was changed." in line
    assert "Run sudo parishkit-sync migrate, then start again." in line
    assert held(database) == before


@pytest.mark.parametrize("command", ["serve", "check-database", "recover"])
def test_a_database_that_is_not_there_is_never_made(site, command):
    database = site / "sync.sqlite3"
    database.unlink()
    line = refused(
        run(site, command, *WRITERS.get(command, [])), 2 if command == "serve" else 1
    )
    assert startcheck.UNOPENED in line
    assert not database.exists()


@pytest.mark.parametrize("command", ["serve", "check-database", *WRITERS])
def test_a_file_that_is_no_database_is_refused(site, command):
    database = site / "sync.sqlite3"
    database.write_bytes(b"This is no database. " * 400)
    before = held(database)
    line = refused(
        run(site, command, *WRITERS.get(command, [])), 2 if command == "serve" else 1
    )
    assert "Sync's database cannot be read (file is not a database)" in line
    assert held(database) == before


def test_migrate_makes_the_database_of_a_new_server(tmp_path):
    """With no file there at all, which stops every other command."""
    database = tmp_path / "sync.sqlite3"
    assert list(tmp_path.iterdir()) == []
    assert startcheck.UNOPENED in refused(run(tmp_path, "check-database"), 1)
    assert not database.exists()
    done = run(tmp_path, "migrate")
    assert done.returncode == 0 and startcheck.UNOPENED not in done.stderr
    assert database.exists() and run(tmp_path, "check-database").returncode == 0


def test_a_new_empty_database_gets_its_tables_from_migrate_alone(tmp_path):
    """As on a first installation: ``migrate`` makes the file, and is let in."""
    (tmp_path / "sync.sqlite3").touch()
    line = refused(run(tmp_path, "check-database"), maintenance_flag.MIGRATE_FIRST)
    assert "have not run" in line
    assert run(tmp_path, "migrate").returncode == 0
    assert run(tmp_path, "check-database").returncode == 0


def test_a_newer_releases_database_can_still_be_saved(site, tmp_path):
    """The way back begins with a backup, whatever the database."""
    change(site / "sync.sqlite3", ran(*NEWER))
    copy = tmp_path / "copy.sqlite3"
    done = run(site, "backup", str(copy))
    assert done.returncode == 0, done.stderr
    # And the same release would not put it back: one decision.
    done = run(site, "restore", "--check", str(copy))
    assert done.returncode == maintenance_flag.NEWER
    assert "sync_audit.9999_newer" in done.stderr


# One thing each, in this process.

KNOWN = ("sync_core", "0001_initial")
RELEASE = dbcopy.Release(frozenset({KNOWN}), {"calendar": 2})


@pytest.fixture
def small(tmp_path):
    """A database that ``RELEASE`` can use, with the tables that the check reads."""
    path = tmp_path / "small.sqlite3"
    change(
        path,
        ("CREATE TABLE django_migrations (app TEXT, name TEXT, applied TEXT)",),
        ("CREATE TABLE sync_core_coresettings (id INTEGER)",),
        (
            f"CREATE TABLE {dbcopy.REVISIONS} "
            "(module TEXT, config_version INTEGER, number INTEGER)",
        ),
        ran(*KNOWN),
    )
    return path


@pytest.fixture
def asked(monkeypatch):
    """Ask ``startcheck`` about a file as if it were Django's database."""

    def ask(path, release=RELEASE, command=None):
        database = SimpleNamespace(
            is_in_memory_db=lambda: False,
            settings_dict={"NAME": f"file:{path}?mode=rw", "OPTIONS": {"timeout": 1}},
        )
        monkeypatch.setattr("django.db.connections", {"default": database})
        monkeypatch.setattr(dbcopy, "this_release", lambda: release)
        return startcheck.refusal(command)

    return ask


def form(module, version, number=1):
    """The statement that saves a module's settings in the form ``version``."""
    return (
        f"INSERT INTO {dbcopy.REVISIONS} VALUES (?, ?, ?)",
        (module, version, number),
    )


def test_settings_in_a_newer_form_are_refused(small, asked):
    change(small, form("calendar", 2))
    assert asked(small) is None
    change(small, form("calendar", 3, number=2))
    found = asked(small)
    assert found.status == maintenance_flag.NEWER
    assert found.text.endswith("does not know: the settings of calendar.")
    # ``migrate`` must not go on with them either.
    assert asked(small, command="migrate") == found


def test_the_settings_of_a_module_that_is_not_here_say_nothing(small, asked):
    change(small, form("gone", 99))
    assert asked(small) is None


def test_settings_with_no_number_for_their_form_are_a_fault(small, asked):
    change(small, form("calendar", "two"))
    found = asked(small)
    assert found.status == maintenance_flag.FAILED
    assert "its table of settings makes no sense" in found.text


def test_a_migration_that_left_sync_stops_neither_a_start_nor_a_restore(small, asked):
    """One list for both (``dbcopy.LEFT``)."""
    old = ("sync_old", "0001_initial")
    change(small, ran(*old))
    left = dbcopy.Release(RELEASE.migrations, RELEASE.modules, frozenset({old}))
    assert asked(small).status == maintenance_flag.NEWER
    with pytest.raises(dbcopy.Newer):
        dbcopy.check(small, RELEASE)
    assert asked(small, left) is None
    assert dbcopy.check(small, left) == 0


def test_this_release_carries_its_list(monkeypatch):
    left = frozenset({("sync_old", "0001_initial")})
    monkeypatch.setattr(dbcopy, "LEFT", left)
    assert dbcopy.this_release().left == left


def test_what_is_only_in_the_write_ahead_log_counts_and_stays_there(small, asked):
    """Another connection is at work, as a running portal's is beside
    ``check-database``."""
    change(small, ("PRAGMA journal_mode = WAL",))
    writer = sqlite3.connect(small, isolation_level=None)
    with contextlib.closing(writer):
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        writer.execute(*ran(*NEWER))
        writer.execute("BEGIN IMMEDIATE")
        before = held(small)
        assert before.keys() == {"", "-wal"}
        assert asked(small).status == maintenance_flag.NEWER
        assert held(small) == before
        writer.execute("ROLLBACK")


def test_the_last_reader_moves_nothing_out_of_the_log(small, asked, tmp_path):
    """After a power cut the log is there with nobody at work. SQLite would put it
    into the database as the last connection closes; a refusal must not."""
    change(small, ("PRAGMA journal_mode = WAL",))
    cut = tmp_path / "cut"
    cut.mkdir()
    with contextlib.closing(sqlite3.connect(small, isolation_level=None)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint = 0")
        writer.execute(*ran(*NEWER))
        for end in ("", "-wal"):
            shutil.copyfile(f"{small}{end}", cut / f"{small.name}{end}")
    database = cut / small.name
    before = held(database)
    assert before.keys() == {"", "-wal"}
    assert asked(database).status == maintenance_flag.NEWER
    assert held(database) == before


def test_what_was_never_committed_does_not_count(small, asked, tmp_path):
    """A restore that a power cut ended leaves SQLite's journal. SQLite takes the half
    back as it opens the file, which needs a connection that may write."""
    cut = tmp_path / "cut"
    cut.mkdir()
    with contextlib.closing(sqlite3.connect(small, isolation_level=None)) as writer:
        writer.execute("PRAGMA cache_size = 1")
        writer.execute("BEGIN")
        writer.execute(*ran(*NEWER))
        writer.execute("CREATE TABLE filler (text TEXT)")
        for _ in range(200):
            writer.execute("INSERT INTO filler VALUES (?)", ("x" * 2000,))
        for end in ("", "-journal"):
            shutil.copyfile(f"{small}{end}", cut / f"{small.name}{end}")
        writer.execute("ROLLBACK")
    database = cut / small.name
    # The premise: the half is in the file.
    assert NEWER[1].encode() in database.read_bytes()
    assert asked(database) is None
    assert NEWER[1].encode() not in database.read_bytes()


def test_a_database_that_stays_locked_is_no_good_one(small, asked):
    """It waits as long as Django would, and then says that it cannot tell."""
    with contextlib.closing(sqlite3.connect(small, isolation_level=None)) as other:
        other.execute("BEGIN EXCLUSIVE")
        began = time.monotonic()
        found = asked(small)
        waited = time.monotonic() - began
    assert found.status == maintenance_flag.FAILED
    assert "cannot be read (database is locked)" in found.text
    # ``asked`` gives it 1 s. SQLite's own default is 5, and none at all is 0.
    assert 0.8 < waited < 4


def test_a_lock_that_is_let_go_meanwhile_stops_nothing(small, asked):
    def brief():
        with contextlib.closing(sqlite3.connect(small, isolation_level=None)) as other:
            other.execute("BEGIN EXCLUSIVE")
            locked.set()
            time.sleep(0.3)

    locked, other = threading.Event(), threading.Thread(target=brief)
    other.start()
    try:
        assert locked.wait(10)
        assert asked(small) is None
    finally:
        other.join()


def test_nothing_can_be_written_through_it(small):
    with (
        startcheck.opened(f"file:{small}?mode=rw", 1) as connection,
        pytest.raises(sqlite3.OperationalError, match="readonly"),
    ):
        connection.execute("DELETE FROM django_migrations")


def test_a_database_in_memory_is_the_tests_own(monkeypatch):
    """So no test of another part reaches a real one by this check."""
    monkeypatch.setattr(
        startcheck, "opened", lambda *_: pytest.fail("it opened a file")
    )
    assert startcheck.refusal() is None
