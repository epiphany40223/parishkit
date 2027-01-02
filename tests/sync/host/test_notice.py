"""How an update ended, for Sync to record (tier L).

Whole runs as in ``test_change.py``. The fake ``host-event`` keeps what it is given,
with the release that it ran in and whose database there was. What always holds: none is
asked while a change is left unfinished, and no failure of it changes how a run ended.
No test reaches a real Sync, Podman or service.
"""

import contextlib
import errno
import json

import pytest

from parishkit.hosttools import engine, hooks, statefiles
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Interrupted
from parishkit.sync import updates
from parishkit.sync.audit import hostevents
from parishkit.sync.host import (
    back,
    before,
    calls,
    notice,
    oneoff,
    paths,
    preflight,
    release,
    state,
)

from .fakepodman import Outcome
from .test_back import breaks, not_well, was_put_back
from .test_barrier import Hook
from .test_change import again, fails, of, run, together, updated, updating
from .test_hostfiles import ONE, TWO
from .test_install_config import RUN_ID
from .test_install_setup import Killed
from .test_update_published import THREE, listed

DONE, FAILED, BACK = "update.done", "update.failed", "update.rolled_back"
NOTICE = paths.FILES.notice
THIRD = "00000000000000a3"  # The ID of a server's third run.


@pytest.fixture
def host(tmp_path, monkeypatch):
    return sends(updating(tmp_path, monkeypatch))


def sends(host, status=0, said=b"{}\n"):
    """Have the image's ``host-event`` keep each event in ``host.events`` and answer.
    What is wrong with one is in ``host.wrong``: a run only says what its hook met."""
    kept, host.wrong = [], []
    host.events = kept

    def answer(options, words):
        data = host.read(paths.EVENT)
        event, image = json.loads(data), host.podman.started[-1][1]
        kept.append((image, event))
        whose = {ONE.image: ONE, TWO.image: TWO}[image]
        if state.unfinished(host.durable()) or host.stat(paths.CHANGING):
            host.wrong.append("the change has not ended")
        if host.read(preflight.DATABASE) != of(whose):
            host.wrong.append("the database is another release's")
        try:  # By the image's own reader.
            assert hostevents.parse(data)[2] == []
        except (ValueError, AssertionError) as error:
            host.wrong.append(repr(error))
        return Outcome(status, said)

    host.podman.answers["host-event"] = answer
    return host


def sent(host):
    """Each event sent: its release, its name and its run. None came too early, and the
    image takes each."""
    assert host.wrong == []
    return [(image, event["event"], event["id"]) for image, event in host.events]


def owed(host):
    """The events kept for a later run, by name and run."""
    fields = json.loads(host.read(NOTICE) or b'{"events": []}')
    return [(each["event"], each["id"]) for each in fields["events"]]


def nothing_left(host):
    return host.stat(NOTICE) is None and host.stat(paths.EVENT) is None


def next_night(host):
    """A run that finds nothing newer. The servers that ``again`` makes share what is
    published, so this one gets its own."""
    host.curl.defaults = dict(host.curl.defaults)
    listed(host, ONE)
    return run(host)


# What is recorded, and by which release.


def test_an_update_that_ended_well_is_recorded_by_the_new_release(host):
    fields = json.loads(host.read(paths.STATE))
    fields["updater"] = {"release": THREE.tag, "sha256": "0" * 64}
    host.plant(paths.STATE, json.dumps(fields).encode() + b"\n")
    status, said = run(host)
    assert status == 0 and updated(host) and nothing_left(host)
    assert sent(host) == [(TWO.image, DONE, RUN_ID)]
    ((_, event),) = host.events
    assert (event["from"], event["to"]) == (ONE.tag, TWO.tag)
    assert event["format"] == 1 and event["held"] is False
    assert event["updater"] == THREE.tag
    assert f"Updated from {ONE.tag} to {TWO.tag}." in event["message"]
    assert "step" not in event
    assert "Audit page has this update" in said and "Nobody is known" not in said


