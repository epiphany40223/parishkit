"""When the two alerts about updates start, repeat and end (#3553).

The rules of ``jobs.update_health`` over days of the worker's checks, on the
Python twin of the database's episode trigger (``operational_policy``), so
that no test waits or moves a database's clock. The real storage is in
``database/test_update_alerts_postgresql.py``.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from parishkit.stewardship import update_status
from parishkit.stewardship.jobs import update_health
from parishkit.stewardship.jobs.operational_content import INSTRUCTIONS, IncidentKind
from parishkit.stewardship.jobs.operational_policy import (
    observe_incident,
    resolve_incident,
)

FAILED = IncidentKind.UPDATE_FAILED
STOPPED = IncidentKind.UPDATE_CHECKS_STOPPED
# A check in the small hours, when nobody should be written to for nothing.
NIGHT = datetime(2054, 10, 2, 3, tzinfo=UTC)
DAY = timedelta(days=1)
MARK = {"release": "stewardship-v1.62.0", "time": "2054-10-02T03:00:00Z", "step": "x"}


class Site:
    """One server: its updater's file, its clock and its incidents."""

    def __init__(self, path):
        self.path, self.now, self.rows, self.notices = path, NIGHT, {}, []
        # The server's own notices: when each began, its state and since when.
        self.server = []

    def report(self, result="none", **fields):
        """The updater finishes a check now."""
        time = self.now.strftime("%Y-%m-%dT%H:%M:%SZ")
        check = {"time": time, "result": result}
        report = {"format": 1, "last_check": check, "held_for_person": False}
        self.path.write_text(json.dumps(report | fields))

    def observe(self, kind, level, *, policy):
        """``record_observation``, with the trigger's own decisions."""
        decision = observe_incident(self.rows.get(kind), level, self.now, policy)
        self._keep(kind, decision)

    def recover(self, kind):
        """``record_recovery``."""
        if kind in self.rows:
            self._keep(kind, resolve_incident(self.rows[kind], self.now))
            del self.rows[kind]

    def first_notice(self, since):
        """``_first_notice`` over ``server``, which is in order."""
        rows = [row for row in self.server if since is None or row[0] >= since]
        return rows[0][1:] if rows else (None, None)

    def _keep(self, kind, decision):
        self.rows[kind] = decision.state
        if decision.notification:
            self.notices.append((kind, decision.notification.value, self.now))

    def look(self):
        """The worker's two checks, once."""
        update_health.observe_update_failure()
        update_health.observe_update_checks()

    def work(self, span=timedelta(minutes=1)):
        """The worker's check, now and every half an hour for ``span``, and
        the notices it sent."""
        self.notices, end = [], self.now + span
        while self.now < end:
            self.look()
            self.now += timedelta(minutes=30)
        self.now = end
        return self.notices


def watched(path, monkeypatch):
    """A ``Site`` whose file is ``path``, the worker's checks reading it and
    their incidents kept by it."""
    site = Site(path)
    monkeypatch.setattr(update_status, "FILE", site.path)
    for name, double in {
        "require_work_order": lambda: None,
        "database_now": lambda: site.now,
        "record_observation": site.observe,
        "record_recovery": site.recover,
        "_open": site.rows.get,
        "_first_notice": site.first_notice,
    }.items():
        monkeypatch.setattr(update_health, name, double)
    return site


@pytest.fixture
def site(tmp_path, monkeypatch):
    """A server that runs 1.61.0 and whose updater has just found nothing."""
    site = watched(tmp_path / "update-status.json", monkeypatch)
    monkeypatch.setattr(update_status, "VERSION", "1.61.0")
    site.report()
    return site


@pytest.mark.parametrize(
    ("fields", "again"),
    [
        ({"failed": MARK}, {"refused"}),
        (
            {"held_for_person": True, "failed": MARK},
            {"none", "refused", "deferred"},
        ),
    ],
    ids=["failed", "held"],
)
def test_a_failed_update_alerts_at_once(site, fields, again):
    """Later checks find nothing to install (the only newer release is the
    failed one), are put off or refused: it is still the one alert, repeated
    once a day only while somebody must act. It ends by itself."""
    site.report("failed", **fields)
    start = site.now
    assert site.work(DAY) == [(FAILED, "opened", start)]
    for result in ("none", "refused", "refused", "deferred"):
        site.report(result, **fields)
        told = [(FAILED, "repeated", site.now)] if result in again else []
        assert site.work(DAY) == told
    site.report("done")
    assert site.work(DAY) == [(FAILED, "resolved", site.now - DAY)]
    assert not site.rows


