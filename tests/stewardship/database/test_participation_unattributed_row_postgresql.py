"""Frozen migration 0224: the export's Summary admits its fifth row (#2922).

``stewardship_participation_export_capture_v1`` (0142's) admitted exactly
two or four Population rows; 0224 replaces it in place so it admits 2, 4 or
5, the fifth being the Not attached to a current Family line. The capture
itself is tested end to end in ``test_participation_summary_postgresql.py``;
these tests prove the file's closing DO block refuses the definition it
replaces (0142's), definer rights, a missing trigger and changed grants,
and that the file runs again whole.
"""

from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0224_participation_unattributed_row.sql").read_text(
    encoding="utf-8"
)
SNAPSHOT_START = FROZEN.index("SELECT set_config('stewardship.migration_0224_acl'")
# The file's grants snapshot and its closing DO block, run together.
SNAPSHOT = FROZEN[SNAPSHOT_START : FROZEN.index(";\n", SNAPSHOT_START) + 1]
CHECK = FROZEN[FROZEN.index("DO $check$") :]
FUNCTION = "public.stewardship_participation_export_capture_v1()"


def body(name):
    """A frozen file's capture guard statement, whole, as CREATE OR REPLACE."""
    text = (MIGRATIONS / name).read_text(encoding="utf-8")
    start = text.index("FUNCTION public.stewardship_participation_export_capture_v1(")
    start = text.rindex("CREATE", 0, start)
    statement = text[start : text.index("END $$;", start) + len("END $$;")]
    return statement.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)


def test_the_file_replaces_only_the_row_count():
    """0224's body is 0142's with the row count widened and its comment."""
    old, new = (
        body("0142_participation_export_summary.sql"),
        body("0224_participation_unattributed_row.sql"),
    )
    assert "NOT IN (2,4)\n" in old and "NOT IN (2,4,5)\n" in new
    assert FROZEN.count("CREATE OR REPLACE FUNCTION") == 1
    assert "ALTER FUNCTION" not in FROZEN
    comment = (
        "       -- Two tiles, or with giving four (before #2922) or five (with "
        "the\n       -- Not attached to a current Family line); one tile per "
        "funnel stage.\n"
    )
    before = "       -- Two tiles, or four with giving; one tile per funnel stage.\n"
    widened = new.replace("NOT IN (2,4,5)", "NOT IN (2,4)").replace(comment, before)
    assert widened == old


def test_the_installed_guard_is_0224s():
    """Every install path ends with the widened body."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT prosrc FROM pg_proc WHERE oid=%s::regprocedure", [FUNCTION]
        )
        (source,) = cursor.fetchone()
    assert "NOT IN (2,4,5)" in source and "NOT IN (2,4)\n" not in source


def test_the_do_block_passes_installed_and_refuses_each_missing_part():
    """Installed it passes; 0142's body, definer rights, a reset search
    path, a dropped trigger or a grant change each fail."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(SNAPSHOT)
        cursor.execute(CHECK)
    for change in (
        body("0142_participation_export_summary.sql"),
        f"ALTER FUNCTION {FUNCTION} SECURITY DEFINER",
        f"ALTER FUNCTION {FUNCTION} RESET search_path",
        "DROP TRIGGER participation_export_capture "
        "ON stewardship_participation_export_snapshot",
    ):
        with (
            pytest.raises(DatabaseError, match="Migration 0224"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(SNAPSHOT)
            cursor.execute(change)
            cursor.execute(CHECK)
    with (
        pytest.raises(DatabaseError, match="Migration 0224: .* grants"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(SNAPSHOT)
        # Whichever way PUBLIC's right stands, flip it.
        cursor.execute(
            "SELECT has_function_privilege('public', %s::regprocedure, 'EXECUTE')",
            [FUNCTION],
        )
        if cursor.fetchone()[0]:
            cursor.execute(f"REVOKE ALL ON FUNCTION {FUNCTION} FROM PUBLIC")
        else:
            cursor.execute(f"GRANT EXECUTE ON FUNCTION {FUNCTION} TO PUBLIC")
        cursor.execute(CHECK)


def test_the_file_runs_again_whole():
    """The replacement and its check can run twice (the users swap reruns it).

    Rolled back: the file's body is older than the installed one (0237
    replaced the capture again), so keeping it would change the schema for
    every later test.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(FROZEN)
        cursor.execute(FROZEN)
        transaction.set_rollback(True)
