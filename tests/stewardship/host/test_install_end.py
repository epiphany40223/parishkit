"""How Stewardship's installation ends: ``health``, ``page`` and ``handoff``
(tier L, #3680).

``Site`` is a healthy site on the fake host, with every service of the golden
Compose file, until a test changes it. Its Docker answers only the calls of
the module's table, and time passes only as calls and waits take it. That the
real Docker answers in these words is for a real server to show.
"""

import json
import textwrap
from pathlib import Path

import pytest
from hosttools.fakecurl import scripted
from hosttools.fakehost import FakeHost
from hosttools.fakeprogram import Outcome, ended

from parishkit.hosttools import hooks, https, install
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.questions import Answer
from parishkit.stewardship.host import (
    before,
    docker,
    install_end,
    install_host,
    install_questions,
    paths,
    programs,
    release,
)

REPOSITORY = Path(__file__).resolve().parents[3]
SOURCE = REPOSITORY / "src/parishkit/stewardship"
GOLDEN = json.loads(
    (
        REPOSITORY / "tests/stewardship/fixtures/production-compose.golden.json"
    ).read_text(encoding="utf-8")
)
ONLINE = [name for name, each in GOLDEN["services"].items() if "profiles" not in each]
D, JQ = str(paths.DOCKER), str(paths.JQ)
ROOT = str(paths.RUNTIME_ROOT)
COMPOSE = f"{ROOT}/config/services/compose.json"
PROJECT = install_host.PROJECT
IMAGE, OTHER = (f"{release.REPOSITORY}@sha256:{c * 64}" for c in "ab")
TAG = "stewardship-v1.90.0"
UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
NAME, ADMIN = "stewardship.example.org", "pat@example.org"
STATE = {
    "project": PROJECT,
    "root": ROOT,
    "yaml": str(paths.DEPLOYMENT_YAML),
    "install_id": UUID,
}
SECRET = "GOCSPX-a-client-secret"
LIVE, METRICS = f"https://{NAME}/health/live", f"https://{NAME}/metrics"
DENIED = scripted(code=b"404")
NO_CERTIFICATE = scripted(35, b"curl: (35) TLS alert\n", b"000")
GOOD = dict.fromkeys(("database", "migrations", "valkey"), True)
WARNING = 'time="now" level=warning msg="a variable is not set"'


def identity(service):
    """The ID of a service's container."""
    return service.encode().hex().ljust(64, "0")[:64]


def checked(**wrong):
    """What ``pk-stewardship health`` writes, and its status."""
    checks = GOOD | wrong
    said = json.dumps({"checks": checks, "ready": all(checks.values())})
    return Outcome(0 if all(checks.values()) else 1, said.encode())


