"""The origin check's helper kill is recorded durably (#2671 H2, migration 0219).

``stewardship_safe_context_v1`` admits ``origin_check`` as the timeout's
``what`` and ``origin_check_worker`` as its ``helper``. These tests prove a
killed origin check helper leaves its ``helper_timed_out`` row (PS-R-014),
that SQL still refuses other names, and that the file's closing DO block
refuses the definition it replaces (0206's), rights it should not have and
changed grants.
"""

import io
import subprocess
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship import origin_check
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.deployment import DeploymentProfile
from parishkit.stewardship.observability import Event

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0219_origin_check_timeout.sql").read_text(encoding="utf-8")
SNAPSHOT_START = FROZEN.index("SELECT set_config('stewardship.migration_0219_acl'")
# The file's grants snapshot and its closing DO block, run together.
SNAPSHOT = FROZEN[SNAPSHOT_START : FROZEN.index(";\n", SNAPSHOT_START) + 1]
CHECK = FROZEN[FROZEN.index("DO $check$") :]
# This file's own stewardship_safe_context_v1 statement, which later files
# replace (0221, #2889).
OWN_START = FROZEN.index(
    "CREATE OR REPLACE FUNCTION public.stewardship_safe_context_v1("
)
OWN = FROZEN[OWN_START : FROZEN.index("END $_$;", OWN_START) + len("END $_$;")]


class TimedOutHelper:
    """A ``Popen`` stand-in that never answers: no process, no real signal."""

    def __init__(self, *args, **kwargs):
        """Start out running, with closable pipes."""
        self.running, self.kills = True, 0
        self.stdin, self.stdout = io.BytesIO(), io.BytesIO()

    def communicate(self, payload, timeout):
        """Run past the deadline."""
        raise subprocess.TimeoutExpired("origin_check_worker", timeout)

    def poll(self):
        """None while running."""
        return None if self.running else -9

    def kill(self):
        """Count the KILL instead of sending one."""
        self.kills += 1

    def wait(self, timeout=None):
        """Reap at once."""
        self.running = False
        return -9


def test_a_killed_origin_check_helper_leaves_its_entry(monkeypatch):
    """The check is not verified, and one ERROR names the limit and helper."""
    monkeypatch.setattr(origin_check.subprocess, "Popen", TimedOutHelper)
    assert not origin_check.check_public_origin(
        "https://parish.example.org", DeploymentProfile.PRODUCTION
    )
    entry = OperationalLog.objects.get()
    assert (entry.event, entry.level, entry.schema) == (
        Event.HELPER_TIMED_OUT.value,
        "ERROR",
        "timeout",
    )
    assert entry.context["what"] == "origin_check"
    assert entry.context["helper"] == "origin_check_worker"
    assert entry.context["limit_seconds"] == 5
    assert entry.context["elapsed_seconds"] >= 0


@pytest.mark.parametrize(
    "context",
    [
        '{"what": "origin_lookup"}',
        '{"helper": "origin_check"}',
        '{"what": 5}',
    ],
)
def test_sql_refuses_other_names(context):
    """SQL holds the same closed sets as Python."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_safe_context_v1('timeout', %s::jsonb)", [context]
        )
        assert cursor.fetchone()[0] is False


def test_the_do_block_passes_installed_and_refuses_each_missing_part():
    """Installed it passes; 0206's body, definer rights or a grant change fail.

    0221 (#2889) widened the what list after this file, so each case first
    puts 0219's own body back (CREATE OR REPLACE keeps the grants), and
    every case rolls back.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(SNAPSHOT)
        cursor.execute(OWN)
        cursor.execute(CHECK)
        transaction.set_rollback(True)
    old = (MIGRATIONS / "0206_drop_address_match.sql").read_text(encoding="utf-8")
    start = old.index("CREATE OR REPLACE FUNCTION public.stewardship_safe_context_v1(")
    before = old[start : old.index("END $_$;", start) + len("END $_$;")]
    for change in (
        before,
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
        "SECURITY DEFINER",
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) VOLATILE",
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
        "RESET search_path",
    ):
        with (
            pytest.raises(DatabaseError, match="Migration 0219"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(SNAPSHOT)
            cursor.execute(OWN)
            cursor.execute(change)
            cursor.execute(CHECK)
    with (
        pytest.raises(DatabaseError, match="Migration 0219: .* grants"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(SNAPSHOT)
        cursor.execute(OWN)
        cursor.execute(
            "REVOKE ALL ON FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
            "FROM PUBLIC"
        )
        cursor.execute(CHECK)
