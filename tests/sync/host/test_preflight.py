"""The checks of the host itself, one by one (tier L).

``preflight``'s checks against the fake host; the hooks that call them have
their own tests (test_install_host.py, test_install_questions.py), which hold
their order. ``checks`` runs most of them, and every refusal goes through
``refused``, which fails unless the checks only looked (R-REF-12) and gives it as
the installer says it: the installer's own directories, walked as far as they
exist (B-18); the account and the subordinate IDs (R-REF-14); ports 80 and 443,
by what listens and the minder of Caddy's container (B-19, B-15); the portal's
name (B-12, B-20); and the programs' answers read as R-REF-10
says. Then the machine's own, each by itself. The disk check's own tests are
test_preflight_disk.py's.
"""

import errno
import os
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import install, statefiles
from parishkit.sync.host import oneoff, paths, preflight, state

from . import words
from .fakepodman import Container, Outcome
from .synchost import SyncHost
from .test_command import FIELDS, IMAGE, installed

NAME = "sync.example.org"
# The lookups the checks may run, each by its exact program and
# arguments, unheld: the account's four
# entries and the listings of every account and group (R-REF-14); what listens;
# which process minds Sync's Caddy, only when a port is taken; whether
# Podman has an image ``state.json`` names; and the name's own.
ENTRIES = tuple(
    (str(paths.GETENT), database, key)
    for database in ("passwd", "group")
    for key in ("10001", "parishkit-sync")
)
LISTINGS = tuple((str(paths.GETENT), base) for base in ("passwd", "group"))
HOST_LOOKS = (*ENTRIES, *LISTINGS, ("/usr/bin/ss", "-Hltnp"))
CADDY = "parishkit-sync-caddy"
MINDER = (
    "/usr/bin/podman",
    *("container", "inspect", "--format", "{{.State.ConmonPid}}", CADDY),
)
CADDY_IMAGE = "docker.io/library/caddy:2.8.4@sha256:" + "c" * 64
IMAGE_LOOKS = tuple(("image", "exists", image) for image in (IMAGE, CADDY_IMAGE))
RESOLVES = (str(paths.GETENT), "ahosts", NAME)
ALLOWED = {*HOST_LOOKS, MINDER, RESOLVES}
ALLOWED |= {(str(paths.PODMAN), *look) for look in IMAGE_LOOKS}
# The filesystem's primitives that only look.
LOOKING = frozenset(
    words(
        "fs_open_dir fs_fstat fs_close fs_open_read_at fs_open_read fs_read "
        "fs_pread fs_lstat fs_list fs_list_dir fs_stat_at fs_statvfs"
    )
)


def host_with(fields=FIELDS, podman=True):
    """A fake host with Sync installed: ``fields`` as its ``state.json``
    (None for none), and Podman
    installed or not. Its fixtures' name resolves."""
    host = installed()
    for directory in ("/etc", "/usr/local/lib"):
        host.plant_dir(directory)
    store = host.durable()
    if fields is None:
        store.remove(paths.STATE)
        store.remove(paths.FILES.answers)
    else:
        statefiles.write_state(store, paths.FILES, fields)
    if podman:
        host.plant(paths.PODMAN, mode=0o755)
    host.getent.names = {NAME: ["203.0.113.7"]}
    return host


def checks(host, again=False):
    """Run the checks on ``host``; ``again`` is the disk check's. Return the
    addresses of the portal's name."""
    store = host.durable()
    preflight.trusted_paths(store, *paths.OWN_DIRS)
    fields = state.installed_state(store)
    preflight.account(host.run)
    preflight.subordinate(store)
    preflight.ports(host.run, caddy=fields is not None)
    preflight.disk(
        store,
        read=host.swaps,
        exists=lambda image: oneoff.image_exists(host.run, image),
        podman=state.present(store, paths.PODMAN),
        installed=fields,
        again=again,
    )
    return preflight.resolves(host.run, NAME)


def looked(host, run, allowed=frozenset(ALLOWED)):
    """``run()``'s result, once it is held to having only looked: no
    program but the ``allowed`` lookups, unheld; no filesystem primitive
    that changes anything; every file as it was; nothing left open."""
    before, operations, calls = host.snapshot(), len(host.operations), len(host.calls)
    result = run()
    for call in host.calls[calls:]:
        assert not call.locks and tuple(call.argv) in allowed, call.argv
    used = {operation[0] for operation in host.operations[operations:]}
    assert used <= LOOKING, sorted(used - LOOKING)
    assert host.snapshot() == before and not host._handles
    return result


def as_said(refusal):
    """A refusal as the shared installer says it: why, that nothing was changed,
    and what to do, if the check has its own."""
    why = refusal.reason.rstrip(".")
    # The installer lists both, and cuts them together at this.
    assert len(str(refusal)) <= install.REASON and str(refusal).isprintable()
    return f"{why}. Nothing was changed. {refusal.advice}".strip()


def refused(host, **settings):
    """The refusal of ``checks`` on ``host``, as a line."""

    def run():
        """The checks, which must refuse."""
        with pytest.raises(preflight.Refused) as refusal:
            checks(host, **settings)
        return as_said(refusal.value)

    return f"{looked(host, run)}\n"


def passes(host, **settings):
    """What ``checks`` gives on ``host``, which must pass."""
    return looked(host, lambda: checks(host, **settings))


# The installer's own directories (B-18), before any state file is read.

