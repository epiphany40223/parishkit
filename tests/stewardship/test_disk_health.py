"""When the alert about the server's disk starts, repeats and ends (#3768).

The rules of ``jobs.disk_health`` over days of the worker's checks, on the
Python twin of the database's episode trigger (``operational_policy``), so that
no test waits or moves a database's clock. The real storage is in
``database/test_disk_alert_postgresql.py``.
"""

from contextlib import nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from parishkit.stewardship import disk_space
from parishkit.stewardship.disk_space import GB
from parishkit.stewardship.jobs import disk_health, operational_collection
from parishkit.stewardship.jobs.operational_content import (
    INSTRUCTIONS,
    RESOLVED_INSTRUCTIONS,
    TITLES,
    IncidentKind,
)
from parishkit.stewardship.jobs.operational_policy import (
    observe_incident,
    resolve_incident,
)

MINUTE, HOUR, DAY = timedelta(minutes=1), timedelta(hours=1), timedelta(days=1)
ROOT = Path(__file__).parents[2]
# On an 80 GB disk: low below 12 GB, nearly full below 4 GB.
TOTAL = 80


class Site:
    """One server: its disk, its clock, its newest backup and its incident."""

    def __init__(self):
        self.now = datetime(2054, 10, 2, 3, tzinfo=UTC)
        self.row, self.backup, self.notices = None, None, []

    def _keep(self, decision):
        self.row = None if decision.state.resolved_at else decision.state
        if decision.notification:
            self.notices.append(decision.notification.value)

    def observe(self, kind, level, *, policy):
        """``record_observation``, with the trigger's own decisions."""
        assert kind is IncidentKind.DISK_LOW
        self._keep(observe_incident(self.row, level, self.now, policy))

    def recover(self, kind):
        """``record_recovery``."""
        assert kind is IncidentKind.DISK_LOW
        self._keep(resolve_incident(self.row, self.now))

    def work(self, free, span=MINUTE, *, step=MINUTE):
        """The worker's check every ``step`` for ``span`` with ``free`` GB
        left (None: not read), and the notices it sent."""
        self.notices, end = [], self.now + span
        sizes = (None, None) if free is None else (TOTAL * GB, int(free * GB))
        while self.now < end:
            disk_health.observe_disk(*sizes)
            self.now += step
        return self.notices


@pytest.fixture
def site(monkeypatch):
    """A server with room, whose worker keeps its incident in memory."""
    site = Site()
    for name, double in {
        "require_work_order": lambda: None,
        "database_now": lambda: site.now,
        "record_observation": site.observe,
        "record_recovery": site.recover,
        "_open": lambda: SimpleNamespace(first=lambda: site.row),
        "_backup_bytes": lambda: site.backup,
    }.items():
        monkeypatch.setattr(disk_health, name, double)
    return site


def test_a_low_disk_is_told_after_an_hour_once_a_day_and_when_it_is_over(site):
    """One episode, however long it lasts."""
    assert site.work(30) == [] and site.row is None
    assert site.work(11.9, HOUR) == []
    assert site.work(11.9) == ["escalated"]
    assert site.work(9, DAY - 2 * MINUTE) == []
    assert site.work(9, 3 * DAY) == ["repeated"] * 3
    assert site.work(20) == ["resolved"]
    assert site.work(20, DAY) == [] and site.row is None


def test_a_dip_within_the_hour_is_told_to_nobody(site):
    """An update or a backup needs room for a while; a new dip starts again."""
    for _ in range(5):
        assert site.work(8, 50 * MINUTE) == []
        assert site.work(12) == [] and site.row is None


@pytest.mark.parametrize("before", [30, 9])
def test_a_disk_nearly_full_is_told_at_once(site, before):
    """Whether or not it was seen low first; low again is the same episode."""
    site.work(before)
    assert len(site.work(3.9)) == 1
    assert site.work(6, HOUR) == []
    assert site.work(3, HOUR) == []


def test_space_about_the_limit_sends_no_string_of_alerts(site):
    """Above the limit by less than ``CLEAR_BY`` it stays open, and silent."""
    site.work(3)
    for _ in range(10):
        assert site.work(13.9, HOUR) == []
        assert site.work(11.9, HOUR) == []
    assert site.work(14) == ["resolved"]


def test_a_disk_that_stays_just_above_the_limit_ends_it_after_a_day(site):
    """System health shows no problem then, so no alert stays open for good."""
    site.work(3)
    assert site.work(12.5, DAY - MINUTE) == []
    assert site.work(12.5) == ["resolved"]


