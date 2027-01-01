"""A release's images and host files, pulled, checked and installed (tier L).

What an image says and ships is held to the verified record before anything of
it is used; a failure up to the dry run leaves the host as it was; a power cut at
any operation of an install leaves each file whole, and the next run ends the
work (R-DUR-18, R-DUR-19); only what Sync's own record names is ever removed; and
of ``sync.yaml`` one value changes, checked with the image's own reader
(R-OTH-18).
"""

import contextlib
import errno
import hashlib
import json
import re
from pathlib import Path

import pytest
from hosttools.fakefs import PowerCut
from hosttools.fakeprogram import ended

from parishkit.hosttools.durable import NotFlushed
from parishkit.hosttools.hooks import HookFailed, Release
from parishkit.hosttools.supervise import Interrupted
from parishkit.sync import runtime
from parishkit.sync.host import calls, hostfiles, oneoff, paths, release, state

from .fakepodman import Container, Outcome
from .fakequadlet import UNKNOWN
from .synchost import SyncHost
from .test_failed import no_database

ROOT = Path(__file__).resolve().parents[3]
SHIPPED = {
    path.name: path.read_bytes() for path in (ROOT / "deploy/sync/host").iterdir()
}
SHIPPED["Caddyfile"] = (ROOT / "deploy/sync/Caddyfile").read_bytes()
SHIPPED["parishkit-sync"] = b"PK the host command"
WORK = paths.UPDATE_WORK_DIR
RUN_ID = "00000000000000a1"
PORTAL = "sync.parish.example"
UPDATER = f"{paths.IMAGE_SHARE}/parishkit-sync-update"
SYNC_UNIT = paths.QUADLET_DIR / "parishkit-sync.container"
OLD_UNIT = paths.QUADLET_DIR / "parishkit-sync-old.volume"
NEW_UNIT = paths.QUADLET_DIR / "parishkit-sync-new.container"


def a_release(version, letter):
    """A release as its verified record has it."""
    return Release(
        f"sync-v{version}",
        version,
        f"{release.SYNC_REPOSITORY}@sha256:{letter * 64}",
        {"caddy_image": f"{release.CADDY_REPOSITORY}:2.9@sha256:{letter * 64}"},
    )


ONE, TWO = a_release("1.0.0", "a"), a_release("2.0.0", "b")
CADDY_ONE = ONE.paired["caddy_image"]


def ships(host, target, files):
    """Have ``target``'s images in the registry, shipping ``files``."""
    caddy = target.paired["caddy_image"]
    labels = {
        "org.opencontainers.image.version": target.version,
        "io.parishkit.sync.caddy-image": caddy,
    }
    host.podman.registry[target.image] = ("amd64", labels)
    host.podman.registry[caddy] = ("amd64", {})
    at = {f"{paths.IMAGE_HOST_FILES}/{name}": made for name, made in files.items()}
    host.podman.ships[target.image] = {
        where: made if isinstance(made, (str, dict)) else {"content": made}
        for where, made in {**at, UPDATER: b"the updater"}.items()
    }


@pytest.fixture
def host():
    """A host with Sync's directories, and two releases in the registry: the
    second changes a unit, drops one and adds one."""
    made = SyncHost()
    for where in (*paths.OWN_DIRS, paths.QUADLET_DIR):
        made.plant_dir(where)
    made.plant_dir(WORK, mode=0o700)
    old = {**SHIPPED, OLD_UNIT.name: b"[Volume]\nVolumeName=old\n"}
    new = {**SHIPPED, NEW_UNIT.name: b"[Container]\nImage=@SYNC_IMAGE@\n"}
    new["Caddyfile"] += b"# new\n"
    new["parishkit-sync"] += b", new"
    ships(made, ONE, old)
    ships(made, TWO, new)
    made.podman.images.update(
        [ONE.image, TWO.image, CADDY_ONE, TWO.paired["caddy_image"]]
    )
    return made


def taken(host, target=ONE):
    return hostfiles.take(host.run, host.durable(), WORK, target, PORTAL).files


class Stops:
    """A caller's ``stop``, which notes what it was given."""

    def __init__(self, error=None):
        self.error, self.stopped = error, []

    def __call__(self, services):
        self.stopped.append(services)
        if self.error:
            raise self.error


def put(host, files, stop=None, notes=None):
    """Install ``files``."""
    note = [] if notes is None else notes
    return hostfiles.install(
        host.durable(), host.run, files, stop or Stops(), note.append
    )


def on_disk(host):
    """What is at each host file's name: its content, mode and owner."""
    found = {}
    for path in {
        *(paths.QUADLET_DIR / name for name in host.names(paths.QUADLET_DIR)),
        *(paths.CADDYFILE, paths.HOST_COMMAND),
    }:
        if host.stat(path) is not None:
            found[path] = (host.read(path), host.stat(path)[1])
    return found


def as_released(files):
    return {file.path: (file.data, file.mode) for file in files}


def recorded(host):
    return json.loads(host.read(paths.HOST_FILES))


def files_of(files):
    """The record's ``files`` once just these are installed."""
    return {str(file.path): [file.sha256] for file in files}


# The images.


def test_an_image_is_pulled_only_if_it_is_not_there_and_is_looked_at_once(host):
    host.podman.images = {CADDY_ONE}
    hostfiles.pull(host.run, ONE, "amd64", [ONE.image, CADDY_ONE])
    assert host.podman.calls == [
        ("image", "exists", ONE.image),
        ("pull", "--quiet", ONE.image),
        ("image", "inspect", ONE.image),
        ("image", "exists", CADDY_ONE),
        ("image", "inspect", CADDY_ONE),
    ]


@pytest.mark.parametrize(
    ("label", "value", "words"),
    [
        (None, "arm64", "is for the architecture arm64"),
        ("org.opencontainers.image.version", "1.0.1", "says that it is version 1.0.1"),
        ("org.opencontainers.image.version", None, "says that it is version None"),
        # Compared whole: the digest is the same, and the tag is not.
        (
            "io.parishkit.sync.caddy-image",
            CADDY_ONE.replace(":2.9@", ":2.8@"),
            "names the Caddy image",
        ),
    ],
)
def test_an_image_that_is_not_what_the_record_says_is_refused(
    host, label, value, words
):
    machine, labels = host.podman.registry[ONE.image]
    host.podman.registry[ONE.image] = (
        (value, labels) if label is None else (machine, {**labels, label: value})
    )
    with pytest.raises(HookFailed, match=words):
        hostfiles.pull(host.run, ONE, "amd64", [ONE.image, CADDY_ONE])
    assert host.podman.containers == {}


