"""What the installer changes on the server itself (tier L).

Everything here is the fake host's: its files, its accounts, its table of swap and
its systemd. ``Hook`` is what each function is given, and its ``run`` takes only the
calls that the installer's holder takes, so a call that is not in
``install_server.CALLS`` fails here as on a server. The sweeps cut each function at
every step, and a boot then finds a server that starts.
"""

import contextlib

import pytest
from hosttools.fakefs import PowerCut, token

from parishkit.hosttools.durable import NotFlushed
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Call
from parishkit.sync.host import (
    calls,
    hostfiles,
    install_server,
    oneoff,
    paths,
    preflight,
    state,
)

from .fakepodman import Outcome
from .fakeserver import HEADER, ZEROS
from .synchost import SyncHost

FSTAB = (
    b"# /etc/fstab: static file system information.\n"
    b"UUID=1234-abcd\t/ ext4 errors=remount-ro 0 1\n"
    b"\xff odd, \t but somebody's # x\n"
)
LINE = b"/swapfile.parishkit-sync none swap nofail 0 0\n"
SWAP_ON = ("file", 0o600, 0, 0)


class Hook:
    """What a hook is given. Its ``run`` is the holder's."""

    def __init__(self, host, installed=False):
        self.host, self.notes, self.store = host, [], host.durable()
        self.note = self.notes.append
        self.state = {"release": "sync-v1.2.3"} if installed else {"install_id": "x"}

    def run(self, call):
        """A held call, if the holder takes it."""
        assert install_server.holds(call.argv), call.argv
        return self.host.run(call)


def server(fstab=FSTAB, mode=0o644, gid=0):
    """A stock server with no swap, and nothing of Sync's."""
    host = SyncHost()
    for directory in ("/usr/local/sbin", "/var/lib/parishkit-sync", "/etc"):
        host.plant_dir(directory)
    host.server.in_use()
    if fstab is not None:
        host.plant(paths.FSTAB, fstab, mode, 0, gid)
    return host


@pytest.fixture
def host():
    return server()


def made(host):
    """The names of the programs that were run."""
    return [call.argv[0].rpartition("/")[2] for call in host.calls]


# The calls.


def test_the_holder_takes_each_call_whole_and_nothing_near_it():
    for argv in install_server.CALLS.values():
        assert install_server.holds(argv) and install_server.holds([*argv])
        oneoff.check(Call("x", argv, 5, 1))
        assert argv[0] in map(str, install_server.PROGRAMS)
        # The updater's holder takes none of them.
        assert not calls.holds(argv)
        for near in ((*argv, "x"), ("sudo", *argv), (*argv[:-1], f"{argv[-1]}x")):
            assert not install_server.holds(near)
    assert set(map(str, install_server.PROGRAMS)) == {
        argv[0] for argv in install_server.CALLS.values()
    }
    for argv in (
        ("/usr/sbin/useradd", "alice"),
        ("/usr/sbin/swapon", "--all"),
        ("/usr/sbin/mkswap", "/dev/sda1"),
        ("/usr/bin/systemctl", "--no-block", "disable", "--now", "ssh.service"),
    ):
        assert not install_server.holds(argv)


# The sweep.


def test_what_a_power_cut_left_is_removed_and_nothing_else(host):
    ours = [
        path.with_name(f".{path.name}.{token(7)}.tmp")
        for path in (paths.FSTAB, paths.SWAPFILE, paths.HOLD, paths.STATE)
    ]
    for path in ours:
        host.plant(path, b"x")
    others = ["/etc/.passwd.0000000000000007.tmp", "/.fstab.0000000000000007.tmp"]
    for path in others:
        host.plant(path, b"x")
    link = paths.HOLD.with_name(f".{paths.PENDING.name}.{token(8)}.tmp")
    host.plant_link(link, "/etc/passwd")
    hook = Hook(host)
    hostfiles.sweep(hook)
    assert all(host.stat(path) is None for path in ours)
    assert all(host.stat(path) for path in [*others, link])
    assert host.read(paths.FSTAB) == FSTAB
    assert hook.notes == [
        f"{link} has the name of an unfinished file of Sync's, but is no plain file. "
        "It is left as it is."
    ]


