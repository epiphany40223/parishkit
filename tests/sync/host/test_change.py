"""An update's change, and what comes after it (tier L).

Whole runs of the shared engine over the fake host, from ONE to TWO, which ships other
files. The fake database and pages say whose they are: each image's ``migrate`` and
``collectstatic`` write its own name. So after whatever ends a run, a test can see
**whether Sync is held, or has files, a database and pages of one release**. And as the
real one (14.5d), **a Sync of these tests runs on no other release's database**, and its
``migrate`` refuses a newer one's: so each whole run, each power cut and each boot here
and in ``test_back*.py`` shows that no way starts it on one. No released
updater gets this far before task 15.7: these tests lift the one refusal for themselves.
After a change that fails, the old release comes back, with its database
(``test_back.py``). No test reaches a real Sync, Podman or service.
"""

import contextlib
import copy
import errno
import hashlib
import json
import re

import pytest
from hosttools.fakecurl import scripted
from hosttools.fakefs import PowerCut
from hosttools.fakeprogram import ended

from parishkit.hosttools import durable, engine, hooks
from parishkit.hosttools.hooks import HookFailed
from parishkit.sync.host import (
    barrier,
    before,
    calls,
    change,
    hostfiles,
    oneoff,
    paths,
    preflight,
    published,
    release,
    state,
    units,
)

from . import test_backup, test_barrier
from .fakepodman import Outcome
from .test_backup import DB
from .test_barrier import (
    OURS,
    PLAN,
    SHORT,
    TOLD,
    Hook,
    down,
    failed_change,
    longest,
    no_such_command,
    refuses,
)
from .test_hostfiles import ONE, SHIPPED, TWO, ships
from .test_install_config import RUN_ID, bootstrap
from .test_install_setup import BOTH, NAME, Killed, Steps, mine, running
from .test_preflight_disk import database
from .test_snapshot import of_a_newer_release
from .test_update_published import THREE, engines, server

PAGE = f"https://{NAME}{paths.HEALTH_PAGE}"
PAGES = "/srv/pages"  # What the static volume has, for these tests.
NEWER = b"parishkit-sync: Sync 1.0.0 does not use this database: a newer one\n"
NEW_FILES = {name: data + b"\n# of TWO\n" for name, data in SHIPPED.items()}
# A unit that only the new release has, and one that only the old one has.
ADDED = paths.QUADLET_DIR / "parishkit-sync-added.volume"
DROPPED = paths.QUADLET_DIR / "parishkit-sync-dropped.container"


# Sync's maintenance flag, where root finds it.
IMAGE_FLAG = paths.IMAGE_DATA / "maintenance"
FLAG = preflight.VOLUME / paths.VOLUME_DATA / IMAGE_FLAG.name


def of(target):
    """What a database has that ``target``'s ``migrate`` brought to its tables: a whole
    one, as its header says."""
    said = f"the database of {target.image}".encode()
    return DB[:32] + said.ljust(len(DB) - 32)


def flag_file(host):
    """Keep the fake Podman's flag as a file too, as Sync does: one that is raised again
    is another file."""

    def flagged(reason):
        content = None if reason is None else f"{reason}\n".encode()
        if content is not None and host.read(FLAG) == content:
            return
        data = host.plant_dir(FLAG.parent)
        for names in (data.entries, data.disk):
            names.pop(FLAG.name, None)
        if content is not None:
            host.plant(FLAG, content, uid=10001, gid=10001)

    host.podman.flagged = flagged
    flagged(host.podman.flag)


