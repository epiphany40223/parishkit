"""supervise's decisions, against a recording Syscalls (tier L).

The fake models process groups on a fake clock: a leader and its members,
each ending on its own after a time, on TERM, on KILL, or never (stuck in
the kernel). A member's end wakes no wait, as with a pidfd; a scheduled
signal calls the installed handler and wakes the wait, as the wakeup
descriptor does. Nothing here starts a process or sends a signal: the
guard holds every test to that.
"""

import contextlib
import math
import signal
from dataclasses import dataclass, field

import pytest

from parishkit.hosttools import supervise
from parishkit.hosttools.supervise import (
    BadAnswer,
    Call,
    Ended,
    Interrupted,
    NoTerminal,
    Refused,
    Unanswered,
    Unfinished,
)

from .neutral import EXAMPLE

START = 1000.0
ME = 100  # the tool's own PID and group


class Execed(BaseException):
    """The fake's exec, which succeeded: nothing after it runs in this
    process, so nothing may catch it as a failure."""


@dataclass
class Process:
    """A fake process: ``runs_for`` seconds then ends with ``status`` (None
    runs until signalled); ``on_term`` ends it on TERM; ``on_kill=False``
    is a process stuck in the kernel."""

    runs_for: float | None = None
    status: int = 0
    on_term: bool = True
    on_kill: bool = True
    ended: int | None = None


@dataclass
class Group:
    """A fake process group: the leader a spawn started, and the members it
    started in its group."""

    leader: Process
    members: list
    started: float
    reaped: bool = False

    def everyone(self):
        return [self.leader, *self.members]


@dataclass
class Fake(supervise.Syscalls):
    """Records every call supervise makes, in order."""

    programs: list = field(default_factory=list)
    signals_at: list = field(default_factory=list)
    during_spawn: int | None = None
    next_pid: int = 4242
    pgrp: int = ME
    moved: dict = field(default_factory=dict)
    moves_on_term: dict = field(default_factory=dict)
    unwatched: bool = False
    fail_ended_once: Exception | None = None
    fail_hand_over: Exception | None = None
    fail_release: Exception | None = None
    clock: float = START
    events: list = field(default_factory=list)
    groups: dict = field(default_factory=dict)
    handler: object = None
    waits: int = 0
    # Bytes a second the last call started writes to its output file, and
    # each size supervise asked for, as (descriptor, clock).
    output_rate: float = 0.0
    output_most: int | None = None
    output_started: float = START
    sizes: list = field(default_factory=list)
    # Sizes the output file jumps to, each (seconds after the start, size):
    # a burst written between two polls.
    output_jumps: list = field(default_factory=list)
    # The exec (``replace``): what it fails with, if anything; a test's
    # look at the world it starts in; a signal sent while it is blocked.
    fail_replace: Exception | None = None
    on_replace: object = None
    pending: int | None = None

    def program(self, leader=None, *members):
        """Queue what the next spawn starts."""
        self.programs.append((leader or Process(runs_for=1), list(members)))

    def prepare(self, handler):
        self.events.append(("prepare",))
        self.handler = handler

    def spawn(self, call):
        """Start the next queued program as a group, delivering a signal
        meanwhile if one is set to arrive during the start."""
        self.events.append(("spawn", call.argv))
        self.output_started = self.clock
        leader, members = self.programs.pop(0) if self.programs else (Process(1), [])
        pid = self.next_pid
        self.next_pid += 1
        self.groups[pid] = Group(leader, members, self.clock)
        if self.during_spawn is not None:
            # A signal arriving while the child is being started.
            self.handler(self.during_spawn)
            self.during_spawn = None
        return pid, None if self.unwatched else f"pidfd:{pid}"

    def hand_over(self, child):
        self.events.append(("hand_over", child.pid, self.clock))
        if self.fail_hand_over is not None:
            raise self.fail_hand_over

    def release(self, child):
        self.events.append(("release", child.pid, self.clock))
        if self.fail_release is not None:
            raise self.fail_release

    def _settle(self):
        """End every process whose time has come."""
        for group in self.groups.values():
            for process in group.everyone():
                due = process.runs_for is not None and (
                    self.clock >= group.started + process.runs_for
                )
                if process.ended is None and due:
                    process.ended = process.status

    def _group(self, child):
        group = self.groups[child.pid]
        assert not group.reaped, "asked about a reaped child"
        return group

    def wait(self, children, deadline):
        """Advance the clock to the first of: a leader's end, a scheduled
        signal (delivered to the handler) or the deadline.

        An ended leader's pidfd stays readable, so waiting on one returns
        at once, as a real selector would.
        """
        self.waits += 1
        assert self.waits < 10_000, "supervise is spinning"
        wakes = [deadline]
        for child in children:
            group = self._group(child)
            leader = group.leader
            if leader.ended is not None:
                return
            if leader.runs_for is not None:
                wakes.append(group.started + leader.runs_for)
        wakes += [when for when, _ in self.signals_at]
        self.clock = max(self.clock, min(wakes))
        for when, signum in list(self.signals_at):
            if when <= self.clock:
                self.signals_at.remove((when, signum))
                self.events.append(("arrives", signum, self.clock))
                self.handler(signum)
        self._settle()

    def ended(self, child):
        if self.fail_ended_once is not None:
            error, self.fail_ended_once = self.fail_ended_once, None
            raise error
        self._settle()
        return self._group(child).leader.ended

    def running(self, child):
        self._settle()
        return any(p.ended is None for p in self._group(child).everyone())

    def reap(self, child):
        """Reap a leader, which must have ended with nothing left running
        in its group (R-PROC-6)."""
        group = self._group(child)
        assert group.leader.ended is not None, "reaping a running leader blocks"
        assert not self.running(child), "reaped while its group still runs"
        group.reaped = True
        self.events.append(("reap", child.pid, self.clock))
        return group.leader.ended

    def killpg(self, pgid, signum):
        """Record a group signal and end the members it ends."""
        self.events.append(("killpg", pgid, signum, self.clock))
        if signum == signal.SIGTERM and pgid in self.moves_on_term:
            self.moved[pgid] = self.moves_on_term[pgid]
        group = self.groups.get(pgid)
        if group is None:
            return
        for process in group.everyone():
            if process.ended is None:
                if signum == signal.SIGTERM and process.on_term:
                    process.ended = -signal.SIGTERM
                elif signum == signal.SIGKILL and process.on_kill:
                    process.ended = -signal.SIGKILL

    def getpid(self):
        return ME

    def getpgrp(self):
        return self.pgrp

    def getpgid(self, pid):
        return self.moved.get(pid, pid)

    def now(self):
        return self.clock

    def output_size(self, fd):
        """The bytes the last call has written by now, at ``output_rate``,
        and never more than ``output_most``, if set."""
        self.sizes.append((fd, self.clock))
        since = self.clock - self.output_started
        size = int(self.output_rate * since)
        size = max([size, *(jump for at, jump in self.output_jumps if at <= since)])
        return size if self.output_most is None else min(size, self.output_most)

    def block_interrupts(self):
        self.events.append(("block",))

    def unblock_interrupts(self):
        """Unblock, delivering a signal ``pending`` meanwhile (as the
        kernel does once it is unblocked)."""
        self.events.append(("unblock",))
        if self.pending is not None:
            signum, self.pending = self.pending, None
            self.handler(signum)

    def replace(self, argv, environment, keep, handler):
        """Note the exec, then call ``on_replace`` with it (a test's look
        at the world the new process would start in); fail as
        ``fail_replace`` says, else end as no exec returns: ``Execed``."""
        self.events.append(("replace", tuple(argv), dict(environment), tuple(keep)))
        if self.on_replace is not None:
            self.on_replace(argv, keep)
        if self.fail_replace is not None:
            raise self.fail_replace
        raise Execed(argv)

    def kinds(self, *kinds):
        return [event for event in self.events if event[0] in kinds]

    def signals(self):
        return [event[1:] for event in self.kinds("killpg")]


