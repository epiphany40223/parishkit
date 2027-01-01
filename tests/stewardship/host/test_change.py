"""``parishkit-stewardship-update --now``, and the next run, ``--resume``
and ``--record-running`` after a run cut short (#3577), over a fake
Docker (tier L).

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

import contextlib
import dataclasses
import datetime
import errno
import hashlib
import io
import json
import math
import re
from collections import Counter
from pathlib import Path

import pytest
from hosttools import fakecosign
from hosttools.fakecurl import scripted
from hosttools.fakeprogram import Outcome
from hosttools.fakeprogram import ended as ending
from hosttools.imports import SOURCE
from hosttools.test_selfupdate import stamped_zipapp
from hosttools.test_supervise import Execed
from hosttools.test_timer import systemd

from parishkit.hosttools import (
    cosign,
    engine,
    hooks,
    releases,
    selfupdate,
    statefiles,
)
from parishkit.hosttools.supervise import Interrupted, Unfinished
from parishkit.stewardship import update_notice, update_status
from parishkit.stewardship.host import (
    before,
    change,
    docker,
    paths,
    published,
    release,
    update,
)

from ..test_update_health import DAY, watched
from ..test_update_health import FAILED as UPDATE_FAILED
from ..test_update_health import STOPPED as UPDATE_CHECKS_STOPPED
from .fakedocker import (
    CHECKED,
    COMPOSE,
    FAILED,
    GOOD,
    PROJECT,
    SCHEMA,
    SCRIPTS,
    Image,
)
from .test_before import (
    NEXT,
    OWN,
    PAGE,
    PAIRED,
    RUNNING,
    SERVED,
    STATE,
    TARGET,
    context,
    server,
)
from .test_update import (
    entry,
    fingerprint,
    listed,
    listing,
    publish,
    publish_fingerprint,
    record,
    started,
)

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
    published, systemd to answer the update policy's questions, and the
    updater's units in, as every run that installs makes them (#3584)."""
    found = server()
    systemd(found)
    for name, text in update.UNITS.items():
        found.plant(selfupdate.UNIT_DIR / name, text.encode(), mode=0o644)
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
    kinds = ("compose stop", "host half", "pull", "one-offs")
    acts = [kind for kind in done if kind in kinds]
    assert acts == [
        *("pull", "pull", "pull", "pull", "compose stop", "one-offs", "host half")
    ]
    # With no one-off container, nothing is waited for (HT-R-047).
    assert "wait" not in done and not any("waiting" in t for t in said(host, "note"))
    after = done[done.index("host half") + 1 :]
    assert after == ["compose up", *SERVED, "rm", "compose ls", "schema"]
    assert change.BEGINS in said(host, "note") and change.BEGINS in out
    # The schema before and after, each by its own release's image (#3591).
    assert host.docker.read_by == [OWN, NEXT]
    assert compared(host) == [
        f"The database against {tag}'s fingerprint: it matches (3 objects)."
        for tag in (RUNNING.tag, TARGET.tag)
    ]
    # The host half asked the site through HTTPS: not asked again (#3661).
    assert "origin" not in done
    assert PAGE not in [argv[-1] for argv in host.curl.calls]
    # A good update tells nobody (#3590).
    assert host.docker.notices == [] and said(host, "notify") == []


def compared(host):
    """What the log says of each comparison of the schema."""
    found = [each for each in said(host, "check") if "'s fingerprint:" in each]
    return [each for each in found if "The database against" in each]


GOES_ON = "This does not stop an update."


def went_on(host):
    """Whether the update was made whole all the same, telling nobody, with
    nothing of the comparisons left."""
    assert ended(host)["outcome"] == "done"
    assert read(host, paths.FILES.state)["release"] == TARGET.tag
    assert host.read(paths.FILES.changing) is None and host.docker.notices == []
    return host.stat(paths.WORK_DIR) is None and not host._handles


CHANGED = {"columns": {"stewardship_a.id": "9" * 64}}
NAMED = (
    f"Different in the database: column stewardship_a.id (expected {'1' * 64}, "
    f"found {'9' * 64})."
)


def differs(tag):
    """How the log begins to say that the database is ``CHANGED``."""
    found = "3 differences, named in the update log. "
    return f"The database against {tag}'s fingerprint: {found}"


def refused_as_different(host):
    """Whether the last run was refused for that, with nothing stopped or
    changed."""
    end = ended(host)
    assert (end["outcome"], end["step"]) == ("refused", "schema_read")
    assert end["message"].startswith(differs(RUNNING.tag) + published.REPORT_IT)
    assert {"compose stop", "host half"}.isdisjoint(host.docker.done)
    assert {host.docker.running[name] for name in SITE_UP} == {OWN}
    assert host.read(paths.FILES.changing) is None and host.docker.notices == []
    return "failed" not in read(host, paths.FILES.state)


def test_a_database_that_differs_is_refused_with_the_site_up(host):
    host.docker.schema = CHANGED
    status, out, _ = started(host, "--now")
    assert status == 1 and refused_as_different(host)
    assert NAMED in out and NAMED in [each["message"] for each in events(host)]
    way = f"sudo parishkit-stewardship-update --now --to {TARGET.tag} "
    way += "--despite-schema"
    assert ended(host)["message"].endswith(f"all the same: {way}")
    # What it gives works, and says both comparisons all the same.
    status, out, _ = started(host, *way.split()[2:])
    assert status == 0 and went_on(host)
    before, after = compared(host)
    assert before.startswith(differs(RUNNING.tag)) and "Going on all" in before
    assert after.startswith(differs(TARGET.tag)) and "only reported" in after


def test_the_timer_is_refused_too_and_tells_it_once(host):
    host.docker.schema = CHANGED
    night = datetime.datetime.fromisoformat("2027-01-15T04:00-05:00")
    host.wall.now = night.timestamp()
    for _ in range(2):
        assert started(host, "--timer")[0] == 1 and refused_as_different(host)
        host.wall.now += 900
    assert said(host, "step").count("notify begins.") == 1
    assert read(host, paths.FILES.status)["notified"]["cause"] == "schema"


def test_a_database_that_differs_only_after_the_change_is_reported(host):
    real = host.docker.fingerprint

    def reads(words, path):
        """The change left something out."""
        host.docker.schema = CHANGED if host.docker.read_by else host.docker.schema
        return real(words, path)

    host.docker.fingerprint = reads
    assert started(host, "--now")[0] == 0 and went_on(host)
    assert compared(host)[1].endswith(
        "The update is done: for now this is only reported. While it lasts, the "
        "next update is refused before anything stops."
    )


# The first difference of BY_HAND, as a release would accept it.
BY_HAND = SCHEMA | {"indexes": {"by_hand": "9" * 64}}
ENTRY = {"release": RUNNING.tag, "kind": "indexes", "name": "by_hand"}
ENTRY |= {"expected": None, "live": "9" * 64, "issue": 7}


def accepting(host, *entries):
    """Publish the target anew, its record listing ``entries``."""
    upgrade = {"min_from_version": "1.0.0", "manual_prerequisites": []}
    upgrade["accepted_schema_differences"] = list(entries)
    release_of(host, "1.61.0", NEXT, upgrade=upgrade)


def test_a_difference_the_target_accepts_does_not_refuse_it(host):
    host.docker.schema = BY_HAND
    accepting(host, ENTRY, ENTRY | {"release": TARGET.tag})
    status, out, _ = started(host, "--now")
    assert status == 0 and went_on(host)
    assert "Accepted, issue #7. In the database only: index by_hand (found 9" in out
    before, after = compared(host)
    assert before.endswith(
        f"it matches (3 objects, but for 1 difference that {TARGET.tag} accepts)."
    )
    # Nothing is accepted after the change, not even for itself (HT-R-043).
    assert "1 difference, named in the update log" in after


@pytest.mark.parametrize(
    "other",
    [
        {"release": "stewardship-v1.59.0"},
        {"live": "8" * 64},
        {"expected": "8" * 64},
        {"expected": "9" * 64, "live": None},
        {"kind": "columns"},
        {"name": "by_hand2"},
        {"issue": "7"},
    ],
)
def test_an_entry_that_is_not_exactly_the_difference_accepts_nothing(host, other):
    host.docker.schema = BY_HAND
    accepting(host, ENTRY | other)
    status, out, _ = started(host, "--now")
    assert status == 1 and ended(host)["step"] == "schema_read"
    # A list in another form is dropped whole, which the log says.
    dropped = f"{TARGET.tag}'s list of accepted differences is not in a form this"
    assert (dropped in out) == ("issue" in other)


def test_an_accepted_difference_hides_no_other(host):
    host.docker.schema = BY_HAND | {"rules": {"another": "9" * 64}}
    accepting(host, ENTRY)
    assert started(host, "--now")[0] == 1
    assert (
        "fingerprint: 1 difference, named in the update log" in ended(host)["message"]
    )


# How a reading fails, and what the log says of it.
UNREAD = {
    "an image without the command": (
        Outcome(2, b"error: invalid command; choose web or worker\n"),
        "the release's image does not have the command that reads it",
    ),
    "a refusal": (
        Outcome(2, b"x\nERROR: schema fingerprint refused: no \x1b[2Jlogin.\n"),
        "no \\x1b[2Jlogin",
    ),
    "a container that failed": (Outcome(1, b"no such network\n"), "no such network"),
    "a hang": (Outcome(-15, timed_out=True), "did not finish within its limit"),
    "too much said": (Outcome(-15, overflowed=True), "more output than its limit"),
    "nothing written": (Outcome(0), "what it wrote: No such file or directory"),
}


@pytest.mark.parametrize(("how", "why"), UNREAD.values(), ids=UNREAD)
def test_a_schema_that_cannot_be_read_never_stops_the_update(host, how, why):
    host.docker.ends["schema"] = how
    assert started(host, "--now")[0] == 0 and went_on(host)
    said_of = compared(host)
    assert len(said_of) == 2
    for each in said_of:
        assert "not compared: the live schema was not read: " in each
        assert why in each and each.endswith(GOES_ON)
    # The one-off is removed again after each, since its client's end may
    # have left it running, and once more just before anything stops.
    done = host.docker.done
    assert [done[n + 1] for n, kind in enumerate(done[:-1]) if kind == "schema"] == [
        *("rm", "rm")
    ]
    assert done.index("schema") < done.index("compose stop") < done.index("host half")
    assert done[done.index("compose stop") - 3 :][:3] == ["rm", "compose ls", "ps"]


@pytest.mark.parametrize(
    ("said_so", "noted"),
    [(b"Error: No such container: x\n", 0), (b"Docker is stuck\n", 1)],
)
def test_a_removal_that_failed_before_the_stop_is_said_and_stops_nothing(
    host, said_so, noted
):
    host.docker.ends["rm"] = Outcome(1, said_so)
    notes = []
    given = dataclasses.replace(context(host), note=notes.append)
    before.Before().barrier_on(given)
    failed = "Removing a one-off container that was left failed: "
    assert notes == [f"{failed}it exited with status 1: Docker is stuck."] * noted
    assert "scheduler" not in host.docker.running


@pytest.mark.parametrize(
    ("written", "why"),
    [
        (b"not JSON", "JSON"),
        (b"{}", "is not a schema fingerprint"),
        (fingerprint("9.9.9"), "its release is 9.9.9, not 1.6"),
        (fingerprint("1.60.0", format_version=2), "has another format version"),
        (b" " * (8 * 1024 * 1024 + 1), "live-schema.json"),
    ],
)
def test_what_the_container_writes_is_read_strictly(host, written, why):
    def writes(words, path):
        """Write it in the fingerprint's place."""
        host.place(path, written, truncate=True)

    host.docker.fingerprint = writes
    assert started(host, "--now")[0] == 0 and went_on(host)
    assert len(compared(host)) == 2 and all(why in each for each in compared(host))


def test_the_calls_around_a_reading_end_within_the_hooks_time(host):
    host.docker.ends["schema"] = Outcome(-15, timed_out=True)
    host.docker.ends["rm"] = Outcome(-15, timed_out=True)
    host.plant_dir(paths.WORK_DIR, mode=0o700)
    found = change.Change(None).schema_read(context(host), RUNNING)
    assert found.startswith("the live schema was not read: ")
    small = change.ASIDE + 2 * change.ASIDE_GRACE  # after TERM, after KILL
    assert host.docker.limits["rm"] == (change.ASIDE, change.ASIDE_GRACE)
    # Two removals and Compose's list, and the reading itself.
    limit, grace = host.docker.limits["schema"]
    assert 3 * small + limit + 2 * grace == 245 < hooks.SHORT
    # The image's own limit ends first, so its own words are heard.
    image = (SOURCE / "parishkit/stewardship/schema_read.py").read_text()
    assert "\nREAD_SECONDS = 120\n" in image and limit > 120


