"""What to start, signal, wait for and reap, and when.

The host-tooling spec's Processes and signals: ``supervise`` decides and
``syscalls`` acts. Everything here is pure logic over an injected
``Syscalls`` (the real one arrives with ``syscalls``; the tests use a
recording fake), so the decisions are tested without a process or a
signal. This module never imports a real ``Syscalls``: each tool's entry
point builds one and passes it in.

The decisions:

- **Who may be signalled** (R-PROC-4, R-PROC-5, R-PROC-6; PS-R-008,
  PS-R-009): only the process group of a child this supervisor spawned,
  in a group of its own, and has not reaped or abandoned; never a group
  of 1 or less, never the tool's own PID or group, and only while the
  child still leads that group. Nothing is ever signalled alone, by PID.
- **Stopping** (R-PROC-3; PS-R-013): TERM to the group, then CONT (a
  member stopped by Ctrl-Z at a terminal call acts on TERM only once
  resumed), a grace while anything in it runs, then KILL to the group, on
  every path that stops a call; the leader is reaped only once nothing in
  its group runs.
- **The bounded reap** (R-PROC-19; PS-R-015): a group that KILL and a
  grace do not empty is reported (what, the limit, the elapsed time), its
  leader left unreaped so its number can't be reused, and never signalled
  again; the run then fails with status 1, naming the call. So is a group
  the rules refuse to signal mid-stop (its leader joined another group):
  reported, not signalled (PS-R-008).
- **Reports never cost a stop** (PS-R-014): a message that fails to be
  written (a full disk under the log) is kept in ``report_failures`` for
  the caller, and the stop goes on.
- **Interrupts** (R-PROC-2, R-PROC-9; PS-R-016): the handlers only count
  (``Interrupts``). The first HUP, INT or TERM stops the call in hand and
  ends the run with 128 plus its number; later ones are counted, and
  cleanup runs to its end, every step tried.
- **The launch order** (R-PROC-8): the handlers are installed before the
  first child starts; a child is recorded the moment its start returns,
  and only then is a signal that arrived meanwhile acted on, so it stops
  that child; a run already interrupted starts nothing more.
- **Terminal calls** (R-PROC-7, R-PROC-2): once recorded, a terminal
  call's group is handed the terminal and sent ``SIGCONT`` (a read before
  the hand-over stopped it); the terminal is taken back after its every
  end, stops and abandons included, and a failure to take it back is
  reported, never raised over the call's own outcome. A Ctrl-C there
  reaches the call, not the tool, so a terminal call that ends by
  ``SIGINT`` counts as the run's INT, and one that ends by ``SIGHUP`` (the
  terminal hung up) as its HUP; one that ends by ``SIGQUIT`` is an
  ordinary failed call.
- **Bounded output** (R-PROC-22): a call's output file is watched while
  anything in its group runs, a poll apart (``POLL``), a stop's grace
  included, and looked at once more when its leader has ended; once it
  holds more than ``OUTPUT_LIMIT`` bytes the call is said, stopped with
  no grace left before KILL (TERM, CONT and KILL at once, or KILL at
  once mid-grace), and fails (``Ended.overflowed``), however it then
  ends: a runaway writer fills the file every moment it is given, and
  the file is in ``/run``, a small RAM tmpfs that systemd, Podman and the
  tools' lock files share. So what it writes is bounded by the limit and
  what it writes within one poll, and the outcome never hangs on when
  the last poll fell.
- **An answer at the terminal** (B-13, B-14, R-REF-15;
  ``Supervisor.read_answer``): one line, read from a descriptor the
  host opened for it (standard input's own terminal, opened again so
  that no read of it can block), waited for with the same wait a call
  is, so a signal ends it at once and its limit is kept (what, the
  limit and the time spent are said). What was typed before the
  question is discarded first; the question itself is the host's to
  write there, never waiting, and tried again within the limit while
  the terminal takes none of it (``question`` holds it to one short
  line). The whole line is read, then judged:
  one of more than ``ANSWER_LIMIT`` bytes, or not UTF-8, is refused
  (``BadAnswer``) with what else was typed discarded, and nothing of
  it is ever said. An interrupt discards what was typed too.
"""

import contextlib
import math
import signal
from dataclasses import dataclass

from .output import shown

# The signals a tool handles by counting them (R-PROC-2).
INTERRUPTS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)

# How often to look again at a group whose leader has ended: its other
# members' ends wake no wait, so the group is polled meanwhile.
POLL = 0.1

# The exit status of a run that left a group it could not empty
# (R-PROC-19).
UNFINISHED_STATUS = 1

# The most a call may write to its output file (R-PROC-22). Sync's
# commands print a screen or so and Podman's lookups a line a container,
# so 4 MiB is far past any real output, yet small beside /run, the RAM
# tmpfs the file is in (often 10 to 20 percent of memory), which systemd,
# Podman's runtime state and the tools' lock files share: a runaway call
# must not fill it. It also bounds what the host reads back.
OUTPUT_LIMIT = 4 * 1024 * 1024