def test_a_sweep_that_cannot_look_refuses_and_removes_nothing(host):
    left = paths.FSTAB.with_name(f".fstab.{token(7)}.tmp")
    host.plant(left, b"x")
    host.plant(paths.LIB_DIR, b"a file")
    with pytest.raises(HookFailed, match="Could not look for unfinished files at /usr"):
        hostfiles.sweep(Hook(host))
    assert host.stat(left)


# The data volume.


def test_data_that_only_podman_knows_refuses_a_first_install(host):
    host.podman.volumes.add(oneoff.DATA_VOLUME)
    before = host.snapshot()
    with pytest.raises(HookFailed) as refused:
        install_server.volume(Hook(host))
    assert refused.value.reason == (
        "Podman has the volume parishkit-sync-data already, so this host holds Sync's "
        f"data. But {paths.STATE}, which says which release that data is, is missing"
    )
    assert refused.value.advice.startswith("Remove nothing. Put back the copy")
    assert refused.value.advice.endswith(state.HELP)
    assert host.snapshot() == before
    host.podman.volumes.clear()
    install_server.volume(Hook(host))


@pytest.mark.parametrize("mark", [paths.HOLD, paths.HOST_FILES, None])
def test_an_install_that_got_to_its_own_files_knows_the_volume_as_its_own(host, mark):
    # And a repair does too.
    host.podman.volumes.add(oneoff.DATA_VOLUME)
    if mark:
        host.plant(mark, b"x")
    install_server.volume(Hook(host, installed=mark is None))
    assert host.calls == []


def test_a_podman_that_does_not_say_refuses(host):
    host.podman.scripted["volume"] = [Outcome(125, b"Error: no")]
    with pytest.raises(HookFailed, match="Could not tell whether the volume"):
        install_server.volume(Hook(host))


# The account.


@pytest.mark.parametrize("has", ["nothing", "the group", "both"])
def test_the_account_and_its_group_are_there_with_syncs_number(host, has):
    if has != "nothing":
        host.getent.groups[paths.ACCOUNT] = 10001
    if has == "both":
        host.getent.accounts[paths.ACCOUNT] = (10001, 10001)
    install_server.account(Hook(host))
    assert host.getent.groups == {"parishkit-sync": 10001}
    assert host.getent.accounts == {"parishkit-sync": (10001, 10001)}
    added = [name for name in made(host) if name != "getent"]
    want = ["groupadd", "useradd"]
    assert added == want[{"nothing": 0, "the group": 1, "both": 2}[has] :]
    # It logs in nowhere, and owns no home.
    (*_, useradd) = [argv for argv in install_server.CALLS.values() if "--uid" in argv]
    assert "--no-create-home" in useradd and "/usr/sbin/nologin" in useradd


def test_a_number_that_somebody_took_since_the_checks_refuses(host):
    host.getent.accounts["alice"] = (10001, 100)
    with pytest.raises(HookFailed, match="uid 10001 belongs to the account alice"):
        install_server.account(Hook(host))
    assert {*made(host)} == {"getent"}


@pytest.mark.parametrize("program", ["groupadd", "useradd"])
def test_an_account_that_cannot_be_added_fails_in_the_programs_words(host, program):
    host.server.scripted[program] = [Outcome(10, b"cannot lock the file")]
    kind = {"groupadd": "group", "useradd": "account"}[program]
    said = f"adding the {kind} parishkit-sync failed: {program} exited with status 10"
    with pytest.raises(HookFailed, match=said):
        install_server.account(Hook(host))
    install_server.account(Hook(host))


