"""The installer's look at the server, and at the release that runs (tier L).

Every run of ``host_checks`` and ``running_release`` here goes through ``found`` or
``runs``, which fail if it did anything but look: a program that is not on the
list, a change to a file. What each check reads is held by its own tests
(test_preflight.py, test_preflight_disk.py); here are which of them a kind of run
makes, their order, what is said alone, and the time of them all.
"""

import pytest

from parishkit.hosttools import hooks, install
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.install_steps import NEW, REPAIR, UNFINISHED
from parishkit.sync.host import (
    backup,
    calls,
    command,
    install_host,
    oneoff,
    paths,
    preflight,
    state,
)

from .fakepodman import Container, Outcome
from .synchost import SyncHost
from .test_command import FIELDS, IMAGE, LEFT, going_back
from .test_preflight import HOST_LOOKS, MINDER, as_said, looked
from .test_preflight_disk import HEADING, VOLUME
from .test_state import ANSWERS, dumped
from .test_state import UNFINISHED as BEGUN
from .test_units import FRONT, ONE, SYNC, Hook, installed

PODMAN = "/usr/bin/podman"
LIST = (PODMAN, *("ps", "--all", "--filter", "name=^parishkit-sync-run-"))
LIST += ("--format", "{{.Names}}")
VERSION = (PODMAN, "version", "--format", "{{.Client.Version}}")
HAS_VOLUME = (PODMAN, "volume", "exists", "parishkit-sync-data")
HAS_IMAGE = (PODMAN, "image", "exists", IMAGE)
VIRTUAL = ("/usr/bin/systemd-detect-virt", "--container")
RUNNING = (PODMAN, *("ps", "--sync", "--filter", "name=^parishkit-sync$"))
RUNNING += ("--format", "{{.Image}}")
ALLOWED = {*HOST_LOOKS, MINDER, LIST, VERSION, HAS_VOLUME, HAS_IMAGE, VIRTUAL}
ALLOWED |= {RUNNING}
CADDYS = 4711
HELD = [(f"0.0.0.0:{port}", [("conmon", CADDYS)]) for port in (80, 443)]


def machine(host):
    """What every server here has: its /dev/null, the kernel's tables and, with
    ``podman``, Podman."""
    for directory in ("/run", "/var/lib", "/usr/local/lib", "/etc"):
        host.plant_dir(directory)
    host.plant_fifo("/dev/null", kind="device")
    host.plant("/proc/swaps", HEADING, mode=0o444)
    host.plant("/proc/meminfo", b"MemTotal:        2014312 kB\n", mode=0o444)
    host.plant(paths.PODMAN, mode=0o755)
    return host


def server(kind):
    """A server on which a run of ``kind`` finds nothing wrong: a repair's, with
    Sync installed and running, and one where an install got that far and was cut
    off."""
    if kind == NEW:
        return machine(SyncHost())
    host = machine(installed())
    host.podman.containers[FRONT.removesuffix(".service")].minder = CADDYS
    host.listens = list(HELD)
    host.podman.images.add(IMAGE)
    if kind == UNFINISHED:
        host.durable().remove(paths.STATE)
        host.plant(paths.FILES.answers, dumped({**ANSWERS, **BEGUN}))
    return host


def context(host):
    """What the hooks are given."""
    given = Hook(host)
    there = host.stat(paths.STATE) is not None
    given.state = dict(FIELDS) if there else {}
    return given


def waits(host):
    """The wait for systemd's jobs, for the units that are installed."""
    units = state.installed_units(host.durable())
    names = " ".join(state.service(path.name) for path in units)
    return (*oneoff.WAITS["idle"], names)


def found(host, kind, notes=None):
    """The reasons of ``host_checks``, each as the installer says it. It must only
    have looked."""
    given = context(host)
    reasons = looked(
        host,
        lambda: install_host.host_checks(given, kind),
        {*ALLOWED, waits(host)},
    )
    assert all(isinstance(reason, HookFailed) for reason in reasons)
    if notes is None:
        assert given.notes == []
    else:
        notes += given.notes
    return [as_said(reason) for reason in reasons]


