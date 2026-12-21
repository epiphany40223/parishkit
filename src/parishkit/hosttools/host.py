"""The real host: ``Host``, and the filesystem adapter ``durable`` works over.

The host-tooling spec's Testing (The host boundary) makes this module the
boundary between the flows and the machine: ``Host`` is the real one,
``tests/hosttools/fakehost.py``'s ``FakeHost`` the tests'. ``Host``
subclasses the adapter (``Disk``) rather than holding one, so ``durable``
is given the host itself and no delegation names a primitive here. Only
each tool's entry point imports this module (a structural rule), and only
it names the calls that write, rename, link, remove, change modes or
owners (another), or take locks (``fcntl.flock``, a third).

Every descriptor opened here is non-inheritable (Python's default, made
explicit with ``O_CLOEXEC``) and opened with ``O_NOFOLLOW``, so a link at
the last component of a path is never followed. ``O_NONBLOCK`` keeps an
open of a FIFO planted where a file belongs from hanging: it fails, or is
refused as not a regular file; ``O_NOCTTY`` keeps a terminal planted
there from becoming the tool's controlling terminal.
"""

import contextlib
import dataclasses
import errno
import fcntl
import os
import secrets
import stat
import time

from . import layout
from .durable import (
    HARD_LINKED,
    NOT_ITS_OWN,
    NOT_REGULAR,
    TOKEN_LENGTH,
    Durable,
    Filesystem,
)
from .output import reason
from .supervise import OUTPUT_LIMIT, PROMPT_LIMIT, NoTerminal, Result, question

NEW_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
# A new file root reads back what it wrote to (a backup's root copy, where
# O_TMPFILE is not available).
NEW_READ_WRITE = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
APPEND = (
    os.O_WRONLY
    | os.O_APPEND
    | os.O_NOFOLLOW
    | os.O_NONBLOCK
    | os.O_NOCTTY
    | os.O_CLOEXEC
)
NEW_APPEND = APPEND | os.O_CREAT | os.O_EXCL
READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
# A lock file is opened read-write: the host command's holds a note of who
# holds it (``durable.Durable.write_note``).
LOCK = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC
NEW_LOCK = LOCK | os.O_CREAT | os.O_EXCL
# Standard input, by the kernel's own name for it, and how its terminal
# is opened again for a question and its answer (``terminal_input``):
# to write the one and read the other, never blocking, and never
# becoming a controlling terminal.
STANDARD_INPUT = "/proc/self/fd/0"
ANSWER = os.O_RDWR | os.O_NONBLOCK | os.O_NOCTTY | os.O_CLOEXEC
# The kernel's tables of TCP sockets, one a family (proc_pid_net(5)):
# what the installer's port check reads (``Host.sockets``, B-19).
SOCKETS = {"tcp": "/proc/net/tcp", "tcp6": "/proc/net/tcp6"}
# The kernel's table of the swap in use (proc_swaps(5)): what the
# installer's disk check reads (``Host.swaps``, B-21).
SWAPS = "/proc/swaps"
# This process's own line, whose field 22 is when it started (HT-R-050).
OWN_STAT = "/proc/self/stat"


