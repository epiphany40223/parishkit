"""A row of refused emails, without a database (#3744).

How both senders' stored outcomes are counted, when a bulk batch stops, and
what the halt says of itself. Storing, halting, the alert, the page and the
clear are in ``database/test_refused_row_postgresql.py``.
"""

import json
import logging
from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from parishkit.stewardship.family_delivery import (
    FamilyDeliveryResult,
    ProviderHealth,
)
from parishkit.stewardship.family_delivery import (
    FamilyDeliveryStatus as Status,
)
from parishkit.stewardship.jobs import family_mail_delivery_tasks as worker
from parishkit.stewardship.jobs import refused_row
from parishkit.stewardship.jobs.mail_halt import (
    HaltRefusal,
    halt_marker,
    halt_refusal,
    read_marker,
    refusal_halt_id,
)
from parishkit.stewardship.jobs.outbox_models import DELIVERY_PURPOSES
from parishkit.stewardship.jobs.refused_row import (
    PURPOSES,
    ROW,
    BatchRow,
    Refused,
    RefusedRow,
    families_in_row,
    row_start,
)
from parishkit.stewardship.observability import SafeJsonFormatter

A, B, C, D = (uuid4() for _ in range(4))
START = datetime(2027, 1, 5, 15, tzinfo=UTC)
REFUSED = FamilyDeliveryResult(Status.PERMANENT, 1, refused="550 5.7.1")
FOR_NOW = FamilyDeliveryResult(
    Status.TRANSIENT, 1, transient=(0,), by_policy=True, refused="550 5.7.1"
)
ACCEPTED = FamilyDeliveryResult(Status.ACCEPTED, 1)


def at(seconds):
    """A moment of the send."""
    return START + timedelta(seconds=seconds)


def refusals(*rows):
    """Stored refusals: (Family, handed over, stored), in seconds."""
    return [Refused(family, at(began), at(ended)) for family, began, ended in rows]


def test_three_families_in_a_row_are_a_row_and_one_family_thrice_is_not():
    """A Family counts once, whichever of its emails is refused."""
    row = refusals((A, 0, 1), (B, 2, 3), (C, 4, 5))
    assert families_in_row(row, since=at(0)) == {A, B, C} and ROW == 3
    once = refusals((A, 0, 1), (A, 2, 3), (A, 4, 5))
    assert families_in_row(once, since=at(0)) == {A}
    twice = refusals((A, 0, 1), (B, 2, 3), (A, 4, 5))
    assert families_in_row(twice, since=at(0)) == {A, B}


def test_an_accepted_email_or_a_halt_ends_the_row():
    """Only emails handed over once either was stored count again."""
    row = refusals((A, 0, 1), (B, 2, 3), (C, 6, 7))
    assert families_in_row(row, since=at(4)) == {C}
    # Handed over before and refused after: which came first isn't known.
    late = refusals((A, 3, 5), (B, 4, 6))
    assert families_in_row(late, since=at(4)) == {B}


def test_a_row_lapses_after_an_hour():
    """What was handed over more than an hour ago never counts, whether or not
    anything was accepted or halted since."""
    now = at(7200)
    assert row_start(None, now) == at(3600)
    assert row_start(at(10), now) == at(3600)
    assert row_start(at(5000), now) == at(5000)
    row = refusals((A, 0, 1), (B, 3599, 3601), (C, 3600, 3601))
    assert families_in_row(row, since=row_start(None, now)) == {C}


def test_the_other_senders_open_email_holds_back_what_came_after_it():
    """Two senders interleaved: an email still out may yet be accepted, so
    only refusals stored before it was handed over are sure to be in a row."""
    row = refusals((A, 0, 1), (B, 0, 2), (C, 3, 4), (D, 3, 6))
    assert families_in_row(row, since=at(0), undecided=at(5)) == {A, B, C}
    assert families_in_row(row, since=at(0), undecided=at(3)) == {A, B}
    assert families_in_row(row, since=at(3), undecided=at(5)) == {C}
    assert families_in_row(row, since=at(0), undecided=at(0)) == set()


def test_after_a_clear_a_refusal_beside_an_open_email_is_no_row():
    """The three refusals that led to the halt are used up: with the other
    sender's probe still out, the first new refusal leaves nothing at all."""
    row = refusals((A, 0, 1), (B, 2, 3), (C, 4, 5), (D, 20, 22))
    halted = at(5)
    assert families_in_row(row, since=halted, undecided=at(21)) == set()
    assert families_in_row(row, since=halted) == {D}