@pytest.mark.parametrize("how", [breaks, not_well])
def test_an_update_that_went_back_is_recorded_by_the_old_release(host, how):
    status, said = run(how(host))
    assert status != 0 and was_put_back(host) and nothing_left(host)
    assert sent(host) == [(ONE.image, BACK, RUN_ID)]
    ((_, event),) = host.events
    assert (event["from"], event["to"]) == (ONE.tag, TWO.tag)
    assert event["step"] and f"Rolled back to {ONE.tag}." in event["message"]
    assert event["held"] is False and "Nobody is known" not in said


def test_nothing_is_recorded_before_a_person_ended_the_change(host):
    """Its database may be half migrated, or half put back."""
    answer = host.podman.answers["migrate"]
    fails(host, "migrate", output=b"CommandError: it is broken\n")
    _, said = run(host)
    assert together(host) == "held" and sent(host) == []
    assert owed(host) == [(FAILED, RUN_ID)]
    assert "Nobody is known to have been told: notify: so far only this log" in said
    _, said = run(host)  # The next night says no more.
    assert sent(host) == [] and owed(host) == [(FAILED, RUN_ID)]
    host.podman.answers["migrate"] = answer
    host.calls.clear()
    assert run(host, engine.RESUME)[0] == 0 and updated(host) and nothing_left(host)
    assert sent(host) == [(TWO.image, FAILED, RUN_ID), (TWO.image, DONE, THIRD)]


def test_a_release_that_stays_is_recorded_once_it_was(host, monkeypatch):
    """``--record-running`` tells nobody, so the next run does."""
    real = before.HOOKS["rollback"]

    def rollback(*given):
        host.podman.flag = None
        real(*given)

    monkeypatch.setitem(before.HOOKS, "rollback", rollback)
    run(not_well(host))
    assert together(host) == "new" and sent(host) == [] and owed(host)
    host.podman.healthy["config_upgrades"] = "ok"
    assert run(host, engine.RECORD)[0] == 0 and sent(host) == []
    assert next_night(host)[0] == 0 and nothing_left(host)
    assert sent(host) == [(TWO.image, FAILED, RUN_ID)]
    ((_, event),) = host.events
    assert event["held"] is True


def test_a_change_whose_run_was_killed_is_kept_by_the_next_one(host, tmp_path):
    """As one left for a person, with the run that made it."""
    whole = again(host, tmp_path)
    run(whole)
    at = [each.argv[-1] for each in whole.calls].index("migrate")
    made = again(host, tmp_path)
    made.at, made.how = at, "after"
    with pytest.raises(Killed):
        run(made)
    made = sends(again(made, tmp_path))
    with pytest.raises(HookFailed):  # A change that is not marked may yet be undone.
        hook = Hook(made)
        hook.report, hook.run_id = None, "another"
        before.HOOKS["notify"](hook, told("refused"))
    assert owed(made) == [] and hook.notes == []
    record = json.loads(made.read(paths.CHANGING))
    made.plant(paths.CHANGING, json.dumps(record | {"run": "earlier"}).encode() + b"\n")
    _, said = run(made)
    assert owed(made) == [(FAILED, "earlier")] and sent(made) == []
    assert "the server or the update was stopped, or nothing could be written" in said
    assert "Sync stays stopped. Do not start it" in said and "--resume" in said
    run(made)
    assert owed(made) == [(FAILED, "earlier")]
    assert run(made, engine.RESUME)[0] == 0 and updated(made) and nothing_left(made)
    assert sent(made)[0] == (TWO.image, FAILED, "earlier")
    assert [name for _, name, _ in sent(made)] == [FAILED, DONE]
    first = made.events[0][1]
    assert (first["from"], first["to"], first["held"]) == (ONE.tag, TWO.tag, True)


# What fails.


def test_a_record_that_may_still_be_made_is_sent_again(host):
    sends(host, 1, b"host-event: not recorded: database is locked\n")
    status, said = run(host)
    assert status == 0 and updated(host) and owed(host) == [(DONE, RUN_ID)]
    assert "database is locked. A later run tries again" in said
    sends(host)
    assert next_night(host)[0] == 0 and nothing_left(host)
    assert sent(host) == [(TWO.image, DONE, RUN_ID)]


