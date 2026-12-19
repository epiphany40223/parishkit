"""The installer's checks of the host's state, the release order and the
unfinished change, and the "nothing was changed" harness (tier L, task
7.1b), with its converse, ``acquired`` (task 7.2b).

``refused`` is the harness every test of an installer's refusal before
any change uses, here and in later tasks (R-REF-12): it runs the
installer against the fake host and fails unless the run ran nothing but
the allowed looks (``LOOKS``, ``HOST_LOOKS``), wrote nothing but the
install log and the lock files (B-9), said "nothing was changed", and
named the ways out exactly when it should (R-REF-13). Its own tests give
it refusals that did change something.

With it: the marks of an installation with ``state.json`` missing (B-5,
B-7, R-REF-2) and a first install's record beside them (B-6); the
one-offs' first look (R-LCK-12); the unfinished change and the release
order (R-REF-4, R-REF-5, B-8, B-23); ``--rollback``'s backup (R-REF-6's
checks, B-22); and the ways out while Sync is held (B-29).
"""

import errno
import json
import re
import signal
from functools import reduce
from pathlib import PurePosixPath

import pytest

from parishkit.sync.host import (
    backup,
    download,
    durable,
    oneoff,
    packages,
    paths,
    state,
    supervise,
)
from parishkit.sync.host import installer as tool
from parishkit.sync.host import release as release_json

from . import words
from .fakepodman import Container, Outcome
from .test_command import FIELDS, IMAGE, LEFT, LISTING
from .test_installer import (
    NEWER,
    REPO,
    ROLLBACK,
    another,
    free,
    installer_run,
    log_of,
    ready,
)

# The harness.

# The programs a refusal before any change may have run: Podman's
# lookups, unheld, each by its exact arguments (R-LCK-12's listing, and
# B-5's look for Sync's data volume).
LOOKS = (LISTING, ("volume", "exists", "parishkit-sync-data"))
# And the host's own lookups, each by its exact program and arguments
# (7.1c): systemd's jobs (R-PROC-20), the account's four entries and the
# listings of every account and every group (R-REF-14).
JOBS = (str(paths.SYSTEMCTL), "list-jobs", "--no-legend", "--no-pager")
ENTRIES = tuple(
    (str(paths.GETENT), database, key)
    for database in ("passwd", "group")
    for key in ("10001", "parishkit-sync")
)
LISTINGS = tuple((str(paths.GETENT), base) for base in ("passwd", "group"))
HOST_LOOKS = (JOBS, *ENTRIES, *LISTINGS)
# And, only when port 80 or 443 is taken, whether Sync's Caddy is active
# (7.1d).
IS_ACTIVE = (
    str(paths.SYSTEMCTL),
    *("is-active", "--quiet", "parishkit-sync-caddy.service"),
)
# And, only when state.json names this release and its images would
# leave their filesystem short, whether Podman has each image it names
# (7.1d2b): the fixtures' Sync image, and a Caddy image.
CADDY_IMAGE = "docker.io/library/caddy:2.8.4@sha256:" + "c" * 64
IMAGE_LOOKS = tuple(("image", "exists", image) for image in (IMAGE, CADDY_IMAGE))
ALLOWED = {(str(paths.PODMAN), *look) for look in (*LOOKS, *IMAGE_LOOKS)}
# And whether the portal's name resolves (7.1e1), for the names the
# tests give: the fixtures' installed one, and two others.
OTHERS = (("portal", "net"), ("other", "org"))
RESOLVES = (str(paths.GETENT), "ahosts", "sync.example.org")
ALLOWED |= {*HOST_LOOKS, IS_ACTIVE, RESOLVES}
ALLOWED |= {(*RESOLVES[:2], f"{name}.example.{top}") for name, top in OTHERS}
# What the disk check says of the database before its decision, whole.
DATABASE = "/var/lib/containers/storage/volumes/parishkit-sync-data/_data/sync.sqlite3"
DATABASE_SAID = re.compile(
    rf"The database (is [0-9]+ bytes \({re.escape(DATABASE)} with its -wal, if any\)|"
    rf"was not found at {re.escape(DATABASE)} \(counted 0\))\.\n"
)
# What the confirmation says before its question (7.1e2b), whole: a
# rollback's banner, if any, the run's kind and name, and the host's
# changes; each part only of the characters it can hold (a kind: words,
# releases, cut ones too; a name: a DNS name's).
KIND, NAME = r"[A-Za-z0-9 .,()-]+", r"[a-z0-9.-]+"
SUMMARY_SAID = re.compile(
    rf"(?:{tool.RULER}\n# ROLLBACK: going back from {KIND} to {KIND}\. (?:The "
    rf"database is replaced by the backup /|An earlier run already restored "
    rf"its backup, )[^\n]*\n{tool.RULER}\n)?"
    rf"Ready to {KIND}, (?:for the portal at {NAME}|moving the portal from "
    rf"{NAME} to {NAME})\.\n{re.escape(tool.HOST_CHANGES)}\n"
    rf"(?:{re.escape(tool.SWEEPS)}\n)?"
)
# Where it is said: first, or after a wait for systemd's jobs and the
# disk check's line of the database (group 1, kept).
SUMMARY_AT = re.compile(
    r"((?:Waiting up to 60 s for systemd to finish its jobs for Sync's "
    rf"units: [^\n]*\n)?(?:{DATABASE_SAID.pattern})?){SUMMARY_SAID.pattern}"
)


def unsummarised(out):
    """What a run said, without the confirmation's summary, which must
    be where it is said (``SUMMARY_AT``) if it is there at all."""
    at = SUMMARY_AT.match(out)
    # L7: a summary said anywhere else fails the harness.
    assert at or tool.HOST_CHANGES not in out, out
    return at.group(1) + out[at.end() :] if at else out


# The filesystem's primitives that only look, and those the install log
# and the lock files are made and written with, which are no change of
# the run's (B-9); any other is a change.
LOOKING = frozenset(
    words(
        "fs_open_dir fs_fstat fs_close fs_open_read_at fs_open_read fs_read "
        "fs_pread fs_lstat fs_list fs_list_dir fs_stat_at fs_statvfs fs_flock"
    )
)
LOG_AND_LOCKS = frozenset(words("fs_append_at fs_mkdir_plain_at fs_open_lock fs_write"))
UNCOUNTED = (paths.INSTALL_LOG, paths.INTENT_LOCK, paths.DEPLOYMENT_LOCK)
# How the ways out start while Sync is held (R-REF-13).
HELD_NOTE = f"Sync is held stopped ({paths.HOLD} exists) because a change of release"


# A command that downloads: never said (B-29).
DOWNLOADS = re.compile(r"\b(?:curl|wget)\s+(?:-\S|\S*://)")


def said_well(host, out, logged, held, logs=True):
    """Hold what any run the harnesses check said, a refusal's
    (``refused``) or one after a change (``acquired``): the install
    log's earlier lines (``logged``) still in place and each line said a
    whole line of it, after its timestamp (one only inside a longer
    logged line was not logged), unless the run ended before the log
    (``logs`` False); the ways out named exactly when Sync is ``held``
    (R-REF-13); no command that downloads an installer (B-29); and a
    rehearsal named in words, never as a release (R-REF-13's ways
    too)."""
    if logs:
        assert log_of(host).startswith(logged)
        lines = {line.partition(" ")[2] for line in log_of(host).splitlines()}
        assert {line for line in out.splitlines() if line.strip()} <= lines
    assert (HELD_NOTE in out) == held, out
    assert not DOWNLOADS.search(out), out
    for literal in ("from rehearsal", "to rehearsal", "rehearsal's installer"):
        assert literal not in out, out