def test_an_updater_that_hands_over_reads_no_caddy_image(host):
    # Its record may be of a later form, and it needs the updater alone.
    newer = Release(TWO.tag, TWO.version, TWO.image)
    hostfiles.pull(host.run, newer, "amd64", [TWO.image])


def test_the_caddy_image_is_held_to_the_architecture_too(host):
    host.podman.registry[CADDY_ONE] = ("arm64", None)
    with pytest.raises(HookFailed, match="is for the architecture arm64"):
        hostfiles.pull(host.run, ONE, "amd64", [CADDY_ONE])


def test_a_digest_the_registry_does_not_know_is_refused(host):
    host.podman.images.clear()
    del host.podman.registry[ONE.image]
    with pytest.raises(HookFailed, match="status 125.*manifest unknown"):
        hostfiles.pull(host.run, ONE, "amd64", [ONE.image])


@pytest.mark.parametrize("said", [b"", b"[]", b"{}", b'[{"Architecture": "amd64"}]'])
def test_an_answer_of_another_form_is_refused(host, said):
    host.podman.scripted["image"] = [Outcome(0), Outcome(0, said)]
    with pytest.raises(HookFailed, match="reading what"):
        hostfiles.pull(host.run, ONE, "amd64", [ONE.image])


# What an image ships.


def test_the_files_are_filled_in_and_the_container_never_started(host):
    files = {file.path: file for file in taken(host)}
    assert set(files) == {
        *(paths.QUADLET_DIR / name for name in SHIPPED if state.UNIT.fullmatch(name)),
        *(OLD_UNIT, paths.CADDYFILE, paths.HOST_COMMAND),
    }
    unit = files[SYNC_UNIT].data.decode()
    assert f"\nImage={ONE.image}\n" in unit
    caddy = files[paths.QUADLET_DIR / "parishkit-sync-caddy.container"].data.decode()
    assert f"\nImage={CADDY_ONE}\n" in caddy
    assert f"\nEnvironment=SYNC_HOST={PORTAL}\n" in caddy
    assert files[paths.CADDYFILE].data == SHIPPED["Caddyfile"]
    assert {file.mode for file in files.values()} == {0o644, 0o755}
    assert files[paths.HOST_COMMAND].mode == 0o755
    assert host.podman.started == [] and host.podman.containers == {}
    assert host.quadlet.calls == [str(WORK / calls.UNITS)]
    assert on_disk(host) == {}


def test_every_unit_that_sync_ships_is_in_the_sweeps_table(host):
    # R-DUR-26: a power cut's leftover beside one is found by its exact name.
    units = {paths.QUADLET_DIR / name for name in SHIPPED if state.UNIT.fullmatch(name)}
    assert units <= set(paths.UNITS)
    assert {*paths.UNITS, paths.CADDYFILE, paths.SYNC_YAML} < paths.WRITTEN_ATOMICALLY


def test_what_is_extracted_into_is_roots_alone(host):
    taken(host)
    for where in (WORK, WORK / calls.COPIED, WORK / calls.UNITS):
        assert host.stat(where) == ("dir", 0o700, 0, 0)
    opened = SyncHost()
    opened.plant_dir(WORK.parent)
    opened.plant_dir(WORK, mode=0o777)
    with pytest.raises(HookFailed, match=f"{WORK} is writable by others"):
        taken(opened)
    assert opened.podman.calls == []


def test_a_container_and_files_that_a_killed_run_left_are_replaced(host):
    host.podman.containers[calls.EXTRACT] = Container("another's", running=False)
    host.plant(WORK / calls.COPIED / "stray", b"x")
    host.plant(WORK / calls.UNITS / "stray.container", b"x")
    host.plant(WORK / calls.UPDATER / "stray", b"x")
    assert as_released(taken(host))
    assert host.podman.containers == {} and host.stat(WORK / calls.UPDATER) is None


@pytest.mark.parametrize(
    ("name", "made", "words"),
    [
        ("parishkit-sync.container", "/etc/shadow", "not a plain file"),
        ("parishkit-sync.container", {"content": b""}, "empty or too large"),
        ("parishkit-sync.container", {"content": b"x" * 65537}, "empty or too large"),
        ("Caddyfile", {"content": b"x", "uid": 1000}, "not root's alone"),
        ("Caddyfile", {"content": b"x", "mode": 0o666}, "not root's alone"),
        ("Caddyfile", {"content": b"\xff"}, "is not text"),
        ("Caddyfile", {"content": b"@SYNC_HOST@"}, "the placeholder @SYNC_HOST@"),
        ("parishkit-sync.container", {"content": b"@OTHER@"}, "placeholder @OTHER@"),
        ("cron.sh", {"content": b"x"}, "no unit's name"),
        ("parishkit-sync.service", {"content": b"x"}, "no unit's name"),
        ("sub/parishkit-sync.volume", {"content": b"x"}, "no unit's name"),
        (
            "parishkit-sync.container",
            {"content": b"[Container]\nImage=docker.io/library/nginx:latest\n"},
            "does not run one of the release's images",
        ),
    ],
)
def test_what_is_not_as_a_host_file_must_be_is_refused(host, name, made, words):
    ships(host, ONE, {**SHIPPED, name: made})
    with pytest.raises(HookFailed, match=words):
        taken(host)
    assert on_disk(host) == {} and host.quadlet.calls == []
    assert host.podman.containers == {}


@pytest.mark.parametrize("missing", hostfiles.REQUIRED)
def test_an_image_without_a_file_that_sync_needs_is_refused(host, missing):
    ships(host, ONE, {name: data for name, data in SHIPPED.items() if name != missing})
    with pytest.raises(HookFailed, match=f"does not ship {re.escape(missing)}"):
        taken(host)