@pytest.mark.parametrize("status", [notice.WRONG, calls.UNKNOWN])
def test_an_event_that_the_release_does_not_take_is_not_sent_again(host, status):
    sends(host, status, b"Unknown command: 'host-event'\n")
    ended, said = run(host)
    assert ended == 0 and updated(host) and nothing_left(host)
    assert said.count("It is not tried again.") == 1 and "Nobody is known" not in said
    host.events.clear()
    assert next_night(host)[0] == 0 and sent(host) == []


@pytest.mark.parametrize("path", [NOTICE, paths.EVENT])
@pytest.mark.parametrize("how", [None, not_well])
def test_a_disk_that_is_full_changes_no_update(host, monkeypatch, path, how):
    real = type(host.durable()).write

    def write(self, at, *given, **more):
        if at == path:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, at, *given, **more)

    monkeypatch.setattr(type(host.durable()), "write", write)
    status, said = run(how(host) if how else host)
    assert (was_put_back if how else updated)(host) and (status == 0) is (how is None)
    assert "No space left on device" in said
    # A file that cannot be written keeps no record from being made now.
    assert len(sent(host)) == (path == NOTICE)


@pytest.mark.parametrize("how", [None, not_well])
@pytest.mark.parametrize("what", ["a timeout", "one left", "no image"])
def test_a_one_off_that_fails_changes_no_update(host, monkeypatch, how, what):
    if what == "no image":
        monkeypatch.setattr(notice.hostfiles, "unit_image", lambda store: "x:latest")
    else:
        odd = {"timed_out": True} if what == "a timeout" else {"leaves": True}
        host.podman.answers["host-event"] = lambda *_: Outcome(1, b"", **odd)
    status, said = run(how(host) if how else host)
    assert (was_put_back if how else updated)(host) and (status == 0) is (how is None)
    assert "Nobody is known to have been told: " in said and len(owed(host)) == 1


@pytest.mark.parametrize("how", ["before", "after"])
def test_a_run_killed_while_it_records_is_followed_by_one_that_does(
    host, tmp_path, how
):
    whole = sends(again(host, tmp_path))
    run(whole)
    at = [each.argv[-1] for each in whole.calls].index("host-event")
    made = sends(again(host, tmp_path))
    made.at, made.how = at, how
    with contextlib.suppress(Killed):
        run(made)
    assert owed(made) == [(DONE, RUN_ID)]
    after = sends(again(made, tmp_path))
    assert next_night(after)[0] == 0 and nothing_left(after) and updated(after)
    assert sent(after) == [(TWO.image, DONE, RUN_ID)]


# The hooks themselves.


def told(outcome, message="It broke.", step="change", held=False):
    return hooks.Notice(outcome, message, step, ONE.tag, TWO.tag, held)


@pytest.mark.parametrize(
    "content",
    [
        b"{",
        b"[]\n",
        b'{"events": 1}\n',
        b'{"events": [1]}\n',
        b'{"events": [{"id": "x"}]}\n',
        b'{"events": [{"event": "update.done"}]}\n',
        b'{"events": [{"event": "update.done", "id": "x", "tried": 1}]}\n',
        b'{"events": [{"event": "update.done", "id": "x", "tried": {"times": 1}}]}\n',
    ],
)
def test_a_damaged_file_is_said_and_replaced(host, content):
    host.plant(NOTICE, content)
    hook = Hook(host)
    notice.notify(hook, told("done"))
    assert "cannot be used" in hook.notes[0]
    assert [name for _, name, _ in sent(host)] == [DONE] and nothing_left(host)


