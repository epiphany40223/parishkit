"""durable against the fake filesystem and its power-cut model (tier L).

R-DUR-1 (atomic writes, proved by cutting the power at every operation
and checking every state a reboot could find) and R-DUR-20 (named
flushes, bounded copies and comparisons). R-DUR-2 is a structural rule
(``structure.py``).
"""

import array
import errno
import io
import os
import re
import stat
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import durable, output

from .fakefs import Clock, FakeFilesystem, PowerCut, Tokens, token
from .neutral import EXAMPLE

STATE = PurePosixPath("/srv/state")
NAME = STATE / "state.json"
OLD = b'{"release": "1.0.0"}'
NEW = b'{"release": "1.1.0", "https_verified": true}'
# A tool's log, in /var/log as stock Ubuntu has it (root:syslog 0775;
# syslog's group, 102 on a fresh install, is any group but root's here):
# a product's that is not Sync's (``neutral``), as the shared ``durable``
# is given its product's name and what it calls the log.
LOGS = PurePosixPath("/var/log")
LOG = EXAMPLE.log
LOG_DIR = LOG.parent
OWNER = (EXAMPLE.product, EXAMPLE.log_label)
SYSLOG = 102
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


def stock_var_log(fs):
    """Plant /var (root's, 0755) and /var/log as stock Ubuntu has them."""
    fs.plant_dir("/var")
    fs.plant_dir(LOGS, mode=0o775, gid=SYSLOG)


def logging():
    """``machine`` with /var/log as stock Ubuntu has it, and no log yet."""
    fs, disk = machine()
    stock_var_log(fs)
    return fs, disk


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


def test_a_file_written_beside_its_name_is_a_leftover_until_it_is_put_in_place():
    # A new updater is tried under its temporary name (HT-R-049).
    fs, disk = machine()
    temp = disk.write_beside(NAME, NEW, mode=0o755)
    assert temp == TEMP and durable.leftover_of(temp.name) == NAME.name
    assert fs.stat(temp) == ("file", 0o755, 0, 0)
    assert (fs.read(temp), fs.read(NAME)) == (NEW, OLD)
    assert "fs_rename" not in fs.operation_names()
    # Whatever a reboot then finds at the temporary name is whole.
    assert {found.read(temp) for found in fs.reboots()} == {None, NEW}
    disk.put_in_place(temp, NAME)
    assert (fs.read(temp), fs.read(NAME)) == (None, NEW)
    assert {found.read(NAME) for found in fs.reboots()} == {NEW}


def test_a_file_that_cannot_be_put_in_place_is_removed():
    fs, disk = machine()
    temp = disk.write_beside(NAME, NEW)
    fs.failures[len(fs.operations)] = OSError(errno.EIO, "Input/output error")
    with pytest.raises(OSError, match="Input/output"):
        disk.put_in_place(temp, NAME)
    assert fs.names(STATE) == [NAME.name] and fs.read(NAME) == OLD


def test_the_install_log_escapes_what_it_cannot_encode():
    fs, disk = logging()
    disk.open_log(LOG, *OWNER)("name \udcff\n")
    assert fs.read(LOG) == b"name \\udcff\n"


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


# write_by: the content another program writes into the temporary file
# (curl's -o, which writes a file already there in place).


def curl_writes(fs, content=NEW, **how):
    """A ``fill`` that writes ``content`` into the temporary file as
    curl's ``-o`` does (in place), or as ``how`` says (``place``'s)."""
    return lambda temp: fs.place(temp, content, **({"truncate": True} | how))


def holding(disk, expected=NEW, size=1024):
    """A ``check`` that reads the file through ``chunks_of`` and refuses
    (``ValueError``) anything but ``expected``."""

    def check(reader):
        if b"".join(disk.chunks_of(reader, size, 60, "checking it")) != expected:
            raise ValueError("it is not what was expected")

    return check


def written_by(fs, disk, fill=None, check=None):
    """``write_by`` of ``NAME``, 0755, with ``fill`` and ``check`` or
    curl's in-place write of ``NEW`` and a check that it is that."""
    disk.write_by(
        NAME, fill or curl_writes(fs), check or holding(disk), mode=0o755, gid=5
    )


def test_write_by_has_another_program_fill_the_file_it_made():
    fs, disk = machine()
    written_by(fs, disk)
    assert (fs.read(NAME), fs.stat(NAME)) == (NEW, ("file", 0o755, 0, 5))
    assert fs.names(STATE) == ["state.json"]
    # Made with its owner and mode; filled; reopened, checked as made and
    # read, to one byte past the check's bound; flushed through the
    # descriptor made, renamed, the directory flushed.
    assert fs.operations == [
        ("fs_create", TEMP, 0o755, 0, 5),
        ("fs_fstat", 3),
        ("fs_open_read", TEMP),
        ("fs_fstat", 4),
        ("fs_read", 4, 1025),
        ("fs_read", 4, 1025 - len(NEW)),
        ("fs_close", 4),
        ("fs_fsync", 3),
        ("fs_close", 3),
        ("fs_rename", TEMP, NAME),
        ("fs_flush", STATE),
    ]
    assert {(r.read(NAME), r.stat(NAME)) for r in fs.reboots()} == {
        (NEW, ("file", 0o755, 0, 5))
    }


@pytest.mark.parametrize("existing", [True, False])
def test_a_power_cut_anywhere_in_a_write_by_leaves_the_name_whole(existing):
    # R-DUR-1 as for write: every state a reboot could find has the old
    # content (or none) or the new, whole, with its owner and mode; a
    # temporary file left is a leftover of the one form a product's sweep
    # finds (``durable.leftover_of``), a regular file it removes.
    fs, disk = machine(existing=existing)
    written_by(fs, disk)
    count = len(fs.operations)
    allowed = {OLD if existing else None, NEW}
    seen = set()
    for index in range(count):
        fs, disk = machine(existing=existing)
        fs.cut_at = index
        with pytest.raises(PowerCut):
            written_by(fs, disk)
        for rebooted in fs.reboots():
            content = rebooted.read(NAME)
            assert content in allowed, index
            if content == NEW:
                assert rebooted.stat(NAME) == ("file", 0o755, 0, 5), index
            seen.add(content)
            store = durable.Durable(rebooted, Tokens(), Clock())
            left = [
                STATE / name
                for name in store.entries(STATE)
                if durable.leftover_of(name) == NAME.name
            ]
            assert len(left) <= 1, index
            for leftover in left:
                assert store.remove_leftover(leftover), index
            assert rebooted.names(STATE) == ["state.json"] * (content is not None)
    assert seen == allowed


@pytest.mark.parametrize(
    ("failing", "raised"),
    [
        (1, OSError),  # the made file's fstat
        (2, OSError),  # its open for reading
        (3, OSError),  # that reader's fstat
        (4, OSError),  # a read
        (7, durable.NotFlushed),  # the content's flush
        (9, OSError),  # the rename
    ],
)
def test_a_failed_write_by_keeps_the_old_content_and_no_temporary(failing, raised):
    fs, disk = machine()
    fs.failures[failing] = OSError(errno.EIO, "Input/output error")
    with pytest.raises(raised) as caught:
        written_by(fs, disk)
    assert caught.type is raised
    assert (fs.read(NAME), fs.names(STATE), fs._handles) == (OLD, ["state.json"], {})
    if raised is durable.NotFlushed:
        assert (caught.value.barrier, caught.value.failed) == (
            f"the new content of {NAME}",
            TEMP,
        )


class Boom(Exception):
    """What a test's ``fill`` raises."""


def failing(fs, error=Boom):
    """A ``fill`` that writes part of the file, then raises ``error``."""

    def fill(temp):
        fs.place(temp, NEW[:5], truncate=True)
        raise error(temp)

    return fill


@pytest.mark.parametrize(
    ("fill", "check", "raised"),
    [
        (failing, None, Boom),
        # Not an Exception: still discarded.
        (lambda fs: failing(fs, KeyboardInterrupt), None, KeyboardInterrupt),
        (None, "mismatch", ValueError),
        (None, "too large", durable.TooLarge),
    ],
)
def test_what_fill_or_check_raises_discards_the_file_unflushed(fill, check, raised):
    fs, disk = machine()
    checks = {
        "mismatch": holding(disk, expected=b"other"),
        "too large": holding(disk, size=len(NEW) - 1),
    }
    with pytest.raises(raised):
        written_by(fs, disk, fill and fill(fs), checks.get(check))
    assert (fs.read(NAME), fs.names(STATE), fs._handles) == (OLD, ["state.json"], {})
    # A refused file is never flushed (nor renamed).
    assert not {"fs_fsync", "fs_rename"} & set(fs.operation_names())
    assert fs.operations[-1] == ("fs_unlink", TEMP)


def test_an_interrupt_while_the_check_reads_discards_the_file():
    fs, _ = machine()
    disk = durable.Durable(fs, Tokens(), Clock(), stopping_after(fs, 1))
    with pytest.raises(Stop):
        written_by(fs, disk)
    assert (fs.read(NAME), fs.names(STATE), fs._handles) == (OLD, ["state.json"], {})
    assert fs.operation_names().count("fs_read") == 1


def test_a_failed_close_after_the_flush_discards_the_file_unrenamed():
    # N-5 of the independent review: operation 8, the close of the
    # descriptor made, after its flush. Raised as it is, before the
    # rename, so the file is discarded as after any other failure.
    fs, disk = machine()
    fs.failures[8] = OSError(errno.EIO, "Input/output error")
    with pytest.raises(OSError) as raised:
        written_by(fs, disk)
    assert (type(raised.value), raised.value.errno) == (OSError, errno.EIO)
    assert fs.operations[7:] == [
        ("fs_fsync", 3),
        ("fs_close", 3),
        ("fs_unlink", TEMP),
    ]
    assert (fs.read(NAME), fs.names(STATE)) == (OLD, ["state.json"])


