"""The installer's ``first_start``, and its ``health``, ``page`` and ``handoff``
(tier L).

The server is the fake host, as ``setup`` leaves it. A failure, a signal, a kill and a
power cut at every step of the first start, of an install and of a repair, leave Sync
held, or started on a database that is ready, and the next run finishes (R-DUR-4, 6,
16, 17, 25). Nothing of a setup code is asked for or shown.
"""

import json
import re
from pathlib import Path

import pytest

from parishkit.hosttools import https
from parishkit.hosttools.hooks import HookFailed
from parishkit.sync.host import (
    calls,
    drain,
    failed,
    health,
    install_setup,
    install_start,
    oneoff,
    paths,
    state,
)

from . import test_failed
from .fakepodman import Outcome
from .fakesystemctl import NEW_SUBNET
from .test_failed import no_database
from .test_install_setup import (
    BOTH,
    CADDY,
    ENDINGS,
    LOOKS,
    NAME,
    ONE,
    OTHER,
    STATE,
    Hook,
    Killed,
    Steps,
    again,
    bare,
    cut_install,
    damaged,
    finished,
    given,
    install,
    prepared,
    rebooted,
    removals,
    repair,
    running,
    settled,
    spent,
    start,
    stops,
)

ROOT = Path(__file__).resolve().parents[3]
PLAN = ROOT / "docs/specs/sync/deployment/tasks.md"
SYNC = "parishkit-sync"
PREPARED = ["migrate", "collectstatic"]
WELL = {"status": "ok", "database": True, "maintenance": False, "storage": "ok"}
WELL |= {"config_upgrades": "ok", "steps_running": 0, "steps_stuck": 0}
OLDER = ONE.image[:-1] + ("0" if ONE.image[-1] != "0" else "1")


@pytest.fixture
def host(tmp_path):
    """ONE installed, running and healthy."""
    return repair(tmp_path)


def one_offs(host):
    """The commands of Sync's image that one-offs ran, in order."""
    return [command[0] for _, _, _, command, _ in host.podman.started]


def record(host, **fields):
    """Change Sync's record of its files."""
    known = json.loads(host.read(paths.HOST_FILES)) | fields
    host.plant(paths.HOST_FILES, json.dumps(known).encode() + b"\n")


# The first start.


def test_a_held_sync_is_prepared_and_then_started(tmp_path):
    host = bare(tmp_path)
    install(host)
    host.podman.started.clear()
    hook = start(host)
    # The database before the pages, and both before sync.yaml is read and written.
    assert one_offs(host)[:2] == PREPARED
    assert {*one_offs(host)[2:]} == {"bootstrap"}
    for _, image, options, _, _ in host.podman.started[:2]:
        assert image == ONE.image and options["--network"] == ["none"]
    assert hook.notes[0].startswith("Preparing Sync's database and pages.")
    finished(host, NAME)


def test_nothing_starts_before_the_database_is_ready(tmp_path):
    host = bare(tmp_path)
    install(host)
    seen = []

    def migrate(options, words):
        store = host.durable()
        seen.append((state.held(store), running(host) & BOTH))
        return Outcome(0)

    host.podman.answers |= dict.fromkeys(PREPARED, migrate)
    start(host)
    assert seen == [(True, set())] * 2


def test_a_sync_that_was_not_stopped_is_left_alone(host):
    started = len(host.systemctl.started)
    install(host)
    host.podman.started.clear()
    hook = start(host)
    assert hook.notes == ["Sync was not stopped, so there is nothing to start."]
    assert host.podman.started == [] and stops(host) == []
    assert len(host.systemctl.started) == started and running(host) == BOTH