def test_only_the_newest_are_kept_and_each_fits(host):
    """Also of characters that take the most room."""
    state.place_hold(host.durable())
    hook = Hook(host)
    for number in range(notice.MOST + 2):
        hook.run_id = f"{number:016x}"
        with pytest.raises(HookFailed, match="only this log"):
            notice.notify(hook, told("failed", "\U0001f9f1" * 5000, held=True))
    assert [run for _, run in owed(host)] == [
        f"{number:016x}" for number in range(2, 6)
    ]
    state.lift_hold(host.durable())
    notice.renotify(hook, told("none"))
    assert len(sent(host)) == notice.MOST and nothing_left(host)


def test_at_most_two_fail_in_one_run(host):
    """Each may take the whole limit of its call."""
    state.place_hold(host.durable())
    hook = Hook(host)
    for hook.run_id in ("1" * 16, "2" * 16, "3" * 16):
        with pytest.raises(HookFailed):
            notice.notify(hook, told("failed", held=True))
    state.lift_hold(host.durable())
    sends(host, 1)
    with pytest.raises(HookFailed, match="tries again"):
        notice.renotify(hook, told("none"))
    assert [run[0] for _, _, run in sent(host)] == ["1", "2"]
    with pytest.raises(HookFailed, match="tries again"):
        notice.renotify(hook, told("none"))  # The least tried comes first.
    assert [run[0] for _, _, run in sent(host)] == ["1", "2", "3", "1"]
    assert [run[0] for _, run in owed(host)] == ["1", "2", "3"]


def test_a_hand_over_cut_short_is_only_in_the_log(host):
    hook = Hook(host)
    notice.notify(hook, told(engine.INTERRUPTED, step=engine.LEFT_HANDOFF))
    assert (
        sent(host) == [] and nothing_left(host) and "only in this log" in hook.notes[0]
    )


@pytest.mark.parametrize("outcome", ["refused", "deferred", "abandoned"])
def test_what_changed_nothing_is_no_record_and_is_said(host, outcome):
    with pytest.raises(HookFailed, match="only this log and the journal"):
        notice.notify(Hook(host), told(outcome))
    assert sent(host) == [] and nothing_left(host)


def test_a_damaged_record_of_a_change_keeps_everything_back(host):
    statefiles.write_notice(
        host.durable(),
        paths.FILES,
        {"events": [{"event": DONE, "id": "x"}]},
        lambda _: None,
    )
    host.plant(paths.CHANGING, b"{")
    notice.renotify(Hook(host), told("none"))
    assert sent(host) == [] and owed(host) == [(DONE, "x")]


def test_one_event_has_time_in_the_hook():
    """Its call, and the removal of a container that stayed."""
    both = calls.limit("host event") + calls.limit("remove") + 2 * oneoff.GRACE
    assert both == 140 and notice.MOST_FAILED * both < hooks.SHORT


# What a run says of its own failure.


def no_state(host, monkeypatch):
    """state.json cannot name the new release, though that runs well."""
    store = type(host.durable())
    real = store.write

    def write(self, at, data, *given, **more):
        if at == paths.STATE and json.loads(data)["release"] == TWO.tag:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, at, data, *given, **more)

    monkeypatch.setattr(store, "write", write)


def no_barrier_off(host, monkeypatch):
    def broken(*_):
        raise HookFailed("the barrier broke")

    for name in ("quiesce", "barrier_off"):
        monkeypatch.setitem(before.HOOKS, name, broken)


def no_migrate(host, monkeypatch):
    fails(host, "migrate", output=b"CommandError: it is broken\n")


@pytest.mark.parametrize(
    ("how", "step", "why"),
    [
        (no_migrate, "change", "it is broken"),
        (no_state, "finish", "state.json could not be written"),
        (no_barrier_off, "quiesce", "the barrier broke"),
    ],
)
def test_a_failure_keeps_its_own_message_and_step(host, monkeypatch, how, step, why):
    """The run marked its record failed, and that is no cut by another run."""
    how(host, monkeypatch)
    _, said = run(host)
    assert json.loads(host.read(paths.CHANGING))["failed"] is True
    ((name, run_id),) = owed(host)
    (event,) = json.loads(host.read(NOTICE))["events"]
    assert (name, run_id, event["step"]) == (FAILED, RUN_ID, step), event
    assert why in event["message"] and event["held"] is True
    assert "The last update ended before" not in said and "is back, with" not in said
    assert said.count("Sync stays stopped") <= 1