KINDS = pytest.mark.parametrize("kind", [NEW, UNFINISHED, REPAIR])


@KINDS
def test_each_kind_of_run_asks_what_it_needs_and_finds_nothing(kind):
    host = server(kind)
    assert found(host, kind) == []
    idle = waits(host)
    asked = {
        NEW: [HAS_VOLUME, LIST, *HOST_LOOKS, VERSION, VIRTUAL],
        # Sync's own Caddy holds both ports, and is no stranger.
        UNFINISHED: [LIST, idle, *HOST_LOOKS, MINDER, VERSION],
        REPAIR: [LIST, idle, *HOST_LOOKS, MINDER],
    }[kind]
    assert [tuple(call.argv) for call in host.calls] == asked


def test_a_server_without_podman_is_asked_nothing_of_it():
    host = machine(SyncHost())
    host.fs_unlink(paths.PODMAN)
    assert found(host, NEW) == []
    assert host.podman.calls == []


@KINDS
def test_all_the_lookups_together_fit_the_hooks_time(kind):
    # Each at its longest: its limit, then a grace after TERM and one after KILL.
    # The disk is short but for the images, so that Podman is asked for both.
    host = server(kind)
    host.podman.images = {IMAGE, CADDY_IMAGE}
    host.listens = host.listens or [("*:80", [("nginx", 7)])]
    given = context(host)
    if given.state:
        given.state["caddy_image"] = CADDY_IMAGE
    host.space[0] = (1791 * 1024 * 1024, 1)
    host.plant("/proc/swaps", HEADING + b"/x file 8 0 -2\n", mode=0o444)
    install_host.host_checks(given, kind)
    spent = sum(call.limit + 2 * call.grace for call in host.calls)
    assert spent == {NEW: 209, UNFINISHED: 270, REPAIR: 289}[kind]
    assert spent < hooks.SHORT
    short = [call for call in host.calls if call.argv != waits(host)]
    assert {(call.limit, call.grace) for call in short} == {(15.0, 2.0)}


CADDY_IMAGE = "docker.io/library/caddy:2.8.4@sha256:" + "c" * 64


# What is said alone.


def breakage(host):
    """Everything that the later checks refuse, at once."""
    host.podman.containers[LEFT] = Container(IMAGE)
    host.systemctl.jobs = [(7, SYNC, "start", "running")]
    host.getent.accounts = {"alice": (10001, 100)}
    host.plant(paths.SUBUID, b"alice:10001:1\n", mode=0o644)
    host.listens = [("0.0.0.0:80", [("nginx", 7)])]
    host.podman.version, host.virtual = "3.4.4", "lxc"
    host.plant("/proc/meminfo", b"MemTotal: 200000 kB\n", mode=0o444)
    host.fs_unlink("/dev/null")
    host.space[0] = (0, 1)


PUT_BACK = (
    "Nothing was changed. Put back the copy of it you keep with your backups (root's, "
    "mode 0600), then run this again. With no copy, stop here and ask for help: "
    f"{state.HELP}"
)
LOST = (
    f"{paths.STATE} is missing, but this host holds an installation of Sync ("
    "{}), so this is not a first install. " + PUT_BACK
)