@pytest.mark.parametrize("lost", ["the subnet alone", "the whole record"])
def test_a_lost_subnet_is_recorded_again_beside_a_running_sync(host, lost):
    if lost == "the subnet alone":
        record(host, subnets=[])
    else:
        host.fs_unlink(paths.HOST_FILES)
    text = host.read(paths.SYNC_YAML)
    install(host)
    start(host)
    assert json.loads(host.read(paths.HOST_FILES))["subnets"] == [NEW_SUBNET]
    assert host.read(paths.SYNC_YAML) == text
    assert running(host) == BOTH and stops(host) == []
    # A later network's subnet is then known to replace this one.
    host.podman.networks[oneoff.NETWORK] = ["10.89.7.0/24"]
    hook = install(host)
    assert hook.notes[0].startswith("Sync has to stop, since its network has another")


def test_a_running_sync_without_its_network_is_left_alone(host):
    del host.podman.networks[oneoff.NETWORK]
    install(host)
    start(host)
    assert running(host) == BOTH and host.podman.networks == {}


def test_a_sync_that_lost_its_hold_keeps_its_database(host):
    state.record_pending(host.durable(), ["restart"])
    with pytest.raises(HookFailed, match="Sync is not held") as no:
        start(host)
    assert one_offs(host).count("migrate") == 1  # Its own installation's.
    assert "Run the installer" in no.value.advice or "ask for help" in no.value.advice


@pytest.mark.parametrize("name", PREPARED)
@pytest.mark.parametrize("first", [True, False])
def test_a_command_that_fails_leaves_sync_held(tmp_path, name, first):
    host = bare(tmp_path) if first else damaged(tmp_path)
    install(host)
    wrote = no_database(tmp_path)
    host.podman.answers[name] = lambda *_: Outcome(1, wrote)
    hook = Hook(host)
    with pytest.raises(HookFailed) as no:
        install_start.first_start(hook, given(NAME))
    assert no.value.reason.startswith("Sync could not p")
    assert no.value.reason.endswith("DatabaseError: file is not a database")
    # All of it is in the log, which has every note.
    (said,) = [note for note in hook.notes if note.startswith("What Sync wrote")]
    assert said.splitlines()[1:] == failed.whole(test_failed.Result(wrote))
    assert state.held(host.durable()) and running(host) == set()
    assert not [each for each in host.podman.containers if oneoff.PREFIX in each]
    advice = no.value.advice
    if first:
        assert advice.startswith("Run the installer again. If the same happens again")
    assert state.HELP in advice and str(paths.INSTALL_LOG) in advice
    assert "Delete nothing" in advice and len(advice) <= 1000
    # What to take out of the log is in the summary's line, which begins so.
    assert "“The portal's public name:” shows both" in advice
    del host.podman.answers[name]
    again(host, NAME)


def test_a_repair_of_an_older_release_leaves_a_newer_ones_database(tmp_path):
    """Its ``migrate`` refuses, and the person reads why; Sync is not started to find
    it out again and again."""
    host = damaged(tmp_path)
    install(host)
    started = len(host.systemctl.started)
    wrote = b"parishkit-sync: Sync 0.1.0 does not use this database: a newer one did.\n"
    host.podman.answers["migrate"] = lambda *_: Outcome(calls.NEWER, wrote)
    with pytest.raises(HookFailed, match="does not use this database: a newer one"):
        start(host)
    assert one_offs(host)[-1] == "migrate"
    assert state.held(host.durable()) and running(host) == set()
    assert len(host.systemctl.started) == started


def test_a_network_that_changed_meanwhile_stops_the_run_and_not_sync(host):
    install(host)
    host.podman.networks[oneoff.NETWORK] = ["10.89.7.0/24"]
    settled(host)
    before = host.snapshot()
    with pytest.raises(HookFailed, match="got another subnet") as no:
        start(host)
    assert no.value.advice == "Run the installer again."
    assert host.snapshot() == before and running(host) == BOTH
    hook = install(host)
    assert hook.notes[0].startswith("Sync has to stop, since its network has another")
    start(host)
    assert running(host) == BOTH and b"10.89.7.0/24" in host.read(paths.SYNC_YAML)


# Cut at every step.


