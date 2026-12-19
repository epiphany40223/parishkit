"""The fake host against the real one's interface (tier L).

The host-tooling spec's Testing (The host boundary): the flows get a
``Host`` on the machine and a ``FakeHost`` in tests, so the fake must
answer everything the real one does, deterministically. Constructing the
real ``Host`` touches nothing; its clocks, token and user ID are read
here only to check their forms.
"""

import dataclasses
import errno
import os
import signal
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import durable, syscalls
from parishkit.hosttools import host as real
from parishkit.hosttools.host import Disk, Host
from parishkit.hosttools.supervise import (
    BadAnswer,
    Call,
    Interrupted,
    NoTerminal,
    Supervisor,
    Unanswered,
)
from parishkit.hosttools.supervise import question as supervise_question
from parishkit.sync.host import oneoff, paths, release

from . import fakecosign, structure
from .fakefs import FakeFilesystem, token
from .fakehost import EPOCH, HARNESS_ONLY, FakeHost
from .fakepodman import Container, Outcome, ended
from .test_supervise import START, Fake, Keyboard


def public(kind):
    """The public names a class or instance has."""
    return {name for name in dir(kind) if not name.startswith("_")}


def test_the_fake_host_has_everything_the_real_one_has():
    assert public(Host) - public(Disk) <= public(FakeHost())
    # And every filesystem primitive, so durable can be given either.
    assert public(durable.Filesystem) <= public(FakeHost())


def test_the_fake_host_has_nothing_the_real_one_lacks_but_the_harnesss():
    # A flow that called a harness name (host.read for the store's read)
    # would pass every tier L test and fail on the machine: each such name
    # is listed, so a new one is a decision, and the real host has none.
    assert public(FakeHost()) - HARNESS_ONLY <= public(Host)
    assert not HARNESS_ONLY & public(Host)
    assert public(FakeHost()) >= HARNESS_ONLY


def test_both_hosts_are_filesystems_durable_works_over():
    assert issubclass(Host, Disk) and issubclass(Disk, durable.Filesystem)
    assert issubclass(FakeHost, FakeFilesystem)
    for host in (Host(oneoff.check), FakeHost()):
        store = host.durable()
        assert store.fs is host


def test_the_real_hosts_answers_have_the_forms_the_flows_expect():
    host = Host(oneoff.check)
    first, second = host.clock(), host.clock()
    assert second >= first
    assert host.now() > EPOCH
    made = host.token()
    assert durable.leftover_of(f".x.{made}.tmp") == "x"
    assert host.token() != made
    assert host.euid() == os.geteuid()


def test_a_fake_host_is_deterministic():
    runs = []
    for _ in range(2):
        host = FakeHost(uid=7)
        runs.append((host.clock(), host.now(), host.token(), host.euid()))
    assert runs[0] == runs[1] == (100.0, EPOCH, token(1), 7)


def test_durable_over_a_fake_host_uses_its_tokens_and_the_power_cut_model():
    host = FakeHost()
    host.plant_dir("/srv")
    host.durable().write(under_srv(), b"data\n")
    assert host.operations[0] == ("fs_create", under_srv(1), 0o600, 0, 0)
    assert {r.read(under_srv()) for r in host.reboots()} == {b"data\n"}


def test_a_fake_host_reboots_into_fake_hosts():
    host = FakeHost(uid=7)
    host.architecture = "aarch64"
    host.plant_dir("/srv")
    rebooted = host.reboots()
    assert {type(r) for r in rebooted} == {FakeHost}
    assert {r.machine() for r in rebooted} == {"aarch64"}
    assert {r.euid() for r in rebooted} == {7}


def test_podmans_images_and_containers_outlast_a_reboot_none_running():
    # As in /var/lib/containers: a pulled image stays, and so does a
    # one-off a killed host command left (its --rm never ran), Exited.
    host = FakeHost()
    host.plant_dir("/srv")
    image = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "c" * 64
    left = "parishkit-sync-run-77-00000000000000ff"
    host.podman.images.add(image)
    host.podman.volumes.add("parishkit-sync-data")
    host.podman.containers[left] = Container(image)
    rebooted = host.reboots()
    assert rebooted
    for after in rebooted:
        assert after.podman.images == {image}
        assert after.podman.volumes == {"parishkit-sync-data"}
        assert after.podman.containers == {left: Container(image, running=False)}
        # Copies: the host before the reboot is as it was, and each
        # rebooted host's Podman is its own.
        assert after.podman.containers is not host.podman.containers
        assert after.programs[str(paths.PODMAN)] is after.podman
    assert host.podman.containers[left].running


