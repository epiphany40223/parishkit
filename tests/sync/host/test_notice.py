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
from parishkit.sync.audit import hostevents
from parishkit.sync.host import before, calls, notice, oneoff, paths, preflight, state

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
    """A run that finds nothing newer."""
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
    assert sent(host) == [(TWO.image, FAILED, RUN_ID), (TWO.image, DONE, RUN_ID)]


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
        notice.notify(Hook(made), told("refused"))
    assert owed(made) == []
    record = json.loads(made.read(paths.CHANGING))
    made.plant(paths.CHANGING, json.dumps(record | {"run": "earlier"}).encode() + b"\n")
    _, said = run(made)
    assert owed(made) == [(FAILED, "earlier")] and sent(made) == []
    assert "The server was stopped or restarted" in said
    assert "Sync stays stopped. Do not start it" in said and "--resume" in said
    run(made)
    assert owed(made) == [(FAILED, "earlier")]
    assert run(made, engine.RESUME)[0] == 0 and updated(made) and nothing_left(made)
    assert sent(made) == [(TWO.image, FAILED, "earlier"), (TWO.image, DONE, RUN_ID)]
    first = made.events[0][1]
    assert (first["from"], first["to"], first["held"]) == (ONE.tag, TWO.tag, True)


# What fails.


def test_a_record_that_may_still_be_made_is_sent_again(host):
    sends(host, 1, b"host-event: not recorded: database is locked\n")
    status, said = run(host)
    assert status == 0 and updated(host) and owed(host) == [(DONE, RUN_ID)]
    assert "database is locked. The next run tries again" in said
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
    "content", [b"{", b"[]\n", b'{"events": 1}\n', b'{"events": [1]}\n']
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


def test_the_rest_waits_if_one_cannot_be_recorded(host):
    """So they stay in order, and a run asks no more than once for nothing."""
    state.place_hold(host.durable())
    hook = Hook(host)
    for hook.run_id in ("1" * 16, "2" * 16):
        with pytest.raises(HookFailed):
            notice.notify(hook, told("failed", held=True))
    state.lift_hold(host.durable())
    sends(host, 1)
    with pytest.raises(HookFailed, match="tries again"):
        notice.renotify(hook, told("none"))
    assert len(sent(host)) == 1 and [run for _, run in owed(host)] == [
        "1" * 16,
        "2" * 16,
    ]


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
    assert both == 140 < hooks.SHORT
