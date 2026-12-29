"""A commitment period may start before, during or after its campaign (#3256).

Frozen migration 0241 (``schema/migrations/0241_commitment_overlap.sql``)
takes the overlap rule out of the guard on stored campaigns. The guard's
tests store the case it was made for, a campaign of 2027-01-05 to
2027-02-07 that pledges for calendar 2027, and the other tests put a period
around the fixture campaign (2054-10-01 to 2054-10-31) and read what each
money reader makes of giving dated in a period that has already begun: the
Family form, the Financial report and the pledge refresh checks.
"""

from dataclasses import asdict
from decimal import Decimal
from pathlib import Path

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.responses.source_inputs import load_financial_inputs

from ..campaign_factory import campaign, financial, schedule
from ..financial_factory import configuration, record
from ..test_financial_answers import CHECK, OPTIONS
from . import test_financial_source_postgresql as source
from .response_builders import activate_response_service, load_form
from .role_grants import web_login
from .test_campaign_postgresql import initialized, raw_campaign_snapshot
from .test_financial_report_postgresql import pledge, report
from .test_pledge_refresh_postgresql import ANSWER, checks, refresh
from .test_pledge_review_postgresql import admin, decide
from .test_strict_phase_order_postgresql import Rollback, body

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = MIGRATIONS / "0241_commitment_overlap.sql"
GUARD = "stewardship_campaign_projection_v1"


def calendar_campaign(start, end):
    """The winter campaign, comparing with 2026, with this commitment period."""
    return campaign(
        start_date="2027-01-05",
        end_date="2027-02-07",
        modules=["financial"],
        financial=financial(start=start, end=end),
    )


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param("2027-01-01", "2027-12-31", id="before-the-campaign"),
        pytest.param("2027-01-15", "2028-01-14", id="during-it"),
        pytest.param("2027-02-08", "2028-02-07", id="after-it"),
    ],
)
def test_the_database_admits_a_period_around_its_campaign(tmp_path, start, end):
    """The guard compares no dates, with no overlap answer stored, and still
    places the campaign's schedules."""
    _, root, _ = initialized(tmp_path)
    row = calendar_campaign(start, end)
    with transaction.atomic():
        raw_campaign_snapshot(root, row, [schedule(row["id"], date="2027-01-05")])


def test_the_database_still_requires_a_whole_year(tmp_path):
    """The one-year rule stays for an overlapping period."""
    _, root, _ = initialized(tmp_path)
    with (
        pytest.raises(IntegrityError, match="Invalid financial period"),
        transaction.atomic(),
    ):
        raw_campaign_snapshot(root, calendar_campaign("2027-01-01", "2028-01-01"), [])


def test_the_closing_check_refuses_the_earlier_guard():
    """0241's DO block passes as installed, and refuses 0161's body, a guard
    made a definer and a table whose trigger is gone."""
    text = FROZEN.read_text(encoding="utf-8")
    captured = text[
        text.index("SELECT set_config(") : text.index("CREATE OR REPLACE FUNCTION")
    ]
    check = text[text.index("DO $check$") :]
    with pytest.raises(Rollback), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(captured)
        cursor.execute(check)
        raise Rollback
    for statement, words in (
        (body(GUARD, MIGRATIONS / "0161_report_conversion.sql"), "still compares"),
        (f"ALTER FUNCTION public.{GUARD}() SECURITY DEFINER", "grants or settings"),
        (
            f"DROP TRIGGER {GUARD} ON public.stewardship_schedule_revision",
            "not on its tables",
        ),
    ):
        with (
            pytest.raises(DatabaseError, match=f"Migration 0241.*{words}"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(captured)
            cursor.execute(statement)
            cursor.execute(check)


def configured(monkeypatch, **periods):
    """Give the financial fixture's campaign these period dates; pledges and
    the comparison are both on fund 9."""
    values = configuration()
    values["financial"] |= periods
    monkeypatch.setattr(source, "configuration", lambda: values)


def test_giving_in_a_period_already_begun_never_joins_the_comparison(
    response_service, monkeypatch
):
    """Once the commitment period had begun, a refresh before #4211 stored
    gifts dated in it beside the comparison period's (here 2025's beside
    2024's, all before the giving read's own day, so no cutoff hides them);
    pledges still come for both. They are in neither
    of the comparison's figures: the Family's giving history and the
    Financial report's pledged and contributed amounts stay 2024's."""
    configured(
        monkeypatch,
        start="2025-01-01",
        end="2025-12-31",
        comparison_start="2024-01-01",
        comparison_end="2024-12-31",
    )
    harness = response_service
    snapshot, values = source.financial_source(
        harness,
        options=map(asdict, OPTIONS),
        empty=True,
        extra_pledges={
            "401": record("1200.00", effective_date="2024-01-01"),
            "402": record("700.00", effective_date="2025-01-01"),
        },
        extra_contributions={
            "403": record("100.00", effective_date="2024-12-31"),
            "404": record("50.00", effective_date="2025-01-01"),
        },
    )
    with web_login(), work_transaction():
        inputs = load_financial_inputs(
            snapshot.pk, 1, configuration=values, campaign_id=harness.campaign.pk
        )
    assert inputs.pledge.canonical == "1200.00"
    assert inputs.contributions.canonical == "100.00"
    harness = activate_response_service(harness)
    with web_login():
        form = load_form(harness)
        assert form["financial"]["year_label"] == "2025"
        assert form["financial"]["comparison"]["years"] == "2024"
        submission = pledge(harness, form, shares={CHECK: ""})
    # The pledge is judged against the period's own pledge in ParishSoft.
    submission.refresh_from_db()
    assert submission.upcoming_pledge == Decimal("700.00")
    (row,) = report(harness)["rows"]
    assert row["source_pledge"].display == "$1,200.00"
    assert row["source_contributions"].display == "$100.00"


@pytest.mark.parametrize(
    ("start", "end"),
    [
        pytest.param("2054-09-01", "2055-08-31", id="before-the-campaign"),
        pytest.param("2054-10-15", "2055-10-14", id="during-it"),
        pytest.param("2055-01-01", "2055-12-31", id="after-it"),
    ],
)
def test_a_pledge_is_confirmed_whenever_the_period_starts(
    response_service, monkeypatch, start, end
):
    """An entered pledge is Confirmed by ParishSoft's pledges dated inside
    the period and never by the comparison's: a first refresh that holds
    only 2026's leaves it, and one holding the Family's amount confirms it."""
    configured(monkeypatch, start=start, end=end)
    harness = response_service
    source.financial_source(harness, options=map(asdict, OPTIONS))
    harness = activate_response_service(harness)
    with web_login():
        submission = pledge(harness, load_form(harness), shares={CHECK: ""})
    # ParishSoft's own amount at the answer is the period's, not 2026's.
    submission.refresh_from_db()
    assert submission.upcoming_pledge == Decimal("0.00")
    for action in ("accept", "entered_by_hand"):
        decide(harness, admin(), action, [submission])
    refresh(harness)
    assert Decimal(ANSWER) not in [amount for _, amount in checks()]
    refresh(harness, ANSWER)
    assert checks()[-1] == ("confirmed", Decimal(ANSWER))
