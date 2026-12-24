"""``/status``, the one address an outside monitor asks (#3764).

The operations spec, "Status for an outside monitor", says what each state
answers. Reading the records as web's own login is in
``database/test_system_health_records_postgresql.py``.
"""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event as Signal
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from django.db import OperationalError
from django.test import Client

from parishkit.stewardship import health_probe, outside_status
from parishkit.stewardship.observability import SafeJsonFormatter
from parishkit.stewardship.outside_status import OutsideStatus, failing_parts
from parishkit.stewardship.runtime_health import RuntimeHealth
from parishkit.stewardship.service_status import NOT_RUNNING_SECONDS
from parishkit.stewardship.system_health import (
    BACKGROUND_SERVICES,
    CORE_SERVICES,
    failing_services,
)

NOW = datetime(2026, 10, 6, 15, 0, tzinfo=UTC)


def row(service, process="main", *, age=0, started=600, sender="running"):
    """A status record that last reported ``age`` seconds before NOW."""
    return {
        "service": service,
        "process": process,
        "target": None,
        "started_at": NOW - timedelta(seconds=started),
        "reported_at": NOW - timedelta(seconds=age),
        "application_version": "1.4.2",
        "debug_logging": False,
        "sender_state": sender if service == "mail-dispatch" else None,
        "sender_since": None,
        "sender_until": None,
    }


def services(**ages):
    """Every background process's record; ``ages`` by name, None leaves it out."""
    processes = {
        "worker": ("worker", "main"),
        "source": ("worker", "source"),
        "scheduler": ("scheduler", "main"),
        "mail": ("mail-dispatch", "main"),
        "mail_2": ("mail-dispatch", "mail"),
    }
    return [
        row(*process, age=ages.get(name, 0))
        for name, process in processes.items()
        if ages.get(name, 0) is not None
    ]


def runtime(client=None):
    """A web runtime with a Valkey that answers."""
    client = client or Mock(ping=Mock(return_value=True))
    return RuntimeHealth(SimpleNamespace(), object(), client, b"t" * 43)


@pytest.fixture
def stopped(monkeypatch):
    """The parts the database says are failing; an exception is raised."""
    answer = SimpleNamespace(value=(), asked=0)

    def read():
        answer.asked += 1
        if isinstance(answer.value, Exception):
            raise answer.value
        return answer.value

    monkeypatch.setattr(outside_status, "_failing_services", read)
    return answer


# --- Which services count ----------------------------------------------------


def test_a_service_counts_as_stopped_when_system_health_says_not_running():
    """One rule and one limit for both, and web is not asked after itself."""
    assert BACKGROUND_SERVICES == ("worker", "scheduler", "mail-dispatch")
    assert set(CORE_SERVICES) - set(BACKGROUND_SERVICES) == {"web"}
    assert failing_services(services(), NOW) == ()
    just = NOT_RUNNING_SECONDS
    assert failing_services(services(scheduler=just), NOW) == ()
    assert failing_services(services(scheduler=just + 1), NOW) == ("scheduler",)
    # Either process of a service that runs two.
    assert failing_services(services(source=just + 1), NOW) == ("worker",)
    assert failing_services(services(mail_2=just + 1), NOW) == ("mail-dispatch",)
    # None that ever reported, as on a server where nothing was started.
    assert failing_services(services(scheduler=None), NOW) == ("scheduler",)
    assert failing_services([], NOW) == BACKGROUND_SERVICES


@pytest.mark.parametrize(
    ("starts", "every", "failing"),
    [
        (1, 65, ()),
        # An update that was abandoned, and one more.
        (3, 65, ()),
        (4, 65, ("worker",)),
        # Docker waits a minute at most between two starts of a loop.
        (60, 65, ("worker",)),
        (4, 199, ("worker",)),
        # Each runs for longer than three minutes: not seen here.
        (60, 201, ()),
    ],
)
def test_a_service_that_keeps_restarting_is_not_ok(starts, every, failing):
    """Every start writes a current record before any work is done."""
    rows = services(worker=None)
    rows += [row("worker", age=every * n, started=every * n + 2) for n in range(starts)]
    assert failing_services(rows, NOW) == failing


