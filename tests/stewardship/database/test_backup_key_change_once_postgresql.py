"""Frozen 0214: a backup key change is announced once (#2637).

The ``backup_key_changed`` episode stays open for the two-day key-change
window and is observed every collector run, so it must not repeat its
notice, nor send one when the window ends; every other kind still repeats
after its suppression and announces its recovery. These check the installed
triggers, an episode already open under the older bodies (as on a deployment
when the migration commits), and the file's DO block against the older and
altered definitions. Each test that changes the schema rolls it back.
0226 (#2986) replaced the state body again to back off repeats; an
episode's first repeat is still due after 15 minutes, as these show.
"""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.jobs.operational_content import IncidentKind, IncidentLevel
from parishkit.stewardship.jobs.operational_models import (
    OperationalIncident,
    OperationalNotice,
)
from parishkit.stewardship.jobs.operational_policy import IncidentPolicy
from parishkit.stewardship.jobs.operational_storage import (
    record_observation,
    record_recovery,
)
from parishkit.stewardship.jobs.ownership import database_now

pytestmark = pytest.mark.django_db(transaction=True)
MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0214_backup_key_change_once.sql").read_text(encoding="utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
# The set_config the DO block compares owners and grants with.
ACL = FROZEN[FROZEN.index("SELECT set_config(") : FROZEN.index("-- The state trigger")]
POLICY = IncidentPolicy()
KEY = IncidentKind.BACKUP_KEY_CHANGED
OTHER = IncidentKind.LIMITER_UNAVAILABLE


def statement(text, function):
    """One ``CREATE OR REPLACE FUNCTION`` statement of a frozen file, whole."""
    start = text.index(f"CREATE OR REPLACE FUNCTION public.{function}(")
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)
    return text[start : text.index(quote[1] + ";", quote.end()) + len(quote[1]) + 1]


# The state body 0214 replaces: as 0004 (the automation kinds) left it.
OLD_STATE = statement(
    (MIGRATIONS / "0004_automation_sessions.sql").read_text(encoding="utf-8"),
    "stewardship_ops_incident_state_v1",
)
# 0214's own state body. 0226 (#2986) replaced it again, so each run of
# 0214's DO block first puts it back (and rolls it back after).
STATE_0214 = statement(FROZEN, "stewardship_ops_incident_state_v1")
# The notice body 0214 replaces: the fresh-install body before #2637, which
# no earlier frozen file replaced, rebuilt from 0214's by undoing its one
# change. 0288 (#4052) replaced 0214's own body, so it is put back likewise.
NEW_NOTICE = statement(FROZEN, "stewardship_ops_incident_notice_v1")
OLD_NOTICE = re.sub(
    r"IF NEW\.resolved_at IS NOT NULL THEN\n.*?END IF;\n        ELSIF",
    "IF NEW.resolved_at IS NOT NULL AND OLD.last_notice_at IS NOT NULL THEN\n"
    "            notice_phase := 'resolved';\n        ELSIF",
    NEW_NOTICE,
    count=1,
    flags=re.S,
)


def opened(kind, level, *, ago):
    """An open episode first seen ``ago`` earlier, with 15-minute windows."""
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


def phases(kind):
    """Every notice phase recorded for ``kind``, in order."""
    return list(
        OperationalNotice.objects.filter(incident__kind=kind.value)
        .order_by("incident__first_seen", "incident_version")
        .values_list("phase", flat=True)
    )


def test_the_old_notice_body_is_the_one_before_the_change():
    """The rebuilt older notice body differs from 0214's only in that branch."""
    assert OLD_NOTICE != NEW_NOTICE
    assert "backup_key_changed" not in OLD_NOTICE
    assert "backup_key_changed" not in OLD_STATE


def test_a_key_change_opened_critical_is_announced_once():
    """Observed a day later it does not repeat, and its end sends nothing."""
    episode = opened(KEY, IncidentLevel.CRITICAL, ago=timedelta(hours=25))
    assert phases(KEY) == ["opened"]
    observed = record_observation(KEY, IncidentLevel.CRITICAL, policy=POLICY)
    assert observed.pk == episode.pk
    assert observed.occurrences == 2
    assert observed.last_notice_at == episode.first_seen
    resolved = record_recovery(KEY)
    assert resolved.resolved_at is not None
    assert resolved.last_notice_at == episode.first_seen
    assert phases(KEY) == ["opened"]


def test_a_key_change_applied_in_the_portal_is_announced_at_escalation():
    """A WARNING episode still escalates once, then sends nothing more."""
    opened(KEY, IncidentLevel.WARNING, ago=timedelta(minutes=16))
    escalated = record_observation(KEY, IncidentLevel.WARNING, policy=POLICY)
    assert escalated.level == "CRITICAL"
    record_recovery(KEY)
    assert phases(KEY) == ["escalated"]


