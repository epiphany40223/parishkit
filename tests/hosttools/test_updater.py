"""The shared updater's entry point, over the fake host (tier L).

``updater.main`` owns the update tool's one argument grammar: ``-h`` or
``--help`` alone (the usage on standard output, status 0), a product's
mode alone (``Parts.modes``, run over entry's machine), an update run's
``--now`` and ``--to TAG``, and ``--timer`` alone, the timer's run.
Anything else, nothing at all included, is a usage mistake (status 64,
``EX_USAGE``), said on standard error with the usage, before anything
is touched. An update run goes through the engine over the machine
``entry`` builds, under a fresh run ID, its target resolved inside the
run. Its holder mode proves the deployment
lock at the holder's first descriptor and the server-wide lock at the
next, both exclusive, before the module's own checks of the call. The
real machine, the real locks and a killed engine are tier P's
(``tests/sync/host/process/test_engine.py``).
"""

import errno
import io
import json
import os
import re
from dataclasses import dataclass, field

import pytest

from parishkit.hosttools import engine, locks, policy, statefiles, updater
from parishkit.hosttools.layout import SERVER_LOCK
from parishkit.hosttools.supervise import Supervisor

from .fakehost import PID
from .fakeproduct import (
    FILES,
    LAUNCHER,
    RUNNING,
    TARGET,
    UPDATER,
    Machine,
    holds_only,
)
from .neutral import EXAMPLE
from .test_engine import HANDED, START_TIME, Handed, offering
from .test_supervise import Fake


def parts(machine, modes=None, where=None, **held):
    """The fake product's update tool's parts, its module's held calls
    as ``held`` gives them, and its update policy's file ``where``."""
    return updater.Parts(
        machine.product.module(**held),
        machine.releases,
        UPDATER,
        lambda call: None,
        modes or {},
        policy=where,
    )


@pytest.fixture
def machine(monkeypatch):
    """A fake host with the product installed, and the entry point's
    first act and real machine replaced by it."""
    found = Machine()
    built = []

    def machine_of(check, held):
        built.append((check, held))
        return found.host, Supervisor(found.fake, None, held=held)

    monkeypatch.setattr(updater.entry, "start", lambda: built.append("start"))
    monkeypatch.setattr(updater.entry, "machine", machine_of)
    found.built = built
    return found


CHECK = {"--check": updater.Mode(lambda host, supervisor: 0, "say what it would do")}


@pytest.mark.parametrize(
    ("arguments", "found"),
    [
        (["--timer"], (None, False, None)),
        (["--now"], (None, True, None)),
        (["--now", "--to", "example-v1.1.0"], (None, True, "example-v1.1.0")),
        (["--to", "example-v1.1.0", "--now"], (None, True, "example-v1.1.0")),
        # #3591: the engine reads it from the run's arguments.
        (["--now", "--despite-schema"], (None, True, None)),
        (["--despite-schema", "--to", "x", "--now"], (None, True, "x")),
        (["--check"], ("--check", False, None)),
        # #3577's runs: a resume takes --to and --now; --record-running
        # is given alone.
        (["--resume"], ("--resume", False, None)),
        (["--now", "--resume"], ("--resume", True, None)),
        (["--resume", "--to", "example-v1.2.0"], ("--resume", False, "example-v1.2.0")),
        (["--record-running"], ("--record-running", False, None)),
        # #3584's way out by hand, given alone.
        (["--install-self"], ("--install-self", False, None)),
        # All three together: --to needs a person's run, either kind.
        (
            ["--now", "--resume", "--to", "example-v1.2.0"],
            ("--resume", True, "example-v1.2.0"),
        ),
    ],
)
def test_an_update_runs_arguments_are_its_options(arguments, found):
    assert updater.options(arguments, CHECK) == found


