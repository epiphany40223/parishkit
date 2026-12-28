"""An update that fails and goes back to the release before by itself
(the host-tooling spec's P-7, #3214), over the fake Docker of
``fakedocker`` (tier L): when it does, what it does and says, and that every
doubt, and every failure on the way, leaves the site for a person with the
right commands.

The host half's rollback mode is a fake here, which reports as the real one
does: ``tests/stewardship/test_upgrade_host_progress.py`` holds its lines to
the real script, and ``tests/stewardship/test_whole_update.py`` goes back
with that script whole.
"""

import contextlib
import datetime

import pytest
from hosttools.fakeprogram import Outcome

from parishkit.hosttools import durable, statefiles
from parishkit.hosttools.supervise import Unfinished
from parishkit.stewardship import update_status
from parishkit.stewardship.host import change, docker, notice, paths
from parishkit.stewardship.jobs.update_facts import plain_cause

from ..test_update_health import FAILED as UPDATE_FAILED
from ..test_update_health import watched
from .fakedocker import COMPOSE, FAILED, GOOD, PROJECT, WENT_BACK
from .test_before import NEXT, OWN, RUNNING, STATE, TARGET
from .test_change import (
    SIGNAL,
    SITE_UP,
    advice,
    ended,
    events,
    next_steps,
    nightly,
    read,
    rolled_back,
    said,
    three,
    told,
)
from .test_change import host as host  # noqa: PLC0414 - the shared fixture
from .test_update import started

# The one report of a failed change after which the updater goes back.
UNBEGUN = (*GOOD[:5], "outcome=failed")
# A going back without its backup's off-site copy (#4116).
UNCOPIED = (*WENT_BACK[:5], "copy=missing", *WENT_BACK[5:])
START = f"sudo /usr/bin/docker compose -f {COMPOSE} -p {PROJECT} up --detach "


@pytest.fixture
def failing(host):
    """A server whose update fails with the site down and nothing begun."""
    host.docker.reports = UNBEGUN
    return host


def held(host, begun=True):
    """Whether the last run left the site for a person, its record and its
    release marked failed; ``begun`` is whether going back had started."""
    kept = read(host, paths.FILES.changing)
    note = next_steps(host)
    assert note.startswith(change.LOOK_BACK if begun else change.LOOK)
    for command in (f"{change.UPDATE} --resume", change.RECORD_RUNNING):
        assert f"\n{command}\n" in note
    assert "PROJECT-rollback-..." in note
    # The way without the internet, where going back did not bring the site up.
    down = begun and change.ALL_BUT[0] not in note and change.LOOK_DONE not in note
    assert (change.NO_LINK in note) == down
    assert change.WENT_BACK[:18] not in "".join(said(host, "note"))
    return kept["failed"] and read(host, paths.FILES.status)["held_for_person"]


def test_an_update_that_began_nothing_goes_back_by_itself(failing):
    status, out, errors = started(failing, "--now")
    end = ended(failing)
    assert (status, errors) == (2, "")
    assert (end["outcome"], end["step"]) == ("failed", "change")
    assert end["message"] == (
        "change: the upgrade did not finish (its last phase: offline). "
        f"Rolled back to {RUNNING.tag}."
    )
    # The old release runs whole, its scheduler in a new container.
    running = failing.docker.running
    assert {running[name] for name in SITE_UP} == {OWN}
    done = failing.docker.done
    acts = ("compose stop", "host half", "host back", "compose up", "compose up all")
    assert [kind for kind in done if kind in acts] == [
        *("compose stop", "host half", "host back"),
        # Once, anew: the engine's ``barrier_off`` has nothing left to do.
        "compose up",
    ]
    # The site is free, the release marked, and the old one recorded still.
    assert failing.read(paths.FILES.changing) is None
    state = read(failing, paths.FILES.state)
    assert state["release"] == RUNNING.tag
    mark = state["failed"]
    assert (mark["release"], mark["outcome"]) == (TARGET.tag, update_status.UNDONE)
    found = read(failing, paths.FILES.status)
    assert (found["held_for_person"], found["running"]) == (False, RUNNING.tag)
    # Said: that it goes back, and, last of all, that nothing needs doing now,
    # and where to look whether a setting is lost (#4082).
    notes = said(failing, "note")
    words = {"new": TARGET.tag, "old": RUNNING.tag, "but": ""}
    lines = (change.GOING_BACK, change.RUNS_AGAIN, change.WENT_BACK, change.NOT_KEPT)
    going, runs, went, not_kept = (line.format(**words) for line in lines)
    assert notes.index(going) < notes.index(runs)
    assert notes[-3:] == [went, not_kept, notice.QUIET]
    assert out.index(end["message"]) < out.index(went)
    assert "What to do next" not in out and "scheduler is stopped" not in out
    assert change.NOT_COPIED not in notes
    # The portal runs, and tells its Administrators itself.
    assert notice.QUIET in notes and failing.docker.notices == []