def test_dpkgs_packages_outlast_a_reboot():
    host = FakeHost()
    host.plant_dir("/srv")
    host.apt.installed["curl"] = "half-configured"
    for after in host.reboots():
        assert after.apt.installed == host.apt.installed
        assert after.apt.installed is not host.apt.installed
        assert after.programs[str(paths.APT_GET)] is after.apt


@pytest.mark.parametrize(
    "argv",
    [
        ("/usr/bin/apt-get", "update"),
        ("/usr/bin/apt-get", "-o", "DPkg::Lock::Timeout=600", "upgrade"),
        ("/usr/bin/dpkg-query", "-W", "curl"),
    ],
)
def test_the_fake_apt_fails_what_it_does_not_model(argv):
    with pytest.raises(AssertionError, match="the fake apt does not model"):
        FakeHost().run(Call("x", argv, 5, 1))


def test_a_call_through_a_held_descriptor_runs_what_it_was_opened_on():
    # As the kernel runs the file open at the descriptor: the bytes held,
    # though another file has since taken the name; by its name, the
    # other. Opened by its path or through a walk's descriptors alike,
    # its directory opened or made.
    host = FakeHost()
    cosign = paths.COSIGN
    host.plant_dir(cosign.parent.parent)
    walked = host.fs_open_dir(None, "/")
    for name in cosign.parts[1:-2]:
        walked = host.fs_open_dir(walked, name)
    made = host.fs_mkdir_at(walked, cosign.parent.name, 0o755, 0, 0)
    host.plant(cosign, b"checked", mode=0o755)
    walked = host.fs_open_dir(walked, cosign.parent.name)
    held = [host.durable().open_read(cosign)]
    held += [host.fs_open_read_at(at, "cosign") for at in (walked, made)]
    host.place(cosign, b"swapped", mode=0o755, fresh=True)
    seen = []

    def program(argv, call):
        """Note what was run, and end."""
        seen.append((argv, host.executed(call)))
        return ended(Outcome(), call)

    host.programs[str(cosign)] = program
    for fd in held:
        host.run(Call("x", (str(cosign), "a"), 5, 1, program_fd=fd))
    assert seen == [((str(cosign), "a"), b"checked")] * 3
    assert host.executed(Call("x", (str(cosign),), 5, 1)) == b"swapped"
    assert host.executed(Call("x", ("/srv/none",), 5, 1)) is None
    # A descriptor of another file than argv[0] names is not modelled (M1).
    host.plant("/srv/other", b"other", mode=0o755)
    other = host.durable().open_read(PurePosixPath("/srv/other"))
    # Nor is one of a directory, or one open for writing.
    written = host.fs_create(PurePosixPath("/srv/written"), 0o755, 0, 0)
    for unmodelled in (other, walked, written):
        with pytest.raises(AssertionError, match="the fake host does not model"):
            host.run(Call("x", (str(cosign),), 5, 1, program_fd=unmodelled))
    # One not open cannot be passed on (EBADF).
    with pytest.raises(OSError) as raised:
        host.run(Call("x", (str(cosign),), 5, 1, program_fd=written + 100))
    assert raised.value.errno == errno.EBADF
    # None of them was run, or noted as a call.
    assert len(seen) == len(host.calls) == 3
    # Not even a directory at cosign's own path.
    other_host = FakeHost()
    other_host.plant_dir(cosign)
    at = other_host.fs_open_dir(None, "/")
    for name in cosign.parts[1:]:
        at = other_host.fs_open_dir(at, name)
    with pytest.raises(AssertionError, match="the fake host does not model"):
        other_host.run(Call("x", (str(cosign),), 5, 1, program_fd=at))


# The fake cosign: the release workflow's three checks, and nothing else.

IMAGE = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "a" * 64
WHO = release.identity("1.2.3")


