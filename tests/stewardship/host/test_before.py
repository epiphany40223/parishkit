"""Stewardship's hooks before the site goes down, over a fake Docker
(tier L).

Each hook is called with a ``Context`` whose ``run`` refuses any call the
module does not hold, as the engine's does: what it answers, and that a
Docker that fails, a call stopped at its limit and an answer that is
missing or malformed each refuse, in words. Then the shared engine runs
them all, with stand-ins for the other hooks (``REST``): a run abandoned
before the change has the scheduler running again. ``test_change`` has
the change itself and whole runs.
"""

import dataclasses
import hashlib
import io
import json
from pathlib import Path, PurePosixPath

import pytest
from hosttools.fakecurl import scripted
from hosttools.fakeprogram import Outcome, ended
from hosttools.test_supervise import Fake

from parishkit.hosttools import engine, hooks, releases, selfupdate, statefiles
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Supervisor
from parishkit.stewardship.host import before, docker, paths, release

from .fakedocker import BACKUPS, FAILED, PROJECT, SCRIPTS, DockerHost, Image

STOPPED = Outcome(timed_out=True)
# The page HT-R-027's check asks this host for (#3661).
PAGE = "https://give.example.org/admin/login"
CONTAINERD = "/var/lib/containerd"
OWN, NEXT = (f"{release.REPOSITORY}@sha256:{digit * 64}" for digit in "ab")
PAIRED = {
    "postgres_image": "postgres:18.1@sha256:" + "c" * 64,
    "valkey_image": "valkey/valkey:8.1@sha256:" + "d" * 64,
    "caddy_image": "caddy@sha256:" + "e" * 64,
}
NAMED = {
    PAIRED["postgres_image"]: "postgres@sha256:" + "c" * 64,
    PAIRED["valkey_image"]: "valkey/valkey@sha256:" + "d" * 64,
    PAIRED["caddy_image"]: PAIRED["caddy_image"],
    NEXT: NEXT,
}
RUNNING = hooks.Release("stewardship-v1.60.0", "1.60.0", OWN, PAIRED)
TARGET = hooks.Release("stewardship-v1.61.0", "1.61.0", NEXT, PAIRED)
STATE = {
    "release": RUNNING.tag,
    "project": PROJECT,
    "root": "/srv/app",
    "yaml": "/srv/app/config/deployment.yaml",
    "install_id": "0f5e3c1a-1111-4222-8333-123456789abc",
}
# The first and last lines of the scripts' shared crontab block (#235).
BLOCK_BEGIN = "# BEGIN host crontab collection"
BLOCK_END = "# END host crontab collection"
# The calls that see the site serve as a release (``before.check_serving``):
# web, worker, mail-dispatch and the scheduler found, each one's image and
# health read, then the scheduler's debug setting and database logins.
SERVED = (*("ps",) * 4, *("inspect", "health") * 4, "debug", "sources")
INPUTS = {
    "preflight": (TARGET,),
    "prune": (RUNNING, TARGET),
    "disk_needs": (TARGET,),
    "images": (TARGET,),
    "serving": (RUNNING,),
}


def server():
    """A server that runs release 1.60.0, with 1.61.0's images in the
    registry."""
    found = DockerHost()
    found.curl.defaults[PAGE] = scripted()
    for directory in ("/run", "/var", "/srv", "/var/lib/docker", CONTAINERD):
        found.plant_dir(directory)
    found.plant_dir("/var/log", mode=0o775, gid=102)
    # The runbook makes the runtime root the application account's.
    for directory in ("/srv/app", BACKUPS):
        found.plant_dir(directory, mode=0o700, uid=10001, gid=10001)
    services = ("web", "scheduler", "worker", "mail-dispatch")
    found.docker.running = dict.fromkeys(services, OWN)
    found.docker.running["postgres"] = PAIRED["postgres_image"]
    found.docker.images[OWN] = Image(digests=(OWN,))
    found.docker.versions = {OWN: "1.60.0", NEXT: "1.61.0"}
    found.docker.registry = {
        image: Image(digests=(name,)) for image, name in NAMED.items()
    }
    return found


@pytest.fixture
def host():
    """``server``, and the run's working directory."""
    found = server()
    found.plant_dir(paths.WORK_DIR, mode=0o700)
    return found


def context(host, record=None, **state):
    """What the engine gives a hook, its ``run`` refusing a call the
    module does not hold, with the ``changing`` record ``record``, which
    the hook's reports go into."""

    def run(call):
        assert docker.holds(call.argv), call.argv
        return host.run(call)

    def report(**fields):
        """The engine's, into the test's own record if it gave one."""
        ({} if record is None else record).update(fields)

    state = {k: v for k, v in (STATE | state).items() if v is not None}
    return hooks.Context(
        *("run-1", RUNNING, TARGET, state, record, run, report, lambda text: None),
        *(host.durable(), host.now),
    )


def call(host, name, hooked=None, **state):
    """Call the hook ``name`` with the inputs its row names."""
    hooked = hooked or before.Before()
    return hooked.hooks()[name](context(host, **state), *INPUTS.get(name, ()))


def refused(host, name, **state):
    """Why the hook ``name`` refused."""
    with pytest.raises(HookFailed) as caught:
        call(host, name, **state)
    return str(caught.value)


def test_the_running_release_is_the_image_webs_container_was_created_from(host):
    assert call(host, "running_release") == OWN
    assert host.docker.done == ["ps", "inspect"]


def test_the_running_releases_host_files_are_taken_once_a_run(host):
    hooked = before.Before()
    assert call(host, "preflight", hooked) == []
    call(host, "prune", hooked)
    assert call(host, "busy", hooked) == []
    assert host.docker.done.count("create") == 1
    assert host.docker.one_off is None
    for name, content in SCRIPTS.items():
        assert host.read(paths.WORK_DIR / f"running-{name}") == content