# A change that was cut, and that no run has told of.

CUT = "It had begun to change Sync's database."


def going_back(host, tmp_path):
    """The calls of a run that goes back, from the one that puts the database back."""
    whole = sends(again(host, tmp_path))
    run(not_well(whole))
    first = next(
        n
        for n, each in enumerate(whole.calls)
        if "restore" in each.argv and "--check" not in each.argv
    )
    return range(first, len(whole.calls))


def cut_at(host, tmp_path, how, at):
    """The server after a run that was cut ``how`` at the call ``at``."""
    made = sends(not_well(again(host, tmp_path)))
    made.at, made.how = at, how
    with contextlib.suppress(Killed):
        run(made)
    return sends(again(made, tmp_path))


@pytest.mark.parametrize("how", ["after", "signal"])
def test_what_to_do_after_a_shutdown_or_a_kill_is_said_once(host, tmp_path, how):
    """A shutdown sends a signal: the run then marks the change itself, and calls no
    hook that could say it."""
    after = cut_at(host, tmp_path, how, going_back(host, tmp_path)[0])
    _, said = run(after)
    assert said.count(CUT) == 1 and "--resume" in said
    assert "Sync stays stopped. Do not start it" in said
    assert [name for name, _ in owed(after)] == [FAILED]
    _, said = run(after)
    assert CUT not in said and len(owed(after)) == 1


def test_what_to_do_is_said_again_if_it_may_not_have_been(host, tmp_path, monkeypatch):
    """The event is kept last."""
    after = cut_at(host, tmp_path, "signal", going_back(host, tmp_path)[0])
    with monkeypatch.context() as cut:
        cut.setattr(back, "_say", lambda *_: (_ for _ in ()).throw(Interrupted(15)))
        with contextlib.suppress(Interrupted):
            run(after)
    _, said = run(sends(again(after, tmp_path)))
    assert CUT in said


def test_a_cut_before_the_database_was_touched_is_not_said_to_have_changed_it(
    host, tmp_path
):
    whole = sends(again(host, tmp_path))
    run(whole)
    at = [each.argv[-3:-1] for each in whole.calls].index(("on", "--keep"))
    made = sends(again(host, tmp_path))
    made.at, made.how = at, "signal"
    run(made)
    record = json.loads(made.read(paths.CHANGING))
    assert record["failed"] and record["migrations"] == "none"
    _, said = run(sends(again(made, tmp_path)))
    assert "It had begun to change Sync. Sync stays stopped. Do not" in said


def test_an_earlier_failure_of_the_release_does_not_hide_a_cut(host, tmp_path):
    """A person tried it once more, and then the server shut down."""
    after = cut_at(host, tmp_path, "signal", going_back(host, tmp_path)[0])
    fields = json.loads(after.read(paths.STATE))
    fields["failed"] = {
        "release": TWO.tag,
        "time": "2020-01-01T00:00:00Z",
        "step": "change",
        "outcome": "rolled back",
    }
    after.plant(paths.STATE, json.dumps(fields).encode() + b"\n")
    _, said = run(after)
    assert CUT in said and len(owed(after)) == 1


@pytest.mark.parametrize("kind", [engine.RESUME, engine.RECORD])
@pytest.mark.parametrize("how", ["before", "after", "signal"])
def test_a_persons_command_right_after_a_cut_keeps_the_event(host, tmp_path, how, kind):
    """The log names both commands, so nothing else runs first."""
    ended = 0
    for at in going_back(host, tmp_path):
        made = cut_at(host, tmp_path, how, at)
        if made.stat(paths.CHANGING) is None:
            continue
        cut = json.loads(made.read(paths.CHANGING))["run"]
        made.podman.healthy["config_upgrades"] = "ok"
        if kind == engine.RECORD:
            made.podman.flag = None
        if run(made, kind)[0] != 0:
            continue
        ended += 1
        after = sends(again(made, tmp_path))
        next_night(after)
        found = [(name, each) for _, name, each in sent(made) + sent(after)]
        assert found.count((FAILED, cut)) == 1 and nothing_left(after), (at, found)
    # A Sync that is held cannot be recorded.
    assert ended >= (16 if kind == engine.RESUME else 6)


