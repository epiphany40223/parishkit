"""A run after a hand-off cut short, over the fake product (tier L, #3635).

HT-R-051's **Cut short** (``engine.Update.recover``): a run killed between
writing the hand-off record and the take-over leaves the record, and the
next run tells by the installed updater's sha256 how far the hand-off got,
puts the records right, says so once and goes on. Here a hand-off is cut
at every filesystem operation it makes, and so is the recovery itself;
and a run that only checks, a record nobody can judge, and a failed
change's record beside it are held to the rule. The hand-off itself is
``test_engine``'s; the leftover's sweep, ``test_selfupdate``'s.
"""

import errno
import json
import os

import pytest

from parishkit.hosttools import engine, hooks, selfupdate, statefiles
from parishkit.hosttools.supervise import Unfinished
from parishkit.hosttools.timer import Timing

from .fakefs import PowerCut
from .fakeproduct import FILES, NEWER, RUNNING, TARGET, Machine
from .test_engine import (
    COPY,
    NEW,
    OLD,
    OWN,
    PREVIOUS,
    SELF,
    TimerRun,
    cause,
    ended,
    events,
    failed_change,
    install_self,
    notices,
    offering,
    record,
    sha,
    state,
    status,
    updating,
)
from .test_policy import PLACE, content
from .test_selfupdate import node, stamped_zipapp
from .test_supervise import Execed
from .test_timer import DAY, resolved, timed
from .test_timer import machine as timer_machine

# The updater that hands over (``OLD``), the one that takes over (``NEW``)
# and another one that is installed, each by its identity. The last is
# stamped with its release, as every built one is.
OTHER = stamped_zipapp(NEWER.version)
BEFORE = {"release": TARGET.tag, "sha256": sha(OLD)}
AFTER = {"release": NEWER.tag, "sha256": sha(NEW)}
SINCE = {"release": NEWER.tag, "sha256": sha(OTHER)}
NEW_FILE = OWN.with_name(f".{OWN.name}.{'1' * 16}.tmp")


def left(machine, installed=OLD, before=BEFORE):
    """``machine`` with ``installed`` as the installed updater, and the
    record of a hand-off from ``OLD`` (or ``before``) to ``NEW`` that a
    run cut short left; return the record's bytes."""
    host = machine.host
    host.plant(OWN, installed, mode=0o755)
    fields = {"run": "run-cut", "time": "2026-12-20T03:00:00Z"}
    fields |= {"options": {"arguments": ["--timer"]}, "from": before, "to": AFTER}
    fields |= {"target": {"release": NEWER.tag, "sha256": "d" * 64}}
    fields |= {"pid": 9, "start_time": 9, "locks": [3, 4, 5]}
    statefiles.write_handoff(host.durable(), FILES, fields)
    return host.read(FILES.handoff)


def next_run(machine, target=RUNNING, launcher=SELF, **given):
    """The next run, of the updater installed at ``OWN``, by default with
    nothing to install, so that one that goes on ends with status 0."""
    installed = machine.host.read(OWN)
    release = TARGET.tag if installed == OLD else NEWER.tag
    given = {"updater": {"release": release}} | given
    return machine.update(target=target, launcher=launcher, **given)[1]


def told(machine):
    """The notices of a hand-off cut short."""
    return [each for each in notices(machine) if each.step == "handoff"]


def logged(machine):
    """The update log's messages of the hand-off."""
    found = [each for each in events(machine.host) if each["event"] == "handoff"]
    return [each["message"] for each in found]


def reached(host):
    """What a kill or a power cut now may leave of the updater's directory
    and the state directory: one host for each state that differs. All
    else (the log, the locks, the status) counts as flushed, since every
    way it might come back would multiply the states for nothing."""
    kept = [node(host, OWN.parent), node(host, FILES.directory)]
    kept += [
        effect[2]
        for directory in list(kept)
        for _, effects in directory.pending
        for effect in effects
        if effect[0] == "set" and effect[2].kind == "file"
    ]
    for each in host._nodes():
        if not any(each is one for one in kept):
            host._sync(each)
    seen = {}
    for found in [host.killed(), *host.reboots()]:
        names = found.names(OWN.parent)
        key = [found.read(OWN.parent / name) for name in names]
        key += [found.read(path) for path in (FILES.state, FILES.handoff)]
        seen.setdefault((*names, *key), found)
    return seen.values()