@pytest.mark.parametrize(
    "arguments",
    [
        ["--now", "--now"],
        # #3591: for a new update by a person alone, never the timer's.
        ["--despite-schema"],
        ["--timer", "--despite-schema"],
        ["--despite-schema", "--timer"],
        ["--resume", "--despite-schema"],
        ["--now", "--resume", "--despite-schema"],
        ["--record-running", "--despite-schema"],
        ["--despite-schema", "--to", "x"],
        ["--now", "--despite-schema", "--despite-schema"],
        ["--to"],
        ["--to", ""],
        ["--to", "a", "--to", "b"],
        ["-x"],
        # Review A6: an option after --to is no tag.
        ["--to", "--now"],
        ["--to", "-h"],
        # A mode is given alone.
        ["--check", "--now"],
        ["--now", "--check"],
        ["--check", "--check"],
        # #3574: nothing at all is no timer run; --timer is given alone,
        # and only a run by hand is to a named release.
        [],
        ["--to", "example-v1.1.0"],
        ["--timer", "--now"],
        ["--now", "--timer"],
        ["--timer", "--timer"],
        ["--timer", "--to", "example-v1.1.0"],
        ["--resume", "--resume"],
        ["--resume", "--check"],
        ["--record-running", "--now"],
        ["--resume", "--record-running"],
        ["--record-running", "--to", "example-v1.2.0"],
        ["--record-running", "--record-running"],
        ["--install-self", "--now"],
        ["--install-self", "--to", "example-v1.2.0"],
        ["--resume", "--install-self"],
        ["--install-self", "--timer"],
        # The timer's run is never one of a person's, in either order.
        ["--timer", "--resume"],
        ["--resume", "--timer"],
        ["--resume", "--to", "example-v1.1.0", "--timer"],
        ["--timer", "--record-running"],
        ["--record-running", "--timer"],
        ["--timer", "--check"],
        ["--check", "--timer"],
    ],
)
def test_any_other_arguments_are_refused(arguments):
    with pytest.raises(ValueError):
        updater.options(arguments, CHECK)


@pytest.mark.parametrize(
    "option",
    [
        *("--now", "--to", "--timer", "--help", "-h", "hold", "check"),
        *("--resume", "--record-running", "--install-self", "--despite-schema"),
    ],
)
def test_a_mode_cannot_take_the_update_runs_own_options(machine, option):
    mode = updater.Mode(lambda host, supervisor: 0, "x")
    with pytest.raises(ValueError):
        parts(machine, {option: mode})


@pytest.mark.parametrize(
    "arguments", [["--later"], ["--to", "--now"], ["-h", "-h"], [], ["--timer"]]
)
def test_a_usage_mistake_is_said_with_the_usage_and_touches_nothing(
    machine, capsys, arguments
):
    # Review B3: EX_USAGE, which no outcome of a run gives, so a caller
    # never mistakes a misspelt option for a run that failed.
    assert updater.main(parts(machine, CHECK), arguments, LAUNCHER) == 64
    said = capsys.readouterr()
    assert said.out == ""
    assert said.err.startswith("parishkit-example-update: ")
    usage = "usage: parishkit-example-update --now [--to TAG] [--despite-schema]\n"
    assert usage in said.err
    assert machine.built == ["start"]
    assert machine.host.read(EXAMPLE.log) is None
    assert machine.host.read(FILES.status) is None


@pytest.mark.parametrize("option", ["-h", "--help"])
def test_help_is_said_on_standard_output_and_touches_nothing(machine, capsys, option):
    assert updater.main(parts(machine, CHECK), [option], LAUNCHER) == 0
    said = capsys.readouterr()
    assert said.err == ""
    assert said.out == (
        "usage: parishkit-example-update --now [--to TAG] [--despite-schema]\n"
        "       parishkit-example-update --resume [--to TAG]\n"
        "       parishkit-example-update --record-running\n"
        "       parishkit-example-update --install-self\n"
        "       parishkit-example-update --check\n"
        "       parishkit-example-update -h | --help\n"
        "The timer runs parishkit-example-update --timer: an update when the "
        "update policy says, put off at once if another install or update is "
        "changing this server.\n"
        "  --now             a run by hand: wait briefly for another install or "
        "update, then refuse\n"
        "  --to TAG          update to the release TAG, not the eligible one\n"
        "  --despite-schema  with --now, for this run alone, update although the "
        "database differs from what the release that runs says it should be; each "
        "difference is still named\n"
        "  --resume          by hand, go on with a change marked failed, to its "
        "target or with --to to that or a newer release, running its change "
        "again; without --to, only its last checks if nothing else is left of it\n"
        "  --record-running  by hand, record the release that runs, and remove a "
        "failed change's record once the site serves as it\n"
        "  --install-self    by hand, from a copy taken out of a verified release "
        "image, install that copy as this server's updater, with its units\n"
        "  --check           say what it would do\n"
        "  -h, --help        show this help\n"
        f"(parishkit-example-update {UPDATER['release']})\n"
    )
    assert machine.built == ["start"]
    assert machine.host.read(EXAMPLE.log) is None


