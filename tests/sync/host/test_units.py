"""Sync held, stopped and started (tier L).

Nothing of Sync's runs while the hold is there, through a kill, a power cut and
a reboot, until a run ends the work (R-DUR-4, 6, 16, 17, R-PROC-20); every
container unit that is installed is stopped and started; what a held host is
told ends in a command that helps (R-REF-13); and the limits of the hooks that
start Sync hold every call in them.
"""

import errno
import json
import re
from pathlib import Path

import pytest

from parishkit.hosttools import hooks, questions, statefiles
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Interrupted
from parishkit.sync.host import calls, hostfiles, oneoff, paths, release, state, units

from .fakepodman import Outcome
from .fakesystemctl import NEW_SUBNET
from .synchost import SyncHost

ROOT = Path(__file__).resolve().parents[3]
SHIPPED = ROOT / "deploy/sync/host"
RUN_ID = "00000000000000a1"
IMAGE = f"{release.SYNC_REPOSITORY}@sha256:" + "a" * 64
NEXT = f"{release.SYNC_REPOSITORY}@sha256:" + "c" * 64
CADDY = (ROOT / "deploy/sync/caddy-image").read_text().strip()
ONE = hooks.Release("sync-v1.0.0", "1.0.0", IMAGE, {hostfiles.CADDY: CADDY})
TWO = hooks.Release("sync-v1.1.0", "1.1.0", NEXT, {hostfiles.CADDY: CADDY})
CONTAINERS = sorted(path.name for path in SHIPPED.glob("*.container"))
SYNC, FRONT = "parishkit-sync.service", "parishkit-sync-caddy.service"
NETWORK = "parishkit-sync-network.service"
PAIR = {SYNC, FRONT}
MINE = paths.QUADLET_DIR / "parishkit-sync-mine.container"
ANSWERS = b'{"format": 1, "answers": {}}\n'
YAML = b"trusted_proxies: [10.89.0.0/24]\n"


def files(target=ONE):
    """The host files of ``target``, filled in."""
    shipped = {path.name: path.read_bytes() for path in SHIPPED.iterdir()}
    shipped["Caddyfile"] = (ROOT / "deploy/sync/Caddyfile").read_bytes()
    shipped["parishkit-sync"] = b"#!/bin/sh\n"
    return hostfiles.filled(shipped, target, "sync.parish.example")


def put(host, target):
    """The host files of ``target``, as ``hostfiles`` leaves them."""
    made = files(target)
    for file in made:
        host.plant(file.path, file.data, mode=file.mode)
    record = {"files": {str(f.path): [f.sha256] for f in made}, "subnets": []}
    host.plant(paths.HOST_FILES, json.dumps(record).encode() + b"\n")


def installed(target=ONE, kind=SyncHost, recorded=True):
    """A host with ``target`` installed and running."""
    host = kind()
    for where in paths.OWN_DIRS[:-1]:
        host.plant_dir(where)
    host.plant_dir(paths.FILES.status_dir, 0o750, gid=paths.ACCOUNT_ID)
    put(host, target)
    host.plant(paths.SYNC_YAML, YAML)
    fields = {"release": ONE.tag, "version": ONE.version, "sync_image": ONE.image}
    if recorded:
        host.plant(paths.STATE, json.dumps(fields).encode() + b"\n")
        host.plant(paths.FILES.answers, ANSWERS)
    host.podman.images |= {IMAGE, NEXT, CADDY}
    host.systemctl.boot()
    return host


class Hook:
    """What a hook is given of its ``Context``: here, its run, store and note."""

    def __init__(self, host):
        self.store, self.run, self.notes = host.durable(), host.run, []
        self.note = self.notes.append


def running(host):
    """The containers of Sync's units that run, one-offs aside."""
    return {name for name, made in host.podman.containers.items() if made.running}


@pytest.fixture
def host():
    return installed()


# Stopping.


def test_sync_is_held_and_then_stopped_and_stays_so(host):
    assert running(host) == {"parishkit-sync", "parishkit-sync-caddy"}
    units.hold_and_stop(Hook(host))
    assert state.held(host.durable()) and running(host) == set()
    made = [call.argv[-2:] for call in host.calls]
    assert [argv[0] for argv in made][2] == "stop" and len(made) == 4
    # The hold is on the disk before systemd is asked to stop anything.
    for found in host.reboots():
        found.systemctl.boot()
        assert running(found) == set()
    # Again, as a run that goes on does: written anew, and flushed (R-DUR-4).
    count = len(host.operations)
    units.hold_and_stop(Hook(host))
    assert ("fs_flush", paths.STATE_DIR) in host.operations[count:]


def test_before_any_unit_is_there_only_the_hold_is_placed():
    host = SyncHost()
    for where in paths.OWN_DIRS:
        host.plant_dir(where)
    units.hold_and_stop(Hook(host))
    assert state.held(host.durable()) and host.calls == []


def test_a_job_of_systemds_is_waited_for_before_anything_changes(host):
    host.systemctl.jobs = [(7, SYNC, "start", "running")]
    with pytest.raises(HookFailed, match=f"{SYNC} still had a job of .* within 60 s"):
        units.hold_and_stop(Hook(host))
    assert not state.held(host.durable()) and running(host)


