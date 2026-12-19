"""The real adapter's listing and ``lstat``, and the sweep over them (tier P).

``host.Disk``'s ``fs_list`` and ``fs_lstat`` against real files in a
temporary directory: no link followed, each kind described as itself;
and the sweep's first pass (``state.leftovers``, over a table of the
test's own), durable's checked removal, reads and removals over the
real disk. Nothing here gives a file another owner (the one write gives
its file the runner's own IDs), so it needs no root.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import errno  # noqa: E402
import itertools  # noqa: E402
import os  # noqa: E402
import stat  # noqa: E402
from pathlib import Path, PurePosixPath  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import durable  # noqa: E402
from parishkit.hosttools.host import Disk, Host  # noqa: E402
from parishkit.sync.host import oneoff, state  # noqa: E402


@pytest.fixture
def where(tmp_path):
    """A temporary directory, as the PurePosixPath durable is given."""
    return PurePosixPath(tmp_path)


def durable_on_disk():
    """durable over the real adapter, with counted tokens."""
    count = itertools.count(1)
    return durable.Durable(Disk(), lambda: f"{next(count):016x}", lambda: 0.0)


def test_a_listing_names_everything_in_a_directory(where):
    Path(where / "f").write_bytes(b"x")
    os.mkdir(where / "d")
    os.symlink(where / "f", where / "l")
    os.mkfifo(where / "p")
    assert sorted(Disk().fs_list(where)) == ["d", "f", "l", "p"]


@pytest.mark.parametrize(
    ("make", "number"), [("link", errno.ELOOP), ("file", errno.ENOTDIR)]
)
def test_a_listing_follows_no_link_and_lists_only_a_directory(where, make, number):
    os.mkdir(where / "real")
    if make == "link":
        os.symlink(where / "real", where / "x")
    else:
        Path(where / "x").write_bytes(b"x")
    with pytest.raises(OSError) as raised:
        Disk().fs_list(where / "x")
    assert raised.value.errno == number
    with pytest.raises(FileNotFoundError):
        Disk().fs_list(where / "missing")


def test_lstat_describes_a_link_as_itself(where):
    Path(where / "f").write_bytes(b"four")
    os.symlink(where / "f", where / "l")
    os.mkfifo(where / "p")
    disk = Disk()
    assert stat.S_ISREG(disk.fs_lstat(where / "f").st_mode)
    assert disk.fs_lstat(where / "f").st_size == 4
    assert stat.S_ISLNK(disk.fs_lstat(where / "l").st_mode)
    assert stat.S_ISFIFO(disk.fs_lstat(where / "p").st_mode)
    with pytest.raises(FileNotFoundError):
        disk.fs_lstat(where / "missing")


def test_leftovers_are_found_apart_and_removed_only_as_regular_files(where):
    token = "0123456789abcdef"
    regular = where / f".state.json.{token}.tmp"
    Path(regular).write_bytes(b"half")
    target = where / "precious"
    Path(target).write_bytes(b"keep")
    link = where / f".state.json.{'1' * 16}.tmp"
    os.symlink(target, link)
    fifo = where / f".state.json.{'2' * 16}.tmp"
    os.mkfifo(fifo)
    Path(where / f".state.json.{token.upper()}.tmp").write_bytes(b"other")
    store = durable_on_disk()
    # The first pass, one listing and a real lstat of each: the link and
    # the FIFO are no regular files.
    found, other = state.leftovers(store, {where / "state.json"})
    assert (found, other) == ([regular], sorted([link, fifo]))
    assert [store.remove_leftover(path) for path in (regular, *other)] == [
        True,
        False,
        False,
    ]
    assert not os.path.lexists(regular)
    assert os.path.islink(link) and Path(target).read_bytes() == b"keep"
    assert stat.S_ISFIFO(os.lstat(fifo).st_mode)


def test_a_read_and_a_removal_over_the_real_disk(where):
    store = durable_on_disk()
    Path(where / "f").write_bytes(b"content\n")
    assert store.read(where / "f", 100) == b"content\n"
    with pytest.raises(ValueError):
        store.read(where / "f", 3)
    assert store.remove(where / "f") is True
    assert store.remove(where / "f") is False
    assert not os.path.lexists(where / "f")


def test_the_real_host_is_durables_filesystem(where):
    host = Host(oneoff.check)
    store = host.durable()
    store.write(where / "f", b"data\n", uid=os.geteuid(), gid=os.getegid())
    assert Path(where / "f").read_bytes() == b"data\n"
    assert os.listdir(where) == ["f"]