class Site:
    """See the module. ``states`` are the services' state, health and exit
    status; ``later`` gives, by the clock, what replaces a service's; ``ends``
    how a kind of call ends; ``takes`` how long each call lasts."""

    def __init__(self, **state):
        self.host = FakeHost()
        self.host.programs |= {D: self.docker, JQ: self.jq}
        self.host.curl.defaults = {LIVE: DENIED, METRICS: DENIED}
        self.states = {name: ("running", "healthy", 0) for name in ONLINE}
        self.rows, self.later, self.ends = [], {}, {}
        self.images = dict.fromkeys(before.SERVING, IMAGE)
        self.debug, self.used, self.offsite = "", "t", "t"
        self.clock, self.takes, self.limit = 0.0, 0.0, hooks.SHORT
        self.calls, self.notes, self.waits = [], [], 0
        self.state = {**STATE, **state}
        self.given = {
            install_questions.NAME: Answer(NAME, NAME),
            install_questions.ADMINISTRATOR: Answer(ADMIN, ADMIN),
            install_questions.CLIENT: Answer(None, "kept"),
            install_questions.BACKUP_KEY: Answer(None, "kept"),
        }

    def run(self, call):
        """The installer's lookup: a call of the table, or of a page."""
        assert not call.env and not call.locks
        if call.argv[0] == str(paths.CURL):
            assert call.argv == https.page_call(call.what, call.argv[-1]).argv
            programs.check(call)
        else:
            assert install_end.holds(call.argv), call.argv
        self.clock += self.takes
        if self.clock >= self.limit:
            raise HookFailed("its time limit of 300 s has run out")
        self.calls.append(call.argv)
        return self.host.run(call)

    def pause(self, seconds):
        """The installer's wait, to the end of the hook's limit at most."""
        self.waits += 1
        self.clock = min(self.clock + seconds, self.limit)
        return self.limit - self.clock

    def call(self, hook):
        """Call ``hook`` as the installer does."""
        self.clock = 0.0
        context = hooks.Context(
            run_id="run-1",
            running=None,
            target=hooks.Release(TAG, "1.90.0", IMAGE),
            state=dict(self.state),
            record=None,
            run=self.run,
            report=None,
            note=self.notes.append,
            store=self.host.durable(),
            clock=self.host.now,
            pause=self.pause,
        )
        return hook(context, self.given)

    def health(self):
        """The reasons, each as the installer can say it: one plain line."""
        found = [str(each) for each in self.call(install_end.health)]
        for reason in found:
            assert reason.isprintable() and reason.endswith(".")
            assert len(reason) <= install.REASON
        return found

    def reason(self):
        (found,) = self.health()
        return found

    def handoff(self):
        """The lines, as text; each is shown whole."""
        lines = self.call(install_end.handoff)
        assert all(line.isprintable() and "\\" not in line for line in lines)
        assert all(len(line) <= 1000 for line in lines)
        return "\n".join(lines)

    # Its programs.

    def jq(self, argv, call):
        assert argv[-1] == ROOT + paths.WEB_SETTINGS
        return self.end("settings", f"stewardship\n{ROOT}/backups\n", call)

    def end(self, kind, said, call):
        found = self.ends.get(kind, said)
        if not isinstance(found, Outcome):
            found = Outcome(0, found.encode())
        return ended(found, call)

    def docker(self, argv, call):
        words = argv[1:]
        name = [each for each in ONLINE if identity(each) in words]
        if words[:2] == ("compose", "ls"):
            row = {"Name": PROJECT, "ConfigFiles": COMPOSE}
            return self.end("projects", json.dumps([row]), call)
        if words[0] == "compose":
            assert words[1:5] == ("-f", COMPOSE, "-p", PROJECT)
            if words[5:] == ("config", "--services"):
                return self.end("services", "\n".join([WARNING, *ONLINE]), call)
            assert words[5:] == ("ps", "--all", "--format", "json")
            return self.end("states", self.listed(), call)
        if words[0] == "ps":
            service = words[-3].split("=")[-1]
            here = self.states.get(service, ("exited",))[0] == "running"
            return self.end("find", identity(service) if here else "", call)
        if words[0] == "inspect":
            if ".Config.Image" in words[2]:
                return self.end("image of", self.images[name[0]], call)
            if ".State.Health" in words[2]:
                return self.end("health of", self.states[name[0]][1], call)
            return self.end("debug", self.debug, call)
        assert words[0] == "exec"
        if "psql" in words:
            assert name == ["postgres"]
            wizard = install_host.SETUP in words[-1]
            kind, said = ("in use", self.used) if wizard else ("offsite", self.offsite)
            return self.end(kind, said, call)
        if "database-sources" in words:
            return self.end("sources", "", call)
        settings = ROOT + paths.WEB_SETTINGS
        assert words[1:] == (
            *(identity("web"), "pk-stewardship", "health", "--config", settings),
        )
        return self.end("health", checked(), call)

    def listed(self):
        """Compose's list: a warning, each container, and what is added."""
        for name in [name for name, (at, _) in self.later.items() if self.clock >= at]:
            self.states[name] = self.later.pop(name)[1]
        rows = [self.row(name, *state) for name, state in self.states.items()]
        return "\n".join([WARNING, *rows, *self.rows])

    def row(self, service, state, health, code, one_off=False):
        return json.dumps(
            {
                "Name": f"{PROJECT}-{service}-1",
                "Service": service,
                "State": state,
                "Health": health,
                "ExitCode": code,
                "Labels": f"a=b,com.docker.compose.oneoff={one_off},c=d",
            }
        )