WAY = {
    paths.STATE_DIR: PurePosixPath("/var/lib"),
    paths.CONFIG_DIR: PurePosixPath("/etc"),
    paths.QUADLET_DIR: PurePosixPath("/etc/containers"),
    PurePosixPath("/usr/local/sbin"): PurePosixPath("/usr/local"),
    paths.LIB_DIR: PurePosixPath("/usr/local/lib"),
}
SPOILS = {
    "group-writable": "is writable by others than root (mode 0775)",
    "another's": "belongs to user 1000, not root",
    "a link": "is a link, which is never followed",
    "a file": "is not a directory",
}


def spoil(host, path, how):
    """Make the directory ``path`` one the walk refuses, in the way
    ``how`` names."""
    host.plant_dir(path)
    if how == "group-writable":
        host._lookup(path).mode = 0o775
    elif how == "another's":
        host._lookup(path).uid = 1000
    elif how == "a link":
        host.plant_link(path, "/elsewhere")
    else:
        host.plant(path)


def test_the_own_directories_are_the_six_the_installer_writes_into():
    # The sixth, the status file's, is in the first.
    status = paths.FILES.status_dir
    assert (*WAY, status) == paths.OWN_DIRS and status.parent == paths.STATE_DIR
    host = host_with()
    spoil(host, status, "another's")
    assert refused(host).startswith(f"{status}, a directory")


@pytest.mark.parametrize("how", SPOILS)
@pytest.mark.parametrize("on_the_way", [False, True])
@pytest.mark.parametrize("path", WAY)
def test_an_own_directory_others_can_change_is_refused_before_any_state_is_read(
    path, on_the_way, how
):
    # B-18. What is read in them decides the whole run, so no state file
    # is read, and no program is run, on the way to any refusal.
    host = host_with()
    component = WAY[path] if on_the_way else path
    spoil(host, component, how)
    before = len(host.operations)
    assert refused(host) == (
        f"{path}, a directory the installer keeps Sync's files in, is not one "
        f"only root can change: {component} {SPOILS[how]}. Every directory "
        "on the way to it must be root's and writable by no one else, with no "
        "link on the way. Nothing was changed.\n"
    )
    names = {op[0] for op in host.operations[before:]}
    assert host.calls == [] and not names & {"fs_open_read", "fs_read", "fs_pread"}


def first_install():
    """A fake host with nothing of Sync's: none of the installer's own
    directories but what the system ships (/etc, /usr/local and its
    lib, /var/lib)."""
    host = SyncHost()
    for directory in ("/run", "/var/lib", "/usr/local/lib", "/etc"):
        host.plant_dir(directory)
    host.getent.names = {NAME: ["203.0.113.7"]}
    return host


def test_directories_a_first_install_has_not_made_yet_pass():
    host = first_install()
    passes(host)
    assert all(host.stat(path) is None for path in paths.OWN_DIRS)
    # But not below a directory that fails: the walk stops there.
    spoil(host, "/usr/local/lib", "another's")
    assert refused(host).startswith(f"{paths.LIB_DIR}, a directory")
    spoil(host, "/usr/local", "group-writable")
    assert "/usr/local/sbin, a directory" in refused(host)


# The account (R-REF-14).


def test_the_account_and_group_already_syncs_pass():
    host = host_with()
    host.getent.accounts = {"root": (0, 0), "parishkit-sync": (10001, 10001)}
    host.getent.groups = {"parishkit-sync": 10001, "www-data": 33}
    passes(host)
    assert [call.argv for call in host.calls] == [*HOST_LOOKS, RESOLVES]


@pytest.mark.parametrize(
    ("accounts", "groups", "said"),
    [
        (
            {"alice": (10001, 100)},
            {},
            "uid 10001 belongs to the account alice, and Sync runs as uid 10001: "
            "its master keys would be readable by that account. Nothing was "
            "changed. Free uid 10001, then run the installer again.",
        ),
        (
            {"parishkit-sync": (999, 10001)},
            {},
            "The account parishkit-sync exists with uid 999 and gid 10001, not "
            "uid 10001 and gid 10001, which Sync's image runs as. Nothing was "
            "changed. Remove that account, or give it uid 10001 and gid 10001, "
            "then run the installer again.",
        ),
        (
            {"parishkit-sync": (10001, 100)},
            {"parishkit-sync": 10001},
            "The account parishkit-sync exists with uid 10001 and gid 100, not "
            "uid 10001 and gid 10001, which",
        ),
        (
            {"parishkit-sync": (10001, 10001)},
            {"staff": 10001},
            "gid 10001 belongs to the group staff, and Sync runs as gid 10001: "
            "its master keys would be readable by that group. Nothing was "
            "changed. Free gid 10001, then run the installer again.",
        ),
        (
            {},
            {"parishkit-sync": 999},
            "The group parishkit-sync exists with gid 999, not gid 10001, which "
            "Sync's image runs as. Nothing was changed. Remove that group, or "
            "give it gid 10001, then run the installer again.",
        ),
    ],
)
def test_an_account_or_group_that_clashes_with_10001_is_refused(accounts, groups, said):
    host = host_with()
    host.getent.accounts, host.getent.groups = accounts, groups
    assert refused(host).startswith(said)


GROUP = {"parishkit-sync": 10001}
BOTH = b"parishkit-sync:x:10001:10001:::\n" * 2
LISTED = "Only one account, parishkit-sync, may have uid or primary gid 10001, "


