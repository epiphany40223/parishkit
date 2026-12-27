"""Frozen 0226: repeated operational alert notices back off (#2986).

An open CRITICAL episode repeats after a gap equal to its age at its last
notice, at least its bound suppression window and at most a day, and an
overdue parish data episode (``source_stale``) skips a due repeat while an
open ParishSoft refresh failure (``source_refresh_failed``) has sent a
notice within that gap. These check that the installed state trigger and the pure policy
(``observe_incident``) agree on a table of episode timings, the
``source_stale`` hold, an episode already open under the older body (as on
a deployment when the migration commits), and the file's DO block against
the older and altered definitions. Each test that changes the schema rolls
it back.
"""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.jobs.operational_content import (
    AlertPhase,
    IncidentKind,
    IncidentLevel,
)
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalNotice,
)
from parishkit.stewardship.jobs.operational_policy import (
    IncidentPolicy,
    IncidentState,
    observe_incident,
)
from parishkit.stewardship.jobs.operational_storage import (
    record_observation,
    record_recovery,
)
from parishkit.stewardship.jobs.ownership import database_now

pytestmark = pytest.mark.django_db(transaction=True)
MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0226_alert_repeat_backoff.sql").read_text(encoding="utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
# The set_config the DO block compares owners and grants with.
ACL = FROZEN[FROZEN.index("SELECT set_config(") : FROZEN.index("-- The state trigger")]
POLICY = IncidentPolicy()
OTHER = IncidentKind.LIMITER_UNAVAILABLE
STALE = IncidentKind.SOURCE_STALE
FAILED = IncidentKind.SOURCE_REFRESH_FAILED


def statement(text, function):
    """One ``CREATE OR REPLACE FUNCTION`` statement of a frozen file, whole."""
    start = text.index(f"CREATE OR REPLACE FUNCTION public.{function}(")
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    return text[start : text.index(quote[1] + ";", quote.end()) + len(quote[1]) + 1]


# 0226's own state body. 0288 (#4052) replaced it again, so each run of 0226's
# DO block first puts it back (and rolls it back after).
NEW_STATE = statement(FROZEN, "stewardship_ops_incident_state_v1")
# The state body 0226 replaces: 0214's (#2637), the fixed-interval repeat.
OLD_STATE = statement(
    (MIGRATIONS / "0214_backup_key_change_once.sql").read_text(encoding="utf-8"),
    "stewardship_ops_incident_state_v1",
)
# 0226's body without the source_stale hold, which its DO block must refuse.
UNHELD_STATE = re.sub(
    r"\n\s+AND NOT \(OLD\.kind='source_stale'.*?instant-repeat_gap\)\)\) THEN",
    ") THEN",
    NEW_STATE,
    count=1,
    flags=re.S,
)
# 0226's body holding for as long as a notified failure is open, however
# long ago it notified (a first draft), which its DO block must refuse too.
UNBOUNDED_STATE = NEW_STATE.replace(
    "f.last_notice_at > instant-repeat_gap", "f.last_notice_at IS NOT NULL"
)


def seeded(kind, *, first_ago, notice_ago):
    """An open CRITICAL episode first seen and last notified that long ago.

    The state trigger would set the notice time itself, so the row is
    written with triggers off (replica role), then they are back on.
    """
    with transaction.atomic(), connection.cursor() as cursor:
        now = database_now()
        cursor.execute("SET LOCAL session_replication_role = replica")
        OperationalIncident.objects.create(
            kind=kind.value,
            signal_level="CRITICAL",
            level="CRITICAL",
            suppression_seconds=900,
            escalation_seconds=900,
            first_seen=now - first_ago,
            last_seen=now - notice_ago,
            last_notice_at=now - notice_ago,
            occurrences=2,
            version=1,
        )
        cursor.execute("SET LOCAL session_replication_role = origin")
    return OperationalIncident.objects.get(kind=kind.value, resolved_at__isnull=True)


def opened(kind, level, *, ago):
    """An episode opened through the triggers ``ago`` earlier."""
    with transaction.atomic():
        earlier = database_now() - ago
        OperationalIncident.objects.create(
            kind=kind.value,
            signal_level=level.value,
            suppression_seconds=900,
            escalation_seconds=900,
            first_seen=earlier,
            last_seen=earlier,
        )
    return OperationalIncident.objects.get(kind=kind.value, resolved_at__isnull=True)


def state(row):
    """The pure policy's view of a stored episode."""
    return IncidentState(
        IncidentLevel(row.level),
        row.first_seen,
        row.last_seen,
        row.occurrences,
        row.last_notice_at,
        row.resolved_at,
    )


def phases(kind):
    """Every notice phase recorded for ``kind``, in order."""
    return list(
        OperationalNotice.objects.filter(incident__kind=kind.value)
        .order_by("incident__first_seen", "incident_version")
        .values_list("phase", flat=True)
    )


def agrees(row, observed, *, holding=None):
    """The pure policy, given the stored episode, the trigger's instant and
    any open refresh failure ``holding`` it, decides the state the trigger
    stored; returns its notification."""
    decision = observe_incident(
        state(row),
        IncidentLevel.CRITICAL,
        observed.last_seen,
        POLICY,
        holding_notice_at=None if holding is None else holding.last_notice_at,
    )
    assert state(observed) == decision.state
    return decision.notification