@pytest.mark.parametrize("last", ["f", "t"])
def test_preflight_refuses_a_database_the_running_release_does_not_expect(host, last):
    host.docker.checked = f"The inspection login owns objects\n{last}\n"
    (why,) = call(host, "preflight")
    assert "not as the running release expects" in why
    assert "says The inspection login owns objects" in why


@pytest.mark.parametrize("name", ["preflight", "prune", "busy"])
def test_a_running_release_without_its_host_files_is_refused_saying_what_to_do(
    host, name
):
    host.docker.images[OWN].files = {}
    said = refused(host, name)
    assert "the running release's image does not carry" in said
    assert "too old for the updater. Upgrade it once with the scripted" in said
    assert host.docker.one_off is None
    assert "compose stop" not in host.docker.done


@pytest.mark.parametrize("said", ["f\n", ""])
def test_a_site_without_off_site_copies_is_refused_with_nothing_stopped(host, said):
    # P-8: the host half would abandon it, but only after a backup.
    host.docker.offsite = said
    end = updated(host)
    assert (end["outcome"], end["step"]) == ("refused", "preflight")
    assert "off-site backup copies are not set up" in end["message"]
    assert "compose stop" not in host.docker.done


# What the image's check says of a changed deployment YAML (#4181), of about the
# length it has: ``upgrade_check.YAML_CHANGED``, which this suite can't import.
CHANGED = (
    "ERROR: deployment YAML changed: mail_consumers, "
    "operational_alerts.suppression_seconds. An update cannot apply such a change. "
    + "Put the values back that the record holds. " * 5
    + "Then run the same command again."
)


def test_a_changed_deployment_yaml_is_refused_with_the_site_up_and_told_once(host):
    host.docker.ends["render"] = Outcome(2, f"{CHANGED}\n".encode())
    told = []
    for _ in range(2):  # as the timer meets it again and again
        end = updated(host, told=told)
        assert (end["outcome"], end["step"]) == ("refused", "preflight")
        # The reason is cut, but not before it names the fields.
        assert "mail_consumers, operational_alerts.suppression" in end["message"]
        assert "Then run the same command" not in end["message"]
    assert len(told) == 1
    assert "compose stop" not in host.docker.done and "pull" not in host.docker.done
    log = [json.loads(line) for line in host.read(paths.UPDATE_LOG).splitlines()]
    notes = [event["message"] for event in log if event["event"] == "note"]
    assert f"Rendering the running release's check said: {CHANGED}" in notes


def test_what_a_check_that_goes_on_says_is_noted_too(host):
    render, noted = host.docker.render, []

    def noting(*given):
        """It renders, with a line on its standard error."""
        render(*given)
        return "NOTE: it was not compared\n"

    host.docker.render = noting
    found = dataclasses.replace(context(host), note=noted.append)
    assert before.Before().upgrade_check(found, RUNNING, "the running release") == []
    said = "Rendering the running release's check said: NOTE: it was not compared"
    assert noted == [said]


def test_a_cron_with_no_uploader_where_an_update_reads_is_refused_up_front(host):
    # HT-R-047, #3574: the host half would refuse it too, but only once the
    # scheduler was stopped, and the timer would stop it again each firing.
    host.docker.uploader = ""
    end = updated(host)
    assert (end["outcome"], end["step"]) == ("refused", "preflight")
    assert before.NO_UPLOADER in end["message"]
    assert "compose stop" not in host.docker.done and "render" not in host.docker.done


def test_a_resume_past_a_migration_still_needs_the_uploaders_line(host):
    # #3574 and #3577: the host half a resume runs again looks for the line
    # too (HT-R-047); only the running release's upgrade check is left out.
    hooked = before.Before().hooks()["preflight"]
    found = context(host, record=failed_record("partial"))
    assert hooked(found, TARGET) == []
    done = host.docker.done
    assert "uploader" in done and "render" not in done
    host.docker.uploader = ""
    assert hooked(found, TARGET) == [before.NO_UPLOADER]


def test_the_uploaders_lines_are_counted_never_logged(host):
    host.docker.uploader += "0 * * * * root docker compose run backup-uploader\n"
    noted = []
    hooked = before.Before().hooks()["preflight"]
    found = dataclasses.replace(context(host), note=noted.append)
    assert hooked(found, TARGET) == []
    assert noted == [
        "This server's cron runs the off-site uploader (2 line(s) in root's "
        "crontab or the system's)."
    ]
    # Asked of the running release's own copy, after it was taken.
    done = host.docker.done
    assert done.index("cp") < done.index("uploader") < done.index("render")


def test_the_uploader_call_runs_the_host_halfs_own_crontab_block():
    # The block the call takes out of the script, by its first and last
    # lines, defines the function it then runs; that the real crontabs are
    # read as cron reads them is test_database_layout's to show.
    text = (Path(__file__).parents[3] / "tools" / docker.HOST_HALF).read_text()
    lines = text.splitlines()
    begins = [n for n, line in enumerate(lines) if line.startswith(BLOCK_BEGIN)]
    ends = [n for n, line in enumerate(lines) if line.startswith(BLOCK_END)]
    assert len(begins) == len(ends) == 1 and begins[0] < ends[0]
    assert "uploader_cron_lines() {" in lines[begins[0] : ends[0]]
    assert f"\\%^{BLOCK_BEGIN}%," in docker.UPLOADER
    assert f"\\%^{BLOCK_END}%p" in docker.UPLOADER
    assert docker.UPLOADER.endswith(' "$1")" && uploader_cron_lines')


