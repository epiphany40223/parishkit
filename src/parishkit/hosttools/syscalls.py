"""The real Syscalls: the only code that spawns, signals, waits or reaps.

The host-tooling spec's Processes and signals: ``supervise`` decides and
this module acts, on Linux only (pidfds, ``waitid`` on a pidfd). Only a
tool's entry point builds one, and passes it to ``supervise`` (a
structural rule holds every other module to that). What it does:

- **Starting** (R-PROC-14, R-PROC-21): ``os.posix_spawn`` of an absolute
  program with an argument list, a constructed environment (a fixed
  ``PATH``, ``LC_ALL=C.UTF-8`` and only what the call names), standard
  input ``/dev/null``, standard output and error to the file the call
  names (an unlinked temporary file its caller opened) or ``/dev/null``,
  a process group of its own (``setpgroup=0``), an empty signal mask and
  every catchable signal at its default. ``subprocess`` is never used: it
  reaps a child whenever it is signalled or waited for. A lock holder's
  call also gets its locks, from descriptor ``HELD`` up, and no other
  call gets one (R-LCK-11). A quiet call's standard output is
  ``/dev/null``, its standard error alone going to its file; a call run
  through a descriptor it holds (``program_fd``) gets that descriptor at
  ``PROGRAM``, and the kernel runs the file open there
  (``HELD_PROGRAM_PATH``), not whatever its name holds by then.
- **The lock holder's own calls** (R-LCK-8): its program is started in
  the holder's group, not one of its own, and signalled only through its
  pidfd; whether anything else in the holder's group runs is read from
  ``/proc``; and the holder ends by its program's ``SIGINT`` or ``SIGHUP``
  itself, at the signal's default action. Before it starts anything, a
  holder mode reads which locks the descriptors it inherited hold
  (``inherited_lock``), from ``/proc/self/fdinfo``, which names those of
  that one open file description and takes none.
- **The pidfd**, opened at once after the spawn: the child can't have been
  reaped meanwhile, since nothing reaps but this module and ``SIGCHLD``
  is at its default. If it can't be opened, the child is still recorded
  (its group is its own and it is unreaped, R-PROC-4) and returned
  without one, for ``supervise`` to stop.
- **Signalling a group** (R-PROC-4): the rules are checked again just
  before ``os.killpg``: a child this object spawned and has not reaped,
  a group above 1 that is neither this process's PID nor its group, and
  still led by that child.
- **Waiting without reaping**: a selector over the children's pidfds and
  the wakeup descriptor the signal handlers write to, and a deadline; a
  child's status is read with ``os.waitid(..., WNOWAIT)``, and reaping
  never blocks. Whether anything in a group runs is read from ``/proc``
  (a zombie does not run).
- **The terminal** (R-PROC-7): the tool's standard input, if it is a
  terminal; ``/dev/tty`` is never opened. A terminal call is refused
  before it starts unless the tool's standard input, output and error are
  all terminals and the tool is its terminal's foreground group; the call
  keeps the tool's three. Both hand-overs (``os.tcsetpgrp``), and the
  restore of the terminal's modes, run with ``SIGTTOU`` blocked, never
  ignored: the tool takes the terminal back as a background process,
  which would otherwise stop it. The modes are saved before the hand-over
  and put back after the give-back, so a call that dies at a password
  prompt does not leave echo off. A call whose leader has already ended
  is still handed the terminal: until it is reaped, its group exists.
- **An answer at the terminal** (B-13, B-14): through the descriptor the
  host opened for it, standard input's own terminal opened again,
  non-blocking. The tool must be that terminal's foreground group (a
  read from the background would stop it). In the background, where sudo
  starts a tool whose output goes to ``tee`` or whose input is a pipe, it
  first lets itself be stopped once, for which sudo brings it forward
  (``ready_input``). And the terminal must give
  its input a line at a time (``ICANON``), so that one read takes a
  whole line; then what was typed before is discarded
  (``tcflush``). The wait is the selector's, with the wakeup
  descriptor; the read never waits.
"""

