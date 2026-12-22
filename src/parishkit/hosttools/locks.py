"""The deployment, intent and host-command locks, and the lock holder.

The host-tooling spec's Locks, and Processes and signals (The lock
holder). Pure logic: the lock files are opened and locked through
``durable`` (whose filesystem the entry point gives it), waits go
through ``supervise``'s ``Supervisor.pause``, and the holder works over an
injected ``Syscalls``, so all of it is tested on fakes; tier P proves it
with real locks, processes and signals.

The locks (``fcntl.flock`` in the real adapter), whose files are the
product's (``Files``, its ``Layout.locks``; Sync's in ``paths``):

- **deployment** (``Files.deployment``): the installer and the
  updater hold it exclusively for their whole run, a host command shared
  (R-LCK-1);
- **intent** (``Files.intent``): the installer holds it exclusively
  for its whole run, taken first, so a host command, which probes it,
  refuses at once while an installer runs or is about to, even while the
  installer still waits for the deployment lock (R-LCK-4, R-LCK-5); a
  second installer finds it held and is refused (R-LCK-2);
- **host command** (``Files.command``): one host command at a time; a
  second refuses at once, naming the first from the note the first wrote
  in the lock's file when it took it (R-LCK-16).

A take's only answers are "taken" and "held by another"; any other
error, opening the file included, means the lock's state is unknown,
which is never taken for either: the run refuses (``Unknown``, R-LCK-7).
A host command never waits for a lock (R-LCK-5). The installer's waits
are polled, bounded and interruptible: it tolerates a probe's momentary
hold of the intent lock for ``PROBE_WAIT``, and waits ``COMMAND_WAIT``
for running host commands before refusing with nothing changed (R-LCK-3).

The lock holder (R-LCK-8, R-LCK-9, R-LCK-11): a call that may still act
after its tool is killed outright runs under a holder, the same zipapp
started in holder mode (``held`` builds its call, ``holder_call`` reads it
back). The holder is a call like any other, in a group of its own that
it leads, given the deployment lock's descriptor (and a host command's
holder the host-command lock's too, so R-LCK-16 holds while a killed
host command's call still runs, or an update's the server-wide lock's,
so no other product's run starts meanwhile) and no other; it starts the
program in
that same group, without them. The tool signals only that group, so one
KILL reaches the holder and the program together, and the locks go only
when the holder dies. Killed outright, the tool leaves ``Holder`` to keep
the call's limit and grace itself. Each tool's entry point runs
``Holder`` when its arguments start with ``HOLD``; the entry points
arrive with their own tasks (6.1, 7.1). Holder mode runs as root and
anyone who may run the tool may give it ``HOLD`` arguments, so before it
starts anything its entry point proves, with ``check_inherited``, that
it holds the locks a tool's spawn gives a holder, which no caller can
pass through ``sudo``.
"""

import contextlib
import errno
import signal
import stat
from dataclasses import dataclass

from .durable import PRIVATE, ROOT
from .layout import SERVER_LOCK
from .layout import LockFiles as Files
from .output import shown
from .supervise import OUTPUT_LIMIT, POLL, Call, Child, Interrupts, Refused

# How long the installer keeps trying the intent lock while a host
# command's probe may hold it for a moment (R-LCK-4).
PROBE_WAIT = 5.0
# How long the installer waits for running host commands (R-LCK-3).
COMMAND_WAIT = 60.0
# How long a run that a person started waits for the server-wide lock
# (Proposed, HT-R-018); a timer's run defers at once.
SERVER_WAIT = 5.0
# How often a bounded wait tries a lock again.
LOCK_POLL = 0.25

# The argument that starts a tool's zipapp as a lock holder.
HOLD = "hold"

# The holder's standard output: for a call that is not a terminal's, the
# call's output file, which the tool's spawn put at the holder's 1 and 2,
# and which its program inherits from it, the same open file description,
# so its size is the program's output (R-PROC-22). For a terminal call it
# is the terminal, and for a call without an output file /dev/null: each
# has a size of 0, which never passes the limit.
OUTPUT = 1

