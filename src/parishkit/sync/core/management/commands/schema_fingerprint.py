"""``parishkit-sync schema-fingerprint``: the live database's schema, as digests.

The updater asks it of the running release, in a one-off container, and compares the
answer with what that release published (the host-tooling spec's The schema's check).
See ``parishkit.sync.schema_read``.
"""

import sqlite3

from django.core.management.base import BaseCommand, CommandError

from parishkit import schema_fingerprint
from parishkit.sync import dbcopy, runtime, schema_read


class Command(BaseCommand):
    """Print the fingerprint of the database's schema."""

    help = "Print a digest of each object of Sync's database, as one line of JSON."
    # It reads the database through SQLite alone: no check needs to run.
    requires_system_checks = []

    def handle(self, *args, **options):
        """Print it, or say in plain words why there is none."""
        try:
            found = schema_read.fingerprint(runtime.current().database)
        except (
            *(schema_read.Unreadable, dbcopy.CopyError),
            *(sqlite3.Error, OSError),
        ) as error:
            raise CommandError(f"the schema was not read: {error}") from None
        self.stdout.write(schema_fingerprint.render(found))
