"""The shared updater's engine, driven by a fake product (tier L).

``engine.Update`` runs the stages of the host-tooling spec's "A run" and
calls the product's hooks (HT-R-034, HT-R-035): for each hook, a fake
that refuses, fails, overruns its limit or is left out gives the outcome
its row names; a module with a defect is refused before any lock is
taken (HT-R-039); two engines at once (the second deferred or refused at
the server-wide lock, HT-R-018); an engine killed at each stage, and cut
off at every filesystem operation, leaves the ``changing`` record
(HT-R-046) and ``state.json`` as the next run must find them, and that
run refuses exactly when a record is there; a failure while finishing,
undoing or reporting still reports, never rolls back a healthy release,
and holds the site when it must; a hand-off's locks and record are
checked before the run goes on (HT-R-050, HT-R-051); the update log is
JSON lines, one per step, rotated under the locks with no line lost
(HT-R-030), and the status file is written
whole with its ``format`` (HT-R-031). The real locks, and a real engine
killed, are tier P's (``tests/sync/host/process/test_engine.py``).
"""

import errno
import json
import os
from dataclasses import dataclass, field
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import engine, flow, handoff, hooks, statefiles
from parishkit.hosttools.layout import SERVER_LOCK
from parishkit.hosttools.supervise import Call, Interrupted, Unfinished

from .fakefs import BLOCK, PowerCut
from .fakehost import PID
from .fakeproduct import (
    DIGEST,
    FILES,
    LIMITS,
    RUNNING,
    TARGET,
    UPDATER,
    Machine,
    holds_only,
    installed,
)
from .neutral import EXAMPLE
from .test_supervise import Fake

# The hooks a whole run calls, in order: prune and the disk check before
# the images are pulled (HT-R-020).
WHOLE = [
    *("running_release", "preflight", "prune", "disk_needs", "images"),
    *("schema_read", "link_needs", "busy", "barrier_on", "busy", "quiesce"),
    *("backup", "change", "schema_read", "start", "health", "resume"),
    "notify",
]


class Killed(BaseException):
    """A kill: nothing the engine does catches it."""


def events(host):
    """The update log's events, each a JSON line's fields."""
    return [json.loads(line) for line in host.read(EXAMPLE.log).splitlines()]


def ended(host):
    """The last run's end event."""
    return [event for event in events(host) if event["event"] == "end"][-1]


def state(host):
    """``state.json`` as the running system sees it."""
    return json.loads(host.read(FILES.state))


def record(host):
    """The ``changing`` record, or None."""
    data = host.read(FILES.changing)
    return None if data is None else json.loads(data)


def status(host):
    """The status file."""
    return json.loads(host.read(FILES.status))


def notices(machine):
    """The notices ``notify`` was given."""
    return [call[1] for call in machine.product.calls if call[0] == "notify"]


def test_a_whole_run_goes_through_every_stage_and_records_the_release():
    machine = Machine()
    run, code = machine.update()
    assert code == 0
    assert machine.product.names() == WHOLE
    # HT-R-019: the release, version and image fields from the verified
    # record, in Sync's names, every other field kept.
    assert state(machine.host) == {
        "release": TARGET.tag,
        "version": TARGET.version,
        "example_image": TARGET.image,
        "proxy_image": TARGET.paired["proxy_image"],
        "extra": 1,
    }
    assert record(machine.host) is None
    assert ended(machine.host)["outcome"] == "done"
    found = status(machine.host)
    assert found["format"] == statefiles.STATUS_FORMAT
    assert found["running"] == TARGET.tag and found["updater"] == UPDATER
    assert found["last_update"]["outcome"] == "done" and found["waiting"] is None
    assert (found["last_update"]["from"], found["last_update"]["to"]) == (
        RUNNING.tag,
        TARGET.tag,
    )
    assert machine.host.stat(FILES.status)[1] == 0o644
    # The schema is compared with the running release's, then the target's.
    assert machine.releases.seen[1:] == [
        ("fetch", TARGET, [TARGET.image]),
        ("check_schema", RUNNING, "fingerprint"),
        ("check_schema", TARGET, "fingerprint"),
    ]
    (notice,) = notices(machine)
    assert (notice.outcome, notice.running, notice.target) == (
        "done",
        RUNNING.tag,
        TARGET.tag,
    )
    assert notice.held_for_person is False


def test_each_hook_is_given_the_inputs_its_row_names():
    machine = Machine()
    machine.product.raises["health"] = engine.HookFailed("down")
    machine.update()
    calls = {call[0]: call[1:] for call in machine.product.calls}
    assert calls["images"] == calls["preflight"] == (TARGET,)
    assert calls["prune"] == (RUNNING, TARGET)
    assert calls["disk_needs"] == calls["link_needs"] == (TARGET,)
    # backup's copy goes to change, and change's report to rollback.
    assert calls["change"] == (TARGET, "the copy")
    failure, report = calls["rollback"]
    assert report == "the report"
    assert (failure.step, failure.outcome) == ("health", "failed")
    assert "health: down." in failure.message
    context = machine.product.contexts["change"]
    assert (context.running, context.target) == (RUNNING, TARGET)
    assert context.running.record == "record 1"


def test_a_hook_cannot_change_the_engines_records_through_its_context():
    machine = Machine()

    def meddle(context):
        context.state["release"] = "x"
        context.record["failed"] = True

    machine.product.during["backup"] = meddle
    _, code = machine.update()
    assert code == 0
    assert state(machine.host)["release"] == TARGET.tag


def test_a_run_to_the_running_release_does_nothing():
    machine = Machine()
    _, code = machine.update(target=RUNNING)
    assert code == 0
    assert machine.product.names() == ["running_release"]
    assert ended(machine.host)["outcome"] == "none"
    assert status(machine.host)["last_check"]["result"] == "none"
    assert "last_update" not in status(machine.host)
    assert notices(machine) == []


def test_every_log_line_is_one_json_event_naming_the_run_and_each_step():
    machine = Machine()
    machine.update(run_id="run-x")
    found = events(machine.host)
    for event in found:
        assert list(event)[:8] == [
            *("time", "product", "run", "event", "step", "outcome", "from", "to")
        ]
        assert list(event)[-1] == "message"
        assert (event["product"], event["run"]) == ("example", "run-x")
    steps = [event["step"] for event in found if event["event"] == "step"]
    assert steps == machine.product.names()
    checks = [event["step"] for event in found if event["event"] == "check"]
    assert checks == [
        *("records", "running_release", "disk_needs", "images"),
        *("schema_read", "schema_read"),
    ]
    assert (ended(machine.host)["from"], ended(machine.host)["to"]) == (
        RUNNING.tag,
        TARGET.tag,
    )


def earlier(number):
    """The update log's ``number``th earlier file."""
    return EXAMPLE.log.with_name(f"{EXAMPLE.log.name}.{number}")


def full_log(machine, monkeypatch):
    """A host whose update log is past a small cap, with the oldest file
    the engine keeps beside it."""
    monkeypatch.setattr(flow, "LOG_CAP", 11)
    machine.host.plant_dir(EXAMPLE.log.parent, mode=0o700)
    machine.host.plant(EXAMPLE.log, b'{"old": 1}\n')
    machine.host.plant(earlier(flow.LOG_KEPT - 1), b"next oldest\n")
    machine.host.plant(earlier(flow.LOG_KEPT), b"oldest\n")


