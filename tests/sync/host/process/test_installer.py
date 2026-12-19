"""The installer through its built zipapp, and its trust check on a real
disk (tier P, task 7.1a).

The zipapp ``build`` makes for the installer (``tools.TOOLS``), run as
the installer and as a lock holder in holder mode, as
process/test_command.py runs the host command's: a held restore through
it keeps the holder's messages on the tool's standard error
(``syscalls.REPORT``) and out of the call's output, and Python starts
isolated, as the installer's launcher starts it (``installer.launcher``),
so a ``PYTHONPATH`` shadow in the program's environment changes nothing.
Holder mode proves its lock first (the deployment lock, exclusive, at
descriptor 3), so the held call holds the real lock file in ``/run``; its
program is a stand-in at ``/usr/bin/podman``, called exactly as
``backup.restore_call`` writes it for the image the unfinished change's
record at its real path goes to (B-2). Run directly, given the lock
file's descriptor without its lock, or given a host command's locks, it
refuses and runs nothing (B-4). The trust check (B-1) on real files,
modes and links, and the refusal's commands (``installer.checked_run``:
the copy from the shell's open file, the check of that copy against
``SHA256SUMS``, ``installer.checksum``, and only then its rename) run
for real, with the host's own ``install``, ``awk`` and ``sha256sum``,
in a directory standing in for ``/root``. Every tool and holder runs
the harness first, so their signals are held to it.
"""

from ..tiers import require

require("PARISHKIT_RUN_SYNC_PROCESS_TESTS")

import dataclasses  # noqa: E402
import hashlib  # noqa: E402
import itertools  # noqa: E402
import os  # noqa: E402
import shlex  # noqa: E402
import signal  # noqa: E402
import sys  # noqa: E402
from pathlib import Path, PurePosixPath  # noqa: E402

import pytest  # noqa: E402

from parishkit.hosttools import build, durable, locks  # noqa: E402
from parishkit.hosttools.host import Disk, Host  # noqa: E402
from parishkit.hosttools.supervise import Call  # noqa: E402
from parishkit.sync.host import backup, oneoff, paths, state, tools  # noqa: E402
from parishkit.sync.host import installer as tool  # noqa: E402

from .harness import HARNESS  # noqa: E402

# The bounds are process/test_command.py's (#2225, tasks 6.1 and 7.1a).
# Neither is a latency assertion: each only keeps a broken test from
# hanging the tier P job. TOOL_LIMIT (30 s) bounds a whole run of the
# built zipapp, which ends within a second or two when it works.
# HOLDER_LIMIT (1 s) is the held restore's own limit, which its holder
# enforces: the stand-in at /usr/bin/podman (``podman``) prints
# "started" and then sleeps PROGRAM_SLEEP (30 s), so it always outlives
# 1 s, and the test asserts who stopped it (the holder, at its limit,
# with SIGTERM), not how fast; TOOL_LIMIT is far past HOLDER_LIMIT so
# the holder, never the tool, is the one that acts.
from .test_command import (  # noqa: E402, F401
    HOLDER_LIMIT,
    RUN_ZIPAPP,
    SHADOW,
    TOOL_LIMIT,
    podman,
)
from .test_locks import conflicts, lockset  # noqa: E402
from .test_syscalls import SH, SOURCE, read, sh  # noqa: E402

# The other bounds here guard only against a hang, as TOOL_LIMIT does;
# no test waits for one or asserts a time by it. TOOL_GRACE (2 s) is the
# grace between TERM and KILL for a run of the built zipapp that passed
# TOOL_LIMIT, which no working run does. REFUSED_LIMIT (60 s) and
# REFUSED_GRACE (1 s) are the limit and grace a holder mode is given for
# its program in the refusal tests (``holder_mode``): a holder's
# arguments carry both (``locks.Locks.held`` writes them), but holder
# mode refuses at its lock check, before it starts anything, so neither
# is ever reached and their values change nothing those tests assert.
TOOL_GRACE = 2
REFUSED_LIMIT = "60"
REFUSED_GRACE = "1"

