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
import errno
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
# A migration whose name ``made`` writes as text that is not UTF-8.
NOT_UTF_8 = ("new", "not UTF-8")
# The migrations of ``made``'s databases, and of the release that restores them.
FIRST, SECOND = ("sync_core", "0001_initial"), ("sync_core", "0002_more")
RELEASE = dbcopy.Release(frozenset({FIRST, SECOND}), {"alpha": 2, "beta": 1})


def made(path, page_size=4096, wal=True, sync=True, people=PEOPLE, more=(), saved=()):
    """An SQLite database at ``path`` shaped as Sync's (its migration
    table with a core migration, its core settings table), WAL like the
    live one, with ``people``, ``more`` migrations and the ``saved`` versions of
    modules' settings (module, number, version of their form); return its path."""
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
        "INSERT INTO django_migrations (app, name, applied) "
        "VALUES (?, CASE WHEN ?2 = 'not UTF-8' THEN CAST(x'ff41' AS TEXT) ELSE ?2 END, "
        "'now')",
        more,
    )
    if saved:
        connection.execute(
            f"CREATE TABLE {dbcopy.REVISIONS} (module TEXT, number INTEGER, "
            "config_version INTEGER)"
        )
        connection.executemany(
            f"INSERT INTO {dbcopy.REVISIONS} VALUES (?, ?, ?)", saved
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


# Who is signed in (#2590).

KEY, SECRET = "k3y-of-a-session", "what-a-session-holds"


def signed_in(path, many=400):
    """Sessions in the database at ``path`` as use leaves them: some ended, some
    written again in another size, some larger than a page; return the keys that are
    there."""
    with contextlib.closing(sqlite3.connect(path)) as connection:
        connection.executescript(
            f"CREATE TABLE {dbcopy.SESSIONS} (session_key VARCHAR(40) NOT NULL PRIMARY "
            "KEY, session_data TEXT NOT NULL, expire_date DATETIME NOT NULL);"
            f"CREATE INDEX ends ON {dbcopy.SESSIONS} (expire_date);"
        )
        keys = [f"{KEY}-{n:05}" for n in range(many)]
        connection.executemany(
            f"INSERT INTO {dbcopy.SESSIONS} VALUES (?, ?, ?)",
            [(key, SECRET * (1 + n % 400), n) for n, key in enumerate(keys)],
        )
        connection.executemany(
            f"DELETE FROM {dbcopy.SESSIONS} WHERE session_key = ?",
            [(key,) for key in keys[::2]],
        )
        connection.executemany(
            f"UPDATE {dbcopy.SESSIONS} SET session_data = ? WHERE session_key = ?",
            [(SECRET * 9, key) for key in keys[1::4]],
        )
        connection.commit()
    return keys[1::2]


def sessions(path):
    """The sessions' keys in the database at ``path``."""
    with contextlib.closing(sqlite3.connect(path)) as connection:
        rows = connection.execute(f"SELECT session_key FROM {dbcopy.SESSIONS}")
        return sorted(key for (key,) in rows)


def traces(path):
    """How often a session's key or data is in the bytes of the file at ``path``."""
    data = path.read_bytes()
    return data.count(KEY.encode()) + data.count(SECRET.encode())


def test_a_backup_has_no_trace_of_a_session(tmp_path, live):
    keys = signed_in(live)
    # The premise: the rows alone deleted, all of it can still be read in the file.
    # (Debian's SQLite overwrites them unless it is told not to, but not all of it.)
    deleted = tmp_path / "deleted.sqlite3"
    dbcopy.backup(live, deleted, sessions=True)
    with contextlib.closing(sqlite3.connect(deleted)) as connection:
        connection.execute("PRAGMA secure_delete = OFF")
        connection.execute(f"DELETE FROM {dbcopy.SESSIONS}")
        connection.commit()
    assert sessions(deleted) == [] and traces(deleted) > len(keys)
    where = tmp_path / "backup"
    where.mkdir()
    copy = where / "sync.sqlite3"
    dbcopy.backup(live, copy)
    assert sessions(copy) == [] and traces(copy) == 0
    assert people(copy) == ["Ann", "Bob"]
    assert pragma(copy, "quick_check") == "ok"
    assert copy.stat().st_mode & 0o777 == 0o600
    # Nor is the first copy, which had them, left beside it.
    assert [each.name for each in where.iterdir()] == ["sync.sqlite3"]
    # Who is signed in now stays so.
    assert sessions(live) == keys


def test_an_updates_snapshot_keeps_who_is_signed_in(tmp_path, live):
    keys = signed_in(live)
    copy = tmp_path / "copy.sqlite3"
    dbcopy.backup(live, copy, sessions=True)
    assert sessions(copy) == keys
    dbcopy.restore(copy, live, RELEASE)
    assert sessions(live) == keys


def test_after_a_backup_is_restored_everybody_signs_in_again(tmp_path, live):
    signed_in(live)
    copy = tmp_path / "copy.sqlite3"
    dbcopy.backup(live, copy)
    assert dbcopy.check(copy, RELEASE) == 1
    dbcopy.restore(copy, live, RELEASE)
    assert sessions(live) == [] and people(live) == ["Ann", "Bob"]


@pytest.mark.parametrize("fails", ["first", "second"])
def test_a_backup_that_fails_leaves_neither_copy(tmp_path, live, monkeypatch, fails):
    signed_in(live)
    where = tmp_path / "backup"
    where.mkdir()
    answers = iter(["page 3 is never used"] if fails == "first" else [None, "page 4"])

    def problem(connection):
        if found := next(answers):
            # As SQLite leaves them on some full disks.
            for name in ("sync.sqlite3", "sync.sqlite3.whole"):
                (where / f"{name}-journal").write_bytes(bytes(1024))
        return found

    monkeypatch.setattr(dbcopy, "problem", problem)
    with pytest.raises(dbcopy.CopyError, match="failed its check: page"):
        dbcopy.backup(live, where / "sync.sqlite3")
    assert list(where.iterdir()) == []


@pytest.mark.parametrize("sessions", [False, True])
def test_a_full_disk_is_told_with_the_room_that_a_backup_needs(
    tmp_path, live, monkeypatch, sessions
):
    """SQLite's own error, from a copy that may not grow."""
    where = tmp_path / "backup"
    where.mkdir()
    real = dbcopy.connect

    def connect(path, mode):
        connection = real(path, mode)
        if Path(path).parent == where:
            connection.execute("PRAGMA max_page_count = 1")
        return connection

    monkeypatch.setattr(dbcopy, "connect", connect)
    with pytest.raises(dbcopy.CopyError, match="twice the database's size free.*1 MiB"):
        dbcopy.backup(live, where / "sync.sqlite3", sessions=sessions)
    assert list(where.iterdir()) == []


def test_other_errors_keep_their_own_words():
    other = sqlite3.OperationalError("disk I/O error")
    other.sqlite_errorcode = sqlite3.SQLITE_IOERR
    assert not dbcopy.full(other) and not dbcopy.full(sqlite3.Error("closed"))
    assert dbcopy.full(OSError(errno.ENOSPC, "")) and dbcopy.full(
        OSError(errno.EDQUOT, "")
    )
    assert not dbcopy.full(OSError(errno.EACCES, ""))


def test_a_database_that_is_too_large_is_refused_before_it_is_copied(
    tmp_path, live, monkeypatch
):
    """Its free pages don't count: the backup has none."""
    with contextlib.closing(sqlite3.connect(live)) as connection:
        connection.execute("CREATE TABLE gone AS SELECT zeroblob(100000) AS much")
        connection.execute("DROP TABLE gone")
        connection.commit()
    size, used = dbcopy.sizes(live)
    assert size > used + 90_000
    copy = tmp_path / "copy.sqlite3"
    monkeypatch.setattr(dbcopy, "LARGEST", used - 1)
    with monkeypatch.context() as patched:
        patched.setattr(dbcopy, "new_file", lambda path: pytest.fail("it began"))
        with pytest.raises(dbcopy.CopyError, match="and a backup at most"):
            dbcopy.backup(live, copy)
    # An update has its own look, with words of its own.
    dbcopy.backup(live, tmp_path / "snapshot.sqlite3", sessions=True)
    monkeypatch.setattr(dbcopy, "LARGEST", used)
    dbcopy.backup(live, copy)
    assert people(copy) == ["Ann", "Bob"] and copy.stat().st_size <= used


def test_a_backup_that_is_written_anew_keeps_the_files_own_settings(tmp_path):
    """The removal of old logs relies on ``auto_vacuum`` (``logbook.retention``)."""
    live = tmp_path / "live.sqlite3"
    kept = {
        "page_size": 8192,
        "auto_vacuum": 2,
        "user_version": 7,
        "application_id": 9,
    }
    with contextlib.closing(sqlite3.connect(live)) as connection:
        for name, value in kept.items():
            connection.execute(f"PRAGMA {name} = {value}")
    made(live, page_size=8192)
    signed_in(live)
    copy = tmp_path / "copy.sqlite3"
    dbcopy.backup(live, copy)
    for path in (live, copy):
        assert {name: pragma(path, name) for name in kept} == kept


def test_the_table_of_sessions_is_djangos():
    """Under another name the sessions would stay in each backup, without a word."""
    from django.conf import settings
    from django.contrib.sessions.models import Session

    assert Session._meta.db_table == dbcopy.SESSIONS
    assert settings.SESSION_ENGINE == "django.contrib.sessions.backends.db"


# The restore.


def test_a_restore_puts_the_backup_in_place_and_wal_back(tmp_path, live):
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3", people=[("Old",)]), backup)
    dbcopy.restore(backup, live, RELEASE)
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
    dbcopy.restore(backup, live, RELEASE)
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
            "not a whole database of Sync's",
        ),
    ],
    ids=["empty", "not-sqlite", "no-migrations", "another-programs", "damaged"],
)
def test_only_a_whole_sync_database_is_restored(tmp_path, live, make, said):
    other = tmp_path / "other.sqlite3"
    make(other)
    before = live.read_bytes()
    with pytest.raises(dbcopy.CopyError, match="Nothing was changed.") as refused:
        dbcopy.restore(other, live, RELEASE)
    assert said in str(refused.value)
    assert live.read_bytes() == before
    assert people(live) == ["Ann", "Bob"]