def test_only_family_and_report_mail_belongs_to_a_row():
    """What has a sender and a circuit of its own neither ends a row nor
    closes its incident (mail_health.family_mail_still_refused)."""
    assert set(DELIVERY_PURPOSES) - set(PURPOSES) == {
        "operational",
        "security_event",
        "leader_email",
        # Of releases before the report emails; none is sent any more.
        "daily_digest",
        "weekly_digest",
    }


def judged(monkeypatch, full_row, result=REFUSED):
    """``judge`` without a database: ``full_row`` stands in for the reads."""
    monkeypatch.setattr(refused_row, "transaction", SimpleNamespace(atomic=nullcontext))
    monkeypatch.setattr(refused_row, "_full_row", full_row)
    return refused_row.judge(uuid4(), result)


def test_the_refusal_that_completes_a_row_becomes_systemic(monkeypatch):
    """It keeps its code and the addresses it named; any other is unchanged."""
    named = FamilyDeliveryResult(
        Status.TRANSIENT,
        2,
        permanent=(0,),
        transient=(1,),
        by_policy=True,
        refused="550 5.7.1",
    )
    row = RefusedRow(3, "550 5.7.1")
    result, full = judged(monkeypatch, lambda *args: row, named)
    assert full is row and result.status is Status.SYSTEMIC
    assert result.health is ProviderHealth.SYSTEMIC
    assert (result.permanent, result.transient) == ((0,), (1,))
    assert result.refused == "550 5.7.1"
    assert judged(monkeypatch, lambda *args: None, named) == (named, None)


def test_an_error_in_the_judging_keeps_the_outcome_and_is_logged(monkeypatch, caplog):
    """The refusal is stored as what it was, and the sender goes on."""

    def broken(*args):
        """A query stopped by a time limit, say."""
        raise RuntimeError("synthetic")

    with caplog.at_level(logging.ERROR, logger="parishkit.stewardship"):
        result, row = judged(monkeypatch, broken)
    assert result is REFUSED and row is None
    assert len(caplog.records) == 1


def test_an_outcome_that_names_no_refusal_is_never_judged(monkeypatch):
    """An accepted email costs no query and cannot be changed."""

    def never(*args):
        """No read may happen."""
        raise AssertionError("judged")

    for result in (
        ACCEPTED,
        FamilyDeliveryResult(Status.UNKNOWN, 1, health=ProviderHealth.UNAVAILABLE),
        FamilyDeliveryResult(Status.SYSTEMIC, 1),
    ):
        assert judged(monkeypatch, never, result) == (result, None)


def batch(outcomes, earlier=()):
    """Note ``outcomes`` in order; how many were sent before the batch stopped,
    and how often the stored row was read. ``earlier`` is its Families, or
    None when every email was refused before."""
    reads = []

    def read(message_id):
        """The stored row's Families."""
        reads.append(message_id)
        return None if earlier is None else set(earlier)

    row, sent = BatchRow(read), 0
    for family, result in outcomes:
        if row.full:
            break
        row.note(uuid4(), family, result)
        sent += 1
    return sent, len(reads)


def test_a_batch_stops_at_the_third_family():
    """Refusals after the data and at the recipient step count alike."""
    assert batch([(A, REFUSED), (B, FOR_NOW), (C, REFUSED), (D, REFUSED)]) == (3, 3)


def test_a_healthy_batch_reads_nothing():
    """The stored row is read only on a refusal."""
    assert batch([(family, ACCEPTED) for family in (A, B, C, D)]) == (4, 0)


def test_refusals_among_accepted_emails_never_stop_a_batch():
    """Some domains refuse by policy while the others accept."""
    outcomes = [(uuid4(), REFUSED if i % 3 else ACCEPTED) for i in range(30)]
    # Not even with a stored row: this batch's acceptance came after it.
    assert batch(outcomes, earlier=(A, B))[0] == 30


def test_a_batch_goes_on_from_the_stored_row():
    """Two Families refused before this batch: the first refusal stops it;
    one of those two again does not."""
    assert batch([(C, REFUSED), (D, REFUSED)], earlier=(A, B)) == (1, 1)
    assert batch([(A, REFUSED), (B, REFUSED)], earlier=(A, B)) == (2, 2)


