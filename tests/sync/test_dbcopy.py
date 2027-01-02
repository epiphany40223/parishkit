"""Copies of Sync's database: ``parishkit-sync backup`` and ``restore``.

``parishkit.sync.dbcopy`` over real SQLite files in a temporary
directory, and the two management commands over it (the host-tooling
spec's Backup and restore, R-OTH-12): the backup is an online, consistent
copy (the write-ahead log's committed pages in it, nothing uncommitted),
one file that passes ``quick_check``, never written over anything; the
restore takes only a whole Sync database, writes nothing otherwise, and
restores into a WAL database of another page size. No process starts.
"""

import contextlib
import shutil
import sqlite3
import threading
import time
import types
from pathlib import Path
from urllib.parse import quote

import pytest
from django.core.management import CommandError, call_command

from parishkit.sync import cli, dbcopy, runtime

PEOPLE = [("Ann",), ("Bob",)]
# The migrations of ``made``'s databases, and of the release that restores them.
FIRST, SECOND = ("sync_core", "0001_initial"), ("sync_core", "0002_more")
KNOWN = frozenset({FIRST, SECOND})


def made(path, page_size=4096, wal=True, sync=True, people=PEOPLE, more=()):
    """An SQLite database at ``path`` shaped as Sync's (its migration
    table with a core migration, its core settings table), WAL like the
    live one, with ``people`` and ``more`` migrations; return its path."""
    connection = sqlite3.connect(path)
    connection.execute(f"PRAGMA page_size={page_size}")
    if wal:
        connection.execute("PRAGMA journal_mode=WAL")
    connection.executescript(
        "CREATE TABLE django_migrations (id INTEGER PRIMARY KEY, app TEXT, "
        "name TEXT, applied TEXT);"
        "CREATE TABLE sync_core_coresettings (id INTEGER PRIMARY KEY);"
        "CREATE TABLE person (name TEXT);"
    )
    if sync:
        connection.execute(
            "INSERT INTO django_migrations (app, name, applied) "
            "VALUES ('sync_core', '0001_initial', 'now')"
        )
    connection.executemany(
        "INSERT INTO django_migrations (app, name, applied) VALUES (?, ?, 'now')",
        more,
    )
    connection.executemany("INSERT INTO person VALUES (?)", people)
    connection.commit()
    connection.close()
    return path


def people(path):
    """The names in a database's person table, read-only."""
    uri = f"file:{quote(str(path))}?mode=ro"
    with contextlib.closing(sqlite3.connect(uri, uri=True)) as found:
        return sorted(row[0] for row in found.execute("SELECT name FROM person"))


def pragma(path, name):
    """One PRAGMA's value for the database at ``path``."""
    connection = sqlite3.connect(path)
    try:
        return connection.execute(f"PRAGMA {name}").fetchone()[0]
    finally:
        connection.close()


@pytest.fixture
def live(tmp_path):
    return made(tmp_path / "sync.sqlite3")


# The backup.


def test_a_backup_is_one_whole_file_with_no_write_ahead_log(tmp_path, live):
    copy = tmp_path / "backup" / "sync.sqlite3"
    copy.parent.mkdir()
    dbcopy.backup(live, copy)
    assert people(copy) == ["Ann", "Bob"]
    assert pragma(copy, "journal_mode") == "delete"
    assert pragma(copy, "quick_check") == "ok"
    assert sorted(p.name for p in copy.parent.iterdir()) == ["sync.sqlite3"]
    assert copy.stat().st_mode & 0o777 == 0o600
    assert copy.read_bytes().startswith(b"SQLite format 3\0")


