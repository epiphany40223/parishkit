"""durable against the fake filesystem and its power-cut model (tier L).

R-DUR-1 (atomic writes, proved by cutting the power at every operation
and checking every state a reboot could find) and R-DUR-20 (named
flushes, bounded copies and comparisons). R-DUR-2 is a structural rule
(``structure.py``).
"""

import array
import errno
import io
from pathlib import PurePosixPath

import pytest

from parishkit.sync.host import durable, output

from .fakefs import Clock, FakeFilesystem, PowerCut, Tokens, token

STATE = PurePosixPath("/srv/state")
NAME = STATE / "state.json"
OLD = b'{"release": "1.0.0"}'
NEW = b'{"release": "1.1.0", "https_verified": true}'
# The first temporary name a write tries, with the fake's first token.
TEMP = STATE / f".state.json.{token(1)}.tmp"


def machine(*, existing=True, tokens=None, clock=None):
    """A fake filesystem with the state directory (and the old file), and
    a Durable over it."""
    fs = FakeFilesystem()
    fs.plant_dir(STATE)
    if existing:
        fs.plant(NAME, OLD)
    return fs, durable.Durable(fs, tokens or Tokens(), clock or Clock())


def test_an_atomic_write_replaces_the_content_whole():
    fs, disk = machine()
    disk.write(NAME, NEW, mode=0o640, gid=5)
    assert fs.read(NAME) == NEW
    assert fs.stat(NAME) == ("file", 0o640, 0, 5)
    assert fs.names(STATE) == ["state.json"]
    temp = TEMP
    # Owner and mode at the create, before any content; the content
    # flushed before the rename; the directory flushed last.
    assert fs.operations == [
        ("fs_create", temp, 0o640, 0, 5),
        ("fs_write", 3, len(NEW)),
        ("fs_fsync", 3),
        ("fs_close", 3),
        ("fs_rename", temp, NAME),
        ("fs_flush", STATE),
    ]


@pytest.mark.parametrize("existing", [True, False])
def test_once_a_write_returns_every_reboot_finds_it(existing):
    fs, disk = machine(existing=existing)
    disk.write(NAME, NEW)
    assert {r.read(NAME) for r in fs.reboots()} == {NEW}
    assert {r.stat(NAME) for r in fs.reboots()} == {("file", 0o600, 0, 0)}


@pytest.mark.parametrize("existing", [True, False])
def test_a_power_cut_anywhere_in_a_write_leaves_the_name_whole(existing):
    # R-DUR-1: cut the power at each operation of a write; every state a
    # reboot could find has the old content (or none) or the new, whole,
    # and the new content always with the owner and mode asked for.
    fs, disk = machine(existing=existing)
    disk.write(NAME, NEW, mode=0o640, gid=5)
    count = len(fs.operations)
    allowed = {OLD if existing else None, NEW}
    seen = set()
    for index in range(count):
        fs, disk = machine(existing=existing)
        fs.cut_at = index
        with pytest.raises(PowerCut):
            disk.write(NAME, NEW, mode=0o640, gid=5)
        for rebooted in fs.reboots():
            content = rebooted.read(NAME)
            assert content in allowed, index
            if content == NEW:
                assert rebooted.stat(NAME) == ("file", 0o640, 0, 5), index
            seen.add(content)
    assert seen == allowed


@pytest.mark.parametrize("failing", [1, 2, 3, 4])
def test_a_failed_write_keeps_the_old_content_and_no_temporary(failing):
    fs, disk = machine()
    fs.failures[failing] = OSError(errno.EIO, "Input/output error")
    with pytest.raises((OSError, durable.NotFlushed)):
        disk.write(NAME, NEW)
    assert fs.read(NAME) == OLD
    assert fs.names(STATE) == ["state.json"]


def test_a_failed_content_flush_is_named():
    fs, disk = machine()
    fs.failures[2] = OSError(errno.EIO, "Input/output error")
    with pytest.raises(durable.NotFlushed) as raised:
        disk.write(NAME, NEW)
    assert raised.value.barrier == f"the new content of {NAME}"
    assert raised.value.failed == TEMP


def test_a_failed_directory_flush_after_the_rename_is_named():
    fs, disk = machine()
    fs.failures[5] = OSError(errno.EIO, "Input/output error")
    with pytest.raises(durable.NotFlushed) as raised:
        disk.write(NAME, NEW)
    assert raised.value.unflushed == (STATE,)
    assert str(STATE) in str(raised.value)