import contextlib
import errno
import os
import posixpath
import selectors
import signal
import termios
import time

from . import layout
from .supervise import INTERRUPTS, LINE_LIMIT, NoTerminal, Refused
from .supervise import Syscalls as Decisions

# How long a wait may be when a child has no pidfd to wake it.
UNWATCHED_POLL = 0.1

# How long a tool that sudo brought to the foreground waits before it discards
# what was typed. Until then sudo leaves that in the person's own terminal; it
# starts to pass it on in the same turn in which it resumes the tool (sudo
# 1.9.15p5's exec_pty.c, sudo-rs 0.2.13's parent.rs), so within milliseconds.
# Half a second is no bound that sudo gives, only ample room for a slow server.
# The question is shown right after the discard, so a line that arrives later
# was typed with the question there, and is an answer.
SETTLE = 0.5

# Every child's environment starts from this, and a call may not replace it.
BASE_ENVIRONMENT = {"PATH": layout.PROGRAM_PATH, "LC_ALL": "C.UTF-8"}

# The descriptor a terminal call reads: the tool's standard input.
TERMINAL = 0


class Syscalls(Decisions):
    """The real machine, for ``supervise.Supervisor``."""

    def __init__(self):
        self._unreaped = set()
        self._selector = None
        self._wakeup = None
        self._previous_wakeup = -1
        # The terminal's modes as they were before each terminal call.
        self._modes = {}
        # The zombies in this process's group at its last look (the lock
        # holder's, ``others_running``).
        self._zombies = frozenset()

    def prepare(self, handler):
        """Make the process ready to start children (R-PROC-14, R-PROC-18).

        The wakeup descriptor comes first, so a signal right after a
        handler is installed still wakes a wait; then ``SIGCHLD`` goes to
        its default, whatever the tool inherited (an ignored ``SIGCHLD``
        makes the kernel reap children itself), and HUP, INT and TERM get
        the counting handler and are unblocked, even if the tool started
        with them ignored or blocked.
        """
        read, write = os.pipe()
        os.set_blocking(read, False)
        os.set_blocking(write, False)
        self._previous_wakeup = signal.set_wakeup_fd(write, warn_on_full_buffer=False)
        self._wakeup = (read, write)
        self._selector = selectors.DefaultSelector()
        self._selector.register(read, selectors.EVENT_READ)
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        for signum in INTERRUPTS:
            signal.signal(signum, handler)
        signal.pthread_sigmask(signal.SIG_UNBLOCK, INTERRUPTS)
        mark_inherited_non_inheritable()

    def close(self):
        """Undo ``prepare``'s descriptors: the wakeup descriptor goes back to
        what it was, and the pipe and the selector are closed. The handlers
        stay; a tool closes this only as it ends (a test puts them back)."""
        if self._wakeup is None:
            return
        signal.set_wakeup_fd(self._previous_wakeup)
        self._selector.close()
        for descriptor in self._wakeup:
            os.close(descriptor)
        self._wakeup = None

    def spawn(self, call):
        """Start ``call`` in a group of its own; return ``(pid, pidfd)``.

        The pidfd is None if it could not be opened: the child is then
        recorded all the same, for ``supervise`` to stop by its group.
        """
        program = call.argv[0]
        if not posixpath.isabs(program):
            raise ValueError(f"{call.what}: the program must be an absolute path")
        environment = environment_for(call)
        if call.terminal:
            check_foreground(call)
        pid = os.posix_spawn(
            spawn_path(call),
            list(call.argv),
            environment,
            file_actions=file_actions(call),
            setpgroup=0,
            # Passed explicitly: left out, posix_spawn keeps the tool's mask.
            setsigmask=(),
            setsigdef=catchable_signals(),
        )
        self._unreaped.add(pid)
        try:
            pidfd = os.pidfd_open(pid)
        except OSError:
            return pid, None
        return pid, pidfd

    def spawn_member(self, call, environment):
        """Start ``call``'s program in this process's own group: the lock
        holder's, so the program is a member of the holder's group and
        never leads one (R-LCK-8).

        No file actions: the program gets the holder's standard input,
        output and error, which the tool's spawn set, and nothing else,
        since ``prepare`` made every other descriptor non-inheritable (the
        locks' and ``REPORT`` included, R-LCK-11). ``environment`` is the
        holder's own, which the tool built for the program (R-PROC-21):
        the holder's entry point reads it and passes it here, so this
        module never reads the environment itself.
        """
        program = call.argv[0]
        if not posixpath.isabs(program):
            raise ValueError(f"{call.what}: the program must be an absolute path")
        pid = os.posix_spawn(
            program,
            list(call.argv),
            environment,
            setsigmask=(),
            setsigdef=catchable_signals(),
        )
        self._unreaped.add(pid)
        try:
            pidfd = os.pidfd_open(pid)
        except OSError:
            return pid, None
        return pid, pidfd

    def block_interrupts(self):
        """Block HUP, INT and TERM (the hand-off, HT-R-050 step 6)."""
        signal.pthread_sigmask(signal.SIG_BLOCK, INTERRUPTS)

    def unblock_interrupts(self):
        """Unblock them again."""
        signal.pthread_sigmask(signal.SIG_UNBLOCK, INTERRUPTS)

    def replace(self, argv, environment, keep, handler):
        """Exec ``argv`` in this process (``os.execve``), the interrupts
        blocked by the caller: the descriptors ``keep`` made inheritable,
        the handlers back at their defaults and the wakeup descriptor let
        go (its pipe and the selector stay close-on-exec, as ``prepare``
        made them, so the new program gets neither). A failed exec, or any
        step before it that fails (an argument ``execve`` refuses with a
        ``ValueError``, a descriptor that cannot be made inheritable),
        puts each back as it was and raises its error: else the handlers
        would stay the defaults, and a signal once unblocked would end the
        run with nothing reported or undone."""
        program = argv[0]
        if not posixpath.isabs(program):
            raise ValueError("the program to replace this one must be an absolute path")
        try:
            for fd in keep:
                os.set_inheritable(fd, True)
            for signum in INTERRUPTS:
                signal.signal(signum, signal.SIG_DFL)
            signal.set_wakeup_fd(-1)
            os.execve(program, list(argv), environment)
        except BaseException:
            signal.set_wakeup_fd(self._wakeup[1], warn_on_full_buffer=False)
            for signum in INTERRUPTS:
                signal.signal(signum, handler)
            for fd in keep:
                # One that could not be made inheritable may be closed:
                # the error that ended the exec is the one to raise.
                with contextlib.suppress(OSError):
                    os.set_inheritable(fd, False)
            raise

    def signal_child(self, child, signum):
        """Signal one child through its pidfd, only while it is unreaped
        (R-PROC-4, R-PROC-5); never by its number."""
        if child.pid not in self._unreaped or child.handle is None:
            raise Refused(f"{child.call.what} has no pidfd to signal it through")
        with contextlib.suppress(ProcessLookupError):  # it has ended
            signal.pidfd_send_signal(child.handle, signum)

    def others_running(self):
        """Whether anything in this process's group but itself runs: True,
        False, or None when this look can't tell (see ``look_at_group``)."""
        answer, self._zombies = look_at_group(
            group_scan(os.getpgrp()), os.getpid(), self._zombies
        )
        return answer

    def end_by(self, signum):
        """End this process by ``signum`` at its default action: the lock
        holder ends so when its program did, so the tool sees a held
        call's end as an unheld one's (R-PROC-2). ``prepare`` left the
        signal unblocked; this returns only if the signal did not end the
        process."""
        signal.signal(signum, signal.SIG_DFL)
        signal.raise_signal(signum)

    def inherited_lock(self, fd):
        """The file at an inherited descriptor and the flocks its open file
        description holds (see ``supervise.Syscalls``).

        Read from ``/proc/self/fdinfo/FD``, whose ``lock:`` lines are the
        locks owned by that open file description, never another's on the
        same file. A probe with ``flock`` itself would be unsound: on a
        free lock it takes it, on a shared one held by another it joins
        it, and on our own it may convert it. Reading changes nothing.
        """
        found = os.fstat(fd)
        with open(posixpath.join("/proc/self/fdinfo", str(fd)), "rb") as info:
            return found, flocks(info.read())

    def hand_over(self, child):
        """Make a terminal call's group the terminal's foreground group."""
        if child.pid not in self._unreaped:
            raise Refused(f"{child.call.what} is not an unreaped child")
        self._modes[child.pid] = termios.tcgetattr(TERMINAL)
        with ttou_blocked():
            os.tcsetpgrp(TERMINAL, child.pid)

    def release(self, child):
        """Make the tool's own group the terminal's foreground group again,
        and put back the modes the terminal had before the call (a call
        killed at a password prompt leaves echo off). ``TCSANOW``, not
        ``TCSADRAIN``: a terminal whose output is held (Ctrl-S) would make
        a drain wait without end."""
        modes = self._modes.pop(child.pid, None)
        # Both are tried, and a failure of each is said, not only the last.
        failures = []
        with ttou_blocked():
            try:
                os.tcsetpgrp(TERMINAL, os.getpgrp())
            except OSError as error:
                failures.append(f"giving it back: {error}")
            if modes is not None:
                try:
                    termios.tcsetattr(TERMINAL, termios.TCSANOW, modes)
                except (OSError, termios.error) as error:
                    failures.append(f"putting back its modes: {error}")
        if failures:
            raise OSError("; ".join(failures))

    def wait(self, children, deadline):
        """Wait for a child's pidfd, the wakeup descriptor or ``deadline``.

        A child without a pidfd can't wake the wait, so the wait is then
        at most ``UNWATCHED_POLL``. The wakeup descriptor is drained, so a
        signal wakes one wait, not every one after.
        """
        timeout = max(0.0, deadline - self.now())
        registered = []
        for child in children:
            if child.handle is None:
                timeout = min(timeout, UNWATCHED_POLL)
            else:
                self._selector.register(child.handle, selectors.EVENT_READ)
                registered.append(child.handle)
        try:
            self._selector.select(timeout)
        finally:
            for handle in registered:
                self._selector.unregister(handle)
        self._drain()

    def ready_input(self, what, fd):
        """Refuse (``NoTerminal``) unless the tool is the foreground
        group of the terminal open at ``fd`` and that terminal gives
        its input a line at a time; then discard what was typed before
        (``flush_input``).

        A tool in the background first asks to come forward (#4080). sudo
        gives a command a terminal of its own, and starts one in the
        background of it if any of its standard descriptors is a pipe
        (``sudo TOOL | tee``, ``curl | sudo bash``). It brings the command
        forward once the system stopped that for touching the terminal
        (``SIGTTOU``). The touch is the flush, which is due anyway and
        changes no mode: modes read before the stop could be stale after
        it, since a shell has its own while it waits for a line. It must be
        this process that is stopped, not a child of it: sudo-rs before
        0.2.14 (Ubuntu 26.04) wakes the command alone. At a shell, a tool
        started with ``&`` stays stopped until ``fg``. Where nobody could
        wake it (an orphaned group), the system gives an error (``EIO``) in
        place of the stop, and the tool refuses; as it does where
        ``SIGTTOU`` is ignored, so that nothing stops it.

        Once in front, it waits ``SETTLE`` seconds, less if a signal comes:
        only now does sudo pass on what was typed earlier, which the last
        flush must find, or a stray Enter would answer the question."""
        try:
            if os.tcgetpgrp(fd) != os.getpgrp():
                with contextlib.suppress(NoTerminal):
                    self.flush_input(what, fd)
                if os.tcgetpgrp(fd) == os.getpgrp():
                    self.wait([], self.now() + SETTLE)
            # Only now: both may have changed while it was stopped.
            foreground = os.tcgetpgrp(fd)
            by_line = termios.tcgetattr(fd)[3] & termios.ICANON
        except (OSError, termios.error):
            # A terminal, but not the tool's controlling one.
            raise NoTerminal(
                f"{what} needs the tool's own terminal: run it directly in one"
            ) from None
        if foreground != os.getpgrp():
            raise NoTerminal(f"{what} needs the terminal; run it in the foreground")
        if not by_line:
            raise NoTerminal(
                f"{what} needs a terminal that gives its input a line at a "
                "time, and this one does not (stty sane puts that right)"
            )
        self.flush_input(what, fd)

    def flush_input(self, what, fd):
        """Discard what was typed at the terminal open at ``fd`` and not
        yet read (``TCIFLUSH``); ``NoTerminal`` if it cannot be."""
        try:
            termios.tcflush(fd, termios.TCIFLUSH)
        except (OSError, termios.error):
            raise NoTerminal(
                f"{what} needs a terminal whose earlier input can be "
                "discarded, and this one's could not be"
            ) from None

    def await_input(self, fd, deadline):
        """Wait for ``fd`` to have something to read, the wakeup
        descriptor or ``deadline``; return whether ``fd`` has. A
        terminal that gives lines has something once a whole line was
        typed, or at its end of input or its hang-up."""
        self._selector.register(fd, selectors.EVENT_READ)
        try:
            ready = self._selector.select(max(0.0, deadline - self.now()))
        finally:
            self._selector.unregister(fd)
        self._drain()
        return any(key.fd == fd for key, _ in ready)

    def read_line(self, fd):
        """Read one line from the terminal open, non-blocking, at
        ``fd``: at most ``LINE_LIMIT`` bytes, a whole line of a terminal
        that gives lines; none at the end of input, or once the terminal
        hung up (``EIO``); None if nothing is there to read after all
        (something else read it first)."""
        try:
            return os.read(fd, LINE_LIMIT)
        except BlockingIOError:
            return None
        except OSError as error:
            if error.errno != errno.EIO:
                raise
            return b""

    def _drain(self):
        """Read everything the signal handlers wrote to the wakeup pipe."""
        while True:
            try:
                if not os.read(self._wakeup[0], 512):
                    return
            except BlockingIOError:
                return

    def ended(self, child):
        """Return the leader's status if it has ended, without reaping it."""
        result = self._waitid(child, os.WEXITED | os.WNOWAIT | os.WNOHANG)
        return None if result is None else status_of(result)

    def running(self, child):
        """Whether anything in the child's group runs, read from /proc."""
        return any(state not in ENDED for state in group_states(child.pid))

    def reap(self, child):
        """Reap the leader, which must have ended; this never blocks.

        A ``waitid`` that fails may still have reaped it, so the child is
        forgotten then too (R-PROC-5); only one that has not ended is kept.
        """
        try:
            result = self._waitid(child, os.WEXITED | os.WNOHANG)
        except BaseException:
            self._forget(child)
            raise
        if result is None:
            raise RuntimeError(f"{child.call.what} has not ended; not reaped")
        self._forget(child)
        return status_of(result)

    def _forget(self, child):
        """Drop a child that may have been reaped, and close its pidfd."""
        self._unreaped.discard(child.pid)
        if child.handle is not None:
            os.close(child.handle)

    def _waitid(self, child, options):
        """Call ``os.waitid`` on the child's pidfd, or its PID without one.

        Without a pidfd the PID is safe to use: the child is unreaped, so
        its PID can't have been reused.
        """
        if child.handle is None:
            return os.waitid(os.P_PID, child.pid, options)
        return os.waitid(os.P_PIDFD, child.handle, options)

    def killpg(self, pgid, signum):
        """Signal a group, once the rules hold again (R-PROC-4)."""
        if pgid not in self._unreaped:
            raise Refused(f"process group {pgid!r} is not an unreaped child's")
        if not (isinstance(pgid, int) and pgid > 1):
            raise Refused(f"process group {pgid!r} is not one to signal")
        if pgid in (os.getpid(), os.getpgrp()):
            raise Refused(f"process group {pgid} is this process's own")
        if os.getpgid(pgid) != pgid:
            raise Refused(f"process {pgid} no longer leads its group")
        with contextlib.suppress(ProcessLookupError):  # nothing left to signal
            os.killpg(pgid, signum)

    def getpid(self):
        """Return this process's PID."""
        return os.getpid()

    def getpgrp(self):
        """Return this process's group."""
        return os.getpgrp()

    def getpgid(self, pid):
        """Return the group process ``pid`` is in now."""
        return os.getpgid(pid)

    def now(self):
        """Return the monotonic clock, in seconds."""
        return time.monotonic()

    def output_size(self, fd):
        """Return the size of a call's output file, from its descriptor."""
        return os.fstat(fd).st_size


