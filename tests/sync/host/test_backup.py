"""``backup DIR`` and the installer's restore one-off (tier L).

The host command's backup flow against the fake host and its fake Podman,
whose one-off writes the copy into its mounted working directory as the
image's user (``FakeFilesystem.place``, unflushed, as another program
writes): the backup directory refused unless it and every directory above
it are root's and writable by no one else, with no link on the way
(R-OTH-11); the working directory made the image's user's, checked
through its descriptor and again by name before and after the one-off;
the one-off's shape (no network, no keyring, a fixed path, R-OTH-4); the
copy checked and opened once, then copied by root into a file of its own
(the size checked at the open and no more, refused if that changed, its
header read back from root's copy) that a writer the image's user held
never reaches, flushed before it is linked to a new name, never over
anything, its directory flushed before "Backed up" (R-DUR-21, R-DUR-22),
proved by cutting the power at every operation; a full filesystem; root's
temporary name, where O_TMPFILE cannot be used, removed on every path;
every failure after root's copy is flushed keeping it under a recovery
name, and no name the image's user can change ever said to hold the
backup; cleanup; the keys named, never read (R-OTH-10). Hold mode
accepts exactly the backup's calls, and no widening of them, nor the
restore (R-OTH-12), whose builder and staging the installer will use
(7.6). Nothing here starts a program or sends a signal.
"""

import contextlib
import errno
import os
import signal
from pathlib import Path, PurePosixPath

import pytest
from hosttools.fakefs import PowerCut
from hosttools.fakehost import EPOCH, PID
from hosttools.test_supervise import Fake

from parishkit.hosttools import durable, output, supervise
from parishkit.hosttools.supervise import Interrupted, Supervisor
from parishkit.sync import dbcopy
from parishkit.sync.host import backup, oneoff, paths
from parishkit.sync.host import command as tool

from .fakepodman import Outcome
from .test_command import (
    IMAGE,
    LAUNCHER,
    LEFT,
    NOT_HELD,
    holder_arguments,
    holding,
    host_command,
    installed,
    locks_free,
    log_of,
    looked_for,
    podman_calls,
    refused,
    taking_the_name,
    widened,
)

DIR = PurePosixPath("/srv/backups")
STAMP = output.stamp(EPOCH)
PUBLISHED = DIR / f"sync-{STAMP}.sqlite3"
# A database of one page of 512 bytes, as its header says.
DB = backup.HEADER + b"\2\0" + bytes(10) + b"\0\0\0\1" + b"Sync's pages".ljust(480)
USER = backup.IMAGE_USER
COPY = backup.COPY


def ready():
    """An installed fake host with a dedicated backup directory (root's,
    0700, empty) and a keyring of two keys (the image's user's, as the
    installer makes it)."""
    host = installed()
    host.plant_dir(DIR, mode=0o700)
    host.plant_dir(paths.CONFIG_DIR)
    host.plant_dir(paths.KEYRING, mode=0o700, uid=USER, gid=USER)
    for key in ("k1", "k2"):
        host.plant(paths.KEYRING / f"{key}.key", b"never read", uid=USER, gid=USER)
    return host


@pytest.fixture
def host():
    return ready()


def work_of(options):
    """The working directory a one-off's options mount for the backup."""
    (source,) = [
        volume.rpartition(":")[0]
        for volume in options["--volume"]
        if volume.endswith(f":{paths.IMAGE_BACKUP}")
    ]
    return PurePosixPath(source)


def writes(host, data=DB, mode=0o644, uid=USER, name=COPY):
    """What the backup's one-off does: write its copy into the working
    directory it mounts, as the image's user, unflushed."""

    def act(options, command):
        host.place(work_of(options) / name, data, mode=mode, uid=uid, gid=uid)

    return act


def backed_up(host, *outcomes, directory=str(DIR), supervisor=None):
    """Run ``backup DIR`` with the one-off ending as ``outcomes`` say
    (by default writing the copy and ending cleanly)."""
    host.podman.outcomes.extend(outcomes or [Outcome(acts=writes(host))])
    return host_command(host, "backup", directory, supervisor=supervisor)


def backups(host, directory=DIR):
    """The names in DIR that are a backup's."""
    return [n for n in host.names(directory) if n.startswith("sync-")]


def work_dirs(host, directory=DIR):
    """The working directories in DIR."""
    return [n for n in host.names(directory) if n.startswith(backup.WORK_PREFIX)]


# A backup, end to end.


def test_the_smoke_test_asks_the_image_for_the_same_backup(host):
    """Otherwise no built image would ever write one before it is published."""
    backed_up(host)
    (command,) = [each[3] for each in host.podman.started]
    smoke = (Path(__file__).parents[3] / "deploy/sync/smoke.sh").read_text()
    assert f'"$IMAGE" {" ".join(command)} >/dev/null\n' in smoke


def test_a_backup_is_published_roots_0600_by_a_new_name(host):
    status, out, errors = backed_up(host)
    assert (status, errors) == (0, "")
    assert host.read(PUBLISHED) == DB
    assert host.stat(PUBLISHED) == ("file", 0o600, 0, 0)
    assert host.fs_lstat(PUBLISHED).st_nlink == 1
    # The working directory is gone; nothing else is left in DIR.
    assert host.names(DIR) == [PUBLISHED.name]
    assert f"Backed up the database to {PUBLISHED} (owner root, mode 0600)" in out
    assert "It holds no master key" in out
    assert "everybody signs in again" in out
    assert "The keys, by ID: k1, k2" in out
    assert "Backed up the database" in log_of(host)
    assert locks_free(host)


def test_the_backups_one_off_is_held_with_no_network_keyring_or_caller_path(host):
    backed_up(host)
    ((name, image, options, command, terminal),) = host.podman.started
    work = DIR / backup.work_name(name)
    assert (image, terminal) == (IMAGE, False)
    assert options["--network"] == ["none"]
    assert options["--volume"] == [
        f"parishkit-sync-data:{paths.IMAGE_DATA}",
        f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro",
        f"{work}:{paths.IMAGE_BACKUP}",
    ]
    assert not any(str(paths.KEYRING) in volume for volume in options["--volume"])
    # Sync's backup of a fixed path: nothing of the caller's reaches Sync.
    assert command == ("backup", str(paths.IMAGE_BACKUP / COPY))
    run_call = host.calls[-1]
    assert run_call.argv[: len(LAUNCHER) + 1] == (*LAUNCHER, "hold")
    assert len(run_call.locks) == 2
    assert oneoff.program(run_call) == shape(name, work)
    # The working directory is the one-off's own PID and token.
    assert backup.work_name(name) == f"{backup.WORK_PREFIX}{PID}-{name[-16:]}"


def test_the_working_directory_is_the_image_users_0700_when_the_one_off_runs(host):
    seen = []

    def look(options, command):
        work = work_of(options)
        seen.append(host.stat(work))
        writes(host)(options, command)

    backed_up(host, Outcome(acts=look))
    assert seen == [("dir", 0o700, USER, USER)]


def test_roots_copy_is_made_filled_checked_and_flushed_before_its_name(host):
    # R-OTH-10: root makes its own file in DIR (no name, 0600) and fills it
    # from the image's user's; R-DUR-21: root's copy is flushed before the
    # link, and DIR after it, and only then is "Backed up" said.
    def mark(options, command):
        writes(host)(options, command)
        host.operations.append(("one-off",))

    backed_up(host, Outcome(acts=mark))
    after = host.operations[[op[0] for op in host.operations].index("one-off") :]
    watched = ("fs_tmpfile_at", "fs_pread", "fs_fsync", "fs_link_open", "fs_stat_at")
    order = [op for op in after if op[0] in watched]
    assert [op[0] for op in order[:7]] == [
        "fs_tmpfile_at",
        "fs_pread",
        "fs_fsync",
        "fs_link_open",
        "fs_stat_at",
        "fs_fsync",
        "fs_fsync",
    ]
    made, read_back, flushed, linked = order[:4]
    # Made in DIR (its descriptor, which the link is into), root's 0600.
    assert made[2:] == (0o600, 0, 0) and made[1] == linked[2]
    # The header is read from root's copy, which is what is flushed and
    # linked; nothing of the image's user's is ever linked.
    assert read_back[1] == flushed[1] == linked[1]
    assert read_back[2:] == (len(backup.HEADER), 0)
    # After the link, root's copy is flushed again (its link count on the
    # disk on any filesystem), then DIR.
    assert order[5][1] == linked[1]
    assert order[6][1] == linked[2]


def test_once_backed_up_every_reboot_finds_the_backup_whole_and_roots():
    # A swept host (below): its own lock files and log already on the
    # disk, so the reboots vary only in what the backup did.
    host = swept()
    assert backed_up(host)[0] == 0
    for rebooted in host.reboots():
        assert rebooted.read(PUBLISHED) == DB
        assert rebooted.stat(PUBLISHED) == ("file", 0o600, 0, 0)


def swept():
    """A ready host whose lock files and log a run before made,
    as on any host that has run the host command: the sweep's reboots
    then vary only in what this run does (each new file multiplies them)."""
    host = ready()
    for lock in (paths.DEPLOYMENT_LOCK, paths.INTENT_LOCK, paths.COMMAND_LOCK):
        host.plant(lock)
    host.plant(paths.COMMAND_LOG)
    return host


