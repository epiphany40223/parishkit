"""An update's change, and what comes after it (tier L).

Whole runs of the shared engine over the fake host, from ONE to TWO, which ships other
files. The fake database and pages say whose they are: each image's ``migrate`` and
``collectstatic`` write its own name. So after whatever ends a run, a test can see
**whether Sync is held, or has files, a database and pages of one release**. No released
updater gets this far before task 15.7: these tests lift the one refusal for themselves.
Going back (13.4) is not written yet, so a change that fails stays held for a person,
whose ``--resume`` ends it. No test reaches a real Sync, Podman or service.
"""

import contextlib
import copy
import hashlib
import json
import re

import pytest
from hosttools.fakecurl import scripted
from hosttools.fakefs import PowerCut

from parishkit.hosttools import engine, hooks
from parishkit.hosttools.hooks import HookFailed
from parishkit.sync.host import (
    before,
    calls,
    change,
    hostfiles,
    oneoff,
    paths,
    preflight,
    release,
    state,
    units,
)

from . import test_barrier
from .fakepodman import Outcome
from .test_backup import DB
from .test_barrier import (
    OURS,
    PLAN,
    SHORT,
    TOLD,
    Hook,
    Source,
    down,
    failed_change,
    longest,
)
from .test_hostfiles import ONE, SHIPPED, TWO, ships
from .test_install_config import RUN_ID, bootstrap
from .test_install_setup import BOTH, NAME, Killed, Steps, mine, running
from .test_preflight_disk import database
from .test_update_published import THREE, engines, server

PAGE = f"https://{NAME}{paths.HEALTH_PAGE}"
PAGES = "/srv/pages"  # What the static volume has, for these tests.
NEW_FILES = {name: data + b"\n# of TWO\n" for name, data in SHIPPED.items()}
# A unit that only the new release has, and one that only the old one has.
ADDED = paths.QUADLET_DIR / "parishkit-sync-added.volume"
DROPPED = paths.QUADLET_DIR / "parishkit-sync-dropped.container"


def of(target):
    """What a database has that ``target``'s ``migrate`` brought to its tables."""
    return f"the database of {target.image}".encode()


def commands(host, tmp_path):
    """Have the images' own commands act on this ``host``."""
    podman = host.podman

    def writes(place, data):
        return lambda _, command: Outcome(acts=lambda *_: host.plant(place, data()))

    def image():
        return podman.started[-1][1]

    podman.answers["bootstrap"] = bootstrap(host, tmp_path)
    podman.answers["migrate"] = writes(
        preflight.DATABASE, lambda: f"the database of {image()}".encode()
    )
    podman.answers["collectstatic"] = writes(PAGES, lambda: image().encode())
    test_barrier.copies(host)
    return host


@pytest.fixture
def host(tmp_path, monkeypatch):
    """ONE installed and running, TWO published, and an updater that may install."""
    made = server(tmp_path, monkeypatch, Steps)
    monkeypatch.setattr(before, "INSTALLS", True)
    monkeypatch.setitem(before.HOOKS, "schema_read", lambda *_: "not read")
    ships(made, TWO, {**NEW_FILES, ADDED.name: b"[Volume]\nVolumeName=added\n"})
    old = b"[Container]\nImage=example.org/dropped\n"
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


def run(host, kind=None):
    """One run with ``--now`` of an updater that installs TWO itself: its status and
    what it said."""
    made = engines(host, Source())
    made.updater["release"], made.run_id, made.kind = THREE.tag, RUN_ID, kind
    status = made.perform(engine.Wanted(None), None)
    return status, " ".join(made.terminal.getvalue().split())


def like(made, host, tmp_path):
    """``made``, booted, with what ``host`` has that is no file."""
    for name in ("registry", "ships", "images", "flag", "healthy"):
        setattr(made.podman, name, copy.copy(getattr(host.podman, name)))
    made.curl.defaults, made.cosign.signed = host.curl.defaults, host.cosign.signed
    made.programs |= {k: v for k, v in host.programs.items() if k == str(paths.PYTHON)}
    made.systemctl.boot()
    return commands(made, tmp_path)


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
        host.read(preflight.DATABASE).decode().removeprefix("the database of "),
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
    after = made[made.index(("backup", ONE.image)) + 1 :]
    assert ("bootstrap", TWO.image) in after and {image for _, image in after} == {
        TWO.image
    }
    # The way back stays until the next update.
    named = json.loads(host.read(paths.SNAPSHOT_FOR))
    assert named["release"] == ONE.tag and host.read(paths.SNAPSHOT) == DB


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


@pytest.mark.parametrize(
    ("name", "migrations"),
    [("maintenance", "none"), ("migrate", "partial"), ("collectstatic", "partial")],
)
def test_a_command_of_the_new_release_that_fails_leaves_sync_held(
    host, tmp_path, name, migrations
):
    """And what the record says is what goes back: nothing but the files while it is
    ``none``."""
    answer = host.podman.answers.get(name)
    fails(host, name, output=b"CommandError: it is broken\n")
    status, said = run(host)
    assert status != 0 and "it is broken" in said and together(host) == "held"
    record = json.loads(host.read(paths.CHANGING))
    assert (record["failed"], record["migrations"]) == (True, migrations)
    assert host.read(paths.SNAPSHOT) == DB and host.podman.flag == OURS
    # Once the cause is gone, a person goes on with it.
    host.podman.answers.pop(name)
    if answer:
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
def test_a_new_release_that_is_not_well_fails_in_maintenance_mode(host, wrong, words):
    """So none of its jobs has run, and going back loses nothing."""
    host.podman.healthy |= wrong
    status, said = run(host)
    assert status != 0 and words in said and host.podman.flag == OURS
    assert json.loads(host.read(paths.CHANGING))["migrations"] == "finished"