def hand_off(machine):
    """A whole hand-off, to its exec."""
    machine.update(
        target=offering(), launcher=SELF, updater={"release": TARGET.tag}, now=True
    )


def test_a_hand_off_cut_at_any_point_is_cleared_by_the_next_run():
    whole = updating()
    first = len(whole.host.operations)
    with pytest.raises(Execed):
        hand_off(whole)
    count = len(whole.host.operations) - first
    ends = set()
    # The last: killed as the new updater starts, every step made.
    for cut in range(count + 1):
        machine = updating()
        if cut < count:
            machine.host.cut_at = len(machine.host.operations) + cut
        with pytest.raises((PowerCut, Execed)):
            hand_off(machine)
        for host in reached(machine.host):
            installed, there = host.read(OWN), host.read(FILES.handoff) is not None
            assert installed in (OLD, NEW), cut
            before = state(host)
            after = Machine(host)
            assert next_run(after) == 0, cut
            assert host.read(OWN) == installed and host.read(FILES.handoff) is None
            assert len(told(after)) == (1 if there else 0), cut
            assert record(host) is None
            if there:
                owner = BEFORE if installed == OLD else AFTER
                assert state(host) == before | {"updater": owner}, cut
                # The hand-off's own new file went with its record.
                files = [host.read(OWN.parent / n) for n in host.names(OWN.parent)]
                assert files.count(NEW) == (1 if installed == NEW else 0), cut
            else:
                assert state(host) == before, cut
            ends.add((installed, there))
    # Never swapped, and swapped: each with the record; and none yet.
    assert ends == {(OLD, False), (OLD, True), (NEW, True)}


def test_an_undo_of_a_failed_exec_cut_at_any_point_is_cleared_by_the_next_run():
    # HT-R-052's undo: the previous copy put back, then the record removed.
    def failing():
        """A machine whose exec fails, and the operations made by then."""
        machine, reached_exec = updating(), []
        operations = machine.host.operations
        machine.fake.fail_replace = OSError(errno.EIO, os.strerror(errno.EIO))
        machine.fake.on_replace = lambda *_: reached_exec.append(len(operations))
        return machine, reached_exec

    whole, reached_exec = failing()
    hand_off(whole)
    assert whole.host.read(OWN) == OLD and whole.host.read(FILES.handoff) is None
    ends = set()
    for cut in range(reached_exec[0], len(whole.host.operations)):
        machine, _ = failing()
        machine.host.cut_at = cut
        with pytest.raises(PowerCut):
            hand_off(machine)
        for host in reached(machine.host):
            installed, there = host.read(OWN), host.read(FILES.handoff) is not None
            assert installed in (OLD, NEW), cut
            after = Machine(host)
            assert next_run(after) == 0, cut
            assert host.read(OWN) == installed and host.read(FILES.handoff) is None
            assert len(told(after)) == (1 if there else 0), cut
            if there:
                owner = BEFORE if installed == OLD else AFTER
                assert state(host)["updater"] == owner, cut
            ends.add((installed, there))
    # Not yet put back; put back with the record there; and all undone.
    assert ends == {(NEW, True), (OLD, True), (OLD, False)}


CASES = {
    "handing over": (OLD, BEFORE),
    "taking over": (NEW, AFTER),
    "stale": (OTHER, SINCE),
}


def recovering(installed):
    """A machine left by a hand-off cut short with ``installed`` there, its
    new file beside it unless it was swapped in."""
    machine = Machine()
    left(machine, installed)
    if installed == OLD:
        machine.host.plant(NEW_FILE, NEW, mode=0o755)
    verified(machine)
    return machine


def verified(machine, data=OTHER):
    """``data``'s sha256 named by its release's verified record."""
    machine.releases.records[NEWER.tag] = offering(data=data).record


