"""Finishing setup's Load again for a failed final load (#2506), without a database.

The step rows and words (setup_finishing), whether the page offers Load
again (setup_load_again.offer), the retry's admission (setup_final_tasks.
retry_finalization) and the view's closed fields. The SQL guard and the
whole path through a real failed load are in
database/test_setup_load_again_postgresql.py.
"""

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.test import RequestFactory

from parishkit.stewardship.accounts import setup_finishing
from parishkit.stewardship.accounts.setup_finishing import (
    LOAD_AGAIN_CHANGED,
    LOAD_AGAIN_LIMIT,
    LOAD_AGAIN_READY,
    finishing,
    source_advice,
)
from parishkit.stewardship.source.setup_final_tasks import MAX_MANUAL_RETRIES

from .test_setup_finishing import by_key, status

FROZEN = (
    Path(__file__).resolve().parents[2]
    / "src/parishkit/stewardship/schema/migrations/0205_setup_final_load_again.sql"
)


def failed(load_again=LOAD_AGAIN_READY, **changes):
    """A final load a worker took that failed for good, as the page reads it."""
    return {
        "id": uuid4(),
        "state": "failed",
        "phase": "fetching",
        "progress": None,
        "retry_sequence": 0,
        "failure": "invalid_payload",
        "load_again": load_again,
    } | changes


def test_a_failed_final_load_offers_load_again_first():
    """The failed step's advice starts with Load again, and the row carries
    the run to retry and a fresh request key for its form."""
    source = failed()
    result = finishing(status(prepared=True, source=source))
    row = by_key(result)["source"]
    assert row["state"] == "failed" and result["overall"] == "failed"
    assert str(row["explanation"]) == (
        "ParishSoft sent parish data that could not be read."
    )
    text = str(row["advice"])
    assert text.startswith("Load again to run the final parish data load once more.")
    assert "If it keeps failing, cancel this setup, then start a new setup." in text
    assert row["load_again"] == LOAD_AGAIN_READY
    assert str(row["note"]) == "You can load again up to 3 times."
    assert row["task_id"] == source["id"]
    again = by_key(finishing(status(prepared=True, source=source)))["source"]
    assert again["request_key"] != row["request_key"]
    assert result["failures"] == [row] and result["rerunning"] is None
    # Only the final load's step offers it.
    others = [step for step in result["steps"] if step["key"] != "source"]
    assert not any(step.get("load_again") for step in others)


@pytest.mark.parametrize(
    "state,reason",
    [
        (LOAD_AGAIN_LIMIT, "has already run again 3 times, the most one setup"),
        (
            LOAD_AGAIN_CHANGED,
            "This setup can no longer load again.",
        ),
    ],
)
def test_an_unavailable_load_again_says_why_and_keeps_cancel(state, reason):
    """Past the limit, or for a changed setup, the button stays with its
    reason and the words go back to Cancel setup."""
    row = by_key(finishing(status(prepared=True, source=failed(state))))["source"]
    assert row["load_again"] == state
    assert reason in str(row["note"])
    assert row["advice"] == setup_finishing.SOURCE_FAILED_NEXT
    assert "Load again" not in f"{row['explanation']} {row['advice']}"


def test_a_load_that_did_not_fail_for_good_offers_no_load_again():
    """A cancelled or abandoned load is not offered Load again."""
    source = failed(None, state="cancelled", failure=None)
    result = finishing(status(prepared=True, source=source))
    row = by_key(result)["source"]
    assert row["state"] == "failed" and row["load_again"] is None
    assert not {"task_id", "request_key", "note"} & row.keys()


@pytest.mark.parametrize(
    "state,phase",
    [("queued", "unspecified"), ("running", "fetching"), ("retry_wait", "fetching")],
)
def test_a_load_again_that_runs_keeps_its_place(state, phase):
    """While the retry runs, the panel stays and says so, with how many of
    Load again's runs are used."""
    source = failed(None, state=state, phase=phase, retry_sequence=1, failure=None)
    result = finishing(status(prepared=True, source=source))
    rows = by_key(result)
    assert result["overall"] == "working"
    assert str(result["rerunning"]["used"]) == "Load again has been used 1 of 3 times."
    assert rows["source"]["state"] != "failed" and result["failures"] == []


