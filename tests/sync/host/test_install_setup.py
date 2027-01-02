"""The installer's ``fetch`` and ``setup``, whole (tier L).

Everything is the fake host's, and ``Hook``'s ``run`` takes only the calls that the
installer's holder takes. What can be refused is refused before Sync stops, and a
repair with nothing to do stops nothing. A failure, a signal, a kill and a power cut
at every step of a first install, of one that was cut, and of a repair leave Sync as
it was or held, and the next run finishes (R-DUR-4, 6, 16, 23, R-OTH-6, 10, 18).
"""

import dataclasses
import hashlib
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from hosttools.fakefs import PowerCut
from hosttools.fakeprogram import ended

from parishkit.hosttools import questions
from parishkit.hosttools.durable import NotFlushed, NotRemoved, Untrusted
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Interrupted
from parishkit.sync.host import (
    calls,
    drain,
    hostfiles,
    install_config,
    install_questions,
    install_server,
    install_setup,
    install_start,
    oneoff,
    paths,
    release,
    state,
)

from . import test_install_config
from .fakepodman import Container, Outcome
from .fakesystemctl import NEW_SUBNET
from .synchost import SyncHost
from .test_hostfiles import ONE as PLAIN
from .test_hostfiles import SHIPPED, UPDATER, ships
from .test_install_config import KEY, RUN_ID, SECRET
from .test_install_server import FSTAB, multipathd
from .test_install_server import boot as swap_at_boot

ROOT = Path(__file__).resolve().parents[3]
PLAN = ROOT / "docs/specs/sync/deployment/tasks.md"
WORK = paths.WORK_DIR
RECORD = {"path": UPDATER, "sha256": hashlib.sha256(b"the updater").hexdigest()}
ONE = dataclasses.replace(PLAIN, record=SimpleNamespace(updater=RECORD))
CADDY = ONE.paired["caddy_image"]
IMAGES = (ONE.image, CADDY)
NAME, OTHER = "sync.example.org", "portal.example.org"
SYNC, FRONT = "parishkit-sync.service", "parishkit-sync-caddy.service"
BOTH = {"parishkit-sync", "parishkit-sync-caddy"}
UNIT = paths.QUADLET_DIR / "parishkit-sync.container"
OLD = paths.QUADLET_DIR / "parishkit-sync-old.container"
MINE = paths.QUADLET_DIR / "parishkit-sync-mine.container"
STATE = {"release": ONE.tag, "version": ONE.version, "sync_image": ONE.image}
STATE |= {"caddy_image": CADDY}
CODE = "/src/parishkit/"
# The operations that change nothing on the disk.
LOOKS = {f"fs_{name}" for name in ("open_read", "read", "list", "lstat", "close")}
LOOKS |= {f"fs_{name}" for name in ("open_dir", "fstat", "pread", "stat_at")}
LOOKS |= {f"fs_{name}" for name in ("open_read_at", "statvfs", "list_dir")}
ENDINGS = (HookFailed, NotFlushed, NotRemoved, Untrusted, OSError)
ENDINGS += (Interrupted, PowerCut)


class Killed(BaseException):
    """The run was killed."""


class Steps(SyncHost):
    """A host on which the call numbered ``at`` goes wrong, as ``how`` says: the run
    is killed ``before`` or ``after`` it, a ``signal`` ends it once it has acted, or
    it ``fails`` and does nothing."""

    at, how, signalled = None, "", False

    # A list, for the lines of the code that lead to each operation from then on.
    came_by = None

    def _operation(self, name, *args):
        if self.came_by is None:
            return super()._operation(name, *args)
        frame, lines = sys._getframe(1), []
        while frame:
            if CODE in frame.f_code.co_filename:
                lines.append((frame.f_code.co_filename, frame.f_lineno))
            frame = frame.f_back
        self.came_by.append((name, *lines))
        return super()._operation(name, *args)

    def run(self, call):
        hit = len(self.calls) == self.at
        if hit and self.how in ("before", "fails"):
            self.calls.append(call)
            if self.how == "before":
                raise Killed
            return ended(Outcome(1, b"it failed\n"), call)
        done = super().run(call)
        if hit:
            self.signalled = self.how == "signal"
            if self.signalled and oneoff.LOWER in call.argv:
                self.podman.flag = None  # As the call itself does (``test_drain``).
            raise Interrupted(15) if self.signalled else Killed
        return done

    def reboots(self):
        """As the fake's, but with nothing in ``/run``, which is in memory: what was
        unflushed in the working directory would only multiply the same states."""
        for names in (self.root.entries, self.root.disk):
            names.pop("run", None)
        return super().reboots()

    def check(self):
        """The supervisor's: once a signal came, the store goes no further."""
        if self.signalled:
            raise Interrupted(15)


