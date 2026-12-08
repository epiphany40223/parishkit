"""Tests of the fake filesystem's power-cut model itself (tier L).

Each rule of the host-tooling spec's The power-cut model is checked here
directly, so durable's tests, which rely on the model, cannot pass against
a model that forgives more than a disk does.
"""

import array
import errno
from pathlib import PurePosixPath

import pytest

from parishkit.sync.host import durable

from .fakefs import CUT_LIMIT, Clock, FakeFilesystem, PowerCut, Tokens

D = PurePosixPath("/srv/d")
E = PurePosixPath("/srv/e")


def fresh():
    """A fake with two empty directories, on the disk."""
    fs = FakeFilesystem()
    fs.plant_dir(D)
    fs.plant_dir(E)
    return fs


def made(fs, path, data=b"content!", sync=True):
    """Create a file, write ``data`` and (by default) flush it."""
    fd = fs.fs_create(path, 0o600, 0, 0)
    fs.fs_write(fd, data)
    if sync:
        fs.fs_fsync(fd)
    fs.fs_close(fd)


def found(fs, path):
    """What the reboots find at ``path``: a set of contents, None absent."""
    return {rebooted.read(path) for rebooted in fs.reboots()}


def test_what_is_on_the_disk_survives_as_it_is():
    fs = fresh()
    fs.plant(D / "f", b"old")
    (rebooted,) = fs.reboots()
    assert rebooted.snapshot() == fs.snapshot()


def test_a_new_files_name_and_content_may_both_be_lost():
    fs = fresh()
    made(fs, D / "f", b"content!", sync=False)
    # Absent, or there with any prefix of its content, none and all
    # included, or at its size with any prefix written and the rest zeros,
    # all zeros included (the size committed, no data).
    prefixes = {b"content!"[:k] for k in range(9)}
    zeroed = {b"content!"[:k] + bytes(8 - k) for k in range(8)}
    assert bytes(8) in zeroed
    assert found(fs, D / "f") == {None} | prefixes | zeroed


def test_flushing_a_file_does_not_flush_its_name():
    fs = fresh()
    made(fs, D / "f")
    assert found(fs, D / "f") == {None, b"content!"}


def test_flushing_the_directory_keeps_the_name():
    fs = fresh()
    made(fs, D / "f")
    fs.fs_flush(D)
    assert found(fs, D / "f") == {b"content!"}


def test_an_unflushed_append_keeps_what_was_flushed():
    # The flushed content is on the disk: an append comes back cut short
    # or zero-filled only past it, never shorter.
    fs = fresh()
    fs.plant(D / "f", b"old content")
    fd = fs.fs_append(D / "f", 0o600, 0, 0)
    fs.fs_write(fd, b" and more")
    new = b"old content and more"
    prefixes = {new[:k] for k in range(11, 21)}
    zeroed = {new[:k] + bytes(20 - k) for k in range(11, 20)}
    assert found(fs, D / "f") == prefixes | zeroed
    fs.fs_fsync(fd)
    assert found(fs, D / "f") == {new}


def test_long_new_content_is_cut_at_a_sample_of_prefixes():
    fs = fresh()
    new = bytes(range(100))
    assert len(new) > CUT_LIMIT
    made(fs, D / "f", new, sync=False)
    fs.fs_flush(D)
    cuts = (0, 1, 50, 99)
    prefixes = {new[:k] for k in cuts}
    zeroed = {new[:k] + bytes(100 - k) for k in cuts}
    assert found(fs, D / "f") == {new} | prefixes | zeroed


def test_a_long_append_is_cut_at_a_sample_past_what_was_flushed():
    fs = fresh()
    fs.plant(D / "f", b"0123456789")
    fd = fs.fs_append(D / "f", 0o600, 0, 0)
    fs.fs_write(fd, bytes(range(100)))
    new = b"0123456789" + bytes(range(100))
    cuts = (10, 11, 60, 109)
    prefixes = {new[:k] for k in cuts}
    zeroed = {new[:k] + bytes(110 - k) for k in cuts}
    assert found(fs, D / "f") == {new} | prefixes | zeroed


