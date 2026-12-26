"""One report function for live and Testing answers (#3903, frozen 0276).

0276 drops the fourteen report functions that read live answers only, and has the
three export captures and the leader emails' facts read through the functions that
take the answers to read. What those return is tested with each report; these are
the migration's own tests: that captures and counts stay what they were, that a
capture's filters need their zone, and that the closing check refuses each state
that is not what the file installs.
"""

import re
from dataclasses import asdict
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.export_models import (
    FinancialExportSnapshot,
    InformationExportSnapshot,
    MinistryExportSnapshot,
)
from parishkit.stewardship.reports.financial import FinancialQuery
from parishkit.stewardship.reports.financial_exports import create_financial_export
from parishkit.stewardship.reports.information import InformationQuery
from parishkit.stewardship.reports.information_exports import create_information_export
from parishkit.stewardship.reports.ministries import MinistryQuery

from ..test_financial_answers import OPTIONS
from .auth_builders import unguarded
from .earlier_guards import (
    DROPPED_BY_0276,
    FILES,
    REPLACED_BY_0276,
    definition_before,
    put_back_0276,
)
from .response_builders import activate_response_service
from .retained_export_builders import create_ministry_export
from .task_logins import task_login
from .test_financial_source_postgresql import financial_source
from .test_leader_emails_postgresql import (  # noqa: F401
    counted,
    facts,
    mail_ready,
    production,
)
from .test_ministry_exports_postgresql import create as create_list
from .test_ministry_exports_postgresql import leader
from .test_ministry_reports_postgresql import setup as ministry_setup
from .test_policy_postgresql import user
from .test_testing_ministry_reads_postgresql import REHEARSED
from .test_testing_review_streams_postgresql import everything

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATION = (FILES / "migrations/0276_one_report_function.sql").read_text("utf-8")
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
ACL = re.search(r"^SELECT set_config\(.*?\), true\);", MIGRATION, re.M | re.S)[0]
LEADERS = "public.stewardship_leader_email_facts_v1(jsonb)"


def run_migration():
    """Run the whole file, as an upgrade does."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(MIGRATION)


def add_testing_answers():
    """Copy every live answer and Ministry request into a rehearsal, as Testing
    ones that wait for their deletion beside the live ones."""
    epoch = uuid4()
    with unguarded(), connection.cursor() as cursor:
        for statement in REHEARSED:
            cursor.execute(statement, {"epoch": epoch})
            assert cursor.rowcount > 0


def installed(cursor):
    """Each function of either list that is there: its text, owner and grants."""
    cursor.execute(
        "SELECT proname, pg_get_functiondef(oid), proowner::regrole::text, "
        "proacl::text FROM pg_proc WHERE proname=ANY(%s) ORDER BY proname",
        [[*DROPPED_BY_0276, *REPLACED_BY_0276]],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install():
    """Over the functions as 0275 left them, the whole file leaves exactly what
    migrating an empty database did."""
    with transaction.atomic(), connection.cursor() as cursor:
        fresh = installed(cursor)
        assert {name for name, *_ in fresh} == set(REPLACED_BY_0276)
        put_back_0276(cursor)
        assert len(installed(cursor)) == len(DROPPED_BY_0276) + len(REPLACED_BY_0276)
        cursor.execute(MIGRATION)
        assert installed(cursor) == fresh
        transaction.set_rollback(True)


def captured(harness):
    """One new live export of each kind, made as the web login: every document,
    without the time it was read."""
    actor = user("admin@example.org").pk
    shared = {"campaign_id": harness.campaign.pk, "format": "csv"}
    documents = []
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for create, query, more in (
            (create_financial_export, FinancialQuery(scope="historical"), {}),
            (
                create_information_export,
                InformationQuery(disposition="all"),
                {"history": True},
            ),
            (
                create_ministry_export,
                MinistryQuery(history="all"),
                {"ministry_id": 4, "action": "leave"},
            ),
        ):
            request = create(
                harness.service.store,
                actor,
                query=query,
                browser_timezone="UTC",
                request_key=uuid4(),
                **shared,
                **more,
            )
            snapshot = (
                request.financial_snapshot
                or request.information_snapshot
                or request.ministry_snapshot
            )
            snapshot.refresh_from_db()  # The document is the trigger's.
            assert snapshot.row_count == len(snapshot.document["rows"]) == 1
            snapshot.document["metadata"].pop("observed_at")
            documents.append(snapshot.document)
    return documents


def refused_capture(model, message, parameters, **values):
    """Insert a capture as the web login, past Python, which SQL must refuse."""
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match=message),
        work_transaction(),
    ):
        model.objects.create(
            actor_id=user("admin@example.org").pk,
            correlation_id=uuid4(),
            parameters=parameters,
            document={},
            **values,
        )


@pytest.mark.usefixtures("before_0276")
def test_live_captures_stay_what_they_were(response_service):
    """The Financial, Additional information and Ministry exports of the same live
    answers are the same before and after the file, also with Testing answers
    beside them. Then the two whose filters are days refuse filters with no zone,
    which no page sends."""
    harness = response_service
    financial_source(
        harness,
        modules=["census", "financial", "ministry"],
        options=map(asdict, OPTIONS),
        selected=(4, 9),
    )
    harness = activate_response_service(harness)
    everything(harness)
    before = captured(harness)
    add_testing_answers()
    run_migration()
    assert captured(harness) == before

    configuration_id = FinancialExportSnapshot.objects.first().configuration_id
    where = {"campaign_id": harness.campaign.pk, "configuration_id": configuration_id}
    filters = InformationQuery().form_values()
    del filters["zone"]
    refused_capture(
        InformationExportSnapshot,
        "Invalid information report parameters",
        {"filters": filters, "history": False},
        **where,
    )
    filters = MinistryQuery().selection_filters()
    del filters["zone"]
    refused_capture(
        MinistryExportSnapshot,
        "Invalid Ministry export parameters",
        {"filters": filters, "ministry": 4, "action": "leave"},
        authorization_scope={},
        **where,
    )


@pytest.mark.usefixtures("before_0276")
def test_a_leaders_dated_capture_stays_what_it_was(response_service, google):
    """A Ministry leader's list of joins between two days, whose contact details
    follow the leader's rules, is the same before and after the file."""
    harness = ministry_setup(response_service)
    _, actor, _, _ = leader(harness, google)
    query = MinistryQuery(start="2020-01-01", end="2099-12-31", zone="America/New_York")

    def capture():
        """A new export's document and scope, without the time it was read."""
        snapshot = create_list(harness, actor, query=query).ministry_snapshot
        snapshot.refresh_from_db()
        snapshot.document["metadata"].pop("observed_at")
        return snapshot.document, snapshot.authorization_scope

    before = capture()
    add_testing_answers()
    assert before[1]["operational"] is False and len(before[0]["rows"]) == 1
    assert "valid@example.org" in str(before[0]["rows"])
    run_migration()
    assert capture() == before


