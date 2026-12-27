"""The update policy in an update run, over the fake product (tier L,
#3574): the timer's run (``--timer``) and ``--now``, through the shared
engine, each moment given on the fake host's wall clock.

The policy's own rules (the window, the turn, the copy, the age) are
``test_policy``'s; these tests hold the engine's side of them: where a
run reads, keeps and decides, what it ends with, what the status file
keeps for the next run, and the last look before ``barrier_on``.
"""

import datetime
import errno
import json
import signal
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import engine, hooks, platforms, policy, statefiles, timer
from parishkit.hosttools.layout import TIMEDATECTL
from parishkit.hosttools.releases import Listed
from parishkit.hosttools.supervise import Interrupted
from parishkit.hosttools.timer import CALLS, NotYet, Timing

from .fakefs import Clock
from .fakeproduct import FILES, NEWER, RUNNING, RUNS, TARGET, FakeReleases, Machine
from .neutral import EXAMPLE
from .test_platforms import Answers, answer
from .test_policy import PLACE, content
from .test_policy import host as policy_host

NEW_YORK = "America/New_York"
# A day in the default window, 02:00 to 05:00 in New York (EST, -05:00).
DAY = "2027-01-15"
# Published long enough ago for any deferral the tests give.
LONG_AGO = datetime.datetime(2026, 12, 1, tzinfo=datetime.UTC)


def moment(text):
    """An ISO time with its offset, as the wall clock's seconds."""
    return datetime.datetime.fromisoformat(text).timestamp()


def systemd(host, synchronized="yes", zone=NEW_YORK):
    """Put ``timedatectl`` on ``host``, answering the update policy's two
    questions (``timer.CALLS``): whether the clock is synchronized, and
    the server's time zone. A product's tests use it too."""
    asked = {
        tuple(platforms.CLOCK_ASKED): answer(f"{synchronized}\n"),
        ("show", "--property=Timezone", "--value"): answer(f"{zone}\n"),
    }
    host.plant(TIMEDATECTL, b"\x7fELF", mode=0o755)
    host.programs[str(TIMEDATECTL)] = found = Answers(asked)
    return found


class Aged(FakeReleases):
    """The fake releases, whose resolution walks only the releases the
    run's policy finds old enough (``timer.Timing.aged``), as a
    product's does: the target published at ``published``, and the
    running release withdrawn if ``withdrawn``."""

    def __init__(self, published=LONG_AGO, withdrawn=False):
        super().__init__()
        self.published, self.withdrawn = published, withdrawn

    def resolve(self, tag, running):
        """The target if it is old enough, else the running release; a
        run with no newer release old enough raises ``NotYet``."""
        self._act("resolve", tag, running.tag)
        listed = [
            Listed(TARGET.tag, False, False, self.published),
            Listed(RUNNING.tag, False, self.withdrawn, LONG_AGO),
        ]
        newer = [(TARGET.tag, TARGET.version)]
        newer = self.run.timing.aged(self.run, listed, newer, running.tag)
        return TARGET if newer else RUNNING


def machine(data=b"", copy=None, synchronized="yes", zone=NEW_YORK, **releases):
    """The fake product's host with the policy file (``content()`` by
    default; None for none), its copy if given, and systemd answering."""
    host = policy_host(content() if data == b"" else data, copy)
    found = Machine(host)
    found.systemd = systemd(host, synchronized, zone)
    found.releases = Aged(**releases)
    return found


def timed(world, when, timer=True, where=PLACE, **module):
    """One run at ``when`` (an ISO time): the timer's, or ``--now``; return
    its exit status."""
    world.host.wall = Clock(moment(when))
    timing = Timing(where, timer)
    _, status = world.update(
        engine.Wanted(None), now=not timer, timing=timing, **module
    )
    return status


def events(world):
    """The update log's events."""
    return [json.loads(line) for line in world.host.read(EXAMPLE.log).splitlines()]


def ended(world):
    """The last run's end event."""
    return [event for event in events(world) if event["event"] == "end"][-1]


def said(world, kind="policy"):
    """The messages of one kind of event."""
    return [event["message"] for event in events(world) if event["event"] == kind]


def status(world):
    """The status file."""
    return json.loads(world.host.read(FILES.status))


def resolved(world):
    """How many times the run's releases were asked to resolve."""
    return sum(seen[0] == "resolve" for seen in world.releases.seen)


def test_outside_the_window_the_timer_asks_nothing_and_says_when():
    world = machine()
    assert timed(world, f"{DAY}T01:59-05:00") == 0
    end = ended(world)
    assert (end["outcome"], end["step"]) == ("none", "policy")
    assert end["message"] == (
        "Nothing to do now: the update window is closed; this server's next turn "
        f"begins at {DAY} 02:00 EST ({NEW_YORK})."
    )
    # Nothing fetched, nothing asked of the product: its own tools were
    # never made ready.
    assert world.releases.seen == [] and world.releases.ready == []
    assert world.product.names() == []
    found = status(world)
    assert found["last_check"]["result"] == "none"
    # No check has succeeded yet: null, never left out, so a reader tells
    # it from a file an older updater wrote (#3553).
    assert found["last_successful_check"] is None and "turn_used" not in found
    assert found["first_written"] == "2027-01-15T06:59:00Z"
    # What the portal's settings page tells (#3214).
    settings = {**json.loads(content()), "weekday": None}
    span = {"opens": "2027-01-15T07:00:00Z", "closes": "2027-01-15T10:00:00Z"}
    assert found["policy"] == {
        "source": "file",
        "said": None,
        "settings": settings,
        "read_at": "2027-01-15T06:59:00Z",
        "next": span,
    }
    # The copy is kept whatever the run decides.
    assert json.loads(world.host.read(FILES.policy))["cadence"] == "daily"


def test_a_server_that_never_checks_keeps_a_null_check_from_its_first_status():
    # Review A P1: a clock never synchronized checks nothing, night after
    # night. The check stays null and the first status's time stays put,
    # so the alert counts from it (#3553). The last check is the first
    # status's own: the later runs checked nothing.
    world = machine(synchronized="no")
    for night in ("2027-01-15", "2027-01-16", "2027-01-17", "2027-01-18"):
        timed(world, f"{night}T03:00-05:00")
    found = status(world)
    assert found["last_successful_check"] is None
    assert found["first_written"] == "2027-01-15T08:00:00Z"
    assert found["last_check"]["time"] == "2027-01-15T08:00:00Z"
    # Once a check succeeds it is kept, and so is the first status's time.
    world.systemd.answers[tuple(platforms.CLOCK_ASKED)] = answer("yes\n")
    timed(world, "2027-01-19T03:00-05:00")
    timed(world, "2027-01-19T12:00-05:00")
    found = status(world)
    assert found["last_successful_check"]["time"] == "2027-01-19T08:00:00Z"
    assert found["first_written"] == "2027-01-15T08:00:00Z"


def test_a_run_that_checks_nothing_keeps_the_last_checks_time_and_result():
    # Reviews A P2-2, B P2-1: else the next firing would hide a refused
    # night from the alert, which needs it to last (#3553).
    world = machine()
    world.product.returns["preflight"] = ["no uploader line"]
    timed(world, f"{DAY}T04:45-05:00")
    refused = {"time": "2027-01-15T09:45:00Z", "result": "refused"}
    assert status(world)["last_check"] == refused
    for when in (f"{DAY}T05:00", f"{DAY}T23:45", "2027-01-16T01:45"):
        assert timed(world, f"{when}-05:00") == 0
        assert ended(world)["outcome"] == "none"
        assert status(world)["last_check"] == refused
    # The next check is its own, whatever it finds.
    timed(world, "2027-01-16T02:30-05:00")
    later = {"time": "2027-01-16T07:30:00Z", "result": "refused"}
    assert status(world)["last_check"] == later


@pytest.mark.parametrize("busy", ["cheap", "busy", "barrier_on"])
@pytest.mark.parametrize(
    ("last", "keeps"),
    [
        *((result, True) for result in engine.TROUBLES),
        *((result, False) for result in ("done", "none", "deferred", ["x"], None)),
    ],
)
def test_a_busy_site_keeps_a_last_check_that_was_a_trouble(last, keeps, busy):
    # Review C P2-3: a run put off does not show the trouble to be over;
    # nor does one put off by stage 2's cheap busy (#3616), which uses no
    # turn either, as stage 4's does not.
    world = machine()
    kept = {"time": "2027-01-14T07:30:00Z", "result": last}
    store = world.host.durable()
    statefiles.write_status(store, FILES, {"last_check": kept}, None)
    if busy == "cheap":
        world.product.returns["busy"] = ["a send"]
    elif busy == "busy":
        world.product.in_turn("busy", [], ["a send"])
    else:
        world.product.raises["barrier_on"] = hooks.HookFailed("it did not stop")
    assert timed(world, f"{DAY}T02:30-05:00") == 75
    own = {"time": "2027-01-15T07:30:00Z", "result": "deferred"}
    assert status(world)["last_check"] == (kept if keeps else own)
    assert "turn_used" not in status(world)
    step = "barrier_on" if busy == "barrier_on" else "busy"
    assert ended(world)["step"] == step
    asked = world.product.names()
    assert ("preflight" in asked) is (busy != "cheap")


@pytest.mark.parametrize("changes", [{"install": False}, {"campaign_hold": True}])
def test_a_check_that_worked_ends_a_trouble_though_it_installs_nothing(changes):
    world = machine(content(**changes))
    kept = {"time": "2027-01-14T07:30:00Z", "result": "refused"}
    statefiles.write_status(world.host.durable(), FILES, {"last_check": kept}, None)
    assert timed(world, f"{DAY}T02:30-05:00") == 75
    assert status(world)["last_check"]["result"] == "deferred"


@pytest.mark.parametrize(
    ("changes", "kept"),
    [
        # Checking turned off: no later check would end what it says.
        ({"check": False}, {"time": "2027-01-15T07:30:00Z", "result": "refused"}),
        # From a clock once wrong, or in no form: the portal refuses it.
        ({}, {"time": "2028-01-15T07:30:00Z", "result": "refused"}),
        ({}, {"time": 5, "result": "refused"}),
        ({}, "refused"),
    ],
)
def test_a_last_check_that_could_never_end_or_be_read_is_not_kept(changes, kept):
    world = machine(content(**changes))
    statefiles.write_status(world.host.durable(), FILES, {"last_check": kept})
    assert timed(world, f"{DAY}T12:00-05:00") == 0
    own = {"time": "2027-01-15T17:00:00Z", "result": "none"}
    assert status(world)["last_check"] == own


@pytest.mark.parametrize("slow", [False, True])
def test_a_resolution_that_fails_is_no_successful_check(slow):
    # Review B P2-2: GitHub unreachable, the list not verified, or an
    # answer after the short limit: the earlier check is kept as it was.
    world = machine(content(install=False))
    timed(world, f"{DAY}T02:30-05:00")
    before = status(world)["last_successful_check"]
    assert before["turn"] == DAY
    resolve = world.releases.resolve

    def late(tag, running):
        world.fake.clock += hooks.SHORT + 1
        return resolve(tag, running)

    if slow:
        world.releases.resolve = late
    else:
        world.releases.refuse["resolve"] = "GitHub did not answer"
    assert timed(world, "2027-01-16T02:30-05:00") == 1
    end = ended(world)
    assert (end["outcome"], end["step"]) == ("refused", "resolve")
    found = status(world)
    assert found["last_successful_check"] == before
    assert found["last_check"]["time"] == "2027-01-16T07:30:00Z"


@pytest.mark.parametrize("late", [False, True])
def test_a_check_that_finds_nothing_eligible_is_refused_but_worked(late):
    # HT-R-031 (*Proposed, #3642*): only the last successful check tells it
    # from a resolution that failed; the notice comes once, whichever. A
    # complete answer counts even after the short limit.
    world = machine()
    resolve = world.releases.resolve

    def none(tag, running):
        if late:
            world.fake.clock += hooks.SHORT + 1
        raise hooks.NoneEligible("nothing newer may be installed")

    world.releases.resolve = none
    for day in ("15", "16"):
        assert timed(world, f"2027-01-{day}T02:30-05:00") == 1
        end = ended(world)
        assert (end["outcome"], end["step"]) == ("refused", "resolve")
        assert end["message"] == (
            "The target cannot be named: nothing newer may be installed."
        )
        found = status(world)
        time = f"2027-01-{day}T07:30:00Z"
        assert found["last_check"] == {"time": time, "result": "refused"}
        turn = f"2027-01-{day}"
        assert found["last_successful_check"] == {"time": time, "turn": turn}
        assert found["notified"] == {"cause": "resolve: failed", "release": None}
        assert "turn_used" not in found
    assert world.product.names().count("notify") == 1
    # The same refusal with no answer behind it does not count.
    world.releases.resolve = resolve
    world.releases.refuse["resolve"] = "nothing newer may be installed"
    timed(world, "2027-01-17T02:30-05:00")
    assert status(world)["last_successful_check"]["turn"] == "2027-01-16"


def test_after_a_failed_update_nights_with_nothing_to_install_are_no_refusal():
    # HT-R-032 (*Proposed, #3646*): the failure stays in the file, each
    # check counts, and the update's own notice is the only one.
    world = machine()
    world.product.raises["health"] = engine.HookFailed("not healthy")
    assert timed(world, "2027-01-15T02:30-05:00") == 2
    world.product.raises.clear()
    mark = status(world)["failed"]
    assert mark["release"] == TARGET.tag
    world.releases.resolve = lambda tag, running: running
    for day in ("16", "17", "18", "19"):
        assert timed(world, f"2027-01-{day}T02:30-05:00") == 0
        found, time = status(world), f"2027-01-{day}T07:30:00Z"
        assert found["last_check"] == {"time": time, "result": "none"}
        assert found["last_successful_check"]["time"] == time
        assert found["failed"] == mark and "notified" not in found
    assert world.product.names().count("notify") == 1