NAME = "parishkit-sync-run-4321-00000000000000a1"
IMAGE = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "a" * 64
NEWER = "ghcr.io/epiphany40223/parishkit-sync@sha256:" + "e" * 64
# An unfinished rollback's record: the image a held restore may run.
ROLLBACK = {
    "from_release": "sync-v1.3.0",
    "from_version": "1.3.0",
    "from_image": NEWER,
    "to_release": "sync-v1.2.3",
    "to_version": "1.2.3",
    "to_image": IMAGE,
    "rollback_backup": "/var/backups/parishkit-sync/sync-20261209T120000Z.sqlite3",
}


def lock_files():
    """The three locks at their real paths in /run: holder mode proves it
    holds that very file (``installer.INHERITED``), so no scratch copy
    will do. The tier P job's container is its own, run as root."""
    assert os.geteuid() == 0, "tier P runs as root, as its CI job's container does"
    assert Path(paths.OUTPUT_DIR).is_dir()
    return paths.LAYOUT.locks


@pytest.fixture
def rolling_back():
    """The record of an unfinished rollback at its real path, removed after
    (with its directory, if this made it): holder mode runs a restore only
    of the image it goes to. The tier P container has no Sync installed.

    Everything after the directory is made is inside the try, so a failed
    check or write still removes what this made, and a record found there
    before is never removed."""
    directory = Path(str(paths.STATE_DIR))
    made = not directory.exists()
    directory.mkdir(mode=0o755, exist_ok=True)
    path = Path(str(paths.CHANGING))
    written = False
    try:
        assert not path.exists(), "tier P's container must have no Sync installed"
        written = True
        state.write_record(Host(oneoff.check).durable(), ROLLBACK)
        yield path
    finally:
        if written:
            path.unlink(missing_ok=True)
        if made:
            directory.rmdir()


@pytest.fixture
def zipapp(tmp_path):
    """The installer's zipapp, built as the release will build it."""
    path = tmp_path / "parishkit-sync-install-1.2.3.pyz"
    built = tools.TOOLS["parishkit-sync-install"]
    path.write_bytes(build.zipapp(built, "1.2.3", Path(SOURCE), build.ZIP_EPOCH))
    return path


def launcher(zipapp):
    """The installer's launcher for ``zipapp``, with this Python (the
    container's may not be /usr/bin/python3) and the harness run first:
    its flags are the launcher's own."""
    python, flags, path = tool.launcher(PurePosixPath(zipapp))
    assert (python, path) == ("/usr/bin/python3", str(zipapp))
    return (sys.executable, flags, "-c", HARNESS + RUN_ZIPAPP, path)


def installer(zipapp, *arguments, output):
    """Run the built installer with ``arguments``; return how it ended."""
    return Call(
        "parishkit-sync-install",
        (*launcher(zipapp), *arguments),
        TOOL_LIMIT,
        TOOL_GRACE,
        output=output.fileno(),
    )


def test_the_built_zipapp_runs_the_installer(machine, zipapp, output):
    supervisor, reports = machine
    ended = supervisor.run(installer(zipapp, "--help", output=output))
    assert (ended.status, ended.timed_out, reports) == (0, False, [])
    said = read(output)
    assert said.startswith(
        "usage: sudo python3 -IS /root/parishkit-sync-install-1.2.3.pyz"
    )
    assert "(parishkit-sync-install 1.2.3)" in said


def test_the_built_installer_refuses_to_run_from_a_directory_others_can_change(
    machine, zipapp, output, tmp_path
):
    # The zipapp is put in a directory this test makes writable by
    # everyone, so the case does not rest on where pytest's basetemp is
    # (under a sticky, world-writable /tmp or not): refused before any
    # lock or log line, saying how to run a copy from /root.
    opened = tmp_path / "open"
    opened.mkdir()
    opened.chmod(0o777)
    planted = opened / zipapp.name
    planted.write_bytes(zipapp.read_bytes())
    supervisor, reports = machine
    ended = supervisor.run(installer(planted, "--yes", output=output))
    assert (ended.status, reports) == (1, [])
    said = read(output)
    assert said.startswith(f"The installer refuses to run from {planted}: ")
    # A fresh copy made from the refused file, which the shell opens and
    # root only reads, checked by the machine, renamed over /root's only
    # if the check passed, and run only then.
    copy = "/root/parishkit-sync-install-1.2.3.pyz"
    assert said.rstrip().endswith(
        f"sudo install -m 0600 -o root -g root /dev/stdin {copy}.new "
        f"< {planted} && "
        f"{tool.checksum('parishkit-sync-install-1.2.3.pyz')} && "
        f"sudo mv -f {copy}.new {copy} && "
        f"sudo python3 -IS {copy}"
    )
    assert "Nothing was changed." in said


