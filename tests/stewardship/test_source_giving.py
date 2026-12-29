"""Financial imports retain only configured periods and never guess ownership."""

import json
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from parishsoft_samples import page
from test_parishsoft_source import initialized

from parishkit.parishsoft_pagination import ShiftedSourceScan
from parishkit.stewardship.source.canonical import (
    GivingOwnersDisagree,
    InvalidSourcePayload,
    InvalidSourceRecord,
    SourceReferenceSkew,
)
from parishkit.stewardship.source.corpus import normalize_core
from parishkit.stewardship.source.giving import _amount, _naming, load_giving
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


def answering(tmp_path, *, pledges=(), contributions=()):
    """A client that answers each giving question by its fund and dates, as
    ParishSoft does, and the list of the contribution questions it was asked,
    each as its fund, first and last day."""
    client, asked = initialized(tmp_path), []
    # Fractions arrive as decimals, as the client reads them.
    pledges, contributions = (
        json.loads(json.dumps(rows), parse_float=Decimal)
        for rows in (pledges, contributions)
    )

    def answer(endpoint, parameters):
        """The records of the question's fund, and of its dates when it has any."""
        if endpoint == "offering/pledge/list":
            return [row for row in pledges if row["fundID"] == parameters["FundID"]]
        fund, start, end = (
            parameters[name] for name in ("FundId", "StartDate", "EndDate")
        )
        asked.append((fund, start, end))
        return [
            row
            for row in contributions
            if row["fundId"] == fund and start <= row["contributionDate"] <= end
        ]

    client.get_paginated = answer
    return client, asked


def two_funds():
    """The shared source with a second fund, 10."""
    data = source()
    data.funds[10] = data.funds[9] | {"fundId": 10, "name": "Building"}
    return data


def load_on(client, day, selected, data=None):
    """Read the giving of ``selected`` as a refresh of ``day`` does."""
    return load_giving(
        client,
        corpus=normalize_core(source() if data is None else data, as_of=day),
        window=selected,
        as_of=day,
    )


@pytest.mark.parametrize(
    "day", [date(2026, 12, 31), date(2027, 1, 1), date(2027, 1, 2)], ids=str
)
def test_gifts_are_asked_for_the_comparison_period_alone(tmp_path, day):
    """#4211: a commitment period that begins on January 1 adds no question,
    neither on that day (whose two dates would be equal) nor later. Its
    pledges are read as before."""
    client, asked = answering(
        tmp_path,
        pledges=[pledge(1), pledge(2, pledgeStartDate="2027-01-01")],
        contributions=[contribution(1), contribution(2, contributionDate="2027-01-01")],
    )
    result = load_on(client, day, window())
    assert asked == [(9, "2026-01-01", "2026-12-31")]
    assert set(result.pledges) == {"1", "2"}
    assert set(result.contributions) == {"1"}


ODD = [{"contributionAmount": 1.001}, {"contributionAmount": 10**20}, {"familyId": -1}]


@pytest.mark.parametrize("changes", ODD)
def test_an_odd_gift_of_the_commitment_period_stops_no_refresh(tmp_path, changes):
    """#4211: nothing counts such a gift, so it is never asked for."""
    odd = contribution(8, contributionDate="2027-01-01", **changes)
    client, _ = answering(tmp_path, contributions=[contribution(1), odd])
    result = load_on(client, date(2027, 1, 2), window())
    assert set(result.contributions) == {"1"}
    assert not result.unattributed and not result.adjusted


@pytest.mark.parametrize("changes", ODD)
def test_an_odd_gift_of_the_comparison_period_still_does(tmp_path, changes):
    """A gift that figures count is refused and named, also in the new year."""
    odd = contribution(8, contributionDate="2026-12-31", **changes)
    client, _ = answering(tmp_path, contributions=[contribution(1), odd])
    with pytest.raises(InvalidSourceRecord) as raised:
        load_on(client, date(2027, 1, 2), window())
    assert raised.value.record == ("contribution", 8, 9, "2026-12-31")


