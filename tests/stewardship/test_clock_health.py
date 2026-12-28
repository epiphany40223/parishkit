"""When a server clock that was set back is told, and in what words (#4141).

The check itself (``jobs.clock_health``) on a clock and records that the tests hold.
The real tasks, incident, alert and intake after a step are in
``database/test_clock_alert_postgresql.py``.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from parishkit.stewardship import system_health
from parishkit.stewardship.jobs import clock_health, operational_collection
from parishkit.stewardship.jobs.clock_health import LIMIT, ClockSetBack, shown_step
from parishkit.stewardship.jobs.operational_content import (
    INSTRUCTIONS,
    RESOLVED_INSTRUCTIONS,
    TITLES,
    IncidentKind,
    IncidentLevel,
)
from parishkit.stewardship.observability import SafeJsonFormatter

NOW = datetime(2054, 10, 20, 12, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
SECOND = timedelta(seconds=1)
KIND = IncidentKind.CLOCK_SET_BACK
REPOSITORY = Path(__file__).resolve().parents[2]


@pytest.fixture
def server(monkeypatch):
    """A server whose clock and newest finished task the test sets."""
    server = SimpleNamespace(now=NOW, latest=NOW, open=False, told=[])

    def observe(kind, level, *, policy):
        server.open = True
        server.told.append((kind, level))

    def recover(kind):
        server.open = False
        server.told.append((kind, "resolved"))

    for name, stand_in in {
        "require_work_order": lambda: None,
        "database_now": lambda: server.now,
        "latest_time": lambda: server.latest,
        "_open": lambda: SimpleNamespace(exists=lambda: server.open),
        "record_observation": observe,
        "record_recovery": recover,
    }.items():
        monkeypatch.setattr(clock_health, name, stand_in)
    return server


@pytest.mark.parametrize(
    "behind,told",
    [
        (-MINUTE, False),
        (0 * MINUTE, False),
        (2 * SECOND, False),  # time synchronization
        (LIMIT, False),
        (LIMIT + SECOND, True),
        (timedelta(days=400), True),
    ],
)
def test_only_a_step_beyond_the_limit_is_told(server, behind, told):
    """Small corrections never are."""
    server.now = server.latest - behind
    assert clock_health.needs_clock_observation() is told
    clock_health.observe_clock()
    assert server.told == ([(KIND, IncidentLevel.CRITICAL)] if told else [])


def test_a_new_site_has_nothing_to_compare_with(server):
    """No task has ended yet."""
    server.latest = None
    assert not clock_health.needs_clock_observation()
    clock_health.observe_clock()
    assert server.told == [] and shown_step(NOW, NOW) is None


def test_one_step_is_one_alert_until_the_clock_has_caught_up(server):
    """However often it is checked. The scheduler keeps asking for the check
    until the end is told, and a later step is told again."""
    for step in (1, 2):
        server.now = server.latest - timedelta(hours=1)
        while server.now < server.latest:
            assert clock_health.needs_clock_observation() or not server.told
            clock_health.observe_clock()
            server.now += MINUTE
        assert len(server.told) == 2 * step - 1
        assert clock_health.needs_clock_observation()
        clock_health.observe_clock()
        assert server.told[-1] == (KIND, "resolved")
        assert not clock_health.needs_clock_observation()


def test_the_process_log_has_one_line_with_the_seconds(server, caplog):
    """The production formatter keeps the category and by how much."""
    caplog.set_level(logging.WARNING, logger=clock_health.__name__)
    server.now -= timedelta(hours=1)
    clock_health.observe_clock()
    clock_health.observe_clock()
    (line,) = caplog.records
    printed = json.loads(SafeJsonFormatter().format(line))
    assert printed["level"] == "WARNING"
    assert printed["extra"] == {
        "failure_kind": "server_clock_set_back",
        "elapsed_seconds": 3600,
    }


def test_each_minute_has_one_key_and_a_new_one_when_it_comes_again(monkeypatch):
    """Otherwise intake, and with it this alert, stops until the clock has caught
    up. A task that ends in the next minute changes no key."""
    ended = []
    monkeypatch.setattr(
        operational_collection,
        "finished_after",
        lambda instant: sum(each >= instant for each in ended),
    )
    key = operational_collection._minute_key
    first = key(NOW)
    assert key(NOW + 59 * SECOND) == first != key(NOW + MINUTE)
    ended.append(NOW + MINUTE + 59 * SECOND)
    assert key(NOW) == first
    ended.append(NOW + timedelta(hours=1))
    again = key(NOW)
    assert again == key(NOW + 59 * SECOND) != first
    # A second step back over the same minutes, after tasks of the first replay.
    ended.append(NOW + 10 * MINUTE)
    assert key(NOW) not in (first, again)
    # The clock has caught up.
    assert key(NOW + timedelta(hours=1)) == key(NOW + timedelta(hours=1, seconds=1))


@pytest.mark.parametrize(
    "step,amount",
    [
        (timedelta(minutes=6), (6, "minutes")),
        (timedelta(minutes=59, seconds=31), (60, "minutes")),
        (timedelta(minutes=119), (119, "minutes")),
        (timedelta(minutes=120), (2, "hours")),
        (timedelta(hours=47), (47, "hours")),
        (timedelta(hours=48), (2, "days")),
        (timedelta(days=365), (365, "days")),
    ],
)
def test_the_amount_has_a_unit_that_a_person_can_use(step, amount):
    """Minutes, hours or days, and never "1 hours"."""
    shown = ClockSetBack(NOW, NOW + step)
    assert shown.amount == amount
    assert shown.long is (step > timedelta(days=1))


def test_what_is_shown_ends_when_the_clock_has_caught_up(server):
    """Also in the minute before the incident ends, and after a further step the
    end moves while the amount is measured from the clock as it is now."""
    server.latest = NOW + timedelta(hours=1)
    assert shown_step(NOW, NOW + MINUTE) == ClockSetBack(NOW, server.latest)
    assert shown_step(NOW, server.latest) is None
    further = NOW - timedelta(hours=1)
    assert shown_step(NOW, further) == ClockSetBack(further, server.latest)


def test_system_health_asks_only_while_the_incident_is_open(monkeypatch):
    """A healthy page asks nothing more."""
    asked = []
    monkeypatch.setattr(clock_health, "shown_step", lambda *args: asked.append(args))
    assert system_health._clock_set_back({"source_stale": NOW}, NOW) is None
    assert asked == []
    system_health._clock_set_back({"clock_set_back": NOW}, NOW + MINUTE)
    assert asked == [(NOW, NOW + MINUTE)]


def test_the_words_say_what_works_what_waits_and_what_to_do():
    """In the alert and the help, with the limit in use. They are true whether the
    clock was wrong before or is wrong now, so the look at it comes first."""
    assert timedelta(minutes=5) == LIMIT
    alert = INSTRUCTIONS[KIND]
    for words in (
        "more than five minutes",
        "If they are wrong, nobody can sign in to this portal with Google, and "
        "email can be refused, until the operator corrects them",
        "If they are right, Administrators may have to sign in again",
        "start again by themselves when the clock has caught up",
        "If that takes more than a day, ask your server operator for help",
        "The Family form keeps working",
    ):
        assert words in alert
    assert alert.index("check the date and time") < alert.index("If they are")
    assert "caught up" in RESOLVED_INSTRUCTIONS[KIND]
    # The SQL twin inserts the words into HTML as they are.
    for text in (TITLES[KIND], alert, RESOLVED_INSTRUCTIONS[KIND]):
        assert not set("'\"<>&") & set(text)
    topic = (
        REPOSITORY / "src/parishkit/stewardship/help/en/system-health.md"
    ).read_text("utf-8")
    topic = " ".join(topic.split())
    assert f"“{TITLES[KIND]}”" in topic and "by more than five minutes" in topic
