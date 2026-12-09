"""The backup's walk, working directory and publishing on a real disk
(tier P).

``durable.Durable.open_trusted`` over ``host.Disk`` against real
directories under a scratch directory made in ``/`` (root's, 0755), since
``/tmp`` is sticky and world-writable and so is refused, as it should be:

- a chain of root's 0755 directories is walked, and its descriptor is
  that directory;
- a link at any component, ``/``'s child included, is refused, never
  followed, and so is a component replaced by a link in the middle of the
  walk; one replaced after it was opened leaves the walk on the directory
  it checked;
- a file, a FIFO or a missing name is refused, and so is a component
  writable by its group or others, a sticky world-writable one and one
  that is not root's;
- the descriptor-relative primitives give what they make the owner and
  mode asked for, never follow a link and never replace a name; a link
  is of the open file itself (through ``/proc/self/fd``), whatever its
  old name reaches now, and a name is looked at as itself;
- root's own file (the PM's decision of 2026-12-08): ``O_TMPFILE`` makes
  one with no name, root's 0600, that a link names once; where it cannot
  be used, one at a name root chose, made exclusively;
- ``backup.Backup`` makes the image's user's 0700 working directory and
  publishes root's copy of a real SQLite file as root's 0600 with one
  name, a different inode from the image's user's; a process of the
  image's user that held that file open for writing (and mapped shared)
  from before root read it, as a container's process does through its
  bind mount, cannot change what is published; a copy that is a link or
  a hard link is refused without touching its target, and a copy whose
  name is swapped after it was opened is still what is copied;
- and the reason DIR must be root's (the PM's decision of 2026-12-08): a
  process of the image's user on the host cannot reach the copy through
  DIR at all (root's 0700, B1), nor, even where DIR's mode let it pass
  (0711), rename the working directory out of it (so Podman's later
  lookup of the mount's source by path finds the directory checked),
  while in a sticky world-writable directory it can;
- DIR a dedicated backup directory (B1 of the independent review): a
  real one with a mode its group may use, or holding another file, is
  refused before anything is made in it, through its descriptor; one
  holding earlier backups is used;
- hold mode's check of a working directory (S1): a real one of the image's
  user's, 0700, in a dedicated DIR passes, and one with another owner or
  mode, or a link at its name or above it, is refused.

It changes owners and starts a child that drops to the image's user, so
it runs as root, as its CI job's container does.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import errno  # noqa: E402
import itertools  # noqa: E402
import mmap  # noqa: E402
import os  # noqa: E402
import select  # noqa: E402
import shutil  # noqa: E402
import sqlite3  # noqa: E402
import stat  # noqa: E402
import tempfile  # noqa: E402
from contextlib import closing  # noqa: E402
from pathlib import Path, PurePosixPath  # noqa: E402

import pytest  # noqa: E402

from parishkit.sync.host import backup, durable, oneoff  # noqa: E402
from parishkit.sync.host.host import Disk  # noqa: E402

from .test_syscalls import read, tool  # noqa: E402

USER = backup.IMAGE_USER
ONE_OFF = oneoff.name(4321, "0123456789abcdef")
STAMP = "20261208T120000Z"
IMAGE = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "b" * 64


@pytest.fixture
def trusted():
    """A scratch directory in ``/``, root's and 0755, removed afterwards.

    ``tmp_path`` will not do: it is under ``/tmp``, which the walk refuses
    (sticky, world-writable). ``/`` itself must be root's and not writable
    by others, as it is in the tier P job's container.
    """
    assert os.geteuid() == 0, "tier P runs as root, as its CI job's container does"
    found = os.stat("/")
    assert (found.st_uid, found.st_mode & 0o022) == (0, 0), "/ must be trusted"
    made = tempfile.mkdtemp(prefix="parishkit-sync-tierp-", dir="/")
    os.chmod(made, 0o755)
    try:
        yield PurePosixPath(made)
    finally:
        shutil.rmtree(made)


def store():
    """Durable over the real disk."""
    count = itertools.count()
    return durable.Durable(Disk(), lambda: f"{next(count):016x}", lambda: 0.0)


def chain(base, *names, mode=0o755):
    """Make ``base/names[0]/names[1]/...``, each root's at ``mode``;
    return the deepest."""
    path = base
    for name in names:
        path = path / name
        os.mkdir(path)
        os.chmod(path, mode)
    return path


def refused(path):
    """The ``Untrusted`` the walk to ``path`` raises."""
    with pytest.raises(durable.Untrusted) as raised:
        store().open_trusted(path)
    return raised.value


def same_directory(fd, path):
    """Whether the descriptor ``fd`` is the directory at ``path``."""
    found, there = os.fstat(fd), os.stat(path, follow_symlinks=False)
    return stat.S_ISDIR(found.st_mode) and (found.st_dev, found.st_ino) == (
        there.st_dev,
        there.st_ino,
    )


# The walk (R-OTH-11).


def test_a_chain_of_roots_0755_directories_is_walked_to_that_directory(trusted):
    deepest = chain(trusted, "a", "b", "c")
    fd = store().open_trusted(deepest)
    try:
        assert same_directory(fd, deepest)
    finally:
        os.close(fd)


@pytest.mark.parametrize("depth", [1, 2, 3])
def test_a_link_at_any_component_is_refused_never_followed(trusted, depth):
    deepest = chain(trusted, "a", "b", "c")
    linked = PurePosixPath(*deepest.parts[: len(trusted.parts) + depth])
    # The real directory moves aside and a link to it takes its name, so
    # following the link would reach a trusted directory: only refusing
    # it outright passes.
    os.rename(linked, f"{linked}.real")
    os.symlink(f"{linked}.real", linked)
    refusal = refused(deepest)
    assert (refusal.component, refusal.why) == (
        linked,
        "is a link, which is never followed",
    )


def test_a_link_in_the_root_directory_is_refused(trusted):
    chain(trusted, "a")
    link = PurePosixPath(f"{trusted}-link")
    os.symlink(trusted, link)
    try:
        refusal = refused(link / "a")
    finally:
        os.unlink(link)
    assert (refusal.component, refusal.why) == (
        link,
        "is a link, which is never followed",
    )


def wrapped_open(monkeypatch, when, act):
    """Make ``Disk.fs_open_dir`` run ``act`` just before (``when`` is
    "before") or just after ("after") it opens the name ``b``, the first
    time: the walk's race with whoever renames a component."""
    real = Disk.fs_open_dir
    done = []

    def racing(self, at, name):
        if name == "b" and not done and when == "before":
            done.append(name)
            act()
        fd = real(self, at, name)
        if name == "b" and not done and when == "after":
            done.append(name)
            act()
        return fd

    monkeypatch.setattr(Disk, "fs_open_dir", racing)
    return done