BUSY = (
    "The installer or an update is running, or about to start: run this "
    "again once it has finished."
)
# The deployment lock is held exclusively but the intent lock is free: an
# installer's or update's held call, its run killed, is still ending.
ENDING = (
    "The installer or an update is running, or a call one left when it was "
    "killed is still ending: run this again once it has finished. Find it "
    "with: sudo fuser -v {path}"
)


class LockRefused(Exception):
    """A lock this run needs was not taken: it refuses, changing nothing."""


class NotHeld(Exception):
    """A lock holder started without the locks a tool's spawn gives one:
    holder mode refuses, starting nothing (``check_inherited``)."""


class Unknown(LockRefused):
    """A lock whose state could not be read: never taken for either answer
    (R-LCK-7)."""

    def __init__(self, path, error):
        super().__init__(
            f"The lock {path} could not be taken or read ({error}), so its "
            f"state is unknown and this run refuses. {path} must be a "
            "regular file, root's, mode 0600, with one name. Never remove a "
            "lock file: another run may hold it."
        )
        self.path = path
        self.error = error


@dataclass(eq=False)
class Lock:
    """A lock this run holds: its file and the descriptor that holds it."""

    path: object
    fd: int
    exclusive: bool


class Locks:
    """Takes and releases the three locks for one run.

    ``durable`` opens and locks the files; ``supervisor`` (prepared) gives
    the clock and the interruptible pause; ``report`` says why a run waits;
    ``files`` are where the locks are (``Files``, the product's
    ``Layout.locks``), which have no default.
    """

    def __init__(
        self,
        durable,
        supervisor,
        report,
        files,
        probe_wait=PROBE_WAIT,
        command_wait=COMMAND_WAIT,
    ):
        if not isinstance(files, Files):
            raise TypeError("the locks' files are the product's (layout.LockFiles)")
        self.durable = durable
        self.supervisor = supervisor
        self.report = report
        self.files = files
        self.probe_wait = probe_wait
        self.command_wait = command_wait

    def take(self, path, exclusive):
        """Try a lock once, never waiting: the Lock if taken, None if held
        by another; raises ``Unknown`` for anything else (R-LCK-7)."""
        return self.take_within(path, exclusive, 0)

    def take_within(self, path, exclusive, limit):
        """Take a lock, trying again every ``LOCK_POLL`` for at most
        ``limit`` seconds: the Lock if taken, None if still held.

        The wait is bounded and interruptible: a signal raises
        ``Interrupted`` from ``Supervisor.pause`` at once. The file is
        closed on every way out but a take.
        """
        fd = self._open(path)
        end = self.supervisor.syscalls.now() + limit
        try:
            while not self._answer(path, fd, exclusive):
                now = self.supervisor.syscalls.now()
                if now >= end:
                    self._close(fd)
                    return None
                self.supervisor.pause(min(end, now + LOCK_POLL))
        except BaseException:
            self._close(fd)
            raise
        return Lock(path, fd, exclusive)

    def release(self, *locks):
        """Release locks this run holds; their files stay (R-LCK-6)."""
        for lock in locks:
            self._close(lock.fd)

    def for_installer(self):
        """Take the intent lock, then the deployment lock, both exclusive,
        for the installer's (or the updater's) whole run; return both.

        A second installer is refused, saying how to find the first
        (R-LCK-2); running host commands, and the held calls a killed
        host command, installer or update left, are waited for, bounded,
        then refused with nothing changed (R-LCK-3).
        """
        intent = self.take_within(self.files.intent, True, self.probe_wait)
        if intent is None:
            raise LockRefused(
                "Another installer or update is running; only one runs at a "
                f"time. Find it with: sudo fuser -v {self.files.intent}"
            )
        try:
            deployment = self.take(self.files.deployment, True)
            if deployment is None:
                # A host command, or a held call a killed run left, still
                # ending: a killed host command's holder (the lock shared),
                # or a killed installer's or update's (exclusive, the
                # intent lock free, as ENDING says). The words name each.
                self.report(
                    f"Waiting up to {self.command_wait:.0f} s for a host "
                    "command, or a call a killed host command, installer or "
                    "update left, to finish"
                )
                deployment = self.take_within(
                    self.files.deployment, True, self.command_wait
                )
            if deployment is None:
                raise LockRefused(
                    "A host command (it may be waiting at a prompt), or a call "
                    "a killed host command, installer or update left, is still "
                    "running, so nothing was changed. Let it finish, then run "
                    "this again. "
                    f"Find it with: sudo fuser -v {self.files.deployment}"
                )
        except BaseException:
            self.release(intent)
            raise
        return intent, deployment

    def for_command(self, name):
        """Take the host-command lock exclusively and the deployment lock
        shared, for a host command's whole run; return both. ``name`` is
        how a second host command names this one ("parishkit-sync
        backup").

        Nothing here waits (R-LCK-5): a second host command is refused at
        once, naming the first (R-LCK-16), and so is one while the
        installer holds the intent lock, which is probed and released at
        once, or the deployment lock (R-LCK-4).
        """
        command = self._take_command(name)
        try:
            probe = self.take(self.files.intent, False)
            if probe is None:
                raise LockRefused(BUSY)
            self.release(probe)
            deployment = self.take(self.files.deployment, False)
            if deployment is None:
                raise LockRefused(ENDING.format(path=self.files.deployment))
        except BaseException:
            self.release(command)
            raise
        return command, deployment

    def _take_command(self, name):
        """Take the host-command lock and write who holds it in its file;
        if another holds it, refuse, naming it from its note."""
        path = self.files.command
        fd = self._open(path)
        try:
            if not self._answer(path, fd, True):
                raise LockRefused(
                    f"Another host command is running ({self._note(fd)}); only "
                    "one runs at a time. If that process has ended, a call it "
                    f"left is still ending. Find it with: sudo fuser -v {path}"
                )
            pid = self.supervisor.syscalls.getpid()
            # Only a message's detail: a note that can't be written (a full
            # /run) never stops the run.
            with contextlib.suppress(OSError):
                self.durable.write_note(fd, f"{name}, process {pid}")
        except BaseException:
            self._close(fd)
            raise
        return Lock(path, fd, True)

    def _note(self, fd):
        """The note of who holds a lock, shown as untrusted text, or why
        there is none.

        The note is the last holder's: nothing clears it, so in the moment
        between a take and its note (or after a holder that could not
        write one) it names the host command before, whose process may be
        gone. That only words a refusal, which is right either way.
        """
        try:
            note = self.durable.read_note(fd)
        except OSError as error:
            return f"its note could not be read: {error.strerror}"
        return shown(note, limit=80) if note else "it has not said which yet"

    def held(self, call, launcher, *kept):
        """Return ``call`` run under a lock holder that keeps the locks
        ``kept``.

        ``launcher`` is the argument list that starts this tool's zipapp
        (its entry point knows it). It must start Python isolated
        (``python3 -I``): the holder's environment is the program's
        (R-PROC-21), and no ``PYTHON*`` name a program needs may change how
        the holder itself starts. The holder's call has the program's
        limit, grace, environment, output (or none) and terminal, and the
        kept locks' descriptors, and no other (R-LCK-11): the deployment lock's always,
        at ``syscalls.HELD``, and one more just above, if the tool passes
        it: a host command's own lock, so no second host command starts
        while its call may still act (R-LCK-16), or the updater's
        server-wide lock (``layout.SERVER_LOCK``), so no other product's
        run starts while it may (HT-R-018, Proposed). The intent lock is
        never kept: a later installer then waits for the deployment lock
        and refuses, as for a running host command. ``syscalls`` gives the
        holder the tool's standard error too, at ``syscalls.REPORT``, for
        the holder's own messages (see ``Holder``).
        """
        # The deployment lock first, whatever order the caller passed: the
        # holder's descriptors are the spec's, 3 and then 4.
        kept = sorted(kept, key=lambda lock: lock.path != self.files.deployment)
        names = set(lock.path for lock in kept)
        second = {self.files.command, SERVER_LOCK}
        if (
            self.files.deployment not in names
            or not names <= {self.files.deployment, *second}
            or second <= names
        ):
            raise ValueError(
                f"{call.what}: a holder keeps the deployment lock, and the "
                "host-command lock or the server-wide lock with it, or none other"
            )
        if call.locks:
            raise ValueError(f"{call.what}: a holder's program gets no lock")
        # Never dropped in silence: the holder's program shares its output
        # and is started by its own argv[0].
        if call.quiet or call.program_fd is not None:
            raise ValueError(
                f"{call.what}: a holder's program is neither quiet nor run "
                "through a held descriptor"
            )
        arguments = (HOLD, call.what, repr(call.limit), repr(call.grace))
        return Call(
            call.what,
            (*launcher, *arguments, *call.argv),
            call.limit,
            call.grace,
            call.env,
            call.output,
            call.terminal,
            tuple(lock.fd for lock in kept),
            silent=call.silent,
        )

    def _open(self, path):
        """Open a lock file through durable; a failure is ``Unknown``."""
        try:
            return self.durable.open_lock(path)
        except OSError as error:
            raise Unknown(path, error) from error

    def _answer(self, path, fd, exclusive):
        """One try: True if taken, False if another holds it; any other
        error is ``Unknown`` (R-LCK-7)."""
        try:
            self.durable.lock(fd, exclusive)
        except OSError as error:
            if error.errno == errno.EWOULDBLOCK:
                return False
            raise Unknown(path, error) from error
        return True

    def _close(self, fd):
        """Close a lock file's descriptor. ``close`` frees the descriptor
        even when it reports an error, so an error is not raised."""
        with contextlib.suppress(OSError):
            self.durable.release_lock(fd)


