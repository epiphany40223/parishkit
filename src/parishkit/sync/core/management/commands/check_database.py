"""``parishkit-sync check-database``: whether this release can use the live database.

The updater asks it of a Sync that gives no answer, in a one-off of its image. A Sync
that refuses its database has no job that could run. See ``parishkit.sync.startcheck``.
"""

from django.core.management.base import BaseCommand, CommandError

from parishkit.sync import startcheck


class Command(BaseCommand):
    """Say whether Sync would start on its database."""

    help = "Only say whether this release can use Sync's database."
    # It reads the database through SQLite alone: no check needs to run.
    requires_system_checks = []

    def handle(self, *args, **options):
        """Say it in words for a person; the status is the answer."""
        if (found := startcheck.refusal()) is not None:
            raise CommandError(found.text, returncode=found.status)
        self.stderr.write("This release can use the database.", str)