def test_a_deliberate_rollback_alerts_nobody_and_ends_an_open_alert(site):
    """#3835: refused for two days while the rollback was not recorded; once
    it is, that alert ends, and none comes while nothing newer is there."""
    for _ in range(2):
        site.report("refused")
        site.work(DAY)
    assert FAILED in site.rows
    back = {"failed": MARK | {"outcome": "rolled back from"}}
    site.report("done", **back)
    assert site.work(DAY) == [(FAILED, "resolved", site.now - DAY)]
    for _ in range(5):
        site.report(**back)
        assert site.work(DAY) == [] and not site.rows


@pytest.mark.parametrize(
    "outcome", ["left for a person", "failed, then rolled back from"]
)
def test_a_failed_update_then_rolled_back_stays_one_told_once(site, outcome):
    """#3835: that failure was real. Held and told, it is not told again once
    the rollback is recorded, nor said to be over; not told yet, it is."""
    failed = {"failed": MARK | {"outcome": outcome}}
    site.report("failed", held_for_person=True, **failed)
    assert [what for _, what, _ in site.work()] == ["opened"]
    site.report("done", **failed)
    assert site.work(2 * DAY) == [] and FAILED in site.rows
    site.rows.clear()
    site.report("done", **failed)
    assert [what for _, what, _ in site.work(2 * DAY)] == ["opened"]


UPDATE = {"time": MARK["time"], "outcome": "failed"}
HELD = {"held_for_person": True, "failed": MARK, "last_update": UPDATE}


@pytest.mark.parametrize("fields", [{"failed": MARK}, HELD], ids=["failed", "held"])
def test_a_failure_the_server_told_itself_is_not_told_again(site, fields):
    """(#3590) The site was down, and comes back an hour later. A day on, only
    what somebody must act on is repeated."""
    site.server = [(site.now, "sent", site.now)]
    site.report("failed", **fields)
    site.now += timedelta(hours=1)
    assert site.work(timedelta(hours=23)) == []
    told = site.work(DAY)
    assert [notice[:2] for notice in told] == (
        [(FAILED, "opened")] if fields is HELD else []
    )


@pytest.mark.parametrize("state", ["undelivered", "unknown", "sending"])
def test_a_failure_the_server_could_not_tell_is_told(site, state):
    """(#3590) At once, or once a command that still sends, or was killed
    outright, has had its five minutes."""
    site.server = [(site.now, state, site.now)]
    site.report("failed", **HELD)
    assert len(site.work()) == (state != "sending")
    assert len(site.work(DAY)) == (state == "sending")


def test_a_notice_at_a_time_still_to_come_does_not_hold_the_alert(site):
    """(#3590) Its command was killed while the clock ran hours ahead, which
    was then put right: the five minutes are over."""
    ahead = site.now + timedelta(hours=3)
    site.server = [(ahead, "sending", ahead)]
    site.report("failed", **HELD)
    assert [notice[:2] for notice in site.work()] == [(FAILED, "opened")]


def test_only_the_failed_runs_own_notice_counts(site):
    """(#3590) One of an earlier run says nothing of this failure, and one of a
    later run nothing of whether this one was told."""
    earlier, later = site.now - timedelta(hours=1), site.now + timedelta(hours=1)
    site.server = [(earlier, "sent", earlier)]
    site.report("failed", **HELD)
    assert [notice[:2] for notice in site.work()] == [(FAILED, "opened")]
    site.rows.clear()
    site.server += [(site.now, "undelivered", site.now), (later, "sent", later)]
    site.now = later
    assert [notice[:2] for notice in site.work()] == [(FAILED, "opened")]


def test_a_later_failure_is_told_though_the_server_told_one(site):
    """(#3590) With the site up this time, so that the portal tells it."""
    site.server = [(site.now, "sent", site.now)]
    site.report("failed", **HELD)
    assert site.work(timedelta(hours=3)) == []
    again = site.now.strftime("%Y-%m-%dT%H:%M:%SZ")
    later = {"failed": MARK | {"time": again}, "last_update": UPDATE | {"time": again}}
    site.report("failed", **(HELD | later))
    assert [notice[:2] for notice in site.work()] == [(FAILED, "opened")]