def test_an_account_that_is_not_there_after_it_was_added_fails(host):
    host.server.scripted["useradd"] = [Outcome(0)]
    with pytest.raises(HookFailed, match="was added, but passwd does not have it"):
        install_server.account(Hook(host))


# The directories.


def test_the_directories_are_made_and_those_that_are_there_are_left(host):
    host.plant_dir("/usr/local/sbin", mode=0o755)
    host._lookup(paths.HOST_COMMAND.parent).gid = 50
    host.plant_dir(paths.CONFIG_DIR, mode=0o755)
    host._lookup(paths.CONFIG_DIR).mode = 0o700
    install_server.directories(Hook(host))
    for path in (paths.QUADLET_DIR.parent, paths.QUADLET_DIR):
        assert host.stat(path) == ("dir", 0o755, 0, 0)
    assert host.stat(paths.CONFIG_DIR) == ("dir", 0o700, 0, 0)
    assert host.stat(paths.HOST_COMMAND.parent)[3] == 50
    (only,) = host.reboots()
    assert all(only.stat(path) for path in paths.MADE_DIRS)


def test_directories_that_a_killed_run_did_not_flush_are_flushed_by_the_next():
    probe = server()
    install_server.directories(Hook(probe))
    for index in range(len(probe.operations)):
        host = server()
        host.cut_at = index
        with pytest.raises(PowerCut):
            install_server.directories(Hook(host))
        # Killed alone: the kernel has what is not on the disk.
        host.cut_at, host.cut = None, False
        install_server.directories(Hook(host))
        (only,) = host.reboots()
        assert all(only.stat(path) for path in paths.MADE_DIRS)


@pytest.mark.parametrize("mode", [0o755, 0o700, 0o555, 0o1755])
def test_etc_passes_with_any_mode_that_lets_nobody_else_change_it(host, mode):
    host._lookup(paths.FSTAB.parent).mode = mode
    preflight.trusted_paths(host.durable(), *paths.OWN_DIRS)
    install_server.swap(Hook(host))
    assert host.read(paths.FSTAB) == FSTAB + LINE


@pytest.mark.parametrize("change", [{"uid": 1000}, {"mode": 0o775}, {"mode": 0o757}])
def test_etc_that_another_account_can_change_is_refused(host, change):
    for name, value in change.items():
        setattr(host._lookup(paths.FSTAB.parent), name, value)
    with pytest.raises(HookFailed, match="is not one only root can change: /etc "):
        preflight.trusted_paths(host.durable(), *paths.OWN_DIRS)
    with pytest.raises(HookFailed, match="is not one to add a line to: /etc "):
        install_server.swap(Hook(host))
    assert host.stat(paths.SWAPFILE) is None


# The swapfile.


def boot(host):
    """Boot ``host``: whether swap is on then. systemd reads fstab; a swap of a line
    with ``nofail`` that fails is a failed unit, and the boot goes on. The same
    without it would hold up the boot, so any other line fails the test."""
    lines = (host.read(paths.FSTAB) or b"").splitlines(keepends=True)
    ours = [line for line in lines if line.startswith(b"/swapfile.parishkit-sync")]
    assert ours in ([], [LINE])
    there = host.stat(paths.SWAPFILE) and host.read(paths.SWAPFILE)
    on = bool(ours) and there == ZEROS + HEADER
    host.server.in_use(*[paths.SWAPFILE] * on)
    return on


def finished(host):
    """That the server has Sync's swapfile, on and in fstab once."""
    assert host.stat(paths.SWAPFILE) == SWAP_ON
    assert host.read(paths.SWAPFILE) == ZEROS + HEADER
    assert host.read(paths.FSTAB) == FSTAB + LINE
    assert str(paths.SWAPFILE).encode() in host.read(paths.SWAPS)