def test_an_update_that_succeeded_is_never_recorded_as_failed(
    host, tmp_path, monkeypatch
):
    """A signal came between its end and the removal of its record, which then fails."""
    store = type(host.durable())
    real, wrong = store.remove, Interrupted(15)

    def remove(self, at, *given, **more):
        if at == paths.CHANGING:
            raise wrong
        return real(self, at, *given, **more)

    monkeypatch.setattr(store, "remove", remove)
    with contextlib.suppress(Interrupted):
        run(host)
    assert json.loads(host.read(paths.CHANGING))["failed"] is True
    after, wrong = sends(again(host, tmp_path)), OSError(errno.EIO, "I/O error")
    _, said = run(after)
    assert owed(after) == [] and CUT not in said
    monkeypatch.setattr(store, "remove", real)
    last = sends(again(after, tmp_path))
    run(last)
    assert sent(last) == [] and updated(last) and last.stat(paths.CHANGING) is None


def test_a_resume_that_fails_says_once_how_sync_is(host):
    no_migrate(host, None)
    run(host)
    _, said = run(host, engine.RESUME)
    assert said.count("Sync stays stopped. Do not start it") == 1
    assert owed(host) == [(FAILED, RUN_ID), (FAILED, "00000000000000a2")]


@pytest.mark.parametrize("how", ["after", "signal"])
def test_a_resume_that_was_cut_is_followed_by_what_to_do(host, tmp_path, how):
    """Its change is the first run's, whose event is kept, so nothing tells of it."""
    answer = host.podman.answers["migrate"]
    no_migrate(host, None)
    run(host)
    host.podman.answers["migrate"] = answer
    kept = owed(host)
    whole = sends(again(host, tmp_path))
    run(whole, engine.RESUME)
    at = [each.argv[-1] for each in whole.calls].index("migrate")
    made = sends(again(host, tmp_path))
    made.at, made.how = at, how
    with contextlib.suppress(Killed):
        run(made, engine.RESUME)
    after = sends(again(made, tmp_path))
    for _ in range(2):
        _, said = run(after)
        assert said.count("Sync stays stopped. Do not start it") == 1
        assert "The last update ended before" not in said and owed(after) == kept
    assert run(after, engine.RESUME)[0] == 0 and updated(after)


def test_an_old_sync_that_is_back_is_not_said_to_be_changed(host, tmp_path):
    """Only the lowering of its flag was cut."""
    whole = sends(again(host, tmp_path))
    run(not_well(whole))
    at = max(n for n, each in enumerate(whole.calls) if each.argv[-1] == "off")
    made = sends(not_well(again(host, tmp_path)))
    made.at, made.how = at, "signal"
    run(made)
    after = sends(again(made, tmp_path))
    _, said = run(after)
    assert "Sync 1.0.0 is back" in said and "had begun to change" not in said
    assert "--record-running" in said and "Do not start it" not in said


def test_a_failure_that_was_said_is_no_cut(host, tmp_path, monkeypatch):
    """Only its event could not be written then."""
    store = type(host.durable())
    real = store.write

    def write(self, at, *given, **more):
        if at == NOTICE:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, at, *given, **more)

    fails(host, "migrate", output=b"CommandError: it is broken\n")
    with monkeypatch.context() as full:
        full.setattr(store, "write", write)
        run(host)
    assert owed(host) == []
    after = sends(again(host, tmp_path))
    _, said = run(after)
    assert owed(after) == [(FAILED, RUN_ID)] and "had begun to change" not in said


