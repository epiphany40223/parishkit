"""The installer's disk check (tier L).

First ``preflight.swaps``, the strict reading
of the kernel's table of the swap in use (B-21), against the fake
host's, called with the host's own ``swaps``; a table that cannot be
read refuses in the reader's own words, naming a line by its number and
never its text, and a host without the table is told apart from one
without swap. Free space itself is ``durable``'s (test_durable.py) and
the fake filesystem's (test_fakefs.py).

Then the check itself: each term and when it counts, the sum
by filesystem with its margin, and every refusal through the "nothing
was changed" harness (test_preflight.py's ``refused``, R-REF-12). Every
size and boundary is a literal here, never computed from the constants
under test.
"""

import errno
import re

import pytest

from parishkit.sync.host import backup, oneoff, paths, preflight

from .fakepodman import Outcome
from .synchost import SyncHost
from .test_command import FIELDS, IMAGE
from .test_preflight import (
    CADDY_IMAGE,
    IMAGE_LOOKS,
    checks,
    host_with,
    passes,
    refused,
)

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
    host = SyncHost()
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
    host = SyncHost()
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
    host = SyncHost()
    host.tables["swaps"] = None
    assert preflight.swaps(host.swaps) is None
    host.tables["swaps"] = HEADING
    assert preflight.swaps(host.swaps) == ()


def test_a_table_of_exactly_the_limit_is_read():
    host = SyncHost()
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
        (OSError("\x1b[2Jtext of its own"), "no reason given"),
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
    host = SyncHost()
    host.tables["swaps"] = table
    with pytest.raises(preflight.Refused) as refused:
        preflight.swaps(host.swaps)
    assert str(refused.value) == (
        "Could not tell whether this host has swap from the kernel's table of "
        f"it: {wrong}"
    )


def test_the_longest_figures_the_form_takes_are_read():
    host = SyncHost()
    host.tables["swaps"] = swap(b"\tfile \t123456789012345678 0\t\t-123456789")
    assert preflight.swaps(host.swaps) == (
        (b"/swapfile", "file", 126419751948641974272, 0, -123456789),
    )


# The check itself.

VOLUME = "/var/lib/containers/storage/volumes/parishkit-sync-data"
DATA = f"{VOLUME}/_data"
DB = f"{DATA}/sync.sqlite3"
PARTITION_ON = ("/dev/sda2", "partition", 16777212, 0, 5)
SHORT = "There is not enough free disk space for this run. "
FREE_IT = " Nothing was changed. Free that space, then run the installer again.\n"
MARGIN = "a margin of 512 MiB."
IMAGES = "1024 MiB for the images"
COSIGN = "256 MiB for cosign's download"


def test_the_names_are_the_hosts_own():
    assert str(paths.STORAGE_DIR) == "/var/lib/containers/storage"
    assert str(paths.VOLUMES_DIR) == "/var/lib/containers/storage/volumes"
    assert str(paths.SWAPFILE) == "/swapfile.parishkit-sync"
    assert str(preflight.VOLUME) == VOLUME and str(preflight.DATABASE) == DB
    assert (paths.DATABASE, paths.DATABASE_WAL) == ("sync.sqlite3", "sync.sqlite3-wal")
    assert backup.COPY == "sync.sqlite3" == paths.RESTORE_COPY.name


def put(host, what, path):
    """Put at ``path`` what is no regular file: a ``link``, a ``dir``
    or a ``fifo``, in place of anything there."""
    parent = host._lookup(paths.ROOT.joinpath(path).parent)
    for names in (parent.entries, parent.disk):
        names.pop(paths.ROOT.joinpath(path).name, None)
    plant = {"link": host.plant_link, "dir": host.plant_dir, "fifo": host.plant_fifo}
    plant[what](path, *["/etc/shadow"] * (what == "link"))


def database(host, size, wal=None):
    """Plant Sync's database of ``size`` bytes, the image's user's, in
    its volume, with a write-ahead log of ``wal`` bytes if given."""
    host.plant_dir(VOLUME, mode=0o700)
    host.plant_dir(DATA, uid=10001, gid=10001)
    host.plant(DB, b"d" * size, uid=10001, gid=10001)
    if wal is not None:
        host.plant(f"{DB}-wal", b"w" * wal, uid=10001, gid=10001)


def again():
    """A repair: the release's image there, swap on."""
    host = host_with()
    host.swap = [PARTITION_ON]
    return host


def first():
    """A first install: no state, no Podman, no swap."""
    return host_with(None, podman=False)