def test_a_server_without_swap_gets_a_swapfile_and_one_line(host):
    hook = Hook(host)
    install_server.swap(hook)
    finished(host)
    assert hook.notes == [
        "Made a swapfile of 1 GB, /swapfile.parishkit-sync, and turned it on."
    ]
    assert made(host) == ["lsattr", "fallocate", "mkswap", "swapon"]
    assert host.calls[1].argv[1:3] == ("--length", str(1024**3))
    # On the disk, all of it.
    (only,) = host.reboots()
    assert boot(only)
    # And nothing more is done while it is in use.
    for again in (host, only):
        before, asked = again.snapshot(), len(again.calls)
        install_server.swap(Hook(again))
        assert again.snapshot() == before and len(again.calls) == asked


def test_the_swapfile_is_roots_alone_before_anything_is_in_it(host):
    seen = []
    fallocate = host.server.fallocate
    host.server.fallocate = lambda path: (
        seen.append((host.stat(path), host.read(path))) or fallocate(path)
    )
    install_server.swap(Hook(host))
    assert seen == [(SWAP_ON, b"")]


@pytest.mark.parametrize("name", ["/dev/sda2", f"{paths.SWAPFILE}2"])
def test_somebody_elses_swap_is_enough_and_fstab_is_not_even_read(host, name):
    host.server.in_use(name)
    host.plant_link(paths.FSTAB, "/elsewhere")
    install_server.swap(Hook(host))
    assert host.calls == [] and host.stat(paths.SWAPFILE) is None


def test_a_kernel_without_swap_is_left_alone(host):
    host.fs_unlink(paths.SWAPS)
    hook = Hook(host)
    install_server.swap(hook)
    assert host.calls == [] and host.read(paths.FSTAB) == FSTAB
    assert hook.notes == ["This server's kernel has no swap, so no swapfile is made."]


@pytest.mark.parametrize("there", [b"", ZEROS, ZEROS + HEADER, b"anything"])
@pytest.mark.parametrize("line", [b"", LINE])
def test_a_swapfile_that_is_not_in_use_is_made_again_whole(there, line):
    # A partial one (R-OTH-14), one that somebody turned off, one of another mode.
    host = server(FSTAB + line)
    host.plant(paths.SWAPFILE, there, mode=0o644, uid=1000)
    install_server.swap(Hook(host))
    finished(host)


@pytest.mark.parametrize("kind", ["link", "dir", "fifo"])
def test_anything_else_at_the_swapfiles_name_refuses_and_changes_nothing(host, kind):
    place = {"link": host.plant_link, "dir": host.plant_dir, "fifo": host.plant_fifo}
    place[kind](paths.SWAPFILE, *["/etc/passwd"] * (kind == "link"))
    before = host.snapshot()
    with pytest.raises(HookFailed, match="is not a regular file"):
        install_server.swap(Hook(host))
    assert host.snapshot() == before and host.calls == []


@pytest.mark.parametrize("program", ["fallocate", "mkswap", "swapon"])
def test_a_filesystem_that_holds_no_swapfile_is_a_warning_and_leaves_nothing(
    host, program
):
    host.server.refuses = {program}
    hook = Hook(host)
    install_server.swap(hook)
    assert host.stat(paths.SWAPFILE) is None and host.read(paths.FSTAB) == FSTAB
    (said,) = hook.notes
    assert said.startswith(
        "Warning: this server cannot use a swapfile at /swapfile.parishkit-sync: "
        f"{program} exited with status 1: {program}: /swapfile.parishkit-sync: Invalid "
        "argument. Sync works without one"
    )


def test_a_full_disk_is_called_that(host):
    said = b"fallocate: fallocate failed: No space left on device\n"
    host.server.scripted["fallocate"] = [Outcome(1, said)]
    hook = Hook(host)
    install_server.swap(hook)
    (warned,) = hook.notes
    assert "at /swapfile.parishkit-sync, since its disk is full: fallocate" in warned
    assert warned.endswith("Free more than 1 GB, then run the installer again.")
    assert host.stat(paths.SWAPFILE) is None and host.read(paths.FSTAB) == FSTAB