def tree(host, shape=None, at=paths.ROOT):
    """The fake host's whole tree but the install log and the installer's
    lock files (``UNCOUNTED``), comparable: each file's owner, mode and
    content. The log's directory counts only for what else is in it: a
    run may make it, for the log alone."""
    shape = host.snapshot() if shape is None else shape
    if shape[0] == "file":
        return shape[:-1]  # without its number, which a new log file shifts
    if shape[0] != "dir":
        return shape
    inside = [
        (name, tree(host, child, at / name))
        for name, child in shape[-1]
        if at / name not in UNCOUNTED
    ]
    if at == paths.LOG_DIR.parent:
        made = (paths.LOG_DIR.name, (*shape[:1], 0o700, 0, 0, ()))
        inside = [entry for entry in inside if entry != made]
    return (*shape[:-1], tuple(inside))


def refused(
    host,
    *arguments,
    held=None,
    logs=True,
    supervisor=None,
    database=False,
    summary=False,
):
    """Run the installer on ``host`` (under ``supervisor``, if given),
    which must refuse before any change of its own (R-REF-12); return
    what it said: without the disk check's line of the database's size,
    said before the refusal and held to its exact form here, unless
    ``database`` (the disk check's own tests read it), and without the
    confirmation's summary, said before its question and held to its
    form and at its place (``unsummarised``), unless ``summary`` (the confirmation's own
    tests read it).

    The run must end with status 1, say "nothing was changed" (also to
    the install log), have run no program but the allowed lookups,
    unheld, used no filesystem primitive that changes anything but the
    log and the lock files, left every other file as it was (the log's
    directory included) and the log's earlier lines in place, and let
    its locks go. The ways out must be named if Sync is held, and not
    otherwise (R-REF-13); ``held`` says so for a refusal that names its
    own ways (B-29). A refusal before the log is opened (``logs`` False:
    the system's, B-17) must have only looked: no log line, no log
    directory, no lock file, no program.
    """
    held = state.held(host.durable()) if held is None else held
    before, operations, calls = tree(host), len(host.operations), len(host.calls)
    logged = (host.read(paths.INSTALL_LOG) or b"").decode()  # none yet, perhaps
    status, out, errors = installer_run(host, *arguments, supervisor=supervisor)
    assert (status, errors) == (1, "")
    assert "nothing was changed" in out.lower()
    said_well(host, out, logged, held, logs)
    for call in host.calls[calls:]:
        assert not call.locks, call.argv
        assert logs and tuple(oneoff.program(call)) in ALLOWED, call.argv
    used = {operation[0] for operation in host.operations[operations:]}
    may = LOOKING | LOG_AND_LOCKS if logs else LOOKING
    assert used <= may, sorted(used - may)
    assert tree(host) == before
    # Before any change, curl is named only as a package the run installs.
    assert "curl" not in out.replace(tool.HOST_CHANGES, "")
    assert free(host)
    # Nothing is left open: every descriptor a check opened is closed.
    assert not host._handles
    out = out if summary else unsummarised(out)
    said = DATABASE_SAID.match(out)
    return out[said.end() :] if said and not database else out


# What acquisition may run besides (7.2b): dpkg-query's look, unheld;
# apt-get's calls are held, each exactly as packages.apt_call writes it;
# and (7.2c2) curl's download of this release's release.json, unheld.
SHOW = (str(paths.DPKG_QUERY), *packages.SHOW, *packages.PACKAGES)
WORK, FETCHED = paths.WORK_DIR, paths.WORK_DIR / release_json.NAME
FETCH = download.call(
    paths.LAYOUT,
    release_json.NAME,
    release_json.url("1.2.3"),
    FETCHED,
    release_json.LIMIT,
    release_json.TOTAL,
).argv
# And the working directory's own primitives: made in /run, root's 0700,
# then release.json's and the directory's removal by their names, and
# those of what ``left`` names, an earlier run's leftover there.
WORKING = frozenset(words("fs_mkdir_at fs_unlink_at fs_rmdir_at"))
# And (7.2d2) cosign's download, unheld, into its temporary file, which
# is made 0755 root's in its directory (made 0755 if missing), flushed,
# renamed to cosign, or removed after a failed try; and only those.
LIB = paths.LIB_DIR
COSIGN_CALL = download.call(
    paths.LAYOUT,
    release_json.COSIGN,
    release_json.cosign_url("amd64"),
    LIB / ".cosign.0000000000000000.tmp",
    release_json.COSIGN_LIMIT,
    release_json.COSIGN_TOTAL,
).argv
COSIGNING = frozenset(words("fs_create fs_fsync fs_rename fs_mkdir fs_flush"))


def cosigns(path):
    """Whether ``path`` is a temporary file of cosign's in its directory."""
    path = PurePosixPath(path)
    return path.parent == LIB and durable.leftover_of(path.name) == "cosign"


def cosign_call(argv):
    """Whether ``argv`` is cosign's download, as ``download.call`` builds
    it, into a temporary file of cosign's."""
    at = argv.index("-o") + 1 if "-o" in argv else 0
    rest = (*argv[:at], *argv[at + 1 :])
    return (
        bool(at)
        and cosigns(argv[at])
        and rest == COSIGN_CALL[:at] + COSIGN_CALL[at + 1 :]
    )


def cosign_ops(done):
    """Hold the filesystem primitives of cosign's step to its paths."""
    for name, *args in done:
        if name == "fs_create":
            assert cosigns(args[0]) and args[1:] == [0o755, 0, 0], args
        elif name == "fs_rename":
            assert cosigns(args[0]) and args[1] == paths.COSIGN, args
        elif name == "fs_mkdir":
            assert args == [LIB, 0o755, 0, 0], args
        elif name == "fs_flush":
            assert args[0] in (LIB, LIB.parent), args


