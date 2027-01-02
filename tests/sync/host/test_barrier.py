"""An update's wait for the running job, its barrier and Sync's stop (tier L).

First each hook, then whole runs of the shared engine over the fake host, where ``Jobs``
is Sync's job runner (``test_drain.py``, which also has each row of the spec's tables).
No released updater gets that far before task 15.7, so these tests lift the one refusal
for themselves. The database's tables are not compared here, and each run is given up
right after the snapshot (``snapshot``) or, in a resume, at the change
(``test_change.py`` has whole updates). No test reaches a real Sync, Podman or service.
"""

import errno
import hashlib
import json
import re
from pathlib import Path

import pytest
from hosttools.fakeprogram import ended

from parishkit.hosttools import engine, hooks, statefiles
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import SHOWN_LIMIT
from parishkit.hosttools.supervise import Interrupted
from parishkit.sync.host import (
    barrier,
    before,
    calls,
    drain,
    oneoff,
    paths,
    published,
    snapshot,
    state,
    units,
)

from . import test_backup, test_update_before
from .fakepodman import Container, Outcome
from .test_drain import Jobs
from .test_hostfiles import ONE, TWO
from .test_install_config import RUN_ID, bootstrap
from .test_install_setup import BOTH, Killed, Steps, mine, running
from .test_update_published import THREE, engines, listed, server

PLAN = Path(__file__).resolve().parents[3] / "docs/specs/sync/deployment/tasks.md"
SERVICE = "parishkit-sync.service"
CADDY_NAME = "parishkit-sync-caddy"
OURS = barrier.REASON.format(TWO.version, 60)
REPAIRS = drain.REASON.format(60)
TOLD = "turned on by hand"
SHORT = oneoff.CALL_LIMIT + oneoff.GRACE
# The end of the one call that asks ``/health`` once.
ASKED = calls.argv("health")[-3:]


class Hook(test_update_before.Hook):
    """What a hook of an update from ONE to TWO is given."""

    def __init__(self, host, record=None):
        super().__init__(host, record)
        self.run_id, self.running, self.target = RUN_ID, ONE, TWO

    def run(self, call):
        assert len(self.host.calls) < 1000, "a wait that never ends"
        return super().run(call)


@pytest.fixture
def host(tmp_path, monkeypatch):
    """ONE installed and running, TWO published and its image here, and an updater that
    may install."""
    made = server(tmp_path, monkeypatch, Steps)
    monkeypatch.setattr(before, "INSTALLS", True)
    made.podman.answers["schema-fingerprint"] = no_such_command
    monkeypatch.setitem(before.HOOKS, "backup", given_up)
    monkeypatch.setitem(before.HOOKS, "change", refuses)
    made.podman.images.add(TWO.image)
    made.podman.answers["bootstrap"] = bootstrap(made, tmp_path)
    copies(made)
    made.calls.clear()
    return made


def no_such_command(*_):
    """What a release answers to a command that only a later one has."""
    return Outcome(calls.UNKNOWN, b"Unknown command\n")


def refuses(*_):
    """A hook that fails."""
    raise HookFailed("This updater cannot do that")


def given_up(context):
    """The snapshot, and then the end of the run."""
    snapshot.backup(context)
    refuses()


def copies(host):
    """Have Sync's ``backup`` write its copy of the database on this ``host``."""
    copied = test_backup.writes(host)
    host.podman.answers["backup"] = lambda *_: Outcome(acts=copied)


def stops(host):
    """The calls that stop something, and the hold."""
    asked = [each for each in host.calls if each.argv[-2:-1] == ("stop",)]
    return asked or state.held(host.durable())


def silent(host, *statuses):
    """Have Sync give no answer: always, or as often as there are ``statuses``."""
    real, left = host.podman._exec, list(statuses)

    def answer(name, words):
        if words[-1] == "--json" and (not statuses or left):
            return Outcome(left.pop(0) if left else 1, b"healthcheck: no HTTP\n")
        return real(name, words)

    host.podman._exec = answer


def down(host):
    """Somebody stopped Sync."""
    host.systemctl.active.discard(SERVICE)
    host.podman.containers.pop("parishkit-sync")


# The one refusal.


def test_no_updater_installs_anything_by_itself(host, monkeypatch):
    """Only task 15.7 turns this round."""
    monkeypatch.undo()
    assert before.INSTALLS is False
    (why, _) = before.HOOKS["preflight"](Hook(host), TWO)
    assert "only hands a run over" in why
    assert before.HOOKS["busy"](Hook(host)) == [] and host.calls == []


# ``preflight``.


def test_an_update_that_can_be_made_has_no_reason_against_it(host):
    files = mine(host)
    assert before.HOOKS["preflight"](Hook(host), TWO) == []
    asked = [each.argv for each in host.calls if "bootstrap" in each.argv]
    assert [argv[-2] for argv in asked] == [ONE.image, TWO.image]
    assert mine(host) == files and running(host) == BOTH and not stops(host)


def test_a_one_off_that_is_there_refuses_and_the_log_says_what_to_do(host):
    host.podman.containers[oneoff.name(1, RUN_ID)] = Container(ONE.image)
    hook = Hook(host)
    (why,) = barrier.preflight(hook, TWO)
    assert "is still there" in why and len(why) <= SHOWN_LIMIT
    assert "Wait some minutes" in hook.notes[0]


def test_a_sync_that_is_held_refuses(host):
    state.place_hold(host.durable())
    (why,) = barrier.preflight(Hook(host), TWO)
    assert "held" in why and host.calls == []


def refused(hook, words, name="preflight"):
    """That the hook ``name`` fails in short words; whatever the log has too."""
    with pytest.raises(HookFailed, match=words) as no:
        before.HOOKS[name](hook, *([TWO] if name == "preflight" else []))
    assert len(str(no.value)) <= SHOWN_LIMIT
    return " ".join(hook.notes)