def test_a_full_update_log_is_rotated_under_the_locks_losing_no_line(monkeypatch):
    # HT-R-030: once the run holds the locks, a log past its cap becomes
    # NAME.1, the oldest kept file replaced; this run's lines before the
    # rotation stay with the earlier file, the rest go to the new one.
    machine = Machine()
    full_log(machine, monkeypatch)
    _, code = machine.update()
    assert code == 0
    first = machine.host.read(earlier(1)).splitlines()
    assert first[0] == b'{"old": 1}'
    assert [json.loads(line)["event"] for line in first[1:]] == ["start"]
    after = events(machine.host)
    assert after[0]["event"] == "rotate"
    assert ended(machine.host)["outcome"] == "done"
    assert machine.host.read(earlier(flow.LOG_KEPT)) == b"next oldest\n"
    names = machine.host.operation_names()
    assert names.index("fs_flock") < names.index("fs_rename_at")
    assert machine.host.stat(EXAMPLE.log) == ("file", 0o600, 0, 0)


def test_a_rotation_that_fails_is_logged_and_the_run_goes_on(monkeypatch):
    machine = Machine()
    full_log(machine, monkeypatch)

    def rename(at, old, new):
        raise OSError(errno.EIO, "Input/output error")

    machine.host.fs_rename_at = rename
    _, code = machine.update()
    assert code == 0
    found = events(machine.host)
    (said,) = [event for event in found if event.get("event") == "rotate"]
    assert said["message"] == "The update log was not rotated: Input/output error."
    (end,) = [event for event in found if event.get("event") == "end"]
    assert end["outcome"] == "done"


def test_a_wanted_target_is_resolved_under_the_locks_after_the_records():
    # Reviews A5 and B4: the target is resolved inside the run, once it
    # holds the locks and has identified the running release, which
    # resolve is given.
    machine = Machine()
    _, code = machine.update(target=engine.Wanted())
    assert code == 0
    assert machine.releases.seen[:2] == [
        ("identify", DIGEST),
        ("resolve", None, RUNNING.tag),
    ]
    found = events(machine.host)
    assert found[0]["message"] == "Update run run-1 begins."
    assert found[0]["to"] is None
    (said,) = [event for event in found if event.get("step") == "resolve"]
    assert said["message"] == f"The target is {TARGET.tag}."
    assert ended(machine.host)["to"] == TARGET.tag
    assert state(machine.host)["release"] == TARGET.tag


def test_a_run_put_off_at_the_server_lock_resolves_nothing():
    machine = Machine()
    seconds = []

    def second(context):
        other = Machine(machine.host)
        seconds.append((other, other.update(target=engine.Wanted())[1]))

    machine.product.during["backup"] = second
    machine.update()
    ((other, code),) = seconds
    assert code == 75
    assert other.releases.seen == []


def test_a_held_site_is_refused_before_anything_is_resolved():
    # "A run", stage 1: a failed changing record ends the run before the
    # target is resolved.
    machine = Machine()
    machine.product.raises["change"] = engine.HookFailed("broken")
    machine.update(without=("rollback",))
    assert record(machine.host) is not None
    again = Machine(machine.host)
    _, code = again.update(target=engine.Wanted())
    assert code == 1
    assert not [seen for seen in again.releases.seen if seen[0] == "resolve"]
    assert status(machine.host)["waiting"]["release"] is None


def test_a_target_that_cannot_be_named_refuses_the_run_logged():
    machine = Machine()
    _, code = machine.update(target=engine.Wanted("example-v9.9.9"))
    assert code == 1
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("refused", "resolve")
    assert end["message"] == "The target cannot be named: no release example-v9.9.9."
    assert status(machine.host)["waiting"]["release"] == "example-v9.9.9"
    assert state(machine.host)["release"] == RUNNING.tag


def test_a_resolution_past_its_limit_refuses_the_run():
    machine = Machine()
    resolve = machine.releases.resolve

    def slow(tag, running):
        machine.fake.clock += hooks.SHORT + 1
        return resolve(tag, running)

    machine.releases.resolve = slow
    _, code = machine.update(target=engine.Wanted())
    assert code == 1
    found = events(machine.host)
    (limit,) = [event for event in found if event["event"] == "limit"]
    assert (limit["step"], limit["limit"]) == ("resolve", hooks.SHORT)
    assert ended(machine.host)["step"] == "resolve"
    assert machine.product.names() == ["running_release"]


def test_a_run_refused_at_the_server_lock_never_rotates(monkeypatch):
    machine = Machine()
    full_log(machine, monkeypatch)
    seconds = []
    machine.product.during["backup"] = lambda context: seconds.append(
        Machine(machine.host).update()
    )
    machine.update()
    (_, second_code), *_ = seconds
    assert second_code == 75
    # One rotation alone, the first run's.
    assert machine.host.operation_names().count("fs_rename_at") == flow.LOG_KEPT


def test_a_log_another_run_rotated_since_this_one_opened_it_is_not_rotated_again(
    monkeypatch,
):
    # Review A1: another run rotates the log after this one opened it and
    # before this one holds the locks. This run switches to the new log,
    # renaming nothing, so the oldest kept file stays.
    machine = Machine()
    full_log(machine, monkeypatch)
    real = engine.Update.take_locks

    def take_locks(run, given):
        store = machine.host.durable()
        other = store.open_log(EXAMPLE.log, EXAMPLE.product, EXAMPLE.log_label)
        fresh, _ = store.rotate_log(
            other, EXAMPLE.log, EXAMPLE.product, EXAMPLE.log_label, 11, flow.LOG_KEPT
        )
        fresh('{"other": 1}\n')
        other.close()
        fresh.close()
        real(run, given)

    monkeypatch.setattr(engine.Update, "take_locks", take_locks)
    _, code = machine.update()
    assert code == 0
    assert machine.host.operation_names().count("fs_rename_at") == flow.LOG_KEPT
    assert machine.host.read(earlier(flow.LOG_KEPT)) == b"next oldest\n"
    first = machine.host.read(earlier(1)).splitlines()
    assert first[0] == b'{"old": 1}'
    assert [json.loads(line)["event"] for line in first[1:]] == ["start"]
    after = events(machine.host)
    assert after[0] == {"other": 1}
    assert after[1]["event"] == "rotate"
    assert after[1]["message"] == (
        "The update log was rotated by another run since this one opened it: "
        "this run's earlier lines are in an earlier file, and it writes on to "
        f"{EXAMPLE.log}."
    )
    assert after[-1]["event"] == "step" and after[-1]["step"] == "notify"
    (end,) = [event for event in after[1:] if event["event"] == "end"]
    assert end["outcome"] == "done"