@pytest.fixture
def fake():
    return Fake()


@pytest.fixture
def reports():
    return []


@pytest.fixture
def supervisor(fake, reports):
    sup = supervise.Supervisor(fake, reports.append, held=())
    sup.prepare()
    return sup


def call(what="podman pull", limit=5, grace=2):
    return Call(what, ("/usr/bin/podman", "pull"), limit, grace)


TERM, CONT, KILL = signal.SIGTERM, signal.SIGCONT, signal.SIGKILL


# A call that ends in time.


def test_a_call_that_ends_in_time_is_reaped_and_never_signalled(fake, supervisor):
    fake.program(Process(runs_for=1, status=3))
    assert supervisor.run(call()) == Ended(3, 1.0)
    assert fake.kinds("spawn", "killpg", "reap") == [
        ("spawn", ("/usr/bin/podman", "pull")),
        ("reap", 4242, START + 1),
    ]
    assert supervisor.exit_status() == 0


def test_a_leader_that_leaves_members_running_has_its_group_stopped(
    fake, supervisor, reports
):
    # A call that ends in time stops what it left (PS-R-015) rather than
    # letting it run to the limit; the leader is reaped only after.
    fake.program(Process(runs_for=1), Process())
    ended = supervisor.run(call(limit=60))
    assert ended == Ended(0, 1.0)
    assert fake.signals() == [
        (4242, TERM, START + 1),
        (4242, CONT, START + 1),
        (4242, KILL, START + 1),
    ]
    assert fake.kinds("reap") == [("reap", 4242, START + 1)]
    assert reports == ["podman pull ended, but left processes running; stopping them"]


# The stop: TERM and CONT, the grace, KILL to the group, then the reap
# (R-PROC-3).


def test_a_call_past_its_limit_gets_term_then_kill_then_is_reaped(
    fake, supervisor, reports
):
    fake.program(Process())
    ended = supervisor.run(call())
    assert ended == Ended(-TERM, 5.0, timed_out=True)
    # TERM emptied the group; KILL still goes, reaching nothing.
    assert fake.signals() == [
        (4242, TERM, START + 5),
        (4242, CONT, START + 5),
        (4242, KILL, START + 5),
    ]
    assert fake.kinds("reap") == [("reap", 4242, START + 5)]
    assert reports == [
        "podman pull did not finish within its limit (5.0 s); stopping it after 5.0 s"
    ]


def test_kill_comes_a_grace_after_term_and_not_before(fake, supervisor):
    fake.program(Process(on_term=False))
    ended = supervisor.run(call())
    assert ended == Ended(-KILL, 7.0, timed_out=True)
    assert fake.signals() == [
        (4242, TERM, START + 5),
        (4242, CONT, START + 5),
        (4242, KILL, START + 7),
    ]


def test_a_member_that_ignores_term_gets_kill_after_its_leader_ended(fake, supervisor):
    fake.program(Process(), Process(on_term=False))
    supervisor.run(call())
    assert fake.signals() == [
        (4242, TERM, START + 5),
        (4242, CONT, START + 5),
        (4242, KILL, START + 7),
    ]
    # The leader is reaped only once nothing in its group runs (R-PROC-6).
    assert fake.kinds("reap") == [("reap", 4242, START + 7)]


def test_a_group_that_empties_during_the_grace_is_seen_at_once(fake, supervisor):
    # Its last member's end wakes no wait, so the group is polled: KILL
    # and the reap follow within a poll, not at the grace's end.
    fake.program(Process(), Process(runs_for=5.5, on_term=False))
    supervisor.run(call())
    (term, cont, kill) = fake.signals()
    assert (term, cont) == ((4242, TERM, START + 5), (4242, CONT, START + 5))
    assert START + 5.5 <= kill[2] <= START + 5.5 + supervise.POLL
    assert kill[1] == KILL


# Bounded output (R-PROC-22).

MIB = 1 << 20


def listing():
    """A call with an output file (descriptor 7), and a long limit."""
    return Call("podman ps", ("/usr/bin/podman", "ps"), 60, 2, output=7)


def test_a_call_past_its_output_limit_is_said_and_stopped_with_no_grace(
    fake, supervisor, reports
):
    # 10 MiB a second passes the 4 MiB limit after 0.4 s: seen within a
    # poll, said, and stopped with TERM, CONT and KILL at once (each
    # moment of grace is more written to /run's RAM).
    fake.output_rate = 10 * MIB
    fake.program(Process(on_term=False))
    ended = supervisor.run(listing())
    assert ended.overflowed and not ended.timed_out and ended.status == -KILL
    (term, cont, kill) = fake.signals()
    assert term[1:] == (TERM, kill[2]) and cont[1:] == (CONT, kill[2])
    assert kill[1] == KILL
    assert START + 0.4 < kill[2] <= START + 0.4 + supervise.POLL + 1e-9
    assert reports == [
        f"podman ps wrote more than 4 MiB of output; stopping it after "
        f"{kill[2] - START:.1f} s"
    ]
    assert {fd for fd, _ in fake.sizes} == {7}


def test_the_output_limit_is_4_mib():
    # Far past what Sync's commands and Podman's lookups print, and small
    # beside /run (the spec's Bounded output).
    assert supervise.OUTPUT_LIMIT == 4 * MIB


def test_a_call_within_its_output_limit_is_watched_a_poll_apart_and_left_to_end(
    fake, supervisor, reports
):
    fake.output_rate = MIB  # 1 MiB a second: 2 MiB by its end
    fake.program(Process(runs_for=2, status=0))
    ended = supervisor.run(listing())
    assert ended == Ended(0, 2.0)
    assert (fake.signals(), reports) == ([], [])
    # Looked at a poll apart: nothing wakes a wait when a file grows.
    times = [clock for _, clock in fake.sizes]
    assert len(times) >= 2 / supervise.POLL - 1
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert max(gaps) <= supervise.POLL + 1e-9


def test_exactly_the_limit_is_not_past_it(fake, supervisor):
    # The limit within the first poll, then nothing more for 2 s.
    fake.output_rate, fake.output_most = 100 * MIB, supervise.OUTPUT_LIMIT
    fake.program(Process(runs_for=2, status=0))
    ended = supervisor.run(listing())
    assert ended == Ended(0, 2.0)
    assert len(fake.sizes) > 10


PAST = supervise.OUTPUT_LIMIT + 1


def test_a_call_that_passes_the_limit_in_its_last_poll_and_ends_fails(
    fake, supervisor, reports
):
    # The burst comes at 1.95 s, after the poll at 1.9 s, and the call ends
    # at 2 s, before the next: the look once its leader has ended still
    # sees it, so the outcome does not hang on when the poll fell.
    fake.output_jumps = [(1.95, PAST)]
    fake.program(Process(runs_for=2, status=0))
    ended = supervisor.run(listing())
    assert ended == Ended(0, 2.0, overflowed=True)
    assert fake.signals() == []
    assert fake.kinds("reap") == [("reap", 4242, START + 2)]
    assert reports == [
        "podman ps wrote more than 4 MiB of output; it has ended, and fails after 2.0 s"
    ]


def test_a_burst_before_an_end_that_leaves_members_stops_them_with_no_grace(
    fake, supervisor, reports
):
    fake.output_jumps = [(1.95, PAST)]
    fake.program(Process(runs_for=2, status=0), Process(on_term=False))
    ended = supervisor.run(listing())
    assert ended.overflowed and ended.status == 0
    assert fake.signals() == [
        (4242, TERM, START + 2),
        (4242, CONT, START + 2),
        (4242, KILL, START + 2),
    ]
    assert reports == [
        "podman ps wrote more than 4 MiB of output; stopping it after 2.0 s"
    ]


def grace_call():
    """A call with an output file, a 5 s limit and a long grace (10 s)."""
    return Call("podman ps", ("/usr/bin/podman", "ps"), 5, 10, output=7)