def scene(tmp_path, kind, first):
    """A server as ``setup`` left it, held."""
    host = bare(tmp_path, kind) if first else damaged(tmp_path, kind)
    install(host)
    host.podman.started.clear()
    assert state.held(host.durable())
    return settled(host)


def held_or_ready(found, done):
    """That Sync is held, and nothing of it runs, or that it was let go with its
    database and pages ready, and its start still to be seen to."""
    store = found.durable()
    if state.held(store):
        assert not running(found) & BOTH
        return True
    assert done[:2] == PREPARED
    if state.read_pending(store) == ():
        assert running(found) >= BOTH
        assert json.loads(found.read(paths.HOST_FILES))["subnets"] == [NEW_SUBNET]
    return False


FIRST = pytest.mark.parametrize("first", [True, False], ids=["new", "repair"])


@FIRST
@pytest.mark.parametrize("how", ["power cut", "kill", "failure"])
def test_any_operation_that_is_cut_leaves_sync_held_or_ready(tmp_path, how, first):
    probe = scene(tmp_path, Steps, first)
    begin, probe.came_by = len(probe.operations), []
    start(probe)
    steps = zip(probe.operations[begin:], probe.came_by, strict=True)
    ends, tried = set(), set()
    for index, ((operation, *_), lines) in enumerate(steps, begin):
        if how != "failure" and operation in LOOKS:
            continue  # The same server as at the next one.
        if how == "failure" and lines in tried:
            continue
        tried.add(lines)
        host = scene(tmp_path, Steps, first)
        if how == "failure":
            host.failures[index] = OSError(5, "Input/output error")
        else:
            host.cut_at = index
        try:
            start(host)
        except ENDINGS:
            pass
        else:
            assert how == "failure"  # Something that the run can do without.
        done = one_offs(host)
        if how == "power cut":
            after = rebooted(host, tmp_path)
        else:
            host.failures.clear()
            host.cut, host.cut_at = False, None
            after = [host]
        for found in after:
            seen = (len(host.calls), found.snapshot())
            if how == "power cut" and seen in tried:
                continue
            tried.add(seen)
            ends.add(held_or_ready(found, done))
            again(found, NAME)
    assert ends == {False, True}


@FIRST
@pytest.mark.parametrize("how", ["before", "after", "signal", "fails"])
def test_any_call_that_goes_wrong_leaves_sync_held_or_ready(tmp_path, how, first):
    probe = scene(tmp_path, Steps, first)
    start(probe)
    ends = set()
    for index in range(len(probe.calls)):
        host = scene(tmp_path, Steps, first)
        host.at, host.how = index, how
        try:
            start(host)
        except (*ENDINGS, Killed):
            pass
        else:
            assert how == "fails"  # Something that the run can do without.
        host.at, host.signalled = None, False
        done = one_offs(host)
        for found in rebooted(host, tmp_path):
            held_or_ready(found, done)
            again(found, NAME)
        ends.add(held_or_ready(host, done))
        again(prepared(host, tmp_path), NAME)
    assert ends == {False, True}


def test_the_first_start_has_time_for_every_call_in_it(tmp_path):
    # With all that a run may find owed: a unit that is not Sync's, a reload, and
    # another subnet than the one that was recorded.
    host = cut_install(tmp_path)
    mine = paths.QUADLET_DIR / "parishkit-sync-mine.container"
    host.plant(mine, b"[Container]\nImage=example.org/mine\n")
    install(host)
    state.record_pending(host.durable(), ["daemon-reload"])
    text = host.read(paths.SYNC_YAML).replace(NEW_SUBNET.encode(), b"10.89.7.0/24")
    host.plant(paths.SYNC_YAML, text, mode=0o644)
    record(host, subnets=["10.89.7.0/24"])
    host.podman.flag = drain.REASON.format(60)
    settled(host)
    start(host)
    total = spent(host.calls) + removals(host.calls)
    # And Sync's first answer does not come.
    total += oneoff.CALL_LIMIT + oneoff.GRACE + drain.AGAIN
    limit = install_start.LIMITS["first_start"]
    assert total < limit
    row = rf"\| `first_start` \| [^|]+ \| {total:,.0f} \| {limit:,.0f} \|"
    assert re.search(row, PLAN.read_text()), total


