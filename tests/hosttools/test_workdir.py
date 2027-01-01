"""The shared working directory (``workdir``, #3526), with a product's
layout that is not Sync's and an updater's words.

They show that nothing in it is Sync's (the layout's directory, the tool's
name and its refusal class are what it is given), and hold every failure
of it and its words, so no product's own tests need to. What the walk
itself refuses is ``test_durable.py``'s.
"""

import errno
import os

import pytest

from parishkit.hosttools import workdir

from .fakehost import FakeHost
from .neutral import EXAMPLE

WORK = EXAMPLE.work_dir


class Refused(Exception):
    """The tool's own refusal class."""


def host_with_run():
    """A fake host with ``/run``, root's 0755, and nothing in it."""
    host = FakeHost()
    host.plant_dir(WORK.parent)
    return host


def made(host):
    """A working directory made on ``host``, and what it recorded."""
    records = []
    work = workdir.WorkDir(EXAMPLE, "updater", Refused)
    work.make(host.durable(), records.append)
    return work, records


def test_it_is_made_fresh_roots_own_0700_and_removed_at_cleanup():
    host = host_with_run()
    work, records = made(host)
    assert host.stat(WORK) == ("dir", 0o700, 0, 0) and records == []
    said = []
    work.remove(host.durable(), said.append)
    assert host.stat(WORK) is None and said == [] and not host._handles


def test_an_earlier_runs_leftover_is_removed_first_and_recorded():
    host = FakeHost()
    host.plant_dir(WORK, mode=0o700)
    host.plant(WORK / "releases.json", b"partial")
    work, records = made(host)
    assert host.names(WORK) == []
    assert records == [f"Removed {WORK}, which an earlier run killed outright left."]
    work.remove(host.durable(), [].append)


def test_a_mount_there_is_told_to_unmount_in_the_tools_words():
    host = FakeHost()
    host.plant_dir(WORK, mode=0o700)
    host.mount(WORK, 4096)
    with pytest.raises(Refused) as refused:
        made(host)
    assert str(refused.value) == (
        f"Something is mounted at {WORK}; unmount it (sudo umount {WORK}), "
        "then run the updater again."
    )


@pytest.mark.parametrize(
    "owner", [{"uid": 1000}, {"gid": 5}, {"mode": 0o755}, {"mode": 0o1700}]
)
def test_a_leftover_not_roots_own_0700_is_left_in_the_tools_words(owner):
    host = host_with_run()
    host.plant_dir(WORK, **{"mode": 0o700, **owner})
    host.plant(WORK / "theirs", b"kept")
    with pytest.raises(Refused) as refused:
        made(host)
    assert str(refused.value) == workdir.not_ours(WORK, "updater")
    assert str(refused.value).endswith("then run the updater again.")
    assert host.read(WORK / "theirs") == b"kept"


def test_another_directory_at_its_name_by_cleanup_is_left_and_said():
    host = host_with_run()
    work, _ = made(host)
    # Only root could do this: the name now holds another directory.
    del host._lookup(WORK.parent).entries[WORK.name]
    host.plant(WORK / "theirs", b"kept")
    said = []
    work.remove(host.durable(), said.append)
    assert said == [f"Left {WORK} as it is: it is not the one this run made."]
    assert host.read(WORK / "theirs") == b"kept"


def test_its_removal_command_names_its_directory_and_stays_on_its_filesystem():
    assert workdir.WorkDir(EXAMPLE, "updater", Refused).remove_command == (
        f"sudo rm -rf --one-file-system --preserve-root=all {WORK}"
    )


# What goes wrong when it is made.

REMOVE = f"sudo rm -rf --one-file-system --preserve-root=all {WORK}"
# A name read from the disk: a control character, and longer than a
# message shows.
ODD = "\x1b[2J" + "y." * 150


def refusal_of(host):
    """What making it on ``host`` refuses with; cleanup then leaves no
    descriptor open and says nothing, since this run made none."""
    work = workdir.WorkDir(EXAMPLE, "updater", Refused)
    records, said = [], []
    with pytest.raises(Refused) as refusal:
        work.make(host.durable(), records.append)
    work.remove(host.durable(), said.append)
    assert (records, said) == ([], []) and not host._handles
    return str(refusal.value)


def failing(host, primitive, number, when=lambda *arguments: True):
    """Make ``primitive`` fail with ``number`` when ``when`` says so."""
    real = getattr(host, primitive)

    def fail(*arguments):
        """Fail if ``when`` says so, else do as the primitive does."""
        if when(*arguments):
            raise OSError(number, os.strerror(number))
        return real(*arguments)

    setattr(host, primitive, fail)


def chain(host, levels):
    """Plant a chain of ``levels`` directories at the working directory's
    name, its own the first, with a link to /etc in the last."""
    path = WORK
    for level in range(1, levels):
        path /= str(level)
    host.plant_dir(path, mode=0o700)
    host.plant_link(path / "link", "/etc")


def odd_mount(host):
    """A directory of ``ODD``'s name in the working directory, on a
    filesystem of its own, so the walk stops there."""
    host.plant_dir(WORK, mode=0o700)
    host.plant(WORK / ODD / "file")
    host.mount(WORK / ODD, 4096)


def shown_odd(said):
    """Whether ``said`` gives ``ODD`` only escaped and cut."""
    return "\x1b" not in said and "\\x1b[2J" in said and "y." * 150 not in said