def commands(host, tmp_path):
    """Have the images' own commands act on this ``host``."""
    podman = host.podman
    flag_file(host)

    podman.starts = []

    def fits(service, lines):
        """Whether the database is that of the unit's own release."""
        if service != "parishkit-sync.service":
            return True
        (image,) = [each[6:] for each in lines if each.startswith("Image=")]
        release = {ONE.image: ONE, TWO.image: TWO}[image]
        good = host.read(preflight.DATABASE) == of(release)
        podman.starts.append((release, good))
        return good

    host.systemctl.fits = fits

    def image():
        return podman.started[-1][1]

    podman.answers["bootstrap"] = bootstrap(host, tmp_path)

    def refuses_newer():
        """An older release knows none of a newer one's migrations."""
        return image() == ONE.image and host.read(preflight.DATABASE) == of(TWO)

    def migrate(options, command):
        if refuses_newer():
            return Outcome(calls.NEWER, NEWER)
        release = {ONE.image: ONE, TWO.image: TWO}[image()]
        return Outcome(acts=lambda *_: host.plant(preflight.DATABASE, of(release)))

    def looked(options, command):
        """``restore --check`` of Sync's own copy, before root has one."""
        mount = f"{paths.SNAPSHOT_WORK}:{paths.IMAGE_RESTORE}:ro"
        assert mount in options["--volume"]
        assert host.stat(paths.SNAPSHOT) is None
        assert host.read(paths.SNAPSHOT_WORK / paths.DATABASE) is not None

    def restored(options, command):
        assert f"{paths.RESTORING}:{paths.IMAGE_RESTORE}:ro" in options["--volume"]
        assert command[-1] == str(paths.IMAGE_RESTORE / paths.DATABASE)
        assert host.stat(paths.RESTORE_COPY)[1:] == (0o440, 0, 10001)
        host.plant(preflight.DATABASE, host.read(paths.RESTORE_COPY))

    podman.answers["migrate"] = migrate
    podman.answers["collectstatic"] = lambda *_: Outcome(
        acts=lambda *_: host.plant(PAGES, image().encode())
    )
    podman.answers["backup"] = lambda *_: Outcome(
        acts=lambda *given: test_backup.writes(host, host.read(preflight.DATABASE))(
            *given
        )
    )
    podman.answers["restore"] = lambda _, command: Outcome(
        acts=looked if "--check" in command else restored
    )
    return host


@pytest.fixture
def host(tmp_path, monkeypatch):
    return updating(tmp_path, monkeypatch)


def updating(tmp_path, monkeypatch):
    """ONE installed and running, TWO published, and an updater that may install."""
    made = server(tmp_path, monkeypatch, Steps)
    monkeypatch.setattr(before, "INSTALLS", True)
    made.podman.answers["schema-fingerprint"] = no_such_command
    ships(made, TWO, {**NEW_FILES, ADDED.name: b"[Volume]\nVolumeName=added\n"})
    old = b"[Container]\nImage=@CADDY_IMAGE@\n"
    ships(made, ONE, {**SHIPPED, DROPPED.name: old})
    old = old.replace(b"@CADDY_IMAGE@", ONE.paired[hostfiles.CADDY].encode())
    made.plant(DROPPED, old)
    record = json.loads(made.read(paths.HOST_FILES))
    record["files"][str(DROPPED)] = [hashlib.sha256(old).hexdigest()]
    made.plant(paths.HOST_FILES, json.dumps(record).encode() + b"\n")
    made.curl.defaults[PAGE] = scripted()
    database(made, 1)
    made.plant(preflight.DATABASE, of(ONE))
    made.plant_dir("/srv")
    made.plant(PAGES, ONE.image.encode())
    commands(made, tmp_path)
    made.calls.clear()
    return made


def next_id(host):
    """The ID of the server's next run: no two have the same, and the first has
    ``RUN_ID``."""
    host.runs = getattr(host, "runs", 0) + 1
    return f"{int(RUN_ID, 16) + host.runs - 1:016x}"


def run(host, kind=None):
    """One run with ``--now`` of an updater that installs TWO itself: its status and
    what it said."""
    made = engines(host, published.Releases())
    made.updater["release"], made.run_id, made.kind = THREE.tag, next_id(host), kind
    status = made.perform(engine.Wanted(None), None)
    return status, " ".join(made.terminal.getvalue().split())


def like(made, host, tmp_path):
    """``made``, booted, with what ``host`` has that is no file."""
    for name in ("registry", "ships", "images", "flag", "healthy"):
        setattr(made.podman, name, copy.copy(getattr(host.podman, name)))
    made.curl.defaults, made.cosign.signed = host.curl.defaults, host.cosign.signed
    made.runs = getattr(host, "runs", 0)
    made.programs |= {k: v for k, v in host.programs.items() if k == str(paths.PYTHON)}
    commands(made, tmp_path)
    made.systemctl.boot()
    return made


def distinct(made, seen):
    """Each server that a reboot of ``made`` may find, if ``seen`` has none like it.

    Without the log, every line of which may be lost: that only multiplies the same
    servers. ``/run`` and the log's directory are made again, as a boot does."""
    for part in ("entries", "disk"):
        getattr(made.root.entries["var"], part).pop("log", None)
    podman = made.podman
    rest = (podman.flag, frozenset(podman.images), repr(podman.healthy))
    for found in made.reboots():
        if (server := (found.snapshot(), rest)) in seen:
            continue
        seen.add(server)
        found.plant_dir("/run")
        found.plant_dir("/var/log")
        yield found