class Hook(test_install_config.Hook):
    """What the two hooks are given: as in those tests, no key's content is ever
    read. Whether Sync is installed is what ``state.json`` says."""

    def __init__(self, host):
        super().__init__(host, stop=getattr(host, "check", None))
        # The shared installer read it, before any step of these hooks.
        there = host.stat(paths.STATE)
        self.state = json.loads(host.read(paths.STATE)) if there else {"id": "x"}
        self.run_id, self.target = RUN_ID, ONE

    def run(self, call):
        """A held call, if the installer's holder takes it."""
        assert install_setup.holds(call.argv), call.argv
        return self.counted(call)


def prepared(host, tmp_path):
    """Give ``host`` what each run has: the image's commands, and a working
    directory, which the shared installer makes."""
    host.podman.answers["bootstrap"] = test_install_config.bootstrap(host, tmp_path)
    host.podman.answers["--keyring-dir"] = test_install_config.creates(host)
    host.plant_dir(WORK, mode=0o700)
    return host


def bare(tmp_path, kind=SyncHost):
    """A server with nothing of Sync's but what the run wrote before ``fetch``."""
    host = kind()
    for where in ("/usr/local/sbin", "/var/lib/parishkit-sync", "/etc"):
        host.plant_dir(where)
    host.server.in_use()
    host.plant(paths.PODMAN, b"podman", mode=0o755)  # The packages are there by then.
    host.plant(paths.FSTAB, FSTAB)
    mark = {"id": "0", "began": ONE.tag, "release": ONE.tag}
    answers = {"format": 1, "answers": {"public_name": NAME}, "install": mark}
    host.plant(paths.FILES.answers, json.dumps(answers).encode() + b"\n")
    ships(host, ONE, SHIPPED)
    multipathd(host)
    return prepared(host, tmp_path)


def given(name=NAME):
    """The answers, as the shared installer gives them to a hook."""
    return {install_questions.NAME: questions.Answer(name, f"{name}, at home", None)}


def install(host, name=NAME):
    """A run's ``fetch`` and ``setup``; the hook, for its notes."""
    hook, answers = Hook(host), given(name)
    assert install_setup.fetch(hook, answers, IMAGES) == WORK / calls.UPDATER
    assert install_setup.setup(hook, answers) == {}
    return hook


def start(host, name=NAME):
    """The run's ``first_start``; the hook, for its notes."""
    hook = Hook(host)
    install_start.first_start(hook, given(name))
    return hook


def cut_install(tmp_path, kind=SyncHost):
    """A first install that got as far as a running Sync, and was then cut; and a
    repair's server but for ``state.json``. It has a unit that ONE does not ship."""
    host = bare(tmp_path, kind)
    install(host)
    start(host)
    text = host.read(UNIT).replace(b"parishkit-sync\n", b"parishkit-sync-old\n")
    host.plant(OLD, text)
    known = json.loads(host.read(paths.HOST_FILES))
    known["files"][str(OLD)] = [hashlib.sha256(text).hexdigest()]
    host.plant(paths.HOST_FILES, json.dumps(known).encode() + b"\n")
    host.systemctl.boot()
    return settled(host)


def repair(tmp_path, kind=SyncHost):
    """ONE installed, running and healthy, as its installer left it."""
    host = bare(tmp_path, kind)
    install(host)
    start(host)
    host.plant(paths.STATE, json.dumps(STATE).encode() + b"\n")
    return settled(host)


def damaged(tmp_path, kind=SyncHost):
    """A repair with much to do: a unit changed here, and one that is dropped."""
    host = cut_install(tmp_path, kind)
    host.plant(paths.STATE, json.dumps(STATE).encode() + b"\n")
    host.plant(UNIT, host.read(UNIT) + b"# mine\n")
    host.systemctl.boot()
    return settled(host)


