"""Atomic writes, named flushes and publishing, over the host's filesystem.

The host-tooling spec's Durability: this module is pure logic over the
filesystem primitives of ``Filesystem`` below (each named ``fs_…``). The
real ones are the host's filesystem adapter (``host``), which only each
tool's entry point builds; the tests use a fake whose power-cut model
(``tests/hosttools/fakefs.py``) shows what a reboot could find after any
operation. A structural rule holds every other module to calling none of
the ``fs_…`` primitives, so every write under the host's state goes
through here (R-DUR-2). What it provides:

- **Atomic write** (R-DUR-1): a temporary file beside the name, created
  exclusively with no link followed and its final mode and owner set
  before any content, the content written and flushed, then renamed over
  the name and the directory flushed. A failure before the rename removes
  the temporary file; a power cut leaves the name whole, old or new. A
  power cut mid-write can leave a hidden ``.NAME.TOKEN.tmp`` beside the
  name (TOKEN exactly 16 lowercase hexadecimal characters, refused in any
  other form, so the leftovers can be found by exact name): nothing reads
  it, and the installer, holding the deployment lock exclusively, removes
  such leftovers (R-DUR-26). ``write_by`` is the same write with the
  content another program puts in the temporary file (curl's ``-o``,
  which writes into a file already there in place): the file is then
  checked to be the one made, with its owner and mode, and the caller's
  check reads it (``chunks_of``, bounded) before the flush and rename.
  ``write_beside`` and ``put_in_place`` are ``write`` in two halves, for
  content that must be tried under its temporary name before it replaces
  anything (a new updater, HT-R-049).
- **A new directory**, made with its mode set explicitly (so a setgid bit
  inherited from its parent is cleared), then flushed with its parent.
- **Named flushes** (R-DUR-20): only the named paths, never ``syncfs`` or
  a global ``sync``; a failure stops the run there, saying what was not
  flushed (``NotFlushed``, which a caller that may keep a copy instead,
  R-DUR-13, can catch).
- **Publishing without replacing**: a file and its directory flushed,
  then linked to a name that must not exist, refusing whatever is there,
  and the name's directory flushed (R-DUR-21, R-DUR-22).
- **The install log**, opened for appending, root's 0600, no link
  followed, never a file with another name, in a directory of root's
  alone that ``/var/log`` holds, reached through descriptors
  (``open_log``); ``output.Output`` writes its lines through it. The
  updater's is rotated by renames in that directory (``rotate_log``,
  HT-R-030).
- **Bounded copies and comparisons** (R-DUR-20): in chunks, checking the
  clock against a limit after every read (``TimedOut`` says what, the
  limit and the time taken). A flush of a local file has no time limit: none can
  be enforced inside the process.
- **Lock files** (R-LCK-6), for ``locks``: opened, created root's 0600 if
  absent, no link followed, checked after opening, and locked with one
  try that never waits. They live on ``/run``, a tmpfs a reboot empties,
  so nothing in them is flushed, and none is ever removed. The host
  command's holds a note of who holds it, written in place (not
  atomically: only the lock's holder writes it), so a second host
  command can name the first (R-LCK-16).
- **Plain reads and removals**: what is at a path (``lstat``, no link
  followed), what is in a directory (``entries``), a whole regular file
  read within a size limit, and a name removed with its directory
  flushed, for ``state``.
- **The leftovers of atomic writes** (R-DUR-26): ``leftover_of`` reads
  a ``.NAME.TOKEN.tmp`` name, and ``remove_leftover`` removes one only
  if its name has that form and it is a regular file, no link followed.
  A product's own code finds them over its table of such files (Sync's
  ``state.leftovers``, over ``paths``', with ``entries`` and ``lstat``),
  and its installer removes each (Sync's ``Installer.sweep``).
- **The walk** (R-OTH-11): ``open_trusted`` reaches a directory from
  ``/`` one component at a time, each opened relative to the one before
  with no link followed (``fs_open_dir``) and required to be root's and
  writable by nobody else, and returns its descriptor. What is done under
  it (a backup's working directory, its copy, the link that publishes
  it) is then done relative to descriptors (the ``…_at`` methods), never
  by a path the primitives would resolve again, so a link planted on the
  way is never followed. A file in a directory someone else can write is
  opened by its name once; after that only its descriptor is used.
  ``link_new`` links an open file itself (``fs_link_open``), never a
  name, and then checks that the new name is that file (device and
  inode, ``fs_stat_at``), removing it if not.
- **A root copy** (R-OTH-10, R-OTH-11): no file the image's user made is
  ever given to root. ``make_private_at`` makes a new file of root's,
  0600, with no name (``O_TMPFILE``, ``fs_tmpfile_at``) in a directory
  open at a descriptor, or, where the filesystem cannot, at a name root
  chose there (``fs_create_at``); ``copy_open`` copies at most a given
  number of bytes into it from another descriptor, within a limit; and
  ``pread`` reads it back from the start (``fs_pread``).
- **A tree removed** (R-PROC-11): ``remove_tree_at`` removes whatever
  is at a name in a directory open at a descriptor, a directory with
  all it holds, through descriptors, no link followed, bounded in names
  and depth, and never onto another filesystem (``NotRemoved``).
- **A file written where others than root may change names**: ``write_at``
  is ``write`` through the descriptor of the file's directory.
- **A tree put in place**: ``move_dir_at`` flushes all that a directory
  holds, then renames it to a name that must be free, or an empty
  directory's, so a tree another program filled is there whole or not.
- **Interrupts**: a bounded copy or comparison calls ``stop``, when
  given, between its chunks, so a signal ends it promptly and its
  cleanup runs as after any failure (R-PROC-2); so does a tree's
  removal or move between its names.
"""

import contextlib
import errno
import re
import stat
from pathlib import PurePosixPath

from . import layout
from .output import reason, shown

# How many temporary names an atomic write tries before giving up: each is
# fresh randomness, so a clash means something else is making them.
ATTEMPTS = 5
TEMPORARY = ".{name}.{token}.tmp"
# A token's one form, as ``secrets.token_hex(8)`` makes it: with no dot,
# no NAME and token can be read two ways, and the leftovers of every
# atomic write match ``TEMPORARY`` exactly (R-DUR-26).
TOKEN_LENGTH = 16
TOKEN_DIGITS = frozenset("0123456789abcdef")

# The errors the filesystem primitives raise, real and fake alike, for a
# file that is not a regular one, and for an install log that has another
# name too (a hard link, which could be another file's).
NOT_REGULAR = errno.EINVAL
HARD_LINKED = errno.EMLINK
# ... and for a lock file whose owner or mode is not the one asked for.
NOT_ITS_OWN = errno.EPERM

# The size of each read of a bounded copy or comparison.
CHUNK = 1 << 20

# The most names, and levels of names (the top's the first), that
# ``remove_tree_at`` removes: far more than any directory of the tools'
# own holds (the installer's working directory, cosign's cache in 7.2e).
# They cap the work one removal does, checked as it goes: a tree past
# either is left partly removed, never walked to its end.
TREE_NAMES = 10_000
TREE_DEPTH = 16

# A lock file's note is always this many bytes, padded with spaces, so a
# note written over a longer one leaves nothing of it.
NOTE_SIZE = 128

# A leftover of an atomic write: ``TEMPORARY`` with a token of its one
# form; the group is NAME (R-DUR-26). NAME may hold dots, so the token is
# the last 16 characters before ``.tmp``.
LEFTOVER = re.compile(
    rf"\.(.+)\.[{''.join(sorted(TOKEN_DIGITS))}]{{{TOKEN_LENGTH}}}\.tmp", re.DOTALL
)

# The owner and mode of what the tools write unless a caller says
# otherwise: root's, readable by root alone.
ROOT = 0
PRIVATE = 0o600

# The mode bits of the install log and its directory that must be clear:
# each is root's alone, so no group or other account may even look in it.
LOG_SHARED = 0o077

# The mode bits that let a group or others add, remove or rename an entry
# of a directory. A directory the walk passes through must have neither;
# a sticky bit does not make up for them, since it still lets an entry's
# owner (the image's user, for its working directory) rename that entry.
OTHERS_WRITE = 0o022

