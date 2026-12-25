"""The alert about the server's disk, on the real database (#3768, frozen 0265).

Real restricted logins, the real episode trigger and the real operational
collector judge a reading of a made-up disk. The rules over days are in
``test_disk_health.py``; here an hour passes by moving the episode's times back
with its triggers briefly disabled, never by sleeping. The last tests upgrade
the objects before the migration and check its DO block. That SQL renders the
kind as Python does is the fan-out test's.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship import disk_space
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.disk_space import GB
from parishkit.stewardship.jobs import operational_collection
from parishkit.stewardship.jobs.disk_health import observe_disk
from parishkit.stewardship.jobs.dispatch import execute_hint
from parishkit.stewardship.jobs.operational_collection import (
    TASK_TYPE,
    collection_handler,
)
from parishkit.stewardship.jobs.operational_models import OperationalIncident
from parishkit.stewardship.jobs.queues import WorkQueue
from parishkit.stewardship.observability import Event

from .earlier_guards import definition_before
from .task_logins import task_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_operational_collection_postgresql import schedule
from .test_update_alerts_postgresql import installed, notices, shift

pytestmark = pytest.mark.django_db(transaction=True)

PATHS = {"reports": "/made-up/reports", "media": "/made-up/media"}


@pytest.fixture
def worker(monkeypatch):
    """Run one collection with ``free`` GB of 80 left, or an unread disk."""
    monkeypatch.setattr(operational_collection, "needs_disk_observation", lambda: True)

    def run(free):
        def usage(path):
            """The made-up disk's figures."""
            if free is None:
                raise OSError("synthetic")
            return SimpleNamespace(total=80 * GB, free=int(free * GB))

        monkeypatch.setattr(disk_space.shutil, "disk_usage", usage)
        # A task of its own for each run, whatever the minute.
        key = uuid4()
        monkeypatch.setattr(operational_collection, "_minute_key", lambda now: key)
        (identifier,) = schedule()
        with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
            return execute_hint(
                identifier,
                queue=WorkQueue.GENERAL,
                worker_id=uuid4(),
                handlers={TASK_TYPE: collection_handler(paths=PATHS)},
            )

    return run


def test_a_low_disk_is_one_alert_that_ends_by_itself(worker):
    """Silent for an hour, told, unmoved by a disk not read, and over."""
    assert worker(9)
    assert notices() == []
    shift(first_seen=1, last_seen=1)
    assert worker(9) and worker(9)
    assert notices() == [("disk_low", "escalated")]
    assert worker(None) and worker(13)
    assert notices() == [("disk_low", "escalated")]
    incident = OperationalIncident.objects.get()
    assert (incident.level, incident.occurrences) == ("CRITICAL", 3)
    assert worker(60) and worker(60)
    assert notices() == [("disk_low", "escalated"), ("disk_low", "resolved")]
    recovered = OperationalLog.objects.get(event=Event.INCIDENT_RECOVERED)
    assert recovered.context["incident_kind"] == "disk_low"


def test_a_disk_nearly_full_is_told_at_once(worker):
    """The worker's login may open it, and read the newest backup's size."""
    assert worker(None)
    assert not OperationalIncident.objects.exists()
    assert worker(1)
    assert notices() == [("disk_low", "opened")]


def test_a_check_that_cannot_run_leaves_its_entry(worker, monkeypatch):
    """It ends nothing, and System logs names the check."""
    assert worker(1)

    def broken(*sizes):
        raise RuntimeError("synthetic")

    monkeypatch.setattr(operational_collection, "observe_disk", broken)
    assert worker(60)
    assert notices() == [("disk_low", "opened")]
    entry = OperationalLog.objects.get(event=Event.TASK_FAILED)
    assert (entry.level, entry.context["failure"]) == ("ERROR", "disk_health_check")


def test_an_open_alert_keeps_the_collector_running():
    """Nothing else need wake it, as with no ParishSoft refresh set up."""
    assert schedule() == ()
    with task_login(ServiceRole.WORKER, exact=True), work_transaction():
        observe_disk(80 * GB, GB)
    assert len(schedule()) == 1


(FILE,) = (SCHEMA_FILES / "migrations").glob("*_disk_alert.sql")
NUMBER = FILE.name[:4]
FROZEN = FILE.read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index(f"SELECT set_config('stewardship.migration_{NUMBER}_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
CONTEXT, CONTENT = "stewardship_safe_context_v1", "stewardship_ops_content_v2"
KINDS = FROZEN[FROZEN.index("ALTER TABLE public.stewardship_ops_incident DROP") :]
KINDS = KINDS[: KINDS.index("]));") + 4]
OLDER = {
    "kinds": KINDS.replace(", ('disk_low'::varchar)::text", ""),
    "context": definition_before(NUMBER, CONTEXT),
    "content": definition_before(NUMBER, CONTENT),
}
# This file's own bodies: "~" sorts after the "_" in its name.
OWN = [definition_before(f"{NUMBER}~", name) for name in (CONTEXT, CONTENT)]
BODIES = "did not replace"


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the objects before it, the whole file installs what an empty
    database's migrations did."""
    assert OLDER["kinds"] != KINDS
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