def test_a_service_that_has_settled_after_several_restarts_is_ok():
    """As after a short stop of Valkey, once the last start is 3 minutes old."""
    limit = NOT_RUNNING_SECONDS
    for age, failing in ((limit, ("scheduler",)), (limit + 1, ())):
        rows = services(scheduler=None)
        rows += [row("scheduler", started=age + 5 * n) for n in range(5)]
        assert failing_services(rows, NOW) == failing


def test_a_second_process_given_up_is_no_failure():
    """Mail dispatch set to one sender: its old record is ignored once the main
    process has run long enough for a second one to have reported."""
    limit = NOT_RUNNING_SECONDS
    for started, failing in ((limit, ("mail-dispatch",)), (limit + 1, ())):
        rows = [r for r in services() if r["service"] != "mail-dispatch"]
        rows.append(row("mail-dispatch", started=started))
        rows.append(row("mail-dispatch", "mail", age=started + 20, started=9000))
        assert failing_services(rows, NOW) == failing
    # One that this main process did start, and that then stopped.
    rows[-1] = row("mail-dispatch", "mail", age=limit + 1, started=limit + 1)
    rows[-2] = row("mail-dispatch", started=limit + 20)
    assert failing_services(rows, NOW) == ("mail-dispatch",)


def test_a_restart_and_a_sender_that_only_waits_are_no_failure():
    """The record a restart left behind counts for nothing beside the new one."""
    rows = [*services(), row("worker", age=4000, started=9000)]
    assert failing_services(rows, NOW) == ()
    for state in ("outage_paused", "gmail_held", "daily_limit"):
        rows = [r for r in services() if r["service"] != "mail-dispatch"]
        rows.append(row("mail-dispatch", sender=state))
        assert failing_services(rows, NOW) == (), state


def test_a_halted_sender_counts_while_it_runs():
    """Either of the two; what a sender said before its restart does not."""
    others = [r for r in services() if r["service"] != "mail-dispatch"]
    second = row("mail-dispatch", "mail", sender="halted")
    assert failing_services([*others, row("mail-dispatch"), second], NOW) == (
        "mail-halted",
    )
    old = row("mail-dispatch", age=90, started=9000, sender="halted")
    assert failing_services([*others, row("mail-dispatch"), old], NOW) == ()
    gone = row("mail-dispatch", age=NOT_RUNNING_SECONDS + 1, sender="halted")
    assert failing_services([*others, gone], NOW) == ("mail-dispatch",)


@pytest.mark.parametrize("due", [True, False])
def test_the_read_has_its_limits_and_a_halt_counts_only_with_email_due(
    monkeypatch, due
):
    """In Production with a campaign that is scheduled or open; the query is
    made only while a sender is halted."""
    from parishkit.stewardship.accounts import runtime_models, sessions
    from parishkit.stewardship.jobs import service_status_models

    cursor = MagicMock()
    connection = Mock(cursor=Mock(return_value=cursor))
    rows, campaigns = services(), Mock()
    campaigns.filter.return_value.exists.return_value = due
    records = Mock()
    records.filter.return_value.values.side_effect = lambda: rows
    monkeypatch.setattr("django.db.connection", connection)
    monkeypatch.setattr(sessions, "database_now", lambda: NOW)
    monkeypatch.setattr(
        service_status_models, "ServiceStatus", SimpleNamespace(objects=records)
    )
    monkeypatch.setattr(
        runtime_models, "SystemConfiguration", SimpleNamespace(objects=campaigns)
    )
    assert outside_status._failing_services() == ()
    execute = cursor.__enter__.return_value.execute
    assert [call.args[0] for call in execute.call_args_list] == [
        "SET statement_timeout='2s'",
        "SET lock_timeout='1s'",
    ]
    campaigns.filter.assert_not_called()
    rows[-1]["sender_state"] = "halted"
    assert outside_status._failing_services() == (("mail-halted",) if due else ())
    campaigns.filter.assert_called_once_with(
        mode="production", current_campaign__state__in=("scheduled", "active")
    )


