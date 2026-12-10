"""The parish-wide totals of giving no current Family holds (#2922)."""

from datetime import date
from uuid import uuid4

import pytest

from parishkit.stewardship.reports.money import MoneyAmount
from parishkit.stewardship.reports.unattributed_giving import (
    read_unattributed_giving,
    summarize,
)
from parishkit.stewardship.source.canonical import InvalidSourcePayload
from parishkit.stewardship.source.giving import unattributed_payload
from parishkit.stewardship.source.snapshots import stage_entities
from parishkit.stewardship.source.windows import GivingPeriod

PERIOD = GivingPeriod(date(2025, 7, 1), date(2026, 6, 30), (9, 12))


def record(kind="pledge", fund=9, amount="100.00", day="2025-09-01", **changes):
    """One stored payload, as the giving load makes it."""
    return {
        **unattributed_payload(
            kind=kind,
            fund=fund,
            amount=amount,
            day=date.fromisoformat(day),
            reason=changes.pop("reason", "anonymous"),
        ),
        **changes,
    }


def test_each_kind_is_totalled_overall_and_per_fund_with_its_breakdown():
    """The line's amount, its anonymous and no-longer-listed parts and their
    record counts, overall and for every fund in the period, zero included."""
    totals = summarize(
        [
            record(amount="100.00"),
            record(amount="250.50", reason="unlisted"),
            record(fund=12, amount="-20.00"),
            record("contribution", amount="40.25", day="2026-01-15"),
            record("contribution", fund=12, amount="9.75", reason="unlisted"),
        ],
        PERIOD,
    )
    pledges = totals.pledge.overall
    assert pledges.total == MoneyAmount(33050)
    assert pledges.anonymous == MoneyAmount(8000)
    assert pledges.unlisted == MoneyAmount(25050)
    assert pledges.records == {"anonymous": 2, "unlisted": 1}
    assert pledges.record_count == 3
    assert list(totals.pledge.funds) == ["9", "12"]
    assert totals.pledge.funds["9"].total == MoneyAmount(35050)
    assert totals.pledge.funds["12"].anonymous == MoneyAmount(-2000)
    contributions = totals.contribution
    assert contributions.overall.total == MoneyAmount(5000)
    assert contributions.funds["9"].unlisted == MoneyAmount(0)
    assert contributions.funds["12"].unlisted == MoneyAmount(975)
    assert totals.snapshot_id is None


def test_records_outside_the_period_or_its_funds_are_left_out():
    """The same inclusive dates and funds as the Family figure beside it."""
    totals = summarize(
        [
            record(day="2025-07-01"),
            record(day="2026-06-30"),
            record(day="2025-06-30"),
            record(day="2026-07-01"),
            record(fund=10),
        ],
        PERIOD,
    )
    assert totals.pledge.overall.record_count == 2
    assert totals.contribution.overall.total == MoneyAmount(0)


def test_the_giving_date_ends_contributions_but_not_pledges():
    """Contributions after the snapshot's giving date were never read."""
    totals = summarize(
        [
            record("contribution", day="2025-10-01"),
            record("contribution", day="2025-10-02"),
            record("pledge", day="2026-01-01"),
        ],
        PERIOD,
        through=date(2025, 10, 1),
    )
    assert totals.contribution.overall.record_count == 1
    assert totals.pledge.overall.record_count == 1


def test_no_records_total_zero_for_every_fund():
    """An observed empty collection is zero, not unavailable."""
    totals = summarize([], PERIOD)
    for kind in (totals.pledge, totals.contribution):
        assert kind.overall.total == MoneyAmount(0)
        assert kind.overall.record_count == 0
        assert set(kind.funds) == {"9", "12"}


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "gift"},
        {"reason": "lost"},
        {"fund_key": "09"},
        {"fund_key": 9},
        {"amount": "1.5"},
        {"amount": 100},
        {"effective_date": "2025-9-01"},
        {"family_key": "1"},
    ],
)
def test_a_malformed_record_is_refused_not_skipped(changes):
    """A total quietly missing a record would read as a smaller total."""
    with pytest.raises(ValueError):
        summarize([record(**changes)], PERIOD)


def test_a_trusted_period_and_date_are_required():
    """Arbitrary windows are refused before anything is read."""
    with pytest.raises(TypeError):
        summarize([], {"start": "2025-07-01"})
    with pytest.raises(TypeError):
        summarize([], PERIOD, through="2025-10-01")
    with pytest.raises(TypeError):
        read_unattributed_giving(PERIOD, through="2025-10-01")


@pytest.mark.parametrize(
    "changes",
    [{"kind": "gift"}, {"reason": "lost"}, {"fund_key": ""}, {"kind": None}],
)
def test_staging_refuses_an_unattributed_record_outside_its_vocabulary(changes):
    """Staging checks the stored columns before any database work."""
    with pytest.raises(InvalidSourcePayload):
        stage_entities(
            uuid4(),
            None,
            kind="unattributed",
            entities={"pledge:1": record(**changes)},
            admit=None,
        )