def mark_inherited_non_inheritable():
    """Make every descriptor from 3 up that the tool inherited
    non-inheritable, so a child gets only the ones its spawn names.

    Python opens its own non-inheritable already; a launcher may have left
    others open without close-on-exec, and ``posix_spawn`` has no way to
    close them in the child. The directory ``listdir`` read is gone by the
    time its numbers are used, which is the one error ignored.
    """
    for name in os.listdir("/proc/self/fd"):
        descriptor = int(name)
        if descriptor < 3:
            continue
        try:
            os.set_inheritable(descriptor, False)
        except OSError as error:
            if error.errno != errno.EBADF:
                raise


# The descriptors a terminal call keeps, as refusals name them.
STANDARD = ((0, "standard input"), (1, "standard output"), (2, "standard error"))


# The descriptor a lock holder finds its first lock at (R-LCK-8); a second
# is at HELD + 1. A holder keeps at most two locks (the deployment lock
# and a host command's own, or an update's server-wide lock), so REPORT,
# just above, is always free.
HELD = 3

# The descriptor a lock holder writes its own messages to: the tool's
# standard error, which the tool gives it there. Never the call's output
# (the holder's own standard output and error, for a call that is not a
# terminal's), which the tool reads: a message there would be read as the
# program's.
REPORT = HELD + 2