STATE_FS = "The filesystem of /var/lib/parishkit-sync has "
NEEDS_768 = "needs 768 MiB there: "


@pytest.mark.parametrize(
    ("made", "need", "short", "reads"),
    # How often free space is read in each case's two runs: once for each
    # directory a term is in, however many terms share it.
    [
        # cosign's download, counted always, and the margin, on the state
        # directory's filesystem, which cosign's directory shares here.
        (
            again,
            805306368,
            f"{STATE_FS}767 MiB free, and this run {NEEDS_768}{COSIGN}, ",
            6,
        ),
        # The swapfile, cosign's download, the images and the margin.
        (
            first,
            2952790016,
            "The filesystem of / has 2815 MiB free, and this run needs 2816 MiB "
            f"there: 1024 MiB for the swapfile, {COSIGN}, {IMAGES}, ",
            8,
        ),
    ],
)
def test_a_filesystem_with_exactly_what_is_needed_passes_and_a_byte_less_refuses(
    made, need, short, reads
):
    host = made()
    # Blocks of one byte, so the boundary is exact.
    host.space[0] = (need, 1)
    passes(host)
    host.space[0] = (need - 1, 1)
    said = refused(host)
    assert said == f"{SHORT}{short}{MARGIN}{FREE_IT}"
    # The parts as shown add up to what is said to be needed.
    stated, *parts = re.findall(r"(?:needs|,|:|of) ([0-9]+) MiB", said)
    assert int(stated) == sum(map(int, parts)) and len(parts) >= 1
    # Each directory is walked to and read once, though terms share it.
    assert host.operation_names().count("fs_statvfs") == reads


def test_terms_are_summed_by_filesystem_each_with_its_margin():
    host = first()
    # /: the swapfile and cosign. The state directory's: its margin alone.
    # Podman's: the images. One with no term: not read.
    state = host.mount("/var/lib/parishkit-sync", 536870912, 1)
    podman = host.mount("/var/lib/containers", 1610612736, 1)
    host.mount("/etc/parishkit-sync", 0, 1)
    host.space[0] = (1879048192, 1)
    passes(host)
    images = (
        "The filesystem of /var/lib/containers has 1535 MiB free, and this run "
        f"needs 1536 MiB there: {IMAGES}, {MARGIN}"
    )
    host.space[podman] = (1610612735, 1)
    assert refused(host) == f"{SHORT}{images}{FREE_IT}"
    # Every short filesystem is named, in the order first counted.
    host.space[0], host.space[state] = (1879048191, 1), (536870911, 1)
    assert refused(host) == (
        f"{SHORT}The filesystem of / has 1791 MiB free, and this run needs 1792 "
        f"MiB there: 1024 MiB for the swapfile, {COSIGN}, {MARGIN} {STATE_FS}511 "
        f"MiB free, and this run needs 512 MiB there: {MARGIN} {images}{FREE_IT}"
    )


def test_a_retry_says_that_the_images_are_counted_all_the_same():
    # An earlier run may have fetched them, but which they are is known only
    # once the release is. Said only if they were counted, and only then.
    host = first()
    host.space[0] = (0, 1)
    fetched = (
        " The images are counted although an earlier run may have fetched them: that "
        "is not known before the release is. Nothing was changed. Free that space"
    )
    assert fetched in refused(host, again=True)
    assert "earlier" not in refused(host)
    host = again()
    host.space[0] = (0, 1)
    host.podman.images = {IMAGE}
    assert "earlier" not in refused(host, again=True)


def test_cosigns_download_counts_on_its_directorys_filesystem_always():
    # /usr/local on a filesystem of its own: a cosign there already
    # counts, since only its sha256 could show it is kept. With cosign's
    # directory not made yet, the deepest directory on its way counts.
    host = again()
    host.swap = [PARTITION_ON]
    local = host.mount("/usr/local", 805306368, 1)
    host.plant_dir(paths.LIB_DIR)
    host.space[0] = (536870912, 1)
    passes(host)
    host.space[local] = (805306367, 1)
    expected = (
        f"{SHORT}The filesystem of {paths.LIB_DIR} has 767 MiB free, and this "
        f"run {NEEDS_768}{COSIGN}, {MARGIN}{FREE_IT}"
    )
    assert refused(host) == expected
    lib = host._lookup(paths.LIB_DIR.parent)
    for names in (lib.entries, lib.disk):
        del names[paths.LIB_DIR.name]
    assert refused(host) == expected.replace(f"{paths.LIB_DIR} ", "/usr/local/lib ")


