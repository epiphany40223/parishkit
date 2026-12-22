"""A run whose updater was replaced while it waited (tier L, #3636).

HT-R-051's **Replaced while it waited** (``engine.Update.not_replaced``):
a run holds the file it was started from open from its beginning, and
once it holds every lock ends with nothing changed when the path holds
another, or none. Here another run's swap happens while ``--now`` waits
for the server, and between a run's start and each of its locks, for each
kind of run, with records left that the run would otherwise settle, and
for a run from the previous copy; and a run from a copy elsewhere, one
handed over, and one that waits with nothing replaced go on. The check
itself is also made on real files.
"""

import os
import time

import pytest

from parishkit.hosttools import durable, engine, handoff, selfupdate
from parishkit.hosttools.host import Disk
from parishkit.hosttools.layout import SERVER_LOCK, UNIT_DIR
from parishkit.hosttools.supervise import Interrupted

from .fakeproduct import FILES, NEWER, RUNNING, TARGET, Machine
from .neutral import EXAMPLE
from .test_engine import (
    COPY,
    HANDED,
    NEW,
    OLD,
    OWN,
    PREVIOUS,
    SELF,
    START_TIME,
    UNITS,
    TimerRun,
    ended,
    failed_change,
    handed_over,
    install_self,
    installing,
    offering,
    record,
    state,
    status,
    systemd,
    updating,
)
from .test_handoff_recovery import left
from .test_policy import content
from .test_timer import DAY, timed
from .test_timer import machine as timer_machine

LOCKS = (SERVER_LOCK, EXAMPLE.locks.intent, EXAMPLE.locks.deployment)
TIMER = {"timing": TimerRun()}
NOW = {"now": True}
RESUME = {"now": True, "kind": engine.RESUME, "target": engine.Wanted(None)}
RECORD = {"now": True, "kind": engine.RECORD, "target": engine.Wanted(None)}
INSTALL = {"now": True, "kind": engine.INSTALL, "target": engine.Wanted(None)}
KINDS = {
    "timer": TIMER,
    "now": NOW,
    "resume": RESUME,
    "record-running": RECORD,
    "install-self": INSTALL,
}


def install(host, *files):
    """Put each of ``files`` at the installed path in turn, as other runs'
    swaps do, the one before it kept as the previous copy, a new file. The
    filesystem reuses inode numbers as soon as it may: each
    new file, made before the one it replaces loses its name, gets that of
    a file replaced earlier here that nothing holds open."""
    free = []
    for data in files:
        before = host._lookup(OWN)
        host.plant(PREVIOUS, before.content, mode=0o755)
        host.plant(OWN, data, mode=0o755)
        if free:
            host._lookup(OWN).inode = free.pop()
        if not any(handle[0] is before for handle in host._handles.values()):
            free.append(before.inode)


def at_lock(host, path, act):
    """Have ``act`` happen once, just as a run opens the lock ``path``."""
    real, left_to_do = host.fs_open_lock, [act]

    def open_lock(opened, *given):
        if opened == path and left_to_do:
            left_to_do.pop()()
        return real(opened, *given)

    host.fs_open_lock = open_lock


def while_waiting(machine, act):
    """Another run holds the server until the first wait for it, when
    ``act`` happens and it lets go."""
    host, wait = machine.host, machine.fake.wait
    fd = host.fs_open_lock(SERVER_LOCK, 0o600, 0, 0)
    host.fs_flock(fd, True)
    holding = [fd]

    def waits(children, deadline):
        if holding:
            act()
            host.fs_close(holding.pop())
        return wait(children, deadline)

    machine.fake.wait = waits


def world(host):
    """The files of the updater's directory, the units' and the state
    directory, the status file included."""
    found = {}
    for directory in (OWN.parent, UNIT_DIR, FILES.directory, FILES.status_dir):
        for name in host.names(directory) if host.stat(directory) else ():
            path = directory / name
            if host.stat(path)[0] == "file":
                found[path] = host.read(path)
    return found


def start(machine, kind, path=OWN, **given):
    """One run of the updater ``OLD``, started from ``path``, with units
    it would put in."""
    given = {"target": offering(), "updater": {"release": TARGET.tag}} | kind | given
    return machine.update(launcher=(*SELF[:-1], str(path)), units=UNITS, **given)[1]