def test_a_products_mode_runs_over_entrys_machine(machine):
    given = []

    def check(host, supervisor):
        given.append((host, supervisor))
        return 3

    modes = {"--check": updater.Mode(check, "check")}
    assert updater.main(parts(machine, modes), ["--check"], LAUNCHER) == 3
    ((host, supervisor),) = given
    assert host is machine.host and isinstance(supervisor, Supervisor)
    assert machine.built[1][1] == EXAMPLE.held_programs
    assert machine.releases.seen == []


def test_a_modes_own_check_of_every_call_is_its_alone(machine):
    # Another mode, and an update run, keep the tool's.
    def own(call):
        """A mode's own check."""

    def act(host, supervisor):
        return 0

    modes = {"--x": updater.Mode(act, "", own), "--y": updater.Mode(act, "")}
    tool = parts(machine, modes)
    for arguments in (["--x"], ["--y"], ["--now"]):
        updater.main(tool, arguments, LAUNCHER)
    checks = [built[0] for built in machine.built if built != "start"]
    assert checks == [own, tool.check, tool.check]


def test_the_usages_options_line_up_under_the_longest(machine):
    modes = {"--much-much-longer": updater.Mode(None, "a mode")}
    lines = updater.usage(parts(machine, modes)).splitlines()
    assert "  --much-much-longer  a mode" in lines
    assert "  -h, --help          show this help" in lines


def test_the_target_is_resolved_inside_the_run_and_its_refusal_logged(machine):
    # Reviews A5 and B4: a target that cannot be named is the run's own
    # refusal, under the locks, logged and in the status file.
    arguments = ["--now", "--to", "example-v9.9.9"]
    status = updater.main(parts(machine), arguments, LAUNCHER)
    assert status == 1
    lines = [json.loads(line) for line in machine.host.read(EXAMPLE.log).splitlines()]
    (end,) = [line for line in lines if line["event"] == "end"]
    assert end["message"] == "The target cannot be named: no release example-v9.9.9."
    found = json.loads(machine.host.read(FILES.status))
    assert found["waiting"]["release"] == "example-v9.9.9"


def test_an_update_run_goes_through_the_engine_under_a_fresh_run_id(machine):
    status = updater.main(parts(machine), ["--now"], LAUNCHER)
    assert status == 0
    check, held = machine.built[1]
    assert held == EXAMPLE.held_programs
    lines = [json.loads(line) for line in machine.host.read(EXAMPLE.log).splitlines()]
    run_ids = {line["run"] for line in lines}
    assert len(run_ids) == 1 and re.fullmatch("[0-9a-f]{16}", run_ids.pop())
    assert json.loads(machine.host.read(FILES.state))["release"] == TARGET.tag
    assert ("resolve", None, RUNNING.tag) in machine.releases.seen


def test_an_update_to_the_running_release_does_nothing(machine):
    assert updater.main(parts(machine), ["--now", "--to", RUNNING.tag], LAUNCHER) == 0
    assert machine.product.names() == ["running_release"]


def test_a_timer_run_put_off_at_the_server_lock_fetches_nothing(machine):
    # The timer's run: put off at once (75) while another run holds the
    # server-wide lock, having read no policy and resolved nothing.
    store = machine.host.durable()
    held = store.open_lock(SERVER_LOCK)
    store.lock(held, True)
    try:
        tool = parts(machine, where=policy.place("example"))
        assert updater.main(tool, ["--timer"], LAUNCHER) == 75
    finally:
        store.release_lock(held)
    assert machine.releases.seen == []
    assert machine.product.names() == []


@dataclass
class Holding(Fake):
    """The supervisor's fake, with the descriptors a holder inherited:
    each ``(fstat, its flocks)``; any other is closed."""

    inherited: dict = field(default_factory=dict)

    def inherited_lock(self, fd):
        if fd not in self.inherited:
            raise OSError(errno.EBADF, os.strerror(errno.EBADF))
        return self.inherited[fd]


def holding(machine, *paths, kind="exclusive"):
    """A holder's fake with ``paths``' locks at its descriptors from 3."""
    store = machine.host.durable()
    for path in (EXAMPLE.locks.deployment, EXAMPLE.locks.intent, SERVER_LOCK):
        store.close(store.open_lock(path))
    fake = Holding()
    for fd, path in enumerate(paths, start=3):
        fake.inherited[fd] = (store.lstat(path), frozenset({kind}))
    return fake, store


