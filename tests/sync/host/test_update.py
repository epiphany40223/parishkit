"""``parishkit-sync-update``, whole: each run through the tool's own ``main`` (tier L).

The machine is the fake host, with Sync's own check of every call, and systemd, Podman,
curl and cosign are its fakes: no test reaches a service, the network or a file of the
real machine. The weight is on the hand-over, since a server can't be given another
updater if that fails: a kill, a power cut, a signal and a failure at every step of it,
and what the next run then does. The newer updater is this one again, as another
release, so it takes a run over and then refuses it.
"""

import dataclasses
import errno
import hashlib
import io
import json
import signal
import sys

import pytest
from hosttools.fakecurl import scripted
from hosttools.fakefs import Clock, PowerCut
from hosttools.fakeprogram import Outcome
from hosttools.test_engine import Handed
from hosttools.test_platforms import answer, supported
from hosttools.test_supervise import Execed, Fake
from hosttools.test_timer import moment, systemd

from parishkit.hosttools import flow, hooks, releases, selfupdate, updater
from parishkit.hosttools.layout import SERVER_LOCK, TIMEDATECTL, UNIT_DIR
from parishkit.hosttools.locks import HOLD, program
from parishkit.hosttools.platforms import CLOCK_ASKED, ZONE_ASKED
from parishkit.hosttools.supervise import Call, Interrupted, Supervisor
from parishkit.sync.host import backup as copies
from parishkit.sync.host import (
    calls,
    needs,
    oneoff,
    paths,
    state,
    update,
)

from .test_hostfiles import ONE, TWO, UPDATER
from .test_install_setup import (
    BOTH,
    Killed,
    Steps,
    crash_loop,
    mine,
    running,
    still_starting,
    unhealthy,
)
from .test_preflight_disk import DB, database, put
from .test_update_published import (
    COSIGN_URL,
    LAUNCHER,
    NEW,
    OLD,
    OWN,
    THREE,
    answers,
    listed,
    publish,
    record,
    server,
)

PROGRAMS = paths.HOST_COMMAND.parent
PREVIOUS = f"{OWN}.previous"
NEWEST = b"the updater after it"
RELEASES = {OLD: ONE, NEW: TWO, NEWEST: THREE}
# The operations that need space on a disk.
WRITES = {"fs_create", "fs_create_at", "fs_write", "fs_append_at", "fs_rename"}
WRITES |= {"fs_mkdir", "fs_mkdir_at", "fs_open_lock", "fs_tmpfile_at", "fs_fsync"}
# What a run may change though it hands nothing over: its log, its status file, its
# copy of the policy, its units, and what is in memory.
ITS_OWN = ("/run", str(paths.LOG_DIR), str(paths.FILES.status_dir))
ITS_OWN += (str(paths.FILES.policy), str(UNIT_DIR))


class Server(Steps):
    """``Steps``, with a disk that is full from the operation ``full_at`` on."""

    full_at = syscalls = None
    execed = False

    def fs_close(self, fd):
        """A file is closed; but the fake's exec only raises, and what the run then
        does as it unwinds is nothing that a process does which is gone."""
        if not self.execed:
            super().fs_close(fd)

    def run(self, call):
        try:
            return super().run(call)
        except Interrupted:
            self.syscalls.handler(signal.SIGTERM)  # As the real one is told of it.
            raise

    def _operation(self, name, *args):
        full = self.full_at is not None and len(self.operations) >= self.full_at
        super()._operation(name, *args)
        if full and name in WRITES:
            raise OSError(errno.ENOSPC, "No space left on device")


@pytest.fixture
def host(tmp_path, monkeypatch):
    """ONE and its updater installed, and Sync running; TWO is published. The clock is
    synchronized, and the timer's window is open."""
    made = server(tmp_path, monkeypatch, Server)
    systemd(made)
    made.wall = Clock(moment("2027-01-15T04:00-05:00"))
    return made


def booted(host, found):
    """``found``, what a kill or a boot left of ``host``, with Sync started and the
    world outside as it was: what is published, and the updater in the images."""
    found.plant_dir("/run")
    found.curl.defaults = host.curl.defaults
    found.cosign.signed = host.cosign.signed
    found.systemctl.limits = host.systemctl.limits
    for name in (str(paths.PYTHON), str(TIMEDATECTL)):
        if name in host.programs:
            found.programs[name] = host.programs[name]
    found.systemctl.boot()
    return found


