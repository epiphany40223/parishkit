"""The snapshot of Sync's database that an update makes before its change (tier L).

Everything is the fake host's: its Podman's one-off writes Sync's own copy, as Sync's
user, into the directory it mounts. Whatever ends the hook, the power at any operation
included, the state directory then has a whole snapshot and its name, or no name, and
the next update can make its own (R-DUR-1, 3, 8, 9, 10, 11, R-OTH-11). The whole runs
with a snapshot, cut at each call, are ``test_barrier.py``'s.
"""

import contextlib
import errno
import hashlib
import json
import re
import sqlite3

import pytest
from hosttools.fakefs import PowerCut

from parishkit.hosttools import durable
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.output import SHOWN_LIMIT
from parishkit.hosttools.records import dumped
from parishkit.hosttools.supervise import Interrupted
from parishkit.sync import dbcopy
from parishkit.sync.host import backup as copies
from parishkit.sync.host import before, calls, paths, preflight, snapshot, state

from .fakepodman import Outcome
from .synchost import SyncHost
from .test_backup import DB, USER, writes
from .test_barrier import PLAN, Hook, longest_copy
from .test_hostfiles import ONE, TWO
from .test_install_setup import STATE, repair
from .test_preflight_disk import database

MIB = preflight.MIB
LOOK = ("restore", "--check")
OURS = (paths.SNAPSHOT_FOR, paths.SNAPSHOT, paths.SNAPSHOT_NEW, paths.SNAPSHOT_WORK)
NAMED = {
    "release": ONE.tag,
    "sync_image": ONE.image,
    "size": len(DB),
    "sha256": hashlib.sha256(DB).hexdigest(),
}


def ready(host):
    """Have Sync's ``backup`` write its copy on ``host`` and flush it, as SQLite
    does."""
    write = writes(host)

    def copied(options, command):
        write(options, command)
        host._sync(host._lookup(paths.SNAPSHOT_WORK / copies.COPY))

    host.podman.answers["backup"] = lambda *_: Outcome(acts=copied)
    return host


@pytest.fixture
def host(tmp_path, monkeypatch):
    """ONE installed, and an updater that may install."""
    monkeypatch.setattr(before, "INSTALLS", True)
    made = ready(repair(tmp_path))
    database(made, len(DB))
    return made


def bare():
    """A host with nothing but what the hook needs, for the sweeps."""
    made = ready(SyncHost())
    made.plant_dir(paths.STATE_DIR, mode=0o700)
    made.plant(paths.STATE, json.dumps(STATE).encode() + b"\n")
    made.podman.images.add(ONE.image)
    database(made, len(DB))
    return made


def left(host):
    """Which of the snapshot's names are there."""
    return [path for path in OURS if host.stat(path)]


def old(host, name=True):
    """The last update's snapshot."""
    host.plant(paths.SNAPSHOT, b"the last one")
    if name:
        host.plant(paths.SNAPSHOT_FOR, b'{"release": "sync-v0.0.9"}\n')


def whole(host):
    """That there is a snapshot of ONE's database, with its name, and nothing else."""
    assert left(host) == [paths.SNAPSHOT_FOR, paths.SNAPSHOT]
    for path in left(host):
        assert host.stat(path) == ("file", 0o600, 0, 0)
    assert host.read(paths.SNAPSHOT) == DB
    assert json.loads(host.read(paths.SNAPSHOT_FOR)) == NAMED


def refused(host, words, hook=None):
    """That the hook fails in words the engine can show, and leaves nothing behind."""
    hook = hook or Hook(host)
    with pytest.raises(HookFailed, match=words) as no:
        snapshot.backup(hook)
    assert len(str(no.value)) <= SHOWN_LIMIT, str(no.value)
    assert (
        left(host) == []
        and not host._handles
        and not host.podman.containers.get(calls.oneoff.name(1, hook.run_id))
    )
    return " ".join(hook.notes)


# The copy.