def test_a_release_older_than_the_first_fingerprint_is_asked_nothing(host):
    old = hooks.Release("stewardship-v1.52.0", "1.52.0", OWN)
    assert change.Change(None).schema_read(None, old) == (
        "stewardship-v1.52.0 is older than stewardship-v1.53.0, the first release "
        "with a schema fingerprint"
    )


def test_a_release_whose_fingerprint_is_not_there_or_not_its_own(host):
    # The one that runs has none; the target's is signed for another tag.
    url = releases.asset_url(RUNNING.tag, releases.FINGERPRINT)
    host.curl.defaults[url] = scripted(code=b"404", status=22)
    other = release.SIGNED_BY.identity("1.59.0")
    publish_fingerprint(host, "1.61.0", signed_by=other)
    assert started(host, "--now")[0] == 0 and went_on(host)
    first, second = compared(host)
    assert "not compared: " in first and "with its schema-finger" in first
    assert "schema-fingerprint.json of stewardship-v1.61.0 is not verified" in second
    assert first.endswith(GOES_ON) and second.endswith(GOES_ON)


def test_a_signal_during_the_first_reading_stops_the_run(host):
    host.docker.ends["schema"] = SIGNAL
    assert started(host, "--now")[0] != 0
    assert ended(host)["outcome"] == "interrupted"
    assert "host half" not in host.docker.done


STUCK = Outcome(raises=Unfinished("the reading"))


def test_a_first_reading_that_cannot_be_stopped_stops_the_run(host):
    # It may still act, so nothing more is started, not even its removal.
    host.docker.ends["schema"] = STUCK
    assert started(host, "--now")[0] == 2
    end = ended(host)
    assert (end["outcome"], end["step"]) == ("failed", "schema_read")
    assert host.docker.done[-1] == "schema"
    assert "compose stop" not in host.docker.done
    assert host.read(paths.FILES.changing) is None
    assert read(host, paths.FILES.state)["release"] == RUNNING.tag