def test_a_power_cut_anywhere_leaves_no_backup_name_but_a_whole_roots_one():
    # R-DUR-21, R-DUR-22: whatever a power cut at any operation leaves,
    # any file of a backup's name holds the whole copy, root's 0600; and a
    # power cut after "Backed up" is said loses nothing.
    clean = swept()
    backed_up(clean)
    # From the working directory's making on: nothing before it is the
    # backup's (the locks, the state checks, the lookups).
    first = clean.operation_names().index("fs_mkdir_at")
    # So the sweep is not empty: cuts whose reboots hold a backup's name,
    # and cuts after "Backed up" was said.
    named = said_at = 0
    for cut in range(first, len(clean.operations)):
        host = swept()
        host.cut_at = cut
        with contextlib.suppress(PowerCut):
            backed_up(host)
        log = host.read(paths.COMMAND_LOG)
        said = log is not None and b"Backed up" in log
        said_at += said
        for rebooted in host.reboots():
            named += bool(backups(rebooted))
            for name in backups(rebooted):
                assert rebooted.read(DIR / name) == DB, cut
                assert rebooted.stat(DIR / name) == ("file", 0o600, 0, 0), cut
            if said:
                assert backups(rebooted) == [PUBLISHED.name], cut
    assert named and said_at


def test_after_its_removal_no_reboot_brings_the_working_directory_back():
    # DIR is flushed after the working directory's removal, so a power cut
    # at any operation after that flush (or none) leaves no reboot holding
    # it for every later backup to name. Cut at the flush itself, the
    # removal may be lost: that is what the flush is for. Swept hosts, so
    # the reboots vary only in what the backup did (and a lost flush fails
    # here, not at reboots' limit).
    clean = swept()
    backed_up(clean)
    removal = clean.operation_names().index("fs_rmdir_at")
    flush = removal + 1
    # The operation after the removal is the flush this test is about: an
    # fsync of the directory descriptor the removal was made at (DIR's).
    removed_at = clean.operations[removal][1]
    assert clean.operations[flush] == ("fs_fsync", removed_at), clean.operations[flush]
    for cut in range(flush + 1, len(clean.operations) + 1):
        host = swept()
        host.cut_at = cut
        with contextlib.suppress(PowerCut):
            backed_up(host)
        assert work_dirs(host) == [], cut
        for rebooted in host.reboots():
            assert work_dirs(rebooted) == [], cut


def test_a_removal_that_could_not_be_flushed_says_what_may_come_back():
    clean = swept()
    backed_up(clean)
    flush = clean.operation_names().index("fs_rmdir_at") + 1
    host = swept()
    host.failures[flush] = OSError(errno.EIO, "Input/output error")
    status, out, _ = backed_up(host)
    assert status == 0 and host.read(PUBLISHED) == DB
    assert (
        "could not be flushed after the backup's working directory was removed" in out
    )
    assert f"may be back. {backup.SIGNED_IN}" in out


# The backup directory (R-OTH-11, the PM's decision of 2026-12-08).


@pytest.mark.parametrize(
    ("at", "meta", "why"),
    [
        ("/srv", (0o775, 0), "is writable by others than root (mode 0775)"),
        ("/srv", (0o757, 0), "is writable by others than root (mode 0757)"),
        ("/srv/backups", (0o1777, 0), "is writable by others than root (mode 1777)"),
        ("/srv/backups", (0o700, 1000), "belongs to user 1000, not root"),
        ("/", (0o775, 0), "is writable by others than root (mode 0775)"),
    ],
    ids=["group-writable", "other-writable", "sticky", "not-roots", "root"],
)
def test_a_backup_directory_others_may_change_is_refused_before_anything(
    host, at, meta, why
):
    node = host._lookup(PurePosixPath(at))
    node.mode, node.uid = meta
    status, out, _ = backed_up(host)
    assert status == 1
    assert f"The backup directory {DIR} cannot be used: {at} {why}." in out
    assert f"sudo install -d -m 0700 {backup.EXAMPLE}" in out
    assert out.rstrip().endswith("Nothing was backed up.")
    assert [call[0] for call in podman_calls(host)][-1][0] == "container"
    assert host.podman.started == []
    assert work_dirs(host) == []
    assert locks_free(host)


def test_a_sticky_world_writable_directory_such_as_tmp_is_refused(host):
    host.plant_dir("/tmp", mode=0o1777)
    status, out, _ = backed_up(host, directory="/tmp")
    assert status == 1
    assert "/tmp is writable by others than root (mode 1777)" in out
    assert host.podman.started == [] and host.names("/tmp") == []


def test_a_link_on_the_way_to_the_backup_directory_is_refused(host):
    host.plant_dir("/data/backups")
    host.plant_link("/srv/linked", "/data")
    status, out, _ = backed_up(host, directory="/srv/linked/backups")
    assert status == 1
    assert "/srv/linked is a link, which is never followed" in out
    assert host.podman.started == [] and host.names("/data/backups") == []


@pytest.mark.parametrize(
    ("directory", "why"),
    [
        ("/srv/a:b", "has a ':' or ','"),
        ("/srv/a,b", "has a ':' or ','"),
        ("/srv/backups/../backups", "has a '.' or '..'"),
        ("/srv//backups", "has a '.' or '..'"),
        ("//srv/backups", "is not an absolute path"),
    ],
)
def test_a_backup_directory_podman_or_the_walk_cannot_take_is_refused(
    host, directory, why
):
    status, out, _ = backed_up(host, directory=directory)
    assert status == 1
    assert why in out and "nothing was backed up" in out
    assert host.podman.started == []


def test_a_trailing_slash_is_the_same_directory(host):
    assert backed_up(host, directory=f"{DIR}/")[0] == 0
    assert host.read(PUBLISHED) == DB


# A dedicated backup directory (B1 of the independent review, the PM's
# decision of 2026-12-08): never one another program reads as root.


def refused_directory(host, directory, why):
    """Run ``backup directory``; check it was refused for ``why`` before
    anything was made or run, with what was there left as it was."""
    before = set(host.names(directory))
    status, out, _ = backed_up(host, directory=str(directory))
    assert status == 1
    assert f"The backup directory {directory} cannot be used: " in out
    assert why in out
    assert f"sudo install -d -m 0700 {backup.EXAMPLE}" in out
    assert out.rstrip().endswith("Nothing was backed up.")
    assert host.podman.started == []
    # Nothing of a backup's made there (/run gets the run's lock files).
    made = set(host.names(directory)) - before
    assert not [n for n in made if n.startswith(("sync-", backup.WORK_PREFIX))]
    assert not any(op[0] == "fs_mkdir_at" for op in host.operations)
    assert locks_free(host)


def test_an_empty_0700_directory_of_roots_is_a_backup_directory(host):
    assert host.names(DIR) == [] and host.stat(DIR) == ("dir", 0o700, 0, 0)
    status, out, _ = backed_up(host)
    assert status == 0, out
    assert host.names(DIR) == [PUBLISHED.name]


def test_the_flows_own_check_of_its_call_refuses_before_the_one_off(host, monkeypatch):
    # backup_call checks the working directory on the host for the flow
    # too (S1): a refusal there is the backup's, before anything runs.
    monkeypatch.setattr(backup, "work_problem", lambda store, work: "it changed")
    status, out, _ = backed_up(host)
    assert status == 1
    assert "not this backup's working directory" in out
    assert "(it changed); nothing was backed up." in out
    assert host.podman.started == []
    assert backups(host) == [] and work_dirs(host) == []


def test_a_drop_in_directory_such_as_logrotates_is_refused(host):
    # The review's case, outside /etc so only the dedicated rules refuse
    # it: root's 0755, with another program's files in it.
    dropin = PurePosixPath("/srv/logrotate.d")
    host.plant_dir(dropin)
    host.plant(dropin / "apt", b"/var/log/apt/term.log {\n rotate 12\n}\n")
    refused_directory(host, dropin, f"{dropin} is 0:0 with mode 0755, not root:root")


@pytest.mark.parametrize(
    "stray",
    ["notes.txt", "sync-latest.sqlite3", f"sync-{STAMP}.sqlite3.bak", ".hidden"],
)
def test_a_0700_directory_holding_anything_but_backups_is_refused(host, stray):
    host.plant(DIR / stray, b"x")
    refused_directory(host, DIR, f"{DIR} holds {stray}, which is not a backup's")


def test_the_first_stray_entry_is_the_one_named(host):
    for name in ("zz-last", "aa-first", f"sync-{STAMP}.sqlite3"):
        host.plant(DIR / name, b"x")
    refused_directory(host, DIR, f"{DIR} holds aa-first, which is not a backup's")


@pytest.mark.parametrize(
    ("meta", "why"),
    [
        ((0o750, 0), "is 0:0 with mode 0750, not root:root"),
        ((0o701, 0), "is 0:0 with mode 0701, not root:root"),
        ((0o710, 0), "is 0:0 with mode 0710, not root:root"),
        ((0o700, USER), f"is 0:{USER} with mode 0700, not root:root"),
    ],
    ids=["0750", "0701", "0710", "group-not-roots"],
)
def test_a_directory_its_group_or_others_may_enter_is_refused(host, meta, why):
    node = host._lookup(DIR)
    node.mode, node.gid = meta
    refused_directory(host, DIR, f"{DIR} {why}")


@pytest.mark.parametrize(
    "directory",
    [paths.STATE_DIR, paths.RESTORING, paths.STATE_DIR / "backups"],
    ids=["state-dir", "restoring", "under-state-dir"],
)
def test_syncs_own_state_directory_is_never_a_backup_directory(host, directory):
    # The review's second case: a backup's names in the restore's staging
    # would block clear_restoring, and so the installer's rollback. Each
    # is made a directory the other rules would take (root's 0700, empty)
    # but the state directory itself, as it is on a host.
    if directory != paths.STATE_DIR:
        host.plant_dir(directory, mode=0o700)
    refused_directory(
        host, directory, f"is in {paths.STATE_DIR}, which is the system's or Sync's"
    )


@pytest.mark.parametrize("root", [d for d in backup.DENIED if d != backup.DENIED[0]])
@pytest.mark.parametrize("below", [False, True], ids=["itself", "below"])
def test_no_system_tree_is_ever_a_backup_directory(host, root, below):
    # Belt and braces. Below it, a directory the other rules would take
    # (root's 0700, empty), so only the walked names refuse it; the tree
    # itself is refused for that reason first, whatever else it is.
    top = paths.ROOT.joinpath(*root)
    host.plant_dir(top)
    directory = top / "parishkit-sync" if below else top
    if below:
        host.plant_dir(directory, mode=0o700)
    refused_directory(host, directory, f"is in {top}, which is the system's or Sync's")