@pytest.mark.parametrize("service", ["mail-dispatch", "worker", "scheduler"])
@pytest.mark.parametrize("name", docker.FALLBACKS)
def test_a_runtime_fallback_is_refused_with_nothing_stopped(host, service, name):
    # Stopped, the container counts too: an update would start it anew.
    del host.docker.running[service]
    host.docker.exited.add(service)
    host.docker.env[service] = {name: "1", "SECRET": "x"}
    end = updated(host)
    assert (end["outcome"], end["step"]) == ("refused", "preflight")
    short = name.removeprefix("PARISHKIT_STEWARDSHIP_")
    assert f"{service} has the runtime fallback {short}=1, which" in end["message"]
    assert "compose stop" not in host.docker.done
    host.docker.env[service] = {name: ""}  # what Compose gives one not set
    assert call(host, "preflight") == []


def test_the_clean_up_keeps_both_releases_two_more_and_the_build_cache(host):
    call(host, "prune")
    argv, made = host.docker.pruned
    assert argv[2:] == (
        *("--keep", "2", "--protect", OWN, "--protect", NEXT, "--keep-build-cache"),
    )
    # #3828: the run's ID, by which the script leaves the locks to this run.
    assert made.env == (("PARISHKIT_UPDATE_RUN_ID", "run-1"),)


@pytest.mark.parametrize(
    ("driver", "images"),
    [
        # It gives the unpacked size; its store is in Docker's directory.
        ("overlay2", {"/var/lib/docker": (2 + 1) * 1000}),
        # It gives the compressed size; its store is containerd's.
        ("overlayfs", {CONTAINERD: 2 * 4000, "/var/lib/docker": 4000}),
    ],
)
def test_the_disk_need_is_asked_where_docker_keeps_images(host, driver, images):
    host.docker.driver = driver
    needs = call(host, "disk_needs")
    # The newest set with a manifest, not a newer one still being made.
    last = {BACKUPS: 2 * (700 + 50 + 10)}
    assert {str(path): need for path, need in needs.items()} == images | last


def test_a_full_containerd_directory_refuses_before_the_pull(host):
    host.docker.driver = "overlayfs"
    host.mount(CONTAINERD, 0)
    end = updated(host)
    assert (end["outcome"], end["step"]) == ("refused", "disk_needs")
    assert f"{CONTAINERD} needs 0.1 GiB" in end["message"]


@pytest.mark.parametrize(
    "unfinished",
    [
        "20261220T031500Z/database.pgdump.sealed 0\n",
        "20261220T031500Z/database.pgdump.sealed 9\n20261220T031500Z/manifest.json 0\n",
    ],
    ids=["being made or killed", "killed at its manifest"],
)
def test_an_unfinished_backup_is_passed_over(host, unfinished):
    host.docker.backups += unfinished
    (last,) = [n for p, n in call(host, "disk_needs").items() if str(p) == BACKUPS]
    assert last == 2 * (700 + 50 + 10)


def test_the_images_are_the_releases_own_and_the_three_it_pins(host):
    assert call(host, "images") == [NEXT, *PAIRED.values()]
    for wrong in ({}, PAIRED | {"caddy_image": "caddy:2"}):
        target = hooks.Release("x", "1.61.0", NEXT, wrong)
        with pytest.raises(HookFailed, match="the release record's .*_image"):
            before.Before().images(context(host), target)


def test_busy_names_how_many(host):
    host.docker.blocking = "predeploy: blocking=3\n"
    assert call(host, "busy") == ["3 task(s) running or message(s) being sent"]


def test_the_barrier_stops_the_scheduler_and_its_undo_starts_it(host):
    call(host, "barrier_on")
    assert "scheduler" not in host.docker.running and "web" in host.docker.running
    # In another run too, which cannot know whether it ran.
    call(host, "barrier_off")
    assert host.docker.running["scheduler"] == OWN
    # Each is safe to repeat.
    call(host, "barrier_off")
    call(host, "barrier_on")
    call(host, "barrier_on")


@pytest.mark.parametrize("ran", [True, False])
def test_the_next_runs_undo_starts_only_a_scheduler_the_barrier_stopped(host, ran):
    # #3574: a scheduler a person had stopped stays stopped, as after an
    # abandoned update, though the run that found it so was cut short.
    if not ran:
        host.docker.stop([])
    record = {}
    before.Before().barrier_on(context(host, record=record))
    assert record == ({} if ran else {"barrier": False})
    before.Before().barrier_off(context(host, record=record))
    assert ("scheduler" in host.docker.running) is ran


@pytest.mark.parametrize(
    ("began", "stops"),
    [
        ("2026-12-20T02:00:00.5Z", 1),  # since before the record
        ("2026-12-20T03:00:00.5Z", 1),  # in its own second, so perhaps before
        ("2026-12-20T03:15:00Z", 0),  # by a try before this one, or a reboot
        ("", 1),
    ],
)
def test_the_next_runs_undo_stops_only_a_scheduler_that_may_be_stopping(
    host, began, stops
):
    # #3574: the signal the cut-short run sent may still be stopping it,
    # when a start alone would do nothing: it is stopped first. One started
    # since is left to run.
    host.docker.began["scheduler"] = began
    record = statefiles.changing_record("old", RUNNING, TARGET, "2026-12-20T03:00:00Z")
    before.Before().barrier_off(context(host, record=record))
    acts = [kind for kind in host.docker.done if kind.startswith("compose ")]
    assert acts == ["compose ls", *["compose stop"] * stops, "compose up"]


def test_a_runs_own_undo_stops_nothing_again(host):
    hooked = before.Before()
    call(host, "barrier_on", hooked)
    call(host, "barrier_off", hooked)
    assert host.docker.done.count("compose stop") == 1


