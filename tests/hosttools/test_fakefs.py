"""Tests of the fake filesystem's power-cut model itself (tier L).

Each rule of the host-tooling spec's The power-cut model is checked here
directly, so durable's tests, which rely on the model, cannot pass against
a model that forgives more than a disk does.
"""

import array
import errno
import stat
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import durable

from .fakefs import CUT_LIMIT, REBOOT_LIMIT, Clock, FakeFilesystem, PowerCut, Tokens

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


def appending(fs, path):
    """Open ``path`` for appending through its directory, opened from
    ``/`` one name at a time (``fs_append_at``); return the descriptor."""
    at = fs.fs_open_dir(None, "/")
    for name in path.parent.parts[1:]:
        at = fs.fs_open_dir(at, name)
    return fs.fs_append_at(at, path.name, 0o600, 0, 0)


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
    fd = appending(fs, D / "f")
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
    fd = appending(fs, D / "f")
    fs.fs_write(fd, bytes(range(100)))
    new = b"0123456789" + bytes(range(100))
    cuts = (10, 11, 60, 109)
    prefixes = {new[:k] for k in cuts}
    zeroed = {new[:k] + bytes(110 - k) for k in cuts}
    assert found(fs, D / "f") == {new} | prefixes | zeroed


def test_reboots_past_the_limit_fail_at_once_naming_it():
    # Each unflushed thing multiplies the combinations: here 4 x 80 x 80 x
    # 2 x 2 = 102,400 (the directory's three creates, two files' 40
    # unflushed bytes, those files' owners and modes). Past REBOOT_LIMIT,
    # reboots fails before enumerating any, saying the factors, so a lost
    # flush cannot spin a test for minutes.
    fs = fresh()
    made(fs, D / "a", bytes(range(40)), sync=False)
    made(fs, D / "b", bytes(range(40)), sync=False)
    made(fs, D / "c")
    with pytest.raises(
        AssertionError, match=f"exceed REBOOT_LIMIT \\({REBOOT_LIMIT:,}\\)"
    ):
        fs.reboots()
    with pytest.raises(AssertionError, match=r"\[4, 80, 80, 2, 2\]"):
        fs.reboots()
    # Once flushed, the same tree has one state.
    fs.fs_flush(D)
    for name in "ab":
        fs.fs_flush(D / name)
    assert len(fs.reboots()) == 1


def test_flushing_a_file_by_name_keeps_its_content():
    fs = fresh()
    fs.plant(D / "f", b"old")
    fd = appending(fs, D / "f")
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


def test_appending_leaves_an_existing_files_owner_and_mode():
    # B-18: the install log is never re-owned or re-moded; durable checks
    # it instead.
    fs = fresh()
    fs.plant(D / "f", b"x", mode=0o644, uid=1000)
    fs.fs_write(appending(fs, D / "f"), b"y")
    assert fs.stat(D / "f") == ("file", 0o644, 1000, 0)
    assert fs.read(D / "f") == b"xy"