class Disk(Filesystem):
    """The host's filesystem primitives, on the real machine.

    ``O_NOFOLLOW`` guards only a path's last component: every call rests
    on ``durable.Filesystem``'s precondition that no ancestor of a path is
    writable by anyone but root.
    """

    def fs_create(self, path, mode, uid, gid):
        """Create a new file with no permissions, then set its owner and
        mode on the descriptor, before any content (``chown`` first: it
        clears setuid and setgid bits). If either fails, the new file is
        removed."""
        fd = os.open(path, NEW_FILE, 0)
        try:
            os.fchown(fd, uid, gid)
            os.fchmod(fd, mode)
        except BaseException:
            # The removal always runs, and the first error is the one raised.
            with contextlib.suppress(OSError):
                os.close(fd)
            with contextlib.suppress(OSError):
                os.unlink(path)
            raise
        return fd

    def fs_write(self, fd, data):
        """Write all of ``data``: ``os.write`` may write only part, and
        says how many bytes, so the view is of bytes whatever its type."""
        view = memoryview(data).cast("B")
        while view:
            view = view[os.write(fd, view) :]

    def fs_fsync(self, fd):
        os.fsync(fd)

    def fs_close(self, fd):
        os.close(fd)

    def fs_flush(self, path):
        """Open a file or directory read-only, with no link followed, and
        flush it."""
        fd = os.open(path, READ)
        try:
            os.fsync(fd)
        except BaseException:
            # The flush's own error is the one raised, not the close's.
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        os.close(fd)

    def fs_rename(self, old, new):
        os.rename(old, new)

    def fs_link(self, old, new):
        os.link(old, new, follow_symlinks=False)

    def fs_unlink(self, path):
        os.unlink(path)

    def fs_mkdir(self, path, mode, uid, gid):
        """Make a directory its maker's alone (0700, so nobody else can
        enter it meanwhile, and it can still be opened), then set its
        owner and, exactly, its mode: an inherited setgid bit is cleared.
        If either fails, the new directory is removed."""
        os.mkdir(path, 0o700)
        try:
            fd = os.open(path, DIRECTORY)
            try:
                os.fchown(fd, uid, gid)
                os.fchmod(fd, mode)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.close(fd)
                raise
            os.close(fd)
        except BaseException:
            with contextlib.suppress(OSError):
                os.rmdir(path)
            raise

    def fs_open_read(self, path):
        """Open a regular file for reading, with no link followed."""
        fd = os.open(path, READ)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise refusal(NOT_REGULAR, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        return fd

    def fs_read(self, fd, size):
        return os.read(fd, size)

    def fs_open_lock(self, path, mode, uid, gid):
        """Open a lock file, creating it if absent, then check it.

        As ``fs_append_at``, it is created exclusively first, so the call knows
        whether it made the file; a new one gets its owner, then its mode,
        on the descriptor. Unlike the log, a file that fails any of this is
        closed but never removed (see ``durable.Filesystem``): left with no
        permissions, the next open finishes it, as below.

        An existing regular file with one name, the right owner and no
        permissions at all is another run's lock file, half made: killed,
        or still making it, between its create and its ``fchmod``. Only
        root can make a file in the lock files' directory, so nothing else
        can be such a file; it is given its mode, so it neither blocks
        every later run nor refuses the run that meets it mid-make.
        """
        try:
            fd, made = os.open(path, NEW_LOCK, 0), True
        except FileExistsError:
            fd, made = os.open(path, LOCK), False
        try:
            if made:
                os.fchown(fd, uid, gid)
                os.fchmod(fd, mode)
            found = os.fstat(fd)
            if not stat.S_ISREG(found.st_mode):
                raise refusal(NOT_REGULAR, path)
            if found.st_nlink != 1:
                raise refusal(HARD_LINKED, path)
            meta = (stat.S_IMODE(found.st_mode), found.st_uid, found.st_gid)
            if meta == (0, uid, gid):
                os.fchmod(fd, mode)
                meta = (mode, uid, gid)
            if meta != (mode, uid, gid):
                raise refusal(NOT_ITS_OWN, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        return fd

    def fs_flock(self, fd, exclusive):
        """One ``flock`` that never waits (``LOCK_NB``)."""
        kind = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
        fcntl.flock(fd, kind | fcntl.LOCK_NB)

    def fs_list(self, path):
        """List a directory opened with no link followed (``ELOOP`` for a
        link, ``ENOTDIR`` for anything else not a directory)."""
        try:
            fd = os.open(path, DIRECTORY)
        except NotADirectoryError:
            # Linux refuses a link opened with O_DIRECTORY | O_NOFOLLOW as
            # not a directory; say ELOOP, as every primitive does for one.
            if stat.S_ISLNK(os.lstat(path).st_mode):
                raise refusal(errno.ELOOP, path) from None
            raise
        try:
            names = os.listdir(fd)
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        os.close(fd)
        return names

    def fs_lstat(self, path):
        return os.lstat(path)

    # The walk's primitives: each acts through a directory's descriptor on
    # one name in it, with no link followed (R-OTH-11).

    def fs_open_dir(self, at, name):
        """Open one directory, no link followed: ``/`` when ``at`` is None
        (the walk's start), else ``name`` in the directory open at ``at``.
        Linux refuses a link opened with ``O_DIRECTORY | O_NOFOLLOW`` as
        not a directory; that is said as ``ELOOP``, as everywhere else."""
        if at is None:
            if name != str(layout.ROOT):
                raise ValueError(f"a walk starts at {layout.ROOT}, not {name!r}")
            return os.open(layout.ROOT, DIRECTORY)
        try:
            return os.open(name, DIRECTORY, dir_fd=at)
        except NotADirectoryError:
            if stat.S_ISLNK(os.stat(name, dir_fd=at, follow_symlinks=False).st_mode):
                raise refusal(errno.ELOOP, name) from None
            raise

    def fs_fstat(self, fd):
        return os.fstat(fd)

    def fs_append_at(self, at, name, mode, uid, gid):
        """Open a regular file with one name in the directory open at
        ``at`` for appending; a new one gets its owner and mode.

        It is created exclusively first, with no permissions; only if it
        exists is it opened as it is. So the call knows whether it made the
        file: only a file it made gets the owner and mode given (an
        existing one is never re-owned or re-moded: the caller checks it),
        and only a file it made is removed when that fails.
        """
        try:
            fd, made = os.open(name, NEW_APPEND, 0, dir_fd=at), True
        except FileExistsError:
            fd, made = os.open(name, APPEND, dir_fd=at), False
        try:
            found = os.fstat(fd)
            if not stat.S_ISREG(found.st_mode):
                raise refusal(NOT_REGULAR, name)
            if found.st_nlink != 1:
                raise refusal(HARD_LINKED, name)
            if made:
                os.fchown(fd, uid, gid)
                os.fchmod(fd, mode)
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            if made:
                with contextlib.suppress(OSError):
                    os.unlink(name, dir_fd=at)
            raise
        return fd

    def fs_mkdir_plain_at(self, at, name, mode):
        """``mkdirat``: make a directory in the one open at ``at``, and
        nothing more (see ``durable.Filesystem``)."""
        os.mkdir(name, mode, dir_fd=at)

    def fs_mkdir_at(self, at, name, mode, uid, gid):
        """Make a directory its maker's alone (0700) in the one open at
        ``at``, open it with no link followed, then set its owner and,
        exactly, its mode through that descriptor; return it. If any of
        that fails, the new directory is removed."""
        os.mkdir(name, 0o700, dir_fd=at)
        try:
            fd = os.open(name, DIRECTORY, dir_fd=at)
            try:
                os.fchown(fd, uid, gid)
                os.fchmod(fd, mode)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.close(fd)
                raise
        except BaseException:
            with contextlib.suppress(OSError):
                os.rmdir(name, dir_fd=at)
            raise
        return fd

    def fs_open_read_at(self, at, name):
        """Open a regular file in the directory open at ``at`` for
        reading, with no link followed."""
        fd = os.open(name, READ, dir_fd=at)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise refusal(NOT_REGULAR, name)
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        return fd

    def fs_tmpfile_at(self, at, mode, uid, gid):
        """``O_TMPFILE`` in the directory open at ``at`` (``openat`` of
        ``.``), read-write and linkable (no ``O_EXCL``), made with no
        permissions, then given its owner and mode through the
        descriptor; closed on any failure, which leaves nothing behind.
        A filesystem without it says ``EOPNOTSUPP``, a kernel older than
        it ``EISDIR``, as the primitive says."""
        fd = os.open(".", os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0, dir_fd=at)
        try:
            os.fchown(fd, uid, gid)
            os.fchmod(fd, mode)
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            raise
        return fd

    def fs_create_at(self, at, name, mode, uid, gid):
        """Create a new file read-write in the directory open at ``at``,
        exclusively and with no link followed, with no permissions; then
        set its owner and mode on the descriptor (``chown`` first: it
        clears setuid and setgid bits). If either fails, the new file is
        removed."""
        fd = os.open(name, NEW_READ_WRITE, 0, dir_fd=at)
        try:
            os.fchown(fd, uid, gid)
            os.fchmod(fd, mode)
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=at)
            raise
        return fd

    def fs_pread(self, fd, size, offset):
        return os.pread(fd, size, offset)

    def fs_link_open(self, fd, to_at, to_name):
        """Link the open file itself: ``linkat`` with ``AT_SYMLINK_FOLLOW``
        (``follow_symlinks=True``) of ``/proc/self/fd/N`` follows the
        kernel's link to the open file, never a name in a directory, as
        ``open(2)`` documents for ``O_TMPFILE``; a file made so, with no
        name yet, is linked the same way. ``AT_EMPTY_PATH`` would link the
        descriptor directly, but Python's ``os.link`` cannot pass that
        flag; ``/proc`` is mounted wherever the tools run. A file whose
        last name was removed raises ``ENOENT``, as the primitive says."""
        os.link(f"/proc/self/fd/{fd}", to_name, dst_dir_fd=to_at, follow_symlinks=True)

    def fs_stat_at(self, at, name):
        return os.stat(name, dir_fd=at, follow_symlinks=False)

    def fs_statvfs(self, fd):
        return os.fstatvfs(fd)

    def fs_unlink_at(self, at, name):
        os.unlink(name, dir_fd=at)

    def fs_rmdir_at(self, at, name):
        os.rmdir(name, dir_fd=at)

    def fs_rename_at(self, at, old, new):
        os.rename(old, new, src_dir_fd=at, dst_dir_fd=at)

    def fs_list_dir(self, fd):
        """List a directory through its descriptor (``os.listdir`` reads a
        duplicate of it, so ``fd`` stays as it was)."""
        return os.listdir(fd)


class Host(Disk):
    """The real machine, as the flows reach it (the host-tooling spec's
    Testing, The host boundary): its filesystem primitives (inherited, so
    ``durable`` is given the host itself), its clocks, randomness, process
    and user IDs, and its programs, run under ``supervisor`` (a
    ``supervise.Supervisor`` over the real ``syscalls``). Each later task
    adds the effects its flow needs (the terminal, ...);
    ``FakeHost`` in the tests answers each the same way. Only each tool's
    entry point builds one, rooted at ``/``, and it has no test hook.

    ``call_check`` is the product's own check of every call before it
    starts (Sync's ``oneoff.check``, which refuses a Podman call without
    the flags it must have): it has no default, so a host built without
    one is refused, never one that skips it. (Not the supervisor's
    ``check``, its poll for an interrupt.)
    """

    def __init__(self, call_check, supervisor=None):
        if not callable(call_check):
            raise TypeError("a host needs its product's check of every call")
        self.call_check = call_check
        self.supervisor = supervisor

    def run(self, call):
        """Run a program to its end under the supervisor; return its
        ``Result``.

        The product's ``call_check`` comes first, so a call it refuses
        (Sync's Podman call without the flags it must have, R-OTH-2) is
        refused before anything starts. A call that is not a terminal's
        writes its output to an unlinked temporary file (``O_TMPFILE``,
        so it has no name anyone could reach, and a killed tool leaves no
        child writing to a pipe nobody reads), read back once it has
        ended, bounded (``read_all``; the supervisor stops a call that
        writes past the bound, R-PROC-22); a quiet call's holds its
        standard error alone, and a silent call has none. Whatever
        ``supervise`` raises (an interrupt, a call that could not be
        watched) goes on, its output dropped.
        """
        self.call_check(call)
        if call.terminal or call.silent:
            return Result(self.supervisor.run(call), None)
        fd = os.open(layout.OUTPUT_DIR, os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            ended = self.supervisor.run(dataclasses.replace(call, output=fd))
            return Result(ended, read_all(fd))
        finally:
            os.close(fd)

    def pid(self):
        """This process's ID."""
        return os.getpid()

    def start_time(self):
        """When this process started, in clock ticks after boot: field 22
        of ``/proc/self/stat``, which an exec keeps and no other process
        has (HT-R-050). The command's name, field 2, may hold anything, so
        the fields are read after its last parenthesis."""
        line = _table(OWN_STAT, 4096) or b""
        return int(line.rpartition(b")")[2].split()[19])

    def clock(self):
        """Monotonic seconds, for limits and deadlines."""
        return time.monotonic()

    def now(self):
        """The wall clock, in seconds since the epoch, for timestamps."""
        return time.time()

    def token(self):
        """A fresh token for a temporary name: durable's one form."""
        return secrets.token_hex(TOKEN_LENGTH // 2)

    def euid(self):
        """The process's effective user ID."""
        return os.geteuid()

    def machine(self):
        """The machine's architecture, as the kernel names it (``uname
        -m``: ``x86_64``, ``aarch64``)."""
        return os.uname().machine

    def sockets(self, family, limit):
        """The kernel's table of ``family``'s TCP sockets (``tcp`` or
        ``tcp6``, ``SOCKETS``), as bytes, or None if the kernel has no
        such table (no IPv6). At most ``limit`` bytes and one more are
        read, so a caller can tell a table past its limit without
        holding all of it."""
        return _table(SOCKETS[family], limit)

    def swaps(self, limit):
        """The kernel's table of the swap in use (``SWAPS``), as bytes,
        bounded as ``sockets`` is; None if there is no such file, which
        a host with ``/proc`` and swap support (every Ubuntu kernel)
        always has, so a caller cannot tell."""
        return _table(SWAPS, limit)

    def answer(self, what, text, limit=PROMPT_LIMIT, record=None):
        """Ask at the tool's terminal, standard input's (B-14), and wait
        at most ``limit`` seconds for one line: the line as text, or
        None at the end of input (``Supervisor.read_answer``, which says
        what it raises). ``what`` names the question in messages, and
        ``text`` is the question (``supervise.question``'s one line),
        written to that terminal itself (``show``) once what was typed
        before is discarded: never to standard output, which may be a
        pipe or a file that the one who answers does not see.
        ``NoTerminal`` refuses a tool whose standard input is not a
        terminal it can read and write so (``terminal_input``), before
        anything is shown, and one whose terminal does not take the
        question. A run already interrupted ends as that
        (``Interrupted``), before its terminal is looked at. A question
        shown, whole or in part, that ends with no line read whole has
        its line ended, so that what is said next starts its own; one
        tried more than once is logged by ``record``, if given, once,
        with how many tries it took."""
        data = question(what, text)
        self.supervisor.check()
        fd = terminal_input(what)
        on_line = False  # True while the terminal is on the question's line
        tries = 0

        def prompt():
            """One try at the question's write: whether it was taken."""
            nonlocal on_line, tries
            tries += 1
            try:
                on_line = show(what, fd, data)
            except CutShort:
                on_line = True
                raise
            return on_line

        def typed():
            """A whole line was read, and the terminal echoed its end."""
            nonlocal on_line
            on_line = False

        try:
            return self.supervisor.read_answer(what, fd, prompt, limit, typed)
        finally:
            # One newline, as well as it can: never waited for or tried
            # again, and its failure changes nothing of the outcome.
            with contextlib.suppress(OSError):
                if on_line:
                    os.write(fd, b"\n")
            os.close(fd)
            if tries > 1 and record is not None:
                record(f"The question for {what} was tried {tries} times.")

    def durable(self, stop=None):
        """``durable`` over this host, with its tokens and clock, and
        ``stop`` (the supervisor's ``check``) between a bounded copy's
        chunks."""
        return Durable(self, self.token, self.clock, stop)


def _table(path, limit):
    """One of the kernel's tables under ``/proc``, as bytes, or None if
    there is no such file: at most ``limit`` bytes and one more."""
    try:
        fd = os.open(path, READ)
    except FileNotFoundError:
        return None
    try:
        # The kernel gives a table a piece a read; nothing ends it early.
        chunks, left = [], limit + 1
        while left > 0 and (chunk := os.read(fd, min(left, 1 << 16))):
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


class CutShort(NoTerminal):
    """A question the terminal took only a part of: shown cut short, so
    its line is ended before what is said next (7.1e1's review, N-2)."""


def show(what, fd, data):
    """Write a question's bytes ``data`` to the terminal open,
    non-blocking, at ``fd``: one write, never waited for, so a terminal
    that takes no output (stopped with Ctrl-S, or full because nothing
    reads it) cannot hold the run, as a write to standard output could,
    deaf to signals. True once written whole; False if nothing was
    taken (``EAGAIN``), which ``Supervisor.read_answer`` tries again,
    within its limit, and which showed nothing. A part taken
    (``CutShort``, which the terminal then shows) or the system's
    reason refuses (``NoTerminal``), saying which."""
    try:
        written = os.write(fd, data)
    except BlockingIOError:
        return False
    except OSError as error:
        raise NoTerminal(
            f"{what} could not be asked: the question could not be written "
            f"to the terminal ({reason(error)})"
        ) from None
    if written != len(data):
        raise (CutShort if written else NoTerminal)(
            f"{what} could not be asked: the terminal took only {written} of "
            f"the question's {len(data)} bytes (its output is stopped or "
            "full), and the rest is never waited for"
        )
    return True


def terminal_input(what):
    """Standard input's own terminal, opened again for a question and
    its answer, as a descriptor of the caller's to close;
    ``NoTerminal`` if there is none to read and write so.

    A read of standard input itself could block without limit, deaf to
    signals, when another reader takes the line the wait saw, and
    ``O_NONBLOCK`` set on it would be set for every process that shares
    it (the shell the tool returns to). So the terminal is opened again
    through the kernel's name for standard input (``ANSWER``): the same
    terminal, never ``/dev/tty``, in an open file description that is
    the tool's alone. It is opened to write as well (``O_RDWR``): the
    question goes to the terminal the answer comes from, where the one
    who answers surely sees it, whatever standard output is. What is
    opened must be a terminal, and the very one standard input is
    (``_identity``). If it cannot be opened, or is not that, the tool
    refuses: it never falls back to a read that could block.
    """
    try:
        fd = os.open(STANDARD_INPUT, ANSWER)
    except OSError:
        fd = None
    try:
        same = fd is not None and os.isatty(fd) and _identity(fd) == _identity(0)
    except OSError:
        same = False
    if same:
        return fd
    if fd is not None:
        os.close(fd)
    raise NoTerminal(
        f"{what} needs an answer at a terminal, and the tool's standard "
        "input is not a terminal it can read (piped or redirected?): run "
        "it directly in a terminal"
    )


def _identity(fd):
    """What tells the file open at ``fd`` from any other: its filesystem
    and number there, and the device it is (a device number alone is
    reused across instances of devpts)."""
    found = os.fstat(fd)
    return found.st_dev, found.st_ino, found.st_rdev


def read_all(fd, limit=OUTPUT_LIMIT):
    """Read a call's output file from its start, through its descriptor:
    at most ``limit`` bytes (``supervise.OUTPUT_LIMIT``, R-PROC-22), so a
    call that wrote past it cannot exhaust the tool's memory. A file that
    holds more is followed by a line saying how many bytes were cut."""
    os.lseek(fd, 0, os.SEEK_SET)
    chunks, left = [], limit
    while left > 0 and (chunk := os.read(fd, min(left, 1 << 16))):
        chunks.append(chunk)
        left -= len(chunk)
    data = b"".join(chunks)
    cut = os.fstat(fd).st_size - len(data)
    if cut > 0:
        data += f"\n[{cut} more bytes of its output were cut]\n".encode()
    return data


def standard_descriptors(descriptors=(0, 1, 2)):
    """Make sure standard input, output and error are open, putting
    ``/dev/null`` on any that is closed. Each tool's entry point calls this
    before anything else: a closed one would be taken by the first file
    the tool opens (its log, a lock), and a held call needs the tool's
    standard error, which its holder writes to.

    The descriptors are fixed in order, so all those below the one fixed
    are open and ``os.open`` gives it itself; any other it gives is moved
    there. Each is left inheritable, as a standard descriptor is.
    """
    for fd in descriptors:
        try:
            os.fstat(fd)
            continue
        except OSError as error:
            if error.errno != errno.EBADF:
                raise
        null = os.open(layout.DEV_NULL, os.O_RDWR | os.O_NOCTTY)
        if null != fd:
            os.dup2(null, fd)
            os.close(null)
        os.set_inheritable(fd, True)


def report_stream(fd):
    """A text stream over descriptor ``fd``, which stays open after it: a
    lock holder's messages go so to the tool's standard error
    (``syscalls.REPORT``), never to its own output, which is the call's.
    Anything the encoding lacks is written escaped."""
    return open(  # noqa: SIM115 -- the holder writes to it until it exits
        fd, "w", encoding="utf-8", errors="backslashreplace", closefd=False
    )


def refusal(number, path):
    """An OSError as the system raises it: its number, message and path."""
    return OSError(number, os.strerror(number), str(path))
