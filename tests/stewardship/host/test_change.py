"""``parishkit-stewardship-update --now``, over a fake Docker (tier L).

Each run goes through the tool's own ``main``, the shared entry point and
the shared engine, with Stewardship's real hooks and releases: GitHub's
list, the records and cosign are ``test_update``'s fakes, Docker and the
upgrade's host half ``fakedocker``'s. The host half's contract
(HT-R-047) is held to the real script's text, which is read, never run
here: ``tests/stewardship/test_upgrade_host_progress.py`` has these same
runs read the progress file the real script writes, in a container,
Docker still this fake. The real ``Host.run`` and lock holder give a
silent call no output in tier P
(``tests/sync/host/process/test_locks.py``).
"""

import datetime
import json
import math
import re
from collections import Counter
from pathlib import Path

import pytest
from hosttools import fakecosign
from hosttools.fakecurl import scripted
from hosttools.fakeprogram import Outcome
from hosttools.test_timer import systemd

from parishkit.hosttools import cosign, hooks, statefiles
from parishkit.hosttools.supervise import Interrupted
from parishkit.stewardship.host import change, docker, paths, published, release

from .fakedocker import APP, COMPOSE, FAILED, GOOD, PROJECT, SCRIPTS
from .test_before import NEXT, OWN, PAIRED, RUNNING, STATE, TARGET, server
from .test_update import entry, listed, listing, publish, record, started

SITE_UP = ("web", "scheduler", "worker", "mail-dispatch")


def recorded(version, image, **fields):
    """A release's record, its images as Docker has them here."""
    return record(version, stewardship_image=image, **PAIRED, **fields)


def release_of(host, version, image, **fields):
    """Publish a release, its image signed."""
    publish(host, version, data=recorded(version, image, **fields))
    own = release.SIGNED_BY.identity(version)
    kinds = (fakecosign.SIGNATURE, *fakecosign.TYPES)
    host.cosign.signed[image] = {(kind, own, cosign.OIDC_ISSUER) for kind in kinds}


@pytest.fixture
def host():
    """A server that runs 1.60.0 and is set up for updates, with 1.61.0
    published, and systemd to answer the update policy's questions."""
    found = server()
    systemd(found)
    found.plant_dir(paths.LIB_DIR.parent)
    found.plant(paths.COSIGN, fakecosign.BINARY, mode=0o755)
    found.plant_dir(paths.STATE_DIR, mode=0o700)
    statefiles.write_state(found.durable(), paths.FILES, STATE)
    listed(found, listing(entry("1.61.0"), entry("1.60.0")))
    release_of(found, "1.60.0", OWN)
    release_of(found, "1.61.0", NEXT)
    return found


def events(host):
    """The update log's events."""
    return [json.loads(line) for line in host.read(paths.UPDATE_LOG).splitlines()]


def said(host, event):
    """The messages of one kind of event."""
    return [each["message"] for each in events(host) if each["event"] == event]


def ended(host):
    """The last run's end event."""
    return [each for each in events(host) if each["event"] == "end"][-1]


def read(host, path):
    """A JSON file of the updater's, or None."""
    data = host.read(path)
    return None if data is None else json.loads(data)


def test_an_update_by_hand_from_the_list_of_releases_to_the_new_scheduler(host):
    host.docker.env["scheduler"] = {"PARISHKIT_DEBUG_LOGGING": "1"}
    status, out, errors = started(host, "--now")
    assert (status, errors) == (0, "")
    assert ended(host)["outcome"] == "done"
    state = read(host, paths.FILES.state)
    assert (state["release"], state["stewardship_image"]) == (TARGET.tag, NEXT)
    assert state["project"] == PROJECT and state["version"] == "1.61.0"
    assert host.read(paths.FILES.changing) is None
    assert host.stat(paths.WORK_DIR) is None and not host._handles
    # Everything runs the new release, the scheduler in a new container.
    assert {host.docker.running[name] for name in SITE_UP} == {NEXT}
    assert "scheduler" not in host.docker.env
    # The host half once, between the scheduler's stop and its start.
    done = host.docker.done
    acts = [kind for kind in done if kind in ("compose stop", "host half", "pull")]
    assert acts == ["pull", "pull", "pull", "pull", "compose stop", "host half"]
    assert done[done.index("host half") + 1 :] == [
        *("compose up", "ps", "ps", "inspect", "inspect", "debug", "sources"),
    ]
    assert change.BEGINS in said(host, "note") and change.BEGINS in out
    checks = said(host, "check")
    assert (
        sum("not compared, since this updater cannot" in each for each in checks) == 2
    )
    assert "this updater cannot send one yet" in said(host, "notify")[0]