# The refusal's commands (installer.checked_run), run for real: the
# host's install, awk and sha256sum, in a directory standing in for
# /root and without sudo (tier P is root already), from a download
# directory holding SHA256SUMS. THIS is the release's file, OLDER a
# release before it; each case is what SHA256SUMS holds (``{this}`` and
# ``{older}`` their files' sha256, ``{wrong}`` another), whether /root
# has a fresh copy of THIS (THIS.new) and whether that copy was changed
# after, and whether the check must pass.
THIS = "parishkit-sync-install-1.2.3.pyz"
OLDER = "parishkit-sync-install-1.2.2.pyz"
CHECKS = {
    "match": ("{older}  " + OLDER + "\n{this}  " + THIS + "\n", True, False, True),
    "binary-mode": ("{this} *" + THIS + "\n", True, False, True),
    # The round-2 finding: a stale SHA256SUMS that lists only the older
    # installer, which is still in /root and matches. --ignore-missing
    # passed here, and the new copy ran unchecked.
    "stale": ("{older}  " + OLDER + "\n", True, False, False),
    "absent": ("{this}  " + THIS + "\n", False, False, False),
    "tampered": ("{this}  " + THIS + "\n", True, True, False),
    "twice-wrong-last": (
        "{this}  " + THIS + "\n{wrong}  " + THIS + "\n",
        True,
        False,
        False,
    ),
    "twice-wrong-first": (
        "{wrong} *" + THIS + "\n{this}  " + THIS + "\n",
        True,
        False,
        False,
    ),
    # A line for the file that is no checksum's fails (--strict), even
    # beside one that matches.
    "malformed": (
        "{this}  " + THIS + "\nnot-a-hash  " + THIS + "\n",
        True,
        False,
        False,
    ),
    # Only the whole name is this file's line: a longer name is not.
    "longer-name": (
        "{this}  " + THIS + ".sig\n{this}  x" + THIS + "\n",
        True,
        False,
        False,
    ),
    "empty": ("", True, False, False),
    # A line with more after the name is another file's (one with a
    # space in its name), not this one's, even with this one's hash.
    "third-field": ("{this}  " + THIS + " more\n", True, False, False),
    # The fresh copy's own name in SHA256SUMS is not the release's file:
    # only a line for the release's name is ever checked.
    "fresh-name-listed": ("{this}  " + THIS + ".new\n", True, False, False),
}
RUN = f" && sudo python3 -IS /root/{THIS}"


def real_commands(source, root, ran):
    """``installer.checked_run``'s commands for THIS copied from
    ``source``, with the directory ``root`` standing in for /root, no
    sudo, and the run of the copy replaced by making the file ``ran``:
    the same install, awk filter, sha256sum and rename, changed only
    where the commands name root's directory and become root."""
    # Built for a stand-in source, put in last, so that no path of the
    # test's own is taken for /root or sudo in what is changed.
    commands = tool.checked_run("SOURCE", THIS)
    assert commands.endswith(RUN)
    commands = commands[: -len(RUN)]
    # The copy, the check's shell and the rename are root's, each in
    # /root; nothing else is.
    assert commands.count("sudo ") == 3 and commands.count("/root") == 4
    assert commands.count("< SOURCE && ") == commands.count("SOURCE") == 1
    # The stand-ins' paths go into the commands as they are.
    for path in (source, root, ran):
        assert shlex.quote(str(path)) == str(path)
    commands = commands.replace("sudo ", "").replace("/root", str(root))
    return f"{commands.replace('< SOURCE && ', f'< {source} && ')} && touch {ran}"


def real_check(root, ran):
    """``real_commands`` after the copy: the check of the fresh copy
    already in ``root``, then the rename, then the stand-in for the
    run."""
    copy, joined, rest = real_commands("SOURCE", root, ran).partition(" && ")
    assert copy.endswith(f"/dev/stdin {root}/{THIS}.new < SOURCE") and joined
    assert rest.startswith("awk '") and f"mv -f {root}/{THIS}.new {root}/{THIS}" in rest
    return rest