# How long an answer at the terminal is waited for, in seconds (B-13);
# the most bytes of one, its newline not counted; and the most a
# terminal gives as one line, which is read whole so that no tail of a
# long line is left for the shell the tool returns to.
PROMPT_LIMIT = 600.0
ANSWER_LIMIT = 255
LINE_LIMIT = 4096
# The most bytes of a question: far under what a terminal takes in one
# write (4,096), so one write shows it whole or the terminal is full.
QUESTION_LIMIT = 1024
# How often a question the terminal took none of is tried again, in
# seconds (#2225): soon enough after Ctrl-Q to look at once.
SHOW_POLL = 0.25


class Refused(Exception):
    """A signal that the group-target rules forbid, refused before sending."""


class Interrupted(Exception):
    """The run was interrupted: its call is stopped, and cleanup comes next."""

    def __init__(self, signum):
        super().__init__(f"interrupted by signal {signum}")
        self.signum = signum


class Unwatched(Exception):
    """A call started but could not be watched (no pidfd): it was stopped."""

    def __init__(self, what):
        super().__init__(f"{what} started but could not be watched; it was stopped")
        self.what = what


class NoTerminal(Exception):
    """A terminal call refused before it starts: the tool has no terminal,
    or is not its terminal's foreground group."""


class Unanswered(Exception):
    """No answer came at the terminal within the limit: what was asked,
    the limit and the time spent, in seconds (B-13)."""

    def __init__(self, what, limit, elapsed):
        """Say what was asked, the limit and the time spent, and keep them."""
        super().__init__(
            f"No answer to {what} came within its limit ({_seconds(limit)}); "
            f"gave up after {_seconds(elapsed)}."
        )
        self.what, self.limit, self.elapsed = what, limit, elapsed


class BadAnswer(Exception):
    """An answer at the terminal that is too long or not UTF-8: the
    caller refuses the run and never asks again. Its message holds
    nothing of the answer."""


class Unfinished(Exception):
    """A call's group would not empty after KILL and a grace (R-PROC-19)."""

    def __init__(self, what):
        super().__init__(f"the run did not finish: {what} could not be stopped")
        self.what = what


def question(what, text):
    """The bytes of a question for the terminal: ``text`` must be one
    printable line of at most ``QUESTION_LIMIT`` bytes, so that a
    single write shows all of it; ``ValueError`` otherwise, since the
    question is the tool's own text. A value read from outside is in it
    only escaped and bounded (a current answer, ``questions``)."""
    data = text.encode("utf-8")
    if not text.isprintable() or not 0 < len(data) <= QUESTION_LIMIT:
        raise ValueError(
            f"{what}: a question is one printable line of at most "
            f"{QUESTION_LIMIT} bytes"
        )
    return data


@dataclass(frozen=True)
class Call:
    """One program to run: how messages name it, its arguments, its limit
    and the grace between TERM and KILL, in seconds (R-PROC-1).

    ``env`` holds the ``(name, value)`` pairs the program needs on top of
    the fixed base ``syscalls`` gives every child (R-PROC-21), and
    ``output`` the descriptor its standard output and error go to, an
    unlinked temporary file its caller opened and reads after (None for
    ``/dev/null``); the caller keeps it, so ``Ended`` needn't carry it. It
    is never 0, 1 or 2: the child's output would be lost, or reach the
    tool's own terminal.

    A ``terminal`` call (a key command reading its prompt) keeps the tool's
    terminal as its standard input, output and error, and reads it as the
    foreground group (R-PROC-7); its output is not captured, so it has no
    ``output``.

    ``locks`` are the descriptors of the lock files a lock holder keeps for
    the call (``locks.Locks.held``, R-LCK-8), one or two: ``syscalls``
    gives them to this child, in order, as descriptors ``HELD`` and
    ``HELD + 1``, with the tool's standard error at ``REPORT`` for the
    holder's own messages, and to no other, since every descriptor is
    non-inheritable (R-LCK-11). Empty for every call but a holder's.

    A ``quiet`` call's standard output goes to ``/dev/null`` and only its
    standard error to ``output``, as a shell's ``> /dev/null`` does:
    cosign's checks, which print every attestation they verify (an SBOM
    can pass ``OUTPUT_LIMIT``). ``program_fd`` is a descriptor the tool
    holds open on the program to run: ``syscalls`` gives it to the child
    at ``syscalls.PROGRAM`` and runs the file through it, so what runs is
    the file the tool checked, whatever its name holds by then;
    ``argv[0]`` still names it, and must be one of the programs the
    supervisor that runs it is given (``Supervisor.held``). Neither goes
    with ``terminal`` or ``locks``: a terminal call's output is the
    terminal, and a holder keeps its descriptors from 3 up, its program
    sharing its output.

    A ``silent`` call's output goes to ``/dev/null``, held or not: its
    program keeps a log of its own, and nothing it writes may end it, as a
    call that passes ``OUTPUT_LIMIT`` is (R-PROC-22).
    """

    what: str
    argv: tuple
    limit: float
    grace: float
    env: tuple = ()
    output: int | None = None
    terminal: bool = False
    locks: tuple = ()
    quiet: bool = False
    program_fd: int | None = None
    silent: bool = False

    def __post_init__(self):
        if not self.what:
            raise ValueError("a call needs a name for its messages")
        if not (
            isinstance(self.argv, tuple)
            and self.argv
            and all(isinstance(arg, str) and arg for arg in self.argv)
        ):
            raise ValueError(f"{self.what}: arguments must be a non-empty tuple")
        for name, value in (("limit", self.limit), ("grace", self.grace)):
            if not (
                isinstance(value, int | float)
                and not isinstance(value, bool)
                and math.isfinite(value)
                and value > 0
            ):
                raise ValueError(f"{self.what}: {name} must be a positive number")
        if not (
            isinstance(self.env, tuple)
            and all(_variable(pair) for pair in self.env)
            and len({name for name, _ in self.env}) == len(self.env)
        ):
            raise ValueError(f"{self.what}: env must be distinct (name, value) pairs")
        if self.output is not None and not (
            isinstance(self.output, int)
            and not isinstance(self.output, bool)
            and self.output >= 3
        ):
            raise ValueError(f"{self.what}: output must be a descriptor from 3 up")
        if not (
            isinstance(self.locks, tuple)
            and len(self.locks) <= 2
            and all(_descriptor(fd) and fd != self.output for fd in self.locks)
            and len(set(self.locks)) == len(self.locks)
        ):
            raise ValueError(
                f"{self.what}: locks must be at most two distinct descriptors "
                "from 3 up, none the output"
            )
        if not isinstance(self.terminal, bool):
            raise ValueError(f"{self.what}: terminal must be True or False")
        if self.terminal and self.output is not None:
            raise ValueError(f"{self.what}: a terminal call's output is the terminal")
        if not isinstance(self.quiet, bool):
            raise ValueError(f"{self.what}: quiet must be True or False")
        if not isinstance(self.silent, bool):
            raise ValueError(f"{self.what}: silent must be True or False")
        if self.silent and (self.quiet or self.terminal or self.output is not None):
            raise ValueError(f"{self.what}: a silent call's output goes nowhere")
        if self.program_fd is not None and not (
            _descriptor(self.program_fd) and self.program_fd != self.output
        ):
            raise ValueError(
                f"{self.what}: program_fd must be a descriptor from 3 up, not "
                "the output"
            )
        if (self.quiet or self.program_fd is not None) and (
            self.terminal or self.locks
        ):
            raise ValueError(
                f"{self.what}: a quiet call, or one run through a held "
                "descriptor, is neither a terminal's nor a holder's"
            )


