"""Frozen 0213: the openssl backup key's schema half and rollback guard (#2548).

0213 widens the operational event check with ``backup_key_unusable``, lets
the backup worker record that one CRITICAL entry, and, once committed,
stops the previous release's upgrade check from answering ``t``
(operations specification, "Sealed backup files", Schema). The policy
activation trigger is untouched: there is no backward compatibility with a
key set before the switch. These check each against the real schema, its
DO block against the older definitions it replaces, and the best-effort
entry the backup command writes. Each test that changes the schema rolls
its changes back.
"""

import hashlib
import re
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.database_provisioning import _writer_guard_digest
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.upgrade_check import (
    disk_migrations,
    migrations_match,
    writer_guard_installed,
)

from .task_logins import task_login

pytestmark = pytest.mark.django_db(transaction=True)
MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0213_backup_key_openssl.sql").read_text(encoding="utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
# The set_config the DO block compares owners and grants with.
ACL = FROZEN[FROZEN.index("SELECT set_config(") : FROZEN.index("-- The full event")]
THIS = ("stewardship_audit", "0009_backup_key_openssl")
FAILURE = '{"failure_kind": "backup_key_unusable", "outcome": "failed"}'


def statement(name, function):
    """One ``CREATE OR REPLACE FUNCTION`` statement of a frozen file, whole."""
    text = (MIGRATIONS / name).read_text(encoding="utf-8")
    start = text.index(f"CREATE OR REPLACE FUNCTION public.{function}(")
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    return text[start : text.index(quote[1] + ";", quote.end()) + len(quote[1]) + 1]


# The body 0213 replaces: the writer as 0193 (#235) left it.
OLD_WRITER = statement(
    "0193_backup_uploader_preparation.sql", "stewardship_operational_log_writer_v1"
)
# 0187's statements that re-create the event check without the new name.
OLDER = (MIGRATIONS / "0187_consumer_readmission_log.sql").read_text(encoding="utf-8")
OLDER_CHECK = OLDER[
    OLDER.index("ALTER TABLE public.stewardship_operational_log DROP") : OLDER.index(
        "DO $check$"
    )
]


def insert(event, level, *, schema="failure", context=FAILURE):
    """One raw insert as the code's raw paths write; returns the row's id."""
    identifier = uuid4()
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO stewardship_operational_log "
            "(id,correlation_id,event,level,schema,context) "
            "VALUES (%s,%s,%s,%s,%s,%s::jsonb)",
            [identifier, uuid4(), event, level, schema, context],
        )
    return identifier


def test_the_backup_worker_records_only_its_critical_key_entry():
    """The worker writes (failure, backup_key_unusable, CRITICAL) and no more.

    The other backup login and every other runtime login are refused it.
    """
    with task_login(ServiceRole.BACKUP_WORKER, exact=True):
        kept = insert("backup_key_unusable", "CRITICAL")
        for event, level in (
            ("backup_key_unusable", "ERROR"),
            ("backup_key_unusable", "WARNING"),
            ("task_failed", "CRITICAL"),
            ("retry_refusal_unrecorded", "CRITICAL"),
        ):
            with pytest.raises(DatabaseError, match="may not record"):
                insert(event, level)
        # Its timeout entries are still its own (#293).
        insert(
            "task_lease_lost",
            "WARNING",
            schema="timeout",
            context='{"limit_seconds": 30, "elapsed_seconds": 31}',
        )
    assert OperationalLog.objects.get(pk=kept).level == "CRITICAL"
    for role in (ServiceRole.BACKUP_UPLOADER, ServiceRole.WORKER, ServiceRole.WEB):
        with (
            task_login(role, exact=True),
            pytest.raises(DatabaseError, match="may not record"),
        ):
            insert("backup_key_unusable", "CRITICAL")