@pytest.mark.parametrize(
    ("mark", "kind", "named"),
    [
        (
            paths.QUADLET_DIR / "parishkit-sync.container",
            NEW,
            paths.QUADLET_DIR / "parishkit-sync.container",
        ),
        (f"{VOLUME}/", NEW, VOLUME),
        ("podman", NEW, "the volume parishkit-sync-data"),
        (paths.PENDING, NEW, paths.PENDING),
        (paths.HOST_FILES, NEW, paths.HOST_FILES),
        (paths.SNAPSHOT, NEW, paths.SNAPSHOT),
        # What no first install makes, so that one which began cannot have.
        (paths.SNAPSHOT, UNFINISHED, paths.SNAPSHOT),
        (paths.CHANGING, UNFINISHED, paths.CHANGING),
        (paths.ROLLBACK_DIR / "x", UNFINISHED, paths.ROLLBACK_DIR / "x"),
    ],
)
def test_a_lost_installation_is_told_only_to_bring_its_state_back(mark, kind, named):
    # R-REF-2. The advice of the other checks would stop or remove what is left of
    # it, so that none of it may be given, whatever else is wrong.
    host = server(kind)
    if mark == "podman":
        host.podman.volumes.add(oneoff.DATA_VOLUME)
    elif str(mark).endswith("/"):
        host.plant_dir(str(mark)[:-1], mode=0o700)
    else:
        host.plant(mark, b"x")
    assert found(host, kind) == [LOST.format(named)]
    breakage(host)
    before = len(host.calls)
    (said,) = found(host, kind)
    assert said == LOST.format(named)
    for word in ("stop it", "disable", "rm ", "remove", "Free ", "another server"):
        assert word not in said
    assert len(host.calls) - before == (1 if mark == "podman" else 0)


def test_a_lost_installation_with_many_marks_still_says_whom_to_ask():
    # Named all, they would push the advice out of the installer's line.
    host = server(NEW)
    there = [paths.ROLLBACK_DIR / (c * 200) for c in "abcdefgh"]
    for path in there:
        host.plant(path, b"x")
    (said,) = found(host, NEW)
    assert said.startswith(f"{paths.STATE} is missing, but this host holds an ")
    assert " and 5 more), so this is not a first install. " in said
    assert said.endswith(PUT_BACK)


def test_a_repair_without_state_json_is_refused_and_says_nothing_else(monkeypatch):
    # The shared installer takes a run for a repair because the file is there, so
    # only something that removes it meanwhile leads here. No other check may then
    # give its advice.
    host = server(REPAIR)
    for unit in state.installed_units(host.durable()):
        host.durable().remove(unit)
    host.durable().remove(paths.STATE)
    host.podman.containers.clear()
    seen = []
    monkeypatch.setattr(
        state, "installed_state", lambda store, marks=(): seen.append(marks)
    )
    breakage(host)
    assert found(host, REPAIR) == [
        f"{paths.STATE} was there when this run began, and now it is gone. Nothing "
        "was changed. Find out what removed it. Put back the copy of it you keep "
        "with your backups (root's, mode 0600), then run this again. With no copy, "
        f"stop here and ask for help: {state.HELP}"
    ]
    assert seen == [(preflight.VOLUME,)] and host.calls == []


@pytest.mark.parametrize(
    "mark", [paths.QUADLET_DIR / "parishkit-sync.container", VOLUME]
)
def test_a_repair_that_loses_state_json_knows_the_installation_by_its_marks(mark):
    # Its units and its data, which Sync's other tools do not look for.
    host = server(REPAIR)
    for unit in state.installed_units(host.durable()):
        host.durable().remove(unit)
    host.durable().remove(paths.STATE)
    if mark == VOLUME:
        host.plant_dir(VOLUME, mode=0o700)
    else:
        host.plant(mark, b"x")
    host.durable().remove(paths.HOST_FILES)
    host.durable().remove(paths.FILES.answers)
    assert found(host, REPAIR) == [LOST.format(mark)]
    assert host.calls == []


def test_a_repair_with_no_podman_asks_nothing_of_it_about_a_taken_port():
    host = server(REPAIR)
    host.fs_unlink(paths.PODMAN)
    host.podman.calls.clear()
    host.listens = [("0.0.0.0:80", [("nginx", 7)])]
    (said,) = found(host, REPAIR)
    assert said.startswith("Something other than Sync listens on port 80 (nginx), and")
    assert host.podman.calls == []