def again(host, tmp_path):
    """The same server, on which a run was killed or is to begin."""
    return like(host.killed(), host, tmp_path)


def whose(host):
    """The releases that the units, Caddy's settings, the database and the pages are of,
    each once."""
    unit = host.read(paths.QUADLET_DIR / "parishkit-sync.container").decode()
    new = b"# of TWO" in host.read(paths.CADDYFILE)
    assert (host.stat(ADDED) is None, host.stat(DROPPED) is None) == (not new, new)
    return {
        re.search("^Image=(.*)$", unit, re.M)[1],
        (TWO if new else ONE).image,
        host.read(preflight.DATABASE)[32:].decode().split()[-1],
        host.read(PAGES).decode(),
    }


def together(host):
    """**What always holds:** Sync is held and down, or all of it is one release's. (A
    run that was cut between the hold and the stop leaves the old one running.)"""
    if state.held(host.durable()) and "parishkit-sync" not in running(host):
        return "held"
    (image,) = whose(host)
    return {ONE.image: "old", TWO.image: "new"}[image]


def updated(host):
    """That the update is done, and nothing is owed."""
    assert together(host) == "new" and running(host) == BOTH
    assert host.podman.containers["parishkit-sync"].image == TWO.image
    assert host.podman.flag is None and host.stat(paths.CHANGING) is None
    assert state.read_pending(host.durable()) == ()
    found = json.loads(host.read(paths.STATE))
    assert (found["release"], found["sync_image"]) == (TWO.tag, TWO.image)
    assert not any(map(oneoff.is_name, host.podman.containers))
    return True


# Whole updates.


def test_an_update_ends_with_the_new_release_and_its_jobs_going_on(host):
    seen, real = [], host.podman.answers["migrate"]

    def migrate(options, command):
        record = json.loads(host.read(paths.CHANGING))
        seen.append((record["migrations"], host.podman.flag))
        return real(options, command)

    host.podman.answers["migrate"] = migrate
    status, said = run(host)
    assert status == 0, said
    # Nothing changed the database before its way back and the flag were there.
    assert updated(host) and seen == [("partial", OURS)]
    asked = [each for each in host.calls if each.argv[-1] == PAGE]
    assert asked
    images = {each[3][0]: each[1] for each in host.podman.started if each[3]}
    assert images["backup"] == ONE.image and images["migrate"] == TWO.image
    assert images["collectstatic"] == TWO.image
    # Behind the barrier only the new release reads sync.yaml: the old one may not know
    # a key of a resume's.
    made = [(each[3][0], each[1]) for each in host.podman.started if each[3]]
    # And the old one has looked at its own copy before.
    begin = made.index(("backup", ONE.image)) + 1
    assert made[begin] == ("restore", ONE.image)
    after = made[begin + 1 :]
    assert ("bootstrap", TWO.image) in after and {image for _, image in after} == {
        TWO.image
    }
    # The way back stays until the next update.
    named = json.loads(host.read(paths.SNAPSHOT_FOR))
    assert named["release"] == ONE.tag and host.read(paths.SNAPSHOT) == of(ONE)


def test_a_persons_maintenance_mode_stays_on_through_an_update(host):
    host.podman.flag = TOLD
    status, said = run(host)
    assert status == 0 and host.podman.flag == TOLD
    assert "No job starts until it is turned off" in said
    host.podman.flag = None
    updated(host)


def test_a_network_with_another_subnet_is_trusted_by_the_new_release(host):
    (name,) = host.podman.networks
    host.podman.networks[name] = ["10.89.7.0/24"]
    status, said = run(host)
    assert status == 0, said
    assert b"10.89.7.0/24" in host.read(paths.SYNC_YAML)
    assert json.loads(host.read(paths.HOST_FILES))["subnets"] == ["10.89.7.0/24"]
    # By the new release, which may know keys that the old one does not, and before it
    # starts, as it reads the file only then.
    made = [(each[1], each[3][0]) for each in host.podman.started if each[3]]
    after = made[made.index((TWO.image, "collectstatic")) + 1 :]
    assert after.count((TWO.image, "bootstrap")) >= 2
    assert (ONE.image, "bootstrap") not in after
    begun = [at for at, call in enumerate(host.calls) if "start" in call.argv]
    read = [at for at, call in enumerate(host.calls) if "bootstrap" in call.argv]
    assert len([at for at in read if at < begun[-1]]) >= 3, (begun, read)