def acquired(
    host,
    *arguments,
    removed=(),
    installed=(),
    held=None,
    supervisor=None,
    status=1,
    database=False,
    summary=False,
    left=(),
    cosign=None,
):
    """Run the installer on ``host``, which must end after acquisition
    began, or after the sweep removed ``removed``, in that order (the
    converse of ``refused``, R-REF-12, 7.2-Q11); return what it said, without
    the confirmation's summary unless ``summary`` and, unless
    ``database``, the disk check's line of the database, as ``refused``
    returns it.

    Status ``status`` (1, or 128 plus a signal's number); never "nothing
    was changed", always that nothing of the portal's was; no program but
    the allowed lookups and dpkg-query's, unheld, and apt-get's calls,
    each held, of exactly ``packages.apt_call``'s shapes; dpkg's packages
    as they were, plus ``installed``; no filesystem primitive but those
    that only look, the log's and the locks', ``fs_unlink`` of exactly
    ``removed``, each right after its own ``lstat``, and the working
    directory's (7.2c2: made root's 0700 by its name, and only it,
    release.json and the names ``left`` removed, by name, through a
    descriptor); every other file as it was, with no working directory
    left (an earlier run's ``left`` there removed); each removal named in
    the log, and the first
    ``tool.NAMED`` said; what ``said_well`` holds every run to; the
    locks let go and nothing left open. cosign's step (7.2d2) may
    download it unheld and use the primitives ``cosign_ops`` allows; its
    directory may be made, and cosign's file is as it was, or ``cosign``
    (root's 0755) when given; no temporary file of it is left.
    """
    lib_absent = host.stat(LIB) is None
    held = state.held(host.durable()) if held is None else held
    opened = watched(host)
    before, operations, calls = tree(host), len(host.operations), len(host.calls)
    dpkg = host.apt.installed | dict.fromkeys(installed, packages.INSTALLED)
    logged = (host.read(paths.INSTALL_LOG) or b"").decode()  # none yet, perhaps
    ended, out, errors = installer_run(host, *arguments, supervisor=supervisor)
    assert (ended, errors) == (status, "")
    assert "nothing was changed" not in out.lower() and tool.PORTAL in out, out
    for call in host.calls[calls:]:
        argv = tuple(oneoff.program(call))
        if call.locks:
            assert argv[0] == str(paths.APT_GET) and packages.holds(argv), argv
        else:
            assert argv in ALLOWED | {SHOW, FETCH} or cosign_call(argv), argv
    assert host.apt.installed == dpkg
    done = host.operations[operations:]
    used = {operation[0] for operation in done}
    may = LOOKING | LOG_AND_LOCKS | WORKING | COSIGNING | {"fs_unlink"}
    assert used <= may, sorted(used)
    cosign_ops(done)
    made = {op[2:] for op in done if op[0] == "fs_mkdir_at"}
    assert made <= {(WORK.name, 0o700, 0, 0)}, made
    gone = {op[2] for op in done if op[0] in WORKING - {"fs_mkdir_at"}}
    assert gone <= {WORK.name, release_json.NAME, *left}, gone
    run = under_run(opened)
    assert all(op[1] in run for op in done if op[0] in WORKING), done
    # A failed try's temporary file of cosign's, removed by write_by (no
    # look first), is not the sweep's.
    unlinked = [
        (i, op[1])
        for i, op in enumerate(done)
        if op[0] == "fs_unlink"
        and not (cosigns(op[1]) and done[i - 1] != ("fs_lstat", op[1]))
    ]
    assert [path for _, path in unlinked] == list(removed)
    assert all(done[i - 1] == ("fs_lstat", path) for i, path in unlinked)
    expected = before
    dropped = [*removed, WORK] if left else removed
    for path in dropped:
        expected = without(expected, PurePosixPath(path).parts[1:])
    now = tree(host)
    if host.stat(LIB) is not None:
        assert not [name for name in host.names(LIB) if cosigns(LIB / name)]
    if cosign is not None:
        assert host.read(paths.COSIGN) == cosign
        assert host.stat(paths.COSIGN) == ("file", 0o755, 0, 0)
        expected, now = (without(s, paths.COSIGN.parts[1:]) for s in (expected, now))
    if lib_absent:
        assert host.stat(LIB) in (None, ("dir", 0o755, 0, 0))
        now = without(now, LIB.parts[1:])
    assert now == expected
    said_well(host, out, logged, held)
    lines = {line.partition(" ")[2] for line in log_of(host).splitlines()}
    for path in removed:
        assert f"Removed {path}, the leftover of an interrupted write." in lines
    assert all(str(path) in out for path in removed[: tool.NAMED])
    assert free(host) and not host._handles
    out = out if summary else unsummarised(out)
    said = DATABASE_SAID.match(out)
    return out[said.end() :] if said and not database else out


def watched(host):
    """Record each directory descriptor a run opens or makes on ``host``
    as ``(at, name, fd)``, in order (the fake never reuses one)."""
    seen = []
    for primitive in ("fs_open_dir", "fs_mkdir_at"):
        real = getattr(host, primitive)

        def watching(at, name, *rest, real=real):
            fd = real(at, name, *rest)
            seen.append((at, name, fd))
            return fd

        setattr(host, primitive, watching)
    return seen


def under_run(seen):
    """The descriptors of /run and of the directories opened or made
    below it, as ``watched`` recorded them."""
    roots = {fd for at, _, fd in seen if at is None}
    run = set()
    for at, name, fd in seen:
        if (at in roots and name == paths.WORK_DIR.parent.name) or at in run:
            run.add(fd)
    return run


def without(shape, parts):
    """``tree``'s ``shape`` of a directory less the file its path's
    ``parts`` (below that directory) name."""
    *head, inside = shape
    if len(parts) == 1:
        return (*head, tuple(entry for entry in inside if entry[0] != parts[0]))
    return (
        *head,
        tuple((n, without(c, parts[1:]) if n == parts[0] else c) for n, c in inside),
    )


def passes(host, *arguments):
    """Run the installer on ``host``, whose checks must all pass: it ends
    where the flow ends for now, after acquisition, which installs
    nothing on the default fake host. The confirmation is answered
    ``yes`` (after any answer the test scripted first), unless ``--yes``
    was given."""
    if "--yes" not in arguments:
        host.answers = [*host.answers, "yes"]
    assert acquired(host, *arguments).startswith(tool.NOT_YET)


def release(version):
    """``state.json``'s fields for the release ``version``."""
    return {**FIELDS, "release": f"sync-v{version}", "version": version}


def change(origin, to, **more):
    """An unfinished change's record from the release ``origin`` (None on
    a first install) to ``to``."""
    before = dict.fromkeys(("from_release", "from_version", "from_image"))
    if origin is not None:
        before = dict(zip(before, (f"sync-v{origin}", origin, NEWER), strict=True))
    return {
        **before,
        "to_release": f"sync-v{to}",
        "to_version": to,
        "to_image": IMAGE,
    } | more


BACKUP = PurePosixPath(ROLLBACK["rollback_backup"])
SQLITE = backup.HEADER + b"\0" * 84
UNIT = paths.QUADLET_DIR / "parishkit-sync.container"
VOLUME = paths.VOLUMES_DIR / "parishkit-sync-data"
REHEARSAL = {**release("1.2.3"), "release": "rehearsal"}
FROM_REHEARSAL = {**change("9.9.9", "1.3.0"), "from_release": "rehearsal"}
TO_REHEARSAL = {**change("1.1.0", "1.9.0"), "to_release": "rehearsal"}


def host_with(installed=FIELDS, record=None, held=False, podman=True, log_dir=True):
    """A fake host for the installer of 1.2.3: ``installed`` as its
    ``state.json`` (None for none), ``record`` as its unfinished change,
    held or not, with Podman installed or not, with the install log's
    directory or not, and a backup at ``BACKUP`` in a directory of
    root's alone. With no ``state.json``, the portal's name is typed
    at its terminal when asked for."""
    host = ready(record, log_dir)
    store = host.durable()
    if installed is None:
        store.remove(paths.STATE)
        # A first install asks for the portal's name (7.1e1): typed.
        host.answers = ["sync.example.org"]
    else:
        state.write_state(store, installed)
    if held:
        state.place_hold(store)
    if podman:
        host.plant(paths.PODMAN, mode=0o755)
    host.plant_dir(BACKUP.parent, mode=0o700)
    host.plant(BACKUP, SQLITE)
    return host


def changes(run):
    """The harness's own cases: what a refusal did before it refused."""
    store, host = run.store, run.host

    def append(path):
        """Append to the file at ``path``, as the log is appended to."""
        path = paths.ROOT / path
        at = reduce(host.fs_open_dir, path.parent.parts, None)
        host.fs_append_at(at, path.name, 0o600, 0, 0)

    return {
        "writes a file": lambda: state.place_hold(store),
        "writes and removes a file": lambda: (
            state.place_hold(store),
            state.lift_hold(store),
        ),
        "appends to another file than the log": lambda: append("/elsewhere"),
        "appends to another file beside the log": lambda: append(
            paths.LOG_DIR / "other"
        ),
        "rewrites the log": lambda: host.plant(
            paths.INSTALL_LOG, b"Another\nNothing was changed.\n"
        ),
        "makes a directory of the log's name elsewhere": lambda: host.fs_mkdir_plain_at(
            host.fs_open_dir(None, "/"), "parishkit-sync", 0o700
        ),
        "removes a one-off": lambda: run.plain_run(oneoff.removal(LEFT)),
        "looks holding the lock": lambda: run.held_run(
            oneoff._podman("looking", *LISTING)
        ),
        "says a line the log does not get": lambda: (
            run.say("One. Two."),
            run.terminal.write("Two.\n"),
        ),
        "nothing": lambda: None,
    }


