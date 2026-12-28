"""A server clock that was set back is told at once, on the real database (#4141,
frozen 0295).

The real scheduler and worker logins, tasks, triggers and fan-out. ``set_back`` moves
every stored time instead of a clock, and only the producer's own minute is pinned,
so that a minute comes again exactly. The last tests upgrade a site and check the
migration's DO block. That SQL renders the words as Python does is the fan-out test's.
"""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.audit.services import operational
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs import (
    clock_health,
    operational_collection,
    operational_slack_tasks,
)
from parishkit.stewardship.jobs.clock_health import observe_clock, shown_step
from parishkit.stewardship.jobs.models import TaskRun
from parishkit.stewardship.jobs.operational_content import (
    TITLES,
    IncidentKind,
    IncidentLevel,
)
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalRecipient,
)
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_storage import record_observation
from parishkit.stewardship.jobs.ownership import database_now
from parishkit.stewardship.observability import Event
from parishkit.stewardship.readiness_delivery import DeliveryOutcome

from ..log_samples import sample as log_sample
from .clock_jumps import HOUR, set_back
from .earlier_guards import definition_before, newest_kinds
from .task_logins import task_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_operational_collection_postgresql import consume, schedule
from .test_operational_fanout_postgresql import consume as fanout
from .test_operational_fanout_postgresql import schedule as schedule_fanout
from .test_operational_routing_postgresql import routing  # noqa: F401
from .test_operational_slack_postgresql import consume as consume_slack
from .test_operational_slack_postgresql import schedule as schedule_slack
from .test_operational_slack_postgresql import slack_setup  # noqa: F401
from .test_update_alerts_postgresql import notices

pytestmark = pytest.mark.django_db(transaction=True)

KIND = "clock_set_back"
OPENED, RESOLVED = (KIND, "opened"), (KIND, "resolved")
FAILED = ("task_failed", "opened")


def sent():
    """Every notice until now, by kind: ``set_back`` moves their times."""
    return sorted(notices())


def fail():
    """A CRITICAL entry, which intake must take in."""
    operational(Event.TASK_FAILED, level="CRITICAL", **log_sample(Event.TASK_FAILED))


@pytest.fixture
def collect(monkeypatch):
    """Run the collector in a minute, ``later`` than the first one, by its clock.

    The first run ends a task, which is what a later step is measured by. The minute
    is ten minutes ahead, so that no task of a slow test ends after it.
    """
    with transaction.atomic():
        start = database_now() + timedelta(minutes=10)

    def run(later=0):
        """The scheduler's task, run by the worker; every notice until now."""
        monkeypatch.setattr(
            operational_collection,
            "database_now",
            lambda: start + timedelta(minutes=later),
        )
        (identifier,) = schedule()
        assert consume(identifier)
        assert schedule() == ()
        return sent()

    fail()
    assert run() == [FAILED]
    return run


def look():
    """The check alone, as the worker does it; every notice until now."""
    with task_login(ServiceRole.WORKER, exact=True), work_transaction():
        observe_clock()
    return sent()


def shown():
    """The step that System health gets, read as the web login."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        first_seen = OperationalIncident.objects.values_list(
            "first_seen", flat=True
        ).get(kind=KIND)
        return shown_step(first_seen, database_now())


def test_a_step_is_told_in_its_first_minute_and_only_once(collect):
    """The minute comes again and has its task already, and an alert that was open
    before the step stands still; neither holds this one back. The end is told."""
    set_back(HOUR)
    told = collect()
    assert told == [OPENED, FAILED]
    assert shown().minutes in (59, 60)
    # Other alerts' intake goes on too, minute after minute.
    fail()
    for later in (1, 2):
        assert collect(later) == told
    assert not operational_collection.pending_logs().exists()

    set_back(-HOUR)
    assert shown() is None
    assert collect(3) == [OPENED, RESOLVED, FAILED]


def test_a_further_step_sends_no_other_alert_and_intake_goes_on(collect):
    """The page shows the new end."""
    set_back(HOUR)
    told = collect()
    set_back(HOUR)
    assert collect() == told
    assert shown().minutes in range(118, 121)
    set_back(-2 * HOUR)
    assert collect(1) == [OPENED, RESOLVED, FAILED]
    # A new step after the end is news.
    set_back(HOUR)
    assert collect(2).count(OPENED) == 2


@pytest.mark.parametrize("seconds,told", [(3, False), (240, False), (400, True)])
def test_small_corrections_are_not_told(collect, seconds, told):
    """As time synchronization makes them, and a step that is soon over."""
    set_back(seconds)
    assert (OPENED in look()) is told


def test_a_new_site_without_a_finished_task_is_left_alone():
    """There is nothing to compare with, and no reason for the collector to run."""
    assert schedule() == ()
    assert look() == []


def test_both_reads_use_the_index_of_finished_tasks(collect):
    """The scheduler makes one of them on every loop, over every task there is."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL enable_seqscan = off")
        cursor.execute("SET LOCAL enable_bitmapscan = off")
        cursor.execute("SET LOCAL enable_sort = off")
        finished = clock_health._finished()
        for query in (
            finished.order_by("-updated_at").values_list("updated_at")[:1],
            finished.filter(updated_at__gte=database_now()).values("updated_at"),
        ):
            assert "task_terminal_updated" in query.explain()