def test_a_component_replaced_by_a_link_mid_walk_is_refused(trusted, monkeypatch):
    deepest = chain(trusted, "a", "b", "c")
    b = trusted / "a" / "b"

    def swap():
        os.rename(b, f"{b}.real")
        os.symlink(f"{b}.real", b)

    done = wrapped_open(monkeypatch, "before", swap)
    refusal = refused(deepest)
    assert done == ["b"]
    assert (refusal.component, refusal.why) == (
        b,
        "is a link, which is never followed",
    )


def test_a_component_replaced_after_it_was_opened_leaves_the_walk_where_it_was(
    trusted, monkeypatch
):
    deepest = chain(trusted, "a", "b", "c")
    b = trusted / "a" / "b"
    # A decoy where the link points, with its own c: a walk that looked
    # names up again by path would end there.
    decoy = chain(trusted, "decoy", "c")
    original = os.stat(deepest)

    def swap():
        os.rename(b, f"{b}.real")
        os.symlink(decoy.parent, b)

    wrapped_open(monkeypatch, "after", swap)
    fd = store().open_trusted(deepest)
    try:
        found = os.fstat(fd)
        assert (found.st_dev, found.st_ino) == (original.st_dev, original.st_ino)
        assert not same_directory(fd, decoy)
    finally:
        os.close(fd)


@pytest.mark.parametrize("kind", ["file", "fifo", "missing"])
def test_a_component_that_is_not_a_directory_is_refused(trusted, kind):
    parent = chain(trusted, "a")
    odd = parent / "b"
    if kind == "file":
        Path(odd).write_bytes(b"")
    elif kind == "fifo":
        os.mkfifo(odd)
    why = "does not exist" if kind == "missing" else "is not a directory"
    refusal = refused(odd / "c")
    assert (refusal.component, refusal.why) == (odd, why)


@pytest.mark.parametrize(
    "mode, owner, why",
    [
        (0o775, 0, "is writable by others than root (mode 0775)"),
        (0o757, 0, "is writable by others than root (mode 0757)"),
        (0o1777, 0, "is writable by others than root (mode 1777)"),
        (0o755, 1000, "belongs to user 1000, not root"),
    ],
    ids=["group-writable", "other-writable", "sticky", "not-roots"],
)
@pytest.mark.parametrize("depth", [1, 2, 3])
def test_a_component_root_cannot_trust_is_refused(trusted, depth, mode, owner, why):
    deepest = chain(trusted, "a", "b", "c")
    odd = PurePosixPath(*deepest.parts[: len(trusted.parts) + depth])
    os.chown(odd, owner, owner)
    os.chmod(odd, mode)
    refusal = refused(deepest)
    assert (refusal.component, refusal.why) == (odd, why)


