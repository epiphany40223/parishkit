"""The server's own notice of an update that left the site in trouble
(#3590; HT-R-026), over a fake Docker (tier L).

Whole runs of the updater's ``main``, as ``test_change`` has them, the
image's ``update-notice`` a fake that keeps the runs it told of: who is
told, when, of which run, from which image, what later runs do, and what
the log says of each answer. That the real command answers so, and that
the real Docker takes these calls, is not shown here.
"""

import dataclasses
import datetime
import hashlib
import io
import json
import secrets

import pytest
from hosttools.fakeprogram import Outcome

from parishkit.hosttools import output, selfupdate, statefiles
from parishkit.hosttools.hooks import HOOKS, Notice
from parishkit.stewardship import cli, update_notice
from parishkit.stewardship.host import docker, notice, paths, published
from parishkit.stewardship.jobs.update_notice_models import AGAIN_AFTER, AGAIN_WITHIN

from .fakedocker import APP, GOOD, NOTICE_LOG, SERVICES
from .test_before import NEXT, OWN, RUNNING, TARGET, context
from .test_change import (
    SIGNAL,
    cut_at_night,
    ended,
    events,
    failed_once,
    read,
    rolled_back,
    said,
    started,
)
from .test_change import host as host  # noqa: PLC0414 - the shared fixture

NO_SUCH_COMMAND = Outcome(
    2, b"usage: pk-stewardship [-h]\npk-stewardship: error: invalid command; choose x\n"
)
# The host half's reports of a failure before and after a migration began.
BEFORE, PARTWAY = (*GOOD[:5], "outcome=failed"), (*GOOD[:6], "outcome=failed")
OFFLINE = ("web", "worker", "mail-dispatch", "scheduler")


@pytest.fixture
def down(host):
    """A host half that fails with the whole site down: with ``web``, it
    stopped every other service, so mail-dispatch's address is free."""
    real = host.docker.host_half

    def host_half(argv, call):
        """Stop the background services as well."""
        ends = real(argv, call)
        for service in ("worker", "mail-dispatch"):
            if "web" not in host.docker.running:
                host.docker.running.pop(service, None)
        return ends

    host.docker.host_half = host_half
    host.docker.reports = PARTWAY
    return host


def fire(host, times, minutes=15):
    """``times`` firings of the timer, each ``minutes`` after the last run."""
    for _ in range(times):
        host.wall.now += minutes * 60
        started(host, "--timer")


def crit(host):
    """The messages logged at the journal's ``crit``."""
    return [each["message"] for each in events(host) if each.get("priority") == "crit"]


def tries(host):
    """How often the command was started."""
    return sum(kind in ("tell", "tell inside") for kind in host.docker.done)


def facts(host):
    """The facts of each notice asked for."""
    return [given for given, _, _ in host.docker.notices]


def test_a_failed_update_that_left_the_site_down_is_told_at_once(down):
    assert started(down, "--now")[0] == 2
    ((given, image, service),) = down.docker.notices
    run = read(down, paths.FILES.changing)["run"]
    assert given == {
        "run": run,
        "outcome": "failed",
        "running": RUNNING.tag,
        "target": TARGET.tag,
        "cause": ended(down)["message"],
        "site_down": True,
    }
    # A migration had started: the target's image. No Slack is set up here.
    assert image == NEXT and service == {"image": NEXT, "pull_policy": "never"}
    assert notice.NO_SLACK in said(down, "note") and crit(down) == []
    # What the command itself would refuse is none of this.
    update_notice.read_facts(stream(given))
    # Its one line and its own log are kept, since --rm removes that.
    wrote = [text for text in said(down, "note") if "stewardship-v1.61.0: sent" in text]
    assert wrote and any("email_unavailable" in text for text in said(down, "note"))
    # After the status file, so that the portal finds the run's row.
    assert down.docker.limits["tell"] == (notice.LIMIT, notice.GRACE)


def stream(given):
    """Facts as the command reads them."""
    return io.BytesIO(json.dumps(given).encode())


def test_the_status_file_is_written_before_the_command_starts(down):
    seen = []
    real = down.docker.one_off_tells

    def tells(words, given):
        """Keep what the portal could read meanwhile."""
        seen.append(read(down, paths.FILES.status)["last_update"]["outcome"])
        return real(words, given)

    down.docker.one_off_tells = tells
    started(down, "--now")
    assert seen == ["failed"]