def held(machine, fake, store, **settings):
    """Run the update tool's holder mode for one call; return its status
    and what it said on standard error."""
    errors = io.StringIO()
    hold = updater.holder_mode(parts(machine, **settings))
    arguments = [locks.HOLD, "a step", "5.0", "1.0", "/usr/bin/true"]

    def unopened():
        raise AssertionError("the stream at REPORT was opened")

    status = hold(arguments, fake, store, {}, unopened, errors=errors)
    return status, errors.getvalue()


@pytest.mark.parametrize(
    ("paths", "why"),
    [
        ((), "descriptor 3 is not an open lock"),
        ((EXAMPLE.locks.deployment,), "descriptor 4 is not an open lock"),
        ((SERVER_LOCK, EXAMPLE.locks.deployment), "descriptor 3 is not"),
        ((EXAMPLE.locks.deployment, EXAMPLE.locks.intent), "descriptor 4 is not"),
    ],
)
def test_a_holder_without_the_updates_two_locks_runs_nothing(machine, paths, why):
    fake, store = holding(machine, *paths)
    status, said = held(machine, fake, store)
    assert status == updater.USAGE_STATUS
    assert said.startswith("parishkit-example-update hold is for its own use")
    assert why in said and said.endswith(". Nothing was run.\n")


def test_a_holder_with_both_locks_runs_only_a_call_the_module_holds(machine):
    # Review B5: what the holder accepts is the module's own declaration,
    # the one the engine checks each held call against.
    fake, store = holding(machine, EXAMPLE.locks.deployment, SERVER_LOCK)
    status, said = held(machine, fake, store, programs=(), holds=None)
    assert status == updater.USAGE_STATUS
    assert "refuses: /usr/bin/true is not a program it holds. Nothing" in said
    status, said = held(machine, fake, store, programs=("/bin/sh",))
    assert status == updater.USAGE_STATUS
    assert "/usr/bin/true is not /bin/sh" in said
    status, said = held(
        machine,
        fake,
        store,
        programs=("/usr/bin/true",),
        holds=holds_only(("/usr/bin/true", "--other")),
    )
    assert "refuses: true  is not a call the flow holds" in said


def test_a_holder_with_a_shared_server_wide_lock_runs_nothing(machine):
    fake, store = holding(machine, EXAMPLE.locks.deployment, SERVER_LOCK)
    found, _ = fake.inherited[4]
    fake.inherited[4] = (found, frozenset({"shared"}))
    _, said = held(machine, fake, store)
    assert f"descriptor 4 does not hold {SERVER_LOCK} (exclusive)" in said


def test_the_status_file_names_the_run_the_entry_point_started(machine):
    updater.main(parts(machine), ["--now"], LAUNCHER)
    status = statefiles.carried(machine.host.durable(), FILES)
    assert status["last_update"]["to"] == TARGET.tag


def test_a_wanted_target_reaches_the_engine_unresolved(machine, monkeypatch):
    given = []
    monkeypatch.setattr(engine.Update, "perform", lambda run, *a: given.append(a))
    updater.main(parts(machine), ["--now", "--to", TARGET.tag], LAUNCHER)
    assert given == [(engine.Wanted(TARGET.tag), None)]


@pytest.mark.parametrize(
    ("arguments", "where", "timer"),
    [
        (["--timer"], policy.place("example"), True),
        (["--now"], policy.place("example"), False),
        (["--now"], None, None),
        # A resume is a person's run, with --now or without it; recording
        # the running release installs nothing, so it reads no policy.
        (["--resume"], policy.place("example"), False),
        (["--resume", "--now"], policy.place("example"), False),
        (["--resume"], None, None),
        (["--record-running"], policy.place("example"), None),
    ],
)
def test_a_run_reads_the_policy_its_parts_name(
    machine, monkeypatch, arguments, where, timer
):
    # #3574: the timer's run and --now each get the product's policy file,
    # the one deciding and the other saying what it skips; a product with
    # no policy gives none (and has no timer's run, above).
    given = []
    monkeypatch.setattr(engine.Update, "perform", lambda run, *a: given.append(run))
    updater.main(parts(machine, where=where), arguments, LAUNCHER)
    (run,) = given
    if timer is None:
        assert run.timing is None
    else:
        found = (run.timing.where, run.timing.timer, run.now)
        assert found == (where, timer, not timer)
        named = "--resume" if "--resume" in arguments else "--now"
        assert timer or run.timing.by_hand == named