def test_the_barriers_undo_keeps_what_the_scheduler_was_started_with(host):
    host.docker.env["scheduler"] = {"SOMETHING": "1"}
    hooked = before.Before()
    call(host, "barrier_on", hooked)
    call(host, "barrier_off", hooked)
    assert host.docker.env["scheduler"] == {"SOMETHING": "1"}
    # Then the site is seen to serve as the running release (#3577).
    assert host.docker.done[-len(SERVED) :] == list(SERVED)


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (lambda d: d.env.update(scheduler={docker.DEBUG: "1"}), "has PARISHKIT_DEBUG"),
        (lambda d: d.health.update(web="unhealthy"), "web is not healthy: unhealthy"),
        (lambda d: d.health.update(scheduler="none"), "scheduler is not healthy"),
        (lambda d: d.running.update(web=NEXT), f"web runs {NEXT}, not"),
        (lambda d: d.running.pop("web"), "0 containers of web run"),
        (lambda d: d.ends.update(sources=FAILED), "database logins failed"),
        # Every service of the product's image, the senders too (#3577).
        (lambda d: d.running.pop("mail-dispatch"), "0 containers of mail-dispatch"),
        (lambda d: d.running.update(worker=NEXT), f"worker runs {NEXT}, not"),
        (lambda d: d.health.update(worker="unhealthy"), "worker is not healthy"),
        (lambda d: d.health.update({"mail-dispatch": "starting"}), "dispatch is not"),
    ],
)
def test_the_site_must_serve_as_the_running_release_after_the_barrier(
    host, change, why
):
    # HT-R-047, "The scheduler after an abandonment" (#3577), and the same
    # check before --record-running records a release.
    change(host.docker)
    assert why in refused(host, "barrier_off")
    assert why in refused(host, "serving")


def test_the_site_serves_as_the_running_release(host):
    assert call(host, "serving") == []
    assert host.docker.done == list(SERVED)


def failed_record(migrations):
    """A failed change's record, as ``--record-running`` gives it to
    ``serving``."""
    found = statefiles.changing_record("old", RUNNING, TARGET, "2026-12-20T03:00:00Z")
    return found | {"failed": True, "stage": "change", "migrations": migrations}


@pytest.mark.parametrize(("answer", "reasons"), [("t\n", []), ("f\n", ["says f"])])
def test_serving_after_a_migration_began_asks_the_releases_upgrade_check(
    host, answer, reasons
):
    # #3577: the old containers back on a partly migrated database do not
    # serve as the old release.
    host.docker.checked = answer
    found = context(host, record=failed_record("partial"))
    said = before.Before().serving(found, RUNNING)
    assert [reason[-6:] for reason in said] == reasons
    assert host.docker.done[: len(SERVED)] == list(SERVED)
    asked = host.docker.done[len(SERVED) :]
    assert "render" in asked and asked[-1] == "check" and host.docker.one_off is None
    if reasons:
        assert said[0].startswith(
            f"the database is not as {RUNNING.tag} expects: {RUNNING.tag}'s upgrade"
        )


def test_serving_without_a_migration_asks_no_upgrade_check(host):
    found = context(host, record=failed_record("none"))
    assert before.Before().serving(found, RUNNING) == []
    assert host.docker.done == list(SERVED)


def test_the_page_checked_is_the_sign_in_page_at_the_sites_public_address(host):
    # HT-R-027 (#3661), as the host half asks for it (#3660).
    assert call(host, "page") == PAGE
    assert host.docker.done == ["origin"]
    host.docker.origin = "https://give.example.org:443\n"
    assert call(host, "page") == "https://give.example.org:443/admin/login"


@pytest.mark.parametrize(
    "origin",
    [
        *("", "null", "http://give.example.org", "https://localhost:8443"),
        *("https://give.example.org/", "https://me@give.example.org"),
        *("https://give.example.org:8443", "https://a.org\nx"),
    ],
)
def test_a_public_address_of_another_form_is_no_page(host, origin):
    host.docker.origin = f"{origin}\n"
    assert "the site's public address is not in a form" in refused(host, "page")


def test_nothing_is_busy_while_no_writer_runs(host):
    # #3577: a resume asks this of a site its failed change left with the
    # writers stopped, where the database may no longer answer the query.
    for service in before.WRITERS:
        del host.docker.running[service]
    notes = []
    found = dataclasses.replace(context(host), note=notes.append)
    assert before.Before().busy(found) == []
    assert host.docker.done == ["ps", "ps", "ps"]
    assert notes == ["No worker, mail-dispatch or scheduler runs: nothing is busy."]


@pytest.mark.parametrize("service", ["worker", "mail-dispatch", "scheduler"])
def test_any_writer_that_runs_has_the_busy_query_asked(host, service):
    for other in before.WRITERS:
        if other != service:
            del host.docker.running[other]
    host.docker.blocking = "predeploy: blocking=2\n"
    assert call(host, "busy") == ["2 task(s) running or message(s) being sent"]


def test_an_image_says_which_release_it_is_in_the_one_off(host):
    host.docker.versions[OWN] = "1.60.0"
    assert before.version_of(context(host).run, OWN) == "1.60.0"
    assert host.docker.one_off is None
    for wrong in ("1.60", "1.60.0 extra", "x 1.60.0"):
        host.docker.versions[OWN] = wrong
        with pytest.raises(HookFailed, match="gave no version"):
            before.version_of(context(host).run, OWN)
        assert host.docker.one_off is None


def test_a_scheduler_that_did_not_run_is_not_started_by_a_run_put_off(host):
    del host.docker.running["scheduler"]
    host.docker.exited.add("scheduler")

    def change(context, target, copy):
        raise HookFailed("no backup", outcome=hooks.ABANDONED)

    assert updated(host, change)["outcome"] == "abandoned"
    assert "scheduler" not in host.docker.running
    assert "compose stop" not in host.docker.done