def test_a_completed_setup_is_not_retried():
    """Completion shows the result, not a running Load again."""
    source = failed(None, state="succeeded", retry_sequence=2, failure=None)
    result = finishing(status(prepared=True, source=source), completed=True)
    assert result["overall"] == "completed" and result["rerunning"] is None


def test_a_retry_that_fails_again_offers_load_again_again():
    """A failed retry is a failed step like the first one."""
    source = failed(retry_sequence=1)
    result = finishing(status(prepared=True, source=source))
    row = by_key(result)["source"]
    assert result["overall"] == "failed" and result["rerunning"] is None
    assert row["load_again"] == LOAD_AGAIN_READY
    assert str(row["note"]) == "Load again has been used 1 of 3 times."


def test_a_retry_that_fails_again_changes_the_signature():
    """A retry that fails exactly as the run before it shows the same rows,
    but its page must reload to carry the new run to retry."""
    first = finishing(status(prepared=True, source=failed(retry_sequence=1)))
    again = finishing(status(prepared=True, source=failed(retry_sequence=2)))
    assert first["signature"] != again["signature"]
    same = finishing(status(prepared=True, source=failed(retry_sequence=1)))
    assert same["signature"] == first["signature"]


def test_the_sql_limit_is_the_python_limit():
    """The frozen predicate allows the same number of retries as Python, so
    the page never offers a Load again that SQL refuses, or the reverse."""
    text = FROZEN.read_text(encoding="utf-8")
    assert text.count(f"$3 BETWEEN 1 AND {MAX_MANUAL_RETRIES} AND EXISTS") == 1
    assert text.count("BETWEEN") == 1


def test_the_advice_starts_with_load_again_only_when_offered():
    """The default words are the way back through a new setup."""
    source = {"failure": "provider_timeout"}
    assert str(source_advice(source)).startswith("Cancel this setup")
    assert str(source_advice(source, offered=True)).startswith("Load again to run")


def run_status(state="failed", retry_sequence=0):
    """A final load's newest run as finalization_status reads it."""
    return {
        "id": uuid4(),
        "root_id": uuid4(),
        "state": state,
        "retry_sequence": retry_sequence,
        "initiated_by_id": uuid4(),
    }


@pytest.fixture
def scope(monkeypatch):
    """Stub the prepared setup's scope check and SQL's predicate."""
    from parishkit.stewardship.accounts import setup_load_again

    checks = SimpleNamespace(error=None, admitted=True, asked=[])

    def require(store, preparation_id):
        """The scope check: raises the chosen error, if any."""
        if checks.error is not None:
            raise checks.error

    def admitted(run):
        """SQL's predicate, recording the run it was asked about."""
        checks.asked.append(run["id"])
        return checks.admitted

    monkeypatch.setattr(setup_load_again, "require_prepared_setup", require)
    monkeypatch.setattr(setup_load_again, "admitted", admitted)
    return checks


def test_offer_is_ready_only_when_python_and_sql_both_admit(scope):
    """Ready only for a failed run within the limit whose setup holds."""
    from parishkit.stewardship.accounts.setup_load_again import offer

    assert offer(None, uuid4(), run_status()) == LOAD_AGAIN_READY
    for state in ("queued", "running", "retry_wait", "succeeded", "cancelled"):
        assert offer(None, uuid4(), run_status(state)) is None
    assert offer(None, uuid4(), run_status(retry_sequence=3)) == LOAD_AGAIN_LIMIT
    assert offer(None, uuid4(), run_status(retry_sequence=2)) == LOAD_AGAIN_READY
    scope.admitted = False
    assert offer(None, uuid4(), run_status()) == LOAD_AGAIN_CHANGED
    scope.admitted = True
    from parishkit.config import ConfigError

    for error in (PermissionError("x"), LookupError("x"), ConfigError("x")):
        scope.error = error
        assert offer(None, uuid4(), run_status()) == LOAD_AGAIN_CHANGED