def test_a_failed_directory_flush_after_write_bys_rename_is_named():
    fs, disk = machine()
    fs.failures[10] = OSError(errno.EIO, "Input/output error")
    with pytest.raises(durable.NotFlushed) as raised:
        written_by(fs, disk)
    assert raised.value.unflushed == (STATE,)
    assert (fs.read(NAME), fs.names(STATE)) == (NEW, ["state.json"])


def replaced(fs):
    """A fill that unlinks the name and makes a file of its own there,
    as a program that does not write in place would."""
    return curl_writes(fs, mode=0o755, fresh=True)


def changing(fs, **meta):
    """A fill that writes in place, then changes the file's ``meta``."""

    def fill(temp):
        """Write ``temp`` in place, then give its node each of ``meta``."""
        curl_writes(fs)(temp)
        for name, value in meta.items():
            setattr(fs._lookup(temp), name, value)

    return fill


def linking(fs):
    """A fill that writes in place, then gives the file a second name."""

    def fill(temp):
        curl_writes(fs)(temp)
        fs.fs_link(temp, STATE / "also")

    return fill


@pytest.mark.parametrize(
    ("fill", "why"),
    [
        (replaced, "is not the file made for it (another program replaced it)"),
        # Its inode's number again, on another filesystem.
        (
            lambda fs: changing(fs, device=7),
            "is not the file made for it (another program replaced it)",
        ),
        (linking, "has another name too"),
        (lambda fs: changing(fs, uid=1000), "is owned by 1000:5, not 0:5"),
        (lambda fs: changing(fs, gid=0), "is owned by 0:0, not 0:5"),
        (lambda fs: changing(fs, mode=0o644), "has mode 0644, not 0755"),
        (lambda fs: changing(fs, mode=0o4755), "has mode 4755, not 0755"),
    ],
)
def test_a_file_not_as_made_is_refused_and_discarded_unchecked(fill, why):
    fs, disk = machine()
    checked = []
    with pytest.raises(durable.NotAsMade) as raised:
        written_by(fs, disk, fill(fs), checked.append)
    assert (raised.value.path, raised.value.temp, raised.value.why) == (NAME, TEMP, why)
    assert str(raised.value) == f"{TEMP}, made for the new content of {NAME}, {why}"
    assert (checked, fs.read(NAME), fs.read(TEMP), fs._handles) == ([], OLD, None, {})


@pytest.mark.parametrize("kind", ["link", "fifo"])
def test_whatever_else_is_put_at_the_temporary_name_is_refused_never_followed(kind):
    fs, disk = machine()

    def fill(temp):
        fs.fs_unlink(temp)
        fs.plant_link(temp, NAME) if kind == "link" else fs.plant_fifo(temp)

    with pytest.raises(OSError) as raised:
        written_by(fs, disk, fill)
    assert (
        raised.value.errno == {"link": errno.ELOOP, "fifo": durable.NOT_REGULAR}[kind]
    )
    assert (fs.read(NAME), fs.names(STATE), fs._handles) == (OLD, ["state.json"], {})


def chunked(content, size, chunk=4, clock=None, stop=None):
    """The fake with ``content`` at ``STATE/f``, and ``chunks_of`` over
    it, open, at most ``size`` bytes within 1.5 s, ``chunk`` at a time."""
    fs, _ = machine()
    fs.plant(STATE / "f", content)
    disk = durable.Durable(fs, Tokens(), clock or Clock(), stop)
    return fs, disk.chunks_of(
        disk.open_read(STATE / "f"), size, 1.5, "hashing it", chunk
    )


def asked(fs):
    """How many bytes each read asked for."""
    return [operation[2] for operation in fs.operations if operation[0] == "fs_read"]


def test_chunks_of_yields_a_file_of_its_bound_and_never_asks_past_one_more():
    fs, chunks = chunked(b"0123456789", 10)
    assert list(chunks) == [b"0123", b"4567", b"89"]
    assert asked(fs) == [4, 4, 3, 1]


def test_chunks_of_refuses_one_byte_past_its_bound():
    fs, chunks = chunked(b"0123456789", 9)
    with pytest.raises(durable.TooLarge) as raised:
        list(chunks)
    assert (raised.value.what, raised.value.size) == ("hashing it", 9)
    assert str(raised.value) == "hashing it found more than 9 bytes"
    assert asked(fs) == [4, 4, 2]


def test_chunks_of_refuses_a_negative_bound_before_any_read():
    # N-4 of the independent review: never a bound that reads nothing.
    fs, chunks = chunked(b"0123456789", -1)
    with pytest.raises(ValueError, match="a bound of -1 bytes is no bound"):
        list(chunks)
    assert asked(fs) == []
    _, empty = chunked(b"", 0)
    assert list(empty) == []


def test_chunks_of_stops_past_its_limit_with_the_clock_read_after_each_read():
    fs, chunks = chunked(b"0123456789", 10, clock=Clock(step=1.0))
    with pytest.raises(durable.TimedOut) as raised:
        list(chunks)
    assert (raised.value.what, raised.value.limit, raised.value.elapsed) == (
        "hashing it",
        1.5,
        2.0,
    )
    assert asked(fs) == [4, 4]


def test_chunks_of_calls_stop_after_every_read():
    calls = []
    fs, chunks = chunked(b"0123456789", 10, stop=lambda: calls.append(len(asked(fs))))
    list(chunks)
    assert calls == [1, 2, 3, 4]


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
    # The log a run made before (6.1's, root's 0600) is appended to as it
    # is.
    fs, disk = logging()
    fs.plant_dir(LOG_DIR, mode=0o700)
    fs.plant(LOG, b"earlier\n", mode=0o600)
    log = disk.open_log(LOG, *OWNER)
    output.Output(
        lambda: 0,
        log=log,
        terminal=io.StringIO(),
        log_name=EXAMPLE.log_name,
        secrets=EXAMPLE.secrets,
    ).say("hello")
    log.close()
    assert fs.stat(LOG) == ("file", 0o600, 0, 0)
    assert fs.read(LOG) == b"earlier\n1970-01-01T00:00:00Z hello\n"


def test_a_log_opened_without_its_products_name_and_label_is_refused():
    # Shared code names no product's log (#3469): each tool gives its
    # layout's product and label, and a call without them is refused
    # before anything is touched.
    fs, disk = logging()
    before = fs.operation_names()
    for owner in ((), (EXAMPLE.product,), (None, "log"), (EXAMPLE.product, None)):
        with pytest.raises(TypeError):
            disk.open_log(LOG, *owner)
    assert fs.operation_names() == before


def test_a_new_install_log_and_its_directory_are_made_roots_alone():
    # B-18: /var/log is root:syslog 0775, so the log's directory is made
    # 0700 in it, and every step goes through a descriptor: / and /var
    # walked and checked, /var/log opened with no link followed, the log's
    # directory made by a plain mkdir, then opened by its name like any
    # other and checked, never re-owned or re-moded, each closed once the
    # next is open; the log, made root's 0600, checked too.
    fs, disk = logging()
    disk.open_log(LOG, *OWNER)("line\n")
    assert fs.stat(LOG_DIR) == ("dir", 0o700, 0, 0)
    assert fs.stat(LOG) == ("file", 0o600, 0, 0)
    assert fs.operation_names() == [
        *("fs_open_dir", "fs_fstat", "fs_open_dir", "fs_close", "fs_fstat"),
        *("fs_open_dir", "fs_close", "fs_open_dir", "fs_mkdir_plain_at"),
        *("fs_open_dir", "fs_fstat", "fs_close", "fs_append_at", "fs_close"),
        *("fs_fstat", "fs_write"),
    ]
    assert fs.operations[8] == ("fs_mkdir_plain_at", 5, LOG_DIR.name, 0o700)
    assert fs.operations[9] == ("fs_open_dir", 5, LOG_DIR.name)
    assert fs.operations[12] == ("fs_append_at", 6, LOG.name, 0o600, 0, 0)


def test_a_directory_swapped_in_between_the_make_and_the_open_is_refused():
    # B-18: the syslog group may rename root's new directory away and put
    # its own in its place before the open. Nothing re-owns or re-modes
    # what the open finds, so the check refuses it, and it is left as it
    # was, nothing made in it.
    fs, disk = logging()
    make = fs.fs_mkdir_plain_at

    def swapped(at, name, mode):
        make(at, name, mode)
        fs.fs_rename(LOG_DIR, LOGS / "moved")
        fs.plant_dir(LOG_DIR, mode=0o700, uid=SYSLOG, gid=SYSLOG)

    fs.fs_mkdir_plain_at = swapped
    with pytest.raises(OSError) as raised:
        disk.open_log(LOG, *OWNER)
    assert raised.value.errno == durable.NOT_ITS_OWN
    assert f"it is {SYSLOG}:{SYSLOG} with mode 0700" in str(raised.value)
    assert fs.stat(LOG_DIR) == ("dir", 0o700, SYSLOG, SYSLOG)
    assert fs.names(LOG_DIR) == []
    assert "fs_append_at" not in fs.operation_names()


def test_a_log_directory_made_in_a_setgid_var_log_is_refused():
    # A setgid /var/log gives the new directory its group: not root's, so
    # refused, as any other group.
    fs, disk = machine()
    fs.plant_dir("/var")
    fs.plant_dir(LOGS, mode=0o2775, gid=SYSLOG)
    with pytest.raises(OSError) as raised:
        disk.open_log(LOG, *OWNER)
    assert raised.value.errno == durable.NOT_ITS_OWN
    assert f"it is 0:{SYSLOG} with mode 2700" in str(raised.value)
    assert fs.names(LOG_DIR) == []