# Every call's limit, in seconds, by the fake's name for it: a call that
# takes less on a real host must not be cut short.
CALL_LIMITS = {
    **dict.fromkeys(("ps", "inspect", "env", "jq", "info", "size", "find"), 60.0),
    **dict.fromkeys(("compose ls", "compose config", "digests", "offsite"), 60.0),
    **dict.fromkeys(("uploader", "origin"), 60.0),
    **dict.fromkeys(("rm", "create", "cp", "health", "debug", "sources"), 60.0),
    "started": 60.0,
    **dict.fromkeys(("render", "check", "busy"), 120.0),
    "compose stop": 2100.0,
    "compose up": 3000.0,
    "prune": 1200.0,
    "pull": 3600.0,
}


def test_every_call_has_its_limit_and_each_hook_time_for_its_calls(host):
    hooked, least = before.Before(), {}
    for name in before.Before().hooks():
        # Each starts anew, as after a hand-off, so it makes all its calls.
        hooked.taken, host.docker.done = False, []
        if name == "barrier_off":
            # The next run's makes more than this run's own: it stops a
            # scheduler that still runs first.
            hooked.stopped, host.docker.running["scheduler"] = None, OWN
        call(host, name, hooked)
        least[name] = sum(CALL_LIMITS[kind] for kind in host.docker.done)
    before.fetch(context(host).run, TARGET, [NEXT])
    assert host.docker.limits == {kind: (n, 10.0) for kind, n in CALL_LIMITS.items()}
    # Compose's own wait for health, after a stop that takes its longest.
    assert CALL_LIMITS["compose up"] == CALL_LIMITS["compose stop"] + docker.HEALTHY
    assert set(before.LIMITS) == {n for n in least if hooks.HOOKS[n].changes}
    for name, limit in before.LIMITS.items():
        assert limit >= least[name]


# Every call each hook rests on, by the fake's name for it.
RESTS_ON = {
    "running_release": ("ps", "inspect"),
    "preflight": (
        *("compose ls", "compose config", "ps", "env", "offsite"),
        *("create", "cp", "uploader", "render", "jq", "check"),
    ),
    "prune": ("create", "cp", "prune"),
    "disk_needs": ("info", "size", "jq", "find"),
    "busy": ("create", "cp", "jq", "ps", "busy"),
    "barrier_on": ("compose ls", "compose stop", "ps"),
    "barrier_off": (
        *("compose ls", "started", "compose stop", "compose up"),
        *dict.fromkeys(SERVED),
    ),
    "serving": tuple(dict.fromkeys(SERVED)),
    "page": ("origin",),
}


@pytest.mark.parametrize(
    ("ends", "said"),
    [(FAILED, "Cannot connect to the Docker daemon"), (STOPPED, "within its limit")],
    ids=["fails", "stopped at its limit"],
)
@pytest.mark.parametrize(
    ("name", "kind"), [(name, kind) for name in RESTS_ON for kind in RESTS_ON[name]]
)
def test_a_call_that_fails_or_is_stopped_is_no_answer(host, name, kind, ends, said):
    host.docker.ends[kind] = ends
    assert said in refused(host, name)
    # Whatever failed, no one-off is left.
    assert host.docker.one_off is None


@pytest.mark.parametrize(
    ("name", "kind", "wrote"),
    [
        ("running_release", "ps", ""),
        ("running_release", "ps", f"{'a' * 64}\n{'b' * 64}\n"),
        ("running_release", "ps", "not an ID\n"),
        ("running_release", "inspect", "stewardship:latest\n"),
        ("disk_needs", "info", ""),
        ("disk_needs", "info", "/var/lib/docker\n"),
        ("disk_needs", "info", "overlay2 /var/lib/docker\nWARNING: something\n"),
        ("disk_needs", "info", "another /var/lib/docker\n"),
        ("disk_needs", "size", "0\n"),
        ("disk_needs", "size", "1.2GB\n"),
        ("disk_needs", "jq", "stewardship\n"),
        ("disk_needs", "jq", "stewardship\nnull\n"),
        ("disk_needs", "find", ""),
        ("disk_needs", "find", "20261219T031500Z/database.pgdump.sealed 70\n"),
        ("disk_needs", "find", "20261219T031500Z/manifest.json big\n"),
        (
            "disk_needs",
            "find",
            "20261219T031500Z/a 0\n20261219T031500Z/manifest.json 9",
        ),
        ("busy", "jq", "host=x\n/srv/b\n"),
        ("busy", "busy", ""),
        ("busy", "busy", "predeploy: blocking=\n"),
        ("busy", "busy", "predeploy: blocking=none\n"),
        ("busy", "busy", "predeploy: blocking=0 \n"),
        ("busy", "busy", "predeploy: blocking=0\npredeploy: blocking=0\n"),
        ("barrier_on", "compose ls", ""),
        ("barrier_on", "compose ls", "[]"),
        ("barrier_on", "compose ls", '[{"Name": "parish"}]'),
        ("barrier_on", "compose ls", '[{"Name": "parish", "ConfigFiles": "x"}]'),
        ("barrier_on", "compose ls", '[{"Name": "parish", "ConfigFiles": "x,/y"}]'),
        ("barrier_on", "compose stop", ""),  # it says so, and did not stop it
        ("barrier_off", "compose ls", "{"),
    ],
)
def test_an_answer_that_is_missing_or_malformed_is_refused(host, name, kind, wrote):
    host.docker.ends[kind] = Outcome(0, wrote.encode())
    assert refused(host, name)