def test_one_missed_answer_does_not_make_an_update_go_back(host):
    """It would cost the parish far more than a look again."""
    assert run(host)[0] == 0
    host.calls.clear()
    assert change.well(Hook(host)) == []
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

    monkeypatch.setattr(Source, "check_schema", differs)
    status, said = run(host)
    assert status == 0 and "One table differs" in said and updated(host), said


def test_without_a_sync_that_runs_there_is_no_page(host):
    down(host)
    with pytest.raises(HookFailed, match="Sync does not run"):
        change.page(Hook(host))


def test_a_site_that_does_not_answer_fails_the_update(host):
    host.curl.defaults[PAGE] = scripted(code=b"503")
    status, said = run(host)
    assert status != 0 and "answered HTTP 503" in said and host.podman.flag == OURS


def test_files_that_podman_cannot_use_stop_it_before_any_is_installed(host):
    unit = "parishkit-sync.container"
    host.podman.ships[TWO.image][f"{paths.IMAGE_HOST_FILES}/{unit}"]["content"] = (
        NEW_FILES[unit].replace(b"[Container]\n", b"[Container]\nNoSuchKey=1\n")
    )
    before_it = mine(host)
    status, said = run(host)
    assert status != 0 and "Podman cannot use this release's units" in said
    assert mine(host) == before_it
    assert whose(host) == {ONE.image} and together(host) == "held"
    assert json.loads(host.read(paths.CHANGING))["migrations"] == "none"


@pytest.mark.parametrize("hosts", [[], ["*"], None, [1]])
def test_a_portal_with_no_public_name_is_refused(host, hosts):
    said = json.dumps({"bootstrap": {"allowed_hosts": hosts}}).encode() + b"\n"
    host.podman.answers["bootstrap"] = lambda *_: Outcome(0, said)
    host.podman.images.add(TWO.image)
    with pytest.raises(HookFailed, match="no public name"):
        change.portal_name(Hook(host), calls.OneOffs(RUN_ID), TWO.image)


def test_the_database_is_left_alone_without_a_snapshot(host):
    """Somebody removed it, or a step before this was left out."""
    failed_change(host, "none", kept=False)
    with pytest.raises(HookFailed, match="no snapshot"):
        change._way_back(Hook(host, {"failed": False}))
    change._way_back(Hook(host, {"failed": True}))  # Nothing of that is undone.


def test_a_change_whose_snapshot_goes_meanwhile_leaves_the_database_alone(host):
    def loses(*_):
        host.fs_unlink(paths.SNAPSHOT_FOR)
        host.podman.flag = OURS
        return Outcome()

    host.podman.answers["maintenance"] = loses
    status, said = run(host)
    assert status != 0 and "no snapshot" in said and together(host) == "held"
    assert json.loads(host.read(paths.CHANGING))["migrations"] == "none"
    assert host.read(preflight.DATABASE) == of(ONE)


def test_the_way_back_is_on_the_disk_before_the_record_says_partial(host):
    failed_change(host, "none")
    hook, flushed = Hook(host, {"failed": False}), []
    hook.store.flush = lambda what, places: flushed.extend(places)
    change._way_back(hook)
    assert flushed == [*change.NEEDED, paths.STATE_DIR]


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
        return Outcome(1, b"no\n") if words[:1] == ("head",) else real(name, words)

    host.podman._exec = answer
    hook = Hook(host)
    change.resume(hook)  # Somebody lowered it.
    assert hook.notes == []
    host.podman.flag = OURS
    with pytest.raises(HookFailed, match="could not be read"):
        change.resume(Hook(host))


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


def test_a_person_can_record_what_runs_after_a_failed_change(host):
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


def test_somebody_elses_maintenance_mode_keeps_nothing_from_being_recorded(host):
    host.podman.flag = TOLD
    status, said = recorded(host)
    assert status == 0 and TOLD in said, said


def test_what_runs_is_named_by_its_image_and_held_to_its_record(host):
    source = Source()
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
    the change is marked failed."""
    for _ in range(4):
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
            assert made.read(paths.SNAPSHOT) == DB, at
            assert json.loads(made.read(paths.SNAPSHOT_FOR))["release"] == ONE.tag
        elif record:
            # What goes back then is the files alone.
            assert made.read(preflight.DATABASE) == of(ONE), at
        assert finished(again(made, tmp_path), tmp_path), at
    assert ends >= {"old", "held"}


def test_a_power_cut_at_any_write_of_the_record_leaves_it_so_too(host, tmp_path):
    """And at the hold's: every other operation is the next task's."""
    whole = again(host, tmp_path)
    begun = len(whole.operations)
    run(whole)
    ends = set()
    for at, (_, *given) in enumerate(whole.operations):
        if at < begun or not {str(paths.CHANGING), str(paths.HOLD)} & {
            *map(str, given)
        }:
            continue
        made = again(host, tmp_path)
        made.cut_at = at
        with contextlib.suppress(PowerCut):
            run(made)
        for found in made.reboots():
            # No test flushes /run, which a boot makes again.
            found.plant_dir("/run")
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
    # Sync is silent while the flag is lowered, and so for a minute more.
    host.podman.flag = OURS
    lowering(host, 1)
    test_barrier.silent(host)
    host.calls.clear()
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
        host.calls.clear()
        work()
        assert longest(host.calls) < hooks.SHORT
