"""``/status``, the one address an outside monitor asks (#3764).

The operations spec, "Status for an outside monitor", says what each state
answers. Reading the records as web's own login is in
``database/test_system_health_records_postgresql.py``.
"""

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import cycle
from pathlib import Path
from threading import Event as Signal
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from django.db import OperationalError
from django.test import Client

from parishkit.stewardship import disk_space, health_probe, outside_status
from parishkit.stewardship.deployment import load_deployment
from parishkit.stewardship.disk_space import GB, DiskSpace
from parishkit.stewardship.observability import SafeJsonFormatter
from parishkit.stewardship.outside_status import (
    OUTAGE_GAP_SECONDS,
    OUTAGE_SECONDS,
    OutsideStatus,
    failing_parts,
    unbroken_since,
)
from parishkit.stewardship.runtime_health import RuntimeHealth
from parishkit.stewardship.runtime_valkey import web_acl
from parishkit.stewardship.service_status import NOT_RUNNING_SECONDS
from parishkit.stewardship.system_health import (
    BACKGROUND_SERVICES,
    CORE_SERVICES,
    failing_services,
)

ROOT = Path(__file__).parents[2]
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
    """A web runtime with a Valkey that answers, and a disk that can't be read."""
    client = client or Mock(ping=Mock(return_value=True))
    paths = load_deployment(environ={"PARISHKIT_ROOT": "/nonexistent"}).paths
    configuration = SimpleNamespace(paths=paths)
    return RuntimeHealth(configuration, object(), client, b"t" * 43)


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
    """In Production with a campaign that is scheduled or open; whether one is
    due is asked by itself only while a sender is halted."""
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
    outage = Mock(return_value=False)
    monkeypatch.setattr(outside_status, "_outage_lasts", outage)
    assert outside_status._failing_services() == ()
    execute = cursor.__enter__.return_value.execute
    assert [call.args[0] for call in execute.call_args_list] == [
        "SET statement_timeout='2s'",
        "SET lock_timeout='1s'",
    ]
    due_now = campaigns.filter.return_value
    due_now.exists.assert_not_called()
    outage.assert_called_once_with(NOW, due_now.values.return_value)
    rows[-1]["sender_state"] = "halted"
    assert outside_status._failing_services() == (("mail-halted",) if due else ())
    due_now.exists.assert_called_once_with()
    campaigns.filter.assert_called_with(
        mode="production", current_campaign__state__in=("scheduled", "active")
    )
    outage.return_value = True
    rows[-1]["sender_state"] = "outage_paused"
    assert outside_status._failing_services() == ("mail-outage",)
    # Google answered the other sender since, with its limit.
    rows[-2]["sender_state"] = "gmail_held"
    assert outside_status._failing_services() == ()
    # Not one that has stopped since.
    rows[-2]["reported_at"] -= timedelta(seconds=NOT_RUNNING_SECONDS + 1)
    assert outside_status._failing_services() == ("mail-dispatch", "mail-outage")


def test_an_outage_that_cannot_be_read_hides_nothing_and_is_logged_once(
    monkeypatch, caplog
):
    """A SQL limit or any other error: no outage, one WARNING until it works."""
    caplog.set_level(logging.INFO, logger="parishkit.stewardship")
    monkeypatch.setattr(outside_status, "_outage_unread", False)
    limit = OperationalError("canceling")
    limit.__cause__ = cause = Exception("canceling statement")
    cause.sqlstate = "57014"
    cause.diag = SimpleNamespace(
        message_primary="canceling statement due to statement timeout"
    )
    read = Mock(side_effect=[limit, limit, False, ValueError("private"), True])
    monkeypatch.setattr(outside_status, "_outage_lasts", read)
    answers = [outside_status._outage_counts([], NOW, None) for _ in range(5)]
    assert answers == [False] * 4 + [True]
    assert [record.levelname for record in caplog.records] == ["WARNING"] * 2
    first, second = (
        json.loads(SafeJsonFormatter().format(record))["extra"]
        for record in caplog.records
    )
    assert first["failure_kind"] == "outside_status_mail_outage_unread"
    assert (first["timeout"], first["limit_seconds"]) == ("statement_timeout", 2)
    assert second["failure_kind"] == first["failure_kind"]
    assert "private" not in str(second)


# --- A mail outage that lasts (#4280) ------------------------------------------


def ago(*minutes):
    """Times so many minutes before NOW."""
    return [NOW - timedelta(minutes=each) for each in minutes]


@pytest.mark.parametrize(
    ("failures", "began"),
    [
        ((), 0),
        ((3,), 3),
        # Two senders, each trying about every ten minutes, in any order.
        ((61, 5, 15, 25, 36, 46, 56, 4, 14), 61),
        # A restart of the server, and a silence too long for one.
        ((70, 60, 30, 10), 70),
        ((70, 60, 29, 10), 29),
        # An old outage, with nothing tried since.
        ((80, 70, 60, 50, 40, 31), 0),
        # The clock was set back: later times count as now.
        ((-20, -10, 5), 5),
        ((-20,), 0),
    ],
)
def test_an_outage_is_as_old_as_its_unbroken_tries(failures, began):
    assert unbroken_since(ago(*failures), NOW) == NOW - timedelta(minutes=began)


