"""Families lost in accepted refreshes, on the real database (#4052, frozen 0288).

Real promoted manifests, a real campaign draft, the collector's own check with the
worker's restricted login, the real triggers and the real fan-out. Refreshes are
promoted at past instants, and the incident is moved back with its triggers briefly
disabled, never by sleeping. The last tests upgrade a site and check the migration's
DO block. That SQL renders the words as Python does is the fan-out test's.
"""

import json
from datetime import timedelta
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.accounts import refresh_views
from parishkit.stewardship.audit.models import OperationalLog
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.jobs import (
    operational_collection,
    operational_slack_tasks,
)
from parishkit.stewardship.jobs.operational_content import (
    TITLES,
    IncidentKind,
    IncidentLevel,
)
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalNotice,
    OperationalRecipient,
)
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_storage import record_observation
from parishkit.stewardship.readiness_delivery import DeliveryOutcome
from parishkit.stewardship.source import families_lost, health
from parishkit.stewardship.source.drop_acceptance import ACCEPTANCE_KEY
from parishkit.stewardship.source.families_lost import (
    COUNT,
    FamiliesLost,
    observe_families_lost,
    shown_loss,
)
from parishkit.stewardship.source.leases import _now
from parishkit.stewardship.source.loading import DERIVED_COUNTS
from parishkit.stewardship.source.models import SourceSnapshot

from .campaign_builders import add_draft
from .earlier_guards import definition_before, newest_kinds
from .source_builders import configured
from .task_logins import task_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_operational_collection_postgresql import consume, schedule
from .test_operational_fanout_postgresql import consume as fanout
from .test_operational_fanout_postgresql import schedule as schedule_fanout
from .test_operational_routing_postgresql import routing  # noqa: F401
from .test_operational_slack_postgresql import consume as consume_slack
from .test_operational_slack_postgresql import schedule as schedule_slack
from .test_operational_slack_postgresql import slack_setup  # noqa: F401
from .test_source_compaction_postgresql import promote_history
from .test_update_alerts_postgresql import notices

pytestmark = pytest.mark.django_db(transaction=True)

KIND = "families_lost"


@pytest.fixture
def refresh(monkeypatch):
    """Promote a full refresh ``days`` ago that left ``families`` in the campaign.

    Its manifest is immutable to the application, so the schema owner writes the
    parts this check reads, with triggers off: the count, and what ``load`` adds.
    """

    def promote(families, days=0.0, *, state="promoted", **load):
        with transaction.atomic():
            instant = _now() - timedelta(days=days)
        (snapshot,) = promote_history(monkeypatch, [(instant, str(uuid4()))])
        counts = dict.fromkeys(DERIVED_COUNTS, 5000) | {COUNT: families}
        cursor = {"load": {"derived_counts": counts, **load}}
        with transaction.atomic(), connection.cursor() as db:
            db.execute("SET LOCAL session_replication_role = replica")
            db.execute(
                "UPDATE stewardship_source_snapshot SET cursor=%s::jsonb WHERE id=%s",
                [json.dumps(cursor), snapshot.pk],
            )
            if state != "promoted":
                db.execute(
                    "UPDATE stewardship_source_snapshot SET state=%s, "
                    "generation=NULL, promoted_at=NULL WHERE id=%s",
                    [state, snapshot.pk],
                )
        return snapshot

    return promote


@pytest.fixture
def site(tmp_path):
    """A parish with a campaign draft."""
    _, store, version, actor = configured(tmp_path)
    add_draft(store, version, actor)


def look():
    """The collector's check, as the worker does it; every notice until now."""
    with task_login(ServiceRole.WORKER, exact=True), work_transaction():
        observe_families_lost()
    return notices()


def pass_time(**span):
    """Move the open incident back, as if it opened that long ago."""
    table = "stewardship_ops_incident"
    moves = ",".join(
        f"{column}={column}-%(span)s"
        for column in ("first_seen", "last_seen", "last_notice_at")
    )
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
        cursor.execute(
            f"UPDATE {table} SET {moves} WHERE resolved_at IS NULL",
            {"span": timedelta(**span)},
        )
        cursor.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")


