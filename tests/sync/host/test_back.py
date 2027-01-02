"""Going back by itself, as long as the database was not touched (tier L).

Whole runs as in ``test_change.py``, with the same rule after every cut: Sync is held,
or has files, a database and pages of one release (``together``). No test reaches a real
Sync, Podman or service.
"""

import contextlib
import dataclasses
import errno
import json
import re

import pytest
from hosttools.fakefs import PowerCut
from hosttools.fakeprogram import ended

from parishkit.hosttools import durable, engine, timer
from parishkit.hosttools.hooks import FAILED, HookFailed
from parishkit.sync.host import (
    back,
    barrier,
    before,
    hostfiles,
    needs,
    oneoff,
    paths,
    state,
    units,
    update,
)

from .fakepodman import Container, Outcome
from .test_barrier import OURS, PLAN, SHORT, TOLD, Hook, Source, longest, silent
from .test_change import (
    NEW_FILES,
    SHIPPED,
    again,
    distinct,
    fails,
    like,
    run,
    together,
    updated,
    updating,
)
from .test_hostfiles import ONE, TWO
from .test_install_config import RUN_ID
from .test_install_setup import BOTH, MINE, Killed, running
from .test_update_published import THREE, engines, listed


@pytest.fixture
def host(tmp_path, monkeypatch):
    return updating(tmp_path, monkeypatch)


def was_put_back(host):
    """That ONE runs as before the update, its jobs too, and nothing is owed."""
    assert together(host) == "old" and running(host) >= BOTH
    assert host.podman.containers["parishkit-sync"].image == ONE.image
    store = host.durable()
    assert not state.held(store) and state.read_pending(store) == ()
    assert host.stat(paths.CHANGING) is None
    assert not any(map(oneoff.is_name, host.podman.containers))
    assert json.loads(host.read(paths.STATE))["release"] == ONE.tag
    return True


def breaks(host):
    """Have the change fail once all its files are in, before ``migrate``."""
    fails(host, "maintenance", output=b"CommandError: it is broken\n")
    return host


# ``rollback``.


def test_an_update_that_fails_before_its_migration_goes_back(host):
    host.podman.networks[oneoff.NETWORK] = ["10.89.7.0/24"]
    status, said = run(breaks(host))
    assert b"10.89.7.0/24" in host.read(paths.SYNC_YAML)
    assert status != 0 and was_put_back(host) and host.podman.flag is None
    # What a person wants to know first comes first.
    first = said.index("Sync 1.0.0 runs again")
    told = said[first:]
    assert "What failed: " in told and "it is broken" in told
    assert f"Rolled back to {ONE.tag}." in told
    # The timer doesn't try that release again.
    assert json.loads(host.read(paths.STATE))["failed"]["release"] == TWO.tag
    its = [each[3][0] for each in host.podman.started if each[1] == TWO.image]
    assert "bootstrap" in its and "migrate" not in its
    # In going back only the old release reads sync.yaml, also once its network is up.
    made = [(each[1], each[3][0]) for each in host.podman.started if each[3]]
    after = made[made.index((TWO.image, "maintenance")) + 1 :]
    assert {image for image, _ in after} == {ONE.image}
    assert [name for _, name in after].count("bootstrap") == 3


def test_a_persons_maintenance_mode_stays_on_in_going_back(host):
    host.podman.flag = TOLD
    run(breaks(host))
    assert was_put_back(host) and host.podman.flag == TOLD


def test_a_one_off_of_the_run_that_stayed_is_removed_first(host, monkeypatch):
    """Its command was cut off, and removing it failed then."""

    host.podman.answers["maintenance"] = lambda *_: Outcome(1, leaves=True)
    real, asked = type(host).run, []

    def once(self, call):
        if call.argv[-3:-1] == ("rm", "--force") and oneoff.is_name(call.argv[-1]):
            asked.append(call.argv[-1])
            if len(asked) == 1:
                return ended(Outcome(125, b"Error: storage is busy\n"), call)
        return real(self, call)

    monkeypatch.setattr(type(host), "run", once)
    status, _ = run(host)
    assert status != 0 and len(set(asked)) == 1 < len(asked) and was_put_back(host)


