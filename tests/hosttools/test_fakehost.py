"""The shared fake host against the real one's interface (tier L).

The host-tooling spec's Testing (The host boundary): the flows get a
``Host`` on the machine and a ``FakeHost`` in tests, so the fake must
answer everything the real one does, deterministically. Constructing the
real ``Host`` touches nothing; its clocks, token and user ID are read
here only to check their forms. Both are given a product's check of
every call; here, one that refuses nothing (``fakehost.unchecked``). A
product's own fake host, with its check and fake programs, is tested
with the product's tests.
"""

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

from .fakefs import FakeFilesystem, token
from .fakehost import EPOCH, HARNESS_ONLY, FakeHost, unchecked
from .fakeprogram import Outcome, ended
from .neutral import EXAMPLE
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
    assert public(FakeHost()) - HARNESS_ONLY <= public(Host(unchecked))
    assert not HARNESS_ONLY & public(Host(unchecked))
    assert public(FakeHost()) >= HARNESS_ONLY


def test_both_hosts_are_filesystems_durable_works_over():
    assert issubclass(Host, Disk) and issubclass(Disk, durable.Filesystem)
    assert issubclass(FakeHost, FakeFilesystem)
    for host in (Host(unchecked), FakeHost()):
        store = host.durable()
        assert store.fs is host


def test_the_real_hosts_answers_have_the_forms_the_flows_expect():
    host = Host(unchecked)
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


class Refused(Exception):
    """What the example check below raises."""


def refuse_other(call):
    """A product's check, for the example: it refuses any program but
    curl, as the real host's check refuses before anything starts."""
    if call.argv[0] != "/usr/bin/curl":
        raise Refused(call.argv[0])


def test_the_products_check_comes_before_a_call_is_noted_and_survives_a_reboot():
    # The real host is given the product's check of every call and runs
    # it first; so does the fake, so a refused call is never noted (nor
    # given to a fake program), and a rebooted fake keeps the check.
    host = FakeHost(call_check=refuse_other)
    host.plant_dir("/srv")
    with pytest.raises(Refused):
        host.run(Call("x", ("/usr/bin/other",), 5, 1))
    assert host.calls == []
    assert FakeHost().call_check is unchecked
    for rebooted in host.reboots():
        assert rebooted.call_check is refuse_other
        with pytest.raises(Refused):
            rebooted.run(Call("x", ("/usr/bin/other",), 5, 1))
        assert rebooted.calls == []


def test_a_call_of_a_program_with_no_fake_fails_the_test():
    # Curl's is the shared fake's one program; a product's fake host adds
    # its own, and anything else is reached by no tier L test.
    host = FakeHost()
    assert set(host.programs) == {"/usr/bin/curl"}
    with pytest.raises(AssertionError, match="has no fake"):
        host.run(Call("x", ("/usr/bin/other",), 5, 1))


def test_a_call_through_a_held_descriptor_runs_what_it_was_opened_on():
    # As the kernel runs the file open at the descriptor: the bytes held,
    # though another file has since taken the name; by its name, the
    # other. Opened by its path or through a walk's descriptors alike,
    # its directory opened or made.
    host = FakeHost()
    # The one program a call may run through a held descriptor: a
    # product's pinned cosign (``Layout.held_programs``).
    cosign = EXAMPLE.cosign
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
        Host(unchecked, supervisor).answer("it", "go on? ")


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
        got = Host(unchecked, supervisor).answer(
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
        Host(unchecked, supervisor).answer("the confirmation", "go on? ")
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
    for host in (Host(unchecked, Supervisor(Fake(), None, held=())), FakeHost()):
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


@pytest.mark.parametrize(
    ("fails", "error"),
    [
        ("execve", ValueError("embedded null byte")),
        ("execve", OSError(errno.EACCES, "Permission denied")),
        ("set_inheritable", OSError(errno.EBADF, "Bad file descriptor")),
    ],
)
def test_a_real_exec_that_fails_anywhere_puts_everything_back(
    monkeypatch, fails, error
):
    # Review A's P3-2: whatever fails, the handlers, the wakeup descriptor
    # and the locks' close-on-exec are as before, and the error is raised.
    # The real ``Syscalls.replace``, with ``os`` and ``signal`` replaced in
    # its module alone: nothing is run, signalled or changed.
    done = []

    def set_inheritable(fd, flag):
        done.append(("inheritable", fd, flag))
        if fails == "set_inheritable" and flag and fd == 4:
            raise error

    def execve(program, argv, environment):
        done.append(("execve", program))
        raise error

    fake_os = type("FakeOs", (), {})()
    fake_os.set_inheritable, fake_os.execve = set_inheritable, execve
    fake_signal = type("FakeSignal", (), {"SIG_DFL": "default"})()
    fake_signal.signal = lambda signum, handler: done.append(("signal", handler))
    fake_signal.set_wakeup_fd = lambda fd, **_: done.append(("wakeup", fd))
    monkeypatch.setattr(syscalls, "os", fake_os)
    monkeypatch.setattr(syscalls, "signal", fake_signal)
    machine = syscalls.Syscalls()
    machine._wakeup = (8, 9)
    with pytest.raises(type(error)):
        machine.replace(["/usr/bin/python3", "x"], {}, (3, 4, 5), "counting")
    # The last acts: the wakeup descriptor and the handlers back, and every
    # lock close-on-exec again.
    count = len(syscalls.INTERRUPTS)
    assert done[-(4 + count) :] == [
        ("wakeup", 9),
        *[("signal", "counting")] * count,
        ("inheritable", 3, False),
        ("inheritable", 4, False),
        ("inheritable", 5, False),
    ]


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


def under_srv(number=None):
    """A file under /srv, or its ``number``th temporary name."""
    name = "f" if number is None else f".f.{token(number)}.tmp"
    return PurePosixPath("/srv") / name