def test_going_back_without_its_off_site_copy_says_so(failing):
    """#4116: the site runs again, and the log names the backup that is not
    off-site yet, after the line that nothing needs doing."""
    failing.docker.back = UNCOPIED
    out = started(failing, "--now")[1]
    assert "Rolled back to" in ended(failing)["message"]
    assert failing.read(paths.FILES.changing) is None
    notes = said(failing, "note")
    assert notes[-3:] == [change.NOT_KEPT, change.NOT_COPIED, notice.QUIET]
    assert notes.count(change.NOT_COPIED) == 1 and "without an off-site copy" in out
    # A later update's going back that made its copy says nothing of it.
    failing.docker.back = WENT_BACK
    seen = len(notes)
    assert started(failing, "--now", "--to", TARGET.tag)[0] == 2
    assert change.NOT_COPIED not in said(failing, "note")[seen:]


def test_going_back_that_fails_without_its_copy_says_so(failing):
    """The log and the server's own notice both."""
    failing.docker.back = (*UNCOPIED[:8], "outcome=failed")
    started(failing, "--now")
    assert held(failing)
    message = ended(failing)["message"]
    assert f"{change.WAITS}{change.NOT_OFF_SITE}." in message
    assert "characters)" not in message
    assert change.NOT_OFF_SITE.removeprefix(". ") in plain_cause(message)
    notes = said(failing, "note")
    assert notes.count(change.NOT_COPIED) == 1
    assert notes.index(change.NOT_COPIED) < notes.index(change.LOOK_BACK)


def test_an_update_whose_own_copy_failed_never_goes_back(failing):
    """Its host half ends before it stops web, and starts all again: only a
    report with ``phase=stopped`` is gone back from."""
    assert b"\nphase=stopped\n" in change.UNBEGUN
    failing.docker.reports = (*GOOD[:3], "undone=yes", "outcome=abandoned")
    started(failing, "--now")
    assert ended(failing)["outcome"] == "abandoned"
    assert "host back" not in failing.docker.done


def test_the_host_half_is_run_as_a_rollback_to_the_release_before(failing):
    started(failing, "--now")
    argv, call = failing.docker.given_back
    assert argv == (
        *("/usr/bin/bash", f"{paths.WORK_DIR}/target-{docker.HOST_HALF}", "-"),
        *(OWN, STATE["root"], PROJECT, STATE["yaml"], STATE["install_id"]),
        *("0", "rollback"),
    )
    run = {event["run"] for event in events(failing)}
    assert call.env == (
        ("PARISHKIT_UPDATE_RUN_ID", *run),
        ("PARISHKIT_UPDATE_PROGRESS_FILE", str(paths.BACK_PROGRESS)),
    )
    # As the upgrade's own run: silent, its limit and grace, both locks.
    assert (call.silent, call.output, len(call.locks)) == (True, None, 2)
    assert (call.limit, call.grace) == (docker.HOST_HALF_LIMIT, 3600.0)


