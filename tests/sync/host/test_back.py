"""Going back by itself, with the files alone or with the database too (tier L).

Whole runs as in ``test_change.py``, with the same rule after every cut: Sync is held,
or has files, a database and pages of one release (``together``). No test reaches a real
Sync, Podman or service.
"""

import contextlib
import dataclasses
import errno
import json
import re
import types

import pytest
from hosttools.fakecurl import scripted
from hosttools.fakefs import PowerCut
from hosttools.fakeprogram import ended

from parishkit.hosttools import durable, engine, timer
from parishkit.hosttools.hooks import FAILED, HookFailed
from parishkit.sync.host import (
    back,
    barrier,
    before,
    change,
    hostfiles,
    needs,
    oneoff,
    paths,
    preflight,
    snapshot,
    state,
    units,
    update,
)
from parishkit.sync.host import backup as copies

from .fakepodman import Container, Outcome
from .test_barrier import (
    OURS,
    PLAN,
    SHORT,
    TOLD,
    Hook,
    Source,
    down,
    longest,
    silent,
)
from .test_change import (
    FLAG,
    NEW_FILES,
    PAGE,
    PAGES,
    SHIPPED,
    again,
    distinct,
    fails,
    like,
    of,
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


def new_fails(host, name):
    """Have a command fail in the new release alone, once it has done its work."""
    real = host.podman.answers[name]

    def answer(options, words):
        found = real(options, words)
        if host.podman.started[-1][1] != TWO.image:
            return found
        return Outcome(1, b"CommandError: it is broken\n", acts=found.acts)

    host.podman.answers[name] = answer
    return host


def not_well(host):
    """Have the change fail once the new release runs, and its database is changed."""
    host.podman.healthy["config_upgrades"] = "failed"
    return host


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
    assert "is gone" not in told  # Its database was left as it is.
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
def test_undo_leaves_a_database_that_may_be_migrated_to_a_person(host, migrations):
    hook = changing(host, migrations)
    with pytest.raises(HookFailed) as no:
        back.undo(hook)
    assert host.calls == [] and state.held(host.durable())
    assert no.value.outcome == FAILED  # Only then the timer's run marks it too.
    assert "Sync stays stopped. Do not start it" in hook.notes[-1]
    assert "--resume" in hook.notes[-1]


def test_an_old_image_that_names_no_caddy_is_refused(host):
    machine, labels = host.podman.registry[ONE.image]
    labels = {k: v for k, v in labels.items() if k != hostfiles.CADDY_LABEL}
    host.podman.registry[ONE.image] = (machine, labels)
    hook = changing(host)
    hook.running = engine.Release(ONE.tag, ONE.version, ONE.image)
    with pytest.raises(HookFailed, match="names no Caddy image"):
        back.undo(hook)
    assert state.held(host.durable())


def back_after(host, monkeypatch, act):
    """An update whose new release is not well, if somebody ``act``s right before it
    goes back: what it said."""
    real = before.HOOKS["rollback"]

    def rollback(*given):
        act(host)
        host.calls.clear()
        real(*given)

    monkeypatch.setitem(before.HOOKS, "rollback", rollback)
    return run(not_well(host))[1]


def stays(host, said):
    """That the new release is as it was: nothing of it was put back or stopped, and the
    log says why and what a person can do."""
    assert together(host) == "new", said
    assert host.read(preflight.DATABASE) == of(TWO)
    assert not [each for each in host.podman.started if each[3][:1] == ("restore",)]
    assert "Sync 2.0.0 stays, as its jobs may have begun" in said
    assert "no job of its starts" not in said and "stays stopped" not in said
    assert "--record-running" in said and "--resume" in said
    return True


def lowered(host):
    host.podman.flag = None


def raised_again(host):
    """With the same words too."""
    reason = host.podman.flag
    host.podman.flag = None
    host.podman.flag = reason


def crashes(host):
    """It has no container between two starts, and systemd calls it neither up nor
    stopped."""
    host.podman.containers.pop("parishkit-sync")


WAYS = {
    "lowered": (lowered, "is off, so somebody may have turned it off"),
    "raised again": (raised_again, "was turned on anew"),
}


@pytest.mark.parametrize("how", [lambda host: None, silent, crashes, down])
@pytest.mark.parametrize("what", WAYS)
def test_a_flag_that_was_down_keeps_the_new_release(host, monkeypatch, what, how):
    """Also if Sync gives no answer just now, keeps crashing, or is stopped: its jobs
    may have run until then."""
    act, words = WAYS[what]

    def acts(host):
        act(host)
        how(host)

    said = back_after(host, monkeypatch, acts)
    assert stays(host, said) and words in said
    assert not [each for each in host.calls if each.argv[-2:-1] == ("stop",)]


def test_a_release_that_stays_can_be_recorded_once_it_is_well(host, monkeypatch):
    assert stays(host, back_after(host, monkeypatch, lowered))
    host.podman.healthy["config_upgrades"] = "ok"
    assert run(host, engine.RECORD)[0] == 0 and updated(host)


def test_going_on_leaves_what_was_written_of_the_flag(host, monkeypatch):
    """Jobs may have run since: the flag that going on raises proves nothing."""
    back_after(host, monkeypatch, lowered)
    named = host.read(paths.SNAPSHOT_FOR)
    host.podman.healthy["config_upgrades"] = "ok"
    assert run(host, engine.RESUME)[0] == 0 and updated(host)
    assert b'"flag"' in named and host.read(paths.SNAPSHOT_FOR) == named


@pytest.mark.parametrize("starts", [True, False])
@pytest.mark.parametrize("what", WAYS)
def test_a_flag_that_comes_down_until_sync_is_down_counts_too(
    host, monkeypatch, what, starts
):
    """Nothing was changed by then, so the new release runs again."""
    act, words = WAYS[what]
    real, start = units.hold_and_stop, units.start

    def hold_and_stop(context, going_back=False):
        if going_back:
            act(host)
            if not starts:
                monkeypatch.setattr(units, "start", fails)
        real(context, going_back=going_back)

    def fails(context):
        raise HookFailed("it did not start")

    monkeypatch.setattr(units, "hold_and_stop", hold_and_stop)
    _, said = run(not_well(host))
    assert host.read(preflight.DATABASE) == of(TWO) and words in said
    assert "Sync 2.0.0 stays, as its jobs may have begun" in said
    if starts:
        assert stays(host, said) and running(host) >= BOTH
        return
    assert together(host) == "held" and "did not start again: it did not" in said
    assert "Sync stays stopped. Do not start it" in said
    monkeypatch.setattr(units, "start", start)
    monkeypatch.setattr(units, "hold_and_stop", real)
    host.podman.healthy["config_upgrades"] = "ok"
    assert run(host, engine.RESUME)[0] == 0 and updated(host)


def test_a_release_that_never_started_is_not_started_by_going_back(host, monkeypatch):
    """Its database may be half migrated, whatever became of the flag."""
    real = units.hold_and_stop

    def hold_and_stop(context, going_back=False):
        real(context, going_back=going_back)
        if going_back:
            lowered(host)

    monkeypatch.setattr(units, "hold_and_stop", hold_and_stop)
    _, said = run(new_fails(host, "migrate"))
    assert together(host) == "held" and host.read(preflight.DATABASE) == of(TWO)
    assert "Sync stays stopped. Do not start it" in said and "--resume" in said


def unreadable(host):
    real = host.fs_stat_at

    def fs_stat_at(at, name):
        if name == FLAG.name:
            raise OSError(errno.EIO, "Input/output error")
        return real(at, name)

    host.fs_stat_at = fs_stat_at


def unwritten(host):
    found = json.loads(host.read(paths.SNAPSHOT_FOR))
    del found["flag"]
    host.plant(paths.SNAPSHOT_FOR, json.dumps(found).encode() + b"\n")


def other_flag(host, path="/parishkit/sync/other"):
    """Have ``sync.yaml`` name another flag: Sync then goes by that one alone."""
    was = host.read(paths.SYNC_YAML)
    line = f"maintenance_file: {path}\n".encode()
    host.plant(paths.SYNC_YAML, was + line, 0o644)


@pytest.mark.parametrize("how", [unreadable, unwritten, other_flag])
def test_a_flag_that_nothing_tells_of_keeps_the_new_release(host, monkeypatch, how):
    said = back_after(host, monkeypatch, how)
    assert stays(host, said) and "it cannot be told whether its maintenance" in said


@pytest.mark.parametrize("path", ["/parishkit/sync/deeper/flag", "/elsewhere/flag"])
def test_a_flag_that_root_cannot_look_at_is_said_before_the_database_changes(
    host, path
):
    other_flag(host, path)
    _, said = run(not_well(host))
    assert stays(host, said)
    at = said.index("If this update fails from here on, a person has to decide")
    assert at < said.index("Sync 2.0.0 stays")


@pytest.mark.parametrize("stays_up", [True, False])
def test_the_flag_is_the_one_that_sync_yaml_names(host, monkeypatch, stays_up):
    other_flag(host, "/parishkit/sync/other")
    place = FLAG.with_name("other")
    host.plant(place, b"")
    act = (lambda host: None) if stays_up else (lambda host: host.fs_unlink(place))
    said = back_after(host, monkeypatch, act)
    assert was_put_back(host) if stays_up else stays(host, said)


def test_whatever_is_at_the_flags_name_is_a_flag(host):
    """As for Sync: a directory, or a link to nothing."""
    host.plant_dir(FLAG.with_name("directory"))
    host.plant_link(FLAG.with_name("link"), "/nowhere")
    for name in ("directory", "link"):
        place = FLAG.with_name(name)
        assert barrier.mark(host.durable(), paths.IMAGE_DATA / place.name)
    assert barrier.mark(host.durable(), paths.IMAGE_DATA / "none") is None
    for path in (None, "..", paths.IMAGE_DATA, paths.IMAGE_DATA / ".."):
        with pytest.raises(HookFailed, match="names no file right in"):
            barrier.mark(host.durable(), path)


def test_a_flag_with_the_old_inode_number_is_another_one(host):
    """The kernel gives a number again at once; the time it changed is then another."""
    real, times = host.fs_stat_at, []

    def fs_stat_at(at, name):
        found = real(at, name)
        if name != FLAG.name:
            return found
        times.append(len(times))
        return types.SimpleNamespace(st_ino=7, st_ctime_ns=times[-1])

    host.fs_stat_at = fs_stat_at
    _, said = run(not_well(host))
    assert stays(host, said) and "was turned on anew" in said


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


# The database.


BREAKS = {
    "migrate": lambda host: new_fails(host, "migrate"),
    "collectstatic": lambda host: new_fails(host, "collectstatic"),
    "the site": lambda host: host.curl.defaults.update({PAGE: scripted(code=b"503")}),
    "its health": not_well,
}


@pytest.mark.parametrize("what", BREAKS)
def test_an_update_that_fails_after_its_migration_goes_back_whole(host, what):
    BREAKS[what](host)
    status, said = run(host)
    assert status != 0 and was_put_back(host) and host.podman.flag is None, said
    assert host.read(preflight.DATABASE) == of(ONE)
    told = said[said.index("Sync 1.0.0 runs again") :]
    assert "What Sync wrote after that is gone" in told and "What failed: " in told
    assert json.loads(host.read(paths.STATE))["failed"]["release"] == TWO.tag
    # Nothing is left of it but the copy, which the next update removes.
    assert host.stat(paths.RESTORING) is None
    assert host.read(paths.SNAPSHOT) == of(ONE)
    made = [(each[3][0], each[1]) for each in host.podman.started if each[3]]
    after = made[made.index(("restore", ONE.image)) :]
    assert [name for name, _ in after][:3] == ["restore", "migrate", "collectstatic"]
    assert {image for _, image in after} == {ONE.image}


def test_a_flag_that_stays_up_makes_it_go_back_too(host, monkeypatch):
    """``resume`` fails only then. Its own calls fail here, not the old release's."""
    real, left = host.podman._maintenance, [1, 1]

    def answer(action, *reason):
        if action == "off" and left:
            return Outcome(left.pop(), b"no\n")
        return real(action, *reason)

    host.podman._maintenance = answer
    status, said = run(host)
    assert status != 0 and was_put_back(host) and host.podman.flag is None, said


@pytest.mark.parametrize("how", [lambda host: silent(host, 1), crashes, down])
def test_a_new_release_that_gives_no_answer_goes_back(host, monkeypatch, how):
    """Its flag was up all the time, which needs no Sync that runs."""
    back_after(host, monkeypatch, how)
    assert was_put_back(host) and host.read(preflight.DATABASE) == of(ONE)


def test_the_database_goes_back_while_sync_is_held_and_before_its_files(host):
    real, seen = host.podman.answers["restore"], []

    def restore(options, words):
        new = b"# of TWO" in host.read(paths.CADDYFILE)
        seen.append((state.held(host.durable()), running(host) & BOTH, new))
        return real(options, words)

    host.podman.answers["restore"] = restore
    run(not_well(host))
    assert seen == [(True, set(), True)] and was_put_back(host)


def test_the_way_back_is_on_the_disk_before_the_database_goes_back(host, monkeypatch):
    real, flushed = change.way_back, []

    def noted(context):
        asked = [each[3][:1] for each in host.podman.started]
        flushed.append(("restore",) in asked)
        real(context)

    monkeypatch.setattr(change, "way_back", noted)
    run(not_well(host))
    assert flushed == [False, False]


def named(host, **fields):
    found = json.loads(host.read(paths.SNAPSHOT_FOR))
    host.plant(paths.SNAPSHOT_FOR, json.dumps(found | fields).encode() + b"\n")


WRONG = {
    "no name": lambda host: host.fs_unlink(paths.SNAPSHOT_FOR),
    "a damaged name": lambda host: host.plant(paths.SNAPSHOT_FOR, b"{"),
    "no copy": lambda host: host.fs_unlink(paths.SNAPSHOT),
    "another release": lambda host: named(host, release="sync-v0.0.9"),
    "another image": lambda host: named(host, sync_image=TWO.image),
    "another size": lambda host: named(host, size=511),
    "more at its end": lambda host: host.plant(paths.SNAPSHOT, of(ONE) + b"x"),
    "other content": lambda host: host.plant(paths.SNAPSHOT, of(TWO)),
}


@pytest.mark.parametrize("what", WRONG)
def test_a_copy_that_is_not_the_old_releases_changes_nothing(host, monkeypatch, what):
    """It is read before anything stops, so the new release stays up."""
    real, seen = before.HOOKS["rollback"], []

    def spoilt(*given):
        WRONG[what](host)
        seen.append({path: host.read(path) for path in (preflight.DATABASE, PAGES)})
        host.calls.clear()
        real(*given)

    monkeypatch.setitem(before.HOOKS, "rollback", spoilt)
    status, said = run(not_well(host))
    assert status != 0 and together(host) == "new" and host.podman.flag == OURS
    assert not [each for each in host.calls if each.argv[-2:-1] == ("stop",)]
    assert seen == [{path: host.read(path) for path in (preflight.DATABASE, PAGES)}]
    assert "Sync 1.0.0 could not be brought back" in said and "--resume" in said
    # What names the copy also says which flag was up.
    known = "name" not in what
    assert ("Sync 2.0.0 was started, in maintenance mode" in said) is known
    assert ("Sync 2.0.0 was started, and its jobs may have begun" in said) is not known
    assert "stays stopped" not in said


def test_a_key_that_the_old_release_does_not_know_stops_nothing(host, monkeypatch):
    """Somebody wrote it for the new one, which stays up."""
    real = host.podman.answers["bootstrap"]

    def answer(options, words):
        if host.podman.started[-1][1] == ONE.image:
            return Outcome(hostfiles.REFUSED, b"sync.yaml: new_key is unknown\n")
        return real(options, words)

    said = back_after(
        host, monkeypatch, lambda host: host.podman.answers.update(bootstrap=answer)
    )
    assert together(host) == "new" and host.read(preflight.DATABASE) == of(TWO)
    assert "new_key is unknown" in said and "--resume" in said
    assert "Sync 2.0.0 was started, in maintenance mode" in said


@pytest.mark.parametrize("name", ["restore", "migrate", "collectstatic"])
def test_a_command_of_the_old_release_that_fails_leaves_sync_held(host, name):
    """What it was at may be half done. Going on with the new release puts it right."""
    real = host.podman.answers[name]

    def answer(options, words):
        if host.podman.started[-1][1] != ONE.image:
            return real(options, words)

        def half(*_):
            if name == "restore":
                host.plant(preflight.DATABASE, of(ONE)[:300] + of(TWO)[300:])

        return Outcome(1, b"CommandError: it is broken\n", acts=half)

    host.podman.answers[name] = answer
    status, said = run(not_well(host))
    assert status != 0 and together(host) == "held" and "it is broken" in said
    assert "Sync stays stopped. Do not start it" in said and "--resume" in said
    assert host.stat(paths.RESTORING) is None and host.read(paths.SNAPSHOT) == of(ONE)
    host.podman.healthy["config_upgrades"] = "ok"
    assert run(host, engine.RESUME)[0] == 0 and updated(host)


def test_what_is_not_a_restores_own_stops_it(host):
    real, other = before.HOOKS["rollback"], paths.RESTORING / "mine"

    def rollback(*given):
        host.plant_dir(paths.RESTORING, mode=0o750)
        host.plant(other, b"mine")
        real(*given)

    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(before.HOOKS, "rollback", rollback)
        _, said = run(not_well(host))
    assert together(host) == "held" and host.read(other) == b"mine"
    assert "holds mine" in said and "--resume" in said


def test_a_disk_that_fills_while_the_copy_is_staged_leaves_no_part_of_it(
    host, monkeypatch
):
    def full(store, source, limit):
        host.plant_dir(paths.RESTORING, mode=0o750)
        host.plant(paths.RESTORE_COPY, b"half")
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(copies, "stage_restore", full)
    _, said = run(not_well(host))
    assert together(host) == "held" and "No space left" in said
    assert host.stat(paths.RESTORING) is None


def test_a_staged_copy_that_cannot_go_is_only_said(host, monkeypatch):
    """Going back is worth more, and the next update removes it."""
    real = copies.clear_restoring

    def fails_then(store):
        if host.stat(paths.RESTORE_COPY):
            raise OSError(errno.EIO, "Input/output error")
        real(store)

    monkeypatch.setattr(copies, "clear_restoring", fails_then)
    _, said = run(not_well(host))
    assert was_put_back(host) and "Going back goes on without that" in said
    assert host.stat(paths.RESTORE_COPY)
    monkeypatch.undo()
    for record in ({"failed": True, "migrations": "partial"}, None):
        host.plant_dir(paths.RESTORING, mode=0o750)
        host.plant(paths.RESTORE_COPY, b"half")
        snapshot.prune(Hook(host, record))
        assert host.stat(paths.RESTORING) is None


def test_the_copys_limit_follows_its_size(host, monkeypatch):
    seen, real = [], copies.stage_restore
    monkeypatch.setattr(
        copies, "stage_restore", lambda *given: (seen.append(given[2]), real(*given))
    )
    run(not_well(host))
    assert seen == [pytest.approx(300, abs=1)]


@pytest.mark.parametrize("how", ["before", "after", "signal", "fails"])
def test_going_back_with_the_database_cut_at_any_call(host, tmp_path, how):
    """From ``rollback`` on: ``test_change.py`` has those before it."""
    whole = not_well(again(host, tmp_path))
    marks = marked(whole)
    ends = set()
    for at in range(marks[0][0], len(whole.calls)):
        made = not_well(again(host, tmp_path))
        made.at, made.how = at, how
        said = ""
        with contextlib.suppress(Killed):
            _, said = run(made)
        ends.add(together(made))
        ended_well(made, said, tmp_path, at)
    assert ends >= {"old", "held", "new"}


def marked(whole):
    """Run ``whole``, and give where ``rollback`` began and ended: the numbers of its
    calls, and of its operations."""
    marks, real = [], before.HOOKS["rollback"]

    def noted(*given):
        marks.append((len(whole.calls), len(whole.operations)))
        real(*given)
        marks.append((len(whole.calls), len(whole.operations)))

    with pytest.MonkeyPatch.context() as patched:
        patched.setitem(before.HOOKS, "rollback", noted)
        run(whole)
    return marks


def ended_well(made, said, tmp_path, at):
    """That what a cut in going back left is right, or ends right by what the log says,
    here or in the next run: ``--record-running`` for an old Sync that is back, and
    ``--resume`` for the rest."""
    record = json.loads(made.read(paths.CHANGING) or b"{}")
    if not record:
        assert was_put_back(made), at
        return
    assert record["migrations"] != "none", at
    after = again(made, tmp_path)
    if not record["failed"]:
        assert record["stage"] == "change", at
        status, said = run(after)
        assert status != 0 and json.loads(after.read(paths.CHANGING))["failed"], at
        if together(after) == "old":  # Nothing is left to do but to record it.
            assert "Sync 1.0.0 is back" in said and barrier.RECORD_IT in said, at
    elif made.signalled:  # It says so in its next run.
        _, said = run(after)
    after.podman.healthy["config_upgrades"] = "ok"
    if barrier.RECORD_IT in said and "can be started" not in said:
        assert together(after) == "old", at
        after.podman.flag = None
        status, said = run(after, engine.RECORD)
        assert status == 0 and was_put_back(after), (at, said)
        return
    assert "--resume" in said, at
    if state.held(after.durable()) and not made.signalled:
        assert "Sync stays stopped. Do not start it" in said, (at, said)
    status, said = run(after, engine.RESUME)
    assert status == 0 and updated(after), (at, said)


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


def left_by(made, seen, how):
    """The servers that the next run may find: after a ``cut`` what a kill there leaves,
    and what each power cut there may, but none that is like one in ``seen``."""
    if how != "cut":
        return [made.killed()]
    killed = made.killed()
    for names in (killed.root.entries["var"].entries, killed.root.entries["var"].disk):
        names.pop(
            "log", None
        )  # As ``distinct`` does: each line of it is another state.
    servers = list(distinct(made, seen))
    if (found := ("kill", killed.snapshot())) not in seen:
        seen.add(found)
        killed.plant_dir("/var/log")
        servers.append(killed)
    return servers


@pytest.mark.parametrize("how", ["cut", "full disk"])
def test_going_back_with_the_database_cut_at_any_operation(host, tmp_path, how):
    """As below; but what the next run finds is left to a person."""
    whole = not_well(again(host, tmp_path))
    (_, first), (_, last) = marked(whole)
    ends, seen = set(), set()
    for at in range(first, last):
        if whole.operations[at][0].startswith(LOOKS):
            continue
        made, said = not_well(again(host, tmp_path)), ""
        if how == "full disk":
            made.failures[at] = OSError(errno.ENOSPC, "No space left on device")
        else:
            made.cut_at = at
        with contextlib.suppress(PowerCut):
            _, said = run(made)
        for found in left_by(made, seen, how):
            after = like(found, made, tmp_path)
            ends.add(together(after))
            ended_well(after, said, tmp_path, at)
    assert ends >= {"old", "held"} and (len(seen) > 20) is (how == "cut")


@pytest.mark.parametrize("how", ["cut", "full disk"])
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
        for found in left_by(made, seen, how):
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
    assert ends == {"old", "held"} and (len(seen) > 20) is (how == "cut")


# The time.


def test_going_back_has_time_for_every_call_in_it(host, tmp_path, monkeypatch):
    """Each after all the new files are in, with what it may find owed: a unit that is
    not Sync's, a reload, and a network with another subnet. ``rollback`` with the
    largest database too."""
    spent, plan = {}, PLAN.read_text()
    real = {name: before.HOOKS[name] for name in ASKS}

    def measured(name):
        made = again(host, tmp_path)
        made = breaks(made) if name == "undo" else not_well(made)
        made.plant(MINE, b"[Container]\nImage=example.org/mine\n")

        def hook(context, *given):
            made.podman.networks[oneoff.NETWORK] = ["10.89.7.0/24"]
            state.record_pending(made.durable(), ["daemon-reload"])
            begun = len(made.calls)
            # From the record, which has no Caddy image.
            bare = engine.Release(ONE.tag, ONE.version, ONE.image)
            context = dataclasses.replace(context, running=bare)
            real[name](context, *(given if name == "rollback" else ()))
            spent[name] = made.calls[begun:]

        with pytest.MonkeyPatch.context() as patched:
            patched.setitem(before.HOOKS, "rollback", hook)
            run(made)

    sums = {}
    for name in ASKS:
        measured(name)
        # Each one-off is removed too, if its command is cut; and before them the one
        # that the change left.
        made = [each for each in spent[name] if "--rm" in each.argv]
        assert len(made) == {"undo": 3, "rollback": 6}[name]
        sums[name] = longest(spent[name]) + len(made) * SHORT
    # Its own one-off, and the copy read and made once more.
    sums["rollback"] += SHORT + snapshot.READ_LIMIT + snapshot.COPY_LIMIT
    for name, total in sums.items():
        limit = before.LIMITS[name]
        row = rf"\| `{name}` \| [^|]+ \| {total:,.0f} \| {limit:,.0f} \|"
        assert total < limit and re.search(row, plan), (name, total)