@pytest.mark.parametrize(("installed", "owner"), CASES.values(), ids=CASES)
def test_a_recovery_cut_at_any_point_is_finished_by_the_next_run(installed, owner):
    whole = recovering(installed)
    first = len(whole.host.operations)
    assert next_run(whole) == 0
    assert len(told(whole)) == 1
    count = len(whole.host.operations) - first
    for cut in range(count):
        machine = recovering(installed)
        machine.host.cut_at = len(machine.host.operations) + cut
        with pytest.raises(PowerCut):
            next_run(machine)
        sent = len(told(machine))
        for host in reached(machine.host):
            there = host.read(FILES.handoff) is not None
            # The record goes last: without it, everything else is done.
            if not there:
                assert state(host)["updater"] == owner, cut
                assert host.read(NEW_FILE) is None, cut
            # Told only once the record is gone for good, so never twice.
            assert not (there and sent), cut
            after = Machine(host)
            verified(after)
            assert next_run(after) == 0, cut
            assert len(told(after)) == (1 if there else 0), cut
            assert host.read(FILES.handoff) is None
            assert state(host)["updater"] == owner
            assert host.names(OWN.parent) == [OWN.name]
            assert host.read(OWN) == installed


@pytest.mark.parametrize(("installed", "owner"), CASES.values(), ids=CASES)
def test_what_is_logged_and_told_of_a_hand_off_cut_short(installed, owner):
    machine = recovering(installed)
    assert next_run(machine) == 0
    found, cleared = logged(machine)
    assert "that a run cut short left" in found
    assert f"The installed updater is {owner['release']}" in cleared
    assert (NEW_FILE.name in cleared) is (installed == OLD)
    (notice,) = notices(machine)
    assert notice == hooks.Notice(
        "interrupted", cleared, "handoff", None, NEWER.tag, False
    )
    # The run's own outcome is its own, and names no cause.
    assert ended(machine.host)["outcome"] == "none"
    assert cause(machine) is None
    asked = [seen for seen in machine.releases.seen if seen[0] == "record"]
    assert asked == ([("record", NEWER.tag)] if installed == OTHER else [])
    # The next run finds nothing left to say.
    machine.product.calls.clear()
    assert next_run(machine) == 0
    assert notices(machine) == [] and len(logged(machine)) == 2


def test_the_verified_release_is_named_when_both_updaters_are_the_same_file():
    # An updater from before #3636 that waited for the locks while another
    # run replaced it hands over under its own old release with the new
    # file's sha256.
    machine = Machine()
    left(machine, NEW, before={"release": TARGET.tag, "sha256": sha(NEW)})
    assert next_run(machine) == 0
    assert state(machine.host)["updater"] == AFTER
    assert "before it took over" in logged(machine)[-1]


def test_a_run_that_clears_one_updates_itself_again_if_it_must():
    machine = updating()
    left(machine)
    with pytest.raises(Execed):
        next_run(machine, target=offering(), now=True, run_id="run-again")
    assert len(told(machine)) == 1
    assert json.loads(machine.host.read(FILES.handoff))["run"] == "run-again"
    assert (machine.host.read(OWN), machine.host.read(PREVIOUS)) == (NEW, OLD)


def test_the_previous_copy_run_by_hand_clears_one_after_the_swap():
    # HT-R-051's updater that cannot start: a person runs the copy.
    machine = Machine()
    left(machine, NEW)
    machine.host.plant(PREVIOUS, OLD, mode=0o755)
    launcher = (*SELF[:-1], str(PREVIOUS))
    by_hand = {"updater": {"release": TARGET.tag}, "launcher": launcher}
    assert next_run(machine, now=True, **by_hand) == 0
    assert state(machine.host)["updater"] == AFTER


def by_the_previous_copy(machine):
    """The previous copy, run by hand with ``--now``."""
    machine.host.plant(PREVIOUS, OLD, mode=0o755)
    launcher = (*SELF[:-1], str(PREVIOUS))
    return next_run(
        machine, now=True, updater={"release": TARGET.tag}, launcher=launcher
    )


def test_a_hand_off_the_previous_copy_began_and_cut_before_its_swap():
    # ``from`` is the updater that ran, so the installed one is neither.
    machine = Machine()
    kept = left(machine, OTHER)
    machine.host.plant(NEW_FILE, NEW, mode=0o755)
    assert by_the_previous_copy(machine) == 1
    said = ended(machine.host)["message"]
    # An installed updater that cannot start cannot install itself.
    assert "refuses or cannot start, run the --install-self of updater" in said
    assert machine.host.read(FILES.handoff) == kept
    # One that does start clears it, and does not say it came later.
    verified(machine)
    assert next_run(machine) == 0
    cleared = logged(machine)[-1]
    assert "the installed updater is another one, now verified" in cleared
    assert "since" not in cleared
    # Its new file waits for the next self-update's sweep.
    assert machine.host.read(NEW_FILE) == NEW