def test_a_name_that_only_starts_like_a_system_tree_is_not_one(host):
    # The walked names are compared, never strings: /etcetera is not /etc.
    host.plant_dir("/etcetera/backups", mode=0o700)
    host._lookup("/etcetera").mode = 0o755
    status, out, _ = backed_up(host, directory="/etcetera/backups")
    assert status == 0, out


def test_a_backup_directory_holding_earlier_backups_is_used(host):
    # Everything this tool leaves: backups, kept copies, another backup's
    # working directory and root's temporary copy beside it.
    earlier = "20231101T000000Z"
    left = [
        f"sync-{earlier}.sqlite3",
        f"sync-{earlier}-2.sqlite3",
        f"sync-{earlier}.recovery.sqlite3",
        f"sync-{earlier}-100.recovery.sqlite3",
    ]
    for name in left:
        host.plant(DIR / name, b"an earlier backup")
    work = f"{backup.WORK_PREFIX}77-{'ab' * 8}"
    host.plant_dir(DIR / work, mode=0o700, uid=USER, gid=USER)
    host.plant(DIR / (work + backup.TEMPORARY), b"half")
    status, out, _ = backed_up(host)
    assert status == 0, out
    assert host.read(PUBLISHED) == DB
    for name in left:
        assert host.read(DIR / name) == b"an earlier backup"
    assert f"Note: {DIR / work}, {DIR / (work + backup.TEMPORARY)} is another" in out


def test_the_backup_directory_is_listed_through_its_descriptor_before_anything(host):
    # Once, after the walk and before the working directory is made, and
    # through the walked descriptor, never by a path.
    backed_up(host)
    used = host.operation_names()
    # The log's directories are opened first, before the backup's.
    after_log = host.operations[used.index("fs_append_at") :]
    walked = [op for op in after_log if op[0] == "fs_open_dir"]
    listed = host.operations[used.index("fs_list_dir")]
    assert used.index("fs_list_dir") < used.index("fs_mkdir_at")
    assert listed[1] == host.operations[used.index("fs_mkdir_at")][1]
    assert walked[len(DIR.parts) - 1][2] == DIR.name
    assert not [op for op in host.operations if op[0] == "fs_list" and op[1] == DIR]


@pytest.mark.parametrize(
    "arguments",
    [
        ("backup",),
        ("backup", "srv/backups"),
        ("backup", str(DIR), "--extra"),
        ("backup", "--settings=x", str(DIR)),
        ("backup", "/srv/backups", "/parishkit/backup/other.sqlite3"),
    ],
)
def test_backup_takes_one_absolute_directory_and_no_other_argument(host, arguments):
    supervisor = Supervisor(Fake(), None, held=())
    status, out, _ = host_command(host, *arguments, supervisor=supervisor)
    assert (status, host.calls, supervisor.syscalls.events) == (
        tool.USAGE_STATUS,
        [],
        [],
    )
    assert "backup takes one argument: an absolute path to a directory" in out
    assert "sudo parishkit-sync backup DIR" in out
    assert not host.names(paths.LOG_DIR)


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_backup_help_is_the_host_commands_own(host, flag):
    status, out, _ = host_command(host, "backup", flag)
    assert (status, host.calls) == (0, [])
    assert "backup DIR writes an online copy of the database" in out


def test_a_directory_for_sync_s_user_that_the_filesystem_cannot_own_is_said(host):
    def unowned(at, name, mode, uid, gid):
        raise OSError(errno.EPERM, "Operation not permitted")

    host.fs_mkdir_at = unowned
    status, out, _ = backed_up(host)
    assert status == 1
    assert "must be on a local Linux filesystem that keeps owners" in out
    assert host.podman.started == []


# The working directory, checked again (R-OTH-11).


def made_otherwise(host, **meta):
    """Make the working directory with another owner or mode than asked."""
    real = host.fs_mkdir_at

    def make(at, name, mode, uid, gid):
        return real(
            at, name, meta.get("mode", mode), meta.get("uid", uid), meta.get("uid", gid)
        )

    host.fs_mkdir_at = make


@pytest.mark.parametrize("meta", [{"mode": 0o755}, {"uid": 0}, {"mode": 0o2700}])
def test_a_working_directory_not_as_made_is_refused_before_the_one_off(host, meta):
    made_otherwise(host, **meta)
    status, out, _ = backed_up(host)
    assert status == 1
    assert "is not the one that was made" in out
    assert host.podman.started == []
    assert work_dirs(host) == []


def test_a_working_directory_swapped_before_the_one_off_is_refused(host):
    # Between making it and the check by name before the one-off, another
    # directory takes its name (only root could, in a trusted DIR): the
    # check by name sees another inode and runs nothing.
    real = host.fs_open_dir

    def swap(at, name):
        if name.startswith(backup.WORK_PREFIX):
            node = host._lookup(DIR / name)
            host._lookup(DIR).entries[name + ".old"] = node
            del host._lookup(DIR).entries[name]
            host.plant_dir(DIR / name, mode=0o700, uid=USER, gid=USER)
        return real(at, name)

    host.fs_open_dir = swap
    status, out, _ = backed_up(host)
    assert status == 1
    assert "is not the one that was made" in out
    assert host.podman.started == []


@pytest.mark.parametrize(
    "change",
    [
        lambda node: setattr(node, "mode", 0o777),
        lambda node: setattr(node, "uid", 0),
    ],
    ids=["chmod", "chown"],
)
def test_a_working_directory_the_one_off_changed_is_refused_after(host, change):
    def act(options, command):
        writes(host)(options, command)
        change(host._lookup(work_of(options)))

    status, out, _ = backed_up(host, Outcome(acts=act))
    assert status == 1
    assert "is not the one that was made" in out
    assert backups(host) == []


# The copy the one-off wrote (R-OTH-11, R-OTH-10).


def plants(host, plant):
    """A one-off that puts something of its own at the copy's name."""

    def act(options, command):
        plant(work_of(options) / COPY)

    return Outcome(acts=act)


def test_a_link_at_the_copys_name_is_refused_never_followed(host):
    host.plant("/etc/shadow", b"secret", mode=0o640)
    status, out, _ = backed_up(
        host, plants(host, lambda at: host.plant_link(at, "/etc/shadow"))
    )
    assert status == 1
    assert "is not a plain file" in out and "nothing was backed up" in out
    assert host.stat("/etc/shadow") == ("file", 0o640, 0, 0)
    assert host.read("/etc/shadow") == b"secret"
    assert backups(host) == [] and work_dirs(host) == []


def test_a_copy_with_another_name_is_refused_and_not_made_roots(host):
    # The image's user could leave a hard link to another file it reaches
    # (the live database), which root must not make its own.
    other = PurePosixPath("/srv/other")
    host.plant(other, DB, mode=0o644, uid=USER, gid=USER)

    def link(at):
        host._lookup(at.parent).entries[at.name] = host._lookup(other)

    status, out, _ = backed_up(host, plants(host, link))
    assert status == 1
    assert "not a plain file with one name that Sync's own user wrote" in out
    assert host.stat(other) == ("file", 0o644, USER, USER)
    assert backups(host) == []


@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (lambda host: Outcome(acts=writes(host, uid=0)), "that Sync's own user wrote"),
        (
            lambda host: Outcome(acts=writes(host, data=b"not a database")),
            "is not an SQLite database",
        ),
        (
            lambda host: Outcome(acts=writes(host, data=b"")),
            "is not an SQLite database",
        ),
        (lambda host: Outcome(), "is not a plain file (No such file or directory)"),
        (
            lambda host: plants(host, lambda at: host.plant_dir(at)),
            "is not a plain file",
        ),
        (
            lambda host: plants(host, lambda at: host.plant_fifo(at, uid=USER)),
            "is not a plain file",
        ),
    ],
    ids=["roots", "not-sqlite", "empty", "missing", "directory", "fifo"],
)
def test_a_copy_that_is_not_the_backup_is_refused(host, outcome, said):
    status, out, _ = backed_up(host, outcome(host))
    assert status == 1
    assert said in out and "nothing was backed up" in out
    assert backups(host) == []


# Publishing (R-DUR-22).


def test_a_name_taken_by_anything_is_passed_over_never_replaced(host):
    host.plant(PUBLISHED, b"an earlier backup")
    host.plant_link(DIR / f"sync-{STAMP}-2.sqlite3", "/etc/shadow")
    host.plant_dir(DIR / f"sync-{STAMP}-3.sqlite3")
    status, out, _ = backed_up(host)
    assert status == 0
    third = DIR / f"sync-{STAMP}-4.sqlite3"
    assert host.read(third) == DB and host.read(PUBLISHED) == b"an earlier backup"
    assert f"Backed up the database to {third}" in out


def test_the_names_a_backup_tries_are_a_hundred():
    tried = backup.names(STAMP)
    assert len(tried) == backup.NAMES == 100
    assert (tried[0], tried[1], tried[-1]) == (
        f"sync-{STAMP}.sqlite3",
        f"sync-{STAMP}-2.sqlite3",
        f"sync-{STAMP}-100.sqlite3",
    )


# Root's copy (R-OTH-10, the PM's decision of 2026-12-08).


def held_open(host, data=DB):
    """A one-off that writes its copy, and a list that gets the copy's
    node: what a process of the image's user that opened it holds."""
    held = []

    def act(options, command):
        writes(host, data)(options, command)
        held.append(host._lookup(work_of(options) / COPY))

    return Outcome(acts=act), held