@pytest.mark.parametrize(
    "start,end",
    [
        pytest.param(date(2026, 7, 1), date(2027, 6, 30), id="overlapping"),
        pytest.param(date(2026, 1, 1), date(2026, 12, 31), id="equal"),
        pytest.param(date(2025, 7, 1), date(2026, 6, 30), id="begun-before"),
    ],
)
def test_a_period_that_overlaps_the_comparison_hides_none_of_its_gifts(
    tmp_path, start, end
):
    """Every gift of the comparison period is read, once, whatever the
    commitment period covers, and none outside it (#4211)."""
    comparison = window().comparison
    client, asked = answering(
        tmp_path,
        contributions=[
            contribution(identifier, contributionDate=day)
            for identifier, day in enumerate(
                ("2025-12-31", "2026-01-01", "2026-08-01", "2026-12-31", "2027-01-01"),
                start=1,
            )
        ],
    )
    selected = RefreshWindow(uuid4(), (GivingPeriod(start, end, (9,)), comparison))
    result = load_on(client, date(2027, 1, 2), selected)
    assert asked == [(9, "2026-01-01", "2026-12-31")]
    assert set(result.contributions) == {"2", "3", "4"}


def test_a_fund_of_the_commitment_period_alone_is_asked_for_pledges_only(tmp_path):
    """The two periods can name different funds: each fund's gifts are asked
    for only when it is one of the comparison period's (#4211)."""
    commitment, comparison = window().periods
    client, asked = answering(
        tmp_path,
        pledges=[pledge(1), pledge(2, fundID=10, pledgeStartDate="2027-01-01")],
        contributions=[contribution(1), contribution(2, fundId=10)],
    )
    selected = RefreshWindow(
        uuid4(), (GivingPeriod(commitment.start, commitment.end, (10,)), comparison)
    )
    result = load_on(client, date(2027, 1, 2), selected, two_funds())
    assert asked == [(9, "2026-01-01", "2026-12-31")]
    assert set(result.pledges) == {"1", "2"}
    assert set(result.contributions) == {"1"}


@pytest.mark.parametrize("kind", ["pledge", "contribution"])
def test_a_record_that_changes_funds_during_the_load_is_a_shifted_read(tmp_path, kind):
    """One record in two funds' answers was moved in between: the whole load
    is retried, and neither answer is chosen silently (#387)."""
    field, record = {
        "pledge": ("fundID", pledge),
        "contribution": ("fundId", contribution),
    }[kind]
    rows = [record(1), record(1, **{field: 10})]
    client, _ = answering(tmp_path, **{f"{kind}s": rows})
    with pytest.raises(ShiftedSourceScan, match="changed during") as raised:
        load_on(client, TODAY, window(funds=(9, 10)), two_funds())
    assert (raised.value.check, raised.value.collection) == (
        "giving_changed",
        f"{kind}s",
    )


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
        {"memberID": -3},
        {"pledgeStartDate": None},
        {"currentPledgeAmount": None},
        {"currentPledgeAmount": "1200"},
        {"currentPledgeAmount": 10**20},
    ],
)
def test_invalid_pledge_does_not_become_verified_zero(tmp_path, changes):
    """Any in-scope validation failure invalidates the complete giving load,
    and names the pledge to correct, by fund and date too (#4166)."""
    with pytest.raises(InvalidSourceRecord) as raised:
        read(tmp_path, [pledge(7, **changes)])
    day = None if "pledgeStartDate" in changes else "2026-01-01"
    assert raised.value.record == ("pledge", 7, 9, day)


@pytest.mark.parametrize(
    "changes,day",
    [
        ({"contributionAmount": 1.001}, "2026-08-01"),
        ({"familyId": True}, "2026-08-01"),
        ({"contributionDate": "PRIVATE"}, None),
    ],
)
def test_an_invalid_contribution_is_refused_and_named(tmp_path, changes, day):
    """Money received has whole cents; a contribution is never rounded (#4166)."""
    with pytest.raises(InvalidSourceRecord) as raised:
        read(tmp_path, contributions=[contribution(8, **changes)])
    assert raised.value.record == ("contribution", 8, 9, day)
    assert "PRIVATE" not in str(raised.value)


@pytest.mark.parametrize(
    "giving",
    [
        {"pledges": [pledge(7, fundID=10)]},
        {"pledges": [pledge(7, organizationID=6)]},
        {"pledges": [pledge(7, organizationID=None)]},
        {"contributions": [contribution(8, fundId=10)]},
        {"contributions": [contribution(8, organizationId=6)]},
        {"contributions": [contribution(8, contributionDate="2025-01-01")]},
    ],
)
def test_an_answer_that_does_not_fit_the_query_names_no_record(tmp_path, giving):
    """The load is refused, but the record may be right: correcting it in
    ParishSoft would not help (#4166)."""
    with pytest.raises(InvalidSourcePayload, match="query") as raised:
        read(tmp_path, **giving)
    assert not isinstance(raised.value, InvalidSourceRecord)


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