def test_a_writer_past_the_limit_during_a_timeouts_grace_gets_kill_at_once(
    fake, supervisor, reports
):
    # TERM at the limit (5 s) is ignored and the file passes the limit at
    # 6 s: the grace is watched a poll apart, so KILL comes then, not at
    # 15 s, the grace's end.
    fake.output_jumps = [(6.0, PAST)]
    fake.program(Process(on_term=False))
    ended = supervisor.run(grace_call())
    assert ended.timed_out and ended.overflowed and ended.status == -KILL
    (term, cont, kill) = fake.signals()
    assert term[1:] == (TERM, START + 5) and cont[1:] == (CONT, START + 5)
    assert kill[1] == KILL
    assert START + 6 <= kill[2] <= START + 6 + supervise.POLL + 1e-9
    assert reports[1:] == [
        f"podman ps wrote more than 4 MiB of output; stopping it after "
        f"{kill[2] - START:.1f} s"
    ]


def test_a_writer_past_the_limit_during_an_interrupts_grace_gets_kill_at_once(
    fake, supervisor
):
    fake.output_jumps = [(3.0, PAST)]
    fake.program(Process(on_term=False))
    fake.signals_at = [(START + 2, signal.SIGINT)]
    with pytest.raises(Interrupted):
        supervisor.run(grace_call())
    (term, _, kill) = fake.signals()
    assert term[1:] == (TERM, START + 2)
    assert START + 3 <= kill[2] <= START + 3 + supervise.POLL + 1e-9
    assert supervisor.children[0].overflowed


def test_a_grace_within_the_limit_is_watched_and_kept_whole(fake, supervisor):
    # Watched a poll apart all through the grace, and never cut short.
    fake.output_rate = 0.1 * MIB
    fake.program(Process(on_term=False))
    ended = supervisor.run(grace_call())
    assert ended.timed_out and not ended.overflowed
    assert fake.signals()[-1] == (4242, KILL, START + 15)
    during = [clock for _, clock in fake.sizes if clock >= START + 5]
    gaps = [b - a for a, b in zip(during, during[1:], strict=False)]
    assert during[-1] >= START + 14.9 and max(gaps) <= supervise.POLL + 1e-9


def test_a_call_without_an_output_file_is_never_measured(fake, supervisor):
    fake.output_rate = 100 * MIB
    fake.program(Process(runs_for=3))
    assert supervisor.run(call(limit=60)) == Ended(0, 3.0)
    assert fake.sizes == []


def test_the_timeout_is_reported_before_the_stop(fake):
    # The record comes first (PS-R-014), whatever the stop then does.
    sup = supervise.Supervisor(
        fake, lambda text: fake.events.append(("report",)), held=()
    )
    sup.prepare()
    fake.program(Process())
    sup.run(call())
    assert [event[0] for event in fake.kinds("report", "killpg")] == [
        "report",
        "killpg",
        "killpg",
        "killpg",
    ]


def failing_report(text):
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize(
    "leader, members",
    [(Process(), []), (Process(runs_for=1), [Process()])],
    ids=["timeout", "leftover members"],
)
def test_a_report_that_fails_still_lets_the_stop_run(fake, leader, members):
    # A full disk under the log costs a message, never the stop (PS-R-014).
    sup = supervise.Supervisor(fake, failing_report, held=())
    sup.prepare()
    fake.program(leader, *members)
    ended = sup.run(call())
    assert [event[1] for event in fake.signals()] == [TERM, CONT, KILL]
    assert fake.kinds("reap") != []
    assert sup.children[0].state == "reaped"
    ((text, error),) = sup.report_failures
    assert text.startswith("podman pull")
    assert error.errno == 28
    assert ended.timed_out == (members == [])
    assert sup.exit_status() == 0


STOP_PATHS = {
    "timeout, TERM obeyed": dict(leader=Process()),
    "timeout, TERM ignored": dict(leader=Process(on_term=False)),
    "timeout, a member ignores TERM": dict(
        leader=Process(), members=[Process(on_term=False)]
    ),
    "leftover members": dict(leader=Process(runs_for=1), members=[Process()]),
    "interrupt": dict(leader=Process(), signals_at=[(START + 2, signal.SIGINT)]),
    "interrupt during the start": dict(leader=Process(), during_spawn=signal.SIGHUP),
}


@pytest.mark.parametrize("path", STOP_PATHS)
def test_every_stop_ends_with_kill_to_the_group_before_the_reap(fake, path):
    # Also what keeps a program under a lock holder from outliving it.
    setting = STOP_PATHS[path]
    fake.program(setting["leader"], *setting.get("members", []))
    fake.signals_at = list(setting.get("signals_at", []))
    fake.during_spawn = setting.get("during_spawn")
    sup = supervise.Supervisor(fake, lambda text: None, held=())
    sup.prepare()
    with contextlib.suppress(Interrupted):
        sup.run(call())
    sent = fake.kinds("killpg", "reap")
    assert [event[1] for event in sent] == [4242] * len(sent)
    assert sent[0][:3] == ("killpg", 4242, TERM)
    # CONT right after TERM: a stopped member acts on TERM in the grace.
    assert sent[1][:3] == ("killpg", 4242, CONT)
    assert sent[-2][:3] == ("killpg", 4242, KILL)
    assert sent[-1][0] == "reap"


# The bounded reap (R-PROC-19).


def test_a_group_that_kill_cannot_empty_is_reported_and_left_unreaped(
    fake, supervisor, reports
):
    fake.program(Process(), Process(on_term=False, on_kill=False))
    with pytest.raises(Unfinished, match="podman pull") as raised:
        supervisor.run(call())
    assert raised.value.what == "podman pull"
    assert fake.signals() == [
        (4242, TERM, START + 5),
        (4242, CONT, START + 5),
        (4242, KILL, START + 7),
    ]
    assert fake.kinds("reap") == []
    child = supervisor.children[0]
    assert child.state == "abandoned"
    assert reports[-1] == (
        "podman pull could not be stopped: it did not end after KILL. It "
        "started 9.0 s ago, with a limit of 5.0 s; its processes are left as "
        "they are"
    )
    assert supervisor.exit_status() == supervise.UNFINISHED_STATUS == 1


def test_an_abandoned_group_is_never_signalled_again(fake, supervisor):
    fake.program(Process(on_term=False, on_kill=False))
    with pytest.raises(Unfinished):
        supervisor.run(call())
    sent = len(fake.signals())
    child = supervisor.children[0]
    with pytest.raises(Refused):
        supervisor.signal_group(child, KILL)
    # Cleanup's own calls run, and still nothing reaches the old group.
    fake.program(Process(runs_for=1))
    failed = supervisor.cleanup([lambda: supervisor.run(call("podman rm"))])
    assert failed == []
    assert len(fake.signals()) == sent


def test_an_unfinished_run_exits_1_even_when_interrupted(fake, supervisor):
    fake.program(Process(on_term=False, on_kill=False))
    fake.signals_at = [(START + 1, signal.SIGINT)]
    with pytest.raises(Unfinished):
        supervisor.run(call())
    assert supervisor.exit_status() == 1


# Who may be signalled (R-PROC-4, R-PROC-5, R-PROC-6).


@pytest.mark.parametrize(
    "setting",
    [
        {"next_pid": 1},
        {"next_pid": 0},
        {"next_pid": -1},
        # Not our group, so only the PID check can refuse it.
        {"next_pid": ME, "pgrp": 7},
        {"pgrp": 4242},
        {"moved": {4242: 4243}},
    ],
    ids=["group 1", "group 0", "group -1", "our PID", "our group", "moved"],
)
def test_a_group_the_rules_forbid_is_refused_before_any_signal(fake, setting):
    for name, value in setting.items():
        setattr(fake, name, value)
    fake.program(Process())
    reports = []
    sup = supervise.Supervisor(fake, reports.append, held=())
    sup.prepare()
    # Refused, then reported and left: the run does not finish.
    with pytest.raises(Unfinished) as raised:
        sup.run(call())
    assert isinstance(raised.value.__cause__, Refused)
    assert fake.signals() == []
    assert sup.children[0].state == "abandoned"
    assert "may not be signalled" in reports[-1]
    assert sup.exit_status() == 1