@pytest.mark.parametrize("data", [NEW, bytearray(NEW), memoryview(NEW)])
def test_a_write_takes_bytes_like_content(data):
    fs, disk = machine()
    disk.write(NAME, data)
    assert fs.read(NAME) == NEW


def test_a_write_takes_a_typed_view_a_few_bytes_at_a_time():
    fs, disk = machine()
    fs.short = 3
    data = array.array("H", range(40))
    disk.write(NAME, memoryview(data))
    assert fs.read(NAME) == data.tobytes()


def test_the_install_log_escapes_what_it_cannot_encode():
    fs, disk = machine()
    disk.open_log(STATE / "install.log")("name \udcff\n")
    assert fs.read(STATE / "install.log") == b"name \\udcff\n"


@pytest.mark.parametrize("data", [NEW.decode(), [NEW], None])
def test_a_write_refuses_anything_else_before_touching_the_disk(data):
    fs, disk = machine()
    with pytest.raises(TypeError, match=NAME.name):
        disk.write(NAME, data)
    assert fs.operations == []


def test_a_write_refuses_a_view_that_is_not_contiguous_before_touching_the_disk():
    fs, disk = machine()
    with pytest.raises(TypeError):
        disk.write(NAME, memoryview(NEW)[::2])
    assert fs.operations == []


def test_a_taken_temporary_name_is_passed_over_untouched():
    a, b = "a" * 16, "b" * 16
    fs, disk = machine(tokens=Tokens(a, b))
    fs.plant_link(STATE / f".state.json.{a}.tmp", "/etc/passwd")
    fs.plant(STATE / f".state.json.{b}.tmp", b"someone else's")
    disk.write(NAME, NEW)
    assert fs.read(NAME) == NEW
    assert fs.stat(STATE / f".state.json.{a}.tmp")[0] == "link"
    assert fs.read(STATE / f".state.json.{b}.tmp") == b"someone else's"


@pytest.mark.parametrize(
    "bad",
    [
        "t1",
        "0123456789abcde",
        "0123456789abcdef0",
        "0123456789ABCDEF",
        "0123456.89abcdef",
        "0123456789abcde/",
    ],
)
def test_a_token_of_any_other_form_is_refused_before_touching_the_disk(bad):
    # R-DUR-26: the sweep finds leftovers by their exact form.
    fs, disk = machine(tokens=Tokens(bad))
    with pytest.raises(ValueError, match="16 lowercase hexadecimal"):
        disk.write(NAME, NEW)
    assert fs.operations == []
    assert fs.read(NAME) == OLD


def test_a_write_gives_up_when_every_temporary_name_is_taken():
    names = [token(100 + index) for index in range(durable.ATTEMPTS)]
    fs, disk = machine(tokens=Tokens(*names))
    for name in names:
        fs.plant(STATE / f".state.json.{name}.tmp", b"taken")
    with pytest.raises(FileExistsError):
        disk.write(NAME, NEW)
    assert fs.read(NAME) == OLD
    assert fs.operation_names() == ["fs_create"] * durable.ATTEMPTS


def test_a_new_directory_is_flushed_with_its_parent():
    fs, disk = machine()
    disk.make_dir(STATE / "rollback")
    assert fs.operations[1:] == [
        ("fs_flush", STATE / "rollback"),
        ("fs_flush", STATE),
    ]
    assert {r.stat(STATE / "rollback") for r in fs.reboots()} == {("dir", 0o700, 0, 0)}


def test_a_flush_flushes_only_the_named_paths_in_order():
    fs, disk = machine()
    disk.flush("the hold", [NAME, STATE])
    assert fs.operations == [("fs_flush", NAME), ("fs_flush", STATE)]


def test_a_failed_flush_stops_and_says_what_was_not_flushed():
    fs, disk = machine()
    link = STATE / "hold"
    fs.plant_link(link, "/elsewhere")
    with pytest.raises(durable.NotFlushed) as raised:
        disk.flush("the hold", [NAME, link, STATE])
    assert (raised.value.barrier, raised.value.failed) == ("the hold", link)
    assert raised.value.unflushed == (link, STATE)
    assert raised.value.error.errno == errno.ELOOP
    message = str(raised.value)
    assert "the hold" in message and f"Not flushed: {link}, {STATE}." in message
    # Nothing after the failure was flushed.
    assert fs.operations == [("fs_flush", NAME), ("fs_flush", link)]