def test_a_log_directory_another_run_made_first_is_used():
    # Absent at the open, there by the make (another run's, root's
    # 0700): the make's FileExistsError is let go, and it is opened and
    # checked as any other.
    fs, disk = logging()
    make = fs.fs_mkdir_plain_at

    def beaten(at, name, mode):
        make(at, name, mode)
        make(at, name, mode)

    fs.fs_mkdir_plain_at = beaten
    disk.open_log(LOG, *OWNER)("line\n")
    assert fs.read(LOG) == b"line\n"


@pytest.mark.parametrize(
    ("mode", "uid", "gid"),
    [
        (0o644, 0, 0),
        (0o640, 0, 0),
        (0o602, 0, 0),
        (0o600, 1000, 0),
        (0o600, 0, SYSLOG),
    ],
)
def test_an_existing_install_log_not_roots_alone_is_refused_never_reowned(
    mode, uid, gid
):
    # B-18: another root:root 0700 directory of /var/log renamed into
    # place may hold another service's install.log. It is never re-owned
    # or re-moded: the run goes without a log, naming the file, what it
    # is and what makes it right.
    fs, disk = logging()
    fs.plant_dir(LOG_DIR, mode=0o700)
    fs.plant(LOG, b"theirs\n", mode=mode, uid=uid, gid=gid)
    with pytest.raises(OSError) as raised:
        disk.open_log(LOG, *OWNER)
    said = str(raised.value)
    assert raised.value.errno == durable.NOT_ITS_OWN
    assert said.startswith(
        f"[Errno 1] The update log {LOG} must be root's alone (owner and "
        "group root:root, no access for its group or others), but it is "
        f"{uid}:{gid} with mode {mode:04o}, and it was left as it is."
    )
    assert said.endswith(
        f"make it so with: sudo chown root:root {LOG} && sudo chmod 0600 {LOG}"
    )
    assert fs.stat(LOG) == ("file", mode, uid, gid)
    assert fs.read(LOG) == b"theirs\n"
    # The log's descriptor is closed, not left open.
    assert fs.operation_names()[-2:] == ["fs_fstat", "fs_close"]


def test_the_install_log_is_never_a_link():
    fs, disk = logging()
    fs.plant_dir(LOG_DIR, mode=0o700)
    fs.plant_link(LOG, "/etc/shadow")
    with pytest.raises(OSError) as raised:
        disk.open_log(LOG, *OWNER)
    assert raised.value.errno == errno.ELOOP


def test_the_install_log_never_has_another_name():
    fs, disk = logging()
    fs.plant_dir(LOG_DIR, mode=0o700)
    fs.plant(LOG, b"")
    fs.fs_link(LOG, LOG_DIR / "elsewhere")
    with pytest.raises(OSError) as raised:
        disk.open_log(LOG, *OWNER)
    assert raised.value.errno == durable.HARD_LINKED


@pytest.mark.parametrize(
    ("mode", "uid", "gid"),
    [
        (0o755, 0, 0),
        (0o750, 0, 0),
        (0o701, 0, 0),
        (0o710, 0, 0),
        (0o700, 1000, 0),
        (0o700, 0, SYSLOG),
        (0o770, 0, SYSLOG),
    ],
)
def test_a_log_directory_not_roots_alone_is_refused(mode, uid, gid):
    # The wrong owner or mode: another account's directory renamed into
    # place, say, which the syslog group can do in /var/log.
    fs, disk = logging()
    fs.plant_dir(LOG_DIR, mode=mode, uid=uid, gid=gid)
    with pytest.raises(OSError) as raised:
        disk.open_log(LOG, *OWNER)
    assert raised.value.errno == durable.NOT_ITS_OWN
    # The PM's wording: the directory, what it is, what it must be, and
    # the exact commands that make it so.
    assert str(raised.value) == (
        f"[Errno 1] The update log's directory {LOG_DIR} must be root's "
        "alone (owner and group root:root, no access for its group or "
        f"others), but it is {uid}:{gid} with mode {mode:04o}, and it was "
        "left as it is. If it is Example's own, make it so with: sudo chown "
        f"root:root {LOG_DIR} && sudo chmod 0700 {LOG_DIR}"
    )
    assert fs.stat(LOG_DIR) == ("dir", mode, uid, gid)
    assert fs.names(LOG_DIR) == []


def linked_log_dir(fs):
    """/var/log as stock, with a link to /etc where the log's directory
    belongs."""
    stock_var_log(fs)
    fs.plant_link(LOG_DIR, "/etc")


def file_log_dir(fs):
    """/var/log as stock, with a file where the log's directory belongs."""
    stock_var_log(fs)
    fs.plant(LOG_DIR, b"")


def linked_logs(fs):
    """A link to /etc where /var/log belongs."""
    fs.plant_dir("/var")
    fs.plant_link(LOGS, "/etc")


@pytest.mark.parametrize(
    ("plant", "number"),
    [
        (linked_log_dir, errno.ELOOP),
        (file_log_dir, errno.ENOTDIR),
        (linked_logs, errno.ELOOP),
    ],
)
def test_a_link_or_file_where_a_log_directory_belongs_is_refused(plant, number):
    fs, disk = machine()
    fs.plant_dir("/etc")
    plant(fs)
    with pytest.raises(OSError) as raised:
        disk.open_log(LOG, *OWNER)
    assert raised.value.errno == number
    assert fs.names("/etc") == []
    # Only a name with nothing at it is made: a link or file there is
    # refused as the open found it, no make tried.
    assert "fs_mkdir_plain_at" not in fs.operation_names()


@pytest.mark.parametrize(
    ("var", "why"),
    [
        ({"mode": 0o777}, "/var is writable by others than root (mode 0777)"),
        ({"mode": 0o775, "gid": SYSLOG}, "/var is writable by others than root"),
        ({"uid": 1000}, "/var belongs to user 1000, not root"),
    ],
)
def test_the_directory_above_var_log_must_be_roots_alone(var, why):
    # /var/log may be the syslog group's to change, but nothing above it.
    fs, disk = machine()
    fs.plant_dir("/var", **var)
    fs.plant_dir(LOGS, mode=0o775, gid=SYSLOG)
    with pytest.raises(OSError) as raised:
        disk.open_log(LOG, *OWNER)
    assert raised.value.errno == durable.NOT_ITS_OWN
    assert why in str(raised.value)
    assert fs.names(LOGS) == []


def test_a_missing_var_log_is_not_made():
    fs, disk = machine()
    fs.plant_dir("/var")
    with pytest.raises(FileNotFoundError):
        disk.open_log(LOG, *OWNER)
    assert fs.names("/var") == []


def test_another_directory_of_roots_alone_renamed_into_place_keeps_the_log_in_it():
    # The residual the spec names: the syslog group may rename another of
    # /var/log's root:root 0700 directories (systemd's private, say) into
    # the log's place. It passes the check, so the log lands there: still
    # inside /var/log, never in a configuration directory.
    fs, disk = logging()
    fs.plant_dir(LOGS / "private", mode=0o700)
    fs.fs_rename(LOGS / "private", LOG_DIR)
    disk.open_log(LOG, *OWNER)("line\n")
    assert fs.names(LOGS) == [LOG_DIR.name]
    assert fs.read(LOG) == b"line\n"


def test_another_services_log_in_a_directory_renamed_into_place_is_left_alone():
    # The residual's bound: an install.log in such a directory that is not
    # root's alone (a DynamicUser service's, say) is refused, never
    # re-owned, so that service's file is left as it was.
    fs, disk = logging()
    fs.plant_dir(LOGS / "private", mode=0o700)
    fs.plant(LOGS / "private" / LOG.name, b"theirs\n", uid=61000, gid=61000)
    fs.fs_rename(LOGS / "private", LOG_DIR)
    with pytest.raises(OSError):
        disk.open_log(LOG, *OWNER)
    assert fs.stat(LOG) == ("file", 0o600, 61000, 61000)
    assert fs.read(LOG) == b"theirs\n"


def rotated(name, number):
    """The ``number``th earlier file of the log ``name``."""
    return name.with_name(f"{name.name}.{number}")


def full_log(fs, disk, *earlier):
    """An install log of 10 bytes, open, with ``earlier`` files beside it,
    each ``(number, content)``."""
    fs.plant_dir(LOG_DIR, mode=0o700)
    fs.plant(LOG, b"0123456789")
    for number, content in earlier:
        fs.plant(rotated(LOG, number), content)
    return disk.open_log(LOG, *OWNER)


def test_a_log_below_its_cap_is_not_rotated():
    fs, disk = logging()
    log = full_log(fs, disk)
    before = len(fs.operations)
    assert disk.rotate_log(log, LOG, *OWNER, cap=11, kept=2) is None
    assert fs.names(LOG_DIR) == [LOG.name]
    assert fs.operation_names()[before:] == ["fs_fstat"]


def test_a_full_log_moves_up_one_name_and_a_new_one_starts():
    # HT-R-030: the oldest kept file is replaced by the one below it, the
    # log becomes NAME.1, and a new log, root's alone, starts at NAME. A
    # line written through the earlier descriptor lands in NAME.1.
    fs, disk = logging()
    log = full_log(fs, disk, (1, b"one"), (2, b"two"))
    fresh, rotated_here = disk.rotate_log(log, LOG, *OWNER, cap=10, kept=2)
    assert rotated_here is True
    log("late\n")
    fresh("new\n")
    assert fs.read(rotated(LOG, 2)) == b"one"
    assert fs.read(rotated(LOG, 1)) == b"0123456789late\n"
    assert fs.read(LOG) == b"new\n"
    assert fs.stat(LOG) == ("file", 0o600, 0, 0)
    assert fs.names(LOG_DIR) == [LOG.name, f"{LOG.name}.1", f"{LOG.name}.2"]
    renames = [op[2:] for op in fs.operations if op[0] == "fs_rename_at"]
    assert renames == [
        (f"{LOG.name}.1", f"{LOG.name}.2"),
        (LOG.name, f"{LOG.name}.1"),
    ]


