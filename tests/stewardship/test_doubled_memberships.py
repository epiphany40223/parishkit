"""A Ministry membership ParishSoft lists twice never stops the refresh (#4157).

Two roster rows with the same Member, Ministry, role, event and start date are
one membership. Every load used to fail on them, in the page reader for two
differing rows of one page and in the corpus for the rest, so no Family's data
came in any more.
"""

import json
import logging
from itertools import permutations
from uuid import uuid4

import pytest
from test_parishsoft_source import source as client_factory

from parishkit.parishsoft_pagination import ShiftedSourceScan
from parishkit.stewardship.observability import Event, SafeJsonFormatter, emit
from parishkit.stewardship.source.canonical import InvalidSourcePayload
from parishkit.stewardship.source.corpus import normalize_core
from parishkit.stewardship.source.loading import (
    DOUBLED_MEMBERSHIPS_KEY,
    DOUBLED_RECORD_LIMIT,
    doubled_membership_evidence,
    load_full_source,
    log_doubled_memberships,
    logged_doubled_memberships,
    valid_doubled_memberships,
)
from parishkit.stewardship.source.windows import RefreshWindow

from .source_samples import TODAY, minister, provider_pages, source, with_roster

ENDED = "2026-03-01"
LATER = "2027-03-01"
CHOIR = {"member": 1, "ministry": 4, "ministry_name": "Choir"}


def load(tmp_path, *rows):
    """A whole full load, through the real strict client, of this roster."""
    client = client_factory(tmp_path, with_roster(provider_pages(), *rows))
    result = load_full_source(client, window=RefreshWindow(None, ()), as_of=TODAY)
    assert not client.session.responses
    return result


def joined(*rows, doubled=None):
    """The one stored membership of a corpus built from these roster rows."""
    data = source()
    first = data.ministry_type_memberships[4]["membership"][0]
    data.ministry_type_memberships[4]["membership"] = [first | row for row in rows]
    (stored,) = normalize_core(data, as_of=TODAY, doubled=doubled)["roster"].values()
    return stored


@pytest.mark.parametrize(
    "first,second,end",
    [
        ({}, {}, None),
        ({"endDate": ENDED}, {}, None),
        ({}, {"endDate": ENDED}, None),
        ({"endDate": ENDED}, {"endDate": LATER}, LATER),
        # One date in two spellings is one start date.
        ({"endDate": ENDED}, {"startDate": "2026-01-01"}, None),
    ],
)
def test_a_load_with_a_doubled_membership_succeeds_and_says_so(
    tmp_path, first, second, end
):
    """The count is of stored rows, which staging and the drop check compare."""
    result = load(tmp_path, minister(**first), minister(**second))
    (stored,) = result.corpus["roster"].values()
    assert stored["endDate"] == end and stored["current"] is True
    assert result.counts["roster"] == 1
    assert result.evidence[DOUBLED_MEMBERSHIPS_KEY] == {"count": 1, "records": [CHOIR]}


def test_a_load_without_a_doubled_membership_records_nothing_new(tmp_path):
    """Two roles, or a second start date, are two memberships, as before."""
    result = load(
        tmp_path,
        minister(),
        minister(ministryRoleId=3),
        minister(startDate="2025-01-01T00:00:00"),
    )
    assert result.counts["roster"] == 3
    assert DOUBLED_MEMBERSHIPS_KEY not in result.evidence


def test_a_membership_repeated_on_another_page_is_still_a_shifted_scan(tmp_path):
    """There a repeat can mean that another row was missed, so it is refused.

    ParishSoft pages by position: rows that move while they are read bring
    one of them twice and leave another out, with an unchanged total.
    """
    rows = [minister(startDate=f"{1000 + n}-01-01") for n in range(500)]
    pages = with_roster(provider_pages(), *rows)
    paging = {"totalRecords": 501, "totalPages": 2, "pageSize": 500}
    pages[9:10] = [
        {"data": rows, "pagingInfo": paging | {"pageNumber": 1}},
        {"data": [rows[-1]], "pagingInfo": paging | {"pageNumber": 2}},
    ]
    client = client_factory(tmp_path, pages, maximum_requests=len(pages))
    with pytest.raises(ShiftedSourceScan) as raised:
        load_full_source(client, window=RefreshWindow(None, ()), as_of=TODAY)
    assert (raised.value.check, raised.value.collection) == (
        "repeated_identity",
        "ministry_roster",
    )


def test_the_membership_that_ends_last_wins_in_every_order():
    """No end date is last, and the whole row is kept, never a mix of two."""
    rows = [
        {"endDate": ENDED, "trained": True},
        {"endDate": LATER, "trained": True},
        {"endDate": None, "trained": False},
    ]
    for order in permutations(rows):
        stored = joined(*order)
        assert (stored["endDate"], stored["trained"]) == (None, False)
    for order in permutations(rows[:2]):
        assert joined(*order)["endDate"] == LATER