def _descriptor(fd):
    """Whether ``fd`` is a descriptor a call may be given: 3 or more."""
    return isinstance(fd, int) and not isinstance(fd, bool) and fd >= 3


def _variable(pair):
    """Whether ``pair`` is a (name, value) an environment can hold."""
    if not (isinstance(pair, tuple) and len(pair) == 2):
        return False
    name, value = pair
    return (
        isinstance(name, str)
        and isinstance(value, str)
        and name.isidentifier()
        and "\0" not in value
    )


@dataclass(eq=False)
class Child:
    """A child this supervisor spawned, in a process group it leads.

    ``handle`` is ``syscalls``' own (its pidfd). ``state`` is "running"
    until the child is reaped ("reaped") or left unreaped because its
    group would not empty ("abandoned"); in either case it is never
    signalled again. ``overflowed`` is set once its output file is seen
    past ``OUTPUT_LIMIT`` (R-PROC-22), at whatever point of the call.
    """

    pid: int
    handle: object
    call: Call
    started: float
    state: str = "running"
    overflowed: bool = False


@dataclass(frozen=True)
class Ended:
    """How a call ended: its status as ``syscalls`` read it, the seconds it
    took, and whether it was stopped at its limit (``timed_out``) or for
    writing more than ``OUTPUT_LIMIT`` (``overflowed``)."""

    status: object
    elapsed: float
    timed_out: bool = False
    overflowed: bool = False


@dataclass(frozen=True)
class Result:
    """What a host's ``run`` gives back: how the call ended, and what it
    wrote to its output file (None for a terminal call, whose output went
    to the terminal, and for a silent one)."""

    ended: Ended
    output: bytes | None


def status(result):
    """A call's exit status, or None if it was stopped (at its limit, or
    for writing too much, R-PROC-22): then it gave no answer."""
    ended = result.ended
    return None if ended.timed_out or ended.overflowed else ended.status


def said(result, program):
    """What ``program``'s end said, for a refusal: a timeout, or its
    status and its output, shown bounded."""
    if result.ended.timed_out:
        return "it did not finish within its limit"
    if result.ended.overflowed:
        return "it wrote more output than its limit, so it was stopped"
    wrote = (result.output or b"").decode("utf-8", "replace").strip()
    return f"{program} exited with status {result.ended.status}" + (
        f": {shown(wrote)}" if wrote else ""
    )


def program_answer(result, program):
    """A lookup's answer, read one way whatever the program (Podman,
    getent, systemctl; R-REF-10): its status (None if it was stopped)
    and what its end said, for a refusal."""
    return status(result), said(result, program)


