"""A fake filesystem for ``durable``, with the spec's power-cut model.

The host-tooling spec's The power-cut model. ``FakeFilesystem`` keeps what
the running system sees apart from what is on the disk:

- each directory has its own ordered list of namespace operations
  (create, mkdir, rename, link, unlink) not yet flushed; a rename between
  two directories is one operation in each. At a power cut each directory
  keeps some in-order prefix of its list (none, some or all), whatever
  the others keep;
- flushing a directory (``fs_flush``) puts every namespace operation in it
  so far on the disk;
- a file's content is on the disk once the file is flushed (``fs_fsync``
  or ``fs_flush``). A file whose content was not flushed comes back as its
  old content (what was last flushed), its new content (the kernel writes
  dirty pages back on its own), cut short, or at its new size with some
  prefix written and the rest zeros (as delayed allocation leaves, all
  zeros included: the size was committed, no data). The prefixes are
  every one at least as long as what must survive (empty included when
  that is nothing), when the new content is at most ``CUT_LIMIT`` bytes
  longer than what must survive; above that, a sample
  (none, 1 byte, half and all but 1 of the rest), since every prefix of a
  large file would multiply the states past what a test can check. What
  must survive is the flushed content, which the new content only
  extends (content changes in place only by appending): that much is on
  the disk already, so no outcome is shorter or zeroed there. Unwritten
  regions read as zeros, never another file's old blocks, as on ext4 with
  ``data=ordered`` (its default) or XFS;
- a file's or directory's owner and mode are on the disk once it is
  flushed; until then a reboot finds those it last flushed, those it was
  given since (the kernel writes the inode back on its own), or the state
  between, the new owner with the old mode, since the adapter sets the
  owner first. A new file is created owned by root with no permissions,
  and a new directory root's 0700, as the adapter makes them; in a setgid
  directory, as Linux does, either takes the directory's group, and a new
  directory the setgid bit too.

``reboots`` returns every state a reboot could find, in every combination
of those choices, each as a new fake whose state is all on the disk; two
states count as one only if their names, contents, metadata and which
names share a file all match.
Every primitive call is one numbered operation (``operations``); a test
can make operation N fail with an ``OSError`` (``failures``) or cut the
power there (``cut_at``): that operation and every later one raise
``PowerCut`` and change nothing. Everything is deterministic.

Lock files (``fs_open_lock``, ``fs_flock``) are files like any other in
the model; their locks are not on the disk, so no reboot keeps one. A
lock belongs to the descriptor that took it, as ``flock``'s belongs to an
open file: two descriptors conflict as two processes would, and a
descriptor's lock goes when it is closed. A lock file's note is written
in place, not appended, so its unflushed content has no outcomes: a
reboot finds what was on the disk. The real ones are on ``/run``, a tmpfs
a reboot empties, and nothing reads a note across a reboot.

Tests set up a tree with ``plant``, ``plant_dir``, ``plant_link`` and
``plant_fifo``, which are not operations and are on the disk at once, and
look at it with ``read``, ``names``, ``stat`` and ``snapshot``. ``place``
makes a new file as another program would (a one-off writing as the
image's user), and ``place_dir`` a directory: not an operation, and not
on the disk until it is flushed.

The walk's primitives (``fs_open_dir`` and the ``…_at`` ones) act through
a directory's descriptor on one name in it, as the real ones do: a
descriptor holds its node, so a name changed after the open does not
change what it reaches. ``fs_tmpfile_at`` makes a node no directory
holds, so no reboot finds it until ``fs_link_open`` names it. Paths
must be absolute. No link is followed: one at the last component is
refused as the primitives refuse it (``fs_lstat`` describes it as
itself), and a path with a link at an earlier component raises
``NotImplementedError``: the tools never build such paths, and the fake
does not model following them.

Everything is on one filesystem, device 0, with ``ROOT_FREE`` bytes
free, until a test mounts another (``mount``): a directory, and all
that is or is later made below it, then has a device number of its own
(``st_dev``) and its own free space, which a reboot keeps. Free space
is a figure a test sets (None in ``space`` for a filesystem that
reports no size, as a tmpfs mounted with none); no write uses any up.
``fs_statvfs`` gives it with root's reserve in ``f_bfree`` alone and
``f_bsize`` not the unit of the counts, so code that reads either gets
a wrong answer in every test. A rename or link across filesystems is
not refused (``EXDEV``).
"""

import errno
import itertools
import math
import os
import stat
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from parishkit.hosttools import durable, layout

# What a new file or directory is, on the disk, until it is flushed.
CREATED = (0, 0, 0)
CREATED_DIR = (0o700, 0, 0)
SETGID = 0o2000

# Each kind of node's file type, as ``lstat`` gives it.
KINDS = {
    "file": stat.S_IFREG,
    "dir": stat.S_IFDIR,
    "link": stat.S_IFLNK,
    "fifo": stat.S_IFIFO,
    "socket": stat.S_IFSOCK,
    "device": stat.S_IFCHR,
}