@pytest.mark.parametrize("command", ["--now", "--timer"])
def test_a_held_site_is_told_once_in_days_of_firings(down, command):
    """Whoever started the failed run: the timer's later runs name no
    target, under run IDs of their own."""
    night = datetime.datetime.fromisoformat("2027-01-15T04:00-05:00")
    down.wall.now = night.timestamp()
    assert started(down, command)[0] == 2
    down.docker.done = []
    fire(down, 3 * 96)
    assert ended(down)["outcome"] == "refused"
    assert len(facts(down)) == 1 and down.docker.done == []
    # Nor by hand, with or without a tag.
    for more in ((), ("--to", TARGET.tag)):
        assert started(down, "--now", *more)[0] == 1
    assert len(facts(down)) == 1 and down.docker.done == []


def test_one_undelivered_is_tried_hourly_at_any_firing_until_it_is_told(down):
    """The timer's runs go on outside the window, as the failed run."""
    down.docker.replies = dict.fromkeys((OWN, NEXT), "undelivered")
    started(down, "--now")
    run = read(down, paths.FILES.changing)["run"]
    # One image a run, with the whole limit: the one the database fits,
    # the other at the next firing. Then both again each later hour: a
    # firing at the hour itself is too soon for the command.
    assert tries(down) == 1
    (line,) = crit(down)
    assert line.startswith("Nobody is known to have been told: notify: ")
    assert "v1.61.0: undelivered" in line and notice.OTHER in line
    fire(down, 1)
    assert tries(down) == 2 and len(crit(down)) == 2
    assert "v1.60.0: undelivered" in crit(down)[-1]
    fire(down, 4)
    assert tries(down) == 2
    fire(down, 2)
    assert tries(down) == 4 and len(crit(down)) == 4
    assert crit(down)[-1].startswith("Nobody is known to have been told: renotify: ")
    assert down.docker.limits["tell"] == (notice.LIMIT, notice.GRACE)
    fire(down, 2 * 96)
    tried = tries(down)
    assert tried >= 2 * 30
    # The mail provider is back: told, as the run that failed, then silent.
    down.docker.replies = {}
    fire(down, 5)
    assert tries(down) == tried + 1
    fire(down, 2 * 96)
    assert tries(down) == tried + 1
    assert {given["run"] for given in facts(down)} == {run}
    assert {given["outcome"] for given in facts(down)} == {"failed"}


def test_one_that_may_have_arrived_is_tried_for_a_day_and_never_by_two_images(down):
    down.docker.replies = dict.fromkeys((OWN, NEXT), "unconfirmed")
    started(down, "--now")
    assert tries(down) == 1 and len(crit(down)) == 1
    fire(down, 3 * 96)
    tried = tries(down)
    assert 18 <= tried <= 21 and len(crit(down)) == tried
    fire(down, 96)
    assert tries(down) == tried


def test_one_refused_by_both_images_is_not_tried_again(down):
    down.docker.replies = dict.fromkeys((OWN, NEXT), "refused")
    started(down, "--now")
    fire(down, 96)
    assert tries(down) == 2 and len(crit(down)) == 2


@pytest.mark.parametrize(
    ("reports", "first", "other"), [(BEFORE, OWN, NEXT), (PARTWAY, NEXT, OWN)]
)
@pytest.mark.parametrize(
    "answer",
    ["undelivered", "refused", NO_SUCH_COMMAND, Outcome(125, b"No such image\n")],
    ids=["undelivered", "refused", "too old", "cannot start"],
)
def test_the_release_the_database_fits_is_asked_first_then_the_other(
    down, reports, first, other, answer
):
    """The replaced one's until a migration may have started; the other at
    the next run, with the whole limit."""
    down.docker.reports, down.docker.replies = reports, {first: answer}
    # Before a migration it would go back by itself (P-7), if that worked.
    down.docker.back = None
    started(down, "--now")
    assert [image for _, image, _ in down.docker.notices] == [first]
    (line,) = crit(down)
    assert line.endswith(f"; {notice.OTHER}.")
    fire(down, 1)
    assert [image for _, image, _ in down.docker.notices] == [first, other]
    assert len(crit(down)) == 1 and down.docker.told
    fire(down, 8)
    assert tries(down) == 2


def test_releases_too_old_to_have_the_command_are_said_plainly_once(down):
    down.docker.replies = dict.fromkeys((OWN, NEXT), NO_SUCH_COMMAND)
    assert started(down, "--now")[0] == 2
    record = read(down, paths.FILES.changing)
    fire(down, 8)
    assert tries(down) == 2 and len(crit(down)) == 2
    assert all(line.count("too old to have the command") == 1 for line in crit(down))
    assert read(down, paths.FILES.changing) == record