def test_a_refusal_hours_after_a_failure_is_not_told(site):
    """A person who tries again by hand knows already."""
    site.report("failed", failed=MARK)
    site.work(timedelta(hours=8))
    site.report("refused", failed=MARK)
    assert site.work(2 * DAY) == []


@pytest.mark.parametrize("hours", [3, 48])
def test_another_release_that_fails_is_told_too(site, hours):
    """In the same alert, and no sooner than a day after its last notice."""
    start = site.now
    site.report("failed", failed=MARK)
    site.work(timedelta(hours=hours))
    again = site.now.strftime("%Y-%m-%dT%H:%M:%SZ")
    site.report("failed", failed=MARK | {"time": again})
    told = max(site.now, start + DAY)
    assert site.work(3 * DAY) == [(FAILED, "repeated", told)]


def test_a_failure_ends_once_that_release_runs(site, monkeypatch):
    """The updater keeps its mark after that release is installed by hand."""
    site.report("failed", failed=MARK)
    site.work()
    monkeypatch.setattr(update_status, "VERSION", "1.62.0")
    site.report(failed=MARK)
    assert [phase for _, phase, _ in site.work()] == ["resolved"]


@pytest.mark.parametrize("result", ["refused", "abandoned", "interrupted", "failed"])
@pytest.mark.parametrize("good", ["none", "done", "deferred"])
def test_a_check_the_next_one_makes_good_writes_to_nobody(site, result, good):
    """Not at night, nor later."""
    site.report(result)
    assert site.work(timedelta(hours=26)) == []
    site.report(good)
    assert site.work(DAY) == []
    assert not site.rows


@pytest.mark.parametrize("hours", [1, 8, 19])
@pytest.mark.parametrize("away", [timedelta(0), 7 * DAY])
def test_a_second_refusal_the_same_day_writes_to_nobody(site, hours, away):
    """An hourly check or a person's own try is no later day's check: the next
    night's still has its turn, also after the server was off."""
    site.report("refused")
    site.work(timedelta(hours=hours))
    site.report("refused")
    assert site.work(timedelta(hours=1)) == []
    site.now += away
    assert site.work(timedelta(hours=24 - hours)) == []
    site.report("none")
    assert site.work(DAY) == []


@pytest.mark.parametrize("hours", [21, 24])
def test_checks_refused_for_a_day_alert(site, hours):
    """Once the next day's check, which can come some hours early, could not
    install either."""
    site.report("refused")
    assert site.work(timedelta(hours=hours)) == []
    site.report("abandoned")
    assert site.work(DAY) == [(FAILED, "escalated", site.now - DAY)]
    site.report("refused")
    assert site.work(DAY) == [(FAILED, "repeated", site.now - DAY)]
    site.report("none")
    assert site.work(DAY) == [(FAILED, "resolved", site.now - DAY)]


def test_a_refusal_is_told_again_only_once_the_server_looked_again(site):
    """With a weekly cadence the last check stays a week, and a person may
    have put right what it says (#3574). Well before the three days after
    which the checks count as stopped."""
    site.report("refused")
    site.work(DAY)
    site.report("refused")
    assert site.work(2.5 * DAY) == [(FAILED, "escalated", site.now - 2.5 * DAY)]
    site.report("refused")
    assert site.work(DAY) == [(FAILED, "repeated", site.now - DAY)]


def test_an_update_put_off_raises_nothing(site):
    """The site is busy, night after night, by a file that counts no nights:
    an updater before #3628, or one whose deferrals were not the site's."""
    for _ in range(10):
        site.report("deferred")
        assert site.work(DAY) == []


def nights(count):
    """The updater's count of nights put off because the site was busy."""
    return {"put_off": {"nights": count, "night": None, "busy": False}}


def test_three_nights_put_off_alert_at_once_and_daily_until_one_goes_in(site):
    """*Proposed, #3628* (the Administrator's answer 2 on #3622): the count
    has lasted already, as the updater counts a night once its window ends."""
    for count in (1, 2):
        site.report("deferred", **nights(count))
        assert site.work(DAY) == []
    site.report("deferred", **nights(3))
    start = site.now
    assert site.work(DAY) == [(FAILED, "opened", start)]
    site.report("deferred", **nights(4))
    assert site.work(DAY) == [(FAILED, "repeated", start + DAY)]
    site.report("done", **nights(0))
    assert site.work(DAY) == [(FAILED, "resolved", site.now - DAY)]
    assert not site.rows