def test_a_leader_that_leaves_its_group_mid_stop_is_left_and_reported(
    fake, supervisor, reports
):
    fake.program(Process(on_term=False))
    fake.moves_on_term = {4242: 4243}
    with pytest.raises(Unfinished):
        supervisor.run(call())
    # TERM went; CONT is refused, and nothing is signalled after.
    assert fake.signals() == [(4242, TERM, START + 5)]
    assert supervisor.children[0].state == "abandoned"
    assert reports[-1].startswith(
        "podman pull could not be stopped: it may not be signalled "
        "(podman pull no longer leads its group)."
    )
    assert supervisor.exit_status() == 1


def test_a_child_this_supervisor_did_not_start_is_refused(fake, supervisor):
    # Even one with the PID of a child it did start (and has reaped).
    fake.program(Process(runs_for=1))
    supervisor.run(call())
    stranger = supervise.Child(4242, "pidfd:4242", call(), START)
    with pytest.raises(Refused, match="not started here"):
        supervisor.signal_group(stranger, TERM)
    assert fake.signals() == []


def test_a_reaped_child_is_never_signalled(fake, supervisor):
    fake.program(Process(runs_for=1))
    supervisor.run(call())
    child = supervisor.children[0]
    assert child.state == "reaped"
    with pytest.raises(Refused, match="reaped"):
        supervisor.signal_group(child, TERM)
    assert fake.signals() == []


def test_a_reap_that_fails_still_counts_as_reaped(fake, supervisor):
    # The kernel may have reaped it before the error (R-PROC-5).
    def failing_reap(child):
        raise OSError("waitid failed")

    fake.reap = failing_reap
    fake.program(Process(runs_for=1))
    with pytest.raises(OSError):
        supervisor.run(call())
    with pytest.raises(Refused, match="reaped"):
        supervisor.signal_group(supervisor.children[0], TERM)
    assert fake.signals() == []


def test_only_the_childs_own_group_is_signalled(fake, supervisor):
    fake.program(Process())
    fake.signals_at = [(START + 1, signal.SIGTERM)]
    with pytest.raises(Interrupted):
        supervisor.run(call())
    child = supervisor.children[0]
    assert child.pid == 4242
    assert {event[1] for event in fake.kinds("killpg")} == {child.pid}


# Interrupts (R-PROC-2, R-PROC-9).


@pytest.mark.parametrize("signum", supervise.INTERRUPTS)
def test_an_interrupt_mid_call_stops_it_and_exits_128_plus_the_signal(
    fake, supervisor, signum
):
    fake.program(Process())
    fake.signals_at = [(START + 2, signum)]
    with pytest.raises(Interrupted) as raised:
        supervisor.run(call(limit=60))
    assert raised.value.signum == signum
    assert fake.signals() == [
        (4242, TERM, START + 2),
        (4242, CONT, START + 2),
        (4242, KILL, START + 2),
    ]
    assert fake.kinds("reap") == [("reap", 4242, START + 2)]
    assert supervisor.exit_status() == 128 + signum


def test_later_signals_are_counted_and_do_not_cut_the_grace(fake, supervisor):
    fake.program(Process(on_term=False))
    fake.signals_at = [
        (START + 2, signal.SIGINT),
        (START + 3, signal.SIGTERM),
        (START + 3.5, signal.SIGHUP),
    ]
    with pytest.raises(Interrupted):
        supervisor.run(call(limit=60))
    assert fake.signals() == [
        (4242, TERM, START + 2),
        (4242, CONT, START + 2),
        (4242, KILL, START + 4),
    ]
    assert supervisor.interrupts.first == signal.SIGINT
    assert supervisor.interrupts.count == 3
    assert supervisor.exit_status() == 130


def test_an_interrupt_during_a_timeout_stop_ends_the_run_after_it(fake, supervisor):
    fake.program(Process(on_term=False))
    fake.signals_at = [(START + 6, signal.SIGTERM)]
    with pytest.raises(Interrupted):
        supervisor.run(call())
    assert fake.signals() == [
        (4242, TERM, START + 5),
        (4242, CONT, START + 5),
        (4242, KILL, START + 7),
    ]
    assert supervisor.exit_status() == 143


def test_the_handler_only_counts():
    interrupts = supervise.Interrupts()
    assert interrupts.handle(signal.SIGINT, None) is None
    interrupts.handle(signal.SIGTERM)
    assert interrupts.first == signal.SIGINT
    assert interrupts.count == 2


# The launch order (R-PROC-8).


def test_the_handlers_are_installed_before_any_child_starts(fake):
    sup = supervise.Supervisor(fake, lambda text: None, held=())
    with pytest.raises(RuntimeError, match="prepare"):
        sup.run(call())
    assert fake.events == []
    sup.prepare()
    assert fake.handler == sup.interrupts.handle
    sup.run(call())
    assert fake.events[0] == ("prepare",)


def test_a_signal_during_the_start_stops_that_child_once_recorded(fake, supervisor):
    fake.program(Process(runs_for=1))
    supervisor.run(call("first"))
    fake.program(Process())
    fake.during_spawn = signal.SIGINT
    with pytest.raises(Interrupted):
        supervisor.run(call("second"))
    assert [child.call.what for child in supervisor.children] == ["first", "second"]
    # Only the new child's group, at once; never the earlier, reaped one.
    assert fake.signals() == [
        (4243, TERM, START + 1),
        (4243, CONT, START + 1),
        (4243, KILL, START + 1),
    ]
    assert fake.kinds("reap")[-1] == ("reap", 4243, START + 1)


def test_an_interrupted_run_starts_nothing_more(fake, supervisor):
    supervisor.interrupts.handle(signal.SIGHUP)
    with pytest.raises(Interrupted):
        supervisor.run(call())
    assert fake.kinds("spawn") == []


# Cleanup (R-PROC-9).


def test_every_cleanup_step_is_tried_even_after_one_fails(supervisor):
    tried = []

    def failing():
        tried.append("failing")
        raise OSError("disk full")

    failed = supervisor.cleanup(
        [lambda: tried.append("first"), failing, lambda: tried.append("last")]
    )
    assert tried == ["first", "failing", "last"]
    assert [(step, str(error)) for step, error in failed] == [(failing, "disk full")]


def test_cleanup_calls_run_to_their_end_after_an_interrupt(fake, supervisor):
    fake.program(Process())
    fake.signals_at = [(START + 1, signal.SIGINT)]
    with pytest.raises(Interrupted):
        supervisor.run(call(limit=60))
    sent = len(fake.signals())
    fake.program(Process(runs_for=3))
    fake.signals_at = [(START + 2, signal.SIGINT)]
    results = []
    supervisor.cleanup([lambda: results.append(supervisor.run(call("podman rm")))])
    # A second Ctrl-C during cleanup is counted; the call is not stopped.
    assert results == [Ended(0, 3.0)]
    assert len(fake.signals()) == sent
    assert supervisor.interrupts.count == 2
    assert supervisor.exit_status() == 130


def test_a_first_signal_during_cleanup_stops_no_call_but_sets_the_status(
    fake, supervisor
):
    fake.program(Process(runs_for=3))
    fake.signals_at = [(START + 1, signal.SIGTERM)]
    results = []
    supervisor.cleanup([lambda: results.append(supervisor.run(call("podman rm")))])
    assert results == [Ended(0, 3.0)]
    assert fake.signals() == []
    assert supervisor.exit_status(0) == 143


def test_a_cleanup_call_keeps_its_limit(fake, supervisor):
    supervisor.interrupts.handle(signal.SIGINT)
    fake.program(Process())
    results = []
    supervisor.cleanup([lambda: results.append(supervisor.run(call("podman rm")))])
    assert results == [Ended(-TERM, 5.0, timed_out=True)]
    assert fake.signals() == [
        (4242, TERM, START + 5),
        (4242, CONT, START + 5),
        (4242, KILL, START + 5),
    ]