def test_the_portal_tells_of_it_once_and_the_release_is_not_tried_again(
    failing, tmp_path, monkeypatch
):
    monkeypatch.setattr(update_status, "VERSION", "1.60.0")
    site = watched(tmp_path / "update-status.json", monkeypatch)
    failing.wall.now = datetime.datetime.fromisoformat(
        "2027-01-10T04:00-05:00"
    ).timestamp()
    assert started(failing, "--now")[0] == 2
    assert told(failing, site) == ([(UPDATE_FAILED, "opened")], ["failed"])
    failing.docker.reports, failing.docker.done = GOOD, []
    code, _ = nightly(failing, 11)
    assert (code, ended(failing)["outcome"]) == (0, "none")
    assert advice(TARGET.tag) in [each["message"] for each in events(failing)]
    assert "compose stop" not in failing.docker.done
    assert told(failing, site) == ([], ["failed"])
    # A newer release is installed in its turn, over the reports left here.
    three(failing)
    nightly(failing, 12)
    assert ended(failing)["to"] == "stewardship-v1.63.0"


def test_a_later_update_may_go_back_again(failing):
    started(failing, "--now")
    assert failing.read(paths.BACK_PROGRESS) is not None
    assert started(failing, "--now", "--to", TARGET.tag)[0] == 2
    assert "Rolled back to" in ended(failing)["message"]
    failing.docker.reports = GOOD
    assert started(failing, "--now", "--to", TARGET.tag)[0] == 0
    # A new change's own begins with neither report.
    assert failing.read(paths.BACK_PROGRESS) is None


def test_a_host_half_stopped_at_its_limit_is_gone_back_from_by_its_file(failing):
    failing.docker.half = Outcome(timed_out=True)
    assert started(failing, "--now")[0] == 2
    assert "Rolled back to" in ended(failing)["message"]


def test_a_scheduler_stopped_before_the_update_stays_stopped(failing):
    failing.docker.running.pop("scheduler")
    out = started(failing, "--now")[1]
    assert "Rolled back to" in ended(failing)["message"]
    assert "scheduler" not in failing.docker.running
    assert "compose up" not in failing.docker.done
    assert f"runs {RUNNING.tag} again{change.STILL_STOPPED}." in out


@pytest.mark.parametrize(
    ("reports", "half"),
    [
        # A migration began, or ended; a background service was started.
        ((*GOOD[:6], "outcome=failed"), None),
        ((*GOOD[:7], "outcome=failed"), None),
        ((*GOOD[:5], "phase=online", "background=started", "outcome=failed"), None),
        # The new release serves.
        ((*GOOD[:5], "phase=online", "outcome=failed"), None),
        # Nothing was retargeted; or web was down before.
        ((*GOOD[:3], "outcome=failed"), None),
        ((*GOOD[:4], "outcome=failed"), None),
        ((*GOOD[:2], "resumed=yes", *GOOD[2:5], "outcome=failed"), None),
        # A line may be missing.
        (GOOD[:5], Outcome(137)),
        (GOOD[:5], None),
        # A line this updater does not know, or never written so.
        ((*GOOD[:5], "later=x", "outcome=failed"), None),
        # A change never goes on without its copy (#4116).
        ((*GOOD[:3], "copy=missing", *GOOD[3:5], "outcome=failed"), None),
        ((*GOOD[:5], "what is this", "outcome=failed"), None),
        (("contract=2", *UNBEGUN[1:]), None),
        # The right last values, but not the one report: out of order, twice,
        # torn after the end, or with a line missing.
        ((*GOOD[:4], "phase=online", "phase=offline", "outcome=failed"), None),
        ((*GOOD[:4], "outcome=failed", "phase=offline"), None),
        ((*UNBEGUN, *UNBEGUN), None),
        ("\n".join((*UNBEGUN, "outc")), None),
        ((UNBEGUN[0], *UNBEGUN[2:]), None),
        ((*UNBEGUN[:2], *UNBEGUN[3:]), None),
        ((*UNBEGUN[:3], *UNBEGUN[4:]), None),
        # The new release's scheduler was started, and failed.
        (GOOD, None),
    ],
)
def test_any_doubt_is_left_for_a_person(host, reports, half):
    host.docker.reports, host.docker.half = reports, half
    if reports == GOOD:
        host.docker.ends["compose up"] = FAILED
    assert started(host, "--now")[0] == 2
    assert held(host, begun=False)
    assert "host back" not in host.docker.done
    assert host.read(paths.BACK_PROGRESS) is None