@pytest.mark.parametrize("had", [None, b"PK the copy checked before"])
@pytest.mark.parametrize("case", list(CHECKS))
def test_the_refusals_check_passes_only_for_the_releases_own_file_matching(
    machine, output, tmp_path, case, had
):
    manifest, copied, changed, passes = CHECKS[case]
    supervisor, reports = machine
    root = tmp_path / "root"
    downloads = tmp_path / "downloads"
    ran = tmp_path / "ran"
    root.mkdir()
    downloads.mkdir()
    this, older = b"PK this release", b"PK an older release"
    # The older installer is still in /root, and matches its own line.
    (root / OLDER).write_bytes(older)
    # /root's copy by the release's name: none yet, or one from before.
    if had is not None:
        (root / THIS).write_bytes(had)
    fresh = this + b" changed" if changed else this
    if copied:
        (root / f"{THIS}.new").write_bytes(fresh)
    (downloads / "SHA256SUMS").write_text(
        manifest.format(
            this=hashlib.sha256(this).hexdigest(),
            older=hashlib.sha256(older).hexdigest(),
            wrong=hashlib.sha256(b"another").hexdigest(),
        )
    )
    # Run from the download directory, as the refusal says. The limit
    # only guards against a hang: the check ends at once.
    script = f"cd {downloads} && {real_check(root, ran)}"
    ended = supervisor.run(
        sh(script, limit=TOOL_LIMIT, grace=TOOL_GRACE, output=output.fileno())
    )
    assert (ended.timed_out, reports) == (False, [])
    # sha256sum's own status: 0 only when every line it was given
    # matched, and it was given one; 1 otherwise.
    assert ended.status == (0 if passes else 1), read(output)
    named = root / THIS
    if passes:
        # The checked copy now has the release's name, and the run
        # follows.
        assert named.read_bytes() == this and ran.exists()
        assert not (root / f"{THIS}.new").exists()
        return
    # A failed check: nothing is run, and nothing was put at the
    # release's name, which is as it was (no file, or the one from
    # before, byte for byte). The unchecked copy stays at its fresh name.
    assert not ran.exists()
    assert (named.read_bytes() if named.exists() else None) == had
    if copied:
        assert (root / f"{THIS}.new").read_bytes() == fresh
    assert (root / OLDER).read_bytes() == older


def run_commands(machine, output, tmp_path, content, had=None, left=None, then=None):
    """Run all of ``real_commands`` from a download directory whose
    SHA256SUMS lists THIS as b"PK this release", copying the download
    there, which holds ``content`` (None: there is none). The stand-in
    for /root starts with ``had`` at the release's name and ``left`` at
    the fresh name, if given, and ``then()`` is called once it is set
    up. Return the run's end, the stand-in for
    /root and the marker a run would make."""
    supervisor, reports = machine
    root = tmp_path / "root"
    downloads = tmp_path / "downloads"
    root.mkdir()
    downloads.mkdir()
    for name, planted in ((THIS, had), (f"{THIS}.new", left)):
        if planted is not None:
            (root / name).write_bytes(planted)
    if content is not None:
        (downloads / THIS).write_bytes(content)
    listed = hashlib.sha256(b"PK this release").hexdigest()
    (downloads / "SHA256SUMS").write_text(f"{listed}  {THIS}\n")
    if then is not None:
        then()
    script = real_commands(downloads / THIS, root, tmp_path / "ran")
    ended = supervisor.run(
        sh(
            f"cd {downloads} && {script}",
            limit=TOOL_LIMIT,
            grace=TOOL_GRACE,
            output=output.fileno(),
        )
    )
    assert (ended.timed_out, reports) == (False, [])
    return ended, root, tmp_path / "ran"


def test_the_refusals_commands_copy_check_rename_and_run(machine, output, tmp_path):
    # All of it for real: install reads the file the shell opened (its
    # standard input) and makes a new file of it, root's alone (0600,
    # one name); the check passes; the copy gets the release's name.
    ended, root, ran = run_commands(machine, output, tmp_path, b"PK this release")
    assert ended.status == 0, read(output)
    copy = root / THIS
    assert copy.read_bytes() == b"PK this release" and ran.exists()
    found = copy.stat()
    assert (found.st_uid, found.st_gid, found.st_nlink) == (0, 0, 1)
    assert found.st_mode & 0o7777 == 0o600
    assert not (root / f"{THIS}.new").exists()