class Syscalls:
    """What ``supervise`` asks of the machine. ``syscalls`` implements it,
    checking the group-target rules again before every ``killpg``
    (R-PROC-4); the tests implement it by recording.
    """

    def prepare(self, handler):
        """Make the process ready to start children (R-PROC-14, R-PROC-18):
        ``SIGCHLD`` at its default, ``handler`` installed for each of
        ``INTERRUPTS`` with a wakeup descriptor, before any child starts."""
        raise NotImplementedError

    def spawn(self, call):
        """Start ``call`` in a process group of its own that it leads, and
        return ``(pid, handle)``. A terminal call is refused with
        ``NoTerminal``, before anything starts, unless the tool has a
        terminal and is its foreground group."""
        raise NotImplementedError

    def hand_over(self, child):
        """Make a terminal call's group the terminal's foreground group."""
        raise NotImplementedError

    def release(self, child):
        """Make the tool's own group the terminal's foreground group again,
        after a terminal call's end."""
        raise NotImplementedError

    def wait(self, children, deadline):
        """Return when a child's leader may have ended, a signal arrived or
        the clock reached ``deadline``, whichever is first.

        ``children`` never holds a leader that has ended: its pidfd stays
        readable, so a wait on it would return at once, every time."""
        raise NotImplementedError

    def ended(self, child):
        """Return the leader's status if it has ended, without reaping it,
        else None."""
        raise NotImplementedError

    def running(self, child):
        """Whether anything in the child's group still runs (its leader, or
        any member; a zombie does not run)."""
        raise NotImplementedError

    def reap(self, child):
        """Reap the child's leader and return its status. It is called only
        once the leader has ended and nothing in its group runs, and never
        blocks."""
        raise NotImplementedError

    def killpg(self, pgid, signum):
        """Send ``signum`` to process group ``pgid``."""
        raise NotImplementedError

    def getpid(self):
        """Return this process's PID."""
        raise NotImplementedError

    def getpgrp(self):
        """Return this process's group."""
        raise NotImplementedError

    def getpgid(self, pid):
        """Return the group process ``pid`` is in now."""
        raise NotImplementedError

    def now(self):
        """Return a monotonic clock's reading, in seconds."""
        raise NotImplementedError

    def output_size(self, fd):
        """Return the size, in bytes, of a call's output file, open at
        descriptor ``fd``."""
        raise NotImplementedError

    # For the hand-off between two updaters (HT-R-050 step 6, #3584):
    # ``Supervisor.replace`` only.

    def block_interrupts(self):
        """Block HUP, INT and TERM: one sent now stays pending."""
        raise NotImplementedError

    def unblock_interrupts(self):
        """Unblock them again: one pending is handled (counted) now."""
        raise NotImplementedError

    def replace(self, argv, environment, keep, handler):
        """Replace this process with ``argv`` (an absolute program and its
        arguments) and ``environment``, the interrupts still blocked: the
        handlers back at their defaults, the wakeup descriptor let go, and
        the descriptors ``keep`` inherited across it, every other one
        close-on-exec. Returns only by raising (an ``OSError``, or any
        error of a step before the exec) once all of that is undone
        (``handler`` counting the interrupts again)."""
        raise NotImplementedError

    # For an answer at the terminal (``Supervisor.read_answer``): ``fd``
    # is the descriptor the host opened for it, non-blocking.

    def ready_input(self, what, fd):
        """Make the terminal open at ``fd`` ready for a question: refuse
        (``NoTerminal``) unless the tool is its foreground group, or is
        brought there once the system stopped it for touching it (as sudo
        does), and it gives its input a line at a time; then discard what
        was typed before now."""
        raise NotImplementedError

    def flush_input(self, what, fd):
        """Discard what was typed at the terminal open at ``fd`` and not
        yet read; ``NoTerminal`` if it cannot be."""
        raise NotImplementedError

    def await_input(self, fd, deadline):
        """As ``wait``, for ``fd``: return when it has something to
        read, a signal arrived or the clock reached ``deadline``;
        whether it has something to read."""
        raise NotImplementedError

    def read_line(self, fd):
        """Read one line from ``fd``, at most ``LINE_LIMIT`` bytes,
        never waiting: its bytes (none at the end of input), or None if
        nothing is there to read after all."""
        raise NotImplementedError

    # For the lock holder (``locks.Holder``) only: ``Supervisor`` never
    # calls these, so the tool signals nothing but a child's group.

    def spawn_member(self, call, environment):
        """Start ``call``'s program in this process's own group (no group of
        its own), with ``environment`` (this process's own, which its entry
        point read) and this process's standard descriptors and nothing
        else, an empty signal mask and every catchable signal at its
        default; return ``(pid, handle)``, the handle None if no pidfd
        could be opened."""
        raise NotImplementedError

    def signal_child(self, child, signum):
        """Send ``signum`` to one unreaped child through its pidfd; raise
        ``Refused`` for a child without one, or reaped."""
        raise NotImplementedError

    def others_running(self):
        """Whether anything in this process's group, but itself, runs:
        True, False, or None when this look can't tell, so the caller
        looks again a poll later (a process ended while it looked)."""
        raise NotImplementedError

    def end_by(self, signum):
        """End this process by ``signum``, at its default action; returns
        only if that did not end it."""
        raise NotImplementedError

    def inherited_lock(self, fd):
        """Return ``(found, kinds)`` for descriptor ``fd``, one a lock
        holder inherited: ``found``, the file open there (its ``fstat``),
        and ``kinds``, the ``flock`` locks that open file description
        itself holds on it, as a frozenset of "exclusive" and "shared"
        (empty if it holds none, whoever else does). Raises ``OSError``
        for a descriptor that is not open."""
        raise NotImplementedError