def test_the_host_half_is_run_as_its_contract_says(host):
    started(host, "--now")
    argv, call = host.docker.given
    assert argv == (
        *("/usr/bin/bash", f"{paths.WORK_DIR}/target-{docker.HOST_HALF}", "-"),
        *(NEXT, STATE["root"], PROJECT, STATE["yaml"], STATE["install_id"]),
        *("1", "upgrade"),
    )
    run = {event["run"] for event in events(host)}
    assert call.env == (
        ("PARISHKIT_UPDATE_RUN_ID", *run),
        ("PARISHKIT_UPDATE_PROGRESS_FILE", str(paths.PROGRESS)),
    )
    # #3561: no output to fill, and an hour between TERM and KILL.
    assert (call.silent, call.output) == (True, None)
    assert (call.limit, call.grace) == (docker.HOST_HALF_LIMIT, 3600.0)
    # Both locks stay held for it.
    assert len(call.locks) == 2


@pytest.mark.parametrize(
    ("changes", "given"), [(None, "1"), (True, "1"), (False, "0"), ("maybe", "1")]
)
def test_only_a_record_that_says_so_tells_it_the_schema_stays(host, changes, given):
    upgrade = {"min_from_version": "1.0.0", "manual_prerequisites": []}
    if changes is not None:
        upgrade["schema_change"] = changes
    release_of(host, "1.61.0", NEXT, upgrade=upgrade)
    assert started(host, "--now")[0] == 0
    assert host.docker.given[0][-2:] == (given, "upgrade")


HELD = {"failed": True, "stage": "change"}
# A damaged file, read as one cut short once ``web`` was down (HT-R-047).
DAMAGED = {"migrations": "partial", "background": True, "writers_stopped": True}


@pytest.mark.parametrize(
    ("reports", "half"),
    [
        # It refused, or was killed, before its first line or its checks.
        (None, None),
        ("", None),
        ("contract=", None),
        (GOOD[:1], None),
        (GOOD[:2], Outcome(137)),
        ((*GOOD[:2], "outcome=abandoned"), None),
        # Lines without a contract are no report of this contract's.
        (GOOD[1:3], Outcome(137)),
        # It started again what it had stopped, also after a TERM at its
        # limit.
        ((*GOOD[:3], "undone=yes", "outcome=abandoned"), None),
        ((*GOOD[:4], "undone=yes", "outcome=abandoned"), Outcome(timed_out=True)),
    ],
)
def test_one_that_changed_nothing_puts_the_update_off(host, reports, half):
    host.docker.reports, host.docker.half = reports, half
    status, out, _ = started(host, "--now")
    assert (status, ended(host)["outcome"]) == (1, "abandoned")
    assert "the old release runs as before" in ended(host)["message"]
    # The scheduler runs again, in the container it had, and no record is
    # left: the next run is free to try again.
    assert {host.docker.running[name] for name in SITE_UP} == {OWN}
    assert host.read(paths.FILES.changing) is None
    assert "failed" not in read(host, paths.FILES.state)
    assert "What to do next" not in out
    host.docker.reports, host.docker.half = GOOD, None
    assert started(host, "--now")[0] == 0


@pytest.mark.parametrize(
    ("reports", "half", "left"),
    [
        # It says it failed: before the first change to the database, with
        # a migration partly done, and with the new release serving.
        (
            (*GOOD[:5], "outcome=failed"),
            None,
            {"migrations": "none", "background": False, "writers_stopped": True},
        ),
        (
            (*GOOD[:6], "outcome=failed"),
            Outcome(timed_out=True),
            {"migrations": "partial", "background": False, "writers_stopped": True},
        ),
        (
            (*GOOD[:9], "outcome=failed"),
            None,
            {"migrations": "finished", "background": True, "writers_stopped": False},
        ),
        # It failed with only the background services and web stopped: its
        # own clean-up started them again, so there is nothing to start.
        (
            (*GOOD[:4], "outcome=failed"),
            None,
            {"migrations": "none", "background": False, "writers_stopped": True},
        ),
        # Cut short past the point of no return: a line may be missing.
        (GOOD[:5], Outcome(137), {"migrations": "partial", "background": True}),
        (GOOD[:7], Outcome(137), {"migrations": "finished", "background": True}),
        # One it never writes: a damaged file.
        ((*GOOD[:2], "phase=later"), None, DAMAGED),
        ((*GOOD[:2], "what is this"), None, DAMAGED),
        ((*GOOD[:2], "=x"), None, DAMAGED),
        ((*GOOD[:2], "two words=x"), None, DAMAGED),
        (("contract=2", "outcome=done"), None, DAMAGED),
        # ``web`` was down when it began, so nothing was started.
        ((*GOOD[:2], "resumed=yes", "outcome=failed"), None, {"migrations": "none"}),
        ((*GOOD[:2], "resumed=yes"), Outcome(137), {"migrations": "none"}),
    ],
)
def test_one_that_failed_is_left_for_a_person_with_the_next_command(
    host, reports, half, left
):
    host.docker.reports, host.docker.half = reports, half
    status, out, _ = started(host, "--now")
    end = ended(host)
    assert (status, end["outcome"], end["step"]) == (2, "failed", "change")
    assert "The site is held for a person." in end["message"]
    kept = read(host, paths.FILES.changing)
    assert {**kept, **HELD, **left} == kept
    assert "scheduler" not in host.docker.running
    assert read(host, paths.FILES.state)["failed"]["release"] == TARGET.tag
    # The next command names the image, whole, and where the reason is.
    (note,) = [text for text in said(host, "note") if "What to do next" in text]
    assert f"run the scripted upgrade to {NEXT} again with" in note
    assert "STEWARDSHIP_BESIDE_UPDATER=1" in note and paths.TRANSCRIPTS in note
    # HT-R-047: a killed script's one-off container may still be working.
    assert "Wait until sudo docker ps shows no one-off container" in note
    assert note in out and "first be started again" not in out
    # And the next run refuses, changing nothing.
    host.docker.done = []
    assert started(host, "--now")[0] == 1
    assert "held for a person" in ended(host)["message"] and host.docker.done == []
    assert read(host, paths.FILES.changing) == kept