def test_publishing_gives_a_flushed_file_a_new_name():
    fs, disk = machine()
    source = STATE / "copy.partial"
    fs.plant(source, b"backup")
    disk.publish(source, STATE / "backup-1")
    assert fs.operations == [
        ("fs_flush", source),
        ("fs_flush", STATE),
        ("fs_link", source, STATE / "backup-1"),
        ("fs_flush", STATE),
    ]
    assert {r.read(STATE / "backup-1") for r in fs.reboots()} == {b"backup"}


def test_publishing_from_another_directory_flushes_that_one_first():
    fs, disk = machine()
    source = STATE / "staging" / "copy.partial"
    fs.plant(source, b"backup")
    disk.publish(source, STATE / "backup-1")
    assert fs.operations == [
        ("fs_flush", source),
        ("fs_flush", STATE / "staging"),
        ("fs_link", source, STATE / "backup-1"),
        ("fs_flush", STATE),
    ]


def test_a_fresh_copy_survives_a_refused_publish():
    # R-DUR-21: the copy's own directory is flushed before the link, so a
    # link refused because the name is taken still leaves the copy.
    fs, disk = machine()
    disk.copy_bounded(NAME, STATE / "copy.partial", limit=60, what="copying")
    fs.plant(STATE / "backup-1", b"earlier")
    with pytest.raises(FileExistsError):
        disk.publish(STATE / "copy.partial", STATE / "backup-1")
    assert {r.read(STATE / "copy.partial") for r in fs.reboots()} == {OLD}


def copied(where):
    """A machine holding a fresh copy of NAME in ``where``, its content
    flushed but its name not yet (as a copy is left before publishing),
    and the copy's path."""
    fs, disk = machine()
    if where != STATE:
        fs.plant_dir(where)
    disk.copy_bounded(NAME, where / "copy.partial", limit=60, what="copying")
    return fs, disk, where / "copy.partial"


@pytest.mark.parametrize("where", [STATE, STATE / "staging"])
def test_a_power_cut_anywhere_in_a_publish_keeps_the_copy_whole(where):
    # R-DUR-21, 22: cut the power at each operation of a publish. Wherever
    # the published name survives it holds the whole copy, and once the
    # copy's directory is flushed (publish's second operation) the copy
    # survives every reboot; before that it is whole or not there.
    name = STATE / "backup-1"
    fs, disk, source = copied(where)
    start = len(fs.operations)
    disk.publish(source, name)
    count = len(fs.operations) - start
    for index in range(count):
        fs, disk, source = copied(where)
        fs.cut_at = len(fs.operations) + index
        with pytest.raises(PowerCut):
            disk.publish(source, name)
        for rebooted in fs.reboots():
            assert rebooted.read(name) in {None, OLD}, index
            kept = {OLD} if index >= 2 else {None, OLD}
            assert rebooted.read(source) in kept, index


@pytest.mark.parametrize("taken", ["file", "link"])
def test_publishing_never_replaces_what_is_there(taken):
    fs, disk = machine()
    fs.plant(STATE / "copy.partial", b"backup")
    if taken == "file":
        fs.plant(STATE / "backup-1", b"earlier")
    else:
        fs.plant_link(STATE / "backup-1", "/etc/shadow")
    before = fs.stat(STATE / "backup-1")
    with pytest.raises(FileExistsError):
        disk.publish(STATE / "copy.partial", STATE / "backup-1")
    assert fs.stat(STATE / "backup-1") == before


def test_the_install_log_is_roots_alone_and_appended_to():
    fs, disk = machine()
    path = STATE / "install.log"
    fs.plant(path, b"earlier\n", mode=0o644, uid=1000)
    log = disk.open_log(path)
    output.Output(lambda: 0, log=log, terminal=io.StringIO()).say("hello")
    log.close()
    assert fs.stat(path) == ("file", 0o600, 0, 0)
    assert fs.read(path) == b"earlier\n1970-01-01T00:00:00Z hello\n"


def test_a_new_install_log_is_made_roots_alone():
    fs, disk = machine()
    disk.open_log(STATE / "install.log")("line\n")
    assert fs.stat(STATE / "install.log") == ("file", 0o600, 0, 0)


def test_the_install_log_is_never_a_link():
    fs, disk = machine()
    fs.plant_link(STATE / "install.log", "/etc/shadow")
    with pytest.raises(OSError) as raised:
        disk.open_log(STATE / "install.log")
    assert raised.value.errno == errno.ELOOP