# Where a call run through a descriptor it holds (``Call.program_fd``)
# finds it, and the name the kernel runs it by: the file open there, the
# one the tool checked, whatever the name it was opened by holds now. A
# held call never has one, so ``HELD`` is never in its way.
PROGRAM = 3
HELD_PROGRAM_PATH = f"/proc/self/fd/{PROGRAM}"


def spawn_path(call):
    """The path ``posix_spawn`` runs for ``call``: ``HELD_PROGRAM_PATH``
    for a call run through a held descriptor, else its program's own."""
    return HELD_PROGRAM_PATH if call.program_fd is not None else call.argv[0]


def file_actions(call):
    """Return the spawn's file actions for ``call``.

    A terminal call keeps the tool's standard input, output and error;
    any other gets ``/dev/null`` as input and its output file (or
    ``/dev/null``) as output and error, a quiet one ``/dev/null`` as
    output and its file as error. A call run through a held descriptor
    gets it at ``PROGRAM`` once the standard descriptors are set, so an
    output file at ``PROGRAM`` is already copied. One already at
    ``PROGRAM`` is copied onto itself, which glibc (2.29 and later, its
    bug 23640; Ubuntu 24.04 ships 2.39) makes inheritable, as POSIX has
    required since 2024: tier P proves it (P3). A call with ``locks`` (a
    lock holder's) also gets each, in order, at ``HELD`` and ``HELD +
    1``, and the tool's own standard error at ``REPORT`` for the
    holder's messages; no other call gets any of these (R-LCK-11).

    These go in two steps, so none is overwritten before it is moved (a
    lock may already sit where another goes): each is first copied to a
    parking descriptor above every descriptor named here, then from there
    to its place, and the parking descriptors are closed. That also
    clears close-on-exec on a lock already in its place, which ``dup2``
    onto itself would not do under POSIX before 2024. They are parked
    before the standard descriptors are set, so the tool's standard error
    is parked before the call's output replaces it, and placed after, so
    an output at a lock's place is already copied.
    """
    actions = []
    if not call.terminal:
        null = str(layout.DEV_NULL)
        actions.append((os.POSIX_SPAWN_OPEN, 0, null, os.O_RDONLY, 0))
        if call.output is None or call.quiet:
            actions.append((os.POSIX_SPAWN_OPEN, 1, null, os.O_WRONLY, 0))
        else:
            actions.append((os.POSIX_SPAWN_DUP2, call.output, 1))
        error = call.output if call.quiet and call.output is not None else 1
        actions.append((os.POSIX_SPAWN_DUP2, error, 2))
    if call.program_fd is not None:
        actions.append((os.POSIX_SPAWN_DUP2, call.program_fd, PROGRAM))
    if not call.locks:
        return actions
    sources = (*call.locks, 2)
    places = (*range(HELD, HELD + len(call.locks)), REPORT)
    parked = max(*sources, *places, call.output or 0) + 1
    parking = range(parked, parked + len(sources))
    park = [(os.POSIX_SPAWN_DUP2, *pair) for pair in zip(sources, parking, strict=True)]
    place = [(os.POSIX_SPAWN_DUP2, *pair) for pair in zip(parking, places, strict=True)]
    return park + actions + place + [(os.POSIX_SPAWN_CLOSE, fd) for fd in parking]