@dataclass
class Interrupts:
    """Counts HUP, INT and TERM: the handler ``syscalls`` installs.

    The handler only records (R-PROC-9): it never raises, never sets a
    disposition, and keeps the first signal, which decides the exit
    status. The wakeup descriptor, written by Python itself, is what wakes
    a wait. A handler interrupted by another may lose a count, never the
    first signal's number.
    """

    first: int | None = None
    count: int = 0

    def handle(self, signum, frame=None):
        """Record one signal."""
        if self.first is None:
            self.first = signum
        self.count += 1


class Supervisor:
    """Runs calls one at a time under the decisions above.

    ``report`` receives each message to show and log (a timeout, a group
    stopped, a group left as it was); the caller passes ``output``'s. A
    message it fails to write is kept, with the error, in
    ``report_failures``, for the caller to deal with once the stop is done.

    ``held`` names the programs a call may run through a held descriptor
    (``Call.program_fd``): the product's pinned cosign alone (R-OTH-5,
    its ``Layout.held_programs``), which each tool's entry point passes.
    Every guard that judges a call by its program reads argv[0] (Sync's
    ``oneoff.check``, its recognition of Podman and its flags, R-OTH-2;
    the spawn's absolute path), but such a call runs the file the
    descriptor is open on, whatever argv[0] says. So only a program none
    of those guards has anything to say of may be run that way, and
    ``run`` refuses any other before it starts anything. ``held`` has no
    default, so a supervisor built without it is refused (``TypeError``)
    before anything runs; given an empty one, it refuses every such call.
    """

    def __init__(self, syscalls, report, *, held):
        self.syscalls = syscalls
        self.report = report
        self.held = tuple(held)
        self.interrupts = Interrupts()
        self.children = []
        self.unfinished = []
        self.report_failures = []
        self._prepared = False
        self._cleaning = False

    def prepare(self):
        """Install the counting handlers; nothing starts before (R-PROC-8)."""
        self.syscalls.prepare(self.interrupts.handle)
        self._prepared = True

    def _acts_on_interrupts(self):
        """Whether a signal now stops the call in hand: after the first one
        and during cleanup, signals are only counted (R-PROC-9)."""
        return self.interrupts.first is not None and not self._cleaning

    def run(self, call):
        """Run one call to its end, its limit or an interrupt.

        Returns ``Ended``. Raises ``Interrupted`` once the call is stopped
        after a signal, or once a terminal call ends by ``SIGINT`` or
        ``SIGHUP``; ``Unfinished`` if its group would not empty; and, from
        ``spawn``, before anything starts, ``NoTerminal`` for a terminal
        call the tool can't give its terminal. A call through a held
        descriptor of a program not in ``held`` is ``ValueError``, before
        anything starts.
        """
        if not self._prepared:
            raise RuntimeError("prepare() must come before the first call")
        if call.program_fd is not None and call.argv[0] not in self.held:
            allowed = f"only {', '.join(self.held)}" if self.held else "no program"
            raise ValueError(
                f"{call.what}: {allowed} may run through a held descriptor"
            )
        if self._acts_on_interrupts():
            # Interrupted already: start nothing more (R-PROC-8).
            raise Interrupted(self.interrupts.first)
        pid, handle = self.syscalls.spawn(call)
        # Recorded at once, before anything can act on a signal that came
        # during the start, so the stop below reaches this child (R-PROC-8).
        child = Child(pid, handle, call, self.syscalls.now())
        self.children.append(child)
        try:
            ended = self._watch(child)
        finally:
            if call.terminal:
                # After every end, a stop's and an abandon's included.
                self._release(child)
        if call.terminal and ended.status in (-signal.SIGINT, -signal.SIGHUP):
            # A Ctrl-C or a hang-up at a terminal call reaches the call, the
            # terminal's foreground group, and not the tool: the run takes
            # it as its own (R-PROC-2).
            self.interrupts.handle(-ended.status)
        if self._acts_on_interrupts():
            raise Interrupted(self.interrupts.first)
        return ended

    def _watch(self, child):
        """Hand a terminal call the terminal, then follow the child to its
        end; a child that can't be watched, or that something unexpected
        befalls, is stopped before the error goes on."""
        call = child.call
        if child.handle is None:
            # No pidfd: its end can't be watched, so it is stopped now, by
            # its group, which is still its own (R-PROC-4).
            self._say(f"{call.what} started but could not be watched; stopping it")
            self._stop(child)
            raise Unwatched(call.what)
        try:
            if call.terminal:
                self.syscalls.hand_over(child)
                # A read before the hand-over stopped it (SIGTTIN): resumed.
                self.signal_group(child, signal.SIGCONT)
            return self._follow(child)
        except Unfinished:
            raise
        except Exception:
            # Something unexpected (a failed hand-over, a read of /proc, a
            # wait): the child is still stopped and reaped before the error
            # goes on (PS-R-015).
            if child.state == "running":
                with contextlib.suppress(Exception):
                    self._stop(child)
            raise

    def _release(self, child):
        """Take the terminal back after a terminal call, reporting (never
        raising) a failure, so the call's own outcome goes on."""
        try:
            self.syscalls.release(child)
        except Exception as error:
            self._say(
                f"the terminal could not be taken back after {child.call.what}: {error}"
            )

    def check(self):
        """Raise ``Interrupted`` if a signal now stops the step in hand
        (R-PROC-2): what a long step of the tool's own, a bounded copy,
        calls between its chunks (``durable.Durable``'s ``stop``), so an
        interrupt ends it promptly. During cleanup it never raises, as
        signals there are only counted (R-PROC-9)."""
        if self._acts_on_interrupts():
            raise Interrupted(self.interrupts.first)

    def replace(self, argv, environment, keep):
        """Hand the run over by replacing this process (HT-R-050 step 6):
        with HUP, INT and TERM blocked, a signal counted by then raises
        ``Interrupted`` instead; else ``syscalls.replace``, which returns
        only by raising once it has undone what it changed.
        Either way the signals are unblocked again, so one sent meanwhile
        is counted then. A blocked signal stays pending across a
        successful exec, for the new updater to take once its own
        handlers are in. Every child must have been reaped (step 1)."""
        if any(child.state != "reaped" for child in self.children):
            raise RuntimeError("a call this run started has not been reaped")
        self.syscalls.block_interrupts()
        try:
            if self.interrupts.first is not None:
                raise Interrupted(self.interrupts.first)
            self.syscalls.replace(argv, environment, keep, self.interrupts.handle)
        finally:
            self.syscalls.unblock_interrupts()

    def pause(self, until):
        """Wait until ``until``, or until a signal comes, interruptibly.

        A lock's bounded wait polls with this (``locks``): a signal ends the
        wait at once and raises ``Interrupted``, as it stops a call
        (R-PROC-2), unless cleanup is running, where signals only count.
        """
        if not self._prepared:
            raise RuntimeError("prepare() must come before a wait")
        if not self._acts_on_interrupts():
            self.syscalls.wait([], until)
        if self._acts_on_interrupts():
            raise Interrupted(self.interrupts.first)

    def read_answer(self, what, fd, prompt, limit=PROMPT_LIMIT, typed=None):
        """Ask at the terminal open at ``fd`` and wait, at most ``limit``
        seconds, for one line; return it as text, without its newline,
        or None if the input ended instead (Ctrl-D, a line cut short by
        one).

        ``what`` names the question in messages, and ``prompt()`` shows
        it, once the terminal is ready and what was typed before is
        discarded (``Syscalls.ready_input``): a key pressed during an
        earlier wait never answers a question not yet shown. The wait
        is the supervisor's own, so a signal ends it at once
        (``Interrupted``, R-PROC-2), and it never passes its limit:
        ``Unanswered`` says what, the limit and the time spent, also
        for a line that came only after the limit, and what was typed
        by then is discarded, as after every refusal. The read never
        waits: a line something else read first leaves the wait
        running to its limit.

        The line is read whole, then judged: more than ``ANSWER_LIMIT``
        bytes, or bytes that are not UTF-8, raise ``BadAnswer``; the
        message says nothing of the answer. Whatever else was typed is
        discarded after every answer, good or bad, and an interrupt
        (``_discard``), so nothing pasted with one is left for the shell
        to run. ``typed()``, if given, is called once a line was read
        whole: the terminal echoed its end.

        ``prompt()`` must never wait: the host's is one write to ``fd``
        itself, which is open non-blocking (``host.show``). It says
        whether the question was taken; one that was not (``EAGAIN``:
        output stopped with Ctrl-S, or full) is tried again every
        ``SHOW_POLL`` seconds through ``pause``, which a signal ends,
        with what was typed meanwhile discarded before each try. The
        limit starts once the terminal is ready and covers that wait
        too, so a caller's locks are held no longer; a question not
        taken by then refuses (``NoTerminal``, naming the limit).
        """
        if not self._prepared:
            raise RuntimeError("prepare() must come before a wait")
        if isinstance(limit, bool) or not (math.isfinite(limit) and limit > 0):
            raise ValueError(f"{what}: limit must be a positive number")
        if self._acts_on_interrupts():
            raise Interrupted(self.interrupts.first)
        try:
            self.syscalls.ready_input(what, fd)
        finally:
            # A signal while it came to the foreground ends the run, whether
            # the terminal is ready or not, and before the question is shown.
            self.check()
        start = self.syscalls.now()
        while not prompt():
            try:
                self.pause(min(self.syscalls.now() + SHOW_POLL, start + limit))
            except Interrupted:
                self._discard(what, fd)
                raise
            self._discard(what, fd)
            # Before the next try, never after: a question shown at the
            # limit would leave no time to answer it.
            if self.syscalls.now() - start >= limit:
                raise NoTerminal(
                    f"{what} could not be asked: the terminal took no output "
                    f"within its limit ({_seconds(limit)}; stopped with Ctrl-S, "
                    "which Ctrl-Q undoes, or full)"
                )
        line = None
        while line is None:
            self._stop_asking(what, fd)
            elapsed = self.syscalls.now() - start
            if elapsed >= limit:
                self._discard(what, fd)
                raise Unanswered(what, limit, elapsed)
            if self.syscalls.await_input(fd, start + limit):
                line = self.syscalls.read_line(fd)
        if line.endswith(b"\n") and typed is not None:
            typed()
        self._stop_asking(what, fd)
        elapsed = self.syscalls.now() - start
        if elapsed > limit:
            self._discard(what, fd)
            raise Unanswered(what, limit, elapsed)
        if not line.endswith(b"\n"):
            # Ctrl-D ends one read, not the queue.
            self._discard(what, fd)
            return None
        wrong, answer = f"longer than {ANSWER_LIMIT} bytes", None
        if len(line) - 1 <= ANSWER_LIMIT:
            try:
                answer = line[:-1].decode("utf-8")
            except UnicodeDecodeError:
                wrong = "not UTF-8 text"
        # After a good answer too: a second line pasted with it would
        # outlast the run, and root's shell would then run it.
        self._discard(what, fd)
        if answer is None:
            raise BadAnswer(f"The answer to {what} was {wrong}.")
        return answer

    def _stop_asking(self, what, fd):
        """Raise ``Interrupted`` if a signal now stops the run, once
        what was typed at the terminal is discarded: HUP and TERM, unlike
        Ctrl-C's INT, flush nothing, and pasted lines left queued would
        reach the shell the tool returns to (7.1e1's review, N-5)."""
        if self._acts_on_interrupts():
            self._discard(what, fd)
            raise Interrupted(self.interrupts.first)

    def _discard(self, what, fd):
        """Discard what was typed at the terminal and not read: after
        every end of a question (an answer, good or bad, the end of
        input, a timeout), so that nothing typed or pasted is left for
        the shell the tool returns to. A flush that fails (the terminal
        hung up, and holds nothing) is passed over: the line was read
        whole, so the question's own outcome stands."""
        with contextlib.suppress(NoTerminal):
            self.syscalls.flush_input(what, fd)

    def _follow(self, child):
        """Wait for a child's end, stopping it at its limit, an interrupt or
        once its output file holds more than ``OUTPUT_LIMIT`` (R-PROC-22).
        A call with an output file is looked at a ``POLL`` apart: nothing
        wakes a wait when a file grows. Every way out carries
        ``child.overflowed``, which a stop's grace may set too."""
        call = child.call
        deadline = child.started + call.limit
        while True:
            if self._acts_on_interrupts():
                status = self._stop(child)
                return self._ended(child, status)
            if self.syscalls.ended(child) is not None:
                # One more look, now its leader has ended: what it wrote
                # since the last poll counts as much as what it wrote
                # before, so the outcome never hangs on when that poll fell.
                running = self.syscalls.running(child)
                overflowed = self._overflowed(child, stopping=running)
                if running:
                    # Its leader ended, but something it started still runs
                    # in its group: stopped now, not left to run to the limit
                    # (with no grace if it wrote past the limit already).
                    if not overflowed:
                        self._say(
                            f"{call.what} ended, but left processes running; "
                            "stopping them"
                        )
                    status = self._stop(child)
                else:
                    status = self._reap(child)
                return self._ended(child, status)
            if self.syscalls.now() >= deadline:
                # Reported before the stop, so the record comes first
                # (R-PROC-1; PS-R-014).
                self._say(
                    f"{call.what} did not finish within its limit "
                    f"({_seconds(call.limit)}); stopping it after "
                    f"{_seconds(self._elapsed(child))}"
                )
                status = self._stop(child)
                return self._ended(child, status, timed_out=True)
            if call.output is None:
                self.syscalls.wait([child], deadline)
                continue
            if self._overflowed(child):
                status = self._stop(child)
                return self._ended(child, status)
            self.syscalls.wait([child], min(deadline, self.syscalls.now() + POLL))

    def _ended(self, child, status, timed_out=False):
        """How a followed child ended, with whether it wrote past the limit."""
        return Ended(
            status,
            self._elapsed(child),
            timed_out=timed_out,
            overflowed=child.overflowed,
        )

    def _overflowed(self, child, stopping=True):
        """Look at a call's output file: whether it holds more than
        ``OUTPUT_LIMIT`` (R-PROC-22). The first look that finds it so marks
        the child and says it, before the stop that follows (``stopping``;
        else the call has ended, and fails all the same); a call with no
        output file never overflows."""
        call = child.call
        if child.overflowed:
            return True
        if call.output is None:
            return False
        if self.syscalls.output_size(call.output) <= OUTPUT_LIMIT:
            return False
        child.overflowed = True
        said = "stopping it" if stopping else "it has ended, and fails"
        self._say(
            f"{call.what} wrote more than {OUTPUT_LIMIT // (1 << 20)} MiB "
            f"of output; {said} after {_seconds(self._elapsed(child))}"
        )
        return True

    def _stop(self, child):
        """Stop a child's group: TERM, CONT, a grace while anything in it
        runs, KILL, then reap once nothing runs (R-PROC-3, R-PROC-6).

        The grace before KILL is the call's own, and a call's output file
        is watched through it, a ``POLL`` apart (``_wait_while_running``):
        one that has written past ``OUTPUT_LIMIT``, before the stop or
        during it, gets no grace, or no more of it, KILL at once
        (R-PROC-22). The wait for KILL to empty the group is always the
        call's grace.

        CONT right after TERM resumes a member that was stopped (Ctrl-Z at
        a terminal call, which the tool does not see), so it acts on TERM
        within the grace instead of waiting for KILL.

        KILL is sent on every path, also when TERM emptied the group (it
        then reaches nothing), so no member that ignored TERM, and no
        program under a lock holder, outlives the stop.
        """
        try:
            self.signal_group(child, signal.SIGTERM)
            self.signal_group(child, signal.SIGCONT)
            grace_ends = self.syscalls.now() + child.call.grace
            self._wait_while_running(child, grace_ends, watch=True)
            self.signal_group(child, signal.SIGKILL)
        except Refused as refusal:
            # Its group can no longer be proved its own: reported, never
            # signalled again (PS-R-008), and the run does not finish.
            self._abandon(child, f"it may not be signalled ({refusal})", refusal)
        if not self._wait_while_running(child, self.syscalls.now() + child.call.grace):
            self._abandon(child, "it did not end after KILL")
        return self._reap(child)

    def _wait_while_running(self, child, end, watch=False):
        """Wait until nothing in the child's group runs or ``end`` comes.

        Returns whether the group emptied. Signals that wake the wait don't
        end it early: the schedule keeps its grace (R-PROC-9). With
        ``watch`` (a stop's grace before KILL), it looks a ``POLL`` apart
        whether the call has written past the limit (``_overflowed``; one
        without an output file never has), and ends at once, not emptied,
        when it has, now or before the stop: a writer that ignores TERM
        gets KILL then, not a grace later (R-PROC-22).
        """
        while self.syscalls.running(child):
            now = self.syscalls.now()
            if now >= end:
                return False
            if watch and self._overflowed(child):
                return False
            if self.syscalls.ended(child) is not None:
                # Its pidfd is readable for good: wait for a signal or the
                # next look at the group only.
                self.syscalls.wait([], min(end, now + POLL))
            else:
                self.syscalls.wait([child], min(end, now + POLL) if watch else end)
        return True

    def _abandon(self, child, why, cause=None):
        """Leave a group that could not be stopped, saying ``why``
        (R-PROC-19).

        Its leader stays unreaped, so the group's number can't be reused
        while a member is left, and nothing signals it again.
        """
        child.state = "abandoned"
        self.unfinished.append(child.call.what)
        self._say(
            f"{child.call.what} could not be stopped: {why}. It started "
            f"{_seconds(self._elapsed(child))} ago, with a limit of "
            f"{_seconds(child.call.limit)}; its processes are left as they are"
        )
        raise Unfinished(child.call.what) from cause

    def _reap(self, child):
        """Reap a child whose group has nothing running.

        It counts as reaped first, so nothing signals it even if the reap
        itself fails after the kernel did it (R-PROC-5).
        """
        child.state = "reaped"
        return self.syscalls.reap(child)

    def _say(self, text):
        """Report a message, keeping a failure to write it rather than
        letting it cost the stop that follows (PS-R-014)."""
        try:
            self.report(text)
        except Exception as error:
            self.report_failures.append((text, error))

    def signal_group(self, child, signum):
        """Send ``signum`` to a child's group, if the rules allow it.

        Raises ``Refused``, sending nothing, unless all of these hold
        (R-PROC-4, R-PROC-5, R-PROC-6; PS-R-008): this supervisor spawned
        the child, in a group of its own (its group is its PID); it is
        neither reaped nor abandoned; the group is greater than 1 and is
        neither this process's PID nor its group; and the child still
        leads it. ``syscalls`` checks again just before the call.
        """
        if not any(child is mine for mine in self.children):
            raise Refused(f"process {child.pid} was not started here")
        if child.state != "running":
            raise Refused(f"{child.call.what} is {child.state}")
        pgid = child.pid
        if not (isinstance(pgid, int) and not isinstance(pgid, bool) and pgid > 1):
            raise Refused(f"process group {pgid!r} is not one to signal")
        if pgid in (self.syscalls.getpid(), self.syscalls.getpgrp()):
            raise Refused(f"process group {pgid} is this process's own")
        if self.syscalls.getpgid(pgid) != pgid:
            raise Refused(f"{child.call.what} no longer leads its group")
        self.syscalls.killpg(pgid, signum)

    def cleanup(self, steps):
        """Run every cleanup step, each tried even if one before it failed.

        Signals during cleanup are only counted: they stop no call and
        skip no step (R-PROC-9). Returns ``(step, error)`` for each step
        that raised, for the caller to say.
        """
        self._cleaning = True
        failed = []
        try:
            for step in steps:
                try:
                    step()
                except Exception as error:  # every step is tried (R-PROC-9)
                    failed.append((step, error))
        finally:
            # On every exit, a BaseException's included, signals act again.
            self._cleaning = False
        return failed

    def exit_status(self, status=0):
        """Return the run's exit status: 1 if a group was left unfinished
        (R-PROC-19), else 128 plus the first signal (R-PROC-2), else
        ``status``."""
        if self.unfinished:
            return UNFINISHED_STATUS
        if self.interrupts.first is not None:
            return 128 + self.interrupts.first
        return status

    def _elapsed(self, child):
        """Return the seconds since a child started."""
        return self.syscalls.now() - child.started


def _seconds(value):
    """Return a number of seconds as messages show it."""
    return f"{value:.1f} s"