def test_the_install_log_never_has_another_name():
    fs, disk = machine()
    fs.plant(STATE / "install.log", b"")
    fs.fs_link(STATE / "install.log", STATE / "elsewhere")
    with pytest.raises(OSError) as raised:
        disk.open_log(STATE / "install.log")
    assert raised.value.errno == durable.HARD_LINKED


def test_a_bounded_copy_copies_in_chunks_and_flushes():
    fs, disk = machine()
    disk.copy_bounded(NAME, STATE / "copy.partial", limit=60, what="copying", chunk=8)
    assert fs.read(STATE / "copy.partial") == OLD
    assert fs.stat(STATE / "copy.partial") == ("file", 0o600, 0, 0)
    reads = -(-len(OLD) // 8) + 1
    assert fs.operation_names().count("fs_read") == reads
    assert (
        "fs_fsync" in fs.operation_names() and "fs_rename" not in fs.operation_names()
    )


def test_a_copy_past_its_limit_stops_and_leaves_no_copy():
    fs, disk = machine(clock=Clock(step=1.0))
    with pytest.raises(durable.TimedOut) as raised:
        disk.copy_bounded(
            NAME, STATE / "copy.partial", limit=1.5, what="copying it", chunk=4
        )
    assert (raised.value.what, raised.value.limit, raised.value.elapsed) == (
        "copying it",
        1.5,
        2.0,
    )
    assert str(raised.value) == (
        "copying it did not finish within its limit (1.5 s); stopped after 2.0 s"
    )
    assert fs.names(STATE) == ["state.json"]
    assert fs.operation_names()[-1] == "fs_close"


@pytest.mark.parametrize("failing", ["fs_read", "fs_write", "fs_fsync"])
def test_a_failed_copy_leaves_no_copy(failing):
    fs, disk = machine()
    disk.copy_bounded(NAME, STATE / "first", limit=60, what="copying")
    index = len(fs.operations) + fs.operation_names().index(failing)
    fs.failures[index] = OSError(errno.EIO, "Input/output error")
    with pytest.raises((OSError, durable.NotFlushed)):
        disk.copy_bounded(NAME, STATE / "second", limit=60, what="copying")
    assert fs.names(STATE) == ["first", "state.json"]


def test_a_copy_never_replaces_its_target():
    fs, disk = machine()
    fs.plant(STATE / "copy.partial", b"someone else's")
    with pytest.raises(FileExistsError):
        disk.copy_bounded(NAME, STATE / "copy.partial", limit=60, what="copying")
    assert fs.read(STATE / "copy.partial") == b"someone else's"


@pytest.mark.parametrize(
    ("other", "same"),
    [(OLD, True), (NEW, False), (OLD[:-1], False), (OLD + b"!", False), (b"", False)],
)
def test_a_comparison_reads_both_to_the_end(other, same):
    fs, disk = machine()
    fs.plant(STATE / "other", other)
    assert disk.same(NAME, STATE / "other", limit=60, what="comparing", chunk=3) is same
    assert fs.operation_names().count("fs_close") == 2


def test_a_copy_whose_last_read_ends_past_its_limit_stops():
    # Start, then one reading after each of the four reads (8, 8, 4 bytes
    # and the end of the file): only the end's is past the limit.
    fs, disk = machine(clock=iter([0, 0, 0, 0, 100]).__next__)
    with pytest.raises(durable.TimedOut):
        disk.copy_bounded(
            NAME, STATE / "copy.partial", limit=5, what="copying", chunk=8
        )
    assert fs.names(STATE) == ["state.json"]


class SlowReads(FakeFilesystem):
    """A fake whose every read takes a second on ``clock`` (and reading
    the clock takes none), so a check before a read sees less time than
    one after it."""

    def __init__(self, clock):
        super().__init__()
        self.clock = clock

    def fs_read(self, fd, size):
        """Read, then move the clock on by a second."""
        data = super().fs_read(fd, size)
        self.clock.now += 1.0
        return data


@pytest.mark.parametrize("compare", [False, True])
def test_the_clock_is_read_after_each_read(compare):
    # R-DUR-20: the copy's reads take 8, 8, 4 bytes and find the end, at
    # one second each; a limit between the third and the fourth stops it
    # only if the clock is checked after the read that finds the end
    # (a comparison reads the files in turn: the second's end is its 8th
    # read).
    clock = Clock()
    fs = SlowReads(clock)
    fs.plant_dir(STATE)
    fs.plant(NAME, OLD)
    disk = durable.Durable(fs, Tokens(), clock)
    with pytest.raises(durable.TimedOut):
        if compare:
            fs.plant(STATE / "other", OLD)
            disk.same(NAME, STATE / "other", limit=7.5, what="comparing", chunk=8)
        else:
            disk.copy_bounded(
                NAME, STATE / "copy.partial", limit=3.5, what="x", chunk=8
            )
    assert fs.names(STATE) == sorted(["state.json", *(["other"] if compare else [])])


def test_a_comparison_that_mismatches_past_its_limit_stops():
    # The first chunks differ, and the second read ends past the limit.
    fs, disk = machine(clock=iter([0, 0, 100]).__next__)
    fs.plant(STATE / "other", b"something else")
    with pytest.raises(durable.TimedOut):
        disk.same(NAME, STATE / "other", limit=5, what="comparing", chunk=8)


def test_a_comparison_past_its_limit_stops():
    fs, disk = machine(clock=Clock(step=1.0))
    fs.plant(STATE / "other", OLD)
    with pytest.raises(durable.TimedOut, match="comparing"):
        disk.same(NAME, STATE / "other", limit=1.5, what="comparing", chunk=4)


# Plain reads and removals, and the leftovers of atomic writes (R-DUR-26).

LEFTOVER = STATE / f".state.json.{token(7)}.tmp"


@pytest.mark.parametrize(
    ("name", "of"),
    [
        (f".state.json.{token(1)}.tmp", "state.json"),
        (".changing.abcdef0123456789.tmp", "changing"),
        # NAME may hold dots, and even look like a leftover itself.
        (f"..x.{token(2)}.tmp.{token(3)}.tmp", f".x.{token(2)}.tmp"),
        (f".a\nb.{token(1)}.tmp", "a\nb"),
        # Not of the exact form: token length, case, digits, dots, NAME.
        (f".state.json.{token(1)[:-1]}.tmp", None),
        (f".state.json.{token(1)}0.tmp", None),
        (".state.json.ABCDEF0123456789.tmp", None),
        (".state.json.ghijkl0123456789.tmp", None),
        (f"state.json.{token(1)}.tmp", None),
        (f".state.json{token(1)}.tmp", None),
        (f".state.json.{token(1)}.tmp.", None),
        (f".state.json.{token(1)}.tmpx", None),
        (f"..{token(1)}.tmp", None),
        (f".state.json.{token(1)}.TMP", None),
        ("state.json", None),
    ],
)
def test_a_leftovers_name_has_one_exact_form(name, of):
    assert durable.leftover_of(name) == of


def test_the_leftover_form_is_the_temporary_form():
    # Every temporary name a write makes is a leftover of its own name.
    name = durable.TEMPORARY.format(name="state.json", token=token(9))
    assert durable.leftover_of(name) == "state.json"


def test_leftovers_are_found_by_their_exact_names_only():
    fs, disk = machine()
    for name in (
        LEFTOVER.name,
        f".state.json.{token(8)}.tmp",
        f".changing.{token(1)}.tmp",
        ".state.json.ABCDEF0123456789.tmp",
        f".state.json.{token(1)[1:]}.tmp",
        "state.json.bak",
    ):
        fs.plant(STATE / name)
    assert disk.leftovers(NAME) == [LEFTOVER, STATE / f".state.json.{token(8)}.tmp"]
    assert fs.operations == [("fs_list", STATE)]


def test_a_directorys_entries_are_sorted_and_follow_no_link():
    fs, disk = machine()
    fs.plant(STATE / "b")
    fs.plant_dir(STATE / "a")
    assert disk.entries(STATE) == ["a", "b", "state.json"]
    assert fs.operations == [("fs_list", STATE)]
    fs.plant_link(PurePosixPath("/linked"), str(STATE))
    with pytest.raises(OSError) as raised:
        disk.entries(PurePosixPath("/linked"))
    assert raised.value.errno == errno.ELOOP
    with pytest.raises(FileNotFoundError):
        disk.entries(PurePosixPath("/nowhere"))


def test_a_missing_directory_has_no_leftovers():
    fs, disk = machine()
    assert disk.leftovers(PurePosixPath("/nowhere/state.json")) == []


def test_leftovers_follow_no_link_to_their_directory():
    fs, disk = machine()
    fs.plant(PurePosixPath("/elsewhere") / LEFTOVER.name)
    fs.plant_link(PurePosixPath("/linked"), "/elsewhere")
    with pytest.raises(OSError) as raised:
        disk.leftovers(PurePosixPath("/linked/state.json"))
    assert raised.value.errno == errno.ELOOP
    assert fs.names(PurePosixPath("/elsewhere")) == [LEFTOVER.name]


def test_a_regular_leftover_is_removed_unflushed():
    fs, disk = machine()
    fs.plant(LEFTOVER, b"half")
    assert disk.remove_leftover(LEFTOVER) is True
    assert fs.names(STATE) == ["state.json"]
    # Not flushed: a reboot may find it again, for the next sweep.
    assert fs.operations == [("fs_lstat", LEFTOVER), ("fs_unlink", LEFTOVER)]
    assert {LEFTOVER.name in r.names(STATE) for r in fs.reboots()} == {True, False}


@pytest.mark.parametrize("kind", ["link", "dir", "fifo"])
def test_only_a_regular_leftover_is_removed(kind):
    fs, disk = machine()
    if kind == "link":
        fs.plant_link(LEFTOVER, NAME)
    elif kind == "dir":
        fs.plant_dir(LEFTOVER)
    else:
        fs.plant_fifo(LEFTOVER)
    before = fs.snapshot()
    assert disk.remove_leftover(LEFTOVER) is False
    assert fs.snapshot() == before
    assert fs.operation_names() == ["fs_lstat"]


@pytest.mark.parametrize(
    "name", ["state.json", f".state.json.{token(1)[:-1]}.tmp", "x.tmp"]
)
def test_removing_anything_but_a_leftovers_name_is_refused_untouched(name):
    fs, disk = machine()
    fs.plant(STATE / name)
    with pytest.raises(ValueError, match="not the name of an atomic write"):
        disk.remove_leftover(STATE / name)
    assert fs.operations == []
    assert name in fs.names(STATE)


def test_a_read_returns_the_whole_file_within_its_limit():
    fs, disk = machine()
    assert disk.read(NAME, len(OLD)) == OLD
    assert disk.read(NAME, 1000) == OLD
    with pytest.raises(ValueError, match=f"more than {len(OLD) - 1} bytes"):
        disk.read(NAME, len(OLD) - 1)
    # Every descriptor is closed, the refused read's too.
    assert fs.operation_names().count("fs_open_read") == 3
    assert fs.operation_names().count("fs_close") == 3


def test_a_read_reads_until_the_end_a_few_bytes_at_a_time():
    fs, disk = machine()
    fs.plant(NAME, bytes(range(200)))
    reads = []
    real = fs.fs_read
    fs.fs_read = lambda fd, size: reads.append(size) or real(fd, min(size, 64))
    assert disk.read(NAME, 300) == bytes(range(200))
    assert reads == [301, 237, 173, 109, 101]


@pytest.mark.parametrize("kind", ["link", "fifo"])
def test_a_read_refuses_what_is_not_a_regular_file(kind):
    fs, disk = machine(existing=False)
    if kind == "link":
        fs.plant(STATE / "other", OLD)
        fs.plant_link(NAME, STATE / "other")
    else:
        fs.plant_fifo(NAME)
    with pytest.raises(OSError) as raised:
        disk.read(NAME, 100)
    assert raised.value.errno == (
        errno.ELOOP if kind == "link" else durable.NOT_REGULAR
    )


def test_lstat_describes_a_link_as_itself():
    fs, disk = machine()
    fs.plant_link(STATE / "link", NAME)
    assert disk.lstat(STATE / "link").st_mode & 0o170000 == 0o120000
    with pytest.raises(FileNotFoundError):
        disk.lstat(STATE / "missing")


@pytest.mark.parametrize("existing", [True, False])
def test_a_removal_flushes_its_directory_even_when_already_gone(existing):
    fs, disk = machine(existing=existing)
    assert disk.remove(NAME) is existing
    assert fs.operations == [("fs_unlink", NAME), ("fs_flush", STATE)]
    assert {"state.json" in r.names(STATE) for r in fs.reboots()} == {False}


def test_a_removal_that_cannot_flush_says_so():
    fs, disk = machine()
    fs.failures[1] = OSError(errno.EIO, "I/O error")
    with pytest.raises(durable.NotFlushed) as raised:
        disk.remove(NAME)
    assert raised.value.unflushed == (STATE,)