# --- What fails, and what the log says of it ----------------------------------


def test_each_part_is_checked_even_when_another_fails(stopped):
    client = Mock(ping=Mock(return_value=True))
    assert failing_parts(client) == {}
    stopped.value = ("worker", "scheduler")
    assert set(failing_parts(client)) == {"worker", "scheduler"}
    client.ping.side_effect = OSError("private-valkey-text")
    assert set(failing_parts(client)) == {"worker", "scheduler", "valkey"}
    stopped.value = OperationalError("private-database-text")
    assert set(failing_parts(client)) == {"database", "valkey"}
    client.ping = Mock(return_value=b"no")
    assert set(failing_parts(client)) == {"database", "valkey"}


def test_a_sql_limit_that_stopped_the_read_is_named(stopped):
    """What was stopped, the limit and the time it took (PS-R-014)."""
    error = OperationalError("canceling")
    error.__cause__ = cause = Exception("canceling statement")
    cause.sqlstate = "57014"
    cause.diag = SimpleNamespace(
        message_primary="canceling statement due to statement timeout"
    )
    stopped.value = error
    failing = failing_parts(Mock(ping=Mock(return_value=True)))
    assert failing == {
        "database": {
            "timeout": "statement_timeout",
            "limit_seconds": 2,
            "elapsed_seconds": 1,
        }
    }


def test_the_log_has_one_line_for_each_change_and_none_for_each_ask(stopped, caplog):
    status, client = OutsideStatus(), Mock(ping=Mock(return_value=True))

    def lines(value):
        """What two checks in a row log while the services say ``value``."""
        stopped.value = value
        caplog.clear()
        for _ in range(2):
            assert status._observe(client) is (not value)
        records = [r for r in caplog.records if r.name == "parishkit.stewardship"]
        texts = [SafeJsonFormatter().format(record) for record in records]
        assert not any("private" in text for text in texts)
        return sorted(
            (record.levelname, json.loads(text)["extra"]["failure_kind"])
            for record, text in zip(records, texts, strict=True)
        )

    with caplog.at_level(logging.INFO, logger="parishkit.stewardship"):
        # All well from the start is no change.
        assert lines(()) == []
        assert lines(("worker",)) == [("ERROR", "outside_status_worker_stopped")]
        assert lines(("worker", "scheduler", "mail-dispatch")) == [
            ("ERROR", "outside_status_mail_sender_stopped"),
            ("ERROR", "outside_status_scheduler_stopped"),
        ]
        assert lines(("mail-halted",)) == [
            ("ERROR", "outside_status_mail_sender_halted")
        ]
        assert lines(OperationalError("private")) == [
            ("ERROR", "outside_status_database_unavailable")
        ]
        assert lines(()) == [("INFO", "outside_status_ok_again")]
        client.ping.return_value = False
        assert status._observe(client) is False
    assert "outside_status_valkey_unavailable" in SafeJsonFormatter().format(
        caplog.records[-1]
    )


# --- One asker at a time ------------------------------------------------------


def test_many_asks_cost_one_check(stopped):
    """A failure is kept as long as a success, so a dead database is not hammered."""
    for value in ((), OperationalError("down")):
        stopped.value, stopped.asked = value, 0
        site = runtime()
        assert {site.status_ok() for _ in range(50)} == {not value}
        assert stopped.asked == 1