def unanswered(hours):
    """No answer from the busy check since now, the last ``hours`` later."""
    since = NIGHT.strftime("%Y-%m-%dT%H:%M:%SZ")
    last = (NIGHT + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"busy_unanswered": {"since": since, "last": last}}


def test_a_busy_check_with_no_answer_for_a_day_alerts(site):
    """*Proposed, #3628* (answer 3 on #3622): the same night's tries are not
    enough, the next night's are, and a check that answers ends it."""
    site.report("deferred", **unanswered(2))
    assert site.work(timedelta(hours=21)) == []
    site.report("deferred", **unanswered(21))
    assert site.work(DAY) == [(FAILED, "opened", site.now - DAY)]
    site.report("deferred", busy_unanswered=None)
    assert site.work(DAY) == [(FAILED, "resolved", site.now - DAY)]


def test_a_stuck_update_beside_a_failed_release_is_told_a_day_on(site):
    """A failed release is told once (HT-R-032); an update that then cannot
    go in is told beside it, a day after the last notice. Review A P2-1: as
    the engine writes it, a busy deferral after the failure keeps the failed
    check, its time too, so it is timed by the worker's clock."""
    site.report("failed", failed=MARK)
    start = site.now
    assert site.work(DAY) == [(FAILED, "opened", start)]
    kept = {"time": MARK["time"], "result": "failed"}
    site.report(failed=MARK, last_check=kept, **nights(2))
    assert site.work(DAY) == []
    site.report(failed=MARK, last_check=kept, **nights(3))
    assert site.work(DAY) == [(FAILED, "repeated", start + 2 * DAY)]


def test_checks_that_stopped_alert_after_three_days(site):
    """Counted from the last check the file has; then once a day, and over at
    the next check. That the last one was refused is not told as well: the
    server has not looked again."""
    site.report("refused")
    start = site.now
    assert site.work(3 * DAY) == []
    assert site.work(2 * DAY) == [
        (STOPPED, "escalated", start + 3 * DAY),
        (STOPPED, "repeated", start + 4 * DAY),
    ]
    site.report()
    assert site.work(DAY) == [(STOPPED, "resolved", site.now - DAY)]


@pytest.mark.parametrize("succeeded", [True, False], ids=["then-not", "never"])
def test_checks_that_do_not_succeed_alert_after_three_days(site, succeeded):
    """A timer's updater writes the last check every run, so the three days
    count from the last check that worked, or, before any has, from when the
    file was first written (#3574). Over once a check works."""
    start, first = site.now, site.now.strftime("%Y-%m-%dT%H:%M:%SZ")
    kept = {"time": first, "turn": None} if succeeded else None
    fields = {"last_successful_check": kept, "first_written": first}
    for _ in range(3):
        site.report(**fields)
        assert site.work(DAY) == []
    site.report(**fields)
    assert site.work(DAY) == [(STOPPED, "escalated", start + 3 * DAY)]
    worked = {"time": site.now.strftime("%Y-%m-%dT%H:%M:%SZ"), "turn": None}
    site.report(**fields | {"last_successful_check": worked})
    assert site.work(DAY) == [(STOPPED, "resolved", site.now - DAY)]


@pytest.mark.parametrize("before", [timedelta(minutes=1), 2.5 * DAY])
def test_a_site_that_was_down_has_a_day_for_its_updater(site, before):
    """Down for days, with or without an episode open: coming back alerts
    nobody, nor does the check that follows. With no check, a day later."""
    site.work(before)
    site.now += 5 * DAY
    back = site.now
    assert site.work(timedelta(hours=12)) == []
    kept = site.path.read_text(), dict(site.rows), site.now
    site.report()
    assert site.work(DAY) == []
    site.path.write_text(kept[0])
    site.rows.update(kept[1])
    site.now = kept[2]
    assert site.work(DAY) == [(STOPPED, "escalated", back + DAY)]


@pytest.mark.parametrize("hours", [5, 7])
def test_only_over_six_hours_down_gives_that_day(site, hours):
    """A shorter stop, as for an update, does not put the alert off."""
    due = site.now + 3 * DAY
    site.work(2.5 * DAY)
    site.now += timedelta(hours=hours)
    due = due if hours < 6 else site.now + DAY
    assert site.work(DAY + timedelta(hours=1)) == [(STOPPED, "escalated", due)]