M = timedelta(minutes=1)
H = timedelta(hours=1)
D = timedelta(days=1)


@pytest.mark.parametrize(
    "first_ago, notice_ago, expected",
    [
        # (first seen, last notice, before the observation; due notice)
        (20 * M, 20 * M, AlertPhase.REPEATED),  # opened 20 m ago: 15 m gap
        (14 * M, 14 * M, None),
        (50 * M, 26 * M, AlertPhase.REPEATED),  # notified at 24 m: 24 m gap
        (45 * M, 20 * M, None),  # notified at 25 m: the old rule repeated
        (12 * H, 4 * H, None),  # notified at 8 h: 8 h gap
        (17 * H, 9 * H, AlertPhase.REPEATED),
        (4 * D, D + M, AlertPhase.REPEATED),  # notified at 3 days: 1 day cap
        (4 * D, D - M, None),
    ],
    ids=[
        "0-due",
        "0-early",
        "24m-due",
        "25m-early",
        "8h-early",
        "8h-due",
        "cap-due",
        "cap-early",
    ],
)
def test_the_trigger_and_the_policy_agree_on_each_timing(
    first_ago, notice_ago, expected
):
    """For each timing the installed trigger stores what ``observe_incident``
    decides, and records a repeat exactly when it is due."""
    row = seeded(OTHER, first_ago=first_ago, notice_ago=notice_ago)
    observed = record_observation(OTHER, IncidentLevel.CRITICAL, policy=POLICY)
    assert observed.pk == row.pk and observed.occurrences == 3
    assert agrees(row, observed) is expected
    assert phases(OTHER) == (["repeated"] if expected else [])


def test_stale_data_does_not_repeat_while_the_refresh_failure_notifies():
    """It opens with a notice and counts each observation, but sends no due
    repeat while the open failure notified within its gap, and still
    resolves with a notice."""
    failed = seeded(FAILED, first_ago=2 * H, notice_ago=5 * M)
    record_observation(STALE, IncidentLevel.CRITICAL, policy=POLICY)
    assert phases(STALE) == ["opened"]
    stale = OperationalIncident.objects.get(kind=STALE.value)
    with transaction.atomic(), connection.cursor() as cursor:
        # Move the stale episode an hour back, as if opened an hour ago.
        cursor.execute("SET LOCAL session_replication_role = replica")
        OperationalIncident.objects.filter(pk=stale.pk).update(
            first_seen=stale.first_seen - H,
            last_seen=stale.last_seen - H,
            last_notice_at=stale.last_notice_at - H,
        )
        cursor.execute("SET LOCAL session_replication_role = origin")
    stale.refresh_from_db()
    observed = record_observation(STALE, IncidentLevel.CRITICAL, policy=POLICY)
    assert observed.occurrences == 2
    assert agrees(stale, observed, holding=failed) is None
    assert (
        observe_incident(
            state(stale), IncidentLevel.CRITICAL, observed.last_seen, POLICY
        ).notification
        is AlertPhase.REPEATED
    )  # due, but held
    record_recovery(STALE)
    assert phases(STALE) == ["opened", "resolved"]
    assert phases(FAILED) == []


@pytest.mark.parametrize(
    "stale_notice_ago, failed_notice_ago, expected",
    [
        # Stale data first seen 4 h ago; (its last notice, the failure's
        # last notice, before the observation; stale data's notice).
        # The failure notified once, when it opened 5 h ago, and never
        # again: stale data keeps its own backed-off repeats.
        (2 * H + M, 5 * H, AlertPhase.REPEATED),  # notified at 2 h - 1 m
        (2 * H - 5 * M, 5 * H, None),  # notified at 2 h + 5 m: not yet due
        # The failure notified again an hour ago, within the gap: held.
        (2 * H + M, H, None),
    ],
    ids=["failure-quiet-due", "failure-quiet-early", "failure-notified-held"],
)
def test_stale_data_repeats_unless_the_refresh_failure_notified_within_the_gap(
    stale_notice_ago, failed_notice_ago, expected
):
    """A refresh failure that has stopped notifying (it re-notifies only on
    another final failure, and cannot recover while data is overdue) does
    not silence overdue data: each gap carries a reminder from one of them."""
    failed = seeded(FAILED, first_ago=5 * H, notice_ago=failed_notice_ago)
    stale = seeded(STALE, first_ago=4 * H, notice_ago=stale_notice_ago)
    observed = record_observation(STALE, IncidentLevel.CRITICAL, policy=POLICY)
    assert agrees(stale, observed, holding=failed) is expected
    assert phases(STALE) == (["repeated"] if expected else [])


