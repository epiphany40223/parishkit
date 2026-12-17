"""What a failed Family submit's records say, without a database (#3317).

The database half (the durable entry, the incident and its end) is in
``database/test_submit_failure_postgresql.py``.
"""

import json
import logging
from types import SimpleNamespace

import psycopg
import pytest
from django.db import OperationalError
from django.http import UnreadablePostError

from parishkit.stewardship.accounts.limiting import LimiterUnavailable
from parishkit.stewardship.audit.log_details import explain
from parishkit.stewardship.audit.schemas import ContextKind, sanitize
from parishkit.stewardship.observability import Event, SafeJsonFormatter, emit
from parishkit.stewardship.responses import submit_failures
from parishkit.stewardship.responses.submit_failures import record_submit_failure

from .log_samples import sample

SAMPLE = sample(Event.FAMILY_SUBMIT_FAILED)["context"]


def lines(caplog):
    """The process log's lines, as the server writes them."""
    return [json.loads(SafeJsonFormatter().format(record)) for record in caplog.records]


def test_a_database_that_is_down_is_not_asked_again(caplog, monkeypatch):
    """One line with what is known; no further connection, no entry, no raise."""

    def asked(*args, **kwargs):
        raise AssertionError("The database was asked.")

    monkeypatch.setattr(submit_failures.transaction, "atomic", asked)
    error = OperationalError("private text")
    error.__cause__ = psycopg.errors.AdminShutdown("private text")
    session = SimpleNamespace(family_id=None, mode="production")
    with caplog.at_level(logging.INFO):
        told = record_submit_failure(SimpleNamespace(family_session=session), error)
    assert told is False
    (line,) = lines(caplog)
    assert line["message"] == "family_submit_failed"
    assert line["extra"]["failure_kind"] == "database_unavailable"
    assert line["extra"]["submit"] == {
        "route": "family:submit",
        "sqlstate": "57P01",
        "mode": "production",
    }
    assert "private" not in json.dumps(line)


def test_a_failure_before_admission_names_no_family_and_stays_a_line(caplog):
    """Without an admitted Family nothing durable can be written, so no
    unauthenticated request can fill the log or open an incident."""
    with caplog.at_level(logging.INFO):
        assert not record_submit_failure(SimpleNamespace(), KeyError("private text"))
    (line,) = lines(caplog)
    assert line["extra"]["error_class"] == "builtins.KeyError"
    assert line["extra"]["submit"] == {"route": "family:submit"}


def test_a_browser_that_went_away_is_not_a_failure(caplog):
    """A phone that drops while sending its answers is no fault to report."""
    with caplog.at_level(logging.INFO):
        record_submit_failure(SimpleNamespace(), UnreadablePostError("gone"))
    assert not caplog.records


def test_a_sign_in_service_that_is_not_ready_still_leaves_its_line(caplog):
    with caplog.at_level(logging.INFO):
        record_submit_failure(SimpleNamespace(), LimiterUnavailable())
    (line,) = lines(caplog)
    assert line["message"] == "family_submit_failed"


@pytest.mark.parametrize(
    "facts",
    [
        {"route": "family:submit", "sqlstate": "private"},
        {"route": "family:submit", "family_duid": "Private"},
        {"route": "family:submit", "answers": {}},
        {"route": "/family/submit"},
    ],
)
def test_the_line_admits_only_its_closed_facts(facts):
    with pytest.raises(ValueError, match="closed facts"):
        emit(Event.FAMILY_SUBMIT_FAILED, submit=facts)


@pytest.mark.parametrize("key", ["route", "failure_kind", "family_duid", "mode"])
def test_the_entry_always_says_where_what_who_and_which_mode(key):
    assert sanitize(ContextKind.FAMILY_SUBMIT, SAMPLE)["family_duid"] == 1
    without = {name: value for name, value in SAMPLE.items() if name != key}
    with pytest.raises(ValueError, match="failed submit names"):
        sanitize(ContextKind.FAMILY_SUBMIT, without)


def test_system_logs_says_which_family_and_when_it_was_testing():
    context = sanitize(ContextKind.FAMILY_SUBMIT, SAMPLE)
    assert explain("family_submit", context) == (
        "Family DUID 1 could not submit their response. Details: category: "
        "database write refused; error: django.db.utils.IntegrityError; "
        "database code 23514."
    )
    testing = explain("family_submit", context | {"mode": "testing"})
    assert testing.startswith(
        "Family DUID 1 could not submit their test answers (Testing)."
    )