def test_after_cleanup_signals_act_again(supervisor, fake):
    supervisor.cleanup([])
    supervisor.interrupts.handle(signal.SIGINT)
    with pytest.raises(Interrupted):
        supervisor.run(call())
    assert fake.kinds("spawn") == []


def test_a_check_raises_only_once_a_signal_acts(supervisor, fake):
    # What a bounded copy calls between its chunks (N6 of the 6.2
    # independent review): nothing before a signal, nothing during
    # cleanup, where signals only count (R-PROC-9), and the first signal
    # once one acts.
    supervisor.check()
    supervisor.interrupts.handle(signal.SIGTERM)
    assert supervisor.cleanup([supervisor.check]) == []
    supervisor.interrupts.handle(signal.SIGINT)
    with pytest.raises(Interrupted) as raised:
        supervisor.check()
    assert raised.value.signum == signal.SIGTERM
    assert fake.kinds("spawn") == []


# Exit statuses and calls.


def test_the_exit_status_without_signals_or_leftovers_is_the_runs_own(supervisor):
    assert supervisor.exit_status() == 0
    assert supervisor.exit_status(4) == 4


# A call of the one program a held descriptor may run: a product's cosign
# (one not Sync's, ``neutral``), as its layout gives it.
HELD = (str(EXAMPLE.cosign), "verify")


@pytest.mark.parametrize(
    "fields",
    [
        {"what": ""},
        {"argv": ["/usr/bin/podman"]},
        {"argv": ()},
        {"argv": ("/usr/bin/podman", 3)},
        {"argv": ("/usr/bin/podman", "")},
        {"limit": 0},
        {"limit": -1},
        {"limit": float("nan")},
        {"limit": float("inf")},
        {"limit": True},
        {"limit": "5"},
        {"grace": 0},
        {"grace": None},
        {"env": {"HOME": "/root"}},
        {"env": (("HOME",),)},
        {"env": (("1HOME", "/root"),)},
        {"env": (("HOME", "/ro\0ot"),)},
        {"env": (("HOME", "/root"), ("HOME", "/tmp"))},
        {"env": (("HOME", 1),)},
        {"output": -1},
        {"output": 0},
        {"output": 1},
        {"output": 2},
        {"output": "1"},
        {"output": True},
        {"terminal": 1},
        {"terminal": "yes"},
        {"terminal": True, "output": 7},
        {"quiet": 1},
        {"quiet": "yes"},
        # cosign's, so only the guard each names refuses it.
        {"argv": HELD, "program_fd": 2},
        {"argv": HELD, "program_fd": -1},
        {"argv": HELD, "program_fd": True},
        {"argv": HELD, "program_fd": "5"},
        {"argv": HELD, "program_fd": 7, "output": 7},
        {"quiet": True, "terminal": True},
        {"argv": HELD, "program_fd": 5, "terminal": True},
        {"quiet": True, "locks": (4,)},
        {"argv": HELD, "program_fd": 5, "locks": (4,)},
        {"silent": 1},
        {"silent": True, "output": 7},
        {"silent": True, "terminal": True},
        {"silent": True, "quiet": True},
    ],
)
def test_a_call_with_bad_fields_is_refused(fields):
    good = {"what": "podman pull", "argv": ("/usr/bin/podman",), "limit": 5, "grace": 2}
    with pytest.raises(ValueError):
        Call(**(good | fields))


def test_a_good_call_is_accepted():
    assert call(limit=0.5, grace=1).limit == 0.5
    good = Call("podman pull", ("/usr/bin/podman",), 5, 2, (("HOME", "/root"),), 7)
    assert (good.env, good.output, good.terminal) == ((("HOME", "/root"),), 7, False)
    assert Call("cosign", ("/usr/bin/cosign",), 5, 2, terminal=True).terminal
    # Quiet, through a held descriptor (3, the lowest, too), or both.
    cosign = HELD
    assert cosign[:1] == EXAMPLE.held_programs
    for settings in ({"quiet": True}, {"program_fd": 3}, {"quiet": True, "output": 7}):
        assert Call("cosign", cosign, 5, 2, **settings)
    both = Call("cosign", cosign, 5, 2, quiet=True, program_fd=9)
    assert (both.quiet, both.program_fd, call().quiet, call().program_fd) == (
        True,
        9,
        False,
        None,
    )


@pytest.mark.parametrize(
    ("held", "argv", "refusal"),
    [
        # Only the programs the supervisor is given run through a held
        # descriptor: Podman's guards read argv[0], which then is not what
        # runs (M1). A product's tools give it its cosign alone.
        (EXAMPLE.held_programs, ("/usr/bin/podman",), "only "),
        (EXAMPLE.held_programs, ("/usr/bin/cosign",), "only "),
        # Given none (shared code names no product's cosign, #3469), no
        # call runs so.
        ((), HELD, "no program may run"),
    ],
)
def test_a_held_call_of_a_program_the_supervisor_is_not_given_is_refused(
    fake, reports, held, argv, refusal
):
    sup = supervise.Supervisor(fake, reports.append, held=held)
    sup.prepare()
    with pytest.raises(ValueError, match=refusal):
        sup.run(Call("x", argv, 5, 2, program_fd=5))
    assert fake.kinds("spawn") == []


def test_a_supervisor_not_given_its_held_programs_is_refused(fake, reports):
    # No default (#3469): a tool that forgets them is refused when it
    # builds its supervisor, before anything runs, not at its first held
    # call.
    with pytest.raises(TypeError):
        supervise.Supervisor(fake, reports.append)
    with pytest.raises(TypeError):
        supervise.Supervisor(fake, reports.append, held=None)
    assert fake.events == []


def test_a_held_call_of_a_program_the_supervisor_is_given_runs(fake, reports):
    fake.program(Process(runs_for=1, status=0))
    sup = supervise.Supervisor(fake, reports.append, held=EXAMPLE.held_programs)
    sup.prepare()
    assert sup.run(Call("cosign", HELD, 5, 2, program_fd=5)) == Ended(0, 1.0)
    assert fake.kinds("spawn") == [("spawn", HELD)]


def test_an_unexpected_error_while_following_still_stops_and_reaps(fake, supervisor):
    # A failed read (here of the leader's status) leaves no child running
    # (PS-R-015); the error still goes on to the caller.
    fake.program(Process())
    fake.fail_ended_once = OSError("waitid failed")
    with pytest.raises(OSError, match="waitid failed"):
        supervisor.run(call())
    assert fake.signals() == [
        (4242, TERM, START),
        (4242, CONT, START),
        (4242, KILL, START),
    ]
    assert fake.kinds("reap") == [("reap", 4242, START)]
    assert supervisor.children[0].state == "reaped"


def test_a_child_that_cannot_be_watched_is_stopped_by_its_group(
    fake, supervisor, reports
):
    # No pidfd: still recorded, its group still its own (R-PROC-4).
    fake.unwatched = True
    fake.program(Process())
    with pytest.raises(supervise.Unwatched, match="podman pull"):
        supervisor.run(call())
    assert fake.signals() == [
        (4242, TERM, START),
        (4242, CONT, START),
        (4242, KILL, START),
    ]
    assert fake.kinds("reap") == [("reap", 4242, START)]
    assert reports == ["podman pull started but could not be watched; stopping it"]


def test_the_abstract_syscalls_does_nothing():
    # Each operation must be implemented by syscalls or a fake.
    base = supervise.Syscalls()
    for name, arguments in [
        ("prepare", (None,)),
        ("spawn", (None,)),
        ("hand_over", (None,)),
        ("release", (None,)),
        ("wait", ([], 0)),
        ("ended", (None,)),
        ("running", (None,)),
        ("reap", (None,)),
        ("killpg", (2, 15)),
        ("getpid", ()),
        ("getpgrp", ()),
        ("getpgid", (2,)),
        ("now", ()),
    ]:
        with pytest.raises(NotImplementedError):
            getattr(base, name)(*arguments)