def changing(host, migrations="none", **fields):
    """The context of a hook after a change that got as far as ``migrations``."""
    state.place_hold(host.durable())
    host.plant_dir(paths.UPDATE_WORK_DIR, mode=0o700)
    for name in BOTH:
        host.podman.containers.pop(name)
    host.systemctl.active.clear()
    return Hook(host, {"migrations": migrations, "failed": False} | fields)


FAILURE = engine.Failure("change", FAILED, "It broke.")
ASKS = {
    "rollback": lambda hook: back.rollback(hook, FAILURE, None),
    "undo": back.undo,
}


@pytest.mark.parametrize("name", ASKS)
def test_another_tools_one_off_keeps_sync_held(host, name):
    other = oneoff.name(1, "00000000000000ff")
    hook = changing(host)
    host.podman.containers[other] = Container(ONE.image)
    with pytest.raises(HookFailed) as no:
        ASKS[name](hook)
    assert no.value.outcome is None and other in host.podman.containers
    assert state.held(host.durable()) and running(host) == {other}
    assert "lift its hold by hand" in hook.notes[-1]


def test_undo_leaves_this_runs_own_one_off_too(host):
    """The run that made it is gone, so nothing tells whether it still works."""
    hook = changing(host)
    host.podman.containers[oneoff.name(1, RUN_ID)] = Container(TWO.image)
    with pytest.raises(HookFailed, match="still there"):
        back.undo(hook)
    assert state.held(host.durable())


@pytest.mark.parametrize("name", ASKS)
def test_a_sync_yaml_that_the_old_release_cannot_read_changes_nothing(host, name):
    """No tool puts that file back, as somebody may have written in it."""
    hook, files = changing(host), host.snapshot()

    def answer(options, words):
        return Outcome(hostfiles.REFUSED, b"sync.yaml: new_key is unknown\n")

    host.podman.answers["bootstrap"] = answer
    with pytest.raises(HookFailed, match="new_key"):
        ASKS[name](hook)
    assert host.snapshot() == files and "--resume" in hook.notes[-1]
    assert "new_key" in hook.notes[-1]


BROKEN = {
    "a full disk": OSError(errno.ENOSPC, "No space left on device"),
    "a disk that cannot be written": durable.NotFlushed("it", "x", "I/O error", ["x"]),
    "anything else": ValueError("odd"),
}


@pytest.mark.parametrize("name", ASKS)
@pytest.mark.parametrize("what", BROKEN)
def test_a_failure_of_any_kind_is_said_with_what_to_do(host, monkeypatch, name, what):
    def broken(*_):
        raise BROKEN[what]

    hook = changing(host)
    monkeypatch.setattr(hostfiles, "install", broken)
    with pytest.raises(type(BROKEN[what])):
        ASKS[name](hook)
    said = hook.notes[-1]
    assert str(BROKEN[what]).rstrip(".") in said and "--resume" in said
    assert "Sync stays stopped. Do not start it or lift its hold by hand." in said
    assert state.held(host.durable())


@pytest.mark.parametrize("name", ASKS)
def test_sync_is_down_before_any_file_changes(host, monkeypatch, name):
    """Also where the new one was up."""
    hook, real = changing(host), hostfiles.install
    state.lift_hold(host.durable())
    for unit, image in zip(sorted(BOTH), (TWO.image, TWO.image), strict=True):
        host.podman.containers[unit] = Container(image)
        host.systemctl.active.add(f"{unit}.service")
    host.plant(paths.CADDYFILE, NEW_FILES[paths.CADDYFILE.name])
    seen = []

    def installs(*given):
        seen.append((state.held(host.durable()), running(host) & BOTH))
        return real(*given)

    monkeypatch.setattr(hostfiles, "install", installs)
    ASKS[name](hook)
    assert seen == [(True, set())]


