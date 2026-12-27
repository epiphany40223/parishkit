"""Stewardship's first start, and its start again (tier L, #3679).

``Site`` is a server that ``setup`` has finished, on the fake host, with a
fake Docker. Its one-offs do in small steps what the site's own commands do,
and refuse where those refuse (``test_the_fake_refuses_where_the_site_does``
holds that to their source); its ``up`` makes a container again only as
Compose does. A stop can come at any operation on a file and before any of
those steps. That the real programs take these calls is for a container and a
real server to show.
"""

import copy
import hashlib
import json
import re
from pathlib import Path

import pytest
from hosttools.fakefs import PowerCut
from hosttools.fakehost import FakeHost
from hosttools.fakeprogram import Outcome, ended

from parishkit.hosttools import hooks, install
from parishkit.hosttools.durable import leftover_of
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.questions import Answer
from parishkit.stewardship.host import docker, install_host, install_start, paths
from parishkit.stewardship.host.install_questions import ADMINISTRATOR, EMAIL, NAME

REPOSITORY = Path(__file__).resolve().parents[3]
SOURCE = REPOSITORY / "src/parishkit/stewardship"
FIXTURES = REPOSITORY / "tests/stewardship/fixtures"
GOLDEN = json.loads((FIXTURES / "production-compose.golden.json").read_text())
SERVICES = GOLDEN["services"]
ONLINE = [name for name in SERVICES if "profiles" not in SERVICES[name]]
D, ROOT = str(paths.DOCKER), paths.RUNTIME_ROOT
IMAGE, OTHER = (f"{docker.release.REPOSITORY}@sha256:{c * 64}" for c in "ab")
UUID, OTHER_UUID = (f"{c}f8fad5b-d9cb-469f-a165-70867728950e" for c in "01")
WHO = "-first@example.org"
OURS = {"mode": 0o600, "uid": 10001, "gid": 10001}
FIELDS = {"project": install_host.PROJECT, "root": str(ROOT)}
RELEASE = {"release": "stewardship-v1.30.0"}
RECORD, COMPOSE = paths.BOOTSTRAPPED, ROOT / "config/services/compose.json"
CLIENT, DATA = ROOT / "credentials/google_oauth/credential", paths.DATABASE_DATA
SECRET, NEW_SECRET = b'{"client_secret": "GOCSPX-a"}\n', b'{"client_secret": "b-c"}\n'
JOURNALS = [ROOT / f"credentials/{name}/.bootstrap-candidate" for name in "ab"]
ONE_OFF = "parishkit-stewardship-update"
PREFIX = (D, "compose", "-f", str(COMPOSE), "-p", "parishkit-stewardship")
UP = (*PREFIX, "up", "--detach", "--wait", "--wait-timeout", "900")
UP += ("--no-deps", "--pull", "never")
RUN = (*PREFIX, "run", "--name", ONE_OFF, "--no-deps", "-T")
SETTINGS = "/opt/parishkit/config/services"
PROVISION = ("--config", f"{SETTINGS}/database-provision.yaml")
PROVISION += ("--confirm-deployment", UUID)
BOOTSTRAP = (*RUN, "bootstrap", "bootstrap", "--config", f"{SETTINGS}/bootstrap.yaml")
IDENTITY = ("--deployment-id", UUID, f"--admin-email={WHO}")
STORES = (*UP, "postgres", "valkey")
STEPS = [
    (*RUN, "database-provision", "database-roles", *PROVISION),
    (*BOOTSTRAP, "--phase", "prepare", *IDENTITY),
    (*RUN, "migration"),
    (*RUN, "database-provision", "database-grants", *PROVISION),
    (*BOOTSTRAP, "--phase", "import", *IDENTITY),
]
WEB, AGAIN, CADDY = (*UP, "web"), (*UP, "--force-recreate", "web"), (*UP, "caddy")
REFUSED = "ERROR: offline command refused\nERROR: "


def identity(service):
    """The container ID the fake gives ``service``."""
    return hashlib.sha256(service.encode()).hexdigest()


def compose(image=IMAGE, twelve=False):
    """The site's Compose file, with its image; as before #3901, when all
    ``twelve`` credential installers were started, if so asked."""
    found = copy.deepcopy(GOLDEN)
    for name, service in found["services"].items():
        if twelve and name.startswith("credential-installer-"):
            service.pop("profiles", None)
    for service in found["services"].values():
        if "/stewardship@" in service["image"]:
            service["image"] = image
    return found