def test_a_gap_among_the_earlier_files_is_passed_over():
    fs, disk = logging()
    log = full_log(fs, disk, (2, b"two"))
    disk.rotate_log(log, LOG, *OWNER, cap=10, kept=3)
    assert fs.read(rotated(LOG, 3)) == b"two"
    assert fs.read(rotated(LOG, 1)) == b"0123456789"
    assert fs.read(rotated(LOG, 2)) is None


def test_a_rotation_that_fails_keeps_every_line_and_no_descriptor():
    fs, disk = logging()
    # The log's own rename fails, after NAME.1 moved up: the log is still
    # at NAME, written to through the descriptor the run has, and the
    # directory's descriptor is closed.
    log = full_log(fs, disk, (1, b"one"))
    open_before = set(fs._handles)
    real = fs.fs_rename_at

    def rename(at, old, new):
        if old == LOG.name:
            raise OSError(errno.EIO, "Input/output error")
        real(at, old, new)

    fs.fs_rename_at = rename
    with pytest.raises(OSError):
        disk.rotate_log(log, LOG, *OWNER, cap=10, kept=2)
    assert set(fs._handles) == open_before
    log("still\n")
    assert fs.read(LOG) == b"0123456789still\n"
    assert fs.read(rotated(LOG, 2)) == b"one"


def test_a_log_another_run_rotated_is_not_rotated_again():
    # Review of #3528's second part, A1: a run that opened the log before
    # another run rotated it holds a descriptor on what is now NAME.1.
    # Rotating through it again would move the other run's new, nearly
    # empty log up a number and drop the oldest kept file early; instead
    # nothing is renamed and the run switches to the log now at NAME.
    fs, disk = logging()
    first = full_log(fs, disk, (1, b"one"), (2, b"two"))
    second = disk.open_log(LOG, *OWNER)
    fresh, _ = disk.rotate_log(first, LOG, *OWNER, cap=10, kept=2)
    fresh("tiny\n")
    renames = fs.operation_names().count("fs_rename_at")
    switched, rotated_here = disk.rotate_log(second, LOG, *OWNER, cap=10, kept=2)
    assert rotated_here is False
    assert fs.operation_names().count("fs_rename_at") == renames
    switched("next\n")
    second("late\n")
    assert fs.read(LOG) == b"tiny\nnext\n"
    assert fs.read(rotated(LOG, 1)) == b"0123456789late\n"
    assert fs.read(rotated(LOG, 2)) == b"one"


def test_a_log_gone_from_its_name_is_not_rotated_but_started_again():
    # A run killed between the log's rename and the new log's open leaves
    # nothing at NAME: a run still on the old file starts NAME afresh.
    fs, disk = logging()
    log = full_log(fs, disk)
    fs.fs_rename(LOG, rotated(LOG, 1))
    switched, rotated_here = disk.rotate_log(log, LOG, *OWNER, cap=10, kept=2)
    assert rotated_here is False
    switched("new\n")
    assert fs.read(LOG) == b"new\n"
    assert fs.read(rotated(LOG, 1)) == b"0123456789"
    assert fs.read(rotated(LOG, 2)) is None


@pytest.mark.parametrize("switching", [False, True])
def test_a_new_log_that_cannot_be_opened_says_where_the_run_writes(switching):
    # Review A2: once the log's own rename is done (or the log was already
    # rotated by another run), a new log that cannot be opened is
    # NotReopened, naming whether this rotation moved the log, so the run
    # can say it writes on to NAME.1, not that nothing was rotated.
    fs, disk = logging()
    log = full_log(fs, disk)
    if switching:
        fs.fs_rename(LOG, rotated(LOG, 1))
    open_before = set(fs._handles)

    def append_at(at, name, mode, uid, gid):
        raise OSError(errno.ENOSPC, "No space left on device")

    fs.fs_append_at = append_at
    with pytest.raises(durable.NotReopened) as caught:
        disk.rotate_log(log, LOG, *OWNER, cap=10, kept=2)
    assert caught.value.rotated is not switching
    assert caught.value.error.errno == errno.ENOSPC
    assert set(fs._handles) == open_before
    log("still\n")
    assert fs.read(rotated(LOG, 1)) == b"0123456789still\n"
    assert fs.read(LOG) is None


def test_a_rotated_log_keeps_at_least_one_earlier_file():
    fs, disk = logging()
    log = full_log(fs, disk)
    with pytest.raises(ValueError):
        disk.rotate_log(log, LOG, *OWNER, cap=10, kept=0)
    assert fs.names(LOG_DIR) == [LOG.name]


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


class Stop(Exception):
    """What a test's ``stop`` raises: an interrupt, for durable."""


def stopping_after(fs, reads):
    """A ``stop`` that raises once ``fs`` has seen ``reads`` reads."""

    def stop():
        if fs.operation_names().count("fs_read") >= reads:
            raise Stop

    return stop


def test_a_bounded_copy_stops_between_chunks_and_leaves_no_copy():
    # N6 of the independent review: ``stop`` (the supervisor's check, in
    # the host command) is called after each chunk; what it raises ends
    # the copy there, and the copy is removed as after any failure.
    fs, _ = machine()
    disk = durable.Durable(fs, Tokens(), Clock(), stopping_after(fs, 1))
    with pytest.raises(Stop):
        disk.copy_bounded(NAME, STATE / "copy.partial", limit=60, what="x", chunk=4)
    assert fs.operation_names().count("fs_read") == 1
    assert fs.names(STATE) == ["state.json"]
    assert fs.operation_names()[-1] == "fs_close"


def test_a_copy_of_an_open_file_stops_between_chunks():
    fs, disk = trusted()
    fs.plant(TRUSTED / "source", b"0123456789")
    at = disk.open_trusted(TRUSTED)
    source = disk.open_read_at(at, "source")
    target, _ = disk.make_private_at(at, "x")
    disk._stop = stopping_after(fs, 2)
    with pytest.raises(Stop):
        disk.copy_open(source, target, 10, 5.0, "the copy", chunk=2)
    assert fs.operation_names().count("fs_read") == 2
    assert fs.operation_names().count("fs_write") == 1


def test_with_no_stop_a_copy_runs_to_its_end():
    fs, disk = machine()
    disk.copy_bounded(NAME, STATE / "copy.partial", limit=60, what="x", chunk=4)
    assert fs.read(STATE / "copy.partial") == OLD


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


# The walk (R-OTH-11): from the root, one component at a time, no link
# followed, every directory on the way root's and writable by no one
# else; then everything through descriptors.

TRUSTED = PurePosixPath("/srv/backups/sync")


def trusted(mode=0o755):
    """A fake with a root-owned chain to TRUSTED, and a Durable over it."""
    fs = FakeFilesystem()
    fs.plant_dir(TRUSTED, mode=mode)
    return fs, durable.Durable(fs, Tokens(), Clock())


def test_a_walk_reaches_a_trusted_directory_one_component_at_a_time():
    fs, disk = trusted()
    fd = disk.open_trusted(TRUSTED)
    walked = list(fs.operations)
    assert fs.fs_fstat(fd).st_ino == fs._lookup(TRUSTED).inode
    opened = [op for op in walked if op[0] == "fs_open_dir"]
    # The root first (no descriptor), then each name relative to the
    # descriptor before it, never a path the primitives resolve again.
    assert [op[2] for op in opened] == ["/", "srv", "backups", "sync"]
    assert opened[0][1] is None
    assert all(isinstance(op[1], int) for op in opened[1:])
    # Every directory on the way is looked at through its own descriptor,
    # and each one before the last is closed once the next is open.
    assert [op[0] for op in walked].count("fs_fstat") == 4
    assert list(fs._handles) == [fd]


def test_a_walk_says_the_names_it_walked_below_the_root():
    # What a caller compares with a directory it refuses: the names
    # opened, never a string (so /etcetera is not /etc).
    fs, disk = trusted()
    fd, walked = disk.walk_trusted(TRUSTED)
    assert walked == ("srv", "backups", "sync")
    assert fs.fs_fstat(fd).st_ino == fs._lookup(TRUSTED).inode
    _, walked = disk.walk_trusted(PurePosixPath("/"))
    assert walked == ()


def test_the_root_alone_is_a_directory_the_walk_reaches():
    fs, disk = trusted()
    fd = disk.open_trusted(PurePosixPath("/"))
    assert fs.fs_fstat(fd).st_ino == fs.root.inode


@pytest.mark.parametrize("at", ["/srv", "/srv/backups", "/srv/backups/sync"])
@pytest.mark.parametrize(
    ("change", "why"),
    [
        (
            lambda node: setattr(node, "mode", 0o775),
            "is writable by others than root (mode 0775)",
        ),
        (
            lambda node: setattr(node, "mode", 0o757),
            "is writable by others than root (mode 0757)",
        ),
        # A sticky directory, as /tmp: an entry's owner may still rename
        # it, so it is no more trusted than any other writable one.
        (
            lambda node: setattr(node, "mode", 0o1777),
            "is writable by others than root (mode 1777)",
        ),
        (lambda node: setattr(node, "uid", 1000), "belongs to user 1000, not root"),
    ],
    ids=["group-writable", "other-writable", "sticky", "not-roots"],
)
def test_a_directory_on_the_way_that_others_may_change_is_refused(at, change, why):
    fs, disk = trusted()
    change(fs._lookup(PurePosixPath(at)))
    with pytest.raises(durable.Untrusted) as refused:
        disk.open_trusted(TRUSTED)
    assert (refused.value.component, refused.value.why) == (PurePosixPath(at), why)
    assert str(refused.value) == f"{at} {why}"
    # Nothing is left open.
    assert fs._handles == {}


