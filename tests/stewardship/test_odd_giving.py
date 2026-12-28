"""One odd gift or pledge never stops every refresh, and is named (#4166).

A gift naming a Family and a Member who is now in another Family, and a pledge
with fractions of a cent, used to refuse the whole load on every refresh, and
no log named the record. ``test_source_giving`` covers the reading itself;
here are the whole load, its evidence and the log lines.
"""

import json
import logging
from types import SimpleNamespace
from uuid import uuid4

import pytest
from parishsoft_samples import page
from test_parishsoft_source import source as client_factory

from parishkit.stewardship.audit.schemas import ContextKind, sanitize
from parishkit.stewardship.observability import Event, SafeJsonFormatter, emit
from parishkit.stewardship.source.canonical import (
    GivingOwnersDisagree,
    InvalidSourcePayload,
    InvalidSourceRecord,
)
from parishkit.stewardship.source.failures import (
    classify_read_failure,
    emit_refused_giving,
    failure_context,
)
from parishkit.stewardship.source.giving import GivingResult
from parishkit.stewardship.source.loading import (
    ADJUSTED_GIVING_KEY,
    ADJUSTED_RECORD_LIMIT,
    adjusted_giving_evidence,
    load_full_source,
    log_adjusted_giving,
    valid_adjusted_giving,
)

from .source_samples import (
    TODAY,
    contribution,
    pledge,
    provider_pages,
    window,
    with_moved_member,
)

ONE = {"count": 1, "records": [4711]}


def load(tmp_path, pages, pledges=(), contributions=()):
    """A whole full load, through the real strict client, with this giving."""
    client = client_factory(
        tmp_path, [*pages, page(list(pledges)), page(list(contributions))]
    )
    result = load_full_source(client, window=window(), as_of=TODAY)
    assert not client.session.responses
    return result


def lines(caplog):
    """The production form of every line logged, with its text."""
    texts = [
        SafeJsonFormatter().format(record)
        for record in caplog.records
        if record.name == "parishkit.stewardship"
    ]
    return [(json.loads(text), text) for text in texts]


def test_a_whole_load_keeps_a_moved_members_gift_and_an_uneven_pledge(tmp_path):
    """Both used to refuse the load. The gift is the named Family's, the
    pledge is rounded, and the evidence names both records."""
    result = load(
        tmp_path,
        with_moved_member(provider_pages()),
        [pledge(4711, currentPledgeAmount=999.996)],
        [contribution(4712, memberId=1)],
    )
    assert result.corpus["member"]["1"]["family_key"] == "2"
    assert result.corpus["contribution"]["4712"]["family_key"] == "1"
    assert result.corpus["contribution"]["4712"]["amount"] == "100.25"
    assert result.corpus["pledge"]["4711"]["amount"] == "1000.00"
    assert result.counts["unattributed"] == 0
    assert result.evidence[ADJUSTED_GIVING_KEY] == {
        "member_elsewhere_contribution": {"count": 1, "records": [4712]},
        "rounded_pledge": ONE,
    }


def test_a_load_without_an_odd_record_records_nothing_new(tmp_path):
    """Its evidence is exactly as before."""
    result = load(tmp_path, provider_pages(), [pledge()], [contribution(memberId=1)])
    assert ADJUSTED_GIVING_KEY not in result.evidence


def test_a_whole_load_still_refuses_a_gift_with_fractions_of_a_cent(tmp_path):
    """The refusal reaches the worker with the record's name."""
    with pytest.raises(InvalidSourceRecord, match="fractional cents") as raised:
        load(
            tmp_path,
            provider_pages(),
            contributions=[contribution(4711, memberId=1, contributionAmount=1.001)],
        )
    assert raised.value.record == ("contribution", 4711, 9, "2026-08-01")


def test_a_whole_load_is_refused_when_most_gifts_name_a_moved_member(tmp_path):
    """Then it isn't one moved Member but wrong Family numbers, and the money
    would be another Family's."""
    gifts = [contribution(identifier, memberId=1) for identifier in range(1, 22)]
    with pytest.raises(GivingOwnersDisagree) as raised:
        load(tmp_path, with_moved_member(provider_pages()), contributions=gifts)
    assert raised.value.disagreement == (21, 21)


def test_the_evidence_counts_all_and_lists_the_first(tmp_path):
    """A parish with many such gifts does not make a long line."""
    total = ADJUSTED_RECORD_LIMIT + 5
    giving = GivingResult(
        {}, {}, 0, 0, adjusted={"rounded_pledge": tuple(range(1, total + 1))}
    )
    value = adjusted_giving_evidence(giving)[ADJUSTED_GIVING_KEY]
    assert value == {
        "rounded_pledge": {
            "count": total,
            "records": list(range(1, ADJUSTED_RECORD_LIMIT + 1)),
        }
    }
    assert valid_adjusted_giving(value) == value