def test_the_other_image_gets_the_whole_limit_at_the_next_run(down):
    """The command needs most of it, so a second call in the same run
    would be cut short, maybe after it sent."""
    down.docker.replies = {NEXT: Outcome(timed_out=True, elapsed=270.0)}
    started(down, "--now")
    assert tries(down) == 1 and "v1.61.0: no answer (" in crit(down)[0]
    fire(down, 1)
    assert [image for _, image, _ in down.docker.notices] == [NEXT, OWN]
    assert down.docker.limits["tell"] == (notice.LIMIT, notice.GRACE)


@pytest.mark.parametrize(
    ("ends", "words"),
    [
        (Outcome(timed_out=True), "no answer"),
        (Outcome(0), "no answer (it said nothing)"),
        (Outcome(0, b"undelivered: not its status.\n"), "no answer"),
        (Outcome(4, b"a program of another kind\n"), "no answer"),
        (Outcome(125, b"Cannot connect to the Docker daemon\n"), "Cannot connect"),
    ],
)
def test_only_the_commands_own_word_with_its_status_counts_as_told(down, ends, words):
    down.docker.ends["tell"] = ends
    assert started(down, "--now")[0] == 2
    assert words in crit(down)[0]
    del down.docker.ends["tell"]
    fire(down, 5)
    assert down.docker.told == {read(down, paths.FILES.changing)["run"]}


def test_told_already_by_the_portal_ends_it(down):
    down.docker.replies = dict.fromkeys((OWN, NEXT), "already told")
    started(down, "--now")
    assert tries(down) == 1 and crit(down) == []
    fire(down, 8)
    assert tries(down) == 1


def test_while_mail_dispatch_runs_the_command_runs_inside_it(host):
    """Docker gives its fixed address to no second container."""
    # ``web`` never stopped here: the site is up, though it is held.
    host.docker.reports = (*GOOD[:2], "outcome=failed")
    assert started(host, "--now")[0] == 2
    assert read(host, paths.FILES.status)["held_for_person"] is True
    ((given, image, service),) = host.docker.notices
    assert given["site_down"] is False
    assert (image, service) == (OWN, None) and notice.INSIDE in said(host, "note")


def held_with(host, change):
    """A failed run that left web running, held, after which ``change``
    is made to the fake Docker."""
    host.docker.reports = (*GOOD[:2], "outcome=failed")
    real = host.docker.host_half

    def host_half(argv, call):
        """Change the services as the test says."""
        ends = real(argv, call)
        change(host.docker)
        return ends

    host.docker.host_half = host_half


def loop(docker, service):
    """Put ``service`` in Docker's restart loop."""
    docker.running.pop(service, None)
    docker.caddy = docker.caddy and service != "caddy"
    docker.restarting.add(service)


def test_a_mail_dispatch_in_its_restart_loop_is_got_past_with_the_one_off(host):
    """What a release whose mail-dispatch does not start leaves: ``exec``
    into it is refused, while a one-off gets its address between restarts."""
    held_with(host, lambda docker: loop(docker, "mail-dispatch"))
    assert started(host, "--now")[0] == 2
    ((_, image, service),) = host.docker.notices
    assert service == {"image": image, "pull_policy": "never"}
    assert len(host.docker.told) == 1 and crit(host) == []
    assert notice.INSIDE not in said(host, "note")


@pytest.mark.parametrize("looping", [False, True], ids=["stopped", "restarting"])
@pytest.mark.parametrize("stopped", ["web", "caddy", None])
def test_the_site_is_down_only_without_web_or_caddy(host, stopped, looping):
    """One in Docker's restart loop does not run either."""

    def change(docker):
        """Leave one of them stopped, or restarting."""
        if looping and stopped:
            loop(docker, stopped)
        docker.running.pop(stopped, None)
        docker.caddy = docker.caddy and stopped != "caddy"

    held_with(host, change)
    started(host, "--now")
    assert facts(host)[0]["site_down"] is (stopped is not None)


def test_a_later_try_says_how_the_site_is_then(down):
    down.docker.replies = dict.fromkeys((OWN, NEXT), "undelivered")
    started(down, "--now")
    down.docker.running |= dict.fromkeys(OFFLINE, OWN)
    fire(down, 5)
    assert [given["site_down"] for given in facts(down)] == [True, False]