@pytest.mark.parametrize(
    ("line", "words"),
    [
        (b"trusted_proxies: [192.0.2.0/24]", "trusted_proxies"),
        (b"trusted_proxies:", "trusted_proxies"),
        (b"nonsense_of_mine: 1", "cannot read"),
    ],
)
def test_a_sync_yaml_that_would_fail_the_update_refuses_it(host, line, words):
    text = host.read(paths.SYNC_YAML)
    kept = [each for each in text.split(b"\n") if b"trusted_proxies" not in each]
    lines = text.split(b"\n") if b"mine" in line else kept
    host.plant(paths.SYNC_YAML, b"\n".join([line, *lines]))
    hook = Hook(host)
    said = refused(hook, words)
    assert not said or "sync.yaml" in said
    assert running(host) == BOTH and not stops(host)


def only_for(host, image):
    """Have ``image`` alone read ``sync.yaml``."""
    real = host.podman.answers["bootstrap"]
    asked = []

    def answer(options, words):
        argv = host.calls[-1].argv
        asked.append(next(each for each in (ONE.image, TWO.image) if each in argv))
        if asked[-1] == image:
            return real(options, words)
        return Outcome(1, b"sync.yaml: an unknown key\n")

    host.podman.answers["bootstrap"] = answer
    return asked


@pytest.mark.parametrize("reads", [ONE, TWO])
def test_both_releases_must_read_sync_yaml(host, reads):
    only_for(host, reads.image)
    refused(Hook(host), "cannot read")


def test_a_resume_asks_the_new_release_alone_and_no_network(host):
    asked = only_for(host, TWO.image)
    state.place_hold(host.durable())
    host.podman.networks.clear()
    assert barrier.preflight(Hook(host, {"failed": True}), TWO) == []
    assert asked == [TWO.image]


def test_an_image_that_is_not_here_is_not_asked_and_that_is_said(host):
    host.podman.images.discard(TWO.image)
    hook = Hook(host)
    assert barrier.preflight(hook, TWO) == []
    assert TWO.tag in hook.notes[0] and "was not asked" in hook.notes[0]


# ``quiesce`` in a run that goes on with a failed change.


OLDER = b"an older copy"


def failed_change(host, migrations, kept=True):
    """A change from ONE to TWO that failed, and its snapshot if it has one."""
    store = host.durable()
    record = statefiles.changing_record("run-0", ONE, TWO, "2026-12-30T09:00:00Z")
    record |= {"failed": True, "migrations": migrations, "stage": "change"}
    host.podman.flag = OURS  # As a change that fails leaves it.
    statefiles.write_changing(store, paths.FILES, record)
    if kept:
        host.plant(paths.SNAPSHOT, OLDER)
        snapshot._named(store, ONE, len(OLDER), hashlib.sha256(OLDER).hexdigest())
    return record


def copy_of(host):
    """The snapshot that counts, held to its name and to ONE, or None."""
    if host.stat(paths.SNAPSHOT_FOR) is None:
        return None
    named, data = json.loads(host.read(paths.SNAPSHOT_FOR)), host.read(paths.SNAPSHOT)
    assert (named["release"], named["sync_image"]) == (ONE.tag, ONE.image)
    assert (named["size"], named["sha256"]) == (
        len(data),
        hashlib.sha256(data).hexdigest(),
    )
    return data


@pytest.mark.parametrize("up", [True, False])
@pytest.mark.parametrize("kept", [True, False])
def test_a_change_that_failed_before_any_migration_gets_a_new_snapshot(host, kept, up):
    """Also over a whole one: the old Sync may have run for days since."""
    if not up:
        state.place_hold(host.durable())
        down(host)
    barrier.quiesce(Hook(host, failed_change(host, "none", kept)))
    assert copy_of(host) == test_backup.DB
    (made,) = [each for each in host.podman.started if each[3][0] == "backup"]
    assert made[1] == ONE.image  # Not the new release's, which may change it.
    assert state.held(host.durable()) and running(host) == set()


@pytest.mark.parametrize("migrations", ["partial", "finished"])
@pytest.mark.parametrize("kept", [True, False])
def test_one_that_may_have_migrated_keeps_what_it_has(host, migrations, kept):
    """Its database may be half migrated, and a copy of that is no way back."""
    barrier.quiesce(Hook(host, failed_change(host, migrations, kept)))
    assert copy_of(host) == (OLDER if kept else None)
    assert not [each for each in host.podman.started if each[3][0] == "backup"]


def test_an_updates_own_quiesce_leaves_the_snapshot_to_the_engine(host):
    record = failed_change(host, "none", False) | {"failed": False}
    barrier.quiesce(Hook(host, record))
    assert copy_of(host) is None


# The flag of a Sync that is down.


def held(host):
    state.place_hold(host.durable())
    down(host)
    return Hook(host)


def flag_up(hook):
    barrier.flag_up(hook, calls.OneOffs(hook.run_id))


def starts(host):
    """The calls that start a service."""
    return [each for each in host.calls if "start" in each.argv]


def test_a_sync_that_was_down_starts_in_maintenance_mode(host):
    hook, seen = held(host), []
    flag_up(hook)
    made = host.podman.started[-1]
    assert made[1] == TWO.image and host.podman.flag == "Updating to 2.0.0."
    assert barrier.ours(host.podman.flag)  # So it is lowered at the end.
    assert not starts(host) and host.podman.containers.keys() <= {CADDY_NAME}
    real = host.podman.run_unit

    def noted(name, lines):
        seen.append(host.podman.flag)
        return real(name, lines)

    host.podman.run_unit = noted
    units.start(hook)
    assert seen and set(seen) == {"Updating to 2.0.0."}