@pytest.mark.parametrize("changes", [{"install": False}, {"campaign_hold": True}])
@pytest.mark.parametrize("worked", [True, False])
def test_with_installing_off_or_held_only_a_check_that_worked_is_the_days(
    worked, changes
):
    # P-21 (*Proposed, #3642*): a check that found nothing eligible is not
    # repeated at the night's later firings; one that failed is.
    world = machine(content(**changes))
    asked = []

    def refuse(tag, running):
        asked.append(tag)
        kind = hooks.NoneEligible if worked else hooks.HookFailed
        raise kind("nothing newer may be installed")

    world.releases.resolve = refuse
    notified = {"cause": "resolve: failed", "release": None}
    assert timed(world, f"{DAY}T02:30-05:00") == 1
    assert timed(world, f"{DAY}T02:45-05:00") == (0 if worked else 1)
    end = ended(world)
    if worked:
        assert (end["outcome"], end["step"]) == ("none", "policy")
        assert "today's check is done, and " in end["message"]
    else:
        assert (end["outcome"], end["step"]) == ("refused", "resolve")
    assert len(asked) == (1 if worked else 2)
    # The refusal stays for the portal to see, and is not notified again.
    found = status(world)
    assert found["last_check"]["result"] == "refused"
    assert found["notified"] == notified
    # The next night checks again.
    assert timed(world, "2027-01-16T02:30-05:00") == 1
    assert len(asked) == (2 if worked else 3)
    assert status(world)["notified"] == notified
    assert world.product.names().count("notify") == 1


def test_in_its_turn_the_timer_installs_once_and_records_the_turn():
    world = machine()
    assert timed(world, f"{DAY}T02:00-05:00") == 0
    assert ended(world)["outcome"] == "done"
    found = status(world)
    assert found["turn_used"] == DAY
    assert found["last_successful_check"] == {
        "time": "2027-01-15T07:00:00Z",
        "turn": DAY,
    }
    # Its next firing in the same window: the turn is used.
    assert timed(world, f"{DAY}T02:15-05:00") == 0
    end = ended(world)
    assert end["outcome"] == "none"
    assert (
        "an update already ran in this turn; the next turn begins at "
        in (end["message"])
    )
    assert resolved(world) == 1
    # The fields stay for the run after, which made neither.
    assert status(world)["turn_used"] == DAY
    assert status(world)["last_successful_check"]["turn"] == DAY
    # The next night's window is a new turn.
    timed(world, "2027-01-16T02:30-05:00")
    assert resolved(world) == 2


def test_the_jitter_puts_each_server_at_its_own_minute():
    world = machine()
    store = world.host.durable()
    state = statefiles.read_state(store, FILES)
    statefiles.write_state(store, FILES, {**state, "install_id": "x"})
    loaded = policy.read(world.host.durable(), PLACE, FILES)
    begins = policy.turn(loaded, moment(f"{DAY}T02:00-05:00")).begins("x")
    minute = int((begins.timestamp() - moment(f"{DAY}T02:00-05:00")) // 60)
    assert 0 < minute < 90
    assert timed(world, f"{DAY}T02:00-05:00") == 0
    opened = "the update window is open, but this server's turn"
    assert opened in ended(world)["message"]
    timed(world, begins.isoformat())
    assert ended(world)["outcome"] == "done"


def test_checking_off_contacts_nothing():
    world = machine(content(check=False))
    assert timed(world, f"{DAY}T03:00-05:00") == 0
    assert ended(world)["message"] == (
        "Nothing to do now: checking for new releases is off."
    )
    assert world.releases.ready == []


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ({"install": False}, "installing updates automatically is off"),
        ({"campaign_hold": True}, "the campaign hold is on, and it holds every"),
    ],
)
def test_installing_off_or_held_checks_once_a_turn_and_installs_nothing(changes, why):
    world = machine(content(**changes))
    assert timed(world, f"{DAY}T02:00-05:00") == 75
    end = ended(world)
    assert (end["outcome"], end["step"]) == ("deferred", "policy")
    assert end["message"].startswith(f"{TARGET.tag} is published; it is not ")
    assert why in end["message"]
    checks = "This run checks for a new release and installs none: "
    assert any(each.startswith(checks) for each in said(world))
    found = status(world)
    assert found["waiting"]["release"] == TARGET.tag
    assert found["last_successful_check"]["turn"] == DAY
    assert "turn_used" not in found
    assert world.product.names() == ["running_release"]
    # Once a turn: the next firing checks nothing.
    assert timed(world, f"{DAY}T02:15-05:00") == 0
    assert "today's check is done, and " in ended(world)["message"]
    assert resolved(world) == 1


@pytest.mark.parametrize("answered", ["no", "maybe"])
def test_a_clock_not_synchronized_decides_nothing_and_says_what_to_do(answered):
    world = machine(synchronized=answered)
    assert timed(world, f"{DAY}T03:00-05:00") == 0
    assert ended(world)["message"] == (
        "Nothing to do now: the server's clock is not synchronized, so the time "
        "cannot be trusted."
    )
    assert any("sudo timedatectl set-ntp true" in each for each in said(world))
    assert world.releases.ready == []


def test_with_no_file_the_default_window_is_in_the_servers_own_zone():
    world = machine(None, zone="Asia/Tokyo")
    # 02:30 in New York is 16:30 in Tokyo: outside its window.
    assert timed(world, f"{DAY}T02:30-05:00") == 0
    assert "begins at 2027-01-16 02:00 JST (Asia/Tokyo)" in ended(world)["message"]
    assert ("show", "--property=Timezone", "--value") in world.systemd.calls
    timed(world, "2027-01-16T02:30+09:00")
    assert ended(world)["outcome"] == "done"


@pytest.mark.parametrize(("zone", "status"), [("", 0), ("Asia/Tokyo", 1)])
def test_a_zone_systemd_cannot_name_gives_the_default_in_utc(zone, status):
    world = machine(None, zone=zone)
    asked = ("show", "--property=Timezone", "--value")
    world.systemd.answers[asked] = answer(f"{zone}\n", status)
    timed(world, "2027-01-16T02:30+00:00")
    assert ended(world)["outcome"] == "done"


def test_a_damaged_file_with_no_copy_checks_by_the_default_and_installs_nothing():
    world = machine(b"{")
    assert timed(world, f"{DAY}T02:30-05:00") == 75
    assert "nothing is installed until the file is put right" in ended(world)["message"]
    assert f"The update policy: {PLACE.path} cannot be used: " in said(world)[0]
    # Review A P3-4: the status file says it too (P-9, What is said),
    # whether or not a release is waiting.
    timed(world, f"{DAY}T12:00-05:00")
    found = status(world)["policy"]
    assert found["source"] == policy.DEFAULT
    assert found["said"].startswith(f"{PLACE.path} cannot be used: ")


def test_the_copy_stands_in_for_a_file_that_is_gone():
    world = machine(content(install=False))
    timed(world, "2027-01-14T23:00-05:00")
    world.host.durable().remove(PLACE.path)
    assert timed(world, f"{DAY}T02:30-05:00") == 75
    assert any("its last good copy is used" in each for each in said(world))


def test_a_copy_that_cannot_be_written_is_logged_and_the_run_goes_on():
    world = machine()
    world.host.plant_dir(FILES.policy)
    assert timed(world, f"{DAY}T02:30-05:00") == 0
    assert ended(world)["outcome"] == "done"
    assert any("last good copy was not written" in each for each in said(world))


@pytest.mark.parametrize(
    ("during", "why"),
    [
        (
            lambda world: world.host.plant(
                PLACE.path, content(campaign_hold=True), mode=0o644
            ),
            "the campaign hold is on",
        ),
        (
            lambda world: world.host.plant(
                PLACE.path, content(check=False), mode=0o644
            ),
            "checking for new releases is off",
        ),
        (
            lambda world: setattr(world.host.wall, "now", moment(f"{DAY}T05:00-05:00")),
            "the update window is closed",
        ),
        # Review B P2-3: the clock asked again, not only the policy read.
        (
            lambda world: world.systemd.answers.update(
                {tuple(platforms.CLOCK_ASKED): answer("no\n")}
            ),
            "the server's clock is not synchronized",
        ),
    ],
)
@pytest.mark.parametrize("hook", ["schema_read", "busy"])
def test_the_last_look_before_the_barrier_stops_a_run_the_policy_no_longer_lets(
    during, why, hook
):
    # P-17, P-21: a hold, or checking off, written while the run prepared,
    # or its turn ended, stops it before anything is stopped; so too
    # while the first busy check ran (review A P3-1), which may take
    # minutes: the last look comes after it.
    world = machine()
    world.product.during[hook] = lambda context: during(world)
    assert timed(world, f"{DAY}T02:30-05:00") == 75
    end = ended(world)
    assert (end["outcome"], end["step"]) == ("deferred", "policy")
    assert end["message"].startswith("Not now: ") and why in end["message"]
    assert "barrier_on" not in world.product.names()
    assert world.host.read(FILES.changing) is None
    assert "turn_used" not in status(world)


@pytest.mark.parametrize("after_barrier", [False, True])
def test_a_deferral_at_the_barrier_leaves_the_turn_for_the_next_firing(
    after_barrier,
):
    # Busy before the record, or after barrier_on (the record written,
    # then removed): either way the change did not start.
    world = machine()

    def busy(context):
        world.product.returns["busy"] = ["a backup runs"]

    if after_barrier:
        world.product.during["barrier_on"] = busy
    else:
        # Idle at stage 2's cheap busy (#3616), busy at stage 4's first.
        world.product.in_turn("busy", [], ["a backup runs"])
    assert timed(world, f"{DAY}T02:30-05:00") == 75
    assert ("barrier_off" in world.product.names()) is after_barrier
    assert "turn_used" not in status(world)
    world.product.during.clear()
    world.product.returns["busy"] = []
    timed(world, f"{DAY}T02:45-05:00")
    assert ended(world)["outcome"] == "done"


@pytest.mark.parametrize(("hook", "exit_status"), [("change", 2), ("backup", 1)])
def test_a_change_that_failed_or_was_abandoned_uses_its_turn(hook, exit_status):
    # A failed change, and one abandoned behind the barrier (a backup that
    # failed): P-11's first phase retries an abandonment in the next
    # window, not every 15 minutes, so the scheduler is not stopped
    # and the notice not sent at each firing.
    world = machine()
    world.product.raises[hook] = RuntimeError("broke")
    assert timed(world, f"{DAY}T02:30-05:00") == exit_status
    assert status(world)["turn_used"] == DAY


def test_the_turn_is_kept_with_the_change_when_the_status_is_not_written():
    # Review A P3-2: the change itself records its turn (its record, then
    # state.json), so a status file not written after an install (here
    # one that cannot be written; a kill would do the same) still leaves
    # the turn used, and the next firing installs nothing more.
    world = machine()
    records = []
    world.product.during["barrier_on"] = lambda context: records.append(
        json.loads(world.host.read(FILES.changing))
    )
    world.host.plant_dir(FILES.status)
    assert timed(world, f"{DAY}T02:30-05:00") == 0
    assert ended(world)["outcome"] == "done"
    assert records[0]["turn"] == DAY
    state = statefiles.read_state(world.host.durable(), FILES)
    assert state["turn_used"] == DAY
    assert timed(world, f"{DAY}T02:45-05:00") == 0
    assert "an update already ran in this turn" in ended(world)["message"]
    assert resolved(world) == 1


def test_a_now_records_no_turn_with_its_change():
    world = machine()
    records = []
    world.product.during["barrier_on"] = lambda context: records.append(
        json.loads(world.host.read(FILES.changing))
    )
    assert timed(world, f"{DAY}T12:00-05:00", timer=False) == 0
    assert "turn" not in records[0]
    assert "turn_used" not in statefiles.read_state(world.host.durable(), FILES)


def test_a_preflight_refusal_is_notified_once_while_it_repeats():
    # Review A P3-3: a product's refusal before anything stops (such as
    # Stewardship's missing uploader line) uses no turn, so it meets
    # every firing in the window: it is notified once, not each time.
    world = machine()
    world.product.returns["preflight"] = ["no uploader line"]
    for minute in ("30", "45"):
        assert timed(world, f"{DAY}T02:{minute}-05:00") == 1
    end = ended(world)
    assert (end["outcome"], end["step"]) == ("refused", "preflight")
    assert world.product.names().count("notify") == 1
    assert status(world)["notified"] == {"cause": "preflight", "release": TARGET.tag}


@pytest.mark.parametrize(
    ("hook", "cause"),
    [
        ("preflight", "preflight"),
        ("prune", "prune: refused"),
        # The engine's own checks too (*Proposed, #3623*).
        ("resolve", "resolve: failed"),
        ("images", "fetch: failed"),
    ],
)
def test_a_refusal_is_not_notified_again_the_next_night(hook, cause):
    # *Proposed, #3619* (HT-R-031): a firing outside the window checks
    # nothing, so it shows nothing of the trouble over; it carries the
    # refusal notified over, as it carries the last check, and the next
    # night's same refusal is not notified again.
    world = machine()
    if hook == "preflight":
        world.product.returns["preflight"] = ["no uploader line"]
    elif hook == "prune":
        world.product.raises["prune"] = hooks.HookFailed("too old")
    else:
        world.releases.refuse[cause.split(":")[0]] = "GitHub gave no answer"
    named = None if hook == "resolve" else TARGET.tag
    notified = {"cause": cause, "release": named}
    assert timed(world, f"{DAY}T02:30-05:00") == 1
    assert timed(world, f"{DAY}T12:00-05:00") == 0
    assert ended(world)["step"] == "policy"
    assert status(world)["notified"] == notified
    assert timed(world, "2027-01-16T02:30-05:00") == 1
    assert ended(world)["step"] == hook
    assert world.product.names().count("notify") == 1
    assert status(world)["notified"] == notified