# cosign's HOME as the installer makes it: (kind, mode, uid, gid).
HOME = ("dir", 0o700, 0, 0)


def cosigned(home=HOME, **settings):
    """A fake host with the fakes' cosign, its HOME planted as ``home``
    says (None: not at all; the working directory is there, root's
    0700, either way), and the three checks of ``IMAGE`` through
    cosign's descriptor, each with ``settings``."""
    host = FakeHost()
    host.plant(paths.COSIGN, fakecosign.BINARY, mode=0o755)
    host.plant_dir(paths.WORK_DIR, mode=0o700)
    if home is not None:
        kind, mode, uid, gid = home
        plant = host.plant_dir if kind == "dir" else host.plant
        plant(paths.COSIGN_HOME, mode=mode, uid=uid, gid=gid)
    fd = host.durable().open_read(paths.COSIGN)
    calls = release.verify_calls(IMAGE, WHO, fd)
    return host, [dataclasses.replace(call, **settings) for call in calls]


def test_the_fake_cosign_answers_each_check_signed_or_not_and_keeps_a_cache():
    host, calls = cosigned()
    issuer = release.OIDC_ISSUER
    host.cosign.signed[IMAGE] = {
        (fakecosign.SIGNATURE, WHO, issuer),
        (release.PROVENANCE, WHO, issuer),
        (release.SBOM, release.identity("1.2.4"), issuer),
    }
    results = [host.run(call) for call in calls]
    assert [result.ended.status for result in results] == [0, 0, 1]
    said = f"\nVerification for {IMAGE} --\nThe following checks were performed"
    assert results[0].output.startswith(said.encode())
    assert results[2].output.startswith(b"Error: no matching attestations: ")
    host.cosign.signed[IMAGE] = {(fakecosign.SIGNATURE, WHO, "https://other")}
    assert host.run(calls[0]).output.startswith(b"Error: no matching signatures: ")
    assert host.cosign.calls == [call.argv for call in calls] + [calls[0].argv]
    # Sigstore's trust root, under HOME, as cosign keeps it: its own
    # directories root's 0755, its file root's 0644.
    cache = paths.COSIGN_HOME.joinpath(*fakecosign.CACHE)
    assert host.read(cache) == b'{"signed": {}}\n'
    assert host.stat(cache) == ("file", 0o644, 0, 0)
    for directory in (cache.parent, cache.parent.parent, cache.parents[2]):
        assert host.stat(directory) == ("dir", 0o755, 0, 0)
    host.cosign.scripted.append(Outcome(timed_out=True))
    assert host.run(calls[1]).ended.timed_out


@pytest.mark.parametrize(
    "argv",
    [
        ("verify", IMAGE),
        ("verify", "--certificate-oidc-issuer", release.OIDC_ISSUER)
        + ("--certificate-identity", WHO, IMAGE),
        ("verify", "--timeout", "1m", "--certificate-identity", WHO)
        + ("--certificate-oidc-issuer", release.OIDC_ISSUER, IMAGE),
        ("verify", "--certificate-identity", WHO)
        + ("--certificate-oidc-issuer-regexp", ".*", IMAGE),
        ("verify-attestation", "--type", "spdxjson", "--certificate-identity", WHO)
        + ("--certificate-oidc-issuer", release.OIDC_ISSUER, IMAGE),
        ("sign", "--yes", IMAGE),
    ],
)
def test_the_fake_cosign_fails_what_it_does_not_model(argv):
    host, (call, *_) = cosigned()
    with pytest.raises(AssertionError, match="the fake cosign does not model"):
        host.run(dataclasses.replace(call, argv=(str(paths.COSIGN), *argv)))


@pytest.mark.parametrize(
    "home",
    [None, ("dir", 0o755, 0, 0), ("dir", 0o700, 10001, 0), ("file", 0o700, 0, 0)],
)
def test_the_fake_cosign_needs_a_home_of_roots_alone(home):
    host, (call, *_) = cosigned(home)
    host.cosign.signed[IMAGE] = {(fakecosign.SIGNATURE, WHO, release.OIDC_ISSUER)}
    for env in (call.env, ()):
        result = host.run(dataclasses.replace(call, env=env))
        assert result.ended.status == 1 and b"$HOME" in result.output
    assert host.names(paths.WORK_DIR) == ([] if home is None else ["home"])