def test_an_image_with_too_many_files_or_too_much_in_them_is_refused(host, monkeypatch):
    many = {f"parishkit-sync-{n}.volume": b"x" for n in range(hostfiles.NAMES)}
    ships(host, ONE, {**SHIPPED, **many})
    with pytest.raises(HookFailed, match="over 32"):
        taken(host)
    ships(host, ONE, SHIPPED)
    monkeypatch.setattr(hostfiles, "WHOLE_LIMIT", len(SHIPPED["Caddyfile"]) + 10)
    with pytest.raises(HookFailed, match="empty or too large"):
        taken(host)


def test_a_file_with_two_names_is_refused(host):
    host.plant(WORK / calls.COPIED / "a", b"x")
    store = host.durable()
    host.fs_link(WORK / calls.COPIED / "a", WORK / calls.COPIED / "b")
    at = store.open_trusted(WORK / calls.COPIED)
    with pytest.raises(HookFailed, match="another name too"):
        hostfiles.content(store, at, "a", 10)


@pytest.mark.parametrize(
    "name", ["localhost", "-x.example", "a b.example", "X.example"]
)
def test_a_host_that_is_no_public_name_is_never_written_into_a_unit(host, name):
    with pytest.raises(HookFailed, match="not a public name"):
        hostfiles.take(host.run, host.durable(), WORK, ONE, name)
    assert host.podman.calls == []


def test_a_copy_that_fails_removes_the_container(host):
    host.podman.scripted["cp"] = [Outcome(125, b"Error: no space")]
    with pytest.raises(HookFailed, match="no space"):
        taken(host)
    assert host.podman.containers == {}


def test_after_a_signal_nothing_more_is_started(host):
    host.podman.scripted["cp"] = [Outcome(raises=Interrupted(15))]
    with pytest.raises(Interrupted):
        taken(host)
    assert host.podman.calls[-1][0] == "cp"
    assert list(host.podman.containers) == [calls.EXTRACT]


def test_an_extraction_container_that_stays_names_the_way_out(host):
    host.podman.scripted["rm"] = [Outcome(125)]
    with pytest.raises(HookFailed, match=f"podman rm --force {calls.EXTRACT}"):
        taken(host)


def test_an_updater_is_taken_out_alone_and_held_to_its_record(host):
    sha256 = hashlib.sha256(b"the updater").hexdigest()
    wanted = {"path": UPDATER, "sha256": sha256}
    take = lambda made: hostfiles.take(  # noqa: E731
        host.run, host.durable(), WORK, ONE, updater=made
    )
    found = take(wanted)
    assert found.files is None and host.read(found.updater) == b"the updater"
    assert host.quadlet.calls == []
    with pytest.raises(HookFailed, match="is not the one that its release"):
        take({**wanted, "sha256": "0" * 64})
    with pytest.raises(HookFailed, match="names its updater at"):
        take({**wanted, "path": f"{paths.IMAGE_SHARE}/../../bin/sh"})


def test_units_that_podman_cannot_use_change_nothing(host):
    put(host, taken(host))
    state.clear_pending(host.durable(), "restart")
    before = on_disk(host), host.read(paths.HOST_FILES)
    unit = f"[Container]\nImage=@SYNC_IMAGE@\n{UNKNOWN}x\n"
    ships(host, TWO, {**SHIPPED, SYNC_UNIT.name: unit.encode()})
    with pytest.raises(HookFailed, match="cannot use.*NoSuchKey"):
        taken(host, TWO)
    assert before == (on_disk(host), host.read(paths.HOST_FILES))
    assert host.stat(paths.PENDING) is None


def test_a_unit_that_the_generator_passes_over_is_refused(host):
    said = b"---parishkit-sync.service---\n"
    host.programs[str(paths.BASH)] = lambda argv, call: ended(Outcome(0, said), call)
    with pytest.raises(HookFailed, match="named no service.*Podman was updated"):
        taken(host)


# Installing them.


def test_a_first_install_writes_the_files_and_says_nothing(host):
    files, notes = taken(host), []
    assert put(host, files, notes=notes)
    assert on_disk(host) == as_released(files)
    assert recorded(host) == {"files": files_of(files), "subnets": []}
    assert notes == [] and host.systemctl.reloads == 1
    # The restart is for what starts Sync to clear.
    assert state.read_pending(host.durable()) == ("restart",)


def test_a_repair_that_changes_nothing_writes_nothing(host):
    files = taken(host)
    put(host, files)
    host.durable().remove(paths.PENDING)
    assert not hostfiles.differences(host.durable(), files)
    count, stop = len(host.operations), Stops()
    assert not put(host, files, stop)
    written = {op[0] for op in host.operations[count:]}
    assert not written & {"fs_create", "fs_rename", "fs_unlink"}
    # But what an earlier run may not have flushed is flushed (R-DUR-6).
    assert ("fs_flush", paths.QUADLET_DIR) in host.operations[count:]
    assert stop.stopped == [] and host.systemctl.reloads == 1


def test_looking_for_differences_writes_nothing(host):
    files = taken(host)
    count = len(host.operations)
    found = hostfiles.differences(host.durable(), files)
    assert {file.path for file in found.files} == {file.path for file in files}
    assert not {op[0] for op in host.operations[count:]} & {
        *("fs_create", "fs_rename", "fs_unlink", "fs_fsync", "fs_flush")
    }


def test_an_update_and_then_going_back_leave_each_releases_own_units(host):
    # 13.4: what the new release dropped comes back, what it added goes.
    old, new = taken(host, ONE), taken(host, TWO)
    put(host, old)
    stop, notes = Stops(), []
    put(host, new, stop, notes)
    assert stop.stopped == [("parishkit-sync-old-volume.service",)]
    assert on_disk(host) == as_released(new)
    assert recorded(host)["files"] == files_of(new)
    put(host, old, stop, notes)
    assert stop.stopped[1:] == [("parishkit-sync-new.service",)]
    assert on_disk(host) == as_released(old)
    assert recorded(host)["files"] == files_of(old)
    assert notes == []  # A release's own changes are nobody's edits.