def test_a_disk_that_could_not_be_read_opens_repeats_and_ends_nothing(site):
    """It is no evidence either way."""
    assert site.work(None, 2 * DAY, step=HOUR) == [] and site.row is None
    site.work(3)
    opened = site.row
    assert site.work(None, 2 * DAY, step=HOUR) == []
    assert site.row is opened


def test_the_newest_backup_counts_as_on_system_health(site):
    """An update needs room for two more: 5 + 2 x 10 GB, and 2 to end it."""
    assert site.work(24) == [] and site.row is None
    site.backup = 10 * GB
    site.work(24, HOUR)
    assert site.work(24) == ["escalated"]
    assert site.work(26) == []
    assert site.work(27) == ["resolved"]


def test_a_clock_that_was_put_right_leaves_the_episode(site):
    """The database refuses any change to one last seen in the future."""
    site.work(3)
    opened = site.row
    site.now -= HOUR
    assert site.work(3, 30 * MINUTE) == [] and site.work(60, 20 * MINUTE) == []
    assert site.row is opened


def collect(monkeypatch, handler):
    """Run the collector's work without a database; what its disk check got."""
    seen = []
    for name in dir(operational_collection):
        if name.startswith(("observe_", "end_", "tell_", "record_update_")):
            monkeypatch.setattr(operational_collection, name, lambda: None)
    monkeypatch.setattr(
        operational_collection, "observe_disk", lambda *sizes: seen.append(sizes)
    )
    monkeypatch.setattr(operational_collection, "pending_logs", Mock())
    operational_collection.pending_logs().only().order_by().__getitem__ = Mock(
        return_value=[]
    )
    monkeypatch.setattr(operational_collection, "transaction", Mock(atomic=nullcontext))
    monkeypatch.setattr(
        operational_collection, "connection", SimpleNamespace(in_atomic_block=False)
    )
    execution = Mock(effect=nullcontext)
    handler.execute(execution)
    execution.transition.assert_called_once_with("complete")
    return seen


def test_a_disk_that_hangs_ends_the_wait_and_gives_no_figures(monkeypatch):
    """The collector does the rest of its work."""
    release, reading, order = Event(), Event(), []
    monkeypatch.setattr(disk_space, "WAIT_SECONDS", 0.05)

    def hangs(paths):
        order.append("read")
        reading.set()
        release.wait(5)
        return 80 * GB, 1

    monkeypatch.setattr(disk_space, "read_disk", hangs)
    handler = operational_collection.collection_handler(paths={"media": "/x"})
    try:
        assert collect(monkeypatch, handler) == [(None, None)]
        # The reading's thread may get no processor before the wait ends.
        assert reading.wait(5) and order == ["read"]
    finally:
        release.set()


def test_the_worker_reads_the_disk_before_it_takes_the_work_order(monkeypatch):
    """So no email or Submit waits for a slow disk. What it read is judged."""
    events = []
    monkeypatch.setattr(
        disk_space, "read_disk", lambda paths: events.append("read") or (80, 7)
    )
    handler = operational_collection.collection_handler(paths={"media": "/x"})
    execution = Mock()
    execution.effect.side_effect = lambda: events.append("work order") or 1 / 0
    monkeypatch.setattr(
        operational_collection, "connection", SimpleNamespace(in_atomic_block=False)
    )
    with pytest.raises(ZeroDivisionError):
        handler.execute(execution)
    assert events == ["read", "work order"]
    assert collect(monkeypatch, handler) == [(80, 7)]


def test_without_the_deployments_paths_no_disk_is_judged(monkeypatch):
    """A test's or a command's collector measures nothing of the host's."""
    monkeypatch.setattr(disk_space, "read_disk", Mock(side_effect=AssertionError))
    handler = operational_collection.collection_handler()
    assert collect(monkeypatch, handler) == [(None, None)]


def test_the_words_and_the_written_times_follow_the_code():
    """Whom to ask and where to look; the spec and the help topic say the
    constants' numbers."""
    kind = IncidentKind.DISK_LOW
    assert "disk" in TITLES[kind]
    assert "Ask your server operator" in INSTRUCTIONS[kind]
    assert "again" in RESOLVED_INSTRUCTIONS[kind]
    for words in (INSTRUCTIONS[kind], RESOLVED_INSTRUCTIONS[kind]):
        assert "Open System health: its Version and services tile" in words
    assert (disk_health.PATIENCE, disk_health.STEADY) == (HOUR, DAY)
    room = f"{disk_health.CLEAR_BY // GB} GB"
    spec = (ROOT / "docs/specs/stewardship/operations/spec.md").read_text()
    topic = ROOT / "src/parishkit/stewardship/help/en/system-health.md"
    assert f"{room} more than the limit" in " ".join(spec.split())
    assert f"{room} more than the limit" in " ".join(topic.read_text().split())