@pytest.mark.parametrize("reason", [TOLD, OURS, ""])
def test_a_flag_that_is_up_keeps_its_reason(host, reason):
    hook = held(host)
    host.podman.flag = reason
    flag_up(hook)
    assert host.podman.flag == reason


def test_a_sync_that_is_not_held_could_start_first_so_it_is_refused(host):
    down(host)
    with pytest.raises(HookFailed, match="is not held"):
        flag_up(Hook(host))
    assert host.calls == [] and host.podman.flag is None


@pytest.mark.parametrize(
    "ends",
    [
        {"status": 1, "output": b"maintenance on failed: No space left\n"},
        {"status": 2, "output": b"usage\n"},
        {"status": 137, "leaves": True},
        {"raises": Interrupted(15), "leaves": True},
    ],
)
def test_sync_does_not_start_unless_the_flag_is_up(host, ends):
    """However the one-off ends. If it may still run, as after a signal, the next run
    finds it and refuses before it starts anything."""
    hook = held(host)
    host.podman.answers["maintenance"] = lambda *_: Outcome(**ends)
    with pytest.raises((HookFailed, Interrupted)):
        flag_up(hook)
    assert state.held(host.durable()) and not starts(host)
    left = oneoff.name(1, RUN_ID) in host.podman.containers
    assert left is ("raises" in ends)
    failed = Hook(host, {"failed": True, "migrations": "none"})
    assert bool(barrier.preflight(failed, TWO)) is left


# ``busy`` and ``barrier_on``.


@pytest.mark.parametrize("behind", [True, False])
def test_a_job_that_runs_puts_no_update_off(host, behind):
    host.podman.healthy |= {"steps_running": 2}
    host.podman.flag = OURS if behind else None
    assert before.HOOKS["busy"](Hook(host)) == []
    assert len(host.calls) == 1 + behind  # Whose a flag is that is up, is asked too.


def test_a_job_that_cannot_be_stopped_is_busy(host):
    host.podman.healthy |= {"steps_running": 1, "steps_stuck": 1}
    (why,) = barrier.busy(Hook(host))
    assert "could not be stopped" in why and drain.RESTART in why
    assert len(why) <= SHOWN_LIMIT


def test_a_sync_that_cannot_say_what_runs_gives_no_answer(host):
    host.podman.healthy |= {"steps_unsure": 600}
    assert "df -h" in refused(Hook(host), "cannot say whether a job runs", "busy")


@pytest.mark.parametrize("name", ["busy", "barrier_on"])
def test_a_silent_sync_is_asked_again_for_a_minute_and_then_gives_no_answer(host, name):
    silent(host)
    refused(Hook(host), "no answer that can be used .*no HTTP", name)
    asked = [each.argv[-2:] for each in host.calls]
    assert asked[2 + (name == "barrier_on")] == (oneoff.ASK_ONLY, "60")
    host.podman._exec = type(host.podman)._exec.__get__(host.podman)
    silent(host, 1, 1)
    assert not before.HOOKS[name](Hook(host))


@pytest.mark.parametrize("name", ["busy", "barrier_on", "quiesce"])
def test_a_sync_that_is_stopped_is_not_waited_for(host, name):
    down(host)
    assert not before.HOOKS[name](Hook(host))
    assert not [each for each in host.calls if oneoff.DRAIN in each.argv]


