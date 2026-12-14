"""The Testing figures count a reviewer's Edit of a Testing pledge (#3173).

Part of #3151. Since 0238 staff can Edit a Testing pledge, and Financial
stewardship counts it at the Reviewer's value. The Response dashboard's
statistics and daily chart and a Testing report email's figures read their
Edits through 0239's scoped definers, so in Testing they all show the same
total for a rehearsal, as they do in Production. The Testing pledge here has
a live answer of the same Family beside it with a live Edit of its own, and
an earlier rehearsal's Edit is kept beside a new rehearsal's answer: neither
is counted in the other's figures. Pages and reads run as the restricted web
login, a send's figures as the worker.
"""

# ruff: noqa: F811 -- the imported fixtures are injected by pytest name.

import json
import re
from datetime import datetime, time, timedelta
from decimal import Decimal
from html import unescape
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.export_models import ParticipationExportSnapshot
from parishkit.stewardship.reports.facts import scoped_pledge_edits
from parishkit.stewardship.reports.financial import FinancialQuery, financial_page
from parishkit.stewardship.reports.participation_summary import ParticipationSummary
from parishkit.stewardship.reports.pledge_models import PledgeReview
from parishkit.stewardship.reports.report_email_capture import observe
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.reports.statistics import calculate_statistics
from parishkit.stewardship.reports.statistics_selection import capture_statistics
from parishkit.stewardship.reports.testing_dashboard import (
    create_testing_export,
)
from parishkit.stewardship.reports.testing_dashboard import (
    testing_selection as dashboard_chart,
)
from parishkit.stewardship.reports.testing_figures import (
    testing_participation as email_figures,
)

from .auth_builders import unguarded
from .campaign_builders import campaign_clock
from .task_logins import task_login
from .test_report_email_preview_postgresql import render_row
from .test_testing_census_postgresql import web
from .test_testing_pledges_postgresql import answer
from .test_testing_report_emails_postgresql import full_report
from .test_testing_review_actions_postgresql import end_rehearsal
from .test_testing_review_streams_postgresql import (  # noqa: F401 (the fixture)
    EDIT,
    act,
    rehearsal,
)

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0239_testing_pledge_edits.sql"
)
TEXT = FROZEN.read_text(encoding="utf-8")
EDITS = "public.stewardship_pledge_edits_in_force_v2(uuid,text,uuid)"
FACT_EDITS = "public.stewardship_fact_pledge_edits_v2(uuid,text,uuid)"
# The live twin's own Edit: neither the Testing pledge's $2,222.00 nor its
# Edit's $1,500.00.
LIVE_EDIT = Decimal("3000.00")


def live_edit(found):
    """Edit the live twin's pledge to ``LIVE_EDIT`` (monthly), in force,
    numbered after every decision so far: forged, as only the schema owner
    could while the site is in Testing."""
    live = found.twin.submission
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_pledge_answer_v1(answers,annual_pledge)::text, "
            "(SELECT max(sequence) FROM stewardship_pledge_review "
            "WHERE family_id=s.family_id) FROM stewardship_submission s WHERE id=%s",
            [live.pk],
        )
        pledged, last = cursor.fetchone()
        review = PledgeReview.objects.create(
            family_id=live.family_id,
            submission=live,
            sequence=last + 1,
            request_key=uuid4(),
            action="edit",
            decision="accepted_edited",
            entered=False,
            answer={},
            marked_pledge_known=False,
            reviewed_annual_pledge=LIVE_EDIT,
            reviewed_frequency="monthly",
            actor_id=uuid4(),
        )
        cursor.execute(
            "UPDATE stewardship_pledge_review SET answer=%s::jsonb WHERE id=%s",
            [pledged, review.pk],
        )


def cents(value):
    """A figure in cents: a money amount's, or a Decimal's."""
    return int(value * 100) if isinstance(value, Decimal) else value.cents


def statistics_and_financial(found, scope):
    """The dashboard statistics' and Financial stewardship's annual pledge
    totals of ``scope``, in cents, as the web login reads them."""

    def read():
        """Both reads, in one transaction."""
        statistics = calculate_statistics(capture_statistics(found.campaign_id, scope))
        page = financial_page(
            found.campaign_id,
            FinancialQuery(scope="historical"),
            found.admin,
            proof=None,
            parish_name="P",
            configuration=found.harness.campaign.active_configuration.values,
            page_size=50,
            scope=scope,
        )
        return (
            cents(statistics.active.annual_pledge),
            cents(page["summary"]["annual_total"]),
        )

    return web(read)