class Site:
    """See the module. ``stop`` is the step of a call before which the run is
    killed, and ``steps`` counts them; with ``outlives`` the command that ran
    then still goes on to its end. ``database`` is what is in the database,
    ``containers`` each service's: its settings, the client file it holds,
    whether it runs, and how often it was made. ``ends`` gives another end
    for a call that has this word in it. ``restore`` is what the database says
    of a restore; ``ready`` is whether its real server was waited for."""

    def __init__(self):
        self.boot(FakeHost())
        self.stop, self.steps, self.outlives = None, 0, False
        self.one_off, self.containers, self.ends = False, {}, {}
        self.loops = False  # Whether web is in Docker's restart loop.
        self.database, self.ready, self.restore = {}, False, "none"
        self.notes, self.waits, self.state = [], [], {**FIELDS, "install_id": UUID}
        self.host.plant_dir("/etc/cron.d")
        self.host.plant_dir("/opt")
        for name in ("config/deployment", "config/services", "run/persistent"):
            self.host.plant_dir(ROOT / name, 0o700, 10001, 10001)
        self.host.plant_dir(DATA, 0o700, 10001, 10001)
        self.host.plant(COMPOSE, json.dumps(compose()).encode(), **OURS)
        self.host.plant(CLIENT, SECRET, **OURS)

    def boot(self, host):
        """Go on with ``host``, whose programs a kill does not keep."""
        self.host = host
        self.host.programs[D] = self.docker

    def docker(self, argv, call):
        """Docker's calls, each only as the lock holder takes it."""
        assert install_start.holds(argv), argv
        assert not call.env and 0 < call.limit <= 3000
        self.waits.append(call.limit + call.grace)
        self.step()
        for word, outcome in self.ends.items():
            if word in " ".join(argv):
                return ended(outcome, call)
        self.outcome = Outcome(0)
        words = argv[1:]
        if "run" in words:
            does = self.run_one(words)
        elif "up" in words:
            does = self.up(words)
        else:
            does = getattr(self, words[0])(words)
        for _ in does:
            try:
                self.step()
            except PowerCut:
                for _ in does if self.outlives else ():
                    pass
                raise
        return ended(self.outcome, call)

    def step(self):
        """One moment of a call, at which the run may be killed."""
        self.steps += 1
        if self.steps - 1 == self.stop:
            raise PowerCut("killed inside a call")

    def says(self, text):
        self.outcome = Outcome(0, f"{text}\n".encode())

    def fails(self, text, status=1):
        self.outcome = Outcome(status, text.encode())

    def rm(self, words):
        self.one_off = False
        yield

    def compose(self, words):
        """``config --services``, after a warning."""
        assert words[-2:] == ("config", "--services")
        services = json.loads(self.host.read(COMPOSE))["services"]
        listed = [name for name in services if "profiles" not in services[name]]
        self.says("\n".join(['level=warning msg="not set"', *listed]))
        yield

    def ps(self, words):
        """The running container of a service."""
        (name,) = [word.split("=")[-1] for word in words if ".service=" in word]
        there = self.runs(name)
        if self.loops and name == "web" and "status=running" in words:
            there = False
        self.says(identity(name) if there else "")
        yield

    def exec(self, words):
        """The wait for the database, a question of it, or the hash of web's
        client file."""
        if "pg_isready" in words:
            assert identity("postgres") in words and self.runs("postgres")
            self.ready = True
        elif "psql" not in words:
            assert words[1:] == (identity("web"), "sha256sum", str(CLIENT))
            assert not self.loops, "Docker refuses this in a restart loop"
            held = hashlib.sha256(self.containers["web"]["file"]).hexdigest()
            self.says(f"{held}  {CLIENT}")
        else:
            assert identity("postgres") in words and self.runs("postgres")
            assert self.ready, "The temporary server may still be the one there"
            session = words[words.index("--env") + 1]
            assert "default_transaction_read_only=on" in session
            assert "statement_timeout=" in session and "ON_ERROR_STOP=1" in words
            assert words[words.index("-d") + 1] == "stewardship"
            table = "stewardship_system_configuration"
            assert f"public.{table}" in words[-1]
            if "to_regclass" in words[-1]:
                self.says("t" if self.database.get("tables") else "f")
            elif not self.database.get("tables"):
                self.fails(f'ERROR: relation "public.{table}" does not exist')
            elif words[-1] == install_start.RESTORE:
                self.says(self.restore)
            else:
                self.says(self.database.get("settings", "none"))
        yield

    def runs(self, name):
        return self.containers.get(name, {}).get("runs", False)

    def up(self, words):
        """Compose's ``up``, a service at a time."""
        given = [word for word in words[words.index("never") + 1 :]]
        again = "--force-recreate" in given
        wanted = json.loads(self.host.read(COMPOSE))["services"]
        for name in [word for word in given if not word.startswith("--")]:
            assert "profiles" not in wanted[name], name
            one = self.containers.setdefault(name, {"made": 0, "runs": False})
            if again or one.get("settings") != wanted[name]:
                one.update(settings=wanted[name], runs=False, made=one["made"] + 1)
                yield
            if not one["runs"]:
                # An online service starts only once the bootstrap is done.
                if name not in ("postgres", "valkey") and self.record() != "done":
                    self.fails(f" Container {name}  Starting\ncontainer {name} exited")
                    return
                one.update(runs=True, file=self.host.read(CLIENT))
            if name == "postgres" and not self.host.names(DATA):
                self.host.plant(DATA / "18/docker/PG_VERSION", b"18\n", **OURS)
            yield

    def record(self):
        """The state in the bootstrap's record; "done" for the last."""
        there = self.host.read(RECORD)
        state = there and json.loads(there)["state"]
        return "done" if state == "materialized" else state

    def write(self, state, words):
        """The bootstrap's record, as ``bootstrap._marker`` writes it."""
        who = words[-1].removeprefix("--admin-email=")
        fields = {"admin": who, "deployment": UUID, "state": state, "version": 1}
        self.host.plant(RECORD, json.dumps(fields).encode(), **OURS)

    def run_one(self, words):
        """A one-off of a service: Docker's own refusal, the startup lock's,
        then the command's."""
        if self.one_off:
            self.fails("Conflict. The container name is in use", 125)
            return
        self.one_off = True
        yield
        assert self.runs("postgres") and self.runs("valkey")
        if set(ONLINE) - {"postgres", "valkey"} & set(filter(self.runs, ONLINE)):
            self.fails(f"{REFUSED}Offline and online services cannot overlap.", 2)
            return
        name = "prepare" if "prepare" in words else "import"
        if "bootstrap" not in words:
            name = words[words.index("-T") + 2] if "--config" in words else "migrate"
        yield from getattr(self, name.replace("-", "_").replace("import", "imports"))(
            words
        )

    def refuses(self, *needed):
        """Whether a command of the database refuses: once its settings are
        there, without a recent backup, or before its turn."""
        if "settings" in self.database:
            self.fails(f"{REFUSED}Configured upgrades require upgrade admission.", 2)
        elif not self.database.keys() >= set(needed):
            self.fails(f"{REFUSED}Database roles must be provisioned.", 2)
        else:
            return False
        return True

    def database_roles(self, words):
        """A repeat succeeds, as the site's own does since #3682: before, it
        signed in as each login, which the rendered rules reject from there."""
        if not self.refuses():
            yield  # One transaction.
            self.database["roles"] = True
            yield

    def prepare(self, words):
        if self.record() not in (None, "provisioning"):
            self.fails(f"{REFUSED}This deployment has already been initialized.", 2)
            return
        self.write("provisioning", words)
        yield
        for journal in JOURNALS:
            self.host.plant(journal, b"key", **OURS)
            yield
            self.host.plant(journal.with_name("credential"), b"key", **OURS)
            yield

    def migrate(self, words):
        if not self.refuses("roles"):
            for at in range(3):
                self.database["tables"] = max(self.database.get("tables", 0), at + 1)
                yield

    def database_grants(self, words):
        if not self.refuses("roles", "tables"):
            yield
            self.database["grants"] = True
            yield

    def imports(self, words):
        state = self.record()
        if state in (None, "done") or not self.database.get("grants"):
            self.fails(f"{REFUSED}Bootstrap provisioning must precede it.", 2)
            return
        if state == "provisioning":
            assert all(map(self.host.read, JOURNALS))
            yield
            self.database["settings"] = UUID  # Committed here, before the rest.
            yield
            self.database["keys"] = True
            yield
            self.write("retiring_journals", words)
            yield
        for journal in JOURNALS:
            if self.host.read(journal):
                self.host.durable().remove(journal)
            yield
        self.write("materialized", words)
        yield

    def run(self):
        """Run the hook as the installer does; ``killed`` if it was."""
        self.ready = False
        context = hooks.Context(
            run_id="run-1",
            running=None,
            target=hooks.Release("stewardship-v1.30.0", "1.30.0", IMAGE),
            state=dict(self.state),
            record=None,
            run=self.host.run,
            report=None,
            note=self.notes.append,
            store=self.host.durable(),
            clock=self.host.now,
        )
        answers = {NAME: Answer("x.org", "x"), ADMINISTRATOR: Answer(WHO, WHO)}
        try:
            return install_start.first_start(context, answers)
        except PowerCut:
            self.boot(self.host.killed())
            self.stop = None
            return "killed"
        finally:
            assert not self.host._handles
            told = " ".join([*self.notes, *(str(c.argv) for c in self.host.calls)])
            for secret in (SECRET, NEW_SECRET):
                assert hashlib.sha256(secret).hexdigest() not in told
                assert json.loads(secret)["client_secret"] not in told

    def failure(self):
        """Why the hook failed, in the installer's own bounds."""
        with pytest.raises(HookFailed) as failed:
            self.run()
        text = str(failed.value)
        assert text.isprintable() and len(text) <= install.REASON
        assert not re.search(r"\.\.|  ", text) and "GOCSPX" not in text
        assert text.endswith(".") is bool(failed.value.advice)
        return text

    def end(self):
        """All that a run leaves: the files, but an atomic write's leftover,
        the database, and the containers, but how often each was made."""
        files = {}

        def walk(path, shape):
            kind, *rest = shape
            if leftover_of(path.name) is not None:
                return
            if kind == "dir":
                *rest, inside = rest
                for name, child in inside:
                    walk(path / name, child)
            files[str(path)] = (kind, *rest[:4])

        walk(ROOT.parent.parent, self.host.snapshot())
        made = {k: {**v, "made": 0} for k, v in self.containers.items()}
        return files, self.database, made, self.one_off

    def commands(self):
        """The calls that start or run something."""
        argvs = [call.argv for call in self.host.calls]
        return [argv for argv in argvs if "up" in argv or "run" in argv]


