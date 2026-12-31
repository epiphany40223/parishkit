"""The shared updater's engine, driven by a fake product (tier L).

``engine.Update`` runs the stages of the host-tooling spec's "A run" and
calls the product's hooks (HT-R-034, HT-R-035): for each hook, a fake
that refuses, fails, overruns its limit or is left out gives the outcome
its row names; a module with a defect is refused before any lock is
taken (HT-R-039); two engines at once (the second deferred or refused at
the server-wide lock, HT-R-018); an engine killed at each stage, and cut
off at every filesystem operation, leaves the ``changing`` record
(HT-R-046) and ``state.json`` as the next run must find them, and that
run undoes a record whose change had not begun and refuses, holding the
site, when it cannot (#3577); ``--resume`` and ``--record-running`` go
on from a failed record; a failure while finishing,
undoing or reporting still reports, never rolls back a healthy release,
and holds the site when it must; a hand-off's locks and record are
checked before the run goes on (HT-R-050, HT-R-051); the update log is
JSON lines, one per step, rotated under the locks with no line lost
(HT-R-030), and the status file is written
whole with its ``format`` (HT-R-031). The real locks, and a real engine
killed, are tier P's (``tests/sync/host/process/test_engine.py``).
"""

import dataclasses
import errno
import hashlib
import json
import os
import signal
from dataclasses import dataclass, field
from pathlib import PurePosixPath

import pytest

from parishkit.hosttools import (
    engine,
    flow,
    handoff,
    hooks,
    output,
    releases,
    selfupdate,
    statefiles,
)
from parishkit.hosttools.engine import GIB
from parishkit.hosttools.layout import SERVER_LOCK, UNIT_DIR
from parishkit.hosttools.supervise import Call, Interrupted, Unfinished

from .fakecurl import scripted
from .fakefs import BLOCK, PowerCut
from .fakehost import PID
from .fakeproduct import (
    DIGEST,
    FILES,
    IMAGE,
    LIMITS,
    NEWER,
    PAGE,
    RUNNING,
    TAKEN,
    TARGET,
    UPDATER,
    Machine,
    holds_only,
    installed,
)
from .fakeprogram import Outcome
from .fakeprogram import ended as ended_as
from .neutral import EXAMPLE, secret
from .test_selfupdate import stamped_zipapp
from .test_supervise import Execed, Fake