def test_stale_data_repeats_again_once_the_refresh_failure_resolves():
    """The hold lasts only while the failure is open; a due repeat then goes
    out at the next observation."""
    seeded(FAILED, first_ago=2 * H, notice_ago=5 * M)
    stale = seeded(STALE, first_ago=H, notice_ago=H)
    record_observation(STALE, IncidentLevel.CRITICAL, policy=POLICY)
    assert phases(STALE) == []
    record_recovery(FAILED)
    assert phases(FAILED) == ["resolved"]
    held = OperationalIncident.objects.get(pk=stale.pk)
    observed = record_observation(STALE, IncidentLevel.CRITICAL, policy=POLICY)
    assert agrees(held, observed) is AlertPhase.REPEATED
    assert phases(STALE) == ["repeated"]


def test_an_unnotified_refresh_failure_does_not_hold_stale_data():
    """A refresh failure still a WARNING has sent nothing, so overdue data
    keeps its own reminders."""
    opened(FAILED, IncidentLevel.WARNING, ago=M)
    stale = seeded(STALE, first_ago=H, notice_ago=H)
    observed = record_observation(STALE, IncidentLevel.CRITICAL, policy=POLICY)
    assert agrees(stale, observed) is AlertPhase.REPEATED
    assert phases(STALE) == ["repeated"]


def test_a_refresh_failure_is_never_held():
    """Only overdue data waits on the failure; the failure keeps backing off."""
    opened(STALE, IncidentLevel.CRITICAL, ago=2 * H)
    failed = seeded(FAILED, first_ago=H, notice_ago=H)
    observed = record_observation(FAILED, IncidentLevel.CRITICAL, policy=POLICY)
    assert agrees(failed, observed) is AlertPhase.REPEATED
    assert phases(FAILED) == ["repeated"]


def test_an_episode_open_before_the_migration_follows_the_new_rule():
    """An episode notified under 0214's fixed interval backs off once the
    file runs, with no row written for it.

    Under the older body an episode notified 25 minutes after it opened
    repeats 20 minutes later; under 0226's it waits 25 minutes.
    """
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(OLD_STATE)
        seeded(OTHER, first_ago=45 * M, notice_ago=20 * M)
        record_observation(OTHER, IncidentLevel.CRITICAL, policy=POLICY)
        assert phases(OTHER) == ["repeated"]
        with connection.cursor() as cursor:
            cursor.execute(FROZEN)
        row = seeded(IncidentKind.TASK_FAILED, first_ago=45 * M, notice_ago=20 * M)
        observed = record_observation(
            IncidentKind.TASK_FAILED, IncidentLevel.CRITICAL, policy=POLICY
        )
        assert observed.suppression_seconds == 900
        assert agrees(row, observed) is None
        assert phases(IncidentKind.TASK_FAILED) == []
        transaction.set_rollback(True)


def test_the_check_passes_on_the_installed_schema():
    """The DO block, run again on 0226's own body, raises nothing."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(ACL)
        cursor.execute(NEW_STATE)
        cursor.execute(CHECK)
        transaction.set_rollback(True)


def test_the_older_and_unheld_bodies_differ_from_the_new_one():
    """The rebuilt bodies the check must refuse are what they claim."""
    assert "LEAST(" not in OLD_STATE and "source_stale" not in OLD_STATE
    assert UNHELD_STATE != NEW_STATE
    assert "OLD.kind='source_stale'" in NEW_STATE
    assert "OLD.kind='source_stale'" not in UNHELD_STATE
    assert "LEAST(make_interval(secs=>86400)" in UNHELD_STATE
    assert UNBOUNDED_STATE != NEW_STATE
    assert "f.last_notice_at IS NOT NULL" in UNBOUNDED_STATE


@pytest.mark.parametrize(
    "older",
    [
        OLD_STATE,
        UNHELD_STATE,
        UNBOUNDED_STATE,
        "ALTER FUNCTION public.stewardship_ops_incident_state_v1() SECURITY DEFINER",
        "ALTER FUNCTION public.stewardship_ops_incident_state_v1() RESET search_path",
        "ALTER TABLE public.stewardship_ops_incident "
        "DISABLE TRIGGER stewardship_ops_incident_state_guard",
    ],
    ids=["0214", "unheld", "unbounded", "definer", "settings", "off"],
)
def test_the_check_refuses_each_older_or_altered_definition(older):
    """0214's body, 0226's without the hold or holding without bound, and
    altered forms of 0226's cannot pass 0226's DO block."""
    with (
        pytest.raises(DatabaseError, match="state trigger is not installed"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(ACL)
        cursor.execute(NEW_STATE)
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
        cursor.execute(NEW_STATE)
        cursor.execute(
            "GRANT EXECUTE ON FUNCTION "
            "public.stewardship_ops_incident_state_v1() TO PUBLIC"
        )
        cursor.execute(CHECK)


def test_the_file_runs_again_over_the_older_definition():
    """The whole file, run over 0214's body, installs 0226's, still an
    invoker."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(OLD_STATE)
        cursor.execute(FROZEN)
        cursor.execute(
            "SELECT p.prosecdef, strpos(p.prosrc, 'LEAST(make_interval') > 0 "
            "FROM pg_proc p "
            "WHERE p.oid='public.stewardship_ops_incident_state_v1()'::regprocedure"
        )
        assert cursor.fetchone() == (False, True)
        transaction.set_rollback(True)