AFTER_WEB = [name for name in ONLINE if name not in docker.ALONE]
OTHERS = (*UP, *AFTER_WEB)
FIRST = [STORES, *STEPS, WEB, OTHERS, CADDY]


def done():
    """A site that was started, and is now installed."""
    site = Site()
    site.run()
    site.state |= RELEASE
    site.host.calls.clear()
    site.notes.clear()
    site.waits.clear()
    return site


def replaced():
    """An installed site whose Google client a repair has just replaced."""
    site = done()
    site.host.plant(CLIENT, NEW_SECRET, **OURS)
    return site


def stops(make):
    """What an uninterrupted run of the site ``make`` gives ends as, and
    every place where a run of it can stop."""
    site = make()
    began, files = site.steps, len(site.host.operations)
    site.run()
    found = [("a file", at) for at in range(files, len(site.host.operations))]
    for where in ("a call", "a call that goes on"):
        found += [(where, at) for at in range(began, site.steps)]
    return site.end(), found


CASES = [
    pytest.param(make, stop, end, id=f"{make.__name__}-{stop[0]}-{stop[1]}")
    for make in (Site, replaced)
    for end, found in [stops(make)]
    for stop in found
]


# A first start, and one that goes on.


def test_a_first_start_makes_the_runtime_guides_calls_in_its_order():
    site = Site()
    site.run()
    assert site.commands() == FIRST
    assert set(site.containers) == set(ONLINE)
    assert all(one["runs"] and one["made"] == 1 for one in site.containers.values())
    assert site.record() == "done" and not site.one_off
    assert site.host.read(paths.BACKUP_CRON) is not None
    # How long it can take is said once, before the first wait.
    first, *waits, cron = site.notes
    assert "but up to 50 on a slow server" in first
    assert len(waits) == len(FIRST) and "backups now start" in cron
    assert all(re.fullmatch(r"Now [^.]+\.", each) for each in waits)