def test_an_upgrade_check_without_an_answer_refuses(host):
    host.docker.checked = ""
    assert "says nothing" in call(host, "preflight")[0]


@pytest.mark.parametrize("field", ["project", "root", "yaml", "install_id"])
def test_a_state_that_does_not_say_where_the_site_is_refuses(host, field):
    said = refused(host, "preflight", **{field: None})
    assert f"state.json's {field}" in said


def test_a_one_off_an_interrupted_run_left_is_removed_first(host):
    host.docker.one_off = docker.ONE_OFF
    assert call(host, "preflight") == []


def test_a_one_off_that_cannot_be_removed_refuses(host):
    host.docker.ends["rm"] = FAILED
    assert "removing the one-off container failed" in refused(host, "prune")


@pytest.mark.parametrize(
    "wording", ["Could not find the file", "No such container:path"]
)
def test_both_of_dockers_words_for_a_missing_file_say_the_release_is_too_old(
    host, wording
):
    host.docker.ends["cp"] = Outcome(1, f"Error: {wording}: x\n".encode())
    assert "too old for the updater" in refused(host, "prune")


def test_the_targets_host_half_comes_out_of_its_image(host):
    script = before.fetch(context(host).run, TARGET, [NEXT])
    assert host.read(script) == SCRIPTS[docker.HOST_HALF]
    for name in SCRIPTS:
        assert host.read(paths.WORK_DIR / f"target-{name}") is not None
    assert host.docker.one_off is None
    host.docker.images[NEXT].files.pop(docker.HOST_HALF)
    with pytest.raises(HookFailed, match="does not carry .*host.sh$"):
        before.fetch(context(host).run, TARGET, [NEXT])
    assert host.docker.one_off is None


# The target's updater (#3582): the zipapp its image carries, and the
# Release its verified record makes, naming it.
ZIPAPP = b"PK the target's updater"
INSTALLED = PurePosixPath("/usr/local/sbin/parishkit-stewardship-update")


def offering(data=ZIPAPP, path=str(paths.IMAGE_UPDATER), **record):
    """The target, as the reader makes it of a verified record that names
    the updater at ``path`` with the sha256 of ``data``, ``record``'s
    fields replacing the record's own (an ``updater`` of None leaves it
    out, as a record from before it does)."""
    updater = {
        "path": path,
        "sha256": hashlib.sha256(data).hexdigest(),
        "release": TARGET.tag,
        "handoffs": list(selfupdate.HANDOFFS),
    }
    fields = {
        "product": "stewardship",
        "version": TARGET.version,
        "stewardship_image": NEXT,
        **PAIRED,
        "upgrade": {"min_from_version": RUNNING.version, "manual_prerequisites": []},
        "updater": updater,
    } | record
    fields = {name: value for name, value in fields.items() if value is not None}
    read = releases.record(json.dumps(fields).encode(), release.PRODUCT, TARGET.version)
    return dataclasses.replace(TARGET, record=read)


def carrying(host, data=ZIPAPP):
    """The target's image in the registry, carrying ``data`` as its
    updater."""
    host.docker.registry[NEXT].files = SCRIPTS | {str(paths.IMAGE_UPDATER): data}


def fetch_updater(host, target):
    """``before.fetch_updater`` of what ``target``'s record offers."""
    offered = selfupdate.offered(target)
    return before.fetch_updater(context(host).run, target, [NEXT], offered)


def test_the_targets_updater_alone_comes_out_of_its_image(host):
    # #3584: a run that updates itself first takes the updater alone out;
    # the new updater takes the host files itself.
    carrying(host)
    assert fetch_updater(host, offering()) == docker.UPDATER
    assert host.read(docker.UPDATER) == ZIPAPP
    assert host.read(paths.WORK_DIR / f"target-{docker.HOST_HALF}") is None
    assert host.docker.done.count("create") == 1
    assert host.docker.done.count("cp") == 1
    assert host.docker.one_off is None


@pytest.mark.parametrize("target", [TARGET, "no updater", "an updater"])
def test_a_fetch_for_the_change_copies_no_updater(host, target):
    # #3584: the copy-out is the self-update's alone, so a run that does
    # not update itself copies nothing, whatever the record names.
    if target == "no updater":
        target = offering(updater=None)
    elif target == "an updater":
        target = offering()
    carrying(host)
    before.fetch(context(host).run, target, [NEXT])
    assert host.read(docker.UPDATER) is None
    assert host.docker.done.count("cp") == len(docker.HOST_FILES)
    # Nor does it refuse an image without one.
    host.docker.registry[NEXT].files = SCRIPTS
    before.fetch(context(host).run, offering(), [NEXT])


def test_a_target_whose_image_does_not_carry_its_updater_is_refused(host):
    path = f"{paths.IMAGE_SHARE}/elsewhere/parishkit-stewardship-update"
    carrying(host)
    with pytest.raises(HookFailed) as refused:
        fetch_updater(host, offering(path=path))
    assert str(refused.value) == (
        f"the target release's image does not carry its updater at {path}"
    )
    assert host.read(docker.UPDATER) is None and host.docker.one_off is None
    # Docker failing on the updater's copy.
    copied = host.docker.copied
    host.docker.copied = lambda words: (
        FAILED if words[1].endswith(f":{paths.IMAGE_UPDATER}") else copied(words)
    )
    with pytest.raises(HookFailed) as refused:
        fetch_updater(host, offering())
    assert str(refused.value).startswith(
        "copying the updater from the target release's image failed: "
    )
    assert "Cannot connect" in str(refused.value)
    assert host.docker.one_off is None