# What making a file with no name (O_TMPFILE) fails with where the
# filesystem cannot (EOPNOTSUPP) or the kernel predates it (EISDIR: it
# reads the flag as O_DIRECTORY): only these fall back to a named file.
NO_TMPFILE = frozenset({errno.EOPNOTSUPP, errno.EISDIR})

# The words for a file that could not be opened (``unopened_file``).
UNOPENED = {
    errno.ELOOP: "is a link, which is never followed",
    NOT_REGULAR: "is not a regular file",
    errno.ENOENT: "does not exist",
}


class Filesystem:
    """The filesystem primitives durable works over.

    Paths are ``PurePosixPath`` objects; descriptors are whatever
    ``fs_create``, ``fs_append_at`` and ``fs_open_read`` return. Each raises
    ``OSError`` as the operating system would. No primitive follows a link
    at the last component of a path, but one at an earlier component is
    followed, so every primitive rests on a precondition: every ancestor
    of a path is root's and not writable by others. A path under a
    directory the image's user can write (R-OTH-11) is reached by walking
    from a trusted directory one component at a time, with ``dir_fd`` and
    ``O_NOFOLLOW | O_DIRECTORY`` at each (task 6.2), never through these
    primitives as they are. The install log is reached so too
    (``Durable.open_log``), since ``/var/log`` is not root's alone.
    """

    def fs_create(self, path, mode, uid, gid):
        """Create a new regular file for writing and return its descriptor.

        It is created exclusively (anything already at ``path``, a link
        included, raises ``FileExistsError``), and its owner and mode are
        set before any content is written.
        """
        raise NotImplementedError

    def fs_write(self, fd, data):
        """Write all of ``data`` to an open descriptor, at its position
        (the end, for a file opened for appending)."""
        raise NotImplementedError

    def fs_fsync(self, fd):
        """Flush an open file's content and metadata to the disk."""
        raise NotImplementedError

    def fs_close(self, fd):
        """Close a descriptor."""
        raise NotImplementedError

    def fs_flush(self, path):
        """Flush a named file or directory (a link raises ``ELOOP``, a
        FIFO ``EINVAL``, as ``fsync`` does)."""
        raise NotImplementedError

    def fs_rename(self, old, new):
        """Rename ``old`` to ``new``, replacing a file already there."""
        raise NotImplementedError

    def fs_link(self, old, new):
        """Give ``old`` a second name, ``new``, which must not exist."""
        raise NotImplementedError

    def fs_unlink(self, path):
        """Remove one name of a file."""
        raise NotImplementedError

    def fs_mkdir(self, path, mode, uid, gid):
        """Make a directory, setting its owner and then its mode exactly.

        Setting the mode after the directory is made clears a setgid bit
        it would inherit from its parent.
        """
        raise NotImplementedError

    def fs_open_read(self, path):
        """Open a regular file for reading and return its descriptor.

        A link raises ``OSError`` (``ELOOP``), anything else that is not a
        regular file ``NOT_REGULAR``.
        """
        raise NotImplementedError

    def fs_read(self, fd, size):
        """Read up to ``size`` bytes; empty at the end of the file."""
        raise NotImplementedError

    def fs_open_lock(self, path, mode, uid, gid):
        """Open a lock file for reading and writing and return its
        descriptor, creating it if absent.

        A new one is created exclusively with no permissions, then given
        ``uid``, ``gid`` and ``mode``. Then, new or not, it must be a regular
        file with one name and exactly that owner and mode: a link raises
        ``OSError`` (``ELOOP``), a directory ``EISDIR``, anything else that
        is not a regular file ``NOT_REGULAR``, a second name
        ``HARD_LINKED`` and another owner or mode ``NOT_ITS_OWN``, except
        that one with that owner and no permissions at all (another run's,
        half made) is given ``mode``. A lock file is never removed, not
        even one this call made and failed to finish (R-LCK-6): another
        process may have it open and locked already, and a new file at the
        name would let two hold the same lock.
        """
        raise NotImplementedError

    def fs_flock(self, fd, exclusive):
        """Try once, without waiting, to lock an open lock file, exclusively
        or shared (``flock``). Returns if the lock is taken; raises
        ``OSError`` as the system does otherwise, ``EWOULDBLOCK`` when
        another open file holds a lock that conflicts."""
        raise NotImplementedError

    def fs_list(self, path):
        """Return the names in a directory, in no particular order.

        A link raises ``OSError`` (``ELOOP``), anything else that is not a
        directory ``ENOTDIR``.
        """
        raise NotImplementedError

    def fs_lstat(self, path):
        """Return what is at ``path`` as an ``os.stat_result``, a link
        described as itself, never followed (``lstat``)."""
        raise NotImplementedError

    # The walk's primitives (R-OTH-11): each acts on a directory through a
    # descriptor ``fs_open_dir`` gave (``at``), on a single name in it, and
    # follows no link, so nothing on the way is resolved again by path.

    def fs_open_dir(self, at, name):
        """Open the directory ``name`` in the directory open at ``at``,
        with no link followed, and return its descriptor; with ``at``
        None, ``name`` must be ``/``, where every walk starts.

        A link raises ``OSError`` (``ELOOP``), anything else that is not a
        directory ``ENOTDIR``, nothing there ``FileNotFoundError``.
        """
        raise NotImplementedError

    def fs_fstat(self, fd):
        """Return what an open descriptor is, as an ``os.stat_result``."""
        raise NotImplementedError

    def fs_append_at(self, at, name, mode, uid, gid):
        """Open the regular file ``name`` in the directory open at ``at``
        for appending, creating it if absent, and return its descriptor.

        A link raises ``OSError`` (``ELOOP``), a directory ``EISDIR``,
        another file that is not a regular one ``NOT_REGULAR`` (a FIFO
        no one reads fails to open first: ``ENXIO``) and a file with more
        than one name ``HARD_LINKED``. A file this call created gets the
        owner and mode given, and is removed if that fails; an existing
        one is opened as it is, its owner and mode never changed (the
        caller checks them through the descriptor).
        """
        raise NotImplementedError

    def fs_mkdir_plain_at(self, at, name, mode):
        """Make the directory ``name`` in the directory open at ``at`` as
        ``mkdirat`` makes it, and nothing more: ``mode`` less the umask,
        owned by the caller (the parent's group, and its setgid bit, in a
        setgid parent). Nothing is opened, re-owned or re-moded, so a
        directory someone swaps in at the name afterwards is never made
        to pass a check. Anything at the name raises ``FileExistsError``.
        """
        raise NotImplementedError

    def fs_mkdir_at(self, at, name, mode, uid, gid):
        """Make the directory ``name`` in the directory open at ``at``,
        setting its owner and then its mode exactly (an inherited setgid
        bit cleared), and return a descriptor of it, opened with no link
        followed. If anything fails, the new directory is removed."""
        raise NotImplementedError

    def fs_open_read_at(self, at, name):
        """Open the regular file ``name`` in the directory open at ``at``
        for reading and return its descriptor: a link raises ``ELOOP``,
        anything else that is not a regular file ``NOT_REGULAR``."""
        raise NotImplementedError

    def fs_tmpfile_at(self, at, mode, uid, gid):
        """Make a new regular file with no name (``O_TMPFILE``) on the
        filesystem of the directory open at ``at``, open for reading and
        writing, its owner and then its mode set through the descriptor,
        and return that descriptor. It can be given a name later
        (``fs_link_open``); closed with none, it is gone. A filesystem or
        kernel that cannot make one raises ``EOPNOTSUPP`` or ``EISDIR``
        (a kernel older than ``O_TMPFILE`` reads it as ``O_DIRECTORY``)."""
        raise NotImplementedError

    def fs_create_at(self, at, name, mode, uid, gid):
        """Create the regular file ``name`` in the directory open at
        ``at``, exclusively (anything there, a link included, raises
        ``FileExistsError``), open for reading and writing, its owner and
        then its mode set before any content; return its descriptor. If
        setting them fails, the new file is removed."""
        raise NotImplementedError

    def fs_pread(self, fd, size, offset):
        """Read up to ``size`` bytes from ``offset`` of an open file
        (``pread``), leaving its position as it was."""
        raise NotImplementedError

    def fs_link_open(self, fd, to_at, to_name):
        """Give the file open at ``fd`` a new name, ``to_name``, in the
        directory open at ``to_at``: the very file the descriptor holds,
        whatever any name reaches now, so a name changed after the file
        was opened cannot change what is linked. Anything at ``to_name``,
        a link included, raises ``FileExistsError``; a file with no name
        left (removed since it was opened) ``FileNotFoundError``."""
        raise NotImplementedError

    def fs_stat_at(self, at, name):
        """What the name ``name`` in the directory open at ``at`` is, no
        link followed (a link is described as itself), as an
        ``os.stat_result``; nothing there raises ``FileNotFoundError``."""
        raise NotImplementedError

    def fs_statvfs(self, fd):
        """The figures of the filesystem the open descriptor ``fd`` is
        on, as an ``os.statvfs_result`` (``fstatvfs``): through the
        descriptor, never a path someone could change after it was
        walked to."""
        raise NotImplementedError

    def fs_unlink_at(self, at, name):
        """Remove the name ``name`` (not a directory's) from the directory
        open at ``at``."""
        raise NotImplementedError

    def fs_rmdir_at(self, at, name):
        """Remove the empty directory ``name`` from the directory open at
        ``at``: a link or other file raises ``ENOTDIR``, a directory with
        anything in it ``ENOTEMPTY``."""
        raise NotImplementedError

    def fs_rename_at(self, at, old, new):
        """Rename the name ``old`` to ``new``, both in the directory open
        at ``at``, replacing a file already at ``new`` (``renameat``; no
        link is followed, a link at ``old`` renamed as itself). Nothing
        at ``old`` raises ``FileNotFoundError``. A directory replaces only
        an empty one (``ENOTEMPTY``, or ``ENOTDIR`` for anything else)."""
        raise NotImplementedError

    def fs_list_dir(self, fd):
        """Return the names in the directory open at ``fd``, in no
        particular order."""
        raise NotImplementedError