def test_going_back_ends_a_start_that_still_runs(host):
    # Sync is unhealthy, which ends the wait, while Caddy's start job goes on, for
    # up to 300 s: longer than the wait for jobs.
    host.systemctl.active.discard(FRONT)
    host.podman.containers.pop("parishkit-sync-caddy")
    host.systemctl.jobs = [(7, FRONT, "start", "running")]
    with pytest.raises(HookFailed, match="still had a job"):
        units.hold_and_stop(Hook(host))
    units.hold_and_stop(Hook(host), going_back=True)
    assert state.held(host.durable()) and running(host) == set()
    assert host.systemctl.jobs == []


def test_a_crash_loop_ends_with_the_stop_not_with_the_hold(host):
    host.systemctl.crash(SYNC, comes_back=False)
    state.place_hold(host.durable())
    assert SYNC in host.systemctl.looping
    units.hold_and_stop(Hook(host))
    assert host.systemctl.looping == set() and running(host) == set()


def test_a_unit_that_does_not_stop_fails_and_sync_stays_held(host):
    host.systemctl.stubborn = {SYNC}
    with pytest.raises(HookFailed, match=f"^{SYNC} did not stop within 90 s") as no:
        units.hold_and_stop(Hook(host))
    assert state.held(host.durable())
    assert no.value.advice == f"Run the installer of {ONE.tag} again."
    assert "does not name" not in str(no.value)


def test_a_unit_that_is_not_syncs_is_stopped_too_and_named_if_it_does_not(host):
    host.plant(MINE, b"[Container]\nImage=example.org/mine\n")
    host.systemctl.boot()
    units.hold_and_stop(Hook(host))
    assert running(host) == set()
    host.systemctl.boot()
    # It has no condition, so nothing holds it at a boot.
    assert running(host) == {"parishkit-sync-mine"}
    host.systemctl.stubborn = {"parishkit-sync-mine.service"}
    with pytest.raises(HookFailed) as no:
        units.hold_and_stop(Hook(host))
    said = str(no.value)
    assert said.startswith("parishkit-sync-mine.service did not stop within 90 s")
    assert "record does not name parishkit-sync-mine.service, but something" in said
    assert "may use Sync's data" in said


@pytest.mark.parametrize("left", [{SYNC}, PAIR])
def test_a_container_that_outlives_its_service_is_not_down(host, left):
    host.systemctl.active -= left
    host.systemctl.stubborn = left
    before = host.snapshot()
    words = f"{SYNC} is down, but its container did not go within 60 s"
    with pytest.raises(HookFailed, match=words) as no:
        units.hold_and_stop(Hook(host))
    # Neither the hold nor a stop comes before that, so nothing has changed.
    assert host.snapshot() == before and not state.held(host.durable())
    assert not [call for call in host.calls if call.argv[-2] == "stop"]
    # Going back, Sync must not start again: held first, and then the same.
    with pytest.raises(HookFailed, match=f"{SYNC} did not stop within 90 s") as back:
        units.hold_and_stop(Hook(host), going_back=True)
    assert state.held(host.durable())
    assert "sudo podman rm --force parishkit-sync" in str(back.value)
    advice = str(no.value).partition("is still there. Remove it: ")[2]
    each = advice.partition(". ")[0].removesuffix(".").split(" && ")
    names = [name.removesuffix(".service") for name in left]
    assert sorted(each) == sorted(f"sudo podman rm --force {name}" for name in names)


def test_a_container_of_a_unit_that_is_not_syncs_is_looked_for_too(host):
    host.plant(MINE, b"[Container]\nImage=example.org/mine\n")
    host.systemctl.boot()
    host.systemctl.active.discard("parishkit-sync-mine.service")
    with pytest.raises(HookFailed, match="podman rm --force parishkit-sync-mine"):
        units.hold_and_stop(Hook(host))
    assert not state.held(host.durable()) and host.systemctl.active >= PAIR


def test_a_service_that_is_up_is_not_to_lose_its_container(host):
    host.systemctl.stubborn = {SYNC}
    with pytest.raises(HookFailed) as no:
        units.hold_and_stop(Hook(host))
    assert "podman rm" not in str(no.value)


def test_a_unit_that_systemd_never_read_is_down(host):
    # A run cut after it wrote the units, and before it had systemd read them.
    host.systemctl.active, host.systemctl.loaded = set(), {}
    host.podman.containers.clear()
    units.hold_and_stop(Hook(host))
    assert state.held(host.durable())


def test_a_hold_that_is_a_directory_is_refused(host):
    host.plant_dir(paths.HOLD)
    with pytest.raises(HookFailed, match="is a directory"):
        units.hold_and_stop(Hook(host))


def test_the_units_directory_that_cannot_be_read_refuses(host):
    there = SyncHost()
    for where in (paths.STATE_DIR, paths.QUADLET_DIR.parent):
        there.plant_dir(where)
    there.plant(paths.QUADLET_DIR, b"")
    with pytest.raises(HookFailed, match="cannot be read, or is no directory"):
        units.hold_and_stop(Hook(there))
    assert there.calls == []