def test_the_new_files_are_in_place_before_the_database_changes(host):
    real, seen = host.podman.answers["migrate"], []

    def migrate(options, command):
        seen.append(b"# of TWO" in host.read(paths.CADDYFILE))
        return real(options, command)

    host.podman.answers["migrate"] = migrate
    assert run(host)[0] == 0 and seen == [True]


def test_an_update_ends_well_though_one_look_at_what_is_owed_failed(
    host, tmp_path, monkeypatch
):
    """Or a reload would stay owed, for which the other tools refuse."""
    real, looks, missed = state.whole, [], None

    def look(store, path, *more):
        if path == paths.PENDING:
            looks.append(path)
            if len(looks) - 1 == missed:
                raise OSError(errno.EIO, "Input/output error")
        return real(store, path, *more)

    monkeypatch.setattr(state, "whole", look)
    assert run(again(host, tmp_path))[0] == 0
    number = len(looks)
    assert number > 3
    for missed in range(number):
        looks.clear()
        made = again(host, tmp_path)
        status, said = run(made)
        assert status == 0 and updated(made), (missed, said)


def test_a_network_that_somebody_removed_meanwhile_is_made_again(host):
    """systemd still calls its service active, so only a restart makes it."""
    real = host.podman.answers["migrate"]

    def migrate(options, command):
        host.podman.networks.clear()
        return real(options, command)

    host.podman.answers["migrate"] = migrate
    status, said = run(host)
    assert status == 0 and updated(host) and host.podman.networks, said


# What fails.


def fails(host, name, **how):
    host.podman.answers[name] = lambda *_: Outcome(**({"status": 1} | how))


def test_a_sync_that_could_not_go_back_is_not_updated(host):
    """It would refuse its own snapshot, so the old release goes on as it was."""
    wrote = of_a_newer_release()
    fails(host, "restore", status=calls.NEWER, output=wrote)
    host.podman.started.clear()  # Its own installation's.
    status, said = run(host)
    assert status != 0 and "cannot use its own database" in said
    # Its last line too, which is all that a notice has.
    assert "cannot use its own database" in said.splitlines()[-1]
    assert together(host) == "old" and running(host) >= BOTH
    assert host.podman.flag is None and host.stat(paths.CHANGING) is None
    assert host.stat(paths.SNAPSHOT) is None
    assert json.loads(host.read(paths.STATE))["release"] == ONE.tag
    assert "migrate" not in [each[3][0] for each in host.podman.started if each[3]]


@pytest.mark.parametrize("name", ["migrate", "collectstatic"])
def test_a_command_that_fails_in_both_releases_leaves_sync_held(host, name):
    """The old one's are run in going back."""
    answer = host.podman.answers[name]
    fails(host, name, output=b"CommandError: it is broken\n")
    status, said = run(host)
    assert status != 0 and "it is broken" in said and together(host) == "held"
    record = json.loads(host.read(paths.CHANGING))
    assert (record["failed"], record["migrations"]) == (True, "partial")
    assert host.read(paths.SNAPSHOT) == of(ONE) and host.podman.flag == OURS
    # Once the cause is gone, a person goes on with it.
    host.podman.answers[name] = answer
    status, said = run(host, engine.RESUME)
    assert status == 0 and updated(host), said


@pytest.mark.parametrize(
    ("wrong", "words"),
    [
        ({"config_upgrades": "failed"}, "an upgrade of Sync's settings failed"),
        ({"database": False}, "cannot use its database"),
        ({"status": "unavailable"}, "is not well"),
    ],
)
def test_a_new_release_that_is_not_well_fails_in_maintenance_mode(
    host, monkeypatch, wrong, words
):
    """So none of its jobs has run, and going back loses nothing."""
    seen, real = [], before.HOOKS["rollback"]

    def noted(*given):
        seen.append(host.podman.flag)
        real(*given)

    monkeypatch.setitem(before.HOOKS, "rollback", noted)
    host.podman.healthy |= wrong
    status, said = run(host)
    assert status != 0 and words in said and seen == [OURS]
    assert together(host) == "old" and host.podman.flag is None