@pytest.fixture
def timed(monkeypatch):
    """A clock, and a check that takes ``takes`` seconds of it to end.

    Joining a check's thread passes the time until it ends or the wait does;
    ``during`` runs in between, as another asker would. ``value`` is what the
    check finds, ``asked`` how many ran and ``waited`` how long askers did.
    """
    clock = SimpleNamespace(
        now=1000.0, takes=0, value=True, asked=0, waited=0, during=None, thread=None
    )

    class Check:
        """Stands in for ``threading.Thread``."""

        def __init__(self, *, target, args, daemon):
            assert daemon
            self.run, self.ends = lambda: target(*args), None

        def start(self):
            clock.asked += 1
            self.ends, clock.thread = clock.now + clock.takes, self

        def join(self, wait):
            clock.waited += min(wait, self.ends - clock.now)
            if clock.during:
                clock.during()
            clock.now = min(clock.now + wait, self.ends)
            if clock.now >= self.ends:
                self.run()

    def found(client):
        """The parts a check finds failing."""
        return {} if clock.value else {"database": {}}

    monkeypatch.setattr(health_probe, "monotonic", lambda: clock.now)
    monkeypatch.setattr(health_probe, "Thread", Check)
    monkeypatch.setattr(outside_status, "failing_parts", found)
    return clock


def kinds(caplog):
    """The failure kinds logged since the last call."""
    texts = [SafeJsonFormatter().format(r) for r in caplog.records]
    caplog.clear()
    return [json.loads(text)["extra"]["failure_kind"] for text in texts]


@pytest.mark.parametrize("value", [True, False])
def test_an_answer_serves_every_caller_for_fifteen_seconds(timed, value):
    """A failure as long as a success, so neither is asked for more often."""
    status, timed.value = OutsideStatus(), value
    assert status.ok(None) is value and timed.asked == 1
    timed.now += 14.9
    assert status.ok(None) is value and timed.asked == 1
    timed.now += 0.1
    assert status.ok(None) is value and timed.asked == 2


def test_a_check_that_hangs_is_not_ok_once_the_last_answer_is_a_minute_old(
    timed, caplog
):
    """Its asker waits 3 seconds and nobody after it; the log says so once."""
    caplog.set_level(logging.INFO, logger="parishkit.stewardship")
    status = OutsideStatus()
    assert status.ok(None) is True
    answered, timed.takes = timed.now, 1e9
    timed.now = answered + 16
    assert status.ok(None) is True and timed.waited == 3
    assert timed.now == answered + 19
    [record] = caplog.records
    assert record.levelname == "ERROR"
    extra = json.loads(SafeJsonFormatter().format(record))["extra"]
    assert (extra["limit_seconds"], extra["elapsed_seconds"]) == (3, 3)
    assert kinds(caplog) == ["outside_status_check_hung"]
    for age, ok in ((59, True), (61, False), (9000, False)):
        timed.now = answered + age
        assert status.ok(None) is ok, age
    assert (timed.asked, timed.waited, kinds(caplog)) == (2, 3, [])
    # It ends after all.
    timed.thread.run()
    assert status.ok(None) is True
    assert kinds(caplog) == ["outside_status_ok_again"]


def test_a_monitor_that_asks_from_several_places_hears_ok_of_a_healthy_site(timed):
    """The last answer is hours old: it serves the others while the new check
    is within its 3 seconds, and not after them."""
    status = OutsideStatus()
    assert status.ok(None) is True
    timed.now += 9000
    timed.takes, others = 2.9, []
    timed.during = lambda: others.extend(status.ok(None) for _ in range(3))
    assert status.ok(None) is True and others == [True] * 3
    assert timed.asked == 2 and timed.waited == pytest.approx(2.9)
    timed.now += 9000
    timed.takes, timed.during = 1e9, None
    assert status.ok(None) is False and status.ok(None) is False


def test_an_unreachable_database_costs_one_wait_for_each_check(timed, caplog):
    """Its connection gives up after 5 seconds, past the asker's 3."""
    caplog.set_level(logging.INFO, logger="parishkit.stewardship")
    status, timed.takes, timed.value = OutsideStatus(), 5, False
    for ask in range(2):
        assert status.ok(None) is False
        assert timed.waited == 3 * (ask + 1)
        assert status.ok(None) is False
        timed.now += 2
        timed.thread.run()
        timed.now += 14
        assert status.ok(None) is False
        assert (timed.asked, timed.waited) == (ask + 1, 3 * (ask + 1))
        timed.now += 1
    assert kinds(caplog) == [
        "outside_status_check_hung",
        "outside_status_database_unavailable",
    ]


