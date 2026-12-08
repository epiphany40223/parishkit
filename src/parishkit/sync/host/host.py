"""The real host: ``Host``, and the filesystem adapter ``durable`` works over.

The host-tooling spec's Testing (The host boundary) makes this module the
boundary between the flows and the machine: ``Host`` is the real one,
``tests/sync/host/fakehost.py``'s ``FakeHost`` the tests'. ``Host``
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

from . import oneoff, paths
from .durable import (
    HARD_LINKED,
    NOT_ITS_OWN,
    NOT_REGULAR,
    TOKEN_LENGTH,
    Durable,
    Filesystem,
)
from .supervise import OUTPUT_LIMIT, Result

NEW_FILE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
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

    def fs_append(self, path, mode, uid, gid):
        """Open a regular file with one name for appending, then set its
        owner and mode.

        It is created exclusively first, with no permissions; only if it
        exists is it opened as it is. So the call knows whether it made the
        file, and removes only a file it made when setting the owner or
        mode fails.
        """
        try:
            fd, made = os.open(path, NEW_APPEND, 0), True
        except FileExistsError:
            fd, made = os.open(path, APPEND), False
        try:
            found = os.fstat(fd)
            if not stat.S_ISREG(found.st_mode):
                raise refusal(NOT_REGULAR, path)
            if found.st_nlink != 1:
                raise refusal(HARD_LINKED, path)
            os.fchown(fd, uid, gid)
            os.fchmod(fd, mode)
        except BaseException:
            with contextlib.suppress(OSError):
                os.close(fd)
            if made:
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

        As ``fs_append``, it is created exclusively first, so the call knows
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


class Host(Disk):
    """The real machine, as the flows reach it (the host-tooling spec's
    Testing, The host boundary): its filesystem primitives (inherited, so
    ``durable`` is given the host itself), its clocks, randomness, process
    and user IDs, and its programs, run under ``supervisor`` (a
    ``supervise.Supervisor`` over the real ``syscalls``). Each later task
    adds the effects its flow needs (the terminal, HTTPS, ...);
    ``FakeHost`` in the tests answers each the same way. Only each tool's
    entry point builds one, rooted at ``/``, and it has no test hook.
    """

    def __init__(self, supervisor=None):
        self.supervisor = supervisor

    def run(self, call):
        """Run a program to its end under the supervisor; return its
        ``Result``.

        ``oneoff.check`` comes first, so a Podman call without the flags it
        must have is refused before anything starts (R-OTH-2). A call that
        is not a terminal's writes its output to an unlinked temporary
        file (``O_TMPFILE``, so it has no name anyone could reach, and a
        killed tool leaves no child writing to a pipe nobody reads), read
        back once it has ended, bounded (``read_all``; the supervisor
        stops a call that writes past the bound, R-PROC-22). Whatever
        ``supervise`` raises (an interrupt, a call that could not be
        watched) goes on, its output dropped.
        """
        oneoff.check(call)
        if call.terminal:
            return Result(self.supervisor.run(call), None)
        fd = os.open(paths.OUTPUT_DIR, os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600)
        try:
            ended = self.supervisor.run(dataclasses.replace(call, output=fd))
            return Result(ended, read_all(fd))
        finally:
            os.close(fd)

    def pid(self):
        """This process's ID."""
        return os.getpid()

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

    def durable(self):
        """``durable`` over this host, with its tokens and clock."""
        return Durable(self, self.token, self.clock)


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
        null = os.open(paths.DEV_NULL, os.O_RDWR | os.O_NOCTTY)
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
