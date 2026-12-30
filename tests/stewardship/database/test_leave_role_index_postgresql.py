"""A leaving Member's role is found by an index, not in the whole roster (#4424)."""

import json

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.reports.ministries import MinistryQuery

from .auth_builders import unguarded
from .plan_work import analyze_all, rows_read_by
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_ministry_reports_postgresql import setup

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (SCHEMA_FILES / "migrations/0304_leave_role_index.sql").read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
INDEX = "public.source_roster_payload_member"
MAKE = "CREATE INDEX source_roster_payload_member ON public.stewardship_source_roster "

# Other Members of the Ministry that Member 3 asks to leave, in the snapshot the
# report reads, so that neither side of its join is short.
OTHERS = 3000
PAYLOADS = """
INSERT INTO stewardship_source_roster
SELECT (jsonb_populate_record(p, jsonb_build_object(
    'id', md5('roster' || g)::uuid, 'source_key', 'other-' || g,
    'member_key', (500000 + g)::text,
    'canonical', jsonb_set(p.canonical::jsonb, '{member_key}',
        to_jsonb((500000 + g)::text))::text))).*
FROM stewardship_snapshot_roster m
JOIN stewardship_source_current c ON c.snapshot_id = m.snapshot_id
JOIN stewardship_source_roster p ON p.id = m.payload_id, generate_series(1, %s) g
WHERE p.member_key = '3' AND p.ministry_key = '4'
"""
MEMBERSHIPS = """
INSERT INTO stewardship_snapshot_roster
SELECT (jsonb_populate_record(m, jsonb_build_object(
    'id', gen_random_uuid(), 'source_key', 'other-' || g,
    'payload_id', md5('roster' || g)::uuid))).*
FROM stewardship_snapshot_roster m
JOIN stewardship_source_current c ON c.snapshot_id = m.snapshot_id
JOIN stewardship_source_roster p ON p.id = m.payload_id, generate_series(1, %s) g
WHERE p.member_key = '3' AND p.ministry_key = '4'
"""
# The scope given, as the leaders' own roles are read from the roster too.
REPORT = """
SELECT stewardship_ministry_report_v5(%s, %s::jsonb, true, '{}'::bigint[],
    'live', NULL::uuid, 4, 'leave', NULL, 0)::text
"""


def test_a_leaving_members_role_does_not_read_the_roster(response_service):
    """The report of one leave request reads fewer rows than the roster has, and
    still finds the role."""
    harness = setup(response_service)
    with unguarded(), connection.cursor() as cursor:
        for statement in (PAYLOADS, MEMBERSHIPS):
            cursor.execute(statement, [OTHERS])
            assert cursor.rowcount == OTHERS
    analyze_all()
    filters = json.dumps(MinistryQuery().selection_filters())
    found = []

    def read():
        """The report, as the files of Ministry requests read it."""
        with connection.cursor() as cursor:
            cursor.execute(REPORT, [harness.campaign.pk, filters])
            found.append(json.loads(cursor.fetchone()[0])["rows"])

    visited = min(rows_read_by(read) for _ in range(3))
    ((row,), *_) = found
    assert row["member_duid"] == 3 and row["current_role"]
    assert visited < OTHERS / 2, visited


def test_the_file_runs_again_harmlessly():
    """The users swap test may run it once more."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(FROZEN)
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    "instead",
    [
        "",
        MAKE + "(member_key)",
        MAKE + "((canonical::jsonb->>'ministry_key'))",
        MAKE + "((canonical::jsonb->>'member_key')) WHERE member_key <> ''",
    ],
    ids=["missing", "the column", "another key", "partial"],
)
def test_the_closing_check_refuses(instead):
    """The check passes as installed, and refuses each other state."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(CHECK)
        cursor.execute(f"DROP INDEX {INDEX}")
        if instead:
            cursor.execute(instead)
        with (
            pytest.raises(DatabaseError, match="Migration 0304"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