@pytest.mark.parametrize(
    ("more", "named"),
    [
        # Newer by one migration, be it of the same release's next build or later.
        ([SECOND, ("sync_core", "0003_next")], "sync_core.0003_next"),
        ([("sync_new", "0001_initial")], "sync_new.0001_initial"),
        (
            [("sync_core", f"000{number}_x") for number in range(3, 8)],
            "sync_core.0003_x, sync_core.0004_x, sync_core.0005_x and 2 more",
        ),
        # A name can be anything in a file that somebody gives: none is shown then.
        ([("a\n\x1b[2J", "b")], "1 with no usable name"),
        ([(None, b"\xff"), ("new", "0001_x")], "new.0001_x and 1 more"),
        ([NOT_UTF_8, ("new", "0001_x")], "new.0001_x and 1 more"),
        # Neither an app nor a migration can have a hyphen: Python imports both.
        ([("new", "0000-x"), ("new", "0001_x")], "new.0001_x and 1 more"),
    ],
    ids=["one", "another-app", "several", "odd", "not-text", "not-utf-8", "hyphen"],
)
@pytest.mark.parametrize("only_look", [True, False])
def test_a_newer_releases_database_is_refused_but_never_called_damaged(
    tmp_path, live, more, named, only_look
):
    # Django's migrate would pass over what it does not know.
    newer = made(tmp_path / "newer.sqlite3", more=more)
    before = live.read_bytes()
    with pytest.raises(dbcopy.Newer) as refused:
        if only_look:
            dbcopy.check(newer, RELEASE)
        else:
            dbcopy.restore(newer, live, RELEASE)
    said = str(refused.value)
    # What to do comes before what only a helper reads: a log may cut a long line.
    assert said == (
        "This backup was made by a newer release of Sync. Choose one made before the "
        f"update. Nothing was changed. This release does not know: {named}."
    )
    assert said.isprintable()
    assert live.read_bytes() == before