def copy(host):
    """The same server for another run: everything the last one wrote is there, and
    no process of it."""
    return booted(host, host.killed())


def started(host, *arguments, syscalls=None):
    """Run the updater that is installed with ``arguments``: its status, or the exec's
    arguments if it handed the run over, and all it said."""
    version, before = RELEASES[host.read(OWN)].version, host.call_check

    def machine(check, held):
        """The real machine's place, with the tool's own check of every call."""
        host.call_check, host.syscalls = check, syscalls or Fake()
        host.syscalls.on_replace = lambda *_: setattr(host, "execed", True)
        return host, Supervisor(host.syscalls, None, held=held)

    said = io.StringIO()
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(updater.entry, "start", lambda: None)
        patched.setattr(updater.entry, "machine", machine)
        patched.setattr(updater.entry, "environment", lambda: {"LANG": "C"})
        patched.setattr(sys, "argv", [OWN, *arguments])
        patched.setattr(sys, "stdout", said)
        patched.setattr(sys, "stderr", said)
        try:
            status = update.main(version)
        except Execed as gone:
            status = tuple(gone.args[0])
        finally:
            # Of a run that goes on beside this one.
            host.call_check, host.execed = before, False
    return status, said.getvalue()


def handed_over(host, *arguments):
    """A run that must hand over, to the updater that is then installed; the exec."""
    argv, said = started(host, *(arguments or ("--now",)))
    assert isinstance(argv, tuple), said
    assert argv[:4] == (*LAUNCHER, "handoff")
    return argv


def taken_over(host, argv):
    """The run goes on as the process that the exec started: its status and words."""
    fds = [int(each) for each in argv[-1].split(",")]
    files = paths.UPDATE_LAYOUT.locks
    syscalls, store = Handed(), host.durable()
    for fd, path in zip(
        fds, (SERVER_LOCK, files.intent, files.deployment), strict=True
    ):
        syscalls.inherited[fd] = (store.lstat(path), frozenset({"exclusive"}))
    return started(host, *argv[3:], syscalls=syscalls)


def recorded(host):
    return json.loads(host.read(paths.STATE))


def named(content):
    """An updater's identity, as ``state.json`` has it."""
    sha256 = hashlib.sha256(content).hexdigest()
    return {"release": RELEASES[content].tag, "sha256": sha256}


def goes_on(host, files):
    """That Sync runs with the files it had, and nothing of a run is left."""
    assert mine(host) == files and running(host) == BOTH
    assert not state.held(host.durable())
    assert recorded(host)["release"] == ONE.tag
    assert host.stat(paths.UPDATE_WORK_DIR) is None
    assert not [call for call in host.podman.calls if call[0] in ("run", "exec")]
    there = {str(PROGRAMS / name) for name in host.names(PROGRAMS)}
    assert there <= {str(paths.HOST_COMMAND), OWN, PREVIOUS}
    return True


def put_right(host, files):
    """The next run, by whichever updater is there, which is a whole one: the old one
    hands over, and the newer one has taken over and then refuses."""
    installed = host.read(OWN)
    assert installed in (OLD, NEW)
    # Whatever the last run was stopped in, Sync has gone on.
    assert mine(host) == files and running(host) == BOTH
    assert not state.held(host.durable())
    status, said = started(host, "--now")
    assert host.read(OWN) == NEW and goes_on(host, files), said
    if installed == OLD:
        assert isinstance(status, tuple), said
        # What a signal or a kill may leave, never started, goes with the clean-up.
        assert calls.EXTRACT not in host.podman.containers
    else:
        assert status == 1 and "only hands a run over" in said, said
        assert host.stat(paths.FILES.handoff) is None
        assert recorded(host)["updater"] == named(NEW)
    return installed


def tree(host):
    """Every file and directory but those of ``ITS_OWN``, by path."""
    found = {}

    def walk(at, shape):
        if at.startswith(ITS_OWN):
            return
        found[at] = shape[:-1]
        if shape[0] == "dir":
            for name, inside in shape[-1]:
                walk(f"{at.rstrip('/')}/{name}", inside)
        elif shape[0] == "link":
            found[at] = shape

    walk("/", host.snapshot())
    return found


# The hand-over, as it goes.