def check_foreground(call):
    """Refuse a terminal call unless the tool's standard input, output and
    error are terminals, and the foreground group of its standard input's
    is the tool's own (R-PROC-7); a refusal says which is wrong."""
    for descriptor, name in STANDARD:
        if not os.isatty(descriptor):
            raise NoTerminal(
                f"{call.what} needs a terminal, and the tool's {name} is not "
                "one (piped or redirected?): run it directly in a terminal"
            )
    try:
        foreground = os.tcgetpgrp(TERMINAL)
    except OSError:
        # A terminal, but not the tool's controlling one.
        raise NoTerminal(
            f"{call.what} needs the tool's own terminal: run it directly in one"
        ) from None
    if foreground != os.getpgrp():
        raise NoTerminal(f"{call.what} needs the terminal; run it in the foreground")


@contextlib.contextmanager
def ttou_blocked():
    """Block ``SIGTTOU`` (never ignore it) while the tool changes its
    terminal, so a tool in the background is not stopped by the change;
    the mask is put back after."""
    previous = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTTOU})
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, previous)


def environment_for(call):
    """Return a call's environment: the base, plus what the call names."""
    environment = dict(BASE_ENVIRONMENT)
    for name, value in call.env:
        if name in BASE_ENVIRONMENT:
            raise ValueError(f"{call.what}: {name} is fixed for every program")
        environment[name] = value
    return environment