@pytest.mark.parametrize(
    ("path", "pending"),
    [
        (SYNC_UNIT, ("restart",)),
        (paths.CADDYFILE, ("restart",)),
        (paths.HOST_COMMAND, ()),
    ],
)
def test_a_file_changed_here_is_replaced_and_named(host, path, pending):
    files, notes = taken(host), []
    put(host, files)
    host.durable().remove(paths.PENDING)
    host.plant(path, b"mine\n", mode=0o600)
    reloads = host.systemctl.reloads
    put(host, files, notes=notes)
    assert on_disk(host) == as_released(files)
    assert notes == [
        f"{path} had been changed on this server: this release's file replaces it."
    ]
    assert state.read_pending(host.durable()) == pending
    assert host.systemctl.reloads == reloads + (path == SYNC_UNIT)


@pytest.mark.parametrize("meta", [{"mode": 0o600}, {"mode": 0o644, "uid": 1000}])
def test_another_mode_or_owner_is_put_right(host, meta):
    files = taken(host)
    put(host, files)
    host.plant(SYNC_UNIT, host.read(SYNC_UNIT), **meta)
    put(host, files)
    assert host.stat(SYNC_UNIT) == ("file", 0o644, 0, 0)


def test_a_dropped_unit_that_was_changed_is_named_as_it_goes(host):
    put(host, taken(host))
    host.plant(OLD_UNIT, b"mine\n")
    notes = []
    put(host, taken(host, TWO), notes=notes)
    assert host.stat(OLD_UNIT) is None
    assert notes == [
        f"{OLD_UNIT} had been changed on this server: it is removed, since this "
        "release does not ship it."
    ]


def test_a_unit_that_the_record_does_not_name_is_left_and_named_each_time(host):
    mine = paths.QUADLET_DIR / "parishkit-sync-mine.container"
    other = paths.QUADLET_DIR / "other.container"
    drop_in = paths.QUADLET_DIR / "parishkit-sync.container.d/10-mine.conf"
    for path in (mine, other, drop_in):
        host.plant(path, b"mine\n")
    for target in (ONE, TWO):
        notes = []
        put(host, taken(host, target), notes=notes)
        (said,) = notes
        assert said.startswith(f"{mine} is not a file that Sync's record names")
    assert {host.read(path) for path in (mine, other, drop_in)} == {b"mine\n"}


def test_a_shipped_name_that_was_there_already_is_replaced_and_named(host):
    host.plant(SYNC_UNIT, b"mine\n")
    notes = []
    put(host, taken(host), notes=notes)
    (said,) = notes
    assert said.startswith(f"{SYNC_UNIT} was here already")


@pytest.mark.parametrize(
    "damaged",
    [
        b"",
        b"{}\n",
        b"[]\n",
        b'{"files": {"/a": []}, "subnets": []}\n',
        b'{"files": {"../a": ["' + b"0" * 64 + b'"]}, "subnets": []}\n',
        b'{"files": {}, "subnets": ["x"]}\n',
        b'{"files": {}, "subnets": []}',
    ],
)
def test_with_a_damaged_record_nothing_is_removed_and_a_new_one_written(host, damaged):
    put(host, taken(host))
    host.plant(paths.HOST_FILES, damaged)
    new, stop, notes = taken(host, TWO), Stops(), []
    put(host, new, stop, notes)
    assert stop.stopped == [] and host.stat(OLD_UNIT) is not None
    assert notes[0].startswith(f"{paths.HOST_FILES}, the record of the files")
    assert notes[1].startswith(f"{OLD_UNIT} is not a file that Sync's record names")
    assert len(notes) == 2
    assert recorded(host)["files"] == files_of(new)


@pytest.mark.parametrize("lost", [b"", b"{}\n", None])
def test_a_repair_writes_a_bad_record_again_so_a_later_release_can_drop(host, lost):
    # No file differs, so nothing but the record would bring a caller here. Left
    # as it is, the unit that the next release drops would stay for good.
    old = taken(host)
    put(host, old)
    host.durable().remove(paths.PENDING)
    host.durable().remove(paths.HOST_FILES)
    if lost is not None:
        host.plant(paths.HOST_FILES, lost)
    found, stop, notes = hostfiles.differences(host.durable(), old), Stops(), []
    assert found and not (found.needs or found.files or found.services)
    put(host, old, stop, notes)
    assert [note.split(",")[0] for note in notes] == (
        [] if lost is None else [str(paths.HOST_FILES)]
    )
    assert stop.stopped == [] and state.read_pending(host.durable()) == ()
    assert recorded(host)["files"] == files_of(old)
    assert not hostfiles.differences(host.durable(), old)
    put(host, taken(host, TWO), stop)
    assert host.stat(OLD_UNIT) is None and len(stop.stopped) == 1


def test_what_an_earlier_run_still_owes_is_kept(host):
    # A reload that is owed is made, also by a change that needs none.
    files = taken(host)
    put(host, files)
    state.record_pending(host.durable(), ["daemon-reload"])
    host.plant(paths.CADDYFILE, b"mine\n")
    reloads = host.systemctl.reloads
    put(host, files)
    assert host.systemctl.reloads == reloads + 1
    assert state.read_pending(host.durable()) == ("restart",)


def test_a_file_with_another_name_is_replaced(host):
    # Whoever has the other name could change the file.
    files = taken(host)
    put(host, files)
    mine = paths.ROOT / "etc/mine"
    host.fs_link(SYNC_UNIT, mine)
    (found,) = hostfiles.differences(host.durable(), files).files
    assert found.path == SYNC_UNIT
    put(host, files)
    assert host.durable().lstat(SYNC_UNIT).st_nlink == 1
    assert host.durable().lstat(mine).st_nlink == 1


def test_an_edit_is_named_again_if_the_run_was_cut_before_it_was_replaced():
    # So what somebody wrote is never recorded as Sync's own.
    def begun():
        host, _, new = upgraded()
        host.plant(SYNC_UNIT, b"mine\n", mode=0o644)
        return host, new

    probe, new = begun()
    start = len(probe.operations)
    put(probe, new)
    cut = 0
    for index in range(start, len(probe.operations)):
        host, new = begun()
        host.cut_at = index
        with pytest.raises(PowerCut):
            put(host, new)
        after = host.killed()
        if after.read(SYNC_UNIT) == b"mine\n":
            notes, cut = [], cut + 1
            put(after, new, notes=notes)
            assert [note.split(" ")[0] for note in notes] == [str(SYNC_UNIT)]
            sums = recorded(after)["files"][str(SYNC_UNIT)]
            assert hashlib.sha256(b"mine\n").hexdigest() not in sums
    assert cut > 10