def test_a_held_installation_that_is_lost_is_told_to_ask_for_help():
    host = server(NEW)
    host.plant(paths.HOLD)
    breakage(host)
    (said,) = found(host, NEW)
    assert said == (
        f"{paths.STATE} is missing while Sync is held stopped ({paths.HOLD} exists), "
        "so nothing on this host says for certain which release its database is. "
        f"Nothing was changed. Stop here and ask for help: {state.HELP}"
    )


def test_what_a_first_install_makes_itself_is_no_lost_installation():
    host = server(UNFINISHED)
    host.plant(paths.HOLD)
    host.plant_dir(VOLUME, mode=0o700)
    host.podman.volumes.add(oneoff.DATA_VOLUME)
    assert found(host, UNFINISHED) == []


@pytest.mark.parametrize(
    ("changed", "why"),
    [
        ({"sync_image": None}, "sync_image is missing"),
        ({"sync_image": "ghcr.io/x/y:latest"}, "sync_image is not valid"),
        ({"caddy_image": "caddy:2"}, "caddy_image is not valid"),
        ({"version": "9.9.9"}, "release does not match version"),
    ],
)
def test_a_repair_holds_state_json_to_syncs_own_rules_before_all_else(changed, why):
    # The shared installer knows none of them. Nothing else would say it while Sync
    # is down, and the disk check would fail on it.
    host = server(REPAIR)
    fields = {k: v for k, v in {**FIELDS, **changed}.items() if v is not None}
    host.plant(paths.STATE, dumped(fields))
    host.listens = []
    host.podman.containers.clear()
    want = (
        f"{paths.STATE} cannot be used: {why}. It says which release Sync's database "
        "is. Nothing was changed. Put back the copy of it you keep with your backups "
        "(root's, mode 0600), then run this again."
    )
    assert found(host, REPAIR) == [want]
    breakage(host)
    assert found(host, REPAIR) == [want] and host.calls == []


def test_answers_that_cannot_be_used_are_a_reason_and_no_crash():
    host = server(UNFINISHED)
    host.plant(paths.FILES.answers, b"{")
    (said,) = found(host, UNFINISHED)
    assert said.endswith(f" changed. Stop here and ask for help: {state.HELP}")


@KINDS
def test_a_directory_that_another_can_change_is_refused_before_all_else(kind):
    host = server(kind)
    breakage(host)
    host.plant(paths.SNAPSHOT, b"x")
    host._lookup("/usr/local").mode = 0o775
    (said,) = found(host, kind)
    assert said.startswith("/usr/local/sbin, a directory the installer keeps")
    assert host.calls == []


@pytest.mark.parametrize(
    ("record", "held", "why", "way"),
    [
        (going_back("begun"), True, "has not finished", "--go-back"),
        (going_back("begun"), False, "has not finished", "--go-back"),
        (going_back("copied"), True, "has not finished", "--go-back"),
        # The newer release's files would go over the older one's database.
        (going_back("ended"), False, "is not recorded yet", "--record-running"),
        (going_back("ended"), True, "has not finished", "--go-back"),
        (b"{}\n", False, f"{paths.GOING_BACK} cannot be used", state.HELP),
    ],
)
def test_a_repair_lifts_no_hold_while_going_back_is_unfinished(record, held, why, way):
    # Sync would run on the backup, and a later --go-back would put the backup over
    # all that came since.
    host = server(REPAIR)
    host.plant(paths.GOING_BACK, record)
    if held:
        host.plant(paths.HOLD, b"")
    (said,) = found(host, REPAIR)
    assert why in said and "Nothing was changed." in said and way in said
    assert host.calls == []
    # In the host command's own words.
    if record != b"{}\n":
        assert list(state.unfinished(host.durable())) == said.split(
            ". Nothing was changed. "
        )