class NotFlushed(Exception):
    """A named flush failed: the run stops, saying what was not flushed."""

    def __init__(self, barrier, failed, error, unflushed):
        names = ", ".join(str(path) for path in unflushed)
        super().__init__(
            f"Could not flush {failed} for {barrier}: {error}. Not flushed: {names}."
        )
        self.barrier = barrier
        self.failed = failed
        self.error = error
        self.unflushed = tuple(unflushed)


class Untrusted(Exception):
    """A walk refuses a path (R-OTH-11): ``component`` is the directory on
    the way found wanting (the path itself, if the path's form is), and
    ``why`` says what is wrong with it. ``missing`` is whether that is
    only that nothing has the component's name: every directory above it
    then passed, which is all a caller that may yet make the rest needs
    (the installer's preflight of its own directories, B-18). ``opened``
    is whether the component was opened, a directory, and its owner or
    mode is what is wrong."""

    def __init__(self, path, component, why, missing=False, opened=False):
        super().__init__(f"{component} {why}")
        self.path = path
        self.component = component
        self.why = why
        self.missing = missing
        self.opened = opened


class Mislinked(Exception):
    """A new name ``link_new`` made did not reach the file it linked
    (R-OTH-11): ``name`` was that name, and ``removed`` says whether it
    was removed again and its directory flushed."""

    def __init__(self, name, removed):
        super().__init__(f"{name} is not the file linked")
        self.name = name
        self.removed = removed


class NotAsMade(Exception):
    """The temporary file ``write_by`` made for ``path`` was not, once
    another program had filled it, the file made (``temp``): ``why``
    says how (another file at its name, another name, owner or mode)."""

    def __init__(self, path, temp, why):
        super().__init__(f"{temp}, made for the new content of {path}, {why}")
        self.path = path
        self.temp = temp
        self.why = why


class TimedOut(Exception):
    """A bounded copy or comparison passed its limit."""

    def __init__(self, what, limit, elapsed):
        super().__init__(
            f"{what} did not finish within its limit ({limit:.1f} s); "
            f"stopped after {elapsed:.1f} s"
        )
        self.what = what
        self.limit = limit
        self.elapsed = elapsed


class TooLarge(Exception):
    """A bounded read (``chunks_of``) found more than ``size`` bytes: a
    condition of the host's file, not a fault of the caller's."""

    def __init__(self, what, size):
        super().__init__(f"{what} found more than {size} bytes")
        self.what = what
        self.size = size


class NotRemoved(Exception):
    """A tree ``remove_tree_at`` stopped removing, before any more of it
    was removed: ``way``, the names from the directory it was given to
    where it stopped, as listed from the disk, ``path`` those names
    joined, raw, and ``why`` (past a bound, or on another filesystem).
    Its text shows ``path`` bounded and escaped (``output.shown``), as
    the names may hold anything."""

    def __init__(self, way, why):
        self.way = tuple(way)
        self.path = str(PurePosixPath(*self.way))
        self.why = why
        super().__init__(f"{shown(self.path)} {why}")


class Replaced(NotRemoved):
    """A directory ``remove_tree_at`` would have entered or removed was
    not, by device and inode, the one it looked at (or expected)."""


class NotReopened(Exception):
    """A log's rotation left the caller on its earlier file: ``rotated``
    says whether this rotation moved the log to ``NAME.1`` (otherwise
    another run had rotated it already), and ``error`` why no log could
    then be opened at ``NAME``. The caller writes on through the
    descriptor it has, which is no longer at ``NAME``."""

    def __init__(self, error, rotated):
        super().__init__(str(error))
        self.error = error
        self.rotated = rotated


class Log:
    """The install log, open for appending: ``output.Output``'s ``log``.

    Each call writes one finished line, as UTF-8 with anything that cannot
    be encoded (a lone surrogate from an undecodable name) escaped, so no
    message can stop a run by its spelling. Its lines are not flushed one
    by one: the log is a record, not one of the files a change depends on.
    A write that fails (a full ``/var/log``) raises ``OSError`` through
    ``Output.say`` to whoever reported the message: ``supervise`` keeps it
    in ``report_failures`` and goes on stopping (PS-R-014), and a flow
    decides for itself what a lost line means.
    """

    def __init__(self, fs, fd):
        self._fs = fs
        self._fd = fd

    def __call__(self, line):
        self._fs.fs_write(self._fd, line.encode("utf-8", "backslashreplace"))

    def stat(self):
        """The log's file, through its descriptor (``fstat``)."""
        return self._fs.fs_fstat(self._fd)

    def size(self):
        """How many bytes the log's file holds, through its descriptor."""
        return self.stat().st_size

    def close(self):
        """Close the log."""
        self._fs.fs_close(self._fd)


