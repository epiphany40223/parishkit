"""The server's update runs in System logs, on the real database (#3214, frozen
0287).

The worker's restricted login reads the updater's file and records each run once.
Which runs, and how often, is in ``test_update_runs.py``. The last tests compare the
audit check in SQL with Python's, and run the migration's DO block on wrong states.
"""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship import update_status
from parishkit.stewardship.audit.models import AuditContext, AuditEvent
from parishkit.stewardship.audit.schemas import ContextKind, sanitize
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs.update_health import observe_update_failure
from parishkit.stewardship.jobs.update_runs import MOST, record_update_runs

from .earlier_guards import definition_before
from .task_logins import task_login
from .test_operational_collection_postgresql import consume, schedule

pytestmark = pytest.mark.django_db(transaction=True)

NAME = "stewardship_context_action_v1"
FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0287_update_run_audit.sql"
).read_text(encoding="utf-8")
START = FROZEN.index("SELECT set_config('stewardship.migration_0287_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
CHECK = FROZEN[FROZEN.index("DO $check$") :]
MARK = {"release": "stewardship-v9.0.0", "time": "2026-01-01T03:00:00Z", "step": "x"}


@pytest.fixture
def report(tmp_path, monkeypatch):
    """Write the updater's file after an update that ended ``time``."""
    path = tmp_path / "update-status.json"
    monkeypatch.setattr(update_status, "FILE", path)
    monkeypatch.setattr(update_status, "VERSION", "1.1.0")

    def write(outcome, time=None, **fields):
        now = datetime.now(UTC).strftime(update_status.TIME)
        tags = {"from": "stewardship-v1.0.0", "to": "stewardship-v1.1.0"}
        last = {"time": time or now, "step": "health", "outcome": outcome, **tags}
        content = {
            "format": 1,
            "held_for_person": False,
            "last_check": {"time": now, "result": "none"},
            "last_update": last,
        }
        path.write_text(json.dumps(content | fields))
        return last["time"]

    return write


def look():
    """The collector's step, as the worker does it."""
    with task_login(ServiceRole.WORKER, exact=True), work_transaction():
        record_update_runs()


def records():
    """Each record's type and context, oldest first."""
    rows = AuditContext.objects.filter(event__event_type__startswith="server_update_")
    rows = rows.order_by("event__created_at")
    return [(row.event.event_type, row.context) for row in rows]


def test_the_worker_records_each_run_once(report):
    """Under its own login, which may not read a record's details; then a person's
    going back, and an update that fails and waits for a person."""
    time = report("done")
    look()
    look()
    versions = {"update_from": "1.0.0", "update_to": "1.1.0"}
    assert records() == [("server_update_installed", versions | {"update_time": time})]
    event = AuditEvent.objects.get(event_type="server_update_installed")
    assert event.actor_id is None and event.subject_id is not None
    assert (event.ownership_scope, event.auditcontext.actor_kind) == (
        "deployment",
        "system",
    )
    report("done", time, failed=MARK | {"outcome": "rolled back from"})
    look()
    look()
    assert [kind for kind, _ in records()] == [
        "server_update_installed",
        "server_update_went_back",
    ]
    report("failed", "2026-01-02T03:00:00Z", held_for_person=True)
    look()
    refused = {"time": "2026-01-03T03:00:00Z", "result": "refused"}
    report("failed", "2026-01-02T03:00:00Z", held_for_person=True, last_check=refused)
    look()
    assert [kind for kind, _ in records()][2:] == ["server_update_unsettled"]


def test_a_later_hold_is_recorded_once_a_check_worked_between(report):
    """The newest record's own time decides, read under the worker's login."""

    def refused(minute, worked):
        """A refusal on a held site whose last check that worked was then."""
        at = (now - timedelta(minutes=minute)).strftime(update_status.TIME)
        check = {"time": at, "result": "refused"}
        good = {"time": worked.strftime(update_status.TIME), "turn": None}
        report(
            "failed",
            "2026-01-02T03:00:00Z",
            held_for_person=True,
            last_check=check,
            last_successful_check=good,
        )
        look()
        return [kind for kind, _ in records()]

    now = datetime.now(UTC)
    once = refused(3, now - timedelta(days=1))
    assert once == ["server_update_unsettled"]
    assert refused(2, now - timedelta(hours=1)) == once
    # Later than the record, and within what a clock may be ahead.
    assert refused(1, now + timedelta(minutes=5)) == once * 2


def test_the_collector_records_them(report):
    """Beside the alerts, whose open episode has the scheduler wake it here."""
    report("failed", failed=MARK)
    with task_login(ServiceRole.WORKER, exact=True), work_transaction():
        observe_update_failure()
    (identifier,) = schedule()
    assert consume(identifier)
    assert [kind for kind, _ in records()] == ["server_update_failed"]


def test_a_changing_file_does_not_fill_the_log(report):
    for hour in range(MOST + 3):
        report("failed", f"2026-01-02T{hour:02}:00:00Z")
        look()
    assert len(records()) == MOST


def admitted(kind, context):
    """What the audit check in SQL answers."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_safe_context_v1(%s, %s::jsonb)",
            [kind, json.dumps(context)],
        )
        return cursor.fetchone()[0]


@pytest.mark.parametrize("key", update_status.RUN_FIELDS)
def test_sql_and_python_hold_a_run_to_the_same_patterns(key):
    good = ["1.60.0", "999999.0.999999", "health", "a" * 40, "2027-01-15T07:30:00Z"]
    values = [
        *good,
        1,
        None,
        "",
        [good[0]],
        "1.60",
        "1.60.0.1",
        "1234567.0.0",
        "v1.0.0",
    ]
    values += [f"{each}\n" for each in good] + [f" {each}" for each in good]
    values += ["a" * 41, "start background", "self-update", "2027-01-15", "\u0661.0.0"]
    answers = set()
    for value in values:
        try:
            sanitize(ContextKind.ACTION, {key: value})
            python = True
        except ValueError:
            python = False
        assert admitted("action", {key: value}) is python, value
        assert admitted("task", {key: value}) is False
        answers.add(python)
    assert answers == {True, False}


def test_the_migration_replaces_the_check_and_refuses_another_one():
    """The file installs what a new site has, on the function before it; its DO
    block refuses that older one, a looser one, other rights and other grants."""
    ours, before = definition_before("0287~", NAME), definition_before("0287", NAME)
    signature = f"public.{NAME}(jsonb)"

    def body(cursor):
        """The installed function, whole."""
        cursor.execute("SELECT pg_get_functiondef(%s::regprocedure)", [signature])
        return cursor.fetchone()[0]

    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(ours)
        fresh = body(cursor)
        cursor.execute(before)
        assert body(cursor) != fresh
        cursor.execute(FROZEN)
        assert body(cursor) == fresh
        transaction.set_rollback(True)
    for change, message in (
        (before, "not installed as written"),
        (ours.replace("'^[a-z_]{1,40}$'", "'^[a-z_]'"), "not installed as written"),
        (f"ALTER FUNCTION {signature} SECURITY DEFINER", "not installed as written"),
        (f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC", "grants"),
    ):
        with (
            pytest.raises(DatabaseError, match=f"Migration 0287.*{message}"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(ours)
            cursor.execute(ACL)
            cursor.execute(change)
            cursor.execute(CHECK)