def test_a_resume_never_goes_back(host):
    # Its earlier try may have migrated, whatever this one's file says.
    host.docker.reports = (*GOOD[:6], "outcome=failed")
    started(host, "--now")
    host.docker.reports = UNBEGUN
    assert started(host, "--resume")[0] == 2
    assert "host back" not in host.docker.done
    assert read(host, paths.FILES.changing)["failed"] is True


def test_a_record_that_cannot_be_written_is_left_for_a_person(failing, monkeypatch):
    def full(found):
        """The disk is full."""
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(change, "record", full)
    assert started(failing, "--now")[0] == 2
    assert "host back" not in failing.docker.done
    assert read(failing, paths.FILES.changing)["migrations"] == "partial"


def test_a_signal_during_the_change_is_left_for_a_person(failing):
    failing.docker.half = SIGNAL
    started(failing, "--now")
    assert ended(failing)["outcome"] == "interrupted"
    assert held(failing, begun=False)
    assert "host back" not in failing.docker.done


@pytest.mark.parametrize(
    ("back", "half", "phase"),
    [
        # Its checks refused: the old release's upgrade check, say.
        (None, None, "nothing"),
        ((*WENT_BACK[:2], "outcome=abandoned"), None, "prepare"),
        ((*WENT_BACK[:4], "outcome=failed"), None, "stopped"),
        ((*WENT_BACK[:7], "outcome=failed"), None, "offline"),
        # The old release serves, but not all of it started or passed.
        ((*WENT_BACK[:-1], "outcome=failed"), None, "online"),
        (WENT_BACK[:-1], Outcome(137), "online"),
        (("contract=1", "what is this"), None, "offline"),
    ],
)
def test_going_back_that_fails_is_left_for_a_person(failing, back, half, phase):
    failing.docker.back, failing.docker.back_half = back, half
    status, out, _ = started(failing, "--now")
    end = ended(failing)
    assert (status, end["outcome"], end["step"]) == (2, "failed", "change")
    assert held(failing)
    assert f"Then rollback: going back failed too. {change.WAITS}" in end["message"]
    assert "characters)" not in end["message"]  # nothing of it was cut
    assert next_steps(failing).endswith(change.NEXT_WAITS)
    assert f"did not finish (its last phase: {phase})" in out
    assert "scheduler" not in failing.docker.running
    mark = read(failing, paths.FILES.state)["failed"]
    assert (mark["release"], mark["outcome"]) == (TARGET.tag, "left for a person")
    # It is told from the host, and the cause has the words that matter.
    assert len(failing.docker.notices) == 1
    # Then either of the ways on that it names.
    failing.docker.reports, failing.docker.done = GOOD, []
    assert started(failing, "--resume")[0] == 0
    assert read(failing, paths.FILES.state)["release"] == TARGET.tag


def test_the_scripted_rollback_ends_a_going_back_that_failed(failing):
    failing.docker.back = (*WENT_BACK[:7], "outcome=failed")
    started(failing, "--now")
    rolled_back(failing)
    assert started(failing, "--record-running")[0] == 0
    assert failing.read(paths.FILES.changing) is None
    assert read(failing, paths.FILES.state)["release"] == RUNNING.tag


def test_a_web_that_could_not_be_stopped_is_left_for_a_person(failing):
    # Behind it, a going back that fails would start the services again
    # from the file that names the new release.
    real = failing.docker.host_half

    def host_half(argv, call):
        """End with the new web still up."""
        ends = real(argv, call)
        failing.docker.running["web"] = NEXT
        return ends

    failing.docker.host_half = host_half
    out = started(failing, "--now")[1]
    assert held(failing, begun=False) and "host back" not in failing.docker.done
    assert "Going back failed: web still runs" in out


