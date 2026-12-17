"""Frozen migration 0233: the answers-scoped Ministry selections (#3151).

0233 adds scoped twins of the follow-up selection, the Ministry report
selection and the follow-up packet, each a copy of its newest definition
(0198) that reads one answers scope where its original reads live answers
only. Ministry requests reads them while the site is in Testing mode
(``test_testing_ministry_postgresql.py``). Production keeps reading the
originals; given live answers, each twin returns exactly its original's
result, read through the restricted web login. 0233's closing check passes
on the installed schema and refuses a twin that still reads live answers
only, one that shares an unpublished contact detail on a Testing request, one
made SECURITY DEFINER, one with other grants and a missing one, each in a
transaction that is rolled back.
"""

import json

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.ministries import MinistryQuery
from parishkit.stewardship.reports.ministry_followup import (
    FollowupQuery,
    selection_filters,
)

from .earlier_guards import put_back_0250
from .task_logins import task_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_ministry_reports_postgresql import actor, setup

pytestmark = pytest.mark.django_db(transaction=True)

# Member 3's email, which ParishSoft does not publish.
EMAIL = "valid@example.org"


def test_the_scoped_twins_read_live_answers_as_their_originals(response_service):
    """Production reads the original selections; their scoped twins (0233)
    given live answers return the same result, in one statement so the
    observed time agrees: the copies change only the scope."""
    harness = setup(response_service)
    campaign_id = harness.campaign.pk
    staff = actor(harness, ("staff",), ())
    # Food pantry's leader, who sees the Member's unpublished email on the
    # live request: the copies share it on a live one only.
    pantry = actor(harness, ("ministry_leader",), (9,))
    # Every request, every version, any Member presence; and the report's
    # whole history.
    followup = selection_filters(
        FollowupQuery(state="any", history="all"), every_member=True
    )
    report = json.dumps(MinistryQuery(history="all", state="any").selection_filters())

    def pair(sql, filters=followup, reader=staff):
        """Both results of one statement, decoded."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(sql, {"c": campaign_id, "f": filters, "a": reader.identity})
            old, new = cursor.fetchone()
        return json.loads(old), json.loads(new)

    old, new = pair(
        "SELECT stewardship_ministry_followup_v2(%(c)s,%(f)s::jsonb,%(a)s)::text,"
        "stewardship_ministry_followup_v4(%(c)s,%(f)s::jsonb,%(a)s,'live',NULL)::text"
    )
    assert old == new and old["rows"]
    for action in ("join", "leave"):
        old, new = pair(
            "SELECT stewardship_ministry_report_v4(%(c)s,%(f)s::jsonb,%(a)s,"
            f"9,'{action}')::text,"
            "stewardship_ministry_report_v6(%(c)s,%(f)s::jsonb,%(a)s,'live',NULL,"
            f"9,'{action}')::text",
            report,
        )
        assert old == new and old["summaries"]
    old, new = pair(
        "SELECT stewardship_ministry_report_v4(%(c)s,%(f)s::jsonb,%(a)s,"
        "9,'join')::text,"
        "stewardship_ministry_report_v6(%(c)s,%(f)s::jsonb,%(a)s,'live',NULL,"
        "9,'join')::text",
        report,
        pantry,
    )
    assert old == new and EMAIL in json.dumps(old["rows"])
    old, new = pair(
        "SELECT stewardship_ministry_packet_v1(%(c)s,NULL,true,false,"
        "ARRAY[4,9]::bigint[])::text,"
        "stewardship_ministry_packet_v2(%(c)s,NULL,true,false,"
        "ARRAY[4,9]::bigint[],'live',NULL)::text"
    )
    assert old == new and EMAIL in json.dumps(old["sections"])
    old, new = pair(
        "SELECT stewardship_ministry_packet_v1(%(c)s,ARRAY[4,9]::bigint[],true,true,"
        "'{}'::bigint[])::text,"
        "stewardship_ministry_packet_v2(%(c)s,ARRAY[4,9]::bigint[],true,true,"
        "'{}'::bigint[],'live',NULL)::text"
    )
    assert old == new and old["sections"]
    # The scoped twins given another scope read none of the live requests.
    _old, new = pair(
        "SELECT stewardship_ministry_followup_v2(%(c)s,%(f)s::jsonb,%(a)s)::text,"
        "stewardship_ministry_followup_v4(%(c)s,%(f)s::jsonb,%(a)s,'test',"
        "gen_random_uuid())::text"
    )
    assert new["rows"] == []


MIGRATION = (SCHEMA_FILES / "migrations/0233_testing_ministry_reads.sql").read_text(
    encoding="utf-8"
)
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]


def twin(name):
    """0233's own definition of ``name``, as CREATE OR REPLACE."""
    body = MIGRATION[MIGRATION.index(f"CREATE FUNCTION public.{name}(") :]
    return body[: body.index("\n$$;\n") + len("\n$$;\n")].replace(
        "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"
    )


def check_refuses(statement, message):
    """Run ``statement`` and then 0233's closing check, which must refuse it."""
    with (
        pytest.raises(DatabaseError, match=f"Migration 0233 {message}"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        put_back_0250(cursor)
        cursor.execute(statement)
        cursor.execute(CHECK)


def test_migration_0233_check_passes_and_refuses_broken_twins():
    """0233's closing check passes on its own schema (with what 0250, #3307,
    changed since put back) and refuses a twin
    that still reads live answers only (0198's own body), one that takes a
    Testing request as consent or shows its unpublished address, one made
    SECURITY DEFINER, one with other grants, and a missing one."""
    with transaction.atomic(), connection.cursor() as cursor:
        put_back_0250(cursor)
        cursor.execute(CHECK)
        transaction.set_rollback(True)
    installed = "did not install"
    # The twin with the scope taken out again: 0198's live-only reads.
    live_only = twin("stewardship_ministry_followup_v3").replace(
        "mode=answers_mode AND s.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch",
        "mode='live'",
    )
    assert live_only.count("mode='live'") == 2
    check_refuses(live_only, "\\(Testing Ministry requests\\) did not scope")
    # Each rule that keeps unpublished details from a leader in Testing.
    consent = "AND answers_mode='live'\n"
    for name, rule in (
        ("stewardship_ministry_report_v5", consent),
        ("stewardship_ministry_packet_v2", consent),
        ("stewardship_ministry_report_v5", " OR answers_mode='live'"),
    ):
        changed = twin(name)
        assert changed.count(rule) == 1
        check_refuses(
            changed.replace(rule, "\n" if rule == consent else " OR true"),
            "\\(Testing Ministry requests\\) did not scope",
        )
    check_refuses(
        "ALTER FUNCTION public.stewardship_ministry_report_v5("
        "uuid,jsonb,boolean,bigint[],text,uuid,integer,text,integer,integer) "
        "SECURITY DEFINER",
        f"\\(Testing Ministry requests\\) {installed}",
    )
    check_refuses(
        "REVOKE EXECUTE ON FUNCTION public.stewardship_ministry_followup_v4("
        "uuid,jsonb,uuid,text,uuid,uuid,integer,integer) FROM PUBLIC",
        f"\\(Testing Ministry requests\\) {installed}",
    )
    check_refuses(
        "DROP FUNCTION public.stewardship_ministry_packet_v2("
        "uuid,bigint[],boolean,boolean,bigint[],text,uuid)",
        f"\\(Testing Ministry requests\\) {installed}",
    )