def rehearsal_figures(found, scope):
    """Every Testing figure of the rehearsal's annual pledges, in cents: the
    dashboard's statistics and daily chart and Financial stewardship's total
    (web), and a report email's last day (the worker, as a send draws it)."""
    statistics, financial = statistics_and_financial(found, scope)
    chart = web(
        lambda: dashboard_chart(
            scope, population="current", browser_timezone="America/New_York"
        )
    )
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        instant, source, watermark, _reviews = observe(scope)
        projection = found.harness.campaign.active_configuration
        document = email_figures(
            scope,
            projection,
            source_id=source,
            watermark=watermark,
            start=chart.document.first_date,
            through=chart.document.last_date,
            parish_name="P",
            at=instant,
        )
    return {
        "statistics": statistics,
        "financial": financial,
        "chart": cents(chart.document.days[-1].pledge_total),
        "email": cents(document.days[-1].pledge_total),
    }


def fact_edits(scope):
    """0239's scoped Edits of ``scope``, as the schema owner reads them."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {FACT_EDITS.split('(')[0]}(%s,%s,%s)::text",
            [scope.campaign_id, scope.response_mode, scope.rehearsal_epoch_id],
        )
        return json.loads(cursor.fetchone()[0])


def test_an_edited_testing_pledge_counts_alike_in_every_figure(rehearsal, google):
    """Staff Edit the rehearsal's $2,222.00 pledge to $1,500.00: the
    dashboard's statistics and chart, a report email's figures and its
    Preview, and Financial stewardship all count $1,500.00. The same Family's
    live Edit ($3,000.00) counts in Production's figures only, and Back to
    review puts the Family's answer back everywhere."""
    found = rehearsal
    family = str(found.sent.family_id)
    assert rehearsal_figures(found, found.scope) == dict.fromkeys(
        ("statistics", "financial", "chart", "email"), 222200
    )
    act(found, "pledge", "edit", "to_enter_by_hand", **EDIT)
    # Numbered after the Testing Edit, so the Family's latest Edit row is
    # the live one.
    live_edit(found)
    assert rehearsal_figures(found, found.scope) == dict.fromkeys(
        ("statistics", "financial", "chart", "email"), 150000
    )
    # The Edit is the Testing response's, from that response on, with the
    # Reviewer's frequency: never the live Edit numbered after it.
    assert fact_edits(found.scope) == [
        {
            "family_id": family,
            "from_sequence": found.sent.campaign_sequence,
            "annual_pledge": "1500.00",
            "frequency": "quarterly",
        }
    ]
    with task_login(ServiceRole.WORKER, exact=True, reconnect=True):
        (edit,) = scoped_pledge_edits(found.scope).values()
    assert edit.annual_pledge == Decimal("1500.00")

    # Production's figures count the live Edit alone, and the scoped twins
    # read live pledges exactly as the originals do.
    live = ResponseScope(found.campaign_id)
    assert statistics_and_financial(found, live) == (300000, 300000)
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT stewardship_fact_pledge_edits_v1(%s)::text", [found.campaign_id]
        )
        original = json.loads(cursor.fetchone()[0])
        cursor.execute(
            "SELECT to_jsonb(e)::text FROM stewardship_pledge_edits_in_force_v1(%s) e",
            [found.campaign_id],
        )
        in_force = cursor.fetchall()
        cursor.execute(
            "SELECT to_jsonb(e)::text FROM "
            "stewardship_pledge_edits_in_force_v2(%s,'live',NULL) e",
            [found.campaign_id],
        )
        assert cursor.fetchall() == in_force
    assert fact_edits(live) == original
    assert [row["annual_pledge"] for row in original] == ["3000.00"]
    assert original[0]["from_sequence"] == found.twin.submission.campaign_sequence

    # A report email's Preview, the morning after the answer, shows the same
    # total.
    zone = ZoneInfo(found.harness.campaign.active_configuration.timezone)
    after = found.sent.submitted_at.astimezone(zone).date() + timedelta(days=1)
    with campaign_clock(datetime.combine(after, time(10), zone)):
        preview = render_row(found.browser, full_report(found.harness))
    assert preview.status_code == 200, preview.content[:400]
    body = unescape(preview.content.decode())
    assert re.search(r"\$1,500(\.00)?\b", body), body
    assert not re.search(r"\$(2,222|3,000)(\.00)?\b", body)

    # The dashboard's export keeps the same Summary and days in its capture.
    request = web(
        lambda: create_testing_export(
            found.harness.service.store,
            found.admin.identity,
            scope=found.scope,
            population="current",
            format="csv",
            browser_timezone="America/New_York",
            request_key=uuid4(),
        )
    )
    captured = ParticipationExportSnapshot.objects.get(request=request).document
    assert captured["days"][-1]["pledge_total"] == "1500.00"
    summary = ParticipationSummary.from_document(captured).population
    assert [
        cents(value) for label, value, _ in summary if label == "Annual pledges"
    ] == [150000]

    act(found, "pledge", "back_to_review", "to_review")
    assert rehearsal_figures(found, found.scope) == dict.fromkeys(
        ("statistics", "financial", "chart", "email"), 222200
    )
    assert fact_edits(found.scope) == []