def swap_needed(host):
    """``preflight.swap_needed`` on ``host``, leaving nothing open."""
    needed = preflight.swap_needed(host.durable(), host.swaps)
    assert not host._handles
    return needed


@pytest.mark.parametrize(
    ("size", "on_disk", "needed"),
    [
        (None, None, True),
        (1073741824, None, False),
        (1073741823, None, True),
        (1073741825, None, True),
        # With a hole of one block of 512 bytes: swapon refuses it, so
        # it is made again (and one with more blocks than its size, as
        # a filesystem may keep, is whole).
        (1073741824, 1073741312, True),
        (1073741824, 1073745920, False),
    ],
)
def test_the_swapfile_counts_unless_swap_is_on_or_it_is_there_whole(
    size, on_disk, needed
):
    host = SyncHost()
    if size is not None:
        # The size alone: no byte of the gibibyte is made.
        host.plant(paths.SWAPFILE, b"")
        host._lookup(paths.SWAPFILE).size = size
        host._lookup(paths.SWAPFILE).allocated = on_disk
    assert swap_needed(host) is needed
    # Swap of any kind in use, whatever its name (never compared: the
    # kernel writes a space in it as \040): no swapfile is made.
    for using in (PARTITION_ON, ("/my\\040swap", "file", 8, 0, -2)):
        host.swap = [using]
        assert swap_needed(host) is False
    # A host with no table cannot tell (Q6): it counts, whatever is there.
    host.tables["swaps"] = None
    assert swap_needed(host) is True


NOT_REGULAR = (
    "/swapfile.parishkit-sync is the name the installer makes its swapfile "
    "at, and what is there is not a regular file (a link, a directory or "
    "something else). Nothing was changed. Look at it, move it away, then run "
    "the installer again.\n"
)


@pytest.mark.parametrize("swap", [[], [PARTITION_ON]])
@pytest.mark.parametrize("what", ["link", "dir", "fifo"])
def test_anything_but_a_regular_file_at_the_swapfiles_name_refuses(what, swap):
    host = host_with()
    host.swap = swap
    put(host, what, paths.SWAPFILE)
    assert refused(host) == NOT_REGULAR


def failing(host, primitive, error):
    """Make the fake's ``primitive`` raise ``error`` from now on."""

    def fail(*arguments):
        """Raise the error, as the system would."""
        raise error

    setattr(host, primitive, fail)


ERRORS = [
    (OSError(errno.EIO, "Input/output error", "\x1b[2Jsecret"), "Input/output error"),
    (OSError("\x1b[2Jtext of its own"), "no reason given"),
]


@pytest.mark.parametrize(("error", "why"), ERRORS)
def test_a_look_that_fails_refuses_in_the_systems_words_alone(error, why):
    host = host_with()
    failing(host, "fs_stat_at", error)
    assert refused(host) == (
        "Could not look at /swapfile.parishkit-sync, the installer's swapfile: "
        f"{why}. Nothing was changed.\n"
    )
    # A host with no table of swap looks at the name all the same.
    host.tables["swaps"] = None
    put(host, "fifo", paths.SWAPFILE)
    del host.fs_stat_at
    assert refused(host) == NOT_REGULAR
    host = host_with()
    failing(host, "fs_statvfs", error)
    assert refused(host) == (
        "Could not read "
        f"the free space of the filesystem of /: {why}. Nothing was changed.\n"
    )
    # Every filesystem is read before Podman is asked for an image: the
    # installed release, short of space, on a host that cannot be read.
    host = host_with()
    host.space[0] = (0, 1)
    failing(host, "fs_statvfs", error)
    assert refused(host).startswith("Could not read the free space of the file")
    assert [call for call in host.podman.calls if call[0] == "image"] == []


WALKS = [
    (preflight.swapfile, "/, the directory of the installer's swapfile"),
    (preflight.database_size, f"{VOLUME}, Sync's data volume"),
    (lambda store: preflight.filesystem(store, paths.STATE_DIR), "/var/lib/parishk"),
]