@pytest.mark.parametrize("kind", [NEW, UNFINISHED])
def test_no_first_install_passes_over_a_going_back_either(kind):
    # To it the server is an installation that lost its state.json.
    host = server(kind)
    host.plant(paths.GOING_BACK, going_back("begun"))
    (said,) = found(host, kind)
    assert "Nothing was changed." in said and host.calls == []
    assert said.startswith(f"{paths.STATE} is missing, but this host holds")
    assert f"({paths.GOING_BACK})" in said


@pytest.mark.parametrize("record", [going_back("copied"), going_back("ended", ONE.tag)])
def test_a_going_back_that_changed_nothing_or_is_recorded_stops_no_repair(record):
    host = server(REPAIR)
    host.plant(paths.GOING_BACK, record)
    assert found(host, REPAIR) == []


@KINDS
def test_a_one_off_that_is_left_is_waited_for_before_it_is_removed(kind):
    host = server(kind)
    breakage(host)
    (said,) = found(host, kind)
    look = "sudo podman ps --all --no-trunc --filter name=^parishkit-sync-run-"
    assert said == (
        "A container that one of Sync's tools started for one task is still there, and "
        f"may still be at work: {LEFT}. Nothing was changed. Wait some minutes, then "
        f"look again: {look}. Once that lists none, run this again. If one "
        "stays, see its COMMAND. With the word migrate or restore it may be changing "
        "the database: leave it and ask for help, since removing it cuts that off "
        f"({state.HELP}). With neither, remove the container: sudo podman rm --force "
        "and its name. Then run this again."
    )
    host.podman.containers |= {f"{LEFT[:-1]}{n}": Container(IMAGE) for n in "abc"}
    (said,) = found(host, kind)
    assert f"{LEFT[:-1]}a, {LEFT[:-1]}b and 2 more. Nothing" in said


def test_the_words_of_what_may_not_be_cut_off_are_in_no_other_command(monkeypatch):
    # Every one-off that a tool of Sync's starts, by what it does, with what Podman
    # lists as its COMMAND: all after the image.
    commands = {
        f"the host's {name}": command.command_call("x", LEFT, IMAGE, name, ()).argv
        for name in command.RUNS
    }
    monkeypatch.setattr(backup, "work_problem", lambda *_: None)
    work = f"/srv/{backup.work_name(LEFT)}"
    backs_up = backup.backup_call("x", LEFT, IMAGE, work, None)
    commands["the host's backup"] = backs_up.argv
    commands["restore"] = backup.restore_call("x", LEFT, IMAGE).argv
    commands |= {
        name: [IMAGE if word == "<image>" else word for word in words]
        for name, words in calls.CALLS.items()
        if "run" in words
    }
    assert len(commands) == len(command.COMMANDS) + 1 + 11
    whole = {
        name: [word for word in oneoff.WHOLE if word in " ".join(argv).split(IMAGE)[1]]
        for name, argv in commands.items()
    }
    assert {name: words for name, words in whole.items() if words} == {
        "the host's migrate": ["migrate"],
        "migrate": ["migrate"],
        "restore": ["restore"],
        # These only look. But a person who reads the word leaves them alone, which
        # does no harm, and the words stay simple.
        "restore check": ["restore"],
        "snapshot check": ["restore"],
    }


def test_podmans_failure_to_list_them_is_the_reason():
    host = server(REPAIR)
    host.podman.scripted["ps"] = [Outcome(125, b"Error: no")]
    (said,) = found(host, REPAIR)
    assert said.startswith("Could not list the one-off containers (")
    host = server(NEW)
    host.podman.scripted["volume"] = [Outcome(125, b"Error: no")]
    (said,) = found(host, NEW)
    assert "parishkit-sync-data" in said


@pytest.mark.parametrize("kind", [UNFINISHED, REPAIR])
def test_a_job_of_systemds_that_does_not_end_is_refused(kind):
    host = server(kind)
    breakage(host)
    del host.podman.containers[LEFT]
    (said,) = found(host, kind)
    assert said == (
        f"{SYNC} still had a job of systemd's within 60 s. Nothing was changed. Run "
        "the installer again once sudo systemctl list-jobs shows no job for Sync's "
        "units."
    )