@pytest.mark.parametrize("program", ["fallocate", "mkswap", "swapon"])
@pytest.mark.parametrize(
    ("ended", "why"),
    [
        (Outcome(-15, timed_out=True), "it did not finish within its limit"),
        (Outcome(-9), "failed: [a-z]+ was ended by signal 9"),
    ],
)
def test_a_program_that_did_not_end_by_itself_fails_and_the_next_run_ends_the_work(
    host, program, ended, why
):
    host.server.scripted[program] = [ended]
    with pytest.raises(HookFailed, match=why):
        install_server.swap(Hook(host))
    assert host.read(paths.FSTAB) == FSTAB
    install_server.swap(Hook(host))
    finished(host)


# /etc/fstab.


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (FSTAB, FSTAB + LINE),
        # The line is one of its own, and every byte that was there stays.
        (FSTAB[:-1], FSTAB + LINE),
        (b"", LINE),
        (b"\r\n", b"\r\n" + LINE),
        # Only a comment, or another file's.
        (b"#" + LINE, b"#" + LINE + LINE),
        (b"/swapfile.parishkit-sync2 none swap sw 0 0\n",) * 2,
    ],
)
def test_one_line_is_added_and_every_other_byte_kept(text, want):
    host = server(text, mode=0o640, gid=4)
    install_server.swap(Hook(host))
    want = want if LINE in want else want + LINE
    assert host.read(paths.FSTAB) == want
    assert host.stat(paths.FSTAB) == ("file", 0o640, 0, 4)


@pytest.mark.parametrize(
    "line", [LINE, b"  /swapfile.parishkit-sync\tnone swap sw,pri=5 0 0", LINE[:-1]]
)
def test_a_line_for_the_swapfile_that_is_there_is_left_whatever_it_says(line):
    host = server(FSTAB + line)
    install_server.swap(Hook(host))
    assert host.read(paths.FSTAB) == FSTAB + line


def test_a_missing_fstab_is_made_with_the_one_line():
    host = server(None)
    install_server.swap(Hook(host))
    assert host.read(paths.FSTAB) == LINE
    assert host.stat(paths.FSTAB) == ("file", 0o644, 0, 0)


@pytest.mark.parametrize(
    ("how", "why"),
    [
        ("link", "/etc/fstab is a link, which is never followed"),
        ("dir", "/etc/fstab is not a regular file"),
        ("owner", "/etc/fstab belongs to user 1000, not root"),
        ("mode", r"/etc/fstab is writable by others than root \(mode 0664\)"),
        ("two names", "/etc/fstab has another name too"),
        ("large", "it is larger than 256 KiB"),
    ],
)
@pytest.mark.parametrize("on", [False, True])
def test_an_fstab_that_is_not_to_be_written_refuses_before_any_change(how, why, on):
    host = server(None)
    if on:  # A cut left the swapfile in use, without its line.
        host.server.in_use(paths.SWAPFILE)
    if how == "link":
        host.plant_link(paths.FSTAB, "/elsewhere")
    elif how == "dir":
        host.plant_dir(paths.FSTAB)
    else:
        text = b"#" * (256 * 1024 + 1) if how == "large" else FSTAB
        mode, uid = 0o664 if how == "mode" else 0o644, 1000 * (how == "owner")
        host.plant(paths.FSTAB, text, mode, uid)
        if how == "two names":
            host.fs_link(paths.FSTAB, paths.FSTAB.with_name("fstab.old"))
    before = host.snapshot()
    with pytest.raises(HookFailed, match=f"is not one to add a line to: {why}. It is"):
        install_server.swap(Hook(host))
    assert host.snapshot() == before and host.calls == []