def test_the_copy_named_installs_over_an_updater_that_cannot_start():
    machine = Machine()
    left(machine, OTHER)
    assert by_the_previous_copy(machine) == 1
    verified(machine, NEW)
    machine.host.plant(COPY, NEW, mode=0o755)
    assert install_self(machine) == 0
    assert machine.host.read(OWN) == NEW
    assert machine.host.read(FILES.handoff) is None


def test_a_leftover_that_is_not_the_hand_offs_is_not_removed():
    machine = Machine()
    left(machine)
    beside = OWN.parent
    others = {
        # Another content; a cut-short one; the previous copy's own; one
        # that another account may change; and a name of no atomic write.
        beside / f".{OWN.name}.{'2' * 16}.tmp": (OTHER, 0o755),
        beside / f".{OWN.name}.{'3' * 16}.tmp": (NEW[:-1], 0o755),
        beside / f".{PREVIOUS.name}.{'4' * 16}.tmp": (NEW, 0o755),
        beside / f".{OWN.name}.{'5' * 16}.tmp": (NEW, 0o777),
        beside / "notes": (NEW, 0o755),
    }
    for path, (data, mode) in others.items():
        machine.host.plant(path, data, mode=mode)
    machine.host.plant(NEW_FILE, NEW, mode=0o755)
    assert next_run(machine) == 0
    kept = sorted([OWN.name, *(path.name for path in others)])
    assert sorted(machine.host.names(beside)) == kept


def test_after_the_swap_no_leftover_is_touched():
    machine = Machine()
    left(machine, NEW)
    machine.host.plant(NEW_FILE, NEW, mode=0o755)
    assert next_run(machine) == 0
    assert machine.host.read(NEW_FILE) == NEW


# A record nobody can judge, and the way on that each refusal names.
OWN_WAY = f"Run the installed updater's own --install-self (sudo {OWN} "
WAIT_WAY = "The next run tries again by itself. If this lasts"
COPY_WAY = "The installed updater's own --install-self would refuse for the same"
ASIDE_WAY = f"move it aside by hand (sudo mv {OWN} /root/{OWN.name}.aside)"
WAYS = (OWN_WAY, WAIT_WAY, COPY_WAY, ASIDE_WAY)
THE_COPY = f"run the --install-self of updater {NEWER.tag}, copied out of its"


def ways(machine):
    """The ways on that the last run's refusal names."""
    said = ended(machine.host)["message"]
    return [way for way in WAYS if way in said]


def own_install_self(machine):
    """The installed updater's own ``--install-self``."""
    given = {"target": engine.Wanted(None), "kind": engine.INSTALL}
    return next_run(machine, **given)


def another_file(machine):
    """The installed updater's release names another file."""
    verified(machine, b"PK the release's own")


def no_updater_named(machine):
    """Its release's record names no updater."""
    machine.releases.records[NEWER.tag] = offering(named=False).record


def not_verified(machine):
    """Its release's record cannot be verified."""
    machine.releases.refuse["record"] = "not attested"


def no_tools(machine):
    """The tools that verify cannot be made ready."""
    machine.releases.refuse["begin"] = "no cosign"


@pytest.mark.parametrize(
    ("trouble", "why", "way"),
    [
        (another_file, "whose verified release record does not name it.", COPY_WAY),
        (no_updater_named, "whose verified release record does not name it.", COPY_WAY),
        (not_verified, "which cannot be verified now.", WAIT_WAY),
        (no_tools, "which cannot be verified now.", WAIT_WAY),
    ],
)
def test_an_updater_not_proved_refuses_until_install_self(trouble, why, way):
    machine = Machine()
    kept = left(machine, OTHER)
    machine.host.plant(NEW_FILE, NEW, mode=0o755)
    trouble(machine)
    before = machine.host.read(FILES.state)
    for sent in (1, 0):
        machine.product.calls.clear()
        assert next_run(machine, timing=TimerRun()) == 1
        # Notified once while it repeats, the site's own hooks unasked.
        assert machine.product.names() == ["notify"] * sent
        assert cause(machine) == "handoff"
        # Nothing changed.
        assert machine.host.read(FILES.handoff) == kept
        assert machine.host.read(FILES.state) == before
        assert machine.host.read(OWN) == OTHER
        assert machine.host.read(NEW_FILE) == NEW
    said = ended(machine.host)["message"]
    for named in (TARGET.tag, NEWER.tag, sha(OTHER), why, THE_COPY):
        assert named in said
    assert ways(machine) == [way]
    # The installed updater's own refuses too, as the message has it.
    assert own_install_self(machine) == 1
    # Its release's record, verified now, names another file: no plain run
    # clears the record, and the way on is that file, from the copy.
    machine.releases.refuse.clear()
    verified(machine, NEW)
    assert next_run(machine) == 1 and own_install_self(machine) == 1
    assert machine.host.read(FILES.handoff) == kept
    machine.host.plant(COPY, NEW, mode=0o755)
    assert install_self(machine) == 0
    assert machine.host.read(OWN) == NEW
    assert machine.host.read(FILES.handoff) is None
    assert next_run(machine) == 0