def test_flushing_a_file_by_name_keeps_its_content():
    fs = fresh()
    fs.plant(D / "f", b"old")
    fd = fs.fs_append(D / "f", 0o600, 0, 0)
    fs.fs_write(fd, b"+new")
    fs.fs_flush(D / "f")
    assert found(fs, D / "f") == {b"old+new"}


def test_each_directory_keeps_an_in_order_prefix_of_its_operations():
    fs = fresh()
    for name in "abc":
        made(fs, D / name)
    kept = {tuple(rebooted.names(D)) for rebooted in fs.reboots()}
    assert kept == {(), ("a",), ("a", "b"), ("a", "b", "c")}


def test_directories_keep_their_prefixes_independently():
    fs = fresh()
    made(fs, D / "f")
    made(fs, E / "g")
    kept = {
        (rebooted.read(D / "f") is not None, rebooted.read(E / "g") is not None)
        for rebooted in fs.reboots()
    }
    assert kept == {(False, False), (True, False), (False, True), (True, True)}


def test_a_rename_within_a_directory_is_one_operation():
    fs = fresh()
    fs.plant(D / "f", b"old")
    made(fs, D / "f.tmp", b"new")
    fs.fs_rename(D / "f.tmp", D / "f")
    states = {(r.read(D / "f"), r.read(D / "f.tmp")) for r in fs.reboots()}
    assert states == {(b"old", None), (b"old", b"new"), (b"new", None)}


def test_a_rename_between_directories_is_an_operation_in_each():
    fs = fresh()
    fs.plant(D / "f", b"x")
    fs.fs_rename(D / "f", E / "f")
    kept = {
        (rebooted.read(D / "f") is not None, rebooted.read(E / "f") is not None)
        for rebooted in fs.reboots()
    }
    assert kept == {(False, False), (True, False), (False, True), (True, True)}


def test_a_lost_directory_takes_what_is_in_it():
    fs = fresh()
    fs.fs_mkdir(D / "sub", 0o700, 0, 0)
    made(fs, D / "sub" / "f")
    fs.fs_flush(D / "sub")
    states = {
        (r.stat(D / "sub"), r.read(D / "sub" / "f") if r.stat(D / "sub") else None)
        for r in fs.reboots()
    }
    assert states == {(None, None), (("dir", 0o700, 0, 0), b"content!")}


def test_unflushed_owners_and_modes_come_back_old_new_or_between():
    fs = fresh()
    fs.plant(D / "f", b"x", mode=0o644, uid=1000)
    fd = fs.fs_append(D / "f", 0o600, 0, 0)
    assert fs.stat(D / "f") == ("file", 0o600, 0, 0)
    # Between: the new owner, set first, with the old mode.
    assert {r.stat(D / "f") for r in fs.reboots()} == {
        ("file", 0o644, 1000, 0),
        ("file", 0o644, 0, 0),
        ("file", 0o600, 0, 0),
    }
    fs.fs_fsync(fd)
    assert {r.stat(D / "f") for r in fs.reboots()} == {("file", 0o600, 0, 0)}


def test_a_new_file_unflushed_may_come_back_with_no_permissions():
    fs = fresh()
    fd = fs.fs_create(D / "f", 0o640, 0, 5)
    fs.fs_flush(D)
    assert {r.stat(D / "f") for r in fs.reboots()} == {
        ("file", 0, 0, 0),
        ("file", 0, 0, 5),
        ("file", 0o640, 0, 5),
    }
    fs.fs_fsync(fd)
    assert {r.stat(D / "f") for r in fs.reboots()} == {("file", 0o640, 0, 5)}


def test_a_new_directory_unflushed_comes_back_as_the_adapter_makes_it():
    fs = fresh()
    fs.fs_mkdir(D / "sub", 0o750, 5, 5)
    fs.fs_flush(D)
    assert {r.stat(D / "sub") for r in fs.reboots()} == {
        ("dir", 0o700, 0, 0),
        ("dir", 0o700, 5, 5),
        ("dir", 0o750, 5, 5),
    }