@pytest.mark.parametrize(
    ("how", "status"), [(Interrupted(15), 1), (Unfinished("the reading"), 0)]
)
def test_whatever_ends_the_second_reading_the_update_is_done(host, how, status):
    real = host.docker.fingerprint

    def reads(words, path):
        """Read once, and end so the second time."""
        if host.docker.read_by:
            raise how
        return real(words, path)

    host.docker.fingerprint = reads
    assert started(host, "--now")[0] == status
    assert went_on(host) and host.docker.done[-1] == "schema"
    assert "failed" not in read(host, paths.FILES.state)
    assert read(host, paths.FILES.status)["held_for_person"] is False
    (warned,) = said(host, "warning")
    assert warned.endswith("The update was finished and recorded before this.")
    # The next run is not refused: nothing is newer.
    assert started(host, "--now")[0] == 0 and ended(host)["outcome"] == "none"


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
        # It says it failed: before the first change to the database, but
        # with the new release serving (one that fails before that goes back
        # by itself: ``test_going_back``); with a migration partly done; and
        # with all of the new release running.
        (
            (*GOOD[:5], "phase=online", "outcome=failed"),
            None,
            {"migrations": "none", "background": False, "writers_stopped": False},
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
    # The next commands, and where the reason is (#3577).
    note = next_steps(host)
    assert f"\n{change.UPDATE} --resume\n" in note and paths.TRANSCRIPTS in note
    assert f"\n{change.UPDATE} --resume --to TAG\n" in note
    assert f"\n{change.RECORD_RUNNING}\n" in note
    # HT-R-047: before the scripted rollback, a person waits for the one-off
    # containers, which the updater waited for only if it judged the file.
    assert "once sudo docker ps shows no one-off container" in note
    assert note in out and "the upgrade stopped runs again" not in out
    # And the next run refuses, changing nothing, naming what to run.
    host.docker.done = []
    assert started(host, "--now")[0] == 1
    message = ended(host)["message"]
    assert "held for a person" in message and host.docker.done == []
    assert "with --resume" in message and "with --record-running" in message
    assert read(host, paths.FILES.changing) == kept


START_ALL = (
    f"sudo /usr/bin/docker compose -f {COMPOSE} -p {PROJECT} up --detach --wait "
    "--wait-timeout 900 --no-recreate --pull never"
)


def next_steps(host):
    """What the last run said from "What to do next" on, a message a line,
    without the notes of its later steps (the notice's)."""
    notes = [each for each in events(host) if each["event"] == "note"]
    starts = [each["message"].startswith("What to do next") for each in notes]
    found = notes[len(starts) - 1 - starts[::-1].index(True) :]
    step = found[0]["step"]
    return "\n".join(each["message"] for each in found if each["step"] == step)


def lines_of(*lines):
    """The whole advice of any failed change, ``lines`` last."""
    return "\n".join((change.LOOK, *change.OTHERWISE, *lines))


def way_back(down, already=""):
    """The whole advice of a failed change that only stopped services."""
    words = {"down": change.MAYBE_DOWN if down else "", "before": already}
    way = [line.format(**words, start=START_ALL) for line in change.WAY_BACK]
    return "\n".join((change.LOOK, *way, *change.OTHERWISE))


def unchanged(down):
    """How the failure's own message says that the scheduler is stopped."""
    return change.WAITS_UNCHANGED.format(site=change.SITE_TOO if down else "")


def told_that_it_waits(host, out):
    """Whether the last run says that the scheduler is stopped and what to
    do (#3664): in its end event, "What to do next", the terminal and the
    notice's cause alike; or in none of them, "What to do next" then saying
    that it may be."""
    message, note = ended(host)["message"], next_steps(host)
    (given, _, _) = host.docker.notices[-1]
    # As the e-mail has it: only plain words, 300 characters at most.
    cause = update_notice.read_facts(io.BytesIO(json.dumps(given).encode())).cause
    # One that only stopped services has words of its own (#3832).
    back = "Nothing changed" in message
    down = "last phase: stopped" in message
    words = unchanged(down) if back else change.WAITS
    waits = words in message
    if back:
        assert note == way_back(down)
    else:
        assert note == lines_of(change.NEXT_WAITS if waits else change.MAY_WAIT)
    assert note in out and message in out
    assert (words in cause) is waits
    if not waits:
        assert "scheduler is stopped" not in message + cause
        assert "the message before says more. The site is held" in message
    return waits


@pytest.mark.parametrize(
    ("reports", "half", "waits"),
    [
        # Only the last checks failed: all but the scheduler runs.
        ((*GOOD[:9], "outcome=failed"), None, True),
        ((*GOOD[:8], "outcome=failed"), None, True),
        (GOOD[:9], Outcome(137), True),
        # The site is down, or what it stopped did not start again.
        ((*GOOD[:6], "outcome=failed"), None, True),
        ((*GOOD[:4], "outcome=failed"), None, True),
        ((*GOOD[:3], "outcome=failed"), None, True),
        ((*GOOD[:2], "resumed=yes", "phase=stopped", "outcome=failed"), None, True),
        # Nobody can know: it may have refused because the scheduler runs,
        # and a damaged file says nothing.
        ((*GOOD[:2], "resumed=yes", "outcome=failed"), None, False),
        ((*GOOD[:9], "what is this"), None, False),
        (("contract=2", "outcome=done"), None, False),
    ],
)
def test_a_failure_that_leaves_the_scheduler_stopped_says_so(
    host, reports, half, waits
):
    host.docker.reports, host.docker.half = reports, half
    status, out, _ = started(host, "--now")
    assert (status, "scheduler" in host.docker.running) == (2, False)
    assert told_that_it_waits(host, out) is waits
    phase = change.progress("".join(f"{x}\n" for x in reports).encode())["phase"]
    said_first = f"change: the upgrade did not finish (its last phase: {phase})."
    assert ended(host)["message"].startswith(said_first)


@pytest.mark.parametrize(
    ("reports", "half", "back"),
    [
        ((*GOOD[:3], "outcome=failed"), None, True),
        ((*GOOD[:4], "outcome=failed"), None, True),
        # Past the point of no return, or ``web`` was down before.
        ((*GOOD[:3], "migrations=started", "outcome=failed"), None, False),
        ((*GOOD[:5], "phase=online", "outcome=failed"), None, False),
        (GOOD[:5], Outcome(137), False),
        ((*GOOD[:8], "outcome=failed"), None, False),
        ((*GOOD[:9], "outcome=failed"), None, False),
        ((*GOOD[:2], "resumed=yes", *GOOD[2:4], "outcome=failed"), None, False),
        (("contract=1", "phase=later"), None, False),
    ],
)
def test_only_a_change_that_stopped_services_alone_gives_the_short_way_back(
    host, reports, half, back
):
    # #3832: two commands, before --resume and the rollback; from the
    # retarget on, nobody is told to start the scheduler by hand.
    host.docker.reports, host.docker.half = reports, half
    out = started(host, "--now")[1]
    note = next_steps(host)
    assert ("Nothing was changed" in note, START_ALL in out) == (back, back)
    assert ("Nothing changed" in ended(host)["message"]) is back
    if back:
        lines = note.splitlines()  # each command alone on its line
        ways = ("sudo docker ps", START_ALL, change.RECORD_RUNNING)
        places = [lines.index(way) for way in (*ways, f"{change.UPDATE} --resume")]
        assert places == sorted(places)


@pytest.mark.parametrize("lines", [3, 4])
def test_a_site_that_may_be_down_is_said_to_be(host, lines):
    # The e-mail's table says that the site does not work; its cause too.
    host.docker.reports = (*GOOD[:lines], "outcome=failed")
    started(host, "--now")
    (given, _, _) = host.docker.notices[-1]
    cause = update_notice.read_facts(io.BytesIO(json.dumps(given).encode())).cause
    assert unchanged(lines == 4) in cause
    assert ("site may be down" in cause) is given["site_down"] is (lines == 4)
    assert ("site may be down" in next_steps(host)) is (lines == 4)


def test_a_scheduler_stopped_before_the_update_is_said_to_be(host):
    host.docker.running.pop("scheduler")
    host.docker.reports = (*GOOD[:3], "outcome=failed")
    started(host, "--now")
    assert next_steps(host) == way_back(False, change.WAS_STOPPED)


def test_what_cannot_be_started_again_after_a_cut_gives_the_way_back_too(host):
    host.docker.reports, host.docker.half = GOOD[:4], Outcome(137)
    host.docker.ends["compose up all"] = FAILED
    assert started(host, "--now")[0] == 2
    assert next_steps(host) == way_back(True)


def test_a_wait_that_fails_after_only_stops_gives_the_way_back_too(host):
    host.docker.reports, host.docker.half = GOOD[:3], Outcome(137)
    half = host.docker.host_half

    def leaves_one(argv, call):
        host.docker.one_offs = ["e" * 64]
        return half(argv, call)

    host.docker.host_half, host.docker.ends["wait"] = leaves_one, FAILED
    assert started(host, "--now")[0] == 2
    assert next_steps(host) == way_back(False)
    assert unchanged(False) in ended(host)["message"]


def test_a_run_stopped_after_a_clean_up_that_failed_gives_the_way_back(host):
    host.docker.reports, host.docker.half = (*GOOD[:3], "outcome=failed"), SIGNAL
    started(host, "--now")
    assert ended(host)["outcome"] == "interrupted"
    assert next_steps(host) == way_back(False)


def test_a_later_run_gives_no_command_but_how_to_find_out(host):
    # It did not see how the site was left, and believes the file before
    # Docker is asked (#3574).
    lines = (*GOOD[:3], "outcome=failed")
    record = statefiles.changing_record("old", RUNNING, TARGET, "2026-12-20T03:00:00Z")
    statefiles.write_changing(host.durable(), paths.FILES, record | {"stage": "change"})
    host.place(paths.PROGRESS, "".join(f"{x}\n" for x in lines).encode(), fresh=True)
    host.docker.stop(None)
    host.docker.versions[OWN] = "1.60.0"
    host.docker.done = []
    status, out, _ = started(host, "--now")
    whole = (change.LOOK, *change.FIND_OUT, *change.OTHERWISE)
    assert (status, next_steps(host)) == (1, "\n".join(whole))
    # The first question is the notice's, once the change was judged.
    assert host.docker.done[0] == "is-active"
    # What it names does say which service does not run, and no command.
    status, again, _ = started(host, "--record-running")
    assert status == 1 and not_running("scheduler") in again
    assert "compose" not in out + again


@pytest.mark.parametrize("lines", [3, 4])
def test_a_resume_that_only_stopped_services_gives_no_way_back(host, lines):
    # The try before it went online: its scheduler is stopped on purpose.
    failed_once(host, (*GOOD[:9], "outcome=failed"))
    host.docker.running = dict.fromkeys(("web", "worker", "mail-dispatch"), NEXT)
    host.docker.running["postgres"] = PAIRED["postgres_image"]
    host.docker.down = {}
    host.docker.reports = (*GOOD[:lines], "outcome=failed")
    status, out, _ = started(host, "--resume")
    assert status == 2 and "compose" not in out
    assert change.WAITS in ended(host)["message"]


def not_running(*names, failed=True):
    """What ``--record-running`` says when these services do not run."""
    where = change.NO_GUESS + (change.AS_FAILED if failed else "")
    return f"{change.NOT_RUNNING.format(names=', '.join(names))}\n{where}\n"


@pytest.mark.parametrize("lines", [3, 4])
def test_the_way_back_works_as_it_says(host, lines):
    # The rehearsal of #3832: the advice's two commands record the release
    # and end the hold; --record-running alone only names what is missing.
    host.docker.versions[OWN] = "1.60.0"
    kept = failed_once(host, (*GOOD[:lines], "outcome=failed"))
    host.docker.down["worker"] = host.docker.running.pop("worker")
    status, out, _ = started(host, "--record-running")
    names = ("worker", "scheduler") if lines == 3 else ("web", "worker", "scheduler")
    assert status == 1 and not_running(*names) in out and "compose" not in out
    assert "containers of w" in ended(host)["message"]  # web or worker
    assert read(host, paths.FILES.changing) == kept
    assert "compose up all" not in host.docker.done  # only words
    host.docker.up_all(START_ALL.split()[2:])
    assert started(host, "--record-running")[0] == 0
    assert host.read(paths.FILES.changing) is None
    assert read(host, paths.FILES.state)["release"] == RUNNING.tag


@pytest.mark.parametrize("failed", [True, False])
@pytest.mark.parametrize("web", [True, False])
def test_record_running_never_gives_a_command_that_starts_services(host, failed, web):
    # After a restore, say, whose review is open: what it stopped on purpose
    # would send mail again, whatever an earlier failed change left (#3832).
    host.docker.versions[OWN] = "1.60.0"
    if failed:
        failed_once(host, (*GOOD[:4], "outcome=failed"))
    host.docker.running = {"web": OWN} if web else {}
    status, out, _ = started(host, "--record-running")
    names = ("web", "worker", "mail-dispatch", "scheduler")[web:]
    assert status == 1 and not_running(*names, failed=failed) in out
    assert "compose" not in out and " up " not in out


def test_a_docker_that_does_not_answer_hides_no_reason(host):
    host.docker.versions[OWN] = "1.60.0"
    failed_once(host, (*GOOD[:3], "outcome=failed"))
    real = host.docker.ps

    def once(words):
        """Docker stops answering once the scheduler was found missing."""
        if "label=com.docker.compose.service=scheduler" in words:
            host.docker.ends["ps"] = FAILED
        return real(words)

    host.docker.ps = once
    status, out, _ = started(host, "--record-running")
    assert status == 1 and "No container runs for" not in out
    assert change.NO_GUESS + change.AS_FAILED in out
    assert "0 containers of scheduler run, not one" in ended(host)["message"]


def test_only_record_running_names_what_does_not_run(host):
    host.docker.down["web"] = host.docker.running.pop("web")
    status, out, _ = started(host, "--now")
    assert status == 1 and "0 containers of web run" in out
    assert "No container runs for" not in out and change.NO_GUESS not in out


def test_a_resume_of_a_site_that_is_down_names_no_command(host):
    failed_once(host, (*GOOD[:4], "outcome=failed"))
    out = started(host, "--resume")[1]
    assert "What runs cannot be read" in out and "No container runs for" not in out


def test_a_resume_that_fails_in_the_last_checks_says_that_work_waits(host):
    # It calls no ``rollback``, so its own message has it all.
    failed_once(host)
    host.docker.reports, host.docker.notices = (*GOOD[:9], "outcome=failed"), []
    status, out, _ = started(host, "--resume")
    assert (status, change.WAITS in ended(host)["message"]) == (2, True)
    ((given, _, _),) = host.docker.notices
    assert change.WAITS in given["cause"] and change.WAITS in out


def test_a_finished_upgrade_whose_record_cannot_be_written_says_so(host, monkeypatch):
    # A full disk once the host half is done: the scheduler, which starts
    # only after the record, never does.
    write = statefiles.write_changing

    def full(*arguments):
        if "host half" in host.docker.done:
            raise OSError(errno.ENOSPC, "No space left on device")
        write(*arguments)

    monkeypatch.setattr(statefiles, "write_changing", full)
    status, out, _ = started(host, "--now")
    assert (status, "scheduler" in host.docker.running) == (2, False)
    assert "(No space left on device). Then rollback: " in ended(host)["message"]
    assert told_that_it_waits(host, out)


@pytest.mark.parametrize(
    ("reports", "still"),
    [
        ((*GOOD[:3], "undone=yes", "outcome=abandoned"), True),
        # It may have refused because the scheduler runs.
        ((*GOOD[:2], "outcome=abandoned"), False),
    ],
)
def test_an_abandoned_resume_does_not_say_that_the_old_release_runs(
    host, reports, still
):
    # The last checks failed, so the new release runs, but its scheduler.
    failed_once(host, (*GOOD[:9], "outcome=failed"))
    host.docker.reports = reports
    status, out, _ = started(host, "--resume")
    message = ended(host)["message"]
    assert (status, ended(host)["outcome"]) == (1, "abandoned")
    assert "scheduler" not in host.docker.running
    said_first = "change: the upgrade stopped early and changed nothing more; "
    said_first += f"{paths.TRANSCRIPTS} says why"
    said_first += ". The scheduler is still stopped." if still else "."
    assert message.startswith(f"{said_first} The change's record stays marked failed")
    assert "old release" not in message and message in out


# Killed outright, or ended by itself with a disk too full for its last lines.
@pytest.mark.parametrize("half", [Outcome(137), None], ids=["killed", "full disk"])
@pytest.mark.parametrize("lines", [3, 4])
def test_a_resume_cut_short_before_the_change_starts_nothing(host, lines, half):
    # #3834: the try before went online and failed in its last checks, so
    # the scheduler's container is still the old release's, which must not
    # run on the changed database. A first try does start all again:
    # test_one_cut_short_before_the_change_starts_all_again_and_is_put_off.
    kept = failed_once(host, (*GOOD[:9], "outcome=failed"))
    host.docker.running.update(dict.fromkeys(("web", "worker", "mail-dispatch"), NEXT))
    host.docker.down = {"scheduler": OWN}
    host.docker.reports, host.docker.half = GOOD[:lines], half
    host.docker.notices = []
    status, out, _ = started(host, "--resume")
    end = ended(host)
    assert (status, end["outcome"]) == (2, "failed")
    done = host.docker.done
    assert not [kind for kind in done[done.index("host half") :] if " up" in kind]
    assert host.docker.down["scheduler"] == OWN
    assert "scheduler" not in host.docker.running
    # It says so, without a command that starts anything, and to resume.
    assert "\n".join(change.RESUME_AGAIN) in out and "compose" not in out
    assert "runs again" not in out and "old release" not in out
    assert change.WAITS in end["message"] and engine.HELD_NEXT in end["message"]
    # Held as before; the resume, which may have left the site worse, is
    # told as a trouble of its own.
    now = read(host, paths.FILES.changing)
    assert (now["failed"], now["writers_stopped"]) == (True, True)
    assert (now["run"], now["migrations"]) == (kept["run"], "partial")
    ((given, _, _),) = host.docker.notices
    assert given["run"] != kept["run"] and change.WAITS in given["cause"]
    assert given["site_down"] is ("web" not in host.docker.running) is (lines == 4)
    # Every other run is refused, --record-running starts nothing either,
    # and another resume goes through to the end.
    host.docker.versions |= {OWN: "1.60.0", NEXT: "1.61.0"}
    for option in ("--now", "--record-running"):
        assert started(host, option)[0] == 1
        assert "scheduler" not in host.docker.running
    assert read(host, paths.FILES.changing)["failed"] is True
    host.docker.reports, host.docker.half = GOOD, None
    assert started(host, "--resume")[0] == 0
    assert {host.docker.running[name] for name in SITE_UP} == {NEXT}
    assert host.read(paths.FILES.changing) is None


def test_the_old_advice_says_that_a_resume_ends_it(host):
    # #3834: the first try only stopped services, and gave the way back;
    # the resume migrated and failed, and prints no "What to do next". So
    # the last one in the log is the first try's, which must not be done.
    host.docker.versions[OWN] = "1.60.0"
    failed_once(host, (*GOOD[:4], "outcome=failed"))
    host.docker.reports = (*GOOD[:6], "outcome=failed")
    status, out, _ = started(host, "--resume")
    assert (status, "What to do next" in out, "compose" in out) == (2, False, False)
    assert read(host, paths.FILES.changing)["migrations"] == "partial"
    lines = next_steps(host).splitlines()
    (above,) = [line for line in lines if line.startswith("The shortest way back")]
    assert "unless a --resume, a restore, a rollback or an upgrade by hand" in above
    assert lines.index(above) < lines.index(START_ALL)
    status, out, _ = started(host, "--record-running")
    assert status == 1 and not_running("web", "scheduler") in out
    assert "a --resume was begun since the update failed, run --resume again." in out
    assert "compose" not in out


def test_a_resume_stopped_with_nothing_changed_names_no_old_release(host):
    failed_once(host, (*GOOD[:9], "outcome=failed"))
    host.docker.reports, host.docker.half = UNDONE, SIGNAL
    started(host, "--resume")
    notes = "\n".join(said(host, "note"))
    assert "\n".join(change.RESUME_AGAIN) in notes and "old release" not in notes


def test_one_cut_short_that_found_web_down_starts_nothing(host):
    # HT-R-047: what was down before the run is not this run's to start.
    host.docker.reports = (*GOOD[:2], "resumed=yes", "phase=stopped")
    assert started(host, "--now")[0] == 2
    assert not any("be started again" in text for text in said(host, "note"))
    assert read(host, paths.FILES.changing)["writers_stopped"] is True


@pytest.mark.parametrize("lines", [3, 4])
def test_one_cut_short_before_the_change_starts_all_again_and_is_put_off(host, lines):
    # HT-R-047, "Undoing a run cut short" (#3577): only stopped, nothing
    # retargeted, so the updater starts it all again itself, once the
    # one-off containers the killed script made are gone.
    host.docker.reports, host.docker.half = GOOD[:lines], Outcome(137)
    real = host.docker.host_half

    def host_half(argv, call):
        host.docker.one_offs = ["e" * 64]
        return real(argv, call)

    host.docker.host_half = host_half
    status, out, _ = started(host, "--now")
    assert (status, ended(host)["outcome"]) == (1, "abandoned")
    assert "what it stopped runs again as before" in ended(host)["message"]
    done = host.docker.done
    after = done[done.index("host half") :]
    assert after[:4] == ["host half", "one-offs", "wait", "compose up all"]
    assert any("waiting until none is left" in text for text in said(host, "note"))
    assert "waiting until none is left, up to 60 minutes" in out
    assert {host.docker.running[name] for name in SITE_UP} == {OWN}
    assert host.read(paths.FILES.changing) is None
    assert "failed" not in read(host, paths.FILES.state)
    host.docker.reports, host.docker.half, host.docker.host_half = GOOD, None, real
    assert started(host, "--now")[0] == 0


def test_a_one_off_container_is_waited_for_before_the_host_half(host):
    host.docker.one_offs = ["e" * 64]
    assert started(host, "--now")[0] == 0
    done = host.docker.done
    assert done[done.index("one-offs") : done.index("host half")] == [
        *("one-offs", "wait")
    ]
    assert "No one-off container of the project is left." in said(host, "note")
    assert host.docker.limits["wait"] == (docker.ONE_OFF_WAIT, docker.GRACE)


def test_a_wait_for_one_off_containers_that_fails_leaves_the_run_failed(host):
    # Cut short with a migration begun, and the wait gives up: nothing is
    # judged as undone.
    host.docker.reports, host.docker.half = GOOD[:6], Outcome(137)
    real = host.docker.host_half

    def host_half(argv, call):
        host.docker.one_offs = ["e" * 64]
        host.docker.ends["wait"] = Outcome(timed_out=True)
        return real(argv, call)

    host.docker.host_half = host_half
    status, out, _ = started(host, "--now")
    assert status == 2
    assert "waiting for the project's one-off containers" in ended(host)["message"]
    assert told_that_it_waits(host, out)
    assert read(host, paths.FILES.changing)["failed"] is True
    assert "compose up all" not in host.docker.done


def test_a_long_error_leaves_the_stopped_scheduler_in_the_email(host):
    # The e-mail keeps 300 characters of a cause, so the scheduler comes
    # first in what ``rollback`` says; the log and the terminal have it all.
    host.docker.reports, host.docker.half = GOOD[:6], Outcome(137)
    real = host.docker.host_half

    def host_half(argv, call):
        host.docker.one_offs = ["e" * 64]
        host.docker.ends["wait"] = Outcome(1, b"the daemon does not answer " * 20)
        return real(argv, call)

    host.docker.host_half = host_half
    _, out, _ = started(host, "--now")
    message = ended(host)["message"]
    assert change.WAITS in message and message in out
    (given, _, _) = host.docker.notices[-1]
    cause = update_notice.read_facts(io.BytesIO(json.dumps(given).encode())).cause
    assert "characters)" in cause and cause.endswith("[...]")
    assert "Then rollback: The scheduler is stopped, " in cause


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


UNDONE = (*GOOD[:3], "undone=yes", "outcome=abandoned")


@pytest.mark.parametrize("reports", [None, UNDONE])
def test_a_run_stopped_while_the_host_half_changed_nothing_is_undone_next(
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
    assert end["message"].startswith(
        "Interrupted at change; the records are left as they are. The change "
        "had not begun: the next run, or --record-running, starts again"
    )
    assert read(host, paths.FILES.changing)["failed"] is False
    found = read(host, paths.FILES.status)
    assert (found["held_for_person"], found["running"]) == (True, RUNNING.tag)
    whole = "\n".join((change.STOPPED, *change.THEN_NEXT))
    assert whole in "\n".join(said(host, "note")) and whole in out
    assert "scheduler" not in host.docker.running
    # The next run starts it again in the container it had, removes the
    # record, says so, and goes on to update.
    host.docker.ends.pop("host half", None)
    host.docker.reports, host.docker.half = GOOD, None
    assert started(host, "--now")[0] == 0
    (undone,) = said(host, "undo")
    assert undone == (
        f"The change to {TARGET.tag} cut short at change had not begun: undone."
    )
    assert read(host, paths.FILES.state)["release"] == TARGET.tag
    assert host.read(paths.FILES.changing) is None


def test_record_running_starts_again_what_a_run_cut_short_stopped(host):
    # Without updating: the record undone, the release that runs recorded.
    host.docker.ends["host half"] = SIGNAL
    started(host, "--now")
    host.docker.versions[OWN] = "1.60.0"
    assert started(host, "--record-running")[0] == 0
    assert host.docker.running["scheduler"] == OWN
    assert host.read(paths.FILES.changing) is None
    assert ended(host)["message"] == f"Recorded {RUNNING.tag} as the release that runs."
    assert read(host, paths.FILES.state)["release"] == RUNNING.tag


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


@pytest.mark.parametrize("lines", [3, 4])
def test_a_run_stopped_with_services_only_stopped_leaves_them_to_the_next(host, lines):
    # Killed in its clean-up with only services stopped: no call can be
    # made after the signal, so the next run starts them all (#3577).
    host.docker.reports, host.docker.half = GOOD[:lines], SIGNAL
    started(host, "--now")
    assert ended(host)["outcome"] == "interrupted"
    assert read(host, paths.FILES.changing)["failed"] is False
    whole = "\n".join((change.CUT_EARLY, *change.THEN_NEXT))
    assert whole in "\n".join(said(host, "note"))
    host.docker.reports, host.docker.half, host.docker.done = GOOD, None, []
    assert started(host, "--now")[0] == 0
    done = host.docker.done
    assert done.index("compose up all") < done.index("compose stop")
    assert said(host, "undo")


def test_a_run_cut_short_that_finished_is_marked_failed_by_the_next(host):
    # Killed outright once the host half had finished (its holder kept the
    # locks until then): the new release was never checked nor recorded.
    host.docker.reports = GOOD
    record = statefiles.changing_record("old", RUNNING, TARGET, "2026-12-20T03:00:00Z")
    statefiles.write_changing(host.durable(), paths.FILES, record | {"stage": "change"})
    host.place(paths.PROGRESS, "".join(f"{x}\n" for x in GOOD).encode(), fresh=True)
    host.docker.done = []
    assert started(host, "--now")[0] == 1
    message = ended(host)["message"]
    # Its scheduler was never started, so the way on is a resume, which
    # starts and checks it, not --record-running, which would find the
    # site not serving.
    notes = said(host, "note")
    ways = "no run started its scheduler, checked and recorded the new release: "
    assert f"{ways}update --resume runs it again to the end" in message
    assert "and is marked failed" in message and "This run marked it so" in message
    # A later run did not see what happened since (#3664).
    assert lines_of(change.MAY_WAIT) in "\n".join(notes)
    kept = read(host, paths.FILES.changing)
    assert (kept["failed"], kept["migrations"]) == (True, "finished")
    assert "compose up" not in host.docker.done


@pytest.mark.parametrize(
    ("reports", "left"),
    [
        # Its clean-up left the maintenance page up.
        (
            (*GOOD[:5], "outcome=failed"),
            {"migrations": "none", "background": False, "writers_stopped": True},
        ),
        # It had just finished, but the scheduler is neither started nor
        # checked.
        (
            GOOD,
            {"migrations": "finished", "background": True, "writers_stopped": False},
        ),
    ],
)
def test_a_run_stopped_once_the_host_half_changed_the_site_is_marked_failed(
    host, reports, left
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
    assert next_steps(host) == lines_of(change.NEXT_WAITS)  # #3664
    found = read(host, paths.FILES.status)
    assert (found["held_for_person"], found["running"]) == (True, None)
    assert "scheduler" not in host.docker.running
    host.docker.done = []
    assert started(host, "--now")[0] == 1
    assert "and is marked failed: the site is held" in ended(host)["message"]
    # Refused, with nothing asked but what its notice needs: the stopped run
    # could tell nobody itself (#3590).
    (notice,) = host.docker.notices
    assert notice[0]["run"] == kept["run"]
    assert notice[0]["site_down"] is ("web" not in host.docker.running)
    asked = {"is-active", "ps", "compose ls", "credentials", "tell", "tell inside"}
    assert set(host.docker.done) <= asked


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
    status, out, _ = started(host, "--now")
    assert status == 2 and why in ended(host)["message"]
    # It was started, so nobody says that it is stopped (#3664).
    assert not told_that_it_waits(host, out)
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


def failed_once(host, reports=(*GOOD[:6], "outcome=failed")):
    """A first run whose host half failed past the point of no return,
    left for a person (its record marked failed); then a good host half
    and no calls yet."""
    host.docker.reports = reports
    assert started(host, "--now")[0] == 2
    host.docker.reports, host.docker.done = GOOD, []
    return read(host, paths.FILES.changing)


def test_a_resume_runs_the_host_half_again_whole_to_the_same_target(host):
    kept = failed_once(host)
    assert (kept["failed"], kept["migrations"], kept["writers_stopped"]) == (
        *(True, "partial", True),
    )
    status, out, errors = started(host, "--resume")
    assert (status, errors) == (0, "")
    assert ended(host)["outcome"] == "done"
    state = read(host, paths.FILES.state)
    assert state["release"] == TARGET.tag and "failed" not in state
    assert host.read(paths.FILES.changing) is None
    assert {host.docker.running[name] for name in SITE_UP} == {NEXT}
    done = host.docker.done
    # What runs is seen first (web is down, so the record says), then the
    # busy checks (stage 2's cheap one too, #3616) and the barrier as in
    # any run, whatever the record says of the writers (#3577): the worker
    # still runs, so busy is asked; the scheduler was stopped, so nothing
    # is stopped. The running release's upgrade check is not made, since
    # the failed change began to migrate.
    assert any("What runs cannot be read" in text for text in said(host, "check"))
    assert done.count("busy") == 3 and "compose stop" not in done
    assert "render" not in done and "check" not in done
    assert "failed change's migrations began" in out
    assert done.count("host half") == 1
    assert not read(host, paths.FILES.status)["held_for_person"]


@pytest.mark.parametrize("migrations", ["none", "partial", "finished"])
def test_a_resume_is_never_refused_for_a_database_between_two_releases(
    host, migrations
):
    kept = failed_once(host) | {"migrations": migrations}
    statefiles.write_changing(host.durable(), paths.FILES, kept)
    host.docker.schema = CHANGED
    # Any other run is held by the record before it compares anything.
    assert started(host, "--now")[0] == 1
    assert "the site is held" in ended(host)["message"] and compared(host)[1:] == []
    assert started(host, "--resume")[0] == 0 and ended(host)["outcome"] == "done"
    assert read(host, paths.FILES.state)["release"] == TARGET.tag


def test_a_resume_that_fails_again_keeps_the_record_failed(host):
    failed_once(host)
    host.docker.reports = (*GOOD[:6], "outcome=failed")
    assert started(host, "--resume")[0] == 2
    message = ended(host)["message"]
    assert "The change's record stays marked failed" in message
    assert message.endswith(engine.HELD_NEXT)
    assert read(host, paths.FILES.changing)["failed"] is True
    assert any(t.startswith("What to do next") for t in said(host, "note"))


@pytest.mark.parametrize("web", [True, False])
@pytest.mark.parametrize(
    "reports",
    [
        None,  # stopped before its first line
        GOOD[:2],
        GOOD[:3],
        GOOD[:4],
        UNDONE,
        (*GOOD[:3], "outcome=failed"),
        (*GOOD[:4], "outcome=failed"),
        (*GOOD[:2], "resumed=yes", "phase=stopped"),
        GOOD[:5],
        GOOD,
    ],
)
def test_a_resume_stopped_by_a_signal_never_says_to_start_services(host, reports, web):
    # #3834: the try before it may have changed the database, on which the
    # old release's scheduler and mail service must not run.
    failed_once(host)
    if web:
        host.docker.running["web"] = NEXT
    if reports is None:
        host.docker.ends["host half"] = SIGNAL
    else:
        host.docker.reports, host.docker.half = reports, SIGNAL
    status, out, _ = started(host, "--resume")
    assert status != 0 and ended(host)["outcome"] == "interrupted"
    assert "host half" in host.docker.done
    assert "compose" not in out and " up " not in out
    assert "Nothing was changed" not in out and change.THEN_NEXT[0] not in out
    assert f"{change.UPDATE} --resume" in said(host, "note")
    # Either these words, or "What to do next" of a change that went further.
    nothing_more = reports in (None, *(GOOD[:n] for n in (2, 3, 4)), UNDONE)
    assert ("\n".join(change.RESUME_AGAIN) in out) is nothing_more
    assert read(host, paths.FILES.changing)["failed"] is True


def test_a_resume_stopped_before_its_host_half_never_says_to_start_services(host):
    # While the hook still asks Compose for the project's file.
    failed_once(host)
    real = host.docker.act

    def stopped(kind, said, call):
        """A signal at that question, once the run has come to the change."""
        if (kind, events(host)[-1]["step"]) == ("compose ls", "change"):
            host.docker.ends[kind] = SIGNAL
        return real(kind, said, call)

    host.docker.act = stopped
    status, out, _ = started(host, "--resume")
    assert status != 0 and "host half" not in host.docker.done
    assert "\n".join(change.RESUME_AGAIN) in out and "compose" not in out


# All but the last checks was done, and one of those failed (#3664).
ONLY_CHECKS = (*GOOD[:-1], "outcome=failed")
# What changes the site, by the fake's names.
ACTS = {"compose stop", "compose up", "compose up all", "host half", "prune", "pull"}


def acts(host):
    """The calls since the last look that change the site."""
    return [kind for kind in host.docker.done if kind in ACTS]


def test_a_resume_after_only_the_last_checks_failed_makes_those_alone_again(host):
    kept = failed_once(host, ONLY_CHECKS)
    report = host.read(paths.PROGRESS)
    # Also while the site is busy: nothing is interrupted.
    host.docker.blocking = "predeploy: blocking=3\n"
    status, out, errors = started(host, "--resume")
    assert (status, errors, ended(host)["outcome"]) == (0, "", "done")
    # Nothing is stopped; the scheduler starts, once the checks passed.
    done = host.docker.done
    assert acts(host) == ["compose up"] and "busy" not in done
    assert done.index("check") < done.index("host checks") < done.index("compose up")
    after = done[done.index("compose up") + 1 :]
    assert after == [*SERVED, "rm", "compose ls", "schema"]
    # The database was compared before the first try, and is once now, with
    # the new release's (#3591).
    assert host.docker.read_by == [OWN, NEXT]
    assert compared(host)[1:] == [
        f"The database against {TARGET.tag}'s fingerprint: it matches (3 objects)."
    ]
    assert change.AGAIN in out and change.PASSED in out
    argv, call = host.docker.given
    assert (argv[-1], call.env[1][1]) == ("check", str(paths.CHECKS_PROGRESS))
    assert (call.silent, call.limit) == (True, docker.HOST_CHECKS_LIMIT)
    # Recorded as after any update.
    state = read(host, paths.FILES.state)
    assert (state["release"], state["stewardship_image"]) == (TARGET.tag, NEXT)
    assert "failed" not in state and host.read(paths.FILES.changing) is None
    assert {host.docker.running[name] for name in SITE_UP} == {NEXT}
    found = read(host, paths.FILES.status)
    assert (found["running"], found["held_for_person"]) == (TARGET.tag, False)
    assert found["last_update"]["from"] == kept["from_release"]
    assert host.read(paths.PROGRESS) == report


def test_last_checks_that_fail_again_change_nothing_and_may_be_tried_again(host):
    kept = failed_once(host, ONLY_CHECKS)
    before = dict(host.docker.running), host.read(paths.PROGRESS)
    host.docker.checks = (*CHECKED[:-1], "outcome=abandoned")
    status, out, _ = started(host, "--resume")
    message = ended(host)["message"]
    assert (status, ended(host)["outcome"]) == (1, "refused")
    assert acts(host) == [] and change.PASSED not in out
    assert (host.docker.running, host.read(paths.PROGRESS)) == before
    assert read(host, paths.FILES.changing) == kept
    said_first = "recheck: the last checks failed, nothing was changed. "
    assert message.startswith(said_first + change.WAITS)
    assert message.endswith(engine.HELD_NEXT)
    found = read(host, paths.FILES.status)
    assert (found["running"], found["held_for_person"]) == (None, True)
    # The timer still goes no further, and the next resume is the short one.
    host.docker.checks, host.docker.done = CHECKED, []
    assert started(host, "--now")[0] == 1 and acts(host) == []
    assert started(host, "--resume")[0] == 0 and acts(host) == ["compose up"]


def gone(host):
    """The change's report is not there."""
    host.durable().remove(paths.PROGRESS)


def reported(*lines):
    """The change's report is these lines, whatever else holds."""

    def write(host):
        text = "".join(f"{line}\n" for line in lines)
        host.place(paths.PROGRESS, text.encode(), truncate=True)

    return write


def scheduler_runs(host):
    host.docker.running["scheduler"] = NEXT


def worker_gone(host):
    # The host half starts what is down.
    host.docker.down["worker"] = host.docker.running.pop("worker")


def worker_old(host):
    host.docker.running["worker"] = OWN


def web_unhealthy(host):
    # Until the host half makes it anew.
    host.docker.health["web"] = "unhealthy"
    real = host.docker.host_half

    def host_half(argv, call):
        host.docker.health = {}
        return real(argv, call)

    host.docker.host_half = host_half


def database_differs(host):
    host.docker.checked = "f\n"


def report_too_large(host):
    host.place(paths.PROGRESS, b"x" * (change.PROGRESS_LIMIT + 1), truncate=True)


def database_silent(host):
    host.docker.ends["render"] = Outcome(1, b"no\n")


def files_changed(host):
    host.docker.checks = (*GOOD[:2], f"{change.WHOLE}={'b' * 64}", "outcome=done")


def checks_refused(host):
    # Caddy down or files unread: no digest, and no checks after it.
    host.docker.checks = (*GOOD[:2], "outcome=abandoned")


@pytest.mark.parametrize(
    ("doubt", "why"),
    [
        (gone, "did not report that all before them was done"),
        # An older release's host half, a failure before the last checks,
        # and a damaged file.
        (reported(*GOOD[:9], "outcome=failed"), "did not report"),
        (reported(*GOOD[:6], "outcome=failed"), "did not report"),
        (reported(*GOOD[:-1], "what is this"), "did not report"),
        (report_too_large, "holds more than 65536 bytes"),
        (scheduler_runs, "a scheduler runs"),
        (worker_gone, "0 containers of worker run"),
        (worker_old, "worker runs "),
        (web_unhealthy, "web is not healthy: unhealthy"),
        (database_differs, "the database is not as stewardship-v1.61.0 expects"),
        (database_silent, "check failed"),
        (files_changed, "the files the upgrade put in place have changed since"),
        (checks_refused, "stopped before its checks; its transcript says why"),
    ],
)
def test_any_doubt_has_a_resume_run_the_whole_upgrade_again(host, doubt, why):
    failed_once(host, ONLY_CHECKS)
    doubt(host)
    host.docker.done = []
    status, out, _ = started(host, "--resume")
    assert status == 0, out
    (said_why,) = [t for t in said(host, "check") if "alone are not enough" in t]
    assert why in said_why and said_why.endswith("the whole upgrade is made again.")
    # The scheduler is started once, by the whole upgrade.
    done = [kind for kind in acts(host) if kind in ("host half", "compose up")]
    assert done == ["host half", "compose up"]
    assert read(host, paths.FILES.state)["release"] == TARGET.tag


def test_a_resume_to_a_named_release_always_runs_the_whole_upgrade(host):
    failed_once(host, ONLY_CHECKS)
    assert started(host, "--resume", "--to", TARGET.tag)[0] == 0
    assert "host half" in host.docker.done and "host checks" not in host.docker.done


def test_a_report_with_the_line_but_no_outcome_is_proof_enough(host):
    # Killed during its last checks: every line before is on disk.
    failed_once(host, GOOD[:-1])
    host.docker.one_offs = ["c" * 64]
    assert started(host, "--resume")[0] == 0
    done = host.docker.done
    assert acts(host) == ["compose up"]
    assert done.index("wait") < done.index("host checks")


@pytest.mark.parametrize("how", [Outcome(1, b"no\n"), SIGNAL])
def test_a_short_resume_stands_whatever_ends_its_comparison(host, how):
    # It comes once the resume is recorded, as after any update (#3591).
    failed_once(host, ONLY_CHECKS)
    host.docker.ends["schema"] = how
    assert started(host, "--resume")[0] == (0 if how is not SIGNAL else 1)
    # It was made. One that failed has its container removed after it.
    last = ["schema"] if how is SIGNAL else ["schema", "rm"]
    assert host.docker.done[-len(last) :] == last
    assert acts(host) == ["compose up"] and ended(host)["outcome"] == "done"
    assert read(host, paths.FILES.state)["release"] == TARGET.tag
    assert host.read(paths.FILES.changing) is None
    assert read(host, paths.FILES.status)["held_for_person"] is False


def test_a_new_scheduler_that_fails_after_the_last_checks_is_said_to(host):
    failed_once(host, ONLY_CHECKS)
    host.docker.ends["sources"] = FAILED
    status, _, _ = started(host, "--resume")
    message = ended(host)["message"]
    assert (status, ended(host)["outcome"]) == (2, "failed")
    said_first = "recheck: the last checks passed, but checking the scheduler's"
    assert message.startswith(said_first) and "is stopped" not in message
    assert read(host, paths.FILES.changing)["failed"] is True
    # It runs, so nothing proves the short way: the next resume is whole.
    host.docker.ends, host.docker.done = {}, []
    assert started(host, "--resume")[0] == 0
    assert acts(host).count("host half") == 1


CUTS = ("one-offs", "check", "create", "host checks", "compose up", "sources")


@pytest.mark.parametrize("raises", [Interrupted(2), SystemExit(9)])
@pytest.mark.parametrize("kind", CUTS)
def test_a_short_resume_cut_at_any_call_leaves_one_that_resume_takes(
    host, kind, raises
):
    # Stopped by a signal, or killed: there nothing of the run goes on.
    failed_once(host, ONLY_CHECKS)
    kept = host.read(paths.FILES.changing)
    host.docker.ends[kind] = Outcome(raises=raises)
    with contextlib.suppress(SystemExit):
        started(host, "--resume")
    assert acts(host) == (["compose up"] if kind in CUTS[-2:] else [])
    assert host.read(paths.FILES.changing) == kept
    assert read(host, paths.FILES.state)["release"] == RUNNING.tag
    host.docker.ends, host.docker.done = {}, []
    host.docker.one_off = None
    assert started(host, "--resume")[0] == 0
    # The short way again, but once the scheduler was started.
    assert ("host half" in host.docker.done) is (kind == "sources")
    assert read(host, paths.FILES.state)["release"] == TARGET.tag
    assert host.read(paths.FILES.changing) is None


def test_a_short_resume_cut_once_it_had_recorded_the_release_is_over(host):
    # Between ``state.json`` and the record's removal, as in any resume.
    failed_once(host, ONLY_CHECKS)
    kept = host.read(paths.FILES.changing)
    assert started(host, "--resume")[0] == 0
    host.place(paths.FILES.changing, kept, fresh=True)
    three(host)  # a newer release, which this resume was not asked for
    host.docker.done = []
    status, out, _ = started(host, "--resume")
    assert status == 0 and f"{TARGET.tag} already runs; nothing to do." in out
    assert "finished and was recorded: its record is removed." in out
    assert acts(host) == [] and host.read(paths.FILES.changing) is None
    assert read(host, paths.FILES.status)["held_for_person"] is False


def test_a_resume_to_a_release_that_needs_a_newer_updater_is_refused(host):
    failed_once(host)
    three(host)
    newer = f"{release.REPOSITORY}@sha256:{'8' * 64}"
    script = SCRIPTS | {docker.HOST_HALF: b"progress_contract=2\n"}
    host.docker.registry[newer] = Image(files=script, digests=(newer,))
    status, out, _ = started(host, "--resume", "--to", "stewardship-v1.62.0")
    assert status == 1
    said = "needs a newer updater (the deployment runbook, On a server with the "
    assert f"{said}updater)." in out and "(characters)" not in out
    assert read(host, paths.FILES.changing)["failed"] is True
    assert "host half" not in host.docker.done


def test_record_running_after_a_scripted_rollback_settles_the_failed_change(host):
    failed_once(host)
    # The scripted rollback put 1.60.0 back, and the site serves as it.
    host.docker.running = dict.fromkeys(SITE_UP, OWN)
    host.docker.running["postgres"] = PAIRED["postgres_image"]
    host.docker.down = {}
    host.docker.versions[OWN] = "1.60.0"
    status, out, _ = started(host, "--record-running")
    assert status == 0
    assert host.read(paths.FILES.changing) is None
    state = read(host, paths.FILES.state)
    assert (state["release"], state["stewardship_image"]) == (RUNNING.tag, OWN)
    # The failed release stays marked: only its name tries it again.
    assert state["failed"]["release"] == TARGET.tag
    done = host.docker.done
    # Named by the image itself, in the one-off, then seen to serve, and,
    # since the failed change began to migrate, the database seen to be
    # as that release expects (#3577).
    assert "run" in done and host.docker.one_off is None
    assert done.index("sources") < done.index("render")
    # Last, the site asked through HTTPS (HT-R-027, #3661).
    assert done[-2:] == ["check", "origin"] and host.curl.calls[-1][-1] == PAGE
    assert said(host, "check")[-1] == (
        f"The site answers through HTTPS on this host: {PAGE}."
    )
    assert "compose stop" not in done and "host half" not in done
    host.docker.done = []
    status, out, _ = started(host, "--now")
    assert status == 0 and f"--now --to {TARGET.tag}" in out


def test_record_running_only_warns_of_a_site_with_no_public_name(host):
    # #3661: this first version records all the same.
    host.docker.versions[OWN] = "1.60.0"
    host.docker.origin = "https://10.0.0.1\n"
    assert started(host, "--record-running")[0] == 0
    (warned,) = said(host, "warning")
    assert "/admin/login: not a page of a site by its public name." in warned
    assert ended(host)["message"] == f"Recorded {RUNNING.tag} as the release that runs."


def test_record_running_marks_a_release_a_person_went_back_from(host):
    assert started(host, "--now")[0] == 0
    # The scripted rollback to 1.60.0, by hand.
    host.docker.running = dict.fromkeys(SITE_UP, OWN)
    host.docker.running["postgres"] = PAIRED["postgres_image"]
    host.docker.versions[OWN] = "1.60.0"
    assert started(host, "--now")[0] == 1
    said = "Record the running one with update --record-running."
    assert said in ended(host)["message"]
    assert started(host, "--record-running")[0] == 0
    state = read(host, paths.FILES.state)
    assert state["release"] == RUNNING.tag
    assert (state["failed"]["release"], state["failed"]["outcome"]) == (
        TARGET.tag,
        "rolled back from",
    )
    status, out, _ = started(host, "--now")
    assert status == 0 and f"--now --to {TARGET.tag}" in out


def rolled_back(host):
    """The scripted rollback to 1.60.0, as the fake sees it: every service
    runs the old release again."""
    host.docker.running = dict.fromkeys(SITE_UP, OWN)
    host.docker.running["postgres"] = PAIRED["postgres_image"]
    host.docker.down = {}
    host.docker.versions[OWN] = "1.60.0"


def test_record_running_after_a_rollback_from_a_stopped_change_marks_its_target(host):
    # #3577, the runbook's step 4: a run stopped past the point of no
    # return marks only its record failed, and state.json still names the
    # old release; once a person goes back, nothing may install the
    # release left again by itself.
    host.docker.reports, host.docker.half = GOOD[:6], SIGNAL
    started(host, "--now")
    assert read(host, paths.FILES.changing)["failed"] is True
    assert "failed" not in read(host, paths.FILES.state)
    rolled_back(host)
    host.docker.half = None
    assert started(host, "--record-running")[0] == 0
    state = read(host, paths.FILES.state)
    assert (state["release"], state["failed"]["release"]) == (RUNNING.tag, TARGET.tag)
    # Its update did not finish, so the portal still tells of it (#3835).
    assert state["failed"]["outcome"] == "failed, then rolled back from"
    status, out, _ = started(host, "--now")
    assert status == 0 and f"--now --to {TARGET.tag}" in out


def test_a_resume_after_the_services_were_started_again_checks_busy_first(host):
    # #3577: the failed change stopped the writers, then the scripted
    # rollback started them again; a resume asks busy and puts up the
    # barrier as any run does, and is put off while a send goes out.
    failed_once(host)
    rolled_back(host)
    host.docker.blocking = "predeploy: blocking=1\n"
    assert started(host, "--resume")[0] == 75
    end = ended(host)
    assert end["outcome"] == "deferred" and "The site is busy" in end["message"]
    assert "host half" not in host.docker.done
    assert read(host, paths.FILES.changing)["failed"] is True
    # Once nothing is sent, the resume stops the scheduler before the host
    # half, and goes on.
    host.docker.blocking, host.docker.done = "predeploy: blocking=0\n", []
    assert started(host, "--resume")[0] == 0
    done = host.docker.done
    assert done.index("busy") < done.index("compose stop") < done.index("host half")
    assert read(host, paths.FILES.state)["release"] == TARGET.tag


def test_a_resume_with_the_writers_still_stopped_asks_the_database_nothing(host):
    # Stopped by the failed change's host half, which starts them again
    # once it has done.
    failed_once(host)
    for service in ("worker", "mail-dispatch"):
        host.docker.down[service] = host.docker.running.pop(service)
    assert started(host, "--resume")[0] == 0
    assert "busy" not in host.docker.done
    assert any("nothing is busy" in text for text in said(host, "note"))


def test_a_resume_refuses_a_site_another_tool_upgraded_since(host):
    # #3577, HT-R-016: the scripted upgrade beside the updater put 1.62.0
    # there; going on to 1.61.0 would take it back.
    failed_once(host)
    newer = f"{release.REPOSITORY}@sha256:{'8' * 64}"
    host.docker.running = dict.fromkeys(SITE_UP, newer)
    host.docker.running["postgres"] = PAIRED["postgres_image"]
    assert started(host, "--resume")[0] == 1
    message = ended(host)["message"]
    assert f"{newer} runs, which the failed change neither went from nor to" in message
    assert (
        "host half" not in host.docker.done and "compose stop" not in host.docker.done
    )
    assert read(host, paths.FILES.changing)["failed"] is True


def test_record_running_with_no_failed_record_records_only_a_site_that_serves(host):
    # #3577: what serving checks is checked whatever the records say.
    host.docker.versions[OWN] = "1.60.0"
    host.docker.running.pop("mail-dispatch")
    assert started(host, "--record-running")[0] == 1
    assert "0 containers of mail-dispatch run" in ended(host)["message"]
    assert "\n".join(said(host, "note")) + "\n" == not_running(
        "mail-dispatch", failed=False
    )
    assert read(host, paths.FILES.state) == STATE


@pytest.mark.parametrize("ends", [None, Outcome(timed_out=True)])
def test_the_next_run_waits_for_one_off_containers_before_it_undoes(host, ends):
    # HT-R-047, "When to read it" (#3577): a run killed outright with only
    # services stopped; the next run's undo waits for the one-off
    # containers before it judges the file. A wait that ends with one left
    # judges nothing: the record is marked failed and nothing is started.
    record = statefiles.changing_record("old", RUNNING, TARGET, "2026-12-20T03:00:00Z")
    statefiles.write_changing(host.durable(), paths.FILES, record | {"stage": "change"})
    host.place(paths.PROGRESS, "".join(f"{x}\n" for x in GOOD[:4]).encode(), fresh=True)
    host.docker.down["web"] = host.docker.running.pop("web")
    host.docker.running.pop("scheduler")
    host.docker.exited.add("scheduler")
    host.docker.one_offs = ["e" * 64]
    if ends is not None:
        host.docker.ends["wait"] = ends
    host.docker.done = []
    status = started(host, "--now")[0]
    done = host.docker.done
    assert done[: done.index("wait") + 1][-2:] == ["one-offs", "wait"]
    if ends is None:
        assert status == 0
        assert done.index("wait") < done.index("compose up all")
        assert said(host, "undo")
    else:
        assert status == 1
        assert "waiting for the project's one-off containers" in ended(host)["message"]
        assert read(host, paths.FILES.changing)["failed"] is True
        assert "compose up all" not in done and "host half" not in done


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda d: d.versions.update({OWN: "1.61.0"}), "whose verified record names"),
        (lambda d: d.versions.update({OWN: "nonsense"}), "gave no version"),
    ],
)
def test_record_running_records_only_the_release_the_image_is(host, change, why):
    change(host.docker)
    assert started(host, "--record-running")[0] == 1
    assert why in ended(host)["message"]
    assert read(host, paths.FILES.state) == STATE