@pytest.mark.parametrize("stage", ["cheap", "barrier"])
def test_a_busy_firing_keeps_the_refusal_notified_as_it_keeps_the_trouble(stage):
    # HT-R-031: a site found busy names no cause and carries over a last
    # check that was a trouble; so it carries the refusal notified over
    # too (*Proposed, #3619*), and the same refusal after it is not new.
    # So does stage 4's (review A P3-2), past the step that refused.
    world = machine()
    world.product.returns["preflight"] = ["no uploader line"]
    assert timed(world, f"{DAY}T02:30-05:00") == 1
    if stage == "cheap":
        world.product.returns["busy"] = ["a send"]
    else:
        world.product.returns["preflight"] = []
        world.product.in_turn("busy", [], ["a send"])
    world.product.calls.clear()
    assert timed(world, f"{DAY}T02:45-05:00") == 75
    assert (ended(world)["outcome"], ended(world)["step"]) == ("deferred", "busy")
    assert ("preflight" in world.product.names()) is (stage == "barrier")
    assert status(world)["notified"]["cause"] == "preflight"
    world.product.during.clear()
    world.product.returns["busy"] = []
    world.product.returns["preflight"] = ["no uploader line"]
    assert timed(world, f"{DAY}T03:00-05:00") == 1
    assert "notify" not in world.product.names()


def check_only(world):
    """Installing turned off: the next firing checks and installs none."""
    world.host.plant(PLACE.path, content(install=False), mode=0o644)
    return "2027-01-16T02:30"


def checking_off(world):
    """Checking turned off: the next firing checks nothing."""
    world.host.plant(PLACE.path, content(check=False), mode=0o644)
    return "2027-01-16T02:30"


def last_look(world):
    """The window closes while stage 3 runs: put off at the last look."""
    world.product.returns["preflight"] = []

    def closes(context):
        world.host.wall.now = moment(f"{DAY}T05:00-05:00")

    world.product.during["schema_read"] = closes
    return f"{DAY}T04:45"


@pytest.mark.parametrize("then", [check_only, checking_off, last_look])
def test_a_run_that_writes_its_own_last_check_drops_the_refusal_notified(then):
    # *Proposed, #3619* (HT-R-031, review A P3-3): each of these writes a
    # last check of its own, which shows the trouble over (The last
    # check), so the same refusal after it is notified again.
    world = machine()
    world.product.returns["preflight"] = ["no uploader line"]
    assert timed(world, f"{DAY}T02:30-05:00") == 1
    when = then(world)
    timed(world, f"{when}-05:00")
    assert ended(world)["step"] == "policy"
    assert status(world)["last_check"]["time"] != "2027-01-15T07:30:00Z"
    assert "notified" not in status(world)
    world.host.plant(PLACE.path, content(), mode=0o644)
    world.product.during.clear()
    world.product.returns["preflight"] = ["no uploader line"]
    assert timed(world, "2027-01-17T02:30-05:00") == 1
    assert world.product.names().count("notify") == 2


def test_a_run_that_goes_past_a_refusal_drops_it():
    # The refusal over (here a run that installed), the same one back
    # later is a new trouble, notified again (HT-R-031, #3619).
    world = machine()
    world.product.returns["preflight"] = ["no uploader line"]
    assert timed(world, f"{DAY}T02:30-05:00") == 1
    world.product.returns["preflight"] = []
    assert timed(world, f"{DAY}T02:45-05:00") == 0
    assert ended(world)["outcome"] == "done"
    assert "notified" not in status(world)


def test_a_release_not_yet_old_enough_is_waited_for():
    published = datetime.datetime(2027, 1, 14, 12, tzinfo=datetime.UTC)
    world = machine(published=published)
    assert timed(world, f"{DAY}T02:30-05:00") == 75
    end = ended(world)
    assert (end["outcome"], end["step"]) == ("deferred", "resolve")
    assert end["message"] == (
        f"{TARGET.tag} cannot be installed yet: it is not yet 2 days old; it will "
        f"be at 2027-01-16 07:00 EST ({NEW_YORK})."
    )
    found = status(world)
    # The list was read: a check that succeeded.
    assert found["last_successful_check"]["turn"] == DAY
    assert found["waiting"]["release"] == TARGET.tag
    assert "turn_used" not in found


def test_a_withdrawn_running_release_waits_for_no_deferral():
    published = datetime.datetime(2027, 1, 15, 7, tzinfo=datetime.UTC)
    world = machine(published=published, withdrawn=True)
    timed(world, f"{DAY}T02:30-05:00")
    assert ended(world)["outcome"] == "done"


def test_the_oldest_young_release_is_named_and_an_old_one_still_goes():
    world = machine()
    timing = Timing(PLACE, True)
    timing.loaded = policy.read(world.host.durable(), PLACE, FILES)
    world.host.wall = Clock(moment(f"{DAY}T02:30-05:00"))
    tags = [f"example-v1.{minor}.0" for minor in (3, 2, 1)]
    days = [datetime.datetime(2027, 1, day, tzinfo=datetime.UTC) for day in (15, 14)]
    young = [
        Listed(tag, False, False, day) for tag, day in zip(tags, days, strict=False)
    ]
    young.append(Listed(tags[2], False, False, None))
    newer = [(tag, tag.removeprefix("example-v")) for tag in tags]
    noted = []

    class Run:
        """What ``aged`` uses of a run: its host's clock and its log."""

        host = world.host

        @staticmethod
        def event(text, *kind, **details):
            noted.append(text)

    with pytest.raises(NotYet) as raised:
        timing.aged(Run, young, newer, RUNNING.tag)
    assert raised.value.tag == "example-v1.1.0"
    assert "GitHub's list gives no time it was published" in str(raised.value)
    old = [*young[:2], Listed(tags[2], False, False, LONG_AGO)]
    assert timing.aged(Run, old, newer, RUNNING.tag) == [newer[2]]
    assert [each.split(":")[0] for each in noted] == [
        "Not yet example-v1.3.0",
        "Not yet example-v1.2.0",
    ]


def test_now_skips_the_policy_and_says_what_it_skips():
    published = datetime.datetime(2027, 1, 15, 7, tzinfo=datetime.UTC)
    world = machine(content(install=False), published=published)
    # Installing off, in the window, the release a day old.
    assert timed(world, f"{DAY}T02:00-05:00", timer=False) == 0
    assert ended(world)["outcome"] == "done"
    skips = [each for each in said(world) if each.startswith("--now skips")]
    assert skips == [
        "--now skips the update policy, by which no update would be installed "
        "now: installing updates automatically is off.",
        f"--now skips the update policy's deferral for {TARGET.tag}: it is not yet "
        f"2 days old; it will be at 2027-01-17 02:00 EST ({NEW_YORK}).",
    ]
    found = status(world)
    # A check that succeeded, in no turn of the timer's; no turn used.
    assert found["last_successful_check"] == {
        "time": "2027-01-15T07:00:00Z",
        "turn": None,
    }
    assert "turn_used" not in found
    # --now asks systemd nothing here: its clock is not the policy's to
    # judge, and the file names the zone.
    assert world.systemd.calls == []


def test_now_with_no_file_asks_systemd_only_for_the_zone():
    # The default window is in the server's zone, which only systemd
    # names; whether the clock is synchronized --now does not ask.
    world = machine(None)
    timed(world, f"{DAY}T12:00-05:00", timer=False)
    assert world.systemd.calls == [("show", "--property=Timezone", "--value")]


@pytest.mark.parametrize(
    ("changes", "barred"),
    [
        ({"campaign_hold": True}, "the campaign hold is on, and it holds every"),
        ({"install": False}, "installing updates automatically is off"),
    ],
)
@pytest.mark.parametrize("when", ["12:00", "02:00"])
def test_now_says_it_skips_the_hold_whatever_it_names_first(changes, barred, when):
    # Review B P2-4, P-21: each skip is logged. Outside the window the
    # policy's first reason is the window; the hold is said as well.
    world = machine(content(**changes))
    assert timed(world, f"{DAY}T{when}-05:00", timer=False) == 0
    skips = [each for each in said(world) if each.startswith("--now skips")]
    assert sum(barred in each for each in skips) == 1, skips
    window = any("the update window is closed" in each for each in skips)
    assert window is (when == "12:00")


def test_now_keeps_the_copy_and_needs_no_time_zone_database(monkeypatch):
    world = machine()
    timed(world, f"{DAY}T12:00-05:00", timer=False)
    assert world.host.read(FILES.policy) is not None
    monkeypatch.setattr(policy, "_zone", lambda name: None)
    timed(world, f"{DAY}T12:00-05:00", timer=False)
    assert ended(world)["outcome"] == "none"  # it already runs: no refusal
    assert policy.NO_ZONES in said(world)[-1]


def test_with_no_time_zone_database_the_timer_neither_checks_nor_installs(
    monkeypatch,
):
    world = machine()
    monkeypatch.setattr(policy, "_zone", lambda name: None)
    assert timed(world, f"{DAY}T03:00-05:00") == 0
    assert ended(world)["message"] == f"Nothing to do now: {policy.NO_ZONES}."
    assert world.releases.ready == []


def test_a_held_site_is_still_refused_before_the_timer_decides():
    # Home must still learn the site is held, outside the window too.
    world = machine()
    names = ("release", "version", "image")
    record = {
        "run": "x",
        "time": "t",
        **{f"{side}_{name}": "v" for side in ("from", "to") for name in names},
        "stage": "change",
        "migrations": "partial",
        "writers_stopped": True,
        "background": False,
        "failed": True,
    }
    world.host.plant(FILES.changing, json.dumps(record).encode())
    assert timed(world, f"{DAY}T12:00-05:00") == 1
    assert status(world)["held_for_person"] is True


# A change cut short that the timer's run finds (HT-R-046, #3577).


def cut_short(world, stage="backup", turn=None, **fields):
    """Leave ``world`` with the record of a change to the target that was
    killed at ``stage``, its status file never written: a timer run's in
    ``turn``, or a hand-run's for None."""
    record = statefiles.changing_record("killed", RUNNING, TARGET, "t", turn)
    record |= {"stage": stage, "writers_stopped": True, **fields}
    statefiles.write_changing(world.host.durable(), FILES, record)


def undone(world):
    """Whether the runs so far undid a change cut short at the backup."""
    words = f"The change to {TARGET.tag} cut short at backup had not begun: undone."
    return words in said(world, "undo")


@pytest.mark.parametrize(
    ("changes", "when", "why"),
    [
        ({}, "12:00", "the update window is closed"),
        ({"check": False}, "02:30", "checking for new releases is off"),
        ({"check": False}, "12:00", "checking for new releases is off"),
        ({"install": False}, "12:00", "the update window is closed"),
        ({"campaign_hold": True}, "12:00", "the update window is closed"),
    ],
)
def test_a_change_cut_short_is_undone_when_the_timer_may_not_even_check(
    changes, when, why
):
    # HT-R-046's next run is any run: what the cut-short one had stopped
    # runs again at the next firing, not at the next window (or never,
    # with updates off). The policy then decides about updates alone.
    world = machine(content(**changes))
    cut_short(world)
    assert timed(world, f"{DAY}T{when}-05:00") == 0
    assert undone(world)
    assert world.product.names() == ["barrier_off"]
    assert world.host.read(FILES.changing) is None
    end = ended(world)
    assert end["outcome"] == "none" and why in end["message"]
    # Nothing is asked of GitHub: the updater's tools alone were readied.
    assert world.releases.seen == [] and len(world.releases.ready) == 2
    found = status(world)
    assert found["held_for_person"] is False and found["waiting"] is None
    assert found["running"] == RUNNING.tag
    assert found["last_successful_check"] is None and "last_update" not in found
    # The copy was kept before the record was read.
    assert world.host.read(FILES.policy) is not None


def test_a_change_cut_short_is_undone_by_a_clock_that_cannot_be_trusted():
    world = machine(synchronized="no")
    cut_short(world)
    assert timed(world, f"{DAY}T03:00-05:00") == 0
    assert undone(world) and world.product.names() == ["barrier_off"]
    assert "clock is not synchronized" in ended(world)["message"]


@pytest.mark.parametrize("changes", [{"install": False}, {"campaign_hold": True}])
def test_with_installing_off_or_held_it_is_undone_and_the_release_waits(changes):
    world = machine(content(**changes))
    cut_short(world)
    assert timed(world, f"{DAY}T02:30-05:00") == 75
    assert undone(world)
    assert world.product.names() == ["barrier_off", "running_release"]
    # The updater's tools are made ready once, though both steps need them.
    assert [each[0] for each in world.releases.ready] == ["begin", "end"]
    # What waits is the release the check found, and why: not the undoing.
    waiting = status(world)["waiting"]
    assert waiting["release"] == TARGET.tag
    assert waiting["why"].startswith(f"{TARGET.tag} is published; it is not installed")