@pytest.mark.parametrize(
    ("accounts", "hidden", "listed"),
    [
        (
            {"parishkit-sync": (10001, 10001), "bob": (5, 10001)},
            0,
            "bob (uid 5, gid 10001)",
        ),
        ({"eve": (10001, 5), "bob": (5, 10001)}, 2, "eve (uid 10001, gid 5), bob (uid"),
        ({"al\x1b": (6, 10001)}, 0, "al\\x1b (uid 6, gid 10001)"),
        (BOTH, 0, "parishkit-sync (uid 10001, gid 10001), parishkit-sync (uid"),
    ],
)
def test_any_other_account_listed_with_10001_is_refused(accounts, hidden, listed):
    # C2 of round 2: a primary gid of 10001, a uid the keyed lookups did
    # not give (``hidden`` of them answer "no entry"), the name twice.
    host = host_with()
    host.getent.groups = dict(GROUP)
    if accounts == BOTH:
        host.getent.scripted["enumerate"] = [Outcome(0, BOTH)]
    else:
        host.getent.accounts = accounts
    host.getent.scripted["passwd"] = [Outcome(2)] * hidden
    out = refused(host)
    assert out.startswith(f"{LISTED}which Sync runs as, but this host lists: {listed}")
    assert out.endswith(
        ". Nothing was changed. Free them, then run the installer again.\n"
    )


@pytest.mark.parametrize("before", [0, 1])
def test_a_keyed_group_of_syncs_with_members_no_listing_shows_is_refused(before):
    # S-3: a directory service that does not enumerate (sssd, LDAP)
    # answers by the number or the name, and lists nothing.
    host = host_with()
    members = Outcome(0, b"parishkit-sync:x:10001:alice,b\x1bob\n")
    host.getent.scripted["group"] = [Outcome(2)] * before + [members]
    assert refused(host).startswith(
        "The group parishkit-sync has members (alice, b\\x1bob), who could read "
        "what Sync's own account alone may. Nothing was changed. Remove them"
    )
    assert host.getent.calls[-1] == ("group", ("10001", "parishkit-sync")[before])


OWN = b"parishkit-sync:x:10001:\n"


@pytest.mark.parametrize(
    ("groups", "listed"),
    [
        # The review's S-1: a second group of the gid, after Sync's own.
        (OWN + b"ops:x:10001:al\x1b\n", "none), ops (gid 10001, members: al\\x1b)."),
        (b"o\x1bps:x:10001:\n", "lists: o\\x1bps (gid 10001, members: none)."),
        (
            OWN[:-1] + b"eve,bob\n",
            "lists: parishkit-sync (gid 10001, members: eve, bob).",
        ),
        (OWN * 2, "none), parishkit-sync (gid 10001, members: none)."),
        (
            OWN + b"parishkit-sync:x:7:\n",
            "none), parishkit-sync (gid 7, members: none).",
        ),
    ],
)
def test_any_other_group_listed_with_10001_or_the_name_is_refused(groups, listed):
    # The keyed lookups give the first match alone: here, Sync's own.
    host = host_with()
    host.getent.groups = dict(GROUP)
    host.getent.scripted["groups"] = [Outcome(0, b"root:x:0:\n" + groups)]
    out = refused(host)
    assert out.startswith(
        "Only one group, parishkit-sync, without members, may have gid 10001 or "
        "that name (a restore's copy of the database is readable by that gid), "
        "but this host lists: "
    )
    assert "root" not in out and out.endswith(
        f"{listed} Nothing was changed. Remove the others and the members, "
        "then run the installer again.\n"
    )


def test_a_second_group_the_host_itself_lists_with_10001_is_refused():
    host = host_with()
    host.getent.groups = {"parishkit-sync": 10001, "ops": 10001}
    assert "parishkit-sync (gid 10001, members: none), ops (gid" in refused(host)


def test_many_accounts_or_members_are_counted_and_the_advice_is_kept():
    # ``as_said`` holds each refusal to what the installer shows of one. The names
    # are as long as Ubuntu allows.
    def long(kind, number):
        return f"{kind}{number:0>31}"

    host = host_with()
    host.getent.accounts = {long("u", n): (n, 10001) for n in range(40)}
    named = ", ".join(f"{long('u', n)} (uid {n}, gid 10001)" for n in range(3))
    assert f"lists: {named} and 37 more. Nothing was changed. Free" in refused(host)
    members = ",".join(long("m", n) for n in range(40))
    shown = ", ".join(long("m", n) for n in range(3)) + " and 37 more"
    line = f"parishkit-sync:x:10001:{members}\n".encode()
    host = host_with()
    host.getent.scripted["group"] = [Outcome(0, line)]
    assert f"has members ({shown}), who" in refused(host)
    host = host_with()
    others = "".join(f"{long('g', n)}:x:10001:{members}\n" for n in range(40))
    host.getent.scripted["groups"] = [Outcome(0, others.encode())]
    out = refused(host)
    assert out.count(shown) == 3 and ") and 37 more. Nothing was changed. Remove" in out


LISTS = [("enumerate", "passwd", "account"), ("groups", "group", "group")]


@pytest.mark.parametrize(("script", "database", "kind"), LISTS)
@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (Outcome(timed_out=True), "did not finish within 15 s. This"),
        (Outcome(overflowed=True), "listed more than 4 MiB. This"),
    ],
)
def test_a_database_too_large_to_list_is_refused_saying_so(
    script, database, kind, outcome, said
):
    host = host_with()
    host.getent.scripted[script] = [outcome]
    assert refused(host) == (
        f"Could not check every {kind} on this host: getent {database} {said} "
        f"host's {kind} database is too large to check whole, and Sync wants a "
        "host of its own, without a large directory service enumerated into "
        "it. Nothing was changed.\n"
    )


NOT_DECIMAL = "has an ID that is not a decimal number"