@pytest.mark.parametrize("kind", ["one-offs", "wait"])
def test_a_one_off_container_that_never_ends_is_left_for_a_person(failing, kind):
    real = failing.docker.host_half

    def host_half(argv, call):
        """Leave one behind."""
        failing.docker.one_offs = ["e" * 64]
        failing.docker.ends[kind] = FAILED
        return real(argv, call)

    failing.docker.host_half = host_half
    assert started(failing, "--now")[0] == 2
    assert held(failing, begun=False) and "host back" not in failing.docker.done


@pytest.mark.parametrize("kind", ["compose up", "sources"])
def test_an_old_scheduler_that_fails_names_the_command_that_starts_it(failing, kind):
    real = failing.docker.host_back

    def host_back(argv, call):
        """The scheduler's start or check fails after it."""
        failing.docker.ends[kind] = FAILED
        return real(argv, call)

    failing.docker.host_back = host_back
    out = started(failing, "--now")[1]
    message = ended(failing)["message"]
    assert "Then rollback: the release before runs again, but " in message
    assert held(failing)
    assert failing.docker.running["web"] == OWN
    lines = next_steps(failing).splitlines()
    (command,) = [line for line in lines if line.startswith("sudo /usr/bin/docker")]
    assert command.startswith(START) and command.endswith(" scheduler")
    assert lines.index(command) < lines.index(change.RECORD_RUNNING)
    assert command in out
    # They end the hold, as they say.
    failing.docker.ends.clear()
    failing.docker.running["scheduler"] = OWN
    failing.docker.versions[OWN] = "1.60.0"
    assert started(failing, "--record-running")[0] == 0
    assert failing.read(paths.FILES.changing) is None


# Where a run may be cut while it goes back, by what is then called: before
# its host half, in it, and at the old scheduler's start.
def cut_at(host, kind, raises):
    """Have the first call of ``kind`` after the failed change end the run."""
    real = host.docker.host_half

    def host_half(argv, call):
        """End it only from here on, and in this run alone."""
        host.docker.ends[kind] = Outcome(raises=raises)
        host.docker.host_half = real
        return real(argv, call)

    host.docker.host_half = host_half


@pytest.mark.parametrize("kind", ["host back", "compose up", "sources"])
def test_a_signal_while_it_goes_back_is_left_for_a_person(failing, kind):
    cut_at(failing, kind, SIGNAL.raises)
    started(failing, "--now")
    end = ended(failing)
    assert (end["outcome"], end["step"]) == ("interrupted", "rollback")
    assert "held for a person" in end["message"]
    assert held(failing)
    # The next run changes nothing, and names the same two commands.
    failing.docker.ends.clear()
    failing.docker.done = []
    assert started(failing, "--now")[0] == 1
    assert "held for a person" in ended(failing)["message"]
    assert not {"host half", "host back"} & set(failing.docker.done)


def test_a_call_that_cannot_be_stopped_while_it_goes_back_says_what_to_do(failing):
    failing.docker.back_half = Outcome(raises=Unfinished("going back"))
    assert started(failing, "--now")[0] == 2
    assert "No other step runs while it may still act" in ended(failing)["message"]
    assert held(failing)


# Once the release before runs, nothing is left that asks Docker, so no failure
# there and no signal can hold a site that runs.
@pytest.mark.parametrize("ends", [SIGNAL, FAILED])
def test_nothing_can_fail_once_it_has_gone_back(failing, monkeypatch, ends):
    real = change.Change.go_back

    def go_back(self, context):
        """Every later start or check of the scheduler ends so."""
        real(self, context)
        failing.docker.ends |= {"compose up": ends, "sources": ends}

    monkeypatch.setattr(change.Change, "go_back", go_back)
    assert started(failing, "--now")[0] == 2
    assert ended(failing)["message"].endswith(f"Rolled back to {RUNNING.tag}.")
    assert failing.read(paths.FILES.changing) is None