def test_units_that_cannot_be_listed_or_are_too_many_are_refused():
    host = server(REPAIR)
    there = len(state.installed_units(host.durable()))
    for number in range(there, 32):
        host.plant(paths.QUADLET_DIR / f"parishkit-sync-x{number}.volume")
    assert found(host, REPAIR) == []
    host.plant(paths.QUADLET_DIR / "parishkit-sync-x32.volume")
    (said,) = found(host, REPAIR)
    assert said.startswith(f"{paths.QUADLET_DIR} has 33 units")
    assert said.endswith("more than this installer takes. Nothing was changed.")
    host = server(REPAIR)
    error = OSError(5, "Input/output error")
    host.fs_list = host.fs_list_dir = lambda *_: (_ for _ in ()).throw(error)
    with pytest.raises(preflight.Refused, match="^Could not list Sync's units in /etc"):
        install_host.jobs(Hook(host))


SITE = pytest.mark.parametrize("sign", paths.STEWARDSHIP, ids=lambda path: path.name)


@SITE
@pytest.mark.parametrize("kind", [NEW, UNFINISHED])
def test_a_stewardship_site_that_is_stopped_is_told_alone(kind, sign):
    # Nothing of it runs or listens, and it has none of the newer tools. What the
    # other checks advise could harm it.
    host = server(kind)
    if sign.name == "postgresql":
        host.plant_dir(sign, mode=0o711)
    else:
        host.plant(sign, b"not to be read")
    (said,) = found(host, kind)
    assert said.startswith(
        f"This server has a Stewardship site, running or stopped: {sign}. Both need "
        "ports 80 and 443, and they never share a server. Nothing was changed. "
        "Install Sync on another server, and remove nothing here"
    )
    assert "first delete what it left, as Stewardship's take-down guide says" in said
    breakage(host)
    assert found(host, kind) == [said]
    # A Sync that is there already is repaired all the same.
    repaired = server(REPAIR)
    repaired.plant(sign, b"")
    assert found(repaired, REPAIR) == []


@KINDS
def test_the_older_command_line_tools_are_no_stewardship_site(kind):
    # The whole tree that install.py makes, in use (README.md, What gets installed).
    host = server(kind)
    root = paths.STEWARDSHIP[0].parent
    for name in ("config", "credentials", "cache", "logs", "reports", "run", "bin"):
        host.plant_dir(root / name, mode=0o750)
    for name in ("config/runner.yaml", "run/cron-runner.lock", "bin/pk-cron-runner"):
        host.plant(root / name, b"")
    assert found(host, kind) == []


# What is said together.


def test_every_other_reason_is_said_at_once_in_order():
    host = server(NEW)
    breakage(host)
    del host.podman.containers[LEFT]
    starts = [
        "/dev/null could not be looked at",
        "uid 10001 belongs to the account alice",
        "Line 1 of /etc/subuid (alice's) lends the uids",
        "Something other than Sync listens on port 80 (nginx)",
        "podman is 3.4.4, but Podman 4.9.3 or newer is needed",
        "This server is a container itself (lxc)",
        "This server has 195 MiB of memory",
        "There is not enough free disk space for this run.",
    ]
    said = found(host, NEW)
    assert [each[: len(start)] for each, start in zip(said, starts, strict=True)] == (
        starts
    )
    assert "earlier run" not in said[-1]
    # A server that has Sync is not held to what only a new one must have.
    for kind, without in ((UNFINISHED, (5, 6)), (REPAIR, (4, 5, 6))):
        host = server(kind)
        breakage(host)
        del host.podman.containers[LEFT]
        host.systemctl.jobs = []
        want = [start for at, start in enumerate(starts) if at not in without]
        said = found(host, kind)
        assert [each[: len(start)] for each, start in zip(said, want, strict=True)] == (
            want
        )
        assert ("earlier run" in said[-1]) is (kind == UNFINISHED)


