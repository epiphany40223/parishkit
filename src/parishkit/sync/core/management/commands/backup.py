"""``parishkit-sync backup PATH``: an online backup of Sync's database.

The host command's ``backup DIR`` runs this in a one-off container, with
PATH a fixed file in the working directory it mounts (the host-tooling
spec's Backup and restore); the host then checks the copy, copies it
into a file of root's own and publishes that by a link. See
``parishkit.sync.dbcopy``.
"""

import sqlite3
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from parishkit.sync import dbcopy, runtime


class Command(BaseCommand):
    """Write a consistent copy of the database to a new file."""

    help = (
        "Write an online copy of Sync's database to PATH, a new file. Run on "
        "the host as: sudo parishkit-sync backup DIR"
    )
    # It reads the database through SQLite alone: no check needs to run.
    requires_system_checks = []

    def add_arguments(self, parser):
        """The one argument: the new file's path."""
        parser.add_argument("path")

    def handle(self, *args, path, **options):
        """Back up, saying in plain words why if it cannot."""
        try:
            dbcopy.backup(runtime.current().database, Path(path))
        except FileExistsError:
            raise CommandError(
                f"{path} exists already; a backup is never written over anything"
            ) from None
        except (dbcopy.CopyError, sqlite3.Error, OSError) as error:
            raise CommandError(f"no backup was made: {error}") from None