def catchable_signals():
    """Return every signal a process can catch, to set to its default."""
    return signal.valid_signals() - {signal.SIGKILL, signal.SIGSTOP}


def status_of(result):
    """Return a ``waitid`` result as a status: the exit code, or minus the
    signal that ended the process (as ``subprocess`` does)."""
    if result.si_code == os.CLD_EXITED:
        return result.si_status
    return -result.si_status


def group_states(pgid):
    """Return the state of each process in group ``pgid``, from /proc."""
    return [state for _, state in group_scan(pgid)[0]]


def stat_fields(name):
    """The fields of ``/proc/NAME/stat`` after the command name, which may
    hold spaces and parentheses, so they are read after its last ``)``."""
    with open(posixpath.join("/proc", name, "stat"), "rb") as stat:
        return stat.read().rsplit(b")", 1)[1].split()


# The states of a process, or a thread, that has ended.
ENDED = ("Z", "X")


def group_scan(pgid, listdir=os.listdir, read=stat_fields):
    """Return ``(members, complete)``: ``(pid, state)`` for each process in
    group ``pgid``, from /proc, and whether no process ended while /proc
    was read (one that did is skipped, its group unknown).

    A process whose main thread has ended shows as a zombie while its
    other threads still run, and act. So a member that shows as ended is
    given the state of one of its threads that has not, if any has
    (R-LCK-8, R-PROC-6). A thread that ends while its process's threads
    are read counts as a process that ended while read: it may have made
    a process after the listing, and that process's maker may now have
    ended with it.
    """
    members, complete = [], True
    for name in listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            fields = read(name)
            if int(fields[2]) != pgid:
                continue
            state = fields[0].decode("ascii")
            if state in ENDED:
                state = live_thread(name, listdir, read) or state
        except OSError as error:
            if error.errno in (errno.ENOENT, errno.ESRCH):
                complete = False
                continue
            raise
        members.append((int(name), state))
    return members, complete