def healthy(host):
    """Sync as it was left: well."""


@pytest.mark.parametrize("how", [healthy, unhealthy, still_starting, crash_loop])
def test_a_newer_release_gets_the_run_however_sync_is(host, how):
    how(host)
    files, was = mine(host), running(host)
    argv = handed_over(host)
    assert (host.read(OWN), host.read(PREVIOUS)) == (NEW, OLD)
    assert mine(host) == files and running(host) == was
    assert not state.held(host.durable()) and recorded(host)["release"] == ONE.tag
    status, said = taken_over(host, argv)
    # The newer one asked everything for itself, in the same run and locks.
    assert (status, "only hands a run over" in said) == (1, True), said
    assert host.stat(paths.FILES.handoff) is None
    assert recorded(host)["updater"] == named(NEW)


NIGHT = [f"{hour:02}:{minute:02}" for hour in range(1, 6) for minute in (0, 15, 30, 45)]


def timer_fires(host, when):
    host.wall = Clock(moment(when))
    return started(host, "--timer")


@pytest.mark.parametrize("identity", ["a", "b", "c"])
def test_the_timer_hands_over_once_in_the_night(host, identity):
    # With no policy file: releases two days old, from 02:00 to 05:00.
    fields = recorded(host) | {"install_id": identity}
    host.plant(paths.STATE, json.dumps(fields).encode() + b"\n")
    files, before = mine(host), tree(host)
    for time in NIGHT:
        status, said = timer_fires(host, f"2027-01-15T{time}-05:00")
        if isinstance(status, tuple):
            break
        # Before its turn it asks nobody anything.
        assert status == 0 and host.curl.calls == [] == host.podman.calls, said
        assert tree(host) == before
    assert "02:00" <= time < "05:00" and host.read(OWN) == NEW
    # Its next firing finds the run that took over still at work.
    status, said = timer_fires(host, "2027-01-15T04:59-05:00")
    assert (status, "is changing this server" in said) == (75, True), said
    assert mine(host) == files and running(host) == BOTH


def test_a_unit_with_less_time_to_stop_is_replaced_before_the_hand_over(host):
    host.systemctl.limits = "TimeoutStopUSec=1min 30s\nKillMode=mixed\n"
    status, said = timer_fires(host, "2027-01-15T04:00-05:00")
    assert status == 75 and "the next firing" in said and host.read(OWN) == OLD
    host.systemctl.limits = "TimeoutStopUSec=15min\nKillMode=mixed\n"
    assert timer_fires(copy(host), "2027-01-15T04:15-05:00")[0][3] == "handoff"


def test_a_newer_updater_that_refuses_gets_out_of_the_way_of_the_next(host):
    files = mine(host)
    assert taken_over(host, handed_over(host))[0] == 1
    for _ in range(2):
        host = copy(host)
        assert put_right(host, files) == NEW
    host = copy(host)
    host.podman.ships[THREE.image][UPDATER] = {"content": NEWEST}
    publish(host, THREE, record(THREE, data=NEWEST))
    listed(host, THREE, TWO, ONE)
    answers(host, THREE.tag)
    argv = handed_over(host)
    assert (host.read(OWN), host.read(PREVIOUS)) == (NEWEST, NEW)
    taken_over(host, argv)
    assert recorded(host)["updater"] == named(NEWEST)


# A hand-over that is cut, or fails, at any step.


def whole_run(host):
    """How many operations and calls a run has that hands over."""
    made = copy(host)
    handed_over(made)
    return len(made.operations), len(made.calls)


def ends_of(host):
    """What a kill now, or a power cut, may leave: a server for each state of the
    updater's directory and Sync's that differs. All else counts as flushed, since
    each way it may come back would only multiply these."""
    kept = [host._lookup(PROGRAMS), host._lookup(paths.STATE_DIR)]
    kept += [
        effect[2]
        for directory in [*kept]
        for _, effects in directory.pending
        for effect in effects
        if effect[0] == "set" and effect[2].kind == "file"
    ]
    for each in host._nodes():
        if not any(each is one for one in kept):
            host._sync(each)
    seen = {}
    for found in (host.killed(), *host.reboots()):
        at = {name: found.read(PROGRAMS / name) for name in found.names(PROGRAMS)}
        key = (*at.items(), found.read(paths.STATE), found.read(paths.FILES.handoff))
        seen.setdefault(key, found)
    return [booted(host, found) for found in seen.values()]


