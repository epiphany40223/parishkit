"""``parishkit-sync restore [--check] PATH``: a backup put back.

Only the updater runs this (R-OTH-12), in a one-off container with the
portal stopped and PATH a fixed file it mounts read-only (the host-tooling
spec's Backup and restore); the host command refuses ``restore``. With
``--check`` it only looks whether this release can use the backup, also while
the portal runs. See ``parishkit.sync.dbcopy``.

A backup of a newer release ends it with ``NEWER``, a status of its own in the
contract with the host (the deployment spec's The image's commands for the host).
So an updater can tell a wrong choice from a failure.
"""

import sqlite3
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from parishkit.sync import dbcopy, runtime

# The status for a whole backup that only a newer release can use.
NEWER = 5


class Command(BaseCommand):
    """Restore a backup of Sync's database over the database."""

    help = (
        "Restore the Sync database backup at PATH over the database. Only the "
        "updater runs this, with the portal stopped."
    )
    # It writes the database through SQLite alone: no check needs to run.
    requires_system_checks = []

    def add_arguments(self, parser):
        """The backup's path, and whether only to look at it."""
        parser.add_argument(
            "--check",
            action="store_true",
            help="only say whether this release can use the backup",
        )
        parser.add_argument("path")

    def handle(self, *args, path, check, **options):
        """Restore, saying in plain words why if it cannot."""
        try:
            release = dbcopy.this_release()
            if check:
                older = dbcopy.check(Path(path), release)
                # Words for a person go there (the contract), and these are no error.
                self.stderr.write(
                    "This release can use the backup"
                    + (", once migrate has brought it up to date." if older else "."),
                    str,
                )
                return
            dbcopy.restore(Path(path), runtime.current().database, release)
        except dbcopy.Newer as error:
            raise CommandError(str(error), returncode=NEWER) from None
        except (dbcopy.CopyError, sqlite3.Error, OSError) as error:
            raise CommandError(str(error)) from None
