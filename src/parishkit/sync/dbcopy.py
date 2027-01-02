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
- **A backup has no sessions** (#2590), or whoever reads one could go on as an
  administrator who is signed in. Only an update's snapshot keeps them
  (``sessions``). Deleting the rows is not enough: SQLite leaves what they held
  in the file, even with ``secure_delete``, as rows move between pages. So they
  are deleted in a first copy, and ``VACUUM INTO`` writes the backup from that:
  a new file, of what is still there alone.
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
- **Whether this release can use a copy** (``usable``) is asked first, and
  alone by ``parishkit-sync restore --check PATH``. A whole database of a newer
  release is refused (``Newer``): Django's ``migrate`` passes over a migration
  that it does not know, and this release's code would then run on the newer
  tables, or on a module's settings in a newer form. One of an older release is
  good, as ``migrate``, which follows a restore, brings it up.
"""

import contextlib
import dataclasses
import errno
import os
import re
import sqlite3
import stat
from pathlib import Path
from urllib.parse import quote

# The tables only a Sync database has, and the app whose migrations it
# must have run.
MIGRATIONS = "django_migrations"
SYNC_TABLES = frozenset({MIGRATIONS, "sync_core_coresettings"})
SYNC_APP = "sync_core"
# A migration's app and name, and a module's, as they may be shown: a file to
# restore can hold any text there.
NAME = re.compile(r"[A-Za-z0-9_]{1,100}")
# Where each saved version of a module's settings is, with the version of their form.
REVISIONS = "sync_modules_configrevision"
UNCHANGED = "Nothing was changed."
# **The migrations that have left Sync**, as pairs of app and name: those of a
# module, or of a package, that an older release had, and those that a later one
# replaced and whose files are gone. A database keeps their rows for good, and
# without this list this release would refuse its own. A name is never taken off
# it (``tests/sync/test_migrations_list.py``).
LEFT = frozenset()
# Django's table of who is signed in: each row's key is as good as the cookie.
SESSIONS = "django_session"
# The largest backup, as root copies no more (``host.backup.LARGEST``).
LARGEST = 2 * 1024**3
MIB = 1024**2
# What SQLite may leave beside a file that it could not finish.
BESIDE = ("-journal", "-wal", "-shm")
# SQLite's errors for a database that another connection has.
IN_USE = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


@dataclasses.dataclass(frozen=True)
class Release:
    """What a release knows: its ``migrations``, pairs of app and name, and its
    ``modules``, each by its name with the newest version of its settings' form; and
    the migrations that older ones had and it has no more, ``left``."""

    migrations: frozenset
    modules: dict
    left: frozenset = frozenset()


def this_release():
    """What this release knows. The migrations are those of its files: in Django's
    graph, one that a later one replaces is missing."""
    from django.db.migrations.loader import MigrationLoader

    from .modules import registry

    loader = MigrationLoader(None, ignore_no_migrations=True)
    return Release(
        frozenset(loader.disk_migrations),
        {each.name: each.config_version for each in registry.all()},
        LEFT,
    )


class CopyError(Exception):
    """A copy that failed its checks: its message says which, and that
    nothing was made or changed."""


class Newer(CopyError):
    """A whole database of a release that is newer than this one."""


def as_text(text):
    """A text of a database. One that is not UTF-8 is a name that nobody knows, and
    no failure."""
    return text.decode("utf-8", "replace")


def connect(path, mode):
    """Open the SQLite database at ``path`` with the URI ``mode`` (``rw``,
    or ``ro&immutable=1``): never creating one. The path is
    percent-encoded, so one holding ``?``, ``#`` or ``%`` is read as a
    path, not as the URI's parts."""
    return sqlite3.connect(f"file:{quote(str(path))}?mode={mode}", uri=True)


def first(text):
    """The first line of SQLite's words that says something: an answer of its check
    may have several, under a heading that names the database. The host's tools show
    a message of one line alone (``host.failed``)."""
    lines = [line.strip() for line in str(text).splitlines()]
    useful = [line for line in lines if line and not line.startswith("***")]
    return (useful or ["SQLite does not say why"])[0]


def problem(connection):
    """Why a database fails ``quick_check``, or None if it passes. A file
    SQLite cannot read (malformed, encrypted) fails with its own words."""
    try:
        found = connection.execute("PRAGMA quick_check").fetchone()[0]
    except sqlite3.DatabaseError as error:
        return first(error)
    return None if found == "ok" else first(found)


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
        return first(error)
    return None if ran else "it has none of Sync's migrations"


def applied(connection):
    """The migrations that a database of Sync's has had, as pairs."""
    return set(connection.execute("SELECT app, name FROM django_migrations"))


def shapes(connection):
    """Each module that has settings in a database of Sync's, with the version of their
    form in the newest saved one; none before the release that first had modules."""
    there = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (REVISIONS,)
    ).fetchone()
    if there is None:
        return {}
    # SQLite gives the other columns of the row that has the maximum.
    rows = (
        f"SELECT module, config_version, max(number) FROM {REVISIONS} GROUP BY module"
    )
    return {module: version for module, version, _ in connection.execute(rows)}