def test_one_missed_answer_does_not_make_an_update_go_back(host):
    """It would cost the parish far more than a look again."""
    assert run(host)[0] == 0
    hook = Hook(host)
    assert change.well(hook) == [] and "off already" in hook.notes[-1]
    host.podman.flag, hook = OURS, Hook(host)
    host.calls.clear()
    assert change.well(hook) == [] and hook.notes == []
    # The one call that asks a silent Sync again, for up to a minute.
    assert calls.argv("health again") in [each.argv for each in host.calls]


def test_what_a_silent_sync_wrote_before_its_answer_is_no_part_of_it(host):
    assert run(host)[0] == 0
    real = host.podman._exec

    def answer(name, words):
        said = real(name, words)
        if words[-1] != "--json":
            return said
        return Outcome(0, b"healthcheck: no HTTP\n" + said.output)

    host.podman._exec = answer
    assert change.well(Hook(host)) == []


def test_tables_that_differ_after_a_change_are_only_reported(host, monkeypatch):
    """The change has passed its own checks by then, and jobs may run already."""

    def differs(self, release_of, live):
        if release_of.tag == ONE.tag:  # Before the change, where it would refuse.
            return "not compared"
        raise hooks.Differs("One table differs")

    monkeypatch.setattr(published.Releases, "check_schema", differs)
    status, said = run(host)
    assert status == 0 and "One table differs" in said and updated(host), said


def test_without_a_sync_that_runs_there_is_no_page(host):
    down(host)
    with pytest.raises(HookFailed, match="Sync does not run"):
        change.page(Hook(host))


def test_a_site_that_does_not_answer_fails_the_update(host):
    host.curl.defaults[PAGE] = scripted(code=b"503")
    status, said = run(host)
    assert status != 0 and "answered HTTP 503" in said and together(host) == "old"


def test_files_that_podman_cannot_use_stop_it_before_any_is_installed(host):
    unit = "parishkit-sync.container"
    host.podman.ships[TWO.image][f"{paths.IMAGE_HOST_FILES}/{unit}"]["content"] = (
        NEW_FILES[unit].replace(b"[Container]\n", b"[Container]\nNoSuchKey=1\n")
    )
    before_it = mine(host)
    status, said = run(host)
    assert status != 0 and "Podman cannot use this release's units" in said
    assert mine(host) == before_it
    assert together(host) == "old" and running(host) >= BOTH


@pytest.mark.parametrize("hosts", [[], ["*"], None, [1]])
def test_a_portal_with_no_public_name_is_refused(host, hosts):
    said = json.dumps({"bootstrap": {"allowed_hosts": hosts}}).encode() + b"\n"
    host.podman.answers["bootstrap"] = lambda *_: Outcome(0, said)
    host.podman.images.add(TWO.image)
    with pytest.raises(HookFailed, match="no public name"):
        change.portal_name(Hook(host), calls.OneOffs(RUN_ID), TWO.image)


def test_the_flag_that_is_up_is_written_down_before_the_new_release_starts(
    host, monkeypatch
):
    seen = []

    def prepare(*_):
        named = json.loads(host.read(paths.SNAPSHOT_FOR))
        seen.append((named["flag"], barrier.mark(host.durable(), IMAGE_FLAG)))
        raise HookFailed("enough")

    monkeypatch.setattr(units, "prepare", prepare)
    run(host)
    path, mark = str(IMAGE_FLAG), seen[0][1]
    assert mark and seen[0][0] == {"path": path, "mark": mark}


def test_a_flag_that_is_gone_at_once_stops_the_change(host, monkeypatch):
    def flag_up(*_):
        host.podman.flag = None

    monkeypatch.setattr(barrier, "flag_up", flag_up)
    status, said = run(host)
    assert status != 0 and "went off again while Sync was down" in said
    assert together(host) == "old" and host.read(preflight.DATABASE) == of(ONE)


def test_the_database_is_left_alone_without_a_snapshot(host):
    """Somebody removed it, or a step before this was left out."""
    failed_change(host, "none", kept=False)
    with pytest.raises(HookFailed, match="no snapshot"):
        change.way_back(Hook(host, {"failed": False}))
    change.way_back(Hook(host, {"failed": True}))  # Nothing of that is undone.


def test_a_change_whose_snapshot_goes_meanwhile_leaves_the_database_alone(host):
    def loses(*_):
        host.fs_unlink(paths.SNAPSHOT_FOR)
        host.podman.flag = OURS
        return Outcome()

    host.podman.answers["maintenance"] = loses
    status, said = run(host)
    assert status != 0 and "no snapshot" in said and together(host) == "old"


