"""Empty the test database after a transactional test, only where it holds rows.

Django's flush truncates all 260 or so tables after every such test. TRUNCATE
gives each table and each of its indexes a new file, whether or not it held a
row: 0.19 s of a 0.23 s teardown on a developer's Mac, where most tests fill 65
tables or fewer (#4125). ``statements`` replaces that one TRUNCATE by a block
that deletes the rows of the tables that hold any, about 0.01 s.

What must stay as TRUNCATE leaves it, and how it does:

* **The lock.** The block first takes TRUNCATE's own lock, ACCESS EXCLUSIVE, on
  every table. A connection that a test leaked in the middle of a write still
  makes the flush wait, rather than writing into the next test. No time limit is
  set, as none was; the flush obeys whatever the connection has.
* **Triggers and foreign keys.** TRUNCATE fires no row trigger, but a DELETE on
  the immutable tables would be refused and one on a referenced table checked. So
  the block turns triggers off (``session_replication_role``) for its deletes.
* **Sequences.** Neither way touches them. A test that asks for
  ``reset_sequences`` gets Django's own statement.
* **Plans.** TRUNCATE makes every session plan its statements on the tables again. A
  plan made for a few rows would otherwise serve a parish's. Django closes the
  test's connection after the flush, which drops its plans; ``DISCARD PLANS`` does so
  for a flush after which the connection stays open.
* **What the planner knows.** TRUNCATE forgets the size that ANALYZE recorded for a
  table and its indexes; kept, it would mislead the next test's plans (#1930).
  The block clears it (``pg_clear_relation_stats``). Importing a source analyzes
  tables, so this is the ordinary case, not a rare one.
* **Space.** Deleted rows stay in the files. Above ``LIMIT`` bytes, which a large
  population or many small tests reach, the block truncates every table. It does
  so too once VACUUM has been at one (only VACUUM makes a visibility map): it
  frees space in the middle of a file, where new rows would land out of order.
* **Autovacuum.** Deleted rows would give it work once a minute, in the middle of a
  test, so ``set_autovacuum`` turns it off on the disposable server.

``PARISHKIT_DB_QUICK_FLUSH=0`` always uses Django's TRUNCATE and leaves autovacuum
on, to compare the two.
``PARISHKIT_DB_FLUSH_PROOF=1`` checks after each flush that every table is empty
and no sequence moved, and errors the test's teardown otherwise.
"""

import os
from contextlib import contextmanager
from unittest import mock

from django.core.management import sql as management_sql
from django.core.management.commands import flush
from django.db import connections

SWITCH_ENV = "PARISHKIT_DB_QUICK_FLUSH"
PROOF_ENV = "PARISHKIT_DB_FLUSH_PROOF"
# Table and TOAST bytes, dead rows included, above which a flush truncates. An
# ordinary test leaves about 0.6 MB, and the next one adds some 15 kB to that.
LIMIT = 2 * 1024 * 1024

# Every database name the disposable server may hold: PostgreSQL's own, the one it
# was created with, and those made by a session (the test database and its copies).
DISPOSABLE = (
    r"^(postgres|template[01]|stewardship_tests|test_stewardship_tests.*|pkt_snap_.*)$"
)

# One round trip. ``names`` is a list of quoted table names; ``literals`` is the
# same list as SQL strings.
EMPTY = """
DO $flush$
DECLARE
  used bigint;
  vacuumed boolean;
  filled regclass[];
  item regclass;
  role text := current_setting('session_replication_role');
BEGIN
  LOCK TABLE {names} IN ACCESS EXCLUSIVE MODE;
  SELECT sum(pg_relation_size(oid)
             + coalesce(pg_relation_size(nullif(reltoastrelid, 0)), 0)),
         bool_or(pg_relation_size(oid, 'vm') > 0),
         coalesce(array_agg(oid) FILTER (WHERE pg_relation_size(oid) > 0), '{{}}')
    INTO used, vacuumed, filled
    FROM pg_class WHERE oid = ANY (ARRAY[{literals}]::regclass[]);
  IF vacuumed OR used > {limit} THEN
    TRUNCATE {names};
    RETURN;
  END IF;
  PERFORM set_config('session_replication_role', 'replica', true);
  FOREACH item IN ARRAY filled LOOP
    EXECUTE format('DELETE FROM %s', item);
  END LOOP;
  PERFORM set_config('session_replication_role', role, true);
  PERFORM pg_clear_relation_stats(c.relnamespace::regnamespace::text, c.relname)
     FROM pg_class c LEFT JOIN pg_index i ON i.indexrelid = c.oid
    WHERE c.reltuples >= 0
      AND coalesce(i.indrelid, c.oid) = ANY (ARRAY[{literals}]::regclass[]);
END
$flush$
"""