def test_a_rotation_whose_new_log_cannot_be_opened_says_where_the_run_writes(
    monkeypatch,
):
    # Review A2: the log moved to NAME.1, but no new log could be opened:
    # the run says so, and writes on to NAME.1, where its end event is.
    machine = Machine()
    full_log(machine, monkeypatch)
    real_append, real_rename = machine.host.fs_append_at, machine.host.fs_rename_at
    renamed = []

    def rename(at, old, new):
        renamed.append(old)
        real_rename(at, old, new)

    def append_at(at, name, mode, uid, gid):
        if renamed:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_append(at, name, mode, uid, gid)

    machine.host.fs_rename_at = rename
    machine.host.fs_append_at = append_at
    _, code = machine.update()
    assert code == 0
    assert machine.host.read(EXAMPLE.log) is None
    lines = machine.host.read(earlier(1)).splitlines()[1:]
    found = [json.loads(line) for line in lines]
    (end,) = [event for event in found if event["event"] == "end"]
    assert end["outcome"] == "done"
    (said,) = [event for event in found if event["event"] == "rotate"]
    assert said["message"] == (
        f"The update log was rotated to {EXAMPLE.log}.1, but a new one could not "
        f"be opened at {EXAMPLE.log} (No space left on device): this run writes "
        f"on to {EXAMPLE.log}.1."
    )


# Each hook's failure: (hook, outcome, exit status, what runs after it).
FAILURES = [
    ("running_release", "refused", 1, []),
    ("preflight", "refused", 1, []),
    ("prune", "refused", 1, []),
    ("disk_needs", "refused", 1, []),
    ("images", "refused", 1, []),
    ("link_needs", "refused", 1, []),
    ("barrier_on", "deferred", 75, ["barrier_off", "notify"]),
    ("quiesce", "abandoned", 1, ["barrier_off", "notify"]),
    ("backup", "abandoned", 1, ["barrier_off", "notify"]),
    ("change", "failed", 2, ["rollback", "barrier_off", "notify"]),
    ("start", "failed", 2, ["rollback", "barrier_off", "notify"]),
    ("health", "failed", 2, ["rollback", "barrier_off", "notify"]),
    ("resume", "failed", 2, ["rollback", "barrier_off", "notify"]),
]


def check_failure(machine, code, hook, outcome, status_code, after):
    """Check a run that ended with ``hook``'s failure."""
    assert code == status_code
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == (outcome, hook)
    names = machine.product.names()
    assert names[names.index(hook) + 1 :] == after
    assert record(machine.host) is None
    assert state(machine.host)["release"] == RUNNING.tag
    marked = state(machine.host).get("failed")
    if outcome == "failed":
        assert marked["release"] == TARGET.tag and marked["step"] == hook
        assert marked["outcome"] == "rolled back"
    else:
        assert marked is None
        assert status(machine.host)["waiting"]["release"] == TARGET.tag


@pytest.mark.parametrize(("hook", "outcome", "code", "after"), FAILURES)
def test_a_hook_that_fails_gives_its_rows_outcome(hook, outcome, code, after):
    machine = Machine()
    machine.product.raises[hook] = engine.HookFailed("it could not")
    _, status_code = machine.update()
    check_failure(machine, status_code, hook, outcome, code, after)
    assert f"{hook}: it could not." in ended(machine.host)["message"]


@pytest.mark.parametrize(("hook", "outcome", "code", "after"), FAILURES)
def test_a_hook_that_overruns_its_limit_gives_its_rows_outcome(
    hook, outcome, code, after
):
    machine = Machine()
    limit = LIMITS.get(hook, hooks.SHORT)
    machine.product.takes[hook] = limit + 1
    _, status_code = machine.update()
    check_failure(machine, status_code, hook, outcome, code, after)
    (over,) = [event for event in events(machine.host) if event["event"] == "limit"]
    assert (over["step"], over["limit"], over["elapsed"]) == (hook, limit, limit + 1)


@pytest.mark.parametrize(
    ("hook", "answer", "outcome"),
    [
        ("preflight", ["no off-site copy"], "refused"),
        ("preflight", None, "refused"),
        ("health", ["the sign-in page fails"], "failed"),
        ("health", "fine", "failed"),
    ],
)
def test_a_check_hooks_reasons_or_no_answer_end_the_run(hook, answer, outcome):
    machine = Machine()
    machine.product.returns[hook] = answer
    machine.update()
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == (outcome, hook)
    why = "no answer" if not isinstance(answer, list) else answer[0]
    assert why in end["message"]


def test_a_schema_that_cannot_be_read_after_the_change_is_a_failure():
    # schema_read's row: refused before the barrier, failed after change.
    machine = Machine()

    def after_change(context):
        if context.record is not None and context.record["stage"] == "change":
            raise engine.HookFailed("the database is down")

    machine.product.during["schema_read"] = after_change
    _, code = machine.update()
    assert code == 2
    assert ended(machine.host)["outcome"] == "failed"
    assert state(machine.host)["failed"]["step"] == "schema_read"
    assert machine.product.names()[-3:] == ["rollback", "barrier_off", "notify"]


def test_a_notice_that_cannot_be_sent_is_logged_and_changes_nothing():
    machine = Machine()
    machine.product.raises["notify"] = engine.HookFailed("no mail")
    _, code = machine.update()
    assert code == 0
    assert state(machine.host)["release"] == TARGET.tag
    (unsent,) = [event for event in events(machine.host) if event["event"] == "notify"]
    assert "notify: no mail." in unsent["message"]


def test_an_unexpected_error_in_a_hook_is_its_failure():
    machine = Machine()
    machine.product.raises["preflight"] = KeyError("x")
    _, code = machine.update()
    assert code == 1
    assert "preflight: failed unexpectedly" in ended(machine.host)["message"]


@pytest.mark.parametrize(
    ("answer", "why"), [(None, "no answer"), (["a backup runs"], "a backup runs")]
)
def test_a_busy_site_defers_before_the_barrier(answer, why):
    machine = Machine()
    machine.product.returns["busy"] = answer
    _, code = machine.update()
    assert code == 75
    assert machine.product.names()[-2:] == ["link_needs", "busy"]
    assert ended(machine.host)["outcome"] == "deferred"
    assert why in ended(machine.host)["message"]
    assert record(machine.host) is None


def test_a_site_busy_behind_the_barrier_takes_it_down_and_defers():
    machine = Machine()

    def busy_once_up(context):
        if context.record is not None:
            machine.product.returns["busy"] = ["a sign-in"]

    machine.product.during["busy"] = busy_once_up
    _, code = machine.update()
    assert code == 75
    assert machine.product.names()[-4:] == [
        "barrier_on",
        "busy",
        "barrier_off",
        "notify",
    ]
    assert ended(machine.host)["outcome"] == "deferred"
    assert record(machine.host) is None


def test_a_barrier_that_will_not_come_down_is_left_for_a_person():
    machine = Machine()
    machine.product.raises["quiesce"] = engine.HookFailed("stuck")
    machine.product.raises["barrier_off"] = engine.HookFailed("no")
    _, code = machine.update()
    assert code == 2
    left = record(machine.host)
    assert left["failed"] is True and left["stage"] == "barrier"
    assert state(machine.host)["failed"]["outcome"] == "left for a person"
    assert status(machine.host)["held_for_person"] is True
    assert notices(machine)[-1].held_for_person is True