@pytest.mark.parametrize("trouble", [not_verified, no_tools])
def test_an_updater_that_can_be_verified_again_clears_it_by_itself(trouble):
    machine = Machine()
    left(machine, OTHER)
    verified(machine)
    trouble(machine)
    assert next_run(machine) == 1
    machine.releases.refuse.clear()
    assert next_run(machine) == 0
    assert machine.host.read(FILES.handoff) is None


def test_a_copy_that_runs_proves_nothing_of_the_installed_one():
    machine = Machine()
    kept = left(machine, OTHER)
    machine.host.plant(COPY, OTHER, mode=0o755)
    verified(machine)
    launcher = (*SELF[:-1], str(COPY))
    assert next_run(machine, now=True, launcher=launcher) == 1
    said = ended(machine.host)["message"]
    assert f"this run was started from another, {COPY}" in said
    assert machine.host.read(FILES.handoff) == kept
    assert machine.releases.seen == []
    assert ways(machine) == [OWN_WAY] and THE_COPY in said
    assert own_install_self(machine) == 0
    assert machine.host.read(FILES.handoff) is None


def test_an_installed_updater_that_others_may_change_is_not_judged():
    machine = Machine()
    kept = left(machine)
    machine.host.plant(OWN, OLD, mode=0o777)
    assert next_run(machine) == 1
    said = ended(machine.host)["message"]
    assert "cannot be read: " in said
    assert machine.host.read(FILES.handoff) == kept
    assert ways(machine) == [ASIDE_WAY] and THE_COPY in said
    # The copy refuses too while that file is there, so it goes first.
    verified(machine, NEW)
    machine.host.plant(COPY, NEW, mode=0o755)
    assert install_self(machine) == 1
    assert "cannot be read" in ended(machine.host)["message"]
    machine.host.durable().remove(OWN)
    assert install_self(machine) == 0
    assert machine.host.read(OWN) == NEW
    assert machine.host.read(FILES.handoff) is None


def test_a_record_that_cannot_be_read_goes_by_the_installed_updaters_own():
    machine = Machine()
    left(machine, NEW)
    machine.host.plant(FILES.handoff, b"{}\n")
    assert next_run(machine) == 1
    assert ways(machine) == [OWN_WAY]
    assert "of the newest release's updater" in ended(machine.host)["message"]
    verified(machine, NEW)
    assert own_install_self(machine) == 0
    assert machine.host.read(FILES.handoff) is None


# Steps that fail, the log and the notice.


@pytest.mark.parametrize("path", [FILES.state, FILES.handoff, NEW_FILE])
def test_a_step_that_fails_refuses_and_the_next_run_makes_it_again(path):
    def changed(op):
        """Whether an operation puts the file in place or removes it."""
        name = "fs_rename" if path == FILES.state else "fs_unlink"
        return op[0] == name and str(op[-1]) == str(path)

    whole = recovering(OLD)
    first = len(whole.host.operations)
    next_run(whole)
    (index,) = [n for n, op in enumerate(whole.host.operations[first:]) if changed(op)]
    machine = recovering(OLD)
    failed = OSError(errno.EIO, os.strerror(errno.EIO))
    machine.host.failures[len(machine.host.operations) + index] = failed
    assert next_run(machine) == 1
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("refused", "handoff")
    assert end["message"].endswith(
        "This run stopped nothing, and the next one tries again."
    )
    assert cause(machine) == "handoff: failed unexpectedly"
    assert machine.host.read(FILES.handoff) is not None
    machine.product.calls.clear()
    assert next_run(machine) == 0
    assert machine.host.read(FILES.handoff) is None and len(told(machine)) == 1