@pytest.mark.parametrize(
    ("failures", "emails", "accepted", "lasts"),
    [
        (range(5, 60, 10), "ab", None, False),
        (range(0, 61, 10), "ab", None, True),
        # Only one email can't be handed over: in all, or since the last silence.
        (range(0, 61, 10), "a", None, False),
        ((0, 10, 20, 30, 40, 50, 60, 91), "aaaaaaab", None, False),
        # An email of either sender went out, or did as the clock was set back.
        (range(5, 86, 10), "ab", 2, False),
        (range(5, 86, 10), "ab", -30, False),
        # One went out as the outage began, and none for an hour since.
        (range(5, 86, 10), "ab", 80, True),
        (range(5, 86, 10), "aaaaaaaab", 80, False),
        (range(5, 86, 10), "ab", 50, False),
        ((), "ab", None, False),
    ],
)
def test_an_outage_counts_after_an_hour_without_an_accepted_email(
    monkeypatch, failures, emails, accepted, lasts
):
    """The second query is made only for tries of two emails over an hour."""
    from parishkit.stewardship.jobs import outbox_models

    tries = list(zip(ago(*failures), cycle(emails), strict=False))
    last = None if accepted is None else ago(accepted)[0]
    asked = []

    def query(**conditions):
        """The two reads, told apart by the outcome they ask for."""
        asked.append(conditions["reason"])
        return Mock(
            values_list=Mock(return_value=tries),
            aggregate=Mock(return_value={"last": last}),
        )

    events = SimpleNamespace(objects=SimpleNamespace(filter=query))
    monkeypatch.setattr(outbox_models, "OutboxEvent", events)
    assert outside_status._outage_lasts(NOW, Mock()) is lasts
    second = lasts or accepted is not None
    assert asked == ["smtp_unavailable", "smtp_accepted"][: 1 + second]