def test_more_units_than_a_call_takes_are_refused(host):
    for number in range(oneoff.MOST_SERVICES):
        name = f"parishkit-sync-{number}.container"
        host.plant(paths.QUADLET_DIR / name, b"[Container]\n")
    with pytest.raises(HookFailed, match="has more than 32 containers"):
        units.hold_and_stop(Hook(host))


# The network.


@pytest.mark.parametrize("there", [True, False])
def test_the_network_is_made_again_if_somebody_removed_it(host, there):
    if there:
        host.podman.networks[oneoff.NETWORK] = ["10.89.0.0/24"]
    units.hold_and_stop(Hook(host))
    # systemd still calls its service active, so a start would do nothing.
    assert NETWORK in host.systemctl.active
    units.network(Hook(host))
    subnet = "10.89.0.0/24" if there else NEW_SUBNET
    assert host.podman.networks[oneoff.NETWORK] == [subnet]
    assert running(host) == set() and state.held(host.durable())


def test_the_network_is_left_alone_without_the_hold_or_beside_a_running_sync(host):
    with pytest.raises(HookFailed, match="Sync is not held"):
        units.network(Hook(host))
    assert host.calls == []
    state.place_hold(host.durable())
    with pytest.raises(HookFailed, match="did not stop"):
        units.network(Hook(host))
    assert not [call for call in host.calls if "restart" in call.argv]


@pytest.mark.parametrize("fails", ["--no-block", "daemon-reload"])
def test_a_network_that_does_not_start_fails_with_what_to_do(host, fails):
    units.hold_and_stop(Hook(host))
    state.record_pending(host.durable(), ["daemon-reload"])
    host.systemctl.scripted[fails] = [Outcome(1, b"no")]
    with pytest.raises(HookFailed, match="systemctl exited with status 1: no") as no:
        units.network(Hook(host))
    assert no.value.advice == f"Run the installer of {ONE.tag} again."


def test_a_network_that_does_not_come_up_fails(host):
    # systemctl does not wait, so its own status says nothing of that.
    units.hold_and_stop(Hook(host))
    host.systemctl.broken = {NETWORK}
    with pytest.raises(HookFailed, match=f"{NETWORK} did not start"):
        units.network(Hook(host))


# Starting.


def started(host):
    """Have a held host's Sync running, as the hooks that start it do."""
    hook = Hook(host)
    units.network(hook)
    units.start(hook)
    return hook.notes


def test_sync_starts_once_healthy_with_nothing_left_owed(host):
    units.hold_and_stop(Hook(host))
    put(host, TWO)
    state.record_pending(host.durable(), state.PENDING_ITEMS)
    host.systemctl.started.clear()
    notes = started(host)
    assert {made.image for made in host.podman.containers.values()} == {NEXT, CADDY}
    assert not state.held(host.durable())
    assert state.read_pending(host.durable()) == ()
    assert sorted(host.systemctl.started) == sorted(PAIR)
    assert len(notes) == 1 and "for at most 16 minutes" in notes[0]


def test_the_directory_that_sync_mounts_is_there_before_it_starts(host):
    """Without it the container does not start. One that is there stays as it is,
    unless Sync might not read in it, as after a power cut that left it half made.
    """
    there = paths.FILES.status_dir
    del host._lookup(there.parent).entries[there.name]
    units.hold_and_stop(Hook(host))
    started(host)
    assert host.stat(there) == ("dir", 0o750, 0, paths.ACCOUNT_ID)
    for mode, uid, gid in (
        (0o750, 0, paths.ACCOUNT_ID),
        (0o700, 0, paths.ACCOUNT_ID),
        (0o755, 0, paths.ACCOUNT_ID),
        (0o750, 0, 0),
        (0o750, paths.ACCOUNT_ID, paths.ACCOUNT_ID),
    ):
        node = host._lookup(there)
        node.mode, node.uid, node.gid = mode, uid, gid
        host.plant(paths.FILES.status, b"{}")
        units.hold_and_stop(Hook(host))
        notes = started(host)
        assert host.stat(there) == ("dir", 0o750, 0, paths.ACCOUNT_ID)
        as_made = (mode, uid, gid) == (0o750, 0, paths.ACCOUNT_ID)
        assert bool(host.stat(paths.FILES.status)) is as_made
        assert any("made anew" in note for note in notes) is not as_made


@pytest.mark.parametrize("kind", ["link", "file"])
def test_what_is_no_directory_at_its_name_is_replaced(host, kind):
    """Though its owner, group and mode are right. What a link leads to stays."""
    there = paths.FILES.status_dir
    elsewhere, entries = there.with_name("mine"), host._lookup(there.parent).entries
    del entries[there.name]
    host.plant_dir(elsewhere, 0o750, gid=paths.ACCOUNT_ID)
    host.plant(elsewhere / "kept", b"mine")
    if kind == "link":
        host.plant_link(there, elsewhere)
        entries[there.name].mode, entries[there.name].gid = 0o750, paths.ACCOUNT_ID
    else:
        host.plant(there, b"", 0o750, gid=paths.ACCOUNT_ID)
    units.hold_and_stop(Hook(host))
    notes = started(host)
    assert host.stat(there) == ("dir", 0o750, 0, paths.ACCOUNT_ID)
    assert host.read(elsewhere / "kept") == b"mine"
    assert any("writes the file again, but how the last" in note for note in notes)