def named(pairs, most=3):
    """Migrations for a message: the first ``most`` that have a name of the form
    of one, and how many more there are."""
    good = [
        f"{app}.{name}"
        for app, name in pairs
        if all(isinstance(part, str) and NAME.fullmatch(part) for part in (app, name))
    ]
    shown = sorted(good)[:most]
    if more := len(pairs) - len(shown):
        shown.append(f"{more} more" if shown else f"{more} with no usable name")
    return " and ".join(filter(None, [", ".join(shown[:-1]), shown[-1]]))


def unknown(copy, release):
    """What ``release`` does not know of Sync's database ``copy``, for whoever helps;
    nothing if it can use it. A module that it does not have at all is not judged by its
    settings, which nothing then reads. ``ValueError`` if a form has no number. A start
    on the live database asks the same (``startcheck``)."""
    found, forms = [], shapes(copy)
    ours = sorted(forms.keys() & release.modules.keys())
    if not all(isinstance(forms[module], int) for module in ours):
        raise ValueError("its table of settings makes no sense")
    if newer := applied(copy) - release.migrations - release.left:
        found.append(named(newer))
    found += [
        f"the settings of {module}"
        for module in ours
        if forms[module] > release.modules[module]
    ]
    return "; ".join(found)


def usable(copy, release):
    """Refuse (``CopyError``) the open database ``copy`` unless it is a whole one of
    Sync's, and (``Newer``) unless ``release`` knows all that is in it. Return how many
    of that release's migrations it still lacks."""
    if found := problem(copy) or not_sync(copy):
        raise CopyError(
            f"This backup is not a whole database of Sync's ({found}). {UNCHANGED}"
        )
    try:
        found = unknown(copy, release)
        lacks = len(release.migrations - applied(copy))
    except (sqlite3.DatabaseError, ValueError) as error:
        raise CopyError(
            f"This backup's tables cannot be read ({first(error)}). {UNCHANGED}"
        ) from None
    if found:
        # What to do comes first: a log may cut a long line.
        raise Newer(
            "This backup was made by a newer release of Sync. Choose one made before "
            f"the update. {UNCHANGED} This release does not know: {found}."
        )
    return lacks


def cut_short(copy, size):
    """Whether a file of ``size`` bytes lacks the end of the database ``copy`` in it.
    SQLite counts a last page that is there in part as a whole one, reads zeros for
    what is missing, and its check may pass. More bytes do no harm."""
    try:
        pages, each = (
            copy.execute(f"PRAGMA {name}").fetchone()[0]
            for name in ("page_count", "page_size")
        )
    except sqlite3.DatabaseError:
        return False  # It is no database, which ``problem`` says.
    return size < pages * each


@contextlib.contextmanager
def opened(source):
    """The file ``source``, open to be read alone and never changed."""
    try:
        file = os.stat(source)
        if not stat.S_ISREG(file.st_mode):
            raise CopyError(f"{source} is not a file. {UNCHANGED}")
        copy = connect(source, "ro&immutable=1")
    except (OSError, sqlite3.Error) as error:
        why = getattr(error, "strerror", None) or first(error)
        raise CopyError(f"{source} cannot be read ({why}). {UNCHANGED}") from None
    with contextlib.closing(copy):
        copy.text_factory = as_text
        if cut_short(copy, file.st_size):
            raise CopyError(
                "This backup is not a whole database of Sync's (its end is missing). "
                f"{UNCHANGED}"
            )
        yield copy


def check(source, release):
    """``usable`` of the file ``source`` alone: no other database is opened."""
    with opened(source) as copy:
        return usable(copy, release)