@pytest.mark.parametrize("twelve", [False, True])
def test_the_sites_own_file_says_which_services_start(twelve):
    """An installer newer than its image, as in the test of a whole install
    of a branch: the health check looks at the same list (#3901)."""
    file, site = compose(twelve=twelve), Site()
    site.host.plant(COMPOSE, json.dumps(file).encode(), **OURS)
    site.run()
    started = {name for name, one in site.containers.items() if one["runs"]}
    wanted = {name for name, one in file["services"].items() if "profiles" not in one}
    assert started == wanted
    installers = [name for name in started if name.startswith("credential-inst")]
    assert len(installers) == (12 if twelve else 3)
    stores, web, others, caddy = [argv for argv in site.commands() if "up" in argv]
    assert (stores, web, caddy) == (STORES, WEB, CADDY)
    assert set(others[len(UP) :]) == wanted - set(docker.ALONE)


@pytest.mark.parametrize("repair", [False, True])
@pytest.mark.parametrize(
    ("listed", "words"),
    [
        ([], "listing Stewardship's services gave none"),
        (docker.ALONE, "does not start a whole site, so nothing was started"),
        (AFTER_WEB, "does not start a whole site, so nothing was started"),
        ([*ONLINE, "migration"], "would also run migration, so nothing was started"),
    ],
)
def test_a_list_that_is_no_whole_site_starts_nothing(listed, words, repair):
    site = done()
    if not repair:
        del site.state["release"]
    site.ends["config --services"] = Outcome(0, "\n".join(listed).encode())
    assert words in site.failure()
    assert site.commands() == []


@pytest.mark.parametrize(("make", "stop", "end"), CASES)
def test_a_run_killed_at_any_moment_is_finished_by_the_next(make, stop, end):
    site = make()
    where, at = stop
    if where == "a file":
        site.host.cut_at = at
    else:
        site.stop, site.outlives = at, where != "a call"
    assert site.run() == "killed"
    site.run()
    assert site.end() == end
    assert site.containers["caddy"]["made"] == 1
    # And nothing is left for a third but to look.
    made = copy.deepcopy(site.containers)
    site.host.calls.clear()
    site.run()
    assert site.end() == end and site.containers == made
    assert site.commands() == [STORES, WEB, OTHERS, CADDY]