def test_that_directory_outlives_a_power_cut_though_a_killed_run_made_it(host):
    there = paths.FILES.status_dir
    parent = host._lookup(there.parent)
    del parent.entries[there.name], parent.disk[there.name]
    host.fs_mkdir(there, 0o750, 0, paths.ACCOUNT_ID)  # Seen, and not on the disk yet.
    units.hold_and_stop(Hook(host))
    started(host)
    for found in host.reboots():
        assert found.stat(there) == ("dir", 0o750, 0, paths.ACCOUNT_ID)


def test_that_directory_is_made_before_the_hold_is_lifted(host, monkeypatch):
    """A container that is started between the two would not come up."""
    there, held = paths.FILES.status_dir, []
    real = type(host).fs_mkdir

    def mkdir(self, path, *given):
        if path == there:
            held.append(state.held(host.durable()))
        return real(self, path, *given)

    del host._lookup(there.parent).entries[there.name]
    units.hold_and_stop(Hook(host))
    monkeypatch.setattr(type(host), "fs_mkdir", mkdir)
    started(host)
    assert held == [True] and not state.held(host.durable())


def test_sync_stays_held_if_that_directory_cannot_be_made(host, monkeypatch):
    def full(*_, **__):
        raise OSError(errno.ENOSPC, "No space left on device")

    there = paths.FILES.status_dir
    del host._lookup(there.parent).entries[there.name]
    units.hold_and_stop(Hook(host))
    monkeypatch.setattr(type(host), "fs_mkdir", full)
    with pytest.raises(HookFailed, match="Sync stays held: .*No space left"):
        started(host)
    assert state.held(host.durable()) and not running(host)


def test_every_installed_container_unit_is_started_not_the_pair_by_name(host):
    more = paths.QUADLET_DIR / "parishkit-sync-jobs.container"
    host.plant(more, b"[Container]\nImage=" + IMAGE.encode() + b"\n")
    record = json.loads(host.read(paths.HOST_FILES))
    record["files"][str(more)] = ["0" * 64]
    host.plant(paths.HOST_FILES, json.dumps(record).encode() + b"\n")
    state.record_pending(host.durable(), ["daemon-reload"])
    units.hold_and_stop(Hook(host))
    started(host)
    assert "parishkit-sync-jobs" in running(host)
    # And it must be healthy, as the pair must.
    units.hold_and_stop(Hook(host))
    host.systemctl.health["parishkit-sync-jobs.service"] = "unhealthy"
    with pytest.raises(HookFailed, match="parishkit-sync-jobs.service is not healthy"):
        started(host)


def test_a_good_release_starts_though_the_last_one_was_in_a_crash_loop(host):
    # systemd keeps its count of restarts when a stop ends the loop, and through
    # the next start: it is no failure of this start's.
    for _ in range(3):
        host.systemctl.crash(SYNC, comes_back=False)
    units.hold_and_stop(Hook(host))
    assert host.systemctl.restarts == {SYNC: 3}
    put(host, TWO)
    state.record_pending(host.durable(), ["daemon-reload"])
    started(host)
    # Reset before the start, not after: a real start may fail at once, and that
    # restart must count.
    verbs = [call.argv[-2] for call in host.calls]
    assert verbs.index("reset-failed") < verbs.index("start")
    assert NEXT in {made.image for made in host.podman.containers.values()}


def test_a_sync_that_crashed_once_and_runs_well_is_healthy(host):
    # As ``barrier_off`` starts it: it runs, so the start does nothing.
    host.systemctl.crash(SYNC)
    host.systemctl.started.clear()
    units.start(Hook(host))
    assert host.systemctl.started == []
    assert state.read_pending(host.durable()) == ()


def test_a_reset_that_fails_changes_nothing(host):
    # systemd does not know a unit that it has not read since it was installed.
    host.plant(MINE, b"[Container]\nImage=example.org/mine\n")
    units.hold_and_stop(Hook(host))
    notes = started(host)
    assert running(host) == {"parishkit-sync", "parishkit-sync-caddy"}
    assert notes[-1].startswith("parishkit-sync-mine.service is not active")


def test_a_unit_that_is_not_syncs_cannot_fail_the_start(host):
    host.plant(MINE, b"[Container]\nImage=example.org/mine\n")
    units.hold_and_stop(Hook(host))
    state.record_pending(host.durable(), ["daemon-reload"])
    host.systemctl.broken = {"parishkit-sync-mine.service"}
    notes = started(host)
    assert notes[-1].startswith("parishkit-sync-mine.service is not active. It is not")
    assert state.read_pending(host.durable()) == ()
    host.systemctl.broken = set()
    units.hold_and_stop(Hook(host))
    assert len(started(host)) == 1 and "parishkit-sync-mine" in running(host)