# The hooks a whole run calls, in order: stage 2's first, cheap busy
# before preflight (HT-R-048, #3616), and prune and the disk check before
# the images are pulled (HT-R-020).
WHOLE = [
    *("running_release", "busy", "preflight", "prune", "disk_needs", "images"),
    *("schema_read", "busy", "barrier_on", "busy", "quiesce"),
    *("backup", "change", "schema_read", "start", "page", "health", "resume"),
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
    assert calls["disk_needs"] == (TARGET,)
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
        *("schema_read", "schema_read", "page"),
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
    # Notified (*Proposed, #3623*), once however late each answer is.
    assert machine.product.names() == ["running_release", "notify"]
    assert cause(machine) == "resolve: overran"
    assert again(machine, target=engine.Wanted()) == []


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
# A failure of stages 2 and 3 is notified (HT-R-031, #3619).
FAILURES = [
    ("running_release", "refused", 1, ["notify"]),
    ("preflight", "refused", 1, ["notify"]),
    ("prune", "refused", 1, ["notify"]),
    ("disk_needs", "refused", 1, ["notify"]),
    ("images", "refused", 1, ["notify"]),
    ("schema_read", "refused", 1, ["notify"]),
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
    # Told as the failed change, never as stage 3's "schema_read" cause,
    # which a later failed change could then be kept from (#3619).
    assert "notified" not in status(machine.host)


DIFFERS = (
    f"The database against {RUNNING.tag}'s fingerprint: 1 difference, named above. "
    "Report it."
)


@pytest.mark.parametrize("only_reported", [False, True])
@pytest.mark.parametrize(
    "arguments", [["--timer"], ["--now"], ["--now", "--to", TARGET.tag]]
)
def test_a_database_that_differs_refuses_with_the_site_up(only_reported, arguments):
    # HT-R-042 (#3591), also for a product whose comparison after the
    # change only reports.
    machine = Machine()
    machine.releases.differs = (RUNNING.tag,)
    given = {"schema_only_reported": only_reported, "arguments": arguments}
    assert machine.update(**given)[1] == 1
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("refused", "schema_read")
    assert end["message"] == (
        f"{DIFFERS} The update is refused before anything stopped: the site runs as "
        "before. A newer release may accept or repair what nobody here made. If the "
        "update cannot wait, a person can make it all the same: sudo "
        f"parishkit-example-update --now --to {TARGET.tag} --despite-schema"
    )
    assert machine.product.names()[-2:] == ["schema_read", "notify"]
    assert record(machine.host) is None and "failed" not in state(machine.host)
    assert status(machine.host)["held_for_person"] is False
    # Told once while it repeats.
    assert cause(machine) == "schema"
    machine.product.calls.clear()
    machine.update(**given)
    assert notices(machine) == []


def test_a_person_may_have_one_run_go_on_although_the_database_differs():
    machine = Machine()
    machine.releases.differs = (RUNNING.tag,)
    asked = {"now": True, "arguments": ["--now", engine.DESPITE]}
    assert machine.update(**asked)[1] == 0
    assert machine.product.names() == WHOLE
    checks = [e["message"] for e in events(machine.host) if e["event"] == "check"]
    assert f"{DIFFERS} Going on all the same, as --despite-schema asks." in checks
    # Not past the change: there a difference still fails it (HT-R-043).
    machine = Machine()
    machine.releases.differs = (TARGET.tag,)
    assert machine.update(**asked)[1] == 2
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("failed", "schema_read")
    assert machine.product.names()[-3:] == ["rollback", "barrier_off", "notify"]


@pytest.mark.parametrize("migrations", ["none", "partial", "finished"])
def test_a_resume_is_never_refused_for_a_database_that_differs(migrations):
    machine = Machine()
    failed_change(machine, migrations=migrations)
    machine.releases.differs = (RUNNING.tag, TARGET.tag)
    given = {"target": EARLIER, "kind": engine.RESUME, "schema_only_reported": True}
    assert machine.update(**given)[1] == 0
    assert state(machine.host)["release"] == TARGET.tag


def cut_short(machine, hook):
    """A run killed at ``hook``, its record left unmarked."""

    def kill(context):
        raise Killed

    machine.product.during[hook] = kill
    with pytest.raises(Killed):
        machine.update()
    machine.product.during.clear()
    machine.product.calls.clear()
    machine.releases.seen.clear()


@pytest.mark.parametrize("hook", ["backup", "change"])
def test_a_resume_of_a_change_that_had_not_begun_is_not_refused_either(hook):
    # It is then an update to that change's target, but still a --resume.
    machine = Machine()
    cut_short(machine, hook)
    machine.releases.differs = (RUNNING.tag,)
    assert machine.update(target=EARLIER, kind=engine.RESUME)[1] == 0
    assert state(machine.host)["release"] == TARGET.tag
    # Nor is it said to be between two releases, which it is not.
    checks = [e["message"] for e in events(machine.host) if e["event"] == "check"]
    assert f"{DIFFERS} Going on all the same, as a person's --resume does." in checks


def test_the_next_run_compares_only_once_the_change_is_proved_not_begun():
    # Begun: its record holds the site, so no comparison is reached.
    machine = Machine()
    cut_short(machine, "change")
    machine.product.raises["undo"] = engine.HookFailed("it began", engine.FAILED)
    assert machine.update()[1] == 1
    assert "schema_read" not in machine.product.names()
    assert status(machine.host)["notified"]["cause"] == "held"
    # Not begun: the database is the running release's, or differs.
    for differs, code in (((), 0), ((RUNNING.tag,), 1)):
        machine = Machine()
        cut_short(machine, "change")
        machine.releases.differs = differs
        assert machine.update()[1] == code
        assert compared_with(machine)[0] == RUNNING.tag
        assert record(machine.host) is None


def only_reports(machine):
    """Run an update of a product whose schema comparisons only report
    (#3591); return the run's exit status."""
    return machine.update(schema_only_reported=True)[1]


def test_a_comparison_that_only_reports_comes_after_the_run_is_reported():
    machine = Machine()
    assert only_reports(machine) == 0
    names = machine.product.names()
    assert names[-3:] == ["resume", "notify", "schema_read"]
    assert names.count("schema_read") == 2 and len(names) == len(WHOLE)
    compared = [seen[1] for seen in machine.releases.seen if seen[0] == "check_schema"]
    assert compared == [RUNNING, TARGET]
    kinds = [event["event"] for event in events(machine.host)]
    assert kinds[-4:] == ["end", "step", "step", "check"]  # notify, then it


def test_a_database_that_differs_after_the_change_is_only_reported():
    machine = Machine()
    machine.releases.differs = (TARGET.tag,)
    assert only_reports(machine) == 0
    last = events(machine.host)[-1]
    assert last["event"] == "check" and last["message"].endswith(
        "Report it. The update is done: for now this is only reported. While it "
        "lasts, the next update is refused before anything stops."
    )
    assert "failed" not in state(machine.host)
    assert status(machine.host)["held_for_person"] is False


def test_no_comparison_follows_a_run_that_did_not_finish():
    for hook in ("busy", "health"):
        machine = Machine()
        machine.product.raises[hook] = engine.HookFailed("down")
        assert only_reports(machine) != 0
        assert machine.product.names().count("schema_read") == 1


@pytest.mark.parametrize(
    ("ending", "code", "why"),
    [
        (Interrupted(15), 1, "The comparison of the database was stopped."),
        (Unfinished("a call"), 0, "a call could not be stopped."),
        (engine.HookFailed("no database"), 0, "schema_read: no database."),
        (ValueError("odd"), 0, "failed unexpectedly (odd)."),
    ],
)
def test_nothing_that_ends_the_last_comparison_undoes_the_update(ending, code, why):
    machine = Machine()

    def after_the_run(context):
        if state(machine.host)["release"] == TARGET.tag:
            raise ending

    machine.product.during["schema_read"] = after_the_run
    assert only_reports(machine) == code
    found = state(machine.host)
    assert found["release"] == TARGET.tag and "failed" not in found
    assert record(machine.host) is None
    assert ended(machine.host)["outcome"] == "done"
    assert status(machine.host)["last_update"]["outcome"] == "done"
    assert status(machine.host)["held_for_person"] is False
    (warned,) = [e for e in events(machine.host) if e["event"] == "warning"]
    assert why in warned["message"]
    assert warned["message"].endswith(
        "The update was finished and recorded before this."
    )
    # The next run is not refused, and finds nothing to do.
    assert machine.update()[1] == 0 and ended(machine.host)["outcome"] == "none"


def test_a_notice_that_cannot_be_sent_is_logged_and_changes_nothing():
    machine = Machine()
    machine.product.raises["notify"] = engine.HookFailed("no mail")
    _, code = machine.update()
    assert code == 0
    assert state(machine.host)["release"] == TARGET.tag
    (unsent,) = [event for event in events(machine.host) if event["event"] == "notify"]
    assert "notify: no mail." in unsent["message"]


@pytest.mark.parametrize(
    ("hook", "field", "key"),
    [("preflight", "waiting", "why"), ("health", "last_update", "message")],
)
def test_a_secret_in_an_ending_is_scrubbed_wherever_the_run_writes_it(hook, field, key):
    # #3538: shown() knows no product's secrets, so the run's events
    # (terminal and update log), the status file and the notice are what
    # scrub them, each with the product's own pattern and words.
    machine = Machine()
    code = secret()
    machine.product.raises[hook] = engine.HookFailed(f"it said {output.shown(code)}")
    run, _ = machine.update()
    said = f"{hook}: it said {EXAMPLE.secrets.removed}."
    assert said in status(machine.host)[field][key]
    written = (run.terminal.getvalue(), machine.host.read(EXAMPLE.log).decode())
    written += (machine.host.read(FILES.status).decode(), *notices(machine))
    assert all(code not in str(each) for each in written)
    assert said in run.terminal.getvalue()
    # Both are notified, scrubbed: a failed change, and a refusal of
    # stage 2 (HT-R-031, #3619).
    assert [said in notice.message for notice in notices(machine)] == [True]


def told(machine, **module):
    """The hooks of a notice that the next update calls, ``renotify`` given."""
    machine.product.calls.clear()
    machine.update(renotify=True, **module)
    return [name for name in machine.product.names() if "notify" in name]


def test_a_later_run_may_try_again_while_the_trouble_or_a_notice_is_there():
    # HT-R-026 (#3590): ``notify`` is for a run's own news; ``renotify`` for
    # every other run while something may still be untold, and no other.
    machine = Machine()
    assert told(machine) == ["notify"]  # a good update's
    machine = Machine()
    machine.product.raises["change"] = engine.HookFailed("half done")
    assert told(machine, without=("rollback",)) == ["notify"]
    for _ in range(2):
        assert told(machine) == ["renotify"]
    # The trouble over, a notice kept is still given to its product.
    machine.host.durable().remove(FILES.changing)
    machine.product.raises.clear()
    machine.product.returns["busy"] = ["a send"]
    assert told(machine) == []
    machine.host.plant(FILES.notice, b"{}\n")
    assert told(machine) == ["renotify"]
    assert notices(machine) == []


def test_record_running_sends_no_notice():
    # HT-R-033, also while the site is held.
    machine = Machine()
    machine.product.raises["change"] = engine.HookFailed("half done")
    machine.update(without=("rollback",))
    machine.host.plant(FILES.notice, b"{}\n")
    machine.product.returns["serving"] = ["web is not healthy"]
    assert told(machine, kind=engine.RECORD, now=True) == []


def test_a_notice_nobody_got_is_crit_in_the_log():
    machine = Machine()
    machine.product.raises["notify"] = engine.HookFailed("no mail")
    machine.update()
    (line,) = [each for each in events(machine.host) if "priority" in each]
    assert (line["event"], line["priority"]) == ("notify", "crit")
    assert line["message"] == "Nobody is known to have been told: notify: no mail."


def test_a_hook_is_given_the_runs_store_and_clock():
    machine = Machine()
    run, _ = machine.update()
    context = machine.product.contexts["notify"]
    assert context.store is run.store and context.clock() == machine.host.now()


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
    # Idle at stage 2's cheap check (#3616), busy (or no answer, HT-R-022)
    # at stage 4's first.
    machine = Machine()
    machine.product.in_turn("busy", [], answer)
    _, code = machine.update()
    assert code == 75
    assert machine.product.names()[-2:] == ["schema_read", "busy"]
    assert machine.product.names().count("busy") == 2
    assert ended(machine.host)["outcome"] == "deferred"
    assert why in ended(machine.host)["message"]
    assert record(machine.host) is None


def test_a_site_busy_at_stage_two_defers_before_anything_is_prepared():
    # HT-R-048's order (#3616): the cheap busy comes before the units,
    # preflight, prune, the disk check, the pull and any self-update.
    machine = updating()
    machine.product.returns["busy"] = ["a send"]
    calls = []
    systemd(machine.host, "", calls)
    _, code = machine.update(target=offering(), launcher=SELF, now=True, units=UNITS)
    assert code == 75
    assert machine.product.names() == ["running_release", "busy"]
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("deferred", "busy")
    assert end["message"] == "The site is busy (a send)."
    # Nothing of stage 3: no image fetched, no updater copied or swapped,
    # no unit written or reloaded, no record (HT-R-046) and no notice
    # (HT-R-031: a busy deferral sends nothing).
    assert not [seen for seen in machine.releases.seen if seen[0] == "fetch"]
    assert (machine.host.read(OWN), machine.host.read(PREVIOUS)) == (OLD, None)
    assert machine.host.names(UNIT_DIR) == [] and calls == []
    assert not machine.fake.kinds("replace")
    assert record(machine.host) is None
    assert machine.host.read(FILES.handoff) is None
    assert notices(machine) == []
    assert "updater" not in state(machine.host)


@pytest.mark.parametrize(
    ("fault", "said"),
    [
        ("none", "busy gave no list of reasons."),
        ("fails", "busy: no database."),
        ("overruns", "busy: overran its limit of 300 s"),
    ],
)
def test_a_cheap_busy_that_gives_no_answer_is_logged_and_the_run_goes_on(fault, said):
    # *Proposed, #3616*: stage 2's check is not stage 4's, where no answer
    # puts the firing off (HT-R-022); those two still decide, here idle.
    machine = Machine()
    product = machine.product
    if fault == "none":
        product.in_turn("busy", None, [])
    elif fault == "fails":
        product.raises["busy"] = engine.HookFailed("no database")
    else:
        product.takes["busy"] = hooks.SHORT + 1

    def healed(context):
        """The fault is stage 2's alone."""
        product.raises.pop("busy", None)
        product.takes.pop("busy", None)

    product.during["preflight"] = healed
    _, code = machine.update()
    assert code == 0
    assert product.names() == WHOLE
    checks = [e for e in events(machine.host) if e["event"] == "check"]
    (check,) = [e for e in checks if e.get("step") == "busy"]
    assert check["message"].startswith(
        "The first busy check could not tell whether the site is busy, so the "
        "two checks at the barrier decide: "
    )
    assert said in check["message"]
    # A timeout is logged for good with what, its limit and how long it
    # took (the ``limit`` event), not only in the check's words.
    limits = [e for e in events(machine.host) if e["event"] == "limit"]
    if fault == "overruns":
        (over,) = limits
        assert (over["step"], over["limit"]) == ("busy", hooks.SHORT)
        assert over["elapsed"] > hooks.SHORT
    else:
        assert limits == []


def test_a_signal_during_the_cheap_busy_ends_the_run():
    # #3616: only an ``Ending`` is logged and passed over; a signal is not
    # one, so it ends the run at stage 2's busy, before anything else.
    machine = Machine()

    def interrupt(context):
        raise Interrupted(15)

    machine.product.during["busy"] = interrupt
    machine.update()
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("interrupted", "busy")
    assert machine.product.names() == ["running_release", "busy"]
    assert record(machine.host) is None


def test_a_cheap_busy_with_no_answer_still_defers_at_the_barrier():
    # No answer at every check: stage 2 goes on, stage 4 defers (HT-R-022),
    # notified as a busy that fails at both is (*Proposed, #3619*).
    machine = Machine()
    machine.product.returns["busy"] = None
    _, code = machine.update()
    assert code == 75
    before = WHOLE[: WHOLE.index("barrier_on")]
    assert machine.product.names() == [*before, "notify"]
    assert "no answer" in ended(machine.host)["message"]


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


@pytest.mark.parametrize("why", ["abandoned", "deferred"])
def test_a_barrier_that_will_not_come_down_is_left_for_a_person(why):
    machine = Machine()
    if why == "abandoned":
        machine.product.raises["quiesce"] = engine.HookFailed("stuck")
    else:
        busy_behind(machine)
    machine.product.raises["barrier_off"] = engine.HookFailed("no")
    _, code = machine.update()
    assert code == 2
    left = record(machine.host)
    assert left["failed"] is True and left["stage"] == "barrier"
    # Held, but no release is marked failed: the change never began
    # (HT-R-032; #3577).
    assert "failed" not in state(machine.host)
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


# ``page`` may be left out only by a module whose change covers ``health``
# (the contract check's defects, below).
@pytest.mark.parametrize(
    "hook",
    [name for name, row in hooks.HOOKS.items() if row.optional and name != "page"],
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
        (
            module_with(("page",)),
            ["health is given without page, which the site's check needs"],
        ),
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
    coarse = module_with((*covered, "page"), covers={"change": covered})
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
        (
            lambda host: host.plant(FILES.handoff, b"{}\n"),
            "records an unfinished hand-off, but cannot be read",
        ),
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
    # The need is rounded up and the room down: they never read as equal.
    assert "Not enough disk space: /srv needs 0.1 GiB, and 0 GiB is free." in said
    assert "images" not in machine.product.names()
    assert not [seen for seen in machine.releases.seen if seen[0] == "fetch"]
    (notice,) = notices(machine)
    assert notice.outcome == "refused"
    assert status(machine.host)["notified"] == {"cause": "disk", "release": TARGET.tag}
    # The same refusal again is not notified again.
    machine.product.calls.clear()
    machine.update()
    assert notices(machine) == []


@pytest.mark.parametrize(
    ("need", "free", "words"),
    [
        (12 * GIB, 4 * GIB, "needs 12 GiB, and 4 GiB is free."),
        (5 * GIB, 5 * GIB - BLOCK, "needs 5 GiB, and 4.9 GiB is free."),
        (5 * GIB + 1, 5 * GIB, "needs 5.1 GiB, and 5 GiB is free."),
        (5 * GIB, None, "needs 5 GiB, and an unknown amount is free."),
    ],
)
def test_too_little_disk_is_told_in_gib(need, free, words):
    machine = Machine()
    srv = PurePosixPath("/srv")
    device = machine.host.mount(srv, free or 0)
    if free is None:
        machine.host.space[device] = (None, BLOCK)
    machine.product.returns["disk_needs"] = {srv: need}
    machine.update()
    assert f"Not enough disk space: /srv {words}" in ended(machine.host)["message"]


def again(machine, **given):
    """The next run's notices, its earlier calls forgotten."""
    machine.product.calls.clear()
    machine.update(**given)
    return notices(machine)


def cause(machine):
    """The cause the status file says was last notified, or None."""
    return status(machine.host).get("notified", {}).get("cause")


def interrupted(context):
    """A hook's ``during`` that a signal stops."""
    raise Interrupted(15)


def test_a_signal_keeps_the_refusal_notified_before_it():
    # *Proposed, #3619* (HT-R-031): a run a signal ended sends nothing and
    # shows nothing of the refusal notified before it over, so it keeps
    # it, and that refusal back is not notified again.
    machine = Machine()
    machine.product.returns["preflight"] = ["no uploader line"]
    assert len(again(machine)) == 1
    machine.product.during["preflight"] = interrupted
    assert again(machine) == []
    assert ended(machine.host)["outcome"] == "interrupted"
    assert cause(machine) == "preflight"
    del machine.product.during["preflight"]
    assert again(machine) == []
    # A run that went past it, naming no cause, drops it.
    machine.product.returns["preflight"] = []
    machine.update()
    assert ended(machine.host)["outcome"] == "done"
    assert cause(machine) is None


@pytest.mark.parametrize("hook", ["preflight", "prune"])
def test_a_raised_refusal_of_stage_two_or_three_is_notified_once_while_it_repeats(
    hook,
):
    # HT-R-031 (Decided 2026-12-21, #3619): a refusal a hook raises, as
    # Stewardship's preflight or prune raises one for a running release
    # too old for the updater, is notified as preflight's reasons are.
    machine = Machine()
    machine.product.raises[hook] = engine.HookFailed("too old for the updater")
    _, code = machine.update()
    assert code == 1
    (notice,) = notices(machine)
    assert (notice.outcome, notice.step) == ("refused", hook)
    assert f"{hook}: too old for the updater." in notice.message
    assert status(machine.host)["notified"] == {
        "cause": f"{hook}: refused",
        "release": TARGET.tag,
    }
    # The same refusal again, even in other words, is not notified again.
    machine.product.raises[hook] = engine.HookFailed("still too old")
    assert again(machine) == []
    # Changed: the same hook failing another way, or to another target.
    machine.product.raises[hook] = KeyError("x")
    (notice,) = again(machine)
    assert "failed unexpectedly" in notice.message
    assert cause(machine) == f"{hook}: failed unexpectedly"
    (notice,) = again(machine, target=NEWER)
    assert notice.target == NEWER.tag
    assert again(machine, target=NEWER) == []


def test_a_refusal_in_a_run_that_will_hand_over_is_notified_at_prune():
    # Such a run skips preflight (HT-R-048), so prune refuses first, as
    # Stewardship's does a release too old for the updater (#3619).
    machine = updating()
    machine.product.raises["prune"] = engine.HookFailed("too old for the updater")
    target = offering()
    _, code = machine.update(target=target, launcher=SELF, now=True)
    assert code == 1
    assert machine.product.names() == ["running_release", "busy", "prune", "notify"]
    assert cause(machine) == "prune: refused"
    assert again(machine, target=target, launcher=SELF, now=True) == []


@pytest.mark.parametrize("hook", ["images", "schema_read"])
def test_a_crash_or_an_overrun_of_a_stage_three_hook_is_notified_once(hook):
    # HT-R-031 (#3619): the cause names how it failed, never its words,
    # which differ at each run (an overrun's time, an error's text).
    machine = Machine()
    product = machine.product
    product.raises[hook] = KeyError("one")
    (notice,) = again(machine)
    assert f"{hook}: failed unexpectedly (" in notice.message
    product.raises[hook] = KeyError("two")
    assert again(machine) == []
    # An overrun is another failure; one that took longer still the same.
    del product.raises[hook]
    product.takes[hook] = hooks.SHORT + 1
    (notice,) = again(machine)
    assert f"{hook}: overran its limit" in notice.message
    assert cause(machine) == f"{hook}: overran"
    product.takes[hook] = hooks.SHORT + 2
    assert again(machine) == []
    assert ended(machine.host)["message"].endswith(f"({hooks.SHORT + 2:g} s).")


def test_a_call_with_no_time_left_is_the_same_overrun_as_a_late_return(
    monkeypatch,
):
    # Review A P3-4 (#3619): a held call at the hook's deadline fails as
    # an overrun, not a refusal, so a slow dependency that meets either
    # gives one cause, notified once.
    machine = Machine()
    product = machine.product
    held = []
    monkeypatch.setattr(engine.Update, "held_run", lambda run, call: held.append(call))

    def late(context):
        """The hook's whole limit spent before its call."""
        machine.fake.clock += hooks.SHORT + 1
        context.run(Call("a step", ("/usr/bin/true",), limit=60, grace=5))

    product.during["images"] = late
    (notice,) = again(machine)
    assert "images: its time limit has run out." in notice.message
    assert cause(machine) == "images: overran"
    assert held == []
    del product.during["images"]
    product.takes["images"] = hooks.SHORT + 1
    assert again(machine) == []
    assert "images: overran its limit" in ended(machine.host)["message"]


def test_the_hooks_notified_are_stage_two_and_threes_each_a_refusal():
    # HT-R-031 (#3619): the hooks table's rows of stages 2 and 3,
    # validate_prerequisite's included (HT-R-037, review B P3-1), never
    # busy, whose own rule is first_busy's.
    stages = {
        *("running_release", "preflight", "prune", "disk_needs", "images"),
        *("schema_read", "validate_prerequisite"),
    }
    assert stages == engine.PREPARING
    assert {hooks.HOOKS[name].failure for name in engine.PREPARING} == {hooks.REFUSED}


@pytest.mark.parametrize("hook", ["disk_needs", "images"])
def test_no_answer_from_disk_needs_or_images_is_notified_once(hook):
    # HT-R-031 (#3619, review A P2-2): images' answer is checked as
    # disk_needs' is, before anything is fetched.
    machine = Machine()
    machine.product.returns[hook] = None
    (notice,) = again(machine)
    assert notice.message == f"{hook} gave no answer."
    assert (notice.outcome, notice.step) == ("refused", hook)
    assert cause(machine) == f"{hook}: no answer"
    assert not [seen for seen in machine.releases.seen if seen[0] == "fetch"]
    assert again(machine) == []


def test_preflights_reasons_keep_their_own_notice():
    # *Proposed, #3574*, unchanged: its reasons, and no answer, are cause
    # "preflight", once while they repeat; a refusal it raises instead is
    # another failure (#3619).
    machine = Machine()
    machine.product.returns["preflight"] = ["no uploader line"]
    (notice,) = again(machine)
    assert "It cannot be installed now (no uploader line)." in notice.message
    assert cause(machine) == "preflight"
    machine.product.returns["preflight"] = None
    assert again(machine) == []
    machine.product.raises["preflight"] = engine.HookFailed("too old")
    assert len(again(machine)) == 1
    assert cause(machine) == "preflight: refused"


def busy_fails_at(*calls):
    """A ``during`` for ``busy`` that fails at its ``calls``-th calls (1:
    stage 2's cheap one, 2: stage 4's first) and else answers as set."""
    seen = []

    def fails(context):
        """Fail at the calls named."""
        seen.append(context)
        if len(seen) in calls:
            raise engine.HookFailed("no database")

    return fails


def test_a_site_found_busy_names_no_cause_whatever_the_first_check_said():
    # HT-R-031: a site found busy names no cause, at stage 2 or 4, also
    # after the cheap busy failed, which is only logged (#3616, #3619).
    machine = Machine()
    machine.product.returns["busy"] = ["a send"]
    assert again(machine) == []
    machine.product.during["busy"] = busy_fails_at(1)
    assert again(machine) == []
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("deferred", "busy")
    assert machine.product.names().count("busy") == 2
    assert "notified" not in status(machine.host)


def test_stage_fours_busy_failing_alone_names_no_cause():
    # Review B P2-3 (#3619): the cheap busy idle, stage 4's first fails:
    # deferred, no cause, nothing sent (so ``busy`` is not in PREPARING).
    machine = Machine()
    machine.product.during["busy"] = busy_fails_at(2)
    assert again(machine) == []
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("deferred", "busy")
    assert end["message"] == "busy: no database."
    assert "notified" not in status(machine.host)


@pytest.mark.parametrize(
    ("fault", "how"),
    [
        ("raises", "refused"),
        ("crashes", "failed unexpectedly"),
        ("overruns", "overran"),
        ("none", "no answer"),
    ],
)
def test_a_busy_that_fails_at_stage_two_and_four_is_notified_once(fault, how):
    # *Proposed, #3619* (HT-R-031, review A P2-1): else a busy that always
    # fails would defer at every firing, never notified. The deferral is
    # as before, with a cause.
    machine = Machine()
    product = machine.product
    if fault == "raises":
        product.raises["busy"] = engine.HookFailed("no database")
    elif fault == "crashes":
        product.raises["busy"] = KeyError("x")
    elif fault == "overruns":
        product.takes["busy"] = hooks.SHORT + 1
    else:
        product.returns["busy"] = None
    _, code = machine.update()
    assert code == 75
    (notice,) = notices(machine)
    assert (notice.outcome, notice.step) == ("deferred", "busy")
    assert product.names().count("busy") == 2
    assert "barrier_on" not in product.names()
    assert status(machine.host)["notified"] == {
        "cause": f"busy: {how}",
        "release": TARGET.tag,
    }
    assert again(machine) == []


def test_a_signal_during_a_stage_three_hook_sends_nothing_new():
    # A signal is no failure of the hook's (#3619): nothing is sent, and
    # the refusal notified before it is kept, so that refusal back after
    # it is not notified again.
    machine = Machine()
    machine.product.raises["prune"] = engine.HookFailed("too old")
    assert len(again(machine)) == 1
    machine.product.during["prune"] = interrupted
    assert again(machine) == []
    assert ended(machine.host)["outcome"] == "interrupted"
    del machine.product.during["prune"]
    assert again(machine) == []


def test_record_running_names_no_cause_for_its_running_release():
    # It sends no notice (HT-R-033), so its failure must not count as told
    # for the timer's next run (#3619).
    machine = Machine()
    machine.product.raises["running_release"] = engine.HookFailed("no web")
    assert again(machine, kind=engine.RECORD, now=True) == []
    assert "notified" not in status(machine.host)
    assert len(again(machine)) == 1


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
    assert machine.product.names() == ["notify"]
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


# The engine's own checks through ``releases``: the method, and the cause
# its failure is notified by (*Proposed, #3623*; the schema's is
# HT-R-042's own).
CHECKS = [
    ("begin", "begin: failed"),
    ("identify", "identify: failed"),
    ("resolve", "resolve: failed"),
    ("fetch", "fetch: failed"),
    ("check_schema", "schema"),
]


@pytest.mark.parametrize(("which", "named"), CHECKS)
def test_a_release_that_cannot_be_checked_is_refused_and_notified_once(which, named):
    # HT-R-031 (#3623): once while it repeats, whatever its words; a
    # failure of another kind is told, and so is this one back after that
    # one, or after a run that went past it with nothing wrong.
    machine = Machine()
    eligible = {"target": engine.Wanted()}
    machine.releases.refuse[which] = "not verified"
    (notice,) = again(machine, **eligible)
    assert notice.outcome == "refused" and "not verified" in notice.message
    assert "barrier_on" not in machine.product.names()
    early = which in ("begin", "identify", "resolve")
    release = None if early else TARGET.tag
    assert status(machine.host)["notified"] == {"cause": named, "release": release}
    machine.releases.refuse[which] = "no answer in 61 s"
    assert again(machine, **eligible) == []
    # Changed: another check's failure is notified, once.
    del machine.releases.refuse[which]
    machine.product.raises["schema_read"] = engine.HookFailed("no answer")
    assert len(again(machine, **eligible)) == 1
    assert again(machine, **eligible) == []
    # And this one again after it.
    del machine.product.raises["schema_read"]
    machine.releases.refuse[which] = "not verified"
    assert len(again(machine, **eligible)) == 1
    assert cause(machine) == named
    # A run that finds nothing wrong shows it over.
    del machine.releases.refuse[which]
    machine.product.raises.clear()
    machine.product.returns["busy"] = ["a send"]
    machine.update(**eligible)
    assert (ended(machine.host)["step"], cause(machine)) == ("busy", None)
    machine.product.returns["busy"] = []
    machine.releases.refuse[which] = "not verified"
    assert len(again(machine, **eligible)) == 1


def test_a_check_back_after_a_run_with_nothing_to_do_is_notified_again():
    # HT-R-031 (#3623): that run identified the release that runs.
    machine = Machine()
    machine.releases.refuse["identify"] = "not verified"
    assert len(again(machine, target=RUNNING)) == 1
    del machine.releases.refuse["identify"]
    assert again(machine, target=RUNNING) == []
    assert ended(machine.host)["outcome"] == "none" and cause(machine) is None
    machine.releases.refuse["identify"] = "not verified"
    assert len(again(machine, target=RUNNING)) == 1


def test_a_directory_whose_room_cannot_be_checked_is_notified_once():
    # *Proposed, #3623*: another trouble than too little room.
    machine = Machine()
    gone, srv = PurePosixPath("/srv/gone"), PurePosixPath("/srv")
    machine.host.mount(srv, BLOCK)
    machine.product.returns["disk_needs"] = {gone: BLOCK}
    (notice,) = again(machine)
    assert (notice.outcome, notice.step) == ("refused", "disk_needs")
    assert f"{gone} cannot be checked" in notice.message
    assert cause(machine) == "disk: failed"
    assert again(machine) == []
    machine.product.returns["disk_needs"] = {srv: 2 * BLOCK}
    assert len(again(machine)) == 1
    assert cause(machine) == "disk"


def test_a_state_json_missing_or_damaged_is_notified_once_each():
    # *Proposed, #3623*: the engine's own comparison in stage 3 needs it.
    machine = Machine()
    machine.host.fs_unlink(FILES.state)
    (notice,) = again(machine)
    assert "is missing" in notice.message
    assert cause(machine) == "state.json: missing"
    assert again(machine) == []
    machine.host.plant(FILES.state, b"{")
    assert len(again(machine)) == 1
    assert cause(machine) == "state.json: damaged"
    assert again(machine) == []


def test_a_step_of_the_engines_own_that_fails_before_the_barrier_is_notified():
    # *Proposed, #3623*: here the first ``changing`` record's write, just
    # before the barrier, which leaves the site as it was.
    machine = Machine()
    create = machine.host.fs_create

    def full(path, *given):
        if made_beside(FILES.changing)(("fs_create", path)):
            raise OSError(errno.ENOSPC, "No space left on device")
        return create(path, *given)

    machine.host.fs_create = full
    (notice,) = again(machine)
    assert (notice.outcome, notice.step) == ("refused", "record")
    assert cause(machine) == "record: failed unexpectedly"
    assert again(machine) == []


def test_a_step_that_fails_among_the_records_is_named_for_them(monkeypatch):
    # Review A P3-2 (#3623): not for the step before them, the policy's.
    class Policy(TimerRun):
        """A timer's run that read its policy, as ``Timing.kept`` does."""

        def kept(self, run):
            run.stage = "policy"

    def broken(store, files):
        raise OSError(errno.EIO, "Input/output error")

    machine = Machine()
    monkeypatch.setattr(statefiles, "read_state", broken)
    (notice,) = again(machine, timing=Policy())
    assert notice.message == "records failed (Input/output error)."
    assert cause(machine) == "records: failed unexpectedly"


def test_a_state_directory_that_cannot_be_trusted_is_notified_once():
    # *Proposed, #3623*.
    machine = Machine()
    machine.host.plant_dir(FILES.directory).mode = 0o777
    (notice,) = again(machine)
    assert f"{FILES.directory} cannot be used" in notice.message
    assert cause(machine) == "state directory: failed"
    assert again(machine) == []


def test_a_state_directory_that_is_not_there_is_not_notified():
    # The status file is under it, so it could not be kept as told, and
    # each firing would tell it again (#3623).
    machine = Machine()
    above = machine.host.plant_dir(FILES.directory.parent)
    del above.entries[FILES.directory.name]
    assert again(machine) == []
    assert f"{FILES.directory} cannot be used" in ended(machine.host)["message"]
    (unkept,) = [e for e in events(machine.host) if e["event"] == "status"]
    assert unkept["message"].startswith("The status file was not written")


@pytest.mark.parametrize("there", ["a file", "a dangling link", "EIO"])
def test_a_state_directory_that_cannot_be_opened_is_not_notified(there):
    # Reviews A P2-2, B P3-1: the same, where something is there that is
    # no directory, or that cannot be opened.
    machine = Machine()
    above = machine.host.plant_dir(FILES.directory.parent)
    opened = machine.host.fs_open_dir

    def fails(at, name):
        if name == FILES.directory.name:
            raise OSError(errno.EIO, "Input/output error")
        return opened(at, name)

    if there == "EIO":
        machine.host.fs_open_dir = fails
    else:
        del above.entries[FILES.directory.name]
        if there == "a file":
            machine.host.plant(FILES.directory, b"")
        else:
            machine.host.plant_link(FILES.directory, "/nowhere")
    for _ in range(2):
        assert again(machine) == []
    assert f"{FILES.directory} cannot be used" in ended(machine.host)["message"]


def test_a_flaky_check_with_quiet_runs_between_is_notified_once():
    # #3623: a run that names no cause and shows nothing of the trouble
    # over keeps it: a signal, a refusal that names none (a timer's run
    # that finds the container runtime stopped), a busy site.
    class Asleep(TimerRun):
        """A timer's run that finds the container runtime stopped."""

        def asleep(self, run):
            return "exampled is not running"

        def off(self):
            return False

    class Awake(Asleep):
        """The same, once the runtime runs."""

        def asleep(self, run):
            return None

    machine = Machine()
    machine.releases.refuse["fetch"] = "no route"
    assert len(again(machine, timing=Awake())) == 1
    assert again(machine, timing=Asleep()) == []
    assert ended(machine.host)["message"] == "exampled is not running."
    assert cause(machine) == "fetch: failed"
    assert again(machine, timing=Awake()) == []
    machine.product.during["prune"] = interrupted
    assert again(machine, timing=Awake()) == []
    del machine.product.during["prune"]
    machine.product.returns["busy"] = ["a send"]
    assert again(machine, timing=Awake()) == []
    machine.product.returns["busy"] = []
    assert again(machine, timing=Awake()) == []
    assert ended(machine.host)["step"] == "images"


def no_cosign(machine):
    """The updater's own tools cannot be made ready."""
    machine.releases.refuse["begin"] = "no cosign"


def hand_off_left(machine):
    """A damaged hand-off record, which no run can clear by itself."""
    machine.host.plant(FILES.handoff, b"{}\n")


def held(machine):
    """A site held for a person by a failed change, nobody told: its run
    was killed before it wrote its status."""
    failed_change(machine)
    machine.host.durable().remove(FILES.status)
    machine.product.returns["serving"] = ["web is down"]


def crashes(machine):
    """A step of the engine's own that fails unexpectedly: ``state.json``
    is a directory."""
    machine.host.durable().remove(FILES.state)
    machine.host.plant_dir(FILES.state)


NO_NOTICE = [
    (engine.RECORD, no_cosign),
    (engine.INSTALL, no_cosign),
    (engine.RECORD, hand_off_left),
    (engine.RECORD, held),
    (engine.INSTALL, held),
    (engine.RECORD, crashes),
    (engine.INSTALL, crashes),
]


@pytest.mark.parametrize(("kind", "trouble"), NO_NOTICE)
def test_a_run_that_sends_no_notice_is_not_recorded_as_notified(kind, trouble):
    # Reviews A P3-1, B P2-3 (#3623): else the timer's next run, refused
    # the same way, would take it for told, and nobody ever would be.
    machine = Machine()
    trouble(machine)
    given = {"target": engine.Wanted()}
    assert again(machine, kind=kind, now=True, **given) == []
    assert ended(machine.host)["outcome"] == "refused"
    assert "notified" not in status(machine.host)
    assert len(again(machine, timing=TimerRun(), **given)) == 1
    # Nor is the one the timer's run recorded touched: told once.
    told = status(machine.host)["notified"]
    assert again(machine, kind=kind, now=True, **given) == []
    assert ended(machine.host)["outcome"] == "refused"
    assert status(machine.host)["notified"] == told
    assert again(machine, timing=TimerRun(), **given) == []


def test_record_running_that_ends_a_held_site_has_the_next_one_told():
    # The same release fails again, once a person recorded what runs: a new
    # trouble, though of the same cause and release.
    machine = Machine()
    machine.product.raises["change"] = engine.HookFailed("half done")
    assert len(again(machine, without=("rollback",))) == 1
    assert cause(machine) == "held"
    assert machine.update(target=engine.Wanted(), kind=engine.RECORD)[1] == 0
    assert "notified" not in status(machine.host)
    assert len(again(machine, without=("rollback",))) == 1


def test_a_resume_with_nothing_to_resume_keeps_the_refusal_notified():
    # #3623: it names no cause, and stopped before it could show that
    # trouble over.
    machine = Machine()
    machine.releases.refuse["fetch"] = "not signed"
    assert len(again(machine)) == 1
    assert again(machine, kind=engine.RESUME, now=True) == []
    assert "nothing to resume" in ended(machine.host)["message"]
    assert cause(machine) == "fetch: failed"
    assert again(machine) == []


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
    # The next run goes on: a record at the barrier or the backup is undone
    # first (#3577). One at change is undone only as ``undo`` says; here it
    # says the change began, so the record is marked failed and the run
    # refused, holding the site.
    machine.product.during.clear()
    machine.product.raises["undo"] = engine.HookFailed("it began")
    _, code = machine.update()
    began = left is not None and left[0] == "change"
    assert code == (1 if began else 0)
    names = machine.product.names()
    assert ("barrier_off" in names) is (left is not None and not began)
    assert ("undo" in names) is began
    if began:
        assert record(machine.host)["failed"] is True
        message = ended(machine.host)["message"]
        assert "This run marked it so: undo: it began." in message
    else:
        assert record(machine.host) is None


def test_a_change_cut_short_that_undo_finds_unbegun_is_undone_and_goes_on():
    machine = Machine()

    def kill(context):
        raise Killed

    machine.product.during["change"] = kill
    with pytest.raises(Killed):
        machine.update()
    machine.product.during.clear()
    _, code = machine.update()
    assert code == 0
    names = machine.product.names()
    first = names.index("undo")
    # undo, given the record's releases, then barrier_off, then the run.
    assert names[first : first + 3] == ["undo", "barrier_off", "running_release"]
    context = machine.product.contexts["undo"]
    assert (context.running.tag, context.target.tag) == (RUNNING.tag, TARGET.tag)
    assert context.record["stage"] == "change"
    undone = [line for line in events(machine.host) if line["event"] == "undo"]
    assert undone[0]["message"] == (
        f"The change to {TARGET.tag} cut short at change had not begun: undone."
    )
    assert record(machine.host) is None and state(machine.host)["release"] == TARGET.tag


@pytest.mark.parametrize(
    ("module", "said"),
    [
        ({"without": ("undo",)}, "Nothing says whether it had begun."),
        ({"raises": "barrier_off"}, "barrier_off: it cannot."),
    ],
)
def test_a_record_that_cannot_be_undone_is_marked_failed_and_refused(module, said):
    machine = Machine()

    def kill(context):
        raise Killed

    machine.product.during["change"] = kill
    with pytest.raises(Killed):
        machine.update()
    machine.product.during.clear()
    if "raises" in module:
        machine.product.raises["barrier_off"] = engine.HookFailed("it cannot")
    code = machine.update(**{k: v for k, v in module.items() if k != "raises"})[1]
    assert code == 1
    end = ended(machine.host)
    assert end["outcome"] == "refused" and said in end["message"]
    assert "and is marked failed: the site is held for a person." in end["message"]
    assert end["message"].endswith(engine.HELD_NEXT)
    assert record(machine.host)["failed"] is True
    assert status(machine.host)["held_for_person"] is True
    # The run after refuses, changing nothing.
    machine.product.calls.clear()
    machine.update()
    assert machine.product.names() == []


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
    assert end["message"].endswith(
        "The change had not begun: the next run, or --record-running, starts "
        "again what it stopped."
    )
    # The next run undoes it and goes on (#3577).
    machine.product.during.clear()
    assert machine.update()[1] == 0
    assert record(machine.host) is None


@pytest.mark.parametrize("hook", ["undo", "barrier_off"])
def test_an_interrupt_while_settling_a_record_still_reports_the_site_held(hook):
    # #3577: the record this run found, not one it wrote, holds the site;
    # and it is not this run's to say how it is undone.
    machine = Machine()

    def kill(context):
        raise Killed

    machine.product.during["change"] = kill
    with pytest.raises(Killed):
        machine.update()

    def interrupt(context):
        raise Interrupted(2)

    machine.product.during = {hook: interrupt}
    machine.update()
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("interrupted", hook)
    assert end["message"] == f"Interrupted at {hook}; the records are left as they are."
    assert status(machine.host)["held_for_person"] is True
    assert (record(machine.host)["failed"], record(machine.host)["stage"]) == (
        *(False, "change"),
    )


def test_an_interrupt_in_record_running_behind_a_failed_record_reports_it_held():
    machine = Machine()
    failed_change(machine)

    def interrupt(context):
        raise Interrupted(2)

    machine.product.during["serving"] = interrupt
    machine.update(target=EARLIER, kind=engine.RECORD)
    assert ended(machine.host)["outcome"] == "interrupted"
    assert status(machine.host)["held_for_person"] is True
    assert record(machine.host)["failed"] is True


def test_a_record_that_damaged_holds_the_site_in_every_run():
    machine = Machine()
    machine.host.plant(FILES.changing, b"{")
    for kind in (None, engine.RESUME, engine.RECORD):
        _, code = machine.update(kind=kind)
        assert code == 1
        assert f"{FILES.changing} cannot be used" in ended(machine.host)["message"]
        assert status(machine.host)["held_for_person"] is True
    # Nothing but the one notice: the refusal is not repeated (HT-R-032).
    assert machine.product.names() == ["notify"]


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


@pytest.mark.parametrize("hook", ["busy", "prune", "backup", "change"])
def test_a_call_that_could_not_be_stopped_ends_the_run_held(hook):
    # R-PROC-19: the call may still act, so no other host-changing hook;
    # stage 2's cheap busy (#3616) is never merely logged then either.
    machine = Machine()
    machine.product.raises[hook] = Unfinished("a step")
    _, code = machine.update()
    assert code == 2
    names = machine.product.names()
    assert names[names.index(hook) + 1 :] == ["notify"]
    assert status(machine.host)["held_for_person"] is True
    found = record(machine.host)
    if hook in ("busy", "prune"):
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
    # The next run holds exactly when the record left is of a release that
    # state.json does not name; one done but for its removal goes, logged
    # (#3577), though it is marked failed (#3664).
    machine.product.calls.clear()
    _, next_code = machine.update()
    assert next_code == (1 if release == RUNNING else 0)
    if held and release == TARGET:
        assert record(machine.host) is None
        assert "undo" not in machine.product.names()
        logged = events(machine.host)
        (removed,) = [e["message"] for e in logged if e["event"] == "undo"]
        assert removed.startswith(f"The change to {TARGET.tag} finished and was")
        assert status(machine.host)["held_for_person"] is False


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
    assert "failed" not in state(machine.host)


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
        # there that it cannot undo (#3577): one marked failed, or one at
        # change whose undo says it began, unless state.json names its
        # target (done but for its removal); otherwise it goes on.
        after = Machine(killed)
        after.product.raises["undo"] = engine.HookFailed("it began")
        held = found is not None and (
            found["failed"]
            or (found["stage"] == "change" and release != found["to_release"])
        )
        _, code = after.update()
        assert code == (1 if held else 0), index
        assert status(killed)["held_for_person"] is held, index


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
    # Notified (*Proposed, #3623*), but where its locks are not held: such
    # a run writes nothing and calls nothing.
    unheld = why.startswith("descriptor")
    assert machine.product.names() == ([] if unheld else ["notify"])
    if not unheld:
        assert cause(machine) == "handoff: another run's"
    assert why in ended(machine.host)["message"]
    assert machine.host.read(FILES.handoff) == before
    assert "updater" not in state(machine.host)


def test_a_hand_off_record_no_run_can_judge_is_refused_and_notified_once():
    # Review A's P2-2: with no installed updater to tell how far the
    # hand-off got (#3635; ``test_handoff_recovery`` has the rest), every
    # run that may install refuses until a person clears it (one that the
    # policy lets install nothing leaves it), so it is notified, once,
    # naming the updaters and the way on.
    machine = handed_over()
    left = machine.host.read(FILES.handoff)
    for sent in (1, 0):
        machine.product.calls.clear()
        _, code = machine.update(timing=TimerRun())
        assert code == 1
        assert len(notices(machine)) == sent
    said = ended(machine.host)["message"]
    assert (
        f"records a hand-off from updater {RUNNING.tag} to updater "
        f"{UPDATER['release']}, for {TARGET.tag}, that a run cut short left"
    ) in said
    assert f"run the --install-self of updater {UPDATER['release']}, copied" in said
    assert status(machine.host)["notified"]["cause"] == "handoff"
    assert machine.product.names() == []
    assert machine.host.read(FILES.handoff) == left


@pytest.mark.parametrize(
    ("data", "named"), [(None, "handoff: missing"), (b"{", "handoff: damaged")]
)
def test_a_hand_off_with_no_record_it_can_read_is_notified(data, named):
    # *Proposed, #3623*: the damaged one's next run is ``left_handoff``'s,
    # another cause, whose notice says the way on.
    machine = handed_over()
    machine.host.fs_unlink(FILES.handoff)
    if data is not None:
        machine.host.plant(FILES.handoff, data)
    given = handoff.Handoff(HANDED, START_TIME)
    _, code = machine.update(run_id="run-h", handoff=given)
    assert (code, cause(machine)) == (1, named)
    assert len(notices(machine)) == 1
    if data is not None:
        assert len(again(machine)) == 1
        assert cause(machine) == "handoff"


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


# ``--resume`` and ``--record-running`` (#3577).
EARLIER = engine.Wanted(None)


def failed_change(machine, **record_fields):
    """Leave ``machine`` with a change that failed past the point of no
    return and could not be rolled back: its record marked failed, the
    target marked failed in state.json; then ``record_fields`` changed."""
    machine.product.raises["change"] = engine.HookFailed("half done")
    machine.product.raises["rollback"] = engine.HookFailed("no copy")
    assert machine.update()[1] == 2
    machine.product.raises.clear()
    machine.product.calls.clear()
    machine.releases.seen.clear()
    if record_fields:
        found = record(machine.host) | record_fields
        statefiles.write_changing(machine.host.durable(), FILES, found)
    return record(machine.host)


def test_a_resume_with_nothing_unfinished_is_refused():
    machine = Machine()
    _, code = machine.update(target=EARLIER, kind=engine.RESUME)
    assert code == 1
    end = ended(machine.host)
    assert end["message"] == "No change is unfinished, so there is nothing to resume."
    assert machine.product.names() == []


def test_a_resume_goes_on_to_the_failed_changes_target():
    machine = Machine()
    failed_change(machine)
    _, code = machine.update(target=EARLIER, kind=engine.RESUME)
    assert code == 0
    # What runs is read from the site first; the busy checks (stage 2's
    # cheap one too, #3616) and the barrier as in any run, though the
    # record says the writers stopped (#3577); no backup: the failed
    # change's copy is kept.
    # ``recheck`` gave no answer, so nothing is left out (#3664).
    assert machine.product.names() == [
        *("running_release", "recheck", "busy", "preflight", "prune", "disk_needs"),
        *("images", "busy", "barrier_on", "busy", "quiesce"),
        *("change", "schema_read", "start", "page", "health", "resume", "notify"),
    ]
    # The running release is the record's, by its image; the target too.
    assert ("identify", RUNNING.image) in machine.releases.seen
    assert ("resolve", TARGET.tag, RUNNING.tag) in machine.releases.seen
    found = state(machine.host)
    assert found["release"] == TARGET.tag and "failed" not in found
    assert record(machine.host) is None
    assert status(machine.host)["held_for_person"] is False
    # Partly migrated: no comparison before the change, said so.
    checks = [e["message"] for e in events(machine.host) if e["event"] == "check"]
    assert any("not compared, since the failed change's" in text for text in checks)
    start = [e for e in events(machine.host) if e["event"] == "start"][-1]
    assert "(--resume)" in start["message"]


def test_a_resume_whose_last_checks_alone_pass_runs_no_other_stage():
    # #3664: ``recheck`` made them and started what waited for them.
    machine = Machine()
    failed_change(machine)
    machine.product.returns["recheck"] = True
    _, code = machine.update(target=EARLIER, kind=engine.RESUME)
    assert code == 0
    # The database is compared as after ``change``, with the target's (#3591).
    names = ["running_release", "recheck", "schema_read", "notify"]
    assert machine.product.names() == names
    assert "fetch" not in [seen[0] for seen in machine.releases.seen]
    assert compared_with(machine) == [TARGET.tag]
    found = state(machine.host)
    assert found["release"] == TARGET.tag and "failed" not in found
    assert record(machine.host) is None
    assert status(machine.host)["held_for_person"] is False


def compared_with(machine):
    """The releases whose fingerprint the last run compared."""
    seen = machine.releases.seen
    return [each[1].tag for each in seen if each[0] == "check_schema"]


def test_a_schema_that_differs_after_the_last_checks_alone_fails_the_resume():
    # As after ``change``: nothing is recorded, the site is held (#3591).
    machine = Machine()
    failed_change(machine)
    machine.product.returns["recheck"] = True
    machine.product.raises["schema_read"] = engine.HookFailed("no database")
    assert machine.update(target=EARLIER, kind=engine.RESUME)[1] == 2
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("failed", "schema_read")
    assert end["message"].endswith(engine.HELD_NEXT)
    assert {"rollback", "barrier_off"}.isdisjoint(machine.product.names())
    assert state(machine.host)["release"] == RUNNING.tag
    assert record(machine.host)["failed"] is True
    assert status(machine.host)["held_for_person"] is True


def test_a_comparison_that_only_reports_follows_the_last_checks_alone_too():
    machine = Machine()
    failed_change(machine)
    machine.product.returns["recheck"] = True
    given = {"target": EARLIER, "kind": engine.RESUME, "schema_only_reported": True}
    assert machine.update(**given)[1] == 0
    names = ["running_release", "recheck", "notify", "schema_read"]
    assert machine.product.names() == names
    assert compared_with(machine) == [TARGET.tag]


@pytest.mark.parametrize("answer", [None, False, 1, "", [], "a scheduler runs"])
def test_only_the_plain_word_of_recheck_leaves_the_other_stages_out(answer):
    machine = Machine()
    failed_change(machine)
    machine.product.returns["recheck"] = answer
    assert machine.update(target=EARLIER, kind=engine.RESUME)[1] == 0
    assert "change" in machine.product.names()
    logged = [event["message"] for event in events(machine.host)]
    why = "a scheduler runs" if answer == "a scheduler runs" else ""
    assert any(f"not enough ({why}" in text for text in logged)


def no_recheck(machine):
    """The module leaves it out."""
    return {"without": ("recheck",)}


def named(machine):
    """A person names the release with ``--to``."""
    return {"target": engine.Wanted(TARGET.tag)}


def another_image(machine):
    """The record's image is not the one its release names."""
    found = record(machine.host) | {"to_image": IMAGE + "9" * 64}
    statefiles.write_changing(machine.host.durable(), FILES, found)
    return {}


@pytest.mark.parametrize("how", [no_recheck, named, another_image])
def test_recheck_is_not_asked_unless_it_may_decide(how):
    machine = Machine()
    failed_change(machine)
    machine.product.returns["recheck"] = True
    given = {"target": EARLIER} | how(machine)
    assert machine.update(kind=engine.RESUME, **given)[1] == 0
    names = machine.product.names()
    assert "recheck" not in names and "change" in names


@pytest.mark.parametrize("outcome", [None, engine.FAILED])
def test_a_recheck_that_fails_keeps_the_record_and_undoes_nothing(outcome):
    machine = Machine()
    failed_change(machine)
    kept = record(machine.host)
    machine.product.raises["recheck"] = engine.HookFailed("down", outcome)
    _, code = machine.update(target=EARLIER, kind=engine.RESUME)
    assert (code, ended(machine.host)["outcome"]) == (
        (2, "failed") if outcome else (1, "refused")
    )
    assert record(machine.host) == kept
    names = machine.product.names()
    assert names[:2] == ["running_release", "recheck"]
    assert {"barrier_on", "barrier_off", "rollback", "change"}.isdisjoint(names)
    assert ended(machine.host)["message"].endswith(engine.HELD_NEXT)


def test_a_signal_once_recheck_passed_leaves_the_site_held(monkeypatch):
    # What waited for the checks was started, so it is past the change.
    machine = Machine()
    failed_change(machine)
    machine.product.returns["recheck"] = True

    def interrupt(*given):
        raise Interrupted(15)

    monkeypatch.setattr(statefiles, "write_state", interrupt)
    machine.update(target=EARLIER, kind=engine.RESUME)
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("interrupted", "finish")
    assert "past the point of no return: the site is held" in end["message"]
    assert record(machine.host)["failed"] is True


@pytest.mark.parametrize("next_run", [{"now": True}, {"kind": engine.RESUME}])
def test_a_resume_that_cannot_remove_its_record_leaves_that_to_the_next_run(next_run):
    machine = Machine()
    failed_change(machine)
    unlink = machine.host.fs_unlink

    def stuck(path):
        if path == FILES.changing:
            raise OSError(errno.EIO, "Input/output error")
        return unlink(path)

    machine.host.fs_unlink = stuck
    machine.product.returns["recheck"] = True
    assert machine.update(target=EARLIER, kind=engine.RESUME)[1] == 0
    assert ": the next run removes it, since" in ended(machine.host)["message"]
    assert record(machine.host)["failed"] is True
    machine.host.fs_unlink = unlink
    machine.product.calls.clear()
    machine.product.returns["running_release"] = TARGET.image
    assert machine.update(target=EARLIER, **next_run)[1] == 0
    assert "already runs; nothing to do." in ended(machine.host)["message"]
    assert record(machine.host) is None
    assert status(machine.host)["held_for_person"] is False
    assert {"undo", "change"}.isdisjoint(machine.product.names())


def test_record_running_sees_the_site_serve_before_a_finished_record_goes():
    # #3664: a resume cut short between its last two writes.
    machine = Machine()
    failed_change(machine)
    recorded = state(machine.host) | {"release": TARGET.tag}
    statefiles.write_state(machine.host.durable(), FILES, recorded)
    machine.product.returns["running_release"] = TARGET.image
    machine.product.returns["serving"] = ["web is down"]
    assert machine.update(target=EARLIER, kind=engine.RECORD)[1] == 1
    assert record(machine.host)["failed"] is True
    assert machine.update(target=EARLIER, kind=engine.RESUME)[1] == 0
    assert "already runs; nothing to do." in ended(machine.host)["message"]
    assert record(machine.host) is None and "change" not in machine.product.names()


def test_a_resume_after_finished_migrations_compares_with_the_target():
    machine = Machine()
    failed_change(machine, migrations="finished")
    machine.update(target=EARLIER, kind=engine.RESUME)
    compared = [seen[1] for seen in machine.releases.seen if seen[0] == "check_schema"]
    assert [release.tag for release in compared] == [TARGET.tag, TARGET.tag]


@pytest.mark.parametrize("stopped", [True, False])
def test_a_resume_checks_busy_and_puts_up_the_barrier_whatever_the_record_says(
    stopped,
):
    # #3577: a recovery tool, or a person, may have started the writers
    # again since the record said they were stopped.
    machine = Machine()
    failed_change(machine, writers_stopped=stopped)
    machine.product.raises["health"] = engine.HookFailed("down")
    _, code = machine.update(target=EARLIER, kind=engine.RESUME)
    assert code == 2
    names = machine.product.names()
    assert names[names.index("images") + 1 : names.index("change")] == [
        *("busy", "barrier_on", "busy", "quiesce")
    ]
    assert "backup" not in names
    # Failed again: no rollback, no barrier_off, the record kept failed
    # and the release it tried marked failed (HT-R-032, HT-R-046).
    assert "rollback" not in names and "barrier_off" not in names
    kept = record(machine.host)
    assert (kept["failed"], kept["writers_stopped"]) == (True, True)
    assert state(machine.host)["failed"]["release"] == TARGET.tag
    message = ended(machine.host)["message"]
    assert (
        "nothing of this run is undone: what its barrier_on stopped may still be "
        "stopped." in message
    )
    assert message.endswith(engine.HELD_NEXT)
    assert status(machine.host)["held_for_person"] is True
    assert status(machine.host)["running"] is None


def test_a_resume_asks_the_cheap_busy_before_it_prepares_anything():
    # #3616: --resume will install, so stage 2's cheap busy is its too; a
    # busy site defers it with the failed record kept (HT-R-046).
    machine = Machine()
    kept = failed_change(machine)
    machine.product.returns["busy"] = ["a send"]
    _, code = machine.update(target=EARLIER, kind=engine.RESUME)
    assert code == 75
    first = ["running_release", "recheck", "busy"]
    assert machine.product.names()[:3] == first
    assert "preflight" not in machine.product.names()
    assert "prune" not in machine.product.names()
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("deferred", "busy")
    assert record(machine.host) == kept


@pytest.mark.parametrize(
    ("hook", "outcome"), [("preflight", "refused"), ("busy", "deferred")]
)
def test_a_resume_that_does_not_get_far_keeps_the_record_failed(hook, outcome):
    # The record says the writers stopped; busy is asked all the same.
    machine = Machine()
    kept = failed_change(machine)
    assert kept["writers_stopped"] is True
    # Idle at stage 2's cheap busy (#3616), so stage 4's first decides.
    answers = ([], ["not now"]) if hook == "busy" else (["not now"],)
    machine.product.in_turn(hook, *answers)
    machine.update(target=EARLIER, kind=engine.RESUME)
    end = ended(machine.host)
    assert end["outcome"] == outcome
    if hook == "busy":
        assert machine.product.names().count("busy") == 2
    assert "The change's record stays marked failed" in end["message"]
    assert record(machine.host) == kept
    assert "barrier_off" not in machine.product.names()


def test_a_resume_that_reports_no_migration_keeps_what_the_record_says():
    machine = Machine()
    failed_change(machine)

    def report(context):
        context.report(migrations="none", background=True)
        raise engine.HookFailed("again")

    machine.product.during["change"] = report
    machine.update(target=EARLIER, kind=engine.RESUME)
    kept = record(machine.host)
    assert (kept["migrations"], kept["background"]) == ("partial", True)


@pytest.mark.parametrize(
    ("fields", "to", "said"),
    [
        ({}, RUNNING.tag, "never to example-v1.0.0"),
        # A tag that ends in no version is never compared, so refused.
        ({"to_release": "example-latest"}, TARGET.tag, "never to example-v1.1.0"),
    ],
)
def test_a_resume_never_goes_back_behind_the_failed_target(fields, to, said):
    machine = Machine()
    kept = failed_change(machine, **fields)
    _, code = machine.update(target=engine.Wanted(to), kind=engine.RESUME)
    assert code == 1
    assert said in ended(machine.host)["message"]
    assert record(machine.host) == kept
    assert "change" not in machine.product.names()


@pytest.mark.parametrize("runs", [NEWER.image, IMAGE + "f" * 64])
def test_a_resume_refuses_a_site_that_runs_another_release(runs):
    # #3577, HT-R-016: the scripted upgrade to a newer release, beside the
    # updater, or a restore of another; going on would change it back.
    machine = Machine()
    kept = failed_change(machine)
    machine.product.returns["running_release"] = runs
    _, code = machine.update(target=EARLIER, kind=engine.RESUME)
    assert code == 1
    message = ended(machine.host)["message"]
    assert f"{runs} runs, which the failed change neither went from nor to" in message
    assert "record the release that runs with --record-running." in message
    assert machine.product.names() == ["running_release", "notify"]
    assert record(machine.host) == kept
    assert status(machine.host)["held_for_person"] is True


def test_a_resume_goes_on_where_the_site_runs_the_failed_target():
    # The change got as far as the new release's containers.
    machine = Machine()
    failed_change(machine)
    machine.product.returns["running_release"] = TARGET.image
    assert machine.update(target=EARLIER, kind=engine.RESUME)[1] == 0
    # It goes on from the release the record went from, all the same.
    assert ("identify", RUNNING.image) in machine.releases.seen
    assert state(machine.host)["release"] == TARGET.tag


def test_a_resume_where_nothing_answers_what_runs_takes_the_record():
    machine = Machine()
    failed_change(machine)
    machine.product.raises["running_release"] = engine.HookFailed("web is down")
    assert machine.update(target=EARLIER, kind=engine.RESUME)[1] == 0
    checks = [e["message"] for e in events(machine.host) if e["event"] == "check"]
    assert (
        "What runs cannot be read (running_release: web is down.), so the failed "
        f"change's record names it: {RUNNING.tag}." in checks
    )


def test_a_resume_whose_record_names_another_image_is_refused():
    machine = Machine()
    failed_change(machine, from_image=TARGET.image)
    machine.product.raises["running_release"] = engine.HookFailed("web is down")
    _, code = machine.update(target=EARLIER, kind=engine.RESUME)
    assert code == 1
    message = ended(machine.host)["message"]
    assert "The failed change went from example-v1.0.0" in message
    assert "change" not in machine.product.names()


def test_a_resume_to_a_newer_release_installs_it():
    machine = Machine()
    failed_change(machine)
    _, code = machine.update(target=engine.Wanted(NEWER.tag), kind=engine.RESUME)
    assert code == 0
    assert ("change", NEWER, None) in machine.product.calls
    found = state(machine.host)
    # The first target's mark stays: only that release running clears it
    # (HT-R-032).
    assert found["release"] == NEWER.tag and found["failed"]["release"] == TARGET.tag
    assert record(machine.host) is None
    assert (
        ended(machine.host)["message"] == f"Updated from {RUNNING.tag} to {NEWER.tag}."
    )


def test_a_resume_to_a_newer_release_that_fails_names_it_in_the_record():
    # HT-R-046: the record names the release the resume tried, and that
    # release is marked failed (HT-R-032), not the one the change began.
    machine = Machine()
    failed_change(machine)
    machine.product.raises["health"] = engine.HookFailed("down")
    _, code = machine.update(target=engine.Wanted(NEWER.tag), kind=engine.RESUME)
    assert code == 2
    kept = record(machine.host)
    assert (kept["to_release"], kept["to_version"], kept["to_image"]) == (
        *(NEWER.tag, NEWER.version, NEWER.image),
    )
    assert (kept["from_release"], kept["failed"]) == (RUNNING.tag, True)
    mark = state(machine.host)["failed"]
    assert (mark["release"], mark["outcome"]) == (NEWER.tag, "left for a person")
    # And the next resume goes on to it, not back to the first target.
    machine.product.raises.clear()
    machine.releases.seen.clear()
    assert machine.update(target=EARLIER, kind=engine.RESUME)[1] == 0
    assert ("resolve", NEWER.tag, RUNNING.tag) in machine.releases.seen
    assert state(machine.host)["release"] == NEWER.tag


def test_a_resume_of_a_record_not_marked_failed_settles_it_first():
    # Undone: the resume is an update to the change's target.
    machine = Machine()

    def kill(context):
        raise Killed

    machine.product.during["backup"] = kill
    with pytest.raises(Killed):
        machine.update()
    machine.product.during.clear()
    machine.product.calls.clear()
    _, code = machine.update(target=EARLIER, kind=engine.RESUME)
    assert code == 0
    names = machine.product.names()
    assert names.index("barrier_off") < names.index("running_release")
    assert ("resolve", TARGET.tag, RUNNING.tag) in machine.releases.seen
    assert state(machine.host)["release"] == TARGET.tag


def test_an_unmarked_record_that_began_is_marked_and_then_resumed():
    machine = Machine()

    def kill(context):
        raise Killed

    machine.product.during["change"] = kill
    with pytest.raises(Killed):
        machine.update()
    machine.product.during.clear()
    machine.product.raises["undo"] = engine.HookFailed("it began")
    _, code = machine.update(target=EARLIER, kind=engine.RESUME)
    assert code == 0
    marks = [e["message"] for e in events(machine.host) if e["event"] == "mark"]
    said = "This run marked it so: undo: it began."
    assert any(text.startswith(said) for text in marks)
    assert record(machine.host) is None


def test_record_running_records_the_release_that_runs_and_nothing_else():
    machine = Machine(installed(TARGET))
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert code == 0
    # Seen to serve as that release before it is recorded, with or without
    # a failed record (#3577).
    assert machine.product.names() == ["running_release", "serving", "page"]
    assert machine.product.contexts["serving"].record is None
    assert ("named", DIGEST) in machine.releases.seen
    found = state(machine.host)
    assert (found["release"], found["example_image"], found["extra"]) == (
        RUNNING.tag,
        RUNNING.image,
        1,
    )
    # HT-R-033's second rule: the release a person went back from is
    # marked, so nothing installs it again by itself.
    assert found["failed"]["release"] == TARGET.tag
    assert found["failed"]["outcome"] == "rolled back from"
    assert "updater" not in found
    end = ended(machine.host)
    assert end["message"] == (
        f"Recorded {RUNNING.tag} as the release that runs. {TARGET.tag} is marked "
        "as rolled back from."
    )
    assert status(machine.host)["running"] == RUNNING.tag


@pytest.mark.parametrize("marked", [TARGET.tag, NEWER.tag])
def test_record_running_keeps_a_mark_of_the_same_or_a_newer_release(marked):
    machine = Machine(installed(TARGET))
    mark = {"release": marked, "time": "t", "step": "s", "outcome": "o"}
    statefiles.write_state(
        machine.host.durable(), FILES, state(machine.host) | {"failed": mark}
    )
    machine.update(target=EARLIER, kind=engine.RECORD)
    assert state(machine.host)["failed"] == mark


def test_record_running_without_a_failed_record_records_nothing_that_does_not_serve():
    # #3577: after pk-restore, say, with no failed record at all.
    machine = Machine(installed(TARGET))
    before = state(machine.host)
    machine.product.returns["serving"] = ["mail-dispatch is down"]
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert code == 1
    assert ended(machine.host)["message"] == (
        "It does not serve, so nothing is recorded (mail-dispatch is down)."
    )
    assert state(machine.host) == before


def test_record_running_without_serving_or_a_failed_record_records_all_the_same():
    machine = Machine(installed(TARGET))
    _, code = machine.update(target=EARLIER, kind=engine.RECORD, without=("serving",))
    assert code == 0
    assert state(machine.host)["release"] == RUNNING.tag


def killed_in_change(machine):
    """A run killed outright past the point of no return, then the next
    run, which marks its record failed (``undo`` says it began)."""

    def kill(context):
        raise Killed

    machine.product.during["change"] = kill
    with pytest.raises(Killed):
        machine.update()
    machine.product.during.clear()
    machine.product.raises["undo"] = engine.HookFailed("it began")
    assert machine.update()[1] == 1
    machine.product.raises.clear()
    machine.product.calls.clear()


def test_record_running_after_a_rollback_marks_the_target_it_went_back_from():
    # #3577, HT-R-033's second rule: a change killed past the point of no
    # return, marked failed by the next run, then the scripted rollback (the
    # fake runs the old release) and --record-running. state.json still
    # names the old release, so only the record names the one gone back
    # from; nothing may install it again by itself.
    machine = Machine()
    killed_in_change(machine)
    assert "failed" not in state(machine.host)
    began = record(machine.host)["time"]
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert code == 0
    mark = state(machine.host)["failed"]
    # Its update did not finish, which is a failure (#3835).
    assert (mark["release"], mark["step"], mark["outcome"]) == (
        *(TARGET.tag, "change", "failed, then rolled back from"),
    )
    assert mark["time"] == began
    assert record(machine.host) is None
    assert ended(machine.host)["message"] == (
        f"Recorded {RUNNING.tag} as the release that runs. {TARGET.tag} is marked "
        "as failed, then rolled back from. The failed change's record, "
        f"{FILES.changing}, is removed."
    )


@pytest.mark.parametrize("time", ["yesterday", "2099-01-01T00:00:00Z"])
def test_a_mark_never_takes_a_time_the_portal_cannot_use(time):
    """#3835: a record's time that is none, or still to come (a clock that
    ran ahead), gives way to now."""
    machine = Machine()
    killed_in_change(machine)
    damaged = record(machine.host) | {"time": time}
    statefiles.write_changing(machine.host.durable(), FILES, damaged)
    assert machine.update(target=EARLIER, kind=engine.RECORD)[1] == 0
    mark = state(machine.host)["failed"]
    assert mark["time"] == engine.timestamp(machine.host.now())
    assert mark["outcome"] == "failed, then rolled back from"


@pytest.mark.parametrize("before", ["rolled back from", "left for a person"])
def test_a_failure_replaces_only_a_deliberate_rollbacks_mark(before):
    """#3835: the release was gone back from on purpose, then tried again
    and killed part-way: that failure is not hidden by the older mark."""
    machine = Machine()
    killed_in_change(machine)
    mark = {"release": TARGET.tag, "time": "t", "step": "s", "outcome": before}
    statefiles.write_state(
        machine.host.durable(), FILES, state(machine.host) | {"failed": mark}
    )
    assert machine.update(target=EARLIER, kind=engine.RECORD)[1] == 0
    found = state(machine.host)["failed"]
    if before == "rolled back from":
        assert found["outcome"] == "failed, then rolled back from"
    else:
        assert found == mark


def test_record_running_marks_the_newer_target_of_a_resume_cut_short():
    machine = Machine()
    killed_in_change(machine)

    def kill(context):
        raise Killed

    machine.product.during["change"] = kill
    with pytest.raises(Killed):
        machine.update(target=engine.Wanted(NEWER.tag), kind=engine.RESUME)
    machine.product.during.clear()
    assert record(machine.host)["to_release"] == NEWER.tag
    assert machine.update(target=EARLIER, kind=engine.RECORD)[1] == 0
    assert state(machine.host)["failed"]["release"] == NEWER.tag


def test_record_running_gives_serving_the_failed_record():
    machine = Machine()
    kept = failed_change(machine)
    machine.update(target=EARLIER, kind=engine.RECORD)
    assert machine.product.contexts["serving"].record == kept


def test_record_running_clears_the_mark_of_the_release_it_records():
    machine = Machine()
    mark = {"release": RUNNING.tag, "time": "t", "step": "s", "outcome": "o"}
    statefiles.write_state(
        machine.host.durable(), FILES, state(machine.host) | {"failed": mark}
    )
    machine.update(target=EARLIER, kind=engine.RECORD)
    assert "failed" not in state(machine.host)
    assert "Its failed mark is cleared." in ended(machine.host)["message"]


def test_record_running_removes_a_failed_record_once_the_site_serves():
    machine = Machine()
    failed_change(machine)
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert code == 0
    assert machine.product.names() == ["running_release", "serving", "page"]
    assert machine.product.calls[1] == ("serving", RUNNING)
    assert record(machine.host) is None
    assert status(machine.host)["held_for_person"] is False
    assert "The failed change's record" in ended(machine.host)["message"]
    assert machine.update()[1] == 0


@pytest.mark.parametrize(
    ("module", "said"),
    [
        ({"returns": ["web is down"]}, "It does not serve, so"),
        ({"returns": None}, "no answer"),
        ({"without": ("serving",)}, "Nothing checks that the site serves as"),
    ],
)
def test_record_running_keeps_a_failed_record_while_the_site_does_not_serve(
    module, said
):
    machine = Machine()
    kept = failed_change(machine)
    before = state(machine.host)
    if "returns" in module:
        machine.product.returns["serving"] = module["returns"]
    without = module.get("without", ())
    _, code = machine.update(target=EARLIER, kind=engine.RECORD, without=without)
    assert code == 1
    assert said in ended(machine.host)["message"]
    assert record(machine.host) == kept and state(machine.host) == before
    assert status(machine.host)["held_for_person"] is True


def test_record_running_refuses_a_release_it_cannot_verify():
    machine = Machine(installed(TARGET))
    machine.releases.refuse["named"] = "not signed"
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert code == 1
    assert ended(machine.host)["message"] == "The release that runs: not signed."
    assert state(machine.host)["release"] == TARGET.tag


def test_record_running_needs_a_state_json_to_record_in():
    machine = Machine()
    machine.host.durable().remove(FILES.state)
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert code == 1
    assert "records the running release only in one" in ended(machine.host)["message"]
    assert machine.releases.seen == []


def test_record_running_first_undoes_a_change_cut_short_before_it_began():
    machine = Machine()

    def kill(context):
        raise Killed

    machine.product.during["quiesce"] = kill
    with pytest.raises(Killed):
        machine.update()
    machine.product.during.clear()
    machine.product.calls.clear()
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert code == 0
    assert machine.product.names() == [
        *("barrier_off", "running_release", "serving", "page")
    ]
    assert record(machine.host) is None


# The site's check through HTTPS (HT-R-027, #3661): ``https.check``'s own
# tries and words are ``test_https``'s.


def of_page(machine):
    """What the log says of the check: each event's kind and message."""
    found = [each for each in events(machine.host) if each["step"] == "page"]
    return [(e["event"], e["message"]) for e in found if e["event"] != "end"]


def test_record_running_asks_a_site_that_answers_once():
    machine = Machine()
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert code == 0
    # The first line before the check begins, so that a run killed in it
    # shows where (HT-R-030).
    assert of_page(machine) == [
        ("step", "page begins."),
        ("check", f"The site answers through HTTPS on this host: {PAGE}."),
    ]
    assert [argv[-1] for argv in machine.host.curl.calls] == [PAGE]
    # Without the hook nothing is asked, and nothing said.
    machine = Machine()
    without = {"without": ("health", "page"), "covers": {"change": ("health",)}}
    _, code = machine.update(target=EARLIER, kind=engine.RECORD, **without)
    assert code == 0
    assert of_page(machine) == [] and machine.host.curl.calls == []


def unanswered(machine):
    """The site answers 503 to the end."""
    machine.host.curl.defaults[PAGE] = scripted(code=b"503")


def unstoppable(machine):
    """The site's curl call cannot be stopped."""
    machine.host.curl.defaults[PAGE] = scripted(raises=Unfinished("asking"))


MAYBE_DOWN = "Warning: visitors may not be able to open the site. "
UNKNOWN = "Warning: this run could not check whether visitors can open the site. "


@pytest.mark.parametrize(
    ("trouble", "warning"),
    [
        (unanswered, f"{MAYBE_DOWN}{PAGE} failed the check: it answered HTTP 503"),
        (
            lambda m: m.product.raises.update(page=engine.HookFailed("no settings")),
            f"{UNKNOWN}page: no settings.",
        ),
        (
            lambda m: m.product.returns.update(page=None),
            f"{UNKNOWN}asking for None: not a page of a site by its public name.",
        ),
        (unstoppable, f"{UNKNOWN}the run did not finish: asking could not be"),
    ],
    ids=["503", "refuses", "no address", "curl stuck"],
)
def test_record_running_warns_of_a_site_that_fails_the_check_and_records(
    trouble, warning
):
    machine = Machine()
    failed_change(machine)
    trouble(machine)
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert (code, ended(machine.host)["outcome"]) == (0, "done")
    (warned,) = [text for kind, text in of_page(machine) if kind == "warning"]
    assert warned.startswith(warning)
    # Said before the write, so it promises none.
    assert "This does not stop the release from being recorded. " in warned
    # Recorded, the failed record gone and the site no longer held, and the
    # last line as ever.
    assert state(machine.host)["release"] == RUNNING.tag
    assert record(machine.host) is None
    assert status(machine.host)["held_for_person"] is False
    end = ended(machine.host)
    assert end["message"].startswith(f"Recorded {RUNNING.tag} as the release that runs")
    assert end["step"] is None


def test_record_running_does_not_ask_a_site_that_does_not_serve():
    machine = Machine()
    machine.product.returns["serving"] = ["web is down"]
    assert machine.update(target=EARLIER, kind=engine.RECORD)[1] == 1
    assert "page" not in machine.product.names() and machine.host.curl.calls == []


def test_a_signal_between_two_tries_ends_record_running_with_nothing_recorded():
    machine = Machine()
    kept, before = failed_change(machine), state(machine.host)
    unanswered(machine)
    machine.host.curl.calls.clear()

    def signalled(context):
        machine.fake.signals_at.append((machine.fake.clock + 7, signal.SIGINT))

    machine.product.during["page"] = signalled
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert (code, ended(machine.host)["outcome"]) == (130, "interrupted")
    assert len(machine.host.curl.calls) == 2
    assert record(machine.host) == kept and state(machine.host) == before


def test_a_signal_is_not_lost_when_the_call_it_stops_cannot_be_stopped():
    # The supervisor then raises ``Unfinished``, which hides the signal.
    machine = Machine()
    kept, before = failed_change(machine), state(machine.host)
    unstoppable(machine)
    machine.product.during["page"] = lambda context: machine.fake.handler(
        signal.SIGTERM
    )
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert (code, ended(machine.host)["outcome"]) == (143, "interrupted")
    assert record(machine.host) == kept and state(machine.host) == before


def test_a_state_json_that_cannot_be_written_is_not_blamed_on_the_check(monkeypatch):
    machine = Machine()

    def full(*given):
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(statefiles, "write_state", full)
    assert machine.update(target=EARLIER, kind=engine.RECORD)[1] == 1
    end = ended(machine.host)
    assert end["step"] == "record"
    assert end["message"] == "record failed (No space left on device)."


def test_an_update_fails_on_a_site_that_does_not_answer_and_goes_back():
    machine = Machine()
    unanswered(machine)
    _, code = machine.update()
    assert code == 2
    # Before ``health`` and ``resume``; each try but the last is noted.
    after = machine.product.names()[WHOLE.index("page") :]
    assert after == ["page", "rollback", "barrier_off", "notify"]
    assert ended(machine.host)["message"].startswith(
        f"The new release does not serve: {PAGE} failed the check: "
    )
    mark = state(machine.host)["failed"]
    assert (mark["step"], mark["outcome"]) == ("page", "rolled back")
    # A minute of tries, as the runbook says.
    assert len(machine.host.curl.calls) == 13
    assert [kind for kind, _ in of_page(machine)] == ["step"] + ["note"] * 12


def test_an_update_whose_change_makes_the_check_is_not_checked_again():
    # HT-R-047: Stewardship's host half makes it; the hook is for
    # ``--record-running``.
    machine = Machine()
    unanswered(machine)
    covers = {"change": ("health",)}
    assert machine.update(without=("health",), covers=covers)[1] == 0
    assert "page" not in machine.product.names() and machine.host.curl.calls == []


# Updating itself first (HT-R-048 to HT-R-052, #3584): the target's
# verified record offers a newer updater, which the run proves, swaps in
# and execs, the locks kept.
OWN = PurePosixPath("/usr/local/sbin/parishkit-example-update")
PREVIOUS = PurePosixPath("/usr/local/sbin/parishkit-example-update.previous")
SELF = ("/usr/bin/python3", "-IS", str(OWN))
OLD, NEW = b"PK the running updater", b"PK the target's updater"
UNIT = "parishkit-example-update.service"
UNITS = {UNIT: "[Service]\nTimeoutStopSec=900\nKillMode=mixed\n"}


def offering(data=NEW, handoffs=(1,), named=True, release=NEWER):
    """``release`` with a verified record naming its updater, with the
    sha256 of ``data``, taking the hand-off numbers ``handoffs`` (or
    naming none, unless ``named``)."""
    updater = {
        "path": "/usr/share/example/update",
        "sha256": hashlib.sha256(data).hexdigest(),
        "release": release.tag,
        "handoffs": list(handoffs),
    }
    found = releases.Record(
        version=release.version,
        image=release.image,
        min_from=RUNNING.version,
        updater=updater if named else None,
        paired={},
        prerequisites=(),
        schema_change=None,
        unread=(),
        unknown=(),
        sha256="d" * 64,
    )
    return dataclasses.replace(release, record=found)


def self_test(host, release=NEWER.tag, code=0, calls=None):
    """The host's Python answering the self-test as ``release``'s updater
    would, with ``code``; each call noted in ``calls``."""
    line = {"self_test": 1, "release": release, "handoffs": [1]}
    output = (json.dumps(line | {"cosign_pinned": True}) + "\n").encode()

    def run(argv, call):
        if calls is not None:
            calls.append(call)
        return ended_as(Outcome(code, output), call)

    host.programs["/usr/bin/python3"] = run


def updating(fake=None):
    """A machine whose installed updater is ``OLD``, the one that runs,
    with ``NEW`` where the product takes the target's updater out to and
    the self-test answering."""
    machine = Machine(fake=fake)
    machine.host.plant(OWN, OLD, mode=0o755)
    machine.host.plant(TAKEN, NEW, mode=0o644)
    machine.host.plant_dir(UNIT_DIR)
    self_test(machine.host)
    return machine


def at_exec(machine):
    """What the world is when the run execs the new updater: filled in by
    the fake's ``replace``."""
    seen = {}

    def look(argv, keep):
        host = machine.host
        seen["argv"], seen["keep"] = tuple(argv), tuple(keep)
        seen["installed"], seen["previous"] = host.read(OWN), host.read(PREVIOUS)
        seen["record"] = json.loads(host.read(FILES.handoff))
        exclusive = [
            fd for held in host.locks.values() for fd, ex in held.items() if ex
        ]
        seen["locked"] = sorted(exclusive)
        seen["hooks"] = machine.product.names()
        seen["ready"] = list(machine.releases.ready)
        seen["read"] = [each[3] for each in host._handles.values() if each[1] == "read"]

    machine.fake.on_replace = look
    return seen


def test_a_newer_updater_is_proved_swapped_in_and_handed_the_run_with_the_locks():
    machine = updating()
    seen = at_exec(machine)
    target = offering()
    with pytest.raises(Execed):
        machine.update(target=target, launcher=SELF, now=True, run_id="run-s")
    # The new updater is installed, the old one kept as the previous copy.
    assert (seen["installed"], seen["previous"]) == (NEW, OLD)
    # Nothing of the site was touched: stage 2's cheap busy (#3616), no
    # preflight, no images but the product's own, with the updater taken
    # out of it; prune and the disk check first; the working directory
    # gone before the exec.
    assert seen["hooks"] == ["running_release", "busy", "prune", "disk_needs"]
    offer = target.record.updater
    assert ("fetch", target, [target.image], offer) in machine.releases.seen
    assert seen["ready"][-1][0] == "end"
    # The file the run was started from is closed by then (#3636).
    assert seen["read"] == []
    # The exec: the interpreter and options it ran with, the installed
    # path, and the three locks it holds, which it keeps across it.
    fds = seen["record"]["locks"]
    assert seen["argv"] == (
        *SELF[:-1],
        str(OWN),
        "handoff",
        "run-s",
        "--locks",
        ",".join(map(str, fds)),
    )
    assert seen["keep"] == tuple(fds) and len(fds) == 3
    assert set(fds) <= set(seen["locked"])
    to = {"release": NEWER.tag, "sha256": hashlib.sha256(NEW).hexdigest()}
    assert seen["record"] == {
        "handoff": 1,
        "run": "run-s",
        "time": seen["record"]["time"],
        "options": {"arguments": ["--now"]},
        "target": {"release": NEWER.tag, "sha256": "d" * 64},
        "from": UPDATER,
        "to": to,
        "pid": PID,
        "start_time": START_TIME,
        "locks": fds,
    }
    replaced = machine.fake.kinds("replace")
    assert replaced == [("replace", seen["argv"], {"LANG": "C"}, tuple(fds))]


def test_the_new_updater_takes_over_from_the_record_the_old_one_wrote():
    # The two sides held to each other: the record the sending side wrote
    # is the one the receiving side accepts, with the locks it was given.
    machine = updating()
    seen = at_exec(machine)
    target = offering()
    with pytest.raises(Execed):
        machine.update(target=target, launcher=SELF, now=True, run_id="run-s")
    store = machine.host.durable()
    fake = Handed()
    paths = (SERVER_LOCK, EXAMPLE.locks.intent, EXAMPLE.locks.deployment)
    for fd, path in zip(seen["keep"], paths, strict=True):
        fake.inherited[fd] = (store.lstat(path), frozenset({"exclusive"}))
    after = Machine(machine.host, fake)
    to = seen["record"]["to"]
    given = handoff.Handoff(seen["keep"], START_TIME)
    _, code = after.update(
        target=target, run_id="run-s", handoff=given, updater=to, launcher=SELF
    )
    assert code == 0
    assert state(machine.host)["updater"] == to
    assert state(machine.host)["release"] == NEWER.tag
    assert machine.host.read(FILES.handoff) is None
    assert "preflight" in after.product.names()


def test_a_new_updater_that_then_refuses_is_kept():
    # #3523's Q2: the newer updater stays, whatever its run then decides.
    machine = updating()
    seen = at_exec(machine)
    target = offering()
    with pytest.raises(Execed):
        machine.update(target=target, launcher=SELF, now=True, run_id="run-s")
    store = machine.host.durable()
    fake = Handed()
    paths = (SERVER_LOCK, EXAMPLE.locks.intent, EXAMPLE.locks.deployment)
    for fd, path in zip(seen["keep"], paths, strict=True):
        fake.inherited[fd] = (store.lstat(path), frozenset({"exclusive"}))
    after = Machine(machine.host, fake)
    after.product.returns["preflight"] = ["not now"]
    given = handoff.Handoff(seen["keep"], START_TIME)
    to = seen["record"]["to"]
    _, code = after.update(
        target=target, run_id="run-s", handoff=given, updater=to, launcher=SELF
    )
    assert code == 1
    assert machine.host.read(OWN) == NEW
    assert state(machine.host)["updater"] == to
    assert state(machine.host)["release"] == RUNNING.tag


def test_a_cheap_busy_that_fails_still_hands_over_and_the_new_one_asks_again():
    # *Proposed, #3616*: a failed cheap busy defers nothing, so for a
    # product whose prune still works, a running release that the old
    # updater's ``busy`` cannot read still reaches the new updater, whose
    # stage 2 asks again (HT-R-048), here busy. (Stewardship's prune
    # refuses a release too old for its busy query first.)
    machine = updating()
    seen = at_exec(machine)
    target = offering()
    machine.product.raises["busy"] = engine.HookFailed("too old")
    with pytest.raises(Execed):
        machine.update(target=target, launcher=SELF, now=True, run_id="run-s")
    assert seen["hooks"] == ["running_release", "busy", "prune", "disk_needs"]
    store = machine.host.durable()
    fake = Handed()
    paths = (SERVER_LOCK, EXAMPLE.locks.intent, EXAMPLE.locks.deployment)
    for fd, path in zip(seen["keep"], paths, strict=True):
        fake.inherited[fd] = (store.lstat(path), frozenset({"exclusive"}))
    after = Machine(machine.host, fake)
    after.product.returns["busy"] = ["a send"]
    given = handoff.Handoff(seen["keep"], START_TIME)
    to = seen["record"]["to"]
    _, code = after.update(
        target=target, run_id="run-s", handoff=given, updater=to, launcher=SELF
    )
    assert code == 75
    assert after.product.names() == ["running_release", "busy"]
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("deferred", "busy")
    # The run was taken over (HT-R-050), the new updater kept (#3523's Q2).
    assert machine.host.read(OWN) == NEW
    assert state(machine.host)["updater"] == to
    assert machine.host.read(FILES.handoff) is None


def test_a_handed_over_run_asks_the_cheap_busy_again():
    # The new updater starts again at stage 1 (HT-R-048), its cheap busy
    # included (#3616).
    machine = handed_over()
    machine.product.returns["busy"] = ["a sign-in"]
    given = handoff.Handoff(HANDED, START_TIME)
    _, code = machine.update(run_id="run-h", handoff=given)
    assert code == 75
    assert machine.product.names() == ["running_release", "busy"]
    assert ended(machine.host)["step"] == "busy"
    assert state(machine.host)["updater"] == UPDATER


def test_record_running_and_install_self_never_ask_busy():
    # #3616: neither installs a release, so stage 2's cheap busy is not
    # theirs, and a busy site does not put them off.
    machine = Machine(installed(TARGET))
    machine.product.returns["busy"] = ["a send"]
    _, code = machine.update(target=EARLIER, kind=engine.RECORD)
    assert code == 0
    assert machine.product.names() == ["running_release", "serving", "page"]
    machine = installing()
    machine.product.returns["busy"] = ["a send"]
    systemd(machine.host, "", [])
    assert install_self(machine, units=UNITS) == 0
    assert machine.product.names() == []


def test_a_run_its_policy_lets_only_check_never_asks_busy():
    # #3616: the cheap busy comes after the policy's ``installs``, so a
    # run that may only check (installing off, or held) asks it nothing.
    class OnlyChecks(TimerRun):
        def installs(self, target):
            return "Installing is turned off"

    machine = Machine()
    machine.product.returns["busy"] = ["a send"]
    _, code = machine.update(timing=OnlyChecks())
    assert code == 75
    assert machine.product.names() == ["running_release"]
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("deferred", "policy")


@pytest.mark.parametrize(
    ("target", "said"),
    [
        (offering(handoffs=(2,)), "does not accept this one's hand-off number, 1"),
        (offering(named=False), "its release record names no updater"),
        (
            offering(data=b"another", release=TARGET),
            "names another updater of this release",
        ),
    ],
)
def test_an_updater_that_cannot_be_the_next_refuses_with_nothing_copied(target, said):
    machine = updating()
    _, code = machine.update(target=target, launcher=SELF)
    assert code == 1
    assert said in ended(machine.host)["message"]
    assert not [seen for seen in machine.releases.seen if seen[0] == "fetch"]
    assert machine.product.names() == ["running_release", "busy", "notify"]
    assert machine.host.read(OWN) == OLD
    assert machine.host.read(FILES.handoff) is None
    assert status(machine.host)["notified"]["cause"] == "self-update"
    # The same refusal again is not notified again.
    machine.product.calls.clear()
    machine.update(target=target, launcher=SELF)
    assert notices(machine) == []


def test_the_fetch_has_one_cause_in_a_run_that_hands_over_and_in_an_ordinary_one():
    # *Proposed, #3623*: the same pull or signature may fail in either, so
    # it is notified once across both. An updater before this recorded
    # "self-update" for the hand-over's: it is told once more, then not.
    machine = updating()
    machine.releases.refuse["fetch"] = "not signed"
    store = machine.host.durable()
    old = {"notified": {"cause": "self-update", "release": NEWER.tag}}
    statefiles.write_status(store, FILES, old)
    assert len(again(machine, target=offering(), launcher=SELF)) == 1
    assert ended(machine.host)["step"] == "self-update"
    assert cause(machine) == "fetch: failed"
    assert again(machine, target=offering(), launcher=SELF) == []
    assert again(machine, target=NEWER, updater={"release": NEWER.tag}) == []
    assert ended(machine.host)["step"] == "images"


def test_an_exec_that_returns_is_refused_and_notified():
    # *Proposed, #3623*: not expected of any exec, but a run it left going
    # on must not end unseen.
    machine = updating()
    machine.fake.replace = lambda *given: None
    _, code = machine.update(target=offering(), launcher=SELF)
    (notice,) = notices(machine)
    assert (code, notice.outcome, notice.step) == (1, "refused", "self-update")
    assert notice.message == "The exec of the new updater returned."
    assert cause(machine) == "self-update"


def test_a_running_updater_that_cannot_be_read_is_notified_once():
    # *Proposed, #3623*: a target of its own release needs its sha256.
    machine = updating()
    machine.host.plant(OWN, OLD, mode=0o777)
    given = {"target": offering(release=TARGET), "launcher": SELF}
    given["updater"] = {"release": TARGET.tag}
    (notice,) = again(machine, **given)
    assert "cannot be read" in notice.message
    assert cause(machine) == "updater: failed"
    assert again(machine, **given) == []


def test_a_target_of_this_updaters_own_release_copies_no_updater():
    # The running updater installs it itself: copy-out only when needed.
    machine = updating()
    target = offering(release=TARGET)
    target.record.updater["sha256"] = UPDATER["sha256"]
    _, code = machine.update(target=target, launcher=SELF)
    assert code == 0
    fetches = [seen for seen in machine.releases.seen if seen[0] == "fetch"]
    assert len(fetches) == 1 and len(fetches[0]) == 3
    assert machine.host.read(OWN) == OLD
    assert not machine.fake.kinds("replace")


def test_a_self_test_that_fails_keeps_the_old_updater_and_the_site():
    machine = updating()
    self_test(machine.host, code=1)
    _, code = machine.update(target=offering(), launcher=SELF)
    assert code == 1
    said = ended(machine.host)["message"]
    assert said.startswith(f"The updater could not update itself to {NEWER.tag}")
    assert "The site runs example-v1.0.0, unchanged by this run." in said
    assert machine.host.read(OWN) == OLD
    assert machine.host.names(OWN.parent) == [OWN.name]
    assert machine.host.read(FILES.handoff) is None
    assert machine.product.names() == [
        "running_release",
        "busy",
        "prune",
        "disk_needs",
        "notify",
    ]
    assert state(machine.host)["release"] == RUNNING.tag


def test_an_exec_that_fails_puts_the_old_updater_back():
    machine = updating()
    machine.fake.fail_replace = PermissionError(errno.EACCES, "Permission denied")
    _, code = machine.update(target=offering(), launcher=SELF)
    assert code == 1
    said = ended(machine.host)["message"]
    assert "at exec: Permission denied" in said
    assert f"The updater before it is back at {OWN}." in said
    assert machine.host.read(OWN) == OLD
    assert machine.host.read(FILES.handoff) is None
    assert state(machine.host)["release"] == RUNNING.tag


def test_a_self_update_first_removes_leftovers_beside_the_updater():
    # Review A's P3: what writes cut short left beside the installed
    # updater goes before a self-update writes there (R-DUR-26).
    machine = updating()
    leftover = OWN.parent / f".{OWN.name}.{'1' * 16}.tmp"
    machine.host.plant(leftover, b"PK cut short")
    machine.fake.fail_replace = PermissionError(errno.EACCES, "Permission denied")
    machine.update(target=offering(), launcher=SELF)
    assert machine.host.read(leftover) is None
    assert machine.host.read(OWN) == OLD


def test_an_exec_that_fails_with_a_signal_pending_is_still_undone_and_said():
    # Review A's P3-1: the TERM counted as the signals are unblocked must
    # not stop the read that puts the old updater back.
    machine = updating()
    machine.fake.fail_replace = PermissionError(errno.EACCES, "Permission denied")
    machine.fake.pending = signal.SIGTERM
    _, code = machine.update(target=offering(), launcher=SELF)
    assert code == 128 + signal.SIGTERM
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("refused", "self-update")
    assert "at exec: Permission denied" in end["message"]
    assert f"The updater before it is back at {OWN}." in end["message"]
    assert machine.host.read(OWN) == OLD
    assert machine.host.read(FILES.handoff) is None
    assert status(machine.host)["notified"]["cause"] == "self-update"


def test_a_self_update_that_fails_in_a_resume_says_the_site_is_held():
    # Review A's P3-7: in a resume the site is as the failed change left it.
    machine = updating()
    failed_change(machine)
    self_test(machine.host, code=1)
    _, code = machine.update(target=offering(), kind=engine.RESUME, launcher=SELF)
    assert code == 1
    said = ended(machine.host)["message"]
    assert said.startswith(f"The updater could not update itself to {NEWER.tag}")
    assert "held for a person" in said
    assert "unchanged by this run" in said
    assert "The site runs" not in said
    assert record(machine.host)["failed"] is True


def test_a_signal_before_the_swap_undoes_the_self_update():
    machine = updating()

    def run(argv, call):
        # The self-test answers, and a TERM is counted meanwhile.
        machine.fake.handler(signal.SIGTERM)
        return ended_as(Outcome(0, answer), call)

    line = {"self_test": 1, "release": NEWER.tag, "handoffs": [1]}
    answer = (json.dumps(line | {"cosign_pinned": True}) + "\n").encode()
    machine.host.programs["/usr/bin/python3"] = run
    machine.update(target=offering(), launcher=SELF)
    end = ended(machine.host)
    assert (end["outcome"], end["step"]) == ("interrupted", "self-update")
    assert machine.host.read(OWN) == OLD
    assert machine.host.names(OWN.parent) == [OWN.name]
    assert machine.host.read(FILES.handoff) is None
    assert not machine.fake.kinds("replace")


class TimerRun:
    """A timer's run whose policy lets everything by."""

    timer, loaded = True, None

    def kept(self, run):
        """Nothing to keep."""

    def timed(self, run):
        """Never put off."""

    def asleep(self, run):
        """Docker always runs."""

    def installs(self, target):
        """Every target may be installed."""

    def last_look(self, run):
        """Nothing changed meanwhile."""

    def off(self):
        return True

    def turn(self):
        return None

    def night(self):
        return None


def systemd(host, limits, calls):
    """systemd answering ``show`` with ``limits`` and every reload, each
    call noted in ``calls``."""

    def run(argv, call):
        calls.append(tuple(argv[1:]))
        output = limits.encode() if argv[1] == "show" else b""
        return ended_as(Outcome(0, output), call)

    host.programs["/usr/bin/systemctl"] = run


@pytest.mark.parametrize(
    ("limits", "deferred"),
    [
        ("TimeoutStopUSec=15min\nKillMode=mixed\n", False),
        ("TimeoutStopUSec=1min 30s\nKillMode=mixed\n", True),
        ("TimeoutStopUSec=15min\nKillMode=control-group\n", True),
        ("TimeoutStopUSec=soon\nKillMode=mixed\n", True),
    ],
)
def test_a_handed_over_timer_run_under_shorter_limits_installs_units_and_defers(
    limits, deferred
):
    # #3523's Q3: the run lives in the old updater's unit; with less time
    # or another stop than the new one's, it puts the new units in and
    # ends deferred, nothing stopped, for the next firing.
    machine = handed_over()
    machine.host.plant_dir(UNIT_DIR)
    calls = []
    systemd(machine.host, limits, calls)
    given = handoff.Handoff(HANDED, START_TIME)
    _, code = machine.update(
        run_id="run-h", handoff=given, timing=TimerRun(), units=UNITS
    )
    unit = machine.host.read(UNIT_DIR / UNIT)
    assert unit == UNITS[UNIT].encode()
    assert calls == [
        ("show", "--property=TimeoutStopUSec", "--property=KillMode", UNIT),
        ("daemon-reload",),
    ]
    assert state(machine.host)["updater"] == UPDATER
    if deferred:
        assert code == engine.STATUS["deferred"]
        assert ended(machine.host)["outcome"] == "deferred"
        assert "quiesce" not in machine.product.names()
    else:
        assert code == 0
        assert "quiesce" in machine.product.names()


def test_a_handed_over_run_by_hand_installs_units_without_asking_their_limits():
    machine = handed_over()
    calls = []
    systemd(machine.host, "", calls)
    machine.host.plant(UNIT_DIR / UNIT, UNITS[UNIT].encode(), mode=0o644)
    given = handoff.Handoff(HANDED, START_TIME)
    _, code = machine.update(run_id="run-h", handoff=given, units=UNITS)
    # Units already as this updater's: nothing written, nothing reloaded.
    assert (code, calls) == (0, [])


def systemd_answers(host, answers, calls):
    """systemd answering each call with the next of ``answers`` (an exit
    status and what it writes; the last kept for every call after),
    each call noted in ``calls``."""

    def run(argv, call):
        calls.append(tuple(argv[1:]))
        code, output = answers.pop(0) if len(answers) > 1 else answers[0]
        return ended_as(Outcome(code, output), call)

    host.programs["/usr/bin/systemctl"] = run


SHORT = (0, b"TimeoutStopUSec=1min 30s\nKillMode=mixed\n")
LONG = (0, b"TimeoutStopUSec=15min\nKillMode=mixed\n")
NO_BUS = (1, b"Failed to connect to bus")


@pytest.mark.parametrize(
    ("first", "written"),
    # No answer to ``show``: nothing written. A reload that fails: the
    # units written, but systemd still has the old ones.
    [([NO_BUS], False), ([SHORT, NO_BUS], True)],
)
def test_units_a_take_over_could_not_put_in_are_tried_again_by_the_next_run(
    first, written
):
    # Review A's and B's P2-1: the take-over's units refused, notified;
    # the next run that installs puts them in, has them read again and
    # defers, under no unit with less than its own; the one after goes on.
    machine = handed_over()
    machine.host.plant_dir(UNIT_DIR)
    calls = []
    systemd_answers(machine.host, list(first), calls)
    given = handoff.Handoff(HANDED, START_TIME)
    _, code = machine.update(
        run_id="run-h", handoff=given, timing=TimerRun(), units=UNITS
    )
    end = ended(machine.host)
    assert (code, end["outcome"], end["step"]) == (1, "refused", "units")
    assert "The next run that installs a release tries again" in end["message"]
    assert status(machine.host)["notified"]["cause"] == "units"
    assert len(notices(machine)) == 1
    assert state(machine.host)["updater"] == UPDATER
    assert machine.host.read(FILES.handoff) is None
    assert (machine.host.read(UNIT_DIR / UNIT) is not None) is written
    # The next firing: an ordinary run, still under the old unit.
    calls.clear()
    systemd_answers(machine.host, [SHORT], calls)
    machine.product.calls.clear()
    _, code = machine.update(timing=TimerRun(), units=UNITS)
    assert code == engine.STATUS["deferred"]
    assert ended(machine.host)["step"] == "units"
    assert machine.host.read(UNIT_DIR / UNIT) == UNITS[UNIT].encode()
    assert calls == [
        ("show", "--property=TimeoutStopUSec", "--property=KillMode", UNIT),
        ("daemon-reload",),
    ]
    assert "quiesce" not in machine.product.names()
    # A deferral with the units in already is notified, but this one is the
    # same trouble as the refusal before it: not sent again.
    assert notices(machine) == []
    # The firing after it runs under the new unit and goes on.
    calls.clear()
    systemd_answers(machine.host, [LONG], calls)
    _, code = machine.update(timing=TimerRun(), units=UNITS)
    assert code == 0
    assert "quiesce" in machine.product.names()
    assert calls == [
        ("show", "--property=TimeoutStopUSec", "--property=KillMode", UNIT)
    ]


def test_a_units_deferral_that_puts_them_in_drops_the_refusal_notified():
    # Review A P3-3 (#3619): a timer's run that puts in the units an
    # updater's upgrade brought, and defers, names no cause and writes a
    # last check of its own (HT-R-031): it drops the refusal notified, so
    # the same refusal after it is notified once more.
    machine = Machine()
    machine.host.plant_dir(UNIT_DIR)
    machine.product.returns["preflight"] = ["no uploader line"]
    calls = []
    systemd_answers(machine.host, [LONG], calls)
    machine.update(units=UNITS)
    assert cause(machine) == "preflight"
    machine.host.plant(UNIT_DIR / UNIT, b"[Service]\n", mode=0o644)
    systemd_answers(machine.host, [SHORT], calls)
    _, code = machine.update(timing=TimerRun(), units=UNITS)
    assert (code, ended(machine.host)["step"]) == (75, "units")
    assert "notified" not in status(machine.host)
    systemd_answers(machine.host, [LONG], calls)
    machine.update(units=UNITS)
    assert len(notices(machine)) == 2


def test_a_unit_that_gives_less_with_its_units_in_is_notified_once():
    # A drop-in, say: the units are this updater's, yet the unit gives less.
    # Each firing reads them again and defers; a person is told once.
    machine = Machine()
    machine.host.plant_dir(UNIT_DIR)
    machine.host.plant(UNIT_DIR / UNIT, UNITS[UNIT].encode(), mode=0o644)
    calls = []
    systemd_answers(machine.host, [SHORT], calls)
    for _ in range(2):
        _, code = machine.update(timing=TimerRun(), units=UNITS)
        assert code == engine.STATUS["deferred"]
    assert "were in already" in ended(machine.host)["message"]
    assert calls.count(("daemon-reload",)) == 2
    assert len(notices(machine)) == 1
    assert "quiesce" not in machine.product.names()


def test_a_run_by_hand_puts_in_units_that_differ_before_it_installs():
    machine = Machine()
    machine.host.plant_dir(UNIT_DIR)
    calls = []
    systemd_answers(machine.host, [LONG], calls)
    _, code = machine.update(now=True, units=UNITS)
    assert code == 0
    assert machine.host.read(UNIT_DIR / UNIT) == UNITS[UNIT].encode()
    assert calls == [("daemon-reload",)]


# ``--install-self`` (HT-R-052's way out by hand, #3523's Q4).
COPY = PurePosixPath("/root/parishkit-example-update")


def installing(data=NEW, release=NEWER, kept=None, installed=OLD):
    """A machine where a person runs ``--install-self`` from ``COPY``
    (holding ``data``), the updater of ``release``, whose verified record
    names NEW; ``installed`` (``OLD``) at the installed path, and
    ``kept`` as state.json's updater (by default naming it)."""
    machine = Machine()
    machine.host.plant(OWN, installed, mode=0o755)
    machine.host.plant(COPY, data, mode=0o755)
    machine.host.plant_dir(UNIT_DIR)
    machine.releases.records[release.tag] = offering(release=release).record
    store = machine.host.durable()
    fields = json.loads(machine.host.read(FILES.state))
    fields["updater"] = kept or {"release": RUNNING.tag, "sha256": sha(OLD)}
    statefiles.write_state(store, FILES, fields)
    return machine


def sha(data):
    """The sha256 of ``data``, as an updater's identity gives it."""
    return hashlib.sha256(data).hexdigest()


def install_self(machine, release=NEWER, **module):
    """One ``--install-self`` run of ``release``'s updater at ``COPY``."""
    launcher = ("/usr/bin/python3", "-IS", str(COPY))
    return machine.update(
        target=engine.Wanted(None),
        kind=engine.INSTALL,
        updater={"release": release.tag},
        launcher=launcher,
        **module,
    )[1]


def test_install_self_installs_the_updater_its_release_names_with_its_units():
    machine = installing()
    calls = []
    systemd(machine.host, "", calls)
    machine.host.plant(FILES.handoff, b"{}")
    assert install_self(machine, units=UNITS) == 0
    assert (machine.host.read(OWN), machine.host.read(PREVIOUS)) == (NEW, OLD)
    own = {"release": NEWER.tag, "sha256": hashlib.sha256(NEW).hexdigest()}
    assert state(machine.host)["updater"] == own
    assert state(machine.host)["release"] == RUNNING.tag
    assert machine.host.read(FILES.handoff) is None
    assert machine.host.read(UNIT_DIR / UNIT) == UNITS[UNIT].encode()
    assert calls == [("daemon-reload",)]
    assert ("record", NEWER.tag) in machine.releases.seen
    # Nothing of the site: no hook but none, no notice.
    assert machine.product.names() == []


def test_install_self_keeps_the_refusal_notified():
    # Review B P3-3 (#3619): --install-self checks no release, so it keeps
    # the last check and, with it, the refusal notified (HT-R-031).
    machine = installing()
    systemd(machine.host, "", [])
    machine.product.returns["preflight"] = ["no uploader line"]
    machine.update()
    notified = status(machine.host)["notified"]
    assert notified["cause"] == "preflight"
    assert install_self(machine) == 0
    assert status(machine.host)["notified"] == notified
    assert len(notices(machine)) == 1


def test_an_install_self_whose_units_fail_leaves_the_refusal_notified():
    # Review A P3-1 (#3623): it sends no notice, so its own failure is not
    # recorded in place of the one the timer's run was told of.
    machine = installing()
    machine.product.returns["preflight"] = ["no uploader line"]
    assert len(again(machine)) == 1
    systemd_answers(machine.host, [NO_BUS], [])
    machine.product.calls.clear()
    assert install_self(machine, units=UNITS) == 1
    assert ended(machine.host)["step"] == "units"
    assert notices(machine) == [] and cause(machine) == "preflight"
    assert again(machine) == []


def test_install_self_first_removes_leftovers_beside_the_updater():
    # What writes cut short left beside the installed updater, and beside
    # its previous copy, goes before --install-self writes there.
    machine = installing()
    leftovers = [
        OWN.parent / f".{OWN.name}.{'1' * 16}.tmp",
        OWN.parent / f".{PREVIOUS.name}.{'2' * 16}.tmp",
    ]
    for leftover in leftovers:
        machine.host.plant(leftover, b"PK cut short")
    assert install_self(machine) == 0
    assert [machine.host.read(each) for each in leftovers] == [None, None]
    assert machine.host.read(OWN) == NEW


NEWEST = b"PK a newer updater than the copy"


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"data": b"PK not the release's"}, "is not the one example-v1.2.0's"),
        (
            {"kept": {"release": "example-v1.3.0", "sha256": sha(OLD)}},
            "The installed updater, example-v1.3.0, is newer than this one",
        ),
        # state.json names an updater, but not the installed one: its own
        # stamp says it is newer (a state.json from before a hand-off).
        (
            {"installed": stamped_zipapp("1.3.0")},
            "The installed updater, 1.3.0, is newer than this one",
        ),
        # Nothing names it and nothing is stamped in it: no guess.
        ({"installed": NEWEST}, "cannot be told whether this one is older"),
    ],
)
def test_install_self_refuses_an_updater_not_proved_or_older(change, said):
    machine = installing(**change)
    there = machine.host.read(OWN)
    before = machine.host.read(FILES.state)
    assert install_self(machine) == 1
    assert said in ended(machine.host)["message"]
    assert machine.host.read(OWN) == there
    assert machine.host.read(PREVIOUS) is None
    assert machine.host.read(FILES.state) == before