def test_the_way_back_is_on_the_disk_before_the_record_says_partial(host):
    failed_change(host, "none")
    hook, flushed = Hook(host, {"failed": False}), []
    hook.store.flush = lambda what, places: flushed.extend(places)
    change.way_back(hook)
    assert flushed == [*change.NEEDED, paths.STATE_DIR]

    def fails_to(*_):
        raise durable.NotFlushed("the way back", "it", "no room", [])

    hook.store.flush = fails_to
    with pytest.raises(HookFailed, match="no room"):
        change.way_back(hook)


# ``resume``.


def lowering(host, status):
    """Have the flag's lowering fail; with 0 it says that it is done, and is not."""
    real = host.podman._maintenance

    def answer(action, *reason):
        return Outcome(status, b"no\n") if action == "off" else real(action, *reason)

    host.podman._maintenance = answer


def test_an_update_goes_back_only_if_sync_says_that_the_mode_is_still_on(host):
    host.podman.flag = OURS
    lowering(host, 1)
    with pytest.raises(HookFailed, match="still on"):
        change.resume(Hook(host))
    # No answer: jobs may run already, so it is done, and the log has the command.
    test_barrier.silent(host)
    hook = Hook(host)
    change.resume(hook)
    assert "maintenance off" in hook.notes[-1]


def test_a_flag_whose_reason_cannot_be_read_ends_the_update_only_if_it_is_up(host):
    real = host.podman._exec

    def answer(name, words):
        return Outcome(1, b"no\n") if words[-1] == "reason" else real(name, words)

    host.podman._exec = answer
    hook = Hook(host)
    change.resume(hook)  # Somebody lowered it.
    assert hook.notes == []
    host.podman.flag = OURS
    with pytest.raises(HookFailed, match="could not be read"):
        change.resume(Hook(host))


@pytest.mark.parametrize("what", ["reason", "off"])
def test_one_call_that_failed_does_not_make_an_update_go_back(host, what):
    host.podman.flag, real, missed = OURS, host.podman._exec, []

    def answer(name, words):
        if what in words and not missed:
            missed.append(words)
            return Outcome(125, b"Error: timed out\n")
        return real(name, words)

    host.podman._exec = answer
    change.resume(Hook(host))
    assert missed and host.podman.flag is None


def test_a_flag_that_was_lowered_though_the_call_failed_is_no_failure(host):
    host.podman.flag = OURS
    real = host.podman._maintenance

    def answer(action, *reason):
        real(action, *reason)
        return Outcome(137)

    host.podman._maintenance = answer
    change.resume(Hook(host))
    assert host.podman.flag is None


# ``--record-running``.


def recorded(host):
    return run(host, engine.RECORD)


def test_a_person_can_record_what_runs_after_a_failed_change(host, monkeypatch):
    """Going back failed too."""
    monkeypatch.setitem(before.HOOKS, "rollback", refuses)
    host.podman.healthy["config_upgrades"] = "failed"
    run(host)
    status, said = recorded(host)
    assert status != 0 and "settings failed" in said and host.stat(paths.CHANGING)
    host.podman.healthy["config_upgrades"] = "ok"
    # Its maintenance mode is still on, in which no job starts.
    status, said = recorded(host)
    assert status != 0 and "still in an update's maintenance mode" in said
    assert "maintenance off" in said and host.stat(paths.CHANGING)
    host.podman.flag = None
    status, said = recorded(host)
    assert status == 0 and f"Recorded {TWO.tag}" in said, said
    updated(host)


@pytest.mark.parametrize("step", [0, 1])
@pytest.mark.parametrize("how", ["signal", "after"])
def test_a_start_that_was_cut_owes_nothing_once_it_is_recorded(
    host, tmp_path, how, step
):
    """Or the host command and the installer would refuse from then on."""
    whole = again(host, tmp_path)
    run(whole)
    (start,) = [
        at
        for at, call in enumerate(whole.calls)
        if call.what.startswith("starting parishkit-sync")
    ]
    made = again(host, tmp_path)
    made.at, made.how = start + step, how
    with contextlib.suppress(Killed):
        run(made)
    assert state.read_pending(made.durable()) == ("restart",)
    after = again(made, tmp_path)
    # Not while it is not proved well.
    status, _ = recorded(after)
    assert status != 0 and state.read_pending(after.durable()) == ("restart",)
    after.podman.flag = None
    status, said = recorded(after)
    assert status == 0, said
    assert updated(after) and state.unfinished(after.durable()) is None