def on_source_read(host, held, act):
    """Run ``act`` (given the image's user's copy's node) at root's first
    read of that copy, before it; return the sizes of every read of it.
    Once only, so a copy that is not bounded still ends."""
    real = host.fs_read
    reads = []

    def read(fd, size):
        handle = host._handles.get(fd)
        if held and handle and handle[0] is held[0]:
            if not reads:
                act(handle[0])
            reads.append(size)
        return real(fd, size)

    host.fs_read = read
    return reads


def test_a_writer_the_image_held_never_reaches_the_published_file(host):
    # The PM's decision of 2026-12-08: an owner change revokes no
    # descriptor or shared mapping, so root publishes its own file. A
    # process of the image's user holding the copy open from before root
    # read it writes it during the copy's link and after "Backed up".
    outcome, held = held_open(host)
    real = host.fs_link_open

    def link(fd, to_at, to_name):
        held[0].content = b"X" * len(DB)
        return real(fd, to_at, to_name)

    host.fs_link_open = link
    status, out, _ = backed_up(host, outcome)
    assert status == 0, out
    held[0].content = b"Y" * len(DB)
    published = host._lookup(PUBLISHED)
    assert published is not held[0]
    assert host.read(PUBLISHED) == DB
    assert host.stat(PUBLISHED) == ("file", 0o600, 0, 0)
    assert host.fs_lstat(PUBLISHED).st_nlink == 1
    # Its own file is the image's user's still: root never took it.
    assert (held[0].uid, held[0].mode) == (USER, 0o644)


@pytest.mark.parametrize(
    "change",
    [
        lambda node: setattr(node, "content", node.content + b" and more"),
        lambda node: setattr(node, "content", node.content[:-3]),
    ],
    ids=["grows", "shrinks"],
)
@pytest.mark.parametrize("tmpfile", [True, False], ids=["tmpfile", "temporary"])
def test_a_copy_whose_size_changes_while_root_copies_it_is_refused(
    host, change, tmpfile
):
    if not tmpfile:
        without_tmpfile(host)
    outcome, held = held_open(host)
    on_source_read(host, held, change)
    status, out, _ = backed_up(host, outcome)
    assert status == 1
    assert "changed size while root copied it" in out
    assert "own user was still writing it, so nothing was backed up" in out
    assert host.names(DIR) == []


def test_a_copy_cut_short_while_read_then_grown_back_is_refused(host):
    # Shorter while root reads it, its old size again by the second fstat:
    # root's copy is short, and the bytes read say so.
    outcome, held = held_open(host)
    real = host.fs_read
    short = DB[: len(backup.HEADER) + 2]

    def read(fd, size):
        handle = host._handles.get(fd)
        if not (held and handle and handle[0] is held[0]):
            return real(fd, size)
        handle[0].content = short
        try:
            return real(fd, size)
        finally:
            handle[0].content = DB

    host.fs_read = read
    status, out, _ = backed_up(host, outcome)
    assert status == 1
    assert f"changed size while root copied it ({len(DB)} bytes" in out
    assert host.names(DIR) == []


def test_root_reads_the_size_checked_at_the_open_and_no_more(host):
    # The image's user appends once root has opened its copy: root asks
    # for no byte past the size it saw at the open (so a writer that never
    # stops cannot fill DIR's filesystem), then refuses the change.
    outcome, held = held_open(host, DB * 3)
    reads = on_source_read(
        host, held, lambda node: setattr(node, "content", node.content + DB)
    )
    status, out, _ = backed_up(host, outcome)
    assert status == 1 and "changed size" in out
    assert reads == [len(DB) * 3]


def shaped_copy(host, data=DB, **node):
    """A one-off that writes ``data`` as its copy, whose node is then
    given ``node``'s attributes (``allocated``, say)."""

    def act(options, command):
        writes(host, data)(options, command)
        target = host._lookup(work_of(options) / COPY)
        for name, value in node.items():
            setattr(target, name, value)

    return Outcome(acts=act)


# A copy of 32,796 bytes: a sixteenth of it is 2,049.75, so 0 or 2,048
# bytes on the disk would once have been refused as sparse.
BIG = DB + b"p" * 32768


@pytest.mark.parametrize("allocated", [0, 2048])
def test_a_sparse_looking_copy_under_the_cap_is_backed_up(host, allocated):
    # The reviewer's re-check of N2: a copy's blocks (st_blocks) are no
    # sure sign of a hole (ZFS counts them only once its transaction group
    # commits, and compression shrinks a real copy), so a copy with few
    # or no blocks is backed up whole; LARGEST alone bounds what root
    # writes.
    status, out, _ = backed_up(host, shaped_copy(host, BIG, allocated=allocated))
    assert status == 0, out
    assert host.read(PUBLISHED) == BIG


def test_the_cap_is_as_the_spec_says():
    # The refusal's words say 2 GiB; this keeps them true. The image looks first.
    assert backup.LARGEST == dbcopy.LARGEST == 2 * 1024 * 1024 * 1024


@pytest.mark.parametrize("over", [True, False], ids=["over", "at"])
def test_a_copy_larger_than_any_sync_database_is_refused(host, monkeypatch, over):
    # N2: the size is capped, at twice the disk budget's 1 GB (here
    # lowered to the copy's size, or just under it).
    monkeypatch.setattr(backup, "LARGEST", len(DB) - over)
    status, out, _ = backed_up(host)
    if not over:
        assert status == 0, out
        return
    assert status == 1
    # Note 2 of the reviewer's re-check: the size and the limit, plainly.
    assert f"The database is {len(DB)} bytes (its copy {DIR}/" in out
    assert (
        f"); backups are limited to 2 GiB ({len(DB) - 1} bytes), so it cannot be "
        "backed up with this command. Nothing was backed up."
    ) in out
    assert not any(op[0] == "fs_tmpfile_at" for op in host.operations)
    assert backups(host) == []


def test_the_header_is_checked_on_roots_copy_not_the_image_users(host):
    # The image's user's copy is SQLite's while root opens it and after,
    # but not while root reads it: root's copy is what is checked.
    outcome, held = held_open(host)
    real = host.fs_read

    def read(fd, size):
        node = host._handles[fd][0]
        if held and node is held[0]:
            node.content = b"Z" * len(DB)
            try:
                return real(fd, size)
            finally:
                node.content = DB
        return real(fd, size)

    host.fs_read = read
    status, out, _ = backed_up(host, outcome)
    assert status == 1
    assert "is not an SQLite database; nothing was backed up" in out
    assert host.names(DIR) == []


def without_tmpfile(host, number=errno.EOPNOTSUPP):
    """Make the fake's filesystem one with no O_TMPFILE (``number``)."""

    def tmpfile(at, mode, uid, gid):
        host.operations.append(("fs_tmpfile_at", at, mode, uid, gid))
        raise OSError(number, os.strerror(number))

    host.fs_tmpfile_at = tmpfile


def temporaries(host):
    """Root's temporary copies left in DIR."""
    return [n for n in host.names(DIR) if n.endswith(backup.TEMPORARY)]


@pytest.mark.parametrize("number", [errno.EOPNOTSUPP, errno.EISDIR])
def test_with_no_tmpfile_roots_copy_has_a_temporary_name_removed_once_published(
    host, number
):
    without_tmpfile(host, number)
    status, out, _ = backed_up(host)
    assert status == 0, out
    (made,) = [op for op in host.operations if op[0] == "fs_create_at"]
    (work,) = [op[2] for op in host.operations if op[0] == "fs_mkdir_at"]
    assert made[2:] == (work + backup.TEMPORARY, 0o600, 0, 0)
    assert host.names(DIR) == [PUBLISHED.name]
    assert host.read(PUBLISHED) == DB
    assert host.fs_lstat(PUBLISHED).st_nlink == 1
    # Linked, the temporary name removed, and DIR flushed: every reboot
    # finds the backup and no temporary.
    for rebooted in host.reboots():
        assert rebooted.names(DIR) == [PUBLISHED.name]


def unremovable_temporary(host):
    """Make the removal of root's temporary name fail: the first
    ``fs_unlink_at`` of the run, as nothing is unlinked before it."""
    without_tmpfile(host)
    fail_first(host, "fs_unlink_at", errno.EBUSY)


def test_a_temporary_name_that_cannot_be_removed_is_named_and_kept_published(host):
    # N1 of the independent review: the file then has two names, both
    # root's, in DIR; the published one stays, and the other is named.
    unremovable_temporary(host)
    status, out, _ = backed_up(host)
    assert status == 0, out
    (work,) = [op[2] for op in host.operations if op[0] == "fs_mkdir_at"]
    temporary = DIR / (work + backup.TEMPORARY)
    assert host.read(PUBLISHED) == DB
    assert host.stat(PUBLISHED) == ("file", 0o600, 0, 0)
    assert host._lookup(temporary) is host._lookup(PUBLISHED)
    assert (
        f"Note: root's temporary name {temporary} could not be removed (failed); "
        f"it is a second name of {PUBLISHED}, root's, 0600: remove that name."
    ) in out
    assert f"Backed up the database to {PUBLISHED}" in out
    for rebooted in host.reboots():
        assert rebooted.read(PUBLISHED) == DB


def test_a_kept_copys_temporary_name_that_cannot_be_removed_is_named(host):
    unremovable_temporary(host)
    every_name_taken(host)
    status, out, _ = backed_up(host)
    assert status == 1
    kept = DIR / backup.names(STAMP, backup.RECOVERY)[0]
    (work,) = [op[2] for op in host.operations if op[0] == "fs_mkdir_at"]
    temporary = DIR / (work + backup.TEMPORARY)
    assert (
        f"root's checked copy is kept at {kept} (root's, 0600); root's temporary "
        f"name {temporary} could not be removed (failed); it is a second name of "
        f"{kept}"
    ) in out
    assert host._lookup(temporary) is host._lookup(kept)


def test_a_temporary_left_after_a_failure_is_named(host):
    # A failure before the link (a size that changed), then the removal of
    # the temporary failing too: the leftover is named, never silent.
    unremovable_temporary(host)
    grows_as_read(host)
    status, out, _ = backed_up(host)
    assert status == 1
    (temporary,) = temporaries(host)
    assert f"Note: root's temporary copy {DIR / temporary} could not be removed" in out