def test_install_self_after_a_hand_off_cut_short_never_installs_an_older_one():
    # Review A's case: the swap happened, the new updater (9.0.0) never took
    # over, so state.json still names the one before it. A person runs a
    # 1.2.0 copy's --install-self: the record names the installed file.
    machine = installing(installed=NEWEST)
    store = machine.host.durable()
    fields = {"handoff": 1, "run": "run-x", "time": "2026-12-20T03:00:00Z"}
    fields |= {"options": {"arguments": ["--timer"]}}
    fields |= {"target": {"release": "example-v9.0.0", "sha256": "d" * 64}}
    fields |= {"from": {"release": RUNNING.tag, "sha256": sha(OLD)}}
    fields |= {"to": {"release": "example-v9.0.0", "sha256": sha(NEWEST)}}
    fields |= {"pid": PID, "start_time": START_TIME, "locks": list(HANDED)}
    statefiles.write_handoff(store, FILES, fields)
    left = machine.host.read(FILES.handoff)
    assert install_self(machine) == 1
    said = ended(machine.host)["message"]
    assert "The installed updater, example-v9.0.0, is newer than this one" in said
    assert machine.host.read(OWN) == NEWEST
    assert machine.host.read(FILES.handoff) == left


@pytest.mark.parametrize(("stamp", "code"), [("1.1.0", 0), ("1.2.0", 0), ("1.3.0", 1)])
def test_install_self_with_no_updater_in_state_json_reads_the_installed_ones_stamp(
    stamp, code
):
    # P-12's state.json names no updater: the installed file's own stamp
    # says which it is.
    machine = installing(installed=stamped_zipapp(stamp))
    fields = json.loads(machine.host.read(FILES.state))
    del fields["updater"]
    statefiles.write_state(machine.host.durable(), FILES, fields)
    assert install_self(machine) == code
    assert (machine.host.read(OWN) == NEW) is (code == 0)


