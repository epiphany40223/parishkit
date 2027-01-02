"""The running job waited for before a repair stops Sync (tier L).

Every row of the deployment spec's tables ("What the updater does by /health"), then
whole waits on the fake host, where ``Jobs`` is Sync's job runner: what it does while
the flag is up is ``jobs/loop.py``'s, and its own tests hold it to that. What the
waiting call itself does, once its tool is told to end too, the process tests show
(``process/test_drain.py``). No test reaches a real Sync, Podman or service.
"""

import json
import re
from pathlib import Path

import pytest
from hosttools.fakeprogram import ended

from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Call
from parishkit.sync.host import (
    calls,
    drain,
    install_setup,
    install_start,
    oneoff,
    paths,
    state,
)

from .fakepodman import WELL, Outcome
from .test_install_setup import (
    BOTH,
    NAME,
    SYNC,
    Hook,
    fetched,
    finished,
    given,
    install,
    outlived,
    repair,
    running,
    start,
    stops,
    untouched,
)

SOURCE = Path(__file__).resolve().parents[3] / "src/parishkit/sync"
MINE = drain.REASON.format(60)
TOLD = "turned on by hand"
UP = {"maintenance": True}


def found(**fields):
    """What is read of the answer that ``fields`` change; None takes one away."""
    said = {k: v for k, v in (WELL | UP | fields).items() if v is not None}
    return drain.read(b"Something before it.\n" + json.dumps(said).encode() + b"\n")


# What an answer says.


@pytest.mark.parametrize(
    ("fields", "before", "behind"),
    [
        ({}, drain.WAIT, drain.DONE),
        ({"steps_running": 1}, drain.WAIT, drain.WAIT),
        ({"maintenance": False}, drain.WAIT, drain.LOWERED),
        ({"maintenance": False, "steps_stuck": 1}, drain.STUCK, drain.LOWERED),
        ({"steps_running": 1, "steps_stuck": 1}, drain.STUCK, drain.STUCK),
        ({"steps_stuck": 1}, drain.STUCK, drain.STUCK),
        ({"steps_running": 1, "steps_unsure": 599}, drain.WAIT, drain.WAIT),
        ({"steps_running": 1, "steps_unsure": 600}, drain.CANNOT_SAY, drain.CANNOT_SAY),
        # None that is surely running is final behind the flag.
        ({"steps_unsure": 600}, drain.CANNOT_SAY, drain.DONE),
        # That is for the snapshot to see.
        ({"database": False, "status": "unavailable"}, drain.WAIT, drain.DONE),
        # A portal from before these fields has no jobs.
        ({"steps_unsure": None, "drain_limit": None}, drain.WAIT, drain.DONE),
    ],
)
def test_each_row_of_the_tables(fields, before, behind):
    for raised, wanted in ((False, before), (True, behind)):
        kind, why = drain.judge(found(**fields), raised)
        assert (why if kind == drain.REFUSED else kind) == wanted


@pytest.mark.parametrize("field", ["steps_running", "steps_stuck", "steps_unsure"])
@pytest.mark.parametrize("value", [-1, 1.0, "1", True, []])
def test_a_count_of_another_kind_is_no_answer(field, value):
    assert found(**{field: value}) is None


@pytest.mark.parametrize(
    "fields",
    [
        {"steps_running": None},
        {"steps_stuck": None},
        {"maintenance": None},
        {"maintenance": 1},
        {"drain_limit": 599},
        {"drain_limit": 7201},
        {"drain_limit": "3600"},
    ],
)
def test_an_answer_that_lacks_what_decides_is_none(fields):
    assert found(**fields) is None
    for output in (b"", b"[]", b"{", b"[" * 100_000):
        assert drain.read(output) is None


