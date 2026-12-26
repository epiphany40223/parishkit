"""Ministry contacts look their rows up by key (#3947, frozen 0273).

What the three replaced selections return, and how much work they do, is in
``test_live_read_work_postgresql`` and ``test_testing_ministry_reads_postgresql``;
these are the migration's own tests.
"""

import re

import pytest
from django.db import DatabaseError, connection, transaction

from .earlier_guards import definition_before
from .test_hide_gone_members_postgresql import SCHEMA_FILES

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("before_0276"),
]

MIGRATION = (SCHEMA_FILES / "migrations/0273_ministry_contacts_speed.sql").read_text(
    encoding="utf-8"
)
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
ACL = re.search(r"^SELECT set_config\(.*?\), true\);", MIGRATION, re.M | re.S)[0]
REPLACED = (
    "stewardship_ministry_packet_v1",
    "stewardship_ministry_packet_v2",
    "stewardship_ministry_report_v5",
)
EARLIER = {name: definition_before("0273", name) for name in REPLACED}
REPORT = (
    "public.stewardship_ministry_report_v5(uuid,jsonb,boolean,bigint[],text,uuid,"
    "integer,text,integer,integer)"
)
BODY, KEPT = "a Ministry list still reads", "a replaced function lost or changed"
REFUSED = {name: (statement, BODY) for name, statement in EARLIER.items()} | {
    "definer": (f"ALTER FUNCTION {REPORT} SECURITY DEFINER", BODY),
    "volatile": (f"ALTER FUNCTION {REPORT} VOLATILE", BODY),
    "search path": (f"ALTER FUNCTION {REPORT} SET search_path TO public", BODY),
    "jit": (f"ALTER FUNCTION {REPORT} RESET jit", KEPT),
    "revoke": (f"REVOKE EXECUTE ON FUNCTION {REPORT} FROM PUBLIC", KEPT),
}


def installed(cursor):
    """Each selection as installed: its whole text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname=ANY(%s) ORDER BY proname",
        [list(REPLACED)],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the earlier bodies, the whole file installs exactly what migrating an
    empty database installed."""
    with transaction.atomic(), connection.cursor() as cursor:
        fresh = installed(cursor)
        assert len(fresh) == len(REPLACED)
        cursor.execute("SET LOCAL check_function_bodies = false")
        for statement in EARLIER.values():
            cursor.execute(statement)
        earlier = installed(cursor)
        assert all(old != new for old, new in zip(earlier, fresh, strict=True))
        cursor.execute(MIGRATION)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """The check passes as installed, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0273: {message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