def test_rows_that_end_together_are_chosen_by_their_content_not_their_order():
    """Otherwise the stored membership would change from refresh to refresh."""
    rows = [
        {"trained": True, "ministryRoleName": "Chairperson"},
        {"trained": False, "ministryRoleName": "Chairperson"},
        {"ministryRoleName": "Lector"},
    ]
    stored = [joined(*order) for order in permutations(rows)]
    assert all(row == stored[0] for row in stored)


def test_a_current_membership_is_never_lost_to_one_without_any_date():
    """A row with neither date counts as not current, although it has no end."""
    rows = [
        {"startDate": None, "endDate": None},
        {"startDate": None, "endDate": LATER},
    ]
    for order in permutations(rows):
        assert joined(*order)["current"] is True


def test_the_corpus_names_each_doubled_member_and_ministry_once():
    """Three equal rows are one finding."""
    doubled = set()
    joined({}, {}, {}, doubled=doubled)
    assert doubled == {(4, 3)}


def test_a_malformed_row_of_a_doubled_membership_still_fails():
    """Joining is no way past the checks of a row's fields."""
    for order in permutations([{}, {"trained": "yes"}]):
        with pytest.raises(InvalidSourcePayload, match="type"):
            joined(*order)


def test_the_evidence_is_capped_sorted_and_bounded():
    """The count is exact; the first few are listed, in a fixed order."""
    total = DOUBLED_RECORD_LIMIT + 5
    ministries = {"4": {"name": "x" * 300}, "5": {"name": ""}}
    found = {(4, member) for member in range(1, total)} | {(5, 1)}
    value = doubled_membership_evidence(found, ministries)[DOUBLED_MEMBERSHIPS_KEY]
    assert value["count"] == total
    assert [row["member"] for row in value["records"]] == list(
        range(1, DOUBLED_RECORD_LIMIT + 1)
    )
    assert value["records"][0]["ministry_name"] == "x" * 200
    assert valid_doubled_memberships(value) == value
    (unnamed,) = doubled_membership_evidence({(5, 1)}, ministries)[
        DOUBLED_MEMBERSHIPS_KEY
    ]["records"]
    assert unnamed["ministry_name"] is None
    assert doubled_membership_evidence(set(), ministries) == {}


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        {"count": 0, "records": []},
        {"count": True, "records": [CHOIR]},
        {"count": 1, "records": []},
        {"count": 1, "records": [CHOIR, CHOIR | {"member": 2}]},
        {"count": 2, "records": [CHOIR, CHOIR]},
        {"count": 1, "records": [CHOIR | {"member": "1"}]},
        {"count": 1, "records": [CHOIR | {"ministry": 0}]},
        {"count": 1, "records": [CHOIR | {"ministry_name": "x" * 201}]},
        {"count": 1, "records": [CHOIR | {"name": "Example"}]},
        {
            "count": 50,
            "records": [
                CHOIR | {"member": n} for n in range(1, DOUBLED_RECORD_LIMIT + 2)
            ],
        },
    ],
)
def test_malformed_evidence_is_not_trusted(value):
    """Pages and log lines accept only the exact shape the loader records."""
    assert valid_doubled_memberships(value) is None


def test_the_log_line_holds_numbers_only(caplog):
    """One WARNING for a load with a doubled membership, and no name in it."""
    value = {"count": 1, "records": [CHOIR]}
    task = uuid4()
    with caplog.at_level(logging.INFO, logger="parishkit.stewardship"):
        log_doubled_memberships({DOUBLED_MEMBERSHIPS_KEY: value}, task_id=task)
        log_doubled_memberships({}, task_id=task)
    (record,) = [r for r in caplog.records if r.name == "parishkit.stewardship"]
    assert record.levelno == logging.WARNING
    text = SafeJsonFormatter().format(record)
    line = json.loads(text)["extra"]
    assert line["task_id"] == str(task)
    assert line["source_doubled_memberships"] == {
        "count": 1,
        "records": [{"member": 1, "ministry": 4}],
    }
    assert "Choir" not in text
    logged = logged_doubled_memberships(value)
    assert valid_doubled_memberships(logged, logged=True) == logged
    assert valid_doubled_memberships(logged) is None
    for event, bad in (
        (Event.TASK_STARTED, value),
        (Event.TASK_FAILED, logged),
    ):
        with pytest.raises(ValueError, match="doubled"):
            emit(event, source_doubled_memberships=bad)