def test_a_tmpfile_failing_otherwise_makes_no_temporary(host):
    without_tmpfile(host, errno.EIO)
    status, out, _ = backed_up(host)
    assert status == 1
    assert f"Could not make root's copy of the backup in {DIR}" in out
    assert not [op for op in host.operations if op[0] == "fs_create_at"]
    assert backups(host) == [] and temporaries(host) == []


def fsync_fails(host, kind):
    """Make every flush of a descriptor open as ``kind`` fail."""
    real = host.fs_fsync

    def fsync(fd):
        if host._handles[fd][1] == kind:
            raise OSError(errno.EIO, "I/O error")
        return real(fd)

    host.fs_fsync = fsync


def write_fails(host, number):
    """Make every write to root's copy fail with ``number``."""
    real = host.fs_write

    def write(fd, data):
        if host._handles[fd][1] == "rdwr":
            raise OSError(number, os.strerror(number))
        return real(fd, data)

    host.fs_write = write


def every_name_taken(host, *suffixes):
    """Plant a file at every name a backup (and with ``suffixes``, a kept
    copy) could take."""
    for suffix in ("", *suffixes):
        for name in backup.names(STAMP, suffix):
            host.plant(DIR / name, b"taken")


FAILURES = {
    "full": lambda host: write_fails(host, errno.ENOSPC),
    "size": lambda host: grows_as_read(host),
    "not-sqlite": lambda host: host.podman.outcomes.append(
        Outcome(acts=writes(host, data=b"not a database at all"))
    ),
    "not-flushed": lambda host: fsync_fails(host, "rdwr"),
    "names-taken": lambda host: every_name_taken(host, backup.RECOVERY),
    "link": lambda host: fail_first(host, "fs_link_open", errno.EMLINK),
    "dir-not-flushed": lambda host: dir_flush_fails_after_link(host),
}


def grows_as_read(host):
    """A one-off whose copy grows while root reads it."""
    outcome, held = held_open(host)
    on_source_read(
        host, held, lambda node: setattr(node, "content", node.content + b"!")
    )
    host.podman.outcomes.append(outcome)


def dir_flush_fails_after_link(host, kind=None):
    """Make every flush after the first link fail: with ``kind``, only of
    a descriptor open so (``rdwr`` for root's copy, ``dir`` for DIR)."""
    real = host.fs_fsync

    def fsync(fd):
        linked = any(op[0] == "fs_link_open" for op in host.operations)
        if linked and kind in (None, host._handles[fd][1]):
            raise OSError(errno.EIO, "I/O error")
        return real(fd)

    host.fs_fsync = fsync


@pytest.mark.parametrize("failure", list(FAILURES))
def test_roots_temporary_copy_is_removed_on_every_failure(host, failure):
    without_tmpfile(host)
    FAILURES[failure](host)
    status, out, _ = backed_up(host)
    assert status == 1, out
    assert any(op[0] == "fs_create_at" for op in host.operations)
    assert temporaries(host) == []


# Running out of space, and the copies a failure keeps (R-DUR-22).


def vouched_for(out, work):
    """Whether a message says a name in the working directory holds the
    backup: every mention of it must say it is unverified."""
    shown = str(DIR / work / COPY)
    return any(
        not rest.startswith((", unverified", " promptly"))
        for rest in out.split(shown)[1:]
    )


@pytest.mark.parametrize("number", [errno.ENOSPC, errno.EDQUOT])
@pytest.mark.parametrize("tmpfile", [True, False], ids=["tmpfile", "temporary"])
def test_a_full_filesystem_publishes_nothing_and_says_it_needs_twice_the_size(
    host, number, tmpfile
):
    if not tmpfile:
        without_tmpfile(host)
    write_fails(host, number)
    status, out, _ = backed_up(host)
    assert status == 1
    assert os.strerror(number) in out
    assert (
        f"{DIR}'s filesystem needs about twice the backup's size free while a "
        "backup runs"
    ) in out
    assert f"this backup is {len(DB)} bytes" in out
    assert "nothing was published" in out
    (work,) = work_dirs(host)
    # N7 of the independent review: the copy left keeps the filesystem
    # full, which the portal may share, so it is named for prompt removal.
    assert (
        f"Remove {DIR / work / COPY} promptly once you have looked at it: while "
        f"it is there, {DIR}'s filesystem stays full, and if Sync's data is on "
        "that filesystem too, the portal cannot write."
    ) in out
    # Root's copy failed, so the image's user's is what is left, said as
    # unverified, never as the backup.
    assert f"Sync's own user's copy is left at {DIR / work / COPY}, unverified" in out
    assert "it may not be this backup" in out
    assert not vouched_for(out, work)
    assert host.read(DIR / work / COPY) == DB
    assert backups(host) == [] and temporaries(host) == []


def kept_copy(host, out):
    """The copy a failure kept, once the message names it: root's 0600,
    whole, at the first recovery name, not the image's user's file."""
    kept = DIR / backup.names(STAMP, backup.RECOVERY)[0]
    assert f"root's checked copy is kept at {kept} (root's, 0600)" in out
    assert host.read(kept) == DB and host.stat(kept) == ("file", 0o600, 0, 0)
    assert host.fs_lstat(kept).st_nlink == 1
    # Kept by root, so the image's user's copy and its directory go.
    assert work_dirs(host) == [] and temporaries(host) == []
    return kept


def test_with_every_name_taken_roots_copy_is_kept_and_named(host):
    every_name_taken(host)
    status, out, _ = backed_up(host)
    assert status == 1
    assert (
        f"Every backup name from sync-{STAMP}.sqlite3 to sync-{STAMP}-100.sqlite3"
        in out
    )
    kept = kept_copy(host, out)
    assert {host.read(DIR / n) for n in backup.names(STAMP)} == {b"taken"}
    # R-DUR-22: the kept copy is on the disk: every reboot finds it whole,
    # root's.
    survives_every_reboot(host, kept)


def test_a_kept_copy_is_flushed_again_after_its_link_then_dir(host):
    # N5 of the independent review, for a kept copy as for a published
    # one: root's copy, then DIR, after the link that names it.
    every_name_taken(host)
    backed_up(host)
    names = host.operation_names()
    linked = len(names) - 1 - names[::-1].index("fs_link_open")
    after = [op for op in host.operations[linked:] if op[0] == "fs_fsync"]
    copy, directory = host.operations[linked][1:3]
    assert [op[1] for op in after[:2]] == [copy, directory]


def survives_every_reboot(host, kept):
    """Every state a reboot could find holds ``kept`` whole, root's 0600."""
    for rebooted in host.reboots():
        assert rebooted.read(kept) == DB
        assert rebooted.stat(kept) == ("file", 0o600, 0, 0)


def test_the_kept_copy_is_never_a_name_the_image_user_can_change(host):
    # The review's case (round 2): the copy moved aside and a link planted
    # at its name, after root opened it, and every name taken. What is
    # named is root's own copy, never the planted link.
    host.plant("/etc/shadow", b"secret", mode=0o640)
    outcome, held = held_open(host)

    def swap(node):
        (work,) = work_dirs(host)
        entries = host._lookup(DIR / work).entries
        if COPY in entries and entries[COPY] is node:
            entries["aside"] = entries.pop(COPY)
            host.plant_link(DIR / work / COPY, "/etc/shadow")

    on_source_read(host, held, swap)
    every_name_taken(host)
    status, out, _ = backed_up(host, outcome)
    assert status == 1
    kept = kept_copy(host, out)
    assert host._lookup(kept) is not held[0]
    # Neither the planted link nor the working directory is named.
    (work,) = [op[2] for op in host.operations if op[0] == "fs_mkdir_at"]
    assert str(DIR / work) not in out and "/etc/shadow" not in out


def test_with_no_root_name_free_the_image_users_copy_is_said_unverified(host):
    # The same, with every recovery name taken too: root's copy cannot be
    # kept, so the message says plainly that what is left may not be the
    # backup, never that it holds it.
    host.plant("/etc/shadow", b"secret", mode=0o640)
    outcome, held = held_open(host)

    def swap(node):
        (work,) = work_dirs(host)
        entries = host._lookup(DIR / work).entries
        if COPY in entries and entries[COPY] is node:
            entries["aside"] = entries.pop(COPY)
            host.plant_link(DIR / work / COPY, "/etc/shadow")

    on_source_read(host, held, swap)
    every_name_taken(host, backup.RECOVERY)
    status, out, _ = backed_up(host, outcome)
    assert status == 1
    (work,) = work_dirs(host)
    assert f"Sync's own user's copy is left at {DIR / work / COPY}, unverified" in out
    assert "it may not be this backup; check it before relying on it" in out
    assert not vouched_for(out, work)
    assert "kept at" not in out
    assert host.read("/etc/shadow") == b"secret"


def test_the_working_directorys_name_is_flushed_as_it_is_made(host):
    backed_up(host)
    made = host.operation_names().index("fs_mkdir_at")
    following = host.operations[made + 1 : made + 3]
    assert [op[0] for op in following] == ["fs_fstat", "fs_fsync"]
    # DIR's descriptor: the one the working directory was made in.
    assert following[1][1] == host.operations[made][1]


def test_a_backup_directory_that_cannot_be_flushed_first_backs_up_nothing(host):
    real = host.fs_fsync

    def fsync(fd):
        raise OSError(errno.EIO, "I/O error")

    host.fs_fsync = fsync
    status, out, _ = backed_up(host)
    host.fs_fsync = real
    assert status == 1
    assert f"Could not flush {DIR} to the disk" in out
    assert "nothing was backed up" in out
    assert host.podman.started == []
    assert backups(host) == [] and work_dirs(host) == []