def test_a_snapshot_is_roots_copy_and_says_whose_database_it_is(host):
    hook = Hook(host)
    assert before.HOOKS["backup"](hook) is None
    whole(host)
    (made,) = [each for each in host.podman.started if each[3][0] == "backup"]
    _, image, options, command, _ = made
    assert image == ONE.image and options["--network"] == ["none"]
    # Going back signs nobody out.
    copy = str(paths.IMAGE_BACKUP / paths.DATABASE)
    assert command == ("backup", "--keep-sessions", copy)
    assert not [each for each in options["--volume"] if str(paths.KEYRING) in each]
    assert str(paths.SNAPSHOT) in hook.notes[0] and not host._handles


def test_sync_gets_a_directory_of_its_own_user_alone(host):
    seen = []
    write = writes(host)

    def act(options, command):
        seen.append(host.stat(paths.SNAPSHOT_WORK))
        write(options, command)

    host.podman.answers["backup"] = lambda *_: Outcome(acts=act)
    snapshot.backup(Hook(host))
    assert seen == [("dir", 0o700, USER, USER)]


def test_a_disk_without_nameless_files_gets_the_same(host, monkeypatch):
    def none(*_):
        raise OSError(errno.EOPNOTSUPP, "not supported")

    monkeypatch.setattr(host, "fs_tmpfile_at", none)
    snapshot.backup(Hook(host))
    whole(host)
    assert host.fs_lstat(paths.SNAPSHOT).st_nlink == 1


def test_an_old_snapshot_and_what_a_cut_left_go_before_the_copy(host):
    """``prune`` should have removed them, but what it cannot do is only said."""
    old(host)
    host.plant(paths.SNAPSHOT_NEW, b"half")
    host.plant_dir(paths.SNAPSHOT_WORK, mode=0o700, uid=USER, gid=USER)
    host.plant(paths.SNAPSHOT_WORK / copies.COPY, b"half", uid=USER, gid=USER)
    snapshot.backup(Hook(host))
    whole(host)


def looks(host):
    """The one-offs that looked at a copy, in order."""
    return [each for each in host.podman.started if each[3][:2] == LOOK]


def test_the_release_that_runs_looks_at_its_own_copy_before_root_makes_one(host):
    """In going back it would be too late to learn that it refuses it."""
    seen = []

    def look(options, command):
        seen.append((left(host), host.read(paths.SNAPSHOT_WORK / copies.COPY)))

    host.podman.answers["restore"] = lambda *_: Outcome(acts=look)
    hook = Hook(host)
    snapshot.backup(hook)
    whole(host)
    assert seen == [([paths.SNAPSHOT_WORK], DB)]
    ((_, image, options, command, _),) = looks(host)
    assert image == ONE.image and options["--network"] == ["none"]
    assert command == (*LOOK, str(paths.IMAGE_RESTORE / paths.DATABASE))
    # It can change neither the copy nor the database, and has no key.
    places = {paths.SNAPSHOT_WORK, paths.SYNC_YAML, calls.oneoff.DATA_VOLUME}
    assert {each.split(":")[0] for each in options["--volume"]} == set(map(str, places))
    assert all(each.endswith(":ro") for each in options["--volume"])


def of_a_newer_release():
    """What ``restore --check`` really writes of a newer release's database."""
    with contextlib.closing(sqlite3.connect(":memory:")) as copy:
        copy.execute("CREATE TABLE django_migrations (app TEXT, name TEXT)")
        copy.execute("CREATE TABLE sync_core_coresettings (id INTEGER)")
        copy.execute("INSERT INTO django_migrations VALUES ('sync_core', '0099_new')")
        with pytest.raises(dbcopy.Newer) as refused:
            dbcopy.usable(copy, dbcopy.Release(frozenset(), {}))
    return f"CommandError: {refused.value}\n".encode()