@pytest.mark.parametrize(
    "path",
    [
        # Outside the product's share directory, or leaving it.
        "/etc/shadow",
        str(paths.IMAGE_SHARE),
        f"{paths.IMAGE_SHARE}/../../../etc/shadow",
        f"{paths.IMAGE_SHARE}/host/./x",
        f"{paths.IMAGE_SHARE}-other/x",
        f"{paths.IMAGE_SHARE}/host/",
    ],
)
def test_an_updater_path_outside_the_products_share_is_refused_first(host, path):
    carrying(host)
    with pytest.raises(HookFailed, match="is not in a form the updater can use"):
        fetch_updater(host, offering(path=path))
    # Before Docker is asked anything: no pull, no container.
    assert host.docker.done == []


def proved(host, target, answer=None):
    """``selfupdate.prove`` of the copy taken out of the target's image,
    against what its record says (``selfupdate.offered``), its self-test
    answering as the target's updater would."""
    line = {"self_test": 1, "release": TARGET.tag, "handoffs": [1]}
    output = (json.dumps(answer or line | {"cosign_pinned": True}) + "\n").encode()
    return selfupdate.prove(
        host.durable(),
        lambda call: ended(Outcome(output=output), call),
        INSTALLED,
        docker.UPDATER,
        selfupdate.offered(target),
        ("/usr/bin/python3", "-IS"),
        {},
    )


def test_the_updater_taken_out_is_the_one_the_self_update_proves(host):
    host.plant(INSTALLED, b"PK the running updater", mode=0o755)
    carrying(host)
    target = offering()
    fetch_updater(host, target)
    new, pinned = proved(host, target)
    assert host.read(new) == ZIPAPP and pinned is True


def test_an_image_whose_updater_is_not_the_records_is_refused_before_any_swap(host):
    # The record vouches for other bytes than the image carries.
    host.plant(INSTALLED, b"PK the running updater", mode=0o755)
    carrying(host, b"PK another updater")
    target = offering()
    fetch_updater(host, target)
    with pytest.raises(selfupdate.Failed) as failed:
        proved(host, target)
    said = str(failed.value)
    assert said.startswith("The new updater is not the one its release names")
    assert said.endswith("Nothing was replaced.") and not failed.value.swapped
    assert host.read(INSTALLED) == b"PK the running updater"
    assert host.names(INSTALLED.parent) == [INSTALLED.name]


@pytest.mark.parametrize("image", NAMED)
def test_an_image_is_pulled_by_digest_once_and_confirmed(host, image):
    before.pull(host.run, image)
    before.pull(host.run, image)
    assert host.docker.done == ["digests", "pull", "digests", "digests"]


@pytest.mark.parametrize(
    ("ends", "said"),
    [
        ({"pull": FAILED}, "Cannot connect"),
        ({"pull": STOPPED}, "within its limit"),
        ({"digests": STOPPED}, "does not carry its digest"),
        ({"digests": Outcome(0, b"")}, "does not carry its digest"),
        ({"digests": Outcome(0, OWN.encode())}, "does not carry its digest"),
        ({"digests": Outcome(0, f"x/{NEXT}".encode())}, "does not carry its digest"),
    ],
)
def test_a_pull_that_fails_or_brings_another_image_is_refused(host, ends, said):
    host.docker.ends = ends
    with pytest.raises(HookFailed, match=said):
        before.pull(host.run, NEXT)


# The module's other hooks, each a stand-in here.
REST = ("change", "notify", "schema_read")


def module(rest):
    """Stewardship's module, with ``rest`` for the other hooks."""
    covered = ("quiesce", "backup", "start", "health", "resume")
    return hooks.Module(
        release.PRODUCT.name,
        paths.LAYOUT,
        paths.FILES,
        before.Before().hooks() | rest,
        release.PRODUCT.image_field,
        before.LIMITS | ({"change": 600.0} if "change" in rest else {}),
        {"change": covered} if "change" in rest else {},
        programs=docker.PROGRAMS,
        holds=docker.holds,
    )


class Releases:
    """The engine's ``releases``, its fetch by ``before.fetch``."""

    def __init__(self, host):
        self.host = host

    def begin(self, run):
        """Nothing to make: the test made the working directory."""

    def end(self):
        """Nothing to undo."""

    def identify(self, digest):
        """The running release, by its image."""
        return {OWN: RUNNING}[digest]

    def fetch(self, target, digests):
        """Pull each image, and take the target's host half."""
        before.fetch(self.host.run, target, digests)

    def check_schema(self, found, fingerprint):
        """Any schema will do."""


def updated(host, change=lambda *_: None, told=None):
    """One engine run to the target, its change ``change``, each notice
    the engine gives ``notify`` put in ``told`` if given; return the
    log's end event."""
    host.plant_dir(paths.STATE_DIR, mode=0o700)
    statefiles.write_state(host.durable(), paths.FILES, STATE)
    host.plant("/x", mode=0o755)  # the file the run is started from
    told = [] if told is None else told
    rest = {
        "change": change,
        "notify": lambda context, notice: told.append(notice),
        "schema_read": lambda *_: "x",
    }
    run = engine.Update(
        *(module(rest), host, Supervisor(Fake(), None, held=())),
        *(("/usr/bin/python3", "-IS", "/x"), Releases(host), "run-1", {"release": "x"}),
        terminal=io.StringIO(),
        errors=io.StringIO(),
    )
    run.perform(TARGET, None)
    assert host.read(paths.FILES.changing) is None
    events = [json.loads(line) for line in host.read(paths.UPDATE_LOG).splitlines()]
    return [event for event in events if event["event"] == "end"][-1]