def fail_first(host, name, number=errno.EIO):
    """Make the first call of the primitive ``name`` fail with ``number``."""
    real = getattr(host, name)
    calls = []

    def failing(*args):
        calls.append(args)
        if len(calls) == 1:
            raise OSError(number, "failed")
        return real(*args)

    setattr(host, name, failing)


def test_a_link_that_fails_otherwise_keeps_roots_copy_and_names_it(host):
    fail_first(host, "fs_link_open", errno.EMLINK)
    status, out, _ = backed_up(host)
    assert status == 1
    assert f"Could not publish the backup in {DIR} (failed)" in out
    kept_copy(host, out)
    assert [n for n in backups(host) if backup.RECOVERY not in n] == []


def test_roots_copy_that_cannot_be_flushed_is_never_published(host):
    fsync_fails(host, "rdwr")
    status, out, _ = backed_up(host)
    assert status == 1
    assert "Could not flush root's copy of the backup to the disk" in out
    assert "nothing was published" in out
    (work,) = work_dirs(host)
    assert f"Sync's own user's copy is left at {DIR / work / COPY}, unverified" in out
    assert backups(host) == []


@pytest.mark.parametrize("kind", ["rdwr", "dir"], ids=["roots-copy", "dir"])
def test_a_backup_that_cannot_be_flushed_after_its_link_says_not_to_rely_on_it(
    host, kind
):
    # Root's copy is flushed again after the link (its link count), then
    # DIR: either failing names what was not flushed.
    dir_flush_fails_after_link(host, kind)
    status, out, _ = backed_up(host)
    assert status == 1
    failed = PUBLISHED if kind == "rdwr" else DIR
    assert f"The backup is at {PUBLISHED}, but {failed} could not be flushed" in out
    assert "do not rely on it, make another" in out
    assert "Backed up" not in out
    assert host.read(PUBLISHED) == DB
    assert host.stat(PUBLISHED) == ("file", 0o600, 0, 0)


def test_a_backup_whose_copy_is_slower_than_its_limit_is_stopped(host):
    outcome, held = held_open(host)

    def late(node):
        host.clock.now += backup.LIMIT + 1

    on_source_read(host, held, late)
    status, out, _ = backed_up(host, outcome)
    assert status == 1
    assert "root's copy of the backup did not finish within its limit" in out
    assert "nothing was published" in out
    assert backups(host) == []


@pytest.mark.parametrize("tmpfile", [True, False], ids=["tmpfile", "temporary"])
def test_a_signal_during_roots_copy_ends_it_between_chunks(host, tmpfile):
    # N6 of the independent review: HUP, INT or TERM ends the copy after
    # the chunk in hand, and cleanup runs as after any failure: nothing
    # published, no temporary, the working directory removed.
    if not tmpfile:
        without_tmpfile(host)
    supervisor = Supervisor(Fake(), None, held=())
    big = DB + b"p" * (2 * durable.CHUNK)
    outcome, held = held_open(host, big)
    reads = on_source_read(
        host, held, lambda node: supervisor.interrupts.handle(signal.SIGTERM)
    )
    status, out, _ = backed_up(host, outcome, supervisor=supervisor)
    assert status == 128 + signal.SIGTERM
    assert f"Stopped by signal {signal.SIGTERM.value}; cleaning up." in out
    assert reads == [durable.CHUNK]
    assert host.names(DIR) == []
    assert "Backed up" not in out


# The copy's name after it was opened (R-OTH-11): the image's user owns
# the working directory, so it may change any name there at any moment;
# root reads only through the descriptor it opened.


@pytest.mark.parametrize("original", ["moved", "removed"])
@pytest.mark.parametrize("planted", ["link", "hard link"])
def test_a_copy_swapped_after_it_was_opened_is_still_what_is_copied(
    host, planted, original
):
    theirs = PurePosixPath("/srv/theirs.sqlite3")
    host.plant(theirs, DB + b" and theirs", mode=0o666, uid=USER, gid=USER)
    outcome, held = held_open(host)

    def swap(node):
        (work,) = work_dirs(host)
        entries = host._lookup(DIR / work).entries
        if entries.get(COPY) is not node:
            return
        entries.pop(COPY)
        if original == "moved":
            entries["aside"] = node
        if planted == "link":
            host.plant_link(DIR / work / COPY, theirs)
        else:
            entries[COPY] = host._lookup(theirs)

    on_source_read(host, held, swap)
    status, out, _ = backed_up(host, outcome)
    assert status == 0, out
    assert host.read(PUBLISHED) == DB
    assert host.stat(PUBLISHED) == ("file", 0o600, 0, 0)
    assert host._lookup(PUBLISHED) is not host._lookup(theirs)
    assert host.stat(theirs) == ("file", 0o666, USER, USER)
    assert host.read(theirs) == DB + b" and theirs"


@pytest.mark.parametrize("removable", [True, False], ids=["removed", "left"])
def test_a_new_name_that_is_not_roots_copy_is_removed_and_said(host, removable):
    # A link primitive that resolved a name after all: the new name is
    # checked against root's copy held (device and inode), never trusted.
    host.plant("/srv/theirs", DB, mode=0o666, uid=USER, gid=USER)

    def link(fd, to_at, to_name):
        host._dir(to_at).entries[to_name] = host._lookup("/srv/theirs")

    host.fs_link_open = link
    if not removable:
        fail_first(host, "fs_unlink_at", errno.EROFS)
    status, out, _ = backed_up(host)
    assert status == 1
    assert (
        f"The new backup name {PUBLISHED} did not reach root's copy of the backup"
        in out
    )
    if removable:
        assert "so it was removed; nothing was published" in out
        assert PUBLISHED.name not in host.names(DIR)
    else:
        assert "it could not be removed: remove it and never use it" in out
    # The same primitive cannot keep root's copy either: what is left is
    # said unverified.
    (work,) = work_dirs(host)
    assert not vouched_for(out, work)
    assert f"left at {DIR / work / COPY}, unverified" in out


def test_roots_copy_with_another_name_once_linked_is_never_published(host):
    # Root made its copy with one name, in a directory only root can
    # change: another name is something nothing here did, and refused.
    real = host.fs_link_open

    def link(fd, to_at, to_name):
        real(fd, to_at, to_name)
        host._lookup(DIR).entries["extra"] = host._handles[fd][0]

    host.fs_link_open = link
    status, out, _ = backed_up(host)
    assert status == 1
    assert f"had 2 names once linked to {PUBLISHED}, not one" in out
    assert "so that name was removed; nothing was published" in out
    assert PUBLISHED.name not in host.names(DIR)
    (work,) = work_dirs(host)
    assert not vouched_for(out, work)


# A one-off that does not end cleanly, and cleanup.


def test_a_failed_backup_one_off_publishes_nothing_and_leaves_nothing(host):
    status, out, _ = backed_up(
        host, Outcome(1, b"CommandError: disk full\n", acts=writes(host), leaves=True)
    )
    assert status == 1
    assert "CommandError: disk full" in out
    assert "The backup failed (status 1); no backup was made." in out
    assert backups(host) == [] and work_dirs(host) == []
    assert host.podman.containers == {}


def test_a_backup_one_off_stopped_at_its_limit_publishes_nothing(host):
    status, _, _ = backed_up(
        host, Outcome(timed_out=True, acts=writes(host), leaves=True)
    )
    assert status == 1
    assert backups(host) == [] and work_dirs(host) == []
    assert host.podman.containers == {}


def test_a_backup_whose_one_off_name_is_taken_runs_nothing_and_leaves_nothing(host):
    # The container with the name is another's, never removed; the working
    # directory, made for a one-off that never ran, is.
    taking_the_name(host)
    status, out, _ = backed_up(host)
    assert status == oneoff.FAILED
    assert "appeared after this command" in out
    assert backups(host) == [] and work_dirs(host) == []
    assert looked_for(host) in host.podman.containers


def test_an_interrupted_backup_leaves_no_file_of_a_backups_name(host):
    supervisor = Supervisor(Fake(), None, held=())
    supervisor.interrupts.handle(signal.SIGTERM)
    outcome = Outcome(
        acts=writes(host, data=DB[:5]), raises=Interrupted(signal.SIGTERM)
    )
    status, out, _ = backed_up(host, outcome, supervisor=supervisor)
    assert status == 128 + signal.SIGTERM
    assert backups(host) == [] and work_dirs(host) == []


def test_a_working_directory_the_one_off_may_still_use_is_left_and_named(host):
    host.podman.scripted["rm"] = [Outcome(2, b"Error: device busy\n")]
    status, out, _ = backed_up(host, Outcome(3, acts=writes(host), leaves=True))
    assert status == 3
    (work,) = work_dirs(host)
    assert f"Left the backup's working directory {DIR / work}, as its one-off" in out
    assert backup.SIGNED_IN in out
    assert host.read(DIR / work / COPY) == DB


def test_cleanup_removes_only_files_and_names_what_it_cannot(host):
    def act(options, command):
        writes(host)(options, command)
        host.place(work_of(options) / "sync.sqlite3-journal", b"", uid=USER, gid=USER)
        host.plant_dir(work_of(options) / "nested", uid=USER, gid=USER)

    status, out, _ = backed_up(host, Outcome(1, acts=act))
    assert status == 1
    (work,) = work_dirs(host)
    assert host.names(DIR / work) == ["nested"]
    assert f"Left the backup's working directory {DIR / work}" in out
    assert backup.SIGNED_IN in out


def test_cleanup_never_removes_a_directory_that_took_the_working_directorys_name(
    host,
):
    # Defence in depth: in a trusted DIR only root could swap the name,
    # but cleanup removes by name only the directory it made. The empty
    # stand-in would go to a removal by name alone.
    def act(options, command):
        writes(host)(options, command)
        work = work_of(options)
        entries = host._lookup(DIR).entries
        entries[work.name + ".old"] = entries.pop(work.name)
        host.plant_dir(work, mode=0o700, uid=USER, gid=USER)

    status, out, _ = backed_up(host, Outcome(1, acts=act))
    assert status == 1
    (work,) = [n for n in work_dirs(host) if not n.endswith(".old")]
    assert host.names(DIR / work) == []
    assert f"Left the backup's working directory {DIR / work}" in out
    assert backup.SIGNED_IN in out