@pytest.mark.parametrize("number", [errno.EIO, errno.EACCES])
@pytest.mark.parametrize("operation", ["fs_lstat", "fs_open_read", "fs_read"])
def test_a_record_that_cannot_be_read_now_refuses_before_any_change(
    host, monkeypatch, number, operation
):
    # Taken for damage, a passing fault would leave the dropped unit for good.
    put(host, taken(host))
    new, stop, notes = taken(host, TWO), Stops(), []
    before, real, opened = host.snapshot(), getattr(host, operation), []

    def failing(target, *more):
        if operation == "fs_read" or target == paths.HOST_FILES:
            opened.append(target)
            raise OSError(number, "a fault")
        return real(target, *more)

    with monkeypatch.context() as patched:
        patched.setattr(host, operation, failing)
        with pytest.raises(HookFailed, match="could not be read"):
            put(host, new, stop, notes)
    assert host.snapshot() == before and len(opened) == 1
    assert (stop.stopped, notes) == ([], [])
    put(host, new, stop, notes)
    assert on_disk(host) == as_released(new) and notes == []


def test_what_a_newer_release_recorded_is_left_and_kept(host):
    # After a rollback this release reads what a newer one wrote.
    files = taken(host)
    put(host, files)
    later = paths.CONFIG_DIR / "later.conf"
    host.plant(later, b"later\n")
    kept = {str(later): ["0" * 64]}
    written = {"files": {**files_of(files), **kept}, "subnets": [], "later": {"a": 1}}
    host.plant(paths.HOST_FILES, json.dumps(written).encode() + b"\n")
    new, notes = taken(host, TWO), []
    put(host, new, notes=notes)
    assert host.read(later) == b"later\n" and notes == []
    assert recorded(host) == {**written, "files": {**files_of(new), **kept}}


@pytest.mark.parametrize("path", [SYNC_UNIT, paths.CADDYFILE, OLD_UNIT])
def test_a_directory_in_a_files_place_is_refused_before_anything_changes(host, path):
    put(host, taken(host))
    new = taken(host, TWO)
    host.durable().remove(path)
    host.plant_dir(path)
    before = host.snapshot()
    stop = Stops()
    with pytest.raises(HookFailed, match=f"{path} is a directory"):
        put(host, new, stop)
    assert host.snapshot() == before and stop.stopped == []


def test_a_link_in_a_files_place_is_replaced_and_what_it_names_is_not(host):
    host.plant(paths.ROOT / "etc/mine", b"mine\n")
    host.plant_link(SYNC_UNIT, "/etc/mine")
    files = taken(host)
    put(host, files)
    assert on_disk(host) == as_released(files)
    assert host.read(paths.ROOT / "etc/mine") == b"mine\n"


@pytest.mark.parametrize("error", [HookFailed("it hangs"), Interrupted(15)])
def test_a_stop_that_fails_leaves_every_file_as_it_was(host, error):
    old, new = taken(host, ONE), taken(host, TWO)
    put(host, old)
    before = on_disk(host), host.read(paths.HOST_FILES)
    with pytest.raises(type(error)):
        put(host, new, Stops(error))
    assert before == (on_disk(host), host.read(paths.HOST_FILES))
    assert state.read_pending(host.durable()) == state.PENDING_ITEMS
    # Going back then has nothing to do but the reload it asked for, and no
    # caller that asks first may pass it over: it would stay owed for good.
    reloads, stop = host.systemctl.reloads, Stops()
    found = hostfiles.differences(host.durable(), old)
    assert found and not (found.needs or found.files or found.services)
    put(host, old, stop)
    assert host.systemctl.reloads == reloads + 1 and stop.stopped == []
    assert before == (on_disk(host), host.read(paths.HOST_FILES))
    assert state.read_pending(host.durable()) == ("restart",)
    assert not hostfiles.differences(host.durable(), old)


@pytest.mark.parametrize("pending", [b"", b"restart", b"reboot\n", b"\xff\n"])
def test_a_pending_list_that_cannot_be_read_is_work_too(host, pending):
    files = taken(host)
    put(host, files)
    host.plant(paths.PENDING, pending)
    reloads = host.systemctl.reloads
    assert hostfiles.differences(host.durable(), files)
    put(host, files)
    assert host.systemctl.reloads == reloads + 1
    assert state.read_pending(host.durable()) == ("restart",)
    assert host.read(paths.PENDING) == b"restart\n"
    assert not hostfiles.differences(host.durable(), files)


def test_a_reload_that_fails_is_still_owed(host):
    files = taken(host)
    host.systemctl.scripted["daemon-reload"] = [Outcome(1)]
    with pytest.raises(HookFailed, match="systemctl exited with status 1"):
        put(host, files)
    assert state.read_pending(host.durable()) == state.PENDING_ITEMS
    found = put(host, files)
    assert found.owed and not (found.files or found.needs)
    assert state.read_pending(host.durable()) == ("restart",)


def swept(host):
    """The next run's sweep of what atomic writes left (R-DUR-26)."""
    store = host.durable()
    table = paths.WRITTEN_ATOMICALLY | {OLD_UNIT, NEW_UNIT}
    for path in state.leftovers(store, table)[0]:
        store.remove(path)


def upgraded():
    """A host with release ONE installed and TWO's files taken, and what each
    installs."""
    host = SyncHost()
    for where in paths.OWN_DIRS:
        host.plant_dir(where)
    old = (
        hostfiles.File(SYNC_UNIT, b"old\n", 0o644),
        hostfiles.File(OLD_UNIT, b"old\n", 0o644),
        hostfiles.File(paths.CADDYFILE, b"old\n", 0o644),
        hostfiles.File(paths.HOST_COMMAND, b"old\n", 0o755),
    )
    new = (
        hostfiles.File(SYNC_UNIT, b"new\n", 0o644),
        hostfiles.File(NEW_UNIT, b"new\n", 0o644),
        hostfiles.File(paths.CADDYFILE, b"old\n", 0o644),
        hostfiles.File(paths.HOST_COMMAND, b"new\n", 0o755),
    )
    put(host, old)
    host.durable().remove(paths.PENDING)
    return host, old, new