def test_one_cut_short_that_found_web_down_starts_nothing(host):
    # HT-R-047: what was down before the run is not this run's to start.
    host.docker.reports = (*GOOD[:2], "resumed=yes", "phase=stopped")
    assert started(host, "--now")[0] == 2
    assert not any("be started again" in text for text in said(host, "note"))
    assert read(host, paths.FILES.changing)["writers_stopped"] is True


@pytest.mark.parametrize("lines", [3, 4])
def test_one_cut_short_before_the_change_says_how_to_start_all_again(host, lines):
    host.docker.reports, host.docker.half = GOOD[:lines], Outcome(137)
    assert started(host, "--now")[0] == 2
    (again,) = [text for text in said(host, "note") if "be started again" in text]
    assert again.endswith(
        f"sudo docker compose -f {APP}/config/services/compose.json -p {PROJECT} "
        "up --detach --wait"
    )


def test_a_host_half_that_hangs_is_stopped_at_its_limit_and_judged_by_its_file(host):
    host.docker.reports = (*GOOD[:5], "outcome=failed")
    host.docker.half = Outcome(timed_out=True)
    assert started(host, "--now")[0] == 2
    (note,) = [text for text in said(host, "note") if "host half ended" in text]
    assert "it did not finish within its limit" in note
    assert note.endswith("failed, its last phase offline.")


def test_a_name_it_may_bring_later_is_passed_over_and_logged(host):
    host.docker.reports = (*GOOD[:2], "schema=equal", *GOOD[2:])
    assert started(host, "--now")[0] == 0
    assert "It also reported schema: passed over." in said(host, "note")


def test_a_host_half_that_never_started_puts_the_update_off(host):
    # Compose cannot name the project's file once the scheduler is stopped:
    # nothing ran, so the scheduler starts again, as after a refusal.
    stop, act = host.docker.stop, host.docker.act

    def stopped(words):
        stop(words)
        host.docker.ends["compose ls"] = FAILED

    def once(kind, said, call):
        found = act(kind, said, call)
        if kind == "compose ls":
            host.docker.ends.pop(kind, None)
        return found

    host.docker.stop, host.docker.act = stopped, once
    assert started(host, "--now")[0] == 1
    assert ended(host)["outcome"] == "abandoned"
    assert "host half" not in host.docker.done
    assert host.docker.running["scheduler"] == OWN
    assert host.read(paths.FILES.changing) is None


# A signal to the updater (Ctrl-C, a dropped session, TERM) while the host
# half runs: the supervisor stops it, its clean-up runs, and the call
# raises (#3549).
SIGNAL = Outcome(raises=Interrupted(2))
# How a person starts the scheduler again in the container it had.
START = (
    f"sudo {paths.DOCKER} compose -f {COMPOSE} -p {PROJECT} up --detach --wait "
    "--wait-timeout 900 --no-recreate --no-deps --pull never scheduler"
)


UNDONE = (*GOOD[:3], "undone=yes", "outcome=abandoned")


@pytest.mark.parametrize("reports", [None, UNDONE])
def test_a_run_stopped_while_the_host_half_changed_nothing_says_how_to_start_all(
    host, reports
):
    # Stopped before its first line, or after it started again all it had
    # stopped: the old release runs, but the scheduler the updater stopped
    # does not, and the record is left for the next run to undo (#3577).
    if reports is None:
        host.docker.ends["host half"] = SIGNAL
    else:
        host.docker.reports, host.docker.half = reports, SIGNAL
    status, out, _ = started(host, "--now")
    assert status != 0
    end = ended(host)
    assert (end["outcome"], end["step"]) == ("interrupted", "change")
    assert end["message"] == "Interrupted at change; the records are left as they are."
    assert read(host, paths.FILES.changing)["failed"] is False
    found = read(host, paths.FILES.status)
    assert (found["held_for_person"], found["running"]) == (True, RUNNING.tag)
    (note,) = [text for text in said(host, "note") if "Start it with" in text]
    assert f"Start it with: {START}." in note and note in out
    # The command starts it, in the container it had.
    assert "scheduler" not in host.docker.running
    host.docker.up(tuple(START.split())[2:])
    assert host.docker.running["scheduler"] == OWN
    # The next run refuses, as the runbook's refusal of that name says.
    assert started(host, "--now")[0] == 1
    assert "and is not marked failed: the site is held" in ended(host)["message"]