def test_an_import_that_outlived_its_run_is_removed_before_the_record_is_read():
    site = done()
    del site.state["release"]
    plant(RECORD, says(state="provisioning"))(site)
    removes = site.rm

    def ends_first(words):
        plant(RECORD, says())(site)
        return removes(words)

    site.rm = ends_first
    site.run()
    assert site.commands() == [STORES, WEB, OTHERS, CADDY]


@pytest.mark.parametrize("argv", FIRST)
@pytest.mark.parametrize(
    ("outcome", "words"),
    [
        (
            Outcome(1, b"Creating\n" * 99 + b"ERROR: one\nERROR: two.\n"),
            "ERROR: one ERR",
        ),
        (Outcome(1), "it exited with status 1"),
        (Outcome(0, b"One\n", timed_out=True), "it did not finish within its limit"),
    ],
)
def test_a_call_that_fails_stops_the_run_and_the_next_goes_on(argv, outcome, words):
    site = Site()
    site.ends[" ".join(argv)] = outcome
    text = site.failure()
    assert words in text and "installer again: it goes on from here." in text
    # A command's container is removed, so only a start's can be looked at.
    assert ("sudo docker logs NAME" in text) == (argv not in STEPS)
    assert ("no data that could be lost" in text) == (argv == STORES)
    assert site.commands() == FIRST[: FIRST.index(argv) + 1]
    assert not site.one_off
    site.ends.clear()
    site.run()
    assert site.end() == WHOLE


WHOLE = stops(Site)[0]


# A repair.


def test_a_repair_of_a_site_that_runs_changes_nothing():
    site = done()
    before = site.host.snapshot(), copy.deepcopy(site.containers)
    site.run()
    assert (site.host.snapshot(), site.containers) == before
    assert site.commands() == [STORES, WEB, OTHERS, CADDY]
    assert "also starts any part of the site" in site.notes[0]


def made(site):
    """The services whose container was made again."""
    return [name for name, one in site.containers.items() if one["made"] > 1]


def test_a_repair_makes_web_again_for_another_google_client_and_no_other():
    site = replaced()
    site.run()
    assert site.commands() == [STORES, AGAIN, OTHERS, CADDY]
    assert made(site) == ["web"] and site.containers["web"]["file"] == NEW_SECRET
    assert any("with the new Google sign-in client" in note for note in site.notes)


@pytest.mark.parametrize("loops", [False, True])
def test_a_web_that_is_stopped_or_restarts_is_not_asked(loops):
    """It reads the file anew at each start, and nothing can run in it."""
    site = replaced()
    site.loops, site.containers["web"]["runs"] = loops, loops
    site.run()
    assert site.commands() == [STORES, WEB, OTHERS, CADDY] and made(site) == []


def test_a_client_that_is_gone_from_the_disk_makes_nothing_again():
    site = done()
    gone(CLIENT)(site)
    site.run()
    assert site.commands() == [STORES, WEB, OTHERS, CADDY]


@pytest.mark.parametrize(
    "outcome",
    [Outcome(0), Outcome(0, b"no hash\n"), Outcome(1), Outcome(timed_out=True)],
)
def test_a_client_that_cannot_be_compared_makes_nothing_again(outcome):
    site = done()
    site.ends["sha256sum"] = outcome
    assert "comparing the Google sign-in client" in site.failure()
    assert site.commands() == [STORES]


# What is refused before anything starts.


def says(**fields):
    """A bootstrap's record with these ``fields`` changed."""
    ours = {"version": 1, "deployment": UUID, "admin": WHO, "state": "materialized"}
    return json.dumps({**ours, **fields}).encode()


def gone(path):
    """Take ``path`` and all in it away."""

    def change(site):
        parent = site.host.root
        for part in path.parts[1:-1]:
            parent = parent.entries[part]
        del parent.entries[path.name]

    return change


def empty(site):
    gone(DATA)(site)
    site.host.plant_dir(DATA, 0o700, 10001, 10001)


def plant(path, data):
    return lambda site: site.host.plant(path, data, **OURS)


def link(path):
    def change(site):
        gone(path)(site)
        site.host.plant_link(path, "/srv")

    return change


LOST = "is missing or cannot be read"
WRONG = "Do not delete or change anything"


