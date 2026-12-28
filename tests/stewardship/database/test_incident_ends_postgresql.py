"""How an incident without a recovery ends, and what a pause between repeats held
back, on the real database (#3766, frozen 0283).

Entries go through the real collector with the worker's restricted login and the
real triggers. Hours pass by moving the incidents back with triggers briefly
disabled, never by sleeping. The last tests upgrade a site with open incidents,
run the release before on this schema, and check the migration's DO block. That
SQL renders every kind as Python does is the fan-out test's.
"""

from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from parishkit.stewardship.audit.critical_events import open_kinds, summary
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.audit.services import operational
from parishkit.stewardship.campaigns.cleanup_requests import request_cancellation
from parishkit.stewardship.campaigns.production_models import (
    ProductionTransitionRequest,
)
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs import (
    backup_health,
    operational_collection,
    operational_sources,
)
from parishkit.stewardship.jobs.delivery_metadata import alert_counts
from parishkit.stewardship.jobs.operational_collection import pending_logs
from parishkit.stewardship.jobs.operational_content import IncidentKind, IncidentLevel
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalLogReceipt,
    OperationalRecipient,
)
from parishkit.stewardship.jobs.operational_policy import (
    QUIET_KINDS,
    TOLD_LATER_KINDS,
    IncidentPolicy,
)
from parishkit.stewardship.jobs.operational_storage import (
    record_observation,
    record_reminder,
)
from parishkit.stewardship.observability import Event
from parishkit.stewardship.readiness_delivery import DeliveryOutcome

from ..log_samples import sample as log_sample
from .cleanup_builders import queued, run
from .earlier_guards import definition_before, newest_kinds
from .task_logins import task_login
from .test_backup_postgresql import recorded
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_operational_collection_postgresql import consume, schedule
from .test_operational_fanout_postgresql import consume as fanout
from .test_operational_fanout_postgresql import schedule as schedule_fanout
from .test_operational_routing_postgresql import routing  # noqa: F401
from .test_operational_slack_postgresql import consume as consume_slack
from .test_operational_slack_postgresql import schedule as schedule_slack
from .test_operational_slack_postgresql import slack_setup  # noqa: F401
from .test_send_alerts_postgresql import pass_time
from .test_update_alerts_postgresql import notices

pytestmark = pytest.mark.django_db(transaction=True)

NEW = (Event.BACKUP_KEY_UNUSABLE, Event.RETRY_REFUSAL_UNRECORDED)
FAILED, CLEANUP = "task_failed", "production_cleanup_failed"
KEY = "backup_key_unusable"


@pytest.fixture
def collect(monkeypatch):
    """Run the collector once, in a task of its own whatever the minute."""

    def once():
        key = uuid4()
        monkeypatch.setattr(operational_collection, "_minute_key", lambda now: key)
        (identifier,) = schedule()
        assert consume(identifier)

    return once


def critical(event=Event.TASK_FAILED):
    """Log one failure as its producer does."""
    with transaction.atomic():
        operational(event, level="CRITICAL", **log_sample(event))


def raw(event):
    """Log an entry of ``event`` as a database trigger can, without details."""
    return OperationalLog.objects.create(
        event=event.value, level="CRITICAL", schema="exception", context={}
    )


def observe(kind):
    """One observation of ``kind``, without a log entry."""
    return record_observation(
        IncidentKind(kind), IncidentLevel.CRITICAL, policy=IncidentPolicy()
    )


def told(kind):
    """The phases told of ``kind``, oldest first."""
    return [phase for each, phase in notices() if each == kind]


def is_open(kind):
    """Whether an incident of ``kind`` is open."""
    return OperationalIncident.objects.filter(
        kind=kind, resolved_at__isnull=True
    ).exists()


def ended(event):
    """Whether Home's banner says that this problem has ended. If not, a problem
    with a tile keeps its link (``system_health.banner_tile``)."""
    return event in alert_counts(timezone.now() - timedelta(days=1), limit=10)[3]


