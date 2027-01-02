"""Going back with the database, and when it may not (tier L).

As in ``test_back.py``, which has going back with the files alone.
"""

import contextlib
import errno
import json
import types

import pytest
from hosttools.fakecurl import scripted
from hosttools.fakefs import PowerCut

from parishkit.hosttools import engine
from parishkit.hosttools.hooks import HookFailed
from parishkit.sync.host import backup as copies
from parishkit.sync.host import (
    barrier,
    before,
    change,
    hostfiles,
    paths,
    preflight,
    snapshot,
    state,
    units,
)

from .fakepodman import Outcome
from .test_back import LOOKS, left_by, new_fails, not_well, was_put_back
from .test_barrier import OURS, Hook, down, silent
from .test_change import (
    FLAG,
    PAGE,
    PAGES,
    again,
    like,
    of,
    run,
    together,
    updated,
    updating,
)
from .test_hostfiles import ONE, TWO
from .test_install_setup import BOTH, Killed, running


@pytest.fixture
def host(tmp_path, monkeypatch):
    return updating(tmp_path, monkeypatch)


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
    assert not put_back(host)
    assert "Sync 2.0.0 stays, as its jobs may have begun" in said
    assert "no job of its starts" not in said and "stays stopped" not in said
    assert "--record-running" in said and "--resume" in said
    told = said[said.index("Sync 2.0.0 stays") :]
    assert "What failed: " in told and "an upgrade of Sync's settings failed" in told
    return True


def put_back(host):
    """The one-offs that wrote a copy over the database: not those that looked."""
    asked = [each[3] for each in host.podman.started]
    return [each for each in asked if each[0] == "restore" and len(each) == 2]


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
    assert "a job of its that had begun by then may have been cut off" in said
    if starts:
        assert "It was stopped by then and started again" in said
        assert stays(host, said) and running(host) >= BOTH
        return
    assert together(host) == "held" and "did not start again: it did not" in said
    assert "Sync stays stopped. Do not start it" in said
    monkeypatch.setattr(units, "start", start)
    monkeypatch.setattr(units, "hold_and_stop", real)
    host.podman.healthy["config_upgrades"] = "ok"
    assert run(host, engine.RESUME)[0] == 0 and updated(host)


@pytest.mark.parametrize("when", ["before it is read", "once it is down"])
def test_a_release_that_never_started_is_not_started_by_going_back(
    host, monkeypatch, when
):
    """Its database may be half migrated, whatever became of the flag. And no job of
    its can have begun."""
    name, owner = ("checked", snapshot) if "read" in when else ("hold_and_stop", units)
    real = getattr(owner, name)

    def then(context, **how):
        found = real(context, **how)
        if name == "checked" or how:
            lowered(host)
        return found

    monkeypatch.setattr(owner, name, then)
    _, said = run(new_fails(host, "migrate"))
    assert together(host) == "held" and host.read(preflight.DATABASE) == of(TWO)
    assert "Sync stays stopped. Do not start it" in said and "--resume" in said
    told = said[said.index("Nothing goes back: ") :]
    assert "Sync 2.0.0 never started" in told and "What failed: " in told
    assert "may have begun" not in told and "--record-running" not in told
    assert "may have run" not in told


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
    assert "its audit records" in told
    assert json.loads(host.read(paths.STATE))["failed"]["release"] == TWO.tag
    # Nothing is left of it but the copy, which the next update removes.
    assert host.stat(paths.RESTORING) is None
    assert host.read(paths.SNAPSHOT) == of(ONE)
    made = [(each[3][0], each[1]) for each in host.podman.started if each[3]]
    # The first one only looked, before anything was changed.
    looked = made.index(("restore", ONE.image))
    after = made[made.index(("restore", ONE.image), looked + 1) :]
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
        if "--check" in words:
            return real(options, words)
        new = b"# of TWO" in host.read(paths.CADDYFILE)
        seen.append((state.held(host.durable()), running(host) & BOTH, new))
        return real(options, words)

    host.podman.answers["restore"] = restore
    run(not_well(host))
    assert seen == [(True, set(), True)] and was_put_back(host)


def test_the_way_back_is_on_the_disk_before_the_database_goes_back(host, monkeypatch):
    real, flushed = change.way_back, []

    def noted(context):
        flushed.append(bool(put_back(host)))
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
        if host.podman.started[-1][1] != ONE.image or "--check" in words:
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
    # A database whose file is damaged may stop the new release too.
    assert (f"{paths.SNAPSHOT} is a whole copy" in said) is (name == "restore")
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
