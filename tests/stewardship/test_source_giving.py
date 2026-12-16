"""Financial imports retain only configured periods and never guess ownership."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from parishsoft_samples import page
from test_parishsoft_source import initialized

from parishkit.parishsoft_pagination import ShiftedSourceScan
from parishkit.stewardship.source.canonical import (
    InvalidSourcePayload,
    SourceReferenceSkew,
)
from parishkit.stewardship.source.corpus import normalize_core
from parishkit.stewardship.source.giving import _amount, load_giving
from parishkit.stewardship.source.windows import GivingPeriod, RefreshWindow

from .source_samples import TODAY, contribution, pledge, source, window


def read(
    tmp_path,
    pledges=(),
    contributions=(),
    *,
    selected=None,
    data=None,
    reached=1,
    **options,
):
    """Exercise real coherent paging/decimal decoding through a synthetic Session.

    ``reached`` stands in for how many organizations the key reaches (the
    real validation answers one here).
    """
    client = initialized(tmp_path, [page(list(pledges)), page(list(contributions))])
    assert client.organizations_reached == 1
    client.organizations_reached = reached
    result = load_giving(
        client,
        corpus=normalize_core(source() if data is None else data, as_of=TODAY),
        window=window() if selected is None else selected,
        as_of=TODAY,
        **options,
    )
    return result, client


def test_effective_pledge_date_and_bounded_contribution_query(tmp_path):
    """A November commitment for January remains included with exact cents."""
    result, client = read(tmp_path, [pledge()], [contribution()])
    assert result.pledges["1"] == {
        "schema_version": 1,
        "family_key": "1",
        "fund_key": "9",
        "amount": "1200.00",
        "effective_date": "2026-01-01",
    }
    assert result.contributions["1"]["amount"] == "100.25"
    assert result.anonymous_pledges == result.anonymous_contributions == 0
    pledge_query = client.session.calls[1][2]["params"]
    assert pledge_query == {
        "OrganizationID": 5,
        "FundID": 9,
        "PageSize": 500,
        "PageNumber": 1,
    }
    query = client.session.calls[2][2]["params"]
    assert query["StartDate"] == "2026-01-01" and query["EndDate"] == TODAY.isoformat()
    assert not client.config.cache_dir.exists()


def test_no_financial_window_reads_no_detail(tmp_path):
    """Archived/nonfinancial campaigns cannot expand a source refresh into history."""
    result, client = read(tmp_path, selected=RefreshWindow(None, ()))
    assert not result.pledges and not result.contributions
    assert len(client.session.calls) == 1


def test_future_period_reads_pledges_but_no_future_contributions(tmp_path):
    """Upcoming commitments exist before their giving period begins."""
    result, client = read(
        tmp_path, [pledge(pledgeStartDate="2027-01-01")], selected=window(year=2027)
    )
    assert len(result.pledges) == 1 and not result.contributions
    assert len(client.session.calls) == 2


def test_a_period_already_begun_adds_its_own_giving_only(tmp_path):
    """A commitment period that began before the campaign (#3256) has gifts of
    its own by then: both periods are read, each gift is kept once with its
    date, and the form's totals count the comparison period's alone."""
    from parishkit.stewardship.responses.financial_inputs import family_total

    commitment = GivingPeriod(date(2026, 8, 1), date(2027, 7, 31), (9,))
    comparison = GivingPeriod(date(2025, 8, 1), date(2026, 7, 31), (9,))
    client = initialized(
        tmp_path,
        [
            page(
                [
                    pledge(1, pledgeStartDate="2025-08-01"),
                    pledge(2, pledgeStartDate="2026-08-01", currentPledgeAmount=1500),
                ]
            ),
            page(
                [contribution(1, contributionDate="2026-08-20", contributionAmount=40)]
            ),
            page([contribution(2, contributionDate="2026-07-15")]),
        ],
    )
    result = load_giving(
        client,
        corpus=normalize_core(source(), as_of=TODAY),
        window=RefreshWindow(uuid4(), (commitment, comparison)),
        as_of=TODAY,
    )
    asked = [call[2]["params"] for call in client.session.calls[2:]]
    assert [(row["StartDate"], row["EndDate"]) for row in asked] == [
        ("2026-08-01", TODAY.isoformat()),
        ("2025-08-01", "2026-07-31"),
    ]
    assert len(result.pledges) == len(result.contributions) == 2
    totals = [
        family_total(rows.values(), period, family_duid=1, through_date=TODAY).canonical
        for rows in (result.pledges, result.contributions)
        for period in (comparison, commitment)
    ]
    assert totals == ["1200.00", "1500.00", "100.25", "40.00"]


@pytest.mark.parametrize("amount", [1200, None, "legacy", 1.001])
def test_out_of_period_pledge_history_is_never_returned_for_staging(tmp_path, amount):
    """Selected fund history is transient and never widens the retained window."""
    result, _ = read(
        tmp_path,
        [
            pledge(),
            pledge(
                2,
                pledgeStartDate="2022-01-01",
                familyID=999,
                currentPledgeAmount=amount,
            ),
        ],
    )
    assert set(result.pledges) == {"1"}
    assert "999" not in str(result)


def test_explicit_anonymous_and_member_attributed_records(tmp_path):
    """Anonymous amounts are count-only evidence, not assigned to a guessed Family."""
    result, _ = read(
        tmp_path,
        [pledge(familyID=0), pledge(2, familyID=None, memberID=3)],
        [contribution(familyId=None, memberId=None)],
    )
    assert result.anonymous_pledges == result.anonymous_contributions == 1
    assert set(result.pledges) == {"2"} and result.pledges["2"]["family_key"] == "1"
    assert not result.contributions


@pytest.mark.parametrize(
    "changes",
    [
        {"familyID": True},
        {"familyID": "11"},
        {"familyID": 2, "memberID": 3},
        {"fundID": 10},
        {"organizationID": 6},
        {"pledgeStartDate": None},
        {"currentPledgeAmount": None},
        {"currentPledgeAmount": 1.001},
    ],
)
def test_invalid_pledge_does_not_become_verified_zero(tmp_path, changes):
    """Any in-scope validation failure invalidates the complete giving load."""
    with pytest.raises(InvalidSourcePayload):
        read(tmp_path, [pledge(**changes)])


@pytest.mark.parametrize("changes", [{"familyID": 999}, {"memberID": 999}])
def test_dangling_pledge_reference_is_a_retryable_skew(tmp_path, changes):
    """With a key that reaches several organizations, a gift naming a record
    the earlier reads never saw still fails the load, as a shifted scan the
    worker retries (#387, #1554), not as invalid data."""
    with pytest.raises(SourceReferenceSkew, match="no retained") as raised:
        read(tmp_path, [pledge(**changes)], reached=2)
    assert (raised.value.check, raised.value.collection) == (
        "dangling_reference",
        "pledges",
    )
    # It names the gift to look up in ParishSoft, by kind and ID (#2911).
    assert raised.value.record == ("pledge", 1)


@pytest.mark.parametrize(
    "pledge_changes,contribution_changes",
    [
        # A Family ParishSoft no longer lists, on each kind.
        ({"familyID": 999}, {"familyId": 999, "memberId": None}),
        # A Member it no longer lists, naming no Family.
        ({"familyID": None, "memberID": 999}, {"familyId": None, "memberId": 999}),
    ],
)
def test_one_organization_leaves_unlisted_owners_out_and_counts_them(
    tmp_path, pledge_changes, contribution_changes
):
    """#2921: under a key that reaches one organization, an in-period record
    naming a Member or Family the load does not hold is left out of the
    totals and described; the other records count as before, and anonymous
    giving is counted apart."""
    result, _ = read(
        tmp_path,
        [pledge(), pledge(7, **pledge_changes)],
        [
            contribution(),
            contribution(8, **contribution_changes),
            contribution(9, familyId=None, memberId=None),
        ],
    )
    assert set(result.pledges) == {"1"} and set(result.contributions) == {"1"}
    assert result.pledges["1"]["family_key"] == "1"
    assert [record["id"] for record in result.unlisted_pledges] == [7]
    assert [record["id"] for record in result.unlisted_contributions] == [8]
    assert result.anonymous_pledges == 0 and result.anonymous_contributions == 1
    assert "999" not in str(result.pledges) + str(result.contributions)


def test_unlisted_member_beside_a_listed_family_stays_that_familys(tmp_path):
    """#2921: a record naming a listed Family and a Member ParishSoft no
    longer lists is the Family's gift (the record's Family DUID is the
    household), so it stays in that Family's totals and is not listed as
    attached to no Family."""
    result, _ = read(
        tmp_path,
        [pledge(7, memberID=999)],
        [contribution(8, memberId=999)],
    )
    assert result.pledges["7"]["family_key"] == "1"
    assert result.contributions["8"]["family_key"] == "1"
    assert result.unlisted_pledges == () and result.unlisted_contributions == ()


def test_unlisted_member_beside_a_listed_family_fails_with_several(tmp_path):
    """With several organizations reached the same record still fails."""
    with pytest.raises(SourceReferenceSkew, match="no retained Member"):
        read(tmp_path, [pledge(memberID=999)], reached=2)


def test_unlisted_owners_are_described_in_record_order(tmp_path):
    """Every left-out record comes back, by record id, as staff and the
    operator can find it: date, fund, the DUIDs it names, and a
    contribution's amount (the evidence caps how many it keeps)."""
    result, _ = read(
        tmp_path,
        [pledge(5, familyID=None, memberID=999)],
        contributions=[
            contribution(identifier, familyId=900 + identifier, memberId=None)
            for identifier in (30, 4, 17)
        ],
    )
    assert not result.contributions and not result.pledges
    assert [record["id"] for record in result.unlisted_contributions] == [4, 17, 30]
    assert result.unlisted_contributions[0] == {
        "id": 4,
        "date": "2026-08-01",
        "fund": 9,
        "fund_name": "Offertory",
        "family": 904,
        "member": None,
        "amount": "100.25",
    }
    assert result.unlisted_pledges == (
        {
            "id": 5,
            "date": "2026-01-01",
            "fund": 9,
            "fund_name": "Offertory",
            "family": None,
            "member": 999,
        },
    )


def test_unlisted_owner_out_of_period_is_neither_counted_nor_recorded(tmp_path):
    """History outside the selected periods is skipped before ownership."""
    result, _ = read(tmp_path, [pledge(2, familyID=999, pledgeStartDate="2022-01-01")])
    assert not result.pledges and result.unlisted_pledges == ()


def test_anonymous_and_unlisted_giving_is_kept_whole_as_unattributed(tmp_path):
    """#2922: every in-period record no current Family holds comes back in
    ``unattributed``, keyed by kind and record id, with its fund, exact
    amount, date and reason and no Family key or DUID; Family-linked giving
    and out-of-period history do not."""
    result, _ = read(
        tmp_path,
        [
            pledge(),
            pledge(2, familyID=0, memberID=None, currentPledgeAmount=600),
            pledge(3, familyID=999),
            pledge(4, familyID=None, pledgeStartDate="2022-01-01"),
        ],
        [
            contribution(),
            contribution(2, familyId=None, memberId=None, contributionAmount=-5),
            contribution(3, familyId=None, memberId=999),
        ],
    )
    assert result.unattributed == {
        "pledge:2": {
            "kind": "pledge",
            "fund_key": "9",
            "amount": "600.00",
            "effective_date": "2026-01-01",
            "reason": "anonymous",
        },
        "pledge:3": {
            "kind": "pledge",
            "fund_key": "9",
            "amount": "1200.00",
            "effective_date": "2026-01-01",
            "reason": "unlisted",
        },
        "contribution:2": {
            "kind": "contribution",
            "fund_key": "9",
            "amount": "-5.00",
            "effective_date": "2026-08-01",
            "reason": "anonymous",
        },
        "contribution:3": {
            "kind": "contribution",
            "fund_key": "9",
            "amount": "100.25",
            "effective_date": "2026-08-01",
            "reason": "unlisted",
        },
    }
    # The Family totals and the earlier evidence are unchanged.
    assert set(result.pledges) == {"1"} and set(result.contributions) == {"1"}
    assert result.anonymous_pledges == result.anonymous_contributions == 1
    assert [record["id"] for record in result.unlisted_pledges] == [3]
    assert "999" not in str(result.unattributed)


def test_unattributed_giving_is_not_capped_like_the_evidence(tmp_path):
    """Every unlisted record is kept, however many there are."""
    result, _ = read(
        tmp_path,
        contributions=[
            contribution(identifier, familyId=999, memberId=None)
            for identifier in range(1, 31)
        ],
    )
    assert len(result.unattributed) == len(result.unlisted_contributions) == 30
    assert {value["reason"] for value in result.unattributed.values()} == {"unlisted"}


def test_overlapping_periods_keep_one_unattributed_record(tmp_path):
    """An overlap that repeats an anonymous gift stores it once."""
    selected = window()
    selected = RefreshWindow(selected.campaign_id, selected.periods * 2)
    anonymous = contribution(familyId=None, memberId=None)
    client = initialized(tmp_path, [page([]), page([anonymous]), page([anonymous])])
    result = load_giving(
        client,
        corpus=normalize_core(source(), as_of=TODAY),
        window=selected,
        as_of=TODAY,
    )
    assert list(result.unattributed) == ["contribution:1"]
    assert result.anonymous_contributions == 1


def test_family_and_member_disagreeing_still_fail_with_one_organization(tmp_path):
    """#2921 leaves the disagreement check unchanged: both are listed, and
    they name different Families."""
    with pytest.raises(InvalidSourcePayload, match="disagree"):
        read(tmp_path, [pledge(familyID=2, memberID=3)])


@pytest.mark.parametrize("reached", [None, 0, 2, 3])
def test_unknown_reach_or_several_organizations_keep_failing(tmp_path, reached):
    """Only a key proven to reach exactly one organization tolerates an
    unlisted owner; an unvalidated count fails closed as before."""
    with pytest.raises(SourceReferenceSkew, match="no retained Family"):
        read(
            tmp_path,
            contributions=[contribution(familyId=999, memberId=None)],
            reached=reached,
        )


def test_giving_uses_duids_even_when_another_local_family_id_collides(tmp_path):
    """Match shared ParishKit linkage without mixing independent identifier spaces."""
    data = source()
    data.families[2]["familyID"] = 1
    result, _ = read(tmp_path, [pledge()], [contribution()], data=data)
    assert result.pledges["1"]["family_key"] == "1"
    assert result.contributions["1"]["family_key"] == "1"


@pytest.mark.parametrize("kind", ["pledge", "contribution"])
def test_unknown_duid_cannot_fall_back_to_a_local_family_number(tmp_path, kind):
    """A locally matching ID is not proof of a giving record's Family ownership."""
    options = (
        {"pledges": [pledge(familyID=11)]}
        if kind == "pledge"
        else {"contributions": [contribution(familyId=11, memberId=None)]}
    )
    with pytest.raises(SourceReferenceSkew, match="no retained Family") as raised:
        read(tmp_path, reached=2, **options)
    # Its check, the giving collection and the gift are logged (#2911).
    assert (raised.value.check, raised.value.collection) == (
        "dangling_reference",
        f"{kind}s",
    )
    assert raised.value.record == (kind, 1)


def test_provider_cannot_ignore_contribution_date_bounds(tmp_path):
    """A response outside its explicit date query is not a trustworthy complete set."""
    with pytest.raises(InvalidSourcePayload, match="date query"):
        read(tmp_path, contributions=[contribution(contributionDate="2025-01-01")])


@pytest.mark.parametrize(
    "value",
    [True, 1.2, "1.20", None, Decimal("NaN"), Decimal("1e20"), Decimal("1.001")],
)
def test_amounts_require_exact_finite_cent_values(value):
    """Float/string coercion and rounding cannot alter financial source evidence."""
    with pytest.raises(InvalidSourcePayload):
        _amount(value)


def test_negative_adjustments_and_negative_zero_are_exact():
    """Refunds remain negative while insignificant negative-zero spelling is removed."""
    assert _amount(Decimal("-12.30")) == "-12.30"
    assert _amount(Decimal("-0.000")) == "0.00"


def test_missing_selected_fund_fails_before_any_detail_read(tmp_path):
    """An unavailable selected catalog entry is not evidence of no giving."""
    with pytest.raises(InvalidSourcePayload, match="fund is unavailable"):
        read(tmp_path, selected=window(funds=(10,)))


def test_overlapping_periods_deduplicate_unchanged_contributions(tmp_path):
    """An explicitly configured overlap does not double the same provider record."""
    selected = window()
    selected = RefreshWindow(selected.campaign_id, selected.periods * 2)
    client = initialized(
        tmp_path, [page([pledge()]), page([contribution()]), page([contribution()])]
    )
    result = load_giving(
        client,
        corpus=normalize_core(source(), as_of=TODAY),
        window=selected,
        as_of=TODAY,
    )
    assert len(result.pledges) == len(result.contributions) == 1


def test_changed_duplicate_across_period_queries_invalidates_load(tmp_path):
    """A second observation cannot replace the first silently."""
    selected = window()
    selected = RefreshWindow(selected.campaign_id, selected.periods * 2)
    client = initialized(
        tmp_path,
        [
            page([]),
            page([contribution()]),
            page([contribution(contributionAmount=200)]),
        ],
    )
    with pytest.raises(ShiftedSourceScan, match="changed during") as raised:
        load_giving(
            client,
            corpus=normalize_core(source(), as_of=TODAY),
            window=selected,
            as_of=TODAY,
        )
    assert (raised.value.check, raised.value.collection) == (
        "giving_changed",
        "contributions",
    )


@pytest.mark.parametrize(
    "selected",
    [
        RefreshWindow(
            None, (GivingPeriod(date(2026, 1, 1), date(2026, 12, 31), (9,)),)
        ),
        RefreshWindow(
            uuid4(), (GivingPeriod(date(2026, 1, 1), date(2026, 12, 30), (9,)),)
        ),
        RefreshWindow(
            uuid4(), (GivingPeriod(date(2026, 1, 1), date(2026, 12, 31), (True,)),)
        ),
        RefreshWindow(
            uuid4(), (GivingPeriod(date(2026, 1, 1), date(2026, 12, 31), (9, 9)),)
        ),
        RefreshWindow(
            uuid4(), (GivingPeriod(date(2026, 1, 1), date(2026, 12, 31), ()),)
        ),
    ],
)
def test_invalid_internal_window_cannot_issue_financial_queries(tmp_path, selected):
    """Source detail is always bound to validated campaign dates and fund sets."""
    with pytest.raises(InvalidSourcePayload):
        read(tmp_path, selected=selected)