def test_emails_refused_before_never_stop_a_batch():
    """The later tries of a good send's few refused emails say nothing new."""
    outcomes = [(uuid4(), FOR_NOW) for _ in range(10)]
    assert batch(outcomes, earlier=None) == (10, 10)
    # They don't count beside new ones either: only B, C and D do.
    tries = {A: None, B: set(), C: set(), D: set()}
    row, families = BatchRow(lambda message_id: tries[message_id]), []
    for family in (A, B, C, D):
        assert not row.full
        row.note(family, family, REFUSED)
        families.append(family)
    assert row.full and row.families == {B, C, D}


@pytest.mark.parametrize(
    "other",
    [
        FamilyDeliveryResult(Status.TRANSIENT, 1, limit="message"),
        FamilyDeliveryResult(Status.TRANSIENT, 1, limit="rate"),
        FamilyDeliveryResult(Status.TRANSIENT, 1, transient=(0,)),
        FamilyDeliveryResult(Status.PERMANENT, 1, permanent=(0,)),
        FamilyDeliveryResult(Status.UNAVAILABLE, 1),
        FamilyDeliveryResult(Status.UNKNOWN, 1, health=ProviderHealth.UNAVAILABLE),
    ],
)
def test_what_is_neither_accepted_nor_such_a_refusal_changes_nothing(other):
    """A limit, a temporary refusal, a bad address, an outage or an uncertain
    outcome in between neither counts nor ends the row."""
    sent, _ = batch([(A, REFUSED), (D, other), (B, REFUSED), (D, other), (C, REFUSED)])
    assert sent == 5
    row = BatchRow(lambda message_id: set())
    for family in (A, B, C, D):
        row.note(uuid4(), family, other)
    assert not row.full


def test_an_email_to_no_family_does_not_count():
    """A report email is held by a halt but says nothing about a row."""
    row = BatchRow(lambda message_id: set())
    for _ in range(5):
        row.note(uuid4(), None, REFUSED)
    assert not row.full


@pytest.mark.parametrize("code", ["550", "554", "550 5.7.1", "552 5.7.26", "599 5.9.0"])
@pytest.mark.parametrize("families", [3, 4, 255])
def test_a_halts_identity_says_why(families, code):
    """The number of Families and the code, in a valid and unique UUID."""
    first, second = (refusal_halt_id(families, code) for _ in range(2))
    assert first != second and first.version == 8
    assert first.variant == UUID(int=uuid4().int).variant
    assert halt_refusal(first) == halt_refusal(UUID(str(first))) == (families, code)
    assert halt_refusal(uuid4()) is None


def test_a_full_row_halts_both_senders_and_logs_one_line(tmp_path, caplog):
    """The halt is the shared one, its identity says why, and the process log
    says it once with the code."""
    marker = tmp_path / "private" / "mail-systemic-stop"
    first, second = (
        worker.DeliveryCircuit(
            recovery_seconds=600, systemic_stops=True, shared_stop=marker
        )
        for _ in range(2)
    )
    task = uuid4()
    with caplog.at_level(logging.INFO, logger="parishkit.stewardship"):
        worker.halt_refused(first, RefusedRow(3, "550 5.7.1"), task)
        worker.halt_refused(first, RefusedRow(4, "550 5.7.1"), task)
    assert first.stopped and second.blocks_new_send() is True
    halt_id, kind, began = second.current_halt()
    assert kind == "before_data"
    assert halt_refusal(halt_id) == HaltRefusal(3, "550 5.7.1")
    assert read_marker(halt_marker(halt_id, kind, began)) == (halt_id, kind, began)
    (record,) = [r for r in caplog.records if "mail_provider_failed" in str(r.msg)]
    line = json.loads(SafeJsonFormatter().format(record))
    assert line["level"] == "CRITICAL"
    assert line["extra"]["mail_refused"]["code"] == "550 5.7.1"


def test_any_other_halt_names_no_refusal(tmp_path):
    """A refused configuration's identity stays a random one."""
    circuit = worker.DeliveryCircuit(
        recovery_seconds=600,
        systemic_stops=True,
        shared_stop=tmp_path / "private" / "mail-systemic-stop",
    )
    assert circuit.observe(ProviderHealth.SYSTEMIC)
    assert halt_refusal(circuit.current_halt()[0]) is None
