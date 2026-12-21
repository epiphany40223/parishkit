"""The shared working directory (``workdir``, #3526), with a product's
layout that is not Sync's and an updater's words.

Sync's installer tests hold its own words and every failure of the walk
(``tests/sync/host/test_installer_release.py``); these show that nothing
in it is Sync's: the layout's directory, the tool's name and its refusal
class are what it is given.
"""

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


def test_a_leftover_not_roots_own_0700_is_left_in_the_tools_words():
    host = FakeHost()
    host.plant_dir(WORK, mode=0o755)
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