def test_record_running_refuses_an_image_nobody_signed(host):
    del host.cosign.signed[OWN]
    host.docker.versions[OWN] = "1.60.0"
    status, out, _ = started(host, "--record-running")
    assert status == 1 and "is not verified as signed" in out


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


ZIPAPP = b"PK the target's updater"


def names_its_updater(host, carried=True):
    """1.61.0 published again, its record naming its updater (#3582), which
    its image holds unless not ``carried``; return the list of what each
    copy of it out of the image wrote."""
    updater = {
        "path": str(paths.IMAGE_UPDATER),
        "sha256": hashlib.sha256(ZIPAPP).hexdigest(),
        "release": TARGET.tag,
        "handoffs": [1],
    }
    release_of(host, "1.61.0", NEXT, updater=updater)
    if carried:
        host.docker.registry[NEXT].files = SCRIPTS | {updater["path"]: ZIPAPP}
    copied, taken = host.docker.copied, []

    def copy(words):
        """The fake's copy, noting the updater's."""
        ended = copied(words)
        if words[2] == str(docker.UPDATER):
            taken.append(host.read(docker.UPDATER))
        return ended

    host.docker.copied = copy
    return taken


# An updater older than the target's (#3584): the one that runs here.
OLDER = "1.50.0"
INSTALLED = selfupdate.installed_path("stewardship")