def test_an_open_alert_outlives_the_site_being_down(site):
    """Nothing is over while the updater still has not looked."""
    site.work(3.5 * DAY)
    site.now += timedelta(hours=12)
    assert site.work(DAY) == [(STOPPED, "repeated", site.now - DAY)]


def test_a_clock_that_ran_ahead_and_was_put_right(site):
    """The database refuses to change an episode last seen at a time still to
    come, so that one waits, without an error, and the other is still told."""
    site.now += 4 * DAY
    site.work()
    assert set(site.rows) == {STOPPED}
    site.now -= 4 * DAY
    site.report("failed", failed=MARK)
    assert site.work() == [(FAILED, "opened", site.now - timedelta(minutes=1))]
    site.now += 2 * DAY
    site.report("done")
    assert [notice[:2] for notice in site.work()] == [(FAILED, "resolved")]
    site.now += 2 * DAY
    site.report()
    assert site.work() == []
    assert not site.rows


def test_a_failure_seen_by_a_clock_that_ran_ahead(site):
    """The other way round: no error, and it ends once its time has come."""
    site.now += DAY
    site.report("failed", failed=MARK)
    site.work()
    site.now -= DAY
    site.report("done")
    assert site.work(DAY - timedelta(hours=1)) == []
    assert [notice[:2] for notice in site.work(DAY)] == [(FAILED, "resolved")]


def test_a_server_without_the_updater_gets_no_alert(site):
    """And one it is taken off ends those it had."""
    site.report("failed", failed=MARK)
    site.work()
    site.path.unlink()
    assert [phase for _, phase, _ in site.work(10 * DAY)] == ["resolved"]
    assert site.work(10 * DAY) == []


@pytest.mark.parametrize(("every", "days"), [("day", 3), ("sunday", 10)])
def test_the_alert_waits_as_long_as_the_policy_does(site, every, days):
    """*Proposed, #3641*: a weekly server is not alerted on between its
    checks, and is once it missed one."""
    site.report(checks={"every": every, "since": None})
    start = site.now
    assert site.work(days * DAY) == []
    assert site.work(DAY) == [(STOPPED, "escalated", start + days * DAY)]


def test_with_checks_off_no_alert_opens_and_an_open_one_ends(site):
    """*Proposed, #3641*. Turned on again, the count starts then."""
    assert [what for _, what, _ in site.work(4 * DAY)] == ["escalated"]
    site.report(checks={"every": None, "since": None})
    assert site.work(30 * DAY) == [(STOPPED, "resolved", site.now - 30 * DAY)]
    start, stamp = site.now, site.now.strftime("%Y-%m-%dT%H:%M:%SZ")
    old = {"time": "2054-10-02T03:00:00Z", "turn": None}
    on = {"every": "day", "since": stamp}
    site.report(checks=on, last_successful_check=old)
    assert site.work(3 * DAY) == []
    assert site.work(DAY) == [(STOPPED, "escalated", start + 3 * DAY)]


def test_a_newer_updaters_report_neither_raises_nor_ends_an_alert(site):
    """Nothing in it means anything to this release."""
    newer = json.dumps({"format": 2, "held_for_person": True})
    site.path.write_text(newer)
    assert site.work(10 * DAY) == []
    site.report("failed", failed=MARK)
    site.work()
    site.path.write_text(newer)
    assert site.work(10 * DAY) == []
    assert set(site.rows) == {FAILED}


def test_a_report_that_cannot_be_used_alerts_after_a_day(site):
    """It is no evidence that checks go on, nor that a failure is over."""
    site.path.write_text("{")
    assert site.work(timedelta(hours=23)) == []
    site.report("failed", failed=MARK)
    assert [kind for kind, _, _ in site.work()] == [FAILED]
    site.path.write_text("{")
    assert site.work(timedelta(hours=23)) == []
    later = site.work(timedelta(hours=2))
    assert [notice[:2] for notice in later] == [(STOPPED, "escalated")]
    site.report()
    ended = {notice[:2] for notice in site.work()}
    assert ended == {(FAILED, "resolved"), (STOPPED, "resolved")}


def test_the_alert_says_three_days_as_home_does():
    """The words name the wait, so they and the constant move together. They
    are true of a weekly policy's ten days too (#3641)."""
    assert update_status.STALE_WEEKLY > update_status.STALE
    assert update_status.STALE.days == 3
    assert "has worked for three days or more" in INSTRUCTIONS[STOPPED]