@pytest.mark.parametrize("turn", [None, "2027-01-14"])
def test_in_its_turn_the_timer_undoes_a_change_cut_short_and_installs(turn):
    # One of a person's, or of an earlier night's: this night's turn is
    # unused, so the run goes on.
    world = machine()
    cut_short(world, turn=turn)
    assert timed(world, f"{DAY}T02:30-05:00") == 0
    assert undone(world) and ended(world)["outcome"] == "done"
    names = world.product.names()
    assert names[:2] == ["barrier_off", "running_release"]
    assert "change" in names
    assert status(world)["turn_used"] == DAY
    assert world.host.read(FILES.changing) is None


def test_a_change_cut_short_in_this_turn_is_undone_and_tried_the_next_night():
    # A change given up uses its night's turn. Killed, its run wrote the
    # turn in its record alone, so the run that undoes it must keep it.
    world = machine()
    cut_short(world, turn=DAY)
    assert timed(world, f"{DAY}T02:30-05:00") == 0
    assert undone(world) and world.product.names() == ["barrier_off"]
    used = "an update already ran in this turn"
    assert used in ended(world)["message"]
    assert status(world)["turn_used"] == DAY
    # The record is gone, and the status file says it from now on.
    assert timed(world, f"{DAY}T02:45-05:00") == 0
    assert used in ended(world)["message"] and resolved(world) == 0
    timed(world, "2027-01-16T02:30-05:00")
    assert ended(world)["outcome"] == "done"


def test_a_hand_run_that_undoes_the_timers_change_leaves_its_turn_used():
    world = machine()
    cut_short(world, turn=DAY)
    world.product.returns["busy"] = ["a send"]
    assert timed(world, f"{DAY}T02:30-05:00", timer=False) == 75
    assert undone(world) and status(world)["turn_used"] == DAY
    assert status(world)["waiting"]["release"] == TARGET.tag


def test_the_turn_is_kept_when_the_run_that_undoes_writes_no_status():
    # Review A P3-1: state.json names the turn before the record goes.
    world = machine()
    cut_short(world, turn=DAY)
    world.host.plant_dir(FILES.status)
    assert timed(world, f"{DAY}T02:30-05:00") == 0
    assert undone(world) and world.host.read(FILES.changing) is None
    assert timed(world, f"{DAY}T02:45-05:00") == 0
    assert "an update already ran in this turn" in ended(world)["message"]
    assert resolved(world) == 0


def test_the_turn_of_an_abandoned_change_is_kept_with_no_status():
    world = machine()
    world.host.plant_dir(FILES.status)
    world.product.raises["backup"] = RuntimeError("no space left")
    assert timed(world, f"{DAY}T02:30-05:00") == 1
    assert timed(world, f"{DAY}T02:45-05:00") == 0
    assert world.product.names().count("barrier_on") == 1
    assert "an update already ran in this turn" in ended(world)["message"]


def notices(world):
    """The ``hooks.Notice`` of each call of ``notify`` so far."""
    return [args[-1] for name, *args in world.product.calls if name == "notify"]


def unmarked(world):
    """Whether the ``changing`` record is there and not marked failed."""
    return json.loads(world.host.read(FILES.changing))["failed"] is False


@pytest.mark.parametrize("when", ["02:30", "12:00"])
@pytest.mark.parametrize(
    ("failing", "error"),
    [
        ("undo", hooks.HookFailed("Docker gave no answer")),
        ("undo", RuntimeError("broke")),
        ("barrier_off", hooks.HookFailed("web is not healthy")),
    ],
)
def test_a_failed_try_at_undoing_is_tried_again_at_the_next_firing(
    when, failing, error
):
    # Review A P2-1: just after a reboot, say. The site is not held for
    # good: the record stays as it was, and each try is logged and shows
    # as a refused check, which alerts if it lasts.
    world = machine()
    cut_short(world, "change", DAY, migrations="partial")
    world.product.raises[failing] = error
    for at in (when, when[:3] + "45"):
        assert timed(world, f"{DAY}T{at}-05:00") == 1
        end = ended(world)
        assert (end["outcome"], end["step"]) == ("refused", failing)
        assert "cut short at change, which this run could not undo" in end["message"]
        assert end["message"].endswith(engine.TRIED_AGAIN)
        assert unmarked(world)
        found = status(world)
        assert found["held_for_person"] is False and found["turn_used"] == DAY
        assert found["last_check"]["result"] == "refused"
        assert found["running"] == RUNNING.tag
    # Review C P2-2: what sends the alert may be stopped too, so a notice is
    # asked for, once while it repeats, naming the change's release.
    assert world.product.names().count("notify") == 1 and resolved(world) == 0
    (notice,) = notices(world)
    assert (notice.outcome, notice.step) == ("refused", failing)
    assert (notice.target, notice.held_for_person) == (TARGET.tag, False)
    assert status(world)["notified"] == {"cause": "undo", "release": TARGET.tag}
    del world.product.raises[failing]
    assert timed(world, f"{DAY}T13:00-05:00") == 0
    assert "cut short at change had not begun: undone." in said(world, "undo")[-1]
    assert world.host.read(FILES.changing) is None


def test_a_cut_short_change_whose_next_run_cannot_make_ready_is_notified_once():
    # *Proposed, #3623*: nothing was undone, and what tells of it may be
    # among what the change had stopped, as when the undo itself fails.
    world = machine()
    cut_short(world, turn=DAY)
    world.releases.refuse["begin"] = "no cosign"
    for minute in ("30", "45"):
        assert timed(world, f"{DAY}T02:{minute}-05:00") == 1
    assert unmarked(world) and status(world)["held_for_person"] is False
    assert world.product.names() == ["notify"]
    # It says what is still to be undone, and that the next firing tries.
    (notice,) = notices(world)
    assert (notice.step, notice.target) == ("records", TARGET.tag)
    assert "could not undo: The updater's own tools: no cosign." in notice.message
    assert notice.message.endswith(engine.TRIED_AGAIN)
    told = {"cause": "undo", "release": TARGET.tag}
    assert status(world)["notified"] == told
    # Another step fails at the next tries: still the same change (HT-R-046).
    del world.releases.refuse["begin"]
    world.product.raises["barrier_off"] = hooks.HookFailed("web is not healthy")
    assert timed(world, f"{DAY}T03:00-05:00") == 1
    world.releases.refuse["begin"] = "no cosign"
    assert timed(world, f"{DAY}T03:15-05:00") == 1
    assert len(notices(world)) == 1 and status(world)["notified"] == told
    del world.releases.refuse["begin"]
    world.product.raises.clear()
    assert timed(world, f"{DAY}T12:00-05:00") == 0
    assert undone(world)


@pytest.mark.parametrize("finished", [False, True])
def test_a_record_that_cannot_be_removed_is_notified_once_and_goes_later(finished):
    # *Proposed, #3623*: a try that undid the change, or found it finished,
    # but could not remove its record (a full disk, say) is a failed try
    # like the rest, so another failure after it is not told again.
    world = machine()
    cut_short(world)
    if finished:
        state = statefiles.read_state(world.host.durable(), FILES)
        done = {**state, "release": TARGET.tag}
        statefiles.write_state(world.host.durable(), FILES, done)
    unlink = world.host.fs_unlink

    def stuck(path):
        if path == FILES.changing:
            raise OSError(errno.EIO, "Input/output error")
        return unlink(path)

    world.host.fs_unlink = stuck
    for minute in ("30", "45"):
        assert timed(world, f"{DAY}T02:{minute}-05:00") == 1
        assert unmarked(world) and status(world)["held_for_person"] is False
    (notice,) = notices(world)
    assert (notice.outcome, notice.step) == ("refused", "record")
    words = "that finished, but" if finished else "cut short at backup, which"
    assert words in notice.message
    assert "record failed (Input/output error)" in notice.message
    world.releases.refuse["begin"] = "no cosign"
    assert timed(world, f"{DAY}T03:00-05:00") == 1
    assert len(notices(world)) == 1
    assert status(world)["notified"] == {"cause": "undo", "release": TARGET.tag}
    del world.releases.refuse["begin"]
    world.host.fs_unlink = unlink
    assert timed(world, f"{DAY}T12:00-05:00") == 0
    assert world.host.read(FILES.changing) is None


def test_a_finished_resumes_record_goes_at_the_next_firing():
    # *Proposed, #3664*: marked failed, as a resume's is to its end, but
    # ``state.json`` names its release, so it holds no later update.
    world = machine()
    cut_short(world, "change", failed=True)
    state = statefiles.read_state(world.host.durable(), FILES)
    done = {**state, "release": TARGET.tag}
    statefiles.write_state(world.host.durable(), FILES, done)
    unlink = world.host.fs_unlink

    def stuck(path):
        if path == FILES.changing:
            raise OSError(errno.EIO, "Input/output error")
        return unlink(path)

    world.host.fs_unlink = stuck
    assert timed(world, f"{DAY}T02:30-05:00") == 1
    message = ended(world)["message"]
    assert "that finished, but this run could not remove its record" in message
    assert message.endswith("The next firing of the timer tries again.")
    assert status(world)["held_for_person"] is False and len(notices(world)) == 1
    world.host.fs_unlink = unlink
    # Outside the window too.
    assert timed(world, f"{DAY}T12:00-05:00") == 0
    assert world.host.read(FILES.changing) is None
    assert status(world)["held_for_person"] is False
    assert "undo" not in world.product.names()


def test_a_run_by_hand_that_cannot_undo_marks_the_record():
    world = machine()
    cut_short(world, turn=DAY)
    world.product.raises["barrier_off"] = hooks.HookFailed("web is not healthy")
    assert timed(world, f"{DAY}T12:00-05:00", timer=False) == 1
    assert "This run marked it so" in ended(world)["message"]
    assert not unmarked(world) and status(world)["held_for_person"] is True


@pytest.mark.parametrize("failing", ["barrier_off", "state.json"])
def test_the_timers_own_abandoned_change_is_undone_at_the_next_firing(failing):
    # The same, when the run that stopped the scheduler cannot start it
    # again, or cannot keep its turn: not marked failed, not held.
    world = machine()
    world.product.raises["backup"] = RuntimeError("no space left")
    if failing == "barrier_off":
        world.product.raises[failing] = hooks.HookFailed("it did not start")
    else:

        def unwritable(context):
            """A directory where ``state.json`` was."""
            world.host.durable().remove(FILES.state)
            world.host.plant_dir(FILES.state)

        world.product.during["barrier_off"] = unwritable
    assert timed(world, f"{DAY}T02:30-05:00") == 1
    end = ended(world)
    assert (end["outcome"], end["step"]) == ("abandoned", "backup")
    assert "no space left" in end["message"]
    assert end["message"].endswith(engine.TRIED_AGAIN)
    assert unmarked(world)
    found = status(world)
    assert (found["held_for_person"], found["turn_used"]) == (False, DAY)
    assert found["last_check"]["result"] == "abandoned"
    if failing != "barrier_off":
        return
    # The next firing's failed try is the same trouble: one notice.
    assert timed(world, f"{DAY}T02:40-05:00") == 1
    assert [notice.outcome for notice in notices(world)] == ["abandoned"]
    world.product.raises.clear()
    assert timed(world, f"{DAY}T02:45-05:00") == 0
    assert undone(world) and world.host.read(FILES.changing) is None


# A container runtime and its service, as ``Timing``'s ``runtime``.
RUNTIME = platforms.Program(
    PurePosixPath("/usr/bin/exampled"),
    "exampled",
    "The example runs in it.",
    service=(PurePosixPath("/usr/bin/systemctl"), "exampled.service"),
)


@pytest.mark.parametrize("by_timer", [True, False])
def test_the_timer_undoes_nothing_while_the_container_runtime_is_stopped(by_timer):
    # Review A P3-3: asking a stopped one anything would start it. A
    # person's run is free to.
    world = machine()
    cut_short(world, turn=DAY)
    world.host.plant(RUNTIME.service[0], b"\x7fELF", mode=0o755)
    unit = Answers({("is-active", "exampled.service"): answer("inactive\n", 3)})
    world.host.programs[str(RUNTIME.service[0])] = unit
    world.host.wall = Clock(moment(f"{DAY}T12:00-05:00"))

    def run():
        """One run with the runtime; return its exit status."""
        timing = Timing(PLACE, by_timer, runtime=RUNTIME)
        return world.update(engine.Wanted(None), now=not by_timer, timing=timing)[1]

    if not by_timer:
        run()
        assert undone(world) and unit.calls == []
        return
    # No notice either: what sends one may start the runtime. Nor when the
    # updater cannot make its own tools ready first (*Proposed, #3623*).
    world.releases.refuse["begin"] = "no cosign"
    assert run() == 1
    assert "no cosign" in ended(world)["message"]
    assert world.product.names() == [] and "notified" not in status(world)
    del world.releases.refuse["begin"]
    assert run() == 1
    assert world.product.names() == [] and unmarked(world)
    assert "exampled is not running" in ended(world)["message"]
    assert status(world)["held_for_person"] is False
    unit.answers[("is-active", "exampled.service")] = answer("active\n")
    assert run() == 0
    assert undone(world)


@pytest.mark.parametrize(
    ("by_timer", "held"), [(True, False), (False, True)], ids=["timer", "by hand"]
)
def test_an_interrupted_run_holds_the_site_unless_the_timer_undoes_it(by_timer, held):
    # Review A P3-4: no CRITICAL alert for what the next firing undoes.
    world = machine()
    world.product.raises["backup"] = Interrupted(signal.SIGTERM)
    timed(world, f"{DAY}T02:30-05:00", timer=by_timer)
    end = ended(world)
    assert end["outcome"] == "interrupted"
    assert "starts again what it stopped" in end["message"]
    assert unmarked(world)
    found = status(world)
    assert found["held_for_person"] is held
    assert found["last_check"]["result"] == "interrupted"