def test_a_run_killed_or_without_power_at_any_moment_is_put_right(host):
    files, seen = mine(host), set()
    operations, _ = whole_run(host)
    # The last one is killed as the newer updater starts.
    for at in range(operations + 1):
        made = copy(host)
        made.cut_at = at
        try:
            started(made, "--now")
        except PowerCut:
            pass
        else:
            assert at == operations
        assert running(made) == BOTH
        for found in ends_of(made):
            left = found.stat(paths.FILES.handoff) is not None
            seen.add((put_right(found, files), left))
    assert seen == {(OLD, False), (OLD, True), (NEW, True)}


@pytest.mark.parametrize("how", ["before", "after", "signal", "fails"])
def test_a_run_that_ends_at_any_of_its_calls_is_put_right(host, how):
    files = mine(host)
    _, count = whole_run(host)
    assert count > 15
    for at in range(count):
        made = copy(host)
        made.at, made.how = at, how
        try:
            status, said = started(made, "--now")
        except Killed:
            assert how in ("before", "after")
        else:
            if isinstance(status, tuple):
                assert how == "fails"  # It was only of the clean-up.
            else:
                assert status == (1 if how == "fails" else 143), said
                assert made.read(OWN) == OLD and goes_on(made, files)
                assert made.stat(paths.FILES.handoff) is None
        assert running(made) == BOTH
        put_right(copy(made), files)


@pytest.mark.parametrize("code", [errno.EIO, errno.EROFS])
def test_an_operation_that_fails_is_put_right(host, code):
    files = mine(host)
    operations, _ = whole_run(host)
    for at in range(operations):
        made = copy(host)
        made.failures[at] = OSError(code, "it failed")
        status, said = started(made, "--now")
        if not isinstance(status, tuple):
            assert status == 1, said
            assert made.read(OWN) == OLD, said
        put_right(copy(made), files)


def test_a_disk_that_fills_up_at_any_moment_leaves_a_whole_updater(host):
    files, swapped = mine(host), 0
    operations, _ = whole_run(host)
    for at in range(operations):
        made = copy(host)
        made.full_at = at
        status, said = started(made, "--now")
        assert made.read(OWN) in (OLD, NEW), said
        swapped += made.read(OWN) == NEW
        # While it is full, a run changes nothing for the worse; then there is room.
        later = copy(made)
        later.full_at = 0
        started(later, "--now")
        put_right(copy(later), files)
    assert 0 < swapped < operations


# What is not handed over.


def one_listed(host):
    listed(host, ONE)


def no_answer(host):
    url = releases.list_url(1)
    host.curl.defaults[url] = scripted(status=6, said=b"curl: (6) no such host\n")


def no_updater_named(host):
    publish(host, TWO, record(TWO, updater=None))


def another_hand_off(host):
    fields = json.loads(record(TWO))["updater"] | {"handoffs": [2, 3]}
    publish(host, TWO, record(TWO, updater=fields))


def another_sha256(host):
    publish(host, TWO, record(TWO, data=b"another"))


def another_signer(host):
    publish(host, TWO, signed_by="https://example.org/other")


def unsigned_image(host):
    host.cosign.signed.pop(TWO.image)


def no_such_image(host):
    del host.podman.registry[TWO.image]


def self_test_fails(host):
    answers(host, code=1)


def another_release_says_it(host):
    answers(host, THREE.tag)


def stopped(host):
    host.podman.containers.clear()
    host.systemctl.active.clear()


def held(host):
    state.place_hold(host.durable())


def not_set_up(host):
    host.fs_unlink(paths.STATE)


def another_image_runs(host):
    host.podman.containers["parishkit-sync"].image = THREE.image


REFUSED = {
    "nothing newer": (one_listed, 0, "already runs; nothing to do"),
    "no answer": (no_answer, 1, "could not resolve the server's name"),
    "no updater named": (no_updater_named, 1, "names no updater"),
    "another hand-off": (another_hand_off, 1, "does not accept this one's hand-off"),
    "another sha256": (another_sha256, 1, "is not the one that its release record"),
    "another signer": (another_signer, 1, "is not verified as signed"),
    "an unsigned image": (unsigned_image, 1, "is not verified as signed"),
    "no such image": (no_such_image, 1, "podman exited with status 125"),
    "a self-test that fails": (self_test_fails, 1, "failed its self-test"),
    "another release's": (another_release_says_it, 1, f"it is {THREE.tag}"),
    "a stopped Sync": (stopped, 1, "Sync does not run"),
    "a held Sync": (held, 1, "has not finished"),
    "not set up": (not_set_up, 1, "state.json is missing"),
    "another image": (another_image_runs, 1, "another image"),
}


