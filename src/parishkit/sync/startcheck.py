"""Whether this release may use Sync's database, asked before anything writes to it.

``parishkit-sync serve`` asks it first of all, each command that writes (``WRITES``)
right before it begins, and the host's tools by ``parishkit-sync check-database``.

- **A database that a newer release used last is refused.** Django passes over a
  migration that it does not know, so this release would run its jobs on tables, or on
  a module's settings, that it does not understand. ``dbcopy.unknown`` decides, as for
  a backup to restore, so the two never differ.
- **One that lacks migrations is refused too**, but for ``migrate``, which brings them.

**A refusal writes nothing**, not even to the log in the database. SQLite itself may
finish what a power cut left: it then takes back a transaction that was never
committed, as at every opening.
"""

import contextlib
import sqlite3
from dataclasses import dataclass

from . import dbcopy, maintenance_flag
from .version import VERSION

# The Django commands that write the database, as Django names them. ``restore`` has
# its own look, at the copy, and replaces the database; ``backup`` saves any.
MIGRATE = "migrate"
WRITES = frozenset(
    (MIGRATE, "recover", "setup", "rotate_key", "delete_key", "host_event")
)
HELP = "https://github.com/epiphany40223/parishkit/issues/2579"
UNOPENED = (
    "the database could not be opened. On an existing installation, check "
    "that its data volume is mounted and that the configured database path "
    "is right; do not run migrate, which would create a new, empty "
    "database. Only a new installation runs sudo parishkit-sync migrate to "
    "create it."
)


@dataclass(frozen=True)
class Refusal:
    """Why the database is not used, and the status of a command that ends with it
    (the deployment spec's The image's commands for the host)."""

    text: str
    status: int


def look(connection, release):
    """What ``release`` does not know of the open database, as ``dbcopy.unknown``, and
    how many of its migrations that lacks: all, if none ever ran."""
    ran = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (dbcopy.MIGRATIONS,),
    ).fetchone()
    if ran is None:
        return "", len(release.migrations)
    lacks = release.migrations - dbcopy.applied(connection)
    return dbcopy.unknown(connection, release), len(lacks)


@contextlib.contextmanager
def opened(name, timeout):
    """The database ``name``, a ``file:`` URI as Django has it, for reading in one
    transaction. Opened as Django opens it, so that SQLite can first put right what a
    cut left; but nothing can be written through it, and closing it moves nothing from
    the write-ahead log."""
    with contextlib.closing(
        sqlite3.connect(name, uri=True, timeout=timeout, isolation_level=None)
    ) as connection:
        connection.setconfig(sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE, True)
        connection.text_factory = dbcopy.as_text
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")
        yield connection


def refusal(command=None):
    """Why this release may not use Django's database, as a ``Refusal``, or None if it
    may. ``command`` is the one that asks, as Django names it. One in memory, which
    only tests have, is always good."""
    from django.db import connections

    from .modules.manifest import ManifestError

    database = connections["default"]
    if database.is_in_memory_db():
        return None
    settings = database.settings_dict
    timeout = settings.get("OPTIONS", {}).get("timeout", 5)
    try:
        release = dbcopy.this_release()
        with opened(settings["NAME"], timeout) as connection:
            unknown, lacks = look(connection, release)
    except ManifestError as error:
        return Refusal(
            f"{error}. Fix the module or remove it from SYNC_MODULES.",
            maintenance_flag.FAILED,
        )
    except (sqlite3.Error, ValueError) as error:
        if getattr(error, "sqlite_errorcode", None) == sqlite3.SQLITE_CANTOPEN:
            return Refusal(UNOPENED, maintenance_flag.FAILED)
        return Refusal(
            f"Sync's database cannot be read ({dbcopy.first(error)}). "
            f"{dbcopy.UNCHANGED} Help: {HELP}",
            maintenance_flag.FAILED,
        )
    if unknown:
        # What to do comes first: a log may cut a long line.
        return Refusal(
            f"Sync {VERSION} does not use this database: a newer release, or one with "
            f"other parts, used it last. {dbcopy.UNCHANGED} Put back the release or "
            f"the database that belongs to it. Help: {HELP}. This release does not "
            f"know: {unknown}.",
            maintenance_flag.NEWER,
        )
    if lacks and command != MIGRATE:
        return Refusal(
            f"Sync {VERSION} does not use this database yet: {lacks} of its migrations "
            f"have not run. {dbcopy.UNCHANGED} Run sudo parishkit-sync migrate, then "
            "start again.",
            maintenance_flag.MIGRATE_FIRST,
        )
    return None