@pytest.mark.parametrize(
    ("saved", "named"),
    [
        ([("alpha", 1, 3)], "the settings of alpha"),
        # The newest counts, in whatever order they are stored.
        ([("alpha", 10, 3), ("alpha", 9, 2)], "the settings of alpha"),
        (
            [("alpha", 1, 3), ("beta", 1, 2)],
            "the settings of alpha; the settings of beta",
        ),
        ([("alpha", 10, 2), ("alpha", 9, 3)], None),
        ([("alpha", 1, 1), ("beta", 1, 1)], None),
        # Nothing of this release reads the settings of a module that it doesn't have.
        ([("other", 1, 9)], None),
    ],
)
def test_settings_in_a_newer_form_are_a_newer_releases(tmp_path, live, saved, named):
    # Such a release may have no new migration at all.
    backup = made(tmp_path / "backup.sqlite3", people=[("Old",)], saved=saved)
    if named is None:
        assert dbcopy.check(backup, RELEASE) == 1
        return
    for act in (dbcopy.check, lambda *given: dbcopy.restore(given[0], live, given[1])):
        with pytest.raises(dbcopy.Newer) as refused:
            act(backup, RELEASE)
        assert str(refused.value).endswith(f"does not know: {named}.")
    assert people(live) == ["Ann", "Bob"]