# Whether Sync is well.


def looks(host):
    """What ``health`` is given; its waits are only written down."""
    hook = Hook(host)
    hook.waits = []
    hook.pause = hook.waits.append
    return hook


def answering(host, **fields):
    """Sync's answer of ``fields``; one that is None is not in it."""
    found = {k: v for k, v in (WELL | fields).items() if v is not None}
    return Outcome(0, json.dumps(found).encode() + b"\n")


def asked(host, **fields):
    """What ``health`` finds when Sync answers ``fields``; the hook too. An answer
    is asked for once."""
    said = answering(host, **fields)
    host.podman.answers["--json"] = lambda *_: said
    hook = looks(host)
    found = install_start.health(hook, given())
    assert hook.waits == []
    return found, hook


def test_a_sync_that_is_well_has_no_reasons_and_nothing_changes(host):
    before = host.snapshot()
    reasons, hook = asked(host)
    assert reasons == [] and hook.notes == [] and host.snapshot() == before
    made = {calls.argv(name) for name in install_start.LOOKS}
    # Why the flag is up is asked only if it is.
    flag = {calls.argv("flag"), calls.argv("maintenance off")}
    assert {call.argv for call in host.calls} == made - flag


@pytest.mark.parametrize(
    ("fields", "words"),
    [
        ({"database": False, "config_upgrades": "failed"}, "cannot use its database"),
        ({"config_upgrades": "failed"}, "an upgrade of Sync's settings failed"),
        ({"config_upgrades": None}, "an upgrade of Sync's settings failed"),
        ({"status": "unavailable"}, "says that it is not well"),
        ({"database": None}, "cannot use its database"),
    ],
)
def test_what_keeps_sync_from_working_is_said_once_with_what_to_do(host, fields, words):
    (reason,), _ = asked(host, **fields)
    assert words in str(reason)
    shows = "sudo journalctl --no-pager -u parishkit-sync.service -n 50"
    assert shows in reason.advice
    assert "run the installer again" in reason.advice and state.HELP in reason.advice


@pytest.mark.parametrize(
    ("fields", "words"),
    [
        ({"maintenance": True}, "Sync is in maintenance mode"),
        ({"storage": "warning"}, "little room left for its logs"),
    ],
)
def test_what_sync_works_with_is_only_said(host, fields, words):
    reasons, hook = asked(host, **fields)
    assert reasons == [] and len(hook.notes) == 1 and words in hook.notes[0]


def test_a_sync_that_does_not_run_or_runs_another_release_is_not_well(host):
    host.podman.containers[SYNC].image = OLDER
    (reason,), _ = asked(host)
    assert f"is not that of {ONE.tag}" in str(reason)
    host.podman.containers[SYNC].running = False
    (reason,), _ = asked(host)
    assert reason.reason == "Sync does not run"


def test_a_sync_that_gives_no_answer_is_not_well(host):
    host.podman.answers["--json"] = lambda *_: Outcome(1, b"healthcheck: refused\n")
    hook = looks(host)
    (reason,) = install_start.health(hook, given())
    assert "healthcheck: refused" in str(reason)
    assert hook.waits == [install_start.ONCE_MORE]  # Asked twice, and no more.
    assert [call.argv for call in host.calls].count(calls.argv("health")) == 2
    ends = [Outcome(1, b"healthcheck: timed out\n"), answering(host)]
    host.podman.answers["--json"] = lambda *_: ends.pop(0)
    assert install_start.health(looks(host), given()) == [] and ends == []
    host.podman.answers["--json"] = lambda *_: Outcome(0, b"[]\n")
    (reason,) = install_start.health(Hook(host), given())
    assert "cannot use its database" in str(reason)
    host.podman.answers["--json"] = lambda *_: Outcome(0, b"no JSON\n")
    with pytest.raises(HookFailed, match="no answer that can be used"):
        install_start.health(Hook(host), given())