@pytest.mark.parametrize(
    "did",
    [
        "writes a file",
        "writes and removes a file",
        "appends to another file than the log",
        "appends to another file beside the log",
        "rewrites the log",
        "makes a directory of the log's name elsewhere",
        "removes a one-off",
        "looks holding the lock",
        "says a line the log does not get",
        "nothing, but does not say so",
        "nothing, but names no way out while held",
        "nothing, but names a rehearsal as a release",
    ],
)
def test_the_harness_fails_a_refusal_that_is_not_one_before_any_change(
    monkeypatch, did
):
    host = host_with(held="held" in did)
    host.plant(paths.INSTALL_LOG, b"An earlier run's line.\n")
    said = "It refuses." if "say so" in did else "Nothing was changed."
    if "rehearsal" in did:
        said = f"The change to rehearsal did not finish. {said}"

    def go(self, options, version):
        """Take the locks, make the case's change, then refuse."""
        self.held = self.locks.for_installer()
        changes(self)[did.split(",")[0]]()
        raise tool.Refusal(said)

    monkeypatch.setattr(tool.Installer, "go", go)
    monkeypatch.setattr(tool.Installer, "note", lambda self, ending: "")
    with pytest.raises(AssertionError):
        refused(host)


def test_the_harness_passes_a_refusal_before_any_change(monkeypatch):
    def go(self, options, version):
        """Take the locks, run an allowed lookup, then refuse."""
        self.held = self.locks.for_installer()
        self.plain_run(oneoff._podman("looking", *LISTING))
        raise tool.Refusal("Nothing was changed.")

    monkeypatch.setattr(tool.Installer, "go", go)
    assert refused(host_with()) == "Nothing was changed.\n"
    # On a host with no log directory the run makes it, root's alone,
    # for the log alone: no change (B-9).
    host = host_with(log_dir=False)
    assert host.stat(paths.LOG_DIR) is None
    assert refused(host) == "Nothing was changed.\n"
    assert host.stat(paths.LOG_DIR) == ("dir", 0o700, 0, 0)
    assert host.names(paths.LOG_DIR) == [paths.INSTALL_LOG.name]


@pytest.mark.parametrize(
    ("line", "kept"),
    [
        (f"The database is 12 bytes ({DATABASE} with its -wal, if any).", False),
        (f"The database was not found at {DATABASE} (counted 0).", False),
        # Any other form is the refusal's own, and is compared with it.
        (
            f"The database is 1 bytes ({DATABASE[:-8]}!sqlite3 with its -wal, if any).",
            True,
        ),
        (f"The database was not found at {DATABASE} (counted 1).", True),
    ],
)
def test_the_harness_passes_over_the_databases_line_only_in_its_exact_form(
    monkeypatch, line, kept
):
    def go(self, options, version):
        """Take the locks, say the line, then refuse."""
        self.held = self.locks.for_installer()
        self.say(line)
        raise tool.Refusal("Nothing was changed.")

    monkeypatch.setattr(tool.Installer, "go", go)
    assert (refused(host_with()) != "Nothing was changed.\n") is kept
    assert refused(host_with(), database=True).startswith(line)


@pytest.mark.parametrize("wrong", ["mode", "uid", "gid", "another file in it"])
def test_the_harness_fails_a_log_directory_made_other_than_roots_alone(
    monkeypatch, wrong
):
    host = host_with(log_dir=False)

    def go(self, options, version):
        """Take the locks, spoil the log's directory, then refuse."""
        self.held = self.locks.for_installer()
        if wrong in ("mode", "uid", "gid"):
            # As if the run had made it so: 0750, or another's.
            setattr(host._lookup(paths.LOG_DIR), wrong, 0o750)
        else:
            changes(self)["appends to another file beside the log"]()
        raise tool.Refusal("Nothing was changed.")

    monkeypatch.setattr(tool.Installer, "go", go)
    with pytest.raises(AssertionError):
        refused(host)


# The host's state and the marks of an installation (R-REF-1 to 3).


def test_an_installed_host_is_looked_at_and_nothing_is_changed():
    host = host_with()
    passes(host)
    # state.json is there, so no mark is looked for: the one-offs alone,
    # then the host's own lookups, in their order.
    assert host.podman.calls == [LISTING]
    assert [call.argv for call in host.calls[1:]] == [
        *HOST_LOOKS,
        RESOLVES,
        JOBS,
        SHOW,
        FETCH,
    ]


@pytest.mark.parametrize("podman", [True, False])
def test_a_host_with_no_mark_of_an_installation_is_a_first_install(podman):
    host = host_with(None, podman=podman)
    host.plant_dir(paths.QUADLET_DIR)
    host.plant(paths.QUADLET_DIR / "other.container")
    passes(host)
    # Without Podman there is no volume or one-off of its to find (B-5).
    assert host.podman.calls == list(reversed(LOOKS) if podman else ())


OLD_UNIT = paths.QUADLET_DIR / "parishkit-sync-old.network"
# A quadlet directory that cannot be listed (a link, a file) counts as a
# mark for ``state`` (B-7, test_state.py), but the installer's check of
# its own directories refuses it first (B-18, test_installer_preflight).
MARKS = ["unit", "another release's unit", "volume directory", "volume"]


def mark(host, which):
    """Plant one mark of an installation; return how a refusal names it."""
    if which == "volume directory":
        host.plant_dir(VOLUME)
        return f"({VOLUME})"
    if which == "volume":
        host.podman.volumes.add("parishkit-sync-data")
        return "(the volume parishkit-sync-data)"
    unit = UNIT if which == "unit" else OLD_UNIT
    host.plant(unit)
    return f"({unit})"


@pytest.mark.parametrize("which", MARKS)
@pytest.mark.parametrize("held", [False, True])
def test_a_lost_state_json_beside_any_mark_is_refused(which, held):
    # R-REF-2, B-5, B-7: never taken for a first install; a held host
    # says to ask for help. Either names its own ways (B-29).
    host = host_with(None, held=held)
    named = mark(host, which)
    if which != "volume":
        # A mark that is a path settles it: Podman is not asked, so its
        # failure cannot stand in for R-REF-2's refusal.
        host.podman.scripted["volume"] = [Outcome(125)]
    out = refused(host, held=False)
    asked = LOOKS[1:] if which == "volume" and not held else ()
    assert tuple(tuple(call.argv[1:]) for call in host.calls) == asked
    if held:
        assert out.endswith(f"Stop here and ask for help: {state.HELP}\n")
    else:
        assert f"{paths.STATE} is missing, but this host holds" in out
        assert named in out and "Put back the copy" in out


def test_the_volumes_directory_marks_an_installation_without_podman():
    host = host_with(None, podman=False)
    mark(host, "volume directory")
    assert str(VOLUME) in refused(host)
    assert host.calls == []


@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (Outcome(125, b"Error: boom"), "podman exited with status 125: Error: boom"),
        (Outcome(timed_out=True), "it did not finish within its limit"),
    ],
)
@pytest.mark.parametrize("command", ["volume", "ps"])
def test_a_lookup_that_fails_refuses(command, outcome, said):
    # R-REF-10: no answer is never "absent" (B-5's volume, R-LCK-12's
    # listing).
    host = host_with(None)
    host.podman.scripted[command] = [outcome]
    what = {
        "volume": "Could not tell whether the volume parishkit-sync-data exists",
        "ps": "Could not list the one-off containers",
    }
    out = refused(host)
    assert out.startswith(f"{what[command]} ({said})")
    assert out.endswith("Nothing was changed.\n")