class Durable:
    """Durable writes over an injected ``Filesystem``.

    ``token`` returns a fresh random string for each temporary name;
    ``clock`` returns monotonic seconds, for bounded copies. ``stop``, if
    given, is called between a bounded copy's or comparison's chunks and
    raises to end it at once (the host command gives the supervisor's
    ``check``, so HUP, INT or TERM ends a long copy promptly, R-PROC-2);
    whatever it raises goes through the copy's cleanup as any failure.
    """

    def __init__(self, fs, token, clock, stop=None):
        self.fs = fs
        self._token = token
        self._clock = clock
        self._stop = stop

    def write(self, path, data, mode=PRIVATE, uid=ROOT, gid=ROOT):
        """Replace ``path``'s content with ``data`` atomically (R-DUR-1).

        Until the rename the name holds its old content (or nothing); after
        it, the new content, already flushed; the directory is flushed
        last, so once this returns a power cut keeps the new content.
        """
        self.put_in_place(self.write_beside(path, data, mode, uid, gid), path)

    def write_beside(self, path, data, mode=PRIVATE, uid=ROOT, gid=ROOT):
        """Write ``data``, flushed, to a new temporary file beside
        ``path``, ``write``'s first half, and return its name: an atomic
        write's leftover until ``put_in_place`` renames it, so the sweep
        removes one a power cut leaves (R-DUR-26). A failure removes it."""
        if not isinstance(data, bytes | bytearray | memoryview):
            raise TypeError(f"{path}: content must be bytes, not {type(data).__name__}")
        # As bytes, here: a view that is not contiguous is refused
        # (TypeError) before anything is made on the disk.
        data = memoryview(data).cast("B")
        temp, fd = self._beside(path, mode, uid, gid)
        try:
            self._fill(fd, [data], temp, f"the new content of {path}")
        except BaseException:
            self._discard(temp)
            raise
        return temp

    def put_in_place(self, temp, path):
        """Rename ``temp``, which ``write_beside`` made, over ``path``,
        then flush the directory: ``write``'s second half. A rename that
        fails removes ``temp``; a flush that fails (``NotFlushed``) comes
        after the rename, so ``path`` already has the new content."""
        try:
            self.fs.fs_rename(temp, path)
        except BaseException:
            self._discard(temp)
            raise
        self.flush(f"the new content of {path}", [path.parent])

    def write_at(self, at, name, data, mode, uid, gid):
        """``write`` for the file ``name`` in the directory open at ``at``:
        for a directory that others than root may change, where a path could
        be led somewhere else. What a power cut leaves beside it (a name
        that ``leftover_of`` knows) is the caller's to remove."""
        barrier, name = f"the new content of {name}", _component(name)

        temp, fd = self._temporary(
            name, lambda temp: self.fs.fs_create_at(at, temp, mode, uid, gid)
        )
        try:
            self._fill(fd, [data], temp, barrier)
            self.fs.fs_rename_at(at, temp, name)
        except BaseException:
            with contextlib.suppress(OSError):
                self.fs.fs_unlink_at(at, temp)
            raise
        self.flush_open(barrier, name, at)

    def write_by(self, path, fill, check, mode=PRIVATE, uid=ROOT, gid=ROOT):
        """Replace ``path``'s content atomically, as ``write`` does, with
        content another program writes (R-DUR-1).

        The temporary file is made as ``write`` makes it (exclusively,
        no link followed, its owner and ``mode`` set before any content),
        and ``fill(temp)`` has the other program write into it: curl's
        ``-o`` truncates a file already there and writes it in place,
        keeping its inode, owner and mode, so nothing has to be re-owned
        or re-moded afterwards. It is then opened for reading, no link
        followed, and must still be that file (device and inode), with
        one name and the owner and mode it was made with, or
        ``NotAsMade`` is raised: a program that made a file of its own
        at the name never has it renamed into place. ``check(reader)``
        reads it (``chunks_of``) and raises to refuse it; it runs before
        the flush, so a refused file is never flushed. Then, as
        ``write``: the content flushed through the descriptor this made
        (a flush is of the file, whoever wrote it), the rename, and the
        directory flushed.

        Whatever is raised before the rename (by ``fill``, ``check``, an
        interrupt or a failed flush) closes both descriptors, removes the
        temporary file and is raised again. A power cut leaves the name
        whole, old or new, and at worst the temporary file, a leftover
        the sweep removes (R-DUR-26).
        """
        barrier = f"the new content of {path}"
        temp, fd = self._beside(path, mode, uid, gid)
        try:
            try:
                made = self.fs.fs_fstat(fd)
                fill(temp)
                self._as_made(path, temp, made, (mode, uid, gid), check)
            except BaseException:
                self._close_quietly(fd)
                raise
            # Nothing more to write: flushed through ``fd``, then closed.
            self._fill(fd, (), temp, barrier)
            self.fs.fs_rename(temp, path)
        except BaseException:
            self._discard(temp)
            raise
        self.flush(barrier, [path.parent])

    def _as_made(self, path, temp, made, meta, check):
        """Open ``temp`` for reading, no link followed; raise
        ``NotAsMade`` unless it is the file ``made`` describes (device
        and inode), with one name and ``meta`` (its mode, owner and
        group); then give it to ``check``. The reader is always closed."""
        reader = self.fs.fs_open_read(temp)
        try:
            found = self.fs.fs_fstat(reader)
            mode, uid, gid = meta
            if (found.st_dev, found.st_ino) != (made.st_dev, made.st_ino):
                why = "is not the file made for it (another program replaced it)"
            elif found.st_nlink != 1:
                why = "has another name too"
            elif (found.st_uid, found.st_gid) != (uid, gid):
                why = f"is owned by {found.st_uid}:{found.st_gid}, not {uid}:{gid}"
            elif found.st_mode & 0o7777 != mode:
                why = f"has mode {found.st_mode & 0o7777:04o}, not {mode:04o}"
            else:
                check(reader)
                return
            raise NotAsMade(path, temp, why)
        finally:
            self._close_quietly(reader)

    def chunks_of(self, fd, size, limit, what, chunk=CHUNK):
        """Yield the file open at ``fd`` in chunks, from its position to
        its end, within ``limit`` seconds and at most ``size`` bytes: a
        caller's check of what ``write_by`` made (its hash, say).

        As a bounded copy reads (R-DUR-20): ``chunk`` bytes at a time,
        the clock checked against ``limit`` after every read
        (``TimedOut``) and ``stop`` called between them. No read asks for
        more than one byte past ``size``, and one that brings it past
        raises ``TooLarge``, so a file too large, or still growing, is
        never read whole. A negative ``size`` is the caller's fault
        (``ValueError``, before any read), never a bound that reads
        nothing.
        """
        if size < 0:
            raise ValueError(f"{what}: a bound of {size} bytes is no bound")
        start = self._clock()
        held = 0
        while data := self._read(fd, min(chunk, size + 1 - held), start, limit, what):
            held += len(data)
            if held > size:
                raise TooLarge(what, size)
            yield data

    def make_dir(self, path, mode=0o700, uid=ROOT, gid=ROOT):
        """Make a directory and flush it and its parent."""
        self.fs.fs_mkdir(path, mode, uid, gid)
        self.flush(f"the new directory {path}", [path, path.parent])

    def flush(self, barrier, paths):
        """Flush the named paths, in order, for the barrier ``barrier``.

        Only these paths are flushed. The first failure stops it, raising
        ``NotFlushed`` with that path and every one not yet flushed.
        """
        paths = list(paths)
        for index, path in enumerate(paths):
            try:
                self.fs.fs_flush(path)
            except OSError as error:
                raise NotFlushed(barrier, path, error, paths[index:]) from error

    def publish(self, source, name):
        """Give the file ``source`` the new name ``name``, never replacing.

        ``source`` and its directory are flushed first, even when ``name``
        shares that directory, so the copy survives a power cut whether the
        link is made or refused (R-DUR-21); a link refuses anything already
        at ``name``, a link included (``FileExistsError``); then ``name``'s
        directory is flushed.
        """
        self.flush(f"publishing {name}", [source, source.parent])
        self.fs.fs_link(source, name)
        self.flush(f"publishing {name}", [name.parent])

    def open_log(self, path, product, label):
        """Open the log ``path`` for appending: root's 0600, no link
        followed, in a directory of root's alone; return its ``Log``.
        ``product`` is whose log it is and ``label`` what it is called, as
        a refusal names them (the tool's ``Layout.product`` and
        ``Layout.log_label``: "Sync" and "install log" for Sync's tools);
        either missing is refused (``TypeError``) before anything is
        touched.

        The log's directory is in ``/var/log``, which stock Ubuntu makes
        ``root:syslog`` 0775: the syslog group may rename or replace its
        entries, so the path primitives' precondition does not hold
        there, and the log is reached through descriptors instead. The
        directory above ``/var/log`` (``/var``) is walked to from ``/``
        (``open_trusted``); ``/var/log`` is opened in it, the log's
        directory in that (made 0700 if absent, ``_log_directory``), each
        with no link followed, and the log's directory must then be
        root's alone: ``root:root`` and closed to its group and others
        (``LOG_SHARED``), checked through its descriptor. The log is
        opened in it, and an existing log must be root's alone too: it is
        never re-owned or re-moded, only refused (``_roots_alone``).

        Nothing on this path is ever re-owned or re-moded, so nothing the
        syslog group puts in place is made to pass. What is left: it may
        still rename another directory of ``/var/log`` into the log's
        place, but the check passes only one of root's own, which no
        other account can move into ``/var/log`` from elsewhere, so a log
        line can land only in ``/var/log``, and only in a log of its
        name already root's alone. Inside the log's directory
        only root can make, remove or link a name, so the log's
        link-count check is not raced either.
        """
        directory = self._open_log_directory(path, product, label)
        return self._append_log(directory, path, product, label)

    def rotate_log(self, log, path, product, label, cap, kept):
        """Rotate the log ``path``, open at ``log`` (its ``Log``), once it
        holds ``cap`` bytes or more, keeping ``kept`` earlier files.
        Return ``(new log's Log, True)`` once rotated; below ``cap``,
        None, with nothing changed; and ``(Log, False)`` when the file
        ``log`` is open on is no longer the one at ``path``, so another
        run rotated it since this one opened it: then nothing is renamed
        (rotating again would move that run's new, nearly empty log up a
        number and drop the oldest kept file early), and the caller
        switches to the log at ``path`` now. ``product`` and ``label``
        are ``open_log``'s.

        The log's directory is reached as ``open_log`` reaches it, and
        each earlier file moves up one number (``NAME.1`` to ``NAME.2``,
        a gap passed over), the oldest, ``NAME.KEPT``, replaced, never
        removed first; then ``NAME`` becomes ``NAME.1`` and a new log is
        opened at ``NAME`` as ``open_log`` opens one. Each step is one
        rename in a directory of root's alone, so a file is whole under
        one name or another, and nothing is flushed, as no line of the
        log is. ``log`` is left open: what is written through it lands
        in ``NAME.1``, so nothing written before the rotation, or by
        another run that has the old file open, is lost. A failure
        before the log's own rename raises as it is, the log still at
        ``NAME``; once that rename is done (or when switching), a new
        log that cannot be opened raises ``NotReopened``, and the caller
        writes on through ``log``. The caller rotates only while it
        holds the locks that keep other runs from rotating at the same
        time.
        """
        if kept < 1:
            raise ValueError(f"a rotated log keeps at least one file, not {kept}")
        opened = log.stat()
        if opened.st_size < cap:
            # A log below its cap was never rotated by another run either,
            # which rotates only a log at or past it: nothing to do.
            return None
        name = _component(path.name)
        directory = self._open_log_directory(path, product, label)
        try:
            try:
                there = self.fs.fs_stat_at(directory, name)
            except FileNotFoundError:
                there = None
            same = there is not None and (there.st_dev, there.st_ino) == (
                opened.st_dev,
                opened.st_ino,
            )
            if same:
                for number in range(kept - 1, 0, -1):
                    with contextlib.suppress(FileNotFoundError):
                        self.fs.fs_rename_at(
                            directory, f"{name}.{number}", f"{name}.{number + 1}"
                        )
                self.fs.fs_rename_at(directory, name, f"{name}.1")
        except BaseException:
            self._close_quietly(directory)
            raise
        try:
            return self._append_log(directory, path, product, label), same
        except Exception as error:
            raise NotReopened(error, same) from error

    def _open_log_directory(self, path, product, label):
        """The log's directory, reached as ``open_log`` says and proved
        root's alone; a descriptor of the caller's to close."""
        if not (isinstance(product, str) and isinstance(label, str)):
            raise TypeError("a log is opened with its product's name and label")
        logs = path.parent.parent
        try:
            above = self.open_trusted(logs.parent)
        except Untrusted as refusal:
            # An OSError, as every other way the log fails to open.
            raise OSError(NOT_ITS_OWN, str(refusal)) from None
        try:
            at = self.fs.fs_open_dir(above, _component(logs.name))
        finally:
            self._close_quietly(above)
        try:
            return self._log_directory(at, path.parent, product, label)
        finally:
            self._close_quietly(at)

    def _append_log(self, directory, path, product, label):
        """Open the log ``path`` for appending in its directory, open at
        ``directory`` (closed here, once the log is open), and return its
        ``Log`` once it is proved root's alone (``_roots_alone``)."""
        try:
            fd = self.fs.fs_append_at(
                directory, _component(path.name), PRIVATE, ROOT, ROOT
            )
        finally:
            self._close_quietly(directory)
        try:
            self._roots_alone(fd, f"The {label}", path, PRIVATE, product)
        except BaseException:
            self._close_quietly(fd)
            raise
        return Log(self.fs, fd)

    def _log_directory(self, at, directory, product, label):
        """Open the log's directory in the one open at ``at`` (``/var/log``),
        making it if absent; return its descriptor once it is proved
        root's alone (``_roots_alone``, naming ``product``'s ``label``).

        An absent one is made 0700 (``fs_mkdir_plain_at``) and then
        opened by its name like any other, never re-owned or re-moded:
        root's ``mkdir`` in a ``/var/log`` that is not setgid makes it
        ``root:root``, at most 0700 whatever the umask. So a directory
        the syslog group swaps in between the make and the open is
        refused by the check, never adopted, and so is one made in a
        setgid ``/var/log`` (its group not root's). One another run made
        first (``FileExistsError``) is opened the same way.
        """
        name = _component(directory.name)
        try:
            fd = self.fs.fs_open_dir(at, name)
        except FileNotFoundError:
            with contextlib.suppress(FileExistsError):
                self.fs.fs_mkdir_plain_at(at, name, 0o700)
            fd = self.fs.fs_open_dir(at, name)
        try:
            self._roots_alone(fd, f"The {label}'s directory", directory, 0o700, product)
        except BaseException:
            self._close_quietly(fd)
            raise
        return fd

    def _roots_alone(self, fd, what, path, mode, product):
        """Check that what is open at ``fd``, ``what`` at ``path``, is
        root's alone: ``root:root``, with no access for its group or
        others (``LOG_SHARED``); otherwise raise ``OSError``
        (``NOT_ITS_OWN``) naming it, what it is, what it must be, and the
        commands that make it so (``mode`` the one to give it), for an
        administrator who knows it is ``product``'s own. Nothing is
        changed."""
        found = self.fs.fs_fstat(fd)
        if (found.st_uid, found.st_gid) == (ROOT, ROOT) and not (
            found.st_mode & LOG_SHARED
        ):
            return
        raise OSError(
            NOT_ITS_OWN,
            f"{what} {path} must be root's alone (owner and group root:root, "
            "no access for its group or others), but it is "
            f"{found.st_uid}:{found.st_gid} with mode "
            f"{found.st_mode & 0o7777:04o}, and it was left as it is. If it is "
            f"{product}'s own, make it so with: sudo chown root:root {path} && "
            f"sudo chmod {mode:04o} {path}",
        )

    def _close_quietly(self, fd):
        """Close a descriptor whose close can lose nothing (a directory's,
        a reader's, or a file's about to be discarded); a failure is not
        raised, so it never hides the error in hand."""
        with contextlib.suppress(OSError):
            self.fs.fs_close(fd)

    def open_lock(self, path):
        """Open a lock file, root's 0600, no link followed (R-LCK-6)."""
        return self.fs.fs_open_lock(path, PRIVATE, ROOT, ROOT)

    def lock(self, fd, exclusive):
        """Try once to lock an open lock file, never waiting; raises
        ``OSError`` as ``flock`` does if the lock is not taken."""
        self.fs.fs_flock(fd, exclusive)

    def write_note(self, fd, text):
        """Write a held lock's note (who holds it) from the start of its
        file, ``NOTE_SIZE`` bytes, cut or padded with spaces. Only the
        lock's holder writes it, once, just after the take, through the
        descriptor that took it, which is still at the file's start."""
        data = text.encode("utf-8", "backslashreplace")[:NOTE_SIZE]
        self.fs.fs_write(fd, data.ljust(NOTE_SIZE, b" "))

    def read_note(self, fd):
        """Read a lock's note through a descriptor just opened, as text."""
        return self.fs.fs_read(fd, NOTE_SIZE).decode("utf-8", "replace").strip()

    def release_lock(self, fd):
        """Close a lock file's descriptor: this process's lock on it goes
        (a holder's copy of it keeps it), and the file stays (R-LCK-6)."""
        self.fs.fs_close(fd)

    def copy_bounded(
        self, source, target, limit, what, chunk=CHUNK, mode=PRIVATE, uid=ROOT, gid=ROOT
    ):
        """Copy ``source`` into ``target``, a new file, within ``limit``.

        ``target`` is created exclusively, root's 0600 unless the owner and
        mode are given (set as it is made), filled in chunks
        with the clock and ``stop`` checked after each one, and flushed;
        renaming it and flushing its directory is the caller's transaction.
        On any failure, the limit or an interrupt included, ``target`` is
        removed.
        """
        start = self._clock()
        reader = self.fs.fs_open_read(source)
        try:
            fd = self.fs.fs_create(target, mode, uid, gid)
            try:
                self._fill(
                    fd, self._chunks(reader, chunk, start, limit, what), target, what
                )
            except BaseException:
                self._discard(target)
                raise
        finally:
            with contextlib.suppress(OSError):
                self.fs.fs_close(reader)

    def same(self, first, second, limit, what, chunk=CHUNK):
        """Whether two files hold the same bytes, compared within ``limit``."""
        start = self._clock()
        readers = []
        try:
            for path in (first, second):
                readers.append(self.fs.fs_open_read(path))
            while True:
                one = self._read(readers[0], chunk, start, limit, what)
                # As many bytes of the second, or a chunk to find its end.
                want, other = len(one) or chunk, b""
                while len(other) < want:
                    more = self._read(readers[1], want - len(other), start, limit, what)
                    if not more:
                        break
                    other += more
                if one != other:
                    return False
                if not one:
                    return True
        finally:
            for reader in readers:
                with contextlib.suppress(OSError):
                    self.fs.fs_close(reader)

    def open_read(self, path):
        """Open a regular file for reading, no link followed; return its
        descriptor (``read_open`` reads it, ``close`` closes it)."""
        return self.fs.fs_open_read(path)

    def lstat(self, path):
        """What is at ``path``, no link followed (``FileNotFoundError`` if
        nothing is)."""
        return self.fs.fs_lstat(path)

    def read(self, path, limit):
        """Return the whole of a regular file, no link followed.

        A file of more than ``limit`` bytes raises ``ValueError``: what the
        tools read whole is small, and a larger one is not theirs.
        """
        reader = self.fs.fs_open_read(path)
        try:
            data = self.read_capped(reader, limit)
        finally:
            with contextlib.suppress(OSError):
                self.fs.fs_close(reader)
        if len(data) > limit:
            raise ValueError(f"{path} holds more than {limit} bytes")
        return data

    def remove(self, path):
        """Remove the name ``path``, if anything has it, then flush its
        directory, so the removal survives a power cut: also when the name
        was already gone, since an earlier run's removal may not have
        been flushed. Returns whether this call removed it."""
        try:
            self.fs.fs_unlink(path)
            removed = True
        except FileNotFoundError:
            removed = False
        self.flush(f"removing {path}", [path.parent])
        return removed

    def entries(self, path):
        """The names in the directory ``path``, sorted, no link followed: a
        link raises ``ELOOP``, anything else not a directory ``ENOTDIR``,
        nothing there ``FileNotFoundError``."""
        return sorted(self.fs.fs_list(path))

    def open_trusted(self, path):
        """Open the directory ``path`` by walking to it from ``/``
        (``walk_trusted``), and return its descriptor."""
        return self.walk_trusted(path)[0]

    def open_unowned(self, path):
        """Open the directory ``path`` by the same walk, still with no link
        followed, but whoever owns or may write it or a directory on the
        way: only for a question about its filesystem (``room``), never to
        read or write what is in it."""
        return self.walk_trusted(path, owned=False)[0]

    def walk_trusted(self, path, owned=True):
        """Open the directory ``path`` by walking to it from ``/``, and
        return its descriptor and the names walked below ``/``, as a
        tuple (what a caller compares with a directory it refuses, rather
        than a string); raise ``Untrusted`` naming the first component
        that is not a directory root may trust (R-OTH-11).

        ``path`` must be absolute and plain (no ``..``, and ``/`` its only
        root). Each component, ``/`` first, is opened relative to the one
        before, with no link followed (``fs_open_dir``), and must belong
        to root and be writable by no group or others (``OTHERS_WRITE``;
        a sticky bit does not count). So a link at any component is
        refused, never followed, and only root can rename or replace
        anything on the way: what the descriptor names, and every name
        under it that only root can change, stays what was checked.
        Without ``owned`` the owner and the mode are not looked at.
        """
        # The root alone, never "//" (which POSIX leaves to the system).
        if len(path.root) != 1 or ".." in path.parts:
            raise Untrusted(path, path, "is not an absolute path with no '..' in it")
        # Each directory on the way, the root first: the parents, top down.
        reached = [*reversed(path.parents), path] if path.parts[1:] else [path]
        fd = None
        walked = []
        try:
            for index, directory in enumerate(reached):
                name = path.root if index == 0 else directory.name
                try:
                    child = self.fs.fs_open_dir(fd, name)
                except OSError as error:
                    missing = error.errno == errno.ENOENT
                    raise Untrusted(
                        path, directory, _unopened(error), missing
                    ) from error
                parent, fd = fd, child
                if parent is not None:
                    self.fs.fs_close(parent)
                    walked.append(name)
                if owned:
                    self._trusted(fd, path, directory)
        except BaseException:
            if fd is not None:
                with contextlib.suppress(OSError):
                    self.fs.fs_close(fd)
            raise
        return fd, tuple(walked)

    def _trusted(self, fd, path, directory):
        """Raise ``Untrusted`` unless the directory open at ``fd`` is
        root's and writable by no group or others."""
        found = self.fs.fs_fstat(fd)
        if found.st_uid != ROOT:
            why = f"belongs to user {found.st_uid}, not root"
            raise Untrusted(path, directory, why, opened=True)
        if found.st_mode & OTHERS_WRITE:
            mode = found.st_mode & 0o7777
            why = f"is writable by others than root (mode {mode:04o})"
            raise Untrusted(path, directory, why, opened=True)

    def open_trusted_file(self, path):
        """Open for reading the file ``path``, once it is proved one only
        root can change, and return its descriptor; ``Untrusted`` names
        what is wrong, the directory on the way or the file itself.

        Its directory is walked to from ``/`` (``walk_trusted``), and the
        file opened in it with no link followed. It must be root's, with
        one name (another could be in a directory someone else can
        change), writable by neither its group nor others: what each
        tool's own zipapp must be, since Python reads it again by its
        path while the tool runs.
        """
        try:
            directory = self.open_trusted(path.parent)
        except Untrusted as refusal:
            # Said of the file, naming the directory on the way that fails.
            raise Untrusted(path, refusal.component, refusal.why) from None
        try:
            fd = self.open_read_at(directory, path.name)
        except OSError as error:
            raise Untrusted(path, path, unopened_file(error)) from None
        finally:
            self._close_quietly(directory)
        try:
            found = self.fstat(fd)
            why = None
            if found.st_uid != ROOT:
                why = f"belongs to user {found.st_uid}, not root"
            elif found.st_nlink != 1:
                why = "has another name too"
            elif found.st_mode & OTHERS_WRITE:
                mode = found.st_mode & 0o7777
                why = f"is writable by others than root (mode {mode:04o})"
            if why is not None:
                raise Untrusted(path, path, why)
        except BaseException:
            self._close_quietly(fd)
            raise
        return fd

    def fstat(self, fd):
        """What an open descriptor is (``os.stat_result``)."""
        return self.fs.fs_fstat(fd)

    def open_dir_at(self, at, name):
        """Open the directory ``name`` in the one open at ``at``, no link
        followed; return its descriptor."""
        return self.fs.fs_open_dir(at, _component(name))

    def make_dir_at(self, at, name, mode, uid, gid):
        """Make the directory ``name`` in the one open at ``at``, with its
        owner and mode set as it is made; return a descriptor of it."""
        return self.fs.fs_mkdir_at(at, _component(name), mode, uid, gid)

    def open_read_at(self, at, name):
        """Open the regular file ``name`` in the directory open at ``at``
        for reading, no link followed; return its descriptor."""
        return self.fs.fs_open_read_at(at, _component(name))

    def read_open(self, fd, size):
        """Read up to ``size`` bytes from an open descriptor."""
        return self.fs.fs_read(fd, size)

    def read_capped(self, fd, limit):
        """Read an open file from its position to its end, but at most one
        byte past ``limit``: enough for the caller to know, by the length,
        that it is too large."""
        data = b""
        while len(data) <= limit and (
            more := self.read_open(fd, limit + 1 - len(data))
        ):
            data += more
        return data

    def pread(self, fd, size, offset):
        """Read up to ``size`` bytes from ``offset`` of an open file."""
        return self.fs.fs_pread(fd, size, offset)

    def make_private_at(self, at, fallback):
        """Make a new file of root's, 0600, open for reading and writing,
        in the directory open at ``at``; return its descriptor and the name
        it has there, None for none (R-OTH-10).

        It is made with no name (``fs_tmpfile_at``), so nothing but this
        descriptor reaches it until it is linked. Only where the
        filesystem or kernel cannot (``NO_TMPFILE``) is it made
        exclusively at ``fallback``, a name the caller chose in a
        directory only root can change; the caller removes that name on
        every path. Any other failure is raised as it is.
        """
        try:
            return self.fs.fs_tmpfile_at(at, PRIVATE, ROOT, ROOT), None
        except OSError as error:
            if error.errno not in NO_TMPFILE:
                raise
        fallback = _component(fallback)
        return self.fs.fs_create_at(at, fallback, PRIVATE, ROOT, ROOT), fallback

    def copy_open(self, source, target, size, limit, what, chunk=CHUNK):
        """Copy at most ``size`` bytes from the open file ``source`` to
        the open file ``target``, in chunks, within ``limit`` (R-DUR-20,
        ``TimedOut``), ``stop`` checked between them; return how many were
        copied, fewer if ``source`` ended first.

        Nothing past ``size`` is read, however long ``source`` grows
        meanwhile, so a writer that never stops cannot make the copy fill
        its filesystem or outrun its limit. Flushing ``target`` is the
        caller's.
        """
        start = self._clock()
        copied = 0
        while copied < size:
            data = self._read(source, min(chunk, size - copied), start, limit, what)
            if not data:
                break
            self.fs.fs_write(target, data)
            copied += len(data)
        return copied

    def flush_open(self, barrier, what, fd):
        """Flush an open file or directory for ``barrier``; a failure is
        ``NotFlushed``, naming ``what``."""
        try:
            self.fs.fs_fsync(fd)
        except OSError as error:
            raise NotFlushed(barrier, what, error, [what]) from error

    def link_new(self, fd, to_at, names):
        """Link the file open at ``fd`` to the first of ``names`` free in
        the directory open at ``to_at``; return the name it got. A name
        taken by anything, a link included, is passed over, never
        replaced (R-DUR-22); with every one taken, ``FileExistsError``.
        Any other failure is raised as it is.

        The link is bound to the file held twice (R-OTH-11): it is made
        from the descriptor, never from a name someone else could change
        (``fs_link_open``), and the new name is then looked at, no link
        followed, and must be that file, by device and inode. If it is
        not (a primitive that resolved a name after all), it is removed,
        its directory flushed, and ``Mislinked`` raised.
        """
        names = [_component(candidate) for candidate in names]
        held = self.fs.fs_fstat(fd)
        for candidate in names:
            try:
                self.fs.fs_link_open(fd, to_at, candidate)
            except FileExistsError:
                continue
            self._linked(held, to_at, candidate)
            return candidate
        raise FileExistsError(errno.EEXIST, "every name is taken")

    def _linked(self, held, to_at, name):
        """Raise ``Mislinked`` unless ``name`` in the directory open at
        ``to_at`` is the file ``held`` describes, removing it first (and
        flushing its directory) if it is not."""
        try:
            found = self.fs.fs_stat_at(to_at, name)
        except OSError:
            found = None
        if found is not None and (found.st_dev, found.st_ino) == (
            held.st_dev,
            held.st_ino,
        ):
            return
        removed = True
        try:
            with contextlib.suppress(FileNotFoundError):
                self.fs.fs_unlink_at(to_at, name)
            self.fs.fs_fsync(to_at)
        except OSError:
            removed = False
        raise Mislinked(name, removed)

    def stat_at(self, at, name):
        """What the name ``name`` in the directory open at ``at`` is, no
        link followed (a link is described as itself), as an
        ``os.stat_result``; nothing there raises ``FileNotFoundError``."""
        return self.fs.fs_stat_at(at, _component(name))

    def room(self, fd):
        """The filesystem the open descriptor ``fd`` is on, and the
        space left on it: ``(device, bytes)``, from one reading.

        ``device`` is the descriptor's own (``st_dev``), which the
        directories of one filesystem share. ``bytes`` is what a writer
        without root's reserve may still use (``f_bavail`` blocks of
        ``f_frsize`` bytes, what ``df`` shows as available): ``f_bfree``
        counts the blocks kept for root too, and ``f_bsize`` is the
        preferred size of a read, not the unit of the counts. Both are
        the walked-to directory's, whatever its path names now. A
        reading, not a reservation.

        ``bytes`` is None for a filesystem that reports no size
        (``f_blocks`` 0: a tmpfs mounted with none). Such a one counts
        no blocks at all, so its free space reads 0 whatever it could
        hold: a caller cannot tell.
        """
        device = self.fs.fs_fstat(fd).st_dev
        found = self.fs.fs_statvfs(fd)
        if not found.f_blocks:
            return device, None
        return device, found.f_bavail * found.f_frsize

    def unlink_at(self, at, name):
        """Remove the name ``name`` (not a directory's) from the directory
        open at ``at``."""
        self.fs.fs_unlink_at(at, _component(name))

    def remove_dir_at(self, at, name):
        """Remove the empty directory ``name`` from the one open at ``at``."""
        self.fs.fs_rmdir_at(at, _component(name))

    def remove_tree_at(
        self, at, name, names=TREE_NAMES, depth=TREE_DEPTH, expected=None
    ):
        """Remove whatever is at ``name`` in the directory open at ``at``:
        a directory with everything in it, each directory emptied before
        it is removed, anything else (a link, a FIFO) by its name alone.
        Return how many names were removed: 0 if nothing was there.

        Through descriptors only, and no link is ever followed: each name
        is looked at as itself (``fs_stat_at``), a directory opened with
        none followed and listed through its descriptor, so a link
        anywhere is removed, never what it reaches. Each directory is
        bound to its identity (device and inode) as first looked at: the
        descriptor opened must be that directory, and the name must still
        be it just before its ``rmdir``, or ``Replaced`` is raised before
        anything more is touched, so a directory swapped or mounted in at
        a name meanwhile is never entered or removed. ``expected``, when
        given, is the identity the top must have (cleanup's own working
        directory): anything else there is ``Replaced`` too, untouched.
        A directory on another filesystem than ``at``'s (a mount) raises
        ``NotRemoved`` before anything in it is touched, as ``rm
        --one-file-system`` would leave it. So does a tree past its
        bounds, checked as the walk goes: more than ``names`` names in
        all, counted as each directory is listed and before any of its
        names is removed, or more than ``depth`` levels of them, the
        top's the first; what was removed before stays removed. ``stop``
        (the store's: the supervisor's check, which never raises during
        cleanup, R-PROC-9) is called before each name, so a signal ends
        it between names. A name gone meanwhile (at its look, its open or
        its removal) is passed over; any other failure of a primitive
        (``EBUSY``, ``ENOTEMPTY``) is raised as it is. Nothing is flushed:
        the trees this removes live in ``/run``, which a reboot empties.

        Two residuals, accepted. One directory's listing is read whole
        before the bound on names applies, so the bound caps what is
        removed, not that listing; only root can write the trees this
        removes. And the identity check before each ``rmdir`` and the
        ``rmdir`` itself are two operations: a directory swapped in
        between them is removed. That needs write access to the
        directory above it, root's own (the working directory is 0700 in
        ``/run``), so only root can make it happen, and root can do
        anything already; and ``rmdir`` removes only an empty directory,
        so the worst is root losing an empty directory root put there.
        """
        device = self.fs.fs_fstat(at).st_dev
        seen, removed = 1, 0

        def remove(at, way, expected=None):
            """Remove the last of the names ``way`` (the top's first) in
            the directory open at ``at``, which must be ``expected`` if
            that is given."""
            nonlocal seen, removed
            name = way[-1]
            if self._stop is not None:
                self._stop()
            try:
                found = self.fs.fs_stat_at(at, name)
            except FileNotFoundError:
                return
            held = (found.st_dev, found.st_ino)
            if expected is not None and held != expected:
                raise Replaced(way, "is not the one expected")
            if not stat.S_ISDIR(found.st_mode):
                with contextlib.suppress(FileNotFoundError):
                    self.fs.fs_unlink_at(at, name)
                    removed += 1
                return
            if found.st_dev != device:
                raise NotRemoved(way, "is on another filesystem")
            try:
                fd = self.fs.fs_open_dir(at, name)
            except FileNotFoundError:
                return
            try:
                opened = self.fs.fs_fstat(fd)
                if (opened.st_dev, opened.st_ino) != held:
                    raise Replaced(way, "changed as it was opened")
                inside = sorted(self.fs.fs_list_dir(fd))
                seen += len(inside)
                if seen > names:
                    raise NotRemoved(way, f"takes the tree past {names} names")
                if inside and len(way) >= depth:
                    raise NotRemoved(way, f"takes the tree past {depth} levels")
                for child in inside:
                    remove(fd, (*way, child))
            finally:
                with contextlib.suppress(OSError):
                    self.fs.fs_close(fd)
            # Still that directory at the name: rmdir takes the name alone.
            try:
                now = self.fs.fs_stat_at(at, name)
                if (now.st_dev, now.st_ino) != held:
                    raise Replaced(way, "changed as it was emptied")
                self.fs.fs_rmdir_at(at, name)
            except FileNotFoundError:
                return
            removed += 1

        remove(at, (_component(name),), expected)
        return removed

    def move_dir_at(self, at, old, new):
        """Rename the directory ``old`` to ``new``, both in the directory
        open at ``at``, once every file and directory in it is flushed,
        whoever wrote them: after a power cut ``new`` never lacks a part of
        what ``old`` held. Nothing is replaced: ``new`` must be free, or an
        empty directory (``OSError`` otherwise). No link is followed."""
        barrier = f"moving {old} to {new}"
        fd = self.open_dir_at(at, old)
        try:
            self._flush_tree(barrier, old, fd)
        finally:
            self._close_quietly(fd)
        self.fs.fs_rename_at(at, _component(old), _component(new))
        self.flush_open(barrier, new, at)

    def _flush_tree(self, barrier, what, fd):
        """Flush the directory open at ``fd``, after all it holds."""
        for name in self.list_dir(fd):
            if self._stop is not None:
                self._stop()
            mode = self.fs.fs_stat_at(fd, name).st_mode
            if stat.S_ISDIR(mode):
                inside, flush = self.open_dir_at(fd, name), self._flush_tree
            elif stat.S_ISREG(mode):
                inside, flush = self.open_read_at(fd, name), self.flush_open
            else:
                continue
            try:
                flush(barrier, f"{what}{layout.ROOT}{name}", inside)
            finally:
                self._close_quietly(inside)
        self.flush_open(barrier, what, fd)

    def list_dir(self, fd):
        """The names in the directory open at ``fd``, sorted."""
        return sorted(self.fs.fs_list_dir(fd))

    def close(self, fd):
        """Close a descriptor."""
        self.fs.fs_close(fd)

    def remove_leftover(self, path):
        """Remove one leftover of an atomic write, checked (R-DUR-26).

        Its name must have a leftover's exact form (``ValueError``
        otherwise), and only a regular file is removed: anything else,
        a link, directory or FIFO, is left as it is, and False returned.
        The removal is not flushed: a power cut that undoes it leaves a
        leftover the next sweep removes. Under ``Filesystem``'s
        precondition only root can put something else at the name between
        the check and the removal, and ``unlink`` follows no link anyway.
        """
        if leftover_of(path.name) is None:
            raise ValueError(f"{path} is not the name of an atomic write's leftover")
        if not stat.S_ISREG(self.fs.fs_lstat(path).st_mode):
            return False
        self.fs.fs_unlink(path)
        return True

    def _beside(self, path, mode, uid, gid):
        """Create a temporary file beside ``path``; return it and its fd."""
        temp, fd = self._temporary(
            path.name,
            lambda temp: self.fs.fs_create(path.with_name(temp), mode, uid, gid),
        )
        return path.with_name(temp), fd

    def _temporary(self, name, create):
        """Have ``create`` make a temporary file for ``name``, given its
        name; return that and what ``create`` returned.

        Each try takes a fresh token, refused (ValueError) unless it has
        the one form; a name already taken (by anything, a link included)
        is never opened, only passed over.
        """
        for _ in range(ATTEMPTS):
            token = self._token()
            if len(token) != TOKEN_LENGTH or not set(token) <= TOKEN_DIGITS:
                raise ValueError(
                    f"a temporary name's token must be {TOKEN_LENGTH} lowercase "
                    f"hexadecimal characters, not {token!r}"
                )
            temp = TEMPORARY.format(name=name, token=token)
            try:
                return temp, create(temp)
            except FileExistsError as error:
                taken = error
        raise taken

    def _fill(self, fd, chunks, path, barrier):
        """Write ``chunks`` to a new file's descriptor, flush it and close
        it; a failed flush is NotFlushed."""
        try:
            for part in chunks:
                self.fs.fs_write(fd, part)
            try:
                self.fs.fs_fsync(fd)
            except OSError as error:
                raise NotFlushed(barrier, path, error, [path]) from error
        except BaseException:
            with contextlib.suppress(OSError):
                self.fs.fs_close(fd)
            raise
        self.fs.fs_close(fd)

    def _chunks(self, reader, chunk, start, limit, what):
        """Yield a file's chunks, checking the limit after every read."""
        while data := self._read(reader, chunk, start, limit, what):
            yield data

    def _read(self, reader, size, start, limit, what):
        """Read up to ``size`` bytes, then check the limit (R-DUR-20): a
        read that ends past it, the last one or a mismatching one
        included, stops the copy or comparison."""
        data = self.fs.fs_read(reader, size)
        self._check(start, limit, what)
        # An interrupt ends the copy here, between chunks (R-PROC-2).
        if self._stop is not None:
            self._stop()
        return data

    def _check(self, start, limit, what):
        """Raise TimedOut if more than ``limit`` seconds have passed."""
        elapsed = self._clock() - start
        if elapsed > limit:
            raise TimedOut(what, limit, elapsed)

    def _discard(self, path):
        """Remove a temporary file after a failure, as well as it can.

        A failure here is not raised: the error that caused the discard is
        the one the run reports.
        """
        with contextlib.suppress(OSError):
            self.fs.fs_unlink(path)