def test_slacks_credential_is_mounted_read_only_where_it_is_there(down):
    where = APP / "credentials" / "slack"
    down.plant_dir(where.parent, mode=0o700, uid=10001, gid=10001)
    down.plant_dir(where, mode=0o700, uid=10001, gid=10001)
    started(down, "--now")
    ((_, _, service),) = down.docker.notices
    assert service["volumes"] == [
        {
            "type": "bind",
            "source": str(where),
            "target": str(where),
            "read_only": True,
            "bind": {"create_host_path": False},
        }
    ]
    assert notice.NO_SLACK not in said(down, "note")


@pytest.mark.parametrize("answer", ["not/a/path", "/srv/app:/etc", ""])
def test_a_credentials_path_of_another_form_mounts_nothing(down, answer):
    down.docker.credentials = answer
    started(down, "--now")
    ((_, _, service),) = down.docker.notices
    assert "volumes" not in service
    (why,) = [text for text in said(down, "note") if notice.NO_SLACK in text]
    assert "the credentials directory is not in a form" in why


def test_nothing_of_the_failure_is_in_a_calls_arguments(down):
    """HT-R-030: the facts go by standard input, from a file of root's."""
    calls = []
    real = down.run

    def run(call):
        """Keep each call's arguments."""
        calls.append(" ".join(call.argv))
        return real(call)

    down.run = run
    started(down, "--now")
    told = [argv for argv in calls if "update-notice" in argv]
    run_id = read(down, paths.FILES.changing)["run"]
    # The run ID is in the host half's environment only.
    assert told and not any(run_id in argv or "failed" in argv for argv in told)
    for path in (paths.NOTICE_FACTS, paths.NOTICE_SERVICE, paths.FILES.notice):
        assert down.stat(path)[1] == 0o600
    assert paths.FILES.notice in paths.FILES.written


def test_a_token_in_the_cause_or_the_answer_is_scrubbed_wherever_it_goes(host):
    """#3538: ``shown`` scrubs nothing now. The engine scrubs the notice's
    message with Stewardship's own pattern, so the cause the command mails,
    the notice kept, the log, the status file and the terminal hold none;
    and its output scrubs the command's own words, said and logged."""
    token = secrets.token_urlsafe(32)
    answer = Outcome(3, f"{token} in its log\nundelivered: {token}.\n".encode())
    host.docker.replies = dict.fromkeys((OWN, NEXT), answer)
    real = host.docker.host_half

    def host_half(argv, call):
        """Finish the change, after which web is not healthy, in words
        that hold a token, which the change's failure shows."""
        ends = real(argv, call)
        host.docker.health["web"] = f"unhealthy {token}"
        return ends

    host.docker.host_half = host_half
    status, out, errors = started(host, "--now")
    assert status == 2
    ((given, _, _),) = host.docker.notices
    removed = paths.SECRETS.removed
    assert f"web is not healthy: unhealthy {removed}" in given["cause"]
    assert [text.endswith(f"undelivered: {removed}.") for text in crit(host)] == [True]
    assert any(f"It wrote: {removed} in its log" in text for text in said(host, "note"))
    kept = (paths.UPDATE_LOG, paths.FILES.status, paths.FILES.notice)
    written = [out, errors, json.dumps(given)]
    written += [host.read(each).decode() for each in kept]
    assert all(token not in each for each in written)


def test_what_the_timer_cannot_undo_is_told_at_its_first_firing_once(host):
    """Today's 20 hours of silence: services stopped, and nothing starts
    them again. The run it names is the one that was cut short, and so is
    the outcome."""
    cut_at_night(host)
    for service in OFFLINE:
        host.docker.running.pop(service, None)
    host.place(str(paths.PROGRESS), "\n".join(GOOD[:4] + ("",)).encode(), fresh=True)
    host.docker.ends["compose up all"] = Outcome(1, b"no space left on device\n")
    run = read(host, paths.FILES.changing)["run"]
    assert started(host, "--timer")[0] == 1
    (given,) = facts(host)
    assert (given["run"], given["outcome"]) == (run, "interrupted")
    assert given["site_down"] is True and given["target"] == TARGET.tag
    assert "could not undo" in given["cause"]
    assert read(host, paths.FILES.changing)["failed"] is False
    fire(host, 2 * 96)
    assert len(facts(host)) == 1
    # Undone at last: what was kept goes with the trouble.
    host.docker.ends.clear()
    host.docker.running |= dict.fromkeys(("web", "worker", "mail-dispatch"), OWN)
    fire(host, 1)
    assert host.read(paths.FILES.changing) is None
    assert host.read(paths.FILES.notice) is None and len(facts(host)) == 1


