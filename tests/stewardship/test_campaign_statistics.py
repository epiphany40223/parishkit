"""Exact current statistics, independent populations and detached-input parity."""

from copy import deepcopy
from datetime import UTC, datetime
from uuid import UUID

import pytest

from parishkit.stewardship.reports.statistics import (
    StatisticsInputs,
    StatisticsUnavailable,
    calculate_statistics,
)
from parishkit.stewardship.reports.statistics_selection import PROJECTED
from parishkit.stewardship.reports.workspace_views import statistics_panel
from parishkit.stewardship.responses.financial_inputs import financial_definition
from parishkit.stewardship.source.corpus import normalize_core
from parishkit.stewardship.source.families import family_recipients

from .campaign_families_fixture import parish
from .financial_factory import CAMPAIGN, configuration, cursor, record
from .test_campaign_families import ACTIVE, TODAY, advanced


def observation(*, count=3, financial=True):
    """A minimal normalized synthetic parish; no private household fields needed."""
    values = configuration()
    definition = financial_definition(values, campaign_id=CAMPAIGN)
    if not financial:
        values.update(modules=["census"], financial=None)
    families, members, contacts = {}, {}, {}
    for index in range(1, count + 1):
        key = str(index)
        families[key] = dict(
            schema_version=1,
            active=True,
            parishioner=True,
            portal_eligible=True,
            email_eligible=True,
            active_head_duids=[index],
        )
        members[key] = dict(schema_version=1, family_key=key, active=True)
        contacts[f"member:{key}"] = dict(
            schema_version=1,
            owner_kind="member",
            owner_key=key,
            emails=[dict(valid=True, value=f"head{index}@example.org")],
        )
    return dict(
        schema="campaign-statistics-v1",
        campaign_id=str(CAMPAIGN),
        configuration_id="33333333-3333-4333-8333-333333333333",
        observed_at="2026-10-16T04:01:00+00:00",
        submission_watermark=4,
        configuration=values,
        source=dict(
            id="44444444-4444-4444-8444-444444444444",
            generation=2,
            promoted_at="2026-10-16T04:00:30+00:00",
            counts={"family": count, "member": count, "pledge": 0, "unattributed": 0},
            pledge_count=0,
            comparison_pledge_all="0.00",
            unattributed_count=0,
            comparison_unattributed=[],
            cursor=cursor(definition),
        ),
        corpus=dict(family=families, member=members, contact=contacts),
        ever_eligible=list(range(1, count + 1)),
        responses=[],
        refusals=[],
    )


def calculate(document, **options):
    """Exercise the same canonical detachment used by the SQL capture owner."""
    return calculate_statistics(StatisticsInputs.capture(document), **options)


def test_active_statistics_and_exact_available_zero():
    result = calculate(observation())
    assert result.active.families == result.active.active_members == 3
    assert result.active.eligible_email == result.active.deliverable_email == 3
    assert result.active.responses == 0
    assert result.active.annual_pledge.canonical == "0.00"
    assert result.comparison_pledge_all.canonical == "0.00"
    assert result.active.no_deliverable_email == 0
    assert result.active.proportion("responses") == "0 out of 3 (0%)"
    assert result.giving.observed_at == datetime(2026, 10, 15, 4, tzinfo=UTC)
    assert result.giving.observed_at < result.source_as_of < result.observed_at


def test_eligible_and_deliverable_are_separate_family_scoped_populations():
    document = observation()
    document["corpus"]["contact"]["member:2"]["emails"] = [
        dict(valid=True, value="head1@example.org")
    ]
    document["refusals"] = [[1, "head1@example.org"]]
    result = calculate(document).active
    assert result.eligible_email == 3 and result.deliverable_email == 2
    assert result.no_deliverable_email == 1
    assert result.proportion("deliverable_email") == "2 out of 3 (66.7%)"