def live_thread(name, listdir, read):
    """Return the state of a thread of process ``name`` that has not
    ended, from ``/proc/NAME/task``, or None if every thread has."""
    for task in listdir(posixpath.join("/proc", name, "task")):
        state = read(posixpath.join(name, "task", task))[0].decode("ascii")
        if state not in ENDED:
            return state
    return None


# How fdinfo writes a flock's type: the kernel's F_WRLCK and F_RDLCK.
FLOCK_KINDS = {b"WRITE": "exclusive", b"READ": "shared"}


def flocks(fdinfo):
    """The ``flock`` locks an fdinfo's ``lock:`` lines show, as a frozenset
    of "exclusive" and "shared". Each line is the kernel's
    ``lock:\t1: FLOCK  ADVISORY  WRITE PID DEV:INODE 0 EOF``; POSIX and
    OFD record locks (``POSIX``, ``OFDLCK``) are not ``flock``'s, and any
    other type is neither kind."""
    kinds = set()
    for line in fdinfo.splitlines():
        words = line.split()
        if words[:1] == [b"lock:"] and words[2:4] == [b"FLOCK", b"ADVISORY"]:
            kind = FLOCK_KINDS.get(words[4] if len(words) > 4 else b"")
            if kind is not None:
                kinds.add(kind)
    return frozenset(kinds)