def test_an_unflushed_mode_comes_back_old_or_new():
    # A lock file another run half made (no permissions yet) is given its
    # mode: until it is flushed, a reboot finds either.
    fs = fresh()
    fs.plant(D / "f", b"", mode=0)
    fd = fs.fs_open_lock(D / "f", 0o600, 0, 0)
    assert fs.stat(D / "f") == ("file", 0o600, 0, 0)
    assert {r.stat(D / "f") for r in fs.reboots()} == {
        ("file", 0, 0, 0),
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
        (lambda fs: appending(fs, D / "link"), errno.ELOOP),
        (lambda fs: fs.fs_flush(D / "link"), errno.ELOOP),
        (lambda fs: fs.fs_open_read(D / "link"), errno.ELOOP),
        (lambda fs: fs.fs_flush(D / "missing"), errno.ENOENT),
        (lambda fs: fs.fs_link(D / "file", D / "link"), errno.EEXIST),
        (lambda fs: fs.fs_unlink(D / "missing"), errno.ENOENT),
        (lambda fs: fs.fs_mkdir(D / "file", 0o700, 0, 0), errno.EEXIST),
        (lambda fs: fs.fs_create(D / "missing" / "f", 0o600, 0, 0), errno.ENOENT),
        (lambda fs: fs.fs_close(99), errno.EBADF),
        (lambda fs: fs.fs_open_read(D / "dir"), durable.NOT_REGULAR),
        (lambda fs: appending(fs, D / "dir"), errno.EISDIR),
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
        appending(fs, D / "f")
    assert raised.value.errno == durable.HARD_LINKED
    assert raised.value.filename == "f"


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
        appending(fs, D / "p")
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


def test_a_kill_keeps_everything_but_locks_and_descriptors():
    # A killed run's next run finds what the kernel holds, flushed or
    # not; only its locks and open files are gone.
    fs = fresh()
    made(fs, D / "a", b"unflushed", sync=False)
    fs.fs_rename(D / "a", E / "b")
    fs.fs_flock(lock_file(fs), True)
    killed = fs.killed()
    assert (killed.read(D / "a"), killed.read(E / "b")) == (None, b"unflushed")
    assert killed.stat(D / "lock") == ("file", 0o600, 0, 0)
    assert killed.locks == {}
    killed.fs_flock(lock_file(killed), True)


def test_a_reboot_is_a_fake_of_the_same_kind():
    class Kind(FakeFilesystem):
        pass

    fs = Kind()
    fs.plant_dir(D)
    assert {type(r) for r in fs.reboots()} == {Kind}


# The walk's primitives: through a directory's descriptor, one name, no
# link followed, and in the power-cut model as the path ones are.


def opened(fs, path):
    """A descriptor of the directory ``path``, walked to from the root."""
    fd = fs.fs_open_dir(None, "/")
    for part in PurePosixPath(path).parts[1:]:
        fd = fs.fs_open_dir(fd, part)
    return fd


def test_a_walk_starts_at_the_root_only():
    fs = fresh()
    with pytest.raises(ValueError, match="a walk starts at /"):
        fs.fs_open_dir(None, "srv")


@pytest.mark.parametrize(
    ("plant", "number"),
    [
        (lambda fs: fs.plant_link(D / "x", D), errno.ELOOP),
        (lambda fs: fs.plant(D / "x"), errno.ENOTDIR),
        (lambda fs: fs.plant_fifo(D / "x"), errno.ENOTDIR),
        (lambda fs: None, errno.ENOENT),
    ],
    ids=["link", "file", "fifo", "missing"],
)
def test_opening_a_directory_follows_no_link(plant, number):
    fs = fresh()
    plant(fs)
    with pytest.raises(OSError) as raised:
        fs.fs_open_dir(opened(fs, D), "x")
    assert raised.value.errno == number


def test_a_descriptor_is_the_directory_it_opened_not_its_name():
    fs = fresh()
    fd = opened(fs, D)
    fs.fs_rename(D, E / "moved")
    fs.fs_mkdir_at(fd, "made", 0o700, 0, 0)
    assert fs.names(E / "moved") == ["made"]


def test_a_plain_mkdir_makes_roots_directory_and_opens_nothing():
    # B-18: mkdirat and nothing more; in a setgid parent, the parent's
    # group and the setgid bit, as Linux gives them.
    fs = fresh()
    fs.plant_dir(E / "s", mode=0o2775, gid=102)
    assert fs.fs_mkdir_plain_at(opened(fs, D), "made", 0o700) is None
    fs.fs_mkdir_plain_at(opened(fs, E / "s"), "made", 0o700)
    assert fs.stat(D / "made") == ("dir", 0o700, 0, 0)
    assert fs.stat(E / "s" / "made") == ("dir", 0o2700, 0, 102)
    with pytest.raises(FileExistsError):
        fs.fs_mkdir_plain_at(opened(fs, D), "made", 0o700)


def test_a_directory_made_through_a_descriptor_needs_its_parent_flushed():
    fs = fresh()
    at = opened(fs, D)
    fs.fs_mkdir_at(at, "work", 0o700, 10001, 10001)
    assert fs.stat(D / "work") == ("dir", 0o700, 10001, 10001)
    assert found_dirs(fs) == {True, False}
    fs.fs_fsync(at)
    assert found_dirs(fs) == {True}


def found_dirs(fs):
    """Whether each reboot finds D/work."""
    return {"work" in r.names(D) for r in fs.reboots()}


def test_a_link_of_an_open_file_is_an_operation_in_the_target():
    fs = fresh()
    fs.plant(D / "copy", b"whole")
    source, target = opened(fs, D), opened(fs, E)
    fd = fs.fs_open_read_at(source, "copy")
    fs.fs_link_open(fd, target, "named")
    assert fs.read(E / "named") == b"whole"
    assert {"named" in r.names(E) for r in fs.reboots()} == {True, False}
    fs.fs_fsync(target)
    assert {"named" in r.names(E) for r in fs.reboots()} == {True}


def test_a_link_of_an_open_file_replaces_nothing_and_ignores_its_old_name():
    fs = fresh()
    fs.plant(D / "copy", b"whole")
    fs.plant(E / "taken", b"other")
    source, target = opened(fs, D), opened(fs, E)
    fd = fs.fs_open_read_at(source, "copy")
    with pytest.raises(FileExistsError):
        fs.fs_link_open(fd, target, "taken")
    # Its old name now a link elsewhere: the open file is linked.
    fs._lookup(D).entries["aside"] = fs._lookup(D).entries.pop("copy")
    fs.plant_link(D / "copy", "/etc/shadow")
    fs.fs_link_open(fd, target, "linked")
    assert fs.read(E / "linked") == b"whole"
    assert fs.read(E / "taken") == b"other"
    # With no name left, as Linux: ENOENT.
    del fs._lookup(D).entries["aside"]
    del fs._lookup(E).entries["linked"]
    with pytest.raises(FileNotFoundError):
        fs.fs_link_open(fd, target, "gone")


def test_a_file_made_with_no_name_is_on_no_disk_until_linked_once():
    fs = fresh()
    at = opened(fs, D)
    fd = fs.fs_tmpfile_at(at, 0o600, 0, 0)
    fs.fs_write(fd, b"whole")
    assert fs.fs_pread(fd, 3, 1) == b"hol"
    assert fs.fs_fstat(fd).st_nlink == 0
    assert fs.names(D) == []
    assert {tuple(r.names(D)) for r in fs.reboots()} == {()}
    fs.fs_fsync(fd)
    fs.fs_link_open(fd, at, "named")
    assert fs.read(D / "named") == b"whole"
    assert fs.stat(D / "named") == ("file", 0o600, 0, 0)
    fs.fs_fsync(at)
    assert {r.read(D / "named") for r in fs.reboots()} == {b"whole"}
    # Linked once, it is a file like any other: with its last name gone
    # it cannot be linked again (Linux clears the state at the link).
    fs.fs_unlink_at(at, "named")
    with pytest.raises(FileNotFoundError):
        fs.fs_link_open(fd, at, "again")


def test_a_file_made_at_a_name_through_a_descriptor_is_read_write_and_exclusive():
    fs = fresh()
    fs.plant_link(D / "link", "/etc/shadow")
    at = opened(fs, D)
    fd = fs.fs_create_at(at, "made", 0o600, 0, 0)
    fs.fs_write(fd, b"abc")
    assert fs.fs_pread(fd, 2, 1) == b"bc"
    assert fs.fs_read(fd, 3) == b"abc"
    for taken in ("made", "link"):
        with pytest.raises(FileExistsError):
            fs.fs_create_at(at, taken, 0o600, 0, 0)
    # A new file's name and content are on no disk until flushed.
    assert None in {r.read(D / "made") for r in fs.reboots()}


def test_a_file_open_only_for_writing_cannot_be_read_back():
    fs = fresh()
    fd = fs.fs_create(D / "w", 0o600, 0, 0)
    with pytest.raises(OSError) as raised:
        fs.fs_pread(fd, 1, 0)
    assert raised.value.errno == errno.EBADF


def test_a_name_is_looked_at_through_a_descriptor_as_itself():
    fs = fresh()
    fs.plant(D / "copy", b"whole")
    fs.plant_link(D / "link", D / "copy")
    at = opened(fs, D)
    copy = fs.fs_stat_at(at, "copy")
    assert stat.S_ISREG(copy.st_mode) and copy.st_ino == fs._lookup(D / "copy").inode
    assert stat.S_ISLNK(fs.fs_stat_at(at, "link").st_mode)
    with pytest.raises(FileNotFoundError):
        fs.fs_stat_at(at, "gone")


def test_a_rename_through_a_descriptor_is_one_operation_in_it():
    fs = fresh()
    fs.plant(D / "log", b"new")
    fs.plant(D / "log.1", b"old")
    fs.plant_link(D / "link", "/etc/shadow")
    at = opened(fs, D)
    with pytest.raises(FileNotFoundError):
        fs.fs_rename_at(at, "gone", "log.2")
    fs.fs_rename_at(at, "log", "log.1")
    # A link is renamed as itself, never followed.
    fs.fs_rename_at(at, "link", "moved")
    assert (fs.read(D / "log.1"), fs.read(D / "log")) == (b"new", None)
    assert fs.stat(D / "moved")[0] == "link"
    assert {(r.read(D / "log"), r.read(D / "log.1")) for r in fs.reboots()} == {
        (b"new", b"old"),
        (None, b"new"),
    }


def test_a_directory_renamed_through_a_descriptor_replaces_only_an_empty_one():
    fs = fresh()
    fs.plant(D / "tree/x", b"x")
    fs.plant(D / "file")
    fs.plant_dir(D / "empty")
    fs.plant(D / "full/y")
    at = opened(fs, D)
    for old, new, number in (
        ("tree", "file", errno.ENOTDIR),
        ("file", "empty", errno.EISDIR),
        ("tree", "full", errno.ENOTEMPTY),
    ):
        with pytest.raises(OSError) as raised:
            fs.fs_rename_at(at, old, new)
        assert raised.value.errno == number
    fs.fs_rename_at(at, "tree", "empty")
    assert fs.names(D) == ["empty", "file", "full"]
    assert fs.read(D / "empty/x") == b"x"


def test_removals_through_a_descriptor_are_operations_in_it():
    fs = fresh()
    fs.plant(D / "f")
    fs.plant_dir(D / "empty")
    fs.plant_dir(D / "full")
    fs.plant(D / "full" / "x")
    at = opened(fs, D)
    for call, name, number in (
        (fs.fs_unlink_at, "empty", errno.EISDIR),
        (fs.fs_rmdir_at, "f", errno.ENOTDIR),
        (fs.fs_rmdir_at, "full", errno.ENOTEMPTY),
        (fs.fs_unlink_at, "gone", errno.ENOENT),
    ):
        with pytest.raises(OSError) as raised:
            call(at, name)
        assert raised.value.errno == number
    fs.fs_unlink_at(at, "f")
    fs.fs_rmdir_at(at, "empty")
    assert fs.names(D) == ["full"]
    assert {tuple(r.names(D)) for r in fs.reboots()} == {
        ("empty", "f", "full"),
        ("empty", "full"),
        ("full",),
    }


def test_fstat_describes_an_open_file_as_lstat_does():
    fs = fresh()
    fs.plant(D / "f", b"abc", mode=0o640, uid=7, gid=8)
    fd = fs.fs_open_read_at(opened(fs, D), "f")
    assert fs.fs_fstat(fd) == fs.fs_lstat(D / "f")
    assert fs.fs_list_dir(opened(fs, D)) == ["f"]


def test_a_placed_file_is_not_on_the_disk_until_flushed():
    # As a one-off's own write: its name and content unflushed. Its owner
    # and mode the kernel set as it made the file, so a reboot that finds
    # it finds them.
    fs = fresh()
    fs.place(D / "copy", b"SQLite", mode=0o644, uid=10001, gid=10001)
    assert fs.stat(D / "copy") == ("file", 0o644, 10001, 10001)
    assert fs.operations == []
    states = {(r.read(D / "copy"), r.stat(D / "copy")) for r in fs.reboots()}
    assert (None, None) in states
    assert (b"", ("file", 0o644, 10001, 10001)) in states
    assert {meta for _, meta in states if meta} == {("file", 0o644, 10001, 10001)}
    fs.fs_flush(D / "copy")
    fs.fs_flush(D)
    assert {r.read(D / "copy") for r in fs.reboots()} == {b"SQLite"}


def test_a_file_placed_fresh_is_another_file_and_truncated_the_same_one():
    # write_by's two cases: curl's -o writing in place, and a program
    # that unlinks the name and makes its own file there.
    fs = fresh()
    fs.plant(D / "f", mode=0o755)
    inode = fs.fs_lstat(D / "f").st_ino
    fs.place(D / "f", b"in place", truncate=True)
    assert (fs.fs_lstat(D / "f").st_ino, fs.stat(D / "f")) == (
        inode,
        ("file", 0o755, 0, 0),
    )
    fs.place(D / "f", b"another", mode=0o644, fresh=True)
    assert fs.fs_lstat(D / "f").st_ino != inode
    assert (fs.read(D / "f"), fs.stat(D / "f")) == (b"another", ("file", 0o644, 0, 0))
    # The unlink is unflushed too: a reboot may find either file.
    assert {r.read(D / "f") for r in fs.reboots()} >= {b"in place", b"another"}


# Filesystems: a device number and free space each (``mount``).


def figures(fs, path):
    """The device of the directory ``path``, and of its filesystem's
    figures the blocks free to others, a block's size, the blocks free
    with root's, and the preferred size of a read."""
    fd = opened(fs, path)
    found = fs.fs_statvfs(fd)
    return (
        fs.fs_fstat(fd).st_dev,
        *(found.f_bavail, found.f_frsize, found.f_bfree, found.f_bsize),
    )


def test_everything_is_on_one_filesystem_until_another_is_mounted():
    fs = fresh()
    fs.plant(D / "f")
    assert {fs.fs_lstat(path).st_dev for path in ("/", "/srv", D, D / "f", E)} == {0}
    # 100 GiB free to others than root, in blocks of 4096 bytes; root's
    # reserve is in f_bfree alone, and f_bsize is no unit of either.
    assert figures(fs, D) == (0, 26214400, 4096, 26240000, 65536)
    assert fs.fs_statvfs(opened(fs, "/")).f_blocks == 52480000


def test_a_mounted_directory_and_all_below_it_are_a_filesystem_of_their_own():
    fs = fresh()
    fs.plant(D / "old")
    fs.plant_dir(D / "sub")
    assert fs.mount(D, 8192) == 1 and fs.mount("/var/new", 3, block=1) == 2
    # What was there, and what is made there afterwards, each way.
    fs.plant(D / "new" / "planted")
    fs.plant_link(D / "link", "anywhere")
    fs.plant_fifo(D / "fifo")
    fs.place(D / "placed")
    made(fs, D / "made")
    for name in ("old", "sub", "new", "new/planted", "link", "fifo", "placed", "made"):
        assert fs.fs_lstat(D / name).st_dev == 1, name
    unnamed = fs.fs_tmpfile_at(opened(fs, D / "sub"), 0o600, 0, 0)
    assert fs.fs_fstat(unnamed).st_dev == 1 and fs.fs_statvfs(unnamed).f_bavail == 2
    assert figures(fs, D / "sub") == (1, 2, 4096, 25602, 65536)
    assert figures(fs, "/var/new") == (2, 3, 1, 25603, 16)
    # Nothing beside or above it is.
    assert figures(fs, E) == figures(fs, "/var") == (0, 26214400, 4096, 26240000, 65536)
    fs.fs_flush(D)
    for rebooted in fs.reboots():
        assert figures(rebooted, D / "sub") == (1, 2, 4096, 25602, 65536)
        assert rebooted.fs_lstat(D / "old").st_dev == 1
        assert figures(rebooted, "/var/new")[:2] == (2, 3)
    # Mounted again, the whole of it is another filesystem.
    assert fs.mount("/", 4096) == 3
    assert figures(fs, D) == figures(fs, "/") == (3, 1, 4096, 25601, 65536)


def test_statvfs_is_an_operation_through_an_open_descriptor_and_can_fail():
    fs = fresh()
    fd = opened(fs, D)
    fs.failures[len(fs.operations)] = OSError(errno.EIO, "I/O error")
    with pytest.raises(OSError, match="I/O error"):
        fs.fs_statvfs(fd)
    assert fs.operations[-1] == ("fs_statvfs", fd)
    fs.fs_close(fd)
    with pytest.raises(OSError) as raised:
        fs.fs_statvfs(fd)
    assert raised.value.errno == errno.EBADF
    with pytest.raises(AssertionError, match="4097 bytes are not whole 4096-byte"):
        fs.mount(D, 4097)
    # A filesystem with no size (a tmpfs mounted with none) counts nothing.
    fs.space[0] = (None, 4096)
    assert tuple(fs.fs_statvfs(opened(fs, D)))[:8] == (65536, 4096, 0, 0, 0, 0, 0, 0)


def test_a_name_removed_but_not_flushed_is_mounted_with_its_directory():
    # The disk still holds it, so a reboot may find it: on the mounted
    # filesystem, as everything else there.
    fs = fresh()
    fs.plant(D / "gone")
    fs.fs_unlink(D / "gone")
    fs.place(D / "new")
    assert fs.mount(D, 4096) == 1 == fs.fs_lstat(D / "new").st_dev
    kept = [r for r in fs.reboots() if r.read(D / "gone") is not None]
    assert [r.fs_lstat(D / "gone").st_dev for r in kept] == [1]


def test_a_file_made_and_removed_unflushed_is_mounted_with_its_directory():
    # Neither the running system nor the disk holds it, only the two
    # operations not yet flushed: a reboot that keeps the making alone
    # finds it, on the mounted filesystem.
    fs = fresh()
    fs.place(D / "brief")
    fs.fs_unlink(D / "brief")
    assert fs.mount(D, 4096) == 1
    kept = [r for r in fs.reboots() if r.read(D / "brief") is not None]
    assert [r.fs_lstat(D / "brief").st_dev for r in kept] == [1]