def test_a_held_first_installs_record_beside_units_and_the_volume_is_a_first_install():
    # B-6: on a first install the record and the hold come before any
    # unit or the volume, so an interrupted one is held, and is that
    # installer's to run again.
    host = host_with(None, change(None, "1.2.3"), held=True)
    for which in MARKS[:1] + MARKS[2:]:
        mark(host, which)
    # Podman is not asked for the volume: its answer could change
    # nothing, and its failure must not stop that installer.
    host.podman.scripted["volume"] = [Outcome(125)]
    passes(host)
    assert host.podman.calls == [LISTING]
    # But not beside what a first install never makes (R-REF-2).
    host.plant(paths.SNAPSHOT, SQLITE)
    assert "is missing" in refused(host, held=False)


@pytest.mark.parametrize("which", MARKS)
def test_a_first_installs_record_not_held_beside_any_mark_is_refused(which):
    # B-6: the hold is lifted only once state.json names the release, so
    # this first install finished (it was cut before its record went):
    # the database is live, and state.json was lost since (R-REF-2).
    host = host_with(None, change(None, "1.2.3"))
    named = mark(host, which)
    if which != "volume":
        host.podman.scripted["volume"] = [Outcome(125)]
    out = refused(host)
    assert f"{paths.STATE} is missing, but this host holds" in out
    # The mark alone is named: the record and nothing else.
    assert f"of Sync {named}, so this is not a first install" in out
    assert out.endswith("backups (root's, mode 0600), then run this again.\n")
    # Podman is asked here, as with no record, unless a path settled it.
    asked = LOOKS[1:] if which == "volume" else ()
    assert tuple(tuple(call.argv[1:]) for call in host.calls) == asked


def test_a_first_installs_record_alone_not_held_is_a_first_install():
    # One cut between its record and its hold: nothing was made yet, as
    # Podman, asked, confirms.
    host = host_with(None, change(None, "1.2.3"))
    passes(host)
    assert host.podman.calls == list(reversed(LOOKS))
    # A lookup that fails refuses here too (R-REF-10).
    host.podman.scripted["volume"] = [Outcome(125)]
    assert refused(host).startswith("Could not tell whether the volume")


@pytest.mark.parametrize("rollback", [False, True])
def test_a_first_installs_record_that_names_a_rollback_is_damaged(rollback):
    # No run could finish it or go back from it, so it is refused as a
    # damaged record is (R-REF-3), never by two refusals that each name
    # the other's run.
    record = change(None, "1.2.3", rollback_backup=str(BACKUP))
    host = host_with(None, change(None, "1.2.3"), held=True)
    # Planted: ``state.write_record`` would not write it.
    host.plant(paths.CHANGING, json.dumps(record).encode() + b"\n")
    out = refused(host, *(ROLLBACK_ARG if rollback else ()), held=False)
    assert f"{paths.CHANGING} cannot be used" in out
    assert "it is a first install's, yet names a rollback" in out
    assert "installer again" not in out and "None" not in out


@pytest.mark.parametrize("record", [b"{", None])
def test_a_record_that_settles_it_is_refused_without_asking_podman(record):
    # A damaged record, or one that is no first install's (R-REF-2).
    host = host_with(None, change("1.1.0", "1.2.3"))
    if record:
        host.plant(paths.CHANGING, record)
    mark(host, "volume")
    out = refused(host)
    assert f"{paths.CHANGING} cannot be used" in out or f"({paths.CHANGING})" in out
    assert host.calls == []


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("path", [paths.STATE, paths.CHANGING])
def test_a_damaged_state_file_is_refused_in_the_host_commands_words(path, held):
    # R-REF-1, R-REF-3: state's own words, which name their own ways
    # (B-29), so the held note is not added.
    host = host_with(record=change("1.1.0", "1.2.3"), held=held)
    host.plant(path, b"{")
    read = state.read_state if path == paths.STATE else state.read_record
    with pytest.raises(state.Refused) as raised:
        read(host.durable())
    assert refused(host, held=False) == f"{raised.value}\n"


@pytest.mark.parametrize("digits", [10, 4301])
@pytest.mark.parametrize("path", [paths.STATE, paths.CHANGING])
def test_a_release_with_more_digits_than_a_version_holds_is_refused(path, digits):
    # In state's own words, never numbers()'s int() failing mid-run.
    host = host_with(record=change("1.1.0", "1.2.3"), held=True)
    version = f"1.{'9' * digits}.0"
    fields = {"release": f"sync-v{version}", "version": version}
    if path == paths.CHANGING:
        fields = {"to_release": f"sync-v{version}", "to_version": version}
        fields = change("1.1.0", "1.2.3") | fields
    else:
        fields = release("1.2.3") | fields
    host.plant(path, json.dumps(fields).encode() + b"\n")
    read = state.read_state if path == paths.STATE else state.read_record
    with pytest.raises(state.Refused) as raised:
        read(host.durable())
    assert "release is not valid" in str(raised.value)
    assert refused(host, held=False) == f"{raised.value}\n"


# The one-offs' first look (R-LCK-12).


def test_a_one_off_that_exists_refuses_naming_its_removal():
    host = host_with()
    other = "parishkit-sync-run-9-00000000000000aa"
    host.podman.containers[LEFT] = Container(IMAGE)
    host.podman.containers[other] = Container(IMAGE, running=False)
    out = refused(host)
    assert out.startswith(f"One-off containers of Sync's still exist ({LEFT}, {other})")
    assert out.endswith(
        f"sudo podman rm --force {LEFT}; sudo podman rm --force {other}\n"
    )
    assert set(host.podman.containers) == {LEFT, other}


@pytest.mark.parametrize("pid", ["999999", "1000000", "4194304", "10000000"])
def test_a_one_off_is_named_whole_whatever_its_process_id(pid):
    # R-LCK-12's exact name: with a seven-digit process ID it is as long
    # as a setup code, and must not be scrubbed, on the terminal or in
    # the log (the harness asks the log for the same words).
    name = f"parishkit-sync-run-{pid}-00000000000000aa"
    host = host_with()
    host.podman.containers[name] = Container(IMAGE)
    out = refused(host)
    assert f"({name})" in out and out.endswith(f"sudo podman rm --force {name}\n")


# The unfinished change and the release order (R-REF-4, R-REF-5).

PAGE = "https://github.com/epiphany40223/parishkit/releases/tag/sync-v"


def installer_of(version, options=""):
    """How a message names a release's installer: its file and its
    release's page, written out, not built by the code."""
    return f"parishkit-sync-install-{version}.pyz{options} ({PAGE}{version})"


def test_a_release_page_is_named_by_the_tag_the_release_tools_give_it():
    # One definition of the tag (tools/release_tags.py, which the release
    # workflow's tags follow): a change of it cannot leave a refusal
    # naming a page that does not exist.
    tags = (REPO / "tools" / "release_tags.py").read_text(encoding="utf-8")
    (prefix,) = re.findall(r'^SYNC_TAG_PREFIX = "(.+)"$', tags, re.MULTILINE)
    assert prefix == state.TAG
    assert state.RELEASE.fullmatch(f"{prefix}1.2.3").group(1) == "1.2.3"
    assert tool.RELEASE_PAGE.endswith("/parishkit/releases/tag/")
    named = tool.installer_of(f"{prefix}1.2.3")
    assert (
        named == f"parishkit-sync-install-1.2.3.pyz ({tool.RELEASE_PAGE}{prefix}1.2.3)"
    )
    assert named == installer_of("1.2.3")