def test_one_undone_at_the_next_firing_tells_nobody(host):
    cut_at_night(host)
    host.docker.done = []
    assert started(host, "--timer")[0] == 0
    assert host.docker.notices == [] and host.read(paths.FILES.notice) is None


def test_one_cut_short_by_a_reboot_is_undone_once_docker_runs_telling_nobody(host):
    """HT-R-046: the first firing after the boot finds Docker not yet up and
    asks for no notice, so no ``crit`` promises one that never comes."""
    cut_at_night(host)
    host.docker.unit = "inactive"
    fire(host, 1)
    assert crit(host) == [] and host.read(paths.FILES.notice) is None
    assert notice.UNMARKED in said(host, "note")
    host.docker.unit = "active"
    fire(host, 1)
    assert host.read(paths.FILES.changing) is None and host.docker.notices == []


def test_a_later_run_tells_what_became_of_the_run_it_names(host):
    """Installed, then cut short while the new scheduler started: the
    record is marked failed, the site runs, and the next run tells."""
    host.docker.ends["compose up"] = SIGNAL
    started(host, "--now")
    record = read(host, paths.FILES.changing)
    assert record["failed"] is True
    host.docker.ends.clear()
    fire(host, 1)
    (given,) = facts(host)
    assert (given["run"], given["outcome"]) == (record["run"], "failed")
    assert given["site_down"] is False


def test_a_docker_that_is_stopped_is_never_started_for_a_notice(down):
    """Said once; told at the first firing that finds it running."""
    down.docker.replies = dict.fromkeys((OWN, NEXT), "undelivered")
    started(down, "--now")
    down.docker.replies, down.docker.unit, down.docker.done = {}, "inactive", []
    fire(down, 40)
    assert set(down.docker.done) == {"is-active"} and len(crit(down)) == 2
    assert notice.ASLEEP in crit(down)[-1]
    down.docker.unit = "active"
    fire(down, 1)
    assert down.docker.told == {read(down, paths.FILES.changing)["run"]}


def test_each_stop_of_docker_is_said(down):
    down.docker.replies = dict.fromkeys((OWN, NEXT), "undelivered")
    started(down, "--now")
    for _ in range(2):
        down.docker.unit = "inactive"
        fire(down, 1)
        assert notice.ASLEEP in crit(down)[-1]
        down.docker.unit = "active"
        fire(down, 5)
        assert notice.ASLEEP not in crit(down)[-1]


def test_the_day_a_maybe_is_tried_for_counts_from_the_first_try(down):
    """As the command's own row counts it: a failure while Docker stayed
    stopped for longer still gets its day."""
    real = down.docker.host_half

    def host_half(argv, call):
        """Docker is stopped once the host half has failed."""
        ends = real(argv, call)
        down.docker.unit = "inactive"
        return ends

    down.docker.host_half = host_half
    started(down, "--now")
    assert down.docker.notices == []
    down.wall.now += 30 * 3600
    down.docker.unit = "active"
    down.docker.replies = dict.fromkeys((OWN, NEXT), "unconfirmed")
    fire(down, 1)
    assert tries(down) == 1
    fire(down, 5)
    assert tries(down) == 2


def test_a_clock_put_back_does_not_hold_the_next_try(down):
    down.docker.replies = dict.fromkeys((OWN, NEXT), "undelivered")
    started(down, "--now")
    fire(down, 1)
    assert tries(down) == 2
    down.wall.now -= 3 * 3600
    fire(down, 1)
    assert tries(down) == 3


def test_a_refusal_not_of_the_command_is_no_answer_and_tried_again(down):
    """Only "invalid command" marks an image too old for it."""
    down.docker.replies = dict.fromkeys((OWN, NEXT), Outcome(2, b"docker: bad flag\n"))
    started(down, "--now")
    fire(down, 1)
    assert tries(down) == 2 and "no answer" in crit(down)[-1]
    down.docker.replies = {}
    fire(down, 5)
    assert down.docker.told == {read(down, paths.FILES.changing)["run"]}


def test_another_command_still_telling_is_not_taken_for_told(down):
    """An orphan of a killed client may yet end undelivered."""
    busy = f"already told: {notice.BUSY}.\n".encode()
    down.docker.replies = dict.fromkeys((OWN, NEXT), Outcome(4, busy))
    started(down, "--now")
    fire(down, 1)
    assert tries(down) == 2 and not read(down, paths.FILES.notice)["settled"]
    down.docker.replies = {}
    fire(down, 5)
    assert down.docker.told == {read(down, paths.FILES.changing)["run"]}