def test_the_fake_cosign_is_stopped_for_its_output_unless_quiet():
    host, (call, *_) = cosigned(quiet=False)
    host.cosign.signed[IMAGE] = {(fakecosign.SIGNATURE, WHO, release.OIDC_ISSUER)}
    assert host.run(call).ended.overflowed


def test_the_fake_cosign_runs_only_as_the_fakes_cosign_it_was_opened_as():
    host, (call, *_) = cosigned()
    host.cosign.signed[IMAGE] = {(fakecosign.SIGNATURE, WHO, release.OIDC_ISSUER)}
    host.place(paths.COSIGN, b"\x7fELF another", mode=0o755, fresh=True)
    # Through the descriptor, the file checked; by its name, the other.
    assert host.run(call).ended.status == 0
    by_name = host.run(dataclasses.replace(call, program_fd=None))
    assert by_name.ended.status == 126 and b"cannot execute" in by_name.output


def call(host, program, *arguments):
    """Run ``program`` with ``arguments`` on the fake host; return its
    status and output."""
    result = host.run(Call("x", (str(program), *arguments), 5, 1))
    return result.ended.status, result.output


def test_the_fake_getent_answers_by_name_or_number_and_2_for_no_entry():
    host = FakeHost()
    assert host.machine() == host.architecture == "x86_64"
    host.getent.accounts["parishkit-sync"] = (10001, 10002)
    host.getent.groups["staff"] = 50
    entry = (0, b"parishkit-sync:x:10001:10002:::\n")
    assert call(host, paths.GETENT, "passwd", "10001") == entry
    assert call(host, paths.GETENT, "passwd", "parishkit-sync") == entry
    assert call(host, paths.GETENT, "group", "50") == (0, b"staff:x:50:\n")
    assert call(host, paths.GETENT, "group", "staff") == (0, b"staff:x:50:\n")
    # A key of digits is a number only, as glibc's getent reads it.
    host.getent.accounts["777"] = (5, 5)
    assert call(host, paths.GETENT, "passwd", "5")[0] == 0
    for database, key in (("passwd", "777"), ("passwd", "staff"), ("group", "9")):
        assert call(host, paths.GETENT, database, key) == (2, b"")
    listed = b"parishkit-sync:x:10001:10002:::\n777:x:5:5:::\n"
    assert call(host, paths.GETENT, "passwd") == (0, listed)
    assert call(host, paths.GETENT, "group") == (0, b"staff:x:50:\n")
    # A name's addresses, three lines each as glibc writes them, the
    # name on the first; 2 for a name it has none for.
    host.getent.names = {"a.example.org": ["2001:db8::7", "203.0.113.7"]}
    assert call(host, paths.GETENT, "ahosts", "a.example.org") == (
        0,
        b"2001:db8::7     STREAM a.example.org\n2001:db8::7     DGRAM  \n"
        b"2001:db8::7     RAW    \n203.0.113.7     STREAM \n"
        b"203.0.113.7     DGRAM  \n203.0.113.7     RAW    \n",
    )
    assert call(host, paths.GETENT, "ahosts", "b.example.org") == (2, b"")
    for unmodelled in (("ahosts",), ("hosts", "a.example.org"), ("passwd", "a", "b")):
        with pytest.raises(AssertionError, match="does not model"):
            call(host, paths.GETENT, *unmodelled)


def test_the_fake_systemctl_lists_jobs_one_a_line_and_nothing_for_none():
    host = FakeHost()
    listing = ("list-jobs", "--no-legend", "--no-pager")
    assert call(host, paths.SYSTEMCTL, *listing) == (0, b"")
    asked = []
    host.systemctl.during = asked.append
    host.systemctl.jobs = [
        (12, "a.service", "start", "running"),
        (7, "b.timer", "stop", "waiting"),
    ]
    listed = b"    12 a.service start running\n     7 b.timer stop waiting\n"
    host.systemctl.finish_after = 2
    assert call(host, paths.SYSTEMCTL, *listing) == (0, listed)
    assert call(host, paths.SYSTEMCTL, *listing) == (0, listed)
    assert asked == host.calls[1:]
    assert call(host, paths.SYSTEMCTL, *listing) == (0, b"")
    # is-active --quiet: by its status alone, 3 for any unit not active.
    host.systemctl.active = {"a.service"}
    assert call(host, paths.SYSTEMCTL, "is-active", "--quiet", "a.service") == (0, b"")
    assert call(host, paths.SYSTEMCTL, "is-active", "--quiet", "b.service") == (3, b"")
    for unmodelled in (
        ("list-jobs",),
        ("list-jobs", "--no-legend"),
        ("is-active", "x"),
        ("is-active", "--quiet"),
        ("is-active", "--quiet", "a.service", "b.service"),
    ):
        with pytest.raises(AssertionError, match="does not model"):
            call(host, paths.SYSTEMCTL, *unmodelled)