def check_inherited(syscalls, store, expected):
    """Refuse (``NotHeld``) a holder mode that does not hold, at each
    descriptor, the lock a tool's spawn put there (``Locks.held``).

    ``expected`` lists ``(descriptor, path, exclusive)``, from
    ``syscalls.HELD`` up; ``syscalls`` reads what each inherited
    descriptor holds (``inherited_lock``) and ``store`` (``durable``)
    reads the lock's file by its path, with no link followed. Each must
    be that very file (the same device and inode), a lock file as the
    tools make one (regular, with one name, root's, mode 0600), and
    locked by ``flock`` through that descriptor's own open file
    description, in the mode the tool takes it, and only that mode: a
    lock that merely exists, or that another process holds, is not
    enough. ``sudo`` closes every descriptor from 3 up before it runs a
    command (its ``closefrom``), so a caller who may only run the tool
    cannot pass any; one who can (``closefrom_override``, a root shell)
    is root already.
    """
    for fd, path, exclusive in expected:
        try:
            found, kinds = syscalls.inherited_lock(fd)
        except OSError as error:
            raise NotHeld(
                f"descriptor {fd} is not an open lock ({error.strerror})"
            ) from error
        try:
            named = store.lstat(path)
        except OSError as error:
            raise NotHeld(f"{path} could not be read ({error.strerror})") from error
        if (found.st_dev, found.st_ino) != (named.st_dev, named.st_ino):
            raise NotHeld(f"descriptor {fd} is not {path}")
        if not (
            stat.S_ISREG(found.st_mode)
            and found.st_nlink == 1
            and stat.S_IMODE(found.st_mode) == PRIVATE
            and (found.st_uid, found.st_gid) == (ROOT, ROOT)
        ):
            raise NotHeld(f"{path} is not a lock file as the tools make one")
        kind = "exclusive" if exclusive else "shared"
        if kinds != {kind}:
            raise NotHeld(f"descriptor {fd} does not hold {path} ({kind})")


