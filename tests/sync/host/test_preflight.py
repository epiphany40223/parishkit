"""The kept checks of the host itself (tier L; the installer's, 14.1).

``preflight``'s checks against the fake host, called as the hooks of
task 14.1 will call them. ``checks`` runs each in the order the spec
gives them, and every refusal goes through ``refused``, which fails
unless the checks only looked, and said so (R-REF-12): the
installer's own directories, walked as far as they exist (B-18);
systemd's jobs, waited for and then refused (R-PROC-20, B-15); the
account and the subordinate IDs (R-REF-14); ports 80 and 443, by the
kernel's tables of sockets and Caddy's unit (B-19, B-15); the portal's
name (B-12, B-20); getent's and systemctl's answers read as R-REF-10
says; and the order of them all. The disk check's own tests are
test_preflight_disk.py's.
"""

import errno
import math
import os
import signal
from pathlib import PurePosixPath

import pytest
from hosttools.test_supervise import START, Fake, Process

from parishkit.hosttools import statefiles
from parishkit.hosttools.supervise import Interrupted, Supervisor, Unfinished
from parishkit.sync.host import oneoff, paths, preflight, state

from . import words
from .fakepodman import Outcome
from .synchost import SyncHost
from .test_command import FIELDS, IMAGE, installed

NAME = "sync.example.org"
# The lookups the checks may run, each by its exact program and
# arguments, unheld: systemd's jobs (R-PROC-20); the account's four
# entries and the listings of every account and group (R-REF-14);
# whether Sync's Caddy is active, only when a port is taken; whether
# Podman has an image ``state.json`` names; and the name's own.
JOBS = (str(paths.SYSTEMCTL), "list-jobs", "--no-legend", "--no-pager")
ENTRIES = tuple(
    (str(paths.GETENT), database, key)
    for database in ("passwd", "group")
    for key in ("10001", "parishkit-sync")
)
LISTINGS = tuple((str(paths.GETENT), base) for base in ("passwd", "group"))
HOST_LOOKS = (JOBS, *ENTRIES, *LISTINGS)
IS_ACTIVE = (
    str(paths.SYSTEMCTL),
    *("is-active", "--quiet", "parishkit-sync-caddy.service"),
)
CADDY_IMAGE = "docker.io/library/caddy:2.8.4@sha256:" + "c" * 64
IMAGE_LOOKS = tuple(("image", "exists", image) for image in (IMAGE, CADDY_IMAGE))
RESOLVES = (str(paths.GETENT), "ahosts", NAME)
ALLOWED = {*HOST_LOOKS, IS_ACTIVE, RESOLVES}
ALLOWED |= {(str(paths.PODMAN), *look) for look in IMAGE_LOOKS}
# The filesystem's primitives that only look.
LOOKING = frozenset(
    words(
        "fs_open_dir fs_fstat fs_close fs_open_read_at fs_open_read fs_read "
        "fs_pread fs_lstat fs_list fs_list_dir fs_stat_at fs_statvfs"
    )
)


def release(version):
    """``state.json``'s fields for the release ``version``."""
    return {**FIELDS, "release": f"sync-v{version}", "version": version}


def host_with(fields=FIELDS, record=None, podman=True):
    """A fake host with Sync installed: ``fields`` as its ``state.json``
    (None for none), ``record`` as its unfinished change, and Podman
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
    if record is not None:
        statefiles.write_changing(store, paths.FILES, record)
    if podman:
        host.plant(paths.PODMAN, mode=0o755)
    host.getent.names = {NAME: ["203.0.113.7"]}
    return host


def supervised(fake=None):
    """A supervisor over ``fake``'s clock, ready to wait."""
    supervisor = Supervisor(fake or Fake(), None, held=())
    supervisor.prepare()
    return supervisor