@pytest.mark.parametrize("rollback", ["fails", "missing"])
def test_a_change_that_cannot_be_rolled_back_is_left_for_a_person(rollback):
    machine = Machine()
    machine.product.raises["change"] = engine.HookFailed("half done")
    if rollback == "fails":
        machine.product.raises["rollback"] = engine.HookFailed("no copy")
    without = ("rollback",) if rollback == "missing" else ()
    _, code = machine.update(without=without)
    assert code == 2
    left = record(machine.host)
    assert (left["stage"], left["migrations"], left["failed"]) == (
        "change",
        "partial",
        True,
    )
    assert "barrier_off" not in machine.product.names()
    assert state(machine.host)["release"] == RUNNING.tag
    assert state(machine.host)["failed"]["outcome"] == "left for a person"
    assert "held for a person" in ended(machine.host)["message"]


@pytest.mark.parametrize(
    "hook", [name for name, row in hooks.HOOKS.items() if row.optional]
)
def test_a_hook_that_may_be_empty_may_be_left_out(hook):
    machine = Machine()
    _, code = machine.update(without=(hook,))
    assert code == 0
    assert hook not in machine.product.names()
    assert state(machine.host)["release"] == TARGET.tag


@pytest.mark.parametrize(
    "hook", [name for name, row in hooks.HOOKS.items() if not row.optional]
)
def test_a_required_hook_left_out_is_refused_before_any_lock(hook):
    machine = Machine()
    _, code = machine.update(without=(hook,))
    assert code == 1
    assert machine.product.names() == []
    assert f"the required hook {hook} is missing" in ended(machine.host)["message"]
    assert machine.host.names("/run") == []
    assert machine.host.read(FILES.status) is None


def module_with(without=(), extra=None, limits=None, covers=None, **held):
    """The fake module with hooks ``without`` left out, ``extra`` hooks
    added, ``limits`` changed (a value of None removes one), ``covers``
    and ``held``, its held calls' ``programs`` and ``holds``."""
    module = Machine().product.module(without=without)
    given = {**module.hooks, **(extra or {})}
    changed = {**LIMITS, **(limits or {})}
    changed = {name: limit for name, limit in changed.items() if limit is not None}
    return hooks.Module(
        "example", EXAMPLE, FILES, given, "example_image", changed, covers or {}, **held
    )


TOGETHER = "its held calls' programs and check are not given together"


@pytest.mark.parametrize(
    ("module", "found"),
    [
        (module_with(("busy",)), ["the required hook busy is missing"]),
        (module_with(limits={"barrier_on": None}), ["barrier_on declares no limit"]),
        (
            module_with(limits={"change": 0}),
            ["change's limit is not a number of seconds"],
        ),
        (
            module_with(limits={"prune": True}),
            ["prune's limit is not a number of seconds"],
        ),
        (
            module_with(limits={"resume": float("nan")}),
            ["resume's limit is not a number of seconds"],
        ),
        (
            module_with(limits={"busy": 99999}),
            ["busy changes nothing, so it takes the short limit"],
        ),
        (module_with(limits={"nohook": 5}), ["a limit names nohook, which is no hook"]),
        # A misspelt optional hook would pass as left out.
        (module_with(extra={"quiese": len}), ["quiese is no hook"]),
        (module_with(extra={"start": "x"}), ["start is not a function"]),
        (module_with(covers={"change": ["change"]}), ["change covers itself"]),
        (
            module_with(("backup",), covers={"bigchange": ["backup"]}),
            [
                "bigchange may cover no other stage",
                "its coarse hook bigchange is missing",
            ],
        ),
        (
            module_with(("notify",), covers={"change": ["notify"]}),
            ["change may not cover notify"],
        ),
        (
            module_with(("barrier_off",), covers={"change": ["barrier_off"]}),
            ["change may not cover barrier_off"],
        ),
        (
            module_with(covers={"change": ["health"]}),
            ["health is both given and covered"],
        ),
        (
            module_with(("health",), covers={"change": ["health", "health"]}),
            ["a coarse hook covers a stage twice"],
        ),
        (
            module_with(covers={"change": ["nothing"]}),
            ["nothing is covered but is no hook"],
        ),
        # What the hooks run held is one declaration with what the holder
        # accepts (review B5): programs and their check come together.
        (module_with(programs=("/usr/bin/true",)), [TOGETHER]),
        (module_with(holds=holds_only(("/usr/bin/true",))), [TOGETHER]),
        (
            module_with(programs=("/usr/bin/true",), holds="x"),
            ["its check of held calls is not a function"],
        ),
        (
            module_with(programs=("true",), holds=holds_only(("true",))),
            ["its held program true is not an absolute path"],
        ),
    ],
)
def test_the_contract_check_names_every_defect(module, found):
    assert hooks.defects(module) == found


def test_the_contract_check_passes_a_whole_module_and_p11s_coarse_change():
    assert hooks.defects(module_with()) == []
    covered = ("quiesce", "backup", "start", "health", "resume")
    coarse = module_with(covered, covers={"change": covered})
    assert hooks.defects(coarse) == []


def test_a_coarse_hook_runs_in_place_of_the_stages_it_covers():
    machine = Machine()
    covers = {"change": ("quiesce", "backup", "health")}
    _, code = machine.update(without=covers["change"], covers=covers)
    assert code == 0
    names = machine.product.names()
    assert not {"quiesce", "backup", "health"} & set(names)
    assert state(machine.host)["release"] == TARGET.tag


def test_a_coarse_change_that_undid_itself_ends_abandoned():
    # HT-R-047: a coarse change covering the backup that ends abandoned
    # gives the abandonment's row: barrier_off, no failed mark.
    machine = Machine()
    covers = {"change": ("quiesce", "backup")}
    machine.product.raises["change"] = engine.HookFailed(
        "no backup", outcome=hooks.ABANDONED
    )
    _, code = machine.update(without=covers["change"], covers=covers)
    assert code == 1
    assert ended(machine.host)["outcome"] == "abandoned"
    assert machine.product.names()[-2:] == ["barrier_off", "notify"]
    assert record(machine.host) is None
    assert "failed" not in state(machine.host)


def test_a_change_that_covers_nothing_before_it_cannot_say_abandoned():
    machine = Machine()
    machine.product.raises["change"] = engine.HookFailed(
        "half done", outcome=hooks.ABANDONED
    )
    _, code = machine.update()
    assert code == 2
    assert ended(machine.host)["outcome"] == "failed"
    assert "rollback" in machine.product.names()


def test_a_timer_run_defers_while_another_run_changes_the_server():
    machine = Machine()
    seconds = []

    def another(context):
        other = Machine(machine.host)
        seconds.append(other.update())
        seconds.append(other)

    machine.product.during["backup"] = another
    _, code = machine.update()
    assert code == 0
    (_, second_code), other = seconds
    assert second_code == 75 and other.product.names() == []
    second_end = [e for e in events(machine.host) if e["event"] == "end"][0]
    assert second_end["outcome"] == "deferred"
    assert str(SERVER_LOCK) in second_end["message"]
    # HT-R-033: a scripted rollback or a restore holds this lock too.
    assert "update or recovery tool is changing" in second_end["message"]


