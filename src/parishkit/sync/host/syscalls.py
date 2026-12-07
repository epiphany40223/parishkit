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
  reaps a child whenever it is signalled or waited for.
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
"""

import contextlib
import errno
import os
import posixpath
import selectors
import signal
import termios
import time

from . import paths
from .supervise import INTERRUPTS, NoTerminal, Refused
from .supervise import Syscalls as Decisions

# How long a wait may be when a child has no pidfd to wake it.
UNWATCHED_POLL = 0.1

# Every child's environment starts from this, and a call may not replace it.
BASE_ENVIRONMENT = {"PATH": paths.PROGRAM_PATH, "LC_ALL": "C.UTF-8"}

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
            # Standard input, output and error stay the tool's terminal.
            actions = []
        else:
            null = str(paths.DEV_NULL)
            actions = [(os.POSIX_SPAWN_OPEN, 0, null, os.O_RDONLY, 0)]
            if call.output is None:
                actions.append((os.POSIX_SPAWN_OPEN, 1, null, os.O_WRONLY, 0))
            else:
                actions.append((os.POSIX_SPAWN_DUP2, call.output, 1))
            actions.append((os.POSIX_SPAWN_DUP2, 1, 2))
        pid = os.posix_spawn(
            program,
            list(call.argv),
            environment,
            file_actions=actions,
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
        return any(state not in ("Z", "X") for state in group_states(child.pid))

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
    """Return the state of each process in group ``pgid``, from /proc.

    A process that ends while it is read is skipped. The command name in
    ``stat`` may hold spaces and parentheses, so the fields are read after
    its last ``)``.
    """
    states = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(posixpath.join("/proc", name, "stat"), "rb") as stat:
                fields = stat.read().rsplit(b")", 1)[1].split()
        except OSError as error:
            if error.errno in (errno.ENOENT, errno.ESRCH):
                continue
            raise
        if int(fields[2]) == pgid:
            states.append(fields[0].decode("ascii"))
    return states