def self_tests(host):
    """The host's Python answering the new updater's self-test as the
    target's updater would."""
    line = {"self_test": 1, "release": TARGET.tag, "handoffs": [1]}
    output = (json.dumps(line | {"cosign_pinned": True}) + "\n").encode()
    host.programs[str(paths.PYTHON)] = lambda argv, call: ending(
        Outcome(0, output), call
    )


@pytest.mark.parametrize("arguments", [("--now",), ("--timer",), ("--resume",)])
def test_every_run_to_a_newer_updaters_release_hands_over_before_anything_stops(
    host, arguments
):
    # #3584: the target's updater comes out of its image, is tried (a call
    # Stewardship's check lets by) and swapped in, and the run handed to it.
    # Also where the last checks alone would do: named by its tag, the new
    # updater then runs the upgrade whole (#3664).
    if arguments == ("--resume",):
        failed_once(host, ONLY_CHECKS)
    taken = names_its_updater(host)
    host.plant(INSTALLED, b"PK the running updater", mode=0o755)
    self_tests(host)
    host.wall.now = datetime.datetime.fromisoformat(
        "2027-01-15T04:00-05:00"
    ).timestamp()
    with pytest.raises(Execed):
        started(host, *arguments, running=OLDER)
    assert taken == [ZIPAPP] and host.read(INSTALLED) == ZIPAPP
    changing = {"compose stop", "compose up", "host half", "host checks"}
    assert not changing & set(host.docker.done)
    found = read(host, paths.FILES.handoff)
    assert found["options"]["arguments"] == list(arguments)
    assert found["target"]["release"] == TARGET.tag