@pytest.mark.parametrize(
    ("script", "listed", "wrong"),
    [
        ("enumerate", b"a:x:1:1:::\neve:x:1:1::\nx\n", "line 2 has 6 fields, not 7"),
        ("enumerate", b"eve:x:1:1::::\n", "line 1 has 8 fields, not 7"),
        ("enumerate", b"a:x:1:1:::\n\n", "line 2 has 1 fields, not 7"),
        ("enumerate", b"a:x:1:1:::\neve:x:1:1e3:::\n", f"line 2 {NOT_DECIMAL}"),
        ("enumerate", b"eve:x:\xd9\xa3:1:::\n", f"line 1 {NOT_DECIMAL}"),
        ("enumerate", b"eve:x:12345678901:1:::\n", f"line 1 {NOT_DECIMAL}"),
        # NIS's compat entries, as glibc's getent may write them, or bare.
        ("enumerate", b"+::0:0:::\n", "line 1 is a compat entry (+ or -)"),
        ("enumerate", b"+@eve\n", "line 1 has 1 fields, not 7"),
        ("enumerate", Outcome(1, b"eve:x:1:1:::\n"), "it exited with status 1"),
        ("groups", b"a:x:1:\neve:x:1\n", "line 2 has 3 fields, not 4"),
        ("groups", b"eve:x:1::\n", "line 1 has 5 fields, not 4"),
        ("groups", b"eve:x:x1:\n", f"line 1 {NOT_DECIMAL}"),
        ("groups", b"-eve:x:1:\n", "line 1 is a compat entry (+ or -)"),
        ("groups", Outcome(3, b"eve:x:1:\n"), "it exited with status 3"),
    ],
)
def test_a_listing_that_cannot_be_read_refuses_naming_the_line_not_its_text(
    script, listed, wrong
):
    # N-2: the line's number and what is wrong, and nothing getent wrote.
    host = host_with()
    outcome = listed if isinstance(listed, Outcome) else Outcome(0, listed)
    host.getent.scripted[script] = [outcome]
    database, kind = [found[1:] for found in LISTS if found[0] == script][0]
    assert refused(host) == (
        f"Could not list the {kind}s (getent {database}: {wrong}). "
        "Nothing was changed.\n"
    )


# The subordinate IDs (R-REF-14; the review's S-2).

BOTH_IDS = [(paths.SUBUID, "uid"), (paths.SUBGID, "gid")]
FILES = pytest.mark.parametrize(("path", "what"), BOTH_IDS)
CLEAR = b"alice:100000:65536\n\n \nb:10002:9\nc:9001:1000\nd:0:1\n1000:4294967295:1\n"


@FILES
@pytest.mark.parametrize(
    "content", [None, b"", b"a:1:1\n", b"a:1:1", CLEAR, CLEAR[:-1]]
)
def test_subordinate_ranges_clear_of_10001_pass(path, what, content):
    # No file; an empty one; a last line with its newline and without;
    # blank lines among the ranges, which are passed over.
    host = host_with()
    if content is not None:
        host.plant(path, content, mode=0o644)
    passes(host)
    assert host.stat(path) or content is None


@FILES
@pytest.mark.parametrize(
    ("line", "named"),
    [
        (b"alice:10001:1", " (alice's) lends the {what}s 10001 to 10001"),
        (b"_b-1:9002:1000", " (_b-1's) lends the {what}s 9002 to 10001"),
        (b"bob:10001:65536", " (bob's) lends the {what}s 10001 to 75536"),
        # Not a plain login name: the line's number alone.
        (b"1000:0:4294967296", " lends the {what}s 0 to 4294967295"),
        (b"al\x1bice:1:20000", " lends the {what}s 1 to 20000"),
        (b"a" * 33 + b":1:20000", " lends the {what}s 1 to 20000"),
    ],
)
def test_a_subordinate_range_with_10001_in_it_is_refused(path, what, line, named):
    host = host_with()
    # The line is counted with the blank one above it, and is read
    # without a newline at its end.
    host.plant(path, b"ok:100000:65536\n\n" + line, mode=0o644)
    assert refused(host) == (
        f"Line 3 of {path}{named.format(what=what)} as subordinate IDs, and "
        f"{what} 10001, which Sync runs as, is among them: their owner could "
        "act as Sync's in a user namespace. Nothing was changed. Move the "
        "range clear of 10001, then run the installer again.\n"
    )


UNDECIMAL = "has a start or a count that is not decimal"
NO_RANGE = "has a count of 0 or an end past 4294967295"


@FILES
@pytest.mark.parametrize(
    ("content", "wrong"),
    [
        (b"a:1:1\neve:10001\n", "line 2 has 2 fields, not 3"),
        (b"eve:1:2:3\n", "line 1 has 4 fields, not 3"),
        (b"# eve\n", "line 1 has 1 fields, not 3"),
        (b"eve:x:5\n", f"line 1 {UNDECIMAL}"),
        (b"eve:5:-1\n", f"line 1 {UNDECIMAL}"),
        (b"eve:\xd9\xa3:1\n", f"line 1 {UNDECIMAL}"),
        (b"eve:1:12345678901\n", f"line 1 {UNDECIMAL}"),
        (b"\neve:5:0\n", f"line 2 {NO_RANGE}"),
        (b"eve:4294967295:2\n", f"line 1 {NO_RANGE}"),
        (b"e" * (preflight.SUBORDINATE_LIMIT + 1), "it holds more than 1048576 bytes"),
        ("link", f"it is no plain file ({os.strerror(errno.ELOOP)})"),
        ("directory", f"it is no plain file ({os.strerror(errno.EINVAL)})"),
        (1000, "it is user 1000's, mode 0644, not root's alone"),
        (0o664, "it is user 0's, mode 0664, not root's alone"),
    ],
)
def test_subordinate_ranges_that_cannot_be_read_refuse_naming_the_line_not_its_text(
    path, what, content, wrong
):
    host = host_with()
    if content == "link":
        host.plant("/etc/clear", CLEAR, mode=0o644)
        host.plant_link(path, "clear")
    elif content == "directory":
        host.plant_dir(path)
    elif isinstance(content, int):
        host.plant(
            path, CLEAR, mode=content % 1000 or 0o644, uid=content // 1000 * 1000
        )
    else:
        host.plant(path, content, mode=0o644)
    assert refused(host) == (
        f"Could not read the subordinate {what}s in {path}: {wrong}. "
        "Nothing was changed.\n"
    )