def test_new_files_in_a_setgid_directory_come_back_with_its_group():
    fs = fresh()
    fs.plant_dir(D / "sg", mode=0o2775, gid=7)
    fs.fs_create(D / "sg" / "f", 0o640, 0, 5)
    fs.fs_mkdir(D / "sg" / "sub", 0o750, 0, 5)
    fs.fs_flush(D / "sg")
    states = {(r.stat(D / "sg" / "f"), r.stat(D / "sg" / "sub")) for r in fs.reboots()}
    assert {f for f, _ in states} == {
        ("file", 0, 0, 7),
        ("file", 0, 0, 5),
        ("file", 0o640, 0, 5),
    }
    assert {sub for _, sub in states} == {
        ("dir", 0o2700, 0, 7),
        ("dir", 0o2700, 0, 5),
        ("dir", 0o750, 0, 5),
    }


def test_writes_take_a_byte_view_of_any_buffer():
    # A typed view, written a few bytes at a time as a short write
    # would: moved on by bytes, not by items.
    fs = fresh()
    fs.short = 3
    data = array.array("I", range(1, 9))
    made(fs, D / "f", memoryview(data))
    assert fs.read(D / "f") == data.tobytes()
    assert fs.operations[1] == ("fs_write", 3, len(data.tobytes()))


def test_paths_must_be_absolute():
    fs = fresh()
    with pytest.raises(ValueError, match="absolute"):
        fs.fs_create(PurePosixPath("srv/d/f"), 0o600, 0, 0)
    with pytest.raises(ValueError, match="absolute"):
        fs.plant("srv/d/f")


def test_a_hard_link_shares_its_files_content():
    fs = fresh()
    fs.plant(D / "f", b"x")
    fs.fs_link(D / "f", D / "g")
    fs.fs_unlink(D / "f")
    fs.fs_flush(D)
    assert {(r.read(D / "f"), r.read(D / "g")) for r in fs.reboots()} == {(None, b"x")}


def test_unflushed_links_and_unlinks_are_namespace_operations():
    fs = fresh()
    fs.plant(D / "a", b"x")
    fs.fs_link(D / "a", D / "b")
    fs.fs_unlink(D / "a")
    kept = {tuple(rebooted.names(D)) for rebooted in fs.reboots()}
    assert kept == {("a",), ("a", "b"), ("b",)}


def test_states_differ_by_which_names_share_a_file():
    # a and b hold the same bytes; b is replaced by a second name for a.
    # Keeping none of D's operations and keeping both give the same names
    # and bytes, but only in the second do a and b share a file.
    fs = fresh()
    fs.plant(D / "a", b"same")
    fs.plant(D / "b", b"same")
    fs.fs_unlink(D / "b")
    fs.fs_link(D / "a", D / "b")
    both = [r for r in fs.reboots() if r.names(D) == ["a", "b"]]
    assert len(both) == 2
    for rebooted in both:
        rebooted.grow(D / "a", b"+")
    assert {r.read(D / "b") for r in both} == {b"same", b"same+"}


def test_a_failed_operation_raises_and_changes_nothing():
    fs = fresh()
    fs.failures[1] = OSError(errno.ENOSPC, "No space left on device")
    fd = fs.fs_create(D / "f", 0o600, 0, 0)
    with pytest.raises(OSError, match="No space"):
        fs.fs_write(fd, b"data")
    assert fs.read(D / "f") == b""
    fs.fs_write(fd, b"data")
    assert fs.read(D / "f") == b"data"
    assert fs.operation_names() == ["fs_create", "fs_write", "fs_write"]


def test_a_power_cut_stops_that_operation_and_every_later_one():
    fs = fresh()
    fs.plant(D / "f", b"old")
    made(fs, D / "t", b"new")
    fs.fs_flush(D)
    fs.cut_at = len(fs.operations)
    with pytest.raises(PowerCut):
        fs.fs_rename(D / "t", D / "f")
    with pytest.raises(PowerCut):
        fs.fs_flush(D)
    assert fs.read(D / "f") == b"old"
    assert found(fs, D / "f") == {b"old"}


def scenario():
    """A fixed run, for the determinism check."""
    fs = fresh()
    fs.plant(D / "f", b"old")
    made(fs, D / "t", b"new", sync=False)
    fs.fs_rename(D / "t", E / "f")
    fs.fs_mkdir(D / "sub", 0o700, 0, 0)
    return fs.operations, [r.snapshot() for r in fs.reboots()]


def test_the_model_is_deterministic():
    assert scenario() == scenario()