def test_the_root_itself_must_be_trusted():
    fs, disk = trusted()
    fs.root.mode = 0o777
    with pytest.raises(durable.Untrusted) as refused:
        disk.open_trusted(TRUSTED)
    assert refused.value.component == PurePosixPath("/")


@pytest.mark.parametrize("at", ["/srv", "/srv/backups", "/srv/backups/sync"])
def test_an_unowned_walk_takes_anyones_directory_but_still_no_link(at):
    # What the engine asks a product's own directory for: its room.
    fs, disk = trusted()
    node = fs._lookup(PurePosixPath(at))
    node.uid, node.mode = 10001, 0o777
    fd = disk.open_unowned(TRUSTED)
    assert fs.fs_fstat(fd).st_ino == fs._lookup(TRUSTED).inode
    disk.close(fd)
    del fs._lookup(PurePosixPath(at).parent).entries[PurePosixPath(at).name]
    fs.plant_link(at, "/elsewhere")
    with pytest.raises(durable.Untrusted, match="is a link, which is never followed"):
        disk.open_unowned(TRUSTED)
    assert fs._handles == {}


@pytest.mark.parametrize("at", ["/srv", "/srv/backups", "/srv/backups/sync"])
def test_a_link_at_any_component_is_refused_never_followed(at):
    fs, disk = trusted()
    # The link points at a trusted directory too: what is refused is the
    # link itself, wherever it leads.
    fs.plant_dir("/elsewhere/backups/sync")
    elsewhere = PurePosixPath("/elsewhere") / PurePosixPath(at).relative_to("/srv")
    parent = fs._lookup(PurePosixPath(at).parent)
    del parent.entries[PurePosixPath(at).name]
    fs.plant_link(at, elsewhere)
    with pytest.raises(durable.Untrusted) as refused:
        disk.open_trusted(TRUSTED)
    assert refused.value.component == PurePosixPath(at)
    assert refused.value.why == "is a link, which is never followed"
    assert fs._handles == {}


@pytest.mark.parametrize(
    ("plant", "why"),
    [
        (lambda fs: fs.plant("/srv/backups/sync"), "is not a directory"),
        (lambda fs: fs.plant_fifo("/srv/backups/sync"), "is not a directory"),
        (lambda fs: None, "does not exist"),
    ],
    ids=["file", "fifo", "missing"],
)
def test_what_is_not_a_directory_is_refused(plant, why):
    fs = FakeFilesystem()
    fs.plant_dir("/srv/backups")
    plant(fs)
    disk = durable.Durable(fs, Tokens(), Clock())
    with pytest.raises(durable.Untrusted) as refused:
        disk.open_trusted(TRUSTED)
    assert (refused.value.component, refused.value.why) == (TRUSTED, why)


@pytest.mark.parametrize("path", ["srv/backups", "//srv/backups", "/srv/../etc"])
def test_a_walk_takes_only_an_absolute_plain_path(path):
    fs, disk = trusted()
    with pytest.raises(durable.Untrusted, match="is not an absolute path"):
        disk.open_trusted(PurePosixPath(path))
    assert fs.operations == []


def test_a_descriptor_keeps_reaching_the_directory_it_opened():
    # A name changed after the walk changes nothing the descriptor reaches.
    fs, disk = trusted()
    fd = disk.open_trusted(TRUSTED)
    directory = fs._lookup(TRUSTED)
    del fs._lookup(TRUSTED.parent).entries["sync"]
    fs.plant_link(TRUSTED, "/etc")
    made = disk.make_dir_at(fd, "work", 0o700, 10001, 10001)
    assert "work" in directory.entries
    assert disk.fstat(made).st_uid == 10001


def test_a_directory_made_through_a_descriptor_has_its_owner_and_mode():
    fs, disk = trusted()
    fd = disk.open_trusted(TRUSTED)
    made = disk.make_dir_at(fd, "work", 0o700, 10001, 10001)
    assert fs.stat(TRUSTED / "work") == ("dir", 0o700, 10001, 10001)
    found = disk.fstat(made)
    assert (found.st_uid, found.st_gid, found.st_mode & 0o7777) == (10001, 10001, 0o700)
    assert fs.operations[-2][0] == "fs_mkdir_at"


@pytest.mark.parametrize("name", ["", ".", "..", "a/b", "/", "a\0b"])
def test_a_call_through_a_descriptor_takes_one_plain_name(name):
    fs, disk = trusted()
    fd = disk.open_trusted(TRUSTED)
    before = len(fs.operations)
    for call in (
        lambda: disk.open_dir_at(fd, name),
        lambda: disk.make_dir_at(fd, name, 0o700, 0, 0),
        lambda: disk.open_read_at(fd, name),
        lambda: disk.unlink_at(fd, name),
        lambda: disk.write_at(fd, name, b"x", 0o600, 0, 0),
        lambda: disk.remove_dir_at(fd, name),
        lambda: disk.stat_at(fd, name),
        lambda: disk.link_new(fd, fd, ["x", name]),
    ):
        with pytest.raises(ValueError, match="is not a name in a directory"):
            call()
    assert len(fs.operations) == before


def test_a_capped_read_ends_at_the_files_end_or_one_byte_past_the_limit():
    """However few bytes each read gives."""
    fs, disk = trusted()
    fs.plant(TRUSTED / "copy", b"abcdef")
    read = fs.fs_read
    fs.fs_read = lambda fd, size: read(fd, min(size, 2))
    for limit, data in ((9, b"abcdef"), (6, b"abcdef"), (5, b"abcdef"), (3, b"abcd")):
        fd = disk.open_read(TRUSTED / "copy")
        assert disk.read_capped(fd, limit) == data
        disk.close(fd)


def test_a_file_is_opened_through_a_descriptor_with_no_link_followed():
    fs, disk = trusted()
    fs.plant(TRUSTED / "copy", b"x")
    fs.plant_link(TRUSTED / "link", TRUSTED / "copy")
    fs.plant_dir(TRUSTED / "dir")
    fd = disk.open_trusted(TRUSTED)
    assert disk.read_open(disk.open_read_at(fd, "copy"), 8) == b"x"
    with pytest.raises(OSError) as raised:
        disk.open_read_at(fd, "link")
    assert raised.value.errno == errno.ELOOP
    with pytest.raises(OSError) as raised:
        disk.open_read_at(fd, "dir")
    assert raised.value.errno == durable.NOT_REGULAR


def test_roots_private_file_has_no_name_until_it_is_linked():
    fs, disk = trusted()
    at = disk.open_trusted(TRUSTED)
    fd, name = disk.make_private_at(at, "fallback")
    assert name is None
    assert ("fs_tmpfile_at", at, 0o600, 0, 0) in fs.operations
    assert fs.names(TRUSTED) == []
    fs.fs_write(fd, b"SQLite")
    assert disk.pread(fd, 3, 0) == b"SQL"
    found = disk.fstat(fd)
    assert (found.st_mode & 0o7777, found.st_uid, found.st_nlink) == (0o600, 0, 0)
    assert disk.link_new(fd, at, ["named"]) == "named"
    assert fs.read(TRUSTED / "named") == b"SQLite"
    assert disk.fstat(fd).st_nlink == 1


def no_tmpfile(fs, number):
    """Make the fake's ``fs_tmpfile_at`` fail with ``number``."""

    def tmpfile(at, mode, uid, gid):
        raise OSError(number, os.strerror(number))

    fs.fs_tmpfile_at = tmpfile


@pytest.mark.parametrize("number", [errno.EOPNOTSUPP, errno.EISDIR])
def test_with_no_tmpfile_roots_private_file_is_made_at_the_name_given(number):
    fs, disk = trusted()
    at = disk.open_trusted(TRUSTED)
    no_tmpfile(fs, number)
    fd, name = disk.make_private_at(at, "fallback")
    assert name == "fallback"
    assert fs.stat(TRUSTED / "fallback") == ("file", 0o600, 0, 0)
    assert ("fs_create_at", at, "fallback", 0o600, 0, 0) in fs.operations
    fs.fs_write(fd, b"x")
    assert disk.pread(fd, 1, 0) == b"x"
    # Exclusively: a name taken is never opened.
    with pytest.raises(FileExistsError):
        disk.make_private_at(at, "fallback")


def test_a_tmpfile_failing_otherwise_is_raised_with_nothing_made():
    fs, disk = trusted()
    at = disk.open_trusted(TRUSTED)
    no_tmpfile(fs, errno.ENOSPC)
    with pytest.raises(OSError) as raised:
        disk.make_private_at(at, "fallback")
    assert raised.value.errno == errno.ENOSPC
    assert fs.names(TRUSTED) == []


def test_a_fallback_name_is_one_plain_name():
    fs, disk = trusted()
    at = disk.open_trusted(TRUSTED)
    no_tmpfile(fs, errno.EOPNOTSUPP)
    with pytest.raises(ValueError, match="is not a name in a directory"):
        disk.make_private_at(at, "../x")