def test_one_unsuppressed_address_suffices_and_duplicates_do_not_add_families():
    document = observation(count=1)
    emails = document["corpus"]["contact"]["member:1"]["emails"]
    emails.extend([dict(valid=True, value="other@example.org"), emails[0]])
    document["refusals"] = [[1, "head1@example.org"]]
    result = calculate(document).active
    assert result.eligible_email == result.deliverable_email == 1


def test_absent_invalid_and_nonhead_email_never_add_eligible_families():
    document = observation(count=2)
    document["corpus"]["family"]["1"].update(email_eligible=False)
    document["corpus"]["contact"]["member:1"]["emails"] = [
        dict(valid=False, value="not an email")
    ]
    document["corpus"]["family"]["2"].update(email_eligible=False, active_head_duids=[])
    result = calculate(document).active
    assert result.families == result.no_deliverable_email == 2
    assert result.eligible_email == result.deliverable_email == 0


@pytest.mark.parametrize("reason", ["inactive", "non_parishioner", "removed"])
def test_formerly_eligible_family_never_changes_active_figures(reason):
    document = observation()
    document["responses"] = [[1, 1, "10.01"], [2, 4, "20.02"]]
    family = document["corpus"]["family"]["2"]
    family.update(portal_eligible=False, email_eligible=False)
    if reason == "inactive":
        family.update(active=False)
    elif reason == "non_parishioner":
        family.update(parishioner=False)
    else:
        del document["corpus"]["family"]["2"]
        del document["corpus"]["member"]["2"]
        document["source"]["counts"].update(family=2, member=2)
    result = calculate(document).active
    assert result.families == 2 and result.responses == 1
    assert result.annual_pledge.canonical == "10.01"


@pytest.mark.parametrize("reason", ["inactive", "non_parishioner", "removed"])
def test_historical_cohort_keeps_the_family_that_left(reason):
    """The historical population (#2324) is every Family ever eligible: a
    Family that left, or is gone from ParishSoft, still counts with its
    pledge; only Members still in the data are counted. Each scope's tiles
    are its own population's, from the one capture."""
    document = observation()
    document["responses"] = [[1, 1, "10.01"], [2, 4, "20.02"]]
    family = document["corpus"]["family"]["2"]
    family.update(portal_eligible=False, email_eligible=False)
    if reason == "inactive":
        family.update(active=False)
    elif reason == "non_parishioner":
        family.update(parishioner=False)
    else:
        del document["corpus"]["family"]["2"]
        del document["corpus"]["member"]["2"]
        document["source"]["counts"].update(family=2, member=2)
    result = calculate(document)
    cohort = result.population("historical")
    assert result.population("current") is result.active
    assert cohort.families == 3 and cohort.responses == 2
    assert cohort.annual_pledge.canonical == "30.03"
    assert cohort.active_members == (2 if reason == "removed" else 3)
    assert result.duids == {
        "current": frozenset({1, 3}),
        "historical": frozenset({1, 2, 3}),
    }
    with pytest.raises(ValueError):
        result.population("everyone")

    def shown(scope):
        """The Population tiles of ``scope``, by label: value and notes."""
        return {
            tile.label: (tile.text, tile.details)
            for tile in statistics_panel(result, scope)["tiles"]
        }

    historical, current = shown("historical"), shown("current")
    assert historical["Families"] == ("3", ())
    assert historical["Annual pledges"] == ("$30.03", ())
    assert historical["Active Members"][1] == (
        "Members of the Families still in ParishSoft",
    )
    assert current["Families"] == ("2", ())
    assert current["Annual pledges"] == ("$10.01", ())
    assert current["Active Members"] == (
        "2",
        ("Members of the Families in this campaign",),
    )


def test_never_eligible_nonparishioner_does_not_enter_the_population():
    document = observation()
    document["ever_eligible"].remove(3)
    document["corpus"]["family"]["3"].update(
        parishioner=False, portal_eligible=False, email_eligible=False
    )
    result = calculate(document)
    assert result.active.families == result.active.active_members == 2


