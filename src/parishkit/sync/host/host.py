"""The real host: for now, the filesystem adapter ``durable`` works over.

The host-tooling spec's Testing (The host boundary) makes this module the
boundary between the flows and the machine; the ``Host`` itself, real and
fake, arrives with task 5.6. Only each tool's entry point imports this
module (a structural rule), and only it names the calls that write,
rename, link, remove, or change modes or owners (another).

Every descriptor opened here is non-inheritable (Python's default, made
explicit with ``O_CLOEXEC``) and opened with ``O_NOFOLLOW``, so a link at
the last component of a path is never followed. ``O_NONBLOCK`` keeps an
open of a FIFO planted where a file belongs from hanging: it fails, or is
refused as not a regular file; ``O_NOCTTY`` keeps a terminal planted
there from becoming the tool's controlling terminal.
"""

import contextlib
import os
import stat

from .durable import HARD_LINKED, NOT_REGULAR, Filesystem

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


def refusal(number, path):
    """An OSError as the system raises it: its number, message and path."""
    return OSError(number, os.strerror(number), str(path))