@pytest.mark.usefixtures("before_0276")
def test_leader_email_counts_stay_what_they_were(production):  # noqa: F811
    """The leaders' counts of live requests are the same before and after the file,
    in Production and in Testing mode without a rehearsal, also with an ended
    rehearsal's answers beside them. A rehearsal's own are
    ``test_testing_report_emails_postgresql``'s."""
    live = counted(facts())
    assert live["leader-4-9@example.org"] == [(4, 0, 1), (9, 1, 0)]
    with unguarded(), connection.cursor() as cursor:
        cursor.execute("UPDATE stewardship_system_configuration SET mode='testing'")
    assert counted(facts()) == live
    add_testing_answers()
    run_migration()
    assert counted(facts()) == live
    with unguarded(), connection.cursor() as cursor:
        cursor.execute("UPDATE stewardship_system_configuration SET mode='production'")
    assert counted(facts()) == live


def without(name, rule, instead):
    """``name``'s newest definition with ``rule`` replaced, and nothing else."""
    body = definition_before("0276", name)
    assert body.count(rule) == 1
    return body.replace(rule, instead)


CONTACTS = "stewardship_ministry_packet_v2"
REPORT = "stewardship_ministry_report_v5"
CAPTURE = "ministry_export_capture ON public.stewardship_ministry_export_snapshot"
BODY, KEPT = "still read through a live-only", "a replaced function lost or changed"
TESTING, TRIGGER = "lack their Testing rules", "capture trigger is missing, off or"
REFUSED = {name: (definition_before("0276", name), BODY) for name in REPLACED_BY_0276}
REFUSED |= {
    "invoker": (f"ALTER FUNCTION {LEADERS} SECURITY INVOKER", KEPT),
    "granted": (f"GRANT EXECUTE ON FUNCTION {LEADERS} TO PUBLIC", KEPT),
    "not dropped": (
        definition_before("0276", "stewardship_limitations_report_v2"),
        "did not drop stewardship_limitations_report_v2",
    ),
    "not dropped, other arguments": (
        "CREATE FUNCTION public.stewardship_ministry_packet_v1(integer) RETURNS "
        "integer LANGUAGE sql AS 'SELECT 1'",
        "did not drop stewardship_ministry_packet_v1",
    ),
    "still named": (
        "CREATE FUNCTION public.other_3903() RETURNS jsonb LANGUAGE sql AS "
        "'SELECT stewardship_financial_report_v1(NULL,NULL,NULL,NULL)'",
        "other_3903 still names a dropped function",
    ),
    "missing": (
        "DROP FUNCTION public.stewardship_limitations_report_v3(uuid,jsonb,text,uuid)",
        r"stewardship_limitations_report_v3\(uuid,jsonb,text,uuid\) is missing",
    ),
    "contacts consent": (
        without(CONTACTS, "            AND answers_mode='live'\n", ""),
        TESTING,
    ),
    "report consent": (
        without(REPORT, " AND answers_mode='live' AS may_consent", " AS may_consent"),
        TESTING,
    ),
    "address": (
        without(REPORT, "WHEN operational OR answers_mode='live'\n", "WHEN true\n"),
        TESTING,
    ),
    "no trigger": (f"DROP TRIGGER {CAPTURE}", TRIGGER),
    "trigger off": (
        "ALTER TABLE public.stewardship_ministry_export_snapshot "
        "DISABLE TRIGGER ministry_export_capture",
        TRIGGER,
    ),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """The check passes as installed, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0276:? .*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)


@pytest.mark.parametrize("change", ["SECURITY INVOKER", "PUBLIC"])
def test_the_leader_facts_must_be_a_definer_kept_from_public(change):
    """Refused also where they were already so before the file ran."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            f"GRANT EXECUTE ON FUNCTION {LEADERS} TO PUBLIC"
            if change == "PUBLIC"
            else f"ALTER FUNCTION {LEADERS} {change}"
        )
        cursor.execute(ACL)
        with (
            pytest.raises(DatabaseError, match="not a definer kept from PUBLIC"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