@pytest.mark.parametrize("what", REFUSED)
def test_what_is_not_handed_over_changes_nothing(host, what):
    change, expected, words = REFUSED[what]
    change(host)
    before = tree(host)
    status, said = started(host, "--now")
    assert (status, words in " ".join(said.split())) == (expected, True), said
    assert tree(host) == before and host.read(OWN) == OLD
    # Three full stops cut a long reason short; two are never right.
    assert ".." not in said.replace("...", "")
    assert host.stat(paths.UPDATE_WORK_DIR) is None and not host._handles
    assert not [call for call in host.podman.calls if call[0] in ("run", "exec")]
    # And its units, if it came to have something to install.
    assert set(host.names(UNIT_DIR)) in (set(), set(needs.UNITS))


@pytest.mark.parametrize(
    ("arguments", "words"),
    [
        (("--record-running",), "cannot record a release by what runs"),
        (("--resume",), "nothing to resume"),
        (("--now", "--to", "sync-v0.9.0"), "is no published Sync release newer"),
    ],
)
def test_a_run_that_this_updater_cannot_make_is_refused(host, arguments, words):
    before = tree(host)
    status, said = started(host, *arguments)
    assert status in (0, 1) and words in " ".join(said.split()), said
    assert tree(host) == before


def test_an_updater_replaced_by_hand_with_another_file_is_left_alone(host):
    # As somebody runs another copy than the one that is installed.
    handed_over(host)
    made = copy(host)
    made.plant(OWN, b"nobody's", mode=0o755)
    RELEASES[b"nobody's"] = TWO
    try:
        status, said = started(made, "--now")
    finally:
        del RELEASES[b"nobody's"]
    assert status == 1 and "--install-self" in said
    assert made.read(OWN) == b"nobody's" and running(made) == BOTH


# Two runs at once.


def during(host, command, look):
    """Have ``look`` happen while the run makes its first call of ``command``."""
    real = host.programs[str(paths.PODMAN)]

    def podman(argv, call):
        if argv[1] == command and not seen:
            seen.append(None)  # What ``look`` asks of Podman is not looked at again.
            seen[0] = look()
        return real(argv, call)

    seen = []
    host.programs[str(paths.PODMAN)] = podman
    return seen


@pytest.mark.parametrize("arguments", [("--timer",), ("--now",), ("--check",)])
def test_a_second_run_leaves_the_first_alone(host, arguments):
    def second():
        asked = [*host.podman.calls], [*host.curl.calls]
        status, said = started(host, *arguments)
        assert ([*host.podman.calls], [*host.curl.calls]) == asked
        return status, " ".join(said.split())

    seen = during(host, "pull", second)
    assert handed_over(host, "--timer") and host.read(OWN) == NEW
    ((status, said),) = seen
    assert status == (75 if arguments == ("--timer",) else 1)
    words = "Another installer or update is running"
    assert (words if arguments == ("--check",) else "is changing this server") in said


@pytest.mark.parametrize("arguments", [("--timer",), ("--now",)])
def test_a_run_beside_the_installer_changes_nothing(host, arguments):
    # The shared installer holds the same three locks for its whole run.
    before, store = tree(host), host.durable()
    files = paths.INSTALL_LAYOUT.locks
    fds = [
        store.open_lock(path) for path in (SERVER_LOCK, files.intent, files.deployment)
    ]
    for fd in fds:
        host.fs_flock(fd, True)
    status, said = started(host, *arguments)
    assert status == (75 if arguments == ("--timer",) else 1)
    assert "is changing this server" in said and tree(host) == before
    assert host.podman.calls == [] == host.curl.calls
    for fd in fds:
        store.close(fd)
    assert handed_over(host, *arguments)