@pytest.mark.parametrize(("error", "why"), ERRORS)
def test_a_walk_that_fails_refuses_in_the_systems_words_alone(error, why):
    # Through the harness: the first look at a directory after the table
    # of swap is read, the swapfile's walk's, fails once.
    host = host_with()

    def fail(fd):
        """Fail this once, as the system would, then look as before."""
        del host.fs_fstat
        raise error

    def swaps(limit):
        """The table of swap, the next look at a directory set to fail."""
        host.fs_fstat = fail
        return SyncHost.swaps(host, limit)

    host.swaps = swaps
    walked = f"Could not walk to {WALKS[0][1]}: {why}. Nothing was changed.\n"
    assert refused(host) == walked
    # And each walk of the check, by itself.
    for walk, named in WALKS:
        host = SyncHost()
        host.plant_dir(VOLUME, mode=0o700)
        failing(host, "fs_fstat", error)
        with pytest.raises(preflight.Refused) as refusal:
            walk(host.durable())
        assert str(refusal.value).startswith(f"Could not walk to {named}")
        assert str(refusal.value).endswith(f": {why}")


def size_of(host):
    """``preflight.database_size`` on ``host``, leaving nothing open."""
    size = preflight.database_size(host.durable())
    assert not host._handles
    return size


def test_the_databases_size_is_its_files_and_its_logs_or_not_found():
    host = SyncHost()
    for made in ("/var/lib/containers/storage/volumes", VOLUME, DATA):
        assert size_of(host) is None
        host.plant_dir(made, mode=0o700)
    # A log without a database is no database.
    host.plant(f"{DB}-wal", b"w" * 7, uid=10001)
    assert size_of(host) is None
    host.plant(DB, b"d" * 5, uid=10001)
    assert size_of(host) == 12
    host.fs_unlink(f"{DB}-wal")
    assert size_of(host) == 5
    # The image's user's own directory is not held to root's.
    host._lookup(DATA).uid, host._lookup(DATA).mode = 10001, 0o777
    assert size_of(host) == 5
    names = [op[-1] for op in host.operations if op[0] == "fs_stat_at"][-2:]
    assert names == ["sync.sqlite3", "sync.sqlite3-wal"]


UNSIZED = f"Could not read the size of Sync's database, {DB}: "
NO_FILE = (
    f"Sync's database, {DB}, or its -wal file is not a regular file, so its "
    "size cannot be told"
)
UNREACHED = (
    f"{VOLUME}, Sync's data volume, is not reached through directories only "
    "root can change: "
)


@pytest.mark.parametrize(
    ("spoil", "said"),
    [
        ("data link", f"{UNSIZED}Too many levels of symbolic links"),
        ("data fifo", f"{UNSIZED}Not a directory"),
        ("database link", NO_FILE),
        ("database dir", NO_FILE),
        ("log fifo", NO_FILE),
        ("log link", NO_FILE),
        ("volume theirs", f"{UNREACHED}{VOLUME} belongs to user 10001, not root"),
        ("volume link", f"{UNREACHED}{VOLUME} is a link, which is never followed"),
        ("storage open", f"{UNREACHED}/var/lib/containers/storage is writable by"),
    ],
)
def test_a_database_that_is_there_but_not_as_expected_refuses(spoil, said):
    # Fail closed (Q8): only "not there" counts 0.
    host = host_with()
    database(host, 8, 8)
    where, how = spoil.split()
    path = {"data": DATA, "database": DB, "log": f"{DB}-wal", "volume": VOLUME}.get(
        where, "/var/lib/containers/storage"
    )
    if how == "theirs":
        host._lookup(path).uid = 10001
    elif how == "open":
        host._lookup(path).mode = 0o777
    else:
        put(host, how, path)
    with pytest.raises(preflight.Refused) as refusal:
        size_of(host)
    assert str(refusal.value).startswith(said) and not host._handles


def needed(installed, podman=True, there=(IMAGE, CADDY_IMAGE)):
    """``preflight.images_needed``, and the
    images it asked Podman for, which has those ``there``."""
    asked = []

    def exists(image):
        """Whether the image is there, the question noted."""
        asked.append(image)
        return image in there

    return preflight.images_needed(exists, podman, installed), asked


def test_images_count_unless_every_image_of_this_release_is_present():
    both = {**FIELDS, "caddy_image": CADDY_IMAGE}
    assert needed(FIELDS) == (False, [IMAGE])
    assert needed(both) == (False, [IMAGE, CADDY_IMAGE])
    assert needed(both, there=(IMAGE,)) == (True, [IMAGE, CADDY_IMAGE])
    # The first found absent settles it.
    assert needed(both, there=(CADDY_IMAGE,)) == (True, [IMAGE])
    assert needed(FIELDS, there=()) == (True, [IMAGE])
    # No lookup: Podman not installed, or no state.
    assert needed(FIELDS, podman=False) == (True, [])
    assert needed(None) == needed({}) == (True, [])


