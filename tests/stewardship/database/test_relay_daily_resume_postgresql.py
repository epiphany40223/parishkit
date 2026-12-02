"""The daily limit's resume time follows the SMTP relay limit (#2541, frozen 0209).

0209 replaces ``stewardship_family_daily_resume_v1()`` in place, copied
whole from 0076 with the Family limit 8,800 in place of 1,600. These tests
check that the whole file upgrades the real 0076 body, and that its closing
check refuses the 0076 body, a new grant and lost definer rights. Each runs
in a transaction that is rolled back. test_mail_daily_limit_postgresql
checks the installed function's answers at the new limit.
"""

import pytest
from django.db import DatabaseError, connection, transaction

from .test_hide_gone_members_postgresql import SCHEMA_FILES, definition

pytestmark = pytest.mark.django_db(transaction=True)

NAME = "stewardship_family_daily_resume_v1"
MIGRATION = (SCHEMA_FILES / "migrations/0209_relay_daily_resume.sql").read_text(
    encoding="utf-8"
)
# The body 0209 replaced, from its only earlier frozen file.
EARLIER = definition(
    (SCHEMA_FILES / "migrations/0076_daily_send_resume.sql").read_text(
        encoding="utf-8"
    ),
    NAME,
)
REFUSED = "\\(relay daily limit\\) did not replace"
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
ACL = MIGRATION[
    MIGRATION.index("SELECT set_config('stewardship.migration_0209_acl'") : (
        MIGRATION.index(", true);", MIGRATION.index("migration_0209_acl"))
        + len(", true);")
    )
]


def installed_source(cursor):
    """The installed resume function's body."""
    cursor.execute(
        "SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure",
        [f"public.{NAME}()"],
    )
    return cursor.fetchone()[0]


def test_the_installed_function_has_the_relay_limit():
    """The migrated schema compares with 8,800, never 0076's 1,600."""
    with connection.cursor() as cursor:
        source = installed_source(cursor)
    assert "remaining<8800" in source and ">=8800" in source
    assert "1600" not in source


def test_the_file_upgrades_the_earlier_body():
    """On the 0076 body, the whole file installs the new limit and commits.

    The definer rights and the web-only EXECUTE survive the replacement.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(EARLIER)
        assert "remaining<1600" in installed_source(cursor)
        cursor.execute(MIGRATION)
        assert "remaining<8800" in installed_source(cursor)
        cursor.execute(
            "SELECT prosecdef, has_function_privilege('public', oid, 'EXECUTE') "
            "FROM pg_proc WHERE oid=%s::regprocedure",
            [f"public.{NAME}()"],
        )
        assert cursor.fetchone() == (True, False)
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    "statement, message",
    [
        (EARLIER, REFUSED),
        (
            f"GRANT EXECUTE ON FUNCTION public.{NAME}() TO PUBLIC",
            REFUSED,
        ),
        (
            f"GRANT EXECUTE ON FUNCTION public.{NAME}() TO pg_monitor",
            f"changed {NAME}'s grants",
        ),
        (f"ALTER FUNCTION public.{NAME}() SECURITY INVOKER", REFUSED),
    ],
    ids=["0076 body", "public grant", "other grant", "invoker"],
)
def test_the_closing_check_refuses(statement, message):
    """After the recorded attributes, the old body, a new grant or lost
    definer rights make the closing check refuse to commit."""
    with (
        pytest.raises(DatabaseError, match=f"Migration 0209 {message}"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(ACL)
        cursor.execute(statement)
        cursor.execute(CHECK)


def test_the_closing_check_passes_on_the_installed_schema():
    """The installed schema satisfies the check (it is not vacuously strict)."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(ACL)
        cursor.execute(CHECK)
        transaction.set_rollback(True)