@pytest.mark.parametrize("path", ["/etc", "/etc/fstab"])
@pytest.mark.parametrize("mark", ["i", "a"])
def test_an_fstab_that_chattr_locked_refuses_before_any_change(host, path, mark):
    host.server.marked[path] = mark
    before = host.snapshot()
    with pytest.raises(HookFailed) as refused:
        install_server.swap(Hook(host))
    assert refused.value.reason == (
        f"The swapfile's line cannot be added to /etc/fstab: {path} is marked as not "
        f"to be changed (----{mark}---------e-------)"
    )
    assert f"Look with `lsattr -d {path}`" in refused.value.advice
    assert f"`sudo chattr -ia {path}`" in refused.value.advice
    assert host.snapshot() == before and made(host) == ["lsattr"]
    # Nothing is to be added where the line is there.
    host.grow(paths.FSTAB, LINE)
    install_server.swap(Hook(host))


def test_marks_that_forbid_nothing_and_no_answer_let_the_line_be_added(host):
    host.server.marked["/etc/fstab"] = "A"
    host.server.scripted["lsattr"] = [
        Outcome(1, b"lsattr: Operation not supported While reading flags on /etc/fstab")
    ]
    install_server.swap(Hook(host))
    finished(host)
    other = server()
    other.server.marked["/etc/fstab"] = "A"
    install_server.swap(Hook(other))
    finished(other)


def test_a_server_without_lsattr_gets_its_line(host):
    def missing(path):
        """What starting a program that is not there gives."""
        raise FileNotFoundError(2, "No such file or directory")

    host.server.lsattr = missing
    install_server.swap(Hook(host))
    finished(host)


@pytest.mark.parametrize("half", ["write_beside", "put_in_place"])
def test_an_fstab_that_cannot_be_written_fails_by_its_name(host, half):
    hook = Hook(host)
    real = getattr(hook.store, half)

    def refused(*given, **named):
        """What a file that is not to be changed answers."""
        if paths.FSTAB not in given:
            return real(*given, **named)
        if half == "put_in_place":
            host.fs_unlink(given[0])  # As the store does.
        raise PermissionError(1, "Operation not permitted")

    setattr(hook.store, half, refused)
    with pytest.raises(HookFailed) as failed:
        install_server.swap(hook)
    assert failed.value.reason == (
        "The swapfile's line cannot be added to /etc/fstab: Operation not permitted"
    )
    assert "`lsattr -d /etc/fstab`" in failed.value.advice
    assert host.read(paths.FSTAB) == FSTAB and host.names("/etc") == ["fstab"]
    install_server.swap(Hook(host))
    finished(host)


@pytest.mark.parametrize("change", [{"mode": 0o600}, {"gid": 4}])
def test_an_fstab_whose_mode_or_group_changed_meanwhile_is_left(host, change):
    hook = Hook(host)
    write_beside = hook.store.write_beside

    def changed(path, *given, **named):
        """The new file written, and the old one changed by somebody."""
        temp = write_beside(path, *given, **named)
        if path == paths.FSTAB:
            for name, value in change.items():
                setattr(host._lookup(path), name, value)
        return temp

    hook.store.write_beside = changed
    with pytest.raises(HookFailed, match="was changed by somebody while"):
        install_server.swap(hook)
    kept = {"mode": 0o644, "gid": 0} | change
    assert host.stat(paths.FSTAB) == ("file", kept["mode"], 0, kept["gid"])
    assert host.read(paths.FSTAB) == FSTAB


@pytest.mark.parametrize("how", ["the new file", "its mode", "the old file"])
def test_an_fstab_that_does_not_read_back_is_never_put_in_place(host, how):
    # Written wrong by the disk, or changed by somebody meanwhile.
    hook = Hook(host)
    write_beside = hook.store.write_beside

    def spoiled(path, data, *settings, **named):
        """The new file written, and then something gone wrong."""
        temp = write_beside(path, data, *settings, **named)
        if path != paths.FSTAB:
            return temp
        if how == "the old file":
            host.grow(paths.FSTAB, b"# new\n")
        elif how == "its mode":
            host._lookup(temp).mode = 0o600
        else:
            host._lookup(temp).content = data[:-1]
        return temp

    hook.store.write_beside = spoiled
    why = "changed by somebody" if how == "the old file" else "did not read back"
    with pytest.raises(HookFailed, match=why):
        install_server.swap(hook)
    assert host.read(paths.FSTAB).startswith(FSTAB) and LINE not in (
        host.read(paths.FSTAB)
    )
    assert host.names("/etc") == ["fstab"]