def test_other_backups_working_directories_are_named_never_removed(host):
    other = DIR / f"{backup.WORK_PREFIX}77-{'ab' * 8}"
    host.plant_dir(other, mode=0o700, uid=USER, gid=USER)
    host.plant(other / COPY, DB[:4], uid=USER, gid=USER)
    status, out, _ = backed_up(host)
    assert status == 0
    assert f"Note: {other} is another backup's working directory" in out
    assert backup.SIGNED_IN in out
    assert host.read(other / COPY) == DB[:4]


# The keys (R-OTH-10).


def test_the_keys_are_named_from_their_files_never_read(host):
    backed_up(host)
    keyring = str(paths.KEYRING)
    assert not [
        op
        for op in host.operations
        if op[0] == "fs_open_read" and keyring in str(op[1])
    ]
    assert not [
        op
        for op in host.operations
        if op[0] == "fs_open_read_at" and op[2].endswith(".key")
    ]


@pytest.mark.parametrize("keys", ["empty", "missing"])
def test_a_backup_with_no_key_to_read_it_says_so_and_fails(host, keys):
    for name in host.names(paths.KEYRING):
        del host._lookup(paths.KEYRING).entries[name]
    if keys == "missing":
        del host._lookup(paths.CONFIG_DIR).entries["keys"]
    status, out, _ = backed_up(host)
    assert status == 1
    assert "WARNING: the keyring /etc/parishkit-sync/keys holds no key" in out
    assert host.read(PUBLISHED) == DB


# Hold mode: the backup's calls, and nothing wider (R-OTH-4, R-OTH-12).

NAME = backup.work_name(LEFT)
WORK = str(DIR / NAME)


def with_work(host, work=WORK, mode=0o700, uid=USER, gid=USER):
    """Put a working directory at ``work`` as a backup makes it (the
    image's user's, 0700, unless told otherwise), with any directory above
    it that the host lacks (root's, 0755); return the host."""
    host.plant_dir(work, mode=mode, uid=uid, gid=gid)
    return host


def shape(one_off=LEFT, work=WORK):
    """What ``backup_call`` writes for ``one_off`` and the working
    directory ``work``, on a host where that is as a backup makes it."""
    store = with_work(ready(), work).durable()
    return backup.backup_call("parishkit-sync backup", one_off, IMAGE, work, store).argv


HELD_BACKUP = shape()

# Working directories a held backup call may name that are not a backup's
# (S1 of the independent review), each unlike WORK in one thing only:
# planted by ``hold_ready``.
HOSTILE = {
    "untrusted-above": f"/srv/open/inner/{NAME}",
    "link-on-the-way": f"/srv/linked/{NAME}",
    "parent-holds-more": f"/srv/shared/{NAME}",
    "parent-0750": f"/srv/wide/{NAME}",
    "parent-group-not-root": f"/srv/grouped/{NAME}",
    "parent-in-state": f"{paths.STATE_DIR}/backups/{NAME}",
    "owner-root": f"/srv/owned/{NAME}",
    "group-root": f"/srv/group/{NAME}",
    "mode-0750": f"/srv/moded/{NAME}",
    "mode-setgid": f"/srv/setgid/{NAME}",
    "missing": f"/srv/empty/{NAME}",
    "a-link": f"/srv/pointing/{NAME}",
}


def hold_ready(host):
    """Plant WORK, as the flow has it while its one-off runs, another
    one-off's working directory beside it (a killed backup's leftover),
    and every one of ``HOSTILE``; return the host."""
    with_work(host)
    with_work(host, DIR / backup.work_name(OTHER_TOKEN))
    for parent in ("/srv/open/inner", "/srv/shared", "/srv/owned", "/srv/group"):
        host.plant_dir(parent, mode=0o700)
    host._lookup("/srv/open").mode = 0o777
    with_work(host, HOSTILE["untrusted-above"])
    host.plant_link("/srv/linked", DIR)
    host.plant("/srv/shared/notes.txt", b"not a backup")
    with_work(host, HOSTILE["parent-holds-more"])
    host.plant_dir("/srv/wide", mode=0o750)
    with_work(host, HOSTILE["parent-0750"])
    host.plant_dir("/srv/grouped", mode=0o700, gid=USER)
    with_work(host, HOSTILE["parent-group-not-root"])
    host.plant_dir(paths.STATE_DIR / "backups", mode=0o700)
    with_work(host, HOSTILE["parent-in-state"])
    with_work(host, HOSTILE["owner-root"], uid=0, gid=0)
    with_work(host, HOSTILE["group-root"], gid=0)
    host.plant_dir("/srv/moded", mode=0o700)
    with_work(host, HOSTILE["mode-0750"], mode=0o750)
    host.plant_dir("/srv/setgid", mode=0o700)
    with_work(host, HOSTILE["mode-setgid"], mode=0o2700)
    host.plant_dir("/srv/empty", mode=0o700)
    host.plant_dir("/srv/pointing", mode=0o700)
    host.plant_link(HOSTILE["a-link"], WORK)
    return host


VOLUME_AT = HELD_BACKUP.index(f"{WORK}:{paths.IMAGE_BACKUP}")
AT_IMAGE = HELD_BACKUP.index(IMAGE)
NETWORK_AT = HELD_BACKUP.index("--network") + 1
OTHER_TOKEN = f"{oneoff.PREFIX}4321-{'cd' * 8}"


def test_hold_mode_accepts_every_call_the_backup_flow_holds(host):
    # Each call the flow holds, its one-off and, after an end that is not
    # clean, its removal, checked by hold mode as the flow makes it, with
    # the host as it is then (the working directory there, as made).
    fake, store = holding(host)
    real = host.run
    accepted = []

    def run(call):
        if call.locks:
            arguments = list(call.argv[len(LAUNCHER) :])
            found = tool.held_call(arguments, fake, store).argv
            assert found == oneoff.program(call)
            accepted.append(found[1])
        return real(call)

    host.run = run
    status, _, _ = backed_up(host, Outcome(3, acts=writes(host), leaves=True))
    assert status == 3
    assert accepted == ["run", "rm"]


def test_hold_mode_accepts_the_backups_shape(host):
    with_work(host)
    fake, store = holding(host)
    arguments = holder_arguments(*HELD_BACKUP)
    assert tool.held_call(arguments, fake, store).argv == HELD_BACKUP


def generic_backup():
    """A backup as command_call would write any other command: Sync's
    network, the keyring and a caller's path, which the flow never runs."""
    return oneoff.run_call(
        "x",
        LEFT,
        IMAGE,
        tool.options("setup"),
        ("--keyring-dir", str(paths.KEYRING), "backup", "/parishkit/sync/x.sqlite3"),
        5.0,
    ).argv


def volume(source, target=paths.IMAGE_BACKUP, suffix=""):
    """HELD_BACKUP with its working directory's mount replaced."""
    return widened(HELD_BACKUP, VOLUME_AT, f"{source}:{target}{suffix}", drop=1)


WIDENINGS = [
    # A caller's argument after Sync's, or another path for Sync's backup.
    (*HELD_BACKUP, "--extra"),
    widened(HELD_BACKUP, AT_IMAGE + 2, "/parishkit/backup/other.sqlite3", drop=1),
    widened(HELD_BACKUP, AT_IMAGE + 2, "/parishkit/sync/sync.sqlite3", drop=1),
    widened(HELD_BACKUP, AT_IMAGE + 1, "restore", drop=1),
    # Another source for the working directory's mount.
    volume("/etc"),
    volume("/"),
    volume(
        f"/var/lib/containers/storage/volumes/parishkit-sync-data/{backup.work_name(LEFT)}x"
    ),
    volume(str(DIR / backup.work_name(OTHER_TOKEN))),
    volume(f"srv/backups/{backup.work_name(LEFT)}"),
    volume(f"/srv/backups/../backups/{backup.work_name(LEFT)}"),
    volume(f"//srv/backups/{backup.work_name(LEFT)}"),
    volume(f"/srv/a,b/{backup.work_name(LEFT)}"),
    volume(f"{WORK}/"),
    # A working directory of the right name that is not a backup's on the
    # host (``hold_ready``): above it a directory others may write, or a
    # link; its parent not a dedicated backup directory; it not the image
    # user's, not 0700, missing, or a link.
    *(volume(work) for work in HOSTILE.values()),
    # The mount elsewhere, read-only, or not there at all.
    volume(WORK, "/parishkit/sync"),
    volume(WORK, suffix=":ro"),
    widened(HELD_BACKUP, VOLUME_AT - 1, drop=2),
    # Anything more: the keyring, the static volume, another mount.
    widened(HELD_BACKUP, AT_IMAGE, "--volume", f"{paths.KEYRING}:{paths.KEYRING}:ro"),
    widened(HELD_BACKUP, AT_IMAGE, "--volume", f"{paths.KEYRING}:{paths.KEYRING}:rw"),
    widened(
        HELD_BACKUP,
        AT_IMAGE,
        "--volume",
        "parishkit-sync-static:/parishkit/sync/static",
    ),
    widened(HELD_BACKUP, AT_IMAGE, "--volume", "/:/host"),
    widened(HELD_BACKUP, AT_IMAGE, "--interactive", "--tty"),
    # A network, sync.yaml writable, another image.
    widened(HELD_BACKUP, NETWORK_AT, "parishkit-sync", drop=1),
    widened(HELD_BACKUP, NETWORK_AT, "host", drop=1),
    widened(
        HELD_BACKUP,
        VOLUME_AT - 2,
        f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}",
        drop=1,
    ),
    widened(
        HELD_BACKUP, AT_IMAGE, "docker.io/library/caddy@sha256:" + "c" * 64, drop=1
    ),
    # The shape command_call would give backup, and the installer's restore.
    generic_backup(),
    backup.restore_call("x", LEFT, IMAGE).argv,
]