def test_a_subordinate_file_is_read_only_in_a_directory_only_root_can_change():
    # /etc itself is walked earlier (B-18); so, another file's directory.
    host = host_with()
    host.plant("/srv/ids/subuid", CLEAR, mode=0o644)
    files = ((PurePosixPath("/srv/ids/subuid"), "uid"),)
    preflight.subordinate(host.durable(), files)
    # A read that fails is said in the system's words, or fixed ones:
    # never the error's own text, nor "None" (``output.reason``).
    store = host.durable()
    store.read_open = lambda fd, size: (_ for _ in ()).throw(OSError("\x1b[2Jown"))
    with pytest.raises(preflight.Refused, match=r"no plain file \(no reason given\)$"):
        preflight.subordinate(store, files)
    spoil(host, "/srv/ids", "group-writable")
    with pytest.raises(preflight.Refused, match="in /srv/ids/subuid: /srv/ids is writ"):
        preflight.subordinate(host.durable(), files)
    assert not host._handles


@pytest.mark.parametrize("database", ["passwd", "group"])
@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (Outcome(1, b"alice: Unknown"), "getent exited with status 1)"),
        (Outcome(3), "getent exited with status 3)"),
        (Outcome(1, b"alice:x:10001:5:::\n"), "getent exited with status 1)"),
        (Outcome(timed_out=True), "it did not finish within its limit)"),
        (Outcome(overflowed=True), "it wrote more output than its limit"),
        (Outcome(0, b"alice:x\n"), "its answer has 2 fields, not "),
        (Outcome(0), "its answer has 1 fields, not "),
    ],
)
def test_a_lookup_of_the_account_that_gives_no_answer_refuses(database, outcome, said):
    # R-REF-10: getent's 2 alone is "no such entry".
    host = host_with()
    host.getent.scripted[database] = [outcome]
    out = refused(host)
    assert out.startswith(f"Could not look up {database} 10001 (getent: {said}")
    assert out.endswith("). Nothing was changed.\n")
    # It may be another account's entry.
    assert "alice" not in out


ALICE = b"alice:x:10001:5:::\n"
FORMS = {
    "passwd": [
        b"alice:x:10001:5::\n",
        ALICE[:-1] + b":\n",
        b"alice:x:10001:x:::\n",
        b"alice:x:10001:\xd9\xa3:::\n",
        b"alice:x:10002:5:::\n",
        b"10001:x:7:5:::\n",
        ALICE + ALICE,
        ALICE + b"\n",
        b"\n" + ALICE,
    ],
    "group": [
        b"staff:x:10001\n",
        b"staff:x:10001::\n",
        b"staff:x:1e4:\n",
        b"staff:x:10002:\n",
        b"staff:x:10001:\nstaff:x:10001:\n",
    ],
}


@pytest.mark.parametrize(
    ("database", "entry"), [(base, form) for base in FORMS for form in FORMS[base]]
)
def test_an_answer_that_is_not_exactly_one_entry_of_the_key_refuses(database, entry):
    # B2 of round 1 (R-REF-10): the field count, decimal IDs, the key at
    # its place, and nothing after the one line.
    host = host_with()
    host.getent.scripted[database] = [Outcome(0, entry)]
    out = refused(host)
    assert out.startswith(f"Could not look up {database} 10001 (getent: its answer ")
    assert "alice" not in out and "staff" not in out


@pytest.mark.parametrize("database", ["passwd", "group"])
def test_an_entry_asked_for_by_name_must_carry_the_name(database):
    host = host_with()
    other = b"other:x:10001:10001:::\n" if database == "passwd" else b"other:x:10001:\n"
    host.getent.scripted[database] = [Outcome(2), Outcome(0, other)]
    assert refused(host).startswith(f"Could not look up {database} parishkit-sync (")


def test_a_name_getent_gives_is_shown_escaped():
    host = host_with()
    host.getent.scripted["passwd"] = [Outcome(0, b"al\x1bice:x:10001:1:::\n")]
    assert "belongs to the account al\\x1bice, and" in refused(host)


# Ports 80 and 443 (B-19, B-15), by ss and the minder of Caddy's container.

CONMON = ("conmon", 4711)
NGINX = [("nginx", 7), ("nginx", 8)]


def test_ports_nothing_listens_on_pass_and_podman_is_not_asked():
    # Other ports, one that ends the same, and an address with 80 in it.
    host = host_with()
    others = ("0.0.0.0:22", "127.0.0.1:8080", "[::]:1443", "[2001:db8::80]:53")
    host.listens = [(address, NGINX) for address in others]
    passes(host)
    assert [call.argv for call in host.calls] == [*HOST_LOOKS, RESOLVES]


