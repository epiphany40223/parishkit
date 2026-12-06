"""The dead Ministry export capture v1 is dropped (#2584, frozen migration 0218).

``stewardship_ministry_export_capture_v1`` has had no trigger since 0064
moved the capture to v2. These tests prove that the installed schema no
longer has it, that v2 and its trigger remain, and that the file's closing
DO block refuses a database where v1 is still there (the schema as it was
before the file) or where v2 or its trigger is missing. Each refusal runs in
a rolled-back transaction.
"""

import re
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0218_drop_export_capture_v1.sql").read_text(encoding="utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
# The old v1 as 0045 (its last definition) makes it: that file's statement,
# whole, up to the dollar quote that closes its body.
OLD_V1 = re.search(
    r"^CREATE OR REPLACE FUNCTION public\.stewardship_ministry_export_capture_v1\("
    r".*?^(?:END )?\$\$;",
    (MIGRATIONS / "0045_report_duid_sorts.sql").read_text(encoding="utf-8"),
    re.M | re.S,
)[0]


def scalar(sql):
    """One value from the test's own connection."""
    with connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchone()[0]


def refused(change, message):
    """``change`` (SQL) then the closing check, refused with ``message``."""
    with (
        connection.cursor() as cursor,
        pytest.raises(DatabaseError, match=message),
        transaction.atomic(),
    ):
        cursor.execute(change)
        cursor.execute(CHECK)


def test_v1_is_gone_and_v2_and_its_trigger_remain():
    """The installed schema has no v1; the trigger calls v2."""
    assert (
        scalar("SELECT to_regprocedure('stewardship_ministry_export_capture_v1()')")
        is None
    )
    assert (
        scalar(
            "SELECT tgfoid::regprocedure::text FROM pg_trigger "
            "WHERE tgname='ministry_export_capture' AND NOT tgisinternal"
        )
        == "stewardship_ministry_export_capture_v2()"
    )


def test_the_check_passes_on_an_installed_database():
    """The closing DO block commits on the migrated schema."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(CHECK)
        transaction.set_rollback(True)


def test_the_check_refuses_while_v1_is_still_there():
    """The schema before 0218 (v1 present) cannot commit."""
    refused(OLD_V1, "did not drop")


def test_the_file_drops_v1_from_the_old_schema():
    """Run whole over the old schema, the file drops v1 and passes its check."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(OLD_V1)
        cursor.execute(FROZEN)
        assert (
            scalar("SELECT to_regprocedure('stewardship_ministry_export_capture_v1()')")
            is None
        )
        transaction.set_rollback(True)


def test_the_check_refuses_a_lost_trigger():
    """Dropping the trigger cannot commit: the capture must still call v2."""
    refused(
        "DROP TRIGGER ministry_export_capture "
        "ON public.stewardship_ministry_export_snapshot",
        "does not call",
    )