@pytest.mark.parametrize("reached", [1, 2])
def test_a_record_stays_with_the_family_it_names_when_its_member_moved(
    tmp_path, reached
):
    """#4166: Member 3 is in Family 2 now. A record naming Family 1 and that
    Member is still Family 1's, however many organizations the key reaches:
    the record's own organization was checked. It is listed; one
    that names only the Member follows the Member and is not odd."""
    data = source()
    data.members[3]["familyDUID"] = 2
    result, _ = read(
        tmp_path,
        [pledge(7, memberID=3), pledge(5, memberID=3), pledge(6)],
        [contribution(8), contribution(9, familyId=None)],
        data=data,
        reached=reached,
    )
    assert {key: row["family_key"] for key, row in result.pledges.items()} == {
        "7": "1",
        "5": "1",
        "6": "1",
    }
    assert result.contributions["8"]["family_key"] == "1"
    assert result.contributions["9"]["family_key"] == "2"
    assert result.adjusted == {
        "member_elsewhere_pledge": (5, 7),
        "member_elsewhere_contribution": (8,),
    }
    assert not result.unattributed


def test_an_unlisted_family_with_a_listed_member_is_not_the_members(tmp_path):
    """The record names a Family that is gone, so no Family gets it (#2921),
    and it is not counted as a moved Member's (#4166)."""
    result, _ = read(tmp_path, [pledge(7, familyID=999, memberID=3)])
    assert not result.pledges and not result.adjusted
    assert [record["id"] for record in result.unlisted_pledges] == [7]


def test_ordinary_giving_lists_no_odd_record(tmp_path):
    """A Member in the named Family and whole cents are not odd (#4166)."""
    result, _ = read(tmp_path, [pledge(memberID=3)], [contribution()])
    assert result.adjusted == {}


def test_a_pledge_with_fractions_of_a_cent_is_rounded_and_confirms(tmp_path):
    """#4166: 12 x 83.333 is stored as $1,000.00, so it equals a Family's
    answer of $1,000.00 and the refresh confirms the entered pledge."""
    from parishkit.stewardship.pipeline import RefreshOutcome, Stage, refresh_outcome
    from parishkit.stewardship.responses.financial_inputs import family_total

    result, _ = read(tmp_path, [pledge(7, currentPledgeAmount=999.996), pledge(8)])
    assert result.pledges["7"]["amount"] == "1000.00"
    assert result.adjusted == {"rounded_pledge": (7,)}
    total = family_total([result.pledges["7"]], window().comparison, family_duid=1)
    assert total.canonical == "1000.00"
    outcome = refresh_outcome(
        Stage.ENTERED_BY_HAND,
        refreshed=Decimal(total.canonical),
        answered_against=Decimal(0),
        carried_forward=Decimal("1000.00"),
        marked_against=Decimal(0),
        full_refreshes_unchanged=1,
        not_seen_after=2,
    )
    assert outcome is RefreshOutcome.CONFIRMED


def moved():
    """The shared source with its one Member, 3, in Family 2, and a second fund."""
    data = two_funds()
    data.members[3]["familyDUID"] = 2
    return data


def owners(record, field, *, wrong, right, first=1):
    """``wrong`` records naming Family 1 and Member 3, who is in Family 2, then
    ``right`` ones naming Family 2, numbered from ``first``."""
    return [
        record(first + index, **{field: 1 if index < wrong else 2})
        for index in range(wrong + right)
    ]


@pytest.mark.parametrize(
    "wrong,right,refused",
    [
        (20, 0, None),  # every one, but too few to be the rule
        (21, 0, (21, 21)),
        (21, 63, None),  # exactly a quarter
        (21, 62, (21, 83)),
    ],
)
def test_a_load_whose_owners_often_disagree_is_refused(tmp_path, wrong, right, refused):
    """#4166: more than 20 records and more than a quarter of those naming
    both a listed Family and a listed Member. Records naming only one of them
    say nothing about it and aren't counted."""
    others = [
        contribution(1000, memberId=None),
        contribution(1001, familyId=None),
        contribution(1002, familyId=999),
        contribution(1003, memberId=999),
        contribution(1004, familyId=None, memberId=None),
    ]
    rows = [*owners(contribution, "familyId", wrong=wrong, right=right), *others]
    if refused is None:
        result, _ = read(tmp_path, contributions=rows, data=moved())
        assert len(result.adjusted["member_elsewhere_contribution"]) == wrong
        return
    with pytest.raises(GivingOwnersDisagree) as raised:
        read(tmp_path, contributions=rows, data=moved())
    assert raised.value.disagreement == refused
    assert not isinstance(raised.value, InvalidSourceRecord)