def test_the_ports_that_syncs_caddy_holds_pass():
    # An unfinished install or a repair. Podman is asked once. Nothing is asked of
    # systemd, which may have given the service up with the container still there.
    host = host_with()
    host.podman.containers[CADDY] = Container("x", minder=4711)
    host.listens = [("0.0.0.0:80", [CONMON]), ("0.0.0.0:443", [("x", 9), CONMON])]
    passes(host)
    asked = host.calls[len(HOST_LOOKS) :]
    assert [call.argv for call in asked] == [MINDER, RESOLVES]
    assert host.systemctl.active == set() and host.systemctl.calls == []
    # Another program with the number that Podman says is none of Podman's.
    host.listens = [("0.0.0.0:80", [("nginx", 4711)])]
    assert "port 80 (nginx)" in refused(host)
    # On a new server it cannot be Sync's, so Podman is not asked.
    host.listens = [("0.0.0.0:80", [CONMON])]
    found = refusal_of(lambda: preflight.ports(host.run, caddy=False))
    assert found.reason.startswith("Something other than Sync listens on port 80 (con")
    assert found.advice == STOP_IT and host.calls[-1].argv[0] == "/usr/bin/ss"


STOP_IT = (
    "See what it is: sudo ss -ltnp. A conmon is a container of another "
    "application, which sudo podman ps shows. If you do not need it, stop it and "
    "keep it from starting again (for example: sudo systemctl disable --now "
    "nginx), then run the installer again. Otherwise use another server."
)
SSH = (
    "It may be SSH, by which you reach this server, so do not just stop it. Give "
    "SSH another port, try that in a second window before you close this one, and "
    "run the installer again. Or use another server."
)


@pytest.mark.parametrize(
    ("caddy", "listens", "named", "advice"),
    [
        (0, [("0.0.0.0:80", NGINX)], "port 80 (nginx)", STOP_IT),
        (0, [("127.0.0.1:443", NGINX)], "port 443 (nginx)", STOP_IT),
        (0, [("*:443", []), ("[::1]:80", [("a\x1b", 5)])], None, STOP_IT),
        # Caddy holds one port and a stranger the other, either way round.
        (4711, [("0.0.0.0:80", [CONMON]), ("*:443", NGINX)], "port 443 (nginx)", ""),
        (4711, [("*:80", NGINX), ("0.0.0.0:443", [CONMON])], "port 80 (nginx)", ""),
        # And the same port on another address.
        (
            4711,
            [(f"0.0.0.0:{port}", [CONMON]) for port in (80, 443)]
            + [("[::]:80", NGINX)],
            "port 80 (nginx)",
            STOP_IT,
        ),
        # Another application's container, by a program of the same name.
        (4711, [("0.0.0.0:80", [("conmon", 47)])], "port 80 (conmon)", STOP_IT),
        (0, [("*:80", [(n, 5) for n in "abcd"])], "port 80 (a, b, c and 1 more)", ""),
        (0, [("0.0.0.0:443", [("sshd", 1)])], "port 443 (sshd)", SSH),
        (0, [("[::]:80", [("nginx", 9), ("systemd", 1)])], None, SSH),
    ],
)
def test_a_port_that_something_else_holds_is_refused_naming_it(
    caddy, listens, named, advice
):
    host = host_with()
    host.podman.containers["b"] = Container("x", minder=47)
    if caddy:
        host.podman.containers[CADDY] = Container("x", minder=caddy)
    host.listens = listens
    if named is None:
        named = "port 80 (nginx, systemd)"
        if len(listens) > 1:
            named = "port 80 (a\\x1b) and port 443 (an unnamed program)"
    assert refused(host) == (
        f"Something other than Sync listens on {named}, and the portal needs "
        "ports 80 and 443 for itself. Nothing was changed. "
        f"{advice or STOP_IT}\n"
    )


@pytest.mark.parametrize(
    "outcome",
    [
        None,
        Outcome(1, b"4711\n"),
        Outcome(0, b"conmon\n"),
        Outcome(0, b"0\n"),
        Outcome(0),
        Outcome(timed_out=True, output=b"4711\n"),
    ],
)
@pytest.mark.parametrize(
    ("also", "then"), [([], STOP_IT), ([("*:443", [("sshd", 1)])], SSH)]
)
def test_when_podman_does_not_surely_say_the_text_tells_how_to_see_if_it_is_caddy(
    outcome, also, then
):
    host = host_with()
    host.listens = [("*:80", [CONMON]), *also]
    if outcome is not None:
        host.podman.containers[CADDY] = Container("x", minder=4711)
        host.podman.scripted["container"] = [outcome]
    more = " and port 443 (sshd)" if also else ""
    assert refused(host) == (
        "Something that may be Sync's own Caddy, or not, listens on port 80 (conmon)"
        f"{more}, and the portal needs ports 80 and 443 for itself. Nothing was "
        "changed. Run the installer again first, since Podman may only have been "
        f"slow. If it says the same, and sudo podman ps shows {CADDY}, remove that "
        f"container, which holds no data: sudo podman rm --force {CADDY}. Then run "
        f"the installer again. If that does not show it: {then}\n"
    )