# The hand-off's form (HT-R-050, #3584): ``handoff RUN_ID --locks S,I,D``,
# the run an updater handed over by exec.


def handed(machine, **changes):
    """A hand-off record for the run ``run-h`` (with ``changes``), as the
    updater before wrote it, and the descriptors it passed on, each
    holding its lock, in the supervisor's fake."""
    store = machine.host.durable()
    fake = Handed()
    paths = (SERVER_LOCK, EXAMPLE.locks.intent, EXAMPLE.locks.deployment)
    for path in paths:
        store.write(path, b"", mode=0o600)
    for fd, path in zip(HANDED, paths, strict=True):
        fake.inherited[fd] = (store.lstat(path), frozenset({"exclusive"}))
    fields = {"run": "run-h", "time": "2026-12-19T03:00:00Z"}
    fields["options"] = {"arguments": ["--now"]}
    fields |= {"target": {"release": TARGET.tag, "sha256": "d" * 64}}
    fields |= {"from": {"release": RUNNING.tag, "sha256": "e" * 64}, "to": UPDATER}
    fields |= {"pid": PID, "start_time": START_TIME, "locks": list(HANDED)}
    statefiles.write_handoff(store, FILES, fields | changes)
    machine.fake = fake


def test_a_handed_over_run_goes_on_under_its_own_run_id(machine):
    handed(machine)
    status = updater.main(
        parts(machine), ["handoff", "run-h", "--locks", "3,4,5"], LAUNCHER
    )
    assert status == 0
    lines = [json.loads(line) for line in machine.host.read(EXAMPLE.log).splitlines()]
    assert {line["run"] for line in lines} == {"run-h"}
    assert json.loads(machine.host.read(FILES.state))["release"] == TARGET.tag
    assert machine.host.read(FILES.handoff) is None


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        ["run-h"],
        ["run-h", "--locks"],
        ["", "--locks", "3,4,5"],
        ["run-h", "--lock", "3,4,5"],
        ["run-h", "--locks", "3,4"],
        ["run-h", "--locks", "3,4,5", "--now"],
    ],
)
def test_a_hand_off_in_another_form_runs_nothing(machine, capsys, arguments):
    handed(machine)
    status = updater.main(parts(machine), ["handoff", *arguments], LAUNCHER)
    assert status == 64
    said = capsys.readouterr().err
    assert said.startswith("parishkit-example-update handoff is for an updater's own")
    assert said.endswith("Nothing was run.\n")
    assert machine.built == ["start"]
    assert machine.host.read(EXAMPLE.log) is None


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"arguments": "--now"},
        {"arguments": [1]},
        {"arguments": ["-x"]},
        {"arguments": {"--now": True}},
        # Only an update or a resume hands over: a mode given alone would
        # skip the check that the record names this run (review A, P3-6).
        {"arguments": ["--install-self"]},
        {"arguments": ["--record-running"]},
    ],
)
def test_a_hand_off_record_that_names_no_run_refuses_with_nothing_changed(
    machine, capsys, options
):
    handed(machine, options=options)
    before = machine.host.read(FILES.handoff)
    status = updater.main(
        parts(machine), ["handoff", "run-h", "--locks", "3,4,5"], LAUNCHER
    )
    assert status == 1
    assert "the hand-off record cannot be used" in capsys.readouterr().err
    assert machine.host.read(FILES.handoff) == before
    assert machine.host.read(EXAMPLE.log) is None


def test_install_self_reads_no_policy_and_sends_no_notice(machine):
    # Its updater's release record names no updater: refused, unnotified.
    where = policy.place("example")
    machine.releases.records[UPDATER["release"]] = offering(release=TARGET).record
    status = updater.main(parts(machine, where=where), ["--install-self"], LAUNCHER)
    assert status == 1
    lines = [json.loads(line) for line in machine.host.read(EXAMPLE.log).splitlines()]
    assert (
        "is not the one example-v1.1.0's verified release record"
        in lines[-1]["message"]
    )
    assert "notify" not in machine.product.names()
    assert ("record", UPDATER["release"]) in machine.releases.seen