def checks(host, said, backup=None, supervisor=None):
    """Run every check on ``host`` in order for the release 1.2.3, with
    what each says added to ``said``; ``backup`` is the size of a
    rollback's backup."""
    store = host.durable()
    preflight.trusted_paths(store, *paths.OWN_DIRS)
    fields, record = state.installed_state(store), state.read_record(store)
    preflight.wait_for_jobs(host.run, supervisor or supervised(), said.append)
    preflight.account(host.run)
    preflight.subordinate(store)
    preflight.ports(host.run, host.sockets)
    preflight.disk(
        store,
        read=host.swaps,
        exists=lambda image: oneoff.image_exists(host.run, image),
        say=said.append,
        podman=state.present(store, paths.PODMAN),
        installed=fields,
        record=record,
        target="sync-v1.2.3",
        backup=backup,
    )
    preflight.resolves(host.run, NAME)


def looked(host, run):
    """``run()``'s result, once it is held to having only looked: no
    program but the allowed lookups, unheld; no filesystem primitive
    that changes anything; every file as it was; nothing left open."""
    before, operations, calls = host.snapshot(), len(host.operations), len(host.calls)
    result = run()
    for call in host.calls[calls:]:
        assert not call.locks and tuple(call.argv) in ALLOWED, call.argv
    used = {operation[0] for operation in host.operations[operations:]}
    assert used <= LOOKING, sorted(used - LOOKING)
    assert host.snapshot() == before and not host._handles
    return result


def refused(host, **settings):
    """What ``checks`` said on ``host``, line by line, its refusal last,
    which must say that nothing was changed."""
    said = []

    def run():
        """The checks, which must refuse."""
        with pytest.raises(preflight.Refused) as refusal:
            checks(host, said, **settings)
        return str(refusal.value)

    said.append(looked(host, run))
    assert "Nothing was changed." in said[-1]
    return "".join(f"{line}\n" for line in said)


def passes(host, **settings):
    """What ``checks`` said on ``host``, line by line, which must pass."""
    said = []
    looked(host, lambda: checks(host, said, **settings))
    return "".join(f"{line}\n" for line in said)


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
        "link on the way. Nothing was changed. Put that right, then run the "
        "installer again.\n"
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


# systemd's jobs (R-PROC-20, B-15).

START_JOB = (1234, "parishkit-sync.service", "start", "running")
STOP_JOB = (77, "parishkit-sync-caddy.service", "stop", "waiting")
NAMED = (
    "parishkit-sync.service (start, running, job 1234), "
    "parishkit-sync-caddy.service (stop, waiting, job 77)"
)
# When the last lookup may start: the limit less a stop's two graces.
LAST = preflight.JOBS_WAIT - 2 * preflight.JOBS_GRACE
SYNCTHING = (9, "parishkit-syncthing.service", "start", "running")
OTHERS = [
    SYNCTHING,
    (5, "apt-daily.service", "start", "running"),
    (6, "xparishkit-sync.service", "start", "waiting"),
]


def test_other_units_jobs_are_not_waited_for():
    host = host_with()
    host.systemctl.jobs = list(OTHERS)
    supervisor = supervised()
    assert passes(host, supervisor=supervisor) == ""
    assert supervisor.syscalls.clock == START
    assert host.systemctl.calls == [JOBS[1:]]


def test_a_job_for_syncs_units_is_waited_for_and_passes_when_it_ends():
    host = host_with()
    host.systemctl.jobs = [*OTHERS, START_JOB, STOP_JOB]
    host.systemctl.finish_after = 3
    supervisor = supervised()
    out = passes(host, supervisor=supervisor)
    waiting = (
        f"Waiting up to 60 s for systemd to finish its jobs for Sync's units: {NAMED}."
    )
    # Said once, though asked three times, two seconds apart.
    assert out == f"{waiting}\n"
    assert len(host.systemctl.calls) == 4
    assert supervisor.syscalls.clock == START + 3 * preflight.JOBS_POLL


def test_a_job_that_does_not_end_is_refused_at_the_limit_naming_it():
    host = host_with()
    host.systemctl.jobs = [START_JOB, STOP_JOB]
    supervisor = supervised()
    out = refused(host, supervisor=supervisor).splitlines()
    assert out[0].startswith("Waiting up to 60 s for systemd") and len(out) == 2
    # What, the limit and the time spent.
    assert out[1].startswith(
        "systemd still has a job for Sync's units after 58 s (the limit is "
        f"60 s, stopping a lookup included): {NAMED}. Nothing was changed. Run "
        "the installer again once systemctl list-jobs shows none of them."
    )
    # No lookup is started that could not be stopped by the deadline.
    assert supervisor.syscalls.clock == START + LAST
    assert len(host.systemctl.calls) == 29 and host.getent.calls == []