def is_open():
    """Whether the incident is open."""
    return OperationalIncident.objects.filter(
        kind=KIND, resolved_at__isnull=True
    ).exists()


OPENED = (KIND, "opened")


def test_a_loss_is_one_warning_told_once_and_its_end_says_nothing(site, refresh):
    """It never repeats or escalates, whoever observes it, and System logs says
    that it ended, not that it recovered."""
    refresh(1500, 4)
    refresh(1300, 3.5)
    assert look() == [OPENED]
    incident = OperationalIncident.objects.get()
    assert (incident.level, incident.occurrences) == ("WARNING", 1)
    assert OperationalNotice.objects.get().level == "WARNING"
    pass_time(days=3)
    assert look() == [OPENED]
    # Even an observation, which only a mistake would make, sends nothing.
    with work_transaction():
        for level in IncidentLevel:
            record_observation(
                IncidentKind.FAMILIES_LOST, level, policy=IncidentPolicy()
            )
    incident.refresh_from_db()
    assert (incident.level, incident.occurrences) == ("WARNING", 3)
    refresh(1490)
    assert look() == [OPENED] and not is_open()
    entry = OperationalLog.objects.get(event="incident_recovered")
    assert entry.context["incident_kind"] == KIND


def test_what_loses_nothing(site, refresh):
    """No refresh, a first one, a small loss, and more Families."""
    assert look() == []
    refresh(1500, 3)
    assert look() == []
    refresh(1430, 2)
    refresh(1600, 1)
    assert look() == [] and not is_open()


def test_small_losses_add_up_and_a_further_loss_is_told_again(site, refresh):
    """Four percent a night: one alert on the second night, none on the third,
    and the next when that much again is gone."""
    refresh(1500, 4)
    refresh(1440, 3)
    assert look() == []
    refresh(1383, 2)
    assert look() == [OPENED]
    pass_time(days=1.5)
    refresh(1328, 1)
    assert look() == [OPENED]
    refresh(1275)
    assert look() == [OPENED, OPENED]
    assert OperationalIncident.objects.filter(resolved_at__isnull=True).count() == 1
    assert look() == [OPENED, OPENED]
    with transaction.atomic():
        lost = shown_loss(_now())
    # The pages show the whole loss, not only the newest part.
    assert (lost.before, lost.after) == (1500, 1275)


def test_a_count_about_the_limit_is_one_alert(site, refresh):
    """It ends only when at most half of the limit is still missing. Families
    that came back and went again are no further loss."""
    for index, families in enumerate((1500, 1424, 1426, 1424, 1425, 1423, 1462, 1424)):
        refresh(families, 0.8 - index / 10)
        look()
        if index == 1:
            pass_time(hours=16.7)
        assert is_open() is (index > 0)
    assert notices() == [OPENED]
    refresh(1463)
    assert look() == [OPENED] and not is_open()


def test_the_same_refresh_again_and_a_refused_one_change_nothing(site, refresh):
    """A repeated refresh finds the same; one that was refused left no Family out."""
    refresh(1500, 2)
    refresh(100, 1.5, state="rejected")
    assert look() == []
    refresh(1300, 1)
    assert look() == [OPENED]
    pass_time(hours=20)
    refresh(1300, 0.5)
    refresh(1300)
    refresh(100, state="rejected")
    assert look() == [OPENED] and is_open()


@pytest.mark.parametrize(
    "load",
    [
        {ACCEPTANCE_KEY: {"failed": [COUNT]}},
        {ACCEPTANCE_KEY: {"failed": ["family", "member"]}},
        {"maximum_drop_percent": 60},
    ],
    ids=["accepted-count", "accepted-families", "raised-limit"],
)
def test_a_loss_that_a_person_accepted_is_not_told(site, refresh, load):
    """They looked at the counts already; a further loss is news."""
    refresh(1500, 2)
    refresh(900, 1, **load)
    assert look() == []
    refresh(800)
    assert look() == [OPENED]