def holder_call(arguments):
    """Read the program's call back from a holder's arguments, as
    ``Locks.held`` wrote them (``HOLD``, its name, limit, grace and
    arguments)."""
    if len(arguments) < 5 or arguments[0] != HOLD:
        raise ValueError("these are not a lock holder's arguments")
    _, what, limit, grace, *argv = arguments
    return Call(what, tuple(argv), float(limit), float(grace))


def program(call):
    """The program a call runs, as an argument list: its own, or for a
    lock holder's call (one with ``locks``) the program after the
    holder's own arguments (``HOLD``, the call's name, limit and grace,
    as ``Locks.held`` puts them first)."""
    if not call.locks:
        return call.argv
    return call.argv[call.argv.index(HOLD) + 4 :]


def exit_status(status):
    """Return a program's status as its holder exits with it: its exit
    code, or 128 plus the signal that ended it."""
    return status if status >= 0 else 128 - status


# The signals a holder ends by itself when they ended its program, so the
# tool reads a held terminal call's Ctrl-C or hang-up as an unheld one's
# (R-PROC-2). Any other signal is the exit code 128 plus it: none of them
# means anything more to the tool, and some would dump a core.
PASSED_ON = (signal.SIGINT, signal.SIGHUP)


class Holder:
    """A lock holder's run (R-LCK-8, R-LCK-9).

    It counts signals and acts on none (R-PROC-9): the tool stops the
    holder's whole group, the program with it. It starts the program in
    its own group, waits for it on its pidfd, and, if the call's limit
    passes (the tool was killed outright, or it would have stopped the
    group itself), sends TERM and CONT to the program's pidfd, then KILL a
    grace later. It watches the call's output too, as the tool does
    (R-PROC-22): a ``POLL`` apart, its standard output (``OUTPUT``), the
    file the program writes to; once that holds more than
    ``OUTPUT_LIMIT``, the program is said and stopped at once, every step
    still to come sent with no grace between, so a call whose tool was
    killed outright cannot fill ``/run`` until its limit. Once the program
    is reaped and nothing else in its group
    runs (something the program started), it exits with the program's
    status, or ends by its ``SIGINT`` or ``SIGHUP`` (``PASSED_ON``), and
    only then do the locks go. A program it cannot signal (no pidfd) is
    waited for all the same: the locks are kept until it ends.

    ``report`` writes one of the holder's own messages. Its entry point
    makes it write to descriptor ``syscalls.REPORT``, the tool's standard
    error, never to the holder's standard output or error, which for a
    call that is not a terminal's are the call's output file, read by the
    tool as the program's. ``environment`` is the holder's own, which the
    tool built for the program and the entry point reads (R-PROC-21).
    """

    def __init__(self, syscalls, report, environment):
        self.syscalls = syscalls
        self.report = report
        self.environment = environment
        self.interrupts = Interrupts()

    def run(self, call):
        """Run ``call``'s program under this holder; return the holder's
        exit status.

        The holder never ends while anything in its group may still act
        (R-LCK-8). An error of its own sends KILL to the program, then
        waits, as on every way out, until nothing else in its group runs,
        the program included, before the error ends the holder.
        """
        self.syscalls.prepare(self.interrupts.handle)
        pid, handle = self.syscalls.spawn_member(call, self.environment)
        child = Child(pid, handle, call, self.syscalls.now())
        try:
            status = self._follow(child)
        except BaseException:
            self._stop(child)
            self._wait_for_group(call)
            raise
        self._wait_for_group(call)
        if status < 0 and -status in PASSED_ON:
            self.syscalls.end_by(-status)
        return exit_status(status)

    def _follow(self, child):
        """Wait for the program to end, keeping its limit and grace and
        watching its output a ``POLL`` apart, and reap it; return its
        status.

        ``steps`` are the signals still to send, each at its time. Output
        past ``OUTPUT_LIMIT`` makes every one of them due at once, so the
        program gets TERM, CONT and KILL with no grace between, or KILL at
        once if its limit's TERM was sent already (R-PROC-22); it is said
        once, and the output is not looked at again.
        """
        call = child.call
        term_at = child.started + call.limit
        steps = [
            (term_at, (signal.SIGTERM, signal.SIGCONT)),
            (term_at + call.grace, (signal.SIGKILL,)),
        ]
        watching = True
        while self.syscalls.ended(child) is None:
            now = self.syscalls.now()
            if watching and self.syscalls.output_size(OUTPUT) > OUTPUT_LIMIT:
                watching = False
                self._say(
                    f"{call.what} wrote more than {OUTPUT_LIMIT // (1 << 20)} MiB "
                    f"of output; after {now - child.started:.1f} s its lock "
                    "holder stops it, in case its tool has gone"
                )
                steps[:] = [(now, signums) for _, signums in steps]
            if steps and now >= steps[0][0]:
                _, signums = steps.pop(0)
                if signal.SIGTERM in signums and watching:
                    self._say(
                        f"{call.what} did not finish within its limit "
                        f"({call.limit:.1f} s); after {now - child.started:.1f} "
                        "s its lock holder stops it too, in case its tool has gone"
                    )
                self._send(child, signums, steps)
                continue
            wake = now + POLL
            if steps:
                wake = min(wake, steps[0][0])
            self.syscalls.wait([child], wake)
        return self.syscalls.reap(child)

    def _send(self, child, signums, steps):
        """Signal the program through its pidfd. If it can't be signalled,
        say so, and only wait for it from then on: its lock is kept."""
        try:
            for signum in signums:
                self.syscalls.signal_child(child, signum)
        except Refused as refusal:
            self._say(
                f"{child.call.what} could not be stopped ({refusal}); the lock "
                "is kept until it ends"
            )
            steps.clear()

    def _stop(self, child):
        """After an error of the holder's own, send KILL to the program; if
        that fails too, say so: the wait that follows keeps the lock until
        the program ends anyway."""
        try:
            self.syscalls.signal_child(child, signal.SIGKILL)
        except Exception as error:
            self._say(
                f"{child.call.what} could not be sent KILL ({error}); if it "
                "has not ended already, the lock is kept until it does"
            )

    def _wait_for_group(self, call):
        """Wait until nothing in the holder's group but itself runs: the
        program (when it was not reaped) and anything it started.

        Unbounded by design: the locks must outlast all of them (R-LCK-8),
        and the tool, or the holder's own limit, has already stopped the
        program. Only a look that finds nothing running, and can tell,
        ends the wait; one that can't tell (``None``: a process ended
        while it looked) is tried again a poll later, saying nothing. What
        the program started and left behind is said once, so the operator
        who finds the lock held knows why. A failure to look (``/proc``)
        counts as something still running, and a failure to wait is
        looked past; each is said once. (A wait that fails every time
        makes this loop look without pausing: a broken holder that still
        keeps the lock, rather than one that lets it go.)

        For a held call, this also differs from R-PROC-6, which stops at
        once the group of an unheld call whose leader ends leaving members
        running: the holder never signals its group, so the tool, which
        sees the holder still running, stops the group only at the call's
        limit (see the spec's lock holder).
        """
        said = set()
        while True:
            why = None
            try:
                running = self.syscalls.others_running()
                if running is False:
                    return
                if running:
                    why = (
                        f"{call.what}, or something it started, still runs; its "
                        "lock holder keeps the lock until nothing does"
                    )
            except Exception as error:
                why = (
                    f"its lock holder could not see whether anything {call.what} "
                    f"started still runs ({error}); it keeps the lock and looks "
                    "again"
                )
            self._say_once(said, why)
            try:
                self.syscalls.wait([], self.syscalls.now() + POLL)
            except Exception as error:
                self._say_once(
                    said,
                    f"its lock holder could not wait to look again at what "
                    f"{call.what} started ({error}); it keeps the lock",
                )

    def _say_once(self, said, why):
        """Report ``why`` unless it is None or already in ``said``."""
        if why is not None and why not in said:
            said.add(why)
            self._say(why)

    def _say(self, text):
        """Report a message; a failure to write it never ends the holder,
        which would release the lock while the program runs."""
        with contextlib.suppress(Exception):
            self.report(text)