def settled(host):
    """``host`` with what was done so far forgotten: a run begins."""
    host.calls.clear()
    return host


def running(host):
    return {name for name, each in host.podman.containers.items() if each.running}


def mine(host):
    """What a start of Sync reads: each unit, Caddy's settings and Sync's."""
    found = [paths.CADDYFILE, paths.SYNC_YAML]
    if host.stat(paths.QUADLET_DIR):
        found += [paths.QUADLET_DIR / each for each in host.names(paths.QUADLET_DIR)]
    return {path: host.read(path) for path in found if host.stat(path)}


def keys(host):
    """Each key, by its name; nothing of it is ever half there."""
    if host.stat(paths.KEYRING) is None:
        return {}
    found = {
        each: host.read(paths.KEYRING / each) for each in host.names(paths.KEYRING)
    }
    assert set(found.values()) <= {SECRET}
    return found


def finished(host, name):
    """That Sync runs as ONE has it, and nothing is left to do."""
    store = host.durable()
    assert running(host) == BOTH and not state.held(store)
    assert state.read_pending(store) == () and list(keys(host)) == [KEY]
    assert host.stat(paths.NEW_KEYRING) is None and host.stat(OLD) is None
    assert host.podman.flag is None
    assert not any(state.leftovers(store))  # What a cut left of a write is gone.
    files = hostfiles.taken(store, WORK, ONE, name)
    assert not hostfiles.differences(store, files)
    record = json.loads(host.read(paths.HOST_FILES))
    assert (record["hosts"], record["subnets"]) == ([name], [NEW_SUBNET])
    text = host.read(paths.SYNC_YAML).decode()
    assert f"allowed_hosts: [{name}]\n" in text
    assert f"trusted_proxies: [{NEW_SUBNET}]\n" in text


@pytest.fixture
def host(tmp_path):
    return repair(tmp_path)


# The calls.


def test_the_holder_takes_the_calls_of_each_table_and_nothing_near_them():
    tables = (install_setup.CALLS, install_server.CALLS)
    for argv in [argv for table in tables for argv in table.values()]:
        assert install_setup.holds(argv) and install_setup.holds([*argv])
        assert not install_setup.holds((*argv, "x"))
        assert not install_setup.holds(argv[1:])
    for argv in install_setup.CALLS.values():
        assert not calls.holds(argv)  # The updater makes neither.
    fields = {"name": oneoff.name(1, RUN_ID), "image": ONE.image}
    create = calls.argv("create key", table=install_config.CALLS, **fields)
    assert install_setup.holds(create)
    assert install_setup.holds(calls.argv("pull", pinned=ONE.image))
    parts = {paths.PODMAN, paths.USERADD, paths.BASH, paths.SYSTEMCTL}
    assert parts <= {*install_setup.PROGRAMS}


# Fetching.


def test_fetching_takes_out_the_updater_and_changes_nothing_of_syncs(tmp_path):
    host = bare(tmp_path)
    before = mine(host)
    found = install_setup.fetch(Hook(host), given(), IMAGES)
    assert host.read(found) == b"the updater"
    assert {*IMAGES} <= host.podman.images and host.podman.containers == {}
    assert mine(host) == before and not state.held(host.durable())


@pytest.mark.parametrize("field", ["sync_image", "caddy_image"])
def test_a_release_published_again_is_refused_before_anything_is_pulled(host, field):
    other = STATE[field].partition("@")[0] + "@sha256:" + "d" * 64
    fields = json.dumps({**STATE, field: other}).encode() + b"\n"
    host.plant(paths.STATE, fields)
    with pytest.raises(HookFailed, match="published again with another image") as no:
        install_setup.fetch(Hook(host), given(), IMAGES)
    assert other in str(no.value) and STATE[field] in str(no.value)
    assert no.value.advice == release.REPORT_IT
    assert host.calls == [] and running(host) == BOTH


# A first install.


