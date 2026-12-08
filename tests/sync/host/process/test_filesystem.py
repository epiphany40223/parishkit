"""The real filesystem adapter, and durable over it, on a real disk (tier P).

``host.Disk`` against real files in a temporary directory: exclusive
creation, owners and modes, links never followed, a setgid bit cleared,
flushes that fail by name, and durable's writes, copies and the install
log end to end. It changes owners, so it runs as root, as its CI job's
container does.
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

from parishkit.sync.host import durable, output  # noqa: E402
from parishkit.sync.host.host import Disk  # noqa: E402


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


def test_appending_makes_and_keeps_the_file_roots_alone(where):
    disk = Disk()
    path = where / "install.log"
    with open(path, "wb") as file:
        file.write(b"earlier\n")
    os.chmod(path, 0o644)
    os.chown(path, 1000, 1000)
    fd = disk.fs_append(path, 0o600, 0, 0)
    disk.fs_write(fd, b"later\n")
    disk.fs_close(fd)
    assert described(path) == (0o600, 0, 0)
    assert Path(path).read_bytes() == b"earlier\nlater\n"


def test_appending_refuses_a_link_a_fifo_and_a_directory(where):
    disk = Disk()
    os.symlink(where / "target", where / "link")
    with pytest.raises(OSError) as raised:
        disk.fs_append(where / "link", 0o600, 0, 0)
    assert raised.value.errno == errno.ELOOP
    assert not os.path.lexists(where / "target")
    # A FIFO with no reader would block an ordinary open for writing.
    os.mkfifo(where / "fifo")
    with pytest.raises(OSError):
        disk.fs_append(where / "fifo", 0o600, 0, 0)
    with pytest.raises(OSError) as raised:
        disk.fs_append(PurePosixPath("/dev/null"), 0o600, 0, 0)
    assert (raised.value.errno, raised.value.filename) == (
        durable.NOT_REGULAR,
        "/dev/null",
    )
    os.mkdir(where / "directory")
    with pytest.raises(OSError):
        disk.fs_append(where / "directory", 0o600, 0, 0)


def test_appending_refuses_a_file_with_another_name(where):
    disk = Disk()
    created(disk, where / "install.log")
    os.link(where / "install.log", where / "elsewhere")
    with pytest.raises(OSError) as raised:
        disk.fs_append(where / "install.log", 0o600, 0, 0)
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
            disk.fs_append(where / "new.log", 0o600, 0, 0)
    assert {
        created_error.value.errno,
        made_error.value.errno,
        log_error.value.errno,
    } == {errno.ENOSPC}
    assert os.listdir(where) == []


@pytest.mark.parametrize("call", ["fchown", "fchmod"])
def test_an_existing_log_is_kept_if_its_owner_or_mode_fails(where, monkeypatch, call):
    disk = Disk()
    created(disk, where / "install.log", b"earlier\n")
    with monkeypatch.context() as patched:
        patched.setattr(os, call, refusing)
        with pytest.raises(OSError):
            disk.fs_append(where / "install.log", 0o600, 0, 0)
    assert Path(where / "install.log").read_bytes() == b"earlier\n"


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


def test_durable_writes_publishes_and_logs_over_the_real_disk(where):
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
    log = disk.open_log(where / "install.log")
    output.Output(lambda: 0, log=log, terminal=io.StringIO()).say("hello")
    log.close()
    assert Path(where / "install.log").read_bytes() == b"1970-01-01T00:00:00Z hello\n"
    assert described(where / "install.log") == (0o600, 0, 0)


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