def test_the_wait_ends_at_its_limit_whatever_the_poll(monkeypatch):
    monkeypatch.setattr(preflight, "JOBS_POLL", 7.0)
    host = host_with()
    host.systemctl.jobs = [START_JOB]
    supervisor = supervised()
    assert "after 58 s (the limit is 60 s" in refused(host, supervisor=supervisor)
    assert supervisor.syscalls.clock == START + LAST
    assert len(host.systemctl.calls) == 9


def slow(host, supervisor, seconds, late=False):
    """Have each listing of systemd's jobs take ``seconds`` on the fake
    clock, or its limit if that is less (a call is stopped there) unless
    ``late``; return the limits the listings were given."""
    limits = []

    def during(call):
        """Note the call's limit, and let its time pass."""
        limits.append(call.limit)
        supervisor.syscalls.clock += seconds if late else min(seconds, call.limit)

    host.systemctl.during = during
    return limits


@pytest.mark.parametrize(
    ("seconds", "limits"),
    [
        (59.0, [58.0]),
        (29.0, [58.0, 27.0]),
        (20.0, [58.0, 36.0, 14.0]),
        # The boundary: half a second left for a lookup, and none.
        (55.5, [58.0, 0.5]),
        (56.0, [58.0]),
    ],
)
def test_slow_lookups_are_held_to_the_waits_limit_too(seconds, limits):
    # C1 of round 2: each lookup's limit is the time left less the two
    # graces of its stop, and with none left no lookup is started.
    host = host_with()
    host.systemctl.jobs = [START_JOB]
    supervisor = supervised()
    given = slow(host, supervisor, seconds)
    out = refused(host, supervisor=supervisor)
    assert "after 58 s (the limit is 60 s, stopping a lookup included): pa" in out
    assert given == limits and supervisor.syscalls.clock == START + LAST


@pytest.mark.parametrize(("on_kill", "total"), [(True, 59.0), (False, 60.0)])
def test_a_lookup_that_will_not_stop_ends_within_the_waits_limit(on_kill, total):
    # The real Supervisor stops the lookup over its fake Syscalls: the
    # limit, a grace after TERM, and one more after KILL.
    host = host_with()
    fake = Fake()
    supervisor = supervised(fake)

    def during(call):
        """Run the call as a program that ignores TERM (and KILL)."""
        fake.program(Process(on_term=False, on_kill=on_kill))
        ended = supervisor.run(call)
        host.systemctl.scripted["list-jobs"] = [Outcome(timed_out=ended.timed_out)]

    host.systemctl.during = during
    if on_kill:
        out = refused(host, supervisor=supervisor)
        assert "it did not finish within its limit). Nothing was changed." in out
    else:
        # One that KILL does not end is the run's to say, not the check's.
        with pytest.raises(Unfinished):
            checks(host, [], supervisor=supervisor)
    assert fake.clock == START + total <= START + preflight.JOBS_WAIT


@pytest.mark.parametrize(("jobs", "seconds"), [([], 61.0), ([START_JOB], 40.0)])
def test_an_answer_that_comes_after_the_deadline_is_no_answer(jobs, seconds):
    # The only answer, or the one after a job was listed and ended.
    host = host_with()
    host.systemctl.jobs = jobs
    host.systemctl.finish_after = 1
    supervisor = supervised()
    slow(host, supervisor, seconds, late=True)
    out = refused(host, supervisor=supervisor).splitlines()[-1]
    assert out == (
        "Could not tell in time whether systemd has a job for Sync's units: "
        f"systemctl answered after {82 if jobs else 61} s (the limit is 60 s). "
        "Nothing was changed."
    )
    assert len(host.systemctl.calls) == (2 if jobs else 1)


def test_no_jobs_at_the_deadline_itself_passes():
    host = host_with()
    supervisor = supervised()
    slow(host, supervisor, preflight.JOBS_WAIT, late=True)
    assert passes(host, supervisor=supervisor) == ""