@pytest.mark.parametrize("how", ["power cut", "kill", "failure"])
@pytest.mark.parametrize("before", ["nothing", "a line with no file"])
def test_swap_cut_at_any_step_leaves_a_server_that_boots_and_the_next_run_ends_it(
    how, before
):
    def begun():
        return server(FSTAB + LINE * (before != "nothing"))

    probe = begun()
    install_server.swap(Hook(probe))
    steps = [("operation", at) for at in range(len(probe.operations))]
    steps += [("call", program) for program in ("fallocate", "mkswap", "swapon")]
    seen = set()
    for kind, at in steps:
        host = begun()
        if kind == "call":
            # Cut once the program has done its work.
            real = getattr(host.server, at)

            def cut(path, host=host, real=real):
                real(path)
                host.cut = True
                raise PowerCut("after the call")

            setattr(host.server, at, cut)
        elif how == "failure":
            host.failures[at] = OSError(5, "Input/output error")
        else:
            host.cut_at = at
        with contextlib.suppress(PowerCut, OSError, NotFlushed, HookFailed):
            install_server.swap(Hook(host))
        if how == "failure" and kind == "operation":
            host.failures.clear()
            after = [host]
        elif how == "power cut":
            after = host.reboots()
        else:
            # A kill alone: what is in use stays so, and no boot comes.
            after = [host.killed()]
        for found in after:
            text = found.read(paths.FSTAB)
            assert text in (FSTAB, FSTAB + LINE)
            if how == "power cut":
                seen.add((boot(found), LINE in text))
            hook = Hook(found)
            hostfiles.sweep(hook)
            install_server.swap(hook)
            finished(found)
            # The power goes right after: what that run found is on the disk too,
            # also a line that a killed run had put there and not flushed.
            for last in found.reboots():
                assert boot(last)
                finished(last)
                assert last.names("/etc") == ["fstab"]
    if how == "power cut":
        # The line comes last, so this run never leaves it without a whole file. One
        # that was there without its file has it missing or half made meanwhile.
        assert seen == {(False, before != "nothing"), (True, True)}


# multipathd.

ON = ("loaded", "active", "enabled")


def multipathd(host, service=ON, socket=ON):
    """Give ``host`` multipathd's two units."""
    host.systemctl.others = {
        "multipathd.service": service,
        "multipathd.socket": socket,
    }


@pytest.mark.parametrize("disks", [None, ["ata-x", "dm-uuid-LVM-abc", "mpath-x"]])
def test_multipathd_is_turned_off_its_socket_first(host, disks):
    multipathd(host)
    if disks:
        for name in disks:
            host.plant_link(paths.DISK_IDS / name, "../../sda")
    hook = Hook(host)
    install_server.multipathd(hook)
    off = ("loaded", "inactive", "disabled")
    assert set(host.systemctl.others.values()) == {off}
    asked = [call.argv[-1] for call in host.calls if "disable" in call.argv]
    assert asked == ["multipathd.socket", "multipathd.service"]
    assert hook.notes == [
        "Turned multipathd off: no disk of this server uses it. To turn it on again: "
        "sudo systemctl enable --now multipathd.socket multipathd.service"
    ]
    hook = Hook(host)
    install_server.multipathd(hook)
    assert hook.notes == [] and len(host.calls) == 6