def test_a_sticky_world_writable_tmp_is_refused(trusted):
    # /tmp, sticky and world-writable, as the spec's example of a
    # directory never used.
    found = os.stat("/tmp")
    if found.st_mode & 0o1777 != 0o1777:
        pytest.skip("this container's /tmp is not sticky and world-writable")
    refusal = refused(PurePosixPath("/tmp"))
    assert refusal.component == PurePosixPath("/tmp")
    assert refusal.why.startswith("is writable by others than root")


# The descriptor-relative primitives.


def opened(path):
    """A directory descriptor for ``path``, as the walk would return."""
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def test_a_directory_made_at_a_descriptor_gets_its_owner_and_exact_mode(trusted):
    parent = chain(trusted, "p")
    # A setgid parent would hand its bit down; the mode set is exact.
    os.chmod(parent, 0o2755)
    at = opened(parent)
    try:
        fd = store().make_dir_at(at, "w", 0o700, USER, USER)
        found = os.fstat(fd)
        os.close(fd)
    finally:
        os.close(at)
    assert (found.st_mode & 0o7777, found.st_uid, found.st_gid) == (0o700, USER, USER)
    assert os.listdir(parent) == ["w"]


@pytest.mark.parametrize("kind", ["directory", "link"])
def test_a_directory_is_never_made_over_a_name_or_through_a_link(trusted, kind):
    parent = chain(trusted, "p")
    target = chain(trusted, "target")
    if kind == "directory":
        os.mkdir(parent / "w")
    else:
        os.symlink(target / "inside", parent / "w")
    at = opened(parent)
    try:
        with pytest.raises(FileExistsError):
            store().make_dir_at(at, "w", 0o700, USER, USER)
    finally:
        os.close(at)
    assert not os.path.lexists(target / "inside")


def test_a_file_is_opened_at_a_descriptor_only_when_plain(trusted):
    parent = chain(trusted, "p")
    Path(parent / "plain").write_bytes(b"x")
    os.symlink(parent / "plain", parent / "link")
    os.mkfifo(parent / "fifo")
    at = opened(parent)
    disk = store()
    try:
        fd = disk.open_read_at(at, "plain")
        assert disk.read_open(fd, 1) == b"x"
        os.close(fd)
        with pytest.raises(OSError) as raised:
            disk.open_read_at(at, "link")
        assert raised.value.errno == errno.ELOOP
        # A FIFO opens without blocking (no writer) and is refused.
        with pytest.raises(OSError):
            disk.open_read_at(at, "fifo")
    finally:
        os.close(at)


def tmpfile_supported(directory):
    """Whether the filesystem of ``directory`` makes ``O_TMPFILE`` files
    (overlayfs only from Linux 6.6)."""
    try:
        os.close(os.open(directory, os.O_TMPFILE | os.O_RDWR, 0o600))
    except OSError as error:
        if error.errno in durable.NO_TMPFILE:
            return False
        raise
    return True


def test_a_file_made_with_no_name_is_roots_0600_and_named_once(trusted):
    # O_TMPFILE: nothing reaches the file but its descriptor until it is
    # linked, and then it has that one name.
    if not tmpfile_supported(trusted):
        pytest.skip("this container's / makes no O_TMPFILE file")
    parent = chain(trusted, "p")
    # A setgid parent would give it its group; the owner set is exact.
    os.chmod(parent, 0o2755)
    os.chown(parent, 0, USER)
    at = opened(parent)
    disk = store()
    try:
        fd, name = disk.make_private_at(at, "fallback")
        try:
            assert name is None and os.listdir(parent) == []
            os.write(fd, b"SQLite format 3\x00")
            assert disk.pread(fd, 6, 0) == b"SQLite"
            assert disk.link_new(fd, at, ["named"]) == "named"
            held = os.fstat(fd)
        finally:
            os.close(fd)
    finally:
        os.close(at)
    found = os.lstat(parent / "named")
    assert (found.st_dev, found.st_ino) == (held.st_dev, held.st_ino)
    assert (found.st_mode & 0o7777, found.st_uid, found.st_gid) == (0o600, 0, 0)
    assert found.st_nlink == 1
    assert os.listdir(parent) == ["named"]


def without_tmpfile(monkeypatch, number=errno.EOPNOTSUPP):
    """Make ``Disk.fs_tmpfile_at`` fail as a filesystem without
    ``O_TMPFILE`` does (``number``)."""

    def tmpfile(self, at, mode, uid, gid):
        raise OSError(number, os.strerror(number))

    monkeypatch.setattr(Disk, "fs_tmpfile_at", tmpfile)