def test_a_run_stopped_before_the_host_half_started_leaves_the_record_unmarked(host):
    # A signal while the hook still asks Compose for the project's file:
    # nothing was started, so the change counts as not begun.
    stop = host.docker.stop

    def stopped(words):
        stop(words)
        host.docker.ends["compose ls"] = SIGNAL

    host.docker.stop = stopped
    started(host, "--now")
    assert ended(host)["outcome"] == "interrupted"
    assert "host half" not in host.docker.done
    assert read(host, paths.FILES.changing)["failed"] is False
    assert read(host, paths.FILES.status)["running"] == RUNNING.tag


@pytest.mark.parametrize(
    ("reports", "left", "again"),
    [
        # Its clean-up left the maintenance page up.
        (
            (*GOOD[:5], "outcome=failed"),
            {"migrations": "none", "background": False, "writers_stopped": True},
            False,
        ),
        # Killed in its clean-up, with only the background services
        # stopped: they can be started first.
        (
            GOOD[:3],
            {"migrations": "none", "background": False, "writers_stopped": True},
            True,
        ),
        # It had just finished, but the scheduler is neither started nor
        # checked.
        (
            GOOD,
            {"migrations": "finished", "background": True, "writers_stopped": False},
            False,
        ),
    ],
)
def test_a_run_stopped_once_the_host_half_changed_the_site_is_marked_failed(
    host, reports, left, again
):
    # Marked failed, so that the recovery tools take it (#3550), with what
    # to do next in the log.
    host.docker.reports, host.docker.half = reports, SIGNAL
    started(host, "--now")
    end = ended(host)
    assert (end["outcome"], end["step"]) == ("interrupted", "change")
    assert end["message"].endswith(
        "held for a person. The change's record is marked failed."
    )
    kept = read(host, paths.FILES.changing)
    assert {**kept, **HELD, **left} == kept
    notes = said(host, "note")
    assert any(text.startswith("What to do next") for text in notes)
    assert any("be started again" in text for text in notes) is again
    found = read(host, paths.FILES.status)
    assert (found["held_for_person"], found["running"]) == (True, None)
    assert "scheduler" not in host.docker.running
    host.docker.done = []
    assert started(host, "--now")[0] == 1
    assert "and is marked failed: the site is held" in ended(host)["message"]
    assert host.docker.done == []


@pytest.mark.parametrize(
    ("kind", "ends", "why"),
    [
        ("compose up", FAILED, "starting the new release's scheduler failed"),
        ("inspect", Outcome(0, f"{OWN}\n".encode()), "not stewardship-v1.61.0"),
        ("debug", Outcome(0, b"PARISHKIT_DEBUG_LOGGING=1\n"), "DEBUG_LOGGING=1"),
        ("sources", FAILED, "checking the scheduler's database logins failed"),
    ],
)
def test_a_new_scheduler_that_fails_its_checks_is_left_for_a_person(
    host, kind, ends, why
):
    real = host.docker.host_half

    def host_half(argv, call):
        host.docker.ends[kind] = ends
        return real(argv, call)

    host.docker.host_half = host_half
    assert started(host, "--now")[0] == 2
    assert why in ended(host)["message"]
    kept = read(host, paths.FILES.changing)
    assert (kept["failed"], kept["migrations"]) == (True, "finished")
    # Nothing is stopped again: ``web`` serves the new release.
    assert host.docker.running["web"] == NEXT
    assert host.docker.done.count("compose stop") == 1


def test_the_debug_setting_checked_is_the_new_schedulers_own(host):
    up = host.docker.up

    def debugging(words):
        up(words)
        host.docker.env["scheduler"] = {docker.DEBUG: "1"}

    host.docker.up = debugging
    assert started(host, "--now")[0] == 2
    assert "the scheduler has PARISHKIT_DEBUG_LOGGING=1" in ended(host)["message"]


@pytest.mark.parametrize(
    ("script", "words"),
    [
        (b"progress_contract=2\n", "speaks contract 2"),
        (b"progress_contract=1\nprogress_contract=2\n", "speaks contract 1, 2"),
        (b" progress_contract=1\n", "speaks no contract"),
        (b"echo progress_contract=1\n", "speaks no contract"),
    ],
)
def test_a_contract_this_updater_does_not_know_is_refused_with_the_site_up(
    host, script, words
):
    host.docker.registry[NEXT].files = SCRIPTS | {docker.HOST_HALF: script}
    status, out, _ = started(host, "--now")
    assert (status, ended(host)["outcome"]) == (1, "refused")
    assert words in out and "needs a newer updater" in out
    assert not {"compose stop", "host half"} & set(host.docker.done)
    assert host.read(paths.FILES.changing) is None


def test_the_last_runs_report_is_gone_before_the_next_begins(host):
    host.plant(paths.PROGRESS, b"contract=1\noutcome=done\n")
    host.docker.reports = None
    assert started(host, "--now")[0] == 1
    assert ended(host)["outcome"] == "abandoned"


def test_an_image_nobody_signed_is_never_pulled(host):
    del host.cosign.signed[NEXT]
    status, out, _ = started(host, "--now")
    assert status == 1 and "is not verified as signed" in out
    assert "pull" not in host.docker.done