@pytest.mark.parametrize("version", ["three", None, b"\x03", 1.5])
def test_a_table_that_makes_no_sense_is_no_crash(tmp_path, version):
    backup = made(tmp_path / "backup.sqlite3", saved=[("alpha", 1, version)])
    with pytest.raises(dbcopy.CopyError) as refused:
        dbcopy.check(backup, RELEASE)
    assert not isinstance(refused.value, dbcopy.Newer)
    assert str(refused.value) == (
        "This backup's tables cannot be read (its table of settings makes no sense). "
        "Nothing was changed."
    )
    # One that this release does not have is not judged by it.
    other = made(tmp_path / "other.sqlite3", saved=[("other", 1, version)])
    assert dbcopy.check(other, RELEASE) == 1


def test_a_table_of_settings_without_their_form_is_no_crash(tmp_path):
    backup = made(tmp_path / "backup.sqlite3")
    with contextlib.closing(sqlite3.connect(backup)) as connection:
        connection.execute(
            f"CREATE TABLE {dbcopy.REVISIONS} (module TEXT, number INTEGER)"
        )
    with pytest.raises(dbcopy.CopyError, match="no such column") as refused:
        dbcopy.check(backup, RELEASE)
    assert not isinstance(refused.value, dbcopy.Newer)


@pytest.mark.parametrize("lost", [1, 100, 4095, 4096, 5000])
def test_a_backup_that_lost_its_end_is_refused(tmp_path, live, lost):
    # SQLite's own check passes one that lost a part of its last page.
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(live, backup)
    whole = backup.read_bytes()
    backup.write_bytes(whole[:-lost])
    for act in (dbcopy.check, lambda *given: dbcopy.restore(given[0], live, given[1])):
        with pytest.raises(dbcopy.CopyError, match="is not a whole") as refused:
            act(backup, RELEASE)
        assert str(refused.value).endswith("Nothing was changed.")
        if lost < 4096:
            assert "its end is missing" in str(refused.value)
    # More than it has to have does no harm.
    backup.write_bytes(whole + b"x" * lost)
    assert dbcopy.check(backup, RELEASE) == 1


@pytest.mark.parametrize(("more", "lacks"), [([], 1), ([SECOND], 0)])
def test_a_database_with_fewer_migrations_is_for_migrate_to_bring_up(
    tmp_path, live, more, lacks
):
    older = made(tmp_path / "older.sqlite3", people=[("Old",)], more=more)
    assert dbcopy.check(older, RELEASE) == lacks
    assert people(live) == ["Ann", "Bob"]
    dbcopy.restore(older, live, RELEASE)
    assert people(live) == ["Old"]