@pytest.mark.parametrize("ends", [SIGNAL, Outcome(raises=SystemExit(137))])
def test_a_missing_copy_is_told_of_after_a_signal_or_a_lost_power(failing, ends):
    """By the run itself, or by the next, from the report on the disk; a resume
    then makes the change whole, with both reports gone."""
    failing.docker.back = UNCOPIED[:7]
    failing.docker.back_half = ends
    with contextlib.suppress(SystemExit):
        started(failing, "--now")
    failing.docker.one_off = None
    if ends is not SIGNAL:
        assert change.NOT_COPIED not in said(failing, "note")
        assert started(failing, "--now")[0] == 1
    assert said(failing, "note").count(change.NOT_COPIED) == 1
    assert next_steps(failing).startswith(change.LOOK_BACK)
    failing.docker.reports = UNBEGUN
    failing.docker.done = []
    failing.docker.running.pop("scheduler", None)
    assert started(failing, "--resume")[0] == 2
    assert "host back" not in failing.docker.done
    assert failing.read(paths.BACK_PROGRESS) is None


@pytest.mark.parametrize("step", ["mark", "record"])
def test_going_back_that_cannot_be_recorded_says_what_to_do(failing, monkeypatch, step):
    # The disk is full, say. The old release runs, but the site is held.
    write, remove = statefiles.write_state, durable.Durable.remove

    def full(done, late):
        """``done``, or a full disk where ``late`` says so."""

        def act(store, *given):
            """Do it, or fail."""
            if late(*given):
                raise OSError(28, "No space left on device")
            return done(store, *given)

        return act

    with monkeypatch.context() as patched:
        if step == "mark":
            late = full(write, lambda files, state: state.get("failed"))
            patched.setattr(statefiles, "write_state", late)
        else:
            late = full(remove, lambda path: path == paths.FILES.changing)
            patched.setattr(durable.Durable, "remove", late)
        out = started(failing, "--now")[1]
    message = ended(failing)["message"]
    assert f"Then {step} failed (" in message and "No space left" in message
    assert "The site is held for a person." in message
    assert f"runs {RUNNING.tag} again." in out and change.WENT_BACK[:18] not in out
    lines = (change.LOOK_DONE, *change.WENT_UNSAID, *change.OTHERWISE)
    assert next_steps(failing).startswith("\n".join(lines))
    # What it names first ends the hold.
    failing.docker.versions[OWN] = "1.60.0"
    assert started(failing, "--record-running")[0] == 0
    assert failing.read(paths.FILES.changing) is None
    assert read(failing, paths.FILES.state)["release"] == RUNNING.tag


@pytest.mark.parametrize(
    ("kind", "begun"),
    [("one-offs", False), ("host back", True), ("compose up", None), ("sources", None)],
)
def test_power_lost_while_it_goes_back_is_left_for_a_person(failing, kind, begun):
    # Killed: nothing of the run goes on, so the next one finds the record
    # unmarked, and the change's own file says that it had begun.
    if kind == "host back":  # cut once it has reported something
        failing.docker.back = WENT_BACK[:4]
        failing.docker.back_half = Outcome(raises=SystemExit(137))
    else:
        cut_at(failing, kind, SystemExit(137))
    with contextlib.suppress(SystemExit):
        started(failing, "--now")
    assert read(failing, paths.FILES.changing)["failed"] is False
    failing.docker.ends.clear()
    failing.docker.one_off, failing.docker.done = None, []
    assert started(failing, "--now")[0] == 1
    assert "This run marked it so" in ended(failing)["message"]
    lines = (change.LOOK, *change.OTHERWISE, change.MAY_WAIT)
    if begun:
        lines = (change.LOOK_BACK, *change.OTHERWISE, change.NO_LINK, change.MAY_WAIT)
    elif begun is None:  # its host half was done: only the last steps are left
        lines = (change.LOOK_DONE, *change.WENT_UNSAID, *change.OTHERWISE)
    assert next_steps(failing) == "\n".join(lines)
    assert read(failing, paths.FILES.changing)["failed"] is True
    assert not {"host half", "host back"} & set(failing.docker.done)
    # Its release counts as failed, and a resume makes the change whole.
    failing.docker.reports = GOOD
    failing.docker.running.pop("scheduler", None)
    assert started(failing, "--resume")[0] == 0
    assert read(failing, paths.FILES.state)["release"] == TARGET.tag