# ``health``.


def test_a_healthy_site_has_no_reasons_and_each_call_is_the_tables():
    site = Site()
    assert site.health() == []
    assert site.waits == 0 and site.notes == []
    # With what ``handoff`` asks, the table has no other call.
    site.handoff()
    used = {
        name
        for name, argv in install_end.CALLS.items()
        if any(docker.pattern(argv).fullmatch("\0".join(call)) for call in site.calls)
    }
    assert used == set(install_end.CALLS)


def test_the_table_holds_no_call_that_changes_anything():
    changing = {"start", "stop", "rm", "run", "up", "pull", "restart", "bash", "-c"}
    for name, argv in install_end.CALLS.items():
        if name not in ("offsite", "in use"):  # psql's -c, in a read-only session
            assert changing.isdisjoint(argv), name
        else:
            assert docker.READ_ONLY in argv
    assert not install_end.holds((D, "ps"))
    assert not install_end.holds((D, "compose", "-f", COMPOSE, "-p", PROJECT, "up"))


@pytest.mark.parametrize("service", ["postgres", "web", ONLINE[-1]])
@pytest.mark.parametrize(
    ("state", "words"),
    [
        (("exited", "", 137), "does not run (exited, exit status 137)"),
        (("created", "", 0), "does not run (created, exit status 0)"),
        (("running", "unhealthy", 0), "runs, but does not work (unhealthy)"),
    ],
)
def test_each_service_that_failed_is_told_at_once(service, state, words):
    site = Site()
    site.states[service] = state
    # One that is only slow is no reason to wait, nor told.
    site.states[next(name for name in ONLINE if name != service)] = (
        *("running", "starting", 0),
    )
    assert site.reason() == (
        f"{service} {words}. See its log (sudo docker logs --tail 50 "
        f"{PROJECT}-{service}-1) and put that right. Then run the installer again, or "
        "ask for help."
    )
    assert site.waits == 0


def test_a_service_without_a_container_is_told():
    site = Site()
    del site.states["caddy"], site.states["valkey"]
    found = site.health()
    assert len(found) == 2 and found[0].startswith("caddy has no container: ")


def test_a_service_without_a_check_of_its_own_need_only_run():
    site = Site()
    site.states["valkey"] = ("running", "", 0)
    assert site.health() == []


def test_a_one_off_is_no_service():
    # A backup that cron started just now, and one that ended badly.
    site = Site()
    site.rows = [
        site.row("backup-worker", "running", "", 0, True),
        site.row("web", "exited", "", 2, True),
    ]
    assert site.health() == []


@pytest.mark.parametrize("state", [("running", "starting", 0), ("restarting", "", 1)])
def test_a_service_that_only_needs_time_is_waited_for(state):
    site = Site()
    site.states["worker"] = state
    site.later["worker"] = (100, ("running", "healthy", 0))
    assert site.health() == []
    assert site.waits == 20
    (note,) = site.notes
    assert "for worker to start." in note


@pytest.mark.parametrize(
    ("state", "words"),
    [
        (("running", "starting", 0), "worker is still starting. A small server can"),
        (("restarting", "", 1), "worker keeps stopping and starting again."),
    ],
)
def test_the_wait_ends_and_a_slow_service_is_not_called_failed(state, words):
    site = Site()
    site.states["worker"] = state
    found = site.reason()
    assert found.startswith(words) and f"{PROJECT}-worker-1" in found
    assert ("wait ten minutes" in found) == (state[0] == "running")
    assert site.clock == site.limit - install_end.SERVICES_LEFT + install_end.GAP


def test_a_service_that_fails_during_the_wait_ends_it():
    site = Site()
    site.states["worker"] = ("running", "starting", 0)
    site.later["worker"] = (20, ("running", "unhealthy", 0))
    assert "does not work" in site.reason() and site.waits == 4