@pytest.mark.parametrize("migrations", ["partial", "finished"])
def test_a_database_that_may_be_migrated_is_left_to_a_person(host, migrations):
    hook = changing(host, migrations)
    for name in ASKS:
        host.calls.clear()
        with pytest.raises(HookFailed) as no:
            ASKS[name](hook)
        assert host.calls == [] and state.held(host.durable())
        # Only then does the next run mark it, the timer's too.
        assert no.value.outcome == (FAILED if name == "undo" else None)


def test_an_old_image_that_names_no_caddy_is_refused(host):
    machine, labels = host.podman.registry[ONE.image]
    labels = {k: v for k, v in labels.items() if k != hostfiles.CADDY_LABEL}
    host.podman.registry[ONE.image] = (machine, labels)
    hook = changing(host)
    hook.running = engine.Release(ONE.tag, ONE.version, ONE.image)
    with pytest.raises(HookFailed, match="names no Caddy image"):
        back.undo(hook)
    assert state.held(host.durable())


def test_a_failure_from_the_migration_on_is_said_as_it_is(host):
    """Sync is held, or the new one is up in its maintenance mode: the log tells which,
    and what to do."""
    fails(host, "collectstatic")
    _, said = run(host)
    assert together(host) == "held" and "Sync stays stopped. Do not start it" in said
    assert "sudo parishkit-sync-update --resume" in said


def test_a_new_release_that_is_not_well_is_said_to_run(host):
    host.podman.healthy["status"] = "unavailable"
    _, said = run(host)
    assert together(host) == "new" and host.podman.flag == OURS
    assert "Sync 2.0.0 was started, in maintenance mode" in said
    assert "stays stopped" not in said and "update --resume" in said


@pytest.mark.parametrize("answers", [True, False])
def test_a_maintenance_mode_that_somebody_turned_off_is_the_reason_then(
    host, monkeypatch, answers
):
    """Its jobs may run already, also if Sync gives no answer just now."""
    real = before.HOOKS["rollback"]

    def turned_off(*given):
        host.podman.flag = None
        if not answers:
            silent(host)
        host.calls.clear()
        real(*given)

    monkeypatch.setitem(before.HOOKS, "rollback", turned_off)
    host.podman.healthy["status"] = "unavailable"
    _, said = run(host)
    assert together(host) == "new" and running(host) >= BOTH
    assert "Sync 2.0.0 runs, and its maintenance mode is off" in said
    assert "would lose what they did" in said and "no job of its starts" not in said
    assert "--record-running" in said and "--resume" in said
    # And the record can then be made, once Sync is well.
    host.podman.healthy["status"] = "ok"
    host.podman._exec = type(host.podman)._exec.__get__(host.podman)
    assert run(host, engine.RECORD)[0] == 0 and updated(host)


def test_a_new_release_that_keeps_crashing_is_not_said_to_run_jobs(host):
    """It has no container just now, so nothing tells of its flag."""
    hook = Hook(host, {"migrations": "finished", "failed": False})
    host.podman.containers.pop("parishkit-sync")
    with pytest.raises(HookFailed, match="cannot put the old one back"):
        back.rollback(hook, FAILURE, None)
    assert "was started, in maintenance mode" in hook.notes[-1]
    host.systemctl.active.clear()
    with pytest.raises(HookFailed, match="cannot put the old one back"):
        back.rollback(hook, FAILURE, None)


def test_an_old_sync_that_does_not_start_again_is_not_said_to_be_held(
    host, monkeypatch
):
    def starts(context):
        state.lift_hold(context.store)
        raise HookFailed("it was not healthy")

    monkeypatch.setattr(units, "start", starts)
    _, said = run(breaks(host))
    assert "Sync 1.0.0 could not be brought back: it was not healthy" in said
    assert "stays stopped" not in said and "--resume" in said
    # Its files are all of one release, and the updater's next refusal says how to start
    # one that is stopped.
    assert "Do not start it" not in said