@pytest.fixture
def retried(monkeypatch):
    """Capture retry_finalization's admission and stub its scope check."""
    from parishkit.stewardship.source import setup_final_tasks

    seen = SimpleNamespace(admit=None, owner=uuid4(), error=None, call=None)

    def retry_failed(**call):
        """Record the call; its admission is checked by the test."""
        seen.call = call
        seen.admit = call["admit"]
        return "status"

    def require_final_task(status, *, store):
        """The task and setup scope check: the owner, or the chosen error."""
        if seen.error is not None:
            raise seen.error
        return SimpleNamespace(owner_id=seen.owner)

    monkeypatch.setattr(setup_final_tasks, "retry_failed", retry_failed)
    monkeypatch.setattr(setup_final_tasks, "require_final_task", require_final_task)
    return seen


def test_retry_admission_needs_the_owner_and_the_limit(retried):
    """The retry is the owner's, within the limit, and its scope check's
    refusal propagates; a replay of the same key is admitted."""
    from parishkit.stewardship.source.setup_final_tasks import retry_finalization

    run_id, key, correlation = uuid4(), uuid4(), uuid4()
    answer = retry_finalization(
        "store",
        run_id,
        request_key=key,
        actor_id=retried.owner,
        correlation_id=correlation,
    )
    assert answer == "status"
    assert retried.call | {"admit": None} == {
        "run_id": run_id,
        "command_id": key,
        "actor_id": retried.owner,
        "correlation_id": correlation,
        "admit": None,
    }
    admit = retried.admit
    for sequence, admitted in ((0, True), (2, True), (3, False), (7, False)):
        assert admit("explicit_retry", SimpleNamespace(retry_sequence=sequence)) is (
            admitted
        )
    assert admit("explicit_retry_replay", SimpleNamespace(retry_sequence=3)) is True
    assert admit("enqueue", SimpleNamespace(retry_sequence=0)) is False
    # Another Administrator is refused.
    retry_finalization(
        "store", run_id, request_key=key, actor_id=uuid4(), correlation_id=correlation
    )
    assert retried.admit("explicit_retry", SimpleNamespace(retry_sequence=0)) is False
    retried.error = PermissionError("Setup finalization task binding differs.")
    with pytest.raises(PermissionError):
        retried.admit("explicit_retry", SimpleNamespace(retry_sequence=0))


@pytest.fixture
def view(monkeypatch):
    """The Finishing setup view with its runtime and both actions stubbed."""
    from parishkit.stewardship.accounts import setup_cancellation_views as module

    calls = []
    service = SimpleNamespace(configured=lambda: False)
    monkeypatch.setattr(module, "runtime", lambda: service)
    monkeypatch.setattr(
        module, "load_again", lambda *args, **kwargs: calls.append(("again", kwargs))
    )
    monkeypatch.setattr(
        module, "cancel_finalizing_setup", lambda *args: calls.append(("cancel", args))
    )

    def submit(values):
        """POST ``values`` and return the response and the actions called."""
        request = RequestFactory().post("/admin/setup/finishing", values)
        request._dont_enforce_csrf_checks = True
        calls.clear()
        return module.setup_cancellation(request), list(calls)

    return submit


def test_the_view_closes_load_agains_fields(view):
    """Load again takes exactly its four fields, each a UUID; anything else
    is refused before either action runs, and Cancel setup is unchanged."""
    attempt, task, key = uuid4(), uuid4(), uuid4()
    fields = {
        "attempt": str(attempt),
        "action": "load_again",
        "task": str(task),
        "request_key": str(key),
    }
    response, calls = view(fields)
    assert response.status_code == 302 and response["Location"] == (
        "/admin/setup/finishing"
    )
    assert calls == [("again", {"task_id": task, "request_key": key})]
    for values in (
        fields | {"extra": "1"},
        fields | {"request_key": "not-a-key"},
        {key: value for key, value in fields.items() if key != "task"},
        fields | {"action": "something_else"},
    ):
        response, calls = view(values)
        assert response.status_code == 400 and calls == [], values
    response, calls = view({"attempt": str(attempt)})
    assert response.status_code == 302 and [name for name, _ in calls] == ["cancel"]