def test_with_no_tmpfile_the_file_is_made_exclusively_at_the_name_given(
    trusted, monkeypatch
):
    parent = chain(trusted, "p")
    Path(parent / "taken").write_bytes(b"theirs")
    os.symlink(parent / "taken", parent / "link")
    without_tmpfile(monkeypatch)
    at = opened(parent)
    disk = store()
    try:
        fd, name = disk.make_private_at(at, "fallback")
        os.close(fd)
        for taken in ("taken", "link"):
            with pytest.raises(FileExistsError):
                disk.make_private_at(at, taken)
    finally:
        os.close(at)
    assert name == "fallback"
    found = os.lstat(parent / "fallback")
    assert (found.st_mode & 0o7777, found.st_uid, found.st_gid) == (0o600, 0, 0)
    assert Path(parent / "taken").read_bytes() == b"theirs"


@pytest.mark.parametrize("taken", ["file", "dangling-link"])
def test_a_link_never_replaces_a_name_and_takes_the_next(trusted, taken):
    parent = chain(trusted, "p")
    Path(parent / "copy").write_bytes(b"new")
    if taken == "file":
        Path(parent / "one").write_bytes(b"old")
    else:
        os.symlink(parent / "elsewhere", parent / "one")
    at = opened(parent)
    fd = os.open(parent / "copy", os.O_RDONLY)
    try:
        name = store().link_new(fd, at, ["one", "two"])
    finally:
        os.close(fd)
        os.close(at)
    assert name == "two"
    assert Path(parent / "two").read_bytes() == b"new"
    assert not os.path.lexists(parent / "elsewhere")
    if taken == "file":
        assert Path(parent / "one").read_bytes() == b"old"