def test_the_engine_runs_them_all_with_the_scheduler_stopped_for_the_change(host):
    seen = []

    def change(context, target, copy):
        seen.append("scheduler" in host.docker.running)

    end = updated(host, change)
    assert (end["outcome"], seen) == ("done", [False])
    done = host.docker.done
    # What is busy is asked first, before the upgrade check (stage 2's
    # cheap busy, HT-R-048, #3616); the disk after the clean-up and before
    # the pull; and what is busy again before and after the scheduler
    # stopped.
    order = [done.index(kind) for kind in ("busy", "check", "prune", "info", "pull")]
    assert order == sorted(order)
    pulled, stop = done.index("pull"), done.index("compose stop")
    assert "busy" in done[pulled:stop] and "busy" in done[stop:]
    assert done.count("busy") == 3


def test_a_site_busy_at_the_first_check_pulls_nothing(host):
    # HT-R-048's order (#3616): the cheap busy spares a busy site the
    # upgrade check, the clean-up, the disk check and the pull.
    host.docker.blocking = "predeploy: blocking=2\n"
    end = updated(host)
    assert (end["outcome"], end["step"]) == ("deferred", "busy")
    assert end["message"] == (
        "The site is busy (2 task(s) running or message(s) being sent)."
    )
    done = host.docker.done
    assert done.count("busy") == 1
    for kind in ("check", "prune", "info", "pull", "compose stop"):
        assert kind not in done, kind


def test_a_running_release_too_old_for_the_updater_is_refused_not_put_off(host):
    # *Proposed, #3616*: stage 2's cheap busy fails on it (its busy query
    # is not in its image), which is logged and defers nothing; preflight
    # then refuses, saying what to do, rather than every firing deferring
    # at busy.
    host.docker.images[OWN].files = {}
    end = updated(host)
    assert (end["outcome"], end["step"]) == ("refused", "preflight")
    assert "too old for the updater" in end["message"]
    events = [json.loads(line) for line in host.read(paths.UPDATE_LOG).splitlines()]
    (check,) = [e for e in events if (e["event"], e.get("step")) == ("check", "busy")]
    assert check["message"].startswith("The first busy check could not tell")
    assert "too old for the updater" in check["message"]
    assert "compose stop" not in host.docker.done


def test_a_running_release_too_old_for_the_updater_is_notified_once(host):
    # HT-R-031 (Decided 2026-12-21, #3619): preflight raises that refusal,
    # with no list of reasons, and the engine notifies it once while it
    # repeats, not at each firing; the cheap busy's failure before it sends
    # nothing (#3616).
    host.docker.images[OWN].files = {}
    told = []
    for _ in range(2):
        end = updated(host, told=told)
        assert (end["outcome"], end["step"]) == ("refused", "preflight")
    (notice,) = told
    assert notice.outcome == "refused" and notice.step == "preflight"
    assert "too old for the updater. Upgrade it once" in notice.message
    found = json.loads(host.read(paths.FILES.status))
    assert found["notified"] == {"cause": "preflight: refused", "release": TARGET.tag}


def test_a_run_abandoned_before_the_change_starts_the_scheduler_again(host):
    def change(context, target, copy):
        raise HookFailed("no backup", outcome=hooks.ABANDONED)

    assert updated(host, change)["outcome"] == "abandoned"
    assert host.docker.running["scheduler"] == OWN


@pytest.mark.parametrize(
    ("kind", "step", "outcome"),
    [
        ("inspect", "running_release", "refused"),
        ("check", "preflight", "refused"),
        ("prune", "prune", "refused"),
        ("find", "disk_needs", "refused"),
        ("busy", "busy", "deferred"),
    ],
)
def test_a_hook_that_fails_ends_the_run_with_nothing_stopped(host, kind, step, outcome):
    host.docker.ends[kind] = FAILED
    end = updated(host)
    assert (end["outcome"], end["step"]) == (outcome, step)
    assert "compose stop" not in host.docker.done


@pytest.mark.parametrize(
    ("kind", "wrote", "said"),
    [
        ("compose ls", '[{"Name": "parish", "ConfigFiles": "compose.json"}]', "form"),
        ("compose config", "web\n", "has no scheduler"),
    ],
)
def test_a_compose_file_that_cannot_be_used_refuses(host, kind, wrote, said):
    host.docker.ends[kind] = Outcome(0, wrote.encode())
    end = updated(host)
    assert (end["outcome"], end["step"]) == ("refused", "preflight")
    assert said in end["message"]


def test_a_target_whose_host_half_cannot_be_taken_refuses_with_the_site_up(host):
    host.docker.registry[NEXT].files = {}
    end = updated(host)
    assert end["outcome"] == "refused"
    assert "does not carry" in end["message"]
    assert "compose stop" not in host.docker.done


def test_compose_that_stops_answering_at_the_barrier_only_defers(host, monkeypatch):
    # Nothing was stopped, so there is nothing to undo or to fail.
    real = before.Before.barrier_on

    def barrier_on(hooked, context):
        host.docker.ends["compose ls"] = FAILED
        real(hooked, context)

    monkeypatch.setattr(before.Before, "barrier_on", barrier_on)
    assert updated(host)["outcome"] == "deferred"
    assert "scheduler" in host.docker.running


def test_a_scheduler_that_does_not_stop_defers_and_is_started_again(host):
    host.docker.ends["compose stop"] = STOPPED
    assert updated(host)["outcome"] == "deferred"
    done = host.docker.done
    # Started again, then seen to serve (#3577).
    assert "compose up" in done and done[-1] == "sources"


def test_too_little_disk_refuses_before_the_pull(host):
    host.mount(BACKUPS, 0)
    end = updated(host)
    assert (end["outcome"], end["step"]) == ("refused", "disk_needs")
    assert f"{BACKUPS} needs 0.1 GiB" in end["message"]
    assert "pull" not in host.docker.done