@pytest.mark.parametrize("kind", [UNFINISHED, REPAIR])
@pytest.mark.parametrize(("ours", "theirs"), [(80, 443), (443, 80)])
def test_a_stranger_on_one_port_is_found_while_caddy_holds_the_other(
    kind, ours, theirs
):
    host = server(kind)
    host.listens = [
        (f"0.0.0.0:{ours}", [("conmon", CADDYS)]),
        (f"0.0.0.0:{theirs}", [("nginx", 7)]),
    ]
    (said,) = found(host, kind)
    assert f"listens on port {theirs} (nginx), and" in said


@KINDS
def test_an_fstab_that_is_a_link_is_refused_if_the_swapfile_needs_a_line(kind):
    host = server(kind)
    host.plant_link(paths.FSTAB, "/elsewhere")
    (said,) = found(host, kind)
    assert said.startswith("/etc/fstab, which says what this server mounts as it ")
    assert "/etc/fstab is a link, which is never followed" in said
    # With Sync's swapfile on, its line may still be missing.
    line = b"%s file 1048572 0 -2\n"
    host.plant("/proc/swaps", HEADING + line % b"/swapfile.parishkit-sync", mode=0o444)
    assert found(host, kind) == [said]
    # With somebody else's swap, Sync needs none of its own.
    host.plant("/proc/swaps", HEADING + line % b"/swap.img", mode=0o444)
    assert found(host, kind) == []


def test_little_memory_is_a_warning_and_no_reason():
    host, notes = server(NEW), []
    host.plant("/proc/meminfo", b"MemTotal:  500000 kB\n", mode=0o444)
    assert found(host, NEW, notes) == []
    assert len(notes) == 1 and "has 488 MiB of memory" in notes[0]


def test_a_kernel_without_a_table_of_swap_counts_the_swapfile():
    host = server(NEW)
    host.fs_unlink("/proc/swaps")
    host.space[0] = (2000 * 1024 * 1024, 1)
    (said,) = found(host, NEW)
    assert "1024 MiB for the swapfile" in said


# The release that runs.


def runs(host):
    """``running_release``, which must only have looked."""
    return looked(host, lambda: install_host.running_release(context(host)), {RUNNING})


def test_the_image_that_runs_is_the_containers_own():
    host = server(REPAIR)
    host.podman.containers["parishkit-sync-caddy"].image = "docker.io/library/x"
    image = host.podman.containers["parishkit-sync"].image
    assert runs(host) == image
    # Podman leaves out a tag beside the digest (the Podman tests).
    host.podman.containers["parishkit-sync"].image = image.replace("@", ":1.2.3@")
    assert runs(host) == image
    host.podman.containers["parishkit-sync"].running = False
    assert runs(host) is None
    host.podman.containers.clear()
    assert runs(host) is None
    asked = len(host.calls)
    host.fs_unlink(paths.PODMAN)
    assert runs(host) is None and len(host.calls) == asked


@pytest.mark.parametrize(
    ("outcome", "why"),
    [
        (Outcome(125, b"Error: no"), "Podman gave no answer about asking which image"),
        (Outcome(timed_out=True), "Podman gave no answer about asking which image"),
        (Outcome(0, b"localhost/mine:latest\n"), "Sync's container runs localhost/m"),
        (Outcome(0, f"{IMAGE}\n{IMAGE}\n".encode()), "Sync's container runs ghcr"),
    ],
)
def test_an_image_that_no_release_has_is_a_failure(outcome, why):
    host = server(REPAIR)
    host.podman.scripted["ps"] = [outcome]
    with pytest.raises(HookFailed) as failed:
        install_host.running_release(context(host))
    assert str(failed.value).startswith(why)


def test_the_hooks_are_those_that_the_installer_calls_and_change_nothing():
    for name in ("host_checks", "running_release", "questions"):
        assert install.HOOKS[name].changes is False