@pytest.mark.parametrize(
    ("trouble", "words"),
    [
        ({"broken": {SYNC}}, f"{SYNC} did not start"),
        ({"health": {SYNC: "unhealthy"}}, f"{SYNC} is not healthy: unhealthy"),
        (
            {"health": {FRONT: "starting"}},
            f"^{FRONT} was not up and healthy within 930 s",
        ),
    ],
)
def test_a_sync_that_is_not_healthy_fails_and_the_restart_is_still_owed(
    host, trouble, words
):
    # Never the start's own status (R-DUR-17).
    units.hold_and_stop(Hook(host))
    for name, value in trouble.items():
        setattr(host.systemctl, name, value)
    with pytest.raises(HookFailed, match=words) as no:
        started(host)
    assert state.read_pending(host.durable()) == ("restart",)
    assert no.value.advice == f"Run the installer of {ONE.tag} again."


def test_a_damaged_record_of_files_does_not_make_syncs_own_units_strange(host):
    host.plant(paths.HOST_FILES, b"")
    units.hold_and_stop(Hook(host))
    host.systemctl.broken = {FRONT}
    with pytest.raises(HookFailed, match=f"{FRONT} did not start"):
        started(host)


def test_a_host_without_one_of_the_pair_is_not_started(host):
    units.hold_and_stop(Hook(host))
    host.fs_unlink(paths.QUADLET_DIR / "parishkit-sync-caddy.container")
    with pytest.raises(HookFailed, match="caddy.container is not installed"):
        units.start(Hook(host))
    assert state.held(host.durable())


def flushes(host):
    """The paths flushed just before the hold was last removed."""
    done = host.operations
    (*_, lifted) = [at for at, op in enumerate(done) if op == ("fs_unlink", paths.HOLD)]
    return {op[1] for op in done[:lifted] if op[0] == "fs_flush"}


def test_what_a_boot_will_run_is_flushed_before_the_hold_goes(host):
    # R-DUR-6, with what says which release it is (R-DUR-25).
    units.hold_and_stop(Hook(host))
    host.plant(paths.CHANGING, CUT)
    # A later release's unit, which only the record of what it installed names.
    more = paths.QUADLET_DIR / "parishkit-sync-jobs.container"
    host.plant(more, b"[Container]\nImage=" + IMAGE.encode() + b"\n")
    known = json.loads(host.read(paths.HOST_FILES))
    known["files"][str(more)] = ["0" * 64]
    host.plant(paths.HOST_FILES, json.dumps(known).encode() + b"\n")
    state.record_pending(host.durable(), ["daemon-reload"])
    host.operations.clear()
    started(host)
    needed = {more, paths.CHANGING, paths.STATE, paths.CADDYFILE, paths.SYNC_YAML}
    needed |= {paths.HOST_COMMAND, *paths.UNITS}
    assert needed | {path.parent for path in needed} <= flushes(host)


@pytest.mark.parametrize("missing", [paths.SYNC_YAML, paths.CADDYFILE])
def test_a_file_that_cannot_be_flushed_keeps_sync_held(host, missing):
    units.hold_and_stop(Hook(host))
    host.fs_unlink(missing)
    with pytest.raises(HookFailed, match=f"Sync stays held: Could not flush {missing}"):
        units.start(Hook(host))
    assert state.held(host.durable()) and running(host) == set()


# A cut at each step.


class Cut(BaseException):
    """The run was killed."""


class Killable(SyncHost):
    """A host whose run is killed at the call numbered ``kill_at``, before it
    acts or (``after``) once it has."""

    kill_at, after = None, False

    def run(self, call):
        at, hit = len(self.calls), len(self.calls) == self.kill_at
        if hit and not self.after:
            self.calls.append(call)
            raise Cut(at)
        ended = super().run(call)
        if hit:
            raise Cut(at)
        return ended


def record(**fields):
    """The ``changing`` record of an update from ONE to TWO."""
    made = statefiles.changing_record(RUN_ID, ONE, TWO, "2027-01-01T00:00:00Z")
    made |= {"stage": "change", "migrations": "finished", **fields}
    return json.dumps(made).encode() + b"\n"


CUT, FAILED = record(), record(failed=True)
MARK = {
    "format": 1,
    "answers": {},
    "install": {"id": "0", "began": ONE.tag, "release": ONE.tag},
}


def on_an_update(kind):
    """ONE runs, and an update to TWO has begun."""
    host = installed(kind=kind)
    host.plant(paths.CHANGING, record(stage="barrier", migrations="none"))
    return host


def on_a_first_install(kind):
    """Nothing runs: the files of ONE are in place, and no state.json."""
    host = installed(kind=kind, recorded=False)
    for name in running(host):
        del host.podman.containers[name]
    host.systemctl.active = set()
    state.place_hold(host.durable())
    host.plant(paths.FILES.answers, json.dumps(MARK).encode() + b"\n")
    return host