def open_now():
    """The kinds an open Admin page is told of as going on (#3766)."""
    since = timezone.now() - timedelta(days=1)
    counts, _, _, over = alert_counts(since, limit=0)
    return [group["event"] for group in open_kinds(counts, over)]


def stop(status):
    """Stop the go-live, as an Administrator does."""
    request = ProductionTransitionRequest.objects.get(pk=status.request_id)
    request_cancellation(
        request_id=request.pk,
        command_id=uuid4(),
        expected_version=request.version,
        actor_id=uuid4(),
        correlation_id=uuid4(),
        admit=lambda *args: True,
    )


def before_this(monkeypatch):
    """Have the collector of the release before: two entries without a kind of
    their own, and no end or reminder of these kinds."""
    older = dict(operational_sources.EVENT_KINDS)
    for event in NEW:
        del older[event]
    monkeypatch.setattr(operational_sources, "EVENT_KINDS", older)
    for name in ("end_quiet_incidents", "end_finished_cleanup", "tell_later"):
        monkeypatch.setattr(operational_collection, name, lambda: None)
    monkeypatch.setattr(backup_health, "end_key_unusable", lambda: None)


@pytest.mark.parametrize("older", [False, True], ids=["this-release", "the-one-before"])
def test_the_database_takes_in_one_entry_of_every_event(collect, monkeypatch, older):
    """One refused entry would hold back every alert, for good. The release
    before can run on this schema, so its kinds are taken in too."""
    if older:
        before_this(monkeypatch)
    for event in Event:
        raw(event)
    while pending_logs().exists():
        before = pending_logs().count()
        collect()
        assert pending_logs().count() < before
    kinds = dict(
        OperationalLogReceipt.objects.values_list("log__event", "incident__kind")
    )
    assert kinds == {
        event.value: operational_sources.EVENT_KINDS.get(event, "system_failure")
        for event in Event
    }
    assert (KEY in kinds.values()) is not older


def test_a_storm_gives_the_known_repeats_then_one_reminder_then_a_silent_end(collect):
    """A failure every five minutes for two hours tells at 0, 15, 30, 60 and 120
    minutes. The one after that is told when its pause is over; then six hours
    without a failure end it. No message says so."""
    for step in range(25):
        critical()
        collect()
        # A little longer each time: each pause is as long as all before it, and
        # the time the collector itself takes must not make it fall short.
        pass_time(minutes=5, seconds=step)
    expected = ["opened"] + ["repeated"] * 4
    assert told(FAILED) == expected
    critical()
    collect()
    pass_time(minutes=113)  # 118 minutes after a notice told at 125 minutes
    collect()
    assert told(FAILED) == expected
    pass_time(minutes=7)
    collect()
    collect()
    expected.append("repeated")
    assert told(FAILED) == expected
    pass_time(minutes=239)  # 359 minutes after the last failure
    collect()
    assert is_open(FAILED) and not ended(FAILED)
    pass_time(minutes=2)
    collect()
    # Nothing showed that it is over, so the banner doesn't say so.
    assert not is_open(FAILED) and not ended(FAILED)
    assert told(FAILED) == expected
    entry = OperationalLog.objects.get(event="incident_recovered")
    assert entry.level == "INFO"
    # Nothing is left to do, and the next failure is told at once.
    assert schedule() == ()
    critical()
    collect()
    assert told(FAILED) == [*expected, "opened"]


def test_a_failure_after_a_long_stop_opens_its_own_incident(collect):
    """The quiet incident ends before the entries are taken in: the collector may
    have stopped with everything else."""
    critical()
    collect()
    pass_time(hours=7)
    critical()
    collect()
    assert told(FAILED) == ["opened", "opened"]
    assert OperationalIncident.objects.filter(kind=FAILED).count() == 2