def test_a_timer_run_interrupted_past_the_change_holds_the_site():
    world = machine()
    world.product.raises["start"] = Interrupted(signal.SIGTERM)
    timed(world, f"{DAY}T02:30-05:00")
    assert not unmarked(world) and status(world)["held_for_person"] is True


@pytest.mark.parametrize("failed", [True, False])
def test_what_runs_stays_unknown_after_a_failed_change(failed):
    # Review A P3-5: HT-R-031, until a person records it; also when the
    # run that failed was killed before it marked its record.
    world = machine()
    cut_short(world, "change", DAY, failed=failed, migrations="partial")
    world.product.raises["undo"] = hooks.HookFailed("it began", hooks.FAILED)
    for when in ("02:30", "02:45"):
        assert timed(world, f"{DAY}T{when}-05:00") == 1
        assert status(world)["running"] is None
    assert by_name(world, f"{DAY}T12:00-05:00", engine.RECORD) == 0
    assert status(world)["running"] == RUNNING.tag


def test_a_change_marked_failed_before_it_began_leaves_the_old_release_running():
    world = machine()
    cut_short(world, "backup", DAY, failed=True)
    assert timed(world, f"{DAY}T02:30-05:00") == 1
    assert status(world)["running"] == RUNNING.tag


@pytest.mark.parametrize("state", [b"{", None])
def test_a_run_refused_before_the_record_still_says_the_site_is_held(state):
    # Review A P3-6: state.json damaged or gone, so no firing can undo.
    world = machine()
    cut_short(world, turn=DAY)
    if state is None:
        world.host.durable().remove(FILES.state)
    else:
        world.host.plant(FILES.state, state)
    assert timed(world, f"{DAY}T02:30-05:00") == 1
    assert unmarked(world) and status(world)["held_for_person"] is True


@pytest.mark.parametrize("when", ["02:30", "12:00"])
def test_a_change_the_timer_finds_begun_is_marked_failed_whatever_the_time(when):
    # The records that hold or refuse every run come before the policy.
    world = machine()
    cut_short(world, "change", DAY, migrations="partial")
    world.product.raises["undo"] = hooks.HookFailed("it began", hooks.FAILED)
    assert timed(world, f"{DAY}T{when}-05:00") == 1
    end = ended(world)
    assert end["outcome"] == "refused"
    assert "This run marked it so" in end["message"]
    assert end["message"].endswith(engine.HELD_NEXT)
    assert json.loads(world.host.read(FILES.changing))["failed"] is True
    found = status(world)
    assert found["held_for_person"] is True and found["turn_used"] == DAY
    # Each later firing refuses, asks the product nothing but its notice,
    # and repeats no notice.
    world.product.calls.clear()
    assert timed(world, "2027-01-16T02:30-05:00") == 1
    assert world.product.names() == [] and resolved(world) == 0


def test_a_record_left_by_a_finished_change_goes_outside_the_window_too():
    world = machine()
    store = world.host.durable()
    state = statefiles.read_state(store, FILES)
    statefiles.write_state(store, FILES, {**state, "release": TARGET.tag})
    cut_short(world, "change", DAY)
    assert timed(world, f"{DAY}T12:00-05:00") == 0
    assert "finished and was recorded" in said(world, "undo")[0]
    assert world.product.names() == []
    found = status(world)
    assert (found["held_for_person"], found["turn_used"]) == (False, DAY)
    assert statefiles.read_state(store, FILES)["turn_used"] == DAY


def by_name(world, when, kind, timing=None, tag=None):
    """One of the runs a person asks for by name (``kind``) at ``when``,
    as the entry point starts it; return its exit status."""
    world.host.wall = Clock(moment(when))
    _, status = world.update(engine.Wanted(tag), now=True, kind=kind, timing=timing)
    return status


def test_a_resume_skips_the_policy_says_so_and_keeps_the_changes_turn():
    # A resume is a person's run (P-21): it goes on at noon, with the hold
    # on, and its last look stops nothing. The turn stays the one its
    # change started in, so the timer installs nothing more that night.
    world = machine(content(campaign_hold=True))
    cut_short(world, "change", DAY, failed=True, migrations="partial")
    timing = Timing(PLACE, False, "--resume")
    world.releases = FakeReleases()
    assert by_name(world, f"{DAY}T12:00-05:00", engine.RESUME, timing) == 0
    assert ended(world)["outcome"] == "done"
    skips = [each for each in said(world) if " skips the update policy" in each]
    assert skips and all(each.startswith("--resume skips") for each in skips)
    assert any("the campaign hold is on" in each for each in skips)
    assert world.host.read(FILES.policy) is not None
    state = statefiles.read_state(world.host.durable(), FILES)
    assert (state["release"], state["turn_used"]) == (TARGET.tag, DAY)
    found = status(world)
    assert found["turn_used"] == DAY and found["held_for_person"] is False
    assert found["last_successful_check"]["turn"] is None


def test_a_resume_names_itself_when_it_skips_the_deferral():
    # Review B P3-1: ``aged``'s line names the option the run was given.
    young = datetime.datetime.fromisoformat(f"{DAY}T00:00-05:00")
    world = machine(published=young)
    cut_short(world, "change", DAY, failed=True, migrations="partial")
    timing = Timing(PLACE, False, "--resume")
    by_name(world, f"{DAY}T12:00-05:00", engine.RESUME, timing)
    early = [each for each in said(world) if "deferral for" in each]
    assert len(early) == 1
    assert early[0].startswith(
        f"--resume skips the update policy's deferral for {TARGET.tag}: "
    )


def test_a_running_release_recorded_keeps_the_turn_of_the_change_it_settles():
    # A person went back from the release a timer's run was killed in: a
    # newer one is not installed in that same turn.
    world = machine()
    cut_short(world, "change", DAY, failed=True, migrations="partial")
    assert by_name(world, f"{DAY}T02:30-05:00", engine.RECORD) == 0
    assert status(world)["turn_used"] == DAY
    assert timed(world, f"{DAY}T02:45-05:00") == 0
    assert "an update already ran in this turn" in ended(world)["message"]


def test_a_resume_in_a_later_turn_leaves_that_one_unused():
    world = machine()
    cut_short(world, "change", "2027-01-14", failed=True, migrations="partial")
    world.releases = FakeReleases()
    timing = Timing(PLACE, False, "--resume")
    when = f"{DAY}T02:30-05:00"
    assert by_name(world, when, engine.RESUME, timing, NEWER.tag) == 0
    assert status(world)["turn_used"] == "2027-01-14"


# Both changes of the clock in New York, 2027: on 14 March 02:00 EST
# becomes 03:00 EDT; on 7 November 02:00 EDT becomes 01:00 EST again.
@pytest.mark.parametrize(
    ("start", "end", "first", "again"),
    [
        # Spring: a window from 02:30, in the hour the clocks skip, opens
        # as they jump to 03:00 EDT, so its first firing installs; 03:30
        # EDT, half an hour later, is the same night's turn. The zone
        # merely attached to 02:30 that night gives 03:30 EDT, which
        # would open the window half an hour after this first firing.
        ("02:30", "05:00", "2027-03-14T03:00-04:00", "2027-03-14T03:30-04:00"),
        # Autumn: the window across the repeated hour is an hour longer,
        # and 01:20 EST is the same night's turn as 01:20 EDT.
        ("00:30", "02:30", "2027-11-07T01:20-04:00", "2027-11-07T01:20-05:00"),
    ],
)
def test_the_timer_installs_once_a_night_across_both_changes_of_the_clock(
    start, end, first, again
):
    world = machine(content(start=start, end=end))
    timed(world, first)
    assert ended(world)["outcome"] == "done"
    assert timed(world, again) == 0
    assert "an update already ran in this turn" in ended(world)["message"]
    assert resolved(world) == 1


def test_hourly_turns_tell_the_two_readings_of_a_repeated_hour_apart():
    world = machine(content(cadence="hourly", start="00:00", end="04:00"))
    timed(world, "2027-11-07T01:05-04:00")
    assert status(world)["turn_used"] == "2027-11-07T01:00-04:00"
    # The same local hour again, an hour later: its own turn, which
    # checks again (and finds the target already running).
    timed(world, "2027-11-07T01:05-05:00")
    assert resolved(world) == 2
    assert ended(world)["message"] == f"{TARGET.tag} already runs; nothing to do."


def test_the_two_questions_of_systemd_are_the_calls_a_product_allows():
    asked = {
        (str(TIMEDATECTL), "show", "--property=NTPSynchronized", "--value"),
        (str(TIMEDATECTL), "show", "--property=Timezone", "--value"),
    }
    assert asked == CALLS


# The service's text, whole, so that each key is held in its own section
# (systemd ignores a key in the wrong one). No start-up limit: a run that
# installs may take hours, and each step has its own limit. TERM to the
# run alone, which stops its children each within its grace. SIGPIPE not
# ignored, as the plan asks. No TZ or other environment: the policy's
# zone is the run's to read. No [Install]: only the timer starts it.
SERVICE = """[Unit]
Description=ParishKit example updater: one run of the update timer
Documentation=https://github.com/epiphany40223/parishkit/blob/main/docs/specs/host-tooling/spec.md#timer-and-policy
Wants=network-online.target
After=network-online.target{after}

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/parishkit-example-update --timer
TimeoutStartSec=infinity
TimeoutStopSec=4500
KillMode=mixed
IgnoreSIGPIPE=no
SuccessExitStatus=75
"""
TIMER = """[Unit]
Description=ParishKit example updater: every 15 minutes

[Timer]
OnCalendar=*-*-* *:00/15:00 UTC
Persistent=false

[Install]
WantedBy=timers.target
"""


def test_the_units_run_the_installed_tool_by_the_timer_every_quarter_hour():
    name = "parishkit-example-update"
    assert timer.units("example", 4500.0) == {
        f"{name}.service": SERVICE.format(after=""),
        f"{name}.timer": TIMER,
    }
    assert engine.STATUS["deferred"] == timer.DEFERRED_STATUS == 75


def test_the_service_is_ordered_after_the_units_a_product_names():
    # Review A P2-1: so at a shutdown systemd stops the run, and the
    # clean-up its hooks make, before those units; it neither wants nor
    # requires them, so a firing starts none a person stopped.
    after = ("docker.service", "containerd.service")
    service = timer.units("example", 4500, after)["parishkit-example-update.service"]
    assert service == SERVICE.format(after=" docker.service containerd.service")


# A stuck update made visible (*Proposed, #3628*; the Administrator's answers
# 2 and 3 on #3622): the status file's ``put_off`` and ``busy_unanswered``.
NIGHTS = ("2027-01-15", "2027-01-16", "2027-01-17", "2027-01-18")


def window(world, day):
    """Every firing of ``day``'s window, 02:00 to 04:45 in New York, then
    the first after it closes, at 05:00, which counts the night."""
    for hour in ("02", "03", "04"):
        for minute in ("00", "15", "30", "45"):
            timed(world, f"{day}T{hour}:{minute}-05:00")
    timed(world, f"{day}T05:00-05:00")


def put_off(world):
    """The status file's count of nights put off."""
    return status(world)["put_off"]


def busy_nights(world, count):
    """``count`` of ``NIGHTS``, the site busy at every firing."""
    world.product.returns["busy"] = ["a send"]
    for day in NIGHTS[:count]:
        window(world, day)
    assert put_off(world)["nights"] == count


def test_each_night_put_off_because_the_site_is_busy_counts_once_it_ends():
    # Only a window that has ended counts: until then its update may still
    # go in, so the third night does not count at its first busy firing.
    world = machine()
    world.product.returns["busy"] = ["a send"]
    for count, day in enumerate(NIGHTS[:3]):
        assert timed(world, f"{day}T02:00-05:00") == 75
        assert put_off(world) == {"nights": count, "night": day, "busy": True}
        window(world, day)
        counted = {"nights": count + 1, "night": NIGHTS[count + 1], "busy": False}
        assert put_off(world) == counted
    assert "turn_used" not in status(world) and notices(world) == []


KEPT = {"since": "2027-01-14T07:00:00Z", "last": "2027-01-14T07:45:00Z"}


def kept_unanswered(world, value=KEPT):
    """The last run's status file, given ``busy_unanswered``."""
    fields = {**status(world), "busy_unanswered": value}
    statefiles.write_status(world.host.durable(), FILES, fields, None)


@pytest.mark.parametrize("how", ["update", "nothing to install"])
def test_an_update_or_a_night_with_nothing_to_install_starts_again(how):
    # Review B P2-2: it clears a busy check with no answer too, which a run
    # that asks none would otherwise carry over for ever.
    world = machine()
    busy_nights(world, 2)
    kept_unanswered(world)
    if how == "update":
        world.product.returns["busy"] = []
    else:
        world.releases.resolve = lambda tag, running: running
    assert timed(world, f"{NIGHTS[2]}T02:00-05:00") == 0
    assert ended(world)["outcome"] == ("done" if how == "update" else "none")
    assert put_off(world) == {"nights": 0, "night": NIGHTS[2], "busy": False}
    assert status(world)["busy_unanswered"] is None
    window(world, NIGHTS[2])
    assert put_off(world)["nights"] == 0


def test_a_night_whose_update_goes_in_after_a_busy_firing_does_not_count():
    world = machine()
    busy_nights(world, 1)
    # Busy at 02:00, idle from 02:15 on: installed then.
    world.product.in_turn("busy", ["a send"], [])
    window(world, NIGHTS[1])
    assert put_off(world)["nights"] == 0
    assert status(world)["last_update"]["outcome"] == "done"


