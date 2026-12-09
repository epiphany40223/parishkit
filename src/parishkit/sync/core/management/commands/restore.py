"""``parishkit-sync restore PATH``: the installer's restore of a backup.

Only the installer runs this (R-OTH-12), in a one-off container with the
portal stopped and PATH a fixed file it mounts read-only (the host-tooling
spec's Backup and restore); the host command refuses ``restore``. See
``parishkit.sync.dbcopy``.
"""

import sqlite3
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from parishkit.sync import dbcopy, runtime


class Command(BaseCommand):
    """Restore a backup of Sync's database over the database."""

    help = (
        "Restore the Sync database backup at PATH over the database. Only the "
        "installer's --rollback runs this, with the portal stopped."
    )
    # It writes the database through SQLite alone: no check needs to run.
    requires_system_checks = []

    def add_arguments(self, parser):
        """The one argument: the backup's path."""
        parser.add_argument("path")

    def handle(self, *args, path, **options):
        """Restore, saying in plain words why if it cannot."""
        try:
            dbcopy.restore(Path(path), runtime.current().database)
        except (dbcopy.CopyError, sqlite3.Error, OSError) as error:
            raise CommandError(str(error)) from None