def test_with_no_updater_in_state_json_a_run_and_install_self_agree():
    # HT-R-051 (#3608): a state.json that names no updater, as P-12's
    # hand-written one and the fake host's do, stays so through
    # --record-running and an update run, so nothing relies on that field;
    # a run started from the installed path and --install-self from a copy
    # each tell the installed updater from its own file. The build stamps
    # the bare version; a product's updater names itself by its tag and
    # that version (Stewardship's ``update.parts``), as the run here does.
    there = stamped_zipapp(TARGET.version)
    machine = Machine()
    machine.host.plant(OWN, there, mode=0o755)
    machine.host.plant(COPY, NEW, mode=0o755)
    machine.host.plant_dir(UNIT_DIR)
    recorded = machine.update(
        kind=engine.RECORD, updater={"release": TARGET.tag}, launcher=SELF
    )[1]
    assert recorded == 0
    assert "updater" not in state(machine.host)
    # A run from the installed path names itself by the file's sha256, read
    # when its target's record names an updater of its own release.
    target = offering(data=there, release=TARGET)
    ran = machine.update(
        target=target, updater={"release": TARGET.tag}, launcher=SELF, now=True
    )[1]
    assert ran == 0
    told = status(machine.host)["updater"]
    assert told == {"release": TARGET.tag, "sha256": sha(there)}
    assert "updater" not in state(machine.host)
    # --install-self finds the same release in the same file: with nothing
    # in state.json, by the file's stamp.
    found = selfupdate.installed_release(
        machine.host.durable(), OWN, {"release": NEWER.tag, "sha256": sha(NEW)}, [{}]
    )
    assert releases.tag_parts(found) == releases.tag_parts(told["release"])
    # So an older copy is refused, naming it, and a newer one installed.
    for release in (RUNNING, NEWER):
        machine.releases.records[release.tag] = offering(release=release).record
    assert install_self(machine, release=RUNNING) == 1
    said = ended(machine.host)["message"]
    assert f"The installed updater, {found}, is newer than this one" in said
    assert machine.host.read(OWN) == there
    assert install_self(machine, release=NEWER) == 0
    assert (machine.host.read(OWN), machine.host.read(PREVIOUS)) == (NEW, there)