@pytest.mark.parametrize("planted", ["link", "hard-link"])
def test_a_link_is_of_the_open_file_never_what_its_old_name_reaches(trusted, planted):
    # R-OTH-11: linkat of /proc/self/fd/N with AT_SYMLINK_FOLLOW links the
    # open file; its old name, moved aside and replaced by a link or a
    # hard link to another file, is never resolved again.
    parent = chain(trusted, "p")
    Path(parent / "copy").write_bytes(b"checked")
    Path(parent / "theirs").write_bytes(b"theirs")
    at = opened(parent)
    fd = os.open(parent / "copy", os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.rename(parent / "copy", parent / "aside")
        if planted == "link":
            os.symlink(parent / "theirs", parent / "copy")
        else:
            os.link(parent / "theirs", parent / "copy")
        assert store().link_new(fd, at, ["one"]) == "one"
        held = os.fstat(fd)
    finally:
        os.close(fd)
        os.close(at)
    linked = os.lstat(parent / "one")
    assert (linked.st_dev, linked.st_ino) == (held.st_dev, held.st_ino)
    assert Path(parent / "one").read_bytes() == b"checked"
    assert os.stat(parent / "theirs").st_nlink == (1 if planted == "link" else 2)


def test_an_open_file_with_no_name_left_is_never_linked(trusted):
    parent = chain(trusted, "p")
    Path(parent / "copy").write_bytes(b"checked")
    at = opened(parent)
    fd = os.open(parent / "copy", os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.unlink(parent / "copy")
        with pytest.raises(FileNotFoundError):
            store().link_new(fd, at, ["one"])
    finally:
        os.close(fd)
        os.close(at)
    assert os.listdir(parent) == []


def test_a_name_is_looked_at_through_a_descriptor_as_itself(trusted):
    parent = chain(trusted, "p")
    Path(parent / "target").write_bytes(b"t")
    os.symlink(parent / "target", parent / "link")
    at = opened(parent)
    try:
        found = Disk().fs_stat_at(at, "link")
        plain = Disk().fs_stat_at(at, "target")
    finally:
        os.close(at)
    assert stat.S_ISLNK(found.st_mode)
    assert plain.st_ino == os.lstat(parent / "target").st_ino


def test_removing_at_a_descriptor_removes_by_name_only(trusted):
    parent = chain(trusted, "p")
    target = chain(trusted, "target")
    Path(target / "kept").write_bytes(b"k")
    os.symlink(target, parent / "link")
    os.mkdir(parent / "empty")
    at = opened(parent)
    disk = store()
    try:
        assert disk.list_dir(at) == ["empty", "link"]
        disk.unlink_at(at, "link")
        with pytest.raises(OSError):
            disk.unlink_at(at, "empty")
        disk.remove_dir_at(at, "empty")
    finally:
        os.close(at)
    assert os.listdir(parent) == []
    assert Path(target / "kept").read_bytes() == b"k"


# The backup itself (R-OTH-11, R-OTH-10, R-DUR-21).


def written_by_the_image(path):
    """A small real SQLite database at ``path``, the image's user's, as the
    one-off writes it (0644 under the image's umask)."""
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("create table t (x)")
        conn.execute("insert into t values (1)")
        conn.commit()
    os.chown(path, USER, USER)
    os.chmod(path, 0o644)


def backups(trusted):
    """A dedicated backup directory in ``trusted``: root's, 0700, empty
    (the PM's decision of 2026-12-08, after the independent review)."""
    return chain(trusted, "backups", mode=0o700)


def prepared(directory, said):
    """A ``Backup`` of ``directory`` with its working directory made."""
    job = backup.Backup(store(), said.append, str(directory))
    work = job.prepare(ONE_OFF)
    return job, work


def test_a_backup_is_published_as_roots_0600_with_one_name(trusted):
    directory = backups(trusted)
    said = []
    job, work = prepared(directory, said)
    made = os.lstat(work)
    assert (made.st_mode & 0o7777, made.st_uid, made.st_gid) == (0o700, USER, USER)
    written_by_the_image(work / backup.COPY)
    theirs = os.lstat(work / backup.COPY)
    job.recheck()
    name = job.publish(STAMP)
    job.tidy(True)
    assert name == f"sync-{STAMP}.sqlite3"
    published = os.lstat(directory / name)
    assert stat.S_ISREG(published.st_mode)
    # Root's own file, never the image's user's (R-OTH-10).
    assert (published.st_dev, published.st_ino) != (theirs.st_dev, theirs.st_ino)
    assert (published.st_mode & 0o7777, published.st_uid, published.st_gid) == (
        0o600,
        0,
        0,
    )
    assert published.st_nlink == 1
    assert os.listdir(directory) == [name]
    with closing(sqlite3.connect(f"file:{directory / name}?mode=ro", uri=True)) as c:
        assert c.execute("select x from t").fetchall() == [(1,)]
    assert said == []


@pytest.mark.parametrize("kind", ["link", "hard-link"])
def test_a_copy_that_is_a_link_is_refused_and_its_target_untouched(trusted, kind):
    directory = backups(trusted)
    # What the image's user could reach and would like root to own: its
    # own file elsewhere on the same filesystem.
    victim = chain(trusted, "elsewhere") / "victim.sqlite3"
    written_by_the_image(victim)
    before = os.lstat(victim)
    said = []
    job, work = prepared(directory, said)
    if kind == "link":
        os.symlink(victim, work / backup.COPY)
        os.lchown(work / backup.COPY, USER, USER)
    else:
        os.link(victim, work / backup.COPY)
    with pytest.raises(backup.BackupError) as raised:
        job.publish(STAMP)
    job.tidy(True)
    assert "nothing was backed up" in str(raised.value)
    after = os.lstat(victim)
    assert (after.st_mode, after.st_uid, after.st_gid, after.st_nlink) == (
        before.st_mode,
        before.st_uid,
        before.st_gid,
        1,
    )
    assert os.listdir(directory) == []


def swapping_at_the_read(monkeypatch, work, victim, planted, original):
    """Make the first read of the copy, once root has opened it, swap its
    name as a process of the image's user could: move the copy aside in
    the working directory (``original`` "moved") or remove it
    ("removed"), and put a link to ``victim``, or a hard link of it, at
    its name. Return a list that gets the copy's (device, inode)."""
    real = Disk.fs_read
    swapped = []

    def read(self, fd, size):
        found = os.fstat(fd)
        there = os.lstat(work / backup.COPY)
        if not swapped and (found.st_dev, found.st_ino) == (
            there.st_dev,
            there.st_ino,
        ):
            swapped.append((found.st_dev, found.st_ino))
            if original == "moved":
                os.rename(work / backup.COPY, work / "aside")
            else:
                os.unlink(work / backup.COPY)
            if planted == "link":
                os.symlink(victim, work / backup.COPY)
                os.lchown(work / backup.COPY, USER, USER)
            else:
                os.link(victim, work / backup.COPY)
        return real(self, fd, size)

    monkeypatch.setattr(Disk, "fs_read", read)
    return swapped


@pytest.mark.parametrize("original", ["moved", "removed"])
@pytest.mark.parametrize("planted", ["link", "hard-link"])
def test_a_copy_swapped_after_it_was_opened_is_still_what_is_copied(
    trusted, monkeypatch, planted, original
):
    # R-OTH-11: once root has opened the copy, the image's user swaps its
    # name for a link to, or a hard link of, a file of its own. Root reads
    # through its descriptor only, so what it copies is the file it
    # opened, and its victim is untouched.
    directory = backups(trusted)
    victim = chain(trusted, "elsewhere") / "victim.sqlite3"
    written_by_the_image(victim)
    Path(victim).write_bytes(Path(victim).read_bytes() + b"theirs")
    os.chown(victim, USER, USER)
    before = os.lstat(victim)
    said = []
    job, work = prepared(directory, said)
    written_by_the_image(work / backup.COPY)
    expected = Path(work / backup.COPY).read_bytes()
    swapped = swapping_at_the_read(monkeypatch, work, victim, planted, original)
    try:
        name = job.publish(STAMP)
    finally:
        job.tidy(True)
    assert swapped
    published = os.lstat(directory / name)
    assert (published.st_mode & 0o7777, published.st_uid) == (0o600, 0)
    assert published.st_ino not in (swapped[0][1], before.st_ino)
    assert Path(directory / name).read_bytes() == expected
    after = os.lstat(victim)
    assert (after.st_mode, after.st_uid, after.st_gid, after.st_ino) == (
        before.st_mode,
        before.st_uid,
        before.st_gid,
        before.st_ino,
    )


# A writer the image's user held from before root read its copy (the
# reason root publishes its own file, the PM's decision of 2026-12-08).

# Run in a child that ends as the image's user: open the copy for
# writing and map it shared, say so, wait for the word, then write
# through both.
TAMPERED = b"tampered"


def holding_a_writer(path):
    """Fork a child that opens ``path`` for writing and maps it shared,
    then drops to the image's user and writes through both when told.
    Return its PID and two pipe ends: one says it is ready (then done),
    the other tells it to write."""
    ready_r, ready_w = os.pipe()
    go_r, go_w = os.pipe()
    pid = os.fork()
    if pid == 0:  # the child: never returns into pytest
        status = 1
        try:
            os.close(ready_r)
            os.close(go_w)
            # Opened and mapped while still root, then dropped to the
            # image's user: the container's process reaches the copy
            # through its bind mount of the working directory, never by
            # walking DIR, which a host process of the image's user cannot
            # do (root's 0700, B1; the control below proves that). So a
            # descriptor opened O_RDWR and a MAP_SHARED mapping, made
            # before the drop and before the publish, model the real
            # threat: a writer of the image's user's that root's checks
            # cannot revoke.
            fd = os.open(path, os.O_RDWR)
            mapped = mmap.mmap(fd, 0, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
            os.setgroups([])
            os.setgid(USER)
            os.setuid(USER)
            os.write(ready_w, b"r")
            if os.read(go_r, 1) == b"g":
                os.pwrite(fd, TAMPERED, 0)
                mapped[-len(TAMPERED) :] = TAMPERED
                mapped.flush()
                status = 0
            os.write(ready_w, b"d")
        finally:
            os._exit(status)
    os.close(ready_w)
    os.close(go_r)
    return pid, ready_r, go_w


def answer(fd, limit=10):
    """One byte from the child, or a failure past ``limit`` seconds."""
    readable, _, _ = select.select([fd], [], [], limit)
    assert readable, f"the child said nothing within {limit} s"
    return os.read(fd, 1)


def test_a_writer_the_image_held_open_never_reaches_the_published_file(trusted):
    directory = backups(trusted)
    said = []
    job, work = prepared(directory, said)
    written_by_the_image(work / backup.COPY)
    expected = Path(work / backup.COPY).read_bytes()
    pid, ready, go = holding_a_writer(work / backup.COPY)
    try:
        assert answer(ready) == b"r"
        name = job.publish(STAMP)
        # After "Backed up": the child writes through its descriptor and
        # its shared mapping, opened before root read the copy.
        os.write(go, b"g")
        assert answer(ready) == b"d"
        _, status = os.waitpid(pid, 0)
        pid = None
        assert os.waitstatus_to_exitcode(status) == 0
        published = directory / name
        assert Path(published).read_bytes() == expected
        found = os.lstat(published)
        assert (found.st_mode & 0o7777, found.st_uid, found.st_nlink) == (0o600, 0, 1)
        # The writes happened: the image's user's file shows them.
        theirs = Path(work / backup.COPY).read_bytes()
        assert theirs.startswith(TAMPERED) and theirs.endswith(TAMPERED)
    finally:
        os.close(go)
        os.close(ready)
        if pid is not None:
            os.waitpid(pid, 0)
        job.tidy(True)


@pytest.mark.parametrize("names_taken", [False, True], ids=["published", "kept"])
def test_with_no_tmpfile_roots_temporary_never_outlives_the_backup(
    trusted, monkeypatch, names_taken
):
    directory = backups(trusted)
    without_tmpfile(monkeypatch)
    if names_taken:
        for taken in backup.names(STAMP):
            Path(directory / taken).write_bytes(b"taken")
    said = []
    job, work = prepared(directory, said)
    written_by_the_image(work / backup.COPY)
    expected = Path(work / backup.COPY).read_bytes()
    try:
        if names_taken:
            with pytest.raises(backup.BackupError) as raised:
                job.publish(STAMP)
            name = backup.names(STAMP, backup.RECOVERY)[0]
            assert f"kept at {directory / name} (root's, 0600)" in str(raised.value)
        else:
            name = job.publish(STAMP)
    finally:
        job.tidy(True)
    found = os.lstat(directory / name)
    assert (found.st_mode & 0o7777, found.st_uid, found.st_nlink) == (0o600, 0, 1)
    assert Path(directory / name).read_bytes() == expected
    assert not [n for n in os.listdir(directory) if n.endswith(backup.TEMPORARY)]
    assert not [n for n in os.listdir(directory) if n.startswith(backup.WORK_PREFIX)]


# Why DIR must be root's (the PM's decision of 2026-12-08).

# Run as the image's user (groups dropped first, then the group, then the
# user), it looks at the working directory given first (does the path
# reach it?), then tries to rename it to the name given second, and says
# how each went.
RENAMES_AS_THE_IMAGE = f"""
import os, sys
os.setgroups([])
os.setgid({USER})
os.setuid({USER})
try:
    os.lstat(sys.argv[1])
except OSError as error:
    print("unreached", error.errno)
else:
    print("reached")
try:
    os.rename(sys.argv[1], sys.argv[2])
except OSError as error:
    print("refused", error.errno)
else:
    print("renamed")
"""


def renamed_by_the_image(machine, output, work, to):
    """What the image's user's look at ``work`` and rename of it to ``to``
    came to."""
    supervisor, _ = machine
    ended = supervisor.run(
        tool(RENAMES_AS_THE_IMAGE, str(work), str(to), output=output.fileno())
    )
    assert ended.status == 0, read(output)
    return read(output).split()


@pytest.mark.parametrize("mode", [0o700, 0o711], ids=["0700", "0711"])
def test_the_images_user_cannot_move_the_working_directory_out_of_a_roots_dir(
    trusted, machine, output, mode
):
    # As made (0700), a host process of the image's user cannot even
    # reach the working directory's name: its lookup through DIR is
    # refused (EACCES), so the rename's EACCES is that lookup's too. With
    # DIR's search bit given to others (0711, which the dedicated rule
    # refuses), the name is reached, and the rename is then refused for
    # lacking write permission on DIR alone (EACCES): the second layer.
    directory = backups(trusted)
    said = []
    job, work = prepared(directory, said)
    try:
        os.chmod(directory, mode)
        try:
            result = renamed_by_the_image(machine, output, work, directory / "moved")
        finally:
            # Back to as made, whatever the rename did, so the recheck and
            # tidy below see DIR as the dedicated rule wants it.
            os.chmod(directory, 0o700)
        reach = ["unreached", str(errno.EACCES)] if mode == 0o700 else ["reached"]
        assert result == [*reach, "refused", str(errno.EACCES)], result
        # So the name Podman looks up later is the directory checked.
        job.recheck()
    finally:
        job.tidy(True)


# Run as the image's user, with nothing opened before: open the path given
# for writing, and say how that went.
OPENS_AS_THE_IMAGE = f"""
import os, sys
os.setgroups([])
os.setgid({USER})
os.setuid({USER})
try:
    os.close(os.open(sys.argv[1], os.O_RDWR))
except OSError as error:
    print("refused", error.errno)
else:
    print("opened")
"""


def test_the_images_user_cannot_reach_the_copy_through_a_roots_0700_dir(
    trusted, machine, output
):
    # The control for the held writer above (B1's point): a process of the
    # image's user on the host that did not open the copy before cannot
    # open it by its path at all, as DIR (root's 0700) refuses it the
    # lookup (EACCES), though the copy and its directory are its own.
    directory = backups(trusted)
    said = []
    job, work = prepared(directory, said)
    try:
        written_by_the_image(work / backup.COPY)
        supervisor, _ = machine
        ended = supervisor.run(
            tool(OPENS_AS_THE_IMAGE, str(work / backup.COPY), output=output.fileno())
        )
        assert ended.status == 0, read(output)
        assert read(output).split() == ["refused", str(errno.EACCES)]
    finally:
        job.tidy(True)


def test_in_a_sticky_world_writable_directory_it_could_which_is_why_it_is_refused(
    trusted, machine, output
):
    # The control: the same rename where the walk refuses to work. The
    # working directory is the image's user's, so a sticky bit does not
    # stop its owner moving it (and a link could take its name).
    sticky = chain(trusted, "sticky")
    os.chmod(sticky, 0o1777)
    work = sticky / backup.work_name(ONE_OFF)
    os.mkdir(work, 0o700)
    os.chown(work, USER, USER)
    result = renamed_by_the_image(machine, output, work, sticky / "moved")
    assert result == ["reached", "renamed"]
    refusal = refused(sticky)
    assert refusal.why == "is writable by others than root (mode 1777)"


# A dedicated backup directory on a real disk (B1 of the independent
# review): its real mode and its real names, read through its descriptor.


@pytest.mark.parametrize(
    ("setup", "why"),
    [
        (lambda d: os.chmod(d, 0o750), "with mode 0750, not root:root"),
        (lambda d: os.chmod(d, 0o755), "with mode 0755, not root:root"),
        (lambda d: os.chown(d, 0, USER), f"is 0:{USER} with mode 0700"),
        (lambda d: Path(d / "notes.txt").write_bytes(b"x"), "holds notes.txt"),
        (lambda d: os.mkdir(d / "logrotate.d"), "holds logrotate.d"),
        (lambda d: os.symlink("/etc", d / "sync-x.sqlite3"), "holds sync-x.sqlite3"),
    ],
    ids=["0750", "0755", "group", "stray-file", "stray-dir", "stray-link"],
)
def test_a_backup_directory_that_is_not_dedicated_is_refused(trusted, setup, why):
    directory = backups(trusted)
    setup(directory)
    before = sorted(os.listdir(directory))
    job = backup.Backup(store(), [].append, str(directory))
    with pytest.raises(backup.BackupError) as raised:
        job.prepare(ONE_OFF)
    job.tidy(True)
    assert why in str(raised.value)
    assert f"sudo install -d -m 0700 {backup.EXAMPLE}" in str(raised.value)
    assert sorted(os.listdir(directory)) == before


def test_a_backup_directory_holding_earlier_backups_is_used(trusted):
    directory = backups(trusted)
    earlier = backup.names("20261101T000000Z") + backup.names(
        "20261101T000000Z", backup.RECOVERY
    )
    for name in earlier[:3] + earlier[-2:]:
        Path(directory / name).write_bytes(b"an earlier backup")
    os.mkdir(directory / backup.work_name(oneoff.name(77, "ab" * 8)), 0o700)
    said = []
    job, work = prepared(directory, said)
    try:
        written_by_the_image(work / backup.COPY)
        job.recheck()
        name = job.publish(STAMP)
    finally:
        job.tidy(True)
    assert os.lstat(directory / name).st_uid == 0
    assert said and "is another backup's working directory" in said[0]


# Hold mode's check of a working directory on a real disk (S1 of the
# independent review).


def held_work(trusted, mode=0o700, uid=USER, gid=USER):
    """A dedicated DIR in ``trusted`` with ONE_OFF's working directory in
    it, made with ``mode`` and owner; return its path."""
    work = backups(trusted) / backup.work_name(ONE_OFF)
    os.mkdir(work)
    os.chown(work, uid, gid)
    os.chmod(work, mode)
    return work


def call_problem(work):
    """What ``backup_call`` says of ``work`` on the real disk, or None."""
    try:
        backup.backup_call("x", ONE_OFF, IMAGE, work, store())
    except ValueError as error:
        return str(error)
    return None


def test_a_held_backups_working_directory_as_made_passes(trusted):
    assert call_problem(held_work(trusted)) is None


@pytest.mark.parametrize(
    ("meta", "why"),
    [
        ({"uid": 0, "gid": 0}, "it belongs to 0:0, not Sync's own user"),
        ({"gid": 0}, f"it belongs to {USER}:0, not Sync's own user"),
        ({"mode": 0o750}, "its mode is 0750, not 0700"),
        ({"mode": 0o2700}, "its mode is 2700, not 0700"),
    ],
    ids=["owner", "group", "mode", "setgid"],
)
def test_a_held_backups_working_directory_otherwise_is_refused(trusted, meta, why):
    assert why in call_problem(held_work(trusted, **meta))


@pytest.mark.parametrize("where", ["name", "above"])
def test_a_held_backups_working_directory_reached_by_a_link_is_refused(trusted, where):
    work = held_work(trusted)
    if where == "name":
        # Moved aside under a name a backup directory may hold (another
        # backup's working directory), so only the link is refused.
        real = work.parent / backup.work_name(oneoff.name(77, "cd" * 8))
        os.rename(work, real)
        os.symlink(real, work)
        assert "it could not be opened" in call_problem(work)
    else:
        os.symlink(work.parent, trusted / "linked")
        found = call_problem(trusted / "linked" / work.name)
        assert "is a link, which is never followed" in found
