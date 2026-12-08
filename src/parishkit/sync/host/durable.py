"""Atomic writes, named flushes and publishing, over the host's filesystem.

The host-tooling spec's Durability: this module is pure logic over the
filesystem primitives of ``Filesystem`` below (each named ``fs_…``). The
real ones are the host's filesystem adapter (``host``), which only each
tool's entry point builds; the tests use a fake whose power-cut model
(``tests/sync/host/fakefs.py``) shows what a reboot could find after any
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
  such leftovers (R-DUR-26).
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
  followed, never a file with another name; ``output.Output`` writes its
  lines through it.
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
- **The leftovers of atomic writes** (R-DUR-26): ``leftovers`` finds, by
  exact name, the ``.NAME.TOKEN.tmp`` files beside a name, and
  ``remove_leftover`` removes one only if its name has that form and it
  is a regular file, no link followed. ``state.sweep`` uses them over
  ``paths``' table.
"""

import contextlib
import errno
import re
import stat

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


class Filesystem:
    """The filesystem primitives durable works over.

    Paths are ``PurePosixPath`` objects; descriptors are whatever
    ``fs_create``, ``fs_append`` and ``fs_open_read`` return. Each raises
    ``OSError`` as the operating system would. No primitive follows a link
    at the last component of a path, but one at an earlier component is
    followed, so every primitive rests on a precondition: every ancestor
    of a path is root's and not writable by others. A path under a
    directory the image's user can write (R-OTH-11) is reached by walking
    from a trusted directory one component at a time, with ``dir_fd`` and
    ``O_NOFOLLOW | O_DIRECTORY`` at each (task 6.2), never through these
    primitives as they are. The same precondition keeps the install log's
    link-count check from being raced: only root can remove the log's
    other name between the open and the check.
    """

    def fs_create(self, path, mode, uid, gid):
        """Create a new regular file for writing and return its descriptor.

        It is created exclusively (anything already at ``path``, a link
        included, raises ``FileExistsError``), and its owner and mode are
        set before any content is written.
        """
        raise NotImplementedError

    def fs_append(self, path, mode, uid, gid):
        """Open a regular file for appending, creating it if absent.

        A link raises ``OSError`` (``ELOOP``), a directory ``EISDIR``,
        another file that is not a regular one ``NOT_REGULAR`` (a FIFO
        no one reads fails to open first: ``ENXIO``) and a file with more
        than one name ``HARD_LINKED``. Its owner and mode are set
        to those given; a file this call created is removed if that fails.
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

    def close(self):
        """Close the log."""
        self._fs.fs_close(self._fd)


class Durable:
    """Durable writes over an injected ``Filesystem``.

    ``token`` returns a fresh random string for each temporary name;
    ``clock`` returns monotonic seconds, for bounded copies.
    """

    def __init__(self, fs, token, clock):
        self.fs = fs
        self._token = token
        self._clock = clock

    def write(self, path, data, mode=PRIVATE, uid=ROOT, gid=ROOT):
        """Replace ``path``'s content with ``data`` atomically (R-DUR-1).

        Until the rename the name holds its old content (or nothing); after
        it, the new content, already flushed; the directory is flushed
        last, so once this returns a power cut keeps the new content.
        """
        if not isinstance(data, bytes | bytearray | memoryview):
            raise TypeError(f"{path}: content must be bytes, not {type(data).__name__}")
        # As bytes, here: a view that is not contiguous is refused
        # (TypeError) before anything is made on the disk.
        data = memoryview(data).cast("B")
        temp, fd = self._beside(path, mode, uid, gid)
        try:
            self._fill(fd, [data], temp, f"the new content of {path}")
            self.fs.fs_rename(temp, path)
        except BaseException:
            self._discard(temp)
            raise
        self.flush(f"the new content of {path}", [path.parent])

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

    def open_log(self, path):
        """Open the install log for appending: root's 0600, no link followed."""
        return Log(self.fs, self.fs.fs_append(path, PRIVATE, ROOT, ROOT))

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

    def copy_bounded(self, source, target, limit, what, chunk=CHUNK):
        """Copy ``source`` into ``target``, a new file, within ``limit``.

        ``target`` is created exclusively, root's 0600, filled in chunks
        with the clock checked after each one, and flushed; renaming it
        and flushing its directory is the caller's transaction. On any
        failure, the limit included, ``target`` is removed.
        """
        start = self._clock()
        reader = self.fs.fs_open_read(source)
        try:
            fd = self.fs.fs_create(target, PRIVATE, ROOT, ROOT)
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
            data = b""
            # One byte past the limit is enough to know it is too large.
            while len(data) <= limit and (
                more := self.fs.fs_read(reader, limit + 1 - len(data))
            ):
                data += more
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

    def leftovers(self, path):
        """The leftovers a power cut mid-write of ``path`` may have left
        beside it (R-DUR-26): every name in its directory of the exact form
        ``.NAME.TOKEN.tmp``, NAME being ``path``'s, sorted. A missing
        directory has none; a link where it should be raises ``ELOOP``."""
        try:
            names = self.entries(path.parent)
        except FileNotFoundError:
            return []
        return [path.parent / n for n in names if leftover_of(n) == path.name]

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
        """Create a temporary file beside ``path``; return it and its fd.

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
            temp = path.with_name(TEMPORARY.format(name=path.name, token=token))
            try:
                return temp, self.fs.fs_create(temp, mode, uid, gid)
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


def leftover_of(name):
    """The NAME whose atomic write left a file named ``name``, or None if
    ``name`` is not exactly ``.NAME.TOKEN.tmp`` with a token of its one
    form (R-DUR-26)."""
    found = LEFTOVER.fullmatch(name)
    return found and found.group(1)