def test_install_self_keeps_the_site_held_and_the_last_check():
    # Review A's P2-4: a failed change at ``change`` holds the site and
    # names no release as running; --install-self changes neither, and
    # checks no release, so the last check stays as it was.
    machine = installing()
    store = machine.host.durable()
    fields = statefiles.changing_record("old", RUNNING, TARGET, "2026-12-20T03:00:00Z")
    fields |= {"stage": "change", "failed": True}
    statefiles.write_changing(store, FILES, fields)
    check = {"time": "2020-01-01T00:00:00Z", "result": "refused"}
    statefiles.write_status(store, FILES, {"last_check": check})
    assert install_self(machine) == 0
    after = status(machine.host)
    assert after["held_for_person"] is True
    assert after["running"] is None
    assert after["last_check"] == check
    assert after["updater"]["release"] == NEWER.tag


@pytest.mark.parametrize("failed", [False, True])
def test_install_self_refuses_while_a_change_is_not_marked_failed(failed):
    machine = installing()
    store = machine.host.durable()
    fields = statefiles.changing_record("old", RUNNING, TARGET, "2026-12-20T03:00:00Z")
    statefiles.write_changing(store, FILES, fields | {"failed": failed})
    # One marked failed is a person's to resume: installing goes on.
    assert install_self(machine) == (0 if failed else 1)
    assert machine.host.read(OWN) == (NEW if failed else OLD)
    asked = [seen for seen in machine.releases.seen if seen[0] == "record"]
    assert bool(asked) is failed
    assert record(machine.host)["failed"] is failed