@pytest.mark.parametrize("kind", ["tree", "file"])
def test_a_leftover_tree_or_file_is_removed_whole(kind):
    host = host_with_run()
    if kind == "tree":
        # As deep as the walk goes; the link in it is never followed.
        host.plant("/etc/kept", b"kept")
        chain(host, 15)
    else:
        host.plant(WORK, b"a file")
    _, records = made(host)
    assert records == [f"Removed {WORK}, which an earlier run killed outright left."]
    assert host.names(WORK) == [] and host.stat(WORK) == ("dir", 0o700, 0, 0)
    assert kind == "file" or host.read("/etc/kept") == b"kept"


def test_a_leftover_tree_too_deep_is_refused_with_its_removal():
    host = host_with_run()
    chain(host, 16)
    assert refusal_of(host) == (
        f"{WORK}, an earlier run's working directory, could not be removed: "
        f"{WORK}/1/2/3/4/5/6/7/8/9/10/11/12/13/14/15 takes the tree past 16 "
        f"levels. Remove it ({REMOVE}), then run the updater again."
    )
    assert host.stat(WORK / "1") is not None


def test_a_leftover_gone_before_it_is_opened_is_no_refusal():
    host = host_with_run()
    host.plant_dir(WORK, mode=0o700)
    host.plant(WORK / "file")
    real, vanished = host.fs_open_dir, []

    def vanishing(at, name):
        """Take it away once, between its look and its open."""
        if name == WORK.name and not vanished:
            vanished.append(name)
            del host._lookup(WORK.parent).entries[name]
        return real(at, name)

    host.fs_open_dir = vanishing
    _, records = made(host)
    assert vanished and records == []
    assert host.stat(WORK) == ("dir", 0o700, 0, 0)


def test_a_leftovers_odd_name_is_shown_bounded():
    host = host_with_run()
    odd_mount(host)
    said = refusal_of(host)
    assert said.startswith(f"{WORK}, an earlier run's working directory, could not")
    assert f"is on another filesystem. Remove it ({REMOVE})" in said
    assert shown_odd(said)


def test_an_immutable_leftover_is_refused_with_how_to_see_it():
    host = host_with_run()
    host.plant(WORK, b"a file")
    failing(host, "fs_unlink_at", errno.EPERM)
    assert refusal_of(host) == (
        f"{WORK}, an earlier run's working directory, could not be removed: "
        "Operation not permitted; it may be immutable (lsattr, then chattr -i). "
        f"Remove it ({REMOVE}), then run the updater again."
    )


def test_one_that_cannot_be_made_is_refused_with_the_reason():
    host = host_with_run()
    failing(host, "fs_mkdir_at", errno.ENOSPC)
    assert refusal_of(host) == (
        f"{WORK} could not be made (No space left on device). Remove whatever is "
        f"there ({REMOVE}), then run the updater again."
    )


def test_a_run_that_others_can_change_is_refused():
    host = host_with_run()
    host._lookup(WORK.parent).mode = 0o777
    assert refusal_of(host) == (
        f"The updater's working directory {WORK} cannot be made: {WORK.parent} is "
        "writable by others than root (mode 0777)."
    )
    assert host.stat(WORK) is None


# What goes wrong at cleanup: said, and never a removal of anything but
# the directory this run made.


def removed(host, work):
    """What cleanup's removal says, in one line, nothing left open."""
    said = []
    work.remove(host.durable(), said.append)
    assert len(said) == 1 and not host._handles
    return said[0]


def test_one_whose_identity_was_not_established_is_never_removed():
    host = host_with_run()
    make, known = host.fs_mkdir_at, []

    def making(*arguments):
        """Make it, keeping its descriptor."""
        known.append(make(*arguments))
        return known[-1]

    host.fs_mkdir_at = making
    failing(host, "fs_fstat", errno.EIO, lambda fd: fd in known)
    work = workdir.WorkDir(EXAMPLE, "updater", Refused)
    with pytest.raises(OSError, match="Input/output error"):
        work.make(host.durable(), [].append)
    # Another directory has the name by cleanup (only root could).
    del host._lookup(WORK.parent).entries[WORK.name]
    host.plant(WORK / "theirs", b"kept")
    assert removed(host, work) == (
        f"Ownership of {WORK} could not be established, so it was left."
    )
    assert host.read(WORK / "theirs") == b"kept"


def test_one_gone_before_cleanup_is_said():
    host = host_with_run()
    work, _ = made(host)
    del host._lookup(WORK.parent).entries[WORK.name]
    assert removed(host, work) == (
        f"{WORK} was gone already: this run did not remove it."
    )


def test_one_that_cleanup_cannot_remove_is_said_with_its_command():
    host = host_with_run()
    work, _ = made(host)
    failing(host, "fs_rmdir_at", errno.EBUSY, lambda at, name: name == WORK.name)
    assert removed(host, work) == (
        f"Could not remove {WORK} ({os.strerror(errno.EBUSY)}): the next run "
        f"removes it, or {REMOVE}."
    )


def test_an_odd_name_cleanup_stops_at_is_shown_bounded():
    host = host_with_run()
    work, _ = made(host)
    odd_mount(host)
    said = removed(host, work)
    assert "is on another filesystem): the next run removes it" in said
    assert shown_odd(said)