def test_an_undo_by_hand_whose_start_fails_says_what_is_true(
    host, tmp_path, monkeypatch
):
    """A Sync that does not run cannot be recorded."""
    whole = again(host, tmp_path)
    run(whole)
    at = [each.argv[-3:-1] for each in whole.calls].index(("on", "--keep"))
    made = again(host, tmp_path)
    made.at, made.how = at, "before"
    with pytest.raises(Killed):
        run(made)
    real = state.lift_hold

    def starts(context):
        if lifted:
            real(context.store)
        raise HookFailed("it did not start")

    monkeypatch.setattr(units, "start", starts)
    for lifted, words in (
        (False, "Sync stays stopped. Do not start it"),
        (True, "sudo systemctl start parishkit-sync.service"),
    ):
        after = again(made, tmp_path)
        _, said = run(after)
        assert words in said and "--resume" in said, said
        assert barrier.RECORD_IT not in said
        assert ("Do not start it" in said) is not lifted


@pytest.mark.parametrize("name", ["x", "1-2", ""])
def test_only_a_whole_name_of_the_run_is_its_own(name):
    assert oneoff.is_of(oneoff.name(1, RUN_ID), RUN_ID)
    assert not oneoff.is_of(oneoff.name(1, RUN_ID), "00000000000000ff")
    assert not oneoff.is_of(f"{oneoff.PREFIX}{name}-{RUN_ID}", RUN_ID)
    assert not oneoff.is_of(oneoff.name(1, RUN_ID), RUN_ID[1:])


# ``undo``.


def undone(host, tmp_path):
    """What the next run makes of a server, if there is nothing newer to install."""
    after = again(host, tmp_path)
    listed(after, ONE)
    try:
        said = run(after)
    finally:
        listed(after, TWO, ONE)
    return after, said


def untouched(host):
    """Whether the record says that the change did not touch the database."""
    record = json.loads(host.read(paths.CHANGING) or b"{}")
    return bool(record) and record["migrations"] == "none" and not record["failed"]


@pytest.mark.parametrize("how", ["before", "after"])
def test_the_run_after_a_kill_has_the_old_sync_back(host, tmp_path, how):
    whole = again(host, tmp_path)
    run(whole)
    seen = 0
    for at in range(len(whole.calls)):
        made = again(host, tmp_path)
        made.at, made.how = at, how
        with pytest.raises(Killed):
            run(made)
        if not untouched(made):
            continue
        stage = json.loads(made.read(paths.CHANGING))["stage"]
        after, (status, said) = undone(made, tmp_path)
        left = any(map(oneoff.is_name, made.podman.containers))
        assert status == 0 and was_put_back(after), (at, said)
        assert after.podman.flag is None and not left
        seen += stage == "change"
    assert seen >= 10


def test_a_cut_at_the_end_of_going_back_does_not_stop_sync_again(host, tmp_path):
    """Sync runs by then: only its flag and the record are left."""
    whole = breaks(again(host, tmp_path))
    run(whole)
    lowers = [each.argv[-2:] for each in whole.calls].index(("maintenance", "off"))
    made = breaks(again(host, tmp_path))
    made.at, made.how = lowers, "before"
    with pytest.raises(Killed):
        run(made)
    assert running(made) >= BOTH and made.podman.flag == OURS
    after, (status, _) = undone(made, tmp_path)
    assert status == 0 and was_put_back(after) and after.podman.flag is None
    assert not [each for each in after.calls if each.argv[-2:-1] == ("stop",)]


def test_a_job_that_began_since_is_not_cut_off(host, tmp_path):
    """The run was killed while it waited for the old Sync, and somebody then turned its
    maintenance mode off."""
    whole = breaks(again(host, tmp_path))
    run(whole)
    (at,) = [
        at
        for at, each in enumerate(whole.calls)
        if each.what.startswith("starting parishkit-sync")
    ]
    made = breaks(again(host, tmp_path))
    made.at, made.how = at, "after"
    with pytest.raises(Killed):
        run(made)
    assert state.read_pending(made.durable()) == ("restart",)
    made.podman.flag = None
    made.podman.healthy["steps_running"] = 1
    after, (status, said) = undone(made, tmp_path)
    assert status == 0 and was_put_back(after), said
    assert not [each for each in after.calls if each.argv[-2:-1] == ("stop",)]