@pytest.mark.parametrize("arguments", [("--now",), ("--timer",)])
def test_a_run_whose_updater_is_as_new_takes_no_updater_out(host, arguments):
    # #3584: copy-out only for an update of itself.
    taken = names_its_updater(host)
    host.wall.now = datetime.datetime.fromisoformat(
        "2027-01-15T04:00-05:00"
    ).timestamp()
    assert started(host, *arguments)[0] == 0
    assert ended(host)["outcome"] == "done" and taken == []


@pytest.mark.parametrize("resumed", [False, True])
def test_an_image_without_the_updater_its_record_names_stops_nothing(host, resumed):
    kept = failed_once(host) if resumed else None
    taken = names_its_updater(host, carried=False)
    host.plant(INSTALLED, b"PK the running updater", mode=0o755)
    status, out, _ = started(host, "--resume" if resumed else "--now", running=OLDER)
    assert (status, ended(host)["outcome"]) == (1, "refused")
    assert f"does not carry its updater at {paths.IMAGE_UPDATER}" in out
    assert taken == [None]
    assert not {"compose stop", "host half"} & set(host.docker.done)
    assert read(host, paths.FILES.changing) == kept


# ``--install-self`` (HT-R-052, #3584): a copy taken out of a verified
# image, run by hand.
COPY = "/root/parishkit-stewardship-update"
SERVICE = "parishkit-stewardship-update.service"


@pytest.mark.parametrize("named", [True, False])
def test_install_self_installs_the_copy_its_own_release_names(host, named):
    copy = b"PK the copy taken out"
    sha256 = hashlib.sha256(copy if named else b"PK another").hexdigest()
    updater = {"path": str(paths.IMAGE_UPDATER), "sha256": sha256}
    updater |= {"release": TARGET.tag, "handoffs": [1]}
    release_of(host, "1.61.0", NEXT, updater=updater)
    host.plant(Path(COPY), copy, mode=0o755)
    # P-12's updater, which state.json does not name: its own stamp says
    # it is older than the copy (#3584).
    running = stamped_zipapp("1.60.0")
    host.plant(INSTALLED, running, mode=0o755)
    host.fs_unlink(selfupdate.UNIT_DIR / SERVICE)
    before = read(host, paths.FILES.state)
    status, out, _ = started(host, "--install-self", running="1.61.0", tool=COPY)
    if not named:
        assert status == 1 and "is not the one stewardship-v1.61.0's" in out
        assert host.read(INSTALLED) == running
        assert read(host, paths.FILES.state) == before
        assert host.read(selfupdate.UNIT_DIR / SERVICE) is None
        return
    assert status == 0, out
    assert host.read(INSTALLED) == copy
    own = {"release": TARGET.tag, "sha256": sha256}
    assert read(host, paths.FILES.state) == before | {"updater": own}
    unit = host.read(selfupdate.UNIT_DIR / SERVICE).decode()
    assert unit == update.UNITS[SERVICE]
    # Nothing of the site: no Docker call but systemd's reload.
    assert host.docker.done == ["daemon-reload"]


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


def test_the_timer_undoes_its_change_cut_short_outside_its_window(host):
    # #3574 and #3577: stopped at night with only services stopped (a
    # reboot, say), the timer's run leaves the site down. The next firing
    # starts all of it again, window or not, and installs nothing; GitHub
    # is asked nothing. The turn is used, so the next night tries again.
    night = datetime.datetime.fromisoformat("2027-01-15T04:00-05:00")
    host.wall.now = night.timestamp()
    host.docker.reports, host.docker.half = GOOD[:4], SIGNAL
    assert started(host, "--timer")[0] != 0
    assert ended(host)["outcome"] == "interrupted"
    assert read(host, paths.FILES.changing)["turn"] == "2027-01-15"
    host.docker.reports, host.docker.half, host.docker.done = GOOD, None, []
    asked = len(host.curl.calls)
    host.wall.now += 2 * 3600
    status, _, _ = started(host, "--timer")
    assert (status, ended(host)["outcome"]) == (0, "none")
    assert "the update window is closed" in ended(host)["message"]
    assert host.docker.done[0] == "is-active"
    assert "compose up all" in host.docker.done
    assert "host half" not in host.docker.done
    assert {host.docker.running[name] for name in SITE_UP} == {OWN}
    assert len(host.curl.calls) == asked
    assert host.read(paths.FILES.changing) is None
    found = read(host, paths.FILES.status)
    assert (found["held_for_person"], found["turn_used"]) == (False, "2027-01-15")
    host.wall.now += 22 * 3600
    assert started(host, "--timer")[0] == 0
    assert ended(host)["outcome"] == "done"


def cut_at_night(host):
    """A timer's run, in its window, stopped by a signal once the scheduler
    was and before the host half changed anything; two hours pass."""
    night = datetime.datetime.fromisoformat("2027-01-15T04:00-05:00")
    host.wall.now = night.timestamp()
    host.docker.ends["host half"] = SIGNAL
    assert started(host, "--timer")[0] != 0
    record = read(host, paths.FILES.changing)
    assert (record["stage"], record["failed"]) == ("change", False)
    # The next firing puts it right: nobody is alerted at once.
    assert read(host, paths.FILES.status)["held_for_person"] is False
    host.docker.ends.clear()
    host.docker.done = []
    host.wall.now += 2 * 3600