def test_an_acceptance_of_other_counts_covers_no_families(site, refresh):
    """As in the 25 percent check."""
    refresh(1500, 1)
    refresh(1300, **{ACCEPTANCE_KEY: {"failed": ["fund"]}})
    assert look() == [OPENED]


def test_another_choice_of_families_is_never_compared(site, refresh):
    """The campaign was told to select other Families, so their number may differ.
    A loss from before the change ends with it."""
    refresh(1500, 3)
    refresh(1300, 2)
    assert look() == [OPENED]
    rule = {"campaign_families": {"digest": "a" * 64}}
    refresh(700, 1, **rule)
    assert look() == [OPENED] and not is_open()
    refresh(600, **rule)
    assert look() == [OPENED, OPENED]


def test_a_loss_ends_a_week_later(site, refresh):
    """Nobody has to say that it is right."""
    refresh(1500, 9)
    refresh(1300, 6.9)
    refresh(1300, 1)
    assert look() == [OPENED]
    with connection.cursor() as cursor:
        cursor.execute(
            "ALTER TABLE stewardship_source_snapshot DISABLE TRIGGER USER;"
            "UPDATE stewardship_source_snapshot SET "
            "promoted_at=promoted_at-interval '3 hours';"
            "ALTER TABLE stewardship_source_snapshot ENABLE TRIGGER USER"
        )
    assert look() == [OPENED] and not is_open()


def test_without_a_campaign_nothing_is_told(tmp_path, refresh):
    """There is nobody to mail or to sign in."""
    configured(tmp_path)
    refresh(1500, 1)
    refresh(1300)
    assert look() == []


def test_a_closed_campaign_ends_it_and_tells_nothing(site, refresh, monkeypatch):
    """No Family is mailed or signs in then, and the office tidies ParishSoft."""
    admitted = health.admitted_source_scope

    def closed():
        """The real scope, with its campaign closed."""
        scope = admitted()
        scope.campaign.state = "closed"
        return scope

    refresh(1500, 1)
    refresh(1300)
    assert look() == [OPENED]
    monkeypatch.setattr(health, "admitted_source_scope", closed)
    assert look() == [OPENED] and not is_open()
    assert look() == [OPENED]


def test_the_minutes_query_reads_the_days_in_view_by_index(site, refresh):
    """Beside years of refreshes, whose rows stay for good."""
    refresh(1500, 1)
    newest = refresh(1300)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(
            "INSERT INTO stewardship_source_snapshot SELECT (jsonb_populate_record("
            "s, jsonb_build_object('id', gen_random_uuid(), "
            "'generation', 1000000 + n, "
            "'promoted_at', s.promoted_at - (n + 48) * interval '1 hour'))).* "
            "FROM stewardship_source_snapshot s, generate_series(1, 20000) n "
            "WHERE s.id=%s",
            [newest.pk],
        )
        cursor.execute("ANALYZE stewardship_source_snapshot")
        now = _now()
        plan = families_lost._manifests(now).explain()
        rows = len(families_lost._manifests(now))
        transaction.set_rollback(True)
    # The week's, 48 hours without, and the one before it.
    assert 118 <= rows <= 124
    assert "Seq Scan" not in plan, plan
    assert plan.count("stewardship_source_snapshot_promoted_at") == 2, plan


def test_a_fault_in_the_check_leaves_the_refresh_and_every_other_alert(
    site, refresh, monkeypatch
):
    """It is an ERROR entry of the collector, never a failed refresh."""

    def fault(*args):
        raise RuntimeError("synthetic")

    refresh(1500, 1)
    newest = refresh(1300)
    monkeypatch.setattr(families_lost, "families_lost", fault)
    monkeypatch.setattr(operational_collection, "observe_source_health", lambda: None)
    (identifier,) = schedule()
    assert consume(identifier)
    assert SourceSnapshot.objects.get(pk=newest.pk).state == "promoted"
    entry = OperationalLog.objects.get(level="ERROR")
    assert entry.context["failure"] == "due_work_health_check"
    assert not OperationalLog.objects.filter(level="CRITICAL").exists()
    assert notices() == []


