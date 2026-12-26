"""Frozen migration 0234: the answers-scoped pledge and Limitations reads (#3151).

0234 adds scoped twins of the Financial stewardship selection (0197) and the
Limitations selection (0126), each a copy that reads one answers scope where
its original reads live answers only. Pledges, Financial stewardship, the
Family hub and Limitations read them while the site is in Testing mode
(``test_testing_pledges_postgresql.py``), and for live answers too since
#3903. Given live answers, each twin returns exactly its original's result,
an Edit and a decision in force included, read through the restricted web
login, also before any answer and archived. 0234's closing check passes on
the installed schema and refuses a twin with its original's live-only body,
one made SECURITY DEFINER, one with other grants and a missing one, each in a
transaction rolled back.
"""

import json
from dataclasses import asdict
from decimal import Decimal
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Action
from parishkit.stewardship.reports.financial import FINANCIAL_SORTING, FinancialQuery
from parishkit.stewardship.reports.limitations import LimitationsQuery
from parishkit.stewardship.responses.limitation_review import decide_limitations

from ..test_financial_answers import OPTIONS
from .auth_builders import unguarded
from .earlier_guards import put_back_0238
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    respond,
)
from .role_grants import web_login
from .task_logins import task_login
from .test_financial_source_postgresql import financial_source
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_pledge_review_postgresql import admin
from .test_pledge_review_postgresql import decide as decide_pledge

pytestmark = pytest.mark.django_db(transaction=True)

FINANCIAL, SCOPED_FINANCIAL = (
    "stewardship_financial_report_v1",
    "stewardship_financial_report_v2",
)
LIMITATIONS, SCOPED_LIMITATIONS = (
    "stewardship_limitations_report_v2",
    "stewardship_limitations_report_v3",
)