def test_a_first_install_makes_everything_and_ends_held(tmp_path):
    host = bare(tmp_path)
    hook = install(host)
    store = host.durable()
    assert state.held(store) and running(host) == set()
    assert keys(host) == {KEY: SECRET} and not host.podman.volumes
    assert host.read(paths.SWAPFILE) and paths.ACCOUNT in host.getent.accounts
    assert host.systemctl.others["multipathd.service"][1] == "inactive"
    assert f"allowed_hosts: [{NAME}]" in host.read(paths.SYNC_YAML).decode()
    assert not [note for note in hook.notes if "has to stop" in note]
    # What only changes the server comes before the hold.
    placed = [each[2] for each in host.operations if each[0] == "fs_rename"]
    assert placed.index(paths.FSTAB) < placed.index(paths.HOLD)
    # And the key behind it.
    (key,) = [
        at
        for at, each in enumerate(host.operations)
        if each[0] == "fs_rename_at" and each[-1] == paths.KEYRING.name
    ]
    held = [each[0] == "fs_rename" and paths.HOLD in each for each in host.operations]
    assert held.index(True) < key
    start(host)
    finished(host, NAME)


def test_an_install_that_was_cut_once_sync_ran_is_held_too(host):
    # Nothing differs and Sync is healthy, but no state.json says what runs.
    host.fs_unlink(paths.STATE)
    hook = install(host)
    assert state.held(host.durable()) and running(host) == set()
    assert not [note for note in hook.notes if "has to stop" in note]
    start(host)
    finished(host, NAME)


@pytest.mark.parametrize("keyed", [False, True])
def test_data_that_nobody_knows_of_refuses_before_any_change(tmp_path, keyed):
    # Also with its key there, which the look at the keyring has nothing against.
    host = bare(tmp_path)
    host.podman.volumes.add(oneoff.DATA_VOLUME)
    if keyed:
        host.plant_dir(paths.CONFIG_DIR)
        test_install_config.keys(host, KEY)
    hook, before = fetched(host)
    with pytest.raises(HookFailed, match=oneoff.DATA_VOLUME):
        install_setup.setup(hook, given())
    assert host.snapshot() == before and host.getent.accounts == {}


# A repair.


def stops(host):
    """The calls that stop something."""
    return [call for call in host.calls if call.argv[-2] == "stop"]


def fetched(host):
    """A run up to ``setup``; its hook, and every file of the server by then."""
    hook = Hook(host)
    install_setup.fetch(hook, given(), IMAGES)
    return hook, files(host)


def files(host):
    """Every file of the server, without the one that the image reads on trial."""
    if host.stat(WORK / calls.YAML):
        host.fs_unlink(WORK / calls.YAML)
    return host.snapshot()


def untouched(host, before):
    """That Sync runs on, and no file of the server changed."""
    assert files(host) == before and stops(host) == []
    assert running(host) == BOTH and not state.held(host.durable())


def test_a_repair_with_nothing_to_do_stops_nothing(host):
    count = len(host.systemctl.started)
    hook, before = fetched(host)
    assert install_setup.setup(hook, given()) == {}
    untouched(host, before)
    assert len(host.systemctl.started) == count
    assert hook.notes == [
        "Sync runs well as this release has it, so it is not stopped."
    ]


def test_the_host_command_alone_is_put_back_beside_a_running_sync(host):
    good = host.read(paths.HOST_COMMAND)
    host.plant(paths.HOST_COMMAND, b"somebody's", mode=0o755)
    hook = install(host)
    assert host.read(paths.HOST_COMMAND) == good and stops(host) == []
    assert running(host) == BOTH and not state.held(host.durable())
    assert "had been changed on this server" in hook.notes[-1]


def lost_yaml(host):
    host.fs_unlink(paths.SYNC_YAML)


def another_network(host):
    host.podman.networks[oneoff.NETWORK] = ["10.89.77.0/24"]


def no_containers(host):
    host.podman.containers.pop("parishkit-sync")


def unhealthy(host):
    host.podman.containers["parishkit-sync"].health = "unhealthy"


def still_starting(host):
    host.podman.containers["parishkit-sync-caddy"].health = "starting"


def crash_loop(host):
    host.systemctl.crash(SYNC, comes_back=False)