def test_a_quiet_end_tells_first_what_nobody_was_told():
    """After a day of failures the pause is longer than the six quiet hours."""
    from parishkit.stewardship.jobs.incident_ends import end_quiet_incidents

    observe(FAILED)
    pass_time(hours=20)
    observe(FAILED)
    pass_time(minutes=5)
    observe(FAILED)
    assert told(FAILED) == ["opened", "repeated"]
    pass_time(hours=6, minutes=1)
    with task_login(ServiceRole.WORKER, exact=True), work_transaction():
        end_quiet_incidents()
    assert told(FAILED) == ["opened", "repeated", "repeated"]
    assert not is_open(FAILED)


def test_several_incidents_end_together_and_only_the_quiet_kinds(collect):
    """Each has its own six hours, and another kind waits for its proof."""
    late, *early = QUIET_KINDS
    for kind in (*early, KEY, "family_submit_failed"):
        observe(kind)
    pass_time(hours=5)
    observe(late)
    pass_time(hours=1, minutes=1)
    collect()
    assert not any(is_open(kind) for kind in early)
    assert is_open(late) and is_open(KEY)
    pass_time(hours=5)
    collect()
    assert not is_open(late) and is_open(KEY)
    assert [phase for kind, phase in notices() if kind in QUIET_KINDS] == [
        "opened"
    ] * len(QUIET_KINDS)


def test_a_refused_address_keeps_its_link_on_home_after_a_quiet_end(collect):
    """Later emails still go to the address until somebody reports the bounce."""
    refused = Event.RETRY_REFUSAL_UNRECORDED
    critical(refused)
    collect()
    pass_time(hours=6, minutes=1)
    collect()
    assert not is_open(refused.value) and told(refused.value) == ["opened"]
    counts, _, _, over = alert_counts(timezone.now() - timedelta(days=1), limit=10)
    (group,) = summary(counts, over)
    assert group["ended_at"] is None and group["tile"] == "mail"


def test_a_clock_that_was_put_back_stops_nothing(collect):
    """The same kind fails again before the clock has passed its last failure: it
    is counted, and every other alert goes out."""
    observe(FAILED)
    observe(KEY)
    pass_time(hours=-2)
    ahead = OperationalIncident.objects.get(kind=FAILED).last_seen
    critical()
    critical(Event.FACT_DRIFT)
    collect()
    assert not pending_logs().exists()
    assert told("storage_integrity") == ["opened"]
    assert is_open(FAILED) and is_open(KEY)
    incident = OperationalIncident.objects.get(kind=FAILED)
    assert (incident.occurrences, incident.last_seen) == (2, ahead)
    assert told(FAILED) == ["opened"]
    assert not OperationalLog.objects.filter(level="ERROR").exists()
    pass_time(hours=8, minutes=1)
    collect()
    assert not is_open(FAILED)


@pytest.mark.parametrize(
    "broken", ["end_quiet_incidents", "end_finished_cleanup", "tell_later"]
)
def test_a_fault_in_ending_holds_back_no_alert(collect, monkeypatch, broken):
    """It leaves an ERROR entry; the failures of that minute are told."""

    def fault():
        raise RuntimeError("synthetic")

    monkeypatch.setattr(operational_collection, broken, fault)
    critical()
    collect()
    assert told(FAILED) == ["opened"]
    entry = OperationalLog.objects.get(level="ERROR")
    assert entry.context["failure"] == "due_work_health_check"


def test_a_refused_backup_ends_with_the_next_finished_backup(collect):
    """With the usual message; one that finished before the refusal proves
    nothing, and neither does time."""
    recorded(age=timedelta(minutes=5))
    critical(Event.BACKUP_KEY_UNUSABLE)
    collect()
    pass_time(hours=30)
    collect()
    assert told(KEY) == ["opened"] and is_open(KEY)
    assert KEY in open_now()
    recorded()
    collect()
    assert told(KEY) == ["opened", "resolved"] and ended(KEY)
    assert KEY not in open_now()