def test_the_scoped_twins_read_live_answers_as_their_originals(response_service):
    """Given live answers the twins return their originals' results, in one
    statement so the observed time agrees, with a pledge Edit and a
    Limitations decision in force; given another scope, nothing of them."""
    harness = response_service
    financial_source(
        harness,
        modules=["census", "financial", "ministry"],
        options=map(asdict, OPTIONS),
        selected=(4, 9),
    )
    harness = activate_response_service(harness)
    assert agreed(harness) == []
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        offered = [o["id"] for o in form["financial"]["options"] if not o["free_text"]]
        answers["financial"] = {
            "annual_pledge": "1,200.00",
            "frequency": "monthly",
            "shares": {offered[0]: ""},
        }
        answers["cannot_attend"] = True
        unable = {"3": {"cannot_serve": True, "talents": {}}}
        answers["service"] = {"members": unable, "proposed_members": {}}
        answers["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
        submission = respond(harness, form, answers)
    assert submission.mode == "live"
    staff = admin()
    decide_pledge(
        harness,
        staff,
        "edit",
        [submission],
        value_amount="900",
        value_frequency="monthly",
    )
    decide_limitations(
        harness.service.store,
        staff,
        harness.campaign.pk,
        Action.ACCEPT,
        {"f1": 0},
        note="",
        request_key=uuid4(),
    )
    filters = json.dumps(
        {"filters": FinancialQuery(scope="historical").sql_filters(), "proof": None}
    )

    def pair(sql, parameters):
        """Both results of one statement, decoded."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(sql, {"c": harness.campaign.pk, "p": parameters})
            return [json.loads(value) for value in cursor.fetchone()]

    for page in ("NULL,NULL", "1,50"):
        old, new = pair(
            f"SELECT {FINANCIAL}(%(c)s,%(p)s::jsonb,{page})::text,"
            f"{SCOPED_FINANCIAL}(%(c)s,%(p)s::jsonb,'live',NULL,{page})::text",
            filters,
        )
        assert old == new
        (row,) = old["rows"]
        assert row["edited"] and Decimal(row["annual_pledge"]) == 900
    shown = json.dumps(LimitationsQuery().form_values())
    old, new = pair(
        f"SELECT {LIMITATIONS}(%(c)s,%(p)s::jsonb)::text,"
        f"{SCOPED_LIMITATIONS}(%(c)s,%(p)s::jsonb,'live',NULL)::text",
        shown,
    )
    assert old == new and old["members"]
    assert old["families"][0]["decision"] == "accepted"
    assert old["families"][0]["in_force"]
    # Another scope reads none of the live answers.
    pledges, limited = pair(
        f"SELECT {SCOPED_FINANCIAL}(%(c)s,%(p)s::jsonb,'test',gen_random_uuid(),"
        f"NULL,NULL)::text,{SCOPED_LIMITATIONS}(%(c)s,"
        f"'{shown}'::jsonb,'test',gen_random_uuid())::text",
        filters,
    )
    assert pledges["rows"] == limited["members"] == limited["families"] == []
    pledged = agreed(harness)
    assert pledged
    # Archived, the campaign reads its own source once there is no current one.
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "UPDATE stewardship_campaign_credentials SET source_snapshot_id="
            "(SELECT snapshot_id FROM stewardship_source_current) "
            "WHERE campaign_id=%s",
            [harness.campaign.pk],
        )
        assert cursor.rowcount == 1
        cursor.execute("UPDATE stewardship_campaign SET state='archived'")
        cursor.execute(
            "UPDATE stewardship_source_current "
            "SET generation=0,organization_id=NULL,snapshot_id=NULL"
        )
    assert agreed(harness) == pledged


def agreed(harness):
    """Every Financial read, in each order, population and filter, is the same
    through both selections; returns the rows of them all."""
    queries = [
        *(FinancialQuery(scope="historical", sort=s) for s in FINANCIAL_SORTING.tokens),
        FinancialQuery(),
        FinancialQuery(search="example"),
        FinancialQuery(scope="historical", search="example"),
    ]
    rows = []
    with connection.cursor() as cursor:
        for query in queries:
            parameters = json.dumps({"filters": query.sql_filters(), "proof": None})
            for page in ("NULL,NULL", "1,1", "2,1"):
                cursor.execute(
                    f"SELECT {FINANCIAL}(%(c)s,%(p)s::jsonb,{page})::text,"
                    f"{SCOPED_FINANCIAL}(%(c)s,%(p)s::jsonb,'live',NULL,{page})::text",
                    {"c": harness.campaign.pk, "p": parameters},
                )
                old, new = cursor.fetchone()
                assert old == new, (query, page)
                rows += json.loads(new)["rows"]
    return rows


MIGRATION = (SCHEMA_FILES / "migrations/0234_testing_pledge_reads.sql").read_text(
    encoding="utf-8"
)
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
SCOPED = (
    "mode=answers_mode AND {0}.rehearsal_epoch_id IS NOT DISTINCT FROM answers_epoch"
)


def twin(name):
    """0234's own definition of ``name``, as CREATE OR REPLACE."""
    body = MIGRATION[MIGRATION.index(f"CREATE FUNCTION public.{name}(") :]
    end = "\nEND $$;\n"
    return body[: body.index(end) + len(end)].replace(
        "CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"
    )


def check_refuses(statement, message):
    """Run ``statement`` and then 0234's closing check, which must refuse it."""
    with (
        pytest.raises(
            DatabaseError,
            match=f"Migration 0234 \\(Testing pledges and limitations\\) {message}",
        ),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute("SET LOCAL check_function_bodies = false")
        put_back_0238(cursor, (SCOPED_FINANCIAL, SCOPED_LIMITATIONS))
        cursor.execute(statement)
        cursor.execute(CHECK)


def test_migration_0234_check_passes_and_refuses_broken_twins():
    """0234's closing check passes on the schema as it installed it (0238,
    #3151, replaced both twins since) and refuses a twin
    that reads live answers only, as its original does, in the response or in
    the decisions, one made SECURITY DEFINER, one with other grants, and a
    missing one."""
    with transaction.atomic(), connection.cursor() as cursor:
        put_back_0238(cursor, (SCOPED_FINANCIAL, SCOPED_LIMITATIONS))
        cursor.execute(CHECK)
        transaction.set_rollback(True)
    for name in (SCOPED_FINANCIAL, SCOPED_LIMITATIONS):
        for alias in ("s", "es"):
            body = twin(name)
            scoped = f"{alias}.{SCOPED.format(alias)}"
            assert body.count(scoped) == 1, (name, alias)
            check_refuses(body.replace(scoped, f"{alias}.mode='live'"), "did not scope")
    check_refuses(
        f"ALTER FUNCTION public.{SCOPED_LIMITATIONS}(uuid,jsonb,text,uuid) "
        "SECURITY DEFINER",
        "did not install",
    )
    check_refuses(
        f"REVOKE EXECUTE ON FUNCTION public.{SCOPED_LIMITATIONS}"
        "(uuid,jsonb,text,uuid) FROM PUBLIC",
        "did not install",
    )
    check_refuses(
        f"DROP FUNCTION public.{SCOPED_FINANCIAL}"
        "(uuid,jsonb,text,uuid,integer,integer)",
        "did not install",
    )