@pytest.mark.parametrize("repair", [False, True])
@pytest.mark.parametrize(
    ("change", "words"),
    [
        (gone(ROOT), LOST),
        (link(ROOT), LOST),
        (gone(DATA), LOST),
        (empty, "the database's folder is empty"),
        (
            lambda site: (empty(site), plant(RECORD, says(state="provisioning"))(site)),
            "the database's folder is empty",
        ),
        (gone(RECORD.parent), LOST),
        (link(RECORD), LOST),
        (gone(COMPOSE), "it has no config/services/compose.json"),
        (plant(COMPOSE, b"{"), "compose.json cannot be read"),
        (plant(COMPOSE, b"[]"), "compose.json cannot be read"),
        (plant(COMPOSE, json.dumps(compose(OTHER)).encode()), f"release ({OTHER})"),
        (plant(RECORD, says(deployment=OTHER_UUID)), f"it says 1, {OTHER_UUID}"),
        (plant(RECORD, says(admin="b@example.org")), "b@example.org (materialized)"),
        (plant(RECORD, says(version=2)), "is not this site's"),
        (plant(RECORD, says(more="x")), "is not this site's"),
        (plant(RECORD, says(state="other")), "(other)"),
        (plant(RECORD, says(state=None)), "(None)"),
        (plant(RECORD, says(state=[])), "([])"),
        (plant(RECORD, b""), "cannot be read"),
        (plant(RECORD, b"[]"), "cannot be read"),
        (plant(RECORD, b"{}"), "cannot be read"),
        (lambda site: site.state.update(root="/srv/x"), "is in /srv/x, not in /opt"),
    ],
)
def test_what_does_not_fit_starts_nothing(change, words, repair):
    site = done()
    if not repair:
        del site.state["release"]
    change(site)
    before = site.host.snapshot(), copy.deepcopy(site.containers)
    text = site.failure()
    assert words in text and (LOST in text or WRONG in text)
    assert "so nothing was started" in text
    assert (site.host.snapshot(), site.containers) == before
    assert site.commands() == []


@pytest.mark.parametrize(
    "change",
    [
        gone(RECORD),
        plant(RECORD, says(state="provisioning")),
        plant(RECORD, says(state="retiring_journals")),
    ],
)
def test_a_repair_goes_on_only_with_a_finished_bootstrap(change):
    site = done()
    change(site)
    assert "says that it never ended (" in site.failure()
    assert site.commands() == []


@pytest.mark.parametrize(
    ("state", "database", "words"),
    [
        (None, {"tables": 3, "settings": UUID}, "missing, and the database has its"),
        ("retiring_journals", {"tables": 3}, "and the database has no settings"),
        ("materialized", {"tables": 3}, "and the database has no settings"),
        ("materialized", {}, "and the database has no settings"),
        *(
            (state, {"tables": 3, "settings": OTHER_UUID}, "is of another site (1f8f")
            for state in (None, "provisioning", "retiring_journals", "materialized")
        ),
    ],
)
def test_a_database_that_does_not_fit_the_record_goes_no_further(
    state, database, words
):
    site = done()
    del site.state["release"]
    site.database = dict(database)
    gone(RECORD)(site) if state is None else plant(RECORD, says(state=state))(site)
    text = site.failure()
    assert words in text and WRONG in text and "so nothing more was started" in text
    assert site.commands() == [STORES] and site.database == database


@pytest.mark.parametrize("repair", [False, True])
@pytest.mark.parametrize(
    ("answer", "words"),
    [
        ("loaded", 'with the same options and --from 7, as "Scripted same-host rest'),
        ("loaded", 'by hand, start step 7 of "Restore for real" there again. When the'),
        ("review", 'as step 8 of "Restore for real" in the Stewardship backup'),
    ],
)
def test_a_restore_that_is_not_finished_goes_no_further(answer, words, repair):
    """The site would send again what it sent before."""
    site = done()
    if not repair:
        del site.state["release"]
    site.restore, before = answer, (site.host.snapshot(), copy.deepcopy(site.database))
    text = site.failure()
    assert words in text and "nothing in the database was changed" in text
    assert site.commands() == [STORES]
    assert (site.host.snapshot(), site.database) == before


NO_ANSWER = [
    (question, outcome)
    for question in ("to_regclass", "min(id::text)", "restore_begin")
    for outcome in (
        *(Outcome(0), Outcome(0, b"maybe\n"), Outcome(2, b"FATAL: no\n")),
        *(Outcome(0, b"t\nt\n"), Outcome(timed_out=True)),
    )
]


@pytest.mark.parametrize(
    ("question", "outcome"),
    [*NO_ANSWER, ("pg_isready", Outcome(124, b"FATAL: no\n"))],
)
def test_a_database_that_gives_no_clear_answer_goes_no_further(question, outcome):
    new = question != "restore_begin"  # Asked only once the bootstrap is done.
    site = Site() if new else done()
    site.database.setdefault("tables", 1)  # An earlier run's.
    site.ends[question] = outcome
    text = site.failure()
    assert "gave no clear answer: " in text
    assert ("FATAL: no" in text) == (outcome.output == b"FATAL: no\n")
    assert ("no data that could be lost" in text) == new
    assert site.commands() == [STORES]


def test_two_databases_or_none_are_no_answer():
    for said in (b"", f"{identity('a')}\n{identity('b')}\n".encode()):
        site = Site()
        site.ends["service=postgres"] = Outcome(0, said)
        assert "containers of postgres run, not one" in site.failure()
        assert site.commands() == [STORES]