def test_a_look_at_a_file_says_what_is_no_database_of_syncs(tmp_path):
    other = tmp_path / "other.sqlite3"
    other.write_bytes(b"")
    with pytest.raises(dbcopy.CopyError, match="is not a whole database of Sync's"):
        dbcopy.check(other, RELEASE)


def test_a_backup_that_cannot_be_read_is_named(tmp_path, live):
    for path, why in ((tmp_path / "none", "No such file"), (tmp_path, "is not a file")):
        for act in (
            lambda path=path: dbcopy.check(path, RELEASE),
            lambda path=path: dbcopy.restore(path, live, RELEASE),
        ):
            with pytest.raises(dbcopy.CopyError, match=why) as refused:
                act()
            said = str(refused.value)
            assert str(path) in said and said.endswith("Nothing was changed.")
    assert not (tmp_path / "none").exists()


def test_sqlites_answer_of_several_lines_is_its_first_useful_one(live, monkeypatch):
    class Damaged:
        def execute(self, _):
            rows = (
                "*** in database main ***\nTree 5 page 9: btreeInitPage() fails\nmore"
            )
            return types.SimpleNamespace(fetchone=lambda: (rows,))

    assert dbcopy.problem(Damaged()) == "Tree 5 page 9: btreeInitPage() fails"
    assert dbcopy.first("\n *** x ***\n") == "SQLite does not say why"


def test_a_look_disturbs_no_sync_that_runs(tmp_path, live):
    backup = made(tmp_path / "backup.sqlite3")
    with contextlib.closing(sqlite3.connect(live, isolation_level=None)) as portal:
        portal.execute("BEGIN IMMEDIATE")
        portal.execute("INSERT INTO person VALUES ('Cy')")
        assert dbcopy.check(backup, RELEASE) == 1
        portal.execute("COMMIT")
    assert people(live) == ["Ann", "Bob", "Cy"]


def test_what_this_release_knows_is_what_its_files_have(monkeypatch):
    from parishkit.sync.modules import registry

    release = dbcopy.this_release()
    assert release.modules == {x.name: x.config_version for x in registry.all()}
    known = release.migrations
    assert {FIRST, ("auth", "0001_initial"), ("sync_jobs", "0001_initial")} <= known
    for app, name in known:
        assert dbcopy.NAME.fullmatch(app) and dbcopy.NAME.fullmatch(name)


def test_a_migration_that_a_later_one_replaces_is_known_still(monkeypatch):
    # Django's graph leaves it out once the one that replaces it has been applied, and
    # a backup from before has it.
    from django.db.migrations.loader import MigrationLoader

    squashed = types.SimpleNamespace(replaces=[("sync_core", "0001_initial")])

    def load(loader, *_, **__):
        loader.disk_migrations = {FIRST: 1, SECOND: squashed}
        loader.graph = types.SimpleNamespace(nodes={SECOND: squashed})

    monkeypatch.setattr(MigrationLoader, "__init__", load)
    assert dbcopy.this_release().migrations == {FIRST, SECOND}


def test_a_disk_that_fills_up_leaves_the_old_database(tmp_path, live, monkeypatch):
    many = [(f"person {number}" * 20,) for number in range(2000)]
    backup = made(tmp_path / "backup.sqlite3", people=many)
    real = dbcopy.connect

    def connect(path, mode):
        found = real(path, mode)
        if Path(path) == live:
            found.execute("PRAGMA max_page_count = 20")
        return found

    monkeypatch.setattr(dbcopy, "connect", connect)
    with pytest.raises(dbcopy.CopyError) as failed:
        dbcopy.restore(backup, live, RELEASE)
    assert str(failed.value) == (
        "The backup could not be put back (database or disk is full). Sync's old "
        "database is still there, with all that was in it."
    )
    assert people(live) == ["Ann", "Bob"]
    assert (pragma(live, "quick_check"), pragma(live, "journal_mode")) == ("ok", "wal")