def test_a_long_cause_is_cut_to_what_the_command_takes(host):
    record = statefiles.changing_record("old", RUNNING, TARGET, "2026-12-20T03:00:00Z")
    message = chr(0x1F600) * 5000
    given = Notice("failed", message, "change", RUNNING.tag, TARGET.tag, True)
    kept = notice.owed(context(host, record), given, record)
    assert len(kept["cause"]) == notice.CAUSE_LIMIT
    names = ("run", "outcome", "running", "target", "cause")
    # The test context's run ID is not of the updater's form.
    facts = {name: kept[name] for name in names} | {"site_down": True, "run": "0" * 16}
    update_notice.read_facts(io.BytesIO(json.dumps(facts).encode()))


@pytest.mark.parametrize("command", ["--now", "--timer"])
def test_a_run_that_a_signal_ended_is_told_by_the_next_one(down, command):
    """No call can be made then; the next run's refusal has its run ID."""
    night = datetime.datetime.fromisoformat("2027-01-15T04:00-05:00")
    down.wall.now = night.timestamp()
    down.docker.reports, down.docker.half = GOOD[:6], SIGNAL
    started(down, command)
    assert ended(down)["outcome"] == "interrupted" and down.docker.notices == []
    run = read(down, paths.FILES.changing)["run"]
    fire(down, 96)
    assert [given["run"] for given in facts(down)] == [run]


def test_a_notice_cut_off_itself_is_tried_by_the_next_run(down):
    down.docker.ends["tell"] = SIGNAL
    started(down, "--now")
    assert read(down, paths.FILES.notice)["tried"] is None
    del down.docker.ends["tell"]
    fire(down, 1)
    assert down.docker.told == {read(down, paths.FILES.changing)["run"]}


def test_a_resume_that_fails_again_is_told_as_a_run_of_its_own(down):
    failed_once(down, PARTWAY)
    down.docker.reports = PARTWAY
    assert started(down, "--resume")[0] == 2
    first, second = facts(down)
    assert first["run"] == read(down, paths.FILES.changing)["run"] != second["run"]
    assert second["outcome"] == "failed"
    down.docker.done = []
    fire(down, 96)
    assert len(facts(down)) == 2 and down.docker.done == []


def test_a_good_resume_tells_nobody_more(down):
    failed_once(down, PARTWAY)
    down.docker.running |= dict.fromkeys(("worker", "mail-dispatch"), OWN)
    assert started(down, "--resume")[0] == 0
    assert len(facts(down)) == 1 and down.read(paths.FILES.notice) is None


def test_record_running_sends_no_notice_and_ends_what_was_owed(down):
    down.docker.replies = dict.fromkeys((OWN, NEXT), "undelivered")
    started(down, "--now")
    down.docker.reports, tried = GOOD, tries(down)
    down.wall.now += 2 * 3600
    # It refuses a site that does not serve, and sends nothing either.
    assert started(down, "--record-running")[0] == 1
    assert tries(down) == tried
    rolled_back(down)
    assert started(down, "--record-running")[0] == 0
    fire(down, 8)
    assert tries(down) == tried and down.read(paths.FILES.notice) is None


def test_another_change_cut_off_before_the_memory_went_is_told_too(down):
    started(down, "--now")
    rolled_back(down)
    assert started(down, "--record-running")[0] == 0
    # A person tries the same release again, and the run is stopped.
    down.docker.reports, down.docker.half = GOOD[:6], SIGNAL
    started(down, "--now", "--to", TARGET.tag)
    run = read(down, paths.FILES.changing)["run"]
    fire(down, 8)
    first, second = facts(down)
    assert second["run"] == run != first["run"]


def test_a_good_update_whose_record_stays_tells_nobody(host):
    """HT-R-019: the record of a done run that could not be removed goes
    with the next run."""
    record = statefiles.changing_record("old", RUNNING, TARGET, "2026-12-20T03:00:00Z")
    statefiles.write_changing(host.durable(), paths.FILES, record)
    given = Notice("done", "Updated.", "finish", RUNNING.tag, TARGET.tag, False)
    # No call may be made: the context has no ``run``.
    notice.tell(dataclasses.replace(context(host, record), run=None), given, "notify")
    assert host.read(paths.FILES.notice) is None


