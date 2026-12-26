"""A Family's request waits a bounded time, in a bounded number of threads (#3753).

The database half (the real lock, what a refused Submit leaves behind) is in
``database/test_family_waits_postgresql.py``.
"""

import json
import logging
import re
import threading
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

import pytest
from django.test import RequestFactory

from parishkit.stewardship import activation_hold, family_waits
from parishkit.stewardship.accounts.authority import AuthorityChanging
from parishkit.stewardship.audit import timeouts
from parishkit.stewardship.campaigns.work_locks import WorkOrderBusy
from parishkit.stewardship.family_waits import FamilyWaits
from parishkit.stewardship.observability import SafeJsonFormatter
from parishkit.stewardship.responses import views
from parishkit.stewardship.runtime_budget import RuntimeBudget

SCRIPT = Path(family_waits.__file__).parent / "accounts/static/stewardship/family-v1.js"


@pytest.fixture(autouse=True)
def quiet_process(monkeypatch):
    """A change is being applied, no transaction is open, nothing was logged."""
    monkeypatch.setattr(activation_hold, "installation_running", lambda: True)
    closed = SimpleNamespace(in_atomic_block=False)
    monkeypatch.setattr(activation_hold, "connection", closed)
    monkeypatch.setattr(family_waits, "connection", closed)
    monkeypatch.setattr(family_waits, "_ended", family_waits._Ended())
    return closed


@pytest.fixture
def recorded(monkeypatch):
    """The durable entries asked for, without a database."""
    entries = []
    monkeypatch.setattr(
        timeouts,
        "record_timeout_within",
        lambda seconds, event, **facts: entries.append(facts),
    )
    return entries


def lines(caplog):
    """The process log's lines, as the server writes them."""
    return [json.loads(SafeJsonFormatter().format(record)) for record in caplog.records]


def test_the_server_answers_before_the_page_the_server_and_the_proxy_give_up():
    """The longest waits together leave Submit's own work plenty of time."""
    page = int(re.search(r"SUBMIT_MS = (\d+);", SCRIPT.read_text())[1]) / 1000
    longest = (
        family_waits.LOCK_SECONDS
        + family_waits.LEAST_LOCK_SECONDS
        + family_waits.CHANGE_SECONDS
        + activation_hold.POLL_SECONDS
        + family_waits.RECORD_WRITE_SECONDS
    )
    assert longest + 20 < page
    budget = RuntimeBudget()
    assert page < budget.server_timeout_seconds <= budget.proxy_timeout_seconds


def test_waits_for_a_change_leave_half_of_each_process_free():
    assert RuntimeBudget().web_threads >= family_waits.CHANGE_PLACES * 2


@pytest.mark.parametrize("threads,places", [(3, 1), (4, 2), (8, 4), (32, 4)])
def test_the_places_are_at_most_half_of_the_configured_threads(
    monkeypatch, threads, places
):
    monkeypatch.setattr(family_waits, "_places", None)
    family_waits.limit_places(threads)
    taken = [family_waits._places.acquire(blocking=False) for _ in range(threads)]
    assert taken.count(True) == places


def test_a_log_entry_that_cannot_be_written_costs_no_answer(monkeypatch):
    """No thread can be started for the entry, say."""

    def refused(*args, **kwargs):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(timeouts, "record_timeout_within", refused)
    FamilyWaits("family_form_lock").record_ended(WorkOrderBusy(25, 25))


def test_a_hundred_at_once_keep_only_the_places(monkeypatch, caplog):
    """In one process 4 of 100 wait and get through; 96 are told at once."""
    monkeypatch.setattr(activation_hold, "POLL_SECONDS", 0.01)
    applied, outcomes = threading.Event(), []

    def step():
        """Fails until the change is applied, as a check of the settings does."""
        if not applied.is_set():
            raise AuthorityChanging("synthetic")
        return "through"

    def family():
        try:
            outcomes.append(FamilyWaits().through_change(step))
        except AuthorityChanging:
            outcomes.append("refused")

    threads = [threading.Thread(target=family) for _ in range(100)]
    with caplog.at_level(logging.INFO):
        for thread in threads:
            thread.start()
        deadline = monotonic() + 4
        while len(outcomes) < 96 and monotonic() < deadline:
            threading.Event().wait(0.01)
        assert outcomes == ["refused"] * 96
        applied.set()
        for thread in threads:
            thread.join(5)
    assert outcomes.count("through") == family_waits.CHANGE_PLACES == 4
    # A refusal without a place says so at WARNING, never as an error.
    assert {(line["level"], line["extra"]["timeout"]) for line in lines(caplog)} == {
        ("WARNING", "configuration_activation")
    }
    # Every place is free again.
    assert FamilyWaits().through_change(step) == "through"