def test_a_hand_run_waits_briefly_for_the_server_then_refuses():
    machine = Machine()
    seconds = []

    def another(context):
        other = Machine(machine.host)
        start = other.fake.clock
        seconds.append(other.update(now=True))
        seconds.append(other.fake.clock - start)

    machine.product.during["backup"] = another
    machine.update()
    (_, second_code), waited = seconds
    assert second_code == 1
    assert waited == pytest.approx(engine.SERVER_WAIT, abs=1)


def test_a_run_that_finds_an_unfinished_change_refuses_holds_and_says_so_once():
    machine = Machine()
    machine.product.raises["change"] = engine.HookFailed("half done")
    machine.update(without=("rollback",))
    before = record(machine.host)
    for _ in range(2):
        machine.product.calls.clear()
        _, code = machine.update()
        assert code == 1
        # The failed run notified; the held refusals after it do not.
        assert machine.product.names() == []
    assert record(machine.host) == before
    assert status(machine.host)["held_for_person"] is True
    assert "held for a person" in ended(machine.host)["message"]


def test_a_damaged_changing_record_holds_the_site_too():
    machine = Machine()
    machine.host.plant(FILES.changing, b"{")
    _, code = machine.update()
    assert code == 1
    assert status(machine.host)["held_for_person"] is True
    assert "cannot be used" in ended(machine.host)["message"]
    (notice,) = notices(machine)
    assert notice.held_for_person is True


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda host: host.fs_unlink(FILES.state), "is missing"),
        (lambda host: host.plant(FILES.state, b"{"), "cannot be used"),
        (
            lambda host: statefiles.write_state(
                host.durable(), FILES, {"release": "example-v0.9.0"}
            ),
            "update --record-running",
        ),
        (lambda host: host.plant(FILES.handoff, b"{}\n"), "unfinished hand-off"),
    ],
)
def test_state_that_does_not_match_is_refused_with_nothing_changed(change, why):
    machine = Machine()
    change(machine.host)
    before = machine.host.read(FILES.state)
    _, code = machine.update()
    assert code == 1
    assert "barrier_on" not in machine.product.names()
    assert why in ended(machine.host)["message"]
    assert machine.host.read(FILES.state) == before


def test_the_disk_is_asked_at_a_directory_of_the_products_own_account():
    machine = Machine()
    data = PurePosixPath("/srv/data")
    machine.host.plant_dir(data, mode=0o700, uid=10001, gid=10001)
    machine.product.returns["disk_needs"] = {data: BLOCK}
    _, code = machine.update()
    assert code == 0


def test_too_little_disk_is_refused_before_any_pull_and_notified_once():
    machine = Machine()
    srv = PurePosixPath("/srv")
    machine.host.mount(srv, BLOCK)
    machine.host.plant_dir(srv / "images")
    machine.product.returns["disk_needs"] = {srv: BLOCK, srv / "images": BLOCK}
    _, code = machine.update()
    assert code == 1
    said = ended(machine.host)["message"]
    assert f"Not enough disk space: /srv needs {2 * BLOCK} bytes, and {BLOCK} " in said
    assert "images" not in machine.product.names()
    assert not [seen for seen in machine.releases.seen if seen[0] == "fetch"]
    (notice,) = notices(machine)
    assert notice.outcome == "refused"
    assert status(machine.host)["notified"] == {"cause": "disk", "release": TARGET.tag}
    # The same refusal again is not notified again.
    machine.product.calls.clear()
    machine.update()
    assert notices(machine) == []


def test_releases_make_ready_after_the_records_and_clean_up_under_the_locks():
    machine = Machine()
    machine.update()
    assert machine.releases.ready == [("begin", "records", 3), ("end", "notify", 3)]


@pytest.mark.parametrize("left", ["changing", "state"])
def test_a_run_refused_by_its_records_makes_nothing_ready(left):
    machine = Machine()
    if left == "changing":
        machine.host.plant(FILES.changing, b"{}")
    else:
        machine.host.durable().remove(FILES.state)
    assert machine.update()[1] == 1
    assert machine.releases.ready == []


def test_releases_that_cannot_make_ready_refuse_and_are_still_cleaned_up():
    machine = Machine()
    machine.releases.refuse["begin"] = "no cosign"
    assert machine.update()[1] == 1
    assert ended(machine.host)["message"] == "The updater's own tools: no cosign."
    assert machine.product.names() == []
    assert [act[0] for act in machine.releases.ready] == ["begin", "end"]


def test_a_check_that_compared_nothing_is_logged_in_its_own_words():
    machine = Machine()
    machine.releases.check_schema = lambda *_: "not compared"
    machine.update()
    said = [e["message"] for e in events(machine.host) if e["event"] == "check"]
    words = [text for text in said if "fingerprint" in text]
    assert len(words) == 2 and all(t.endswith(": not compared.") for t in words)


def test_a_hook_says_a_message_as_an_event_of_its_step():
    machine = Machine()
    machine.product.during["change"] = lambda context: context.note("Half-way.")
    machine.update()
    (note,) = [e for e in events(machine.host) if e["event"] == "note"]
    assert (note["step"], note["message"]) == ("change", "Half-way.")


def test_releases_calls_are_held_to_what_the_module_holds():
    machine = Machine()
    call = Call("another", ("/usr/bin/false",), 5, 1)
    machine.releases.fetch = lambda *_: machine.releases.run.held_call(call)
    assert machine.update()[1] == 1
    assert "as no call example's holder accepts" in ended(machine.host)["message"]
    assert machine.host.calls == []


@pytest.mark.parametrize(
    ("which", "notified"),
    [("identify", False), ("fetch", False), ("check_schema", True)],
)
def test_a_release_that_cannot_be_checked_is_refused(which, notified):
    machine = Machine()
    machine.releases.refuse[which] = "not verified"
    _, code = machine.update()
    assert code == 1
    assert "barrier_on" not in machine.product.names()
    assert "not verified" in ended(machine.host)["message"]
    assert bool(notices(machine)) == notified


def test_a_state_json_naming_another_release_is_notified():
    machine = Machine()
    statefiles.write_state(machine.host.durable(), FILES, {"release": "example-v0.9.0"})
    machine.update()
    (notice,) = notices(machine)
    assert "example-v0.9.0" in notice.message
    assert status(machine.host)["notified"]["cause"] == "backstop"


def test_the_status_file_is_written_whole_each_run():
    machine = Machine()
    machine.product.raises["health"] = engine.HookFailed("no answer")
    machine.update()
    store = machine.host.durable()
    old = statefiles.read_status(store, FILES)
    assert old["last_update"]["outcome"] == "failed"
    statefiles.write_status(store, FILES, {**old, "stale": True})
    # The last update is carried over by a run that made none: refused before
    # the barrier, or deferred or abandoned behind it, the release unchanged.
    for hook, result in (
        ("preflight", "refused"),
        ("barrier_on", "deferred"),
        ("backup", "abandoned"),
    ):
        machine.product.raises = {hook: engine.HookFailed("not now")}
        machine.update()
        found = status(machine.host)
        assert "stale" not in found
        assert found["last_update"] == old["last_update"]
        assert found["last_check"]["result"] == result