@pytest.mark.parametrize(
    ("program", "package", "check"),
    [
        (paths.SS, "iproute2", preflight.listening),
        (paths.GETENT, "libc-bin", preflight.account),
        (paths.GETENT, "libc-bin", lambda look: preflight.listing(look, "group")),
        (paths.GETENT, "libc-bin", lambda look: preflight.resolves(look, NAME)),
        (paths.DETECT_VIRT, "systemd", preflight.container),
    ],
)
def test_a_program_that_is_not_there_is_refused_naming_its_package(
    program, package, check
):
    def look(call):
        """A start of a program that is not there, as the system ends it."""
        raise FileNotFoundError(errno.ENOENT, "No such file or directory", call.argv[0])

    found = refusal_of(check, look)
    assert found.reason.startswith(f"{program} is not there, and the installer needs")
    assert found.advice == (
        f"Install its package again: sudo apt-get install --reinstall {package}. Then "
        "run the installer again."
    )


SOCKET = b'LISTEN 0 4096 0.0.0.0:22 0.0.0.0:* users:(("secret",pid=7,fd=6))\n'


@pytest.mark.parametrize(
    ("outcome", "wrong"),
    [
        (Outcome(1, SOCKET), "ss exited with status 1"),
        (Outcome(timed_out=True, output=SOCKET), "it did not finish within its limit"),
        (Outcome(overflowed=True), "it wrote more output than its limit, so it was st"),
        (Outcome(0, SOCKET + b"\n" + SOCKET), "line 2 of its answer is not a socket's"),
        (Outcome(0, b"State Recv-Q Send-Q Local\n"), "line 1 of its answer is not"),
        (Outcome(0, SOCKET + b"LISTEN 0 4096 secret *:*\n"), "line 2 of its answer is"),
        (Outcome(0, b"ESTAB 0 0 secret:80 b:9\n"), "line 1 of its answer is not a"),
        (Outcome(0, b"LISTEN 0 4096 secret:80\n"), "line 1 of its answer is not a"),
    ],
)
def test_an_answer_about_what_listens_that_cannot_be_read_refuses(outcome, wrong):
    # Strict, and failing closed: a line of another form could be a listener that
    # this cannot see. Nothing of the answer is said.
    host = host_with()
    host.odd["/usr/bin/ss"] = outcome
    out = refused(host)
    said = f"Could not tell what listens on ports 80 and 443 (ss: {wrong}"
    assert out.startswith(said) and out.endswith("). Nothing was changed.\n")
    assert "secret" not in out and host.systemctl.calls == []


# The machine: /dev/null, a container, its memory, its Podman.


def test_dev_null_must_be_a_device():
    host = host_with()
    host.plant_fifo("/dev/null", kind="device")
    looked(host, lambda: preflight.null(host.durable()))
    again = "Restart the server, which makes it again, then run the installer again. "
    for spoiled, why in (
        (lambda host: host.plant("/dev/null"), "is not the device that it must be"),
        (lambda host: host.plant_link("/dev/null", "x"), "is not the device that it"),
        (lambda host: None, "could not be looked at (No such file or directory)"),
    ):
        host = host_with()
        spoiled(host)
        with pytest.raises(preflight.Refused) as refusal:
            preflight.null(host.durable())
        assert refusal.value.reason.startswith(f"/dev/null {why}")
        assert refusal.value.advice.startswith(again)


def refusal_of(check, *given):
    """The refusal of a check called by itself."""
    with pytest.raises(preflight.Refused) as refusal:
        check(*given)
    return refusal.value


def test_a_server_that_is_a_container_is_refused():
    host = host_with()
    preflight.container(host.run)
    assert host.calls[-1].argv == ("/usr/bin/systemd-detect-virt", "--container")
    host.virtual = "lxc"
    found = refusal_of(preflight.container, host.run)
    assert found.reason.startswith("This server is a container itself (lxc), where ")
    assert found.advice == "Use a virtual or a real server."
    odds = [Outcome(1, b"kvm\n"), Outcome(1), Outcome(timed_out=True)]
    for odd in (*odds, Outcome(0, b"none\n"), Outcome(0)):
        host.odd["/usr/bin/systemd-detect-virt"] = odd
        found = refusal_of(preflight.container, host.run)
        assert found.reason.startswith("Could not tell whether this server is a conta")


def memory(kib):
    """The kernel's table of its memory, as Linux writes it."""
    return lambda limit: f"MemTotal:{kib:>15} kB\nMemFree:  12 kB\n".encode()[:limit]


def test_a_server_needs_400_mib_of_memory_and_is_warned_about_below_900():
    notes = []
    found = refusal_of(preflight.memory, memory(409599), notes.append)
    assert found.reason == (
        "This server has 399 MiB of memory, and Sync needs at least 400 MiB (a "
        "server sold with 512 MB has that)"
    )
    assert found.advice == "Give it more, or use a larger server." and notes == []
    preflight.memory(memory(409600), notes.append)
    preflight.memory(memory(921599), notes.append)
    assert notes == [
        f"Warning: this server has {size} MiB of memory. Sync runs in that, but "
        "slowly: a server sold with 1 GB is better."
        for size in (400, 899)
    ]
    preflight.memory(memory(921600), notes.append)
    assert len(notes) == 2

    def fails(limit):
        raise OSError(errno.EIO, "Input/output error")

    for read, why in (
        (fails, "Input/output error"),
        (lambda limit: None, "it does not say how much there is"),
        (lambda limit: b"MemTotal: 409600 MB\n", "it does not say how much there is"),
        (lambda limit: b"XMemTotal: 409600 kB\n", "it does not say how much there is"),
    ):
        found = refusal_of(preflight.memory, read, notes.append)
        assert found.reason == f"Could not read this server's memory: {why}"