@pytest.mark.parametrize("argv", WIDENINGS)
def test_hold_mode_refuses_every_widening_of_the_backups_shape(host, argv):
    hold_ready(host)
    fake, store = holding(host)
    status, said = refused(fake, store, holder_arguments(*argv))
    assert status == tool.USAGE_STATUS
    assert NOT_HELD in said


@pytest.mark.parametrize("unseen", ["dir", "work"])
def test_hold_mode_refuses_a_working_directory_it_cannot_look_at(host, unseen):
    # Note 1 of the reviewer's re-check: an fstat that fails (EIO) on DIR,
    # in the walk to it, or on the working directory, is a refusal like
    # any other, said as hold mode's usage refusal, never a traceback.
    with_work(host)
    fake, store = holding(host)
    node = host._lookup(DIR if unseen == "dir" else WORK)
    real = host.fs_fstat

    def fstat(fd):
        if host._handles[fd][0] is node:
            raise OSError(errno.EIO, "Input/output error")
        return real(fd)

    host.fs_fstat = fstat
    with pytest.raises(ValueError, match="could not be looked at"):
        backup.backup_call("x", LEFT, IMAGE, WORK, store)
    status, said = refused(fake, store, holder_arguments(*HELD_BACKUP))
    assert status == tool.USAGE_STATUS
    assert NOT_HELD in said


def test_the_backup_widenings_pass_oneoff_check():
    # So the refusals above are the flow's shape's own, not the run-time
    # check's: every widening gets past it.
    for argv in WIDENINGS:
        oneoff.check(supervise.Call("x", argv, 5.0, 1.0))


def test_the_restore_is_never_a_call_the_host_command_holds(host):
    # The host command never restores (R-OTH-12), so its holder mode
    # never accepts restore_call.
    fake, store = holding(host)
    assert not tool.flow_holds(backup.restore_call("x", LEFT, IMAGE).argv, store)


# The builders.


@pytest.mark.parametrize(
    "work",
    [
        "/srv/backups/" + backup.work_name(OTHER_TOKEN),
        "srv/backups/" + backup.work_name(LEFT),
        "/srv/../srv/" + backup.work_name(LEFT),
        "/srv/a:b/" + backup.work_name(LEFT),
        "/srv/backups/" + backup.work_name(LEFT) + "/",
        "/srv/backups",
        None,
    ],
)
def test_a_backup_call_is_built_only_for_its_own_working_directory(work):
    store = hold_ready(ready()).durable()
    with pytest.raises(ValueError, match="not this backup's working directory"):
        backup.backup_call("x", LEFT, IMAGE, work, store)


@pytest.mark.parametrize(
    ("hostile", "why"),
    [
        ("untrusted-above", "/srv/open is writable by others than root (mode 0777)"),
        ("link-on-the-way", "/srv/linked is a link, which is never followed"),
        ("parent-holds-more", "/srv/shared holds notes.txt, which is not a backup's"),
        ("parent-0750", "/srv/wide is 0:0 with mode 0750, not root:root"),
        ("parent-group-not-root", f"/srv/grouped is 0:{USER} with mode 0700"),
        ("parent-in-state", f"is in {paths.STATE_DIR}, which is the system's"),
        ("owner-root", "it belongs to 0:0, not Sync's own user"),
        ("group-root", f"it belongs to {USER}:0, not Sync's own user"),
        ("mode-0750", "its mode is 0750, not 0700"),
        ("mode-setgid", "its mode is 2700, not 0700"),
        ("missing", "it could not be opened"),
        ("a-link", "it could not be opened"),
    ],
)
def test_a_backup_call_names_why_a_working_directory_is_not_a_backups(hostile, why):
    # S1 of the independent review: each refused for its own reason, so
    # no check stands in for another.
    store = hold_ready(ready()).durable()
    with pytest.raises(ValueError, match="not this backup's working directory") as no:
        backup.backup_call("x", LEFT, IMAGE, HOSTILE[hostile], store)
    assert why in str(no.value)


def test_a_backup_call_checks_the_working_directory_through_descriptors(host):
    # Walked to from "/", the parent listed through its descriptor, and the
    # working directory opened from it with no link followed: nothing by
    # a path the primitives would resolve again.
    store = with_work(host).durable()
    host.operations.clear()
    backup.backup_call("x", LEFT, IMAGE, WORK, store)
    used = host.operation_names()
    assert used.count("fs_open_dir") == len(PurePosixPath(WORK).parts)
    assert "fs_list_dir" in used
    assert not {"fs_list", "fs_lstat", "fs_open_read"} & set(used)


def test_the_mounted_working_directory_is_read_from_its_target_only():
    assert backup.mounted_work(HELD_BACKUP[1:]) == WORK
    assert backup.mounted_work(volume(WORK, "/parishkit/sync")[1:]) is None
    assert backup.mounted_work(("run", "--volume")) is None


def test_a_working_directorys_name_is_its_one_offs():
    assert backup.work_name(LEFT) == ".parishkit-sync-backup.77-00000000000000ff"
    with pytest.raises(ValueError):
        backup.work_name("parishkit-sync")


# The restore one-off the installer uses (R-OTH-12, 7.6).

ROLLBACK_COPY = paths.ROLLBACK_DIR / "copy.sqlite3"


def staged_host():
    """An installed fake host with a rollback copy, root's 0600."""
    host = installed()
    host.plant(ROLLBACK_COPY, DB)
    return host


def test_the_restore_one_off_has_no_network_or_keyring_and_reads_its_copy_read_only():
    argv = backup.restore_call("restoring the database", LEFT, IMAGE).argv
    assert argv[argv.index("--network") + 1] == "none"
    volumes = [argv[i + 1] for i, a in enumerate(argv) if a == "--volume"]
    assert volumes == [
        f"parishkit-sync-data:{paths.IMAGE_DATA}",
        f"{paths.SYNC_YAML}:{paths.IMAGE_SYNC_YAML}:ro",
        f"{paths.RESTORING}:{paths.IMAGE_RESTORE}:ro",
    ]
    assert argv[argv.index(IMAGE) + 1 :] == ("restore", str(paths.IMAGE_RESTORE / COPY))
    oneoff.check(supervise.Call("x", argv, 5.0, 1.0))


def test_a_restore_stages_its_copy_readable_but_not_writable_by_syncs_user():
    host = staged_host()
    backup.stage_restore(host.durable(), ROLLBACK_COPY)
    assert host.stat(paths.RESTORING) == ("dir", 0o750, 0, USER)
    assert host.stat(paths.RESTORE_COPY) == ("file", 0o440, 0, USER)
    assert host.read(paths.RESTORE_COPY) == DB
    # Made with its owner and mode, never changed after.
    assert not [op for op in host.operations if op[0] == "fs_take"]
    assert ("fs_create", paths.RESTORE_COPY, 0o440, 0, USER) in host.operations


def test_the_staged_copy_is_what_the_restore_one_off_runs_on():
    host = staged_host()
    backup.stage_restore(host.durable(), ROLLBACK_COPY)
    result = host.run(backup.restore_call("restoring the database", LEFT, IMAGE))
    assert result.ended.status == 0
    ((_, _, options, command, _),) = host.podman.started
    assert f"{paths.RESTORING}:{paths.IMAGE_RESTORE}:ro" in options["--volume"]
    assert command == ("restore", str(paths.IMAGE_RESTORE / COPY))
    backup.clear_restoring(host.durable())
    assert "restoring" not in host.names(paths.STATE_DIR)


def test_a_file_that_is_not_sqlite_is_refused_before_copying():
    host = staged_host()
    host.plant(ROLLBACK_COPY, b"not a database at all")
    with pytest.raises(backup.RestoreError, match="is not an SQLite database"):
        backup.stage_restore(host.durable(), ROLLBACK_COPY)
    assert "restoring" not in host.names(paths.STATE_DIR)


def test_the_staged_copy_and_its_name_are_on_the_disk():
    host = staged_host()
    backup.stage_restore(host.durable(), ROLLBACK_COPY)
    assert {r.read(paths.RESTORE_COPY) for r in host.reboots()} == {DB}


@pytest.mark.parametrize("planted", ["link", "file"])
def test_anything_but_a_directory_where_the_restore_stages_is_refused(planted):
    host = staged_host()
    if planted == "link":
        host.plant_link(paths.RESTORING, "/etc")
    else:
        host.plant(paths.RESTORING, b"x")
    with pytest.raises(backup.RestoreError, match="is not the directory a restore"):
        backup.stage_restore(host.durable(), ROLLBACK_COPY)


def test_what_a_restore_left_is_removed_by_name_first():
    host = staged_host()
    host.plant_dir(paths.RESTORING, mode=0o750, gid=USER)
    host.plant(paths.RESTORE_COPY, b"old", mode=0o440, gid=USER)
    backup.stage_restore(host.durable(), ROLLBACK_COPY)
    assert host.read(paths.RESTORE_COPY) == DB


def test_anything_else_where_the_restore_stages_its_copy_is_refused():
    host = staged_host()
    host.plant_dir(paths.RESTORING, mode=0o750, gid=USER)
    host.plant(paths.RESTORING / "other", b"x")
    with pytest.raises(backup.RestoreError, match="which no restore put there"):
        backup.stage_restore(host.durable(), ROLLBACK_COPY)
    assert host.read(paths.RESTORING / "other") == b"x"


def test_a_restores_copy_is_bounded_by_its_limit():
    host = staged_host()
    host.clock.step = 10.0
    with pytest.raises(durable.TimedOut):
        backup.stage_restore(host.durable(), ROLLBACK_COPY, limit=5.0)
    assert "sync.sqlite3" not in host.names(paths.RESTORING)