def test_the_real_host_names_the_kernels_own_files_and_never_blocks_on_its_terminal():
    # Standard input's terminal is opened again by the kernel's name for
    # it, to write the question and read the answer, never blocking,
    # never as a controlling terminal, and for no child (B-14); the
    # tables are proc_pid_net(5)'s and proc_swaps(5)'s.
    assert real.STANDARD_INPUT == "/proc/self/fd/0"
    assert real.ANSWER == os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC
    assert real.SOCKETS == {"tcp": "/proc/net/tcp", "tcp6": "/proc/net/tcp6"}
    assert real.SWAPS == "/proc/swaps"


def test_an_interrupted_run_asks_nothing_and_ends_interrupted_not_for_its_terminal():
    # Where tier L runs, standard input opens as no terminal: without
    # the check first, this would be NoTerminal.
    supervisor = Supervisor(Fake(), None, held=())
    supervisor.prepare()
    supervisor.interrupts.handle(signal.SIGTERM)
    with pytest.raises(Interrupted):
        Host(oneoff.check, supervisor).answer("it", "go on? ")


class HostOs:
    """``os`` as host.py alone sees it, with some names replaced: no
    other module's calls are touched."""

    def __init__(self, **replaced):
        self.__dict__.update(replaced)

    def __getattr__(self, name):
        return getattr(os, name)


BLOCKED = BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable")


def answered(monkeypatch, typed=(), writes=(), newline=None, **settings):
    """Ask through the real host over a ``Keyboard`` with ``typed``.
    Tier L has no terminal: the reopen is replaced, and host.py's
    writes and closes noted. The question's tries end as ``writes``
    give, in order (a count or an error), then whole; a newline's write
    raises ``newline``, if set. How it ended (the answer, or the
    refusal's type), the keyboard and the lines recorded."""
    signals = list(settings.pop("signals_at", ()))  # a parameter's own list
    keyboard = Keyboard(typed=list(typed), signals_at=signals, **settings)
    supervisor = Supervisor(keyboard, None, held=())
    supervisor.prepare()
    tries = list(writes)

    def write(fd, data):
        """Note a write, which ends as scripted."""
        keyboard.events.append(("write", fd, data, keyboard.clock))
        outcome = newline if data == b"\n" else (tries.pop(0) if tries else None)
        if isinstance(outcome, OSError):
            raise outcome
        return len(data) if outcome is None else outcome

    close = lambda fd: keyboard.events.append(("close", fd))  # noqa: E731
    monkeypatch.setattr(real, "terminal_input", lambda what: 7)
    monkeypatch.setattr(real, "os", HostOs(write=write, close=close))
    recorded = []
    try:
        got = Host(oneoff.check, supervisor).answer(
            "the confirmation", "go on? ", 5, recorded.append
        )
    except (BadAnswer, Unanswered, Interrupted, NoTerminal) as refusal:
        got = NoTerminal if isinstance(refusal, NoTerminal) else type(refusal)
    return got, keyboard, recorded


