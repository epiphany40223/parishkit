"""The wait for a database that drops out while an answer is stored (#4097)."""

from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from django.db import OperationalError

from parishkit.stewardship.jobs import family_mail_bulk, lifetime, outcome_storage
from parishkit.stewardship.probe import MAX_AGE_SECONDS


@pytest.fixture
def away(monkeypatch):
    """A clock that only the pauses move, and a database that is away."""
    state = SimpleNamespace(now=100.0, pauses=0, gone=True)

    def sleep(seconds):
        """Let the time pass."""
        state.now += seconds
        state.pauses += 1

    monkeypatch.setattr(outcome_storage, "monotonic", lambda: state.now)
    monkeypatch.setattr(outcome_storage, "sleep", sleep)
    for module in (outcome_storage, family_mail_bulk):
        monkeypatch.setattr(module, "open_session", lambda: "a session")
        monkeypatch.setattr(module, "session_lost", lambda session: state.gone)
    monkeypatch.setattr(
        family_mail_bulk,
        "connection",
        SimpleNamespace(needs_rollback=False, connection=None),
    )
    return state


def test_an_answer_is_stored_once_the_database_is_back(away, caplog):
    """One try a second, and one warning for the whole wait."""

    def store():
        """Refuse for five seconds."""
        if away.now < 105:
            raise OperationalError("the database system is starting up")
        return "stored"

    assert outcome_storage.store_outcome(store) == "stored"
    assert away.pauses == 5
    assert [record.levelname for record in caplog.records] == ["WARNING"]


@pytest.mark.parametrize("found,lost", [("same", False), ("new", True), (None, True)])
def test_a_session_is_lost_even_if_a_new_one_is_open_already(monkeypatch, found, lost):
    """Django opens one itself at the end of the transaction that was cut."""
    monkeypatch.setattr(outcome_storage, "drop_unusable", lambda: None)
    monkeypatch.setattr(
        outcome_storage, "connection", SimpleNamespace(connection=found)
    )
    assert outcome_storage.session_lost("same") is lost
    assert outcome_storage.session_lost(None)


def test_the_wait_ends_and_a_refusal_never_waits(away):
    """A lasting outage raises its error; so does a refusal, at once."""

    def store():
        """Refuse always."""
        raise OperationalError("refused")

    with pytest.raises(OperationalError):
        outcome_storage.store_outcome(store)
    assert 0 < away.now - 100 <= outcome_storage.WAIT_SECONDS
    away.pauses, away.gone = 0, False
    with pytest.raises(OperationalError):
        outcome_storage.store_outcome(store)
    assert away.pauses == 0


def test_the_wait_fits_the_claims_and_the_liveness_probe():
    """No claim runs out, and no process looks dead, because of the wait."""
    wait, helper, connect = outcome_storage.WAIT_SECONDS, 30, 5
    assert wait < lifetime.LEASE_SECONDS - lifetime.PULSE_SECONDS
    assert (
        family_mail_bulk.SEND_CUTOFF_SECONDS + helper + wait
        <= family_mail_bulk.SEND_LEASE_SECONDS
    )
    assert helper + wait + connect < MAX_AGE_SECONDS


@pytest.mark.parametrize("back", [103, 1000])
def test_a_batch_waits_once_and_asks_once_a_second(away, monkeypatch, caplog, back):
    """The answers are stored in order when it is back, else left to recovery."""

    @contextmanager
    def work():
        """The transaction can't even begin while the database is away."""
        if away.now < back:
            raise OperationalError("connection refused")
        away.gone = False
        yield

    @contextmanager
    def savepoint():
        """No real savepoint is needed."""
        yield

    monkeypatch.setattr(family_mail_bulk, "work_transaction", work)
    monkeypatch.setattr(family_mail_bulk.transaction, "atomic", savepoint)
    monkeypatch.setattr(family_mail_bulk, "_recorded", lambda item: False)
    items = [SimpleNamespace(row="a full row") for _ in range(3)]
    stored = []
    family_mail_bulk.record_outcomes(items, stored.append)
    errors = [record for record in caplog.records if record.levelname == "ERROR"]
    if back == 103:
        assert stored == items and away.pauses == 3 and not errors
    else:
        assert not stored and len(errors) == 3
        assert away.pauses < outcome_storage.WAIT_SECONDS
        # Nothing of it was stored, so it must not halt sending either.
        assert [item.row for item in items] == [None] * 3


def test_a_batch_tried_one_by_one_stops_with_the_wait(away, monkeypatch):
    """Once the wait is over, no email costs another connection attempt."""
    tries = []

    @contextmanager
    def work():
        """The chunk fails of its own; then the database goes away for good."""
        tries.append(away.now)
        if len(tries) == 1:
            away.gone = False
            yield
            raise RuntimeError("the chunk's own failure")
        away.gone = True
        raise OperationalError("connection refused")

    @contextmanager
    def savepoint():
        """No real savepoint is needed."""
        yield

    monkeypatch.setattr(family_mail_bulk, "work_transaction", work)
    monkeypatch.setattr(family_mail_bulk.transaction, "atomic", savepoint)
    items = [SimpleNamespace(row="a full row") for _ in range(20)]
    family_mail_bulk.record_outcomes(items, lambda item: None)
    assert [item.row for item in items] == [None] * 20
    # The chunk's, then only the first email's, once a second.
    assert len(tries) == 1 + outcome_storage.WAIT_SECONDS