def work(host, target, changed):
    """A run: Sync is held and stopped, its files and its database are changed
    (``changed`` notes the second), and it is started."""
    hook = Hook(host)
    units.hold_and_stop(hook)
    hostfiles.install(
        *(hook.store, hook.run, files(target)),
        *(lambda services: units.stop(hook, services), hook.note),
    )
    changed.append(target.image)
    units.network(hook)
    units.start(hook)


def check(found, changed):
    """A host after a cut and a boot, or a kill: what runs fits the database, or
    nothing does; and while the work has not ended, the host says so."""
    store = found.durable()
    database = changed[-1]
    images = {
        made.image for name, made in found.podman.containers.items() if made.running
    }
    assert images in (set(), {database, CADDY}), (images, database)
    said = state.unfinished(store)
    if state.held(store) or state.read_pending(store) or images != {database, CADDY}:
        assert said is not None


SCENES = [(on_an_update, TWO), (on_a_first_install, ONE), (installed, ONE)]


def begun(scene, **how):
    """A scene's host, and the releases that its database has been."""
    host = scene(kind=Killable)
    for name, value in how.items():
        setattr(host, name, value)
    return host, [ONE.image]


@pytest.mark.parametrize(("scene", "target"), SCENES)
def test_a_power_cut_leaves_sync_held_or_right_and_the_next_run_ends_it(scene, target):
    # Also after the hold is lifted and before systemd is asked: what is installed
    # then fits the database, on a first install too, so a boot may start it.
    probe, changed = begun(scene)
    planned = len(probe.operations)
    work(probe, target, changed)
    lifted = False
    for index in range(planned, len(probe.operations)):
        host, changed = begun(scene)
        host.cut_at = index
        with pytest.raises(BaseException, match="power was cut"):
            work(host, target, changed)
        for found in host.reboots():
            found.systemctl.boot()
            check(found, changed)
            lifted |= not state.held(found.durable()) and bool(running(found))
            work(found, target, [*changed])
            assert running(found) == {"parishkit-sync", "parishkit-sync-caddy"}
            assert state.read_pending(found.durable()) == ()
    assert lifted


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize(("scene", "target"), SCENES)
def test_a_kill_at_each_call_leaves_sync_held_or_right(scene, target, after):
    probe, changed = begun(scene)
    work(probe, target, changed)
    for index in range(len(probe.calls)):
        host, changed = begun(scene, kill_at=index, after=after)
        with pytest.raises(Cut):
            work(host, target, changed)
        host.kill_at = None
        # The first three calls are the two looks and the stop.
        if state.held(host.durable()) and index > 2:
            assert running(host) == set()
        # A reboot then, or the next run at once.
        for found in host.reboots():
            found.systemctl.boot()
            check(found, changed)
        work(host, target, changed)
        check(host, changed)
        assert running(host) == {"parishkit-sync", "parishkit-sync-caddy"}


def test_a_first_install_cut_as_the_hold_was_lifted_boots_into_its_own_release():
    # No older release exists, and no state.json: the mark says what runs.
    host, changed = begun(on_a_first_install)
    probe, _ = begun(on_a_first_install)
    work(probe, ONE, [])
    start = [at for at, call in enumerate(probe.calls) if "start" in call.argv]
    host.kill_at = start[0]
    with pytest.raises(Cut):
        work(host, ONE, changed)
    store = host.durable()
    assert not state.held(store) and running(host) == set()
    assert state.read_pending(store) == ("restart",)
    (found,) = host.reboots()
    found.systemctl.boot()
    assert {made.image for made in found.podman.containers.values()} == {IMAGE, CADDY}
    assert state.installed_state(found.durable()) is None
    assert state.unfinished(found.durable())[1] == "Run the installer again."


# What a held host is told.


def told(host, *planted):
    """What ``state.unfinished`` says with these files there."""
    for path, content in planted:
        host.plant(path, content)
    return state.unfinished(host.durable())


@pytest.mark.parametrize(
    ("planted", "what", "way"),
    [
        ([(paths.HOLD, b"")], "Sync is held stopped", f"installer of {ONE.tag} again"),
        ([(paths.PENDING, b"")], "still pending", f"installer of {ONE.tag} again"),
        # A record decides, whatever else is there.
        ([(paths.CHANGING, CUT)], "was cut short", f"--now --to {ONE.tag}"),
        (
            [(paths.CHANGING, CUT), (paths.HOLD, b"")],
            "was cut short",
            f"{state.UPDATE} --now --to {ONE.tag}",
        ),
        (
            [(paths.CHANGING, FAILED), (paths.HOLD, b""), (paths.PENDING, b"")],
            "that failed",
            f"{state.UPDATE} --resume",
        ),
    ],
)
def test_what_is_unfinished_names_the_command_that_ends_it(host, planted, what, way):
    said = told(host, *planted)
    assert what in said[0] and way in said[1]


def back(step, to, **fields):
    """``going-back.json`` at ``step``, to the release ``to``."""
    fields = {"format": 1, "step": step, "to_release": to.tag, **fields}
    return paths.GOING_BACK, json.dumps(fields).encode() + b"\n"