def test_a_backup_that_finished_before_a_slow_intake_ends_the_alert_too(collect):
    """The refusal's own time counts, not when the collector took it in."""
    critical(Event.BACKUP_KEY_UNUSABLE)
    recorded()
    collect()
    assert told(KEY) == ["opened", "resolved"]


def test_a_second_go_live_keeps_a_failed_cleanup_open(response_service, collect):
    """The first is stopped, and the next is queued before the collector looks."""
    first = queued(response_service)
    observe(CLEANUP)
    stop(first)
    second = queued(response_service)
    assert second.request_id != first.request_id
    collect()
    assert told(CLEANUP) == ["opened"] and is_open(CLEANUP)
    assert run(second)
    collect()
    assert told(CLEANUP) == ["opened", "resolved"]


@pytest.mark.parametrize("stopped", [False, True], ids=["finished", "stopped"])
def test_a_failed_cleanup_ends_when_it_finishes_or_the_go_live_stops(
    response_service, collect, stopped
):
    """Not while it is queued again."""
    status = queued(response_service)
    observe(CLEANUP)
    pass_time(hours=30)
    collect()
    assert told(CLEANUP) == ["opened"] and is_open(CLEANUP)
    if stopped:
        stop(status)
    else:
        assert run(status)
    request = ProductionTransitionRequest.objects.get(pk=status.request_id)
    assert request.state == ("cancelled" if stopped else "cleanup_complete")
    collect()
    assert told(CLEANUP) == ["opened", "resolved"] and not is_open(CLEANUP)


def remind(kind):
    """The bare statement, past Python's own rule."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_ops_incident SET action='remind', version=version+1 "
            "WHERE kind=%s AND resolved_at IS NULL",
            [kind],
        )


def test_the_database_refuses_a_reminder_before_its_time():
    """However Python asks, no failure can be told over and over."""
    observe(FAILED)
    pass_time(hours=1)
    with pytest.raises(IntegrityError, match="nothing to tell yet"):
        remind(FAILED)  # nothing came after the notice
    observe(FAILED)
    observe(FAILED)
    with pytest.raises(IntegrityError, match="nothing to tell yet"):
        remind(FAILED)  # told just now, then failed again
    pass_time(hours=1, minutes=1)
    remind(FAILED)
    with pytest.raises(IntegrityError, match="nothing to tell yet"):
        remind(FAILED)
    assert told(FAILED) == ["opened", "repeated", "repeated"]
    incident = OperationalIncident.objects.get(kind=FAILED)
    assert incident.occurrences == 3 and incident.last_seen < incident.last_notice_at


@pytest.mark.parametrize("kind", ["scheduler_lag", "disk_low", "admin_abuse"])
def test_a_kind_that_is_observed_again_is_never_reminded(kind):
    """Those have rules of their own for a repeat."""
    observe(kind)
    observe(kind)
    pass_time(hours=30)
    with pytest.raises(IntegrityError, match="nothing to tell yet"):
        remind(kind)
    with pytest.raises(ValueError, match="told later"):
        record_reminder(IncidentKind(kind))


def test_every_kind_that_is_told_later_is_told_once():
    """The two rules agree for each of them."""
    for kind in TOLD_LATER_KINDS:
        observe(kind)
        observe(kind)
    pass_time(minutes=16)
    for kind in (*TOLD_LATER_KINDS, *TOLD_LATER_KINDS):
        record_reminder(kind)
    for kind in TOLD_LATER_KINDS:
        assert told(kind) == ["opened", "repeated"]


def test_a_reminder_reaches_slack(slack_setup, monkeypatch):  # noqa: F811
    """As a repeat, with the time of the failure it tells of."""
    kind = "storage_integrity"  # what the fixture opened
    observe(kind)
    pass_time(minutes=16)
    record_reminder(IncidentKind(kind))
    delivered = []

    def submit(value, notification, *, seconds, check):
        """Keep what a real channel would get."""
        check()
        delivered.append(notification.alert)
        return DeliveryOutcome.ACCEPTED

    monkeypatch.setattr(
        "parishkit.stewardship.jobs.operational_slack_tasks.submit_operational_slack",
        submit,
    )
    for identifier in schedule_slack():
        assert consume_slack(identifier, slack_setup)
    assert [alert.phase for alert in delivered] == ["opened", "repeated"]
    assert (
        delivered[1].observed_at == OperationalIncident.objects.get(kind=kind).last_seen
    )


def test_a_reminder_reaches_each_administrator_by_email(routing):  # noqa: F811
    """The SQL that admits an alert's words takes the reminder's too."""
    kind = "storage_integrity"  # what the fixture opened
    observe(kind)
    pass_time(minutes=16)
    record_reminder(IncidentKind(kind))
    for identifier in schedule_fanout():
        assert fanout(identifier, routing[0])
    phases = OperationalRecipient.objects.values_list(
        "cohort__notice__phase", "address"
    )
    assert sorted(phases) == [
        (phase, address)
        for phase in ("opened", "repeated")
        for address in ("admin@example.org", "second@example.org")
    ]


# The migration, with its number taken from its file's name.
(FILE,) = (SCHEMA_FILES / "migrations").glob("*_incident_ends.sql")
NUMBER = FILE.name[:4]
FROZEN = FILE.read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index(f"SELECT set_config('stewardship.migration_{NUMBER}_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
CONSTRAINTS = FROZEN[
    FROZEN.index("ALTER TABLE public.stewardship_ops_incident DROP") : FROZEN.index(
        "-- The state trigger, copied"
    )
]
STATE, NOTICE, BINDING, CONTENT = FUNCTIONS = (
    "stewardship_ops_incident_state_v1",
    "stewardship_ops_incident_notice_v1",
    "stewardship_ops_log_receipt_binding_v1",
    "stewardship_ops_content_v2",
)
OLDER_CONSTRAINTS = CONSTRAINTS.replace(
    ", ('backup_key_unusable'::varchar)::text, "
    "('retry_refusal_unrecorded'::varchar)::text",
    "",
).replace(", ('remind'::varchar)::text", "")
OLDER = [definition_before(NUMBER, name) for name in FUNCTIONS]
# The file's own bodies: "~" sorts after the "_" in its name.
OWN = [definition_before(f"{NUMBER}~", name) for name in FUNCTIONS]


def execute(*statements):
    """Run each statement, in one transaction."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for statement in statements:
            cursor.execute(statement)