@pytest.mark.parametrize("how", ["power cut", "kill", "failure"])
@pytest.mark.parametrize("back", [False, True], ids=["again", "back"])
def test_an_install_cut_at_any_operation_is_ended_by_the_next_run(how, back):
    # Whether the next run goes on to the new release or back to the old, each
    # file is whole at every cut, a cut among them leaves the list that says
    # what is owed, and nobody's edit is ever named.
    probe, old, new = upgraded()
    start = len(probe.operations)
    put(probe, new)
    seen = set()
    for index in range(start, len(probe.operations)):
        host, old, new = upgraded()
        if how == "failure":
            host.failures[index] = OSError(5, "Input/output error")
            # A few are borne: a close of what was only read, say. None is ever
            # taken for a damaged record.
            said = []
            with contextlib.suppress(OSError, NotFlushed, HookFailed):
                put(host, new, notes=said)
            assert said == []
            after = [host]
        else:
            host.cut_at = index
            with pytest.raises(PowerCut):
                put(host, new)
            after = host.reboots() if how == "power cut" else [host.killed()]
        for found in after:
            swept(found)
            files = on_disk(found)
            wholes = [as_released(old), as_released(new)]
            for path, file in files.items():
                assert file in [whole.get(path) for whole in wholes]
            owed = state.read_pending(found.durable())
            if files != wholes[0]:
                assert "restart" in owed
                seen.add(files == wholes[1])
            goal, notes = old if back else new, []
            put(found, goal, notes=notes)
            assert on_disk(found) == as_released(goal) and notes == []
            assert recorded(found)["files"] == files_of(goal)
            assert "daemon-reload" not in state.read_pending(found.durable())
    assert seen == {False, True}


# sync.yaml.

OURS, NOW, EXTRA = "10.89.0.0/24", "10.89.7.0/24", "192.0.2.1"
YAML = """# Mine.
allowed_hosts: [sync.parish.example]
trusted_proxies: [{}]  # ours
bind: 0.0.0.0:8000
"""


@pytest.fixture
def reading(host, tmp_path):
    """The host, its network's subnet, and an image that reads the bootstrap
    file as the real one does: with ``runtime.load``."""
    host.podman.networks[oneoff.NETWORK] = [NOW]
    host.plant(
        paths.HOST_FILES, json.dumps({"files": {}, "subnets": [OURS]}).encode() + b"\n"
    )

    def answer(options, command):
        (mounted,) = options["--volume"]
        source, where, how = mounted.split(":")
        assert (where, how) == (str(paths.IMAGE_SYNC_YAML), "ro")
        assert options["--network"] == ["none"]
        place = tmp_path / "sync.yaml"
        place.write_bytes(host.read(source))
        try:
            found = runtime.load(place)
        except runtime.ConfigError as error:
            return Outcome(1, str(error).encode())
        values = {
            key: [str(each) for each in value]
            if isinstance(value, tuple)
            else str(value)
            for key, value in vars(found).items()
        }
        return Outcome(0, json.dumps({"format": 1, "bootstrap": values}).encode())

    host.podman.answers["bootstrap"] = answer
    return host


def trust(host, text=None, notes=None):
    """Have ``sync.yaml``, of ``text``, trust the network's subnet."""
    if text is not None:
        host.plant(paths.SYNC_YAML, text.encode(), mode=0o644)
    return hostfiles.trusted_proxies(
        *(host.durable(), host.run, calls.OneOffs(RUN_ID), WORK, ONE.image),
        ([] if notes is None else notes).append,
    )


@pytest.mark.parametrize(
    ("before", "after"),
    [
        (OURS, NOW),
        (f'"{OURS}"', NOW),
        ("", NOW),
        # An administrator's own, beside Sync's, in either order.
        (f"{OURS}, {EXTRA}", f"{NOW}, {EXTRA}"),
        (f"'{EXTRA}', {OURS},", f"'{EXTRA}', {NOW}"),
        (f"{NOW}, {OURS}, {EXTRA}", f"{NOW}, {EXTRA}"),
        ("2001:db8::/32, 10.89.0.0/24", f"2001:db8::/32, {NOW}"),
    ],
)
def test_only_syncs_own_subnet_changes(reading, before, after):
    assert trust(reading, YAML.format(before))
    assert reading.read(paths.SYNC_YAML).decode() == YAML.format(after)
    assert reading.stat(paths.SYNC_YAML) == ("file", 0o644, 0, 0)
    assert recorded(reading)["subnets"] == [NOW]
    assert state.read_pending(reading.durable()) == ("restart",)
    assert reading.podman.containers == {}


@pytest.mark.parametrize("value", [NOW, f'"{NOW}"', f"{EXTRA}, {NOW}", f"{NOW},"])
def test_a_file_that_trusts_the_subnet_already_is_not_written(reading, value):
    assert not trust(reading, YAML.format(value))
    assert reading.read(paths.SYNC_YAML).decode() == YAML.format(value)
    assert recorded(reading)["subnets"] == [NOW]
    assert state.read_pending(reading.durable()) == ()
    assert reading.podman.started == []


def test_line_endings_and_a_missing_last_space_are_kept(reading):
    text = f"bind: a:1\r\ntrusted_proxies: [{OURS}]\r\n"
    trust(reading, text)
    assert reading.read(paths.SYNC_YAML).decode() == text.replace(OURS, NOW)


@pytest.mark.parametrize(
    ("value", "names"),
    [
        # Sync's own, in the record or already right: nothing to say.
        (OURS, None),
        (NOW, None),
        ("", None),
        # What is left beside it, when the file changes or the record is behind.
        (f"{OURS}, {EXTRA}, 10.89.3.0/24", f"{EXTRA}/32, 10.89.3.0/24"),
        (f"{NOW}, 10.89.3.0/24", "10.89.3.0/24"),
    ],
)
def test_every_other_entry_that_stays_trusted_is_named_once(reading, value, names):
    notes = []
    trust(reading, YAML.format(value), notes)
    if names is None:
        assert notes == []
    else:
        (said,) = notes
        assert f"also trusts {names}, which" in said
        assert "an earlier subnet of Sync's network, take it out" in said
    again = []
    assert not trust(reading, notes=again)
    assert again == []