def test_a_timer_run_without_the_policy_is_refused():
    # A run that is not a person's installs nothing without the update
    # policy to say when (#3574): the resolution's own guard, behind the
    # entry point's, which gives every timer's run the policy. It is
    # refused first: the stand-in run has nothing else a resolution uses.
    releases = published.Releases()
    releases.run = type("Run", (), {"now": False, "timing": None})()
    with pytest.raises(published.Refused, match="no update policy for a timer"):
        releases.resolve(None, RUNNING)


def test_the_timer_installs_in_its_turn_by_the_policy_file(host):
    # #3574: the default window is 02:00 to 05:00 in the server's zone
    # (systemd's, New York here); 1.61.0 was published on 2026-12-01.
    night = datetime.datetime.fromisoformat("2027-01-15T01:00-05:00")
    host.wall.now = night.timestamp()
    status, _, _ = started(host, "--timer")
    assert (status, ended(host)["outcome"]) == (0, "none")
    assert "compose stop" not in host.docker.done and host.curl.calls == []
    host.wall.now += 3 * 3600
    status, _, _ = started(host, "--timer")
    assert (status, ended(host)["outcome"]) == (0, "done")
    found = read(host, paths.FILES.status)
    turn = found["turn_used"]
    assert found["last_successful_check"]["turn"] == turn == "2027-01-15"


def test_the_timer_waits_for_a_release_to_be_old_enough(host):
    # P-4: two days by default; 1.61.0 was published at noon UTC on
    # 2026-12-01, so in the next night's window, past any server's turn's
    # beginning (its first half), it is not yet old enough.
    night = datetime.datetime.fromisoformat("2026-12-02T03:45-05:00")
    host.wall.now = night.timestamp()
    status, _, _ = started(host, "--timer")
    end = ended(host)
    assert (status, end["outcome"], end["step"]) == (75, "deferred", "resolve")
    assert end["message"].startswith(
        f"{TARGET.tag} cannot be installed yet: it is not yet 2 days old"
    )
    assert "compose stop" not in host.docker.done
    assert read(host, paths.FILES.status)["waiting"]["release"] == TARGET.tag


def three(host):
    """1.62.0 and 1.63.0 published too."""
    versions = ("1.63.0", "1.62.0", "1.61.0", "1.60.0")
    listed(host, listing(*map(entry, versions)))
    for version, digit in (("1.62.0", "8"), ("1.63.0", "9")):
        image = f"{release.REPOSITORY}@sha256:{digit * 64}"
        release_of(host, version, image)


def test_a_person_may_name_the_release(host):
    three(host)
    assert started(host, "--now", "--to", TARGET.tag)[0] == 0
    assert read(host, paths.FILES.state)["release"] == TARGET.tag


@pytest.mark.parametrize(
    ("tag", "status", "words"),
    [
        (RUNNING.tag, 0, "already runs; nothing to do"),
        ("stewardship-v1.59.0", 1, "is no published Stewardship release newer"),
        ("stewardship-v1.99.0", 1, "is no published Stewardship release newer"),
        ("sync-v1.61.0", 1, "is no published Stewardship release newer"),
        ("stewardship-v1.62.0", 1, "cannot be installed over stewardship-v1.60.0"),
    ],
)
def test_a_release_that_cannot_be_the_target_is_refused(host, tag, status, words):
    three(host)
    upgrade = {"min_from_version": "1.61.0", "manual_prerequisites": []}
    image = f"{release.REPOSITORY}@sha256:{'8' * 64}"
    release_of(host, "1.62.0", image, upgrade=upgrade)
    found, out, _ = started(host, "--now", "--to", tag)
    assert found == status and words in out
    assert "compose stop" not in host.docker.done


def test_a_release_that_waits_for_a_person_is_refused_naming_its_guide(host):
    waits = {"id": "postgres-19", "guide": "docs/guides/upgrade.md#postgres-19"}
    upgrade = {"min_from_version": "1.0.0", "manual_prerequisites": [waits]}
    release_of(host, "1.61.0", NEXT, upgrade=upgrade)
    status, out, _ = started(host, "--now")
    assert status == 1 and "manual prerequisites" in out and "#postgres-19" in out


def test_nothing_newer_published_ends_the_run_with_nothing_to_do(host):
    listed(host, listing(entry("1.60.0")))
    status, out, _ = started(host, "--now")
    assert status == 0 and "already runs; nothing to do" in out
    assert host.docker.done == ["ps", "inspect"]


def test_a_release_that_failed_here_is_tried_again_only_by_its_name(host):
    mark = {"release": TARGET.tag, "time": "x", "step": "x", "outcome": "x"}
    statefiles.write_state(host.durable(), paths.FILES, STATE | {"failed": mark})
    status, out, _ = started(host, "--now")
    assert status == 1 and f"--now --to {TARGET.tag}" in out
    assert "compose stop" not in host.docker.done
    assert started(host, "--now", "--to", TARGET.tag)[0] == 0
    assert "failed" not in read(host, paths.FILES.state)
    # A newer one is eligible without a name.
    statefiles.write_state(host.durable(), paths.FILES, STATE | {"failed": mark})
    host.docker.running = dict.fromkeys(host.docker.running, OWN)
    three(host)
    host.docker.registry |= {
        f"{release.REPOSITORY}@sha256:{'9' * 64}": host.docker.registry[NEXT]
    }
    started(host, "--now")
    assert ended(host)["to"] == "stewardship-v1.63.0"