@pytest.fixture
def before_upgrade():
    """The replaced objects as the release before has them; the step upgrades."""
    execute(OLDER_CONSTRAINTS, *OLDER)
    try:
        yield lambda: execute(FROZEN)
    finally:
        # What a fresh install has: later files (0288, 0295) admit more kinds,
        # and any later file may replace a function.
        later = (SCHEMA_FILES / "migrations/0288_families_lost.sql").read_text("utf-8")
        start = later.index("ALTER TABLE public.")
        execute(
            CONSTRAINTS,
            later[start : later.index("-- The state trigger, copied")],
            newest_kinds(),
            *(definition_before("9999", name) for name in FUNCTIONS),
        )


def test_incidents_open_at_the_upgrade_end_without_a_flood(
    before_upgrade, collect, monkeypatch
):
    """Old ones of every kind: the quiet kinds end at the first collection, and
    say nothing. Neither does one that a refused backup opened as system_failure.
    The failed cleanup of a go-live that is long over says once that it is."""
    with monkeypatch.context() as patch:
        before_this(patch)
        for event in (
            Event.TASK_FAILED,
            Event.TASK_FAILED,
            Event.FACT_DRIFT,
            Event.BACKUP_KEY_UNUSABLE,
            Event.PRODUCTION_CLEANUP_FAILED,
            Event.PRODUCTION_CLEANUP_FAILED,
        ):
            raw(event)
        collect()
    opened = [FAILED, "storage_integrity", "system_failure", CLEANUP]
    assert sorted(notices()) == sorted((kind, "opened") for kind in opened)
    pass_time(days=9)

    before_upgrade()
    collect()
    assert schedule() == ()
    assert not any(is_open(kind) for kind in opened)
    assert len(notices()) == 5 and told(CLEANUP) == ["opened", "resolved"]
    # From here on, the refused backup has a kind of its own.
    critical(Event.BACKUP_KEY_UNUSABLE)
    collect()
    assert told(KEY) == ["opened"] and told("system_failure") == ["opened"]