def test_the_refusals_copy_is_a_new_file_whatever_had_its_fresh_name(
    machine, output, tmp_path
):
    # A file left at the fresh name with another name too, anyone's to
    # write: install does not write into it, but makes a new file.
    root = tmp_path / "root"
    other = tmp_path / "other-name"

    def linked():
        """Give the file left at the fresh name another name, and to all
        to write, once ``run_commands`` has put it there."""
        (root / f"{THIS}.new").chmod(0o666)
        os.link(root / f"{THIS}.new", other)

    ended, root, ran = run_commands(
        machine, output, tmp_path, b"PK this release", left=b"left there", then=linked
    )
    assert ended.status == 0, read(output)
    found = (root / THIS).stat()
    assert (found.st_nlink, found.st_mode & 0o7777, found.st_uid) == (1, 0o600, 0)
    assert (root / THIS).read_bytes() == b"PK this release" and ran.exists()
    # The file that was there is as it was, under its other name.
    assert other.read_bytes() == b"left there" and other.stat().st_nlink == 1


@pytest.mark.parametrize("had", [None, b"PK the copy checked before"])
def test_a_copy_that_fails_its_check_never_gets_the_releases_name(
    machine, output, tmp_path, had
):
    # The download is not what SHA256SUMS lists: it is copied, fails its
    # check, and stays at its fresh name; /root's copy by the release's
    # name is as it was, and nothing is run.
    ended, root, ran = run_commands(machine, output, tmp_path, b"PK not it", had=had)
    assert ended.status == 1, read(output)
    named = root / THIS
    assert (named.read_bytes() if named.exists() else None) == had
    assert (root / f"{THIS}.new").read_bytes() == b"PK not it" and not ran.exists()


def test_a_download_the_shell_cannot_open_stops_the_commands_before_any_runs(
    machine, output, tmp_path
):
    # The shell opens the source, not install: with no file to open, the
    # redirect fails, install is never started, and nothing follows.
    ended, root, ran = run_commands(machine, output, tmp_path, None)
    assert ended.status != 0, read(output)
    assert list(root.iterdir()) == [] and not ran.exists()


def said_commands(said, root, ran):
    """The command line a refusal ``said`` gives, as the installer wrote
    it, changed only as tier P must: ``sudo`` stripped (tier P is root),
    /root's two files and its ``cd`` moved to the directory ``root``,
    and the run of the copy replaced by making the file ``ran``."""
    words, marker, commands = said.rstrip("\n").partition(" The commands: ")
    assert marker and f"sudo rm -f /root/{THIS}.new" in words
    assert commands.endswith(RUN)
    commands = commands[: -len(RUN)]
    assert shlex.quote(str(root)) == str(root)
    # Each place the line names /root, by its whole text: the refused
    # file's own path (the test's, which may hold "/root") is not touched.
    for old, new, times in (
        (f" /root/{THIS}.new", f" {root}/{THIS}.new", 2),
        (f" /root/{THIS}", f" {root}/{THIS}", 1),
        ("'cd /root && ", f"'cd {root} && ", 1),
        ("sudo ", "", 3),
    ):
        assert commands.count(old) == times, (old, commands)
        commands = commands.replace(old, new)
    return f"{commands} && touch {ran}"