REASONS = {
    "a unit": (lambda host: host.plant(UNIT, b"# mine\n"), "its files differ"),
    "Caddy's settings": (
        lambda host: host.plant(paths.CADDYFILE, b"# mine\n"),
        "its files differ",
    ),
    "held": (lambda host: state.place_hold(host.durable()), "did not finish"),
    "a restart is owed": (
        lambda host: state.record_pending(host.durable(), ["restart"]),
        "an earlier run did not finish",
    ),
    "sync.yaml": (lost_yaml, f"{paths.SYNC_YAML} is missing"),
    "the subnet": (another_network, "its network has another subnet than"),
    "no container": (no_containers, "it is down or not healthy"),
    "unhealthy": (unhealthy, "it is down or not healthy"),
    "starting": (still_starting, "it is down or not healthy"),
    "a crash loop": (crash_loop, "it is down or not healthy"),
}


@pytest.mark.parametrize("what", REASONS)
def test_a_repair_with_something_to_do_holds_sync_and_says_why(host, what):
    change, words = REASONS[what]
    change(host)
    hook = install(host)
    (said,) = [note for note in hook.notes if "has to stop" in note]
    assert words in said and said.count("; and ") == 0
    assert state.held(host.durable()) and running(host) == set()
    if what == "the subnet":
        host.podman.networks[oneoff.NETWORK] = [NEW_SUBNET]
    start(host)
    finished(host, NAME)


def test_a_new_name_is_everywhere_after_the_repair(host):
    hook = install(host, OTHER)
    (said,) = [note for note in hook.notes if "has to stop" in note]
    assert "its files differ" in said and "the portal's name in its settings" in said
    start(host)
    finished(host, OTHER)
    assert OTHER.encode() in host.read(paths.QUADLET_DIR / hostfiles.CONTAINERS[1])


@pytest.mark.parametrize(("mode", "gid"), [(0o600, 0), (0o640, 42), (0o644, 42)])
def test_settings_with_another_mode_or_group_are_put_right_beside_sync(host, mode, gid):
    text = host.read(paths.SYNC_YAML)
    host.plant(paths.SYNC_YAML, text, mode=mode, gid=gid)
    hook = install(host)
    assert host.stat(paths.SYNC_YAML) == ("file", 0o644, 0, 0)
    assert host.read(paths.SYNC_YAML) == text
    assert f"had mode {mode:04o} and group {gid}" in hook.notes[0]
    # Sync read it when it started, so nothing stops for that.
    assert running(host) == BOTH and stops(host) == []


def test_a_network_that_somebody_removed_is_made_as_sync_starts(host):
    # With nothing else to do, Sync runs in a network that is gone by name only.
    del host.podman.networks[oneoff.NETWORK]
    install(host)
    assert stops(host) == []


def yaml(host, old, new):
    """Change ``sync.yaml`` by hand."""
    text = host.read(paths.SYNC_YAML).decode()
    assert old in text
    host.plant(paths.SYNC_YAML, text.replace(old, new).encode(), mode=0o644)


def outlived(host):
    """Sync's service is down, and its container runs on. Something else is to do."""
    host.systemctl.active.discard(SYNC)
    host.systemctl.stubborn = {SYNC}


def gone(host):
    host.fs_unlink(paths.KEYRING / KEY)


def no_answer(host):
    host.podman.answers["bootstrap"] = lambda *_: Outcome(125, b"no such image")


def two_subnets(host):
    host.podman.networks[oneoff.NETWORK] = ["10.89.1.0/24", "10.89.2.0/24"]


def podman_fails(host):
    host.podman.scripted["network"] = [Outcome(125, b"no network for you")]


def no_health(host):
    host.podman.scripted["container"] = [Outcome(125, b"database is locked")]


def owned(uid, mode):
    """``sync.yaml`` as another account may have written it."""

    def change(host):
        host.plant(paths.SYNC_YAML, host.read(paths.SYNC_YAML), mode=mode, uid=uid)

    return change


def lost_and_two_subnets(host):
    lost_yaml(host)
    two_subnets(host)