# Terminal calls (R-PROC-7, R-PROC-2): handed the terminal once recorded,
# given it back after every end; a Ctrl-C or a hang-up there is the run's.

INT, HUP, QUIT = signal.SIGINT, signal.SIGHUP, signal.SIGQUIT


def terminal_call(limit=5, grace=2):
    """A call that reads its prompt at the terminal."""
    return Call(
        "cosign generate-key-pair", ("/usr/bin/cosign",), limit, grace, terminal=True
    )


def terminal_events(fake):
    """The events that matter to a terminal call, in order."""
    return [
        event[:2] if event[0] != "killpg" else (event[0], event[2])
        for event in fake.kinds("spawn", "hand_over", "killpg", "reap", "release")
        if event[0] != "spawn"
    ]


def test_a_terminal_call_is_handed_the_terminal_and_given_it_back(fake, supervisor):
    fake.program(Process(runs_for=1))
    assert supervisor.run(terminal_call()).status == 0
    # SIGCONT after the hand-over: a read before it stopped the call.
    assert terminal_events(fake) == [
        ("hand_over", 4242),
        ("killpg", CONT),
        ("reap", 4242),
        ("release", 4242),
    ]


def test_an_ordinary_call_never_touches_the_terminal(fake, supervisor):
    fake.program(Process(runs_for=1))
    supervisor.run(call())
    assert fake.kinds("hand_over", "release") == []
    assert fake.signals() == []


def test_a_terminal_call_past_its_limit_is_stopped_then_given_back(fake, supervisor):
    # It keeps its limit (R-PROC-7); the terminal comes back after the stop.
    fake.program(Process())
    ended = supervisor.run(terminal_call())
    assert ended.timed_out
    assert terminal_events(fake) == [
        ("hand_over", 4242),
        ("killpg", CONT),
        ("killpg", TERM),
        ("killpg", CONT),
        ("killpg", KILL),
        ("reap", 4242),
        ("release", 4242),
    ]


def test_a_terminal_call_is_given_back_after_an_abandon(fake, supervisor):
    fake.program(Process(on_term=False, on_kill=False))
    with pytest.raises(Unfinished):
        supervisor.run(terminal_call())
    assert fake.kinds("release") == [("release", 4242, START + 5 + 2 + 2)]
    assert fake.kinds("reap") == []


def test_a_terminal_call_is_given_back_after_an_interrupt(fake, supervisor):
    fake.program(Process())
    fake.signals_at.append((START + 1, signal.SIGTERM))
    with pytest.raises(Interrupted):
        supervisor.run(terminal_call())
    assert terminal_events(fake)[-2:] == [("reap", 4242), ("release", 4242)]


def test_an_unwatched_terminal_call_is_stopped_and_given_back(fake, supervisor):
    # Never handed the terminal; taking it back is harmless.
    fake.unwatched = True
    fake.program(Process())
    with pytest.raises(supervise.Unwatched):
        supervisor.run(terminal_call())
    assert terminal_events(fake) == [
        ("killpg", TERM),
        ("killpg", CONT),
        ("killpg", KILL),
        ("reap", 4242),
        ("release", 4242),
    ]


def test_a_failed_hand_over_stops_the_call_and_gives_the_terminal_back(
    fake, supervisor
):
    # Left without the terminal, the call would stop at its first read and
    # wait out its limit: it is stopped at once and the error goes on.
    fake.program(Process())
    fake.fail_hand_over = OSError("tcsetpgrp failed")
    with pytest.raises(OSError, match="tcsetpgrp failed"):
        supervisor.run(terminal_call())
    assert terminal_events(fake) == [
        ("hand_over", 4242),
        ("killpg", TERM),
        ("killpg", CONT),
        ("killpg", KILL),
        ("reap", 4242),
        ("release", 4242),
    ]


def test_a_failed_give_back_is_reported_not_raised(fake, supervisor, reports):
    fake.program(Process(runs_for=1, status=3))
    fake.fail_release = OSError("tcsetpgrp failed")
    assert supervisor.run(terminal_call()).status == 3
    assert reports == [
        "the terminal could not be taken back after cosign generate-key-pair: "
        "tcsetpgrp failed"
    ]


def test_a_failed_give_back_that_cannot_be_reported_is_kept(fake):
    supervisor = supervise.Supervisor(fake, failing_report, held=())
    supervisor.prepare()
    fake.program(Process(runs_for=1))
    fake.fail_release = OSError("tcsetpgrp failed")
    assert supervisor.run(terminal_call()).status == 0
    assert [text for text, _ in supervisor.report_failures] == [
        "the terminal could not be taken back after cosign generate-key-pair: "
        "tcsetpgrp failed"
    ]


@pytest.mark.parametrize(("signum", "status"), [(INT, 130), (HUP, 129)])
def test_a_terminal_call_ended_by_ctrl_c_or_a_hang_up_interrupts_the_run(
    fake, supervisor, signum, status
):
    # The terminal sent it to the call, its foreground group, not the tool.
    fake.program(Process(runs_for=1, status=-signum))
    with pytest.raises(Interrupted) as raised:
        supervisor.run(terminal_call())
    assert raised.value.signum == signum
    assert fake.kinds("release") == [("release", 4242, START + 1)]
    assert supervisor.exit_status() == status
    with pytest.raises(Interrupted):
        supervisor.run(call())  # nothing more starts (R-PROC-8)
    assert len(supervisor.children) == 1


def test_a_terminal_call_ended_by_sigquit_is_an_ordinary_failed_call(fake, supervisor):
    # Not one of R-PROC-2's signals: cleanup runs and the failure is the
    # caller's to report.
    fake.program(Process(runs_for=1, status=-QUIT))
    assert supervisor.run(terminal_call()).status == -QUIT
    assert supervisor.exit_status(1) == 1


@pytest.mark.parametrize("signum", [INT, HUP])
def test_an_ordinary_call_ended_by_int_or_hup_is_an_ordinary_end(
    fake, supervisor, signum
):
    # Nothing at a terminal sent it, so it is not the run's interrupt.
    fake.program(Process(runs_for=1, status=-signum))
    assert supervisor.run(call()).status == -signum
    assert supervisor.exit_status() == 0


def test_a_ctrl_c_at_a_terminal_call_in_cleanup_sets_the_status_only(fake, supervisor):
    # As any first signal during cleanup: no step is skipped (R-PROC-9).
    fake.program(Process(runs_for=1, status=-INT))
    fake.program(Process(runs_for=1))
    results = []
    failed = supervisor.cleanup(
        [
            lambda: results.append(supervisor.run(terminal_call()).status),
            lambda: results.append(supervisor.run(call()).status),
        ]
    )
    assert failed == []
    assert results == [-INT, 0]
    assert supervisor.exit_status() == 130


# A program's answer, read one way whatever the program (R-REF-10).

NO_END = "it did not finish within its limit"
TOO_MUCH = "it wrote more output than its limit, so it was stopped"


@pytest.mark.parametrize(
    ("ended", "output", "status", "said"),
    [
        (Ended(0, 1.0), b"", 0, "getent exited with status 0"),
        (Ended(2, 1.0), None, 2, "getent exited with status 2"),
        (Ended(1, 1.0), b" no\x1bpe \n", 1, "getent exited with status 1: no\\x1bpe"),
        (Ended(-9, 1.0), b"\xff", -9, "getent exited with status -9: �"),
        # Stopped at its limit, or for writing too much: no answer,
        # whatever status the stop left.
        (Ended(0, 5.0, timed_out=True), b"x", None, NO_END),
        (Ended(0, 1.0, overflowed=True), b"x", None, TOO_MUCH),
    ],
)
def test_a_programs_answer_is_its_status_and_what_its_end_said(
    ended, output, status, said
):
    result = supervise.Result(ended, output)
    assert supervise.status(result) == status
    assert supervise.said(result, "getent") == said
    assert supervise.program_answer(result, "getent") == (status, said)


# An answer at the terminal (B-13, B-14, R-REF-15).