def test_a_podman_that_is_there_must_be_new_enough():
    host = host_with()
    for version in ("4.9.3", "5.4.1"):
        host.podman.version = version
        preflight.podman(host.durable(), host.run)
    for version, why in (("4.9.2", "podman is 4.9.2, but "), ("x", "podman answered")):
        host.podman.version = version
        found = refusal_of(preflight.podman, host.durable(), host.run)
        assert found.reason.startswith(why) and "Podman 4.9.3 or newer" in found.reason


# The portal's name (B-12, B-20, R-REF-10).

UNKNOWN = (
    "sync.example.org does not resolve from this host (getent ahosts ended "
    "with status 2, which it gives for a name that does not exist and for a "
    "resolver that failed alike). Nothing was changed. Check the name for a "
    "typo, point its DNS record at this machine, or check this machine's DNS "
    "settings (an entry for the name in /etc/hosts also passes this check)"
)
UNTOLD = (
    "Could not tell whether sync.example.org resolves from this host "
    "(getent ahosts: {}). Nothing was changed."
)
EMPTY = "its answer is empty or does not end with a line's end"
LINE_2 = "line 2 of its answer is not an address's"
GOOD = b"203.0.113.8     STREAM evil\x1b[2J\n"


@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (None, UNKNOWN),
        (Outcome(2, b"evil\x1b[2J\n"), UNKNOWN),
        (Outcome(2, GOOD), UNKNOWN),
        (Outcome(1, GOOD), UNTOLD.format("getent exited with status 1")),
        (Outcome(3, b"evil\n"), UNTOLD.format("getent exited with status 3")),
        (Outcome(-9), UNTOLD.format("getent exited with status -9")),
        (
            Outcome(timed_out=True, output=GOOD),
            UNTOLD.format("it did not finish within its limit"),
        ),
        (
            Outcome(overflowed=True),
            UNTOLD.format("it wrote more output than its limit, so it was stopped"),
        ),
        (Outcome(0), UNTOLD.format(EMPTY)),
        (Outcome(0, b"\n"), UNTOLD.format("line 1 of its answer is not an address's")),
        (Outcome(0, GOOD[:-1]), UNTOLD.format(EMPTY)),
        (Outcome(0, GOOD + b"203.0.113.8"), UNTOLD.format(EMPTY)),
        *(
            (Outcome(0, GOOD + line), UNTOLD.format(LINE_2))
            for line in (
                b"\n",
                b"203.0.113.8\n",
                b"203.0.113.8 TCP\n",
                b"203.0.113.8 STREAMS\n",
                b"203.0.113.8\tSTREAM\n",
                b" 203.0.113.8 STREAM\n",
                b"203.0.113.8 STREAM evil 2\n",
                b"203.0.113.256 STREAM\n",
                b"evil STREAM\n",
                b"2001:db8::g DGRAM\n",
                b"203.0.113.8%2 RAW\n",
                b"fe80::1% STREAM\n",
                b"fe80::1%eth0%2 STREAM\n",
                b"203.0.113.8/32 STREAM\n",
                b"sync.example.org has address 203.0.113.8\n",
            )
        ),
    ],
)
def test_a_name_that_does_not_resolve_or_cannot_be_told_refuses(outcome, said):
    host = host_with()
    if outcome is None:
        host.getent.names = {}
    else:
        host.getent.scripted["ahosts"] = [outcome]
    out = refused(host)
    assert out == f"{said}\n"
    # Nothing getent wrote is said: its words are the resolver's.
    assert "evil" not in out and "203.0.113" not in out
    assert host.calls[-1].argv == RESOLVES


@pytest.mark.parametrize(
    ("answer", "addresses"),
    [
        # Any well-formed address passes, and none is judged (B-20):
        # the host's own name by /etc/hosts, a link-local address with
        # its scope, the unspecified one; with or without a name.
        (
            b"127.0.1.1       STREAM sync.example.org\n127.0.1.1       DGRAM  \n",
            ["127.0.1.1"],
        ),
        (b"::1             RAW    \n", ["::1"]),
        (b"fe80::1%2       STREAM x\n0.0.0.0 DGRAM\n", ["fe80::1", "0.0.0.0"]),
        (b"fe80::1%eth0 STREAM sync.example.org\n", ["fe80::1"]),
        (b"2001:DB8::0:7 STREAM\n203.0.113.8 RAW \n", ["2001:db8::7", "203.0.113.8"]),
    ],
)
def test_any_well_formed_address_resolves_whatever_it_is(answer, addresses):
    host = host_with()
    host.getent.scripted["ahosts"] = [Outcome(0, answer)]
    assert passes(host) == addresses
    assert host.calls[-1].argv == RESOLVES


def test_addresses_are_told_apart_by_what_they_show():
    itself = ["127.0.1.1", "::1", "0.0.0.0", "::"]
    private = ["10.0.0.5", "172.31.0.1", "192.168.1.1", "100.64.0.1", "169.254.1.1"]
    private += ["fd00::1", "fe80::1"]
    others = ["203.0.113.7", "172.32.0.1", "100.128.0.1", "2001:db8::7"]
    # An IPv4 address in IPv6's form is the IPv4 address, and is shown as it came.
    itself += ["::ffff:127.0.0.1"]
    private += ["::ffff:10.0.0.1"]
    others += ["::ffff:203.0.113.7"]
    found = preflight.reach([*others, *itself, *private])
    assert found == (itself, private, others)


def test_every_lookup_is_short_and_bounded():
    # R-REF-14, B-30.
    host = host_with()
    passes(host)
    found = [(call.limit, call.grace) for call in host.calls]
    assert found == [(15.0, 2.0)] * 8