@pytest.mark.parametrize("wrong,refused", [(5, None), (6, (21, 21))])
def test_disagreeing_owners_are_counted_over_funds_and_kinds(tmp_path, wrong, refused):
    """Neither a fund nor a kind reaches the limit alone; the decision is the
    whole load's, so an early fund doesn't refuse it either (#4166)."""

    def member_pledge(identifier, **changes):
        """A pledge naming Member 3."""
        return pledge(identifier, memberID=3, **changes)

    pages = [
        page(owners(member_pledge, "familyID", wrong=5, right=0)),
        page(owners(contribution, "familyId", wrong=5, right=0)),
        page(
            [
                row | {"fundID": 10}
                for row in owners(member_pledge, "familyID", wrong=5, right=0, first=50)
            ]
        ),
        page(
            [
                row | {"fundId": 10}
                for row in owners(
                    contribution, "familyId", wrong=wrong, right=0, first=50
                )
            ]
        ),
    ]
    client = initialized(tmp_path, pages)

    def load():
        """Both funds, each with its pledges and contributions."""
        return load_giving(
            client,
            corpus=normalize_core(moved(), as_of=TODAY),
            window=window(funds=(9, 10)),
            as_of=TODAY,
        )

    if refused is None:
        assert {key: len(ids) for key, ids in load().adjusted.items()} == {
            "member_elsewhere_pledge": 10,
            "member_elsewhere_contribution": 10,
        }
        return
    with pytest.raises(GivingOwnersDisagree) as raised:
        load()
    assert raised.value.disagreement == refused


def test_a_row_without_a_usable_id_is_refused_unnamed():
    """There is nothing to look up, so the error passes as it is (#4166)."""
    for row in ({"pledgeID": "PRIVATE"}, {}, None):
        with (
            pytest.raises(InvalidSourcePayload, match="odd") as raised,
            _naming(row, "pledge", 9),
        ):
            raise InvalidSourcePayload("odd")
        assert not isinstance(raised.value, InvalidSourceRecord)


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


@pytest.mark.parametrize(
    "value,text",
    [
        ("999.996", "1000.00"),
        ("0.005", "0.01"),
        ("0.0049", "0.00"),
        ("-0.001", "0.00"),
        ("-12.345", "-12.35"),
        ("99999999999999999999.99", "99999999999999999999.99"),
    ],
)
def test_a_pledges_amount_is_rounded_half_up_to_the_cent(value, text):
    """#4166: a pledge is a promise, often an installment times a number."""
    assert _amount(Decimal(value), kind="pledge") == text


@pytest.mark.parametrize(
    "value",
    [
        True,
        1.2,
        "1.20",
        None,
        Decimal("NaN"),
        Decimal("1e20"),
        # Rounds up to the bound.
        Decimal("99999999999999999999.999"),
    ],
)
def test_a_pledges_amount_keeps_its_type_and_range_checks(value):
    """Rounding is no way past the other checks (#4166)."""
    with pytest.raises(InvalidSourcePayload):
        _amount(value, kind="pledge")


def test_negative_adjustments_and_negative_zero_are_exact():
    """Refunds remain negative while insignificant negative-zero spelling is removed."""
    assert _amount(Decimal("-12.30")) == "-12.30"
    assert _amount(Decimal("-0.000")) == "0.00"


def test_missing_selected_fund_fails_before_any_detail_read(tmp_path):
    """An unavailable selected catalog entry is not evidence of no giving."""
    with pytest.raises(InvalidSourcePayload, match="fund is unavailable"):
        read(tmp_path, selected=window(funds=(10,)))


@pytest.mark.parametrize(
    "selected",
    [
        RefreshWindow(None, window().periods),
        # One period alone doesn't say which of the two it is (#4211).
        RefreshWindow(uuid4(), window().periods[:1]),
        RefreshWindow(
            uuid4(), (GivingPeriod(date(2026, 1, 1), date(2026, 12, 30), (9,)),) * 2
        ),
        window(funds=(True,)),
        window(funds=(9, 9)),
        window(funds=()),
    ],
)
def test_invalid_internal_window_cannot_issue_financial_queries(tmp_path, selected):
    """Source detail is always bound to validated campaign dates and fund sets."""
    with pytest.raises(InvalidSourcePayload):
        read(tmp_path, selected=selected)