def test_systemctls_own_words_for_no_jobs_are_no_jobs():
    # Q1 of round 1: nothing at all, or exactly its line for none.
    host = host_with()
    host.systemctl.scripted["list-jobs"] = [Outcome(0, b"No jobs running.\n")]
    passes(host)
    assert len(host.systemctl.calls) == 1


def test_a_wait_for_systemds_jobs_ends_at_once_on_an_interrupt():
    host = host_with()
    host.systemctl.jobs = [START_JOB]
    fake = Fake()
    fake.signals_at.append((START + 3, signal.SIGTERM))
    with pytest.raises(Interrupted):
        checks(host, [], supervisor=supervised(fake))
    assert fake.clock < START + 4


@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (Outcome(1, b"Failed to connect to bus"), "status 1: Failed to connect to bus"),
        (Outcome(timed_out=True), "it did not finish within its limit"),
        (Outcome(0, b"No jobs listed.\n"), "status 0: No jobs listed."),
        (Outcome(0, b"No jobs running.\n1 a.service start\n"), "status 0: No jobs"),
        (Outcome(0, b"No jobs running.\nNo jobs running.\n"), "status 0: No jobs"),
        (Outcome(0, b"12 parishkit-sync.service start\n"), "status 0: 12 parishkit"),
        (Outcome(0, b"JOB parishkit-sync.service start running\n"), "status 0: JOB"),
        (
            Outcome(0, b"1 a.service start running\n2 b c d e\n"),
            "status 0: 1 a.service",
        ),
    ],
)
def test_an_answer_about_jobs_that_cannot_be_read_refuses(outcome, said):
    # R-REF-10: only status 0 and lines of a job's four fields answer.
    host = host_with()
    host.systemctl.scripted["list-jobs"] = [outcome]
    out = refused(host)
    assert out.startswith("Could not tell whether systemd has a job for Sync's units (")
    assert said in out and out.endswith("). Nothing was changed.\n")
    assert host.getent.calls == []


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
        "The group parishkit-sync has members (alice,b\\x1bob), who could read "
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
            "lists: parishkit-sync (gid 10001, members: eve,bob).",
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


LISTS = [("enumerate", "passwd", "account"), ("groups", "group", "group")]


@pytest.mark.parametrize(("script", "database", "kind"), LISTS)
@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (Outcome(timed_out=True), "did not finish within 60 s. This"),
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
    with pytest.raises(preflight.Refused, match=r"no plain file \(no reason given\)\."):
        preflight.subordinate(store, files)
    spoil(host, "/srv/ids", "group-writable")
    with pytest.raises(preflight.Refused, match="in /srv/ids/subuid: /srv/ids is writ"):
        preflight.subordinate(host.durable(), files)
    assert not host._handles


@pytest.mark.parametrize("database", ["passwd", "group"])
@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (Outcome(1, b"Unknown database"), "getent exited with status 1: Unknown"),
        (Outcome(3), "getent exited with status 3"),
        (Outcome(1, b"alice:x:10001:5:::\n"), "getent exited with status 1: alice"),
        (Outcome(timed_out=True), "it did not finish within its limit"),
        (Outcome(overflowed=True), "it wrote more output than its limit"),
        (Outcome(0, b"alice:x\n"), "getent exited with status 0: alice:x"),
        (Outcome(0), "getent exited with status 0"),
    ],
)
def test_a_lookup_of_the_account_that_gives_no_answer_refuses(database, outcome, said):
    # R-REF-10: getent's 2 alone is "no such entry".
    host = host_with()
    host.getent.scripted[database] = [outcome]
    out = refused(host)
    assert out.startswith(f"Could not look up {database} 10001 ({said}")
    assert out.endswith("). Nothing was changed.\n")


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
    assert refused(host).startswith(f"Could not look up {database} 10001 (getent ")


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


# Ports 80 and 443 (B-19, B-15): the kernel's tables, as Linux 6.8
# writes them, and Caddy's unit.

TCP = (
    b"  sl  local_address rem_address   st tx_queue rx_queue tr tm->when "
    b"retrnsmt   uid  timeout inode\n"
)
TCP6 = (
    b"  sl  local_address                         remote_address"
    b"                        st tx_queue rx_queue tr tm->when retrnsmt"
    b"   uid  timeout inode\n"
)
ANY6 = b"00000000000000000000000000000000"
REST = b" 00000000:00000000 00:00000000 00000000     0        0 7 1 0 100 0 0 10 0\n"
CADDY = "parishkit-sync-caddy.service"
FOUR_MIB = 4194304