def test_each_administrator_gets_the_email_after_the_step(routing):  # noqa: F811
    """It is prepared at once, and due by the clock as it reads now."""
    for identifier in schedule_fanout():
        assert fanout(identifier, routing[0])
    set_back(HOUR)
    assert OPENED in look()
    (identifier,) = schedule_fanout()
    assert fanout(identifier, routing[0])
    mails = OperationalRecipient.objects.filter(cohort__notice__incident__kind=KIND)
    assert {mail.address for mail in mails} == {
        "admin@example.org",
        "second@example.org",
    }
    with transaction.atomic():
        now = database_now()
    for mail in mails:
        title = TITLES[IncidentKind.CLOCK_SET_BACK]
        assert mail.outbox.render.subject.endswith(f"CRITICAL: {title}")
        assert mail.outbox.not_before is None or mail.outbox.not_before <= now
        assert TaskRun.objects.get(pk=mail.outbox.task_id).created_at <= now


def test_slack_gets_it_after_the_step(slack_setup, monkeypatch):  # noqa: F811
    """Its task runs at once too."""
    texts = []

    def submit(value, notification, **options):
        texts.append(notification.message()["text"])
        return DeliveryOutcome.ACCEPTED

    monkeypatch.setattr(operational_slack_tasks, "submit_operational_slack", submit)
    for identifier in schedule_slack():
        assert consume_slack(identifier, slack_setup)
    set_back(HOUR)
    look()
    (identifier,) = schedule_slack()
    assert consume_slack(identifier, slack_setup)
    assert f"CRITICAL: {TITLES[IncidentKind.CLOCK_SET_BACK]}" in texts[-1]


# The migration, with its number taken from its file's name.
(FILE,) = (SCHEMA_FILES / "migrations").glob("*_clock_alert.sql")
NUMBER = FILE.name[:4]
FROZEN = FILE.read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index(f"SELECT set_config('stewardship.migration_{NUMBER}_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
CONTENT = "stewardship_ops_content_v2"
KINDS = FROZEN[FROZEN.index("ALTER TABLE public.stewardship_ops_incident DROP") :]
KINDS = KINDS[: KINDS.index("]));") + 4]
OLDER = {
    "kinds": KINDS.replace(f", ('{KIND}'::varchar)::text", ""),
    "content": definition_before(NUMBER, CONTENT),
}


def execute(*statements):
    """Run each statement, in one transaction."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for statement in statements:
            cursor.execute(statement)


@pytest.fixture
def before_upgrade():
    """The replaced objects as the release before has them; the step upgrades."""
    execute(*OLDER.values())
    try:
        yield lambda: execute(FROZEN)
    finally:
        execute(newest_kinds(), definition_before("9999", CONTENT))


def test_a_site_whose_clock_was_set_back_upgrades(before_upgrade, collect):
    """An open incident stays as it is, and the step is told after the upgrade."""
    with work_transaction():
        record_observation(
            IncidentKind.DISK_LOW, IncidentLevel.WARNING, policy=IncidentPolicy()
        )
    set_back(HOUR)
    with pytest.raises(DatabaseError, match="ops_incident_kind"):
        look()
    before = list(OperationalIncident.objects.order_by("kind").values())

    before_upgrade()
    assert list(OperationalIncident.objects.order_by("kind").values()) == before
    assert look() == [OPENED, FAILED]


def installed(cursor):
    """The replaced objects, whole, with their owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname=%s UNION ALL "
        "SELECT pg_get_constraintdef(oid), convalidated::text, NULL "
        "FROM pg_constraint WHERE conname='ops_incident_kind' ORDER BY 1",
        [CONTENT],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the objects before it, the whole file installs what an empty
    database's migrations did."""
    assert OLDER["kinds"] != KINDS
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for statement in (KINDS, definition_before(f"{NUMBER}~", CONTENT)):
            cursor.execute(statement)
        fresh = installed(cursor)
        for statement in OLDER.values():
            cursor.execute(statement)
        older = {row[0] for row in installed(cursor)}
        assert len(older) == 2 and not older & {row[0] for row in fresh}
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


OTHER = f"other_{uuid4().hex[:8]}"
SIGNATURE = f"{CONTENT}(uuid,text,uuid)"
WRITTEN, CHANGED = "not installed as written", "changed the replaced"
REFUSED = {
    "kinds": (OLDER["kinds"], "admit exactly the 38 kinds"),
    "content": (OLDER["content"], WRITTEN),
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", WRITTEN),
    "path": (f"ALTER FUNCTION {SIGNATURE} SET search_path TO public", WRITTEN),
    "gone": (f"ALTER FUNCTION {SIGNATURE} RENAME TO other", WRITTEN),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO {OTHER}", CHANGED),
    "owner": (f"ALTER FUNCTION {SIGNATURE} OWNER TO {OTHER}", CHANGED),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """It passes on the file's own objects, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"CREATE ROLE {OTHER}")
        cursor.execute(FROZEN)
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration {NUMBER}.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