def test_what_stays_is_named_also_when_a_cut_run_had_recorded_the_subnet(reading):
    record = {"files": {}, "subnets": [OURS, NOW]}
    reading.plant(paths.HOST_FILES, json.dumps(record).encode() + b"\n")
    notes = []
    assert trust(reading, YAML.format(f"{OURS}, {EXTRA}"), notes)
    assert len(notes) == 1 and f"also trusts {EXTRA}/32, which" in notes[0]


@pytest.mark.parametrize("wide", ["10.89.0.0/16", "10.0.0.0/8", "0.0.0.0/0"])
@pytest.mark.parametrize("beside", [[], ["2001:db8::/32", EXTRA]])
def test_a_wider_entry_that_trusts_the_subnet_already_is_left(reading, wide, beside):
    # An administrator widened Sync's own: Sync works, so nothing is refused.
    text = YAML.format(", ".join([*beside, wide]))
    for _ in range(2):
        notes = []
        assert not trust(reading, text, notes)
        assert f"trusts {wide}, which has the subnet of Sync's network" in notes[0]
        assert [
            f"also trusts 2001:db8::/32, {EXTRA}/32, which" in n for n in notes
        ] == ([False, True] if beside else [False])
        assert reading.read(paths.SYNC_YAML).decode() == text
        # Sync wrote nothing, so its record says what it did.
        assert recorded(reading)["subnets"] == [OURS]
    assert state.read_pending(reading.durable()) == ()
    assert reading.podman.started == []
    reading.plant(paths.SYNC_YAML, text.encode(), mode=0o600)
    assert trust(reading)
    assert recorded(reading)["subnets"] == [OURS]


def test_syncs_own_entry_still_changes_beside_a_wider_one(reading):
    assert trust(reading, YAML.format(f"{OURS}, 10.0.0.0/8"))
    assert reading.read(paths.SYNC_YAML).decode() == YAML.format(f"{NOW}, 10.0.0.0/8")
    assert recorded(reading)["subnets"] == [NOW]


@pytest.mark.parametrize(
    ("ended", "words"),
    [
        (Outcome(1, b"parishkit-sync: no such key"), "Sync cannot read .*no such key"),
        (Outcome(125, b"no space"), "could not be asked.*125: no space.*nothing of"),
        (Outcome(4), "could not be asked.*status 4"),
        (Outcome(None, timed_out=True), "could not be asked.*within its limit"),
    ],
)
def test_no_answer_is_not_told_as_a_file_that_the_image_refuses(reading, ended, words):
    reading.podman.answers["bootstrap"] = lambda *_: ended
    with pytest.raises(HookFailed, match=words) as no:
        trust(reading, YAML.format(OURS))
    assert ("Put that file right" in str(no.value)) == (ended.status == 1)
    assert reading.read(paths.SYNC_YAML).decode() == YAML.format(OURS)


def test_an_image_that_breaks_says_nothing_of_the_file_either(reading, tmp_path):
    wrote = no_database(tmp_path)  # Any error that Sync did not foresee.
    reading.podman.answers["bootstrap"] = lambda *_: Outcome(1, wrote)
    with pytest.raises(HookFailed, match="could not be asked") as no:
        trust(reading, YAML.format(OURS))
    assert "DatabaseError: file is not a database. This says nothing" in no.value.reason
    assert "Traceback" not in str(no.value) and "that file right" not in str(no.value)


def test_what_an_earlier_run_still_owes_is_kept_beside_the_restart(reading):
    state.record_pending(reading.durable(), {"daemon-reload"})
    assert trust(reading, YAML.format(OURS))
    assert set(state.read_pending(reading.durable())) == {"daemon-reload", "restart"}


@pytest.mark.parametrize("record", [b"", b"{}\n", None])
@pytest.mark.parametrize("value", [OURS, NOW])
def test_a_bad_record_is_never_made_a_good_one_without_files(reading, record, value):
    if record is None:
        reading.durable().remove(paths.HOST_FILES)
    else:
        reading.plant(paths.HOST_FILES, record)
    with pytest.raises(HookFailed, match="record of the files.*cannot be used") as no:
        trust(reading, YAML.format(value))
    assert "Run this again" in no.value.advice
    assert reading.read(paths.SYNC_YAML).decode() == YAML.format(value)
    if record is None:
        assert reading.stat(paths.HOST_FILES) is None
    else:
        assert reading.read(paths.HOST_FILES) == record


def test_a_save_made_during_the_run_is_not_lost(reading):
    real, saved = reading.podman.answers["bootstrap"], YAML.format(f"{OURS}, {EXTRA}")

    def answer(options, command):
        ended = real(options, command)
        reading.plant(paths.SYNC_YAML, saved.encode(), mode=0o644)
        return ended

    reading.podman.answers["bootstrap"] = answer
    with pytest.raises(HookFailed, match="changed by somebody while this run"):
        trust(reading, YAML.format(OURS))
    assert reading.read(paths.SYNC_YAML).decode() == saved
    # The next run knows Sync's own entry still.
    reading.podman.answers["bootstrap"] = real
    assert trust(reading)
    assert reading.read(paths.SYNC_YAML).decode() == YAML.format(f"{NOW}, {EXTRA}")


def test_a_mode_that_sync_could_not_read_is_put_right(reading):
    reading.plant(paths.SYNC_YAML, YAML.format(NOW).encode(), mode=0o600)
    assert trust(reading)
    assert reading.stat(paths.SYNC_YAML) == ("file", 0o644, 0, 0)