def test_another_image_than_the_recorded_releases_is_refused_naming_both(host):
    host.docker.running["web"] = NEXT
    status, out, _ = started(host, "--now")
    assert status == 1
    assert f"names stewardship-v1.60.0, but another image ({NEXT}) runs." in out
    assert read(host, paths.FILES.status)["notified"]["cause"] == "backstop"


def test_a_state_that_names_no_release_of_ours_is_refused(host):
    statefiles.write_state(
        host.durable(), paths.FILES, STATE | {"release": "sync-v1.60.0"}
    )
    status, out, _ = started(host, "--now")
    assert status == 1 and "no release of Stewardship's" in out


def test_a_running_release_with_no_record_cannot_be_verified(host):
    url = published.releases.asset_url(RUNNING.tag, published.releases.RECORD)
    host.curl.defaults[url] = scripted(22, said=b"curl: (22)\n", code=b"404")
    status, out, _ = started(host, "--now")
    assert status == 1 and "The running release: " in out


# What the portal's reader takes (#3553), held here to what is written.
TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")


@pytest.mark.parametrize(
    ("reports", "outcome"),
    [(GOOD, "done"), (GOOD[:2], "abandoned"), (GOOD[:5], "failed")],
)
def test_the_status_file_is_in_the_form_home_and_the_alerts_read(
    host, reports, outcome
):
    host.docker.reports = reports
    started(host, "--now")
    found = read(host, paths.FILES.status)
    assert (found["format"], found["product"]) == (1, "stewardship")
    assert found["last_check"]["result"] == outcome
    assert TIME.fullmatch(found["last_check"]["time"])
    assert found["held_for_person"] is (outcome == "failed")
    if outcome == "abandoned":
        # It left the release as it was, so it is no update (HT-R-031).
        assert "last_update" not in found
        assert found["waiting"]["release"] == TARGET.tag
    else:
        assert found["last_update"]["outcome"] == outcome
        assert TIME.fullmatch(found["last_update"]["time"])
        assert found["waiting"] is None
    # After a failed change the file names no release: the old one, the
    # new one or the maintenance page may serve (#3549).
    running = {"done": TARGET.tag, "abandoned": RUNNING.tag, "failed": None}
    assert found["running"] == running[outcome]
    if outcome == "failed":
        assert (found["failed"]["release"], found["failed"]["step"]) == (
            TARGET.tag,
            "change",
        )
        assert TIME.fullmatch(found["failed"]["time"])
    else:
        assert found["failed"] is None


def test_every_outcome_the_file_may_give_is_one_of_the_engines():
    assert change.VALUES["outcome"] == (hooks.DONE, hooks.ABANDONED, hooks.FAILED)
    assert change.outcome(change.DAMAGED) == hooks.FAILED
    assert change.progress(b"contract=1\nphase=prepare\nphase=onl") == {
        "contract": "1",
        "phase": "prepare",
    }
    # A line with no name is no name=value: damaged, never passed over.
    for line in (b"=x", b"two words=x", b"Phase=x"):
        assert change.progress(b"contract=1\n" + line + b"\n") == change.DAMAGED
    assert change.progress(b"contract=1\nlater_2=x\n")["later_2"] == "x"


# The real host half's text, read as text.
SCRIPT = Path(__file__).parents[3] / "tools" / docker.HOST_HALF
TEXT = SCRIPT.read_text()


def test_the_real_host_half_speaks_the_contract_this_updater_knows():
    data = SCRIPT.read_bytes()
    assert published.CONTRACT.findall(data) == [b"1"]
    assert len(data) < published.SCRIPT_LIMIT
    assert change.VALUES["contract"] == published.KNOWN


def test_the_real_host_half_takes_the_arguments_and_variables_it_is_given():
    (usage,) = re.findall(r"^# Usage: \S+ (.*) \[local BUILD\]$", TEXT, re.MULTILINE)
    assert usage == "REPO IMAGE ROOT PROJECT YAML UUID SCHEMA_CHANGE MODE"
    names = ("-", "<image>", "<root>", "<project>", "<yaml>", "<uuid>", "<schema>")
    assert docker.CALLS["host half"][2:] == (*names, "upgrade")
    (order,) = re.findall(r"^repo=\$1 (.*)$", TEXT, re.MULTILINE)
    assert order == (
        "image=$2 root=$3 project=$4 yaml=$5 uuid=$6 schema_change=$7 mode=$8"
    )
    # Its first argument is used by nothing, so a dash will do.
    assert not re.search(r"\$\{?repo\b", TEXT)
    asked = set(re.findall(r"\bPARISHKIT_UPDATE_[A-Z_]+", TEXT))
    assert asked == set(docker.HOST_HALF_ENV)