@pytest.mark.parametrize("newline", [None, BLOCKED])
@pytest.mark.parametrize(
    ("typed", "settings", "answer", "ended"),
    [
        ([(START + 3, b"yes\n")], {}, "yes", None),
        ([(START + 3, b"\xff\n")], {}, BadAnswer, None),
        # A line read whole and then ended late or by a signal: the
        # terminal echoed its end, so no newline follows it.
        ([(START + 4, b"yes\n")], {"read_takes": 2.0}, Unanswered, None),
        ([(START + 3, b"yes\n")], {"signals_at": [(START + 3, 15)]}, Interrupted, None),
        # No line was typed: the question's own line is ended, once,
        # so that the refusal that follows starts a line of its own;
        # after an interrupt too (N-7).
        ([(START + 3, b"")], {}, None, START + 3),
        ([(START + 3, b"yes")], {}, None, START + 3),
        ([], {}, Unanswered, START + 5),
        ([], {"signals_at": [(START + 2, 15)]}, Interrupted, START + 2),
    ],
)
def test_the_question_is_written_once_to_the_answers_own_terminal(
    monkeypatch, typed, settings, answer, ended, newline
):
    # The question goes to the descriptor the answer is read from, once
    # the terminal is ready (what was typed before is discarded) and
    # before the wait; never to standard output.
    got, keyboard, recorded = answered(monkeypatch, typed, newline=newline, **settings)
    assert got == answer
    assert keyboard.events[1:3] == [
        ("ready", "the confirmation", 7),
        ("write", 7, b"go on? ", START),
    ]
    last = [("write", 7, b"\n", ended)] if ended else []
    assert keyboard.events[-2 - len(last) :] == [
        ("flush", "the confirmation", 7),
        *last,
        ("close", 7),
    ]
    assert len(keyboard.kinds("write")) == 1 + len(last) and recorded == []


@pytest.mark.parametrize(
    ("writes", "answer", "count", "ended"),
    [
        ([BLOCKED, BLOCKED], "yes", 3, None),
        # Taken only at the limit: refused, never written, so no line
        # is ended (the 21st write would have taken it).
        ([BLOCKED] * 20, NoTerminal, 20, None),
        # A part taken on a retry is shown, and its line ended (N-2).
        ([BLOCKED, 3], NoTerminal, 2, START + 0.25),
        ([0], NoTerminal, 1, None),
    ],
)
def test_a_question_tried_again_is_shown_once_and_its_tries_noted_once(
    monkeypatch, writes, answer, count, ended
):
    typed = [(START + 3, b"yes\n")]
    got, keyboard, recorded = answered(monkeypatch, typed, writes)
    assert got == answer
    questions = [event for event in keyboard.kinds("write") if event[2] != b"\n"]
    assert len(questions) == count
    newlines = [event[3] for event in keyboard.kinds("write") if event[2] == b"\n"]
    assert newlines == ([ended] if ended else [])
    tries = f"The question for the confirmation was tried {count} times."
    assert recorded == ([] if count == 1 else [tries])
    assert keyboard.events[-1] == ("close", 7)


def test_a_signal_in_the_wait_to_show_the_question_ends_no_line(monkeypatch):
    signal_at = [(START + 0.6, signal.SIGTERM)]
    got, keyboard, recorded = answered(
        monkeypatch, (), [BLOCKED] * 20, signals_at=signal_at
    )
    assert got == Interrupted and keyboard.events[-1] == ("close", 7)
    assert [event[2] for event in keyboard.kinds("write")] == [b"go on? "] * 3
    assert recorded == ["The question for the confirmation was tried 3 times."]


def test_a_question_never_shown_leaves_no_line_to_end(monkeypatch):
    keyboard = Keyboard(not_ready=NoTerminal("run it in the foreground"))
    supervisor = Supervisor(keyboard, None, held=())
    supervisor.prepare()
    written = []
    seen = HostOs(write=lambda *given: written.append(given), close=lambda fd: None)
    monkeypatch.setattr(real, "terminal_input", lambda what: 7)
    monkeypatch.setattr(real, "os", seen)
    with pytest.raises(NoTerminal, match="run it in the foreground"):
        Host(oneoff.check, supervisor).answer("the confirmation", "go on? ")
    assert written == []


SHORT = (
    "it could not be asked: the terminal took only {} of the question's 7 "
    "bytes (its output is stopped or full), and the rest is never waited for"
)


