"""The real filesystem adapter, and durable over it, on a real disk (tier P).

``host.Disk`` against real files in a temporary directory: exclusive
creation, owners and modes, links never followed, a setgid bit cleared,
flushes that fail by name, and durable's writes, copies and the install
log end to end: made root's alone in a directory of its own in a
/var/log the syslog group may change (B-18), never through a link or a
directory not root's alone, nothing on its way ever re-owned or
re-moded (a directory swapped in after the make is refused, an existing
log not root's alone left as it is). It changes owners, so it runs as
root, as its CI job's container does. And free space (task 7.1d2a):
``fstatvfs`` through a descriptor, on ``/`` and on ``/dev/shm``, the
second filesystem every container has.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import array  # noqa: E402
import errno  # noqa: E402
import io  # noqa: E402
import itertools  # noqa: E402
import os  # noqa: E402
import stat  # noqa: E402
from pathlib import Path, PurePosixPath  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import durable, output  # noqa: E402
from parishkit.hosttools.host import Disk  # noqa: E402
from parishkit.sync.host import paths  # noqa: E402


@pytest.fixture
def where(tmp_path):
    """A temporary directory, as the PurePosixPath durable is given."""
    assert os.geteuid() == 0, "tier P runs as root, as its CI job's container does"
    return PurePosixPath(tmp_path)


def described(path):
    """(mode, uid, gid) of what is at ``path``, links not followed."""
    found = os.lstat(path)
    return (stat.S_IMODE(found.st_mode), found.st_uid, found.st_gid)


def created(disk, path, data=b"data", mode=0o640, uid=0, gid=5):
    """Create a file through the adapter, write it, flush it and close it."""
    fd = disk.fs_create(path, mode, uid, gid)
    disk.fs_write(fd, data)
    disk.fs_fsync(fd)
    disk.fs_close(fd)


def appended(disk, path, mode=0o600, uid=0, gid=0):
    """Open ``path`` for appending through the adapter, in its directory
    opened by path here (``fs_append_at``); return the descriptor."""
    at = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        return disk.fs_append_at(at, path.name, mode, uid, gid)
    finally:
        os.close(at)


def test_a_new_file_gets_its_owner_and_mode_and_is_exclusive(where):
    disk = Disk()
    created(disk, where / "f")
    assert described(where / "f") == (0o640, 0, 5)
    assert Path(where / "f").read_bytes() == b"data"
    with pytest.raises(FileExistsError):
        disk.fs_create(where / "f", 0o600, 0, 0)
    os.symlink(where / "target", where / "link")
    with pytest.raises(FileExistsError):
        disk.fs_create(where / "link", 0o600, 0, 0)
    assert not os.path.lexists(where / "target")


def test_a_new_directory_clears_an_inherited_setgid_bit(where):
    disk = Disk()
    os.mkdir(where / "parent")
    os.chmod(where / "parent", 0o2775)
    disk.fs_mkdir(where / "parent" / "child", 0o750, 0, 5)
    assert described(where / "parent" / "child") == (0o750, 0, 5)


def test_appending_makes_a_new_file_roots_and_never_reowns_an_old_one(where):
    # B-18: a new file gets its owner and mode; an existing one is opened
    # as it is (durable checks it, and refuses one not root's alone).
    disk = Disk()
    path = where / "install.log"
    fd = appended(disk, path)
    disk.fs_write(fd, b"new\n")
    disk.fs_close(fd)
    assert described(path) == (0o600, 0, 0)
    assert Path(path).read_bytes() == b"new\n"
    os.chmod(path, 0o644)
    os.chown(path, 1000, 1000)
    fd = appended(disk, path)
    disk.fs_write(fd, b"later\n")
    disk.fs_close(fd)
    assert described(path) == (0o644, 1000, 1000)
    assert Path(path).read_bytes() == b"new\nlater\n"


def test_appending_refuses_a_link_a_fifo_and_a_directory(where):
    disk = Disk()
    os.symlink(where / "target", where / "link")
    with pytest.raises(OSError) as raised:
        appended(disk, where / "link")
    assert raised.value.errno == errno.ELOOP
    assert not os.path.lexists(where / "target")
    # A FIFO with no reader would block an ordinary open for writing.
    os.mkfifo(where / "fifo")
    with pytest.raises(OSError):
        appended(disk, where / "fifo")
    with pytest.raises(OSError) as raised:
        appended(disk, PurePosixPath("/dev/null"))
    assert (raised.value.errno, raised.value.filename) == (durable.NOT_REGULAR, "null")
    os.mkdir(where / "directory")
    with pytest.raises(OSError):
        appended(disk, where / "directory")


def test_appending_refuses_a_fifo_someone_reads(where):
    # With a reader, the FIFO opens for writing, so the adapter's own
    # check of the file's type is what refuses it, before its owner or
    # mode is touched.
    os.mkfifo(where / "fifo", 0o644)
    reader = os.open(where / "fifo", os.O_RDONLY | os.O_NONBLOCK)
    try:
        with pytest.raises(OSError) as raised:
            appended(Disk(), where / "fifo")
    finally:
        os.close(reader)
    assert (raised.value.errno, raised.value.filename) == (durable.NOT_REGULAR, "fifo")
    assert described(where / "fifo") == (0o644, 0, 0)


def test_appending_refuses_a_file_with_another_name(where):
    disk = Disk()
    created(disk, where / "install.log")
    os.link(where / "install.log", where / "elsewhere")
    with pytest.raises(OSError) as raised:
        appended(disk, where / "install.log")
    assert raised.value.errno == durable.HARD_LINKED
    assert described(where / "install.log") == (0o640, 0, 5)


def test_a_typed_view_is_written_whole_through_short_writes(where, monkeypatch):
    # os.write says how many bytes it took; the adapter moves on by bytes.
    disk = Disk()
    write = os.write
    data = array.array("I", range(1, 9))
    with monkeypatch.context() as patched:
        patched.setattr(os, "write", lambda fd, data: write(fd, bytes(data)[:3]))
        created(disk, where / "f", memoryview(data))
    assert Path(where / "f").read_bytes() == data.tobytes()


def refusing(*args):
    """Stand in for os.fchown or os.fchmod, failing as a full disk would."""
    raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))


@pytest.mark.parametrize("call", ["fchown", "fchmod"])
def test_a_new_file_or_directory_is_removed_if_its_owner_or_mode_fails(
    where, monkeypatch, call
):
    disk = Disk()
    with monkeypatch.context() as patched:
        patched.setattr(os, call, refusing)
        with pytest.raises(OSError) as created_error:
            disk.fs_create(where / "f", 0o640, 0, 5)
        with pytest.raises(OSError) as made_error:
            disk.fs_mkdir(where / "sub", 0o750, 0, 5)
        with pytest.raises(OSError) as log_error:
            appended(disk, where / "new.log")
    assert {
        created_error.value.errno,
        made_error.value.errno,
        log_error.value.errno,
    } == {errno.ENOSPC}
    assert os.listdir(where) == []


@pytest.mark.parametrize("call", ["fchown", "fchmod"])
def test_an_existing_log_is_never_reowned_or_remoded(where, monkeypatch, call):
    # Neither call is made for a file that was there: one that would fail
    # changes nothing, and the append goes ahead.
    disk = Disk()
    created(disk, where / "install.log", b"earlier\n", mode=0o600, gid=0)
    with monkeypatch.context() as patched:
        patched.setattr(os, call, refusing)
        fd = appended(disk, where / "install.log")
    disk.fs_write(fd, b"later\n")
    disk.fs_close(fd)
    assert Path(where / "install.log").read_bytes() == b"earlier\nlater\n"


def test_flushes_name_what_they_could_not_flush(where):
    disk = Disk()
    created(disk, where / "f")
    disk.fs_flush(where / "f")
    disk.fs_flush(where)
    with pytest.raises(FileNotFoundError) as raised:
        disk.fs_flush(where / "missing")
    assert raised.value.filename == str(where / "missing")
    os.symlink(where / "f", where / "link")
    with pytest.raises(OSError) as raised:
        disk.fs_flush(where / "link")
    assert raised.value.errno == errno.ELOOP


def test_links_renames_and_removals(where):
    disk = Disk()
    created(disk, where / "a", b"a")
    created(disk, where / "b", b"b")
    with pytest.raises(FileExistsError):
        disk.fs_link(where / "a", where / "b")
    disk.fs_link(where / "a", where / "c")
    assert os.stat(where / "c").st_ino == os.stat(where / "a").st_ino
    disk.fs_rename(where / "c", where / "b")
    assert Path(where / "b").read_bytes() == b"a"
    disk.fs_unlink(where / "a")
    assert sorted(os.listdir(where)) == ["b"]


def test_reads_refuse_a_link_and_a_fifo(where):
    disk = Disk()
    created(disk, where / "f", b"abcdef")
    fd = disk.fs_open_read(where / "f")
    assert [disk.fs_read(fd, 4), disk.fs_read(fd, 4), disk.fs_read(fd, 4)] == [
        b"abcd",
        b"ef",
        b"",
    ]
    disk.fs_close(fd)
    os.symlink(where / "f", where / "link")
    with pytest.raises(OSError) as raised:
        disk.fs_open_read(where / "link")
    assert raised.value.errno == errno.ELOOP
    os.mkfifo(where / "fifo")
    with pytest.raises(OSError) as raised:
        disk.fs_open_read(where / "fifo")
    assert (raised.value.errno, raised.value.filename) == (
        durable.NOT_REGULAR,
        str(where / "fifo"),
    )


def durable_on_disk():
    """durable over the real adapter, with counted tokens and a clock that
    never moves, so no test depends on how fast the disk is."""
    count = itertools.count(1)
    return durable.Durable(Disk(), lambda: f"{next(count):016x}", lambda: 0.0)


def test_durable_writes_and_publishes_over_the_real_disk(where):
    disk = durable_on_disk()
    with open(where / "state.json", "wb") as file:
        file.write(b"old")
    disk.write(where / "state.json", b"new", mode=0o640, gid=5)
    assert Path(where / "state.json").read_bytes() == b"new"
    assert described(where / "state.json") == (0o640, 0, 5)
    assert sorted(os.listdir(where)) == ["state.json"]
    disk.make_dir(where / "rollback")
    assert described(where / "rollback") == (0o700, 0, 0)
    with pytest.raises(FileExistsError):
        disk.publish(where / "state.json", where / "rollback")
    disk.publish(where / "state.json", where / "rollback" / "copy")


def test_durable_copies_and_compares_over_the_real_disk(where):
    disk = durable_on_disk()
    data = os.urandom(3 * 4096 + 17)
    with open(where / "database", "wb") as file:
        file.write(data)
    disk.copy_bounded(
        where / "database", where / "copy", limit=60, what="copying", chunk=4096
    )
    assert Path(where / "copy").read_bytes() == data
    assert described(where / "copy") == (0o600, 0, 0)
    assert disk.same(where / "database", where / "copy", limit=60, what="comparing")
    with open(where / "copy", "r+b") as file:
        file.seek(5000)
        file.write(b"\0" if data[5000] else b"\1")
    assert not disk.same(where / "database", where / "copy", limit=60, what="comparing")
    stopped = durable.Durable(Disk(), lambda: "t", iter(range(0, 100, 10)).__next__)
    with pytest.raises(durable.TimedOut):
        stopped.copy_bounded(
            where / "database", where / "late", limit=5, what="copying", chunk=4096
        )
    assert not os.path.lexists(where / "late")


# The install log in a /var/log of the syslog group's (B-18), on real
# directories under a scratch directory in /, as test_backup's walk tests
# make them (tmp_path is under /tmp, which the walk refuses).

# The syslog group's ID on a fresh Ubuntu 24.04; any group but root's
# shows the same here.
SYSLOG = 102


@pytest.fixture
def var_log(trusted):
    """``var/log`` under a trusted scratch directory (conftest's
    ``trusted``): ``var`` root's 0755 and ``log`` root:syslog 0775, as
    stock Ubuntu has /var/log; return the install log's path in it, its
    directory not made yet."""
    var = trusted / "var"
    os.mkdir(var, 0o755)
    os.mkdir(var / "log")
    os.chown(var / "log", 0, SYSLOG)
    os.chmod(var / "log", 0o775)
    return var / "log" / "parishkit-sync" / "install.log"


def refused_log(path):
    """The OSError opening the install log at ``path`` raises."""
    with pytest.raises(OSError) as raised:
        durable_on_disk().open_log(path, "Sync", "install log")
    return raised.value


def test_the_install_log_and_its_directory_are_made_roots_alone(var_log):
    log = durable_on_disk().open_log(var_log, "Sync", "install log")
    output.Output(
        lambda: 0,
        log=log,
        terminal=io.StringIO(),
        log_name=f"install log {var_log}",
        secrets=paths.LAYOUT.secrets,
    ).say("hello")
    log.close()
    assert Path(var_log).read_bytes() == b"1970-01-01T00:00:00Z hello\n"
    assert described(var_log) == (0o600, 0, 0)
    assert described(var_log.parent) == (0o700, 0, 0)
    # Appended to on the next run, the directory as it was.
    log = durable_on_disk().open_log(var_log, "Sync", "install log")
    log("again\n")
    log.close()
    assert Path(var_log).read_bytes().endswith(b"hello\nagain\n")


def test_a_full_log_is_rotated_by_renames_through_its_directory(var_log):
    # HT-R-030, over the real adapter's renameat: the earlier file moves
    # up, the log becomes NAME.1 (what the old descriptor writes lands
    # there), and a new log, root's alone, starts at NAME.
    disk = durable_on_disk()
    log = disk.open_log(var_log, "Sync", "install log")
    log("0123456789\n")
    Path(f"{var_log}.1").write_bytes(b"one\n")
    fresh, rotated = disk.rotate_log(log, var_log, "Sync", "install log", 11, 2)
    assert rotated is True
    log("late\n")
    fresh("new\n")
    log.close()
    fresh.close()
    assert Path(f"{var_log}.2").read_bytes() == b"one\n"
    assert Path(f"{var_log}.1").read_bytes() == b"0123456789\nlate\n"
    assert Path(var_log).read_bytes() == b"new\n"
    assert described(var_log) == (0o600, 0, 0)


def test_a_link_where_the_logs_directory_belongs_is_never_followed(var_log):
    elsewhere = var_log.parents[3] / "etc"
    os.mkdir(elsewhere, 0o700)
    os.symlink(elsewhere, var_log.parent)
    assert refused_log(var_log).errno == errno.ELOOP
    assert os.listdir(elsewhere) == []


@pytest.mark.parametrize(
    ("mode", "uid", "gid"),
    [(0o755, 0, 0), (0o750, 0, 0), (0o700, 1000, 0), (0o770, 0, SYSLOG)],
    ids=["mode-0755", "mode-0750", "owner", "syslogs"],
)
def test_a_logs_directory_not_roots_alone_is_refused(var_log, mode, uid, gid):
    # Another's directory renamed into the log's place, say, which the
    # syslog group may do in its /var/log: refused before anything is
    # opened in it.
    os.mkdir(var_log.parent)
    os.chown(var_log.parent, uid, gid)
    os.chmod(var_log.parent, mode)
    refused = refused_log(var_log)
    assert refused.errno == durable.NOT_ITS_OWN
    assert f"directory {var_log.parent} must be root's alone" in str(refused)
    assert str(refused).endswith(
        f"sudo chown root:root {var_log.parent} && sudo chmod 0700 {var_log.parent}"
    )
    assert described(var_log.parent) == (mode, uid, gid)
    assert os.listdir(var_log.parent) == []


def test_a_directory_swapped_in_after_the_make_is_refused_not_adopted(
    var_log, monkeypatch
):
    # B-18: the syslog group renames root's new directory away and puts
    # its own in its place between the make and the open. Nothing
    # re-owns or re-modes what the open finds, so it is refused and left
    # as it was, nothing made in it.
    make = Disk.fs_mkdir_plain_at

    def swapped(self, at, name, mode):
        make(self, at, name, mode)
        os.rename(var_log.parent, var_log.parent.parent / "moved")
        os.mkdir(var_log.parent, 0o700)
        os.chown(var_log.parent, 1000, SYSLOG)

    monkeypatch.setattr(Disk, "fs_mkdir_plain_at", swapped)
    refused = refused_log(var_log)
    assert refused.errno == durable.NOT_ITS_OWN
    assert f"it is 1000:{SYSLOG} with mode 0700" in str(refused)
    assert described(var_log.parent) == (0o700, 1000, SYSLOG)
    assert os.listdir(var_log.parent) == []
    # Root's own, moved away, is as the plain mkdir made it.
    assert described(var_log.parent.parent / "moved") == (0o700, 0, 0)


def test_a_logs_directory_made_in_a_setgid_var_log_is_refused(var_log):
    # The kernel gives it /var/log's group and the setgid bit: refused
    # for its group, never re-owned.
    os.chmod(var_log.parent.parent, 0o2775)
    refused = refused_log(var_log)
    assert refused.errno == durable.NOT_ITS_OWN
    assert f"it is 0:{SYSLOG} with mode 2700" in str(refused)
    assert described(var_log.parent) == (0o2700, 0, SYSLOG)


def test_an_install_log_not_roots_alone_is_refused_and_left_as_it_is(var_log):
    # Another service's, in a root:root 0700 directory renamed into place,
    # say: never re-owned or re-moded, and nothing appended.
    os.mkdir(var_log.parent, 0o700)
    var_log_path = Path(var_log)
    var_log_path.write_bytes(b"theirs\n")
    os.chown(var_log, 1000, 1000)
    os.chmod(var_log, 0o640)
    refused = refused_log(var_log)
    assert refused.errno == durable.NOT_ITS_OWN
    assert str(refused).endswith(
        f"sudo chown root:root {var_log} && sudo chmod 0600 {var_log}"
    )
    assert described(var_log) == (0o640, 1000, 1000)
    assert var_log_path.read_bytes() == b"theirs\n"


def test_a_directory_of_roots_alone_renamed_into_place_keeps_the_log_in_var_log(
    var_log,
):
    # The residual the spec names: another root:root 0700 directory of
    # /var/log renamed into the log's place passes, so the line lands
    # there, inside /var/log.
    private = var_log.parent.parent / "private"
    os.mkdir(private, 0o700)
    os.rename(private, var_log.parent)
    log = durable_on_disk().open_log(var_log, "Sync", "install log")
    log("line\n")
    log.close()
    assert os.listdir(var_log.parent.parent) == ["parishkit-sync"]
    assert Path(var_log).read_bytes() == b"line\n"


def test_a_var_its_group_may_change_is_refused(var_log):
    var = var_log.parent.parent.parent
    os.chown(var, 0, SYSLOG)
    os.chmod(var, 0o775)
    refused = refused_log(var_log)
    assert refused.errno == durable.NOT_ITS_OWN
    assert f"{var} is writable by others than root (mode 0775)" in str(refused)
    assert os.listdir(var_log.parent.parent) == []


# Free space (B-21): the real fstatvfs, through a descriptor.

SHM = "/dev/shm"  # noqa: S108
ONE_MIB = 1048576
EIGHT_MIB = 8388608


class Sampling(Disk):
    """The real adapter, keeping the figures ``fs_statvfs`` last gave."""

    def fs_statvfs(self, fd):
        self.gave = super().fs_statvfs(fd)
        return self.gave


def free(path, gave=False):
    """``Durable.room`` of the directory ``path``, opened by path here:
    its filesystem's device and the bytes free on it; with ``gave``,
    the very figures the adapter gave for that reading too."""
    disk = Sampling()
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        found = durable.Durable(disk, None, None).room(fd)
        assert found[0] == os.fstat(fd).st_dev
    finally:
        os.close(fd)
    return (*found, disk.gave) if gave else found


def test_free_space_is_the_filesystems_own_figure_for_others_than_root(trusted):
    # Against the one sample the adapter itself took, so nothing that
    # writes meanwhile matters. Where the root's filesystem keeps blocks
    # for root (ext4 does), f_bfree would be out of them.
    device, found, gave = free("/", gave=True)
    assert found == gave.f_bavail * gave.f_frsize and gave.f_blocks > 0
    assert device == os.stat("/").st_dev
    # A directory of the same filesystem is on the same device.
    assert free(trusted)[0] == device


def test_free_space_is_the_descriptors_filesystems_on_a_second_one():
    # /dev/shm is the tmpfs Docker gives every container, the one
    # second filesystem this node can count on (it cannot mount one):
    # private to the container and 64 MiB by default, as in the tier P
    # recipe and CI's job. The node requires that form and fails
    # otherwise, so a change to the job's options (the host's /dev/shm
    # shared, or one of no size, which counts no blocks) cannot drop
    # the proof below unseen. Task 8.1 checks free space on a second
    # real filesystem of a real host (#2225).
    root, (device, before, gave) = os.stat("/").st_dev, free(SHM, gave=True)
    assert device == os.stat(SHM).st_dev != root == free("/")[0], (
        "/dev/shm must be a filesystem of its own"
    )
    assert gave.f_blocks > 0, "/dev/shm must be a tmpfs with a size"
    assert before == gave.f_bavail * gave.f_frsize >= 2 * EIGHT_MIB
    fd = os.open(SHM, os.O_TMPFILE | os.O_WRONLY | os.O_CLOEXEC, 0o600)
    try:
        # 8 MiB with no name, gone at the close: that much less is free
        # there, in bytes, give or take what else may write there.
        left = memoryview(bytes(EIGHT_MIB))
        while left:
            left = left[os.write(fd, left) :]
        assert EIGHT_MIB <= before - free(SHM)[1] < EIGHT_MIB + ONE_MIB
    finally:
        os.close(fd)
    assert abs(free(SHM)[1] - before) < ONE_MIB