def _component(name):
    """``name``, refused (``ValueError``) unless it is one plain name in a
    directory: not empty, ``.`` or ``..``, and with no ``/`` or NUL, so
    a call relative to a descriptor can never reach outside it."""
    if name in ("", ".", "..") or str(layout.ROOT) in name or "\0" in name:
        raise ValueError(f"{name!r} is not a name in a directory")
    return name


def _unopened(error):
    """Why a walk could not open a component, in words: a link, something
    that is not a directory, nothing there, or the system's error."""
    if error.errno == errno.ELOOP:
        return "is a link, which is never followed"
    if error.errno == errno.ENOTDIR:
        return "is not a directory"
    if error.errno == errno.ENOENT:
        return "does not exist"
    return f"could not be opened ({reason(error)})"


def unopened_file(error):
    """Why a file could not be opened for reading with no link followed,
    in words: ``UNOPENED``'s, or the system's error."""
    return UNOPENED.get(error.errno, f"cannot be opened ({error.strerror})")


def leftover_of(name):
    """The NAME whose atomic write left a file named ``name``, or None if
    ``name`` is not exactly ``.NAME.TOKEN.tmp`` with a token of its one
    form (R-DUR-26)."""
    found = LEFTOVER.fullmatch(name)
    return found and found.group(1)