def test_the_real_host_half_writes_only_lines_this_updater_knows():
    written = set(
        re.findall(
            r"^(?!\s*#).*\b(?:announce|progress) \"?(\w+=\S+?)\"?(?:$| )",
            TEXT,
            re.MULTILINE,
        )
    )
    written -= {"contract=$progress_contract", "outcome=$outcome"}
    known = {f"{name}={v}" for name, values in change.VALUES.items() for v in values}
    given = {f"outcome={v}" for v in change.VALUES["outcome"]} | {"contract=1"}
    assert written == known - given
    body = TEXT[TEXT.index("report_outcome() {") : TEXT.index("stop_unseen_web() {")]
    ends = set(re.findall(r"outcome=\"?([a-z]+)", body))
    assert ends == set(change.VALUES["outcome"])


def limits():
    """The script's own limits, in seconds, by name."""
    found = {"1": 1}
    for name, sum_ in re.findall(
        r"^(\w+_(?:limit|timeout|window|wait))=(?:\$\(\()?([\w *+()]+?)(?:\)\))?$",
        TEXT,
        re.MULTILINE,
    ):
        found.setdefault(
            name,
            sum(
                _product(term, found) for term in re.sub("[()]", "", sum_).split(" + ")
            ),
        )
    return found


def _product(term, known):
    """One term of a limit: numbers and earlier limits, multiplied."""
    made = 1
    for factor in term.split(" * "):
        made *= int(factor) if factor.isdigit() else known[factor]
    return made


# The script without its comment lines, where its calls are.
CODE = "\n".join(
    line for line in TEXT.splitlines() if not line.lstrip().startswith("#")
)
# The script's own limits are counted at most as often as a run under the
# updater can meet them; that counting is read from the script, so it is
# an estimate, held to the script's text by the test below. Each limit it
# names is counted (MEETS: the checks before anything stops, the three
# stops, the starts, the final checks and the clean-up), or left out here
# with the reason (EXCUSED). Each such meeting is a call under ``limited``,
# ``compose_quiet`` or ``oneoff``, with their grace before KILL; the two
# windows are shared by several calls, each of which may run past the
# window by its own grace (OVERRUN).
MEETS = {
    "query_limit": 90,
    "check_limit": 4,
    "render_limit": 5,
    "stop_limit": 3,
    "up_limit": 5,
    "progress_limit": 12,
    "copy_window": 1,
    "full_stop_window": 1,
}
EXCUSED = {
    "pull_limit": "the updater puts every image on the host first: no pull",
    "backup_limit": "cut to what is left of copy_window, which is counted",
    "uploader_limit": "the same",
    "copy_wait": "the same",
    "wait_timeout": "part of up_limit, which is counted",
    "oneoff_wait": "part of full_stop_window, which is counted",
    "updater_wait": "only a run that is not the updater's takes its locks",
}


def overrun(own, kill):
    """How far past its windows a run can go: the backup and the uploader
    each by their grace, and each of the full stop's three waits for
    one-off containers by one question and its grace."""
    return 2 * kill + 3 * (own["query_limit"] + kill)


# Each limit the script gives as a number, as ``literals`` finds it
# (its wrapper, the seconds and what the call says it does; a bare
# ``timeout`` its KILL grace instead), with how many calls give it and how
# often a run meets them in all. The database's layout is compared once,
# then again in each of the full stop's three tries, each of which stops
# and removes the containers and then each of the project's networks
# (taken as five, with two Caddy containers) and starts the stores. The
# hba check polls for at most 30 s, which a poll at its limit ends, so five
# cover it. The source check asks at most 16 services, the script's own
# 40 minutes, each counted at a one-shot's 120 s.
LITERALS = {
    ("layout_limited", 60, "listing the project's networks"): (2, 4 + 3),
    ("layout_limited", 60, "inspecting the project's networks"): (1, 4),
    ("layout_limited", 60, "finding postgres"): (1, 4),
    ("layout_limited", 60, "inspecting postgres"): (1, 4),
    ("layout_limited", 60, "listing the project's containers"): (1, 3),
    ("layout_limited", 600, "stopping postgres and valkey"): (1, 3),
    ("layout_limited", 300, "stopping the other containers"): (1, 3),
    ("layout_limited", 120, "removing the containers"): (1, 3),
    ("layout_limited", 60, "inspecting caddy"): (1, 2 * 3),
    ("layout_limited", 60, "inspecting network $net"): (1, 5 * 3),
    ("layout_limited", 60, "removing network $name"): (1, 5 * 3),
    ("layout_limited", 600, "starting postgres and valkey"): (1, 3),
    ("layout_limited", 30, "asking systemd whether $input_drop_unit is enabled"): (
        1,
        1,
    ),
    ("layout_limited", 30, "reading $input_drop_unit"): (1, 1),
    ("layout_limited", 30, "asking Docker Engine for its version"): (1, 1),
    ("layout_limited", 30, "asking Docker Compose for its version"): (1, 1),
    ("layout_limited", 30, "listing the host's INPUT chain"): (1, 1),
    ("layout_limited", 30, "inspecting $probe_network"): (1, 1),
    ("layout_limited", 30, "reading the gateway of $probe_network"): (1, 1),
    ("layout_limited", 30, "resolving www.googleapis.com"): (1, 1),
    ("layout_limited", 30, "listing the host's listening ports"): (1, 1),
    ("limited", 120, "the egress probe"): (1, 1),
    ("limited", 120, "the off-site uploader's password check"): (1, 1),
    ("hba_sql", 10, "the hba check"): (1, 5),
    ("hba_sql", 30, "the PostgreSQL configuration reload"): (1, 1),
    ("hba_sql", 60, "the report email conversion check"): (1, 1),
    ("hba_sql", 60, "the go-live check"): (1, 1),
    ("hba_sql", 60, "the Testing mail check"): (1, 3),
    # Three looks for a file in the image, two command lists and pg_trgm;
    # and the hba check's render.
    ("timeout", 60, "--kill-after=10"): (3, 6),
    ("timeout", 300, "--kill-after=10"): (1, 1),
    ("oneoff", 600, "database-grants"): (1, 1),
    ("oneoff", 600, "database-grants --limits-only"): (1, 1),
    ("oneoff", 1800, "the migration"): (1, 1),
    ("oneoff", 900, "the report email conversion"): (1, 1),
    ("limit", 120, "oneoff"): (1, 16),
}
USERS = "the users upgrade, which runs only given STEWARDSHIP_USERS_*, never here"
EXCUSED_LITERALS = {
    ("limited", 900, "building $derived"): "fake-clock images: local runs only",
    ("oneoff", 1800, "the migration to the users upgrade's base"): USERS,
    ("oneoff", 600, "the users upgrade preview"): USERS,
    ("oneoff", 900, "the users upgrade"): USERS,
    ("limit", 60, "oneoff"): "a running service's source check, in the 16",
}
LITERAL = re.compile(
    r'\b(limited|layout_limited|oneoff|hba_sql) (\d+) "([^"]*)"'
    r"|\btimeout (--kill-after=\d+) (\d+) "
    r"|\blimit=(\d+)\b"
)