def test_the_backup_command_records_its_entry_best_effort():
    """``record_key_unusable`` writes the entry as the worker; without 0213's
    writer it is refused, logged and absorbed, never raised (the backup's
    refusal and exit happen all the same)."""
    from parishkit.stewardship.backup_commands import record_key_unusable

    with task_login(ServiceRole.BACKUP_WORKER, exact=True):
        assert record_key_unusable() is True
    [entry] = OperationalLog.objects.filter(event="backup_key_unusable")
    assert (entry.level, entry.schema) == ("CRITICAL", "failure")
    assert entry.context == {"failure_kind": "backup_key_unusable", "outcome": "failed"}
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(OLD_WRITER)
        with task_login(ServiceRole.BACKUP_WORKER, exact=True):
            assert record_key_unusable() is False
        transaction.set_rollback(True)
    assert OperationalLog.objects.filter(event="backup_key_unusable").count() == 1


def test_the_check_passes_on_the_installed_schema():
    """The DO block, run again on the migrated schema, raises nothing."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(ACL)
        cursor.execute(CHECK)
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    "older, message",
    [
        (OLDER_CHECK, "does not admit: backup_key_unusable"),
        (OLD_WRITER, "operational log writer is not installed as declared"),
        (
            "ALTER TABLE public.stewardship_operational_log "
            "DROP CONSTRAINT operational_event_safe",
            "operational_event_safe is not installed",
        ),
        (
            "ALTER FUNCTION public.stewardship_operational_log_writer_v1() "
            "SECURITY DEFINER",
            "operational log writer is not installed as declared",
        ),
        (
            "ALTER FUNCTION public.stewardship_operational_log_writer_v1() "
            "SET search_path TO pg_catalog",
            "operational log writer is not installed as declared",
        ),
    ],
    ids=["event-list", "writer", "no-check", "definer", "settings"],
)
def test_the_check_refuses_each_older_or_altered_definition(older, message):
    """0187's list, 0193's writer and altered forms of the new ones cannot
    pass 0213's DO block."""
    with (
        pytest.raises(DatabaseError, match=message),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(ACL)
        cursor.execute(older)
        cursor.execute(CHECK)


def test_the_check_refuses_changed_grants():
    """A grant added between the file's start and its check refuses it."""
    with (
        pytest.raises(DatabaseError, match="changed its owner or grants"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(ACL)
        cursor.execute(
            "GRANT EXECUTE ON FUNCTION "
            "public.stewardship_operational_log_writer_v1() TO PUBLIC"
        )
        cursor.execute(CHECK)


def test_the_file_runs_again_over_the_older_definitions():
    """The whole file, run over both older definitions, installs 0213's
    (as the users swap test reruns it)."""
    with transaction.atomic(), connection.cursor() as cursor:
        for older in (OLDER_CHECK, OLD_WRITER):
            cursor.execute(older)
        cursor.execute(FROZEN)
        cursor.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname='operational_event_safe'"
        )
        assert "'backup_key_unusable'" in cursor.fetchone()[0]
        # 0213's own writer; the release's is 0248's (#3317).
        cursor.execute(
            "SELECT prosrc FROM pg_proc WHERE oid="
            "'public.stewardship_operational_log_writer_v1()'::regprocedure"
        )
        installed = cursor.fetchone()[0]
        assert "('failure','backup_key_unusable','CRITICAL')" in installed
        assert "family_submit_failed" not in installed
        transaction.set_rollback(True)


def test_the_previous_release_answers_not_t_once_0213_committed():
    """The rollback guard: the previous release's check cannot pass here.

    That release ships every migration but 0213's and the writer body 0193
    installed. Its ``migrations_match`` fails on the migrated database, and
    its writer digest no longer matches; this release's pieces both pass.
    """
    shipped = disk_migrations()
    assert THIS in shipped
    previous = [migration for migration in shipped if migration != THIS]
    old_body = re.search(r"AS \$\$(.*?)\$\$;", OLD_WRITER, re.S).group(1)
    old_digest = hashlib.md5(old_body.encode()).hexdigest()
    assert old_digest != _writer_guard_digest()
    old_guard = writer_guard_installed().replace(_writer_guard_digest(), old_digest)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {migrations_match(shipped)}, {migrations_match(previous)}, "
            f"{writer_guard_installed()}, {old_guard}"
        )
        assert cursor.fetchone() == (True, False, True, False)