def test_the_release_before_still_alerts_on_this_schema(collect, monkeypatch):
    """After a rollback, or while an upgrade replaces the services. What this
    release left open does not disturb it, and ends once this one is back. Not
    shown here: that release cannot send a notice of a new kind that still waits
    (its list lacks the kind), so that one notice fails, and no other."""
    critical(Event.BACKUP_KEY_UNUSABLE)
    collect()
    with monkeypatch.context() as patch:
        before_this(patch)
        for event in (Event.TASK_FAILED, *NEW):
            critical(event)
        collect()
        pass_time(minutes=16)
        critical()
        collect()
        assert told(FAILED) == ["opened", "repeated"]
        # The second of the two came in the pause: told as before, not at all.
        assert told("system_failure") == ["opened"]
    collect()
    assert told("system_failure") == ["opened", "repeated"]
    recorded()
    pass_time(hours=7)
    collect()
    assert told(KEY)[-1] == "resolved"
    assert not OperationalIncident.objects.filter(resolved_at__isnull=True).exists()


def installed(cursor):
    """The replaced objects, whole, with their owners and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname = ANY(%s) UNION ALL "
        "SELECT conname || pg_get_constraintdef(oid), convalidated::text, NULL "
        "FROM pg_constraint WHERE conname IN "
        "('ops_incident_kind', 'ops_incident_action') ORDER BY 1",
        [list(FUNCTIONS)],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the objects before it, the whole file installs what an empty
    database's migrations did."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for statement in (CONSTRAINTS, *OWN):
            cursor.execute(statement)
        fresh = installed(cursor)
        assert len(fresh) == 6
        for statement in (OLDER_CONSTRAINTS, *OLDER):
            cursor.execute(statement)
        assert not {row[0] for row in installed(cursor)} & {row[0] for row in fresh}
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


OTHER = f"other_{uuid4().hex[:8]}"
KINDS_OLDER = CONSTRAINTS.replace("('backup_key_unusable'::varchar)::text, ", "")
ACTIONS_OLDER = CONSTRAINTS.replace(", ('remind'::varchar)::text", "")
WRITTEN, CHANGED = "not installed as written", "changed a replaced"
REFUSED = {
    "kinds": (KINDS_OLDER, "admit exactly the 36 kinds"),
    "actions": (ACTIONS_OLDER, "admit exactly the 3 actions"),
    **dict(zip(FUNCTIONS, ((body, WRITTEN) for body in OLDER), strict=True)),
    "notice-invoker": (f"ALTER FUNCTION {NOTICE}() SECURITY INVOKER", WRITTEN),
    "binding-invoker": (f"ALTER FUNCTION {BINDING}() SECURITY INVOKER", WRITTEN),
    "state-definer": (f"ALTER FUNCTION {STATE}() SECURITY DEFINER", WRITTEN),
    "path": (f"ALTER FUNCTION {NOTICE}() SET search_path TO public", WRITTEN),
    "gone": (f"ALTER FUNCTION {CONTENT}(uuid,text,uuid) RENAME TO other", WRITTEN),
    "off": (
        "ALTER TABLE stewardship_ops_incident "
        "DISABLE TRIGGER stewardship_ops_incident_notice",
        "does not guard",
    ),
    "grant": (f"GRANT EXECUTE ON FUNCTION {STATE}() TO {OTHER}", CHANGED),
    "owner": (f"ALTER FUNCTION {BINDING}() OWNER TO {OTHER}", CHANGED),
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
