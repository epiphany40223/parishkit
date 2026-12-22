"""The two alerts about the server's updater, on the real database (#3553).

Real restricted logins, the real episode trigger and the real operational
collector read a status file as the updater writes it. The rules over days
are in ``test_update_health.py``; here an earlier observation is made by
moving the episode's times back with its triggers briefly disabled, never by
sleeping. The last tests upgrade the bodies before the migration and check its
DO block. That SQL renders both kinds as Python does is the fan-out test's.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship import update_status
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs import update_health
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalNotice,
)
from parishkit.stewardship.observability import Event

from .earlier_guards import definition_before
from .task_logins import task_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_operational_collection_postgresql import consume, schedule

pytestmark = pytest.mark.django_db(transaction=True)

MARK = {"release": "stewardship-v9.0.0", "time": "2026-01-01T03:00:00Z", "step": "x"}


@pytest.fixture
def report(tmp_path, monkeypatch):
    """Write the updater's report of a check that ended ``ago``."""
    path = tmp_path / "update-status.json"
    monkeypatch.setattr(update_status, "FILE", path)
    monkeypatch.setattr(update_status, "VERSION", "1.0.0")

    def write(result="none", ago=timedelta(0), **fields):
        time = (datetime.now(UTC) - ago).strftime("%Y-%m-%dT%H:%M:%SZ")
        check = {"time": time, "result": result}
        content = {"format": 1, "last_check": check, "held_for_person": False}
        path.write_text(json.dumps(content | fields))

    return write


def observe():
    """The collector's two checks, as the worker does them."""
    with task_login(ServiceRole.WORKER, exact=True), work_transaction():
        update_health.observe_update_failure()
        update_health.observe_update_checks()


def shift(**back):
    """Move the open episode's times back (hours), as if that long ago."""
    table = "stewardship_ops_incident"
    moves = ",".join(f"{k}={k}-interval '{v} hours'" for k, v in back.items())
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
        cursor.execute(f"UPDATE {table} SET {moves} WHERE resolved_at IS NULL")
        cursor.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")


def notices():
    """Each notice's kind and phase, oldest first."""
    return list(
        OperationalNotice.objects.order_by("created_at").values_list(
            "incident__kind", "phase"
        )
    )


def test_a_failed_update_is_one_alert_that_ends_by_itself(report):
    """Told once for a failed release, and once a day for one that waits for a
    person. The scheduler keeps the collector running while it is open."""
    assert schedule() == ()
    report("failed", failed=MARK)
    observe()
    shift(first_seen=24, last_seen=24, last_notice_at=24)
    observe()
    assert notices() == [("update_failed", "opened")]
    report("failed", failed=MARK, held_for_person=True)
    observe()
    observe()
    assert notices() == [("update_failed", "opened"), ("update_failed", "repeated")]
    incident = OperationalIncident.objects.get()
    assert (incident.level, incident.occurrences) == ("CRITICAL", 3)
    report("done")
    (identifier,) = schedule()
    assert consume(identifier)
    assert notices()[2:] == [("update_failed", "resolved")]
    recovered = OperationalLog.objects.get(event=Event.INCIDENT_RECOVERED)
    assert recovered.context["incident_kind"] == "update_failed"


def test_a_refused_check_alerts_only_when_one_a_day_on_is_refused_too(report):
    """Until then its episode is a silent WARNING, whose end is silent too."""
    report("refused")
    observe()
    shift(first_seen=25, last_seen=25)
    report("refused", timedelta(hours=26))
    observe()
    incident = OperationalIncident.objects.get()
    assert (incident.level, incident.occurrences) == ("WARNING", 1)
    report()
    observe()
    assert notices() == []
    report("refused")
    observe()
    shift(first_seen=25, last_seen=25)
    observe()
    assert notices() == [("update_failed", "escalated")]


def test_checks_that_stopped(report):
    """Silent from two days on, told after a day of it, over at a check, for
    which the scheduler keeps the collector running; and a WARNING from before
    the site was down starts again."""
    report(ago=timedelta(days=8))
    observe()
    shift(first_seen=100, last_seen=80)
    observe()
    assert notices() == []
    assert OperationalIncident.objects.filter(resolved_at=None).count() == 1
    shift(first_seen=24)
    observe()
    observe()
    assert notices() == [("update_checks_stopped", "escalated")]
    report()
    (identifier,) = schedule()
    assert consume(identifier)
    assert notices()[1:] == [("update_checks_stopped", "resolved")]