def table_names(connection):
    """The quoted names of the tables Django's flush empties."""
    names = connection.introspection.django_table_names(
        only_existing=True, include_views=False
    )
    return [connection.ops.quote_name(name) for name in names]


def statements(style, connection, reset_sequences=True, allow_cascade=False):
    """Stand in for Django's ``sql_flush``: the statements that empty the tables.

    Only the plain flush is replaced; one that also restarts sequences or
    cascades to other tables is Django's.
    """
    names = table_names(connection)
    if reset_sequences or allow_cascade or not names:
        return management_sql.sql_flush(
            style, connection, reset_sequences, allow_cascade
        )
    return [
        EMPTY.format(
            names=", ".join(names),
            literals=", ".join(f"'{name}'" for name in names),
            limit=LIMIT,
        ),
        "DISCARD PLANS",
    ]


def set_autovacuum(connection):
    """Turn autovacuum off on the disposable test server; say why if it isn't one.

    With ``PARISHKIT_DB_QUICK_FLUSH=0`` it goes back to the server's own setting, in
    case an earlier session turned it off. ``ALTER SYSTEM`` is for the whole server
    and outlasts the session, so this first requires the test profile's loopback
    address, user and test database, and that the server holds no database other
    than the tests' own.
    """
    fixed = connection.settings_dict
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT current_user, current_database(), ARRAY(SELECT datname::text"
            " FROM pg_database WHERE datname !~ %s ORDER BY 1)",
            [DISPOSABLE],
        )
        user, database, others = cursor.fetchone()
        if (fixed["HOST"], user, database, others) != (
            "127.0.0.1",
            "stewardship_tests",
            "test_stewardship_tests",
            [],
        ):
            return "autovacuum is left as it is: this is not a disposable test server"
        quick = os.environ.get(SWITCH_ENV) != "0"
        cursor.execute(
            "ALTER SYSTEM SET autovacuum = off"
            if quick
            else "ALTER SYSTEM RESET autovacuum"
        )
        cursor.execute("SELECT pg_reload_conf()")
    return None


def filled_tables(connection):
    """The tables, of those a flush empties, that hold a row."""
    query = " UNION ALL ".join(
        f"SELECT '{name}' WHERE EXISTS (SELECT FROM {name})"
        for name in table_names(connection)
    )
    with connection.cursor() as cursor:
        cursor.execute(query)
        return sorted(name for (name,) in cursor.fetchall())


def sequences(connection):
    """Each sequence's last value, None for one never used."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT schemaname || '.' || sequencename, last_value FROM pg_sequences"
        )
        return dict(cursor.fetchall())


def proven(handle):
    """Wrap the flush command's ``handle`` with the checks of ``PROOF_ENV``."""

    def checked(self, **options):
        """Flush, then compare the database with what TRUNCATE leaves."""
        connection = connections[options["database"]]
        before = sequences(connection)
        handle(self, **options)
        left = filled_tables(connection)
        assert not left, f"The flush left rows in {', '.join(left)}."
        if not options.get("reset_sequences", True):
            after = sequences(connection)
            moved = sorted(name for name in before if after.get(name) != before[name])
            assert not moved, f"The flush moved the sequences {', '.join(moved)}."

    return checked


@contextmanager
def installed():
    """Use this flush for the session, as the two environment variables say."""
    sql, handle = flush.sql_flush, flush.Command.handle
    if os.environ.get(SWITCH_ENV) != "0":
        sql = statements
    if os.environ.get(PROOF_ENV) == "1":
        handle = proven(handle)
    with (
        mock.patch.object(flush, "sql_flush", sql),
        mock.patch.object(flush.Command, "handle", handle),
    ):
        yield