def by_timer(host):
    """What the timer's run does first with a change that was cut short."""
    made = engines(host, Source())
    made.updater["release"], made.run_id, made.by_timer = THREE.tag, RUN_ID, True
    made.timing = timer.Timing(update.POLICY, True)
    status = made.perform(engine.Wanted(None), None)
    return status, json.loads(host.read(paths.CHANGING) or b"{}")


@pytest.mark.parametrize("by_hand", [False, True])
def test_each_way_out_of_a_key_that_the_old_release_does_not_know(
    host, tmp_path, by_hand
):
    """Somebody wrote it after the update began, which then was killed."""
    fails(host, "maintenance", output=b"")
    whole = again(host, tmp_path)
    run(whole)
    at = [each.argv[-3:-1] for each in whole.calls].index(("on", "--keep"))
    made = again(host, tmp_path)
    made.at, made.how = at, "before"
    with pytest.raises(Killed):
        run(made)
    after = again(made, tmp_path)
    knows = after.podman.answers.pop("bootstrap")
    after.podman.answers["bootstrap"] = lambda *_: Outcome(
        hostfiles.REFUSED, b"sync.yaml: new_key is unknown\n"
    )
    if by_hand:
        _, said = run(after)
        assert "new_key" in said and "--resume" in said and untouched(after) is False
    else:
        status, record = by_timer(after)
        assert status != 0 and record["failed"] is False
    assert state.held(after.durable()) and together(after) == "held"
    after.podman.answers["bootstrap"] = knows  # The key is taken out.
    after.podman.answers.pop("maintenance")
    if by_hand:
        run(after, engine.RESUME)
        assert updated(after)
    else:
        listed(after, ONE)
        by_timer(after)
        listed(after, TWO, ONE)
        assert was_put_back(after)


@pytest.mark.parametrize(
    "owed", ["nothing", "a restart", "the hold", "a reload", "a file"]
)
def test_only_a_sync_that_has_all_its_files_is_left_running(host, owed):
    """Each of these is from a cut before its start was done. One that only waits to be
    found healthy may run a job, if somebody turned its maintenance mode off."""
    store, hook = host.durable(), changing(host)
    back.undo(hook)
    units.start(hook)
    if owed == "the hold":
        state.place_hold(store)
    elif owed == "a restart":
        state.record_pending(store, ["restart"])
    elif owed == "a reload":
        state.record_pending(store, ["daemon-reload", "restart"])
    elif owed == "a file":
        host.plant(paths.CADDYFILE, NEW_FILES[paths.CADDYFILE.name])
    back.undo(hook)
    stopped = not running(host) & BOTH
    left = owed in ("nothing", "a restart")
    assert stopped is not left and state.held(store) is stopped
    assert host.read(paths.CADDYFILE) == SHIPPED[paths.CADDYFILE.name]


# Cuts while it goes back.


@pytest.mark.parametrize("how", ["before", "after", "signal", "fails"])
def test_going_back_cut_at_any_call_ends_well_or_held_and_said(host, tmp_path, how):
    whole = breaks(again(host, tmp_path))
    run(whole)
    ends = set()
    for at in range(len(whole.calls)):
        made = breaks(again(host, tmp_path))
        made.at, made.how = at, how
        said = ""
        with contextlib.suppress(Killed):
            _, said = run(made)
        ends.add(together(made))
        record = json.loads(made.read(paths.CHANGING) or b"{}")
        if made.signalled:
            # It begins nothing more, so systemd never has to end it by force: the
            # call that it was in has its grace, and once more that after a KILL.
            assert len(made.calls) == at + 1, at
            assert 10 * made.calls[at].grace < needs.STOP_LIMIT
        if record.get("failed"):
            # Only a person goes on, with what the log says.
            assert how in ("signal", "fails")
            after = again(made, tmp_path)
            if "--record-running" in said:  # Only the flag was left.
                after.podman.flag = None
                run(after, engine.RECORD)
                assert was_put_back(after), at
                continue
            assert "--resume" in said or how == "signal", at
            del after.podman.answers["maintenance"]  # Somebody put it right.
            run(after, engine.RESUME)
            assert updated(after), at
            continue
        after, _ = undone(made, tmp_path)
        assert was_put_back(after), at
    assert ends >= {"old", "held"}