def test_a_sync_that_refuses_its_own_database_is_not_updated_and_says_so(host):
    """Nobody chose a backup here, so the image's words alone would mislead."""
    wrote = of_a_newer_release()
    answer = Outcome(calls.NEWER, wrote, leaves=True)
    host.podman.answers["restore"] = lambda *_: answer
    hook = Hook(host)
    refused(host, f"the Sync that runs, {ONE.tag}, cannot use its own", hook)
    # What it does not know is in the log whole, between words that explain it.
    first, said, last = hook.notes[-3:]
    assert first == snapshot.SAYS and last == snapshot.WHAT_TO_DO
    assert "sync_core.0099_new" in said and "Choose one made before" in said
    assert len(looks(host)) == 1
    longest = snapshot.ITS_OWN.format(tag="sync-v999.999.999")
    assert len(longest) <= SHOWN_LIMIT


@pytest.mark.parametrize("status", [1, 137])
def test_a_look_at_the_copy_that_fails_ends_the_update_before_it_begins(host, status):
    wrote = b"CommandError: This backup cannot be read.\n"
    host.podman.answers["restore"] = lambda *_: Outcome(status, wrote, leaves=True)
    notes = refused(host, "can use the copy of its database failed: .*cannot be read")
    assert "This backup cannot be read" in notes
    assert len(looks(host)) == 1


# What may be at the copy's place instead.


def nothing(host, _):
    pass


def link(host, place):
    host.plant_link(place, paths.STATE)


def second_name(host, place):
    """Another file of Sync's user, which it could not read, under a second name."""
    host.plant("/srv/x", DB, uid=USER, gid=USER)
    host.fs_link("/srv/x", place)


@pytest.mark.parametrize(
    "put",
    [
        nothing,
        link,
        second_name,
        lambda host, place: host.plant_dir(place),
        lambda host, place: host.plant_fifo(place, uid=USER, gid=USER),
        lambda host, place: host.plant(place, DB),  # Root's.
        lambda host, place: host.plant(place, DB[1:] + b"x", uid=USER, gid=USER),
        lambda host, place: host.plant(place, b"", uid=USER, gid=USER),
        lambda host, place: host.plant(place, b"x" + DB[1:], uid=USER, gid=USER),
        # Cut short, with only the header, and with something behind its last page.
        lambda host, place: host.plant(place, DB[:-1], uid=USER, gid=USER),
        lambda host, place: host.plant(place, DB[:20], uid=USER, gid=USER),
        lambda host, place: host.plant(place, DB * 2, uid=USER, gid=USER),
    ],
)
def test_what_is_no_database_of_syncs_user_is_never_a_snapshot(host, put):
    host.plant_dir("/srv")
    place = paths.SNAPSHOT_WORK / copies.COPY
    host.podman.answers["backup"] = lambda *_: Outcome(acts=lambda *_: put(host, place))
    refused(host, "copying Sync's database")


def test_a_copy_that_gets_smaller_is_refused(host, monkeypatch):
    real = durable.Durable.copy_open
    short = lambda self, *given: real(self, *given) - 1  # noqa: E731
    monkeypatch.setattr(durable.Durable, "copy_open", short)
    refused(host, "changed its size meanwhile")


def test_a_copy_that_sync_still_writes_is_refused(host, monkeypatch):
    """What root has then is cut, though it has the size that it began with."""
    real = durable.Durable.copy_open

    def grows(self, source, *given):
        copied = real(self, source, *given)
        host._lookup(paths.SNAPSHOT_WORK / copies.COPY).content += b"more"
        return copied

    monkeypatch.setattr(durable.Durable, "copy_open", grows)
    refused(host, "changed its size meanwhile")


def test_a_snapshot_that_reads_shorter_than_it_was_is_refused(host, monkeypatch):
    real = durable.Durable.chunks_of

    def short(self, *given):
        for part in real(self, *given):
            yield part[:-1]

    monkeypatch.setattr(durable.Durable, "chunks_of", short)
    refused(host, "no whole SQLite database")