CHMOD = f"sudo chmod 0644 {paths.SYNC_YAML}"
CHOWN = f"sudo chown root:root {paths.SYNC_YAML}"
REFUSED = {
    "another's settings": (owned(1000, 0o644), f'run "{CHOWN} && {CHMOD}"'),
    "settings that all may change": (owned(0, 0o666), f'run "{CHMOD}"'),
    "no settings, and a network of two subnets": (
        lost_and_two_subnets,
        "does not have one private IPv4",
    ),
    "a Podman that does not say how Sync is": (no_health, "database is locked"),
    "a file that Sync cannot read": (
        lambda host: yaml(host, "keyring_host_dir:", "no_such_setting:"),
        "Sync cannot read /etc/parishkit-sync/sync.yaml",
    ),
    "an image that does not say": (no_answer, "This says nothing of that file"),
    "proxies in another form": (
        lambda host: yaml(host, f" [{NEW_SUBNET}]", f"\n- {NEW_SUBNET}"),
        "has no line for trusted_proxies",
    ),
    "somebody's own name": (
        lambda host: yaml(host, f"[{NAME}]", "[their.example.org]"),
        "has their.example.org as the portal's name",
    ),
    "a network of two subnets": (two_subnets, "does not have one private IPv4"),
    "a Podman that fails": (podman_fails, "no network for you"),
    "no key": (gone, "holds no key"),
    "a container that outlived its service": (outlived, "did not go within 60 s"),
}


@pytest.mark.parametrize("what", REFUSED)
def test_what_can_be_refused_is_refused_before_sync_stops(host, what):
    change, words = REFUSED[what]
    change(host)
    # There is a reason to stop, so only the refusal keeps it from that.
    host.plant(paths.CADDYFILE, b"# mine\n")
    hook, before = fetched(host)
    with pytest.raises(HookFailed, match=re.escape(words)):
        install_setup.setup(hook, given())
    untouched(host, before)


def test_a_healthy_container_without_its_service_is_not_a_sync_that_runs_well(host):
    # Nothing else is to do, and the container alone would pass for healthy.
    outlived(host)
    hook, before = fetched(host)
    with pytest.raises(HookFailed, match="sudo podman rm --force parishkit-sync"):
        install_setup.setup(hook, given())
    untouched(host, before)


def test_a_podman_that_fails_once_stops_no_healthy_sync(host):
    no_health(host)  # And nothing else is to do.
    hook, before = fetched(host)
    with pytest.raises(HookFailed, match="database is locked"):
        install_setup.setup(hook, given())
    untouched(host, before)


def test_a_systemd_that_does_not_answer_stops_no_healthy_sync(tmp_path):
    host = repair(tmp_path, Steps)
    hook, before = fetched(host)
    settled(host)
    install_setup.setup(hook, given())  # It does nothing, so the next asks the same.
    asked = [call.argv[: len(oneoff.NOT_ACTIVE)] for call in settled_calls(host)]
    host.at, host.how = asked.index(oneoff.NOT_ACTIVE), "fails"
    with pytest.raises(HookFailed, match="looking at Sync's services failed"):
        install_setup.setup(hook, given())
    untouched(host, before)


def settled_calls(host):
    """The calls so far, which are then forgotten."""
    made = [*host.calls]
    settled(host)
    return made


def test_a_new_name_that_would_change_another_setting_is_refused_first(host):
    # As the image would read a file whose lines depend on each other.
    real = host.podman.answers["bootstrap"]

    def answer(options, words):
        said = real(options, words)
        if str(WORK) not in options["--volume"][0]:
            return said
        found = json.loads(said.output)
        found["bootstrap"]["bind"] = "another"
        return Outcome(0, json.dumps(found).encode())

    host.podman.answers["bootstrap"] = answer
    hook = Hook(host)
    install_setup.fetch(hook, given(OTHER), IMAGES)
    with pytest.raises(HookFailed, match="would change another setting"):
        install_setup.setup(hook, given(OTHER))
    assert running(host) == BOTH and not state.held(host.durable())
    assert stops(host) == [] and NAME.encode() in host.read(paths.SYNC_YAML)


@pytest.mark.parametrize(
    "change",
    [
        lambda host: yaml(host, f"[{NEW_SUBNET}]", "[192.0.2.0/24]"),
        lambda host: yaml(host, f"[{NEW_SUBNET}]", f'"{NEW_SUBNET}"'),
        lambda host: yaml(host, f" [{NEW_SUBNET}]", f"\n- {NEW_SUBNET}"),
        lambda host: yaml(host, f"[{NAME}]", "[their.example.org]"),
        lambda host: yaml(host, f" [{NAME}]", f"\n- {NAME}\n- other.example.org"),
    ],
    ids=["a subnet", "no list", "proxies on lines", "a name", "names on lines"],
)
def test_who_is_to_change_the_settings_is_told_to_restart_sync(host, change):
    change(host)
    hook, _ = fetched(host)
    with pytest.raises(HookFailed) as no:
        install_setup.setup(hook, given())
    last = "sudo systemctl restart parishkit-sync.service"
    assert no.value.advice.endswith(last)