def copying(content, size, chunk=4):
    """Copy ``size`` bytes of a file holding ``content`` into a new one,
    ``chunk`` bytes at a time; return the fake, the count and the copy."""
    fs, disk = trusted()
    fs.plant(TRUSTED / "source", content)
    at = disk.open_trusted(TRUSTED)
    source = disk.open_read_at(at, "source")
    target, _ = disk.make_private_at(at, "x")
    copied = disk.copy_open(source, target, size, 5.0, "the copy", chunk=chunk)
    return fs, copied, disk.pread(target, 1 << 10, 0)


def test_a_copy_of_an_open_file_stops_at_the_size_it_is_given():
    # The source holds more than the size checked: nothing past it is
    # read, so a writer that never stops cannot make the copy grow.
    fs, copied, data = copying(b"0123456789", 6)
    assert (copied, data) == (6, b"012345")
    reads = [op[2] for op in fs.operations if op[0] == "fs_read"]
    assert reads == [4, 2]


def test_a_copy_of_an_open_file_that_ends_first_says_how_much_it_copied():
    _, copied, data = copying(b"0123", 10)
    assert (copied, data) == (4, b"0123")


def test_a_copy_of_an_open_file_is_bounded_by_its_limit():
    fs, disk = trusted()
    fs.plant(TRUSTED / "source", b"0123456789")
    at = disk.open_trusted(TRUSTED)
    source = disk.open_read_at(at, "source")
    target, _ = disk.make_private_at(at, "x")
    disk._clock = Clock(step=3.0)
    with pytest.raises(durable.TimedOut):
        disk.copy_open(source, target, 10, 5.0, "the copy", chunk=2)


def test_a_failed_flush_through_a_descriptor_names_what():
    fs, disk = trusted()
    fd = disk.open_trusted(TRUSTED)
    fs.failures[len(fs.operations)] = OSError(errno.EIO, "I/O error")
    with pytest.raises(durable.NotFlushed) as raised:
        disk.flush_open("the backup", "/srv/backups/sync", fd)
    assert raised.value.unflushed == ("/srv/backups/sync",)
    assert "Could not flush /srv/backups/sync for the backup" in str(raised.value)


def held_copy(content=b"new"):
    """A fake with TRUSTED/copy, TRUSTED's descriptor and the copy's."""
    fs, disk = trusted()
    fs.plant(TRUSTED / "copy", content)
    at = disk.open_trusted(TRUSTED)
    return fs, disk, at, disk.open_read_at(at, "copy")


def test_a_new_name_passes_over_whatever_is_there_and_replaces_nothing():
    fs, disk, at, fd = held_copy()
    fs.plant(TRUSTED / "a", b"old")
    fs.plant_link(TRUSTED / "b", "/etc/passwd")
    fs.plant_dir(TRUSTED / "c")
    fs.plant_fifo(TRUSTED / "d")
    assert disk.link_new(fd, at, ["a", "b", "c", "d", "e", "f"]) == "e"
    assert fs.read(TRUSTED / "e") == b"new" and fs.read(TRUSTED / "a") == b"old"
    assert fs.stat(TRUSTED / "b") == ("link", 0o777, 0, 0)
    assert "f" not in fs.names(TRUSTED)


def test_with_every_name_taken_none_is_replaced():
    fs, disk, at, fd = held_copy()
    fs.plant(TRUSTED / "a", b"old")
    before = fs.snapshot()
    with pytest.raises(FileExistsError, match="every name is taken"):
        disk.link_new(fd, at, ["a"])
    assert fs.snapshot() == before


def test_a_link_failing_otherwise_is_raised_as_it_is():
    fs, disk, at, fd = held_copy()
    # The held file's fstat, then the first link.
    fs.failures[len(fs.operations) + 1] = OSError(errno.EXDEV, "cross-device")
    with pytest.raises(OSError) as raised:
        disk.link_new(fd, at, ["a", "b"])
    assert raised.value.errno == errno.EXDEV
    assert [op[0] for op in fs.operations].count("fs_link_open") == 1


@pytest.mark.parametrize("planted", ["link", "hard link"])
def test_a_new_name_is_the_open_file_whatever_its_old_name_now_reaches(planted):
    # R-OTH-11: the name the copy was opened by is changed after the open
    # (moved aside, something else put there); the link is the file held.
    fs, disk, at, fd = held_copy()
    held = disk.fstat(fd)
    fs.plant(TRUSTED / "theirs", b"theirs", uid=10001, gid=10001)
    directory = fs._lookup(TRUSTED)
    directory.entries["aside"] = directory.entries.pop("copy")
    if planted == "link":
        fs.plant_link(TRUSTED / "copy", TRUSTED / "theirs")
    else:
        directory.entries["copy"] = directory.entries["theirs"]
    assert disk.link_new(fd, at, ["a"]) == "a"
    assert fs.fs_lstat(TRUSTED / "a").st_ino == held.st_ino
    assert fs.read(TRUSTED / "a") == b"new"


def test_a_file_whose_last_name_was_removed_cannot_be_linked():
    fs, disk, at, fd = held_copy()
    del fs._lookup(TRUSTED).entries["copy"]
    with pytest.raises(FileNotFoundError):
        disk.link_new(fd, at, ["a"])
    assert "a" not in fs.names(TRUSTED)


def linking_another(fs, other):
    """Make ``fs_link_open`` link the file at ``other`` instead of the one
    held, as a primitive that resolved a name would."""

    def link(fd, to_at, to_name):
        fs.operations.append(("fs_link_open", fd, to_at, to_name))
        fs._dir(to_at).entries[to_name] = fs._lookup(other)
        fs._dir(to_at).pending.append(
            (f"link {to_name}", (("set", to_name, fs._lookup(other)),))
        )

    fs.fs_link_open = link


def test_a_new_name_that_is_not_the_file_held_is_removed_and_refused():
    fs, disk, at, fd = held_copy()
    fs.plant(TRUSTED / "theirs", b"theirs", uid=10001, gid=10001)
    linking_another(fs, TRUSTED / "theirs")
    with pytest.raises(durable.Mislinked) as raised:
        disk.link_new(fd, at, ["a", "b"])
    assert (raised.value.name, raised.value.removed) == ("a", True)
    assert fs.names(TRUSTED) == ["copy", "theirs"]
    # Its removal is on the disk: no reboot finds the wrong file named.
    assert {tuple(r.names(TRUSTED)) for r in fs.reboots()} == {("copy", "theirs")}


def test_a_wrong_new_name_that_cannot_be_removed_says_so():
    fs, disk, at, fd = held_copy()
    fs.plant(TRUSTED / "theirs", b"theirs", uid=10001, gid=10001)
    linking_another(fs, TRUSTED / "theirs")
    real = fs.fs_unlink_at

    def unlink(at, name):
        raise OSError(errno.EROFS, "read-only")

    fs.fs_unlink_at = unlink
    with pytest.raises(durable.Mislinked) as raised:
        disk.link_new(fd, at, ["a"])
    fs.fs_unlink_at = real
    assert (raised.value.name, raised.value.removed) == ("a", False)


def test_a_new_name_that_cannot_be_looked_at_counts_as_another_file():
    fs, disk, at, fd = held_copy()

    def stat_at(at, name):
        raise OSError(errno.EIO, "I/O error")

    fs.fs_stat_at = stat_at
    with pytest.raises(durable.Mislinked) as raised:
        disk.link_new(fd, at, ["a"])
    assert raised.value.removed
    assert fs.names(TRUSTED) == ["copy"]


def test_a_name_in_an_open_directory_is_described_as_itself_no_link_followed():
    fs, disk, at, fd = held_copy(b"whole")
    fs.plant_link(TRUSTED / "link", TRUSTED / "copy")
    found = disk.stat_at(at, "copy")
    assert stat.S_ISREG(found.st_mode) and found.st_size == 5
    assert found.st_ino == disk.fstat(fd).st_ino
    assert stat.S_ISLNK(disk.stat_at(at, "link").st_mode)
    with pytest.raises(FileNotFoundError):
        disk.stat_at(at, "gone")
    assert fs.operations[-1] == ("fs_stat_at", at, "gone")


def test_free_space_is_what_others_than_root_may_use_on_the_descriptors_filesystem():
    fs, disk = trusted()
    fs.plant_dir("/srv/other")
    assert fs.mount(TRUSTED, 12288) == 1
    fd = disk.open_trusted(TRUSTED)
    before = len(fs.operations)
    # 3 blocks of 4096 bytes: not the 25,603 that count root's reserve
    # (f_bfree), and not in units of the preferred read (f_bsize, 65536).
    assert disk.room(fd) == (1, 12288)
    # One reading of each: the device, then the filesystem's figures.
    assert fs.operations[before:] == [("fs_fstat", fd), ("fs_statvfs", fd)]
    # Another directory's descriptor, another filesystem: the root's.
    other = disk.open_trusted(PurePosixPath("/srv/other"))
    assert disk.room(other) == (0, 107374182400)
    assert fs.mount("/srv/other", 5, block=1) == 2
    assert disk.room(other) == (2, 5) and disk.room(fd) == (1, 12288)
    # What cannot be read raises as the system raises it.
    fs.failures[len(fs.operations) + 1] = OSError(errno.EIO, "I/O error")
    with pytest.raises(OSError, match="I/O error"):
        disk.room(fd)
    # A filesystem that reports no size (a tmpfs mounted with none)
    # reads 0 free: it is told apart, by its count of blocks alone,
    # from one that has a size and nothing free.
    fs.space[1] = (None, 4096)
    assert disk.room(fd) == (1, None)
    fs.space[1] = (0, 4096)
    assert disk.room(fd) == (1, 0)
    # A walk's refusal never holds an error's own text (its strerror
    # alone, or fixed words).
    fs.failures[len(fs.operations)] = OSError("\x1b[2Jtext of its own")
    with pytest.raises(durable.Untrusted) as refused:
        disk.open_trusted(TRUSTED)
    assert refused.value.why == "could not be opened (no reason given)"