@pytest.mark.parametrize(
    ("kind", "said"),
    [
        ("states", '{"Service": "web"}'),
        ("states", "{"),
        # Its name would go into a command that a person is told to run.
        (
            "states",
            '{"Name": "a; rm", "Service": "web", "State": "exited", "Health": "", '
            '"ExitCode": 1, "Labels": ""}',
        ),
        ("states", Outcome(1, b"Cannot connect to the Docker daemon")),
        ("services", ""),
        ("services", WARNING),
        ("services", Outcome(timed_out=True)),
        ("projects", "[]"),
    ],
)
def test_no_clear_answer_is_a_failure_never_health(kind, said):
    site = Site()
    site.ends[kind] = said
    with pytest.raises(HookFailed):
        site.health()


def wrong_image(site):
    site.images["scheduler"] = OTHER


def debugging(site):
    site.debug = f"{docker.DEBUG}=1"


def no_logins(site):
    site.ends["sources"] = Outcome(1, b"ERROR: database sources differ.")


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (wrong_image, f"scheduler runs {OTHER}, not {TAG}. Wait"),
        (debugging, f"the scheduler has {docker.DEBUG}=1. Wait"),
        (no_logins, "with status 1: ERROR: database sources differ. Wait"),
    ],
)
def test_what_the_updaters_check_finds_is_told_with_what_to_do(change, words):
    site = Site()
    change(site)
    found = site.reason()
    assert words in found and found.endswith("changed a service by hand.")


@pytest.mark.parametrize(
    ("ends", "asked", "words"),
    [
        (Outcome(3, b"ERROR: observation incomplete; retry"), 43, "status 3: ERROR"),
        (Outcome(2, b"ERROR: diagnostics unavailable"), 1, "status 2: ERROR: diag"),
        (Outcome(1, b"Error response from daemon"), 43, "status 1: Error response"),
        (Outcome(126, b"not a command"), 43, "status 126"),
        (Outcome(timed_out=True), 43, "did not finish within its limit"),
    ],
)
def test_webs_own_check_by_its_exit_status(ends, asked, words):
    site = Site()
    site.ends["health"] = ends
    found = site.reason()
    assert "gave no answer" in found and words in found
    assert [call[4] for call in site.calls if len(call) == 7].count("health") == asked


def test_webs_own_failed_checks_are_told_by_name():
    site = Site()
    site.ends["health"] = checked(database=False, valkey=False)
    found = site.reason()
    assert "own check failed: database, valkey. See its log" in found
    assert identity("web")[:12] in found
    (note,) = site.notes  # of a long wait, once
    assert "for Stewardship's own check." in note


def test_webs_own_check_is_asked_again_until_it_is_well():
    site = Site()
    answers = iter([checked(valkey=False), Outcome(3), checked()])
    usual = site.end
    site.end = lambda kind, said, call: (
        ended(next(answers), call) if kind == "health" else usual(kind, said, call)
    )
    assert site.health() == [] and site.waits == 2


def test_the_longest_wait_leaves_time_for_everything_after_it():
    """``worker`` needs all the time there is, then ``web`` all of its own,
    on a server where each call takes 2 seconds."""
    site = Site()
    site.takes = 2.0
    site.states["worker"] = ("running", "starting", 0)
    site.later["worker"] = (138, ("running", "healthy", 0))
    site.ends["health"] = Outcome(3)
    assert "status 3" in site.reason()
    assert site.clock < site.limit - install_end.WEB_LEFT + 10
    assert install_end.WEB_LEFT >= install_end.LIMIT + 2 * docker.GRACE


# ``page`` and its advice.


def test_the_page_is_the_updaters_at_the_name_that_was_given():
    site = Site()
    url = site.call(install_end.page)
    assert url == f"https://{NAME}/admin/login"
    assert https.page_call("the page", url)
    assert site.calls == []


def test_the_advice_for_a_certificate_names_each_cause():
    advice = install_end.PAGE_ADVICE
    for words in ("DNS A record", "no AAAA record", "80 and 443", "hosting company"):
        assert words in advice
    assert advice.endswith(".") and advice.isprintable()