def literals():
    """The script's calls with a limit given as a number, counted by
    (wrapper, seconds, what) as ``LITERALS`` names them. The source check
    sets ``limit`` instead, which ``oneoff`` is given."""
    found = Counter()
    for wrapper, seconds, what, kill, bare, assigned in LITERAL.findall(CODE):
        if wrapper:
            found[(wrapper, int(seconds), what)] += 1
        elif bare:
            found[("timeout", int(bare), kill)] += 1
        else:
            found[("limit", int(assigned), "oneoff")] += 1
    return found


def kill_after(function):
    """The grace before KILL of the script's timed ``function``."""
    body = CODE[CODE.index(f"\n{function}() {{") :]
    (grace,) = re.findall(r"--kill-after=(\d+)", body[: body.index("\n}\n")])
    return int(grace)


def test_the_limit_is_the_host_halfs_own_added_up_in_whole_hours():
    own = limits()
    # Every limit the script names, and every number it gives as one, is
    # counted or left out for a reason: a new one fails this test.
    assert set(own) - {"1"} == set(MEETS) | set(EXCUSED)
    sites = {key: count for key, (count, _) in LITERALS.items()}
    assert literals() == Counter(sites | dict.fromkeys(EXCUSED_LITERALS, 1))
    # Every --kill-after is a wrapper's, or a bare timeout's counted above,
    # or the source check's own (in its 16).
    kill = {name: kill_after(name) for name in ("limited", "oneoff", "hba_sql")}
    kill["layout_limited"] = kill_after("layout_limited")
    bare = sum(n for key, (n, _) in LITERALS.items() if key[0] == "timeout")
    assert CODE.count("--kill-after=") == len(kill) + bare + 1
    assert "compose_quiet() {" in CODE and 'limited "$limit" "$what"' in CODE
    kill |= {"limit": kill["oneoff"]}
    # The script's own: each counted meeting with its grace before KILL.
    grace = kill["limited"]
    whole = sum(own[name] * times for name, times in MEETS.items())
    whole += grace * sum(t for n, t in MEETS.items() if not n.endswith("_window"))
    whole += overrun(own, grace)
    for (wrapper, seconds, what), (_, times) in LITERALS.items():
        after = int(what.partition("=")[2]) if wrapper == "timeout" else kill[wrapper]
        whole += (seconds + after) * times
    assert whole == 58160
    # The limit is that sum rounded up to whole hours: only a script that
    # hangs reaches it.
    hours = math.ceil(whole / 3600)
    assert (hours, docker.HOST_HALF_LIMIT) == (17, hours * 3600)
    # HT-R-047: at least an hour, and more than its longest clean-up, a
    # start and what it asks around it.
    assert docker.HOST_HALF_GRACE >= 3600 > own["up_limit"] + 5 * own["query_limit"]
    # The engine fails a hook that overran: what comes after it has time.
    rest = change.LIMITS["change"] - docker.HOST_HALF_LIMIT - docker.HOST_HALF_GRACE
    assert rest >= docker.LIMITS["start new"] + 8 * docker.QUERY
