"""The restore load's lock need against the rendered lock table (#2625).

A same-host restore (backup runbook, "Restore for real" step 6) runs
``DROP SCHEMA public CASCADE`` and the whole dump in one transaction, and
holds a lock on every dropped and every created object until it commits.
PostgreSQL's shared lock table holds ``max_locks_per_transaction`` times its
backend slots; with the default 64 the load failed with "out of shared
memory". Measured on PostgreSQL 18.7 with this schema: the drop alone held
10,776 locks, the reload into the emptied schema 6,959 more (17,735 at the
commit), and the drop set walked through ``pg_depend`` below counted 10,765.

The test cannot run the drop itself: the test server runs the default
lock table, which that drop overflows. It reads the drop set from the
catalog instead and takes twice it as the load's need (17,735 measured
against 21,530), which the rendered setting must cover with room for the
schema to grow.
"""

import pytest
from django.db import connection

from parishkit.stewardship.runtime_budget import RuntimeBudget
from parishkit.stewardship.runtime_topology import POSTGRES_LOCKS_PER_TRANSACTION

# Every object DROP SCHEMA public CASCADE removes, and so locks: what
# depends on the schema, and recursively what depends on those (normal,
# automatic and internal dependencies, as the cascade follows them).
DROP_SET = """
WITH RECURSIVE dropped(classid, objid) AS (
    SELECT classid, objid FROM pg_depend
    WHERE refclassid = 'pg_namespace'::regclass
      AND refobjid = 'public'::regnamespace
    UNION
    SELECT d.classid, d.objid FROM pg_depend d
    JOIN dropped ON d.refclassid = dropped.classid AND d.refobjid = dropped.objid
    WHERE d.deptype IN ('n', 'a', 'i')
)
SELECT count(*) FROM dropped
"""

# The backend slots beside max_connections that size the lock table,
# read from the server, which runs the deployment's image and defaults,
# plus PostgreSQL 18's NUM_SPECIAL_WORKER_PROCS (the autovacuum launcher
# and the slot sync worker), which no setting shows.
SPECIAL_WORKERS = 2
OTHER_SLOTS = """
SELECT current_setting('autovacuum_worker_slots')::int
     + current_setting('max_worker_processes')::int
     + current_setting('max_wal_senders')::int
     + current_setting('max_prepared_transactions')::int
"""


@pytest.mark.django_db
def test_the_rendered_lock_table_holds_a_same_host_restore_with_room():
    """Twice the drop set fits the rendered table at least twice over, and
    would overflow the default 64 (the failure #2625 found)."""
    with connection.cursor() as cursor:
        cursor.execute(DROP_SET)
        (dropped,) = cursor.fetchone()
        cursor.execute(OTHER_SLOTS)
        (other,) = cursor.fetchone()
    need = 2 * dropped
    slots = RuntimeBudget().database_connections + other + SPECIAL_WORKERS

    def table(per_transaction):
        return per_transaction * slots

    # The schema really is this big: a cascade over a handful of objects
    # would make the comparisons below meaningless.
    assert dropped > 5_000, dropped
    assert table(64) < need, (dropped, slots)
    assert table(POSTGRES_LOCKS_PER_TRANSACTION) >= 2 * need, (dropped, slots)