def sock(local, state=b"0A"):
    """A socket's line of the IPv4 table: its local address and port,
    and its state (``0A`` listens)."""
    return b"   3: " + local + b" 00000000:0000 " + state + REST


def sock6(local, state=b"0A"):
    """A socket's line of the IPv6 table."""
    return b"   3: " + local + b" " + ANY6 + b":0000 " + state + REST


def test_the_fake_tables_are_the_kernels_form():
    host = host_with()
    host.listeners = [("tcp", 80), ("tcp6", 443), ("tcp", 22)]
    assert host.sockets("tcp", FOUR_MIB) == TCP + (
        b"   0: 00000000:0050 00000000:0000 0A 00000000:00000000 00:00000000 "
        b"00000000     0        0 4000 1 0000000000000000 100 0 0 10 0\n"
        b"   1: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 "
        b"00000000     0        0 4001 1 0000000000000000 100 0 0 10 0\n"
    )
    listed = host.sockets("tcp6", FOUR_MIB)
    assert listed.startswith(TCP6 + b"   0: " + ANY6 + b":01BB " + ANY6 + b":0000 0A ")
    assert host.sockets("tcp", 9) == TCP[:10]


@pytest.mark.parametrize(
    ("tcp", "tcp6"),
    [
        # Other ports; 80 and 443 read as decimal would be these two.
        (sock(b"00000000:0016") + sock(b"0100007F:1F90"), sock6(ANY6 + b":0016")),
        (sock(b"00000000:0080") + sock(b"00000000:0443"), sock6(ANY6 + b":0080")),
        # Sockets at 80 and 443 that do not listen: connected, closing.
        (sock(b"0100007F:0050", b"01") + sock(b"00000000:01BB", b"06"), b""),
        (b"", sock6(ANY6 + b":01BB", b"01") + sock6(ANY6 + b":0050", b"08")),
        # A host without IPv6 has no second table.
        (sock(b"00000000:0016"), None),
    ],
)
def test_ports_nothing_listens_on_pass_and_systemd_is_not_asked(tcp, tcp6):
    host = host_with()
    host.tables = {"tcp": TCP + tcp, "tcp6": None if tcp6 is None else TCP6 + tcp6}
    passes(host)
    assert [call.argv for call in host.calls] == [*HOST_LOOKS, RESOLVES]


TAKEN = [
    (sock(b"00000000:0050"), b"", "port 80"),
    (sock(b"0100007F:01BB"), b"", "port 443"),
    (b"", sock6(ANY6 + b":0050"), "port 80"),
    (b"", sock6(b"00000000000000000000000001000000:01BB"), "port 443"),
    (sock(b"00000000:0016") + sock(b"00000000:01BB"), sock6(ANY6 + b":0050"), "both"),
    (sock(b"00000000:01BB") + sock(b"00000000:0050"), None, "both"),
]


@pytest.mark.parametrize(("tcp", "tcp6", "named"), TAKEN)
def test_a_taken_port_passes_only_while_syncs_caddy_is_active(tcp, tcp6, named):
    # An upgrade: Caddy holds them. systemd is asked once, bounded.
    host = host_with()
    host.tables = {"tcp": TCP + tcp, "tcp6": None if tcp6 is None else TCP6 + tcp6}
    host.systemctl.active = {"parishkit-sync-caddy.service"}
    passes(host)
    asked = host.calls[len(HOST_LOOKS) :]
    assert [call.argv for call in asked] == [IS_ACTIVE, RESOLVES]
    assert (asked[0].limit, asked[0].grace) == (60.0, 10.0)
    assert IS_ACTIVE == ("/usr/bin/systemctl", "is-active", "--quiet", CADDY)