# ``handoff``.

SITE = f"https://{NAME}"
UNTIL = """\
Until that is done, the backups are only on this server and are lost with it, and no \
update installs itself. It needs your Google Workspace administrator."""
WIZARD = f"""\
1. On another computer, open {SITE}/admin/login and sign in with Google as {ADMIN}. If \
it does not open there, your hosting company's firewall may block ports 80 and 443.
2. Go through the setup wizard, {SITE}/admin/setup, to Finish setup. Do not skip its \
step Off-site backups. {UNTIL} You can also do it later: \
{SITE}/admin/system/integrations/backup/. After the wizard the site is in Testing: no \
Family gets an email.
"""
DRIVE = f"""\
1. Turn on backup copies to Google Drive: {SITE}/admin/system/integrations/backup/. \
{UNTIL}
"""
DONE = "The setup wizard is finished, and copies to Google Drive are on.\n"
RUNS = "All of Stewardship's services run, also any that somebody had stopped.\n"


def text(*before, start=1, done="", given=False):
    """The closing words: ``before`` are the steps that may be left out, and
    ``given`` is whether the Google client's file was given."""
    delete = f"""\
{start + 2}. Delete the Google sign-in client's file that you copied to this server. \
It holds a secret, and Stewardship has its own copy.
"""
    return f"""\
{done}What to do now, in this order:
{"".join(before)}\
{start}. Try a backup: on {SITE}/admin/system/health/, open Backups, choose Take a \
backup now, then Apply. After ten minutes, Backups must say "Last backup finished at" \
and a new time. If it does not after half an hour, ask for help.
{start + 1}. Have an uptime service on the Internet watch {SITE}/admin/login and its \
certificate.
{delete * given}\
{start + 2 + given}. Save these where you keep the backup's private key, never only on \
this server. A restore on another server needs them all:
- Public name: {NAME}
- Deployment ID: {UUID}
- Data folder: /opt/parishkit. Compose project: parishkit-stewardship
- Release (each update changes it): {TAG}, {IMAGE}
- A copy of the file /etc/parishkit/stewardship-deployment.yaml
Every month, install this server's own security updates, and Docker's, which Ubuntu \
may not install by itself; Stewardship updates only itself. Docker's stop the site \
for a few minutes, so choose a quiet time, and follow "Upgrading Docker Engine" in \
the Stewardship backup runbook."""


FIRST = text(WIZARD, start=3)


def rows(text):
    """How many lines ``text`` takes on a screen of 80 columns."""
    return sum(len(textwrap.wrap(line, 80)) for line in text.splitlines())


def test_the_whole_text_after_a_first_install():
    site = Site()
    site.used = "f"
    assert site.handoff() == FIRST
    give(site, install_questions.CLIENT)
    first = text(WIZARD, start=3, given=True)
    assert site.handoff() == first and rows(first) <= 31


def give(site, *names):
    """Have the files of these questions given in this run."""
    for name in names:
        site.given[name] = Answer({"secret": SECRET}, "shown", "f" * 64)


def repair(**files):
    site = Site(release=TAG)
    give(site, *files)
    return site


@pytest.mark.parametrize(("make", "first"), [(Site, ""), (repair, RUNS)])
def test_what_is_done_is_left_out_after_either_kind_of_run(make, first):
    """A first install's site may have been set up before this run (#3681),
    and a repair may be the first run that gets to the closing words."""
    site = make()
    assert site.handoff() == first + text(done=DONE)
    site.offsite = "f"
    assert site.handoff() == first + text(DRIVE, start=2)
    # Whatever is no clear yes counts as not finished.
    for said in ("f", "", "true"):
        site.used = said
        assert site.handoff() == first + FIRST


def test_after_a_repair_what_changed_is_said():
    said = repair(google_oauth=1, backup_key=1).handoff()
    assert f"Try it: sign in at https://{NAME}/admin/login." in said
    assert "The backup public key is in place again." in said