def test_the_collector_asks_every_minute(site, refresh, monkeypatch):
    """The check is one of its own."""
    monkeypatch.setattr(operational_collection, "observe_source_health", lambda: None)
    refresh(1500, 1)
    refresh(1300)
    (identifier,) = schedule()
    assert consume(identifier)
    assert notices() == [OPENED]


def test_the_pages_read_it_with_webs_login(site, refresh, monkeypatch):
    """Refresh from ParishSoft and System health show it while the incident is
    open, and not in the minute before the collector looked."""
    monkeypatch.setattr(refresh_views, "editable_configuration", lambda service: None)
    monkeypatch.setattr(refresh_views, "refresh_schedule", lambda configuration: None)
    refresh(1500, 1)
    newest = refresh(1300)
    expected = FamiliesLost(1500, 1300, newest.promoted_at)
    from parishkit.stewardship.system_health import _families_lost

    def shown():
        """What each page gets."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            transaction.atomic(),
        ):
            now = _now()
            opened = {KIND: now} if is_open() else {}
            page = refresh_views.read_refresh_page(None)[1]["families_lost"]
            return page, _families_lost(opened, now)

    assert shown() == (None, None)
    look()
    assert shown() == (expected, expected)


def test_each_administrator_gets_it_by_email_as_a_warning(routing):  # noqa: F811
    """The SQL that admits an alert's words takes the level too. It names no
    Family and no number of its own."""
    with work_transaction():
        record_observation(
            IncidentKind.FAMILIES_LOST, IncidentLevel.WARNING, policy=IncidentPolicy()
        )
    for identifier in schedule_fanout():
        assert fanout(identifier, routing[0])
    mails = OperationalRecipient.objects.filter(cohort__notice__incident__kind=KIND)
    assert {mail.address for mail in mails} == {
        "admin@example.org",
        "second@example.org",
    }
    for mail in mails:
        subject = mail.outbox.render.subject
        assert subject.endswith(f"WARNING: {TITLES[IncidentKind.FAMILIES_LOST]}")


def test_slack_gets_it_as_a_warning(slack_setup, monkeypatch):  # noqa: F811
    """The level changes nothing on the way."""
    texts = []

    def submit(value, notification, **options):
        texts.append(notification.message()["text"])
        return DeliveryOutcome.ACCEPTED

    monkeypatch.setattr(operational_slack_tasks, "submit_operational_slack", submit)
    with work_transaction():
        record_observation(
            IncidentKind.FAMILIES_LOST, IncidentLevel.WARNING, policy=IncidentPolicy()
        )
    for identifier in schedule_slack():
        assert consume_slack(identifier, slack_setup)
    title = f"WARNING: {TITLES[IncidentKind.FAMILIES_LOST]}"
    assert [title in text for text in texts].count(True) == 1


# The migration, with its number taken from its file's name.
(FILE,) = (SCHEMA_FILES / "migrations").glob("*_families_lost.sql")
NUMBER = FILE.name[:4]
FROZEN = FILE.read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index(f"SELECT set_config('stewardship.migration_{NUMBER}_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
DROP = "ALTER TABLE public."
KINDS, SHAPE, LEVEL = (
    DROP + part
    for part in FROZEN[
        FROZEN.index(DROP) : FROZEN.index("-- The state trigger, copied")
    ].split(DROP)[1:]
)
STATE, NOTICE, CONTENT = FUNCTIONS = (
    "stewardship_ops_incident_state_v1",
    "stewardship_ops_incident_notice_v1",
    "stewardship_ops_content_v2",
)
OLDER = {
    "kinds": KINDS.replace(", ('families_lost'::varchar)::text", ""),
    "shape": SHAPE.replace(" AND NOT (\"kind\" = 'families_lost')", "").replace(
        ' OR ("kind" = \'families_lost\' AND "last_notice_at" >= ("first_seen") '
        'AND "level" = \'WARNING\' AND "last_notice_at" IS NOT NULL)',
        "",
    ),
    "level": LEVEL.replace("('WARNING'::varchar)::text, ", ""),
    **{name: definition_before(NUMBER, name) for name in FUNCTIONS},
}
# What a fresh install ends with, also once a later file replaces an object.
NEWEST = [
    newest_kinds(),
    SHAPE,
    LEVEL,
    *(definition_before("9999", name) for name in FUNCTIONS),
]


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
        execute(*NEWEST)


def test_an_older_site_with_open_incidents_upgrades(before_upgrade, site, refresh):
    """They stay as they are, a silent WARNING too; a loss from before the
    upgrade is told at the first check after it."""
    refresh(1500, 1)
    refresh(1300)
    with work_transaction():
        for kind, level in (
            (IncidentKind.TASK_FAILED, IncidentLevel.CRITICAL),
            (IncidentKind.DISK_LOW, IncidentLevel.WARNING),
        ):
            record_observation(kind, level, policy=IncidentPolicy())
    with pytest.raises(DatabaseError, match="ops_incident_kind"):
        look()
    before = list(OperationalIncident.objects.order_by("kind").values())

    before_upgrade()
    assert list(OperationalIncident.objects.order_by("kind").values()) == before
    assert look() == [("task_failed", "opened"), OPENED]


def installed(cursor):
    """The replaced objects, whole, with their owners and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname = ANY(%s) UNION ALL "
        "SELECT conname || pg_get_constraintdef(oid), convalidated::text, NULL "
        "FROM pg_constraint WHERE conname IN "
        "('ops_incident_kind', 'ops_incident_shape', 'ops_notice_shape') ORDER BY 1",
        [list(FUNCTIONS)],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """On the objects before it, the whole file installs what an empty
    database's migrations did."""
    own = [definition_before(f"{NUMBER}~", name) for name in FUNCTIONS]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for statement in (KINDS, SHAPE, LEVEL, *own):
            cursor.execute(statement)
        fresh = installed(cursor)
        assert len(fresh) == 6
        for statement in OLDER.values():
            cursor.execute(statement)
        assert not {row[0] for row in installed(cursor)} & {row[0] for row in fresh}
        cursor.execute(FROZEN)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