# A file written through its directory's descriptor.


def writes_at(**faults):
    """``trusted`` with TRUSTED/key, and that written again there as
    another user's; with each of ``faults`` set on the filesystem first."""
    fs, disk = trusted()
    fs.plant(TRUSTED / "key", OLD)
    at = disk.open_trusted(TRUSTED)
    before = len(fs.operations)
    for name, value in faults.items():
        setattr(fs, name, value)
    return fs, before, lambda: disk.write_at(at, "key", NEW, 0o600, 10001, 10001)


def test_a_file_written_through_a_descriptor_is_whole_whenever_the_power_is_cut():
    fs, before, write = writes_at()
    write()
    assert fs.names(TRUSTED) == ["key"] and len(fs._handles) == 1
    for rebooted in fs.reboots():
        assert rebooted.read(TRUSTED / "key") == NEW
        assert rebooted.stat(TRUSTED / "key") == ("file", 0o600, 10001, 10001)
    for cut in range(before, len(fs.operations)):
        fs, _, write = writes_at(cut_at=cut)
        with pytest.raises(PowerCut):
            write()
        for rebooted in fs.reboots():
            assert rebooted.read(TRUSTED / "key") in (OLD, NEW)
            left = set(rebooted.names(TRUSTED)) - {"key"}
            assert {durable.leftover_of(name) for name in left} <= {"key"}


@pytest.mark.parametrize("failing", ["fs_write", "fs_fsync", "fs_rename_at"])
def test_a_failed_write_through_a_descriptor_leaves_the_old_file_alone(failing):
    def fail(*_):
        raise OSError(errno.ENOSPC, "No space left on device")

    fs, _, write = writes_at(**{failing: fail})
    with pytest.raises((OSError, durable.NotFlushed)):
        write()
    assert fs.read(TRUSTED / "key") == OLD
    assert fs.names(TRUSTED) == ["key"] and len(fs._handles) == 1


def test_a_write_through_a_descriptor_follows_no_name_swapped_meanwhile():
    fs, _, write = writes_at()
    held = fs._lookup(TRUSTED)
    del fs._lookup(TRUSTED.parent).entries[TRUSTED.name]
    fs.plant_link(TRUSTED, "/etc")
    write()
    assert held.entries["key"].content == NEW


# A tree that another program filled, put in place.


def filled():
    """``trusted`` with TRUSTED/new as another program left it, nothing of
    it on the disk yet, beside an empty TRUSTED/tree; and TRUSTED's
    descriptor."""
    fs, disk = trusted()
    fs.plant_dir(TRUSTED / "tree")
    fs.place_dir(TRUSTED / "new")
    fs.place_dir(TRUSTED / "new/css")
    fs.place(TRUSTED / "new/css/a", b"aa")
    fs.place(TRUSTED / "new/b", b"bb")
    fs.plant_link(TRUSTED / "new/link", "/etc/shadow")
    return fs, disk, disk.open_trusted(TRUSTED)


def test_a_tree_is_put_in_place_whole_or_not_at_all_whenever_the_power_is_cut():
    fs, disk, at = filled()
    before = len(fs.operations)
    disk.move_dir_at(at, "new", "tree")
    assert fs.names(TRUSTED) == ["tree"] and list(fs._handles) == [at]
    # On the disk already, with nothing left to flush.
    assert [each.names(TRUSTED) for each in fs.reboots()] == [["tree"]]
    for cut in range(before, len(fs.operations)):
        fs, disk, at = filled()
        fs.cut_at = cut
        with pytest.raises(PowerCut):
            disk.move_dir_at(at, "new", "tree")
        for rebooted in fs.reboots():
            if rebooted.names(TRUSTED / "tree"):
                assert rebooted.read(TRUSTED / "tree/css/a") == b"aa"
                assert rebooted.read(TRUSTED / "tree/b") == b"bb"


def test_a_tree_never_replaces_one_that_holds_anything():
    fs, disk, at = filled()
    fs.plant(TRUSTED / "tree/kept", b"kept")
    with pytest.raises(OSError) as raised:
        disk.move_dir_at(at, "new", "tree")
    assert raised.value.errno == errno.ENOTEMPTY
    assert fs.read(TRUSTED / "tree/kept") == b"kept"
    assert fs.read(TRUSTED / "new/b") == b"bb"


def test_a_tree_whose_flush_fails_is_not_moved():
    fs, disk, at = filled()
    fs.fs_fsync = lambda fd: (_ for _ in ()).throw(OSError(errno.EIO, "I/O error"))
    with pytest.raises(durable.NotFlushed, match="new/b for moving new to tree"):
        disk.move_dir_at(at, "new", "tree")
    assert fs.names(TRUSTED) == ["new", "tree"] and list(fs._handles) == [at]


# A tree removed through descriptors (R-PROC-11): the installer's working
# directory, left by a run killed outright.


def tree_under_trusted():
    """``trusted`` with a tree at TRUSTED/work: a file, a FIFO, a link to
    a file outside the tree and one to a directory outside it, and a
    nested directory; and the descriptor of TRUSTED."""
    fs, disk = trusted()
    fs.plant(TRUSTED / "outside", b"kept")
    fs.plant_dir(TRUSTED / "elsewhere")
    fs.plant(TRUSTED / "elsewhere/inner", b"kept too")
    fs.plant(TRUSTED / "work/a/b/file", b"x")
    fs.plant_fifo(TRUSTED / "work/a/fifo")
    fs.plant_link(TRUSTED / "work/to-file", TRUSTED / "outside")
    fs.plant_link(TRUSTED / "work/a/to-dir", TRUSTED / "elsewhere")
    return fs, disk, disk.open_trusted(TRUSTED)


def test_a_tree_is_removed_through_descriptors_and_no_link_is_followed():
    fs, disk, at = tree_under_trusted()
    assert disk.remove_tree_at(at, "work") == 7
    assert fs.names(TRUSTED) == ["elsewhere", "outside"]
    # What each link reached is untouched.
    assert fs.read(TRUSTED / "outside") == b"kept"
    assert fs.read(TRUSTED / "elsewhere/inner") == b"kept too"
    # Only the descriptor-relative primitives: no path is resolved again,
    # and every directory opened is closed.
    used = set(fs.operation_names()) - {"fs_open_dir", "fs_fstat", "fs_close"}
    assert used == {"fs_stat_at", "fs_list_dir", "fs_unlink_at", "fs_rmdir_at"}
    opened = [op[2] for op in fs.operations if op[0] == "fs_open_dir"]
    assert opened[-3:] == ["work", "a", "b"]
    assert list(fs._handles) == [at]


@pytest.mark.parametrize("kind", ["file", "link", "fifo", None])
def test_anything_else_at_the_name_is_removed_by_its_name_alone(kind):
    fs, disk = trusted()
    fs.plant(TRUSTED / "outside", b"kept")
    plant = {
        "file": lambda: fs.plant(TRUSTED / "work", b"x"),
        "link": lambda: fs.plant_link(TRUSTED / "work", TRUSTED),
        "fifo": lambda: fs.plant_fifo(TRUSTED / "work"),
        None: lambda: None,
    }
    plant[kind]()
    at = disk.open_trusted(TRUSTED)
    assert disk.remove_tree_at(at, "work") == (0 if kind is None else 1)
    assert fs.names(TRUSTED) == ["outside"]


def chain(fs, levels):
    """A chain of ``levels`` directories at TRUSTED/work, the top's the
    first, a file in the last."""
    path = TRUSTED / "work"
    for level in range(1, levels):
        path /= str(level)
    fs.plant_dir(path)
    fs.plant(path / "file")


@pytest.mark.parametrize(("levels", "passes"), [(4, True), (5, False)])
def test_a_tree_deeper_than_its_bound_is_refused_before_it_goes_deeper(levels, passes):
    # The file makes one level more: four levels pass a depth of 5, five
    # make six, which do not.
    fs, disk = trusted()
    chain(fs, levels)
    at = disk.open_trusted(TRUSTED)
    if passes:
        assert disk.remove_tree_at(at, "work", depth=5) == levels + 1
        assert fs.names(TRUSTED) == []
        return
    with pytest.raises(durable.NotRemoved) as refused:
        disk.remove_tree_at(at, "work", depth=5)
    assert str(refused.value) == "work/1/2/3/4 takes the tree past 5 levels"
    assert "fs_unlink_at" not in fs.operation_names()
    assert list(fs._handles) == [at]
    assert durable.TREE_DEPTH == 16


@pytest.mark.parametrize(("files", "passes"), [(3, True), (4, False)])
def test_a_tree_of_more_names_than_its_bound_is_refused_once_listed(files, passes):
    # The top, its one directory and its files: 2 + files names.
    fs, disk = trusted()
    for number in range(files):
        fs.plant(TRUSTED / f"work/dir/{number}")
    at = disk.open_trusted(TRUSTED)
    if passes:
        assert disk.remove_tree_at(at, "work", names=5) == 5
        return
    with pytest.raises(durable.NotRemoved, match="^work/dir takes the tree past 5"):
        disk.remove_tree_at(at, "work", names=5)
    # Refused as the directory was listed, before any name in it went.
    assert "fs_unlink_at" not in fs.operation_names()
    assert durable.TREE_NAMES == 10_000


