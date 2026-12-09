"""Copies of Sync's database: the online backup and the restore.

The host command's ``backup DIR`` and the installer's restore run these in
a one-off container of the installed image, as the image's user, through
``parishkit-sync backup PATH`` and ``parishkit-sync restore PATH`` (the
host-tooling spec's Backup and restore). The host fixes PATH, a file in a
directory it mounts for the one-off; no caller chooses it.

- **The backup** (``backup``): SQLite's online backup API, in one step,
  reads a consistent copy of the live database while the portal runs (its
  write-ahead log included). The copy is made one file (``journal_mode``
  DELETE, no write-ahead log) and must pass ``quick_check``; PATH must not
  exist, so a backup is never written over anything.
- **The restore** (``restore``, R-OTH-12): only a Sync database is
  restored. SQLite opens an empty file, or another program's, as a
  database that passes its checks, and restoring that would empty the
  live one, so the copy must hold Django's migration table with Sync's
  core migrations in it, and Sync's core settings table, as well as pass
  ``quick_check``, before anything is written. The live database is in
  WAL mode, which the backup API cannot write over with pages of another
  size, so it is put in DELETE mode first and back in WAL mode after
  (SQLite must say it is); the result must pass ``quick_check`` too. The
  portal is stopped meanwhile (the installer stops it first, 7.6), and a
  live database another connection still holds is refused before
  anything is written (``leave_wal``).
"""

import contextlib
import os
import sqlite3
from pathlib import Path
from urllib.parse import quote

# The tables only a Sync database has, and the app whose migrations it
# must have run.
SYNC_TABLES = frozenset({"django_migrations", "sync_core_coresettings"})
SYNC_APP = "sync_core"


class CopyError(Exception):
    """A copy that failed its checks: its message says which, and that
    nothing was made or restored."""


def connect(path, mode):
    """Open the SQLite database at ``path`` with the URI ``mode`` (``rw``,
    or ``ro&immutable=1``): never creating one. The path is
    percent-encoded, so one holding ``?``, ``#`` or ``%`` is read as a
    path, not as the URI's parts."""
    return sqlite3.connect(f"file:{quote(str(path))}?mode={mode}", uri=True)


def problem(connection):
    """Why a database fails ``quick_check``, or None if it passes. A file
    SQLite cannot read (malformed, encrypted) fails with its own words."""
    try:
        found = connection.execute("PRAGMA quick_check").fetchone()[0]
    except sqlite3.DatabaseError as error:
        return str(error)
    return None if found == "ok" else found


def not_sync(connection):
    """Why a database is not one of Sync's, or None if it is."""
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if not tables >= SYNC_TABLES:
            return "it lacks Sync's tables"
        ran = connection.execute(
            "SELECT count(*) FROM django_migrations WHERE app = ?", (SYNC_APP,)
        ).fetchone()[0]
    except sqlite3.DatabaseError as error:
        return str(error)
    return None if ran else "it has none of Sync's migrations"


def backup(source, target):
    """Write an online, consistent copy of the database ``source`` to the
    new file ``target`` (``FileExistsError`` if anything is there, a link
    included); ``CopyError`` if the copy fails its check. A copy that
    fails is removed: no part of one is left at ``target``."""
    target = Path(target)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    os.close(os.open(target, flags, 0o600))
    try:
        with (
            contextlib.closing(connect(source, "rw")) as live,
            contextlib.closing(connect(target, "rw")) as copy,
        ):
            # One step (pages=-1): the copy is of one moment, the
            # write-ahead log's committed pages included.
            live.backup(copy)
            # The copy takes page 1, and so WAL mode, from a WAL source:
            # it is one file only once SQLite says it left WAL mode.
            mode = copy.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
            found = None if mode == "delete" else f"it stayed in {mode} mode"
            found = found or problem(copy)
        if found:
            raise CopyError(f"the backup failed its check: {found}")
    except BaseException:
        with contextlib.suppress(OSError):
            target.unlink()
        raise


def leave_wal(live):
    """Put the live database in DELETE mode, or raise ``CopyError`` if it
    is in use. SQLite cannot leave WAL mode while another connection has
    the database open: it says the database is locked, or keeps WAL mode
    and returns that, raising nothing, so the mode it returns is checked
    too. A portal still running would otherwise have the copy written
    under it, or the backup API fail with an opaque read-only error.

    A database already in DELETE mode leaves it at once, whoever has it
    open, so an exclusive lock is then taken and let go, never waiting
    (busy timeout 0): a connection that holds any lock (one reading or
    writing) refuses it. One open but idle in DELETE mode holds no lock
    and cannot be seen; the copy's own writes then take SQLite's locks as
    any writer's would."""
    live.execute("PRAGMA busy_timeout = 0")
    try:
        mode = live.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
        if mode == "delete":
            live.execute("BEGIN EXCLUSIVE")
            live.execute("ROLLBACK")
    except sqlite3.OperationalError as error:
        mode = str(error)
    if mode != "delete":
        raise CopyError(
            f"the live database is in use ({mode}); stop the portal; nothing "
            "was restored"
        )


def restore(source, target):
    """Restore the copy ``source`` into the database ``target``, once
    ``source`` is shown to be a whole Sync database (``CopyError``
    otherwise, before anything is written); ``CopyError`` too if the
    restored database fails its check."""
    with contextlib.closing(connect(source, "ro&immutable=1")) as copy:
        found = problem(copy) or not_sync(copy)
        if found:
            raise CopyError(
                f"the file to restore is not a whole Sync database ({found}); "
                "nothing was restored"
            )
        with contextlib.closing(connect(target, "rw")) as live:
            # The backup API cannot write a WAL database whose page size
            # differs from the copy's: out of WAL mode first, back after.
            leave_wal(live)
            copy.backup(live)
            mode = live.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            found = None if mode == "wal" else f"it stayed in {mode} mode, not WAL"
            found = found or problem(live)
    if found:
        raise CopyError(f"the restored database failed its check: {found}")