def test_a_newer_updaters_status_fields_are_not_carried_over():
    machine = Machine()
    newer = {"format": 2, "last_update": {"outcome": "x"}, "selfupdate": "failed"}
    machine.host.plant(FILES.status, json.dumps(newer).encode() + b"\n")
    machine.update(target=RUNNING)
    found = status(machine.host)
    assert found["format"] == 1
    assert "selfupdate" not in found and "last_update" not in found


def test_the_status_file_is_readable_by_the_products_group_when_named():
    machine = Machine()
    machine.update(gid=33)
    assert machine.host.stat(FILES.status)[1:] == (0o640, 0, 33)
    assert machine.host.stat(FILES.status_dir)[1:] == (0o750, 0, 33)


def test_the_status_files_directory_is_made_once_and_never_replaced():
    """A portal's mount holds the directory it started with (HT-R-031): one
    that is there, as a product's own setup made it, stays as it is."""
    machine = Machine()
    machine.update(target=RUNNING)
    made = machine.host.stat(FILES.status_dir)
    assert made[1:] == (0o755, 0, 0)
    machine.update()
    assert machine.host.stat(FILES.status_dir) == made
    machine = Machine()
    machine.host.plant_dir(FILES.status_dir, mode=0o700, gid=33)
    made = machine.host.stat(FILES.status_dir)
    machine.update(gid=33)
    assert machine.host.stat(FILES.status_dir) == made
    assert status(machine.host)["last_update"]["outcome"] == "done"


def test_a_hook_reports_its_progress_into_the_record():
    machine = Machine()
    seen = {}
    machine.product.during["change"] = lambda c: c.report(migrations="finished")
    machine.product.during["start"] = lambda c: seen.update(c.record)
    machine.update()
    assert seen["migrations"] == "finished"


def test_a_hook_may_report_only_its_fields():
    machine = Machine()
    machine.product.during["change"] = lambda c: c.report(stage="barrier")
    _, code = machine.update()
    assert code == 2
    assert "change: failed unexpectedly" in ended(machine.host)["message"]


def test_a_hooks_calls_are_held_within_what_is_left_of_its_limit(monkeypatch):
    machine = Machine()
    held = []

    def calls(context):
        machine.fake.clock += 590
        context.run(Call("a step", ("/usr/bin/true",), limit=3600, grace=5))

    machine.product.during["backup"] = calls
    monkeypatch.setattr(engine.Update, "held_run", lambda run, call: held.append(call))
    machine.update()
    (call,) = held
    assert call.limit == pytest.approx(10)


def test_a_hooks_holder_keeps_the_deployment_and_server_wide_locks(monkeypatch):
    # HT-R-018 (Proposed): a killed run's holder keeps the server-wide
    # lock with the deployment lock, so no other product's run starts
    # while its call may act; the intent lock it never keeps.
    machine = Machine()
    kept = []
    machine.product.during["backup"] = lambda context: context.run(
        Call("a step", ("/usr/bin/true",), limit=60, grace=5)
    )

    def held_run(run, call):
        kept.append([lock.path for lock in run.holder_keeps()])

    monkeypatch.setattr(engine.Update, "held_run", held_run)
    machine.update()
    assert kept == [[EXAMPLE.locks.deployment, SERVER_LOCK]]


@pytest.mark.parametrize(
    "argv", [("/usr/bin/false",), ("/usr/bin/true", "--more"), ("true",)]
)
def test_a_hooks_held_call_its_holder_would_refuse_fails_before_it_runs(
    monkeypatch, argv
):
    # Review B5: the engine asks the module's own check of its held calls
    # (hooks.accepts, what the update tool's holder mode accepts) before
    # each call, so a hook whose call the holder would refuse fails here,
    # in tier L, with nothing started.
    machine = Machine()
    held = []
    machine.product.during["backup"] = lambda context: context.run(
        Call("a step", argv, limit=60, grace=5)
    )
    monkeypatch.setattr(engine.Update, "held_run", lambda run, call: held.append(call))
    _, code = machine.update()
    assert held == []
    assert code == 1
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("abandoned", "backup")
    said = f"a step runs {argv[0]} as no call example's holder accepts"
    assert said in end["message"]


# Where a kill at each hook leaves the record: None before the barrier,
# else (stage, migrations, writers stopped).
KILLED = {
    "busy": None,
    "barrier_on": ("barrier", "none", False),
    "quiesce": ("barrier", "none", False),
    "backup": ("backup", "none", True),
    "change": ("change", "partial", True),
    "resume": ("change", "partial", True),
}


@pytest.mark.parametrize(("hook", "left"), KILLED.items())
def test_an_engine_killed_at_each_stage_leaves_the_record_the_next_run_needs(
    hook, left
):
    machine = Machine()

    def kill(context):
        raise Killed

    machine.product.during[hook] = kill
    with pytest.raises(Killed):
        machine.update()
    found = record(machine.host)
    if left is None:
        assert found is None
    else:
        stopped = (found["stage"], found["migrations"], found["writers_stopped"])
        assert stopped == left and found["failed"] is False
        assert (found["from_release"], found["to_release"]) == (RUNNING.tag, TARGET.tag)
        assert (found["from_image"], found["to_image"]) == (RUNNING.image, TARGET.image)
    assert state(machine.host)["release"] == RUNNING.tag
    # The next run goes on when nothing was stopped, and refuses otherwise.
    machine.product.during.clear()
    _, code = machine.update()
    assert code == (0 if left is None else 1)


def test_writers_left_running_by_a_missing_quiesce_are_not_recorded_stopped():
    machine = Machine()

    def kill(context):
        raise Killed

    machine.product.during["backup"] = kill
    with pytest.raises(Killed):
        machine.update(without=("quiesce",))
    assert record(machine.host)["writers_stopped"] is False


def test_an_interrupt_behind_the_barrier_still_reports_the_site_held():
    machine = Machine()
    machine.update(target=RUNNING)

    def interrupt(context):
        raise Interrupted(15)

    machine.product.during["quiesce"] = interrupt
    machine.update()
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("interrupted", "quiesce")
    found = status(machine.host)
    assert found["held_for_person"] is True
    assert found["last_check"]["result"] == "interrupted"
    assert record(machine.host)["stage"] == "barrier"
    assert "barrier_off" not in machine.product.names()
    assert record(machine.host)["failed"] is False
    assert status(machine.host)["running"] == RUNNING.tag
    # The next run refuses in the recovery tools' words (#3550).
    machine.update()
    said = "that did not finish (at barrier) and is not marked failed: the site is "
    assert said in ended(machine.host)["message"]