@pytest.mark.parametrize("listed", ["its-own", "another"])
def test_the_command_line_the_built_installer_gives_copies_checks_and_renames(
    machine, zipapp, output, tmp_path, listed
):
    # The refusal's own line, as the built zipapp prints it for the file
    # it was run from, run for real (see ``said_commands`` for the only
    # changes): GNU install reads the file the shell opened, from
    # /dev/stdin, into a new file of root's alone (0600, one name) that
    # holds the source's bytes; the check passes only for a SHA256SUMS
    # that lists those bytes for the release's file; only then does the
    # copy get the release's name, and only then would it be run.
    opened = tmp_path / "open"
    opened.mkdir()
    opened.chmod(0o777)
    planted = opened / "downloaded.pyz"
    planted.write_bytes(zipapp.read_bytes())
    supervisor, reports = machine
    ended = supervisor.run(installer(planted, "--yes", output=output))
    assert (ended.status, reports) == (1, [])
    said = read(output)
    assert said.startswith(f"The installer refuses to run from {planted}: ")
    root = tmp_path / "root"
    downloads = tmp_path / "downloads"
    ran = tmp_path / "ran"
    root.mkdir()
    downloads.mkdir()
    had = b"PK the copy checked before"
    (root / THIS).write_bytes(had)
    content = zipapp.read_bytes() if listed == "its-own" else b"another"
    (downloads / "SHA256SUMS").write_text(
        f"{hashlib.sha256(content).hexdigest()}  {THIS}\n"
    )
    script = said_commands(said, root, ran)
    assert script.startswith(
        f"install -m 0600 -o root -g root /dev/stdin {root}/{THIS}.new < {planted} && "
    )
    result = tmp_path / "result"
    with open(result, "wb") as told:
        ended = supervisor.run(
            sh(
                f"cd {downloads} && {script}",
                limit=TOOL_LIMIT,
                grace=TOOL_GRACE,
                output=told.fileno(),
            )
        )
    assert (ended.timed_out, reports) == (False, [])
    named, unchecked = root / THIS, root / f"{THIS}.new"
    if listed == "another":
        # The copy was made, root's alone, and failed its check: it stays
        # at the fresh name, /root's copy is as it was, nothing is run.
        assert ended.status == 1, result.read_text()
        assert unchecked.read_bytes() == zipapp.read_bytes()
        assert unchecked.stat().st_mode & 0o7777 == 0o600
        assert named.read_bytes() == had and not ran.exists()
        return
    assert ended.status == 0, result.read_text()
    assert named.read_bytes() == zipapp.read_bytes() and ran.exists()
    found = named.stat()
    assert (found.st_uid, found.st_gid, found.st_nlink) == (0, 0, 1)
    assert found.st_mode & 0o7777 == 0o600
    assert not unchecked.exists()


@pytest.mark.usefixtures("podman", "rolling_back")
def test_a_held_restore_runs_through_the_zipapp_its_holders_messages_kept_apart(
    machine, zipapp, output, capfd, tmp_path
):
    supervisor, reports = machine
    files = lock_files()
    mine = lockset(machine, files)
    intent, deployment = mine.for_installer()
    shadow = tmp_path / "shadow"
    shadow.mkdir()
    (shadow / "secrets.py").write_text(SHADOW)
    # The program outlives its own limit, which its holder keeps; the
    # tool's limit is far past it, so the holder is the one that acts.
    restore = backup.restore_call(
        "parishkit-sync-install restore", NAME, IMAGE, HOLDER_LIMIT
    )
    program = dataclasses.replace(
        restore, env=(("PYTHONPATH", str(shadow)),), output=output.fileno()
    )
    # The holder keeps the deployment lock alone, never the intent lock.
    call = mine.held(program, launcher(zipapp), deployment)
    assert call.argv[4:6] == (str(zipapp), "hold")
    ended = supervisor.run(dataclasses.replace(call, limit=TOOL_LIMIT))
    assert (ended.status, ended.timed_out) == (128 + signal.SIGTERM, False)
    assert read(output) == "started\n"
    errors = capfd.readouterr().err
    assert (
        "parishkit-sync-install restore did not finish within its limit (1.0 s)"
        in errors
    )
    assert reports == []
    mine.release(intent, deployment)
    assert not conflicts(files.deployment)


def holder_mode(zipapp, marker, *descriptors):
    """A call of the installer in holder mode whose program would make
    ``marker``, with ``descriptors`` passed at 3 and up (none: as sudo
    starts it)."""
    arguments = (
        locks.HOLD,
        "x",
        REFUSED_LIMIT,
        REFUSED_GRACE,
        SH,
        "-c",
        f"touch {marker}",
    )
    return Call(
        "parishkit-sync-install hold",
        (*launcher(zipapp), *arguments),
        TOOL_LIMIT,
        TOOL_GRACE,
        locks=descriptors,
    )


def refused_holder(machine, call, tmp_path):
    """Run a holder mode that must refuse; return what it said, once it is
    shown to have run nothing."""
    supervisor, reports = machine
    errors = tmp_path / "errors"
    with open(errors, "w+b") as file:
        ended = supervisor.run(dataclasses.replace(call, output=file.fileno()))
    assert (ended.status, ended.timed_out, reports) == (2, False, [])
    assert not (tmp_path / "ran").exists()
    said = errors.read_text()
    assert "parishkit-sync-install hold is for the installer's own use" in said
    return said