@pytest.mark.parametrize(
    ("trouble", "why"),
    [
        (lambda d: d.health.update(web="starting"), "web is not healthy"),
        (lambda d: d.ends.update({"compose ls": FAILED}), "failed"),
        (lambda d: d.ends.update({"compose up": FAILED}), "failed"),
    ],
    ids=["web starting", "no answer from Docker", "the scheduler does not start"],
)
def test_a_failed_try_at_undoing_is_not_the_changes_failure(host, trouble, why):
    # Review A P2-1: as just after a reboot. Every firing tries again, until
    # one can, and the site was never held for a person.
    cut_at_night(host)
    trouble(host.docker)
    for _ in range(2):
        assert started(host, "--timer")[0] == 1
        end = ended(host)
        assert end["outcome"] == "refused" and why in end["message"]
        assert end["message"].endswith(engine.TRIED_AGAIN)
        assert read(host, paths.FILES.changing)["failed"] is False
        assert read(host, paths.FILES.status)["held_for_person"] is False
        host.wall.now += 900
    host.docker.health.clear()
    host.docker.ends.clear()
    assert started(host, "--timer")[0] == 0
    assert read(host, paths.FILES.changing) is None
    assert {host.docker.running[name] for name in SITE_UP} == {OWN}


@pytest.mark.parametrize("reports", [GOOD[:6], GOOD], ids=["part", "finished"])
def test_a_change_that_began_is_marked_failed_by_the_next_firing(host, reports):
    # HT-R-046: ``undo``'s own word is the one thing that marks it.
    cut_at_night(host)
    written = "".join(f"{line}\n" for line in reports).encode()
    host.place(str(paths.PROGRESS), written, fresh=True)
    assert started(host, "--timer")[0] == 1
    assert "This run marked it so" in ended(host)["message"]
    assert read(host, paths.FILES.changing)["failed"] is True
    found = read(host, paths.FILES.status)
    assert (found["held_for_person"], found["running"]) == (True, None)


@pytest.mark.parametrize("kind", ["wait", "compose ls"])
@pytest.mark.parametrize(
    "reports",
    [GOOD[:5], GOOD[:6], (*GOOD[:5], "outcome=failed"), GOOD, "contract=1\nphase\n"],
    ids=["offline", "migrating", "failed", "finished", "damaged"],
)
def test_a_change_that_began_is_marked_before_docker_is_asked(host, reports, kind):
    # Review C P2-1: whatever Docker would do, the file says it. Else a
    # container that never ends, or no answer, left the record unmarked,
    # each firing held the locks for the wait's hour, and the recovery tools
    # refused the record.
    cut_at_night(host)
    lines = reports if isinstance(reports, str) else "\n".join(reports) + "\n"
    host.place(str(paths.PROGRESS), lines.encode(), fresh=True)
    host.docker.one_offs, host.docker.ends[kind] = ["e" * 64], FAILED
    assert started(host, "--timer")[0] == 1
    assert "This run marked it so" in ended(host)["message"]
    assert read(host, paths.FILES.changing)["failed"] is True
    # What Docker is asked then is for the notice alone (#3590).
    assert host.docker.done[0] == "is-active"
    assert set(host.docker.done) == {"is-active", "ps", "tell inside"}
    # One may still be working, so a person is told to look.
    notes = said(host, "note")
    assert any("no one-off container of the project" in text for text in notes)
    found = read(host, paths.FILES.status)
    assert (found["held_for_person"], found["running"]) == (True, None)


@pytest.mark.parametrize("unit", ["inactive", "failed", "activating"])
def test_the_timer_never_starts_a_docker_a_person_stopped(host, unit):
    # Review A P3-3: Docker's socket starts it for whoever asks it anything,
    # so systemd alone is asked, and the change is left for a later firing.
    cut_at_night(host)
    host.docker.unit = unit
    assert started(host, "--timer")[0] == 1
    # Asked again before a notice, which would start it too (#3590).
    assert set(host.docker.done) == {"is-active"}
    assert f"docker.service is {unit}" in ended(host)["message"]
    assert read(host, paths.FILES.changing)["failed"] is False
    host.docker.unit = "active"
    assert started(host, "--timer")[0] == 0
    assert read(host, paths.FILES.changing) is None


def test_a_timer_run_in_its_turn_never_starts_docker_either(host):
    night = datetime.datetime.fromisoformat("2027-01-15T04:00-05:00")
    host.wall.now, host.docker.unit = night.timestamp(), "inactive"
    assert started(host, "--timer")[0] == 1
    assert host.docker.done == ["is-active"] and host.curl.calls == []
    end = ended(host)
    assert (end["outcome"], end["step"]) == ("refused", "running_release")
    assert "docker.service is inactive" in end["message"]
    # The turn is unused: it goes on once Docker runs.
    host.docker.unit = "active"
    host.wall.now += 900
    assert started(host, "--timer")[0] == 0
    assert ended(host)["outcome"] == "done"


def test_a_site_left_down_is_notified_once_from_the_host(host):
    # Review C P2-2: cut short with web, the worker and the scheduler
    # stopped, and nothing starts them: neither Home nor the worker's alert
    # tells anyone. A notice needs Docker, so a stopped one is not asked,
    # and none is asked for (HT-R-046): the first failed try tells.
    cut_at_night(host)
    host.place(str(paths.PROGRESS), "\n".join(GOOD[:4] + ("",)).encode(), fresh=True)
    host.docker.ends["compose up all"] = FAILED
    host.docker.unit = "inactive"
    assert started(host, "--timer")[0] == 1
    assert host.docker.done == ["is-active"] and host.docker.notices == []
    assert "notified" not in read(host, paths.FILES.status)
    assert said(host, "notify") == []
    host.docker.unit = "active"
    for _ in range(4):
        host.wall.now += 900
        assert started(host, "--timer")[0] == 1
    (notice,) = host.docker.notices
    run = read(host, paths.FILES.changing)["run"]
    assert (notice[0]["run"], notice[0]["outcome"]) == (run, "interrupted")
    assert said(host, "notify") == []
    found = read(host, paths.FILES.status)
    assert found["notified"] == {"cause": "undo", "release": TARGET.tag}


def test_a_cut_short_change_is_told_once_while_the_updater_cannot_make_ready(
    host, monkeypatch
):
    # *Proposed, #3623* (HT-R-031): the scheduler stays stopped, since the
    # run ends before it can undo the change, so the host tells, once.
    cut_at_night(host)

    def begin(releases, run):
        releases.run = run
        raise published.Refused("cosign could not be downloaded")

    monkeypatch.setattr(published.Releases, "begin", begin)
    for _ in range(3):
        assert started(host, "--timer")[0] == 1
        host.wall.now += 900
    assert "scheduler" not in host.docker.running
    (notice,) = host.docker.notices
    run = read(host, paths.FILES.changing)["run"]
    assert (notice[0]["run"], notice[0]["outcome"]) == (run, "interrupted")
    # The message says that a change is still to be undone, not only that
    # the tools failed.
    assert "which this run could not undo" in notice[0]["cause"]
    assert "cosign could not be downloaded" in notice[0]["cause"]
    told = {"cause": "undo", "release": TARGET.tag}
    assert read(host, paths.FILES.status)["notified"] == told


def test_no_notice_is_asked_for_when_neither_docker_nor_the_tools_are_ready(
    host, monkeypatch
):
    # *Proposed, #3623* (HT-R-046): Docker stopped, so nothing is asked of
    # it, and nothing at ``crit`` promises a message that never comes.
    cut_at_night(host)

    def begin(releases, run):
        releases.run = run
        raise published.Refused("cosign could not be downloaded")

    monkeypatch.setattr(published.Releases, "begin", begin)
    host.docker.unit = "inactive"
    assert started(host, "--timer")[0] == 1
    assert "cosign could not be downloaded" in ended(host)["message"]
    assert set(host.docker.done) == {"is-active"} and host.docker.notices == []
    assert "notified" not in read(host, paths.FILES.status)
    assert said(host, "notify") == []


def test_a_scheduler_a_person_stopped_stays_stopped_after_a_run_cut_short(host):
    # Review A P3-3: the record says the barrier found none to stop.
    host.docker.stop([])
    cut_at_night(host)
    assert read(host, paths.FILES.changing) is not None
    assert started(host, "--timer")[0] == 0
    assert read(host, paths.FILES.changing) is None
    assert "scheduler" not in host.docker.running


def test_a_scheduler_that_runs_again_is_not_stopped_at_every_firing(host):
    # Review C P3-2: something else keeps the change from being undone.
    cut_at_night(host)
    host.docker.running["scheduler"] = OWN  # still stopping
    host.docker.health["mail-dispatch"] = "unhealthy"
    for _ in range(4):
        assert started(host, "--timer")[0] == 1
        host.wall.now += 900
    assert host.docker.done.count("compose stop") == 1
    host.docker.health.clear()
    assert started(host, "--timer")[0] == 0
    assert host.docker.done.count("compose stop") == 1
    assert host.docker.running["scheduler"] == OWN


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


def advice(tag):
    """The log's line while the failed release ``tag`` is still published:
    its command ends the line, with no full stop to copy with it."""
    return (
        f"{tag} is not installed by itself on this server and nothing newer "
        "than it is published. "
        "To try it again once the cause is gone: "
        f"sudo parishkit-stewardship-update --now --to {tag}"
    )


def test_a_release_that_failed_here_is_tried_again_only_by_its_name(host):
    mark = {"release": TARGET.tag, "time": "x", "step": "x", "outcome": "x"}
    statefiles.write_state(host.durable(), paths.FILES, STATE | {"failed": mark})
    # Nothing to do, and the person is told why (*Proposed, #3646*).
    status, out, _ = started(host, "--now")
    assert status == 0 and "already runs; nothing to do" in out
    assert advice(TARGET.tag) in out.splitlines()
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


def nightly(host, day):
    """The timer's run in the window of ``day`` of January 2027; return its
    exit status and what the status file then says."""
    night = datetime.datetime.fromisoformat(f"2027-01-{day}T04:00-05:00")
    host.wall.now = night.timestamp()
    return started(host, "--timer")[0], read(host, paths.FILES.status)


def told(host, site):
    """What the portal makes of the status file in the day after the last
    run: the alerts it sends, and the troubles it reads, Home's line first."""
    site.path.write_bytes(host.read(paths.FILES.status))
    site.now = datetime.datetime.fromtimestamp(host.wall.now, datetime.UTC)
    alerts = [notice[:2] for notice in site.work(DAY)]
    found = update_status.read(site.now, site.path)
    return alerts, [trouble.kind for trouble in found.troubles]


def test_a_failed_release_is_told_once_while_nothing_newer_is_published(
    host, tmp_path, monkeypatch
):
    # HT-R-032 (*Proposed, #3642, #3646*): for longer than the portal allows
    # with no check that worked (three days).
    monkeypatch.setattr(update_status, "VERSION", "1.60.0")
    site = watched(tmp_path / "update-status.json", monkeypatch)
    host.wall.now = datetime.datetime.fromisoformat(
        "2027-01-10T04:00-05:00"
    ).timestamp()
    failed_once(host)
    assert told(host, site) == ([(UPDATE_FAILED, "opened")], ["held", "failed"])
    # A person goes back, by the runbook's steps.
    rolled_back(host)
    assert started(host, "--record-running")[0] == 0
    mark = read(host, paths.FILES.state)["failed"]
    host.docker.done = []
    for day in range(11, 17):
        code, found = nightly(host, day)
        assert (code, ended(host)["outcome"]) == (0, "none")
        assert ended(host)["message"] == f"{RUNNING.tag} already runs; nothing to do."
        logged = [each["message"] for each in events(host)]
        assert logged.count(advice(TARGET.tag)) == day - 10, logged[-8:]
        time = f"2027-01-{day}T09:00:00Z"
        worked = {"time": time, "turn": f"2027-01-{day}"}
        assert found["last_check"] == {"time": time, "result": "none"}
        assert found["last_successful_check"] == worked
        assert found["failed"] == mark and "notified" not in found
        assert told(host, site) == ([], ["failed"])
    assert "compose stop" not in host.docker.done
    # GitHub stops answering: refused, no successful check, and told.
    url = published.releases.list_url(1)
    host.curl.defaults[url] = scripted(22, said=b"curl: (22)\n", code=b"503")
    again, silent = (UPDATE_FAILED, "repeated"), UPDATE_CHECKS_STOPPED
    for day, alerts in (
        (17, [again]),
        (18, [again]),
        (19, [again, (silent, "escalated")]),
        (20, [again, (silent, "repeated")]),
    ):
        code, found = nightly(host, day)
        assert (code, found["last_successful_check"]) == (1, worked)
        assert found["notified"] == {"cause": "resolve: failed", "release": None}
        assert told(host, site)[0] == alerts
    # It answers again: that refusal is over, the failure not told anew.
    listed(host, listing(entry("1.61.0"), entry("1.60.0")))
    code, found = nightly(host, 21)
    assert code == 0 and "notified" not in found
    assert told(host, site) == ([(silent, "resolved")], ["failed"])
    # A newer release is chosen as before.
    three(host)
    nightly(host, 22)
    assert ended(host)["to"] == "stewardship-v1.63.0"