@pytest.mark.parametrize(
    ("call", "number"),
    [
        (lambda fs: fs.fs_create(D / "file", 0o600, 0, 0), errno.EEXIST),
        (lambda fs: fs.fs_create(D / "link", 0o600, 0, 0), errno.EEXIST),
        (lambda fs: fs.fs_append(D / "link", 0o600, 0, 0), errno.ELOOP),
        (lambda fs: fs.fs_flush(D / "link"), errno.ELOOP),
        (lambda fs: fs.fs_open_read(D / "link"), errno.ELOOP),
        (lambda fs: fs.fs_flush(D / "missing"), errno.ENOENT),
        (lambda fs: fs.fs_link(D / "file", D / "link"), errno.EEXIST),
        (lambda fs: fs.fs_unlink(D / "missing"), errno.ENOENT),
        (lambda fs: fs.fs_mkdir(D / "file", 0o700, 0, 0), errno.EEXIST),
        (lambda fs: fs.fs_create(D / "missing" / "f", 0o600, 0, 0), errno.ENOENT),
        (lambda fs: fs.fs_close(99), errno.EBADF),
        (lambda fs: fs.fs_open_read(D / "dir"), durable.NOT_REGULAR),
        (lambda fs: fs.fs_append(D / "dir", 0o600, 0, 0), errno.EISDIR),
        (lambda fs: fs.fs_rename(D / "dir", D / "file"), errno.ENOTDIR),
        (lambda fs: fs.fs_rename(D / "file", D / "dir"), errno.EISDIR),
        (lambda fs: fs.fs_rename(D / "dir", D / "full"), errno.ENOTEMPTY),
        (lambda fs: fs.fs_rename(D / "full", D / "full" / "in"), errno.EINVAL),
        (lambda fs: fs.fs_open_lock(D / "link", 0o600, 0, 0), errno.ELOOP),
        (lambda fs: fs.fs_open_lock(D / "dir", 0o600, 0, 0), errno.EISDIR),
        (lambda fs: fs.fs_open_lock(D / "file", 0o644, 0, 0), durable.NOT_ITS_OWN),
        (lambda fs: fs.fs_open_lock(D / "file", 0o600, 0, 5), durable.NOT_ITS_OWN),
        (lambda fs: fs.fs_flock(99, True), errno.EBADF),
    ],
)
def test_the_fake_refuses_as_the_system_does(call, number):
    fs = fresh()
    fs.plant(D / "file", b"x")
    fs.plant_link(D / "link", D / "file")
    fs.plant_dir(D / "dir")
    fs.plant(D / "full" / "x", b"x")
    before = fs.snapshot()
    with pytest.raises(OSError) as raised:
        call(fs)
    assert raised.value.errno == number
    assert fs.snapshot() == before


def test_a_directory_may_replace_an_empty_one():
    fs = fresh()
    fs.plant(D / "dir" / "x", b"x")
    fs.plant_dir(D / "empty")
    fs.fs_rename(D / "dir", D / "empty")
    assert fs.names(D) == ["empty"] and fs.read(D / "empty" / "x") == b"x"


def test_a_file_with_two_names_is_refused_for_appending():
    fs = fresh()
    fs.plant(D / "f", b"x")
    fs.fs_link(D / "f", E / "g")
    with pytest.raises(OSError) as raised:
        fs.fs_append(D / "f", 0o600, 0, 0)
    assert raised.value.errno == durable.HARD_LINKED
    assert raised.value.filename == str(D / "f")


def test_a_link_inside_a_path_is_refused_not_followed():
    fs = fresh()
    fs.plant_link(D / "elsewhere", E)
    with pytest.raises(NotImplementedError, match="follows no link"):
        fs.fs_create(D / "elsewhere" / "f", 0o600, 0, 0)


def test_reads_follow_their_descriptor():
    fs = fresh()
    fs.plant(D / "f", b"abcdef")
    fd = fs.fs_open_read(D / "f")
    assert [fs.fs_read(fd, 4), fs.fs_read(fd, 4), fs.fs_read(fd, 4)] == [
        b"abcd",
        b"ef",
        b"",
    ]