def test_the_values_are_the_jobs_and_the_portals_own():
    # Read, not imported: the image's code and the host's share nothing.
    health = (SOURCE / "healthcheck.py").read_text()
    assert f"\nUNSURE = {drain.UNSURE}\n" in health
    names = "DEFAULT_DRAIN_MINUTES, DRAIN_FLOOR_MINUTES, MAX_DRAIN_MINUTES = "
    (said,) = re.findall(
        f"^{names}(.+)$", (SOURCE / "core/models.py").read_text(), re.M
    )
    usual, shortest, longest = map(int, said.split(", "))
    assert (60 * shortest, 60 * longest) == (drain.LEAST, drain.MOST)
    # A minute for the scheduler to see the flag, its grace for a step that it stops and
    # its next pass, and 10 s to end the wait.
    grace, every = (
        float(re.findall(f"^{name} = ([0-9.]+)$", (SOURCE / at).read_text(), re.M)[0])
        for name, at in (("GRACE", "jobs/supervise.py"), ("EVERY", "jobs/loop.py"))
    )
    assert 60 + grace + every + 10 == drain.SLACK
    # Each reason fits what the image keeps of one, and is known again.
    for limit in (shortest, usual, longest):
        reason = drain.REASON.format(limit)
        assert re.fullmatch(calls.FIELDS["reason"], reason)
        assert drain.MINE.fullmatch(reason) and not drain.MINE.fullmatch(f"{reason} ")
    assert not drain.MINE.fullmatch("Repairing Sync")


def test_the_waiting_call_asks_what_the_image_knows():
    script = " ".join(oneoff.DRAIN.split()).replace('"$podman"', str(paths.PODMAN))
    for name in ("maintenance off", "health", "idle"):
        assert " ".join(calls.argv(name)) in script
    raises = calls.CALLS["maintenance on"][:-1]
    assert f'{" ".join(raises)} "$reason"' in script


@pytest.mark.parametrize(
    "told",
    [
        (),
        (oneoff.LOWER,),
        (oneoff.LEAVE, "0", "x"),
        (oneoff.LEAVE, "0"),
        (oneoff.LOWER, "55", "x"),
        (oneoff.LOWER, "7200"),
        (oneoff.LOWER, "a[$(reboot)]", "x"),
        ("other", "55"),
        (oneoff.LOWER, "0", "x", "y"),
        (oneoff.ASK_ONLY, "55"),
        (oneoff.ASK_ONLY, "60", "x"),
    ],
)
def test_no_other_wait_is_held_or_passes_the_run_time_check(told):
    argv = (*oneoff.DRAINING, *told)
    assert not calls.holds(argv)
    with pytest.raises(oneoff.Unsafe):
        oneoff.check(Call("waiting", argv, 60, 10))


# Whole waits.


class Jobs:
    """Sync's job runner on ``host``, and the time: one job at a time, of the seconds
    in ``line``. It starts none while the flag is up, and stops what runs at ``limit``
    after that. ``events`` is what came when."""

    def __init__(self, host, *line, limit=3600, stuck=None):
        self.host, self.line, self.limit = host, list(line), limit
        self.now, self.left, self.raised, self.events = 0, 0, None, []
        self.stuck, self.hook, self.mute = stuck, None, None
        host.podman.passes = self.turn
        host.podman.healthy["drain_limit"] = limit
        self.tick(0)

    def tick(self, seconds):
        """Let time go by."""
        podman = self.host.podman
        for _ in range(seconds):
            self.now += 1
            if self.hook:
                self.hook.left -= 1
            if podman.flag is None:
                self.raised = None
            elif self.raised is None:
                self.raised = self.now
            late = self.raised is not None and self.now - self.raised >= self.limit
            if self.left and self.stuck is None:
                self.left = 0 if late else self.left - 1
                if not self.left:
                    self.events.append(("interrupted" if late else "ended", self.now))
            self.next()
        self.next()
        podman.healthy["steps_running"] = int(bool(self.left))
        if self.stuck is not None:
            podman.healthy["steps_stuck"] = int(self.now >= self.stuck)
        if self.mute is not None and self.now >= self.mute:
            podman.answers["--json"] = lambda *_: Outcome(1, b"healthcheck: no HTTP\n")

    def next(self):
        up = "parishkit-sync" in self.host.podman.containers
        if not self.left and self.line and up and self.host.podman.flag is None:
            self.left = self.line.pop(0)
            self.events.append(("started", self.now))

    def turn(self, seconds, more):
        """One waiting call: it asks every five seconds, while there is ``more`` to
        wait for. How long it took."""
        began = self.now
        while self.now < began + seconds and more():
            self.tick(5)
        return self.now - began