def test_no_source_and_observed_empty_are_different():
    empty = observation(count=0)
    available = calculate(empty)
    assert available.active.families == 0
    assert available.active.proportion("responses") == "0 out of 0 (—)"
    empty["source"] = None
    missing = calculate(empty)
    assert missing.active is missing.source_id is None
    assert not missing.comparison_pledge_all.available


@pytest.mark.parametrize("financial,covered", [(False, True), (True, False)])
def test_disabled_financial_or_incomplete_source_is_not_observed_zero(
    financial, covered
):
    document = observation(financial=financial)
    if not covered:
        document["source"]["cursor"] = {}
    result = calculate(document)
    assert result.financial_enabled is financial
    assert result.active.annual_pledge.available is financial
    assert not result.comparison_pledge_all.available
    assert result.giving is None


def test_unfinished_draft_financial_mapping_does_not_hide_known_population():
    document = observation()
    document["configuration"]["financial"] = None
    result = calculate(document)
    assert result.financial_enabled and result.financial is None
    assert result.active.families == 3
    assert not result.active.annual_pledge.available
    assert not result.comparison_pledge_all.available


def test_all_families_comparison_is_the_captured_aggregate():
    """#728: the parish-wide total is the capture's sum, not a population's."""
    document = observation(count=1)
    # The SQL capture sums every snapshot pledge in the comparison funds and
    # period, including other households'; only that aggregate is detached.
    document["source"]["comparison_pledge_all"] = "1500.25"
    result = calculate(document)
    assert result.comparison_pledge_all.canonical == "1500.25"
    assert result.financial.comparison.funds == (9,)
    assert result.giving.through_date.isoformat() == "2026-10-15"


def unattributed(amount, *, reason="anonymous", fund="9", day="2026-03-01"):
    """One stored unattributed pledge payload (source.giving's shape)."""
    return {
        "kind": "pledge",
        "fund_key": fund,
        "amount": amount,
        "effective_date": day,
        "reason": reason,
    }


def with_unattributed(document, payloads, *, stored=None):
    """``document`` with ``payloads`` captured and the snapshot holding
    ``stored`` unattributed records (by default as many as captured)."""
    stored = len(payloads) if stored is None else stored
    document["source"]["counts"]["unattributed"] = stored
    document["source"]["unattributed_count"] = stored
    document["source"]["comparison_unattributed"] = payloads
    return document


def test_unattributed_line_totals_the_comparison_pledges_no_family_holds():
    """#2922: the captured records, totalled by the read model's summarize
    over the comparison period and funds, with the breakdown by reason.
    Records outside the period or funds are left out, never added in."""
    document = with_unattributed(
        observation(count=1),
        [
            unattributed("1000.00"),
            unattributed("200.50"),
            unattributed("300.00", reason="unlisted"),
            unattributed("-25.00", reason="unlisted", day="2026-12-31"),
            unattributed("9999.00", day="2025-12-31"),
            unattributed("8888.00", fund="10"),
        ],
    )
    document["source"]["comparison_pledge_all"] = "1500.25"
    result = calculate(document)
    total = result.comparison_unattributed
    assert total.total.canonical == "1475.50"
    assert (total.anonymous.canonical, total.unlisted.canonical) == (
        "1200.50",
        "275.00",
    )
    assert total.record_count == 4
    # Never added into the figure beside it.
    assert result.comparison_pledge_all.canonical == "1500.25"


def test_unattributed_line_known_zero_without_records():
    """An observed snapshot with no such pledges totals a known zero."""
    total = calculate(observation(count=1)).comparison_unattributed
    assert total.total.canonical == "0.00" and total.record_count == 0