@pytest.mark.parametrize(
    ("planted", "what", "way"),
    [
        # Cut before anything was changed but the hold: no installer's work.
        ([back("copied", ONE), (paths.HOLD, b"")], "has not finished", "--go-back"),
        ([back("begun", ONE), (paths.HOLD, b"")], "has not finished", "--go-back"),
        # Of a failed update: state.json has named the older one all along.
        ([back("begun", ONE), (paths.CHANGING, FAILED)], "not finished", "--go-back"),
        (
            [back("ended", ONE), (paths.CHANGING, FAILED)],
            "is not recorded yet",
            "--record-running",
        ),
        # An update that was cut is the updater's to end, before all else.
        ([back("ended", ONE), (paths.CHANGING, CUT)], "was cut short", "--now --to"),
        ([back("begun", ONE), (paths.CHANGING, CUT)], "was cut short", "--now --to"),
        (
            [back("copied", ONE), (paths.HOLD, b""), (paths.CHANGING, CUT)],
            "was cut short",
            "--now --to",
        ),
        # What runs cannot be recorded while it is held.
        ([back("ended", TWO), (paths.HOLD, b"")], "has not finished", "--go-back"),
        ([back("ended", TWO)], "is not recorded yet", "--record-running"),
        (
            [back("ended", ONE), (paths.HOLD, b""), (paths.CHANGING, FAILED)],
            "has not finished",
            "--go-back",
        ),
        ([back("copied", ONE), (paths.CHANGING, FAILED)], "failed", "--resume"),
    ],
)
def test_a_going_back_is_ended_by_the_updater(host, planted, what, way):
    said = told(host, *planted)
    assert what in said[0] and f"{state.UPDATE} {way}" in said[1]


def test_a_going_back_that_is_recorded_leaves_a_held_sync_to_the_installer(host):
    said = told(host, back("ended", ONE), (paths.HOLD, b""))
    assert "Sync is held stopped" in said[0] and "Run the installer" in said[1]


@pytest.mark.parametrize(
    ("content", "why"),
    [
        (b"", "it is empty"),
        (b"{}", "it is cut short"),
        (b"[]\n", "it is not a JSON object"),
        (back("ended", ONE, format=2)[1], "format is not 1"),
        (back("ended", ONE, format=True)[1], "format is not 1"),
        (back("later", ONE)[1], "step is not one of copied, begun, ended"),
        (back([], ONE)[1], "step is not one of copied, begun, ended"),
        (back("ended", ONE, to_release="1.0.0")[1], "to_release is not valid"),
    ],
)
def test_a_damaged_record_of_going_back_is_never_taken_for_none(host, content, why):
    with pytest.raises(state.Refused) as refused:
        told(host, (paths.GOING_BACK, content))
    said = str(refused.value)
    assert f"{paths.GOING_BACK} cannot be used: {why}. " in said
    assert "Do not move or remove" in said and state.HELP in said
    # Who helps gets that very file, and a list of what lies beside it.
    asked = said.partition("Have ready: ")[2]
    assert str(paths.GOING_BACK) in asked and f" {paths.ROLLBACK_DIR} " in asked


def test_a_change_that_finished_is_settled_whatever_its_mark_says(host):
    # Only its record is left: the updater's next run removes it.
    fields = {"release": TWO.tag, "version": TWO.version, "sync_image": TWO.image}
    planted = (paths.STATE, json.dumps(fields).encode() + b"\n")
    said = told(host, planted, (paths.CHANGING, FAILED))
    assert f"--now --to {TWO.tag}" in said[1]
    # Nor was it undone, if Sync went back to what it had updated to.
    assert told(host, back("ended", TWO)) == said


@pytest.mark.parametrize("held", [paths.HOLD, paths.PENDING])
@pytest.mark.parametrize(
    ("answers", "why"),
    [
        (None, "is not there"),
        (b"[]\n", "it is not a JSON object"),
        (b"{}\n", "format is not 1"),
    ],
)
def test_without_its_saved_answers_the_installer_is_not_the_way(
    host, held, answers, why
):
    # It refuses to repair a host without them (``install.Installer.look``).
    if answers is None:
        host.fs_unlink(paths.FILES.answers)
    else:
        host.plant(paths.FILES.answers, answers)
    what, way = told(host, (held, b""))
    assert "has not finished" in what
    assert f"{paths.FILES.answers} " in way and why in way
    assert f"ask for help: {state.HELP}" in way and "put it back" in way
    assert questions.UNCHANGED not in way  # The installer's own words, left out.


def test_a_host_with_nothing_unfinished_is_told_nothing(host):
    assert state.unfinished(host.durable()) is None
    bare = SyncHost()
    bare.plant_dir(paths.STATE_DIR)
    assert state.unfinished(bare.durable()) is None


def test_a_lost_state_while_held_still_says_to_ask_for_help(host):
    host.fs_unlink(paths.STATE)
    with pytest.raises(state.Refused, match="Stop here and ask for help"):
        told(host, (paths.HOLD, b""))
    # A hook that fails there says that, and no installer.
    assert "ask for help" in units.failure(host.durable(), "x").advice


