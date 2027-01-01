"""``parishkit-sync host-event``: record what the host's updater did.

It reads one event from standard input (``audit.hostevents`` has its form)
and answers with one line of JSON. Only the updater runs it; the host
command offers it to nobody. Its statuses are a contract with every later
updater (deployment spec, The image's commands for the host):

- 0: recorded, now or by an earlier call;
- 1: not recorded, for a reason that may pass (the database is locked);
- 2: not recorded, and never will be: the event is malformed;
- 4: not recorded, since this release does not know such an event.
"""

import json
import sys

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection

from parishkit.sync.audit import hostevents
from parishkit.sync.maintenance_flag import FAILED, UNKNOWN, USAGE


class Command(BaseCommand):
    """Record one event of the host's updater in the audit trail."""

    help = "Record one event of the host's updater, JSON on standard input."
    # After a rollback the record matters more than any check of the site.
    requires_system_checks = []

    def handle(self, *args, **options):
        """Read, record and answer; say why not, never quoting the event."""
        try:
            raw = sys.stdin.buffer.read(hostevents.LARGEST + 1)
            if not connection.in_atomic_block:
                # The updater forgets the event once this answers, so a power
                # cut must not lose it (the settings' NORMAL could).
                with connection.cursor() as cursor:
                    cursor.execute("PRAGMA synchronous=FULL")
            answer = hostevents.receive(raw)
        except hostevents.Malformed as error:
            raise CommandError(f"event refused: {error}", returncode=USAGE) from None
        except hostevents.Unknown as error:
            raise CommandError(f"not recorded: {error}", returncode=UNKNOWN) from None
        except (DatabaseError, OSError) as error:
            raise CommandError(f"not recorded: {error}", returncode=FAILED) from None
        self.stdout.write(json.dumps(answer))