@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        [],
        {"Example": ONE},
        {"rounded_pledge": {"count": 0, "records": []}},
        {"rounded_pledge": {"count": 1, "records": []}},
        {"rounded_pledge": {"count": True, "records": [1]}},
        {"rounded_pledge": {"count": 1, "records": [1, 2]}},
        {"rounded_pledge": {"count": 2, "records": [1, 1]}},
        {"rounded_pledge": {"count": 1, "records": ["1"]}},
        {"rounded_pledge": {"count": 1, "records": [0]}},
        {"rounded_pledge": ONE | {"amount": "999.996"}},
        {
            "rounded_pledge": {
                "count": 50,
                "records": list(range(1, ADJUSTED_RECORD_LIMIT + 2)),
            }
        },
    ],
)
def test_malformed_evidence_is_not_logged(value):
    """A log line accepts only the exact shape the loader records."""
    assert valid_adjusted_giving(value) is None
    if value is not None:
        with pytest.raises(ValueError, match="Adjusted giving"):
            emit(Event.TASK_STARTED, source_adjusted_giving=value)


def test_the_kept_records_are_logged_once_by_number(caplog):
    """One WARNING in the production log's own form, nothing for a load
    without any, and only on the event that carries it."""
    value = {"member_elsewhere_pledge": {"count": 30, "records": [5, 7]}}
    task = uuid4()
    with caplog.at_level(logging.INFO, logger="parishkit.stewardship"):
        log_adjusted_giving({ADJUSTED_GIVING_KEY: value}, task_id=task)
        log_adjusted_giving({}, task_id=task)
    ((line, _),) = lines(caplog)
    assert line["level"] == "WARNING" and line["message"] == "task_started"
    assert line["extra"]["task_id"] == str(task)
    assert line["extra"]["source_adjusted_giving"] == value
    with pytest.raises(ValueError, match="Adjusted giving"):
        emit(Event.TASK_FAILED, source_adjusted_giving=value)


@pytest.mark.parametrize(
    "error,word,logged",
    [
        (
            InvalidSourceRecord("PRIVATE", record=("pledge", 4711, 9, "2026-01-01")),
            "source_refused_record",
            {"record_kind": "pledge", "record": 4711, "fund": 9, "date": "2026-01-01"},
        ),
        (
            InvalidSourceRecord("PRIVATE", record=("contribution", 4711, 9, None)),
            "source_refused_record",
            {"record_kind": "contribution", "record": 4711, "fund": 9, "date": None},
        ),
        (
            GivingOwnersDisagree("PRIVATE", disagreement=(21, 83)),
            "source_giving_disagreement",
            {"records": 21, "of": 83},
        ),
    ],
)
def test_the_log_says_which_giving_was_refused(caplog, error, word, logged):
    """The worker's log names the record, with the fund and date that staff can
    find it by, or says how many disagree. The durable entry cannot: its SQL
    check admits a record only for a dangling reference, so the context stays
    as it was and the settlement is not refused."""
    decision = classify_read_failure(error, has_source_claim=True)
    assert (decision.event, decision.failure, decision.retry) == (
        Event.SOURCE_INVALID,
        "invalid_payload",
        False,
    )
    result = SimpleNamespace(run_id=uuid4(), version=3)
    context = failure_context(decision, result, attempt=1, action="permanent_failure")
    assert set(context) == {"failure", "task_id", "version", "attempt", "outcome"}
    assert sanitize(ContextKind.FAILURE, context)
    with caplog.at_level(logging.INFO, logger="parishkit.stewardship"):
        emit_refused_giving(decision, result.run_id)
    ((line, text),) = lines(caplog)
    assert line["message"] == "source_refresh_invalid"
    assert line["extra"]["task_id"] == str(result.run_id)
    assert {
        key: value for key, value in line["extra"].items() if key.startswith("source_")
    } == {word: logged}
    assert "PRIVATE" not in text


def test_any_other_failure_names_no_refused_record(caplog):
    """Nothing is logged, and only the exact forms are accepted."""
    decision = classify_read_failure(
        InvalidSourcePayload("PRIVATE"), has_source_claim=True
    )
    with caplog.at_level(logging.INFO, logger="parishkit.stewardship"):
        emit_refused_giving(decision, uuid4())
    assert not lines(caplog)
    for event, record in (
        (Event.SOURCE_PROVIDER_FAILED, ("pledge", 1, 9, None)),
        (Event.SOURCE_INVALID, ("Example", 1, 9, None)),
        (Event.SOURCE_INVALID, ("pledge", "1", 9, None)),
        (Event.SOURCE_INVALID, ("pledge", 1)),
        (Event.SOURCE_INVALID, ("pledge", 1, None, None)),
        (Event.SOURCE_INVALID, ("pledge", 1, "Example", None)),
        (Event.SOURCE_INVALID, ("pledge", 1, 9, "Example")),
        (Event.SOURCE_INVALID, ("pledge", 1, 9, "20260101")),
    ):
        with pytest.raises(ValueError, match="refused record"):
            emit(event, source_refused_record=record)
    with pytest.raises(ValueError, match="refused record"):
        InvalidSourceRecord("PRIVATE", record=("pledge", 0, 9, None))
    for event, counts in (
        (Event.SOURCE_PROVIDER_FAILED, (21, 83)),
        (Event.SOURCE_INVALID, (84, 83)),
        (Event.SOURCE_INVALID, (0, 83)),
        (Event.SOURCE_INVALID, (True, 83)),
        (Event.SOURCE_INVALID, (21,)),
    ):
        with pytest.raises(ValueError, match="disagreement"):
            emit(event, source_giving_disagreement=counts)
    with pytest.raises(ValueError, match="disagreement"):
        GivingOwnersDisagree("PRIVATE", disagreement=(84, 83))