def test_a_host_command_that_does_not_end_is_never_cut(host):
    # parishkit-sync holds the deployment lock, shared, while it works.
    store, before = host.durable(), tree(host)
    fd = store.open_lock(paths.DEPLOYMENT_LOCK)
    host.fs_flock(fd, False)
    status, said = started(host, "--now")
    assert status == 1 and "host command" in said
    assert tree(host) == before and host.podman.calls == []


# A clock that is wrong.


def test_a_clock_that_is_not_synchronized_only_puts_the_hand_over_off(host):
    clock, before = systemd(host, synchronized="no"), tree(host)
    for year in ("1970", "2026", "2099"):
        status, said = timer_fires(host, f"{year}-01-15T04:00-05:00")
        assert status == 0 and "clock is not synchronized" in said
    assert tree(host) == before and host.curl.calls == []
    clock.answers[CLOCK_ASKED] = answer("yes\n")
    assert timer_fires(host, "2027-01-15T04:00-05:00")[0][3] == "handoff"


def test_a_clock_behind_the_release_only_puts_it_off(host):
    # Synchronized with a server that is wrong: the release comes from the future.
    before = tree(host)
    status, said = timer_fires(host, "2026-11-20T04:00-05:00")
    assert status == 75, said
    assert tree(host) == before
    assert timer_fires(copy(host), "2027-01-15T04:00-05:00")[0][3] == "handoff"


@pytest.mark.parametrize("year", ["1970", "2099"])
def test_a_run_by_hand_does_not_need_the_clock(host, year):
    host.wall = Clock(moment(f"{year}-01-15T04:00-05:00"))
    argv = handed_over(host)
    status, _ = taken_over(host, argv)
    assert status == 1 and recorded(host)["updater"] == named(NEW)


def test_a_clock_that_breaks_every_download_changes_nothing(host):
    why = b"curl: (60) SSL certificate problem: certificate is not yet valid\n"
    host.curl.defaults[releases.list_url(1)] = scripted(status=60, said=why)
    before = tree(host)
    status, said = started(host, "--now")
    assert status == 1 and "the secure (TLS) connection failed" in said
    # The engine cuts a long reason short; the check says it whole.
    status, said = started(host, "--check")
    assert status == 1 and "certificate is not yet valid" in said
    assert tree(host) == before


# Its parts.


def test_its_module_is_whole_and_its_holder_takes_the_tables_calls_alone():
    module = update.parts(ONE.version).module
    assert hooks.defects(module) == []
    assert module.holds(calls.argv("images"))
    assert not module.holds((str(paths.PODMAN), "system", "prune"))
    with pytest.raises(oneoff.Unsafe):
        update.parts(ONE.version).check(
            Call("x", (str(paths.PODMAN), "run", "x"), 1, 1)
        )


@pytest.mark.parametrize("arguments", [("--now",), ("--check",)])
def test_its_words_are_in_its_own_log(host, arguments):
    installers = host.stat(paths.INSTALL_LOG)
    started(host, *arguments)
    assert b'"product"' in host.read(paths.UPDATE_LOG)
    assert host.stat(paths.INSTALL_LOG) == installers


def test_each_mode_has_its_own_check_of_calls_and_the_portal_its_status_file(host):
    parts = update.parts(ONE.version)
    found = {option: mode.check for option, mode in parts.modes.items()}
    assert found == {"--check": update.only_looks, "--check-host": update.checks_host}
    assert parts.module.status_gid == paths.ACCOUNT_ID


def test_systemd_waits_longer_than_a_stopped_run_needs(host):
    handed_over(host, "--timer")
    asked = [call for call in host.calls if call.locks]
    assert len(asked) > 5
    # A held call ends within its grace, and then once more that after the KILL.
    longest = max(call.grace for call in host.calls)
    assert longest >= oneoff.GRACE
    service = needs.UNITS["parishkit-sync-update.service"].splitlines()
    (stop,) = [line for line in service if line.startswith("TimeoutStopSec=")]
    assert int(stop.partition("=")[2]) > 10 * longest + selfupdate.READ_LIMIT
    assert "ExecStart=/usr/local/sbin/parishkit-sync-update --timer" in service
    for name, text in needs.UNITS.items():
        assert host.read(UNIT_DIR / name) == text.encode()


def test_the_policy_is_roots_or_the_portals():
    where = update.POLICY
    assert str(where.path) == "/etc/parishkit-sync/policy/update-policy.json"
    assert (where.owners, where.campaigns) == ((0, paths.ACCOUNT_ID), False)