@pytest.mark.parametrize(("tcp", "tcp6", "named"), TAKEN)
def test_a_port_something_else_listens_on_is_refused_naming_it(tcp, tcp6, named):
    host = host_with()
    host.tables = {"tcp": TCP + tcp, "tcp6": None if tcp6 is None else TCP6 + tcp6}
    # Another unit's being active is not Caddy's.
    host.systemctl.active = {"parishkit-sync.service", "caddy.service"}
    named = "port 80 and port 443" if named == "both" else named
    assert refused(host).startswith(
        f"Something other than Sync listens on {named} ({CADDY} is not "
        "active), and the portal needs ports 80 and 443 for itself. Nothing "
        "was changed. Stop and disable what listens there (sudo ss -ltnp "
        "names it), then run the installer again."
    )


@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (Outcome(1), "systemctl exited with status 1"),
        (Outcome(4), "systemctl exited with status 4"),
        (Outcome(0, b"active\n"), "systemctl exited with status 0: active"),
        (Outcome(3, b"inactive\n"), "systemctl exited with status 3: inactive"),
        (Outcome(3, b" "), "systemctl exited with status 3"),
        (Outcome(timed_out=True), "it did not finish within its limit"),
        (Outcome(3, timed_out=True), "it did not finish within its limit"),
        (Outcome(overflowed=True), "it wrote more output than its limit, so it was"),
    ],
)
def test_an_answer_about_caddy_that_cannot_be_read_refuses(outcome, said):
    # R-REF-10: only 0 or 3, with nothing written (--quiet), answers.
    host = host_with()
    host.listeners = [("tcp6", 443)]
    host.systemctl.active = {"parishkit-sync-caddy.service"}
    host.systemctl.scripted["is-active"] = [outcome]
    out = refused(host)
    assert out.startswith(
        "Something listens on port 443, and systemd could not be asked whether "
        f"it is Sync's own Caddy ({said}"
    )
    assert out.endswith("). Nothing was changed.\n")


NO_HEADING = "line 1 is not the kernel's heading"
LOWER = b"0000000a:0050"


@pytest.mark.parametrize(
    ("family", "table", "wrong"),
    [
        ("tcp", None, "this host has none"),
        ("tcp", OSError(errno.EIO, "Input/output error"), "Input/output error"),
        ("tcp6", OSError(errno.EACCES, "Permission denied"), "Permission denied"),
        ("tcp", OSError("\x1b[2Jtext of its own"), "no reason given"),
        ("tcp", TCP + b" " * (FOUR_MIB + 1 - len(TCP)), "it lists more than 4 MiB of"),
        ("tcp6", b"x" * (FOUR_MIB + 1), "it lists more than 4 MiB of sockets"),
        ("tcp", b"", NO_HEADING),
        ("tcp", b"\n" + TCP, NO_HEADING),
        ("tcp", sock(b"00000000:0016"), NO_HEADING),
        ("tcp", b"sl rem_address local_address st\n", NO_HEADING),
        ("tcp", b"sl local_address rem_address\n", NO_HEADING),
        ("tcp6", b"sl local_address remote_address tx_queue st\n", NO_HEADING),
        ("tcp6", b"Sl local_address remote_address st\n", NO_HEADING),
        ("tcp", TCP + sock(b"00000000:0016") + b"\n", "line 3 is not a socket's"),
        ("tcp", TCP + b"\n" + sock(b"00000000:0016"), "line 2 is not a socket's"),
        ("tcp", TCP + b"   0: 00000000:0050 00000000:0000\n", "line 2 is not a"),
        ("tcp", TCP + b"00000000:0050 00000000:0000 0A x\n", "line 2 is not a"),
        ("tcp", TCP + sock(LOWER), "line 2 is not a socket's"),
        ("tcp", TCP + sock(b"00000000:050"), "line 2 is not a socket's"),
        ("tcp", TCP + sock(b"00000000:00050"), "line 2 is not a socket's"),
        ("tcp", TCP + sock(b"0000000:0050"), "line 2 is not a socket's"),
        ("tcp", TCP + sock(b"00000000 0050"), "line 2 is not a socket's"),
        ("tcp", TCP + sock(ANY6 + b":0050"), "line 2 is not a socket's"),
        ("tcp6", TCP6 + sock6(b"00000000:0050"), "line 2 is not a socket's"),
        ("tcp", TCP + sock(b"00000000:0016", b"0a"), "line 2 is not a socket's"),
        ("tcp", TCP + sock(b"00000000:0016", b"A"), "line 2 is not a socket's"),
        ("tcp", TCP + sock(b"00000000:0016", b"00A"), "line 2 is not a socket's"),
        ("tcp", TCP + sock(b"00000000:0016", b"1G"), "line 2 is not a socket's"),
        (
            "tcp6",
            TCP6 + sock6(ANY6 + b":0016") + sock6(ANY6 + b":\xff050"),
            "line 3 is not a socket's",
        ),
        ("tcp", TCP + sock(b"00000000:0016")[:-1] + b"\x0c" + sock(LOWER), "line 3 is"),
    ],
)
def test_a_table_of_sockets_that_cannot_be_read_refuses_naming_no_text_of_it(
    family, table, wrong
):
    # Strict, and failing closed: a line of another form could be a
    # listener this cannot see. The whole refusal: nothing of the table.
    host = host_with()
    host.tables = {family: table}
    out = refused(host)
    assert out.startswith(
        "Could not tell what listens on ports 80 and 443 from the kernel's "
        f"table of {family} sockets: {wrong}"
    )
    assert out.endswith(". Nothing was changed.\n")
    assert len(out) < 160 and host.systemctl.calls.count(IS_ACTIVE[1:]) == 0