OTHER = f"other_{uuid4().hex[:8]}"
WRITTEN, CHANGED = "not installed as written", "changed a replaced"
REFUSED = {
    "kinds": (OLDER["kinds"], "admit exactly the 37 kinds"),
    "shape": (OLDER["shape"], "admit a told warning"),
    "level": (OLDER["level"], "admit both levels"),
    **{name: (OLDER[name], WRITTEN) for name in FUNCTIONS},
    "notice-invoker": (f"ALTER FUNCTION {NOTICE}() SECURITY INVOKER", WRITTEN),
    "state-definer": (f"ALTER FUNCTION {STATE}() SECURITY DEFINER", WRITTEN),
    "path": (f"ALTER FUNCTION {NOTICE}() SET search_path TO public", WRITTEN),
    "gone": (f"ALTER FUNCTION {CONTENT}(uuid,text,uuid) RENAME TO other", WRITTEN),
    "off": (
        "ALTER TABLE stewardship_ops_incident "
        "DISABLE TRIGGER stewardship_ops_incident_notice",
        "does not guard",
    ),
    "grant": (f"GRANT EXECUTE ON FUNCTION {STATE}() TO {OTHER}", CHANGED),
    "owner": (f"ALTER FUNCTION {NOTICE}() OWNER TO {OTHER}", CHANGED),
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