def test_the_clock_and_tokens_are_scripted():
    clock = Clock(start=5.0, step=2.0)
    assert [clock(), clock()] == [5.0, 7.0]
    tokens = Tokens("a" * 16)
    assert [tokens(), tokens(), tokens()] == [
        "a" * 16,
        "0000000000000001",
        "0000000000000002",
    ]


# Lock files (R-LCK-6, R-LCK-7): what flock does, per open file.


def lock_file(fs, path=D / "lock"):
    """Open a lock file as durable does: root's 0600."""
    return fs.fs_open_lock(path, 0o600, 0, 0)


@pytest.mark.parametrize(
    ("first", "second", "taken"),
    [
        (True, True, False),
        (True, False, False),
        (False, True, False),
        (False, False, True),
    ],
    ids=[
        "exclusive-exclusive",
        "exclusive-shared",
        "shared-exclusive",
        "shared-shared",
    ],
)
def test_two_descriptors_conflict_as_two_processes_do(first, second, taken):
    fs = fresh()
    one, two = lock_file(fs), lock_file(fs)
    fs.fs_flock(one, first)
    if taken:
        fs.fs_flock(two, second)
    else:
        with pytest.raises(BlockingIOError) as raised:
            fs.fs_flock(two, second)
        assert raised.value.errno == errno.EWOULDBLOCK
    # Closing the first frees it; the second's try then succeeds.
    fs.fs_close(one)
    fs.fs_flock(two, second)


def test_a_failed_conversion_leaves_no_lock_and_asking_again_keeps_one():
    # As Linux's flock: the shared lock goes before the exclusive one is
    # tried, so a conversion that fails leaves the descriptor unlocked
    # (process/test_locks.py shows the real adapter doing the same).
    fs = fresh()
    one, two, three = lock_file(fs), lock_file(fs), lock_file(fs)
    fs.fs_flock(one, False)
    fs.fs_flock(two, False)
    with pytest.raises(BlockingIOError):
        fs.fs_flock(two, True)
    fs.fs_close(one)
    fs.fs_flock(three, True)  # two holds nothing now
    # Asking again for the lock a descriptor holds keeps it.
    fs.fs_flock(three, True)
    with pytest.raises(BlockingIOError):
        fs.fs_flock(two, False)


def test_a_new_lock_file_is_roots_0600_and_no_reboot_keeps_a_lock():
    fs = fresh()
    fs.fs_flock(lock_file(fs), True)
    assert fs.stat(D / "lock") == ("file", 0o600, 0, 0)
    # Nothing of it is flushed (/run is a tmpfs, which a reboot empties),
    # so a reboot may lose it; and no reboot finds it locked.
    rebooted = fs.reboots()
    assert None in {r.stat(D / "lock") for r in rebooted}
    assert all(r.locks == {} for r in rebooted)


def test_a_note_written_over_a_lock_files_disk_content_is_not_an_outcome():
    # A note is written in place, not appended. On the disk (planted here)
    # the file has an older note; the new one is no outcome a reboot
    # models (the real lock files are on a tmpfs): a reboot finds the old.
    fs = fresh()
    fs.plant(D / "lock", b"older host command, process 7".ljust(64))
    fd = lock_file(fs)
    fs.fs_flock(fd, True)
    fs.fs_write(fd, b"parishkit-sync backup, process 9".ljust(64))
    assert {r.read(D / "lock") for r in fs.reboots()} == {
        b"older host command, process 7".ljust(64)
    }


def test_a_lock_file_with_two_names_is_refused():
    fs = fresh()
    lock_file(fs)
    fs.fs_link(D / "lock", E / "other")
    with pytest.raises(OSError) as raised:
        lock_file(fs)
    assert raised.value.errno == durable.HARD_LINKED


# Listing a directory and lstat, for R-DUR-26's sweep.


def test_a_listing_is_what_the_running_system_sees():
    fs = fresh()
    made(fs, D / "a", sync=False)
    fs.plant(D / "b")
    fs.plant_dir(D / "c")
    assert sorted(fs.fs_list(D)) == ["a", "b", "c"]
    assert fs.operations[-1] == ("fs_list", D)