def test_a_table_of_exactly_the_limit_is_read_and_a_missing_ipv6_hides_no_ipv4():
    host = host_with()
    line = sock(b"00000000:01BB")
    host.tables = {"tcp": TCP + b" " * (FOUR_MIB - len(TCP + line)) + line}
    host.tables["tcp6"] = None
    assert len(host.tables["tcp"]) == 4194304
    assert "Something other than Sync listens on port 443 (" in refused(host)


# The portal's name (B-12, B-20, R-REF-10).

UNKNOWN = (
    "sync.example.org does not resolve from this host (getent ahosts ended "
    "with status 2, which it gives for a name that does not exist and for a "
    "resolver that failed alike). Nothing was changed. Check the name for a "
    "typo, point its DNS record at this machine, or check this machine's DNS "
    "settings (an entry for the name in /etc/hosts also passes this check); then "
    "run the installer again."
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
    "answer",
    [
        # Any well-formed address passes, and none is judged (B-20):
        # the host's own name by /etc/hosts, a link-local address with
        # its scope, the unspecified one; with or without a name.
        b"127.0.1.1       STREAM sync.example.org\n127.0.1.1       DGRAM  \n",
        b"::1             RAW    \n",
        b"fe80::1%2       STREAM x\n0.0.0.0 DGRAM\n",
        b"fe80::1%eth0 STREAM sync.example.org\n",
        b"2001:DB8::7 STREAM\n::ffff:203.0.113.8 RAW \n",
    ],
)
def test_any_well_formed_address_resolves_whatever_it_is(answer):
    host = host_with()
    host.getent.scripted["ahosts"] = [Outcome(0, answer)]
    passes(host)
    assert host.calls[-1].argv == RESOLVES


# The order (the spec's The installer), and the limits.


def test_the_checks_come_in_their_order():
    # The jobs before the account.
    host = host_with()
    host.systemctl.scripted["list-jobs"] = [Outcome(1)]
    host.getent.accounts = {"alice": (10001, 100)}
    assert "systemd has a job" in refused(host)
    assert host.getent.calls == []
    # And the account before the subordinate IDs, and those before the
    # ports.
    host.plant(paths.SUBUID, b"alice:10001:1\n", mode=0o644)
    assert "belongs to the account alice" in refused(host)
    host.getent.accounts, host.tables = {}, {"tcp": None}
    host.systemctl.scripted["list-jobs"] = []
    assert "of /etc/subuid (alice's) lends the uids 10001 to" in refused(host)


def test_every_limit_of_the_hosts_lookups_is_finite():
    # R-REF-14, B-30.
    host = host_with()
    passes(host)
    limits = [preflight.JOBS_WAIT, preflight.JOBS_POLL]
    limits += [value for call in host.calls for value in (call.limit, call.grace)]
    assert len(limits) == 18 and all(math.isfinite(v) and v > 0 for v in limits)
    assert preflight.JOBS_POLL + 2 * preflight.JOBS_GRACE < preflight.JOBS_WAIT == 60.0