@pytest.mark.parametrize(
    ("busy", "counted"),
    [
        # Busy at 02:00, then refused at every later firing: the update was
        # tried, and refused, so the night was not put off as busy.
        ((["a send"], []), False),
        # Refused at 02:00, then busy at every later firing: it was.
        (([], ["a send"]), True),
    ],
    ids=["busy-then-refused", "refused-then-busy"],
)
def test_a_night_counts_only_if_its_last_decisive_firing_was_busy(busy, counted):
    # Review A P3-1: the night as the Administrator put it, put off because
    # the site was busy, not merely busy once.
    world = machine()
    busy_nights(world, 1)
    world.product.in_turn("busy", *busy)
    world.product.returns["preflight"] = ["no uploader line"]
    window(world, NIGHTS[1])
    assert put_off(world)["nights"] == (2 if counted else 1)


def test_a_night_cut_short_by_a_signal_is_not_put_off_as_busy():
    # Busy at 02:00, then cut short at 02:15 (the server shut down) and
    # off until after the window: the night was not put off as busy.
    world = machine()
    busy_nights(world, 1)
    world.product.in_turn("busy", ["a send"], [])
    world.product.raises["backup"] = Interrupted(signal.SIGTERM)
    for when in ("02:00", "02:15"):
        timed(world, f"{NIGHTS[1]}T{when}-05:00")
    assert ended(world)["outcome"] == "interrupted"
    assert put_off(world) == {"nights": 1, "night": NIGHTS[1], "busy": False}
    world.product.raises.clear()
    timed(world, f"{NIGHTS[1]}T05:00-05:00")
    assert put_off(world)["nights"] == 1


def test_a_night_the_server_was_off_neither_counts_nor_breaks_the_count():
    world = machine()
    busy_nights(world, 2)
    # Off for the whole of NIGHTS[2]'s window; busy again the next night.
    window(world, NIGHTS[3])
    assert put_off(world) == {"nights": 3, "night": "2027-01-19", "busy": False}


def test_with_the_weekly_cadence_each_window_is_one_night():
    # Its windows are a week apart (Fridays here); the firings between
    # are in the next window's night, so they add nothing.
    world = machine(content(cadence="weekly", weekday="friday"))
    world.product.returns["busy"] = ["a send"]
    fridays = ("2027-01-15", "2027-01-22", "2027-01-29")
    for count, day in enumerate(fridays, 1):
        window(world, day)
        timed(world, f"{day}T12:00-05:00")
        assert put_off(world)["nights"] == count
    assert put_off(world)["night"] == "2027-02-05"


def not_old_enough(world):
    """The release published on the third night: not two days old."""
    world.releases.published = datetime.datetime(2027, 1, 17, tzinfo=datetime.UTC)


def planted(**fields):
    """Put the policy file ``content(**fields)`` in place."""

    def plant(world):
        world.host.plant(PLACE.path, content(**fields), mode=0o644)

    return plant


@pytest.mark.parametrize(
    ("timing", "left"),
    [
        # Held on purpose (*Proposed, #3628*, the coordinator's decision):
        # the updater is not trying, so nothing is stuck, and both start
        # again; three fresh busy nights are needed once the hold ends.
        (planted(install=False), False),
        (planted(campaign_hold=True), False),
        (planted(check=False), False),
        # Put off by the release's age alone: the updater still tries.
        (not_old_enough, True),
    ],
    ids=["installing-off", "held", "checking-off", "not-old-enough"],
)
def test_a_hold_starts_both_again_and_the_release_age_leaves_them(timing, left):
    world = machine()
    busy_nights(world, 2)
    kept_unanswered(world)
    timing(world)
    assert timed(world, f"{NIGHTS[2]}T02:00-05:00") in (0, 75)
    assert ended(world)["step"] in ("policy", "resolve")
    assert put_off(world)["nights"] == (2 if left else 0)
    assert status(world)["busy_unanswered"] == (KEPT if left else None)
    window(world, NIGHTS[2])
    assert put_off(world)["nights"] == (2 if left else 0)
    # Allowed again, the next busy night is the third, or the first.
    world.host.plant(PLACE.path, content(), mode=0o644)
    world.releases.published = LONG_AGO
    window(world, NIGHTS[3])
    assert put_off(world)["nights"] == (3 if left else 1)


def test_a_refused_night_leaves_the_count():
    world = machine()
    busy_nights(world, 2)
    world.product.returns["busy"] = []
    world.product.returns["preflight"] = ["no uploader line"]
    window(world, NIGHTS[2])
    assert put_off(world)["nights"] == 2


def test_with_the_hourly_cadence_a_window_is_one_night():
    world = machine(content(cadence="hourly"))
    world.product.returns["busy"] = ["a send"]
    window(world, NIGHTS[0])
    assert put_off(world) == {"nights": 1, "night": NIGHTS[1], "busy": False}


def test_a_hand_run_put_off_counts_no_night_and_one_that_installs_resets():
    world = machine()
    busy_nights(world, 2)
    assert timed(world, f"{NIGHTS[2]}T12:00-05:00", timer=False) == 75
    assert put_off(world)["nights"] == 2
    world.product.returns["busy"] = []
    assert timed(world, f"{NIGHTS[2]}T12:15-05:00", timer=False) == 0
    assert put_off(world)["nights"] == 0


def test_no_answer_at_the_barrier_puts_each_firing_off_and_says_since_when():
    # The Administrator's answer 3 on #3622: no update at that firing, the
    # next tries again; never a night put off because the site was busy.
    world = machine()
    world.product.returns["busy"] = None
    assert timed(world, f"{DAY}T02:00-05:00") == 75
    end = ended(world)
    assert (end["outcome"], end["step"]) == ("deferred", "busy")
    assert end["message"] == "Whether the site is busy cannot be told (no answer)."
    assert world.host.read(FILES.changing) is None
    first = "2027-01-15T07:00:00Z"
    assert status(world)["busy_unanswered"] == {"since": first, "last": first}
    assert put_off(world) == {"nights": 0, "night": DAY, "busy": False}
    assert timed(world, f"{DAY}T02:15-05:00") == 75
    again = {"since": first, "last": "2027-01-15T07:15:00Z"}
    assert status(world)["busy_unanswered"] == again
    # A firing outside the window asks nothing, so it keeps it.
    timed(world, f"{DAY}T12:00-05:00")
    assert status(world)["busy_unanswered"] == again
    window(world, NIGHTS[1])
    found = status(world)
    last = {"since": first, "last": "2027-01-16T09:45:00Z"}
    assert (found["busy_unanswered"], found["put_off"]["nights"]) == (last, 0)
    # Its failure at both stages is notified once while it repeats (#3619).
    assert [notice.step for notice in notices(world)] == ["busy"]
    assert found["notified"]["cause"] == "busy: no answer"
    # The first check that answers ends it, and the update goes in.
    world.product.returns["busy"] = []
    assert timed(world, f"{NIGHTS[2]}T02:00-05:00") == 0
    assert status(world)["busy_unanswered"] is None


@pytest.mark.parametrize("fault", ["second", "raises"])
def test_either_of_stage_fours_checks_with_no_answer_counts(fault):
    world = machine()
    product = world.product
    if fault == "second":
        product.in_turn("busy", [], [], None)
    else:

        def broken(context):
            """The database goes once the barrier is up."""
            product.raises["busy"] = hooks.HookFailed("no database")

        product.during["barrier_on"] = broken
    assert timed(world, f"{DAY}T02:00-05:00") == 75
    assert product.names().count("barrier_off") == 1
    since = status(world)["busy_unanswered"]["since"]
    assert since == "2027-01-15T07:00:00Z"
    assert put_off(world)["busy"] is False


def test_a_hand_run_with_no_answer_says_since_when_and_counts_no_night():
    world = machine()
    busy_nights(world, 1)
    world.product.returns["busy"] = None
    assert timed(world, f"{NIGHTS[1]}T12:00-05:00", timer=False) == 75
    now = "2027-01-16T17:00:00Z"
    assert status(world)["busy_unanswered"] == {"since": now, "last": now}
    assert put_off(world) == {"nights": 1, "night": NIGHTS[1], "busy": False}


def test_what_is_carried_over_is_only_its_two_times():
    # Review A P3-4: rebuilt, not kept as it was found.
    world = machine()
    store = world.host.durable()
    given = {**KEPT, "extra": "x" * 40}
    statefiles.write_status(store, FILES, {"busy_unanswered": given}, None)
    timed(world, f"{DAY}T12:00-05:00")
    assert status(world)["busy_unanswered"] == KEPT


@pytest.mark.parametrize(
    ("script", "when", "found"),
    [
        # Stage 2's cheap check alone ends nothing (#3616): carried over.
        ("cheap fails, refused", "02:00", KEPT),
        ("outside the window", "12:00", KEPT),
        # Any check that answers ends it, at stage 2 or 4.
        ("cheap busy", "02:00", None),
        ("cheap fails, then idle", "02:00", None),
    ],
)
def test_only_stage_fours_checks_start_it_and_any_answer_ends_it(script, when, found):
    world = machine()
    store = world.host.durable()
    statefiles.write_status(store, FILES, {"busy_unanswered": KEPT}, None)
    product = world.product
    if script == "cheap fails, refused":
        product.returns["busy"] = None
        product.returns["preflight"] = ["no uploader line"]
    elif script == "cheap busy":
        product.returns["busy"] = ["a send"]
    elif script == "cheap fails, then idle":
        product.in_turn("busy", None, [])
    timed(world, f"{DAY}T{when}-05:00")
    assert status(world)["busy_unanswered"] == found


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"put_off": {"nights": "2", "night": None, "busy": False}},
        {"put_off": {"nights": -1, "night": None, "busy": False}},
        {"put_off": [2]},
        {"busy_unanswered": {"since": "2027-01-14T07:00:00Z"}},
        {"busy_unanswered": {"since": 5, "last": "2027-01-14T07:00:00Z"}},
        # Text that sorts before now but is no time (review A P3-4).
        {"busy_unanswered": {"since": "", "last": "0"}},
        {"busy_unanswered": {"since": "2027-01-14T07:00:00", "last": KEPT["last"]}},
        {"busy_unanswered": {"since": KEPT["last"], "last": KEPT["since"]}},
        # From a clock put right: started again.
        {"busy_unanswered": {"since": "2028-01-14T07:00:00Z", "last": "2028-01-14"}},
        {"busy_unanswered": {"since": KEPT["since"], "last": "2028-01-14T07:00:00Z"}},
    ],
    ids=[
        *("older", "text", "negative", "list", "half", "number"),
        *("empty", "no-zone", "out-of-order", "future", "future-last"),
    ],
)
def test_a_status_file_without_them_or_in_no_form_reads_as_none(fields):
    world = machine()
    store = world.host.durable()
    kept = {"time": "2027-01-14T07:30:00Z", "result": "done"}
    statefiles.write_status(store, FILES, {"last_check": kept, **fields}, None)
    world.product.returns["busy"] = None
    assert timed(world, f"{DAY}T02:00-05:00") == 75
    found = status(world)
    assert found["put_off"] == {"nights": 0, "night": DAY, "busy": False}
    now = "2027-01-15T07:00:00Z"
    assert found["busy_unanswered"] == {"since": now, "last": now}


# How often the policy has the timer check (*Proposed, #3641*): the status
# file's ``checks``, from which the portal tells how long is too long.
SUNDAY = {"cadence": "weekly", "weekday": "sunday"}


def checks(world):
    """The status file's ``checks``, or None."""
    return status(world).get("checks")


@pytest.mark.parametrize(
    ("changes", "every"),
    [
        ({}, "day"),
        ({"cadence": "hourly"}, "day"),
        (SUNDAY, "sunday"),
        # Installing nothing, it checks once a day whatever the cadence.
        ({**SUNDAY, "install": False}, "day"),
        ({**SUNDAY, "campaign_hold": True}, "day"),
        ({"check": False}, None),
        ({**SUNDAY, "check": False}, None),
    ],
)
@pytest.mark.parametrize("by_timer", [True, False], ids=["timer", "now"])
def test_the_status_says_how_often_the_policy_checks(changes, every, by_timer):
    world = machine(content(**changes))
    timed(world, f"{DAY}T12:00-05:00", timer=by_timer)
    # No change was seen, so none is claimed.
    assert checks(world) == {"every": every, "since": None}


def test_a_changed_policy_says_since_when_and_keeps_it():
    world = machine(content(**SUNDAY))
    timed(world, f"{DAY}T12:00-05:00")
    for hour, changes, every, since in (
        ("13", {}, "day", "18"),
        ("14", {"check": False}, None, "19"),
        ("15", {}, "day", "20"),
        # Daily made weekly: the last daily check still counts.
        ("16", SUNDAY, "sunday", "20"),
        # Another day: the next check may be 13 days after the last.
        ("17", {**SUNDAY, "weekday": "saturday"}, "saturday", "22"),
        ("18", {**SUNDAY, "check": False}, None, "23"),
    ):
        planted(**changes)(world)
        timed(world, f"{DAY}T{hour}:00-05:00")
        changed = {"every": every, "since": f"{DAY}T{since}:00:00Z"}
        assert checks(world) == changed
        timed(world, f"{DAY}T{hour}:15-05:00")
        assert checks(world) == changed