# What the calls are, and whose facts these are.


def test_every_wait_has_a_limit_and_the_hooks_covers_them_all():
    for site, commands in ((Site(), 5), (replaced(), 0)):
        site.run()
        long = [wait for wait in site.waits if wait != 70]
        assert long == [3010, *[1810] * commands, 3010, 3010, 3010]
        assert sum(site.waits) <= install_start.LIMIT


@pytest.mark.parametrize(
    "argv",
    [
        (*UP, "--force-recreate", "caddy"),
        (*UP, "--force-recreate"),
        UP,
        (*UP[:-2], "web"),
        (*STEPS[2], "--users-upgrade-base"),
        (*STEPS[3], "--after-restore", "20260101T000000Z"),
        (*STEPS[1][:-1], "--admin-email", WHO),
        (*STEPS[1][:-1], "--admin-email=a@b.org --phase import"),
        tuple(each.replace("compose.json", "compose-slack.json") for each in WEB),
        ("/usr/bin/bash", "-c", " ".join(WEB)),
        # The services from the file: no one-shot command, none that starts by
        # itself, no option and nothing that is no name.
        *((*UP, "worker", name) for name in (*docker.ONE_SHOTS, *docker.ALONE)),
        *((*UP, name, "worker") for name in (*docker.ONE_SHOTS, *docker.ALONE)),
        *((*UP, "worker", word) for word in ("--build", "", "a b", "../x", "A")),
        (D, "compose", "down"),
    ],
)
def test_the_lock_holder_takes_no_other_call(argv):
    assert all(map(install_start.holds, (*FIRST, AGAIN)))
    assert not install_start.holds(argv)


def test_every_address_the_question_takes_can_be_in_a_call():
    for address in (WHO, "--phase@example.org", "a=b'{}$x`|@example.org"):
        assert EMAIL.fullmatch(address)
        assert docker.valid("email", address, "it") == address


def test_every_service_option_and_path_is_the_sites_own():
    assert GOLDEN["name"] == FIELDS["project"]
    # No service brings another with it, so ``--no-deps`` leaves none out.
    assert not any("depends_on" in service for service in SERVICES.values())
    # Each service is one that starts by itself, one that starts with the
    # others, a one-shot command, or an installer that is not started (#3901).
    assert set(docker.ALONE) < set(ONLINE)
    assert re.fullmatch(docker.FIELDS["others"], "\0".join(AFTER_WEB))
    idle = set(SERVICES) - set(ONLINE) - set(docker.ONE_SHOTS)
    assert len(idle) == 9
    assert all(name.startswith("credential-installer-") for name in idle)
    assert not set(docker.ONE_SHOTS) & set(ONLINE)
    assert set(docker.ONE_SHOTS) < set(SERVICES)
    allowed = (SOURCE / "cli.py").read_text()
    for argv in STEPS:
        service, *command = argv[argv.index("-T") + 1 :]
        assert SERVICES[service]["profiles"] == [service]
        theirs = SERVICES[service]["command"]
        if not command:
            assert theirs[0] == "migrate"
            continue
        # The service's own settings file, and only options of the command.
        assert command[1:3] == theirs[1:3]
        (listed,) = re.findall(rf'(?m)^    "{command[0]}": {{(.*)}},$', allowed)
        for word in command[1:]:
            if word.startswith("--"):
                option = word.split("=")[0][2:].replace("-", "_")
                assert f'"{option}"' in listed
    assert 'choices=["prepare", "import"]' in allowed
    # The one file of ``web`` that a repair replaces, at one path in both; no
    # other service that runs all the time holds that file itself.
    holders = [
        name
        for name in ONLINE
        for mount in SERVICES[name]["volumes"]
        if mount["source"] == mount["target"] == str(CLIENT)
    ]
    assert holders == ["web"]
    data = SERVICES["postgres"]["volumes"][0]["source"]
    assert data == str(DATA)
    environment = SERVICES["postgres"]["environment"]
    assert environment["POSTGRES_DB"] == install_host.DATABASE


def test_the_wait_asks_the_health_checks_question_over_tcp():
    """The temporary server of PostgreSQL's image listens on no address, while
    the one that Compose starts keeps the image's own setting, all of them."""
    postgres = SERVICES["postgres"]
    fields = {"container": identity("postgres"), "database": install_host.DATABASE}
    call = docker.argv("ready", install_start.CALLS, **fields)
    asked = call[call.index("pg_isready") :]
    _, *theirs = postgres["healthcheck"]["test"]
    assert list(asked) == [*theirs, "-h", "127.0.0.1"]
    assert "listen_addresses" not in " ".join(postgres["command"])
    assert int(call[call.index("timeout") + 1]) < docker.QUERY