LOOKS = ("fs_read", "fs_close", "fs_lstat", "fs_fstat", "fs_stat", "fs_open", "fs_list")


@pytest.mark.parametrize("how", ["power cut", "kill", "full disk"])
def test_going_back_cut_at_any_operation_ends_well(host, tmp_path, how):
    """At each that changes something: a cut at one that only looks leaves the same."""
    whole = breaks(again(host, tmp_path))
    marks = []
    real = before.HOOKS["rollback"]

    def noted(*given):
        marks.append(len(whole.operations))
        real(*given)
        marks.append(len(whole.operations))

    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(before.HOOKS, "rollback", noted)
        run(whole)
    ends, seen = set(), set()
    for at in range(*marks):
        if whole.operations[at][0].startswith(LOOKS):
            continue
        made = breaks(again(host, tmp_path))
        if how == "full disk":
            made.failures[at] = OSError(errno.ENOSPC, "No space left on device")
        else:
            made.cut_at = at
        said = ""
        with contextlib.suppress(PowerCut):
            _, said = run(made)
        for found in distinct(made, seen) if how == "power cut" else [made.killed()]:
            after = like(found, made, tmp_path)
            ends.add(together(after))
            record = json.loads(after.read(paths.CHANGING) or b"{}")
            if record.get("failed"):  # A person goes on with the new release.
                assert how == "full disk", at
                # With what to do, and never to start one that is held.
                assert "--resume" in said or "--record-running" in said, at
                if state.held(after.durable()):
                    assert "Sync stays stopped. Do not start it" in said, at
                after.podman.answers.pop("maintenance", None)
                run(after, engine.RESUME)
                assert updated(after), at
                continue
            listed(after, ONE)
            assert run(after)[0] == 0 and was_put_back(after), at
            listed(after, TWO, ONE)
    assert ends == {"old", "held"} and (len(seen) > 20) is (how == "power cut")


# The time.


def test_going_back_has_time_for_every_call_in_it(host, tmp_path, monkeypatch):
    """Each after all the new files are in, with what it may find owed: a unit that is
    not Sync's, a reload, and a network with another subnet."""
    sums, plan = {}, PLAN.read_text()
    real = {name: before.HOOKS[name] for name in ASKS}

    def measured(name):
        made = breaks(again(host, tmp_path))
        made.plant(MINE, b"[Container]\nImage=example.org/mine\n")
        made.podman.networks[oneoff.NETWORK] = ["10.89.7.0/24"]

        def hook(context, *given):
            state.record_pending(made.durable(), ["daemon-reload"])
            begun = len(made.calls)
            if name == "undo":  # From the record, which has no Caddy image.
                bare = engine.Release(ONE.tag, ONE.version, ONE.image)
                context = dataclasses.replace(context, running=bare)
                given = ()
            real[name](context, *given)
            its = made.calls[begun:]
            # Each that reads sync.yaml is removed too, if its command is cut; and
            # before them the one that the change left.
            readers = [each for each in its if "bootstrap" in each.argv]
            assert len(readers) == 3
            sums[name] = longest(its) + (3 + (name == "rollback")) * SHORT

        monkeypatch.setitem(before.HOOKS, "rollback", hook)
        run(made)

    for name in ASKS:
        measured(name)
    for name, total in sums.items():
        limit = before.LIMITS[name]
        row = rf"\| `{name}` \| [^|]+ \| {total:,.0f} \| {limit:,.0f} \|"
        assert total < limit and re.search(row, plan), (name, total)