def test_another_rehearsals_edit_is_not_counted(rehearsal):
    """An earlier rehearsal's Edit, waiting for its cleanup, is not counted in
    the next rehearsal's figures, and is still its own rehearsal's."""
    found = rehearsal
    act(found, "pledge", "edit", "to_enter_by_hand", **EDIT)
    earlier = found.scope
    end_rehearsal(found.harness, again=True)
    found.scope = counted_now(found.campaign_id)
    assert found.scope.rehearsal_epoch_id != earlier.rehearsal_epoch_id
    found.sent = answer(
        found.harness, "2,222.00", "Please call us", attend=False, serve=False
    )
    assert rehearsal_figures(found, found.scope) == dict.fromkeys(
        ("statistics", "financial", "chart", "email"), 222200
    )
    assert fact_edits(found.scope) == []
    assert [row["annual_pledge"] for row in fact_edits(earlier)] == ["1500.00"]
    assert statistics_and_financial(found, earlier) == (150000, 150000)


def test_only_the_web_and_worker_logins_read_the_scoped_edits(rehearsal):
    """The twins keep their originals' login check (the fact twin also
    admits web, which draws the Testing chart and Preview): the scheduler
    has no grant, and a login that is granted EXECUTE but is neither is
    refused by the body."""
    found = rehearsal
    scope = found.scope
    arguments = [scope.campaign_id, scope.response_mode, scope.rehearsal_epoch_id]
    for function in (EDITS, FACT_EDITS):
        call = f"SELECT {function.split('(')[0]}(%s,%s,%s)"
        for role in (ServiceRole.WEB, ServiceRole.WORKER):
            with (
                task_login(role, exact=True, reconnect=True),
                connection.cursor() as cursor,
            ):
                cursor.execute(call, arguments)
        with (
            task_login(ServiceRole.SCHEDULER, exact=True, reconnect=True),
            pytest.raises(DatabaseError, match="denied"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(call, arguments)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE ROLE pk_t3173_probe NOINHERIT")
        cursor.execute("GRANT USAGE ON SCHEMA public TO pk_t3173_probe")
        for function in (EDITS, FACT_EDITS):
            cursor.execute(f"GRANT EXECUTE ON FUNCTION {function} TO pk_t3173_probe")
        cursor.execute("SET LOCAL SESSION AUTHORIZATION pk_t3173_probe")
        for function in (EDITS, FACT_EDITS):
            with (
                pytest.raises(DatabaseError, match="Only the web"),
                transaction.atomic(),
            ):
                cursor.execute(f"SELECT {function.split('(')[0]}(%s,%s,%s)", arguments)
        transaction.set_rollback(True)


# Where a plpgsql body in these frozen files ends.
END = "\nEND $$;"


def original_as_twin(name):
    """The original definer's body (0184's or 0185's) under the twin's name
    and arguments, as a stale install would have it: unscoped."""
    source = {
        "stewardship_pledge_edits_in_force_v2": (
            "0184_statistics_in_force.sql",
            "stewardship_pledge_edits_in_force_v1",
        ),
        "stewardship_fact_pledge_edits_v2": (
            "0185_series_in_force.sql",
            "stewardship_fact_pledge_edits_v1",
        ),
    }[name]
    text = (FROZEN.parent / source[0]).read_text(encoding="utf-8")
    start = text.index(f"CREATE FUNCTION public.{source[1]}(")
    body = text[start : text.index(END, start) + len(END)].replace(
        f"CREATE FUNCTION public.{source[1]}(campaign_uuid uuid)",
        f"CREATE OR REPLACE FUNCTION public.{name}(campaign_uuid uuid, "
        "answers_mode text, answers_epoch uuid)",
    )
    return f"{body}\nALTER FUNCTION public.{name}(uuid,text,uuid) SECURITY DEFINER"


def unscoped_edit_row():
    """The fact twin with 0185's lookup of the Family's latest Edit row,
    whatever answers it was made on."""
    start = TEXT.index("CREATE FUNCTION public.stewardship_fact_pledge_edits_v2(")
    body = TEXT[start : TEXT.index(END, start) + len(END)]
    scoped = (
        "            JOIN public.stewardship_submission s ON s.id=r.submission_id\n"
        "                AND s.mode=answers_mode AND s.rehearsal_epoch_id "
        "IS NOT DISTINCT FROM answers_epoch\n"
    )
    assert scoped in body
    body = body.replace(scoped, "").replace("CREATE ", "CREATE OR REPLACE ", 1)
    return f"{body}\nALTER FUNCTION {FACT_EDITS} SECURITY DEFINER"


STALE = {
    "edits missing": (f"DROP FUNCTION {EDITS}", "not installed as declared"),
    "fact edits missing": (f"DROP FUNCTION {FACT_EDITS}", "not installed as declared"),
    "edits as 0184": (
        original_as_twin("stewardship_pledge_edits_in_force_v2"),
        "not installed as declared",
    ),
    "fact edits as 0185": (
        original_as_twin("stewardship_fact_pledge_edits_v2"),
        "not installed as declared",
    ),
    # Made when the test runs, from the file as it is.
    "unscoped edit row": (unscoped_edit_row, "not installed as declared"),
    "invoker": (f"ALTER FUNCTION {EDITS} SECURITY INVOKER", "not installed"),
    "fact invoker": (f"ALTER FUNCTION {FACT_EDITS} SECURITY INVOKER", "not installed"),
    "search path": (
        f"ALTER FUNCTION {FACT_EDITS} SET search_path TO public",
        "not installed",
    ),
    "owner": (f"ALTER FUNCTION {EDITS} OWNER TO pk_t3173_other", "not installed"),
    "public": (
        f"GRANT EXECUTE ON FUNCTION {FACT_EDITS} TO PUBLIC",
        "unexpected grants",
    ),
    "granted": (
        f"GRANT EXECUTE ON FUNCTION {EDITS} TO pk_t3173_other",
        "unexpected grants",
    ),
}


@pytest.mark.parametrize("stale", STALE)
def test_migration_0239_self_check_refuses_a_stale_install(db, stale):
    """0239's DO block passes on the installed schema (its twins without the
    grants database-grants adds later) and refuses each twin missing, with
    its original's unscoped body, without its rights, settings or owner, and
    with a grant."""
    check = TEXT[TEXT.index("DO $check$") :]
    statement, message = STALE[stale]
    statement = statement() if callable(statement) else statement
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL check_function_bodies = false")
        for function in (EDITS, FACT_EDITS):
            cursor.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC")
            cursor.execute(
                "SELECT string_agg(DISTINCT a.grantee::regrole::text, ',') "
                "FROM pg_proc p CROSS JOIN LATERAL aclexplode(p.proacl) a "
                "WHERE p.oid=%s::regprocedure AND a.grantee<>p.proowner",
                [function],
            )
            (granted,) = cursor.fetchone()
            for role in (granted or "").split(","):
                if role:
                    cursor.execute(f"REVOKE ALL ON FUNCTION {function} FROM {role}")
        cursor.execute(check)
        cursor.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE "
            "rolname='pk_t3173_other') THEN CREATE ROLE pk_t3173_other; END IF; END $$"
        )
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0239.*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