WHAT = "the confirmation"
FD = 7


@dataclass
class Keyboard(Fake):
    """A fake terminal for an answer: ``typed`` holds each line a read
    gives and when it is there to read, in order (None: nothing to read
    after all, another reader took it); ``read_takes`` is how long each
    read takes; ``not_ready`` and ``no_flush`` are what ``ready_input``
    and ``flush_input`` raise."""

    typed: list = field(default_factory=list)
    read_takes: float = 0.0
    not_ready: Exception | None = None
    no_flush: Exception | None = None

    def ready_input(self, what, fd):
        """Note the call, and refuse if the test says so."""
        self.events.append(("ready", what, fd))
        if self.not_ready is not None:
            raise self.not_ready

    def flush_input(self, what, fd):
        """Note the call, and refuse if the test says so; else discard
        every line typed by now."""
        self.events.append(("flush", what, fd))
        if self.no_flush is not None:
            raise self.no_flush
        self.typed = [(when, line) for when, line in self.typed if when > self.clock]

    def await_input(self, fd, deadline):
        """Wait as ``wait`` does, also for the next line typed."""
        assert fd == FD
        there = [when for when, _ in self.typed[:1]]
        self.wait([], min([deadline, *there]))
        return bool(there) and there[0] <= self.clock

    def read_line(self, fd):
        """Give the next line typed, taking ``read_takes`` to do it."""
        self.events.append(("read", fd, self.clock))
        self.clock += self.read_takes
        return self.typed.pop(0)[1]


def asking(typed=(), blocked=0, **settings):
    """A prepared supervisor over a ``Keyboard`` with ``typed``, and a
    prompt that notes each try among the keyboard's events: the first
    ``blocked`` find the terminal taking no output, then it is shown."""
    keyboard = Keyboard(typed=list(typed), **settings)
    sup = supervise.Supervisor(keyboard, None, held=())
    sup.prepare()
    left = [blocked]

    def prompt():
        """One try at showing the question: whether it was taken."""
        if left[0] > 0:
            left[0] -= 1
            keyboard.events.append(("blocked", keyboard.clock))
            return False
        keyboard.events.append(("prompt",))
        return True

    return sup, keyboard, prompt


FLUSH = ("flush", "the confirmation", 7)


@pytest.mark.parametrize(
    ("line", "answer"),
    [
        (b"yes\n", "yes"),
        (b"\n", ""),
        (b" Y \r\n", " Y \r"),
        (b"\xc3\xa9t\xc3\xa9\n", "été"),
        (b"y" * 255 + b"\n", "y" * 255),
        (b"\xc3\xa9" * 127 + b"y\n", "é" * 127 + "y"),
        # The end of input: Ctrl-D, or a hang-up.
        (b"", None),
    ],
)
def test_an_answer_is_one_line_read_after_the_prompt(line, answer):
    sup, keyboard, prompt = asking([(START + 3, line)])
    assert sup.read_answer(WHAT, FD, prompt) == answer
    # Made ready (what was typed before is discarded there), then the
    # prompt, then the one read, when the line was there.
    assert keyboard.events[1:4] == [
        ("ready", "the confirmation", 7),
        ("prompt",),
        ("read", 7, START + 3),
    ]
    # Then what else was typed is discarded, after a good answer too: a
    # line pasted with it must not reach the shell.
    assert keyboard.events[4:] == [("flush", "the confirmation", 7)]


@pytest.mark.parametrize(("limit", "said"), [(None, "600.0 s"), (5, "5.0 s")])
def test_no_answer_within_the_limit_says_what_the_limit_and_the_time(limit, said):
    sup, keyboard, prompt = asking()
    limits = () if limit is None else (limit,)
    with pytest.raises(Unanswered) as unanswered:
        sup.read_answer(WHAT, FD, prompt, *limits)
    assert str(unanswered.value) == (
        f"No answer to the confirmation came within its limit ({said}); "
        f"gave up after {said}."
    )
    assert keyboard.clock == START + (limit or 600.0)
    assert keyboard.kinds("read") == [] and supervise.PROMPT_LIMIT == 600.0
    # What was typed without its newline is not left for the shell.
    assert keyboard.events[-1] == ("flush", "the confirmation", 7)


def test_an_answer_at_the_limit_itself_is_read_and_one_after_it_is_none():
    sup, keyboard, prompt = asking([(START + 5, b"yes\n")])
    assert sup.read_answer(WHAT, FD, prompt, 5) == "yes"
    # The line was there in time, but its read ended after the limit.
    sup, keyboard, prompt = asking([(START + 4, b"yes\n")], read_takes=2.0)
    with pytest.raises(Unanswered, match=r"limit \(5.0 s\); gave up after 6.0 s"):
        sup.read_answer(WHAT, FD, prompt, 5)
    assert keyboard.events[-1] == ("flush", "the confirmation", 7)


def test_a_line_another_reader_took_leaves_the_wait_bounded():
    # The read never waits: it finds nothing, and the wait goes on.
    sup, keyboard, prompt = asking([(START + 1, None), (START + 2, b"y\n")])
    assert sup.read_answer(WHAT, FD, prompt, 5) == "y"
    sup, keyboard, prompt = asking([(START + 1, None)])
    with pytest.raises(Unanswered, match="gave up after 5.0 s"):
        sup.read_answer(WHAT, FD, prompt, 5)
    assert keyboard.clock == START + 5 and len(keyboard.kinds("read")) == 1


@pytest.mark.parametrize("signum", [signal.SIGHUP, signal.SIGINT, signal.SIGTERM])
def test_a_signal_ends_the_wait_for_an_answer_at_once(signum):
    sup, keyboard, prompt = asking([(START + 9, b"yes\n")])
    keyboard.signals_at.append((START + 2, signum))
    with pytest.raises(Interrupted) as interrupted:
        sup.read_answer(WHAT, FD, prompt)
    assert interrupted.value.signum == signum and keyboard.clock == START + 2
    assert keyboard.kinds("read") == []
    # What was typed is not left for the shell: HUP and TERM flush
    # nothing themselves (N-5).
    assert keyboard.events[-1] == FLUSH
    # A run already interrupted asks nothing, and discards nothing.
    del keyboard.events[:]
    with pytest.raises(Interrupted):
        sup.read_answer(WHAT, FD, prompt)
    assert keyboard.events == []


def test_a_signal_that_comes_with_the_answer_still_interrupts():
    sup, keyboard, prompt = asking([(START + 2, b"yes\n")])
    keyboard.signals_at.append((START + 2, signal.SIGTERM))
    with pytest.raises(Interrupted):
        sup.read_answer(WHAT, FD, prompt)
    assert keyboard.events[-2:] == [("read", 7, START + 2), FLUSH]


# The question's write, tried again while the terminal takes no output
# (7.1e1's review, S-1, and #2927).

NOT_TAKEN = (
    "the confirmation could not be asked: the terminal took no output within "
    "its limit (5.0 s; stopped with Ctrl-S, which Ctrl-Q undoes, or full)"
)


def test_a_question_not_taken_is_tried_again_a_poll_apart_within_the_limit():
    # "no" is typed blind, while the terminal takes no output.
    sup, keyboard, prompt = asking([(START + 0.3, b"no\n")], blocked=3)
    with pytest.raises(Unanswered, match=r"\(5.0 s\); gave up after 5.0 s"):
        sup.read_answer(WHAT, FD, prompt, 5)
    # Typed input is discarded before each new try: a line typed blind
    # never answers a question not yet shown. The limit runs from the
    # terminal's being ready, the wait to show it included.
    assert keyboard.events[1:9] == [
        ("ready", "the confirmation", 7),
        ("blocked", START),
        FLUSH,
        ("blocked", START + 0.25),
        FLUSH,
        ("blocked", START + 0.5),
        FLUSH,
        ("prompt",),
    ]
    assert supervise.SHOW_POLL == 0.25 and keyboard.clock == START + 5