def test_a_failure_that_nothing_could_be_written_of_is_said_in_words_that_fit(
    host, tmp_path, monkeypatch
):
    """Neither its event nor its mark: the next run can't tell it from a cut."""
    store = type(host.durable())
    real = store.write

    def write(self, at, *given, **more):
        if at == NOTICE or at == paths.STATE:
            raise OSError(errno.ENOSPC, "No space left on device")
        return real(self, at, *given, **more)

    fails(host, "migrate", output=b"CommandError: it is broken\n")
    with monkeypatch.context() as full:
        full.setattr(store, "write", write)
        run(host)
    assert json.loads(host.read(paths.CHANGING))["failed"] is True
    after = sends(again(host, tmp_path))
    _, said = run(after)
    assert said.count("or nothing could be written to this server's disk") == 1
    assert owed(after) == [(FAILED, RUN_ID)] and CUT in said


# How long an event is tried.


def test_an_event_is_tried_for_a_week_and_then_given_up(host):
    """Three times at first, then once a day; each failure is said, and nothing else."""
    sends(host, 1, b"no such table\n")
    hook, begun = Hook(host), host.now()
    tries, told_of = [], 0
    for quarter in range(9 * 96):
        now = begun + quarter * 900
        hook.clock = lambda now=now: now
        before_it = len(host.events)
        try:
            notice.notify(hook, told("done")) if not quarter else notice.renotify(
                hook, told("none")
            )
        except HookFailed as error:
            told_of += 1
            assert "A later run tries again" in str(error)
        tries += [quarter] * (len(host.events) - before_it)
    assert tries == [0, 1, 2, *(2 + 96 * day for day in range(1, 8))]
    assert told_of == len(tries) - 1 and nothing_left(host)
    assert [note for note in hook.notes if "after 7 days" in note] == hook.notes[-1:]


@pytest.mark.parametrize("first", [-20 * 365, 0, 30])
def test_a_clock_that_jumps_ends_no_event_early(host, first):
    """It was wrong by these days at the first try, or the server was off."""
    sends(host, 1)
    hook, begun = Hook(host), host.now()
    days = [first, *range(8, 30)] if first <= 0 else [0, first, *range(1, 30)]
    for day in days:
        hook.clock = lambda day=day: begun + day * notice.DAY
        with contextlib.suppress(HookFailed):
            notice.notify(hook, told("done")) if day == days[0] else notice.renotify(
                hook, told("none")
            )
        if host.stat(NOTICE) is None:
            break
    assert len(host.events) == notice.TRIES == 10 and nothing_left(host)


def test_ten_tries_within_a_week_end_no_event(host):
    """A clock that is put back at each run makes it due each time."""
    sends(host, 1)
    hook, begun = Hook(host), host.now()
    for number in range(notice.TRIES + 5):
        hook.clock = lambda number=number: begun - number
        with pytest.raises(HookFailed):
            notice.notify(hook, told("done"))
    assert owed(host) == [(DONE, RUN_ID)]


def test_an_event_that_fails_holds_no_newer_one_back(host):
    """A clock that was put back does not stop the tries either."""
    sends(host, 1)
    hook = Hook(host)
    with pytest.raises(HookFailed):
        notice.notify(hook, told("done"))
    answer = host.podman.answers["host-event"]

    def takes(options, words):
        event = json.loads(host.read(paths.EVENT))
        kept = answer(options, words)
        return Outcome(0, b"{}\n") if event["id"] == "2" * 16 else kept

    host.podman.answers["host-event"] = takes
    hook.run_id = "2" * 16
    with pytest.raises(HookFailed):
        notice.notify(hook, told("done"))
    assert owed(host) == [(DONE, RUN_ID)] and "tried" not in host.events[-1][1]
    sends(host, 1)
    for _ in range(3):
        with contextlib.suppress(HookFailed):
            notice.renotify(hook, told("none"))
    assert len(host.events) == 1  # The third try; then one a day.
    hook.clock = lambda: host.now() - 10 * notice.DAY
    with contextlib.suppress(HookFailed):
        notice.renotify(hook, told("none"))
    assert len(host.events) == 2