def test_with_installing_off_the_file_names_the_release_that_waits(host):
    # P-21, #3214: by the real resolution, each night's look anew.
    fields = {"format": 1, "check": True, "install": False, "cadence": "daily"}
    fields |= {"deferral_days": 2, "campaign_hold": False}
    zone = {"time_zone": "America/New_York"}
    fields["window"] = {"start": "02:00", "end": "05:00"} | zone
    place = update.POLICY.path
    host.plant_dir(place.parent)
    host.plant(place, json.dumps(fields).encode(), mode=0o644)
    three(host)
    newest = {"release": "stewardship-v1.63.0", "not_before": None}
    code, found = nightly(host, 11)
    assert (code, found["available"]) == (
        75,
        newest | {"found": "2027-01-11T09:00:00Z"},
    )
    assert "compose stop" not in host.docker.done
    # 1.63.0 and 1.62.0 withdrawn.
    gone = [entry(version, prerelease=True) for version in ("1.63.0", "1.62.0")]
    listed(host, listing(*gone, entry("1.61.0"), entry("1.60.0")))
    found = nightly(host, 12)[1]["available"]
    assert found == {
        "release": TARGET.tag,
        "found": "2027-01-12T09:00:00Z",
        "not_before": None,
    }
    # GitHub gives no answer: what was found stays.
    good = host.curl.defaults[published.releases.list_url(1)]
    unreadable(host)
    assert nightly(host, 13)[1]["available"] == found
    # Now it waits for a person (P-16): it cannot be installed.
    host.curl.defaults[published.releases.list_url(1)] = good
    waiting(host)
    assert nightly(host, 14)[1]["available"] is None
    # A new one, a day old: named with when it may be installed.
    young = entry("1.62.0") | {"published_at": "2027-01-14T12:00:00Z"}
    listed(host, listing(young, entry("1.60.0")))
    assert nightly(host, 15)[1]["available"] == {
        "release": "stewardship-v1.62.0",
        "found": "2027-01-15T09:00:00Z",
        "not_before": "2027-01-16T12:00:00Z",
    }


@pytest.mark.parametrize("arguments", [("--timer",), ("--now",)])
def test_a_release_older_than_the_failed_one_is_not_installed(host, arguments):
    # HT-R-032: 1.61.0 is newer than the running one, but only its name, as
    # the failed one's, installs it.
    three(host)
    listed(host, listing(*map(entry, ("1.62.0", "1.61.0", "1.60.0"))))
    mark = {"release": "stewardship-v1.62.0", "time": "2027-01-10T08:00:00Z"}
    mark |= {"step": "change", "outcome": "rolled back"}
    statefiles.write_state(host.durable(), paths.FILES, STATE | {"failed": mark})
    night = datetime.datetime.fromisoformat("2027-01-11T04:00-05:00")
    host.wall.now = night.timestamp()
    status, out, _ = started(host, *arguments)
    assert status == 0
    logged = [each["message"] for each in events(host)]
    assert logged.count(advice("stewardship-v1.62.0")) == 1
    assert "compose stop" not in host.docker.done
    assert read(host, paths.FILES.state)["release"] == RUNNING.tag
    assert started(host, "--now", "--to", TARGET.tag)[0] == 0
    assert read(host, paths.FILES.state)["release"] == TARGET.tag


@pytest.mark.parametrize("between", [("1.61.0",), ()])
def test_a_failed_release_since_withdrawn_is_named_without_a_command(host, between):
    # HT-R-032, P-5: withdrawn, it is refused by its name too, so the log
    # gives no command for it, with or without a release between.
    withdrawn = entry("1.62.0", prerelease=True)
    listed(host, listing(withdrawn, *map(entry, (*between, "1.60.0"))))
    tag = "stewardship-v1.62.0"
    mark = {"release": tag, "time": "x", "step": "x", "outcome": "x"}
    statefiles.write_state(host.durable(), paths.FILES, STATE | {"failed": mark})
    status, out, _ = started(host, "--now")
    assert status == 0 and "already runs; nothing to do" in out
    assert (
        f"{tag} is not installed by itself on this server and nothing newer "
        "than it is published. "
        "It is no longer published itself, so it cannot be tried again."
    ) in out.splitlines()
    assert "--to" not in out and "compose stop" not in host.docker.done
    status, out, _ = started(host, "--now", "--to", tag)
    assert status == 1 and "is no published Stewardship release newer" in out


def test_a_failed_release_older_than_the_running_one_changes_nothing(host):
    # HT-R-032: the mark stays once a newer release runs, and is settled.
    mark = {"release": "stewardship-v1.59.0", "time": "x", "step": "x", "outcome": "x"}
    statefiles.write_state(host.durable(), paths.FILES, STATE | {"failed": mark})
    listed(host, listing(*map(entry, ("1.60.0", "1.59.0"))))
    status, out, _ = started(host, "--now")
    assert status == 0 and "already runs; nothing to do" in out
    assert "not installed by itself" not in out
    listed(host, listing(*map(entry, ("1.61.0", "1.60.0", "1.59.0"))))
    status, out, _ = started(host, "--now")
    assert status == 0 and "not installed by itself" not in out
    state = read(host, paths.FILES.state)
    assert (state["release"], state["failed"]) == (TARGET.tag, mark)


def test_a_failed_change_still_held_is_refused_as_before(host):
    # HT-R-046, not HT-R-032: a person must act, so no "nothing to do".
    failed_once(host)
    code, found = nightly(host, 11)
    assert (code, ended(host)["outcome"]) == (1, "refused")
    assert "is marked failed: the site is held" in ended(host)["message"]
    assert found["held_for_person"] and found["notified"]["cause"] == "held"


def waiting(host):
    """1.61.0 waits for a person."""
    waits = {"id": "postgres-19", "guide": "docs/guides/upgrade.md#postgres-19"}
    upgrade = {"min_from_version": "1.0.0", "manual_prerequisites": [waits]}
    release_of(host, "1.61.0", NEXT, upgrade=upgrade)


def behind(host):
    """1.62.0 and 1.63.0 wait behind 1.61.0, which waits for a person."""
    three(host)
    waiting(host)


def too_new(host):
    """1.61.0 does not install over 1.60.0."""
    upgrade = {"min_from_version": "1.60.5", "manual_prerequisites": []}
    release_of(host, "1.61.0", NEXT, upgrade=upgrade)


def unverified(host):
    """1.61.0's record is signed by another release's workflow."""
    who = release.SIGNED_BY.identity("1.60.0")
    publish(host, "1.61.0", data=recorded("1.61.0", NEXT), signed_by=who)


def unreadable(host):
    """GitHub's list is not one."""
    listed(host, b"<html>")


@pytest.mark.parametrize(
    ("made", "tag", "words", "counts"),
    [
        (waiting, None, "manual prerequisites", True),
        (waiting, TARGET.tag, "manual prerequisites", True),
        (behind, "stewardship-v1.62.0", f"{TARGET.tag} cannot be installed", True),
        (too_new, None, "1.60.5", True),
        (too_new, TARGET.tag, "1.60.5", True),
        (unverified, None, "is not verified as signed", False),
        (unreadable, None, "list of releases cannot be used", False),
        (three, "stewardship-v1.99.0", "is no published Stewardship release", False),
    ],
)
def test_a_refused_resolution_counts_as_a_check_only_if_it_worked(
    host, made, tag, words, counts
):
    # HT-R-031 (*Proposed, #3642*).
    made(host)
    assert started(host, "--now", *(("--to", tag) if tag else ()))[0] == 1
    end = ended(host)
    assert (end["outcome"], end["step"]) == ("refused", "resolve")
    assert words in end["message"]
    found = read(host, paths.FILES.status)["last_successful_check"]
    assert (found is not None) is counts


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
    # Going back (P-7), which never migrates: what a person's rollback gives.
    assert docker.CALLS["host back"][2:] == (*names[:-1], "0", "rollback")
    assert '\n    0rollback) step "Rolling ' in TEXT
    # Its last checks alone, which it makes for the updater only (#3664).
    assert docker.CALLS["host checks"][2:] == (*names, "check")
    refused = '= check ]; then\n    [ -n "${PARISHKIT_UPDATE_RUN_ID-}" ] ||'
    assert refused in TEXT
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
    # #3664: a sha256, only compared.
    written.remove(f"{change.WHOLE}=$files")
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
    "query_limit": 95,
    "check_limit": 5,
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
    # #4023: a person brings back a site that is down; never under the updater.
    "offline_copy_wait": "only a person's run without the internet",
    "verify_limit": "the same, or going back, which makes no migration (below)",
    "back_copy_limit": "part of copy_window, which is counted",
}
# Going back without its copy (#4116) meets these besides: the backup found and
# read, and an upload found and stopped, twice. It makes no migration.
BACK_ONLY = {"query_limit": 5, "verify_limit": 1}
UPGRADE_ONLY = ("the migration", "the report email conversion")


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
# cover it. The source check asks 8 running services and 15 with a profile,
# the script's own 48 minutes: as long as 19 at a one-shot's 120 s.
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
    ("limited", 30, "asking for $page"): (1, 6),
    ("limited", 120, "removing the containers of services that no longer run"): (1, 1),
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
    ("limit", 120, "oneoff"): (1, 19),
}
USERS = "the users upgrade, which runs only given STEWARDSHIP_USERS_*, never here"
EXCUSED_LITERALS = {
    ("limited", 900, "building $derived"): "fake-clock images: local runs only",
    ("oneoff", 1800, "the migration to the users upgrade's base"): USERS,
    ("oneoff", 600, "the users upgrade preview"): USERS,
    ("oneoff", 900, "the users upgrade"): USERS,
    ("limit", 60, "oneoff"): "a running service's source check, in the 19",
}
LITERAL = re.compile(
    r'\b(limited|layout_limited|oneoff|hba_sql) (\d+) "([^"]*)"'
    # A bare timeout is GNU's, called through "$timeout_cmd" (#3563).
    r'|"\$timeout_cmd" (--kill-after=\d+) (\d+) '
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
    # or the source check's own (in its 19).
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
    assert whole == 59900
    more = sum((own[name] + grace) * times for name, times in BACK_ONLY.items())
    less = sum(s + kill["oneoff"] for _, s, what in LITERALS if what in UPGRADE_ONLY)
    # Its first wait for the copy lock is within copy_window; two more may follow.
    assert more + 2 * own["offline_copy_wait"] <= less
    assert own["back_copy_limit"] < own["copy_window"]
    # The limit is that sum rounded up to whole hours: only a script that
    # hangs reaches it.
    hours = math.ceil(whole / 3600)
    assert (hours, docker.HOST_HALF_LIMIT) == (17, hours * 3600)
    # HT-R-047: at least an hour, and more than its longest clean-up, a
    # start, that of a service that kept restarting and what it asks around them.
    assert docker.HOST_HALF_GRACE >= 3600 > own["up_limit"] + 6 * own["query_limit"]
    # The engine fails a hook that overran: what comes after it has time.
    rest = change.LIMITS["change"] - docker.HOST_HALF_LIMIT - docker.HOST_HALF_GRACE
    # Two waits for the one-off containers, a start of all or of the new
    # scheduler, and the questions around them (#3577): the Compose file,
    # and the site seen serving (``test_before.SERVED``).
    waits = 2 * (docker.ONE_OFF_WAIT + docker.QUERY)
    starts = docker.LIMITS["start all"] + docker.LIMITS["start new"]
    assert rest >= waits + starts + (1 + len(SERVED)) * docker.QUERY
    # Its last checks alone (#3664): every question, source check and try of
    # the whole counted above, and its files read.
    parts = own["query_limit"] * 63 + own["check_limit"] + 4 * own["progress_limit"]
    parts += grace * 68 + (120 + kill["oneoff"]) * 19 + (30 + grace) * 6
    assert parts <= docker.HOST_CHECKS_LIMIT < docker.HOST_HALF_LIMIT
    # The hook's own limit has time for them and for all around them: the
    # wait for one-offs, the scheduler's start, the target's upgrade check
    # and the questions.
    rest = change.LIMITS["recheck"] - docker.HOST_CHECKS_LIMIT - docker.HOST_HALF_GRACE
    around = docker.ONE_OFF_WAIT + docker.LIMITS["start new"]
    around += docker.LIMITS["render"] + docker.LIMITS["query"]
    assert rest >= around + (12 + len(SERVED)) * docker.QUERY
    # Going back (P-7): the host half again, two waits and the old release's
    # scheduler, with the questions around them.
    rest = change.LIMITS["rollback"] - docker.HOST_HALF_LIMIT
    rest -= docker.HOST_HALF_GRACE + waits
    around = docker.LIMITS["start new"] + (2 + len(SERVED)) * docker.QUERY
    assert rest >= around
    # The next run's undo: a wait, a start of all, and its questions.
    undo = docker.ONE_OFF_WAIT + docker.LIMITS["start all"] + 3 * docker.QUERY
    assert change.LIMITS["undo"] >= undo