@pytest.mark.parametrize(
    "stop",
    [
        lambda docker: setattr(docker, "offsite", "f\n"),
        lambda docker: setattr(docker, "blocking", "predeploy: blocking=1\n"),
        lambda docker: setattr(docker, "reports", (*GOOD[:2], "outcome=abandoned")),
    ],
    ids=["refused", "busy", "abandoned"],
)
def test_an_update_that_left_the_site_as_it_was_is_the_portals_to_tell(host, stop):
    stop(host.docker)
    assert started(host, "--now")[0] != 0
    assert host.docker.notices == [] and crit(host) == []
    assert host.read(paths.FILES.notice) is None


def test_an_engine_check_that_fails_with_no_record_is_the_portals_to_tell(
    host, monkeypatch
):
    """#3623: the engine calls ``notify`` for it, and with no ``changing``
    record Stewardship's asks Docker nothing and sends nothing (#3590)."""

    def fetch(releases, *given):
        raise published.Refused("the image is not signed")

    monkeypatch.setattr(published.Releases, "fetch", fetch)
    for _ in range(2):
        assert started(host, "--now")[0] == 1
        assert "the image is not signed" in ended(host)["message"]
        # Asked at the first alone, since the second is the same trouble.
        assert said(host, "note").count(notice.QUIET) == 1
    assert read(host, paths.FILES.status)["notified"]["cause"] == "fetch: failed"
    assert host.docker.notices == [] and tries(host) == 0 and crit(host) == []
    assert host.read(paths.FILES.notice) is None


def hand_off_cut_short(host):
    """The record of a hand-off that a run killed before the swap left,
    with the updater handing over installed."""
    own = b"PK the updater handing over"
    host.plant(selfupdate.installed_path("stewardship"), own, mode=0o755)
    fields = {"run": "run-cut", "time": "2026-12-20T03:00:00Z"}
    fields |= {"options": {"arguments": ["--timer"]}}
    before = {"release": RUNNING.tag, "sha256": hashlib.sha256(own).hexdigest()}
    fields |= {"from": before, "to": {"release": TARGET.tag, "sha256": "e" * 64}}
    fields |= {"target": {"release": TARGET.tag, "sha256": "d" * 64}}
    fields |= {"pid": 9, "start_time": 9, "locks": [3, 4, 5]}
    statefiles.write_handoff(host.durable(), paths.FILES, fields)
    return before


def test_a_hand_off_cut_short_is_logged_and_sends_nothing(host):
    """#3635: the engine clears it, calls ``notify`` and goes on. Nothing
    had stopped and nobody need act, so Stewardship's sends nothing."""
    before = hand_off_cut_short(host)
    assert started(host, "--now")[0] == 0
    assert ended(host)["outcome"] == "done"
    assert host.read(paths.FILES.handoff) is None
    assert read(host, paths.FILES.state)["updater"] == before
    assert "was cut short before" in said(host, "handoff")[-1]
    # In its own words: nothing lasts, so nobody will tell of it later.
    assert said(host, "note").count(notice.CLEARED) == 1
    assert notice.QUIET not in said(host, "note")
    assert host.docker.notices == [] and tries(host) == 0 and crit(host) == []


def test_a_failed_change_not_yet_told_is_told_by_its_own_words_after_one(host):
    """#3635: the hand-off's words, "had stopped nothing", are not the
    failed change's cause; the run's own end tells of that change."""
    kept = failed_once(host)
    host.docker.notices.clear()
    host.docker.told.clear()
    host.durable().remove(paths.FILES.notice)
    hand_off_cut_short(host)
    assert started(host, "--timer")[0] == 1
    assert host.read(paths.FILES.handoff) is None
    (given,) = facts(host)
    assert (given["run"], given["outcome"]) == (kept["run"], "failed")
    assert given["cause"] == ended(host)["message"]
    assert "--resume" in given["cause"] and "hand-off" not in given["cause"]
    fire(host, 8)
    assert len(facts(host)) == 1 and crit(host) == []


def test_a_hand_off_cut_short_in_a_resume_does_not_tell_of_the_change_again(host):
    """#3635: the failed change was told when it failed; its record stays."""
    failed_once(host)
    told, kept = list(host.docker.notices), host.read(paths.FILES.changing)
    assert len(told) == 1
    hand_off_cut_short(host)
    assert started(host, "--timer")[0] == 1
    assert host.read(paths.FILES.handoff) is None
    assert host.read(paths.FILES.changing) == kept
    assert host.docker.notices == told and crit(host) == []