# New content up to this many bytes comes back cut short at every
# proper, non-empty prefix; longer content at a sample of them.
CUT_LIMIT = 64

# A filesystem's figures (``fs_statvfs``): the bytes free on the root's
# until a test says otherwise, a block's size, how many of them the
# preferred size of a read is, and the free blocks kept for root.
ROOT_FREE = 100 * 1024**3
BLOCK = 4096
READ_BLOCKS = 16
RESERVED = 25600

# The most combinations one ``reboots`` call enumerates (see there).
REBOOT_LIMIT = 50_000


class PowerCut(BaseException):
    """The power went: this operation and every later one never happen.

    A ``BaseException``, so code that handles ``OSError`` (or
    ``Exception``) cannot carry on as if the machine were still running.
    """


# Every node's inode number, distinct across fakes.
INODES = itertools.count(1)


@dataclass(eq=False)
class Node:
    """A file, directory, link or FIFO. ``content`` and ``entries`` are what the
    running system sees; ``synced``, ``disk`` and ``synced_meta`` what is
    on the disk; ``pending`` a directory's unflushed namespace operations,
    each ``(label, effects)``."""

    kind: str
    mode: int = 0
    uid: int = 0
    gid: int = 0
    content: bytes = b""
    synced: bytes = b""
    synced_meta: tuple = CREATED
    entries: dict = field(default_factory=dict)
    disk: dict = field(default_factory=dict)
    pending: list = field(default_factory=list)
    target: str = ""
    # Opened as a lock file: its note is written in place (see reboots).
    lock: bool = False
    # Made with no name (O_TMPFILE): it may be linked while it has none,
    # once; Linux clears the state when it is (``fs_link_open``).
    linkable: bool = False
    # Its inode number, distinct for each node, so no two look the same
    # file to a same-file check; a reboot keeps it.
    inode: int = field(default_factory=lambda: next(INODES))
    # The bytes the disk holds for it (``st_blocks`` times 512): None for
    # its whole content, rounded up to 512; fewer for a sparse file.
    allocated: int | None = None
    # The size a look gives (``st_size``) when a test sets one: a large
    # file's, with no bytes of it made.
    size: int | None = None
    # The filesystem it is on (``st_dev``): its directory's, 0 the root's.
    device: int = 0

    def meta(self):
        return (self.mode, self.uid, self.gid)


def apply(names, effects):
    """Apply one operation's effects to a directory's names, in place."""
    for effect in effects:
        if effect[0] == "drop":
            names.pop(effect[1], None)
        else:
            names[effect[1]] = effect[2]


def absolute(path):
    """``path`` as a PurePosixPath, which must be absolute."""
    path = PurePosixPath(path)
    if not path.is_absolute():
        raise ValueError(f"{path}: the fake takes absolute paths only")
    return path


def error(number, path):
    """An OSError as the operating system raises it for ``path``."""
    return OSError(number, os.strerror(number), str(path))


class Clock:
    """A fake monotonic clock: each reading moves it on by ``step``."""

    def __init__(self, start=100.0, step=0.0):
        self.now = start
        self.step = step

    def __call__(self):
        """Read the clock, then move it on by ``step``."""
        now = self.now
        self.now += self.step
        return now


def token(number):
    """The ``number``th counted token, in durable's one form (16 lowercase
    hexadecimal characters)."""
    return f"{number:016x}"


class Tokens:
    """Temporary-name tokens: the scripted ones first, then counted ones
    (``token(1)``, ``token(2)``, ...)."""

    def __init__(self, *scripted):
        self.scripted = list(scripted)
        self.count = 0

    def __call__(self):
        """The next token: a scripted one while any is left."""
        if self.scripted:
            return self.scripted.pop(0)
        self.count += 1
        return token(self.count)