def test_a_directory_on_another_filesystem_is_never_entered():
    fs, disk = trusted()
    fs.plant(TRUSTED / "work/mounted/file")
    fs.mount(TRUSTED / "work/mounted", 4096)
    at = disk.open_trusted(TRUSTED)
    with pytest.raises(durable.NotRemoved, match="^work/mounted is on another"):
        disk.remove_tree_at(at, "work")
    assert fs.names(TRUSTED / "work/mounted") == ["file"]


def test_a_failure_is_raised_as_it_is_and_what_was_removed_stays_removed(
    monkeypatch,
):
    fs, disk, at = tree_under_trusted()

    def busy(at, name):
        raise OSError(errno.EBUSY, "Device or resource busy")

    monkeypatch.setattr(fs, "fs_rmdir_at", busy)
    with pytest.raises(OSError, match="busy"):
        disk.remove_tree_at(at, "work")
    # The first directory's rmdir (work/a/b) failed: its file stays gone.
    assert fs.names(TRUSTED / "work/a/b") == []
    assert list(fs._handles) == [at]


def test_a_name_gone_meanwhile_is_passed_over(monkeypatch):
    fs, disk, at = tree_under_trusted()
    unlink = fs.fs_unlink_at

    def raced(at, name):
        # Removed by someone else between the look and the unlink.
        unlink(at, name)
        raise FileNotFoundError(errno.ENOENT, "gone", name)

    monkeypatch.setattr(fs, "fs_unlink_at", raced)
    # Each of the four that are no directory was gone by its unlink, so
    # only the three directories count as this call's.
    assert disk.remove_tree_at(at, "work") == 3
    assert fs.names(TRUSTED) == ["elsewhere", "outside"]


def test_a_signal_stops_a_removal_between_names():
    fs, _ = trusted()
    fs.plant(TRUSTED / "work/a")
    fs.plant(TRUSTED / "work/b")
    checks = []

    def stop():
        checks.append(len(fs.operations))
        if len(checks) == 3:
            raise KeyboardInterrupt

    disk = durable.Durable(fs, Tokens(), Clock(), stop=stop)
    at = disk.open_trusted(TRUSTED)
    with pytest.raises(KeyboardInterrupt):
        disk.remove_tree_at(at, "work")
    # Checked before each name: stopped before b, so a was removed, and b
    # and the top are still there.
    assert fs.names(TRUSTED / "work") == ["b"]
    assert list(fs._handles) == [at]


def swap_in(fs, path):
    """Move the directory at ``path`` aside (to ``path.old``) and plant
    another there, holding a file of its own, as only root could."""
    parent = fs._lookup(path.parent)
    parent.entries[f"{path.name}.old"] = parent.entries.pop(path.name)
    fs.plant(path / "precious", b"not the tree's")


def test_a_directory_swapped_in_as_it_is_opened_is_never_entered():
    fs, disk, at = tree_under_trusted()
    real = fs.fs_open_dir

    def swapping(at, name):
        # Between the look at work/a and its open.
        if name == "a":
            swap_in(fs, TRUSTED / "work/a")
        return real(at, name)

    fs.fs_open_dir = swapping
    with pytest.raises(durable.Replaced, match="^work/a changed as it was opened$"):
        disk.remove_tree_at(at, "work")
    assert fs.names(TRUSTED / "work/a") == ["precious"]
    assert list(fs._handles) == [at]


def test_a_directory_swapped_in_as_it_was_emptied_is_never_removed():
    fs, disk = trusted()
    fs.plant(TRUSTED / "work/a/file")
    real = fs.fs_unlink_at

    def swapping(at, name):
        # Once a is emptied, another, empty directory takes its name: an
        # rmdir by the name alone would remove it.
        real(at, name)
        work = fs._lookup(TRUSTED / "work")
        work.entries["a.old"] = work.entries.pop("a")
        fs.plant_dir(TRUSTED / "work/a")

    fs.fs_unlink_at = swapping
    at = disk.open_trusted(TRUSTED)
    with pytest.raises(durable.Replaced, match="^work/a changed as it was emptied$"):
        disk.remove_tree_at(at, "work")
    assert fs.stat(TRUSTED / "work/a") == ("dir", 0o755, 0, 0)


def test_a_top_that_is_not_the_one_expected_is_left_untouched():
    fs, disk, at = tree_under_trusted()
    made = disk.stat_at(at, "work")
    with pytest.raises(durable.Replaced, match="^work is not the one expected$"):
        disk.remove_tree_at(at, "work", expected=(made.st_dev, made.st_ino + 1))
    assert "fs_unlink_at" not in fs.operation_names()
    assert disk.remove_tree_at(at, "work", expected=(made.st_dev, made.st_ino)) == 7


@pytest.mark.parametrize("primitive", ["fs_open_dir", "fs_rmdir_at"])
def test_a_directory_gone_as_it_is_opened_or_removed_is_passed_over(primitive):
    fs, disk = trusted()
    fs.plant(TRUSTED / "work/a/file")
    real = getattr(fs, primitive)

    def gone(at, name):
        if name == "a":
            del fs._lookup(TRUSTED / "work").entries["a"]
        return real(at, name)

    setattr(fs, primitive, gone)
    at = disk.open_trusted(TRUSTED)
    # Only the top counts as removed by this call, and its file if it
    # was reached first.
    assert disk.remove_tree_at(at, "work") == (1 if primitive == "fs_open_dir" else 2)
    assert fs.names(TRUSTED) == []


def test_a_directory_swapped_in_at_its_rmdir_is_removed_the_accepted_residual():
    """The identity check before an ``rmdir`` and the ``rmdir`` are two
    operations: an empty directory swapped in exactly between them is
    the one removed. This is the accepted residual (remove_tree_at's
    docstring): only root can write the directory above, and ``rmdir``
    removes only an empty directory."""
    fs, disk = trusted()
    fs.plant(TRUSTED / "work/file")
    real = fs.fs_rmdir_at

    def swapping(at, name):
        fs._lookup(TRUSTED).entries["work.old"] = fs._lookup(TRUSTED).entries.pop(name)
        fs.plant_dir(TRUSTED / name)
        return real(at, name)

    fs.fs_rmdir_at = swapping
    at = disk.open_trusted(TRUSTED)
    assert disk.remove_tree_at(at, "work") == 2
    # The swapped-in, empty one went; the one walked, emptied, is left.
    assert fs.names(TRUSTED) == ["work.old"] and fs.names(TRUSTED / "work.old") == []


def test_a_refusals_names_are_kept_raw_and_said_bounded():
    fs, disk = trusted()
    odd = "\x1b[2J" + "y" * 300
    fs.plant(TRUSTED / "work" / odd / "file")
    fs.mount(TRUSTED / "work" / odd, 4096)
    at = disk.open_trusted(TRUSTED)
    with pytest.raises(durable.NotRemoved) as refused:
        disk.remove_tree_at(at, "work")
    assert refused.value.way == ("work", odd)
    assert refused.value.path == f"work/{odd}"
    text = str(refused.value)
    assert text == f"{output.shown(f'work/{odd}')} is on another filesystem"
    assert "\x1b" not in text and "y" * 300 not in text


# A file only root can change (``open_trusted_file``): what a tool's own
# zipapp must be.

ZIPAPP = PurePosixPath("/usr/local/sbin/tool")


def sbin(mode=0o755, **meta):
    """A fake with a tool at ``ZIPAPP`` as the system keeps one."""
    fs, disk = machine(existing=False)
    for directory in ("/usr", "/usr/local"):
        fs.plant_dir(directory)
    fs.plant_dir(ZIPAPP.parent)
    fs.plant(ZIPAPP, b"PK zipapp", mode=mode, **meta)
    return fs, disk


def test_a_trusted_file_is_opened_with_nothing_else_left_open():
    fs, disk = sbin()
    fd = disk.open_trusted_file(ZIPAPP)
    assert disk.read_open(fd, 100) == b"PK zipapp"
    disk.close(fd)
    assert not fs._handles


def linked_file(fs):
    """A link at the tool's name."""
    fs.plant("/usr/other", b"PK zipapp", mode=0o755)
    fs.fs_unlink(ZIPAPP)
    fs.plant_link(ZIPAPP, "/usr/other")


def shared_directory(fs):
    """A directory others may write, on the way to the tool."""
    fs.plant_dir("/usr/local").mode = 0o775


@pytest.mark.parametrize(
    ("change", "component", "why"),
    [
        (linked_file, ZIPAPP, "is a link, which is never followed"),
        (lambda fs: fs.fs_unlink(ZIPAPP), ZIPAPP, "does not exist"),
        (
            lambda fs: fs.fs_link(ZIPAPP, PurePosixPath("/usr/x")),
            ZIPAPP,
            "has another name too",
        ),
        (
            shared_directory,
            PurePosixPath("/usr/local"),
            "is writable by others than root (mode 0775)",
        ),
    ],
    ids=["link", "missing", "second-name", "directory"],
)
def test_a_file_others_could_change_is_refused(change, component, why):
    fs, disk = sbin()
    change(fs)
    with pytest.raises(durable.Untrusted) as refused:
        disk.open_trusted_file(ZIPAPP)
    assert (refused.value.path, refused.value.component) == (ZIPAPP, component)
    assert refused.value.why == why
    assert not fs._handles


@pytest.mark.parametrize(
    ("meta", "why"),
    [
        ({"uid": 1000}, "belongs to user 1000, not root"),
        ({"mode": 0o775}, "is writable by others than root (mode 0775)"),
        ({"mode": 0o757}, "is writable by others than root (mode 0757)"),
    ],
)
def test_a_file_of_another_owner_or_mode_is_refused(meta, why):
    fs, disk = sbin(**meta)
    with pytest.raises(durable.Untrusted, match=re.escape(why)):
        disk.open_trusted_file(ZIPAPP)
    assert not fs._handles