@pytest.mark.parametrize("page", [512, 4096, 65536])
def test_what_syncs_own_backup_writes_has_the_size_in_its_header(host, tmp_path, page):
    """SQLite's own file, from a database in WAL mode as Sync's is."""
    with contextlib.closing(sqlite3.connect(tmp_path / "live")) as live:
        live.execute(f"PRAGMA page_size = {page}")
        live.execute("PRAGMA journal_mode = WAL")
        live.execute("CREATE TABLE things (words)")
        live.executemany("INSERT INTO things VALUES (?)", [("x" * 999,)] * 300)
        live.commit()
        dbcopy.backup(tmp_path / "live", tmp_path / "copy")
    data = (tmp_path / "copy").read_bytes()
    assert len(data) > 300_000
    host.podman.answers["backup"] = lambda *_: Outcome(acts=writes(host, data))
    snapshot.backup(Hook(host))
    assert host.read(paths.SNAPSHOT) == data


def test_a_backup_that_fails_says_why_and_its_container_goes(host):
    said = b"Traceback (most recent call last):\nsqlite3.OperationalError: disk I/O\n"
    host.podman.answers["backup"] = lambda *_: Outcome(1, said, leaves=True)
    assert "sqlite3.OperationalError: disk I/O" in refused(host, "disk I/O")


def test_a_signal_ends_it_and_starts_nothing_more(host):
    host.podman.answers["backup"] = lambda *_: Outcome(
        raises=Interrupted(15), leaves=True
    )
    with pytest.raises(Interrupted):
        snapshot.backup(Hook(host))
    assert host.calls[-1].argv[-3] == "backup" and not host._handles
    assert paths.SNAPSHOT_FOR not in left(host)


# Its size, and the room.


def too_large(host, monkeypatch, by=1):
    """The database is over the limit, by so many bytes."""
    monkeypatch.setattr(copies, "LARGEST", len(DB) - by)


def told(hook):
    """That the log says what a person can do."""
    said = " ".join(hook.notes)
    assert "open Settings, then Logs" in said and "1,024 MB or less" in said
    assert "security hole" in said and state.HELP in said


def test_a_database_that_is_too_large_is_refused_while_sync_runs(host, monkeypatch):
    hook = Hook(host)
    assert snapshot.refusals(hook) == [] and hook.notes == []
    too_large(host, monkeypatch)
    (why,) = before.HOOKS["preflight"](hook, TWO)
    assert "MiB" in why and len(why) <= SHOWN_LIMIT
    told(hook)
    assert host.calls == []


def test_the_limit_is_two_gib_and_the_log_counts_too(host):
    assert snapshot.too_large(copies.LARGEST) is snapshot.too_large(None) is None
    why, todo = snapshot.too_large(copies.LARGEST + 1)
    assert "has 2,048 MiB, and an update copies at most 2,048 MiB" in why
    assert todo == snapshot.SMALLER
    database(host, 5, wal=7)
    # And as much again where it is, for going back.
    need = {paths.STATE_DIR: 24, preflight.VOLUME: 12}
    assert snapshot.needs(Hook(host), paths.STATE_DIR) == need


def test_a_database_that_grew_after_that_is_refused_too(host, monkeypatch):
    too_large(host, monkeypatch)
    hook = Hook(host)
    refused(host, "an update copies at most", hook)
    told(hook)
    assert host.calls == []


def test_a_copy_over_the_limit_is_not_copied(host, monkeypatch):
    """As Sync's user could write one of any size."""
    database(host, 1)
    too_large(host, monkeypatch)
    refused(host, "an update copies at most")


@pytest.mark.parametrize("short", [True, False])
def test_two_copies_and_the_margin_must_have_room(host, short):
    database(host, 3 * MIB)
    need = 6 * MIB + preflight.MARGIN
    host.mount(paths.STATE_DIR, need - 4096 * short)
    if short:
        refused(host, "has 517 MiB free, and .* needs 518 MiB")
        assert host.calls == []
    else:
        snapshot.backup(Hook(host))
        whole(host)