def test_its_self_test_answers_an_older_updater_and_changes_nothing(host):
    before = host.snapshot()
    status, said = started(host, "self-test", "1")
    assert status == 0 and host.snapshot() == before
    found = selfupdate.read_line(said.encode())
    assert (found["release"], found["handoffs"]) == (ONE.tag, [1])
    assert found["cosign_pinned"] is True


def test_the_holder_mode_is_the_shared_one(host):
    status = updater.holder_mode(update.parts(ONE.version))(
        [HOLD, "a step", "5.0", "1.0", str(paths.PODMAN), "system", "prune"],
        *(Handed(), host.durable(), {}, None),
        errors=io.StringIO(),
    )
    assert status == updater.USAGE_STATUS and host.calls == []


def test_the_help_names_its_modes_and_its_release(host):
    before = host.snapshot()
    status, said = started(host, "--help")
    assert status == 0 and host.snapshot() == before
    for option in ("--now", "--check", "--check-host"):
        assert f"parishkit-sync-update {option}" in said
    assert said.endswith(f"(parishkit-sync-update {ONE.tag})\n")
    assert "which release's updater an update would hand over to" in said
    assert "it refuses --record-running, and --resume and --despite-schema do" in said


# ``--check``.


def checked(host):
    """A run with ``--check``, which changes its log alone, and calls nothing but curl
    and cosign."""
    before = tree(host)
    status, said = started(host, "--check")
    assert tree(host) == before and not host._handles
    assert {program(call)[0] for call in host.calls} <= set(update.LOOKS)
    assert host.stat(paths.UPDATE_WORK_DIR) is None
    return status, " ".join(said.split())


def test_the_check_says_to_what_an_update_would_hand_over(host):
    status, said = checked(host)
    assert status == 0 and f"says that {ONE.tag} runs" in said
    assert "another release" not in said
    assert f"hand over to the updater of {TWO.tag}" in said and TWO.image in said
    for unseen in ("held stopped", "unfinished", "turned off", "failed here before"):
        assert unseen in said


def test_the_check_goes_by_the_release_that_runs_not_by_the_updaters_own(host):
    # The newer updater took over and then refused: it stays, and Sync is older.
    argv = handed_over(host)
    assert taken_over(host, argv)[0] == 1 and host.read(OWN) == NEW
    status, said = checked(copy(host))
    assert status == 1 and f"says that {ONE.tag} runs" in said
    assert f"is the one of another release, {TWO.tag}" in said
    assert f"{TWO.tag} is the release to install" in said and "only hand over" in said
    listed(host, ONE, TWO, THREE)
    publish(host, THREE, record(THREE, data=NEWEST))
    status, said = checked(copy(host))
    assert status == 0 and f"hand over to the updater of {THREE.tag}" in said, said


def test_the_check_refuses_another_updater_of_its_own_release(host):
    argv = handed_over(host)
    taken_over(host, argv)
    publish(host, TWO, record(TWO, data=b"another"))
    status, said = checked(copy(host))
    assert status == 1 and "names another updater of this release" in said


def test_the_check_says_that_a_database_is_too_large_and_what_to_do(host, monkeypatch):
    database(host, 5)
    assert checked(host)[0] == 0
    monkeypatch.setattr(copies, "LARGEST", 4)
    host.curl.calls.clear()
    status, said = checked(host)
    assert status == 1 and "An update would be refused: Sync's database has" in said
    assert "open Settings, then Logs" in said and host.curl.calls == []
    put(host, "link", DB)
    status, said = checked(host)
    assert status == 1 and "is not a regular file" in said and state.HELP in said


@pytest.mark.parametrize(
    ("data", "words"),
    [
        (None, "state.json is missing."),
        (b"{}\n", "state.json cannot be used: "),
        (b'{"release": "v1"}\n', "which is no release of Sync's."),
    ],
)
def test_the_check_says_that_an_update_needs_the_state(host, data, words):
    host.fs_unlink(paths.STATE)
    if data is not None:
        host.plant(paths.STATE, data, mode=0o600)
    status, said = checked(host)
    assert status == 1 and "An update would be refused: " in said and words in said
    assert ".." not in said and host.curl.calls == []