# Never taken, or taken only at the limit, which leaves no time to answer.
@pytest.mark.parametrize("blocked", [10**6, 20])
def test_a_question_not_taken_within_the_limit_refuses_naming_it(blocked):
    sup, keyboard, prompt = asking([(START + 1, b"yes\n")], blocked=blocked)
    with pytest.raises(NoTerminal) as refused:
        sup.read_answer(WHAT, FD, prompt, 5)
    assert str(refused.value) == NOT_TAKEN
    # Tried at once and every 0.25 s, never at the limit itself; nothing
    # shown or read, what was typed meanwhile discarded.
    tries = keyboard.kinds("blocked")
    assert len(tries) == 20 and tries[-1] == ("blocked", START + 4.75)
    assert keyboard.kinds("read", "prompt") == [] and keyboard.events[-1] == FLUSH


def test_the_last_wait_to_show_the_question_is_cut_to_the_limit():
    # A limit that is no multiple of the poll (N-1).
    sup, keyboard, prompt = asking(blocked=10**6)
    with pytest.raises(NoTerminal, match=r"limit \(0\.6 s;"):
        sup.read_answer(WHAT, FD, prompt, 0.6)
    assert keyboard.clock == START + 0.6
    assert keyboard.kinds("blocked")[-1] == ("blocked", START + 0.5)


def test_a_signal_ends_the_wait_to_show_the_question_at_once():
    sup, keyboard, prompt = asking(blocked=10**6)
    keyboard.signals_at.append((START + 0.6, signal.SIGTERM))
    with pytest.raises(Interrupted):
        sup.read_answer(WHAT, FD, prompt)
    assert keyboard.clock == START + 0.6 and keyboard.events[-1] == FLUSH
    assert len(keyboard.kinds("blocked")) == 3


@pytest.mark.parametrize(
    ("line", "wrong"),
    [
        (b"y" * 256 + b"\n", "longer than 255 bytes"),
        (b"\xc3\xa9" * 128 + b"\n", "longer than 255 bytes"),
        (b"\xff" * 4095 + b"\n", "longer than 255 bytes"),
        (b"\xff\n", "not UTF-8 text"),
        (b"yes\xc3\n", "not UTF-8 text"),
        (b"\xed\xa0\x80\n", "not UTF-8 text"),
    ],
)
def test_an_answer_too_long_or_not_utf_8_is_refused_and_nothing_of_it_is_left(
    line, wrong
):
    sup, keyboard, prompt = asking([(START + 1, line)])
    with pytest.raises(BadAnswer) as bad:
        sup.read_answer(WHAT, FD, prompt)
    # The whole message: nothing of the answer is in it.
    assert str(bad.value) == f"The answer to the confirmation was {wrong}."
    # What else was typed is discarded, after the read.
    assert keyboard.events[-2:] == [
        ("read", 7, START + 1),
        ("flush", "the confirmation", 7),
    ]


def test_a_line_cut_short_is_the_end_of_input_and_nothing_after_it_is_left():
    sup, keyboard, prompt = asking([(START + 1, b"yes")])
    assert sup.read_answer(WHAT, FD, prompt) is None
    assert keyboard.events[-1] == ("flush", "the confirmation", 7)
    # Ctrl-D at a line's start ends one read, not what was pasted after.
    sup, keyboard, prompt = asking([(START + 1, b"")])
    assert sup.read_answer(WHAT, FD, prompt) is None
    assert keyboard.events[-1] == ("flush", "the confirmation", 7)
    # A terminal that hung up cannot be flushed: the outcome stands.
    for line, answer in ((b"", None), (b"yes", None), (b"yes\n", "yes")):
        gone = NoTerminal("its input could not be discarded")
        sup, keyboard, prompt = asking([(START + 1, line)], no_flush=gone)
        assert sup.read_answer(WHAT, FD, prompt) == answer
        assert keyboard.events[-1] == ("flush", "the confirmation", 7)


def test_a_terminal_that_is_not_ready_refuses_and_a_failed_flush_changes_nothing():
    refusal = NoTerminal("run it in the foreground")
    sup, keyboard, prompt = asking([(START + 1, b"yes\n")], not_ready=refusal)
    with pytest.raises(NoTerminal, match="run it in the foreground"):
        sup.read_answer(WHAT, FD, prompt)
    # Nothing was shown, waited for or read.
    assert keyboard.events[1:] == [("ready", "the confirmation", 7)]
    assert keyboard.clock == START
    # A flush that fails never replaces the refusal it follows.
    sup, keyboard, prompt = asking([(START + 1, b"\xff\n")], no_flush=refusal)
    with pytest.raises(BadAnswer):
        sup.read_answer(WHAT, FD, prompt)
    sup, keyboard, prompt = asking(no_flush=refusal)
    with pytest.raises(Unanswered):
        sup.read_answer(WHAT, FD, prompt, 5)


@pytest.mark.parametrize("refusal", [None, NoTerminal("run it in the foreground")])
def test_a_signal_while_the_terminal_is_made_ready_ends_it_unasked(refusal):
    """Ready or not: the tool may have been stopped there for long (#4080)."""
    sup, keyboard, prompt = asking([(START + 1, b"yes\n")], not_ready=refusal)
    ready = keyboard.ready_input

    def signalled(what, fd):
        """The signal comes first."""
        sup.interrupts.handle(signal.SIGTERM, None)
        ready(what, fd)

    keyboard.ready_input = signalled
    with pytest.raises(supervise.Interrupted):
        sup.read_answer(WHAT, FD, prompt)
    assert keyboard.events[1:] == [("ready", "the confirmation", 7)]


@pytest.mark.parametrize("limit", [0, -1, math.inf, math.nan, True])
def test_an_answers_limit_must_be_a_positive_finite_number(limit):
    # B-30, R-REF-14: no wait without a bound.
    sup, keyboard, prompt = asking([(START + 1, b"yes\n")])
    with pytest.raises(ValueError, match="the confirmation: limit must be a positive"):
        sup.read_answer(WHAT, FD, prompt, limit)
    assert keyboard.events == [("prepare",)]
    with pytest.raises(RuntimeError, match="prepare"):
        supervise.Supervisor(Keyboard(), None, held=()).read_answer(WHAT, FD, prompt)


# The hand-off's exec (HT-R-050 step 6, #3584).
ARGV = ("/usr/bin/python3", "-IS", "/usr/local/sbin/x", "handoff", "r", "--locks")


def test_the_exec_runs_with_the_signals_blocked_and_the_locks_kept(fake, supervisor):
    with pytest.raises(Execed):
        supervisor.replace(ARGV, {"LANG": "C"}, (3, 4, 5))
    assert fake.kinds("block", "replace", "unblock") == [
        ("block",),
        ("replace", ARGV, {"LANG": "C"}, (3, 4, 5)),
        ("unblock",),
    ]


def test_an_interrupt_counted_before_the_exec_stops_it(fake, supervisor):
    fake.handler(signal.SIGTERM)
    with pytest.raises(Interrupted):
        supervisor.replace(ARGV, {}, (3, 4, 5))
    assert fake.kinds("block", "replace", "unblock") == [("block",), ("unblock",)]


def test_an_exec_that_fails_unblocks_and_counts_a_signal_sent_meanwhile(
    fake, supervisor
):
    # A signal sent while the exec was tried is pending; unblocked, it is
    # counted, so the run then acts on it as on any.
    fake.fail_replace = PermissionError(13, "Permission denied")
    fake.pending = signal.SIGHUP
    with pytest.raises(PermissionError):
        supervisor.replace(ARGV, {}, (3, 4, 5))
    assert fake.kinds("unblock") == [("unblock",)]
    assert supervisor.interrupts.first == signal.SIGHUP


def test_no_exec_while_a_call_is_unreaped(fake, supervisor):
    supervisor.children.append(type("Child", (), {"state": "running"})())
    with pytest.raises(RuntimeError, match="not been reaped"):
        supervisor.replace(ARGV, {}, (3, 4, 5))
    assert fake.kinds("block", "replace") == []