def look_at_group(scan, me, zombies_before):
    """Whether anything in a group but ``me`` runs, from ``group_scan``'s
    ``scan``: True, False, or None when the scan can't tell; and the
    group's zombies now, for the next look's ``zombies_before``.

    A scan is not one moment: /proc is listed, then each process read. A
    member listed alive can fork and then end before it is read, and its
    child, made after the listing, is not in it. So a scan that finds
    nothing running proves the group empty only if no such member can
    hide in it. Any member that ended while the scan ran shows up in it:
    as a process that ended while read (``complete`` is False: its group
    is unknown, so any counts), or as a zombie not there at the look
    before. Either makes the answer None, and the holder looks again a
    poll later: a child made before that member ended is then listed,
    alive, unless it does the same in turn, and is caught the same way.
    A zombie already there at the look before had ended by the time that
    look read it, so before this look began: anything it made is listed
    in this one. (A member whose main thread has ended while others run
    is not a zombie here: ``group_scan`` gives it a live thread's state.)
    (The one way past
    this is a member made during the listing whose PID wrapped below the
    listing's place, whose maker then ended and was reaped before the
    listing reached it: PIDs wrap after ``pid_max``, millions on Linux.)

    A zombie that stays, such as a program its holder could not reap, so
    holds the answer back for one look, not for ever.
    """
    members, complete = scan
    others = [(pid, state) for pid, state in members if pid != me]
    zombies = frozenset(pid for pid, state in others if state in ENDED)
    if any(state not in ENDED for _, state in others):
        return True, zombies
    if not complete or not zombies <= zombies_before:
        return None, zombies
    return False, zombies