@pytest.mark.parametrize("hook", ["change", "resume"])
def test_an_interrupt_past_the_point_of_no_return_marks_the_record_failed(hook):
    # #3549: as the next run would (HT-R-046), so that the recovery tools
    # take it now (#3550). What serves is not known: the status file names
    # no release, while state.json keeps the one before.
    machine = Machine()

    def interrupt(context):
        raise Interrupted(15)

    machine.product.during[hook] = interrupt
    machine.update()
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("interrupted", hook)
    assert end["message"].endswith(
        "past the point of no return: the site is held for a person. The "
        "change's record is marked failed."
    )
    assert record(machine.host)["failed"] is True
    found = status(machine.host)
    assert (found["held_for_person"], found["running"]) == (True, None)
    assert state(machine.host)["release"] == RUNNING.tag
    machine.update()
    said = f"to {TARGET.tag} that did not finish (at change) and is marked failed"
    assert said in ended(machine.host)["message"]


@pytest.mark.parametrize(
    ("covers", "failed"), [(("quiesce", "backup"), False), ((), True)]
)
def test_an_interrupt_a_coarse_hook_found_changed_nothing_leaves_it_unmarked(
    covers, failed
):
    # Only a coarse hook covering a stage before the point of no return may
    # say so (HT-R-047), as for its abandonment.
    machine = Machine()

    def unchanged(context):
        raise hooks.Unchanged(2)

    machine.product.during["change"] = unchanged
    machine.update(without=covers, covers={"change": covers} if covers else None)
    assert ended(machine.host)["outcome"] == "interrupted"
    assert record(machine.host)["failed"] is failed
    running = status(machine.host)["running"]
    assert running == (None if failed else RUNNING.tag)
    assert "barrier_off" not in machine.product.names()


@pytest.mark.parametrize(
    ("rolls_back", "running"), [(True, RUNNING.tag), (False, None)]
)
def test_a_failed_change_names_the_running_release_only_once_rolled_back(
    rolls_back, running
):
    machine = Machine()
    machine.product.raises["health"] = engine.HookFailed("down")
    if not rolls_back:
        machine.product.raises["rollback"] = engine.HookFailed("cannot")
    assert machine.update()[1] == 2
    assert status(machine.host)["running"] == running


@pytest.mark.parametrize("hook", ["prune", "backup", "change"])
def test_a_call_that_could_not_be_stopped_ends_the_run_held(hook):
    # R-PROC-19: the call may still act, so no other host-changing hook.
    machine = Machine()
    machine.product.raises[hook] = Unfinished("a step")
    _, code = machine.update()
    assert code == 2
    names = machine.product.names()
    assert names[names.index(hook) + 1 :] == ["notify"]
    assert status(machine.host)["held_for_person"] is True
    found = record(machine.host)
    if hook == "prune":
        assert found is None
    else:
        assert found["failed"] is True
    marked = state(machine.host).get("failed")
    assert (marked is not None) == (hook == "change")


def operation(script, matches, nth=-1):
    """Where, counted from a fresh machine's first, the ``nth`` operation
    ``matches`` accepts comes in a run that ``script`` sets up."""
    machine = Machine()
    script(machine)
    base = len(machine.host.operations)
    machine.update()
    found = [
        index - base
        for index, op in enumerate(machine.host.operations)
        if index >= base and matches(op)
    ]
    return found[nth]


def failing(script, index):
    """A machine set up by ``script`` whose operation ``index`` (counted
    from its first) fails with EIO; and its run's exit status."""
    machine = Machine()
    script(machine)
    error = OSError(errno.EIO, os.strerror(errno.EIO))
    machine.host.failures[len(machine.host.operations) + index] = error
    _, code = machine.update()
    return machine, code


def renamed_onto(path):
    """Whether an operation renames a file onto ``path``."""
    return lambda op: op[0] == "fs_rename" and str(op[-1]) == str(path)


def unlinked(path):
    """Whether an operation unlinks ``path``."""
    return lambda op: op[0] == "fs_unlink" and str(op[1]) == str(path)


def made_beside(path):
    """Whether an operation makes an atomic write's temporary for ``path``."""
    return lambda op: op[0] == "fs_create" and f".{path.name}." in str(op[1])


def nothing(machine):
    """No script: a whole run."""


@pytest.mark.parametrize(
    ("matches", "after", "outcome", "release", "held"),
    [
        # state.json not written: the record kept, marked failed.
        (renamed_onto(FILES.state), 0, "failed", RUNNING, True),
        # written, but its directory not flushed.
        (renamed_onto(FILES.state), 1, "failed", TARGET, True),
        # the record not removed: done, and every run holds until it goes.
        (unlinked(FILES.changing), 0, "done", TARGET, True),
        # removed, but not flushed: done.
        (unlinked(FILES.changing), 1, "done", TARGET, False),
    ],
)
def test_a_failure_after_a_healthy_resume_never_rolls_back(
    matches, after, outcome, release, held
):
    machine, code = failing(nothing, operation(nothing, matches) + after)
    assert code == {"done": 0, "failed": 2}[outcome]
    names = machine.product.names()
    assert names[names.index("resume") + 1 :] == ["notify"]
    assert ended(machine.host)["outcome"] == outcome
    assert ended(machine.host)["step"] == "finish"
    assert state(machine.host)["release"] == release.tag
    assert "failed" not in state(machine.host)
    assert status(machine.host)["held_for_person"] is held
    assert (record(machine.host) is not None) == held
    if outcome == "failed":
        assert record(machine.host)["failed"] is True
    # The next run holds exactly when the record is left.
    machine.product.calls.clear()
    _, next_code = machine.update()
    assert next_code == (1 if held else 0)


def test_a_status_file_that_cannot_be_flushed_still_notifies():
    index = operation(nothing, renamed_onto(FILES.status)) + 1
    machine, code = failing(nothing, index)
    assert code == 0
    assert ended(machine.host)["outcome"] == "done"
    assert any(event["event"] == "status" for event in events(machine.host))
    assert notices(machine)[-1].outcome == "done"


def stuck_barrier(machine):
    """quiesce and then barrier_off fail: the site is left for a person."""
    machine.product.raises["quiesce"] = engine.HookFailed("stuck")
    machine.product.raises["barrier_off"] = engine.HookFailed("no")


def test_a_record_that_cannot_be_marked_failed_still_reports_the_site_held():
    index = operation(stuck_barrier, made_beside(FILES.changing))
    machine, code = failing(stuck_barrier, index)
    assert code == 2
    end = ended(machine.host)
    assert end["outcome"] == "failed" and end["step"] == "quiesce"
    assert "could not be marked failed" in end["message"]
    assert "barrier_off: no." in end["message"]
    assert status(machine.host)["held_for_person"] is True
    assert notices(machine)[-1].held_for_person is True
    assert record(machine.host)["stage"] == "barrier"
    assert state(machine.host)["failed"]["outcome"] == "left for a person"


def busy_behind(machine):
    """Busy once the barrier is up: a deferral."""

    def busy_once_up(context):
        if context.record is not None:
            machine.product.returns["busy"] = ["a sign-in"]

    machine.product.during["busy"] = busy_once_up


def test_a_record_that_cannot_be_removed_after_a_deferral_holds_the_site():
    machine, code = failing(
        busy_behind, operation(busy_behind, unlinked(FILES.changing))
    )
    assert code == 2
    end = ended(machine.host)
    assert end["outcome"] == "failed" and "record failed" in end["message"]
    assert status(machine.host)["held_for_person"] is True
    # A deferral is no failed release (HT-R-032).
    assert "failed" not in state(machine.host)
    assert notices(machine)[-1].held_for_person is True