def test_holder_mode_run_directly_refuses_and_runs_nothing(machine, zipapp, tmp_path):
    call = holder_mode(zipapp, tmp_path / "ran")
    said = refused_holder(machine, call, tmp_path)
    assert "descriptor 3 is not an open lock" in said


def test_holder_mode_given_the_lock_file_but_not_its_lock_refuses(
    machine, zipapp, tmp_path
):
    files = lock_files()
    mine = lockset(machine, files)
    held = mine.for_installer()
    opened = os.open(str(files.deployment), os.O_RDWR | os.O_CLOEXEC)
    try:
        call = holder_mode(zipapp, tmp_path / "ran", opened)
        said = refused_holder(machine, call, tmp_path)
    finally:
        os.close(opened)
        mine.release(*held)
    assert f"descriptor 3 does not hold {files.deployment} (exclusive)" in said


def test_holder_mode_given_a_host_commands_locks_refuses(machine, zipapp, tmp_path):
    # B-4: the deployment lock shared at 3, the host-command lock at 4.
    files = lock_files()
    mine = lockset(machine, files)
    command, deployment = mine.for_command("parishkit-sync setup")
    try:
        call = holder_mode(zipapp, tmp_path / "ran", deployment.fd, command.fd)
        said = refused_holder(machine, call, tmp_path)
    finally:
        mine.release(command, deployment)
    assert f"descriptor 3 does not hold {files.deployment} (exclusive)" in said


# The trust check (B-1) on real files, under a scratch directory in /
# (conftest's ``trusted``: tmp_path is under /tmp, which it refuses).


def store():
    """Durable over the real disk."""
    count = itertools.count()
    return durable.Durable(Disk(), lambda: f"{next(count):016x}", lambda: 0.0)


@pytest.fixture
def placed(trusted):
    """A copy of an installer in a root's 0755 directory under the
    scratch directory, root's 0644: one the trust check passes."""
    directory = trusted / "admin"
    os.mkdir(directory, 0o755)
    path = directory / "parishkit-sync-install-1.2.3.pyz"
    Path(path).write_bytes(b"PK")
    os.chmod(path, 0o644)
    return path


def untrusted(path):
    """The trust check's refusal of ``path``."""
    with pytest.raises(durable.Untrusted) as raised:
        tool.trusted_zipapp(store(), str(path))
    return raised.value


def test_a_real_file_only_root_can_change_passes(placed, monkeypatch):
    assert tool.trusted_zipapp(store(), str(placed)) == placed
    monkeypatch.chdir(placed.parent)
    assert tool.trusted_zipapp(store(), placed.name) == placed


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda p: os.chmod(p, 0o664), "is writable by others than root (mode 0664)"),
        (lambda p: os.chmod(p, 0o646), "is writable by others than root (mode 0646)"),
        (lambda p: os.chown(p, 1000, 0), "belongs to user 1000, not root"),
        (lambda p: os.link(p, p.parent / "other"), "has another name too"),
    ],
    ids=["group-writable", "other-writable", "owner", "two-names"],
)
def test_a_real_file_others_can_change_is_refused(placed, change, why):
    change(placed)
    refused = untrusted(placed)
    assert (refused.component, refused.why) == (placed, why)


def test_a_real_link_at_the_file_or_on_the_way_is_refused(placed):
    os.symlink(placed, placed.parent / "link.pyz")
    refused = untrusted(placed.parent / "link.pyz")
    assert refused.why == "is a link, which is never followed"
    os.symlink(placed.parent, placed.parent.parent / "linked")
    refused = untrusted(placed.parent.parent / "linked" / placed.name)
    assert refused.component == placed.parent.parent / "linked"


@pytest.mark.parametrize(
    ("mode", "uid", "why"),
    [
        (0o775, 0, "is writable by others than root (mode 0775)"),
        (0o1777, 0, "is writable by others than root (mode 1777)"),
        (0o755, 1000, "belongs to user 1000, not root"),
    ],
)
def test_a_real_directory_others_can_change_is_refused(placed, mode, uid, why):
    os.chown(placed.parent, uid, 0)
    os.chmod(placed.parent, mode)
    refused = untrusted(placed)
    assert (refused.component, refused.why) == (placed.parent, why)