class FakeFilesystem(durable.Filesystem):
    """An in-memory filesystem with the power-cut model (see above)."""

    def __init__(self):
        self.root = Node("dir", 0o755, synced_meta=(0o755, 0, 0))
        self.operations = []
        self.failures = {}
        self.cut_at = None
        self.cut = False
        self.short = None
        self._handles = {}
        self._next_fd = 3
        # Each lock file's locks: {node: {fd: exclusive}}.
        self.locks = {}
        # Each filesystem's free space: {device: (blocks, a block's size)}.
        self.space = {0: (ROOT_FREE // BLOCK, BLOCK)}

    # The primitives. Each is one operation.

    def fs_create(self, path, mode, uid, gid):
        self._operation("fs_create", path, mode, uid, gid)
        return self._open(self._new(path, Node("file", mode, uid, gid)), "write")

    def fs_write(self, fd, data):
        """Write all of ``data``, as the real adapter does: a byte view
        of it, moved on by what each write took (``short`` bytes at most,
        when a test sets it). A file opened for writing is written at its
        end (durable only ever appends to one); a lock file at the
        descriptor's position, over what is there."""
        view = memoryview(data).cast("B")
        self._operation("fs_write", fd, len(view))
        handle = self._handle(fd)
        if handle[1] not in ("write", "rdwr", "lock"):
            raise error(errno.EBADF, fd)
        node = handle[0]
        while view:
            taken = bytes(view[: self.short])
            if handle[1] == "lock":
                at = handle[2]
                node.content = (
                    node.content[:at] + taken + node.content[at + len(taken) :]
                )
                handle[2] += len(taken)
            else:
                node.content += taken
            view = view[len(taken) :]

    def fs_fsync(self, fd):
        self._operation("fs_fsync", fd)
        self._sync(self._handle(fd)[0])

    def fs_close(self, fd):
        """Close a descriptor; a lock it holds goes with it."""
        self._operation("fs_close", fd)
        node = self._handle(fd)[0]
        del self._handles[fd]
        self.locks.get(node, {}).pop(fd, None)

    def fs_flush(self, path):
        """Flush a file's content, or a directory's namespace operations."""
        self._operation("fs_flush", path)
        node = self._lookup(path)
        if node is None:
            raise error(errno.ENOENT, path)
        if node.kind == "link":
            raise error(errno.ELOOP, path)
        if node.kind == "fifo":
            raise error(errno.EINVAL, path)  # as fsync on one
        self._sync(node)

    def fs_rename(self, old, new):
        """Rename, replacing what is at ``new`` as Linux does (a directory
        only an empty directory). Within one directory it is one operation
        there; between two, one in each."""
        self._operation("fs_rename", old, new)
        source, old_name = self._parent(old)
        node = source.entries.get(old_name)
        if node is None:
            raise error(errno.ENOENT, old)
        target, new_name = self._parent(new)
        there = target.entries.get(new_name)
        if there is node:
            return
        if node.kind == "dir" and absolute(new).is_relative_to(absolute(old)):
            raise error(errno.EINVAL, new)
        if there is not None:
            if node.kind == "dir" and there.kind != "dir":
                raise error(errno.ENOTDIR, new)
            if node.kind != "dir" and there.kind == "dir":
                raise error(errno.EISDIR, new)
            if there.kind == "dir" and there.entries:
                raise error(errno.ENOTEMPTY, new)
        del source.entries[old_name]
        target.entries[new_name] = node
        if source is target:
            source.pending.append(
                (
                    f"rename {old_name} {new_name}",
                    (("drop", old_name), ("set", new_name, node)),
                )
            )
        else:
            source.pending.append((f"rename {old_name} out", (("drop", old_name),)))
            target.pending.append((f"rename {new_name} in", (("set", new_name, node),)))

    def fs_link(self, old, new):
        """Give a file a second name, which must not exist."""
        self._operation("fs_link", old, new)
        node = self._lookup(old)
        if node is None:
            raise error(errno.ENOENT, old)
        if node.kind == "dir":
            raise error(errno.EPERM, old)
        parent, name = self._parent(new)
        if name in parent.entries:
            raise error(errno.EEXIST, new)
        parent.entries[name] = node
        parent.pending.append((f"link {name}", (("set", name, node),)))

    def fs_unlink(self, path):
        """Remove a name (not a directory's)."""
        self._operation("fs_unlink", path)
        parent, name = self._parent(path)
        node = parent.entries.get(name)
        if node is None:
            raise error(errno.ENOENT, path)
        if node.kind == "dir":
            raise error(errno.EISDIR, path)
        del parent.entries[name]
        parent.pending.append((f"unlink {name}", (("drop", name),)))

    def fs_mkdir(self, path, mode, uid, gid):
        self._operation("fs_mkdir", path, mode, uid, gid)
        self._new(path, Node("dir", mode, uid, gid))

    def fs_open_read(self, path):
        """Open a regular file for reading."""
        self._operation("fs_open_read", path)
        node = self._lookup(path)
        if node is None:
            raise error(errno.ENOENT, path)
        if node.kind == "link":
            raise error(errno.ELOOP, path)
        if node.kind != "file":
            raise error(durable.NOT_REGULAR, path)
        return self._open(node, "read", str(path))

    def fs_read(self, fd, size):
        """Read from a descriptor's position, moving it on."""
        self._operation("fs_read", fd, size)
        handle = self._handle(fd)
        if handle[1] not in ("read", "rdwr", "lock"):
            raise error(errno.EBADF, fd)
        data = handle[0].content[handle[2] : handle[2] + size]
        handle[2] += len(data)
        return data

    def fs_open_lock(self, path, mode, uid, gid):
        """Open a lock file, creating it if absent; check what is there."""
        self._operation("fs_open_lock", path, mode, uid, gid)
        parent, name = self._parent(path)
        node = parent.entries.get(name)
        if node is None:
            node = self._new(path, Node("file"))
            node.mode, node.uid, node.gid = mode, uid, gid
        if node.kind == "link":
            raise error(errno.ELOOP, path)
        if node.kind == "dir":
            raise error(errno.EISDIR, path)  # opened read-write
        if node.kind != "file":
            raise error(durable.NOT_REGULAR, path)  # opened, then checked
        if self._link_count(node) != 1:
            raise error(durable.HARD_LINKED, path)
        if node.meta() == (0, uid, gid):
            node.mode = mode  # another run's, half made: finished
        if node.meta() != (mode, uid, gid):
            raise error(durable.NOT_ITS_OWN, path)
        node.lock = True
        return self._open(node, "lock")

    def fs_flock(self, fd, exclusive):
        """Lock a lock file's descriptor, never waiting: ``EWOULDBLOCK`` if
        another descriptor holds a lock that conflicts.

        As Linux's ``flock``, a conversion (shared to exclusive, or back)
        is not atomic: the descriptor's old lock goes first, so a
        conversion that fails leaves it with no lock at all. (Asking again
        for the lock it holds can't fail, so dropping that first changes
        nothing.) ``locks`` never converts one: each take opens the file
        anew.
        """
        self._operation("fs_flock", fd, exclusive)
        node = self._handle(fd, "lock")[0]
        held = self.locks.setdefault(node, {})
        held.pop(fd, None)
        others = list(held.values())
        if others and (exclusive or any(others)):
            raise error(errno.EWOULDBLOCK, fd)
        held[fd] = exclusive

    def fs_list(self, path):
        """The names in a directory, as the running system sees it."""
        self._operation("fs_list", path)
        node = self._lookup(path)
        if node is None:
            raise error(errno.ENOENT, path)
        if node.kind == "link":
            raise error(errno.ELOOP, path)
        if node.kind != "dir":
            raise error(errno.ENOTDIR, path)
        return list(node.entries)

    def fs_lstat(self, path):
        """What is at ``path``, as ``os.lstat`` describes it: its kind and
        mode, owner, link count and size (an ``os.stat_result``)."""
        self._operation("fs_lstat", path)
        node = self._lookup(path)
        if node is None:
            raise error(errno.ENOENT, path)
        return self._described(node)

    def _described(self, node):
        """A node as ``lstat`` and ``fstat`` describe it: its kind and
        mode, inode, device, owner, link count, size and blocks
        (``allocated``)."""
        size = len(node.target if node.kind == "link" else node.content)
        size = size if node.size is None else node.size
        mode = KINDS[node.kind] | node.mode
        links = self._link_count(node) if node.kind == "file" else 1
        allocated = size if node.allocated is None else node.allocated
        return os.stat_result(
            (mode, node.inode, node.device, links, node.uid, node.gid, size, 0, 0, 0),
            {"st_blocks": -(-allocated // 512)},
        )

    # The walk's primitives: through a directory's descriptor, one name.

    def fs_open_dir(self, at, name):
        """Open ``/`` (``at`` None) or the directory ``name`` in the one
        open at ``at``, no link followed."""
        self._operation("fs_open_dir", at, name)
        if at is None:
            if name != str(layout.ROOT):
                raise ValueError(f"a walk starts at {layout.ROOT}, not {name!r}")
            return self._open(self.root, "dir", name)
        node = self._dir(at).entries.get(name)
        if node is None:
            raise error(errno.ENOENT, name)
        if node.kind == "link":
            raise error(errno.ELOOP, name)
        if node.kind != "dir":
            raise error(errno.ENOTDIR, name)
        return self._open(node, "dir", self._joined(at, name))

    def fs_fstat(self, fd):
        """What an open descriptor is."""
        self._operation("fs_fstat", fd)
        return self._described(self._handle(fd)[0])

    def fs_mkdir_at(self, at, name, mode, uid, gid):
        """Make a directory in the one open at ``at``; open it."""
        self._operation("fs_mkdir_at", at, name, mode, uid, gid)
        node = self._add(self._dir(at), name, Node("dir", mode, uid, gid), name)
        return self._open(node, "dir", self._joined(at, name))

    def fs_mkdir_plain_at(self, at, name, mode):
        """Make a directory in the one open at ``at`` as ``mkdirat`` does
        for root, and nothing more: root's, at ``mode`` (the fake has no
        umask), or in a setgid directory with its group and the setgid
        bit."""
        self._operation("fs_mkdir_plain_at", at, name, mode)
        parent = self._dir(at)
        node = Node("dir", mode, 0, 0)
        if parent.mode & SETGID:
            node.gid, node.mode = parent.gid, mode | SETGID
        self._add(parent, name, node, name)

    def fs_append_at(self, at, name, mode, uid, gid):
        """Open a file in the directory open at ``at`` for appending,
        creating it with its meta if absent; an existing one's meta is
        left as it is."""
        self._operation("fs_append_at", at, name, mode, uid, gid)
        parent = self._dir(at)
        node = parent.entries.get(name)
        if node is None:
            node = self._add(parent, name, Node("file", mode, uid, gid), name)
        elif node.kind == "link":
            raise error(errno.ELOOP, name)
        elif node.kind == "dir":
            raise error(errno.EISDIR, name)
        elif node.kind == "fifo":
            # The real open (write-only, non-blocking) fails first: nothing
            # in the fake ever reads a FIFO.
            raise error(errno.ENXIO, name)
        elif self._link_count(node) != 1:
            raise error(durable.HARD_LINKED, name)
        return self._open(node, "write")

    def fs_open_read_at(self, at, name):
        """Open a regular file in the directory open at ``at``."""
        self._operation("fs_open_read_at", at, name)
        node = self._dir(at).entries.get(name)
        if node is None:
            raise error(errno.ENOENT, name)
        if node.kind == "link":
            raise error(errno.ELOOP, name)
        if node.kind != "file":
            raise error(durable.NOT_REGULAR, name)
        return self._open(node, "read", self._joined(at, name))

    def fs_tmpfile_at(self, at, mode, uid, gid):
        """Make a file with no name (``O_TMPFILE``) beside the directory
        open at ``at``, read-write, with its owner and mode. Reachable by
        no name, no reboot finds it until it is linked."""
        self._operation("fs_tmpfile_at", at, mode, uid, gid)
        device = self._dir(at).device
        node = Node("file", mode, uid, gid, linkable=True, device=device)
        return self._open(node, "rdwr")

    def fs_create_at(self, at, name, mode, uid, gid):
        """Create a new file, read-write, in the directory open at
        ``at``; anything at ``name`` raises ``FileExistsError``."""
        self._operation("fs_create_at", at, name, mode, uid, gid)
        node = self._add(self._dir(at), name, Node("file", mode, uid, gid), name)
        return self._open(node, "rdwr")

    def fs_pread(self, fd, size, offset):
        """Read from ``offset`` of a file open for reading, its position
        unchanged."""
        self._operation("fs_pread", fd, size, offset)
        handle = self._handle(fd)
        if handle[1] not in ("read", "rdwr", "lock"):
            raise error(errno.EBADF, fd)
        return handle[0].content[offset : offset + size]

    def fs_link_open(self, fd, to_at, to_name):
        """Give the file open at ``fd`` (its node, whatever names reach
        now) a new name in an open directory; as Linux, a file whose last
        name was removed cannot get one (``ENOENT``), while one made with
        none (``fs_tmpfile_at``) can, once."""
        self._operation("fs_link_open", fd, to_at, to_name)
        node = self._handle(fd)[0]
        if node.kind == "dir":
            raise error(errno.EPERM, to_name)
        if self._link_count(node) == 0 and not node.linkable:
            raise error(errno.ENOENT, to_name)
        target = self._dir(to_at)
        if to_name in target.entries:
            raise error(errno.EEXIST, to_name)
        node.linkable = False
        target.entries[to_name] = node
        target.pending.append((f"link {to_name}", (("set", to_name, node),)))

    def fs_stat_at(self, at, name):
        """What a name in an open directory is, no link followed."""
        self._operation("fs_stat_at", at, name)
        node = self._dir(at).entries.get(name)
        if node is None:
            raise error(errno.ENOENT, name)
        return self._described(node)

    def fs_statvfs(self, fd):
        """The figures of the filesystem an open descriptor is on: its
        free space as ``mount`` set it, root's reserve in ``f_bfree``
        alone, and ``f_bsize`` not the unit of the counts."""
        self._operation("fs_statvfs", fd)
        free, block = self.space[self._handle(fd)[0].device]
        if free is None:
            # A tmpfs with no size (a test sets ``space`` so): no counts.
            return os.statvfs_result((block * READ_BLOCKS, block, *[0] * 7, 255))
        return os.statvfs_result(
            (block * READ_BLOCKS, block, 2 * (free + RESERVED), free + RESERVED)
            + (free, 0, 0, 0, 0, 255)
        )

    def fs_unlink_at(self, at, name):
        """Remove a name (not a directory's) from an open directory."""
        self._operation("fs_unlink_at", at, name)
        parent = self._dir(at)
        node = parent.entries.get(name)
        if node is None:
            raise error(errno.ENOENT, name)
        if node.kind == "dir":
            raise error(errno.EISDIR, name)
        del parent.entries[name]
        parent.pending.append((f"unlink {name}", (("drop", name),)))

    def fs_rmdir_at(self, at, name):
        """Remove an empty directory from an open directory."""
        self._operation("fs_rmdir_at", at, name)
        parent = self._dir(at)
        node = parent.entries.get(name)
        if node is None:
            raise error(errno.ENOENT, name)
        if node.kind != "dir":
            raise error(errno.ENOTDIR, name)
        if node.entries:
            raise error(errno.ENOTEMPTY, name)
        del parent.entries[name]
        parent.pending.append((f"rmdir {name}", (("drop", name),)))

    def fs_rename_at(self, at, old, new):
        """Rename a name in an open directory to another there, replacing
        what is at ``new`` as Linux does (a directory only an empty one);
        one operation there."""
        self._operation("fs_rename_at", at, old, new)
        parent = self._dir(at)
        node = parent.entries.get(old)
        if node is None:
            raise error(errno.ENOENT, old)
        there = parent.entries.get(new)
        if there is node:
            return
        if there is not None:
            if node.kind == "dir" and there.kind != "dir":
                raise error(errno.ENOTDIR, new)
            if node.kind != "dir" and there.kind == "dir":
                raise error(errno.EISDIR, new)
            if there.kind == "dir" and there.entries:
                raise error(errno.ENOTEMPTY, new)
        del parent.entries[old]
        parent.entries[new] = node
        effects = (("drop", old), ("set", new, node))
        parent.pending.append((f"rename {old} {new}", effects))

    def fs_list_dir(self, fd):
        """The names in an open directory."""
        self._operation("fs_list_dir", fd)
        return list(self._dir(fd).entries)

    def _dir(self, fd):
        """The directory open at ``fd`` (EBADF unless one is)."""
        return self._handle(fd, "dir")[0]

    # The power-cut model.

    def reboots(self):
        """Every state a reboot could find now, each a new fake.

        One for each combination of a prefix kept per directory and an
        outcome per unflushed file, states that come out the same counted
        once.

        The combinations are a product, one factor per unflushed thing (a
        directory's operations, a file's content, an owner and mode), so
        each thing left unflushed multiplies them. Past ``REBOOT_LIMIT``
        combinations this fails at once, naming the limit and the factors,
        instead of enumerating them. The limit is there because a flush the
        code under test loses (a mutant, or a real bug) can leave a whole
        tree unflushed. #2225's mutant X19 (DIR not flushed after the
        backup's working directory is removed) left that directory, its
        two operations, its owner and mode and the image's user's copy (56
        outcomes) reachable, so each reboot after a backup went from 1,152
        combinations to 774,144 (x 672), about 37 s each at some 21,000 a
        second. Six tests made such a call; the five before the one that
        catches the mutant each passed, slowly, so it ran past its 180 s
        limit. Apart from the limit's own test, the most any test reaches
        is 6,048 (the backup's power-cut sweep, measured 2026-12-09), so
        50,000 leaves room, and enumerating that many takes some 2.5 s
        (X19 now fails at once). A test that needs more
        should leave less unflushed (``plant`` what it does not test)
        rather than raise the limit.
        """
        nodes = self._nodes()
        dirs = [node for node in nodes if node.kind == "dir" and node.pending]
        files = [
            n
            for n in nodes
            if n.kind == "file" and n.content != n.synced and not n.lock
        ]
        metas = [node for node in nodes if node.meta() != node.synced_meta]
        choices = [self._outcomes(f) for f in files] + [self._metas(m) for m in metas]
        factors = [len(d.pending) + 1 for d in dirs] + [len(c) for c in choices]
        combinations = math.prod(factors)
        assert combinations <= REBOOT_LIMIT, (
            f"reboots: {combinations:,} combinations exceed REBOOT_LIMIT "
            f"({REBOOT_LIMIT:,}), so a flush is missing or the test leaves too "
            "much unflushed; the factors (each directory's operations + 1, "
            f"then each file's outcomes, then each owner and mode's): {factors}"
        )
        found = {}
        for kept in itertools.product(*(range(len(d.pending) + 1) for d in dirs)):
            for chosen in itertools.product(*choices):
                rebooted = self._rebuilt(
                    dict(zip(dirs, kept, strict=True)),
                    dict(zip(files, chosen[: len(files)], strict=True)),
                    dict(zip(metas, chosen[len(files) :], strict=True)),
                )
                found.setdefault(rebooted.snapshot(), rebooted)
        return list(found.values())

    def killed(self):
        """What the next run finds once this one is killed: everything the
        kernel holds, flushed or not, with no descriptor or lock carried
        over; a fake of this one's kind, as a reboot that kept it all."""
        nodes = self._nodes()
        kept = {node: len(node.pending) for node in nodes if node.kind == "dir"}
        chosen = {node: node.content for node in nodes if node.kind == "file"}
        return self._rebuilt(kept, chosen, {node: node.meta() for node in nodes})

    def _outcomes(self, node):
        """What an unflushed file may come back as: its old content, its
        new content, cut short, or a prefix and then zeros to the new size
        (see the module's docstring)."""
        old, new = node.synced, node.content
        # Content changes in place only by appending (a new file starts
        # empty), so what was flushed is a prefix, and it stays whole.
        assert new.startswith(old), "content changed other than by appending"
        floor = len(old)
        rest = len(new) - floor
        if rest <= CUT_LIMIT:
            cuts = range(floor, len(new))
        else:
            cuts = (floor, floor + 1, floor + rest // 2, len(new) - 1)
        outcomes = [old, new]
        for cut in cuts:
            outcomes += [new[:cut], new[:cut] + bytes(len(new) - cut)]
        return list(dict.fromkeys(outcomes))

    def _metas(self, node):
        """What an unflushed owner and mode may come back as: the old, the
        new, or the new owner with the old mode."""
        old, new = node.synced_meta, node.meta()
        return list(dict.fromkeys([old, (old[0], *new[1:]), new]))

    def _rebuilt(self, kept, chosen, metas):
        """A new fake holding one state a reboot could find."""
        rebooted = self._booted()
        copies = {}

        def build(node):
            if node in copies:
                return copies[node]
            meta = metas.get(node, node.synced_meta)
            copy = Node(
                node.kind, *meta, synced_meta=meta, target=node.target, inode=node.inode
            )
            copy.device = node.device
            copies[node] = copy
            copy.content = copy.synced = chosen.get(node, node.synced)
            names = dict(node.disk)
            for _, effects in node.pending[: kept.get(node, 0)]:
                apply(names, effects)
            copy.entries = {name: build(child) for name, child in names.items()}
            copy.disk = dict(copy.entries)
            return copy

        rebooted.root = build(self.root)
        rebooted.space = dict(self.space)
        return rebooted

    def _booted(self):
        """A fresh fake for a reboot to fill: of this one's own kind, so a
        FakeHost reboots into a FakeHost, which may carry more over."""
        return type(self)()

    def _nodes(self):
        """Every node the running state, the disk or an unflushed
        operation reaches, in a fixed order."""
        seen = {}
        queue = [self.root]
        while queue:
            node = queue.pop(0)
            if node in seen:
                continue
            seen[node] = None
            children = [*node.entries.values(), *node.disk.values()]
            for _, effects in node.pending:
                children += [effect[2] for effect in effects if effect[0] == "set"]
            queue += children
        return list(seen)

    def _sync(self, node):
        """Put a node's content, namespace operations and meta on the disk."""
        node.synced = node.content
        for _, effects in node.pending:
            apply(node.disk, effects)
        node.pending.clear()
        node.synced_meta = node.meta()

    # Bookkeeping.

    def _operation(self, name, *args):
        """Count one operation, failing it or cutting the power as set."""
        index = len(self.operations)
        self.operations.append((name, *args))
        if self.cut or index == self.cut_at:
            self.cut = True
            raise PowerCut(f"the power was cut at operation {index} ({name})")
        if index in self.failures:
            raise self.failures[index]

    def operation_names(self):
        """The names of the operations tried, in order."""
        return [operation[0] for operation in self.operations]

    def _new(self, path, node):
        """Put a new node at ``path`` (which must not exist), unflushed
        (``_add``)."""
        parent, name = self._parent(path)
        return self._add(parent, name, node, path)

    def _add(self, parent, name, node, path):
        """Put a new node in ``parent`` as ``name`` (which must not exist),
        unflushed, and as it was created on the disk until it is flushed:
        root's, with no permissions (a directory 0700), or in a setgid
        directory with the directory's group (a directory with the setgid
        bit too)."""
        if name in parent.entries:
            raise error(errno.EEXIST, path)
        mode, uid, gid = CREATED_DIR if node.kind == "dir" else CREATED
        if parent.mode & SETGID:
            gid = parent.gid
            mode |= SETGID if node.kind == "dir" else 0
        node.synced_meta = (mode, uid, gid)
        node.device = parent.device
        parent.entries[name] = node
        parent.pending.append((f"create {name}", (("set", name, node),)))
        return node

    def _open(self, node, how, path=None):
        """Give ``node`` a new descriptor, open for ``how``: its handle is
        the node, ``how``, its position and the path it was opened by
        (a directory's, and a file opened for reading, by its path or
        through a directory's descriptor, for a call run through it;
        else None)."""
        fd = self._next_fd
        self._next_fd += 1
        self._handles[fd] = [node, how, 0, path]
        return fd

    def _joined(self, at, name):
        """The path of ``name`` in the directory open at ``at``, as it was
        opened (None if that is not known)."""
        base = self._handle(at)[3]
        return None if base is None else str(PurePosixPath(base) / name)

    def _handle(self, fd, how=None):
        """The open file behind ``fd`` (EBADF unless open, and for ``how``
        when given)."""
        handle = self._handles.get(fd)
        if handle is None or how not in (None, handle[1]):
            raise error(errno.EBADF, fd)
        return handle

    def _lookup(self, path):
        """The node at ``path``, its last component not followed, or None."""
        if len(absolute(path).parts) == 1:  # the root
            return self.root
        parent, name = self._parent(path, missing_ok=True)
        return None if parent is None else parent.entries.get(name)

    def _link_count(self, node):
        """How many names the running system gives a file (its link count)."""
        return sum(
            child is node
            for directory in self._nodes()
            for child in directory.entries.values()
        )

    def _parent(self, path, missing_ok=False):
        """The directory holding ``path``, and the last component's name.

        A link at an earlier component is refused (see the module's
        docstring), never treated as absent; with ``missing_ok``, a missing
        one gives ``(None, None)``, but one that is not a directory still
        raises ``ENOTDIR``.
        """
        parts = absolute(path).parts
        node = self.root
        for part in parts[1:-1]:
            node = node.entries.get(part)
            if node is not None and node.kind == "link":
                raise NotImplementedError(f"{path}: the fake follows no link ({part})")
            if node is None and missing_ok:
                return None, None
            if node is None or node.kind != "dir":
                # As the system: what is not a directory is never "missing".
                raise error(errno.ENOENT if node is None else errno.ENOTDIR, path)
        return node, parts[-1]

    # Setting up and looking, for tests: not operations, and on the disk.

    def plant_dir(self, path, mode=0o755, uid=0, gid=0):
        """Make a directory and any missing parents, all on the disk."""
        node = self.root
        for part in absolute(path).parts[1:]:
            if part not in node.entries:
                child = Node("dir", mode, uid, gid, synced_meta=(mode, uid, gid))
                child.device = node.device
                node.entries[part] = node.disk[part] = child
            node = node.entries[part]
        return node

    def mount(self, path, free, block=BLOCK):
        """Make the directory ``path`` (planted if it is not there) and
        all below it (what the disk or an unflushed operation still
        holds there too, as ``_nodes`` finds it) a filesystem of its
        own, with ``free`` bytes free, a whole number of its blocks of
        ``block`` bytes; return its device number. One mounted inside
        it earlier becomes part of it, so a test mounts the outer one
        first."""
        assert free % block == 0, f"{free} bytes are not whole {block}-byte blocks"
        device = max(self.space) + 1
        self.space[device] = (free // block, block)
        seen, below = set(), [self.plant_dir(path)]
        while below:
            node = below.pop()
            if node in seen:
                continue
            seen.add(node)
            node.device = device
            below += [*node.entries.values(), *node.disk.values()]
            for _, effects in node.pending:
                below += [effect[2] for effect in effects if effect[0] == "set"]
        return device

    def _planted(self, path, node):
        """Put ``node`` at ``path``, on the disk, on its directory's
        filesystem."""
        parent = self.plant_dir(path.parent)
        node.device = parent.device
        parent.entries[path.name] = parent.disk[path.name] = node

    def plant(self, path, content=b"", mode=0o600, uid=0, gid=0):
        """Put a file there, all on the disk."""
        path = PurePosixPath(path)
        node = Node("file", mode, uid, gid, content, content, (mode, uid, gid))
        self._planted(path, node)

    def plant_link(self, path, target):
        """Put a symbolic link there, on the disk."""
        path = PurePosixPath(path)
        node = Node("link", 0o777, synced_meta=(0o777, 0, 0), target=str(target))
        self._planted(path, node)

    def plant_fifo(self, path, mode=0o600, uid=0, gid=0, kind="fifo"):
        """Put a FIFO there, on the disk: something that is neither a file,
        a directory nor a link (or, for ``lstat`` alone, another ``kind``
        of such a thing: a ``socket`` or a ``device``)."""
        path = PurePosixPath(path)
        node = Node(kind, mode, uid, gid, synced_meta=(mode, uid, gid))
        self._planted(path, node)

    def place(
        self, path, content=b"", mode=0o600, uid=0, gid=0, truncate=False, fresh=False
    ):
        """Make a new file as another program would (a one-off, as the
        image's user): not an operation, and neither its name nor its
        content on the disk until a flush puts them there. Its owner and
        mode are its own from the start: the kernel sets them as it
        creates the file (``open`` with ``O_CREAT``), unlike root's
        adapter, which sets them after. With ``truncate``, a regular
        file already there is written over in place instead, its owner
        and mode kept (``O_TRUNC``, as curl's ``-o`` opens it). With
        ``fresh``, whatever is at the name is unlinked first, so the new
        file is another one (a program that does not write in place)."""
        if fresh and self._lookup(path) is not None:
            parent, name = self._parent(path)
            del parent.entries[name]
            parent.pending.append((f"unlink {name}", (("drop", name),)))
        found = self._lookup(path) if truncate else None
        if found is not None and found.kind == "file":
            found.content = content
            return
        self._new(path, Node("file", mode, uid, gid, content)).synced_meta = (
            mode,
            uid,
            gid,
        )

    def place_dir(self, path, mode=0o700, uid=0, gid=0):
        """Make a directory as another program would (cosign its cache),
        as ``place`` makes a file: not an operation, not on the disk
        until a flush puts it there, its owner and mode its own."""
        self._new(path, Node("dir", mode, uid, gid)).synced_meta = (mode, uid, gid)

    def grow(self, path, data):
        """Append to a file as some other program would: no operation."""
        self._lookup(path).content += data

    def read(self, path):
        """A file's content as the running system sees it, or None."""
        node = self._lookup(path)
        if node is None:
            return None
        assert node.kind == "file", f"{path} is a {node.kind}"
        return node.content

    def names(self, path):
        """The sorted names in a directory."""
        return sorted(self._lookup(path).entries)

    def stat(self, path):
        """(kind, mode, uid, gid) of what is at ``path``, or None."""
        node = self._lookup(path)
        return None if node is None else (node.kind, *node.meta())

    def snapshot(self):
        """The whole tree as the running system sees it, comparable.

        Files are numbered in the order a sorted walk first meets them,
        so the form also says which names share a file (a hard link).
        """
        numbers = {}

        def shape(node):
            if node.kind == "dir":
                inside = tuple(
                    (n, shape(node.entries[n])) for n in sorted(node.entries)
                )
                return ("dir", *node.meta(), inside)
            if node.kind == "link":
                return ("link", node.target)
            if node.kind in ("fifo", "socket", "device"):
                return (node.kind, *node.meta())
            number = numbers.setdefault(node, len(numbers))
            return ("file", *node.meta(), node.content, number)

        return shape(self.root)