@pytest.mark.parametrize(
    ("plant", "number"),
    [
        (lambda fs: fs.plant_link(D / "x", E), errno.ELOOP),
        (lambda fs: fs.plant(D / "x"), errno.ENOTDIR),
        (lambda fs: fs.plant_fifo(D / "x"), errno.ENOTDIR),
        (lambda fs: None, errno.ENOENT),
    ],
)
def test_a_listing_follows_no_link_and_lists_only_a_directory(plant, number):
    fs = fresh()
    plant(fs)
    with pytest.raises(OSError) as raised:
        fs.fs_list(D / "x")
    assert raised.value.errno == number


def test_lstat_describes_each_kind_its_owner_and_its_names():
    fs = fresh()
    fs.plant(D / "f", b"four", mode=0o640, uid=3, gid=5)
    fs.fs_link(D / "f", D / "g")
    fs.plant_link(D / "l", "/target")
    fs.plant_fifo(D / "p", mode=0o600)
    found = fs.fs_lstat(D / "f")
    assert (found.st_mode, found.st_uid, found.st_gid) == (0o100640, 3, 5)
    assert (found.st_nlink, found.st_size) == (2, 4)
    assert fs.fs_lstat(D / "l").st_mode == 0o120777
    assert fs.fs_lstat(D / "l").st_size == len("/target")
    assert fs.fs_lstat(D / "p").st_mode == 0o010600
    assert fs.fs_lstat(D).st_mode == 0o040755
    with pytest.raises(FileNotFoundError):
        fs.fs_lstat(D / "missing")
    assert fs.operation_names()[-5:] == ["fs_lstat"] * 5


def test_a_fifo_is_kept_by_a_reboot_and_never_appended_to():
    fs = fresh()
    fs.plant_fifo(D / "p", mode=0o640)
    assert [r.stat(D / "p") for r in fs.reboots()] == [("fifo", 0o640, 0, 0)]
    # As Linux, with no one reading it: the non-blocking open fails.
    with pytest.raises(OSError) as raised:
        fs.fs_append(D / "p", 0o600, 0, 0)
    assert raised.value.errno == errno.ENXIO
    fs.fs_unlink(D / "p")
    assert fs.names(D) == []


@pytest.mark.parametrize(
    ("call", "number"),
    [
        (lambda fs, p: fs.fs_open_lock(p, 0o600, 0, 0), durable.NOT_REGULAR),
        (lambda fs, p: fs.fs_flush(p), errno.EINVAL),
        (lambda fs, p: fs.fs_open_read(p), durable.NOT_REGULAR),
    ],
)
def test_a_fifo_is_refused_as_the_real_primitives_refuse_it(call, number):
    # Disk opens a FIFO read-write or read-only (non-blocking) and then
    # refuses it after fstat, or fsync fails on it with EINVAL.
    fs = fresh()
    fs.plant_fifo(D / "p")
    with pytest.raises(OSError) as raised:
        call(fs, D / "p")
    assert raised.value.errno == number
    assert fs.stat(D / "p") == ("fifo", 0o600, 0, 0)


@pytest.mark.parametrize(
    "call",
    [lambda fs, p: fs.fs_lstat(p), lambda fs, p: fs.fs_list(p)],
)
def test_a_path_through_a_file_is_not_a_directory_never_missing(call):
    fs = fresh()
    fs.plant(D / "f")
    with pytest.raises(OSError) as raised:
        call(fs, D / "f" / "x")
    assert raised.value.errno == errno.ENOTDIR
    with pytest.raises(FileNotFoundError):
        call(fs, D / "missing" / "x")


def test_each_node_has_its_own_inode_a_reboot_keeps():
    fs = fresh()
    fs.plant(D / "a")
    fs.plant(D / "b")
    fs.fs_link(D / "a", D / "c")
    fs.fs_flush(D)
    found = {name: fs.fs_lstat(D / name).st_ino for name in "abc"}
    assert found["a"] == found["c"] != found["b"]
    assert len({found["a"], found["b"], fs.fs_lstat(D).st_ino}) == 3
    (rebooted,) = fs.reboots()
    assert {name: rebooted.fs_lstat(D / name).st_ino for name in "abc"} == found


def test_a_reboot_is_a_fake_of_the_same_kind():
    class Kind(FakeFilesystem):
        pass

    fs = Kind()
    fs.plant_dir(D)
    assert {type(r) for r in fs.reboots()} == {Kind}