@pytest.mark.parametrize("limit", [600, 3600, 7200])
def test_the_barriers_reason_says_to_what_and_how_long(host, limit):
    host.podman.healthy |= {"drain_limit": limit}
    barrier.barrier_on(Hook(host))
    assert host.podman.flag == barrier.REASON.format(TWO.version, limit // 60)
    assert barrier.MINE.fullmatch(host.podman.flag)
    assert re.fullmatch(calls.FIELDS["reason"], host.podman.flag)
    assert not drain.MINE.fullmatch(host.podman.flag)


@pytest.mark.parametrize("stopped", [True, False])
def test_the_barrier_removes_this_runs_reading_and_no_others(host, stopped):
    own, others = oneoff.name(1, RUN_ID), oneoff.name(1, "0" * 16)
    for name in (own, others):
        host.podman.containers[name] = Container(ONE.image)
    if stopped:
        down(host)
    barrier.barrier_on(Hook(host))
    assert own not in host.podman.containers and others in host.podman.containers


def test_each_tool_knows_its_own_reason_alone():
    assert barrier.ours(OURS) and barrier.ours(REPAIRS)
    for other in (TOLD, "", f"{OURS} ", "Updating to 1.0.0", OURS.replace("0", "x")):
        assert not barrier.ours(other)
    # One that could not be read is nobody's for sure, so nobody lowers it.
    assert barrier.ours(None) is False and drain.repairs(None) is False


def unread(host, output=b"parishkit-sync: maintenance reason failed: no right\n"):
    """Have a flag up whose reason Sync cannot read."""
    host.podman.flag, real = TOLD, host.podman._exec

    def answer(name, words):
        return Outcome(1, output) if words[-1] == "reason" else real(name, words)

    host.podman._exec = answer
    return host


@pytest.mark.parametrize("name", ["busy", "barrier_on"])
def test_a_flag_that_cannot_be_read_puts_the_update_off_with_sync_running(host, name):
    """Nobody could tell at the end whose it is, and the update would fail then."""
    said = refused(Hook(unread(host)), "cannot be read, so nothing of Sync's", name)
    assert "no right" in said and "maintenance_file in /etc/parishkit" in said
    assert said.endswith(barrier.OFF) and not stops(host)
    assert host.podman.flag == TOLD
    assert all(oneoff.LOWER not in each.argv for each in host.calls)


WARNING = 'time="2027-01-02T09:10:00Z" level=warning msg="a thing of Podman\'s"\n'


@pytest.mark.parametrize("before_it", ["", WARNING, WARNING * 2])
@pytest.mark.parametrize("reason", [OURS, REPAIRS, TOLD, ""])
def test_the_reason_is_the_last_line_after_what_podman_warns_of(
    host, before_it, reason
):
    host.podman.flag, real = reason, host.podman._exec

    def answer(name, words):
        if words[-1] == "reason":
            return Outcome(0, f"{before_it}{host.podman.flag}\n".encode())
        return real(name, words)

    host.podman._exec = answer
    assert drain.flag(Hook(host)) == reason
    barrier.barrier_off(Hook(host))  # Its own goes, and anybody else's stays.
    assert host.podman.flag == (None if reason in (OURS, REPAIRS) else reason)


@pytest.mark.parametrize("left", [OURS, REPAIRS])
def test_a_flag_that_a_killed_run_left_is_taken_over(host, left):
    host.podman.flag, host.podman.healthy["drain_limit"] = left, 600
    hook = Hook(host)
    barrier.barrier_on(hook)
    assert host.podman.flag == barrier.REASON.format(TWO.version, 10)
    barrier.barrier_off(hook)
    assert host.podman.flag is None


@pytest.mark.parametrize("reason", [TOLD, ""])
def test_anybody_elses_flag_stays_and_the_update_goes_on_behind_it(host, reason):
    host.podman.flag, hook = reason, Hook(host)
    barrier.barrier_on(hook)
    assert (reason or "with no reason") in hook.notes[0]
    assert "goes on behind it" in hook.notes[0]
    barrier.quiesce(hook)
    assert state.held(hook.store) and running(host) == set()
    barrier.barrier_off(hook)
    assert host.podman.flag == reason and running(host) == BOTH
    assert all(oneoff.LOWER not in each.argv for each in host.calls)


def test_a_flag_that_is_not_up_after_all_puts_the_update_off(host):
    """Sync answers, but says that its maintenance mode is off."""
    real = host.podman._exec

    def answer(name, words):
        if words[:3] == ("parishkit-sync", "maintenance", "on"):
            return Outcome(0, b"")
        return real(name, words)

    host.podman._exec = answer
    refused(Hook(host), "did not say that its maintenance mode is on", "barrier_on")
    assert not stops(host)


def test_a_flag_that_cannot_be_raised_puts_the_update_off(host):
    host.podman.answers[OURS] = lambda *_: Outcome(1, b"No space left\n")
    refused(Hook(host), "did not say .* on: .*No space left", "barrier_on")
    assert not stops(host)


# ``quiesce``.


def raised(host, *line, **more):
    """Sync's jobs, with the barrier up; and the hook."""
    jobs = Jobs(host, *line, **more)
    hook = Hook(host)
    barrier.barrier_on(hook)
    return jobs, hook


@pytest.mark.parametrize("limit", [600, 7200])
def test_a_job_that_overruns_is_stopped_by_sync_and_the_update_goes_on(host, limit):
    jobs, hook = raised(host, 100_000, 600, limit=limit)
    barrier.quiesce(hook)
    assert jobs.events[1][0] == "interrupted" and jobs.now <= limit + 10
    assert state.held(hook.store) and running(host) == set() and len(jobs.line) == 1
    assert f"for at most {limit // 60} minutes" in hook.notes[0]
    assert "Ctrl-C" not in " ".join(hook.notes)
    # Each call lowers the flag if it is told to end (``process/test_drain.py``).
    told = [each.argv[-2] for each in host.calls if each.argv[-1] == str(oneoff.TURN)]
    assert told and {*told} == {oneoff.LOWER}


@pytest.mark.parametrize("when", [0, 100])
def test_a_job_that_gets_stuck_gives_the_update_up(host, when):
    jobs, hook = raised(host, 9000, stuck=when)
    jobs.tick(1)
    assert drain.RESTART in refused(hook, "could not be stopped", "quiesce")
    assert not stops(host) and running(host) == BOTH


def test_somebody_who_lowers_the_barrier_ends_the_wait(host):
    _, hook = raised(host, 9000)
    host.podman.flag = None
    refused(hook, "somebody turned Sync's maintenance mode off", "quiesce")
    assert not stops(host)


@pytest.mark.parametrize("limit", [600, 7200])
def test_a_sync_that_falls_silent_is_waited_for_to_the_end_and_not_stopped(host, limit):
    jobs, hook = raised(host, 100_000, limit=limit)
    jobs.mute = 60
    refused(hook, "no answer that can be used", "quiesce")
    assert limit + drain.SLACK < jobs.now <= limit + drain.SLACK + oneoff.TURN + 5
    assert not stops(host) and running(host) == BOTH


def test_a_sync_that_answers_again_is_waited_for(host):
    jobs, hook = raised(host, 200, 600)
    real = host.podman._exec

    def answer(name, words):
        if words[-1] == "--json" and 50 <= jobs.now < 170:
            return Outcome(1, b"healthcheck: no HTTP\n")
        return real(name, words)

    host.podman._exec = answer
    barrier.quiesce(hook)
    assert jobs.events[1][0] == "ended" and state.held(hook.store)
    assert len(jobs.line) == 1


def held_to_its_limit(host, jobs, *turns):
    """Have Podman hold the calls of these numbers to their limit: as each is ended, it
    lowers the flag, if it is told to."""
    real, made = host.podman.drain, []

    def drained(argv, call):
        made.append(argv)
        if len(made) not in turns:
            return real(argv, call)
        if oneoff.LOWER in argv:
            host.podman.flag = None
        jobs.tick(int(call.limit))
        how = {"timed_out": True, "elapsed": call.limit}
        return ended(Outcome(-15, b"lowered\n", **how), call)

    host.podman.drain = drained
    return made


def test_a_turn_that_is_ended_at_its_limit_has_the_flag_raised_again(host):
    jobs, hook = raised(host, 100_000, 600, limit=600)
    held_to_its_limit(host, jobs, 8)
    barrier.quiesce(hook)
    assert state.held(hook.store) and host.podman.flag == barrier.REASON.format(
        TWO.version, 10
    )
    # The job has its whole time again, as in Sync, and none in line has started.
    assert jobs.events[1][0] == "interrupted" and jobs.now > 600 + drain.SLACK
    assert len(jobs.line) == 1
    assert "somebody" not in " ".join(hook.notes)


def test_a_persons_flag_is_not_raised_again_for_them(host):
    jobs, host.podman.flag = Jobs(host, 200, 600), TOLD
    made, hook = held_to_its_limit(host, jobs, 2), Hook(host)
    barrier.barrier_on(hook)
    barrier.quiesce(hook)
    assert host.podman.flag == TOLD and state.held(hook.store)
    assert len(made) > 2 and all(oneoff.LOWER not in argv for argv in made)


def test_a_person_who_lowers_their_own_flag_in_such_a_turn_ends_the_wait(host):
    jobs, host.podman.flag = Jobs(host, 9000), TOLD
    held_to_its_limit(host, jobs, 2)
    real = jobs.tick

    def tick(seconds):
        if seconds > 5:  # The turn that is held.
            host.podman.flag = None
        real(seconds)

    jobs.tick, hook = tick, Hook(host)
    barrier.barrier_on(hook)
    refused(hook, "somebody turned Sync's maintenance mode off", "quiesce")
    assert host.podman.flag is None and not stops(host)


def test_a_person_who_lowers_the_flag_as_a_call_fails_ends_the_wait(host):
    """That call was not held to its limit, so it was not the one that did it."""
    _, hook = raised(host, 9000)
    real, made = host.podman.drain, []

    def drained(argv, call):
        made.append(argv)
        if len(made) != 2:
            return real(argv, call)
        host.podman.flag = None
        return ended(Outcome(1, b"healthcheck: no HTTP\n"), call)

    host.podman.drain = drained
    refused(hook, "somebody turned Sync's maintenance mode off", "quiesce")
    assert host.podman.flag is None and not stops(host)


def test_a_flag_that_a_person_puts_up_after_such_a_turn_keeps_its_reason(host):
    jobs, hook = raised(host, 600)
    made = held_to_its_limit(host, jobs, 2)
    held = host.podman.drain

    def drained(argv, call):
        if len(made) == 2:  # The turn is over, and Sync is asked again.
            assert host.podman.flag is None
            host.podman.flag = TOLD
        return held(argv, call)

    host.podman.drain = drained
    barrier.quiesce(hook)
    assert host.podman.flag == TOLD and state.held(hook.store)
    barrier.barrier_off(hook)
    assert host.podman.flag == TOLD and running(host) == BOTH


def test_a_silent_sync_has_the_whole_wait_from_when_the_flag_went_up_again(host):
    jobs, hook = raised(host, 100_000, limit=600)
    held_to_its_limit(host, jobs, 8)
    jobs.mute = 600
    refused(hook, "no answer that can be used", "quiesce")
    assert 300 < jobs.raised < jobs.mute  # Late in the first wait.
    assert jobs.now > jobs.raised + 600 + drain.SLACK and not stops(host)


def test_a_flag_that_does_not_go_up_again_gives_the_update_up(host):
    jobs, hook = raised(host, 9000)
    held_to_its_limit(host, jobs, 2)
    host.podman.answers[OURS] = lambda *_: Outcome(1, b"No space left\n")
    refused(hook, "maintenance mode is on: .*No space left.*Nothing was", "quiesce")
    assert not stops(host)


def test_a_podman_that_holds_every_call_ends_the_wait_in_time(host):
    jobs, hook = raised(host, 100_000, limit=600)
    held_to_its_limit(host, jobs, *range(1, 100))
    refused(hook, "no answer that can be used", "quiesce")
    assert jobs.now < 600 + drain.SLACK + 2 * calls.limit("health again")
    assert not stops(host)


def test_a_job_that_even_sync_does_not_stop_is_given_up(host):
    jobs, hook = raised(host, 9000, limit=600, stuck=10**9)
    refused(hook, "goes on after its time limit", "quiesce")
    assert jobs.now > 600 + drain.SLACK and not stops(host)


def test_a_one_off_that_came_during_the_wait_is_not_cut_off(host):
    _, hook = raised(host)
    host.podman.containers[oneoff.name(1, RUN_ID)] = Container(ONE.image)
    refused(hook, "is still there", "quiesce")
    assert not stops(host) and running(host) > BOTH


# ``barrier_off``.


def test_a_sync_that_gives_no_answer_keeps_the_record_for_the_next_run(host):
    _, hook = raised(host)
    silent(host)
    said = refused(hook, "no answer that can be used", "barrier_off")
    command = "sudo podman exec parishkit-sync parishkit-sync maintenance off"
    assert barrier.BY_HAND.endswith(command)
    assert said.endswith(f"{command} {barrier.RECORD_IT}")
    host.podman._exec = type(host.podman)._exec.__get__(host.podman)
    barrier.barrier_off(hook)
    assert host.podman.flag is None


def test_one_missed_answer_does_not_fail_the_undoing(host):
    _, hook = raised(host)
    silent(host, 1)
    barrier.barrier_off(hook)
    assert host.podman.flag is None and barrier.BY_HAND not in hook.notes


def test_a_sync_that_somebody_stopped_fails_the_undoing(host):
    _, hook = raised(host)
    down(host)
    assert barrier.BY_HAND in refused(hook, "Sync is stopped", "barrier_off")
    assert host.podman.flag == OURS


def test_a_full_disk_fails_the_undoing_and_the_log_has_the_command(host, monkeypatch):
    _, hook = raised(host)
    barrier.quiesce(hook)

    real = state.record_pending

    def full(store, items):
        if not items:  # Sync is up by then.
            raise OSError(errno.ENOSPC, "No space left on device")
        real(store, items)

    monkeypatch.setattr(state, "record_pending", full)
    with pytest.raises(OSError, match="No space left"):
        barrier.barrier_off(hook)
    assert hook.notes[-2:] == [barrier.BY_HAND, barrier.RECORD_IT]
    assert host.podman.flag == OURS
    monkeypatch.undo()
    barrier.barrier_off(hook)
    assert host.podman.flag is None and running(host) == BOTH


def test_a_flag_that_does_not_go_down_fails(host):
    _, hook = raised(host)
    host.podman.answers["off"] = lambda *_: Outcome(1, b"No space left\n")
    refused(hook, "maintenance mode off failed.*No space left", "barrier_off")


def test_a_flag_whose_reason_cannot_be_read_is_not_forgotten(host):
    _, hook = raised(host)
    host.podman.answers["reason"] = lambda *_: Outcome(1, b"no answer\n")
    refused(hook, "Nothing says who .*no answer", "barrier_off")
    assert host.podman.flag == OURS


def test_a_start_that_was_cut_off_is_made_again(host):
    _, hook = raised(host)
    barrier.quiesce(hook)
    state.record_pending(hook.store, ["restart"])
    state.lift_hold(hook.store)
    barrier.barrier_off(hook)
    assert running(host) == BOTH and host.podman.flag is None
    assert state.read_pending(hook.store) == ()


# The limits.


def longest(made):
    return sum(call.limit + call.grace for call in made)


def longest_copy(host):
    """What a snapshot of the largest database may take, its last one-off left
    behind."""
    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(
            host.podman.answers, "restore", lambda *_: Outcome(1, leaves=True)
        )
        host.calls.clear()
        with pytest.raises(HookFailed):
            snapshot.backup(Hook(host))
    removed = host.calls[-1]
    assert oneoff.PREFIX in removed.argv[-1] and "rm" in removed.argv
    return longest(host.calls) + snapshot.COPY_LIMIT + snapshot.READ_LIMIT


def test_each_hook_has_time_for_every_call_in_it(host):
    plan, hook = PLAN.read_text(), Hook(host)
    # Silent before, somebody's flag to read, and its own to raise.
    silent(host, 1)
    host.podman.flag = OURS
    barrier.barrier_on(hook)
    sums = {"barrier_on": longest(host.calls)}
    # A wait to the end of the longest limit, with a last turn that begins just before.
    host.calls.clear()
    barrier.quiesce(hook)
    last = calls.limit("drain") + oneoff.GRACE
    waits = [each for each in host.calls if oneoff.DRAIN in each.argv]
    flag = [each for each in host.calls if each.argv == calls.argv("flag")]
    assert len(waits) == len(flag) == 1
    rest = longest(host.calls) - longest([*waits, *flag])  # Those are in the wait.
    # And in a run that goes on with a change that failed early, the snapshot, and the
    # start if that fails.
    made = drain.MOST + drain.SLACK + last + rest + longest_copy(host)
    state.record_pending(hook.store, ["daemon-reload"])
    # A unit that is not Sync's is looked at too.
    host.plant(
        paths.QUADLET_DIR / "parishkit-sync-mine.container",
        b"[Container]\nImage=example.org/mine\n",
    )
    host.calls.clear()
    silent(host, 1)
    host.podman.answers["off"] = lambda *_: Outcome(1)  # It then asks how Sync is.
    with pytest.raises(HookFailed):
        barrier.barrier_off(hook)
    sums["barrier_off"] = longest(host.calls)
    sums["quiesce"] = made + sums["barrier_off"]
    for name, total in sums.items():
        limit = before.LIMITS[name]
        assert total < limit, (name, total)
        row = rf"\| `{name}` \| [^|]+ \| {total:,.0f} \| {limit:,.0f} \|"
        assert re.search(row, plan), (name, total)
    assert before.LIMITS["barrier_off"] == units.LIMITS["barrier_off"]


def test_busy_fits_in_the_shared_limit(host):
    silent(host, 1)
    host.podman.flag = TOLD
    assert barrier.busy(Hook(host)) == []
    *others, flag = host.calls
    assert flag.argv == calls.argv("flag") and longest(others) < hooks.SHORT
    # That one is made only if the others were quick.
    assert barrier.ENOUGH + longest([flag]) < hooks.SHORT


def test_busy_asks_no_more_after_a_sync_that_was_slow(host, monkeypatch):
    unread(host)
    monkeypatch.setattr(barrier, "ENOUGH", 0.0)
    assert barrier.busy(Hook(host)) == []
    refused(Hook(host), "cannot be read", "barrier_on")


def test_preflights_calls_may_take_longer_than_it_has_which_only_refuses(host):
    """It changes nothing, so its limit is the shared one. No call of it comes near its
    own limit, unless Podman hangs, and then there is no update to make."""
    files = mine(host)
    assert barrier.preflight(Hook(host), TWO) == []
    total = longest(host.calls)
    assert total > hooks.SHORT
    row = rf"\| `preflight` \| [^|]+ \| {total:,.0f} \| {hooks.SHORT:,.0f}, "
    assert re.search(row, PLAN.read_text()), total
    assert "preflight" not in before.LIMITS
    assert mine(host) == files and not stops(host) and host.podman.flag is None


# Whole runs.


def run(host, kind=None):
    """One run with ``--now`` of an updater that installs TWO itself, or with
    ``--resume``: its status and what it said."""
    made = engines(host, published.Releases())
    made.updater["release"], made.run_id, made.kind = THREE.tag, RUN_ID, kind
    status = made.perform(engine.Wanted(None), None)
    return status, " ".join(made.terminal.getvalue().split())


def undone(host, files, flag=None):
    """That Sync is as before the update, and its jobs can go on."""
    assert mine(host) == files and running(host) == BOTH
    assert not state.held(host.durable()) and host.podman.flag == flag
    assert host.stat(paths.CHANGING) is None
    assert json.loads(host.read(paths.STATE))["release"] == ONE.tag
    assert state.read_pending(host.durable()) == ()


def test_a_run_waits_for_the_job_then_stops_sync_and_none_in_line_starts(host):
    files, jobs, seen = mine(host), Jobs(host, 130, 600, 600), []
    real = before.HOOKS["backup"]

    def backup(context, *given):
        seen.append((running(host), [*jobs.events], len(jobs.line), host.podman.flag))
        return real(context, *given)

    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(before.HOOKS, "backup", backup)
        status, said = run(host)
    ((ran, events, waiting, flag),) = seen
    assert ran == set() and [what for what, _ in events] == ["started", "ended"]
    assert waiting == 2 and flag == OURS
    assert status != 0 and "cannot do that" in said
    assert "Still waiting: 1 job runs" in said
    # Given up: Sync runs again, and the jobs in line start.
    jobs.tick(1)
    undone(host, files)
    assert [what for what, _ in jobs.events[2:]] == ["started"]


def test_a_run_behind_a_persons_maintenance_mode_leaves_it_on(host):
    files, host.podman.flag = mine(host), TOLD
    status, said = run(host)
    assert status != 0 and TOLD in said and "goes on behind it" in said
    assert stops(host)
    undone(host, files, TOLD)


@pytest.mark.parametrize("when", [0, 100])
def test_a_stuck_job_ends_the_run_with_nothing_stopped(host, when):
    files, jobs = mine(host), Jobs(host, 9000, 600, stuck=when)
    jobs.tick(1)
    status, said = run(host)
    assert status != 0 and "could not be stopped" in said
    assert not stops(host)
    undone(host, files)
    assert [what for what, _ in jobs.events] == ["started"]


def test_a_sync_that_gives_no_answer_puts_the_update_off(host):
    files = mine(host)
    silent(host)
    status, said = run(host)
    assert status != 0 and "no answer that can be used" in said and not stops(host)
    undone(host, files)


def begun(host):
    """A run's server, with a job that ends in the wait."""
    made = host.killed()
    for name in ("registry", "ships", "answers", "images"):
        setattr(made.podman, name, getattr(host.podman, name))
    made.curl.defaults, made.cosign.signed = host.curl.defaults, host.cosign.signed
    made.programs |= {k: v for k, v in host.programs.items() if k == str(paths.PYTHON)}
    made.systemctl.boot()
    made.podman.answers = dict(host.podman.answers)
    copies(made)
    return made


def test_one_missed_answer_after_a_stuck_job_marks_nothing_failed(host):
    """Else every later run would refuse, the timer's too, with the flag left up."""
    files, jobs = mine(host), Jobs(host, 9000, 600, stuck=100)
    real, missed = host.podman._exec, []

    def answer(name, words):
        told = host.podman.healthy.get("steps_stuck")
        if words[-1] == "--json" and told and host.calls[-1].argv[-3:] == ASKED:
            missed.append(words)
            return Outcome(1, b"healthcheck: no HTTP\n")
        return real(name, words)

    host.podman._exec = answer
    status, said = run(host)
    assert status != 0 and missed and jobs.events == [("started", 0)]
    assert "could not be stopped" in said and not stops(host)
    undone(host, files)


@pytest.mark.parametrize("how", ["before", "after", "signal", "fails"])
def test_a_run_cut_at_any_call_is_undone_by_the_next(host, how, tmp_path):
    files = mine(host)
    whole = begun(host)
    whole.podman.answers["bootstrap"] = bootstrap(whole, tmp_path)
    Jobs(whole, 100)
    run(whole)
    flags, held, marked = set(), set(), 0
    for at in range(len(whole.calls)):
        made = begun(host)
        made.podman.answers["bootstrap"] = bootstrap(made, tmp_path)
        Jobs(made, 100)
        made.at, made.how = at, how
        try:
            run(made)
        except Killed:
            assert how in ("before", "after")
        flags.add(made.podman.flag)
        held.add(state.held(made.durable()))
        left = json.loads(made.read(paths.CHANGING) or b"{}")
        if left.get("failed"):
            # The undoing itself failed, in a person's run, who is told. (The timer's
            # run would leave it to the next one.)
            assert how == "fails"
            marked += 1
            continue
        # The next run finds nothing newer, so it only undoes.
        after = begun(made)
        after.podman.flag = made.podman.flag
        after.podman.answers["bootstrap"] = bootstrap(after, tmp_path)
        listed(after, ONE)
        status, said = run(after)
        listed(after, TWO, ONE)
        assert status == 0, (at, said)
        undone(after, files)
    if how in ("before", "after"):
        assert flags == {None, OURS} and held == {True, False}
    assert marked < 10 < len(whole.calls)


def resumed(host):
    """A ``--resume``, which ends at the change here."""
    return run(host, engine.RESUME)


def begun_again(host, tmp_path):
    """``begun``, with no job."""
    made = begun(host)
    made.podman.answers["bootstrap"] = bootstrap(made, tmp_path)
    return made


def way_back(host):
    """**What always holds:** if a migration may have begun, the database that the old
    release had is there, whole."""
    record = json.loads(host.read(paths.CHANGING))
    assert record["failed"] is True
    if record["migrations"] != "none":
        assert copy_of(host) == test_backup.DB
    return record["migrations"]


@pytest.mark.parametrize("kept", [True, False])
def test_a_resume_has_a_new_snapshot_before_its_change(host, kept):
    failed_change(host, "none", kept)
    status, said = resumed(host)
    assert status != 0 and "cannot do that" in said
    assert "Kept Sync's database as it is before the update" in said
    assert way_back(host) == "partial" and copy_of(host) == test_backup.DB
    assert state.held(host.durable())
    # And the next one keeps that, whatever the database has become.
    host.podman.answers["backup"] = lambda *_: pytest.fail("a second copy")
    status, said = resumed(host)
    assert status != 0 and "cannot do that" in said
    assert copy_of(host) == test_backup.DB


def test_a_resume_that_can_make_none_ends_there_and_the_next_one_tries_again(host):
    before_it = failed_change(host, "none")
    answer = host.podman.answers["backup"]
    host.podman.answers["backup"] = lambda *_: Outcome(1, b"disk I/O error\n")
    status, said = resumed(host)
    assert status != 0 and "copying Sync's database failed" in said
    assert "Go on with --resume" in said
    record = json.loads(host.read(paths.CHANGING))
    assert record["failed"] is True and record["migrations"] == "none"
    assert record["stage"] == before_it["stage"] and copy_of(host) is None
    # And the old Sync runs again: nothing else of a resume's would start it.
    assert running(host) == BOTH and not state.held(host.durable())
    assert host.podman.flag is None and "Sync 1.0.0 runs again" in said
    host.podman.answers["backup"] = answer
    resumed(host)
    assert way_back(host) == "partial"


def no_copy(host, migrations="none"):
    """A resume whose copy fails: its hook, and what ``quiesce`` raised."""
    hook = Hook(host, failed_change(host, migrations))
    host.podman.answers["backup"] = lambda *_: Outcome(1, b"disk I/O error\n")
    with pytest.raises(HookFailed, match="copying Sync's database failed"):
        barrier.quiesce(hook)
    return " ".join(hook.notes)


@pytest.mark.parametrize("before_it", ["held", "down"])
def test_a_sync_that_did_not_run_is_not_started_after_a_failed_copy(host, before_it):
    down(host)
    if before_it == "held":
        state.place_hold(host.durable())
    said = no_copy(host)
    assert "it did not run before this. Do not start it" in said and state.HELP in said
    assert state.held(host.durable()) and not starts(host)


def test_a_sync_that_ran_behind_the_hold_stays_held_after_a_failed_copy(host):
    """A run was cut between the hold and the stop."""
    state.place_hold(host.durable())
    assert "it did not run before this" in no_copy(host)
    assert running(host) == set() and state.held(host.durable())


@pytest.mark.parametrize("unit", [TWO.image, None])
def test_a_sync_whose_files_may_be_mixed_is_not_started(host, unit):
    """The change before failed while it put the new release's files in."""
    at = paths.QUADLET_DIR / "parishkit-sync.container"
    text = host.read(at)
    host.plant(at, text.replace(ONE.image.encode(), unit.encode()) if unit else b"")
    said = no_copy(host)
    assert ("partly the new release's" if unit else "does not name one image") in said
    assert running(host) == set() and state.held(host.durable())


def test_a_start_that_fails_too_leaves_the_copys_own_reason(host, monkeypatch):
    def fails(context):
        raise HookFailed("Sync did not get healthy")

    monkeypatch.setattr(units, "start", fails)
    said = no_copy(host)
    assert "could not be brought back: Sync did not get healthy" in said
    assert "--resume" in said and "lift its hold by hand" in said


def test_a_sync_that_is_not_held_by_then_is_not_to_be_left_alone(host, monkeypatch):
    """Its files and its database are the old release's, so a person may start it."""

    def fails(context):
        state.lift_hold(context.store)
        raise HookFailed("Sync did not get healthy")

    monkeypatch.setattr(units, "start", fails)
    said = no_copy(host)
    assert "could not be brought back: Sync did not get healthy" in said
    assert barrier.HANDS_OFF not in said and "--resume" in said


def test_a_sync_whose_flag_stays_up_then_is_not_called_stopped(host):
    real = host.podman._maintenance
    host.podman._maintenance = lambda action, *reason: (
        Outcome(1, b"no\n") if action == "off" else real(action, *reason)
    )
    said = no_copy(host)
    assert running(host) == BOTH and host.podman.flag == OURS
    assert "stays stopped" not in said and "maintenance off" in said


def test_a_signal_during_the_copy_starts_nothing(host):
    def signalled(*_):
        return Outcome(raises=Interrupted(15))

    hook = Hook(host, failed_change(host, "none"))
    host.podman.answers["backup"] = signalled
    with pytest.raises(Interrupted):
        barrier.quiesce(hook)
    assert state.held(host.durable()) and not starts(host)


@pytest.mark.parametrize("how", ["before", "after", "signal", "fails"])
def test_a_resume_cut_at_any_call_never_loses_the_way_back(host, how, tmp_path):
    failed_change(host, "none")
    whole = begun_again(host, tmp_path)
    resumed(whole)
    seen = set()
    for at in range(len(whole.calls)):
        made = begun_again(host, tmp_path)
        made.at, made.how = at, how
        try:
            resumed(made)
        except Killed:
            assert how in ("before", "after")
        seen.add(way_back(made))
        after = begun_again(made, tmp_path)
        after.podman.flag = made.podman.flag
        resumed(after)
        assert way_back(after) == "partial", at
    assert "none" in seen