@pytest.mark.parametrize(
    "change",
    [
        "before_0223",
        "capture_before_2922",
        "records_missing",
        "fewer_stored",
        "missing_count",
        "malformed",
        "beyond_bound",
        "part_beyond_bound",
        "no_comparison",
        "no_giving",
    ],
)
def test_unattributed_line_unavailable_is_never_zero(change):
    """Unavailable, never zero, whenever the figure beside it is, for a
    snapshot promoted before migration 0223 (no count) or one that does not
    hold every record it promised, for a capture made before #2922 or one
    whose count matches but carries no records, for a malformed record, and
    for a total or breakdown beyond Money's bound (which the page could not
    format), each of which leaves every other figure known."""
    document = with_unattributed(observation(count=1), [unattributed("10.00")])
    source = document["source"]
    if change == "before_0223":
        del source["counts"]["unattributed"]
    elif change == "capture_before_2922":
        del source["unattributed_count"], source["comparison_unattributed"]
    elif change == "records_missing":
        # The counts agree, but no records came with them.
        del source["comparison_unattributed"]
    elif change == "fewer_stored":
        source["unattributed_count"] = 0
    elif change == "missing_count":
        del source["unattributed_count"]
    elif change == "malformed":
        source["comparison_unattributed"] = [unattributed("10.5")]
    elif change == "beyond_bound":
        # One cent over Money's $999,999,999.99, which source_cents admits.
        source["comparison_unattributed"] = [unattributed("1000000000.00")]
    elif change == "part_beyond_bound":
        # The total is in bound, but the anonymous detail is not.
        records = [
            unattributed("1000000000.00"),
            unattributed("-5.00", reason="unlisted"),
        ]
        source["unattributed_count"] = source["counts"]["unattributed"] = 2
        source["comparison_unattributed"] = records
    elif change == "no_comparison":
        del source["comparison_pledge_all"]
    else:
        source["cursor"] = {}
    result = calculate(document)
    assert result.comparison_unattributed is None
    assert result.active.families == 1
    if change not in ("no_comparison", "no_giving"):
        assert result.comparison_pledge_all.canonical == "0.00"


def test_pre_728_retained_snapshot_shape_renders_unavailable():
    """A real pre-#728 observation: per-Family rows, a count, no aggregate."""
    document = observation(count=1)
    del document["source"]["comparison_pledge_all"]
    document["pledges"] = [record("1200.00")]
    document["source"]["counts"]["pledge"] = 2
    document["source"]["pledge_count"] = 2
    document["responses"] = [[1, 4, "10.00"]]
    result = calculate(document)
    assert result.active.annual_pledge.canonical == "10.00"
    assert not result.comparison_pledge_all.available
    tiles = {tile.label: tile for tile in statistics_panel(result, "current")["tiles"]}
    assert tiles["Last year's pledges (all Families)"].text == "—"
    assert tiles["Annual pledges"].text == "$10.00"


@pytest.mark.parametrize("count", [False, -1, 1, "missing"])
def test_incomplete_snapshot_pledge_count_is_not_observed_zero(count):
    """Without proof of every snapshot pledge row, the total is Unavailable."""
    document = observation()
    if count == "missing":
        del document["source"]["pledge_count"]
    else:
        document["source"]["pledge_count"] = count
    result = calculate(document)
    assert result.active.families == 3
    assert not result.comparison_pledge_all.available


@pytest.mark.parametrize("change", ["retained_before_728", "incomplete_giving"])
def test_all_families_comparison_unavailable_is_never_zero(change):
    """Older retained observations and incomplete giving show Unavailable."""
    document = observation(count=1)
    if change == "retained_before_728":
        del document["source"]["comparison_pledge_all"]
    else:
        document["source"]["cursor"] = {}
    result = calculate(document)
    assert result.active.families == 1
    assert not result.comparison_pledge_all.available


def test_missing_latest_pledge_is_unavailable_but_response_is_counted():
    document = observation(count=1)
    document["responses"] = [[1, 4, None]]
    result = calculate(document).active
    assert result.responses == 1 and not result.annual_pledge.available