def test_a_state_directory_not_to_be_trusted_tells_nobody_though_one_is_owed(host):
    """#3623: ``state.json`` is not read from one, so nothing says which
    site to ask Docker of: a message is owed, and none can go."""
    cut_at_night(host)
    host.plant_dir(paths.STATE_DIR).mode = 0o777
    assert started(host, "--timer")[0] == 1
    told = read(host, paths.FILES.status)["notified"]
    assert told["cause"] == "state directory: failed"
    assert host.docker.notices == [] and len(crit(host)) == 1


def test_a_damaged_change_record_is_told_once_under_this_runs_own_id(host):
    """Nothing says which change it was, so only the recorded release's own
    image can be asked."""
    host.docker.running = {"postgres": host.docker.running["postgres"]}
    state = read(host, paths.FILES.state) | {"stewardship_image": OWN}
    statefiles.write_state(host.durable(), paths.FILES, state)
    host.plant(paths.FILES.changing, b"{")
    assert started(host, "--timer")[0] == 1
    ((given, image, _),) = host.docker.notices
    assert (given["running"], given["target"], image) == (None, None, OWN)
    assert given["run"] == ended(host)["run"] and given["site_down"] is True
    fire(host, 8)
    assert len(facts(host)) == 1


def test_a_damaged_memory_is_made_anew_and_the_command_knows_the_run(down):
    started(down, "--now")
    down.plant(paths.FILES.notice, b'{"run": 3}\n')
    fire(down, 8)
    assert tries(down) == 2 and len(down.docker.told) == 1
    assert any("cannot be used" in text for text in said(down, "note"))
    assert read(down, paths.FILES.notice)["settled"] is True


def test_a_notice_that_cannot_be_kept_is_still_told(down):
    """A full disk, say, which may be what failed the update."""
    down.plant_dir(paths.FILES.notice)
    started(down, "--now")
    assert len(down.docker.told) == 1
    assert any("was not written" in text for text in said(down, "note"))


def test_what_crit_means_in_the_journal_alone(down):
    """systemd takes the mark off; a person's terminal gets none."""
    down.docker.replies = dict.fromkeys((OWN, NEXT), "refused")
    _, out, _ = started(down, "--now")
    assert "Nobody is known" in out and output.JOURNAL_CRIT not in out
    down.docker.told.clear()
    down.durable().remove(paths.FILES.notice)
    down.wall.now += 900
    _, out, _ = started(down, "--timer")
    assert f"\n{output.JOURNAL_CRIT}Nobody is known to have been told: " in out


def test_the_words_limits_and_hooks_are_their_sources():
    """What this keeps of the command is the command's."""
    assert notice.WORDS == update_notice.WORDS
    assert notice.TOLD == (update_notice.EXIT_SENT, update_notice.EXIT_ALREADY)
    assert AGAIN_AFTER.total_seconds() == notice.AGAIN_AFTER
    assert AGAIN_WITHIN.total_seconds() == notice.AGAIN_WITHIN
    ends = update_notice.LIMIT_SECONDS + update_notice.SETTLE_SECONDS
    assert ends < notice.LIMIT and notice.LIMIT + notice.GRACE < 300
    assert update_notice.SETTLE_SECONDS < notice.GRACE
    assert set(notice.HOOKS) <= set(HOOKS)
    assert notice.BUSY == update_notice.BUSY
    # JSON's ASCII form, as ``records.dumped`` writes it: 12 bytes at most a
    # character, with room for the other facts.
    widest = json.dumps(chr(0x1F600) * notice.CAUSE_LIMIT)
    assert len(widest) + 1024 < update_notice.MAX_INPUT
    assert "mail-dispatch" in SERVICES and NOTICE_LOG


def test_an_image_without_the_command_is_known_by_its_own_words(capsys, monkeypatch):
    """The real parser's answer to a command it does not have."""
    commands = {k: v for k, v in cli._COMMAND_OPTIONS.items() if k != "update-notice"}
    monkeypatch.setattr(cli, "_COMMAND_OPTIONS", commands)
    with pytest.raises(SystemExit) as caught:
        cli.main(["update-notice", "--config", "/x"])
    assert caught.value.code == notice.REFUSED
    assert notice.NO_COMMAND in capsys.readouterr().err


def test_the_service_names_are_ones_docker_may_be_asked_of():
    for service in ("web", "caddy", "mail-dispatch"):
        docker.argv("find", project="parish", service=service)
