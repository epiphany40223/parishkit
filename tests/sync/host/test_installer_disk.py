"""The installer's disk check (tier L, tasks 7.1d2a and 7.1d2b).

What task 7.1d2a builds of it: ``preflight.swaps``, the strict reading
of the kernel's table of the swap in use (B-21), against the fake
host's. No flow calls it yet, so it is called here as the check will
call it, with the host's own ``swaps``; a table that cannot be read
refuses in the reader's own words, naming a line by its number and
never its text, and a host without the table is told apart from one
without swap. Free space itself is ``durable``'s (test_durable.py) and
the fake filesystem's (test_fakefs.py).
"""

import errno

import pytest

from parishkit.sync.host import preflight

from .fakehost import FakeHost

HEADING = b"Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n"
# A swapfile and a partition, as Linux 6.8 writes them: the name padded
# to 40 columns, and a second tab after a figure under 8 digits.
FILE = b"/swapfile.parishkit-sync" + b" " * 16 + b"file\t\t1048572\t\t0\t\t-2\n"
PARTITION = b"/dev/sda2" + b" " * 31 + b"partition\t16777212\t10485760\t5\n"
SIXTY_FOUR_KIB = 65536
# A line whose name fills a table to exactly 64 KiB.
REST = b" file\t\t8\t\t8\t\t0\n"
FULL = HEADING + b"/" + b"a" * 65481 + REST


def test_the_fake_table_is_the_kernels_form():
    host = FakeHost()
    assert host.swaps(SIXTY_FOUR_KIB) == HEADING
    host.swap = [
        ("/swapfile.parishkit-sync", "file", 1048572, 0, -2),
        ("/dev/sda2", "partition", 16777212, 10485760, 5),
    ]
    assert host.swaps(SIXTY_FOUR_KIB) == HEADING + FILE + PARTITION
    # At most the limit and one byte more, so "too large" can be told.
    assert host.swaps(9) == HEADING[:10]
    # A name of 40 columns or more is parted from its kind by one space.
    host.swap = [("/a" * 20, "file", 10000000, 9999999, 0)]
    long = b"/a" * 20 + b" file\t\t10000000\t9999999\t\t0\n"
    assert host.swaps(SIXTY_FOUR_KIB) == HEADING + long
    host.tables["swaps"] = None
    assert host.swaps(SIXTY_FOUR_KIB) is None


def test_the_swap_in_use_is_read_from_the_kernels_table_in_bytes():
    host = FakeHost()
    asked = []

    def read(limit):
        """The host's table, the limit asked for noted."""
        asked.append(limit)
        return host.swaps(limit)

    assert preflight.swaps(read) == ()
    host.swap = [
        ("/swapfile.parishkit-sync", "file", 1048572, 0, -2),
        ("/dev/sda2", "partition", 16777212, 10485760, 5),
    ]
    assert preflight.swaps(read) == (
        (b"/swapfile.parishkit-sync", "file", 1073737728, 0, -2),
        (b"/dev/sda2", "partition", 17179865088, 10737418240, 5),
    )
    assert asked == [65536, 65536]
    # A name is the kernel's bytes, whatever they are: a space as \040,
    # a deleted file's mark, bytes that are no text, and what the
    # kernel does not escape (a carriage return, a form feed).
    name = b"/my\\040swap\xff\r\x0c\x0b\\040(deleted)"
    host.tables["swaps"] = HEADING + name + b" file\t8\t9\t0\n"
    assert preflight.swaps(read) == ((name, "file", 8192, 9216, 0),)


def test_a_host_without_the_table_cannot_tell_which_is_not_no_swap():
    # /proc/swaps is always there on a host with /proc and swap support
    # (every Ubuntu kernel): None is "cannot tell", for the caller to
    # count the careful way, not an empty table.
    host = FakeHost()
    host.tables["swaps"] = None
    assert preflight.swaps(host.swaps) is None
    host.tables["swaps"] = HEADING
    assert preflight.swaps(host.swaps) == ()


def test_a_table_of_exactly_the_limit_is_read():
    host = FakeHost()
    host.tables["swaps"] = FULL
    assert len(FULL) == 65536
    ((name, kind, size, used, priority),) = preflight.swaps(host.swaps)
    assert (len(name), kind, size, used, priority) == (65482, "file", 8192, 8192, 0)