AGAIN = f" --rollback {BACKUP}"
ROLLBACK_ARG = ("--rollback", str(BACKUP))
RESTORED = {**ROLLBACK, "restored": True}
REHEARSAL_TO_THIS = {
    **FROM_REHEARSAL,
    "to_release": "sync-v1.2.3",
    "to_version": "1.2.3",
}
OLDER = "sync-v1.2.3 is older than the installed sync-v{}, and its code"
NOT_OLDER = "--rollback goes back to a release older than the installed sync-v{}"
NEITHER = "sync-v1.2.3 is not the release it came from ({}), and sync-v1.2.3 is not"
TO_A_REHEARSAL = (
    "unfinished: sync-v1.2.3 is not the release it came from (sync-v1.1.0), and "
    "a rehearsal, which it goes to, is never compared with a release. Nothing"
)
FROM_A_REHEARSAL = (
    "unfinished: it came from a rehearsal, and sync-v1.2.3 is not older than "
    "sync-v1.2.3. Nothing was changed."
)
PLAIN = "Run the installer without --rollback.\n"
SNAPSHOT_BACK = installer_of("1.2.3", f" --rollback {paths.SNAPSHOT}")
OTHERS_CHANGE = (
    f"run sync-v1.3.0's installer again: {installer_of('1.3.0')}. To go back "
    "to sync-v1.2.3 instead, restore the snapshot taken before it began: "
    f"{SNAPSHOT_BACK}.\n"
)
OTHERS_FIRST = (
    "The first install of sync-v1.3.0 has not finished",
    f"run sync-v1.3.0's installer again: {installer_of('1.3.0')}.\n",
)
NOT_RESTORED = (
    f"Going back from sync-v1.3.0 to sync-v1.2.3 (restoring {BACKUP}) has not finished",
    f"installer again: {installer_of('1.2.3', AGAIN)}. To go back to sync-v1.3.0",
)
FROM_ONE = (
    "The change from a rehearsal to sync-v1.3.0 has not finished",
    tool.NO_REHEARSAL,
)
TO_ONE = (
    "The change from sync-v1.1.0 to a rehearsal has not finished",
    "To finish it, run the rehearsal's own installer again. To go back to",
)
FORWARD = (
    f"run sync-v1.2.3's installer again: {installer_of('1.2.3')}. To go back to "
    f"sync-v1.1.0: {installer_of('1.1.0', ' --rollback BACKUP')}.\n"
)
NO_FIRST = (
    "the unfinished change is the first install (of sync-v1.2.3), so there is "
    "nothing to go back to. Nothing was changed. Without --rollback, run "
    f"sync-v1.2.3's installer again: {installer_of('1.2.3')}.\n"
)
CASES = {}


def case(name, installed, record, rollback, *said):
    """Add a case for the installer of 1.2.3: the host's ``state.json`` (a
    version, a rehearsal's fields or None), its record (None, a change's
    two versions, or its fields), whether ``--rollback`` is given, and
    what the refusal says (nothing: the run goes on)."""
    if isinstance(installed, str):
        installed = release(installed)
    if isinstance(record, tuple):
        record = change(*record)
    CASES[name] = (installed, record, rollback, said)


# No change unfinished: the release order (R-REF-5).
case("a run again", "1.2.3", None, False)
case("an upgrade", "1.1.0", None, False)
case("a downgrade", "1.3.0", None, False, OLDER.format("1.3.0"), "--rollback BACKUP")
case("a downgrade, by numbers", "1.10.0", None, False, f"{installer_of('1.10.0')}.\n")
case("over a rehearsal", REHEARSAL, None, False)
case("a rollback", "1.3.0", None, True)
case("a rollback, by numbers", "1.10.0", None, True)
case("a rollback to the installed", "1.2.3", None, True, NOT_OLDER.format("1.2.3"))
case("a rollback to a newer", "1.2.1", None, True, NOT_OLDER.format("1.2.1"), PLAIN)
case("a rollback over a rehearsal", REHEARSAL, None, True, "here is a rehearsal", PLAIN)
case("a rollback with none installed", None, None, True, "but no release is installed")
# A change unfinished, no --rollback: only its own run (R-REF-4, B-8).
case("finishing a first install", None, (None, "1.2.3"), False)
case("finishing an upgrade", "1.1.0", ("1.1.0", "1.2.3"), False)
case("a rollback restored, finished without --rollback", "1.3.0", RESTORED, False)
case(
    "an unrestored rollback, without it",
    "1.3.0",
    ROLLBACK,
    False,
    *NOT_RESTORED,
)
case("another release's change", "1.2.3", ("1.2.3", "1.3.0"), False, OTHERS_CHANGE)
case("another's first install", None, (None, "1.3.0"), False, *OTHERS_FIRST)
case("a change from a rehearsal", REHEARSAL, FROM_REHEARSAL, False, *FROM_ONE)
case("a change to a rehearsal", "1.1.0", TO_REHEARSAL, False, *TO_ONE)
# A change unfinished, with --rollback (B-23).
case("finishing a rollback", "1.3.0", ROLLBACK, True)
case("finishing a restored rollback with --rollback", "1.3.0", RESTORED, True)
case("back to where the change came from", "1.2.3", ("1.2.3", "1.3.0"), True)
case("back to older than where the change goes", "1.2.5", ("1.2.5", "1.10.0"), True)
case("back from a change that came from a rehearsal", REHEARSAL, FROM_REHEARSAL, True)
case("to a forward change's own release", "1.1.0", ("1.1.0", "1.2.3"), True, FORWARD)
case(
    "to newer than the change goes",
    "1.0.0",
    ("1.0.0", "1.2.1"),
    True,
    NEITHER.format("sync-v1.0.0"),
)
case("to a change to a rehearsal", "1.1.0", TO_REHEARSAL, True, TO_A_REHEARSAL)
case("past a change from one", REHEARSAL, REHEARSAL_TO_THIS, True, FROM_A_REHEARSAL)
case("after a first install's change", None, (None, "1.2.3"), True, NO_FIRST)


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("name", CASES)
def test_only_the_run_a_change_or_the_release_order_allows_goes_on(name, held):
    installed, record, rollback, said = CASES[name]
    host = host_with(installed, record, held=held)
    arguments = ROLLBACK_ARG if rollback else ()
    if held and installed is None and record is None:
        # state.json lost: refused before this, in its own words.
        assert refused(host, *arguments, held=False).endswith(f"{state.HELP}\n")
        return
    if not said:
        passes(host, *arguments)
        return
    out = refused(host, *arguments)
    for part in said:
        # While held, the ways out follow the refusal's own words.
        assert (part.rstrip("\n") if held else part) in out, out
    # A rehearsal is never named as a release to go back to or be older than.
    assert "than rehearsal" not in out and "(rehearsal)" not in out


def test_a_rollback_not_restored_may_be_finished_with_another_backup():
    # B-8, as the bash reference: ``restored`` unset means the restore
    # may be partial, and a whole restore over it is safe, whichever
    # backup it is of. (7.6 adds the kept copy's same-content check.)
    host = host_with(release("1.3.0"), ROLLBACK)
    other = BACKUP.with_name("another.sqlite3")
    host.plant(other, SQLITE)
    passes(host, "--rollback", str(other))
    # Without --rollback it is refused, naming the recorded backup.
    assert f"pyz --rollback {BACKUP} (" in refused(host)