def test_a_notice_that_fails_is_logged_and_the_run_goes_on():
    machine = recovering(OLD)
    machine.product.raises["notify"] = engine.HookFailed("no mail")
    assert next_run(machine) == 0
    said = [each["message"] for each in events(machine.host)]
    assert "Nobody is known to have been told: notify: no mail." in said
    assert machine.host.read(FILES.handoff) is None


def test_a_notice_that_cannot_be_stopped_ends_the_run():
    # It may still act, so nothing else runs beside it (R-PROC-19).
    machine = recovering(OLD)
    machine.product.raises["notify"] = Unfinished("a call is still running")
    assert next_run(machine) == 2
    assert "running_release" not in machine.product.names()


# The runs that find it: the timer's, by its policy, and a person's.


# A policy file that cannot be used, with no good copy of it.
DAMAGED = {"damaged": True}


def timed_machine(installed=OLD, **policy):
    """The timer's world, with ``policy``'s fields (or ``DAMAGED``) and a
    record left."""
    damaged = policy == DAMAGED
    machine = timer_machine(b"{" if damaged else content(**policy))
    left(machine, installed)
    if installed == OLD:
        machine.host.plant(NEW_FILE, NEW, mode=0o755)
    return machine


OFF = [{"install": False}, {"campaign_hold": True}, {"check": False}, DAMAGED]


@pytest.mark.parametrize("policy", OFF)
@pytest.mark.parametrize("installed", [OLD, NEW, OTHER])
def test_a_run_that_only_checks_reports_it_and_leaves_it(policy, installed):
    machine = timed_machine(installed, **policy)
    kept = machine.host.read(FILES.handoff)
    before = machine.host.read(FILES.state)
    names = machine.host.names(OWN.parent)
    code = timed(machine, f"{DAY}T02:30-05:00")
    # It checks as it would without the record, and installs nothing.
    checks = policy != {"check": False}
    assert (code, resolved(machine)) == ((75, 1) if checks else (0, 0))
    (said,) = logged(machine)
    assert "that a run cut short left" in said and "leaves the record" in said
    assert machine.host.read(FILES.handoff) == kept
    assert machine.host.read(FILES.state) == before
    assert machine.host.names(OWN.parent) == names
    assert notices(machine) == []
    assert not [seen for seen in machine.releases.seen if seen[0] == "record"]


def test_a_later_step_of_a_run_that_leaves_it_is_not_blamed_on_the_hand_off(
    monkeypatch,
):
    def broken(self, run):
        raise KeyError("x")

    machine = timed_machine(install=False)
    monkeypatch.setattr(Timing, "timed", broken)
    assert timed(machine, f"{DAY}T02:30-05:00") == 1
    assert ended(machine.host)["step"] == "records"
    assert cause(machine) == "records: failed unexpectedly"


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("handoff", None),
        ("handoff: failed unexpectedly", None),
        ("handoff: damaged", None),
        # That no record is there is this one's trouble.
        ("handoff: missing", "handoff: missing"),
        ("prune: refused", "prune: refused"),
    ],
)
@pytest.mark.parametrize("there", [False, True])
def test_a_refusal_told_of_a_hand_off_is_over_once_its_record_is_gone(
    before, after, there
):
    # Whichever run removed it: here an earlier one, which handed over
    # itself and so wrote no status file. This one checks nothing.
    machine = timed_machine(check=False)
    timed(machine, f"{DAY}T12:00-05:00")
    machine.host.plant(PLACE.path, content())
    noted = status(machine.host)
    noted |= {"notified": {"cause": before, "release": None}}
    noted |= {"last_check": {"time": f"{DAY}T17:00:00Z", "result": "refused"}}
    statefiles.write_status(machine.host.durable(), FILES, noted)
    if there:
        # A run that sends no notice, refused by the record, keeps it.
        machine.host.plant(FILES.handoff, b"{}\n")
        given = {"target": engine.Wanted(None), "kind": engine.RECORD, "now": True}
        assert next_run(machine, **given) == 1
        assert cause(machine) == before
        return
    machine.host.durable().remove(FILES.handoff)
    assert timed(machine, f"{DAY}T12:15-05:00") == 0
    assert cause(machine) == after