@pytest.mark.parametrize("make", [Site, repair])
@pytest.mark.parametrize("kind", ["in use", "find", "offsite", "settings"])
def test_a_question_without_an_answer_is_said_and_its_step_is_kept(make, kind):
    site = make()
    site.ends[kind] = Outcome(1, b"no such container")
    said = site.handoff()
    assert "are done already could not be found out (" in said
    wizard = kind in ("in use", "find")
    assert said.endswith(text(WIZARD, start=3) if wizard else text(DRIVE, start=2))


@pytest.mark.parametrize("make", [Site, repair])
@pytest.mark.parametrize("url", [LIVE, METRICS])
@pytest.mark.parametrize(
    ("answer", "words"),
    [
        (scripted(code=b"200"), "{} is only for the server's own use, but a visitor "),
        (scripted(code=b"502"), "{} is only for the server's own use, but a visitor "),
        (NO_CERTIFICATE, "Whether {} is closed to visitors could not be checked."),
    ],
)
def test_an_inner_address_that_is_not_closed_is_told_first(make, url, answer, words):
    site = make()
    site.host.curl.defaults[url] = answer
    said = site.handoff()
    assert said.startswith(words.format(url)) and said.count("visitor") == 1


def test_no_line_holds_a_secret():
    site = repair(google_oauth=1, backup_key=1)
    said = site.handoff() + "\n".join(site.notes)
    assert SECRET not in said and "f" * 64 not in said and "credential" not in said
    assert paths.SECRETS.pattern.search(said) is None


# What other code and the guides own.


def source(path):
    return (SOURCE / path).read_text(encoding="utf-8")


def test_the_pages_are_the_sites_own():
    urls = source("urls.py")
    system = source("admin_urls/system.py")
    assert 'path("admin/", include((admin_patterns, "admin")))' in urls
    assert 'path("setup", setup_views.setup, name="setup")' in urls
    assert paths.SETUP_PAGE == "/admin/setup" and paths.SIGN_IN == "/admin/login"
    assert 'path("login", authentication.login, name="login")' in urls
    assert 'path("system/health/", system_health_views.system_health' in urls
    assert paths.HEALTH_PAGE == "/admin/system/health/"
    assert '"system/integrations/<str:target>/",' in system
    assert paths.OFFSITE_PAGE == "/admin/system/integrations/backup/"
    assert '"backup": _("Off-site backups (Google Drive)")' in source(
        "accounts/integration_forms.py"
    )
    for path in paths.INNER:
        assert f'path("{path[1:]}", views.' in urls


def test_the_words_on_those_pages_are_the_sites_own():
    assert '_("Finish setup")' in source("accounts/setup_wizard.py")
    assert '_("Off-site backups (optional)")' in source("accounts/setup_wizard.py")
    dialog = source("accounts/templates/stewardship/components/confirm-dialog.html")
    assert '{% translate "Apply" %}' in dialog
    pages = "accounts/templates/stewardship/system-health-"
    assert '"Take a backup now"' in source(f"{pages}backup-button.html")
    assert '"Last backup finished at"' in source(f"{pages}panel-backups.html")
    assert '"backups": _("Backups")' in source("system_health.py")
    # The button is in the tile's details, which are closed until it is opened.
    tile = source(f"{pages}tile.html")
    assert tile.index("health-band") < tile.index("system-health-backup-now.html")


def test_the_guides_have_what_the_closing_words_say():
    backup, deployment = (
        (REPOSITORY / name).read_text(encoding="utf-8")
        for name in (
            "docs/guides/stewardship-backup-runbook.md",
            "docs/guides/stewardship-deployment-runbook.md",
        )
    )
    assert install_questions.RUNBOOK.startswith("the Stewardship backup runbook (")
    assert "\n#### Upgrading Docker Engine\n" in backup
    # What the runbook has the operators record, and nothing left out.
    kept = " ".join(
        deployment[deployment.index("Record the complete release image") :].split()
    )
    kept = kept[: kept.index("starts from them")]
    for words in (
        *("release image reference", "deployment UUID", "project name"),
        *("runtime root", "deployment YAML", "private key"),
    ):
        assert words in kept