def test_checks_that_a_policy_makes_weekly_or_turns_off(report):
    """*Proposed, #3641*: eight days are not too long for a weekly server;
    ten are; turning checks off ends the alert; and turned on again, the
    count starts then, not at the old check."""
    report(ago=timedelta(days=8), checks={"every": "sunday", "since": None})
    observe()
    assert not OperationalIncident.objects.exists()
    report(ago=timedelta(days=10), checks={"every": "sunday", "since": None})
    observe()
    shift(first_seen=25)
    observe()
    assert notices() == [("update_checks_stopped", "escalated")]
    report(ago=timedelta(days=10), checks={"every": None, "since": None})
    observe()
    assert notices()[1:] == [("update_checks_stopped", "resolved")]
    changed = (datetime.now(UTC) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    report(ago=timedelta(days=10), checks={"every": "day", "since": changed})
    observe()
    assert not OperationalIncident.objects.filter(resolved_at=None).exists()


def test_a_clock_that_was_put_right_silences_no_other_alert(report):
    """The trigger refuses any change to an episode last seen at a time still
    to come; that one waits, and the failure is told."""
    report(ago=timedelta(hours=60))
    observe()
    shift(first_seen=-96, last_seen=-96)
    report("failed", failed=MARK)
    observe()
    assert notices() == [("update_failed", "opened")]
    assert OperationalIncident.objects.filter(resolved_at=None).count() == 2


@pytest.mark.parametrize(
    ("rule", "told"),
    [("_observe_checks", ["opened", "resolved"]), ("_observe_failure", ["opened"])],
)
def test_a_check_that_cannot_run_leaves_its_entry(report, monkeypatch, rule, told):
    """A defect in one ends no other check, the other alert's least of all, and
    System logs names it."""
    report("failed", failed=MARK)
    observe()

    def broken(*reading):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(update_health, rule, broken)
    report("done")
    (identifier,) = schedule()
    assert consume(identifier)
    assert notices() == [("update_failed", phase) for phase in told]
    entry = OperationalLog.objects.get(event=Event.TASK_FAILED)
    assert (entry.level, entry.context["failure"]) == ("ERROR", "update_health_check")


# The migration, with its number taken from its file's name. ``FROZEN`` runs
# whole; ``ACL`` and ``CHECK`` are its first and last statements.
(FILE,) = (SCHEMA_FILES / "migrations").glob("*_update_alerts.sql")
NUMBER = FILE.name[:4]
FROZEN = FILE.read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index(f"SELECT set_config('stewardship.migration_{NUMBER}_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
CONTEXT, CONTENT = "stewardship_safe_context_v1", "stewardship_ops_content_v2"
KINDS = FROZEN[FROZEN.index("ALTER TABLE public.stewardship_ops_incident DROP") :]
KINDS = KINDS[: KINDS.index("]));") + 4]
EARLIER_KINDS = KINDS.replace(
    ", ('update_failed'::varchar)::text, ('update_checks_stopped'::varchar)::text", ""
)
OLDER = {
    "kinds": EARLIER_KINDS,
    "context": definition_before(NUMBER, CONTEXT),
    "content": definition_before(NUMBER, CONTENT),
}
# This file's own bodies: "~" sorts after the "_" in its name.
OWN = [definition_before(f"{NUMBER}~", name) for name in (CONTEXT, CONTENT)]
BODIES = "did not replace"


def installed(cursor):
    """The three replaced objects, whole, with their owners and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname IN (%s, %s) UNION ALL "
        "SELECT pg_get_constraintdef(oid), convalidated::text, NULL "
        "FROM pg_constraint WHERE conname='ops_incident_kind' ORDER BY 1",
        [CONTEXT, CONTENT],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the bodies before it, the whole file installs what an empty
    database's migrations did."""
    assert EARLIER_KINDS != KINDS
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for statement in (KINDS, *OWN):
            cursor.execute(statement)
        fresh = installed(cursor)
        assert len(fresh) == 3
        for statement in OLDER.values():
            cursor.execute(statement)
        assert not {row[0] for row in installed(cursor)} & {row[0] for row in fresh}
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (OLDER["kinds"], "does not admit exactly"),
        (OLDER["context"], BODIES),
        (OLDER["content"], BODIES),
        (f"ALTER FUNCTION {CONTENT}(uuid,text,uuid) SECURITY DEFINER", BODIES),
        (f"ALTER FUNCTION {CONTEXT}(text,jsonb) SET search_path TO public", "changed"),
        (f"REVOKE EXECUTE ON FUNCTION {CONTEXT}(text,jsonb) FROM PUBLIC", "changed"),
    ],
)
def test_the_closing_check_refuses(statement, message):
    """It passes on the file's own objects, and refuses each other state."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(FROZEN)
        cursor.execute(ACL)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration {NUMBER}.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