def test_a_disk_that_does_not_say_its_size_is_refused(host):
    device = host.mount(paths.STATE_DIR, 0)
    host.space[device] = (None, 4096)
    refused(host, "an unknown room")


def test_a_database_that_podman_keeps_elsewhere_is_copied_without_that_check(host):
    host.fs_unlink(preflight.DATABASE)
    hook = Hook(host)
    snapshot.backup(hook)
    whole(host)
    assert "goes on without that check" in hook.notes[0]


@pytest.mark.parametrize("other", [None, paths.STATE_DIR, preflight.VOLUME])
def test_the_update_counts_it_before_anything_is_downloaded(host, other):
    """With a margin of its own only on a disk of its own."""
    images = {TWO.image, *TWO.paired.values()}
    host.podman.images |= images
    host.plant_dir(paths.STORAGE_DIR)
    margin = preflight.MARGIN
    if other:
        host.mount(other, 100 * MIB)
    assert before.disk_needs(Hook(host), TWO) == {
        paths.STORAGE_DIR: margin,
        paths.STATE_DIR: 2 * len(DB) + margin * (other == paths.STATE_DIR),
        preflight.VOLUME: len(DB) + margin * (other == preflight.VOLUME),
    }


def test_an_updater_that_only_hands_over_counts_none(host, monkeypatch):
    """It makes none, and its limit must not keep a server from a newer one."""
    monkeypatch.setattr(before, "INSTALLS", False)
    too_large(host, monkeypatch)
    assert paths.STATE_DIR not in before.disk_needs(Hook(host), TWO)


@pytest.mark.parametrize("migrations", ["partial", "finished", None])
def test_a_change_that_goes_on_makes_none_and_keeps_its_own(
    host, monkeypatch, migrations
):
    old(host)
    hook = Hook(host, {"failed": True, "migrations": migrations})
    too_large(host, monkeypatch)
    assert not snapshot.again(hook)
    assert snapshot.refusals(hook) == [] and snapshot.needs(hook, paths.ROOT) == {}
    before.prune(hook, ONE, TWO)
    assert host.read(paths.SNAPSHOT) == b"the last one"
    assert left(host) == [paths.SNAPSHOT_FOR, paths.SNAPSHOT]


def test_a_change_that_failed_before_any_migration_asks_as_a_new_one_does(
    host, monkeypatch
):
    """It is to have a new one. The room of the one it has counts as free: that stays
    until Sync is down, and the new one is made in its place."""
    hook = Hook(host, {"failed": True, "migrations": "none"})
    need = 2 * len(DB)
    assert snapshot.again(hook) and snapshot.refusals(hook) == []
    assert snapshot.needs(hook, paths.STATE_DIR) == {paths.STATE_DIR: need}
    old(host)
    has = len(b"the last one")
    assert snapshot.needs(hook, paths.STATE_DIR) == {paths.STATE_DIR: need - has}
    host.plant(paths.SNAPSHOT, b"x" * (need + 1))
    assert snapshot.needs(hook, paths.STATE_DIR) == {paths.STATE_DIR: 0}
    before.prune(hook, ONE, TWO)
    assert left(host) == [paths.SNAPSHOT_FOR, paths.SNAPSHOT]
    too_large(host, monkeypatch)
    (why,) = snapshot.refusals(hook)
    assert "MiB" in why


def test_an_update_of_its_own_has_its_snapshot_from_the_engine(host):
    """Its record is not marked failed, though it says ``none`` too."""
    assert not snapshot.again(Hook(host, {"failed": False, "migrations": "none"}))


# ``prune``.


def test_the_last_updates_snapshot_goes_before_the_download(host):
    old(host)
    host.plant(paths.SNAPSHOT_NEW, b"half")
    host.plant_dir(paths.SNAPSHOT_WORK, mode=0o700, uid=USER, gid=USER)
    before.prune(Hook(host), ONE, TWO)
    assert left(host) == []
    before.prune(Hook(host), ONE, TWO)  # And none is no trouble.