@pytest.mark.parametrize(
    "state", [("loaded", "active", "disabled"), ("loaded", "inactive", "enabled")]
)
def test_a_unit_that_runs_or_that_a_boot_would_start_is_turned_off(host, state):
    multipathd(host, service=state, socket=("not-found", "active", "enabled"))
    hook = Hook(host)
    install_server.multipathd(hook)
    # One that systemd has not loaded has nothing to turn off, whatever else it says.
    asked = [call.argv[-1] for call in host.calls if "disable" in call.argv]
    assert asked == ["multipathd.service"]
    assert hook.notes[0].endswith("enable --now multipathd.service")


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (b"# Multipath wwids, Version : 1.0\n\n  # NOTE: generated\n", ""),
        (b"", ""),
        (b"# Version : 1.0\n/3600000000000000000e00000000010001/\n", "names a disk"),
        (b"x" * (256 * 1024 + 1), "cannot be read (it is too large)"),
        (None, "cannot be read ("),
    ],
)
def test_multipathd_stays_where_it_ever_had_a_disk(host, text, why):
    # None of them is active: the storage is out of reach just now.
    multipathd(host)
    if text is None:
        host.plant_link(paths.MULTIPATH_IDS, "/elsewhere")
    else:
        host.plant(paths.MULTIPATH_IDS, text)
    hook = Hook(host)
    install_server.multipathd(hook)
    (said,) = hook.notes
    assert said.startswith("multipathd is left on:" if why else "Turned multipathd off")
    assert why in said and ("/etc/multipath/wwids" in said) == bool(why)
    assert (host.systemctl.others["multipathd.service"] == ON) == bool(why)


@pytest.mark.parametrize(
    "disk", ["dm-uuid-mpath-360000000000000000e00000000010001", "dm-uuid-part1-mpath-3"]
)
def test_multipathd_stays_where_a_disk_uses_it(host, disk):
    multipathd(host)
    host.plant_link(paths.DISK_IDS / disk, "../../dm-0")
    hook = Hook(host)
    install_server.multipathd(hook)
    assert hook.notes == ["multipathd is left on: a disk of this server uses it."]
    assert host.systemctl.others["multipathd.service"] == ON


def test_multipathd_stays_where_nobody_can_tell(host):
    multipathd(host)
    host.plant(paths.DISK_IDS, b"a file")
    hook = Hook(host)
    install_server.multipathd(hook)
    (said,) = hook.notes
    assert said.startswith("multipathd is left on: /dev/disk/by-id, which shows")
    assert host.systemctl.others["multipathd.service"] == ON


def test_a_repair_and_a_server_without_multipathd_are_left_alone(host):
    hook = Hook(host)
    install_server.multipathd(hook)
    assert hook.notes == [] and len(host.calls) == 2
    multipathd(host, ("loaded", "inactive", "disabled"), ("masked", "inactive", "x"))
    install_server.multipathd(hook)
    assert hook.notes == [] and len(host.calls) == 4
    multipathd(host)
    install_server.multipathd(Hook(host, installed=True))
    assert len(host.calls) == 4


@pytest.mark.parametrize(
    ("command", "said"),
    [
        ("show", "multipathd.socket is left as it is: systemctl exited with status 1"),
        ("--no-block", "multipathd.socket could not be turned off: systemctl exited"),
    ],
)
def test_a_systemctl_that_fails_stops_no_installation(host, command, said):
    multipathd(host)
    host.systemctl.scripted[command] = [Outcome(1, b"no")]
    hook = Hook(host)
    install_server.multipathd(hook)
    assert len(hook.notes) == 1 and hook.notes[0].startswith(said)


# The time, for the limit that ``setup`` will declare.


def test_what_a_first_install_changes_here_takes_at_most_so_long(host):
    # Each call at its limit and its grace, as the plan's table adds them up.
    multipathd(host)
    hook = Hook(host)
    for part in (
        hostfiles.sweep,
        install_server.volume,
        install_server.account,
        install_server.directories,
        install_server.swap,
        install_server.multipathd,
    ):
        part(hook)
    finished(host)
    assert sum(call.limit + call.grace for call in host.calls) == 1042