def test_an_update_asks_the_same_in_its_own_way(host):
    """Its own maintenance mode is to be on, and it has no pause."""
    hook, seen = Hook(host), []
    hook.pause = None

    def problem(runs=ONE.image, **fields):
        said = answering(host, **fields)
        host.podman.answers["--json"] = lambda *_: said
        return health.problem(
            *(hook, ONE, runs, lambda what: calls.result(hook.run, "health", what)),
            lambda: seen.append(1),
        )

    assert problem(maintenance=True) is None and seen == [1]
    assert problem() is None and seen == [1] and hook.notes == []
    assert "settings failed" in problem(config_upgrades="failed")
    assert problem(None) == "Sync does not run"
    assert OLDER in problem(OLDER)


# The page, and the last words.


def test_the_page_is_syncs_own_health_page_by_the_portals_name(host):
    hook = Hook(host)
    url = install_start.page(hook, given(OTHER))
    assert url == f"https://{OTHER}/health" and "health page" in hook.notes[0]
    assert https.asks_page(https.page_call("a page", url).argv)
    # Both ports that a certificate and a visitor need, as the unit publishes them.
    unit = (ROOT / "deploy/sync/host/parishkit-sync-caddy.container").read_text()
    for port in re.findall(r"^PublishPort=(\d+):", unit, re.M):
        assert port in install_start.PAGE_ADVICE
    network = (ROOT / "deploy/sync/host/parishkit-sync.network").read_text()
    assert "IPv6=" not in network and "no AAAA record" in install_start.PAGE_ADVICE


def test_the_last_words_of_an_install_lead_to_the_setup(tmp_path):
    host = bare(tmp_path)
    before = host.snapshot()
    lines = install_start.handoff(Hook(host), given())
    assert lines[0] == "What to do now, in this order:"
    assert [line[:2] for line in lines[1:4]] == ["1.", "2.", "3."]
    assert "sudo parishkit-sync setup" in lines[1]
    assert f"https://{NAME}/setup/" in lines[2]
    assert "other than this server" in lines[3]
    # It names the command and never runs it, so no code is in a log.
    assert host.calls == [] and host.snapshot() == before


def test_the_last_words_of_a_repair_lead_to_the_portal(host):
    lines = install_start.handoff(Hook(host), given(OTHER))
    assert lines[0] == f"Sync is at https://{OTHER}."
    assert "changed the portal's name" in lines[1]
    assert lines[2] == "Otherwise sign in there as before."
    assert lines[3].startswith("If Sync was never set up, run on this server: sudo")
    assert host.calls == []


def test_every_line_fits_what_the_installer_shows(host, tmp_path):
    lines = [*install_start.handoff(Hook(host), given())]
    lines += install_start.handoff(Hook(bare(tmp_path)), given())
    for line in (*lines, install_start.PAGE_ADVICE):
        assert len(line) <= 1000 and line.isprintable()


def test_a_whole_run_installs_and_the_next_has_nothing_to_do(tmp_path):
    host = bare(tmp_path)
    install(host)
    start(host)
    assert asked(host)[0] == []
    finished(host, NAME)
    assert {CADDY, ONE.image} <= host.podman.images
    host.plant(paths.STATE, json.dumps(STATE).encode() + b"\n")  # The core's step.
    settled(host)
    install(host)
    start(host)
    assert stops(host) == [] and asked(host)[0] == []
    held = [call.argv for call in host.calls if call.argv not in unheld()]
    assert all(install_setup.holds(argv) for argv in held)


def unheld():
    """The calls of ``health``, which run unheld."""
    return {calls.argv(name) for name in install_start.LOOKS}