def test_one_that_cannot_go_is_only_said(host):
    host.plant_dir(paths.SNAPSHOT)
    hook = Hook(host)
    before.prune(hook, ONE, TWO)
    assert "removing the last update's snapshot failed" in hook.notes[0]
    with pytest.raises(HookFailed, match="copying Sync's database failed"):
        snapshot.backup(hook)


# Cuts and failures at each operation.


def settled(host, at):
    """What the state directory says after a cut is true: a name only with the whole
    file that it describes. And the next update can begin, and makes its own."""
    if host.stat(paths.SNAPSHOT_FOR):
        named = json.loads(host.read(paths.SNAPSHOT_FOR))
        if named["release"] == ONE.tag:
            assert named == NAMED and host.read(paths.SNAPSHOT) == DB, at
        else:
            assert host.read(paths.SNAPSHOT) == b"the last one", at
    elif host.stat(paths.SNAPSHOT_NEW) is None and host.stat(paths.SNAPSHOT):
        assert host.read(paths.SNAPSHOT) in (DB, b"the last one"), at
    ready(host).podman.images.add(ONE.image)
    hook = Hook(host)
    snapshot.prune(hook)
    assert left(host) == [], at
    snapshot.backup(hook)
    whole(host)


@pytest.mark.parametrize("nameless", [True, False])
def test_a_power_cut_anywhere_leaves_a_whole_named_snapshot_or_no_name(nameless):
    def made():
        host = bare()
        old(host)
        if not nameless:
            host.fs_tmpfile_at = refuses
        return host

    def refuses(*_):
        raise OSError(errno.EOPNOTSUPP, "not supported")

    clean = made()
    snapshot.backup(Hook(clean))
    seen = set()
    for cut in range(len(clean.operations)):
        host = made()
        host.cut_at = cut
        with contextlib.suppress(PowerCut):
            snapshot.backup(Hook(host))
        for rebooted in host.reboots():
            seen.add(tuple(left(rebooted)))
            settled(rebooted, cut)
    # Before, without a name, and made: with Sync's copy beside it, or not.
    assert {OURS[:2], (), (OURS[0], OURS[1], OURS[3]), (OURS[1], OURS[3])} <= seen
    assert any(paths.SNAPSHOT_NEW in each for each in seen) is not nameless


def waiting(host):
    """What the state directory has that is not on the disk yet."""
    return str([label for label, _ in host._lookup(paths.STATE_DIR).pending])


def test_each_step_is_on_the_disk_before_the_next(monkeypatch):
    """The fake disk keeps a directory's changes in their order, so no cut there shows
    that one of these flushes is missing. A real disk may not."""
    host = bare()
    old(host)
    unlink, rename, seen = host.fs_unlink_at, host.fs_rename, []

    def unlinked(at, name):
        if name == paths.SNAPSHOT.name:
            seen.append("the old one")
            assert paths.SNAPSHOT_FOR.name not in waiting(host)
        unlink(at, name)

    def renamed(temporary, path):
        if path == paths.SNAPSHOT_FOR:
            seen.append("its name")
            assert paths.SNAPSHOT.name not in waiting(host)
        rename(temporary, path)

    monkeypatch.setattr(host, "fs_unlink_at", unlinked)
    monkeypatch.setattr(host, "fs_rename", renamed)
    snapshot.backup(Hook(host))
    assert seen == ["the old one", "its name"]


def test_syncs_own_copy_that_cannot_go_does_not_stop_the_update(host, monkeypatch):
    """The snapshot is whole by then. The next update removes it, or says why not."""
    unlink = host.fs_unlink_at

    def unlinked(at, name):
        if name == copies.COPY:
            raise OSError(errno.EIO, "it failed")
        unlink(at, name)

    monkeypatch.setattr(host, "fs_unlink_at", unlinked)
    hook = Hook(host)
    snapshot.backup(hook)
    assert left(host) == [paths.SNAPSHOT_FOR, paths.SNAPSHOT, paths.SNAPSHOT_WORK]
    assert hook.notes[0].endswith("The update goes on without that.")
    assert "Kept Sync's database" in hook.notes[1]