@pytest.mark.parametrize("wal", [True, False])
def test_a_database_that_may_only_be_read_is_no_portal_that_runs(
    tmp_path, monkeypatch, wal
):
    live = made(tmp_path / "sync.sqlite3", wal=wal)
    backup = made(tmp_path / "backup.sqlite3")
    real = dbcopy.connect

    def connect(path, mode):
        return real(path, "ro" if Path(path) == live else mode)

    monkeypatch.setattr(dbcopy, "connect", connect)
    with pytest.raises(dbcopy.CopyError) as refused:
        dbcopy.restore(backup, live, RELEASE)
    said = str(refused.value)
    assert "in use" not in said and "Stop Sync" not in said
    # In DELETE mode only the writing itself finds it out.
    assert ("Nothing was changed." if wal else "old database is still there") in said
    assert ("cannot be written" if wal else "readonly database") in said
    monkeypatch.undo()
    assert people(live) == ["Ann", "Bob"]


def test_no_database_to_restore_into_is_said_and_none_is_made(tmp_path):
    backup, live = made(tmp_path / "backup.sqlite3"), tmp_path / "sync.sqlite3"
    with pytest.raises(dbcopy.CopyError, match="cannot be opened") as refused:
        dbcopy.restore(backup, live, RELEASE)
    assert str(live) in str(refused.value) and not live.exists()


def test_a_restore_that_fails_its_check_says_so(tmp_path, live, monkeypatch):
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3"), backup)
    answers = iter([None, "row 1 missing from index"])
    monkeypatch.setattr(dbcopy, "problem", lambda connection: next(answers))
    with pytest.raises(dbcopy.CopyError, match="restored database failed its check"):
        dbcopy.restore(backup, live, RELEASE)


def test_going_back_to_wal_may_fail_once_the_backup_is_in_place(
    tmp_path, live, monkeypatch
):
    class NoWal:
        def __init__(self, real):
            self.real = real

        def execute(self, sql, *args):
            if sql == "PRAGMA journal_mode=WAL":
                raise sqlite3.OperationalError("disk I/O error")
            return self.real.execute(sql, *args)

        def close(self):
            self.real.close()

    class Copy(sqlite3.Connection):
        def backup(self, target):
            super().backup(target.real)

    def connect(path, mode):
        name = f"file:{path}?mode={mode}"
        if Path(path) == live:
            return NoWal(sqlite3.connect(name, uri=True))
        return sqlite3.connect(name, uri=True, factory=Copy)

    backup = made(tmp_path / "backup.sqlite3", people=[("Old",)])
    monkeypatch.setattr(dbcopy, "connect", connect)
    with pytest.raises(dbcopy.CopyError) as failed:
        dbcopy.restore(backup, live, RELEASE)
    assert str(failed.value) == (
        "The backup is in place, but the restored database failed its check: it cannot "
        "go back to WAL mode (disk I/O error)."
    )
    monkeypatch.undo()
    assert people(live) == ["Old"]


@pytest.mark.parametrize(
    ("code", "says"),
    [
        # The more exact forms of both errors count too.
        (sqlite3.SQLITE_BUSY_RECOVERY, "is in use"),
        (sqlite3.SQLITE_LOCKED_SHAREDCACHE, "is in use"),
        (sqlite3.SQLITE_IOERR_WRITE, "cannot be written"),
    ],
)
def test_sqlites_more_exact_errors_are_of_their_kind(code, says):
    error = sqlite3.OperationalError("its words")
    error.sqlite_errorcode = code

    class Live:
        def execute(self, sql):
            if "journal_mode" in sql:
                raise error

    with pytest.raises(dbcopy.CopyError, match=says):
        dbcopy.leave_wal(Live())