@contextlib.contextmanager
def new_file(path):
    """An empty new file at ``path``, the user's alone, for what then fills it
    (``FileExistsError`` if anything is there, a link included). If that fails, it
    is removed, and what SQLite left beside it."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    os.close(os.open(path, flags, 0o600))
    try:
        yield
    except BaseException:
        for end in ("", *BESIDE):
            with contextlib.suppress(OSError):
                path.with_name(path.name + end).unlink()
        raise


def one_whole_file(copy):
    """Have the new database ``copy`` be one file, and check it, or ``CopyError``."""
    # It takes page 1, and so WAL mode, from a WAL source: it is one file only once
    # SQLite says it left WAL mode.
    mode = copy.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
    found = None if mode == "delete" else f"it stayed in {mode} mode"
    if found := found or problem(copy):
        raise CopyError(f"the backup failed its check: {found}")


def copied(source, target):
    """Fill the new file ``target`` with the database ``source`` as it is."""
    with (
        contextlib.closing(connect(source, "rw")) as live,
        contextlib.closing(connect(target, "rw")) as copy,
    ):
        # One step (pages=-1): the copy is of one moment, the
        # write-ahead log's committed pages included.
        live.backup(copy)
        one_whole_file(copy)


def without_sessions(whole, target):
    """Fill the new file ``target`` with the database ``whole``, a copy that is then
    thrown away, but for its sessions."""
    with contextlib.closing(connect(whole, "rw")) as first_copy:
        there = first_copy.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (SESSIONS,),
        ).fetchone()
        if there:
            first_copy.execute(f"DELETE FROM {SESSIONS}")
            first_copy.commit()
        first_copy.execute("VACUUM INTO ?", (str(target),))
    with contextlib.closing(connect(target, "rw")) as copy:
        one_whole_file(copy)


def sizes(source):
    """The bytes of the live database ``source``: all, and without its free pages."""
    with contextlib.closing(connect(source, "rw")) as live:
        page, pages, free = (
            live.execute(f"PRAGMA {name}").fetchone()[0]
            for name in ("page_size", "page_count", "freelist_count")
        )
    return page * pages, page * (pages - free)


def full(error):
    """Whether ``error`` says that a filesystem, or a quota, is full."""
    if isinstance(error, OSError):
        return error.errno in (errno.ENOSPC, errno.EDQUOT)
    return getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL


def backup(source, target, sessions=False):
    """Write an online, consistent copy of the database ``source`` to the
    new file ``target`` (``FileExistsError`` if anything is there, a link
    included), without who is signed in unless ``sessions``; ``CopyError`` if the
    copy fails its check, there is no room for it, or it would be over ``LARGEST``.
    A copy that fails is removed: no part of one is left at ``target``, nor the
    first copy beside it."""
    target = Path(target)
    size, used = sizes(source)
    # Before two copies of it fill the disk. An update has looked for itself.
    if not sessions and used > LARGEST:
        raise CopyError(
            f"the database has {used // MIB:,} MiB, and a backup at most "
            f"{LARGEST // MIB:,} MiB"
        )
    try:
        with new_file(target):
            if sessions:
                copied(source, target)
                return
            whole = target.with_name(f"{target.name}.whole")
            with new_file(whole):
                # Checked before anything of it is written anew, which could hide
                # damage.
                copied(source, whole)
                without_sessions(whole, target)
                whole.unlink()
    except (sqlite3.Error, OSError) as error:
        if not full(error):
            raise
        # Two copies at a time: these, or this one and root's.
        raise CopyError(
            "the disk is full; the backup's filesystem needs about twice the "
            f"database's size free while a backup runs: {2 * size // MIB + 1:,} MiB"
        ) from None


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
    any writer's would.

    Any other error of SQLite's (a database that it may only read, a disk that
    fails) is no sign of a portal, and is said as it is."""
    live.execute("PRAGMA busy_timeout = 0")
    try:
        mode = live.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
        if mode == "delete":
            live.execute("BEGIN EXCLUSIVE")
            live.execute("ROLLBACK")
    except sqlite3.DatabaseError as error:
        # The low byte is the kind of error.
        if error.sqlite_errorcode & 0xFF not in IN_USE:
            raise CopyError(
                f"Sync's database cannot be written ({first(error)}). {UNCHANGED}"
            ) from None
        mode = str(error)
    if mode != "delete":
        raise CopyError(
            f"Sync's database is in use ({mode}). Stop Sync first. {UNCHANGED}"
        )


def restore(source, target, release):
    """Restore the copy ``source`` into the database ``target``, once ``source`` is
    shown to be a whole Sync database that ``release``, this one, can use (``usable``).

    Until the copy is written, a ``CopyError`` says that nothing was changed. SQLite
    writes it in one transaction, so one that fails (a full disk) leaves the old
    database, which the message says. After that it says that the backup is in
    place, whatever then fails."""
    with opened(source) as copy:
        usable(copy, release)
        try:
            opened_live = connect(target, "rw")
        except sqlite3.Error as error:
            raise CopyError(
                f"Sync's database, {target}, cannot be opened ({first(error)}). "
                f"{UNCHANGED}"
            ) from None
        with contextlib.closing(opened_live) as live:
            # The backup API cannot write a WAL database whose page size
            # differs from the copy's: out of WAL mode first, back after.
            leave_wal(live)
            try:
                copy.backup(live)
            except sqlite3.Error as error:
                with contextlib.suppress(sqlite3.Error):
                    live.execute("PRAGMA journal_mode=WAL")
                raise CopyError(
                    f"The backup could not be put back ({first(error)}). Sync's old "
                    "database is still there, with all that was in it."
                ) from None
            try:
                mode = live.execute("PRAGMA journal_mode=WAL").fetchone()[0]
            except sqlite3.Error as error:
                found = f"it cannot go back to WAL mode ({first(error)})"
            else:
                found = None if mode == "wal" else f"it stayed in {mode} mode, not WAL"
            found = found or problem(live)
    if found:
        raise CopyError(
            "The backup is in place, but the restored database failed its check: "
            f"{found}."
        )