def test_the_hourly_cadence_is_no_change_from_the_daily_one():
    world = machine()
    timed(world, f"{DAY}T12:00-05:00")
    planted(cadence="hourly")(world)
    timed(world, f"{DAY}T13:00-05:00")
    assert checks(world) == {"every": "day", "since": None}


def test_a_run_that_can_use_no_policy_keeps_how_often(monkeypatch):
    # No time-zone database: the server checks nothing, which is a fault to
    # alert on by the last limit known, not a choice.
    world = machine(content(**SUNDAY))
    timed(world, f"{DAY}T12:00-05:00")
    monkeypatch.setattr(policy, "_zone", lambda name: None)
    timed(world, f"{DAY}T13:00-05:00")
    assert status(world)["policy"]["source"] is None
    assert checks(world) == {"every": "sunday", "since": None}


@pytest.mark.parametrize("kind", [engine.RECORD, engine.INSTALL])
def test_a_run_that_reads_no_policy_keeps_how_often(kind):
    world = machine(content(**SUNDAY))
    timed(world, f"{DAY}T12:00-05:00")
    before = status(world)["policy"]
    by_name(world, f"{DAY}T13:00-05:00", kind)
    # The policy the last run used too, as that run told it (#3214).
    assert status(world)["policy"] == before
    assert before["settings"]["weekday"] == "sunday"
    assert before["read_at"] == f"{DAY}T17:00:00Z"
    assert checks(world) == {"every": "sunday", "since": None}


def last_said(world, given):
    """The status file as the last run left it, its ``checks`` ``given``."""
    statefiles.write_status(world.host.durable(), FILES, {"checks": given}, None)


def test_a_resume_says_how_often_too():
    world = machine(content(**SUNDAY))
    last_said(world, {"every": None, "since": None})
    cut_short(world, "change", DAY, failed=True, migrations="partial")
    world.releases = FakeReleases()
    timing = Timing(PLACE, False, "--resume")
    assert by_name(world, f"{DAY}T12:00-05:00", engine.RESUME, timing) == 0
    assert checks(world) == {"every": "sunday", "since": f"{DAY}T17:00:00Z"}


def test_a_run_refused_by_the_records_says_how_often_too():
    # The policy is read before them, so a damaged state.json hides nothing.
    world = machine(content(**SUNDAY))
    last_said(world, {"every": None, "since": None})
    world.host.plant(FILES.state, b"{")
    assert timed(world, f"{DAY}T12:00-05:00") == 1
    assert checks(world) == {"every": "sunday", "since": f"{DAY}T17:00:00Z"}


def test_an_older_updaters_run_in_between_forgets_since_when():
    # It leaves the field out, so the next run has seen no change.
    world = machine(content(**SUNDAY))
    last_said(world, {"every": None, "since": None})
    timed(world, f"{DAY}T12:00-05:00")
    fields = {name: value for name, value in status(world).items() if name != "checks"}
    world.host.plant(FILES.status, json.dumps(fields).encode())
    timed(world, f"{DAY}T13:00-05:00")
    assert checks(world) == {"every": "sunday", "since": None}


@pytest.mark.parametrize("before", ["day", "saturday", None])
def test_a_change_still_to_come_starts_again_now(before):
    # From a clock put right, whether or not the policy changed again since.
    world = machine()
    last_said(world, {"every": before, "since": "2028-01-14T07:00:00Z"})
    timed(world, f"{DAY}T12:00-05:00")
    assert checks(world) == {"every": "day", "since": f"{DAY}T17:00:00Z"}


@pytest.mark.parametrize(
    "given",
    [
        *(None, "day", {}, {"since": None}, {"every": "month"}, {"every": ["day"]}),
        {"every": None, "since": "2027-01-14"},
        {"every": None, "since": 5},
        {"every": None, "since": ""},
    ],
    ids=str,
)
def test_how_often_in_no_form_reads_as_not_known(given):
    world = machine()
    last_said(world, given)
    timed(world, f"{DAY}T12:00-05:00")
    assert checks(world) == {"every": "day", "since": None}


# What the status file tells of the policy, for the portal (#3214).

TONIGHT = {"opens": "2027-01-15T07:00:00Z", "closes": "2027-01-15T10:00:00Z"}
TOMORROW = {"opens": "2027-01-16T07:00:00Z", "closes": "2027-01-16T10:00:00Z"}


def used_policy(world):
    """The status file's ``policy``."""
    return status(world)["policy"]


def test_next_passes_over_the_turn_an_update_used():
    world = machine()
    timed(world, f"{DAY}T02:00-05:00")
    assert status(world)["turn_used"] == DAY
    assert used_policy(world)["next"] == TOMORROW
    # And later the same night, when this run used none itself.
    timed(world, f"{DAY}T02:15-05:00")
    assert used_policy(world)["next"] == TOMORROW


def test_next_passes_over_a_turn_only_state_json_names():
    world = machine()
    store = world.host.durable()
    state = statefiles.read_state(store, FILES)
    statefiles.write_state(store, FILES, {**state, "turn_used": DAY})
    timed(world, f"{DAY}T02:15-05:00")
    assert "turn_used" not in status(world)
    assert used_policy(world)["next"] == TOMORROW


def test_next_passes_over_a_turn_only_the_status_file_names():
    # A change left failed: ``state.json`` has no turn of it.
    world = machine()
    cut_short(world, "change", DAY, failed=True, migrations="partial")
    timed(world, f"{DAY}T02:30-05:00")
    state = statefiles.read_state(world.host.durable(), FILES)
    assert "turn_used" not in state and status(world)["turn_used"] == DAY
    assert used_policy(world)["next"] == TOMORROW


@pytest.mark.parametrize("by_hand", [False, True])
def test_next_is_left_out_by_the_run_that_finds_its_turn_used(by_hand):
    # A run killed in its change wrote no status file, so the last one still
    # names its turn: with the default, a held firing cannot reckon it anew
    # (it never asks the zone), nor can ``--record-running`` with any policy.
    world = machine(b"" if by_hand else None)
    timed(world, f"{DAY}T01:45-05:00")
    before = used_policy(world)
    assert before["next"] == TONIGHT
    cut_short(world, "change", DAY, failed=True, migrations="partial")
    when = f"{DAY}T02:30-05:00"
    if by_hand:
        assert by_name(world, when, engine.RECORD) == 0
    else:
        assert timed(world, when) == 1
    assert status(world)["turn_used"] == DAY
    left = {name: before[name] for name in before if name != "next"}
    assert used_policy(world) == left


# A policy file that makes ``zoneinfo`` raise what is no ValueError.
WEDGE = content(time_zone="a/" * 300 + "b")


@pytest.mark.parametrize("copy", [None, content(deferral_days=9)])
@pytest.mark.parametrize("how", ["--timer", "--now", "--resume"])
def test_no_content_of_the_policy_file_stops_a_run(how, copy):
    world = machine(WEDGE, copy)
    when = f"{DAY}T02:30-05:00"
    if how == "--resume":
        cut_short(world, "change", DAY, failed=True, migrations="partial")
        world.releases = FakeReleases()
        assert by_name(world, when, engine.RESUME, Timing(PLACE, False, how)) == 0
    else:
        # The timer installs by the copy; with none it only checks.
        put_off = how == "--timer" and copy is None
        assert timed(world, when, timer=how == "--timer") == (75 if put_off else 0)
    installed = how != "--timer" or copy is not None
    assert ended(world)["outcome"] == ("done" if installed else "deferred")
    found = used_policy(world)
    assert found["source"] == (policy.COPY if copy else policy.DEFAULT)
    assert f"{PLACE.path} cannot be used: " in found["said"]
    assert found["settings"]["deferral_days"] == (9 if copy else 2)


@pytest.mark.parametrize("copy", [None, content(deferral_days=9)])
def test_no_content_of_the_policy_file_keeps_a_change_cut_short(copy):
    world = machine(WEDGE, copy)
    cut_short(world, turn="2027-01-14")
    timed(world, f"{DAY}T12:00-05:00")
    assert world.host.read(FILES.changing) is None
    assert status(world)["held_for_person"] is False


def test_next_stays_the_turn_of_an_update_put_off_as_busy():
    world = machine()
    world.product.returns["busy"] = ["a send"]
    timed(world, f"{DAY}T02:15-05:00")
    assert used_policy(world)["next"] == TONIGHT


def test_a_hand_run_tells_the_policy_too_and_uses_no_turn():
    world = machine()
    timed(world, f"{DAY}T02:15-05:00", timer=False)
    assert ended(world)["outcome"] == "done"
    found = used_policy(world)
    assert (found["read_at"], found["next"]) == ("2027-01-15T07:15:00Z", TONIGHT)


@pytest.mark.parametrize(
    "changes", [{"check": False}, {"install": False}, {"campaign_hold": True}]
)
def test_next_is_null_while_updates_are_off_or_held(changes):
    world = machine(content(**changes))
    timed(world, f"{DAY}T02:15-05:00")
    found = used_policy(world)
    ((name, value),) = changes.items()
    assert (found["next"], found["settings"][name]) == (None, value)


def test_the_policy_told_is_the_copys_while_the_file_cannot_be_used():
    world = machine(b"{", content(deferral_days=9))
    timed(world, f"{DAY}T01:00-05:00")
    found = used_policy(world)
    assert (found["source"], found["settings"]["deferral_days"]) == (policy.COPY, 9)
    assert found["next"] == TONIGHT


def test_the_default_is_told_in_the_servers_own_zone():
    world = machine(None, zone="Asia/Tokyo")
    timed(world, f"{DAY}T12:00+09:00")
    found = used_policy(world)
    assert found["source"] == policy.DEFAULT
    assert found["settings"]["window"]["time_zone"] == "Asia/Tokyo"
    assert found["next"]["opens"] == "2027-01-15T17:00:00Z"


def test_a_run_refused_before_it_asked_the_zone_tells_no_wrong_window():
    # The default without its zone is by UTC: never told as the server's.
    world = machine(None, zone="Asia/Tokyo")
    good = world.host.read(FILES.state)
    world.host.plant(FILES.state, b"{")
    timed(world, f"{DAY}T11:00+09:00")
    assert set(used_policy(world)) == {"source", "said"}
    # Told once the zone was asked, and kept by a later run refused so.
    world.host.plant(FILES.state, good)
    timed(world, f"{DAY}T12:00+09:00")
    before = used_policy(world)
    assert set(before) == set(statefiles.POLICY)
    world.host.plant(FILES.state, b"{")
    timed(world, f"{DAY}T13:00+09:00")
    assert used_policy(world) == before


def test_another_policys_settings_are_not_kept_for_a_default_with_no_zone():
    world = machine()
    timed(world, f"{DAY}T12:00-05:00")
    for path in (PLACE.path, FILES.policy):
        world.host.durable().remove(path)
    world.host.plant(FILES.state, b"{")
    timed(world, f"{DAY}T13:00-05:00")
    found = used_policy(world)
    assert set(found) == {"source", "said"} and found["source"] == policy.DEFAULT


def test_a_run_refused_by_the_records_tells_the_files_settings():
    world = machine(content(deferral_days=9))
    world.host.plant(FILES.state, b"{")
    assert timed(world, f"{DAY}T01:00-05:00") == 1
    found = used_policy(world)
    assert (found["settings"]["deferral_days"], found["next"]) == (9, TONIGHT)


def test_what_the_last_look_read_is_what_is_told():
    # A hold saved while the run prepared: in use at once, not a quarter
    # hour later.
    world = machine()

    def hold(context):
        world.host.wall.now += 600
        world.host.plant(PLACE.path, content(campaign_hold=True), mode=0o644)

    world.product.during["schema_read"] = hold
    assert timed(world, f"{DAY}T02:30-05:00") == 75
    found = used_policy(world)
    assert found["settings"]["campaign_hold"] is True
    assert (found["read_at"], found["next"]) == ("2027-01-15T07:40:00Z", None)


def test_with_no_time_zone_database_no_settings_are_told(monkeypatch):
    world = machine()
    timed(world, f"{DAY}T12:00-05:00")
    monkeypatch.setattr(policy, "_zone", lambda name: None)
    timed(world, f"{DAY}T13:00-05:00")
    assert used_policy(world) == {
        "source": None,
        "said": policy.NO_ZONES,
        "settings": None,
        "read_at": f"{DAY}T18:00:00Z",
        "next": None,
    }


@pytest.mark.parametrize("broken", ["opening", "settings"])
def test_settings_that_cannot_be_reckoned_stop_nothing(monkeypatch, broken):
    def fail(*given):
        raise RuntimeError("not reckoned")

    monkeypatch.setattr(policy, broken, fail)
    world = machine()
    assert timed(world, f"{DAY}T02:30-05:00") == 0
    assert ended(world)["outcome"] == "done"
    # The rest of the file is written, the turn used among it.
    found = status(world)
    assert found["policy"] == {"source": "file", "said": None}
    assert found["turn_used"] == DAY and found["running"] == TARGET.tag
    (logged,) = said(world, "status")
    assert logged.startswith("The status file does not tell the update settings: ")


@pytest.mark.parametrize(
    ("last", "kept"),
    [
        # An older updater's, and one that wrote none.
        ({"source": "file", "said": None}, {"source": "file", "said": None}),
        (None, None),
        ("file", None),
        # A field a newer updater of the same format added is not kept.
        (
            {"source": "file", "next": None, "later": 1},
            {"source": "file", "next": None},
        ),
    ],
)
def test_a_run_that_reads_no_policy_keeps_only_the_fields_it_knows(last, kept):
    world = machine()
    fields = {} if last is None else {"policy": last}
    statefiles.write_status(world.host.durable(), FILES, fields, None)
    by_name(world, f"{DAY}T13:00-05:00", engine.RECORD)
    assert status(world).get("policy") == kept