def test_the_outage_limits_fit_the_mail_senders_pause_and_the_spec():
    """Two tries of a paused sender are never a silence."""
    from parishkit.stewardship.jobs.family_mail_delivery_tasks import (
        OUTAGE_RECOVERY_SECONDS,
    )

    # The cooldown, a held email's wait of up to 6 minutes, and the try itself.
    assert OUTAGE_RECOVERY_SECONDS + 360 + 60 < OUTAGE_GAP_SECONDS == 1800
    assert OUTAGE_SECONDS == 3600
    spec = (ROOT / "docs/specs/stewardship/operations/spec.md").read_text()
    assert "at most half an hour apart" in spec
    assert "A mail outage has lasted an hour in Production" in spec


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
        assert lines(("mail-outage",)) == [
            ("ERROR", "outside_status_mail_outage_lasts")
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


# --- The disk (#3768) ---------------------------------------------------------


class Valkey:
    """The commands a check uses, on a clock that a test moves."""

    def __init__(self):
        self.now, self.keys, self.asked = 0, {}, []

    def ping(self):
        return True

    def set(self, key, value, *, ex):
        self.asked.append("set")
        self.keys[key] = self.now + ex

    def delete(self, key):
        self.asked.append("delete")
        self.keys.pop(key, None)

    def exists(self, key):
        self.asked.append("exists")
        return int(self.keys.get(key, 0) > self.now)


def judged(client, free, **elsewhere):
    """Whether a check calls the 80 GB disk (limit 4 GB) nearly full."""
    disk = DiskSpace() if free is None else DiskSpace(80 * GB, int(free * GB))
    disk = replace(disk, **elsewhere)
    failing = failing_parts(client, lambda: disk)
    assert set(failing) <= {"disk"} and not failing.get("disk")
    return "disk" in failing


def test_only_a_nearly_full_disk_is_not_ok(stopped):
    """System health's own limit; its early warning, below 12 GB, is ok."""
    for free, full in ((41, False), (11.9, False), (4, False), (3.9, True), (0, True)):
        assert judged(Valkey(), free) is full, free
        state = DiskSpace(80 * GB, int(free * GB)).state()
        assert (state == disk_space.NEARLY_FULL) is full


def test_a_disk_with_room_costs_one_command(stopped):
    """The usual check only sees to it that no old state is left."""
    client = Valkey()
    assert not judged(client, 41) and not judged(client, 6)
    assert client.asked == ["delete"] * 2


def test_space_that_moves_about_the_limit_is_one_failure(stopped):
    """Ten minutes from the last reading below it, or 2 GB more at once."""
    client = Valkey()
    for minute, free, full in (
        (0, 4.1, False),
        (1, 3.9, True),
        (2, 4.1, True),
        (9, 3.9, True),
        (10, 4.5, True),
        (18, 5.9, True),
        (19, 5.9, False),
        (20, 3.9, True),
        (21, 6, False),
    ):
        client.now = minute * 60
        assert judged(client, free) is full, minute


def test_a_disk_that_had_room_again_is_not_ok_only_below_the_limit(stopped):
    """Seconds after it: neither space nearer the limit nor a failed reading
    brings the old failure back."""
    client = Valkey()
    readings = (3.9, 6.1, 5.9, 40, None, 40)
    assert [judged(client, free) for free in readings] == [True] + [False] * 5
    assert judged(client, 3.9) and judged(client, 5.9)


def test_every_web_process_gives_the_same_answer(stopped):
    """One saw the low reading, the other asks when the space is back above it."""
    client = Valkey()
    first, second = OutsideStatus(), OutsideStatus()
    below, above = (DiskSpace(80 * GB, free * GB // 10) for free in (39, 41))
    assert second.ok(client, lambda: above) is True
    assert first.ok(client, lambda: below) is False
    second.probe.ttl = 0
    assert second.ok(client, lambda: above) is False


def test_a_disk_that_was_not_read_begins_and_ends_nothing(stopped):
    """Late, refused or impossible: never "not ok" by itself."""
    client = Valkey()
    assert not judged(client, None)
    assert judged(client, 3.9) and judged(client, None)
    client.now = 600
    assert not judged(client, None)


def test_a_disk_without_the_database_is_not_judged(stopped):
    """The site may go on when only the uploads or the reports are full."""
    assert not judged(Valkey(), 1, database_elsewhere=True)
    assert judged(Valkey(), 1, backups_elsewhere=True)


def test_without_valkey_the_reading_decides(stopped):
    """No second wait for a Valkey that did not answer, and no error of its own."""
    client = Mock(ping=Mock(side_effect=OSError("private")))
    for free, parts in (
        (39, {"valkey", "disk"}),
        (41, {"valkey"}),
        (400, {"valkey"}),
    ):
        disk = DiskSpace(80 * GB, free * GB // 10)
        assert set(failing_parts(client, lambda disk=disk: disk)) == parts
    client.set.assert_not_called()
    client.exists.assert_not_called()
    client.delete.assert_not_called()
    # It answers the ping, and then no more.
    client = Mock(ping=Mock(return_value=True))
    for command in (client.set, client.exists, client.delete):
        command.side_effect = OSError("private")
    assert judged(client, 3.9)
    assert not judged(client, 4.1) and not judged(client, 40)


def test_the_address_judges_the_reading_of_system_health(stopped, monkeypatch, caplog):
    """The same reading, kept as long; the log names the part, with no figure."""
    caplog.set_level(logging.INFO, logger="parishkit.stewardship")
    asked = []

    def usage(path):
        asked.append(path)
        return SimpleNamespace(total=80 * GB, free=GB)

    monkeypatch.setattr(disk_space.shutil, "disk_usage", usage)
    site = runtime(Valkey())
    assert site.disk_space().free == GB
    assert site.status_ok() is False and len(asked) == 2
    [record] = caplog.records
    assert record.levelname == "ERROR"
    extra = json.loads(SafeJsonFormatter().format(record))["extra"]
    assert extra["failure_kind"] == "outside_status_disk_nearly_full"
    assert not {"total", "free"} & set(extra) and str(GB) not in str(extra)


def test_a_disk_that_cannot_be_read_is_ok(stopped):
    """The folders of this runtime do not exist."""
    site = runtime(Valkey())
    assert site.status_ok() is True
    assert site.disk_space().free is None


def test_web_may_keep_the_disks_state_with_the_rights_it_has():
    """No change of the server's ACL, which an update leaves as it is."""
    acl = web_acl(b"x" * 43).decode().split()
    assert {"+set", "+exists", "+del", "~stewardship:ops:v1:*"} <= set(acl)
    assert outside_status.DISK_KEY.startswith("stewardship:ops:v1:")


def test_the_spec_and_the_guide_say_how_long_not_ok_lasts():
    """Their figures are the code's."""
    minutes = outside_status.DISK_HOLD_SECONDS // 60
    room = f"{disk_space.CLEAR_BY // GB} GB"
    for name in (
        "docs/specs/stewardship/operations/spec.md",
        "docs/guides/stewardship-launch-runbooks.md",
        "src/parishkit/stewardship/help/en/system-health.md",
    ):
        text = " ".join((ROOT / name).read_text().split())
        assert f"{room} more than the limit" in text, name
        assert "ten minutes after" in text and minutes == 10, name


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

    def found(client, disk):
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

    def parts(client, disk):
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
    monkeypatch.setattr(outside_status, "failing_parts", lambda *_: {})
    broken = Mock(close_all=Mock(side_effect=OSError("private")))
    monkeypatch.setattr("django.db.connections", broken)
    assert OutsideStatus()._observe(None) is True
    assert [record.levelname for record in caplog.records] == ["WARNING"]


# --- The address --------------------------------------------------------------


def ask(settings, *, ok, method="get", **headers):
    """One request, as Django answers it, CSRF check included."""
    site = runtime()
    site._status.ok = lambda client, disk: ok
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