def test_the_check_rotates_its_log_and_names_the_run_in_each_line(host):
    started(host, "--check")
    host.plant(paths.UPDATE_LOG, b"x" * flow.LOG_CAP, mode=0o600)
    status, said = started(host, "--check")
    assert status == 0, said
    assert host.stat(f"{paths.UPDATE_LOG}.1") is not None
    lines = [json.loads(line) for line in host.read(paths.UPDATE_LOG).splitlines()]
    assert lines and {line["product"] for line in lines} == {"sync"}
    assert len({line["run"] for line in lines}) == 1 and lines[0]["run"]


def test_the_check_says_that_nothing_is_newer(host):
    listed(host, ONE)
    status, said = checked(host)
    assert status == 0 and f"No Sync release newer than {ONE.tag}" in said


@pytest.mark.parametrize(
    "what",
    ["no answer", "no updater named", "another hand-off", "another signer"]
    + ["an unsigned image"],
)
def test_the_check_says_why_an_update_would_be_refused(host, what):
    change, _, words = REFUSED[what]
    change(host)
    status, said = checked(host)
    assert status == 1 and words in said and "Stopped:" not in said, said


def test_the_check_says_why_no_newer_release_fits(host):
    publish(host, TWO, record(TWO, min_from="1.5.0"))
    status, said = checked(host)
    assert status == 1 and f"{TWO.tag} cannot be installed over {ONE.tag}" in said
    assert "Stopped:" not in said


def test_the_check_says_that_it_fetched_cosign_if_it_then_fails(host):
    host.curl.defaults[COSIGN_URL] = scripted(body=host.read(paths.COSIGN))
    host.fs_unlink(paths.COSIGN)
    no_answer(host)
    status, said = started(host, "--check")
    assert status == 1 and "Before this, the updater" in said
    assert host.stat(paths.COSIGN) is not None


@pytest.mark.parametrize(
    "argv",
    [
        calls.argv("images"),
        (str(paths.SYSTEMCTL), "daemon-reload"),
        (str(paths.PODMAN), "run", "x"),
    ],
)
def test_neither_check_can_make_an_updates_call(argv):
    call = Call("x", argv, 1, 1)
    for check in (update.only_looks, update.checks_host):
        with pytest.raises(oneoff.Unsafe):
            check(call)


def test_each_check_takes_its_calls_only_as_they_are():
    curl = Call("x", (str(paths.CURL), "--version"), 1, 1)
    update.only_looks(curl)
    with pytest.raises(oneoff.Unsafe):
        update.only_looks(dataclasses.replace(curl, program_fd=9))
    for argv in update.HOST_CHECKS:
        call = Call("x", argv, 1, 1)
        update.checks_host(call)
        for more in ({"env": (("A", "b"),)}, {"locks": (9,)}, {"program_fd": 9}):
            with pytest.raises(oneoff.Unsafe):
                update.checks_host(dataclasses.replace(call, **more))


# ``--check-host``.


@pytest.fixture
def bare():
    """A server that passes every check, with nothing of Sync's on it."""
    made = Server()
    version = {("version", "--format", "{{.Client.Version}}"): answer("4.9.3\n")}
    curl = made.programs[str(paths.CURL)]
    supported(made, {paths.PODMAN: version, paths.CURL: {}}, needs.ENDPOINTS)
    made.programs[str(paths.CURL)] = curl
    made.programs[str(TIMEDATECTL)].answers[ZONE_ASKED] = answer("America/New_York\n")
    made.plant(OWN, OLD, mode=0o755)
    return made


def test_the_host_check_passes_and_changes_nothing(bare):
    before = bare.snapshot()
    status, said = started(bare, "--check-host")
    assert status == 0 and "Every check passed. Nothing was changed." in said, said
    assert "Update policy" in said and "parishkit-sync-update.timer" in said
    assert "can only hand a run over" in said
    assert bare.snapshot() == before and not bare._handles
    for each in needs.ENDPOINTS:
        assert each in said


@pytest.mark.parametrize(
    ("version", "words"),
    [
        (answer("4.6.2\n"), "4.9.3"),
        (Outcome(125, b"no"), "podman"),
    ],
)
def test_the_host_check_refuses_a_podman_that_will_not_do(bare, version, words):
    answers_of = bare.programs[str(paths.PODMAN)].answers
    answers_of[("version", "--format", "{{.Client.Version}}")] = version
    status, said = started(bare, "--check-host")
    assert status == 1 and words in said