NO_HEADING = "line 1 is not the kernel's heading"
NO_SWAP = "is not a swap's"


def swap(rest, name=b"/swapfile"):
    """A table of one line: ``name``, then ``rest``."""
    return HEADING + name + rest + b"\n"


@pytest.mark.parametrize(
    ("table", "wrong"),
    [
        (OSError(errno.EIO, "Input/output error"), "Input/output error"),
        (OSError("\x1b[2Jtext of its own"), "it cannot be read"),
        (HEADING + b"/" + b"a" * 65482 + REST, "it holds more than 64 KiB"),
        (b"", NO_HEADING),
        (b"\n" + HEADING, NO_HEADING),
        (FILE, NO_HEADING),
        (b"Filename Type Size Used\n", NO_HEADING),
        (b"Filename Type Size Used Priority Flags\n", NO_HEADING),
        (b"Filename Type Used Size Priority\n", NO_HEADING),
        (b"filename\tType\tSize\tUsed\tPriority\n", NO_HEADING),
        (b" " + HEADING, NO_HEADING),
        (HEADING[:-1] + b" \n", NO_HEADING),
        (HEADING[:-1] + b"\r\n", NO_HEADING),
        (b"Filename\x0bType\tSize\tUsed\tPriority\n", NO_HEADING),
        (b"Filename\tType\tSize\x0cUsed\tPriority\n", NO_HEADING),
        (b"Filename\rType\tSize\tUsed\tPriority\n", NO_HEADING),
        (HEADING[:-1], "line 1 does not end"),
        (HEADING + FILE[:-1], "line 2 does not end"),
        (HEADING + FILE + PARTITION[:20], "line 3 does not end"),
        (HEADING + FILE + b"\n", f"line 3 {NO_SWAP}"),
        (HEADING + b"\n" + FILE, f"line 2 {NO_SWAP}"),
        (HEADING + FILE + HEADING, f"line 3 {NO_SWAP}"),
        (swap(b" file 8 0"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 -2 x"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 -2", b"/swap file"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 -2", b"/swap\tfile"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 -2", b""), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 -2 "), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 -2\t"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 -2\r"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 -2", b" /swapfile"), f"line 2 {NO_SWAP}"),
        (swap(b"\x0cfile 8 0 -2"), f"line 2 {NO_SWAP}"),
        (swap(b" file\x0b8 0 -2"), f"line 2 {NO_SWAP}"),
        (swap(b" loop 8 0 -2"), f"line 2 {NO_SWAP}"),
        (swap(b" File 8 0 -2"), f"line 2 {NO_SWAP}"),
        (swap(b" partition2 8 0 -2"), f"line 2 {NO_SWAP}"),
        (swap(b" file 0x8 0 -2"), f"line 2 {NO_SWAP}"),
        (swap(b" file -8 0 -2"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 1e3 -2"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 \xd9\xa3 -2"), f"line 2 {NO_SWAP}"),
        (swap(b" file 1234567890123456789 0 -2"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 1234567890123456789 -2"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 +2"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 1.5"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 -"), f"line 2 {NO_SWAP}"),
        (swap(b" file 8 0 1234567890"), f"line 2 {NO_SWAP}"),
        (HEADING + FILE + b"\x1b[2J file 8", "line 3 does not end"),
        (HEADING + FILE + PARTITION + b"\x1b[2Jsecret words\n", f"line 4 {NO_SWAP}"),
    ],
)
def test_a_table_of_swap_that_cannot_be_read_refuses_naming_no_text_of_it(table, wrong):
    # Strict, and failing closed: a line of another form could be swap
    # this cannot see. The whole refusal: nothing of the table is in it.
    host = FakeHost()
    host.tables["swaps"] = table
    with pytest.raises(preflight.Refused) as refused:
        preflight.swaps(host.swaps)
    assert str(refused.value) == (
        "Could not tell whether this host has swap from the kernel's table of "
        f"it: {wrong}. Nothing was changed."
    )


def test_the_longest_figures_the_form_takes_are_read():
    host = FakeHost()
    host.tables["swaps"] = swap(b"\tfile \t123456789012345678 0\t\t-123456789")
    assert preflight.swaps(host.swaps) == (
        (b"/swapfile", "file", 126419751948641974272, 0, -123456789),
    )