def test_a_first_record_that_cannot_be_flushed_is_removed_and_refused():
    index = operation(nothing, renamed_onto(FILES.changing), nth=0) + 1
    machine, code = failing(nothing, index)
    assert code == 1
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("refused", "record")
    assert "barrier_on" not in machine.product.names()
    assert record(machine.host) is None
    assert status(machine.host)["held_for_person"] is False
    machine.product.calls.clear()
    _, next_code = machine.update()
    assert next_code == 0


def test_the_updater_writes_only_its_own_files_in_the_state_directory():
    machine = Machine()
    base = len(machine.host.operations)
    stuck_barrier(machine)
    machine.update()
    targets = {
        PurePosixPath(op[-1])
        for op in machine.host.operations[base:]
        if op[0] == "fs_rename" and PurePosixPath(op[-1]).parent == FILES.directory
    }
    assert targets and targets <= set(FILES.written)


# Scripts of each way a run goes, for the power-cut sweep.
SWEPT = {
    "done": nothing,
    "deferred behind the barrier": busy_behind,
    "abandoned": lambda m: m.product.raises.update(backup=engine.HookFailed("no")),
    "rolled back": lambda m: m.product.raises.update(health=engine.HookFailed("no")),
    "left for a person": stuck_barrier,
}


@pytest.mark.parametrize("script", SWEPT.values(), ids=SWEPT)
def test_an_engine_cut_off_at_every_operation_leaves_consistent_records(script):
    whole = Machine()
    script(whole)
    base = len(whole.host.operations)
    whole.update()
    count = len(whole.host.operations) - base
    assert count > 50
    for index in range(count):
        machine = Machine()
        script(machine)
        machine.host.cut_at = len(machine.host.operations) + index
        with pytest.raises(PowerCut):
            machine.update()
        names = machine.product.names()
        killed = machine.host.killed()
        found = record(killed)
        release = state(killed)["release"]
        assert release in (RUNNING.tag, TARGET.tag), index
        if found is None:
            # Gone only once nothing was stopped, the barrier was undone,
            # or the new release was recorded.
            undone = "barrier_on" not in names or "barrier_off" in names
            assert release == TARGET.tag or undone, index
        else:
            # The change is recorded as begun before ``change`` runs.
            begun = found["stage"] == "change"
            assert begun == (found["migrations"] == "partial"), index
            assert begun or "change" not in names, index
            assert found["from_release"] == RUNNING.tag, index
        # The next run refuses, holding the site, exactly when a record is
        # there, and otherwise goes on.
        _, code = Machine(killed).update()
        assert code == (1 if found is not None else 0), index
        assert status(killed)["held_for_person"] is (found is not None), index


@dataclass
class Handed(Fake):
    """The supervisor's fake, with the descriptors a hand-off passed on:
    each ``(fstat, its flocks)``; any other is closed."""

    inherited: dict = field(default_factory=dict)

    def inherited_lock(self, fd):
        if fd not in self.inherited:
            raise OSError(errno.EBADF, os.strerror(errno.EBADF))
        return self.inherited[fd]


HANDED = (3, 4, 5)
START_TIME = 777


def handed_over(kind="exclusive", **changes):
    """A machine whose engine was handed the run ``run-h`` over: the lock
    files made by an earlier run, each descriptor holding its lock
    (``kind``), and the hand-off record (with ``changes``)."""
    host = installed()
    Machine(host).update(target=RUNNING)
    store = host.durable()
    fake = Handed()
    paths = (SERVER_LOCK, EXAMPLE.locks.intent, EXAMPLE.locks.deployment)
    for fd, path in zip(HANDED, paths, strict=True):
        fake.inherited[fd] = (store.lstat(path), frozenset({kind}))
    fields = {"run": "run-h", "time": "2026-12-19T03:00:00Z", "options": {}}
    fields |= {"target": {"release": TARGET.tag, "sha256": "d" * 64}}
    fields |= {"from": {"release": RUNNING.tag, "sha256": "e" * 64}, "to": UPDATER}
    fields |= {"pid": PID, "start_time": START_TIME, "locks": list(HANDED)}
    statefiles.write_handoff(store, FILES, {**fields, **changes})
    return Machine(host, fake)


def test_a_handed_over_run_takes_over_and_goes_on():
    machine = handed_over()
    given = handoff.Handoff(HANDED, START_TIME)
    _, code = machine.update(run_id="run-h", handoff=given)
    assert code == 0
    assert state(machine.host)["updater"] == UPDATER
    assert state(machine.host)["release"] == TARGET.tag
    assert machine.host.read(FILES.handoff) is None
    assert any(event["event"] == "handoff" for event in events(machine.host))


@pytest.mark.parametrize(
    ("changes", "fds", "why"),
    [
        ({"pid": PID + 1}, HANDED, "its pid differ"),
        ({"start_time": 1}, HANDED, "its start_time differ"),
        ({"run": "run-other"}, HANDED, "its run differ"),
        ({"to": {"release": "x", "sha256": "f" * 64}}, HANDED, "its to differ"),
        (
            {"target": {"release": "example-v9.9.9", "sha256": "d" * 64}},
            HANDED,
            "its target differ",
        ),
        ({}, (3, 4, 6), "descriptor 6 is not an open lock"),
        ({}, (4, 3, 5), "descriptor 4 is not"),
        ({"kind": "shared"}, HANDED, "descriptor 3 does not hold"),
    ],
)
def test_a_hand_off_that_is_not_this_runs_is_refused_leaving_the_record(
    changes, fds, why
):
    machine = handed_over(**changes)
    before = machine.host.read(FILES.handoff)
    given = handoff.Handoff(fds, START_TIME)
    _, code = machine.update(run_id="run-h", handoff=given)
    assert code == 1
    assert machine.product.names() == []
    assert why in ended(machine.host)["message"]
    assert machine.host.read(FILES.handoff) == before
    assert "updater" not in state(machine.host)


def test_a_hand_offs_record_is_checked_before_state_json_is_read():
    machine = handed_over(pid=PID + 1)
    machine.host.plant(FILES.state, b"{")
    given = handoff.Handoff(HANDED, START_TIME)
    machine.update(run_id="run-h", handoff=given)
    assert "its pid differ" in ended(machine.host)["message"]


@pytest.mark.parametrize(
    ("text", "ok"),
    [("3,4,5", True), ("3,4", False), ("3,4,5,6", False), ("2,4,5", False)]
    + [("3,,5", False), ("a,4,5", False), ("3,4,-5", False)],
)
def test_the_locks_argument_names_three_descriptors(text, ok):
    if ok:
        assert handoff.parse_locks(text) == (3, 4, 5)
    else:
        with pytest.raises(ValueError, match="--locks takes three descriptors"):
            handoff.parse_locks(text)


def test_the_running_releases_digest_is_what_running_release_answered():
    machine = Machine()
    machine.update()
    assert machine.releases.seen[0] == ("identify", DIGEST)