def test_files_that_changed_since_they_were_fetched_are_checked_again(host):
    hook, _ = fetched(host)
    host.fs_unlink(WORK / calls.COPIED / "Caddyfile")
    before = host.snapshot()
    with pytest.raises(HookFailed, match="Caddyfile"):
        install_setup.setup(hook, given())
    untouched(host, before)


# Cut at every step.


# An install that was cut is what each next run on the new server starts from.
SCENES = [(bare, NAME), (damaged, OTHER)]
SWEPT = pytest.mark.parametrize(("scene", "name"), SCENES, ids=["new", "repair"])


def as_it_was_or_held(found, before, had, up):
    """That a boot, or the run's end, finds Sync ``up`` (what ran) as it was, or
    held. A key that was there is there, and no part of one has the keyring's name."""
    assert had.items() <= keys(found).items() and len(keys(found)) <= 1
    if state.held(found.durable()):
        return True
    assert mine(found) == before and running(found) >= up
    return False


def rebooted(host, tmp_path):
    """Each state that a boot can find, booted, and ready for the next run."""
    for found in host.reboots():
        swap_at_boot(found)
        found.systemctl.boot()
        yield prepared(found, tmp_path)


# What the fakes keep of the past, which no later run can see; and their way to each
# other.
PAST = {"calls", "started", "reloads"}
BESIDE = {"host", "podman"}


def frozen(value):
    """What ``value``, of a fake, holds, to compare: its functions aside."""
    if dataclasses.is_dataclass(value):
        fields = vars(value).items()
        return tuple((n, frozen(v)) for n, v in fields if n not in PAST | BESIDE)
    if isinstance(value, dict):
        return frozenset((name, frozen(each)) for name, each in value.items())
    if isinstance(value, set | frozenset):
        return frozenset(map(frozen, value))
    if isinstance(value, list | tuple):
        return tuple(map(frozen, value))
    return None if callable(value) else value


def server_state(host, *more):
    """All that the next run can find on ``host``: the disk, without the words of the
    log, and everything that each fake holds, and ``more``. So two stops that leave the
    same have the same next run."""

    def quiet(shape, at=paths.ROOT):
        if shape[0] == "dir":
            inside = tuple((name, quiet(each, at / name)) for name, each in shape[-1])
            return (*shape[:-1], inside)
        logged = shape[0] == "file" and at.parent == paths.LOG_DIR
        return (*shape[:4], *shape[5:]) if logged else shape

    fakes = (host.podman, host.systemctl, host.getent, host.server, host.cosign)
    beside = (host.quadlet, host.curl, host.space, host.listens, host.odd, *more)
    return quiet(host.snapshot()), frozen((*fakes, *beside))


@pytest.fixture(scope="module")
def tried():
    """The servers, each as a stop left it, from which the next run has finished: so
    that each different one is tried once, in whichever test it comes first."""
    return set()


def again(host, name):
    """The next run, to its end."""
    install(host, name)
    start(host)
    finished(host, name)


def once(host, name, tried):
    """``again``, unless it has come to its end from just such a server."""
    this = (server_state(host), name)
    if this not in tried:
        again(host, name)
        tried.add(this)


@SWEPT
@pytest.mark.parametrize("how", ["power cut", "kill", "failure"])
def test_any_operation_that_is_cut_leaves_sync_as_it_was_or_held(
    tmp_path, tried, scene, name, how
):
    probe = scene(tmp_path, Steps)
    begin, probe.came_by = len(probe.operations), []
    install(probe, name)
    steps = zip(probe.operations[begin:], probe.came_by, strict=True)
    held, met, seen = set(), set(), set()
    for index, ((operation, *_), lines) in enumerate(steps, begin):
        if how != "failure" and operation in LOOKS:
            continue  # The same server as at the next one.
        if how == "failure" and lines in met:
            continue  # The same lines of the code meet it, as for another file.
        met.add(lines)
        host = scene(tmp_path, Steps)
        before, had, up = mine(host), keys(host), running(host)
        if how == "failure":
            host.failures[index] = OSError(5, "Input/output error")
        else:
            host.cut_at = index
        try:
            install(host, name)
        except ENDINGS:
            pass
        else:
            assert how == "failure"  # Something that the run can do without.
        if how == "power cut":
            after = rebooted(host, tmp_path)
        else:
            # The server runs on, with what the run left.
            host.failures.clear()
            host.cut, host.cut_at = False, None
            after = [host]
        for found in after:
            # After the same calls Podman has the same; a boot that also finds the
            # same files is the same server again.
            server = (len(host.calls), found.snapshot())
            if how == "power cut" and server in seen:
                continue
            seen.add(server)
            held.add(as_it_was_or_held(found, before, had, up))
            once(found, name, tried)
    assert held == {False, True}