# A recorded backup whose path a message cannot give exactly: longer
# than ``output.shown`` shows, with a part shaped like a setup code, or
# with a character it escapes.
LONG = f"{BACKUP.parent}/{'d' * 207}.sqlite3"
CODED = f"{BACKUP.parent}/before_the_upgrade_to_one_point_three_ver_1"
ESCAPED = f"{BACKUP.parent}/sync\\before.sqlite3"
# A path a message gives after --rollback, quoted or not.
GIVEN = re.compile(r"--rollback (['/]\S*)")


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("path", [LONG, CODED, ESCAPED])
@pytest.mark.parametrize("version", ["1.2.3", "1.1.0"])
def test_a_recorded_backup_no_message_can_show_is_never_given_altered(
    path, held, version
):
    # R-REF-13, B-8: the way out must work for every path --rollback
    # takes, so one the message would cut or scrub is not given at all:
    # by the unfinished change's refusal, by --rollback's during it (the
    # rollback to 1.1.0, which this release may not finish), or by the
    # ways out while held.
    assert len(LONG) == 243 and len(PurePosixPath(CODED).name) == 43
    to = {"to_release": f"sync-v{version}", "to_version": version}
    record = {**ROLLBACK, **to, "rollback_backup": path}
    host = host_with(release("1.3.0"), record, held=held)
    host.plant(PurePosixPath(path), SQLITE)
    # --rollback takes that very path.
    assert tool.rollback_file(host.durable(), path)[0] == PurePosixPath(path)
    # This release's own rollback is confirmed, twice (below too).
    host.answers = ["yes", "yes"]
    # This release's own rollback goes on, past acquisition's start.
    goes = acquired if version == "1.2.3" else refused
    outs = [refused(host), goes(host, "--rollback", path)]
    assert outs[0].startswith(
        f"Going back from sync-v1.3.0 to sync-v{version} (restoring the "
        "backup its record names) has not finished"
    )
    # With it, this release's own rollback goes on; another's refuses.
    assert outs[1].startswith(tool.NOT_YET) == (version == "1.2.3")
    where = (
        f"{installer_of(version, ' --rollback RECORDED_BACKUP')}, "
        "RECORDED_BACKUP being the backup's path, which is too long or too "
        f"like a setup code to give here: {paths.CHANGING} holds it as "
        "rollback_backup"
    )
    for out in outs:
        # Once by the refusal, if it is one, and once by the ways out.
        assert out.count(where) == (tool.NOT_YET not in out) + held
        assert out.count("RECORDED_BACKUP") == 2 * out.count(where)
        # The one path given is the snapshot's; none is cut or scrubbed.
        assert set(GIVEN.findall(out)) <= {str(paths.SNAPSHOT)}
        assert path[:60] not in out and "sync\\" not in out
        assert "characters)" not in out and "setup code removed" not in out
    # Once restored, the change needs no backup, and none is spoken of.
    state.write_record(host.durable(), {**record, "restored": True})
    out = goes(host, "--rollback", path) if version == "1.2.3" else refused(host)
    assert "RECORDED_BACKUP" not in out and "--rollback '" not in out


def test_a_recorded_backup_of_two_hundred_characters_is_given_whole():
    # The longest path a message shows as it is.
    path = f"{BACKUP.parent}/{'d' * 164}.sqlite3"
    host = host_with(release("1.3.0"), {**ROLLBACK, "rollback_backup": path})
    assert len(path) == 200
    out = refused(host)
    assert f"(restoring {path}) has not finished" in out
    assert f"pyz --rollback {path} (" in out and "RECORDED_BACKUP" not in out


# --rollback's backup (R-REF-6's checks, B-22).


def test_a_backup_in_a_directory_of_roots_is_taken_with_its_size(monkeypatch):
    host = host_with(release("1.3.0"))
    seen = []
    monkeypatch.setattr(
        tool.Installer,
        "note",
        lambda self, ending: seen.append(self.rollback_backup) or "",
    )
    passes(host, *ROLLBACK_ARG)
    assert seen == [(BACKUP, 100)]
    # The snapshot itself is such a file (Sync's state directory is root's).
    host.plant(paths.SNAPSHOT, SQLITE + b"more")
    assert tool.rollback_file(host.durable(), str(paths.SNAPSHOT))[1] == 104
    # Without --rollback there is none, and the file is not looked at.
    host = host_with()
    passes(host)
    assert seen[-1] is None


DIR = str(BACKUP.parent)
FORM = "--rollback takes the backup's absolute, plain path"
NOT_SQLITE = "is not an SQLite database, so it is no backup of Sync's database"
UNTRUSTED = "is not in a directory only root can change: "
COPY = (
    "Make root's own copy of the backup in a directory of root's alone (for "
    "example: sudo install -d -m 0700 /var/backups/parishkit-sync && sudo "
    "install -m 0600 -o root -g root BACKUP /var/backups/parishkit-sync) and "
    "give --rollback that copy.\n"
)
# Each case: the path given, and what the refusal says of it.
BAD_FILES = {
    "relative": ("backups/sync.sqlite3", FORM),
    "relative, of the name alone": (BACKUP.name, FORM),
    "with ..": (f"{DIR}/../parishkit-sync/{BACKUP.name}", FORM),
    "with .": (f"{DIR}/./{BACKUP.name}", FORM),
    "with an empty part": (f"{DIR}//{BACKUP.name}", FORM),
    "with two slashes first": (f"/{BACKUP}", FORM),
    "with a slash last": (f"{BACKUP}/", FORM),
    "the root": ("/", FORM),
    "with a control character": (f"{BACKUP}\n", FORM),
    "too long": ("/" + "a" * tool.PATH_LIMIT, FORM),
    "as long as a path may be": ("/" + "a" * (tool.PATH_LIMIT - 1), "does not exist"),
    "missing": (f"{BACKUP}.gone", "does not exist: it must be a plain file"),
    "a link": (f"{DIR}/link", "is a link, which is never followed"),
    "a directory": (DIR, "is not a regular file"),
    "a fifo": (f"{DIR}/fifo", "is not a regular file"),
    "empty": (f"{DIR}/empty", "is empty, so it is no backup of Sync's database"),
    "not SQLite": (f"{DIR}/text", NOT_SQLITE),
    "cut short": (f"{DIR}/short", NOT_SQLITE),
    "another user's": (f"{DIR}/anns", "is user 1000's with mode 0600: it must"),
    "others may write": (f"{DIR}/shared", "is user 0's with mode 0666: it must"),
    "its group may write": (f"{DIR}/groups", "is user 0's with mode 0620: it must"),
    "others write its directory": (
        "/srv/shared/sync.sqlite3",
        f"{UNTRUSTED}/srv/shared is writable by others than root (mode 0770)",
    ),
    "another user's directory": (
        "/home/ann/sync.sqlite3",
        f"{UNTRUSTED}/home/ann belongs to user 1000, not root",
    ),
    "through a link": ("/srv/link/sync.sqlite3", f"{UNTRUSTED}/srv/link is a link"),
}


@pytest.mark.parametrize("name", BAD_FILES)
def test_a_backup_that_is_not_a_plain_trusted_sqlite_file_is_refused(name):
    given, said = BAD_FILES[name]
    host = host_with(release("1.3.0"))
    host.plant_link(BACKUP.with_name("link"), str(BACKUP))
    host.plant_fifo(BACKUP.with_name("fifo"))
    host.plant(BACKUP.with_name("empty"))
    host.plant(BACKUP.with_name("text"), b"not a database, but as long as one")
    host.plant(BACKUP.with_name("short"), backup.HEADER[:-1])
    host.plant(BACKUP.with_name("anns"), SQLITE, uid=1000)
    host.plant(BACKUP.with_name("shared"), SQLITE, mode=0o666)
    host.plant(BACKUP.with_name("groups"), SQLITE, mode=0o620)
    host.plant_dir("/srv")
    host.plant_dir("/home")
    host.plant_dir("/srv/shared", mode=0o770)
    host.plant("/srv/shared/sync.sqlite3", SQLITE)
    host.plant_dir("/home/ann", uid=1000)
    host.plant("/home/ann/sync.sqlite3", SQLITE)
    host.plant_link("/srv/link", DIR)
    out = refused(host, f"--rollback={given}")
    assert out.startswith("--rollback") and said in out, out
    assert out.endswith(COPY) == (UNTRUSTED in said or "with mode" in said)