def refused_or_put_off(machine, kind, code, path=OWN):
    """Hold a run's end to the kind's: the timer's put off, any other
    refused, saying what to do; the product and the network not asked,
    and nothing left open."""
    end = ended(machine.host)
    timer = kind is TIMER
    assert (code, end["outcome"]) == ((75, "deferred") if timer else (1, "refused"))
    way = "The timer's next firing tries again" if timer else "Run it again"
    assert end["message"] == (
        f"{path} is no longer the file this run was started from, so this run "
        f"changed nothing. {way}. If no file is there, run the --install-self of "
        "the newest release's updater, copied out of its verified image."
    )
    assert machine.product.names() == [] and machine.releases.seen == []
    assert machine.releases.ready == []
    assert machine.host._handles == {}


@pytest.mark.parametrize("path", LOCKS, ids=["server", "intent", "deployment"])
@pytest.mark.parametrize("kind", KINDS.values(), ids=KINDS)
def test_a_run_replaced_between_its_start_and_a_lock_changes_nothing(kind, path):
    machine = updating()
    failed_change(machine)
    # What the run would settle first: a hand-off cut short, and a change
    # that is not marked failed.
    left(machine)
    changing = machine.host.read(FILES.changing).replace(
        b'"failed": true', b'"failed": false'
    )
    assert changing != machine.host.read(FILES.changing)
    machine.host.plant(FILES.changing, changing)
    machine.releases.ready.clear()
    before = world(machine.host)
    at_lock(machine.host, path, lambda: install(machine.host, NEW))
    code = start(machine, kind)
    refused_or_put_off(machine, kind, code)
    assert FILES.status in before
    assert world(machine.host) == before | {OWN: NEW, PREVIOUS: OLD}


@pytest.mark.parametrize("kind", list(KINDS.values())[1:], ids=list(KINDS)[1:])
def test_a_run_by_hand_replaced_while_it_waits_for_the_server_is_refused(kind):
    machine = updating()
    before = world(machine.host)
    while_waiting(machine, lambda: install(machine.host, NEW))
    code = start(machine, kind)
    refused_or_put_off(machine, kind, code)
    assert world(machine.host) == before | {OWN: NEW, PREVIOUS: OLD}


def test_a_run_from_the_previous_copy_replaced_while_it_waits_is_refused():
    # The other run's swap keeps the updater it replaces as the previous
    # copy: a new file where this run, by hand, was started from.
    machine = updating()
    install(machine.host, NEW)
    before = world(machine.host)
    third = b"PK a third updater"
    while_waiting(machine, lambda: install(machine.host, third))
    code = start(machine, NOW, PREVIOUS)
    refused_or_put_off(machine, NOW, code, PREVIOUS)
    assert world(machine.host) == before | {OWN: third, PREVIOUS: NEW}


def test_the_next_run_goes_on_as_the_new_updater():
    machine = updating()
    left(machine)
    at_lock(machine.host, SERVER_LOCK, lambda: install(machine.host, NEW))
    assert start(machine, TIMER) == 75
    new = {"updater": {"release": NEWER.tag}, "target": RUNNING}
    assert start(machine, TIMER, **new) == 0
    assert machine.host.read(FILES.handoff) is None
    assert state(machine.host)["updater"]["release"] == NEWER.tag


def test_a_wait_with_nothing_replaced_goes_on():
    machine = updating()
    while_waiting(machine, lambda: None)
    assert start(machine, NOW, target=RUNNING) == 0
    assert machine.host._handles == {}


@pytest.mark.parametrize("kind", [TIMER, NOW], ids=["timer", "now"])
def test_an_inode_number_used_again_is_not_taken_for_the_same_file(kind):
    # Two swaps: the second new file could be given the first one's inode
    # number, were the file the run started from not held open.
    reused = updating()
    first = reused.host._lookup(OWN).inode
    install(reused.host, NEW, b"PK a third updater")
    assert reused.host._lookup(OWN).inode == first
    machine = updating()
    third = b"PK a third updater"
    at_lock(machine.host, SERVER_LOCK, lambda: install(machine.host, NEW, third))
    code = start(machine, kind)
    refused_or_put_off(machine, kind, code)
    assert machine.host.read(OWN) == third


@pytest.mark.parametrize("there", ["the same bytes", "a link", "nothing"])
def test_only_the_very_file_counts(there):
    machine = updating()

    def replace():
        host = machine.host
        if there == "the same bytes":
            install(host, OLD)
            return
        host.fs_unlink(OWN)
        if there == "a link":
            host.plant_link(OWN, COPY)

    at_lock(machine.host, SERVER_LOCK, replace)
    refused_or_put_off(machine, NOW, start(machine, NOW))


@pytest.mark.parametrize("back", [False, True], ids=["gone", "another there since"])
@pytest.mark.parametrize("kind", [TIMER, NOW], ids=["timer", "now"])
def test_a_file_gone_as_the_run_begins_counts_as_replaced(kind, back):
    # The run did start from it: moved aside by hand, say, before the run
    # opened it.
    machine = updating()
    machine.host.fs_unlink(OWN)
    if back:
        plant = lambda: machine.host.plant(OWN, NEW, mode=0o755)  # noqa: E731
        at_lock(machine.host, SERVER_LOCK, plant)
    refused_or_put_off(machine, kind, start(machine, kind))