@pytest.mark.parametrize(
    ("text", "words"),
    [
        # An administrator's own, and none that the record names as Sync's.
        (YAML.format(EXTRA), "none that Sync's record.*Add 10.89.7.*any earlier"),
        # Inside the subnet, or beside it, trusts only some of it or none.
        (YAML.format("10.89.7.0/25, 10.89.6.0/24"), "none that has the subnet"),
        (YAML.format(f"{EXTRA}, 192.0.2.2"), "none that Sync's record.*Add 10.89.7"),
        ("bind: a:1\n", "no line for trusted_proxies"),
        (f"trusted_proxies:\n  - {OURS}\n", "no line for trusted_proxies"),
        (f"trusted_proxies: [{OURS}]\n" * 2, "no line for trusted_proxies"),
        (f"trusted_proxies: [{OURS},\n  {EXTRA}]\n", "no line for"),
        ("trusted_proxies: [nowhere]\n", "no line for"),
        (f"{{trusted_proxies: [{OURS}]}}\n", "no line for"),
        # One that Sync itself could not start with.
        (YAML.format(OURS) + "later_key: 1\n", "Sync cannot read"),
        (YAML.format(OURS) + "bind: twice\n", "Sync cannot read"),
        # The line is another value's text, and no setting at all.
        (f'bind: "a\ntrusted_proxies: [{OURS}]\n "\n', "would not give Sync the right"),
        (f"trusted_proxies: [{OURS}]", "cut short"),
    ],
)
def test_a_file_that_cannot_be_changed_surely_is_refused(reading, text, words):
    with pytest.raises(HookFailed, match=f"(?s){words}"):
        trust(reading, text)
    assert reading.read(paths.SYNC_YAML).decode() == text
    assert recorded(reading)["subnets"] == [OURS]
    assert state.read_pending(reading.durable()) == ()


def test_another_value_that_would_change_is_refused(reading):
    real, seen = reading.podman.answers["bootstrap"], []

    def answer(options, command):
        said = json.loads(real(options, command).output)
        seen.append(said)
        said["bootstrap"]["bind"] = str(len(seen))
        return Outcome(0, json.dumps(said).encode())

    reading.podman.answers["bootstrap"] = answer
    with pytest.raises(HookFailed, match="would change another setting"):
        trust(reading, YAML.format(OURS))
    assert reading.read(paths.SYNC_YAML).decode() == YAML.format(OURS)


@pytest.mark.parametrize(
    "subnets",
    [
        *([], [OURS, NOW], ["fd00::/64"], [NOW, "fd00::/64"]),
        # Not private, or wider than Podman would make it.
        *(["0.0.0.0/0"], ["192.0.2.0/24"], ["172.32.0.0/16"], ["10.88.0.0/15"]),
        *(["10.0.0.0/8"], ["192.168.0.0/15"], ["10.89.7.1/24"], ["nowhere"]),
    ],
)
def test_a_network_without_one_ipv4_subnet_is_refused(reading, subnets):
    reading.podman.networks[oneoff.NETWORK] = subnets
    with pytest.raises(HookFailed, match="does not have one private IPv4 subnet"):
        trust(reading, YAML.format(OURS))


@pytest.mark.parametrize("subnet", ["10.88.0.0/16", "172.16.0.0/16", "192.168.5.0/24"])
def test_a_private_subnet_of_any_range_is_taken(reading, subnet):
    reading.podman.networks[oneoff.NETWORK] = [subnet]
    assert trust(reading, YAML.format(OURS))
    assert reading.read(paths.SYNC_YAML).decode() == YAML.format(subnet)


def test_a_network_that_is_not_there_is_refused(reading):
    reading.podman.networks.clear()
    with pytest.raises(HookFailed, match="reading the network parishkit-sync failed"):
        trust(reading, YAML.format(OURS))


def test_a_subnet_that_was_not_flushed_is_flushed_before_the_record_forgets(reading):
    # The first run ends between the file's rename and its flush. The next finds the
    # subnet there, and then the power goes.
    reading.podman.answers["bootstrap"] = lambda *_: Outcome(
        0, json.dumps({"bootstrap": {"trusted_proxies": [NOW]}}).encode()
    )
    flush = reading.fs_flush

    def fails(path):
        """The directory's flush, once the new file is there."""
        if path == paths.CONFIG_DIR and NOW.encode() in reading.read(paths.SYNC_YAML):
            raise OSError(errno.EIO, "Input/output error")
        return flush(path)

    reading.fs_flush = fails
    with pytest.raises(NotFlushed):
        trust(reading, YAML.format(OURS))
    reading.fs_flush = flush
    assert not trust(reading)
    for found in reading.reboots():
        assert found.read(paths.SYNC_YAML).decode() == YAML.format(NOW)
        assert recorded(found)["subnets"] == [NOW]


@pytest.mark.parametrize("how", ["power cut", "kill"])
def test_a_subnet_written_when_cut_is_ended_by_the_next_run(reading, how):
    # An administrator's extra proxy is never lost to a cut, nor is Sync's own
    # entry taken for one: the record names both before the file changes.
    def begun():
        host = SyncHost()
        for where in paths.OWN_DIRS:
            host.plant_dir(where)
        host.plant_dir(WORK, mode=0o700)
        record = json.dumps({"files": {}, "subnets": [OURS]}).encode() + b"\n"
        host.plant(paths.HOST_FILES, record)
        host.plant(paths.SYNC_YAML, YAML.format(f"{EXTRA}, {OURS}").encode(), 0o644)
        host.podman.networks[oneoff.NETWORK] = [NOW]
        host.podman.images.add(ONE.image)
        read = {"trusted_proxies": [f"{EXTRA}/32", NOW]}
        host.podman.answers["bootstrap"] = lambda *_: Outcome(
            0, json.dumps({"bootstrap": dict(read)}).encode()
        )
        return host

    probe = begun()
    trust(probe)
    done = YAML.format(f"{EXTRA}, {NOW}").encode()
    assert probe.read(paths.SYNC_YAML) == done
    for index in range(len(probe.operations)):
        host = begun()
        host.cut_at = index
        with pytest.raises(PowerCut):
            trust(host)
        for found in host.reboots() if how == "power cut" else [host.killed()]:
            swept(found)
            if found.read(paths.SYNC_YAML) == done:
                assert "restart" in state.read_pending(found.durable())
            # The network may have another subnet again by then.
            found.podman.networks[oneoff.NETWORK] = ["10.89.9.0/24"]
            found.podman.answers["bootstrap"] = lambda *_: Outcome(
                0,
                b'{"bootstrap": {"trusted_proxies": ["192.0.2.1/32", "10.89.9.0/24"]}}',
            )
            trust(found)
            text = YAML.format(f"{EXTRA}, 10.89.9.0/24")
            assert found.read(paths.SYNC_YAML).decode() == text
            assert recorded(found)["subnets"] == ["10.89.9.0/24"]