def test_what_is_owed_stays_so_while_caddy_is_down(host):
    """Or the installer's repair would find nothing to start."""
    assert run(host)[0] == 0
    state.record_pending(host.durable(), ["restart"])
    host.systemctl.active.discard("parishkit-sync-caddy.service")
    hook = Hook(host)
    assert change.serving(hook, TWO) == []
    assert state.read_pending(host.durable()) == ("restart",)
    assert "run the installer" in hook.notes[-1]


def test_what_is_owed_stays_so_if_systemd_cannot_be_asked(host, monkeypatch):
    """Its silence says that nothing is down, and is no answer."""
    assert run(host)[0] == 0
    state.record_pending(host.durable(), ["restart"])
    real = type(host).run

    def failing(self, call):
        if call.argv[:3] == oneoff.NOT_ACTIVE[:3]:
            return ended(Outcome(1), call)
        return real(self, call)

    monkeypatch.setattr(type(host), "run", failing)
    hook = Hook(host)
    assert change.serving(hook, TWO) == []
    assert state.read_pending(host.durable()) == ("restart",)
    assert "is not known" in hook.notes[-1]


def test_a_reload_that_is_owed_is_done_before_it_is_cleared(host):
    assert run(host)[0] == 0
    state.record_pending(host.durable(), ["daemon-reload", "restart"])
    host.calls.clear()
    assert change.serving(Hook(host), TWO) == []
    assert "daemon-reload" in [each.argv[-1] for each in host.calls]
    assert state.read_pending(host.durable()) == ()


def test_what_is_owed_to_other_files_than_what_runs_stays_so(host):
    assert run(host)[0] == 0
    state.record_pending(host.durable(), ["restart"])
    unit = paths.QUADLET_DIR / "parishkit-sync.container"
    host.plant(unit, host.read(unit).replace(TWO.image.encode(), ONE.image.encode()))
    change.serving(Hook(host), TWO)
    assert state.read_pending(host.durable()) == ("restart",)


def test_a_flag_whose_reason_cannot_be_read_is_not_recorded(host):
    """It may be an update's."""
    host.podman.flag, real = TOLD, host.podman._exec
    host.podman._exec = lambda name, words: (
        Outcome(1, b"no\n") if words[-1] == "reason" else real(name, words)
    )
    status, said = recorded(host)
    assert status != 0 and "maintenance off" in said
    assert "cannot be read" in said and "update's maintenance mode" not in said
    assert "because of this update" not in said


def test_a_flag_whose_reason_cannot_be_read_puts_a_whole_update_off(host):
    """With Sync running on, and nothing left for a person."""
    test_barrier.unread(host)
    status, said = run(host)
    assert status != 0 and "why Sync is in maintenance mode cannot be read" in said
    assert together(host) == "old" and running(host) >= BOTH
    assert host.stat(paths.CHANGING) is None and host.podman.flag == TOLD
    assert json.loads(host.read(paths.STATE)).get("failed") is None


def test_an_updates_own_flag_goes_though_podman_warns_before_its_reason(host):
    real = host.podman._exec

    def answer(name, words):
        found = real(name, words)
        if words[-1] == "reason":
            return Outcome(found.status, b"WARN[0000] a thing\n" + found.output)
        return found

    host.podman._exec = answer
    assert run(host)[0] == 0 and updated(host) and host.podman.flag is None


def test_somebody_elses_maintenance_mode_keeps_nothing_from_being_recorded(host):
    host.podman.flag = TOLD
    status, said = recorded(host)
    assert status == 0 and TOLD in said, said


def test_what_runs_is_named_by_its_image_and_held_to_its_record(host):
    source = published.Releases()
    its_run = engines(host, source)
    its_run.state, its_run.store = {"release": ONE.tag}, host.durable()
    its_run.say, its_run.held_call = print, host.run
    source.begin(its_run)
    host.podman.images.add(TWO.image)
    found = source.named(TWO.image)
    assert (found.tag, found.image) == (TWO.tag, TWO.image)
    machine, labels = host.podman.registry[TWO.image]
    for version, words in (
        ("1.0.0", "record names"),
        ("x", "is no release"),
        (None, ""),
    ):
        told = {k: v for k, v in labels.items() if k != hostfiles.VERSION_LABEL}
        told |= {hostfiles.VERSION_LABEL: version} if version else {}
        host.podman.registry[TWO.image] = (machine, told)
        with pytest.raises(release.Refused, match=words or "does not say its version"):
            source.named(TWO.image)
    source.end()