def test_a_live_database_another_connection_holds_is_never_restored(tmp_path, live):
    # A portal the installer failed to stop: its connection has read the
    # WAL database, so SQLite cannot take it out of WAL mode.
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3", people=[("Old",)]), backup)
    with contextlib.closing(sqlite3.connect(live, isolation_level=None)) as portal:
        assert portal.execute("SELECT count(*) FROM person").fetchone() == (2,)
        with pytest.raises(dbcopy.CopyError) as refused:
            dbcopy.restore(backup, live, RELEASE)
    assert "Sync's database is in use" in str(refused.value)
    assert "Stop Sync first. Nothing was changed." in str(refused.value)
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
                dbcopy.restore(backup, live, RELEASE)
            # Never waiting for the lock (SQLite's default waits 5 s).
            assert time.monotonic() - started < 4
        finally:
            release.cancel()
            release.join()
    assert "Sync's database is in use (database is locked)" in str(refused.value)
    assert "Stop Sync first. Nothing was changed." in str(refused.value)
    assert people(live) == ["Ann", "Bob"]


def test_a_delete_mode_database_no_one_holds_restores(tmp_path):
    live = made(tmp_path / "sync.sqlite3", wal=False)
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3", people=[("Old",)]), backup)
    dbcopy.restore(backup, live, RELEASE)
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
        dbcopy.restore(backup, live, RELEASE)
    assert str(failed.value) == (
        "The backup is in place, but the restored database failed its check: it "
        "stayed in delete mode, not WAL."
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
    with pytest.raises(dbcopy.CopyError, match=r"in use \(wal\)\. Stop Sync"):
        dbcopy.restore(backup, live, RELEASE)
    assert people(live) == ["Ann", "Bob"]


def test_a_restore_never_writes_its_source(tmp_path, live):
    backup = tmp_path / "backup.sqlite3"
    dbcopy.backup(made(tmp_path / "old.sqlite3"), backup)
    backup.chmod(0o400)
    before = backup.read_bytes()
    dbcopy.restore(backup, live, RELEASE)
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
        assert dbcopy.check(copy, RELEASE) == 1
        dbcopy.restore(copy, live, RELEASE)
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
    dbcopy.restore(copy, other, RELEASE)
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
    keys = signed_in(current)
    call_command("backup", str(copy))
    assert people(copy) == ["Ann", "Bob"] and sessions(copy) == []
    kept = tmp_path / "kept.sqlite3"
    call_command("backup", "--keep-sessions", str(kept))
    assert sessions(kept) == keys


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
    for words in ((), ("--check",)):
        with pytest.raises(CommandError, match="not a whole database") as refused:
            call_command("restore", *words, str(other))
        assert refused.value.returncode == 1
        with pytest.raises(CommandError, match="No such file") as refused:
            call_command("restore", *words, str(tmp_path / "none"))
        assert refused.value.returncode == 1
    assert people(current) == ["Old"]


def test_the_restore_command_only_looks_if_it_is_told_to(tmp_path, current, capsys):
    backup = made(tmp_path / "old.sqlite3", people=[("Old",)])
    call_command("restore", "--check", str(backup))
    # Words for a person go to standard error: a tool reads the other.
    wrote = capsys.readouterr()
    assert "can use the backup, once migrate has" in wrote.err and wrote.out == ""
    assert people(current) == ["Ann", "Bob"]
    more = dbcopy.this_release().migrations - {FIRST}
    whole = made(tmp_path / "whole.sqlite3", more=more)
    call_command("restore", "--check", str(whole))
    assert capsys.readouterr().err == "This release can use the backup.\n"


@pytest.mark.parametrize("words", [("restore",), ("restore", "--check")])
def test_a_newer_backup_ends_the_command_with_5_and_the_reason_last(
    tmp_path, current, capsys, words
):
    newer = made(tmp_path / "newer.sqlite3", more=[("sync_core", "9999_later")])
    with pytest.raises(SystemExit) as ended:
        cli.run_command(words[0], [*words[1:], str(newer)])
    assert ended.value.code == 5
    # The host's tools show the last line, if it begins like this (``failed.OWN``).
    (line,) = capsys.readouterr().err.splitlines()
    assert line.startswith("CommandError: ") and "sync_core.9999_later" in line
    assert people(current) == ["Ann", "Bob"]


def test_the_commands_are_syncs_and_run_no_check():
    from parishkit.sync.core.management.commands import backup, restore

    for module in (backup, restore):
        assert module.Command.requires_system_checks == []
    assert Path(backup.__file__).parent.name == "commands"
