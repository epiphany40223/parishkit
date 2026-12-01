"""Migrate one database through ordered targets in one process (#2501).

The users swap's closure test needs the catalog after every closure
migration. Running ``python -m django migrate`` once per migration paid for
interpreter start-up, Django set-up and loading the whole migration graph
each time, which took the test to six to nine minutes in CI. This script
runs every target in one process instead.

It is not imported by Django or collected by pytest. The test copies it
next to the generated ``upgrade_parity_settings`` module and runs it as
``python -m migrate_steps`` through
``test_upgrade_parity_postgresql.run_in_tree``, so the source tree is first
on PYTHONPATH and the settings refuse to run if any other copy of the
package was imported. Keep the ``-m`` form: executing the file directly
fails where the temporary directory is mounted noexec (the Stewardship
image's /tmp). The test imports ``catalog`` from here, so the snapshots and
the test's own reads use the same queries.

Usage: ``python -m migrate_steps STEPS [OUTPUT]``. STEPS is a JSON list of
``[app, name]`` targets, migrated in order with Django's ``migrate``. With
OUTPUT, the catalog after step ``i`` is written to ``OUTPUT/i.json`` as
``{"routines": [[oid, signature], ...], "relations": [[oid, name], ...]}``.
"""

import json
import sys
from pathlib import Path


def catalog(cursor):
    """Every routine and relation in ``public``, by oid, with how to name it.

    Routines (functions and procedures, every overload) are named by their
    full ``regprocedure`` signature; relations (tables, views, sequences
    and the rest) by kind and name.
    """
    cursor.execute(
        "SELECT oid, oid::regprocedure::text FROM pg_proc "
        "WHERE pronamespace='public'::regnamespace"
    )
    routines = dict(cursor.fetchall())
    cursor.execute(
        "SELECT oid, relkind::text || ' ' || relname FROM pg_class "
        "WHERE relnamespace='public'::regnamespace"
    )
    return routines, dict(cursor.fetchall())


def read_snapshot(path):
    """The ``(routines, relations)`` one step's snapshot file recorded."""
    snapshot = json.loads(Path(path).read_text(encoding="utf-8"))
    return dict(snapshot["routines"]), dict(snapshot["relations"])


def main(steps, output=None):
    """Migrate to each ``[app, name]`` target in order, snapshotting if asked.

    Each target is its own ``migrate`` call, exactly as a separate
    ``migrate APP NAME`` command would apply it; only the process is shared.
    Snapshots are written as pairs rather than oid-keyed objects because
    JSON object keys are strings and the test compares integer oids.
    """
    import django
    from django.core.management import call_command
    from django.db import connection

    django.setup()
    for index, (app, name) in enumerate(json.loads(steps)):
        # Django reports nothing per migration at verbosity 0; this line
        # names the failing target when the test shows a failed run's
        # output (it captures stderr and prints it only on failure).
        print(f"step {index}: {app}.{name}", file=sys.stderr, flush=True)
        call_command("migrate", app, name, interactive=False, verbosity=0)
        if output is None:
            continue
        with connection.cursor() as cursor:
            routines, relations = catalog(cursor)
        snapshot = {
            "routines": sorted(routines.items()),
            "relations": sorted(relations.items()),
        }
        Path(output, f"{index}.json").write_text(json.dumps(snapshot), "utf-8")


if __name__ == "__main__":
    main(*sys.argv[1:])