def test_a_backup_holds_what_is_committed_in_the_write_ahead_log_only(tmp_path, live):
    # Online: the portal runs, its last commits still in the write-ahead
    # log (no checkpoint), and a transaction of its open, uncommitted.
    writer = sqlite3.connect(live, isolation_level=None)
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("INSERT INTO person VALUES ('Cy')")
    other = sqlite3.connect(live, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    other.execute("INSERT INTO person VALUES ('Uncommitted')")
    try:
        # The premise: a plain copy of the file misses the committed row.
        plain = tmp_path / "plain.sqlite3"
        shutil.copyfile(live, plain)
        assert people(plain) == ["Ann", "Bob"]
        copy = tmp_path / "copy.sqlite3"
        dbcopy.backup(live, copy)
        assert people(copy) == ["Ann", "Bob", "Cy"]
    finally:
        other.execute("ROLLBACK")
        other.close()
        writer.close()


@pytest.mark.parametrize("there", ["file", "link", "dangling link"])
def test_a_backup_is_never_written_over_anything(tmp_path, live, there):
    target = tmp_path / "copy.sqlite3"
    elsewhere = tmp_path / "elsewhere"
    if there == "file":
        target.write_bytes(b"an earlier backup")
    else:
        if there == "link":
            elsewhere.write_bytes(b"not ours")
        target.symlink_to(elsewhere)
    with pytest.raises(FileExistsError):
        dbcopy.backup(live, target)
    if there == "file":
        assert target.read_bytes() == b"an earlier backup"
    elif there == "link":
        assert elsewhere.read_bytes() == b"not ours"
    else:
        assert not elsewhere.exists()


def test_a_backup_of_no_database_leaves_no_file(tmp_path):
    copy = tmp_path / "copy.sqlite3"
    with pytest.raises(sqlite3.OperationalError):
        dbcopy.backup(tmp_path / "missing.sqlite3", copy)
    assert not copy.exists()
    assert not (tmp_path / "missing.sqlite3").exists()


class StaysWal(sqlite3.Connection):
    """A copy's connection whose switch out of WAL mode SQLite declined
    without raising, answering with the mode it kept."""

    def execute(self, sql, *args):
        if sql == "PRAGMA journal_mode=DELETE":
            return super().execute("SELECT 'wal'")
        return super().execute(sql, *args)


def test_a_backup_sqlite_left_in_wal_mode_is_refused_and_leaves_no_file(
    tmp_path, live, monkeypatch
):
    # The copy takes WAL mode from a WAL source's first page; one that
    # stays so is not one file, and is refused.
    copy = tmp_path / "copy.sqlite3"
    real = dbcopy.connect

    def connect(path, mode):
        if Path(path) == copy:
            return sqlite3.connect(
                f"file:{quote(str(path))}?mode={mode}", uri=True, factory=StaysWal
            )
        return real(path, mode)

    monkeypatch.setattr(dbcopy, "connect", connect)
    with pytest.raises(dbcopy.CopyError, match="stayed in wal mode"):
        dbcopy.backup(live, copy)
    assert not copy.exists()


def test_a_backup_that_fails_its_check_leaves_no_file(tmp_path, live, monkeypatch):
    monkeypatch.setattr(dbcopy, "problem", lambda connection: "page 3 is never used")
    copy = tmp_path / "copy.sqlite3"
    with pytest.raises(dbcopy.CopyError, match="failed its check: page 3"):
        dbcopy.backup(live, copy)
    assert not copy.exists()


# The restore.


def test_a_restore_puts_the_backup_in_place_and_wal_back(tmp_path, live):
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3", people=[("Old",)]), backup)
    dbcopy.restore(backup, live, KNOWN)
    assert people(live) == ["Old"]
    assert pragma(live, "journal_mode") == "wal"
    assert pragma(live, "quick_check") == "ok"


def test_a_wal_database_restores_from_a_backup_of_another_page_size(tmp_path):
    live = made(tmp_path / "sync.sqlite3", page_size=4096)
    source = made(tmp_path / "old.sqlite3", page_size=8192, people=[("Old",)])
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(source, backup)
    # The premise: SQLite's backup API alone refuses this.
    with (
        contextlib.closing(sqlite3.connect(backup)) as copy,
        contextlib.closing(sqlite3.connect(live)) as target,
        pytest.raises(sqlite3.OperationalError, match="readonly"),
    ):
        copy.backup(target)
    dbcopy.restore(backup, live, KNOWN)
    assert people(live) == ["Old"]
    assert (pragma(live, "page_size"), pragma(live, "journal_mode")) == (8192, "wal")


@pytest.mark.parametrize(
    ("make", "said"),
    [
        (lambda path: path.write_bytes(b""), "lacks Sync's tables"),
        (
            lambda path: path.write_bytes(b"not a database, nor ever one"),
            "not a database",
        ),
        (lambda path: made(path, sync=False), "has none of Sync's migrations"),
        (
            lambda path: (
                sqlite3.connect(path).executescript("CREATE TABLE t (x);").close()
            ),
            "lacks Sync's tables",
        ),
        (
            lambda path: path.write_bytes(b"SQLite format 3\0" + b"\xff" * 4096),
            "not a whole Sync database",
        ),
    ],
    ids=["empty", "not-sqlite", "no-migrations", "another-programs", "damaged"],
)
def test_only_a_whole_sync_database_is_restored(tmp_path, live, make, said):
    other = tmp_path / "other.sqlite3"
    make(other)
    before = live.read_bytes()
    with pytest.raises(dbcopy.CopyError, match="nothing was restored") as refused:
        dbcopy.restore(other, live, KNOWN)
    assert said in str(refused.value)
    assert live.read_bytes() == before
    assert people(live) == ["Ann", "Bob"]


@pytest.mark.parametrize(
    ("more", "named"),
    [
        # Newer by one migration, be it of the same release's next build or later.
        ([SECOND, ("sync_core", "0003_next")], "sync_core.0003_next."),
        ([("sync_new", "0001_initial")], "sync_new.0001_initial."),
        (
            [("sync_core", f"000{number}_x") for number in range(3, 8)],
            "sync_core.0003_x, sync_core.0004_x, sync_core.0005_x and 2 more.",
        ),
        # A name can be anything in a file that somebody gives: none is shown then.
        ([("a\n\x1b[2J", "b")], "1 with no usable name."),
        ([(None, b"\xff"), ("new", "0001_x")], "new.0001_x and 1 more."),
    ],
    ids=["one", "another-app", "several", "odd", "odd-and-good"],
)
@pytest.mark.parametrize("only_look", [True, False])
def test_a_newer_releases_database_is_refused_but_never_called_damaged(
    tmp_path, live, more, named, only_look
):
    # Django's migrate would pass over what it does not know.
    newer = made(tmp_path / "newer.sqlite3", more=more)
    before = live.read_bytes()
    with pytest.raises(dbcopy.CopyError) as refused:
        if only_look:
            dbcopy.check(newer, KNOWN)
        else:
            dbcopy.restore(newer, live, KNOWN)
    said = str(refused.value)
    assert "is a whole Sync database, but" in said and "a newer one" in said
    assert f"these changes: {named} Use a backup from before" in said
    assert "damaged" not in said and "not a whole" not in said
    assert said.isprintable() and said.endswith("nothing was restored")
    assert live.read_bytes() == before


@pytest.mark.parametrize(("more", "lacks"), [([], 1), ([SECOND], 0)])
def test_a_database_with_fewer_migrations_is_for_migrate_to_bring_up(
    tmp_path, live, more, lacks
):
    older = made(tmp_path / "older.sqlite3", people=[("Old",)], more=more)
    assert dbcopy.check(older, KNOWN) == lacks
    assert people(live) == ["Ann", "Bob"]
    dbcopy.restore(older, live, KNOWN)
    assert people(live) == ["Old"]


def test_a_look_at_a_file_says_what_is_no_database_of_syncs(tmp_path):
    other = tmp_path / "other.sqlite3"
    other.write_bytes(b"")
    with pytest.raises(dbcopy.CopyError, match="is not a whole Sync database"):
        dbcopy.check(other, KNOWN)


def test_the_images_own_migrations_are_those_of_its_apps():
    known = dbcopy.image_migrations()
    assert {FIRST, ("auth", "0001_initial"), ("sync_jobs", "0001_initial")} <= known
    for app, name in known:
        assert dbcopy.NAME.fullmatch(app) and dbcopy.NAME.fullmatch(name)


def test_a_restore_that_fails_its_check_says_so(tmp_path, live, monkeypatch):
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3"), backup)
    answers = iter([None, "row 1 missing from index"])
    monkeypatch.setattr(dbcopy, "problem", lambda connection: next(answers))
    with pytest.raises(dbcopy.CopyError, match="restored database failed its check"):
        dbcopy.restore(backup, live, KNOWN)


def test_a_live_database_another_connection_holds_is_never_restored(tmp_path, live):
    # A portal the installer failed to stop: its connection has read the
    # WAL database, so SQLite cannot take it out of WAL mode.
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3", people=[("Old",)]), backup)
    with contextlib.closing(sqlite3.connect(live, isolation_level=None)) as portal:
        assert portal.execute("SELECT count(*) FROM person").fetchone() == (2,)
        with pytest.raises(dbcopy.CopyError) as refused:
            dbcopy.restore(backup, live, KNOWN)
    assert "the live database is in use" in str(refused.value)
    assert "stop the portal; nothing was restored" in str(refused.value)
    assert people(live) == ["Ann", "Bob"]
    assert pragma(live, "journal_mode") == "wal"


@pytest.mark.parametrize("hold", ["reading", "writing"])
def test_a_delete_mode_database_another_connection_holds_is_never_restored(
    tmp_path, hold
):
    # N4 of the independent review: already in DELETE mode, the switch
    # needs no lock, so the exclusive lock taken and let go (never
    # waiting) is what finds a connection in a transaction.
    live = made(tmp_path / "sync.sqlite3", wal=False)
    assert pragma(live, "journal_mode") == "delete"
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3", people=[("Old",)]), backup)
    portal = sqlite3.connect(live, isolation_level=None, check_same_thread=False)
    with contextlib.closing(portal):
        portal.execute("BEGIN")
        if hold == "reading":
            assert portal.execute("SELECT count(*) FROM person").fetchone() == (2,)
        else:
            portal.execute("INSERT INTO person VALUES ('Cy')")
        # The portal lets go after five seconds, so a restore that waited for
        # its lock (Python's backup retries a busy one without end) goes
        # on and fails this test, rather than hanging it.
        release = threading.Timer(5.0, portal.execute, ("ROLLBACK",))
        release.start()
        started = time.monotonic()
        try:
            with pytest.raises(dbcopy.CopyError) as refused:
                dbcopy.restore(backup, live, KNOWN)
            # Never waiting for the lock (SQLite's default waits 5 s).
            assert time.monotonic() - started < 4
        finally:
            release.cancel()
            release.join()
    assert "the live database is in use (database is locked)" in str(refused.value)
    assert "stop the portal; nothing was restored" in str(refused.value)
    assert people(live) == ["Ann", "Bob"]


def test_a_delete_mode_database_no_one_holds_restores(tmp_path):
    live = made(tmp_path / "sync.sqlite3", wal=False)
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3", people=[("Old",)]), backup)
    dbcopy.restore(backup, live, KNOWN)
    assert people(live) == ["Old"]
    assert pragma(live, "journal_mode") == "wal"


class StaysDelete(sqlite3.Connection):
    """A live connection whose switch back to WAL mode SQLite declined
    without raising, answering with the mode it kept."""

    def execute(self, sql, *args):
        if sql == "PRAGMA journal_mode=WAL":
            return super().execute("SELECT 'delete'")
        return super().execute(sql, *args)


def test_a_restore_that_does_not_return_to_wal_mode_says_so(
    tmp_path, live, monkeypatch
):
    # N3 of the independent review: the return to WAL mode is checked as
    # the switch out of it is.
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3", people=[("Old",)]), backup)
    real = dbcopy.connect

    def connect(path, mode):
        if Path(path) == live:
            return sqlite3.connect(
                f"file:{quote(str(path))}?mode={mode}", uri=True, factory=StaysDelete
            )
        return real(path, mode)

    monkeypatch.setattr(dbcopy, "connect", connect)
    with pytest.raises(dbcopy.CopyError) as failed:
        dbcopy.restore(backup, live, KNOWN)
    assert str(failed.value) == (
        "the restored database failed its check: it stayed in delete mode, not WAL"
    )


class KeepsWal:
    """A live connection whose switch out of WAL mode SQLite declined
    without raising, answering with the mode it kept, as SQLite may."""

    def __init__(self, real):
        self.real = real

    def execute(self, sql, *args):
        if sql == "PRAGMA journal_mode=DELETE":
            return self.real.execute("SELECT 'wal'")
        return self.real.execute(sql, *args)

    def close(self):
        self.real.close()


def test_a_switch_out_of_wal_that_sqlite_declined_quietly_restores_nothing(
    tmp_path, live, monkeypatch
):
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3", people=[("Old",)]), backup)
    real = dbcopy.connect

    def connect(path, mode):
        found = real(path, mode)
        return KeepsWal(found) if Path(path) == live else found

    monkeypatch.setattr(dbcopy, "connect", connect)
    with pytest.raises(dbcopy.CopyError, match=r"in use \(wal\); stop the portal"):
        dbcopy.restore(backup, live, KNOWN)
    assert people(live) == ["Ann", "Bob"]


def test_a_restore_never_writes_its_source(tmp_path, live):
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3"), backup)
    backup.chmod(0o400)
    before = backup.read_bytes()
    dbcopy.restore(backup, live, KNOWN)
    assert backup.read_bytes() == before
    assert sorted(
        p.name for p in tmp_path.iterdir() if p.name.startswith("backup")
    ) == ["backup.sqlite3"]


def test_a_wal_copy_restores_from_a_read_only_directory(tmp_path, live):
    # As the restore one-off mounts the staged copy (read-only), and the
    # installer's snapshot may be in WAL mode: opened writable, SQLite
    # would need a -shm file beside it and refuse the copy. (Root reads
    # past the directory's mode, so as root this shows less.)
    staged = tmp_path / "restoring"
    staged.mkdir()
    copy = made(staged / "sync.sqlite3", people=[("Cy",)])
    assert pragma(copy, "journal_mode") == "wal"
    staged.chmod(0o555)
    try:
        dbcopy.restore(copy, live, KNOWN)
        assert sorted(p.name for p in staged.iterdir()) == ["sync.sqlite3"]
    finally:
        staged.chmod(0o755)
    assert people(live) == ["Cy"]


@pytest.mark.parametrize("odd", ["a?mode=ro", "b#c", "d%41"])
def test_a_path_with_uri_characters_is_read_as_a_path(tmp_path, live, odd):
    # The paths go to SQLite as URIs: ?, # and % must reach it as a
    # file's name, not as the URI's query, fragment or an escape.
    where = tmp_path / "odd"
    where.mkdir()
    copy = where / f"{odd}.sqlite3"
    dbcopy.backup(live, copy)
    assert people(copy) == ["Ann", "Bob"]
    other = made(where / f"{odd}-live.sqlite3", people=[("Di",)])
    dbcopy.restore(copy, other, KNOWN)
    assert people(other) == ["Ann", "Bob"]
    # Nothing went to a name cut at the URI's characters.
    assert all(p.name.startswith(odd) for p in where.iterdir())


# The management commands.


@pytest.fixture
def current(monkeypatch, live):
    """The bootstrap the commands read, naming ``live``."""
    monkeypatch.setattr(
        runtime, "current", lambda: types.SimpleNamespace(database=live)
    )
    return live


def test_the_backup_command_writes_the_copy(tmp_path, current):
    copy = tmp_path / "copy.sqlite3"
    call_command("backup", str(copy))
    assert people(copy) == ["Ann", "Bob"]


def test_the_backup_command_refuses_a_path_that_exists(tmp_path, current):
    copy = tmp_path / "copy.sqlite3"
    copy.write_bytes(b"x")
    with pytest.raises(CommandError, match="exists already; a backup is never"):
        call_command("backup", str(copy))
    assert copy.read_bytes() == b"x"


def test_the_backup_command_says_why_no_backup_was_made(tmp_path, monkeypatch):
    missing = tmp_path / "missing.sqlite3"
    monkeypatch.setattr(
        runtime, "current", lambda: types.SimpleNamespace(database=missing)
    )
    with pytest.raises(CommandError, match="no backup was made"):
        call_command("backup", str(tmp_path / "copy.sqlite3"))


def test_the_restore_command_restores_and_refuses_what_is_not_syncs(tmp_path, current):
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3", people=[("Old",)]), backup)
    call_command("restore", str(backup))
    assert people(current) == ["Old"]
    other = tmp_path / "other"
    other.write_bytes(b"")
    with pytest.raises(CommandError, match="not a whole Sync database"):
        call_command("restore", str(other))
    assert people(current) == ["Old"]


def test_the_restore_command_only_looks_if_it_is_told_to(tmp_path, current, capsys):
    backup = made(tmp_path / "old.sqlite3", people=[("Old",)])
    call_command("restore", "--check", str(backup))
    assert "can use the backup, once migrate has" in capsys.readouterr().out
    assert people(current) == ["Ann", "Bob"]
    whole = made(tmp_path / "whole.sqlite3", more=dbcopy.image_migrations() - {FIRST})
    call_command("restore", "--check", str(whole))
    assert capsys.readouterr().out == "This release can use the backup.\n"


@pytest.mark.parametrize("words", [("restore",), ("restore", "--check")])
def test_a_newer_backup_ends_the_command_with_1_and_the_reason_last(
    tmp_path, current, capsys, words
):
    newer = made(tmp_path / "newer.sqlite3", more=[("sync_core", "9999_later")])
    with pytest.raises(SystemExit) as ended:
        cli.run_command(words[0], [*words[1:], str(newer)])
    assert ended.value.code == 1
    # The host's tools show the last line, if it begins like this (``failed.OWN``).
    (line,) = capsys.readouterr().err.splitlines()
    assert line.startswith("CommandError: ") and "sync_core.9999_later" in line
    assert people(current) == ["Ann", "Bob"]


def test_the_commands_are_syncs_and_run_no_check():
    from parishkit.sync.core.management.commands import backup, restore

    for module in (backup, restore):
        assert module.Command.requires_system_checks == []
    assert Path(backup.__file__).parent.name == "commands"