def test_a_backup_is_checked_only_once_the_rollback_itself_is_allowed():
    out = refused(host_with(), "--rollback", "relative")
    assert out.startswith(NOT_OLDER.format("1.2.3"))


# The ways out while Sync is held (R-REF-13, B-29): written out, not
# built by the code.

HELD = (
    "Sync is held stopped (/var/lib/parishkit-sync/hold exists) because a "
    "change of release did not finish, and stays stopped, also across a "
    "reboot, until the change is finished or rolled back"
)
CHECK = (
    " Before running an installer, check its file against its release's "
    "SHA256SUMS, as the install guide says.\n"
)
THIS = f"parishkit-sync-install-1.2.3.pyz{{}} ({PAGE}1.2.3)"
AGAIN_THIS = f": run sync-v1.2.3's installer again, {THIS}"
BACK = (
    ", or go back to sync-v{0} with a backup of the database taken while it "
    "ran (the snapshot taken before the change, "
    "/var/lib/parishkit-sync/snapshot.sqlite3, is one): "
    f"parishkit-sync-install-{{0}}.pyz --rollback BACKUP ({PAGE}{{0}})."
)
THIS_TO_REHEARSAL = {**TO_REHEARSAL, "from_release": "sync-v1.2.3"} | {
    "from_version": "1.2.3"
}
EITHER = (
    ". The database was not changed yet: run the installer of either release "
    f"again, {THIS.format('')} or {installer_of('1.1.0')}."
)
# Each case: state.json's version (or fields), the record, the run's
# arguments, and the ways out its refusal ends with.
WAYS = {
    "an upgrade's record": (
        *("1.1.0", change("1.1.0", "1.2.3"), ()),
        AGAIN_THIS.format("") + BACK.format("1.1.0"),
    ),
    "a rollback's record, not restored": (
        *("1.3.0", ROLLBACK, ROLLBACK_ARG),
        AGAIN_THIS.format(AGAIN) + BACK.format("1.3.0"),
    ),
    "a rollback's record, restored": (
        *("1.3.0", RESTORED, ()),
        AGAIN_THIS.format("") + BACK.format("1.3.0"),
    ),
    "a first install's record": (None, change(None, "1.2.3"), (), AGAIN_THIS + "."),
    "a record from a rehearsal": (
        *(REHEARSAL, FROM_REHEARSAL, ROLLBACK_ARG),
        f": run sync-v1.3.0's installer again, {installer_of('1.3.0')}. "
        f"{tool.NO_REHEARSAL}",
    ),
    "a record to a rehearsal": (
        *("1.2.3", THIS_TO_REHEARSAL, ROLLBACK_ARG),
        ": run the rehearsal's own installer again" + BACK.format("1.2.3"),
    ),
    "a rollback's record to a rehearsal": (
        *("1.2.3", {**THIS_TO_REHEARSAL, "rollback_backup": str(BACKUP)}, ROLLBACK_ARG),
        f": run the rehearsal's own installer again, with{AGAIN}"
        + BACK.format("1.2.3"),
    ),
    "no record, a rehearsal installed": (
        *(REHEARSAL, None, ()),
        EITHER.replace(installer_of("1.1.0"), "the rehearsal's own installer"),
    ),
    "no record, this release installed": (
        *("1.2.3", None, ()),
        f": run this installer again, {THIS}.",
    ),
    "no record, another release installed": ("1.1.0", None, (), EITHER),
}


@pytest.mark.parametrize("name", WAYS)
def test_while_held_a_refusal_ends_with_the_ways_out_of_the_change(name):
    installed, record, arguments, ways = WAYS[name]
    if isinstance(installed, str):
        installed = release(installed)
    host = host_with(installed, record, held=True)
    host.answers.append("yes")
    out = acquired(host, *arguments)
    assert out == f"{tool.NOT_YET} {HELD}{ways.format('')}{CHECK}"


def test_held_with_nothing_to_say_which_release_the_way_out_is_to_ask():
    # A run refuses these hosts in state's own words first, so the note
    # is asked for directly: it never raises, whatever is there.
    host = host_with(None, held=True)
    assert tool.ways_out(host.durable(), "sync-v1.2.3") == (
        f"{HELD}. Neither {paths.STATE} nor {paths.CHANGING} is there to say "
        f"which release the database is: stop here and ask for help: {state.HELP}"
    )
    host.plant(paths.CHANGING, b"{")
    assert tool.ways_out(host.durable(), "sync-v1.2.3") == (
        f"{HELD}. {paths.STATE} or {paths.CHANGING} cannot be read: run the "
        "installer again, which names the ways out."
    )


def test_held_the_older_installer_is_named_with_the_rollback_it_needs():
    # L1: the note and the release order agree. With a newer release
    # installed and no record, this installer goes on only with --rollback.
    host = host_with(release("1.3.0"), held=True)
    out = refused(host)
    assert out.startswith(OLDER.format("1.3.0"))
    assert f"either release again, {THIS.format(' --rollback BACKUP')} or " in out
    passes(host, *ROLLBACK_ARG)


def test_held_a_state_refusal_that_names_no_ways_gets_the_note(monkeypatch):
    # L3: only state.OwnWays is left without it.
    def refuse(self):
        raise state.Refused("The hold is a directory. Nothing was changed.")

    monkeypatch.setattr(tool.Installer, "check_one_offs", refuse)
    assert HELD_NOTE in refused(host_with(held=True))
    # The one there is now: a directory at the hold's name.
    host = host_with()
    host.plant_dir(paths.HOLD)
    with pytest.raises(state.Refused) as raised:
        state.lift_hold(host.durable())
    assert type(raised.value) is state.Refused


@pytest.mark.parametrize(
    ("ending", "said"),
    [
        (supervise.Interrupted(signal.SIGINT), "Stopped by signal 2; cleaning up. "),
        (
            OSError(errno.ENOENT, "No such file"),
            "Stopped: listing the one-off containers failed ([Errno 2] No such file). ",
        ),
        (supervise.Unfinished("left"), f"{tool.ONLY_LOOKED} "),
        (supervise.Unwatched("left"), f"{tool.ONLY_LOOKED} "),
    ],
)
def test_while_held_every_failure_names_the_ways_out_not_only_a_refusal(ending, said):
    host = host_with(held=True)
    host.podman.scripted["ps"] = [Outcome(raises=ending)]
    _, out, _ = installer_run(host)
    ways = f": run this installer again, {THIS.format('')}."
    assert out == f"{said}{HELD}{ways}{CHECK}"
    # Not held, the same failure says only itself.
    host = host_with()
    host.podman.scripted["ps"] = [Outcome(raises=ending)]
    assert installer_run(host)[1] == (f"{said.rstrip()}\n" if said else "")


def test_a_refusal_before_the_locks_names_no_way_out_of_another_runs_change():
    # The state is read only under the locks: before them another
    # installer may be changing it.
    host = host_with(record=change("1.1.0", "1.2.3"), held=True)
    other = another(host)
    taken = other.for_installer()
    _, out, _ = installer_run(host)
    other.release(*taken)
    assert out.startswith("Another installer or update is running")
    assert "held stopped" not in out