@pytest.fixture
def host(tmp_path):
    """A repair that has to stop Sync."""
    made = repair(tmp_path)
    made.plant(paths.CADDYFILE, b"# mine\n")
    return made


def waited(host, jobs=None):
    """A run's ``setup``; its hook, for the notes, and every file before it."""
    hook, before = fetched(host)
    if jobs:
        jobs.hook = hook
    install_setup.setup(hook, given())
    return hook, before


def held(host):
    """That Sync is held and down, and the flag still up."""
    assert state.held(host.durable()) and running(host) == set()
    assert host.podman.flag is not None


def test_nothing_that_runs_is_not_waited_for(host):
    hook, _ = waited(host)
    held(host)
    assert host.podman.flag == MINE
    assert not [each for each in hook.notes if "job" in each]
    start(host)
    finished(host, NAME)


@pytest.mark.parametrize("length", [1, 54, 55, 56, 130])
def test_a_job_ends_and_none_of_those_in_line_starts(host, length):
    jobs = Jobs(host, length + 3, 600, 600)
    jobs.tick(3)
    hook, _ = waited(host, jobs)
    held(host)
    assert jobs.events == [("started", 0), ("ended", length + 3)]
    assert jobs.now - (length + 3) <= 5 and len(jobs.line) == 2
    first, *more, last = [each for each in hook.notes if "job" in each.lower()]
    assert "for at most 60 minutes. To go on sooner, cancel it on" in first
    # No promise that Ctrl-C leaves all as it was: it may come between two calls.
    assert "Ctrl-C stops waiting. If Sync's pages then still say that changes" in first
    assert last == "No job runs any more. Stopping Sync."
    assert more == [
        f"Still waiting: 1 job runs, at most {60 - turn * 55 // 60} minutes more."
        for turn in range(1, (length + 4) // 55 + 1)
        if length > turn * 55
    ]
    # Then those in line start, one after the other.
    start(host)
    finished(host, NAME)
    jobs.tick(1)
    assert [what for what, _ in jobs.events[2:]] == ["started"]
    assert len(jobs.line) == 1


def test_a_job_that_ends_between_two_calls_is_seen_at_the_next(host):
    jobs = Jobs(host, 56, 600)
    hook, _ = fetched(host)
    jobs.hook, hook.note = hook, lambda text: (hook.notes.append(text), jobs.tick(1))
    install_setup.setup(hook, given())
    held(host)
    assert jobs.events[1][0] == "ended" and len(jobs.line) == 1
    assert jobs.now - jobs.events[1][1] <= 6


@pytest.mark.parametrize("limit", [600, 7200])
def test_a_job_that_overruns_is_stopped_by_sync_at_the_limit_of_its_settings(
    host, limit
):
    jobs = Jobs(host, 100_000, limit=limit)
    hook, _ = waited(host, jobs)
    held(host)
    assert jobs.events[1][0] == "interrupted" and jobs.now <= limit + 10
    (first,) = [each for each in hook.notes if each.startswith("A job is running.")]
    assert f"for at most {limit // 60} minutes." in first
    assert f"waits {limit // 60} minutes at most" in host.podman.flag
    left = [each for each in hook.notes if each.startswith("Still waiting")]
    assert left[-1].endswith("at most 1 minute more.")
    assert len(left) >= limit // 60 - 1  # One about each minute.


def refused(host, words, jobs=None):
    """That ``setup`` refuses with nothing stopped and the flag down; the error."""
    hook, before = fetched(host)
    if jobs:
        jobs.hook = hook
    with pytest.raises(HookFailed, match=words) as no:
        install_setup.setup(hook, given())
    untouched(host, before)
    assert host.podman.flag is None
    return no.value


@pytest.mark.parametrize("when", [0, 100])
def test_a_job_that_cannot_be_stopped_refuses_with_nothing_stopped(host, when):
    jobs = Jobs(host, 9000, 600, stuck=when)
    jobs.tick(1)
    no = refused(host, "could not be stopped, so nothing of Sync's was stopped", jobs)
    assert "sudo systemctl restart parishkit-sync.service" in no.advice
    assert [what for what, _ in jobs.events] == ["started"]
    # The flag was raised only for the one that got stuck in the wait.
    raised = [each for each in host.calls if oneoff.DRAIN in each.argv]
    assert bool(raised) is (when > 0)


def test_a_sync_that_cannot_say_what_runs_refuses_with_nothing_stopped(host):
    Jobs(host, 9000)
    host.podman.healthy["steps_unsure"] = 600
    assert "df -h" in refused(host, "cannot say whether a job runs").advice


def test_while_sync_cannot_say_what_runs_no_job_is_said_to_run(host):
    jobs = Jobs(host, 9000)
    real, unsure = host.podman.passes, [60, 120, 0]

    def passes(*given):
        if unsure:
            host.podman.healthy["steps_unsure"] = unsure.pop(0)
        took = real(*given)
        if not unsure:
            jobs.left = 1
        return took

    host.podman.passes, host.podman.healthy["steps_unsure"] = passes, 30
    hook, _ = waited(host, jobs)
    held(host)
    first, *more = [each for each in hook.notes if "aiting" in each]
    assert first.startswith("Sync cannot say at the moment whether a job runs. ")
    assert "until none does, for at most 60 minutes" in first and "cancel" not in first
    assert ["cannot say" in each for each in more] == [True, True, False]


def test_while_the_database_fails_it_waits_without_a_line_for_each_question(host):
    jobs = Jobs(host, 9000)
    healthy, real, turns = host.podman.healthy, host.podman.passes, []

    def passes(*given):
        turns.append(real(*given))
        healthy["steps_unsure"] = jobs.now
        return turns[-1]

    host.podman.passes, healthy["database"] = passes, False
    refused(host, "cannot say whether a job runs", jobs)
    # Never at once, and for the ten minutes that the spec gives it.
    assert set(turns) == {5} and jobs.now == drain.UNSURE
    left = [each for each in jobs.hook.notes if each.startswith("Still waiting")]
    assert 9 <= len(left) <= 12


@pytest.mark.parametrize("field", ["steps_stuck", "steps_unsure"])
def test_what_to_do_is_shown_whole(host, field):
    Jobs(host, 9000)
    host.podman.healthy[field] = 600
    no = refused(host, "nothing of Sync's was stopped")
    assert len(f"{no.reason} {no.advice}") < 600 and drain.THEN in no.advice
    stop = "sudo systemctl stop parishkit-sync.service"
    assert (stop in no.advice) is (field == "steps_unsure")


def test_somebody_who_lowers_the_flag_ends_the_wait(host):
    jobs = Jobs(host, 9000)
    real = host.podman.passes

    def passes(*given):
        took = real(*given)
        host.podman.flag = None
        return took

    host.podman.passes = passes
    refused(host, "somebody turned Sync's maintenance mode off", jobs)


def test_a_job_that_even_sync_does_not_stop_at_its_limit_is_given_up(host):
    jobs = Jobs(host, 9000, limit=600, stuck=10**9)  # It never says so.
    refused(host, "goes on after its time limit", jobs)
    assert 600 + drain.SLACK < jobs.now < 600 + drain.SLACK + 120


@pytest.mark.parametrize("when", [0, 100])
def test_a_sync_that_gives_no_answer_for_a_minute_is_repaired(host, when):
    jobs = Jobs(host, 9000)
    jobs.mute = when
    jobs.tick(1)
    hook, _ = fetched(host)
    jobs.hook = hook
    install_setup.setup(hook, given())
    assert state.held(host.durable()) and running(host) == set()
    assert (host.podman.flag is not None) is (when > 0)
    (said,) = [each for each in hook.notes if "cannot tell whether a job runs" in each]
    assert "healthcheck: no HTTP" in said
    # A minute of asking; behind the flag the turn's own last questions come first.
    assert 60 <= jobs.now - max(when, 1) <= 60 + oneoff.TURN
    # The repaired Sync answers, and the flag goes down.
    del host.podman.answers["--json"]
    start(host)
    finished(host, NAME)


def test_a_sync_that_answers_again_is_waited_for_with_the_flag_up_again(host):
    jobs = Jobs(host, 200, 600)
    ends = [None, Outcome(-15, b"lowered\n", timed_out=True)]
    real = host.podman.drain

    def drained(argv, call):
        if ends and (end := ends.pop(0)):
            host.podman.flag = None  # As the call does that is ended at its limit.
            return ended(end, call)
        return real(argv, call)

    host.podman.drain = drained
    waited(host, jobs)
    held(host)
    assert host.podman.flag == MINE


def test_a_flag_that_is_raised_again_gives_the_job_its_whole_time_again(host):
    # Sync counts the limit from when the flag went up last.
    jobs = Jobs(host, 100_000, limit=600)
    real, turns = host.podman.drain, []

    def drained(argv, call):
        turns.append(argv)
        if len(turns) == 8:
            host.podman.flag = None
            jobs.tick(1)
            return ended(Outcome(-15, b"lowered\n", timed_out=True), call)
        return real(argv, call)

    host.podman.drain = drained
    waited(host, jobs)
    held(host)
    assert jobs.events[1][0] == "interrupted" and jobs.now > 600 + drain.SLACK


def test_a_sync_that_is_down_is_not_waited_for(host):
    host.systemctl.active.discard(SYNC)
    host.podman.containers.pop("parishkit-sync")
    hook, _ = fetched(host)
    left = hook.left
    install_setup.setup(hook, given())
    assert hook.left == left  # No wait for an answer.
    assert not [each for each in host.calls if oneoff.DRAIN in each.argv]
    assert state.held(host.durable()) and host.podman.flag is None


def test_a_crash_loop_is_repaired(host):
    host.systemctl.crash(SYNC, comes_back=False)
    hook, _ = waited(host)
    assert any("cannot tell" in each for each in hook.notes)
    start(host)
    finished(host, NAME)


# Whose the flag is.


@pytest.mark.parametrize("stops_sync", [True, False])
def test_the_flag_of_a_repair_that_was_killed_goes_down(host, stops_sync):
    host.podman.flag = drain.REASON.format(120)
    if not stops_sync:
        install(host)
        start(host)
        host.podman.flag, host.calls[:] = drain.REASON.format(120), []
    install(host)
    assert bool(stops(host)) is stops_sync
    if stops_sync:
        assert host.podman.flag == MINE  # With the time of now.
    hook = start(host)
    finished(host, NAME)
    assert hook.notes[-1].endswith("which a repair turned on, is off again.")


@pytest.mark.parametrize("reason", [TOLD, "Updating to 1.4.0 once the job ended", ""])
@pytest.mark.parametrize("busy", [True, False])
def test_anybody_elses_flag_stays_up_and_that_is_said(host, reason, busy):
    jobs = Jobs(host, *([200] if busy else []), 600)
    host.podman.flag = reason
    hook, _ = waited(host, jobs)
    held(host)
    assert host.podman.flag == reason
    assert all(oneoff.LOWER not in each.argv for each in host.calls)
    (said,) = [each for each in hook.notes if "maintenance mode already" in each]
    assert (reason or "with no reason") in said and "stays on" in said
    start(host)
    assert host.podman.flag == reason
    hook = Hook(host)
    assert install_start.health(hook, given()) == []
    (said,) = hook.notes
    assert (reason or "with no reason") in said
    assert "sudo podman exec parishkit-sync parishkit-sync maintenance off" in said
    assert len(jobs.line) == (1 if busy else 0)


def test_a_refusal_leaves_anybody_elses_flag(host):
    Jobs(host, 9000, stuck=0).tick(1)
    host.podman.flag = TOLD
    hook, before = fetched(host)
    with pytest.raises(HookFailed, match="could not be stopped"):
        install_setup.setup(hook, given())
    untouched(host, before)
    assert host.podman.flag == TOLD


@pytest.mark.parametrize("reason", [TOLD, ""])
def test_a_refusal_leaves_a_flag_that_somebody_changed_meanwhile(host, reason):
    jobs = Jobs(host, 9000, stuck=100)
    real = host.podman.passes

    def passes(*given):
        took = real(*given)
        host.podman.flag = reason
        return took

    host.podman.passes = passes
    hook, before = fetched(host)
    jobs.hook = hook
    with pytest.raises(HookFailed, match="could not be stopped"):
        install_setup.setup(hook, given())
    untouched(host, before)
    assert host.podman.flag == reason


def test_a_refusal_lowers_its_own_flag_though_its_reason_cannot_be_read(host):
    host.podman.answers[str(paths.IMAGE_FLAG)] = lambda *_: Outcome(126, b"no head\n")
    refused(host, "could not be stopped", Jobs(host, 9000, stuck=100))


def test_once_sync_is_held_a_failed_stop_leaves_the_flag_to_the_next_run(host):
    hook, _ = fetched(host)
    host.systemctl.stubborn = {SYNC}
    with pytest.raises(HookFailed, match="did not stop within"):
        install_setup.setup(hook, given())
    assert state.held(host.durable()) and host.podman.flag == MINE


@pytest.mark.parametrize("answers", [1, 2])
def test_a_sync_that_is_slow_to_answer_after_its_start_is_asked_twice(host, answers):
    """And what the first start could not see, ``health`` turns off."""
    install(host)
    real, silent = host.podman._exec, [True] * answers

    def answer(name, words):
        if words[-1] == "--json" and silent:
            silent.pop()
            return Outcome(1, b"healthcheck: no HTTP\n")
        return real(name, words)

    host.podman._exec = answer
    hook = start(host)
    assert (host.podman.flag is None) is (answers == 1)
    assert (drain.OFF_AGAIN in hook.notes) is (answers == 1)
    hook = Hook(host)
    assert install_start.health(hook, given()) == [] and host.podman.flag is None
    assert hook.notes == ([] if answers == 1 else [drain.OFF_AGAIN])


def test_a_repairs_flag_that_stays_up_is_said_to_be_a_repairs(host):
    host.podman.flag = MINE
    host.podman.answers["off"] = lambda *_: Outcome(1, b"No space left\n")
    hook = Hook(host)
    assert install_start.health(hook, given()) == []
    (said,) = hook.notes
    assert "A repair turned that on" in said and "No space left" in said
    assert "run the installer again, or turn it off: sudo podman exec" in said
    assert "No repair" not in said


def test_a_flag_whose_reason_cannot_be_read_is_nobodys_for_sure(host):
    host.podman.flag = MINE
    host.podman.answers[str(paths.IMAGE_FLAG)] = lambda *_: Outcome(126, b"no head\n")
    hook = Hook(host)
    assert install_start.health(hook, given()) == [] and host.podman.flag == MINE
    (said,) = hook.notes
    assert "could not be read" in said and "may be from a repair" in said
    assert "No repair" not in said and "turn it off: sudo podman exec" in said


def test_a_flag_whose_reason_cannot_be_read_stays(host):
    host.podman.flag = MINE
    host.podman.answers[str(paths.IMAGE_FLAG)] = lambda *_: Outcome(126, b"no head\n")
    install(host)
    start(host)
    assert host.podman.flag == MINE and running(host) == BOTH


def test_a_stop_that_is_refused_lowers_the_flag(host):
    # Caddy's container outlived its service, which is seen only once Sync is idle.
    outlived(host)
    host.systemctl.active = {SYNC}
    host.systemctl.stubborn = BOTH
    refused(host, "did not go within 60 s")


def test_a_flag_that_does_not_go_down_is_said_with_what_to_do(host):
    host.podman.answers["off"] = lambda *_: Outcome(1, b"No space left\n")
    install(host)
    with pytest.raises(HookFailed, match="maintenance mode off failed") as no:
        start(host)
    assert "No space left" in str(no.value) and "run the installer again" in str(
        no.value
    )
    del host.podman.answers["off"]
    install(host)
    start(host)
    finished(host, NAME)


def test_a_flag_that_cannot_be_raised_is_no_answer(host):
    # As on a full disk, where a repair is needed.
    host.podman.answers[MINE] = lambda *_: Outcome(1, b"No space left\n")
    hook, _ = waited(host)
    assert any("No space left" in each for each in hook.notes)
    assert state.held(host.durable())