def test_a_run_by_hand_clears_it_whatever_the_policy_holds():
    machine = timed_machine(install=False)
    machine.product.returns["preflight"] = ["not now"]
    timed(machine, f"{DAY}T02:30-05:00", timer=False)
    assert machine.host.read(FILES.handoff) is None and len(told(machine)) == 1


def test_the_timer_clears_it_outside_its_window_and_a_later_one_is_told():
    # As a change cut short is settled at any firing (HT-R-046). The
    # refusal told before is over with it, though that firing checks
    # nothing: the next one is a new trouble.
    machine = timed_machine()
    machine.host.plant(FILES.handoff, b"{}\n")
    noon = f"{DAY}T12:00-05:00"
    assert timed(machine, noon) == 1
    assert cause(machine) == "handoff"
    left(machine)
    machine.product.calls.clear()
    assert timed(machine, f"{DAY}T12:15-05:00") == 0
    assert machine.host.read(FILES.handoff) is None and len(told(machine)) == 1
    assert resolved(machine) == 0 and cause(machine) is None
    machine.host.plant(FILES.handoff, b"{}\n")
    machine.product.calls.clear()
    assert timed(machine, f"{DAY}T12:30-05:00") == 1
    assert len(notices(machine)) == 1


def test_a_damaged_record_refuses_a_run_that_only_checks_too():
    machine = timed_machine(install=False)
    machine.host.plant(FILES.handoff, b"{}\n")
    assert timed(machine, f"{DAY}T02:30-05:00") == 1
    assert cause(machine) == "handoff"
    assert machine.host.read(FILES.handoff) == b"{}\n"


@pytest.mark.parametrize("installed", [OLD, NEW])
def test_an_earlier_failed_change_stays_as_it_was(installed):
    machine = Machine()
    failed_change(machine)
    left(machine, installed)
    kept = machine.host.read(FILES.changing)
    # The timer's run clears the hand-off, and is held as before.
    assert next_run(machine, timing=TimerRun()) == 1
    assert machine.host.read(FILES.handoff) is None and len(told(machine)) == 1
    assert machine.host.read(FILES.changing) == kept
    assert status(machine.host)["held_for_person"] is True
    assert "--resume" in ended(machine.host)["message"]


def test_a_resume_clears_it_and_goes_on_with_the_failed_change():
    machine = Machine()
    failed_change(machine)
    left(machine)
    code = next_run(machine, target=engine.Wanted(None), kind=engine.RESUME, now=True)
    assert code == 0
    assert len(told(machine)) == 1
    assert record(machine.host) is None
    assert state(machine.host)["release"] == TARGET.tag
    assert state(machine.host)["updater"] == BEFORE


def test_record_running_clears_it_and_tells_nobody():
    # HT-R-033: it sends no notice; the person who ran it reads it.
    machine = Machine()
    left(machine, NEW)
    code = next_run(machine, target=engine.Wanted(None), kind=engine.RECORD, now=True)
    assert code == 0
    assert notices(machine) == [] and len(logged(machine)) == 2
    assert machine.host.read(FILES.handoff) is None
    assert state(machine.host)["updater"] == AFTER
    assert state(machine.host)["release"] == RUNNING.tag


def test_a_state_json_that_cannot_be_read_leaves_the_record():
    machine = Machine()
    kept = left(machine)
    machine.host.plant(FILES.state, b"{")
    assert next_run(machine) == 1
    assert cause(machine) == "state.json: damaged"
    assert machine.host.read(FILES.handoff) == kept


def test_clearing_flushes_the_updaters_directory_even_with_nothing_to_remove():
    # A kill between the swap's rename and its flush: the rename must
    # outlive a power cut once no record says it happened.
    machine = Machine()
    machine.host.plant(OWN, NEW, mode=0o755)
    first = len(machine.host.operations)
    assert selfupdate.clear(machine.host.durable(), OWN, None) == []
    assert machine.host.operation_names()[first:] == ["fs_flush"]


def test_the_policy_place_is_the_timers():
    # ``timed`` reads the policy where ``timed_machine`` plants it.
    assert timed_machine().host.read(PLACE.path) == content()