@SWEPT
@pytest.mark.parametrize("how", ["before", "after", "signal", "fails"])
def test_any_call_that_goes_wrong_leaves_sync_as_it_was_or_held(
    tmp_path, tried, scene, name, how
):
    probe = scene(tmp_path)
    install(probe, name)
    held = set()
    for index in range(len(probe.calls)):
        host = scene(tmp_path, Steps)
        before, had, up = mine(host), keys(host), running(host)
        host.at, host.how = index, how
        try:
            install(host, name)
        except (*ENDINGS, Killed):
            pass
        else:
            assert how == "fails"  # Something that the run can do without.
        host.at, host.signalled = None, False
        # A reboot then, or the next run at once.
        for found in rebooted(host, tmp_path):
            as_it_was_or_held(found, before, had, up)
            once(found, name, tried)
        held.add(as_it_was_or_held(host, before, had, up))
        once(prepared(host, tmp_path), name, tried)
    assert held == {False, True}


# The time limits.


def spent(made):
    """The most that these calls can take, in seconds."""
    return sum(call.limit + call.grace for call in made)


def removals(made):
    """The most that removing each one-off of these calls adds, if all have to be."""
    short = oneoff.CALL_LIMIT + oneoff.GRACE
    return short * sum("run" in call.argv[1:2] for call in made)


def draining():
    """The most that a wait for a job adds to its first calls: the longest limit that
    Sync's settings have, with a last turn that begins just before its end; and a Sync
    that is silent three times, each for as long as it is asked again. It answers at the
    last moment when it is asked first and when the flag is raised, which is then tried
    once more. After the last turn it answers, but does not raise the flag again."""
    short = oneoff.CALL_LIMIT + oneoff.GRACE
    turn = calls.limit("drain") + oneoff.GRACE
    silent = short + calls.limit("health again") + oneoff.GRACE
    before = silent + (silent + short)
    return before + drain.MOST + drain.SLACK + turn + (silent + short + silent)


def both(host):
    """The most that ``fetch`` and ``setup`` can take on ``host``."""
    hook, answers, sums = Hook(host), given(OTHER), []
    for run in (
        lambda: install_setup.fetch(hook, answers, IMAGES),
        lambda: install_setup.setup(hook, answers),
    ):
        settled(host)
        run()
        sums.append(spent(host.calls) + removals(host.calls))
    return sums


def test_each_hook_has_time_for_every_call_in_it(tmp_path):
    # An install that was cut has the most to do: what a new one has, and an older
    # run's files, its name, its network, and a unit that goes. Its key is not there.
    host = cut_install(tmp_path)
    host.plant(MINE, b"[Container]\nImage=example.org/mine\n")
    host.podman.images.clear()
    host.podman.volumes.clear()
    gone(host)
    host.getent.accounts.clear()
    host.getent.groups.clear()
    host.server.in_use()
    multipathd(host)
    host.podman.containers[calls.EXTRACT] = Container(ONE.image, running=False)
    fetched, most = both(host)
    # A repair asks for Sync's health too, but makes no key, account or group.
    assert both(damaged(tmp_path))[1] < most
    most += draining()
    plan = PLAN.read_text()
    for name, total in {"fetch": fetched, "setup": most}.items():
        limit = install_setup.LIMITS[name]
        assert total < limit, (name, total)
        row = rf"\| `{name}` \| [^|]+ \| {total:,.0f} \| {limit:,.0f} \|"
        assert re.search(row, plan), (name, total)
