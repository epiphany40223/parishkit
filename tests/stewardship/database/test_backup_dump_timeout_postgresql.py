"""The backup's pg_dump stop is recorded durably (#2889, migration 0221).

``stewardship_safe_context_v1`` admits ``backup_dump`` as the timeout's
``what``. These tests prove the backup login, with only its own grants,
leaves the ``task_timed_out`` row System logs shows through the backup's
real record path (PS-R-014), that SQL still refuses other names, and that
the file's closing DO block refuses the definition it replaces (0220's),
rights it should not have and changed grants.
"""

from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship import backup
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.observability import Event

from .earlier_guards import CONTEXT_BEFORE_0272, definition_before
from .task_logins import task_login

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0221_backup_dump_timeout.sql").read_text(encoding="utf-8")
SNAPSHOT_START = FROZEN.index("SELECT set_config('stewardship.migration_0221_acl'")
# The file's grants snapshot and its closing DO block, run together, on the whole
# body of the audit check, which 0272 (#3904) split.
SNAPSHOT = (
    CONTEXT_BEFORE_0272
    + FROZEN[SNAPSHOT_START : FROZEN.index(";\n", SNAPSHOT_START) + 1]
)
CHECK = FROZEN[FROZEN.index("DO $check$") :]


def test_the_backup_login_records_its_dump_timeout():
    """One WARNING names backup_dump, the limit and the elapsed time.

    ``reconnect`` puts the timeout log's own short-lived connection on the
    backup login too, so the row is written as production writes it: a
    plain INSERT the log's writer trigger and context check both admit.
    """
    with task_login(ServiceRole.BACKUP_WORKER, exact=True, reconnect=True):
        backup.record_dump_timeout(backup.DUMP_SECONDS, backup.DUMP_SECONDS + 15.4)
    entry = OperationalLog.objects.get()
    assert (entry.event, entry.level, entry.schema) == (
        Event.TASK_TIMED_OUT.value,
        "WARNING",
        "timeout",
    )
    assert entry.context == {
        "what": "backup_dump",
        "limit_seconds": 7200,
        "elapsed_seconds": 7215,
    }


def body(name):
    """A frozen file's ``stewardship_safe_context_v1`` statement, whole."""
    text = (MIGRATIONS / name).read_text(encoding="utf-8")
    start = text.index("CREATE OR REPLACE FUNCTION public.stewardship_safe_context_v1(")
    return text[start : text.index("END $_$;", start) + len("END $_$;")]


def test_a_database_without_0221_refuses_the_entry_and_nothing_raises():
    """Before 0221 the context check refuses the name; recording never raises.

    A scheduled backup while a users swap is pending, or a pre-upgrade
    backup before ``migrate``, meets this database; the dump's refusal
    must still follow. The timeout log writes on its own connection, so
    the older body is committed here and the newest one put back afterwards.
    """
    with connection.cursor() as cursor:
        cursor.execute(body("0220_generic_command_page.sql"))
    try:
        with task_login(ServiceRole.BACKUP_WORKER, exact=True, reconnect=True):
            backup.record_dump_timeout(backup.DUMP_SECONDS, backup.DUMP_SECONDS)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(definition_before("9999", "stewardship_safe_context_v1"))
    assert not OperationalLog.objects.exists()


@pytest.mark.parametrize(
    "schema, context",
    [
        ("timeout", '{"what": "backup_run"}'),
        ("timeout", '{"what": "Backup_Dump"}'),
        ("timeout", '{"helper": "backup_dump"}'),
        ("timeout", '{"what": ["backup_dump"]}'),
        ("request", '{"what": "backup_dump"}'),
    ],
)
def test_sql_refuses_other_names(schema, context):
    """SQL holds the same closed set as Python, in the timeout schema only."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_safe_context_v1(%s, %s::jsonb)",
            [schema, context],
        )
        assert cursor.fetchone()[0] is False


def test_the_do_block_passes_installed_and_refuses_each_missing_part():
    """Installed it passes; 0220's body, definer rights or a grant change fail."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(SNAPSHOT)
        cursor.execute(CHECK)
        transaction.set_rollback(True)
    for change in (
        body("0220_generic_command_page.sql"),
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
        "SECURITY DEFINER",
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) VOLATILE",
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
        "RESET search_path",
    ):
        with (
            pytest.raises(DatabaseError, match="Migration 0221"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(SNAPSHOT)
            cursor.execute(change)
            cursor.execute(CHECK)
    with (
        pytest.raises(DatabaseError, match="Migration 0221: .* grants"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(SNAPSHOT)
        cursor.execute(
            "REVOKE ALL ON FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
            "FROM PUBLIC"
        )
        cursor.execute(CHECK)