@pytest.mark.parametrize("number", [errno.EIO, errno.ENOSPC])
def test_a_failure_anywhere_names_nothing_that_is_not_whole(number):
    clean = bare()
    old(clean)
    snapshot.backup(Hook(clean))
    done = 0
    for at in range(len(clean.operations)):
        host = bare()
        old(host)
        hook = Hook(host)
        host.failures[at] = OSError(number, "it failed")
        try:
            snapshot.backup(hook)
        except HookFailed as error:
            # Or the shared link's own words, if it could not look at its name.
            assert re.search("it failed|not the file linked", str(error)), at
        else:
            done += 1
            assert left(host)[:2] == [*OURS[:2]]
        assert not host._handles or clean.operations[at][0] == "fs_close", at
        settled(host, at)
    # Only what comes after the name may fail without an end to the update.
    assert 0 < done < 12


def test_a_full_disk_leaves_no_part_of_a_copy_behind(host, monkeypatch):
    """Sync starts again next, and would have no room."""
    real = host.fs_write

    def full(fd, data):
        if data == DB:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(fd, data)

    monkeypatch.setattr(host, "fs_write", full)
    refused(host, "No space left")


def test_a_directory_that_is_not_roots_alone_is_not_used(host):
    host._lookup(paths.STATE_DIR).uid = USER
    with pytest.raises(HookFailed, match="not root"):
        snapshot.backup(Hook(host))
    assert host.calls == []


# The record, and the time.


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("release", "v1"),
        ("release", None),
        ("sync_image", "parishkit-sync:latest"),
        ("size", 0),
        ("size", True),
        ("size", str(len(DB))),
        ("size", copies.LARGEST + 1),
        ("sha256", "0" * 63),
    ],
)
def test_the_name_has_each_field_in_its_form(field, value):
    assert snapshot.problem(NAMED) is None
    assert field in snapshot.problem(NAMED | {field: value})
    assert "JSON object" in snapshot.problem([])
    with pytest.raises(ValueError, match=field):
        dumped(NAMED | {field: value}, snapshot.problem)


def test_the_hook_has_time_for_all_of_it(host):
    database(host, 1)
    host.fs_unlink(preflight.DATABASE)  # So it has the longest limit.
    total = longest_copy(host)
    limit = before.LIMITS["backup"]
    assert total < limit
    row = rf"\| `backup` \| [^|]+ \| {total:,.0f} \| {limit:,.0f} \|"
    assert re.search(row, PLAN.read_text()), total


def test_a_smaller_database_has_less_time(host, monkeypatch):
    """Sync is down meanwhile. One of unknown size has the longest."""
    monkeypatch.setattr(copies, "LARGEST", 4 * len(DB))
    given = []
    for name in ("copy_open", "chunks_of"):
        real = getattr(durable.Durable, name)

        def noted(self, *args, _real=real):
            given.append(args[-2])
            return _real(self, *args)

        monkeypatch.setattr(durable.Durable, name, noted)
    snapshot.backup(Hook(host))
    assert [host.calls[-1].limit, *given] == [675.0, 675.0, 450.0]
    host.fs_unlink(preflight.DATABASE)
    snapshot.backup(Hook(host))
    assert host.calls[-1].limit == snapshot.COPY_LIMIT
    assert snapshot._within(copies.LARGEST + 1, 900.0) == 900.0


def test_a_copy_that_takes_too_long_is_given_up(host, monkeypatch):
    limits = iter([60.0, -1.0])  # Sync's own copy, and root's.
    monkeypatch.setattr(snapshot, "_within", lambda *_: next(limits))
    refused(host, "did not finish within its limit")