# The release found that nothing installed, for the portal (#3214, P-21).


class Published(Aged):
    """The fake releases with several published, ``there`` ({release: when}):
    a run takes the newest old enough, or the one a person names, and none that
    is marked on this server or older than it, as a product's does."""

    def __init__(self, **there):
        super().__init__()
        self.there = there

    def resolve(self, tag, running):
        """``Aged.resolve`` over ``there``."""
        self._act("resolve", tag, running.tag)
        known = {"target": TARGET, "newer": NEWER}
        here = {known[name].tag: known[name] for name in sorted(self.there)}
        listed = [
            Listed(known[name].tag, False, False, when)
            for name, when in self.there.items()
        ]
        if tag is not None:
            if tag not in here:
                raise ValueError("it is not published")
            return here[tag]
        mark = self.run.state.get("failed", {}).get("release", "")
        newer = [(each, here[each].version) for each in here if each > mark]
        newer = [each for each in newer if each[0] > running.tag]
        newer = self.run.timing.aged(self.run, listed, newer, running.tag)
        return here[newer[0][0]] if newer else running


def publish(world, **there):
    """Publish ``target`` or ``newer``, or both, at these times, and none else."""
    world.releases = Published(**there)


def available(world):
    """What the status file tells of a release not installed."""
    return status(world)["available"]


def is_found(release, when, not_before=None):
    """``available``'s form."""
    return {"release": release.tag, "found": when, "not_before": not_before}


BARS = [{"install": False}, {"campaign_hold": True}]
FOUND = f"{DAY}T07:30:00Z"


@pytest.mark.parametrize("changes", BARS)
def test_a_release_found_and_not_installed_is_told_by_every_later_run(changes):
    # ``waiting`` is null again a quarter of an hour later; this is not.
    world = machine(content(**changes))
    assert timed(world, f"{DAY}T01:45-05:00") == 0
    assert available(world) is None
    timed(world, f"{DAY}T02:30-05:00")
    assert available(world) == is_found(TARGET, FOUND)
    for when in (f"{DAY}T02:45", f"{DAY}T12:00", "2027-01-16T01:45"):
        assert timed(world, f"{when}-05:00") == 0
        assert status(world)["waiting"] is None
        assert available(world) == is_found(TARGET, FOUND)
    # The next night's look finds the same one, first found the night before.
    timed(world, "2027-01-16T02:30-05:00")
    assert available(world) == is_found(TARGET, FOUND)


def test_a_newer_release_takes_its_place_and_a_withdrawn_one_goes():
    world = machine(content(install=False))
    timed(world, f"{DAY}T02:30-05:00")
    publish(world, target=LONG_AGO, newer=LONG_AGO)
    timed(world, "2027-01-16T02:30-05:00")
    assert available(world) == is_found(NEWER, "2027-01-16T07:30:00Z")
    publish(world, target=LONG_AGO)
    timed(world, "2027-01-17T02:30-05:00")
    assert available(world) == is_found(TARGET, "2027-01-17T07:30:00Z")
    publish(world)
    timed(world, "2027-01-18T02:30-05:00")
    assert available(world) is None


def test_a_look_that_finds_none_that_may_be_installed_ends_it():
    # Each one published waits for a person, say (P-16): a complete answer.
    world = machine(content(install=False))
    timed(world, f"{DAY}T02:30-05:00")

    def none(tag, running):
        raise hooks.NoneEligible("nothing newer may be installed")

    world.releases.resolve = none
    timed(world, "2027-01-16T02:30-05:00")
    assert available(world) is None


@pytest.mark.parametrize("failing", ["fetch", "late", "signal"])
def test_a_look_with_no_answer_keeps_it(failing):
    world = machine(content(install=False))
    timed(world, f"{DAY}T02:30-05:00")
    publish(world, newer=LONG_AGO)
    resolve = world.releases.resolve

    def late(tag, running):
        world.fake.clock += hooks.SHORT + 1
        return resolve(tag, running)

    def signalled(tag, running):
        raise Interrupted(signal.SIGTERM)

    if failing == "fetch":
        world.releases.refuse["resolve"] = "GitHub did not answer"
    else:
        world.releases.resolve = late if failing == "late" else signalled
    timed(world, "2027-01-16T02:30-05:00")
    assert ended(world)["outcome"] != "deferred"
    assert available(world) == is_found(TARGET, FOUND)


def test_a_release_not_old_enough_says_from_when_it_is():
    published = datetime.datetime(2027, 1, 14, 12, tzinfo=datetime.UTC)
    world = machine(published=published)
    timed(world, f"{DAY}T02:30-05:00")
    young = is_found(TARGET, FOUND, "2027-01-16T12:00:00Z")
    assert available(world) == young
    timed(world, f"{DAY}T12:00-05:00")
    assert available(world) == young
    # Installing turned off meanwhile: once old enough it may be installed,
    # and was found when it was.
    world.host.plant(PLACE.path, content(install=False))
    timed(world, "2027-01-17T02:30-05:00")
    assert available(world) == is_found(TARGET, FOUND)


def test_a_release_with_no_publication_time_is_not_told():
    # Nothing could say when it may be installed, and it is not verified.
    world = machine(published=None)
    timed(world, f"{DAY}T02:30-05:00")
    assert ended(world)["outcome"] == "deferred"
    assert available(world) is None


def test_an_installed_release_is_not_available():
    world = machine(content(install=False))
    timed(world, f"{DAY}T02:30-05:00")
    assert timed(world, f"{DAY}T12:00-05:00", timer=False) == 0
    assert ended(world)["outcome"] == "done"
    assert available(world) is None
    # A person installs the older of two by name: the newer one still waits.
    world = machine(content(install=False))
    publish(world, target=LONG_AGO, newer=LONG_AGO)
    timed(world, f"{DAY}T02:30-05:00")
    timing = Timing(PLACE, False)
    assert by_name(world, f"{DAY}T12:00-05:00", None, timing, TARGET.tag) == 0
    assert available(world) == is_found(NEWER, FOUND)


@pytest.mark.parametrize("tag", [TARGET.tag, NEWER.tag])
def test_a_hand_run_put_off_tells_the_release_it_was_to(tag):
    # Newer than the one found by the timer, or that one.
    world = machine(content(install=False))
    timed(world, f"{DAY}T02:30-05:00")
    publish(world, target=LONG_AGO, newer=LONG_AGO)
    world.product.returns["busy"] = ["a send"]
    timing = Timing(PLACE, False)
    assert by_name(world, f"{DAY}T12:00-05:00", None, timing, tag) == 75
    same = tag == TARGET.tag
    found = (TARGET, FOUND) if same else (NEWER, f"{DAY}T17:00:00Z")
    assert available(world) == is_found(*found)


@pytest.mark.parametrize("ready", [None, "2027-01-20T12:00:00Z"])
def test_a_named_release_that_may_not_be_installed_ends_nothing(ready):
    # It verified no other; the next look tells.
    world = machine(content(install=False))
    kept = is_found(TARGET, FOUND, ready)
    statefiles.write_status(world.host.durable(), FILES, {"available": kept})

    def none(tag, running):
        raise hooks.NoneEligible("it waits for a person")

    world.releases.resolve = none
    timing = Timing(PLACE, False)
    assert by_name(world, f"{DAY}T12:00-05:00", None, timing, TARGET.tag) == 1
    assert available(world) == kept


def test_a_named_release_with_no_publication_time_loses_no_status():
    # A timer's run handed over names its target.
    world = machine(content(install=False))
    kept = is_found(TARGET, FOUND)
    statefiles.write_status(world.host.durable(), FILES, {"available": kept})

    def unknown(tag, running):
        raise NotYet(tag, "GitHub's list gives no time it was published")

    world.releases.resolve = unknown
    world.host.wall = Clock(moment(f"{DAY}T02:30-05:00"))
    world.update(engine.Wanted(TARGET.tag), timing=Timing(PLACE, True))
    assert available(world) is None
    assert status(world)["last_check"]["time"] == FOUND


@pytest.mark.parametrize("name", ["release", "failed"])
@pytest.mark.parametrize(
    ("than", "stays"), [(RUNNING, True), (TARGET, False), (NEWER, False)]
)
def test_one_no_newer_than_what_runs_or_failed_goes_at_the_next_firing(
    name, than, stays
):
    # ``state.json`` was written and the run killed before the status file.
    world = machine(content(install=False))
    kept = is_found(TARGET, FOUND)
    store = world.host.durable()
    statefiles.write_status(store, FILES, {"available": kept})
    mark = {"release": than.tag, "time": "t", "step": "s", "outcome": "o"}
    state = statefiles.read_state(store, FILES)
    statefiles.write_state(
        store, FILES, state | {name: than.tag if name == "release" else mark}
    )
    assert timed(world, f"{DAY}T12:00-05:00") == 0
    assert available(world) == (kept if stays else None)


def test_one_that_runs_is_not_available_though_no_state_says_so(monkeypatch):
    # The change went well, but ``state.json`` could not be written.
    world = machine()

    def full(*given):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(statefiles, "write_state", full)
    assert timed(world, f"{DAY}T02:30-05:00") == 2
    assert "could not be written" in ended(world)["message"]
    assert available(world) is None


def test_a_release_that_failed_or_was_gone_back_from_is_not_available():
    # HT-R-032: nothing installs it by itself; the mark tells of it.
    world = machine()
    world.product.raises["health"] = engine.HookFailed("not healthy")
    assert timed(world, f"{DAY}T02:30-05:00") == 2
    assert status(world)["failed"]["release"] == TARGET.tag
    assert available(world) is None
    world.product.raises.clear()
    # A newer one is, and no longer once it went in and was gone back from.
    world.host.plant(PLACE.path, content(install=False))
    publish(world, target=LONG_AGO, newer=LONG_AGO)
    timed(world, "2027-01-16T02:30-05:00")
    assert available(world) == is_found(NEWER, "2027-01-16T07:30:00Z")
    timed(world, "2027-01-16T12:00-05:00", timer=False)
    assert available(world) is None
    world.host.plant(RUNS, RUNNING.image.encode())
    assert by_name(world, "2027-01-16T13:00-05:00", engine.RECORD) == 0
    assert status(world)["failed"]["release"] == NEWER.tag
    assert available(world) is None


@pytest.mark.parametrize("kind", [engine.RECORD, engine.INSTALL])
def test_a_run_that_looks_for_no_release_keeps_it(kind):
    world = machine(content(install=False))
    timed(world, f"{DAY}T02:30-05:00")
    by_name(world, f"{DAY}T12:00-05:00", kind)
    assert available(world) == is_found(TARGET, FOUND)


def test_a_change_cut_short_keeps_it_until_that_release_is_recorded():
    # The portal says that the site is held, and nothing of the release.
    world = machine(content(install=False))
    timed(world, f"{DAY}T02:30-05:00")
    cut_short(world, "change", failed=True, migrations="partial")
    assert timed(world, "2027-01-16T02:30-05:00") == 1
    assert status(world)["held_for_person"] is True
    assert available(world) == is_found(TARGET, FOUND)
    world.host.plant(RUNS, TARGET.image.encode())
    assert by_name(world, "2027-01-16T12:00-05:00", engine.RECORD) == 0
    assert available(world) is None


def test_a_site_whose_state_cannot_be_read_keeps_it():
    world = machine(content(install=False))
    timed(world, f"{DAY}T02:30-05:00")
    world.host.plant(FILES.state, b"{")
    assert timed(world, f"{DAY}T12:00-05:00") == 1
    assert available(world) == is_found(TARGET, FOUND)


def test_an_older_updaters_file_in_between_has_none_until_the_next_look():
    # A rollback's updater, say, writes the file whole without the field.
    world = machine(content(install=False))
    timed(world, f"{DAY}T02:30-05:00")
    fields = {k: v for k, v in status(world).items() if k != "available"}
    world.host.plant(FILES.status, json.dumps(fields).encode())
    timed(world, f"{DAY}T12:00-05:00")
    assert available(world) is None
    timed(world, "2027-01-16T02:30-05:00")
    assert available(world) == is_found(TARGET, "2027-01-16T07:30:00Z")


def test_one_found_by_a_clock_since_put_back_was_found_now():
    world = machine(content(install=False))
    ahead = is_found(TARGET, "2028-01-15T07:30:00Z")
    statefiles.write_status(world.host.durable(), FILES, {"available": ahead})
    timed(world, f"{DAY}T12:00-05:00")
    assert available(world) == is_found(TARGET, f"{DAY}T17:00:00Z")


GOOD = is_found(TARGET, FOUND)


@pytest.mark.parametrize(
    "given",
    [
        *(None, TARGET.tag, [], {}),
        *(GOOD | {"release": each} for each in (None, 5, "", "latest")),
        *(GOOD | {"found": each} for each in (None, 5, "2027-01-15")),
        *(GOOD | {"not_before": each} for each in (5, "", "2027-01-15")),
        {"release": TARGET.tag, "found": FOUND},
    ],
    ids=str,
)
def test_one_in_no_form_is_not_kept(given):
    world = machine(content(install=False))
    statefiles.write_status(world.host.durable(), FILES, {"available": given})
    timed(world, f"{DAY}T12:00-05:00")
    assert available(world) is None


def test_only_its_known_fields_are_kept():
    world = machine(content(install=False))
    given = {"available": GOOD | {"later": True}}
    statefiles.write_status(world.host.durable(), FILES, given)
    timed(world, f"{DAY}T12:00-05:00")
    assert available(world) == GOOD