def test_podman_is_asked_for_each_image_by_its_exact_call_and_last():
    host = host_with({**FIELDS, "caddy_image": CADDY_IMAGE})
    host.podman.images.add(CADDY_IMAGE)
    host.space[0] = (805306368, 1)
    host.swap = [PARTITION_ON]
    passes(host)
    assert tuple(host.podman.calls) == IMAGE_LOOKS
    assert IMAGE_LOOKS[0] == ("image", "exists", IMAGE)
    # Last but for the name's own lookup, which follows the disk check.
    last = host.calls[-2]
    assert tuple(last.argv) == ("/usr/bin/podman", *IMAGE_LOOKS[1])
    # Supervised as every lookup: bounded, unheld, the supervisor's own
    # environment, and (the harness) on the allowlist.
    assert (last.limit, last.grace) == (60.0, 10.0)
    assert (last.env, last.locks) == ((), ())
    # An absent image counts the images.
    host.podman.images.remove(CADDY_IMAGE)
    assert f"there: {COSIGN}, {IMAGES}, {MARGIN}" in refused(host)
    # An answer that is not a documented one refuses (R-REF-10).
    host.podman.scripted["image"] = [Outcome(125, b"Error: cannot connect")]
    with pytest.raises(oneoff.OneOffError, match="whether the image .* exists"):
        checks(host)
    # The host's own reads come first: no program is started for a
    # host that cannot be read.
    asked = len(host.podman.calls)
    put(host, "link", paths.SWAPFILE)
    assert refused(host) == NOT_REGULAR and len(host.podman.calls) == asked


def test_without_podman_installed_the_images_count_and_nothing_is_asked():
    host = host_with(podman=False)
    host.space[0] = (0, 1)
    assert IMAGES in refused(host) and host.podman.calls == []
    # Podman never run (a first install): its storage is not there at
    # all, so the images count on the filesystem of the deepest
    # directory there is, /var/lib's here, and nothing refuses.
    host = first()
    assert host.stat("/var/lib/containers") is None
    lib = host.mount("/var/lib", 1610612736, 1)
    passes(host)
    host.space[lib] = (1610612735, 1)
    assert refused(host) == (
        f"{SHORT}{STATE_FS}1535 MiB free, and this run needs 1536 MiB there: "
        f"{IMAGES}, {MARGIN}{FREE_IT}"
    )
    assert host.podman.calls == [] and host.stat("/var/lib/containers") is None


def test_a_directory_on_the_way_root_cannot_trust_refuses_naming_it():
    # Podman's storage on a filesystem of its own: the images and a margin.
    host = first()
    storage = host.mount("/var/lib/containers", 1610612736, 1)
    passes(host)
    host.space[storage] = (1610612735, 1)
    # Named by the directory that is there: the storage is not yet.
    assert "The filesystem of /var/lib/containers has 1535 MiB " in refused(host)
    host._lookup("/var/lib/containers").uid = 1000
    assert refused(host) == (
        "/var/lib/containers/storage, which this run writes to, is not reached "
        "through directories only root can change: /var/lib/containers belongs "
        "to user 1000, not root. Nothing was changed.\n"
    )


def test_a_filesystem_that_reports_no_size_refuses_and_a_missing_root_too():
    # A tmpfs with no size reads 0 free whatever it holds: not "full".
    host = first()
    device = host.mount("/var/lib/containers", 0)
    host.space[device] = (None, 4096)
    assert refused(host) == (
        "The filesystem of /var/lib/containers, which this run writes to, "
        "reports no size (a tmpfs mounted without one), so the space left on it "
        "cannot be told. Nothing was changed.\n"
    )
    # The walk goes up only while a name is missing, and never past /.
    store, tries = SyncHost().durable(), iter(range(9))

    def gone(at, name):
        """Nothing is there, the root neither; a tenth look ends the test."""
        raise FileNotFoundError(errno.ENOENT, f"No such file ({next(tries)})")

    store.fs.fs_open_dir = gone
    with pytest.raises(preflight.Refused, match="^Could not walk to /etc/x, which"):
        preflight.filesystem(store, paths.ROOT / "etc/x")


def test_no_refusal_shows_a_swaps_name():
    host = first()
    host.swap = [("/\x1b[2Jsecret", "file", 8, 0, -2)]
    host.space[0] = (0, 1)
    said = refused(host)
    assert "secret" not in said and said.startswith(SHORT)