def test_a_hook_that_fails_in_an_update_leaves_the_words_to_the_updater(host):
    host.plant(paths.CHANGING, CUT)
    assert units.failure(host.durable(), "x").advice == ""


def test_no_words_name_a_tool_that_does_not_exist_yet():
    source = Path(state.__file__).read_text() + Path(units.__file__).read_text()
    assert "sync-recover" not in source


def test_a_signal_during_a_wait_goes_on_as_it_is(host):
    hook = Hook(host)

    def run(call):
        raise Interrupted(15)

    hook.run = run
    with pytest.raises(Interrupted):
        units.hold_and_stop(hook)


# The shipped units.


def test_every_shipped_container_unit_is_held_by_the_start_hold():
    # systemd starts none of them while the hold is there, at boot or by a start:
    # every one, also one that a later release adds.
    assert {"parishkit-sync.container", "parishkit-sync-caddy.container"} <= {
        *CONTAINERS
    }
    for name in CONTAINERS:
        lines = (SHIPPED / name).read_text().splitlines()
        section, held = None, []
        for line in lines:
            section = line if line.startswith("[") else section
            if line.startswith("ConditionPathExists"):
                held.append((section, line))
        assert held == [("[Unit]", f"ConditionPathExists=!{paths.HOLD}")], name
        # The waits know a container by its unit's name, and ask for its health.
        assert f"ContainerName={name.removesuffix('.container')}" in lines
        assert any(line.startswith("HealthCmd=") for line in lines), name


# The time limits.


def value(unit, section, key):
    """A number of seconds in a shipped unit."""
    text = (SHIPPED / unit).read_text().split(f"[{section}]")[1]
    found = re.search(rf"^{key}=([0-9]+)s?$", text, re.M)
    return int(found[1])


def test_the_waits_limits_are_the_units_own_values():
    starts = sum(value(name, "Service", "TimeoutStartSec") for name in CONTAINERS)
    verdicts = []
    for name in CONTAINERS:
        keys = ("StartPeriod", "Interval", "Timeout", "Retries")
        begin, every, each, tries = (
            value(name, "Container", f"Health{key}") for key in keys
        )
        verdicts.append(begin + tries * (every + each))
    assert calls.limit("wait healthy") == starts + max(verdicts) == 930
    stops = [value(name, "Service", "TimeoutStopSec") for name in CONTAINERS]
    assert calls.limit("wait down") == sum(stops) == 90
    for name, stop in zip(CONTAINERS, stops, strict=True):
        # Podman kills the container before systemd gives the stop up. Its own
        # limit is 10 s, unless the unit gives another.
        text = (SHIPPED / name).read_text()
        assert int((re.findall(r"--stop-timeout=([0-9]+)", text) or [10])[0]) < stop


def spent(host, work):
    """The most that the calls of ``work`` can take on ``host``, in seconds."""
    begun = len(host.calls)
    work()
    return sum(call.limit + call.grace for call in host.calls[begun:])


def test_each_hook_that_starts_sync_has_time_for_every_call_in_it(host):
    # The calls are counted as they are made, each at its longest, with all that
    # a run may find owed: a unit that is not Sync's, a reload, a new subnet.
    host.plant(MINE, b"[Container]\nImage=example.org/mine\n")
    hook, one_offs = Hook(host), calls.OneOffs(RUN_ID)
    entries = iter(["10.89.0.0/24", NEW_SUBNET])
    host.podman.answers["bootstrap"] = lambda *_: Outcome(
        0, json.dumps({"bootstrap": {"trusted_proxies": [next(entries)]}}).encode()
    )
    record = json.loads(host.read(paths.HOST_FILES)) | {"subnets": ["10.89.0.0/24"]}
    host.plant(paths.HOST_FILES, json.dumps(record).encode() + b"\n")
    host.plant_dir(paths.UPDATE_WORK_DIR, mode=0o700)

    def network():
        units.network(hook)
        assert hostfiles.trusted_proxies(
            *(hook.store, hook.run, one_offs, paths.UPDATE_WORK_DIR, IMAGE),
            hook.note,
        )

    units.hold_and_stop(hook)
    state.record_pending(hook.store, ["daemon-reload"])
    networked = spent(host, network)
    state.record_pending(hook.store, ["daemon-reload"])
    begun = spent(host, lambda: units.start(hook))
    short = oneoff.CALL_LIMIT + oneoff.GRACE
    removals = 2 * short  # Of the two one-offs that read sync.yaml.
    sums = {
        # ``test_barrier.py`` makes those: six, one of which asks for a minute.
        "barrier_off": 5 * short + calls.limit("health again") + oneoff.GRACE + begun,
        "start": networked + removals + begun,
    }
    assert sums == SUMS
    for name, total in sums.items():
        assert total < units.LIMITS[name], name
    plan = (ROOT / "docs/specs/sync/deployment/tasks.md").read_text()
    for name, total in sums.items():
        row = rf"\| `{name}` \| [^|]+ \| {total:,.0f} \| {units.LIMITS[name]:,.0f} \|"
        assert re.search(row, plan), (name, total)


SUMS = {"barrier_off": 1705, "start": 1880}