def test_other_kinds_still_repeat_and_announce_recovery():
    """Every other kind keeps the policy's repeat and its resolved notice."""
    opened(OTHER, IncidentLevel.CRITICAL, ago=timedelta(minutes=16))
    record_observation(OTHER, IncidentLevel.CRITICAL, policy=POLICY)
    record_recovery(OTHER)
    assert phases(OTHER) == ["opened", "repeated", "resolved"]


def test_a_second_change_while_open_is_announced_once_more():
    """A key change after the open episode was first seen opens a new one.

    Each change is announced once: the open episode resolves, silently, and
    a new episode announces the new change; observed again with no newer
    change, it stays the same episode (#2637 review).
    """
    from .test_backup_postgresql import key_episode, recorded
    from .test_backup_postgresql import observe as observe_backups

    recorded(age=timedelta(days=3), recipient_fingerprint="b" * 16)
    recorded(age=timedelta(hours=1), recipient_fingerprint="c" * 16)
    observe_backups()
    first = key_episode()
    observe_backups()
    assert key_episode().pk == first.pk and phases(KEY) == ["opened"]
    recorded(recipient_fingerprint="d" * 16)
    observe_backups()
    second = key_episode()
    assert second.pk != first.pk
    first.refresh_from_db()
    assert first.resolved_at is not None
    assert phases(KEY) == ["opened", "opened"]
    observe_backups()
    assert key_episode().pk == second.pk and phases(KEY) == ["opened", "opened"]


def test_an_episode_open_before_the_migration_sends_nothing_more():
    """An episode opened under the older bodies stops on the file alone.

    Under the older bodies it would repeat after 15 minutes (shown on a
    second kind); once the file runs, the open key change neither repeats
    nor sends a resolved notice, though its 900 seconds stay bound.
    """
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(OLD_STATE)
            cursor.execute(OLD_NOTICE)
        episode = opened(KEY, IncidentLevel.CRITICAL, ago=timedelta(minutes=16))
        opened(OTHER, IncidentLevel.CRITICAL, ago=timedelta(minutes=16))
        record_observation(OTHER, IncidentLevel.CRITICAL, policy=POLICY)
        assert phases(OTHER) == ["opened", "repeated"]
        with connection.cursor() as cursor:
            cursor.execute(FROZEN)
        observed = record_observation(KEY, IncidentLevel.CRITICAL, policy=POLICY)
        assert observed.suppression_seconds == 900
        assert observed.last_notice_at == episode.first_seen
        record_recovery(KEY)
        assert phases(KEY) == ["opened"]
        transaction.set_rollback(True)


def test_the_check_passes_on_the_installed_schema():
    """The DO block, run again on 0214's own bodies, raises nothing."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(ACL)
        cursor.execute(STATE_0214)
        cursor.execute(NEW_NOTICE)
        cursor.execute(CHECK)
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    "older, message",
    [
        (OLD_STATE, "state trigger is not installed as declared"),
        (OLD_NOTICE, "notice trigger is not installed as declared"),
        (
            "ALTER FUNCTION public.stewardship_ops_incident_state_v1() "
            "SECURITY DEFINER",
            "state trigger is not installed as declared",
        ),
        (
            "ALTER FUNCTION public.stewardship_ops_incident_notice_v1() "
            "SECURITY INVOKER",
            "notice trigger is not installed as declared",
        ),
        (
            "ALTER FUNCTION public.stewardship_ops_incident_state_v1() "
            "RESET search_path",
            "state trigger is not installed as declared",
        ),
        (
            "ALTER TABLE public.stewardship_ops_incident "
            "DISABLE TRIGGER stewardship_ops_incident_notice",
            "notice trigger is not installed as declared",
        ),
    ],
    ids=["state", "notice", "state-definer", "notice-invoker", "settings", "off"],
)
def test_the_check_refuses_each_older_or_altered_definition(older, message):
    """0004's state body, the older notice body and altered forms of the new
    ones cannot pass 0214's DO block."""
    with (
        pytest.raises(DatabaseError, match=message),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(ACL)
        cursor.execute(STATE_0214)
        cursor.execute(NEW_NOTICE)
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
        cursor.execute(STATE_0214)
        cursor.execute(NEW_NOTICE)
        cursor.execute(
            "GRANT EXECUTE ON FUNCTION "
            "public.stewardship_ops_incident_notice_v1() TO PUBLIC"
        )
        cursor.execute(CHECK)


def test_the_file_runs_again_over_the_older_definitions():
    """The whole file, run over both older bodies, installs 0214's."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(OLD_STATE)
        cursor.execute(OLD_NOTICE)
        cursor.execute(FROZEN)
        cursor.execute(
            "SELECT p.prosecdef FROM pg_proc p "
            "WHERE p.oid='public.stewardship_ops_incident_notice_v1()'::regprocedure"
        )
        assert cursor.fetchone()[0] is True
        transaction.set_rollback(True)