def test_document_detachment_round_trip_and_private_repr():
    document = observation(count=1)
    document["responses"] = [[1, 4, "1234.56"]]
    frozen = StatisticsInputs.capture(document)
    expected = calculate_statistics(frozen)
    document["responses"].clear()
    detached = frozen.document()
    detached["corpus"]["family"].clear()
    assert calculate_statistics(frozen) == expected
    assert calculate_statistics(StatisticsInputs.capture(frozen.document())) == expected
    assert "head1" not in repr(frozen) and "1234.56" not in repr(frozen)
    assert expected.active.annual_pledge.display == "$1,234.56"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update(schema="wrong"),
        lambda d: d.update(campaign_id="private-invalid-identity"),
        lambda d: d.update(observed_at="2026-10-16T04:01:00"),
        lambda d: d.update(submission_watermark=True),
        lambda d: d.update(responses=[[1, 5, "1.00"]]),
        lambda d: d.update(responses=[[1, 1, "1.00"], [1, 2, "2.00"]]),
        lambda d: d.update(responses=[[1, 1, "-1.00"]]),
        lambda d: d.update(responses=[[1, 1, "1000000000.00"]]),
        lambda d: d.update(responses=[[999, 1, "1.00"]]),
        lambda d: d["source"].update(generation=True),
        lambda d: d["source"].update(comparison_pledge_all="1.5"),
        lambda d: d["source"]["counts"].update(family=99),
        lambda d: d["corpus"]["member"]["1"].update(family_key="999"),
        lambda d: d["corpus"]["family"]["1"].update(email_eligible=False),
        lambda d: d.update(refusals=[[1, "not-an-address"]]),
    ],
)
def test_malformed_trusted_inputs_fail_without_leaking_values(mutate):
    document = observation()
    mutate(document)
    with pytest.raises(StatisticsUnavailable) as error:
        calculate(document)
    assert str(error.value) == "Campaign statistics are unavailable."


def test_strict_input_and_filter_types():
    with pytest.raises(TypeError):
        calculate_statistics({})
    with pytest.raises(ValueError):
        calculate(observation()).active.proportion("arbitrary")


def test_reference_population_has_exact_denominators_and_money():
    document = observation(count=5000)
    document["submission_watermark"] = 5000
    document["responses"] = [[index, index, "10.01"] for index in range(1, 5001)]
    result = calculate(document).active
    assert result.families == result.active_members == result.responses == 5000
    assert result.annual_pledge.canonical == "50050.00"
    assert result.proportion("responses") == "5,000 out of 5,000 (100%)"


def test_source_observation_is_independent_of_later_parish_timezone():
    original = observation()
    changed = deepcopy(original)
    changed["configuration"]["timezone"] = "Pacific/Honolulu"
    assert calculate(original) == calculate(changed)
    assert calculate(original).campaign_id == UUID(original["campaign_id"])


@pytest.mark.parametrize("rule", [None, ACTIVE, advanced([9])])
def test_the_detached_corpus_keeps_what_family_eligibility_reads(rule):
    """The capture's projections keep every field the Families check reads,
    the Families rule marker included (#2338): the detached corpus gives the
    same Family statuses as the full one, for a configured rule whose
    Families differ from the legacy rule's as for the legacy rule."""
    corpus = normalize_core(parish(), as_of=TODAY, families=rule)
    detached = {
        kind: {
            key: {name: row.get(name) for name in fields}
            for key, row in corpus[kind].items()
        }
        for kind, fields in PROJECTED.items()
    }
    # The rule's Families are not the legacy rule's: Portal eligibility is
    # not "active and registered" for at least one Family.
    differs = any(
        row["portal_eligible"] != (row["active"] and row["parishioner"])
        for row in corpus["family"].values()
    )
    assert differs is (rule is not None)
    full = family_recipients(corpus, suppressed_addresses=frozenset())
    assert family_recipients(detached, suppressed_addresses=frozenset()) == full