def test_a_damaged_file_is_said_once(host):
    host.plant(NOTICE, b"{")
    hook = Hook(host)
    for _ in range(3):
        notice.renotify(hook, told("none"))
    assert ["cannot be used" in note for note in hook.notes] == [True]
    assert host.stat(NOTICE) is None


def test_a_signal_while_an_event_is_kept_ends_the_run(host, monkeypatch):
    def write(*_):
        raise Interrupted(15)

    monkeypatch.setattr(statefiles, "write_notice", write)
    with pytest.raises(Interrupted):
        notice.notify(Hook(host), told("done"))
    assert sent(host) == []


def test_a_file_that_cannot_be_read_or_removed_costs_no_record(host, monkeypatch):
    """A read error keeps no new event back, and one that was recorded is not sent
    again for a file that stays."""
    store = type(host.durable())
    real = store.remove

    def remove(self, at, *given, **more):
        if at == paths.EVENT:
            raise OSError(errno.EIO, "I/O error")
        return real(self, at, *given, **more)

    def load(*_):
        raise OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(store, "remove", remove)
    monkeypatch.setattr(statefiles, "read_notice", load)
    hook = Hook(host)
    notice.notify(hook, told("done"))
    assert [name for _, name, _ in sent(host)] == [DONE]
    assert host.stat(NOTICE) is None
    assert any("cannot be read" in note for note in hook.notes)
    assert any("was not removed" in note for note in hook.notes)


# What the Dashboard is told.


def dashboard_reads(host, settings, tmp_path, monkeypatch, running):
    """What the portal of ``running`` reads in the file that the run left."""
    monkeypatch.setattr(updates, "VERSION", running.tag.removeprefix("sync-v"))
    settings.SYNC_UPDATE_STATUS = tmp_path / "read-by-sync.json"
    settings.SYNC_UPDATE_STATUS.write_bytes(host.read(paths.FILES.status))
    return updates.status()


def test_the_portal_reads_the_file_that_the_engine_writes(
    host, settings, tmp_path, monkeypatch
):
    """A release that went back, until the next one is in."""
    run(breaks(host))
    found = dashboard_reads(host, settings, tmp_path, monkeypatch, ONE)
    assert found.failed == TWO.tag.removeprefix("sync-v") and not found.held
    mark = json.loads(host.read(paths.STATE))["failed"]
    assert found.at.strftime("%Y-%m-%dT%H:%M:%SZ") == mark["time"]
    next_night(host)  # It is still said after a night with nothing newer.
    assert dashboard_reads(host, settings, tmp_path, monkeypatch, ONE) == found
    now = dashboard_reads(host, settings, tmp_path, monkeypatch, TWO)
    assert now == updates.Status()


def test_the_portal_reads_that_a_person_has_to_finish(
    host, settings, tmp_path, monkeypatch
):
    answer = host.podman.answers["migrate"]
    fails(host, "migrate", output=b"CommandError: it is broken\n")
    run(host)
    assert dashboard_reads(host, settings, tmp_path, monkeypatch, TWO).held
    host.podman.answers["migrate"] = answer
    host.calls.clear()
    assert run(host, engine.RESUME)[0] == 0
    now = dashboard_reads(host, settings, tmp_path, monkeypatch, TWO)
    assert now == updates.Status()


def test_a_release_that_a_person_went_back_from_is_no_failure_to_tell_of(
    host, settings, tmp_path, monkeypatch
):
    """ONE is in again, put back by hand, and ``state.json`` still names TWO."""
    was = json.loads(host.read(paths.STATE))
    names = {"release": TWO.tag, release.PRODUCT.image_field: TWO.image}
    host.plant(paths.STATE, json.dumps(was | names).encode() + b"\n")
    assert run(host, engine.RECORD)[0] == 0
    mark = json.loads(host.read(paths.FILES.status))["failed"]
    assert (mark["release"], mark["outcome"]) == (TWO.tag, engine.WENT_BACK)
    now = dashboard_reads(host, settings, tmp_path, monkeypatch, ONE)
    assert now == updates.Status()