def test_the_check_on_real_files(tmp_path):
    # The real host's ``fstat`` and ``lstat``, which the fake stands for.
    store = durable.Durable(Disk(), lambda: "0" * 16, time.monotonic)
    path, other = tmp_path / "update", tmp_path / "new"
    path.write_bytes(OLD)
    other.write_bytes(OLD)
    fd = store.open_read(path)
    try:
        assert selfupdate.still_there(store, fd, path)
        os.rename(other, path)
        assert not selfupdate.still_there(store, fd, path)
        os.unlink(path)
        assert not selfupdate.still_there(store, fd, path)
    finally:
        store.close(fd)


def test_a_deferral_uses_no_turn_and_keeps_the_status_file():
    # The status file, its last check, nights put off and turn included,
    # stays as the run before wrote it; the turn's next firing installs.
    machine = timer_machine(content())
    machine.host.plant(OWN, OLD, mode=0o755)
    assert timed(machine, f"{DAY}T12:00-05:00", launcher=SELF) == 0
    before = status(machine.host)
    machine.releases.ready.clear()
    at_lock(machine.host, SERVER_LOCK, lambda: install(machine.host, NEW))
    assert timed(machine, f"{DAY}T02:30-05:00", launcher=SELF) == 75
    refused_or_put_off(machine, TIMER, 75)
    assert status(machine.host) == before
    assert "turn_used" not in state(machine.host)
    assert timed(machine, f"{DAY}T02:45-05:00", launcher=SELF) == 0
    assert state(machine.host)["release"] == TARGET.tag


def test_a_run_from_a_copy_elsewhere_goes_on():
    # Another run's swap replaces the installed updater and the previous
    # copy, neither the file these were started from.
    machine = installing()
    systemd(machine.host, "", [])
    while_waiting(machine, lambda: install(machine.host, OLD))
    assert start(machine, INSTALL, COPY, updater={"release": NEWER.tag}) == 0
    assert machine.host.read(OWN) == NEW
    machine = updating()
    machine.host.plant(COPY, OLD, mode=0o755)
    while_waiting(machine, lambda: install(machine.host, NEW))
    assert start(machine, NOW, COPY, target=RUNNING) == 0


def test_a_first_install_from_a_copy_goes_on():
    machine = installing()
    machine.host.fs_unlink(OWN)
    assert install_self(machine) == 0
    assert machine.host.read(OWN) == NEW


def test_the_updater_taking_over_is_not_asked():
    # Its record proves it. The installed file is replaced as it checks the
    # locks it was given, so that a check wrongly made after would refuse,
    # and no file is held open for one.
    machine = handed_over()
    machine.host.plant(OWN, NEW, mode=0o755)
    real, held = machine.fake.inherited_lock, []

    def inherited(fd):
        handles = machine.host._handles.values()
        held.extend(each[3] for each in handles if each[1] == "read")
        install(machine.host, OLD)
        return real(fd)

    machine.fake.inherited_lock = inherited
    given = handoff.Handoff(HANDED, START_TIME)
    _, code = machine.update(run_id="run-h", handoff=given, launcher=SELF)
    assert (code, held) == (0, [])
    assert machine.host.read(OWN) == OLD
    assert record(machine.host) is None
    assert state(machine.host)["release"] == TARGET.tag


def test_the_file_is_closed_when_the_run_never_gets_its_locks():
    machine = updating()
    other = Machine(machine.host).host
    fd = other.fs_open_lock(SERVER_LOCK, 0o600, 0, 0)
    other.fs_flock(fd, True)
    assert start(machine, TIMER) == 75
    assert "one runs at a time" in ended(machine.host)["message"]
    assert list(machine.host._handles) == [fd]

    def signalled(children, deadline):
        raise Interrupted(15)

    machine.fake.wait = signalled
    start(machine, NOW)
    assert ended(machine.host)["outcome"] == "interrupted"
    assert list(machine.host._handles) == [fd]


def test_an_updater_that_cannot_be_opened_is_not_called_replaced():
    # The run goes on; a step that must read it refuses, notified (#3623,
    # ``test_engine``). One with nothing to install reads it never.
    machine = updating()
    real = machine.host.fs_open_read

    def failing(path):
        if path == OWN:
            raise OSError(5, os.strerror(5))
        return real(path)

    machine.host.fs_open_read = failing
    assert start(machine, TIMER, target=RUNNING) == 0