def test_a_place_is_given_back_when_the_wait_runs_out(monkeypatch):
    monkeypatch.setattr(activation_hold, "POLL_SECONDS", 0.001)
    monkeypatch.setattr(family_waits, "CHANGE_SECONDS", 0.01)

    def step():
        raise AuthorityChanging("synthetic")

    for _ in range(family_waits.CHANGE_PLACES + 1):
        with pytest.raises(AuthorityChanging):
            FamilyWaits().through_change(step)
    for _ in range(family_waits.CHANGE_PLACES):
        assert family_waits._places.acquire(blocking=False)
    for _ in range(family_waits.CHANGE_PLACES):
        family_waits._places.release()


def test_no_wait_inside_a_callers_transaction(quiet_process):
    """Waiting there would hold the very lock that the change needs."""
    quiet_process.in_atomic_block = True
    calls = []

    def step():
        calls.append(1)
        raise AuthorityChanging("synthetic")

    with pytest.raises(AuthorityChanging):
        FamilyWaits().through_change(step)
    assert calls == [1]


def test_the_tries_of_one_request_share_the_lock_limit(monkeypatch):
    """A second try gets what the first left over, and never less than 1 s."""
    limits, clock = [], iter([0, 10, 10, 30, 30, 30])

    @contextmanager
    def work_transaction(*, wait_seconds):
        limits.append(wait_seconds)
        yield

    monkeypatch.setattr(family_waits, "work_transaction", work_transaction)
    monkeypatch.setattr(family_waits, "monotonic", lambda: next(clock))
    waits = FamilyWaits()
    for _ in range(3):
        with waits.transaction():
            pass
    assert limits == [25, 15, 1]


def test_ten_ended_waits_are_ten_lines_and_one_entry(monkeypatch, recorded, caplog):
    """What, the limit and the wait, at WARNING; the next entry has the count."""
    now = [100.0]
    monkeypatch.setattr(family_waits, "monotonic", lambda: now[0])
    waits = FamilyWaits("family_submit_lock")
    with caplog.at_level(logging.INFO):
        for _ in range(10):
            waits.record_ended(WorkOrderBusy(25, 25.02))
    written = lines(caplog)
    assert len(written) == 10
    for line in written:
        assert (line["message"], line["level"]) == ("task_timed_out", "WARNING")
        assert line["extra"] == line["extra"] | {
            "timeout": "family_submit_lock",
            "limit_seconds": 25,
            "elapsed_seconds": 25,
        }
    entry = {
        "what": "lock_timeout",
        "level": "WARNING",
        "limit_seconds": 25,
        "elapsed_seconds": 25,
        "process_log": False,
    }
    assert recorded == [entry | {"count": 1}]
    now[0] += family_waits.RECORD_SECONDS
    waits.record_ended(WorkOrderBusy(25, 25.02))
    assert recorded[1] == entry | {"count": 10}


@pytest.mark.parametrize("path", ["form", "submit"])
@pytest.mark.parametrize("error", [WorkOrderBusy(25, 25), AuthorityChanging("x")])
def test_a_wait_that_runs_out_is_a_definite_refusal_and_no_failure(
    monkeypatch, recorded, path, error
):
    """The page reads it as "try again"; no failed submit is recorded."""

    def ended(self, step):
        raise error

    failures = []
    monkeypatch.setattr(FamilyWaits, "through_change", ended)
    monkeypatch.setattr(
        views, "record_submit_failure", lambda *args, **kwargs: failures.append(args)
    )
    body = {
        "form": {},
        "submit": {
            "baseline": "00000000-0000-4000-8000-000000000001",
            "answers": {},
        },
    }[path]
    request = RequestFactory().post(
        f"/family/{path}", json.dumps(body), content_type="application/json"
    )
    response = (views.start if path == "form" else views.submit)(request)
    assert response.status_code == 503
    assert json.loads(response.content) == {"error": "temporarily_unavailable"}
    # An expected answer: Django writes no ERROR line for it (request_scope).
    assert response.stewardship_activation_hold
    assert failures == []
    assert len(recorded) == isinstance(error, WorkOrderBusy)