# Cuts.


def finished(host, tmp_path):
    """What the next runs make of a server: the timer's, or a person's ``--resume`` if
    the change is marked failed. One that went back by itself is done too: no run tries
    that release again."""
    for _ in range(4):
        failed = json.loads(host.read(paths.STATE)).get("failed")
        if host.stat(paths.CHANGING) is None and failed:
            assert together(host) == "old" and running(host) >= BOTH
            return failed["release"] == TWO.tag and host.podman.flag is None
        if host.stat(paths.CHANGING) is None and together(host) == "new":
            break
        left = json.loads(host.read(paths.CHANGING) or b"{}")
        run(host, engine.RESUME if left.get("failed") else None)
        together(host)
        host = again(host, tmp_path)
    return updated(host)


@pytest.mark.parametrize("how", ["before", "after", "signal", "fails"])
def test_an_update_cut_at_any_call_leaves_sync_held_or_of_one_release(
    host, tmp_path, how
):
    whole = again(host, tmp_path)
    run(whole)
    ends = set()
    for at in range(len(whole.calls)):
        made = again(host, tmp_path)
        made.at, made.how = at, how
        try:
            run(made)
        except Killed:
            assert how in ("before", "after")
        ends.add(together(made))
        record = json.loads(made.read(paths.CHANGING) or b"{}")
        if record.get("migrations", "none") != "none":
            assert made.read(paths.SNAPSHOT) == of(ONE), at
            assert json.loads(made.read(paths.SNAPSHOT_FOR))["release"] == ONE.tag
        elif record:
            # What goes back then is the files alone.
            assert made.read(preflight.DATABASE) == of(ONE), at
        assert finished(again(made, tmp_path), tmp_path), at
    assert ends >= ({"old", "new"} if how == "fails" else {"old", "held"})


def test_a_power_cut_at_any_write_of_the_record_leaves_it_so_too(host, tmp_path):
    """And at the hold's: every other operation is the next task's."""
    whole = again(host, tmp_path)
    begun = len(whole.operations)
    run(whole)
    ends, seen = set(), set()
    for at, (_, *given) in enumerate(whole.operations):
        if at < begun or not {str(paths.CHANGING), str(paths.HOLD)} & {
            *map(str, given)
        }:
            continue
        made = again(host, tmp_path)
        made.cut_at = at
        with contextlib.suppress(PowerCut):
            run(made)
        for found in distinct(made, seen):
            after = like(found, made, tmp_path)
            ends.add(together(after))
            assert finished(after, tmp_path), at
    assert ends == {"old", "held", "new"}


# The time.


def test_each_hook_has_time_for_every_call_in_it(host, monkeypatch):
    """``change`` with a unit that goes, and each hook with its last call failing where
    that costs more."""
    sums, real = {}, before.HOOKS["change"]

    def measured(context, *given):
        begun = len(host.calls)
        real(context, *given)
        sums["change"] = longest(host.calls[begun:]) + SHORT  # Its one-off removed.

    monkeypatch.setitem(before.HOOKS, "change", measured)
    assert run(host)[0] == 0
    # Neither try lowers the flag, and each time Sync may take its minute to say so.
    host.podman.flag = OURS
    lowering(host, 1)
    host.calls.clear()
    with pytest.raises(HookFailed):
        change.resume(Hook(host))
    sums["resume"] = longest(host.calls)
    plan = PLAN.read_text()
    for name, total in sums.items():
        limit = before.LIMITS[name]
        assert total < limit, (name, total)
        row = rf"\| `{name}` \| [^|]+ \| {total:,.0f} \| {limit:,.0f} \|"
        assert re.search(row, plan), (name, total)
    assert before.LIMITS["start"] == units.LIMITS["start"]


def test_the_looks_after_the_start_fit_in_the_shared_limit(host):
    assert run(host)[0] == 0
    for work in (
        lambda: change.page(Hook(host)),
        lambda: change.well(Hook(host)),
        lambda: change.serving(Hook(host), TWO),
    ):
        state.record_pending(host.durable(), ["restart"])
        host.calls.clear()
        work()
        assert longest(host.calls) < hooks.SHORT