@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        # Nothing taken: tried again (``Supervisor.read_answer``).
        (BLOCKED, False),
        (
            OSError(errno.EIO, "Input/output error"),
            "it could not be asked: the question could not be written to the "
            "terminal (Input/output error)",
        ),
        (
            OSError("\x1b[2Jtext of its own"),
            "it could not be asked: the question could not be written to the "
            "terminal (no reason given)",
        ),
        (3, SHORT.format(3)),
        (0, SHORT.format(0)),
        (7, True),
    ],
)
def test_one_show_is_one_write_taken_not_taken_cut_short_or_refused(
    monkeypatch, outcome, said
):
    writes = []

    def write(fd, data):
        """One write, which ends as ``outcome``: a count, or an error."""
        writes.append((fd, data))
        if isinstance(outcome, OSError):
            raise outcome
        return outcome

    monkeypatch.setattr(real, "os", HostOs(write=write))
    if isinstance(said, bool):
        assert real.show("it", 7, b"go on? ") is said
    else:
        with pytest.raises(NoTerminal) as refused:
            real.show("it", 7, b"go on? ")
        assert str(refused.value) == said
        # Only a part shown is cut short: its line is then ended.
        assert isinstance(refused.value, real.CutShort) == (outcome == 3)
    assert writes == [(7, b"go on? ")]


@pytest.mark.parametrize(
    "text", ["", "go\non? ", "go on?\x1b[2J", "\x7f", "é" * 513, "y" * 1025]
)
def test_a_question_is_one_printable_line_of_at_most_1024_bytes(text):
    for host in (Host(oneoff.check, Supervisor(Fake(), None, held=())), FakeHost()):
        host.answers = ["yes"]
        with pytest.raises(ValueError, match="^it: a question is one printable line"):
            host.answer("it", text)
        # Refused before anything is asked or looked at.
        assert host.answers == ["yes"]
    assert supervise_question("it", "é" * 512) == "é".encode() * 512
    assert supervise_question("it", "y" * 1024) == b"y" * 1024


@pytest.mark.parametrize(
    ("error", "read"),
    [
        (OSError(errno.EIO, "Input/output error"), b""),
        (BlockingIOError(errno.EAGAIN, "Resource temporarily unavailable"), None),
        (OSError(errno.EBADF, "Bad file descriptor"), OSError),
    ],
)
def test_a_read_of_a_terminal_that_is_gone_is_the_end_of_input(error, read):
    # EIO is what Linux gives a read of a terminal that is gone (tier
    # P's hung-up pty reads 0 bytes instead); nothing typed is None;
    # any other error is an error. os.read is replaced for the one call.
    def fails(fd, size):
        """A read that fails as ``error``."""
        assert (fd, size) == (7, 4096)
        raise error

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(syscalls.os, "read", fails)
        if read is OSError:
            with pytest.raises(OSError, match="Bad file descriptor"):
                syscalls.Syscalls().read_line(7)
        else:
            assert syscalls.Syscalls().read_line(7) == read


def test_the_fake_host_answers_a_question_as_scripted_and_notes_its_text():
    host = FakeHost()
    host.answers = ["yes", None, Unanswered("it", 600.0, 600.0), Interrupted(15)]
    assert host.answer("it", "one? ") == "yes"
    assert host.answer("it", "two? ", 5) is None
    with pytest.raises(Unanswered):
        host.answer("it", "three? ")
    # Whatever the real host raises is raised as it is, an interrupt too.
    with pytest.raises(Interrupted):
        host.answer("it", "four? ")
    assert host.asked == [
        ("it", "one? ", 600.0),
        ("it", "two? ", 5),
        ("it", "three? ", 600.0),
        ("it", "four? ", 600.0),
    ]
    with pytest.raises(AssertionError, match="no answer is scripted for it"):
        host.answer("it", "five? ")


def test_the_wall_clock_does_not_go_back_across_a_reboot():
    host = FakeHost()
    host.plant_dir("/srv")
    host.wall.now += 3600
    assert {r.now() for r in host.reboots()} == {host.now()}


def test_the_fake_hosts_harness_is_held_to_the_structural_rules():
    # Its modules are among those the structural tests read, under rules of
    # their own: none may hold a host path, write or reach the machine.
    assert {"harness.fakefs", "harness.fakehost"} <= set(structure.modules())
    assert structure.dotted("harness.fakehost") == FakeHost.__module__


def under_srv(number=None):
    """A file under /srv, or its ``number``th temporary name."""
    name = "f" if number is None else f".f.{token(number)}.tmp"
    return PurePosixPath("/srv") / name