def test_the_first_askers_of_a_new_web_process_wait_for_its_first_check(monkeypatch):
    """Nobody is told "not ok" of a check that is still running."""
    status, entered, release = OutsideStatus(), Signal(), Signal()
    calls = []

    def parts(client):
        calls.append(True)
        entered.set()
        release.wait(2)
        return {}

    monkeypatch.setattr(outside_status, "failing_parts", parts)
    with ThreadPoolExecutor(4) as pool:
        answers = [pool.submit(status.ok, None) for _ in range(4)]
        assert entered.wait(2)
        release.set()
        assert [answer.result(5) for answer in answers] == [True] * 4
    assert calls == [True]


def test_a_first_check_that_hangs_holds_nobody_past_its_time(timed):
    """The wait is shared: whoever comes later waits only for the rest of it."""
    status, timed.takes = OutsideStatus(), 1e9
    assert status.ok(None) is False and timed.waited == 3
    assert status.ok(None) is False and timed.waited == 3


def test_a_connection_that_does_not_close_changes_no_answer(monkeypatch, caplog):
    monkeypatch.setattr(outside_status, "failing_parts", lambda _: {})
    broken = Mock(close_all=Mock(side_effect=OSError("private")))
    monkeypatch.setattr("django.db.connections", broken)
    assert OutsideStatus()._observe(None) is True
    assert [record.levelname for record in caplog.records] == ["WARNING"]


# --- The address --------------------------------------------------------------


def ask(settings, *, ok, method="get", **headers):
    """One request, as Django answers it, CSRF check included."""
    site = runtime()
    site._status.ok = lambda client: ok
    settings.STEWARDSHIP_HEALTH_RUNTIME = site
    return getattr(Client(enforce_csrf_checks=True), method)("/status", **headers)


@pytest.mark.parametrize(
    ("ok", "status", "body"), [(True, 200, b"ok\n"), (False, 503, b"not ok\n")]
)
def test_the_answer_says_ok_or_not_ok_and_nothing_else(
    settings, caplog, ok, status, body
):
    for headers in ({}, {"REMOTE_ADDR": "203.0.113.9"}, {"HTTP_ACCEPT": "text/html"}):
        response = ask(settings, ok=ok, **headers)
        assert (response.status_code, response.content) == (status, body)
        assert response["Cache-Control"] == "no-store"
        assert response["Content-Type"] == "text/plain"
        assert not response.cookies and not response.has_header("Vary")
    head = ask(settings, ok=ok, method="head")
    assert (head.status_code, head.content) == (status, b"")
    assert not caplog.records


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete", "options"])
def test_another_method_is_refused_without_a_check_or_a_line(settings, caplog, method):
    response = ask(settings, ok=True, method=method)
    assert response.status_code == 405 and response["Allow"] == "GET, HEAD"
    assert not response.content and not response.cookies
    assert not caplog.records


def test_a_web_without_its_runtime_is_not_ok(client):
    assert client.get("/status").status_code == 503
    assert client.get("/status/").status_code == 404


def test_plain_http_and_another_host_do_not_reach_it(settings):
    """The site's ordinary rules: HTTPS, and only its own name."""
    settings.ALLOWED_HOSTS = ["parish.example", "127.0.0.1"]
    settings.STEWARDSHIP_CANONICAL_HOST = "parish.example"
    assert ask(settings, ok=True, HTTP_HOST="parish.example").status_code == 200
    assert ask(settings, ok=True, HTTP_HOST="127.0.0.1").status_code == 400
    settings.SECURE_SSL_REDIRECT = True
    response = ask(settings, ok=True, HTTP_HOST="parish.example")
    assert response.status_code == 301
    assert response["Location"] == "https://parish.example/status"