def test_the_question_of_a_restore_is_the_sites_own():
    """Its names and forms are those of ``pk-restore`` and the site's models.
    That PostgreSQL takes it is for a container to show."""
    asked = install_start.RESTORE
    script = (REPOSITORY / "tools/stewardship-ops/pk-restore").read_text()
    script = script.replace("\\", "")  # Its quotes inside quotes.
    for text in (
        "coalesce(obj_description('public'::regnamespace, 'pg_namespace'), '')",
        """ AT TIME ZONE 'UTC', 'YYYYMMDD"T"HH24MISS"Z"') = """,
    ):
        assert text in asked and text in script
    # The comment has the set's name second. The load writes it, and only later
    # is the review of the set of that name begun.
    assert '\nloaded_marker="pk-restore:$set_name:$manifest_sha"\n' in script
    load = script.index('COMMENT ON SCHEMA public IS \'%s\';n" "$loaded_marker"')
    begin = script.index('\noneoff "restore-begin" admin-recovery restore-begin')
    assert load < begin < script.index('--backup-at "$set_name"\n', begin)
    for file, name, form in (
        ("campaigns/runtime_models.py", "stewardship_runtime_transition", '= "{}"'),
        ("campaigns/runtime_models.py", "action", "    {} = models.CharField("),
        ("campaigns/runtime_models.py", "backup_at", "    {} = UTCDateTimeField("),
        ("campaigns/restore_review.py", "restore_begin", 'action="{}",'),
        ("accounts/runtime_models.py", "stewardship_system_configuration", '= "{}"'),
        ("accounts/runtime_models.py", "restore_review_required", "    {} = models.B"),
    ):
        assert form.format(name) in (SOURCE / file).read_text()
        assert re.search(rf"\b{name}\b", asked)


def test_the_commands_are_the_runtime_guides():
    text = (REPOSITORY / "docs/guides/stewardship-runtime.md").read_text()
    text = text.partition("## First database and application startup")[2]
    theirs = re.findall(r"(?m)^\d\. `(?:up|run) ([^`]*)`", text)
    values = {
        "PROVISION_CONFIG": PROVISION[1],
        "BOOTSTRAP_CONFIG": f"{SETTINGS}/bootstrap.yaml",
        "UUID": UUID,
        "--admin-email EMAIL": f"--admin-email={WHO}",
    }
    for old, new in values.items():
        theirs = [each.replace(old, new) for each in theirs]
    assert theirs[0] == "--detach --wait postgres valkey"
    ours = [" ".join(argv[argv.index("-T") + 1 :]) for argv in STEPS]
    assert [f"--rm {each}" for each in ours[:4]] == theirs[1:5]
    assert "Repeat the bootstrap command with `--phase import`" in text
    assert ours[4] == ours[1].replace("prepare", "import")


def test_the_fake_refuses_where_the_site_does():
    """The site's modules load the database's driver, which no host test may,
    so their text is read."""

    def source(name):
        return re.sub(r"\s+", " ", (SOURCE / name).read_text())

    bootstrap = source("bootstrap.py")
    # The record: its fields and states, and who refuses which.
    for text in (
        '"version": 1, "deployment": str(self.deployment_id), "admin": self.admin',
        'if record == expected | {"state": "materialized"}: raise ConfigError(',
        'if existing and record == expected | {"state": "retiring_journals"}: return',
        'if record != expected | {"state": "provisioning"}: raise ConfigError(',
        "else: if existing: raise ConfigError(",
        "_marker(layout, identity, existing=True)",
    ):
        assert text in bootstrap
    # The import commits, and only then changes the record, twice.
    order = [
        "prepare_initial_configuration( store,",
        "initialize_key_inventories( *(",
        '_json(identity.document() | {"state": "retiring_journals"})',
        "_retire_journals(layout, identity, lease) lease",
        '_json(identity.document() | {"state": "materialized"})',
    ]
    places = [bootstrap.index(text) for text in order]
    assert places == sorted(places)
    # The three commands want a backup once the settings are there.
    row = "SELECT EXISTS(SELECT 1 FROM"
    provisioning = source("database_provisioning.py")
    for text in (provisioning, source("operator_commands.py")):
        assert "to_regclass('public.stewardship_system_configuration')" in text
        assert row in text and "require_recent_backup(cursor)" in text
    assert "_admit_operator(cursor, configuration, marker, initial=True)" in (
        provisioning
    )
    assert "_admit_operator( cursor, configuration, marker, initial=False" in (
        provisioning
    )
    # The deployment's ID is the row's, which there is one of.
    assert '{"id": self.deployment_id} if self.deployment_id' in source(
        "accounts/configuration_installation.py"
    )
    model = source("accounts/runtime_models.py")
    assert 'db_table = "stewardship_system_configuration"' in model
    assert 'name="system_configuration_singleton"' in model


def test_the_hook_is_the_installers():
    assert install.HOOKS[install_start.first_start.__name__].changes
