"""A fake Docker, with the programs Stewardship's hooks run beside it.

``DockerHost`` is Stewardship's fake host with the Docker client, bash,
jq and find of ``docker.CALLS``, each call's argument list read here in
its own words, not through that table. ``FakeDocker`` holds what the
server has: the images (``Image``), the registry's, the running
containers by service, those stopped, what each was started with
(``env``) and when, if by a call here (``began``), each one's health
(``health``, healthy if not named), the one-off, the project's one-off
containers (``one_offs``, until a wait ends them) and what each image
says it is (``versions``); ``ends`` scripts how a kind of call ends
instead (an ``Outcome``), ``done`` lists the kinds called and ``limits``
each kind's limit and grace. The upgrade's host half is a fake too: it
writes ``reports`` in its progress file (none for None), the services
then run as its last phase and outcome say (all on the target once it is
online; ``web`` stopped is kept in
``down``, which ``start all`` starts again), and it ends as ``half``
says, or by its outcome. Its last checks alone (#3664) change nothing here
and write ``checks``.
``update-notice`` is one too (#3590): ``notices`` keeps each start's
facts, where it ran and the one-off's service, ``replies`` says by image
how it answers ("sent" if not named; an ``Outcome`` for another end), and
``told`` are the runs it told of, which it tells no more. ``restarting``
are services in Docker's restart loop: plain ``ps`` lists them, ``exec``
into one is refused, and a one-off gets its address between restarts, as a
real Docker does.
``schema-fingerprint`` is one too (#3591): ``schema`` holds the live
database's objects by kind, and ``read_by`` the images that read it, each
of which says it is the release ``versions`` names.
It shows what the hooks ask and how they read the answers; that the real
Docker, bash and psql take these calls is a container's to show.

This module is part of the fake host's harness, held to the structural
rules.
"""

import hashlib
import json
from dataclasses import dataclass, field

from hosttools.fakeprogram import Outcome, ended

from parishkit.hosttools.layout import ROOT
from parishkit.hosttools.output import timestamp
from parishkit.stewardship.host import docker, paths

from .stewardshiphost import StewardshipHost

PROJECT = "parish"
APP = ROOT / "srv" / "app"
COMPOSE = str(APP / "config" / "services" / "compose.json")
BACKUPS = str(APP / "backups")
DATA = ROOT / "var" / "lib" / "docker"
# A schema's objects, as every release here publishes them (``test_update``).
SCHEMA = {
    "columns": {"stewardship_a.id": "1" * 64, "stewardship_a.name": "2" * 64},
    "migrations": {"stewardship.0001_initial": "3" * 64},
}
SERVICES = "postgres\nweb\nscheduler\nworker\nmail-dispatch\n"
BUSY_SQL = b"SELECT 'predeploy: blocking=...';"
CHECK_SQL = b"SELECT everything_matches;"
SCRIPTS = {
    docker.HOST_HALF: b"progress_contract=1\n",
    docker.PRUNE: b"# prunes\n",
    docker.BUSY: BUSY_SQL,
}
FAILED = Outcome(1, b"Cannot connect to the Docker daemon\n")
# ``update-notice``'s words and statuses, and the log it writes beside.
REPLIES = {"sent": 0, "refused": 2, "undelivered": 3, "already told": 4}
REPLIES["unconfirmed"] = 5
NOTICE_LOG = '{"event": "task_failed", "notice_failure": "email_unavailable"}'
# What the host half reports of a good upgrade (HT-R-047).
GOOD = (
    *("contract=1", "phase=prepare", "phase=background", "phase=stopped"),
    *("phase=offline", "migrations=started", "migrations=finished"),
    *("phase=online", "background=started", f"files={'a' * 64}", "outcome=done"),
)
# And of a good run of its last checks alone (#3664).
CHECKED = (*GOOD[:2], GOOD[-2], "outcome=done")
# And of a good going back, which finds web down (P-7).
WENT_BACK = (*GOOD[:2], "resumed=yes", "phase=stopped", *GOOD[2:5], *GOOD[7:])


@dataclass
class Image:
    """An image: its size, the files it carries (a host file by its name,
    any other by its path in the image, such as the updater's), and the
    names it has by digest."""

    size: int = 1000
    files: dict = field(default_factory=lambda: dict(SCRIPTS))
    digests: tuple = ()


def identity(service):
    """The container ID the fake gives ``service``."""
    return hashlib.sha256(service.encode()).hexdigest()


def option(argv, name):
    """The value after the option ``name``."""
    return argv[argv.index(name) + 1]


class FakeDocker:
    """The server's Docker (see the module)."""

    def __init__(self, host):
        self.host = host
        self.images, self.registry = {}, {}
        self.running, self.exited, self.env = {}, set(), {}
        self.down, self.health, self.versions = {}, {}, {}
        self.began = {}
        self.driver = "overlay2"
        self.one_off = None
        self.one_offs = []
        self.pruned = None
        self.ends, self.done, self.limits = {}, [], {}
        self.projects = [{"Name": "other", "ConfigFiles": "x"}]
        self.projects += [{"Name": PROJECT, "ConfigFiles": COMPOSE}]
        self.settings = f"stewardship\n{BACKUPS}\n"
        self.origin = "https://give.example.org\n"
        self.backups = (
            "20261218T031500Z/database.pgdump.sealed 9000\n"
            "20261218T031500Z/manifest.json 10\n"
            "20261219T031500Z/database.pgdump.sealed 700\n"
            "20261219T031500Z/files.tar.sealed 50\n"
            "20261219T031500Z/manifest.json 10\n"
            "20261220T031500Z/database.pgdump.sealed 5\n"
            "a-note.txt 5\n"
        )
        self.blocking = "now|then\npredeploy: blocking=0\n"
        self.checked = "t\n"
        self.offsite = "t\n"
        # What the crontab block prints: the uploader's lines.
        self.uploader = f"5 * * * * docker compose -p {PROJECT} run backup-uploader\n"
        self.reports, self.given, self.half = GOOD, None, None
        self.checks = CHECKED
        # The same of going back, how that one ends, and its call.
        self.back, self.back_half, self.given_back = WENT_BACK, None, None
        # What systemd says of Docker's unit, and a stopped scheduler's image.
        self.unit, self.had = "active", None
        # Whether Caddy runs, where credentials are kept, and the notices.
        self.caddy, self.credentials = True, str(APP / "credentials")
        self.notices, self.replies, self.told = [], {}, set()
        # Services in Docker's restart loop, which run between restarts.
        self.restarting = set()
        self.schema, self.read_by = SCHEMA, []
        # What systemd says of the updater's service (#3584).
        self.limits_shown = "TimeoutStopUSec=1h 15min\nKillMode=mixed\n"

    def systemctl(self, argv, call):
        """Whether Docker runs, which asks Docker itself nothing; and the
        units' two calls of a new updater (#3584): the limits of its
        service, ``limits``, and the units read again."""
        if argv[1] == "daemon-reload":
            return self.act("daemon-reload", lambda: None, call)
        if argv[1] == "show":
            return self.act("show", lambda: self.limits_shown, call)
        assert tuple(argv[1:]) == ("is-active", "docker.service")
        said = Outcome(0 if self.unit == "active" else 3, f"{self.unit}\n".encode())
        return self.act("is-active", lambda: said, call)

    def act(self, kind, said, call):
        """End a call of ``kind``: as ``ends`` says, else with what
        ``said()`` returns, its output or an ``Outcome``."""
        self.done.append(kind)
        self.limits[kind] = (call.limit, call.grace)
        found = self.ends[kind] if kind in self.ends else said()
        if not isinstance(found, Outcome):
            found = Outcome(0, (found or "").encode())
        return ended(found, call)

    def jq(self, argv, call):
        """The web service's settings, its public address among them, or
        where mail-dispatch's keep credentials."""
        if argv[-1] == str(APP / "config" / "services" / "mail-dispatch.yaml"):
            assert argv[-2] == ".deployment.paths.credentials"
            return self.act("credentials", lambda: f"{self.credentials}\n", call)
        assert argv[-1] == str(APP) + paths.WEB_SETTINGS
        if argv[-2] == ".deployment.public_origin":
            return self.act("origin", lambda: self.origin, call)
        return self.act("jq", lambda: self.settings, call)

    def find(self, argv, call):
        """The backup files and their sizes."""
        assert argv[1] == BACKUPS
        return self.act("find", lambda: self.backups, call)

    def bash(self, argv, call):
        """The clean-up script, or a Docker call whose input or output is
        a file of the working directory."""
        if argv[1].endswith(docker.HOST_HALF) and argv[-1] == "check":
            return self.act("host checks", lambda: self.host_checks(argv, call), call)
        if argv[1].endswith(docker.HOST_HALF) and argv[-1] == "rollback":
            return self.act("host back", lambda: self.host_back(argv, call), call)
        if argv[1].endswith(docker.HOST_HALF):
            return self.act("host half", lambda: self.host_half(argv, call), call)
        if argv[1] != "-c":
            assert self.host.read(argv[1]) == SCRIPTS[docker.PRUNE]
            return self.act("prune", lambda: self.prune(argv, call), call)
        script, name, path = argv[2:5]
        assert name == "bash"
        if script.endswith(" && uploader_cron_lines"):
            # The running release's own copy, with its crontab block.
            assert path == str(paths.WORK_DIR / f"running-{docker.HOST_HALF}")
            assert self.host.read(path) == SCRIPTS[docker.HOST_HALF]
            return self.act("uploader", lambda: self.uploader, call)
        if script in (docker.ONE_OFFS, docker.WAIT):
            assert path == str(paths.DOCKER) and tuple(argv[5:]) == (PROJECT,)
            if script == docker.WAIT:
                return self.act("wait", self.wait, call)
            return self.act("one-offs", self.listed, call)
        if "schema-fingerprint" in argv:
            assert script == 'ulimit -f 8192 && exec "${@:2}" >"$1"'
            return self.act("schema", lambda: self.fingerprint(argv[6:], path), call)
        if "update-notice" in argv:
            assert script == 'exec "${@:2}" <"$1"'
            facts, words = json.loads(self.host.read(path)), argv[6:]
            kind = "tell" if words[0] == "compose" else "tell inside"
            does = self.one_off_tells if kind == "tell" else self.inside_tells
            return self.act(kind, lambda: does(words, facts), call)
        if script == 'exec "${@:2}" <"$1"':
            return self.query(argv[5:], self.host.read(path), call)
        assert script == 'exec "${@:2}" >"$1"'
        return self.act("render", lambda: self.render(argv[5:], path), call)

    def fingerprint(self, words, path):
        """``schema-fingerprint`` in a one-off of the migration service, its
        output written to ``path``."""
        added = words[4]
        assert words == ("compose", "-f", COMPOSE, "-f", added, "-p", PROJECT) + (
            *("run", "--name", docker.ONE_OFF, "--rm", "--no-deps", "-T"),
            *("migration", "schema-fingerprint", "--config"),
            str(APP / "config" / "services" / "migration.yaml"),
        )
        assert self.one_off is None
        services = json.loads(self.host.read(added))["services"]
        (service,) = services.values()
        assert list(services) == ["migration"]
        assert service["pull_policy"] == "never" and service["image"] in self.images
        self.read_by.append(service["image"])
        header = {"format": "parishkit-schema-fingerprint", "format_version": 1}
        header |= {"product": "stewardship", "engine": "postgresql"}
        header |= {"release": self.versions[service["image"]], "engine_version": "18.7"}
        document = json.dumps(header | {"objects": self.schema})
        self.host.place(path, document.encode(), truncate=True)

    def one_off_tells(self, words, facts):
        """``update-notice`` in a one-off of mail-dispatch's service, whose
        address Docker gives to no second container."""
        compose, added = words[2], words[4]
        assert words == ("compose", "-f", compose, "-f", added, "-p", PROJECT) + (
            *("run", "--rm", "--no-deps", "-T", "mail-dispatch", "update-notice"),
            *("--config", str(APP / "config" / "services" / "mail-dispatch.yaml")),
        )
        assert compose == COMPOSE
        (service,) = json.loads(self.host.read(added))["services"].values()
        if "mail-dispatch" in self.running:
            return Outcome(1, b"failed to set up container: Address already in use\n")
        if service["image"] not in self.images:
            return Outcome(1, b"Error response from daemon: No such image\n")
        assert service["pull_policy"] == "never"
        return self.tells(service["image"], facts, service)

    def inside_tells(self, words, facts):
        """The same inside the running mail-dispatch; one in its restart
        loop refuses."""
        assert words[:4] == (
            *("exec", "--interactive", identity("mail-dispatch"), "pk-stewardship"),
        )
        if "mail-dispatch" in self.restarting:
            return Outcome(1, b"Error response from daemon: Container is restarting\n")
        return self.tells(self.running["mail-dispatch"], facts, None)

    def tells(self, image, facts, service):
        """What the command of ``image`` answers, as ``replies`` says."""
        self.notices.append((facts, image, service))
        word = self.replies.get(image, "sent")
        if isinstance(word, Outcome):
            return word
        if facts["run"] in self.told:
            word = "already told"
        elif word == "sent":
            self.told.add(facts["run"])
        said = f"{NOTICE_LOG}\n{word}: in words of its own.\n"
        return Outcome(REPLIES[word], said.encode())

    def host_half(self, argv, call):
        """The upgrade's host half, which refuses a scheduler that runs and
        a progress file that is there."""
        assert "scheduler" not in self.running
        self.given = (argv, call)
        said = self.reports
        if said is None:
            return Outcome(2)
        path = dict(call.env)["PARISHKIT_UPDATE_PROGRESS_FILE"]
        assert self.host.read(path) is None
        written = said if isinstance(said, str) else "".join(f"{x}\n" for x in said)
        self.host.place(path, written.encode(), fresh=True)
        if "outcome=done" in said or "phase=online" in said:
            # Run again whole (a resume), it starts what an earlier left down.
            self.running |= self.down
            self.down = {}
            self.running = {
                name: argv[3] if name != "postgres" else image
                for name, image in self.running.items()
            }
        elif "outcome=abandoned" not in said and "phase=stopped" in said:
            if "web" in self.running:
                self.down["web"] = self.running.pop("web")
        return self.half or Outcome(0 if "outcome=done" in said else 1)

    def host_back(self, argv, call):
        """The host half going back to the release of the image given (P-7),
        with web down, the scheduler stopped and no report there; it starts
        every service but the scheduler, once it reports that web is up."""
        assert "scheduler" not in self.running and "web" not in self.running
        self.given_back = (argv, call)
        if self.back is None:
            return Outcome(2)
        path = dict(call.env)["PARISHKIT_UPDATE_PROGRESS_FILE"]
        assert self.host.read(path) is None
        written = "".join(f"{line}\n" for line in self.back)
        self.host.place(path, written.encode(), fresh=True)
        if "phase=online" in self.back:
            for name in (*self.down, *self.running):
                if name != "postgres":
                    self.running[name] = argv[3]
            self.down = {}
        return self.back_half or Outcome(0 if "outcome=done" in self.back else 1)

    def host_checks(self, argv, call):
        """The host half's last checks alone, of a site that is up and
        whose scheduler is stopped."""
        assert "scheduler" not in self.running and "web" in self.running
        self.given = (argv, call)
        path = dict(call.env)["PARISHKIT_UPDATE_PROGRESS_FILE"]
        assert self.host.read(path) is None
        written = "".join(f"{line}\n" for line in self.checks)
        self.host.place(path, written.encode(), fresh=True)
        return Outcome(0 if "outcome=done" in self.checks else 1)

    def wait(self):
        """Wait until the project's one-off containers end: they do."""
        self.one_offs = []

    def prune(self, argv, call):
        """Keep how the clean-up script was run."""
        self.pruned = (argv, call)

    def render(self, argv, path):
        """The upgrade check of an image, written to ``path``."""
        assert argv[1] == "run" and option(argv, "--pull") == "never"
        assert not set(argv).isdisjoint(self.images)
        self.one_off = option(argv, "--name")
        self.host.place(path, CHECK_SQL, truncate=True)

    def query(self, argv, sql, call):
        """What psql answers the SQL it reads, in the database's
        container."""
        assert argv[1] == "exec" and identity("postgres") in argv
        assert "default_transaction_read_only=on" in option(argv, "--env")
        assert "ON_ERROR_STOP=1" in argv and "tz=UTC" in argv
        known = {BUSY_SQL: ("busy", self.blocking), CHECK_SQL: ("check", self.checked)}
        kind, said = known[sql]
        return self.act(kind, lambda: said, call)

    def docker(self, argv, call):
        """A call of the Docker client itself."""
        words = argv[1:]
        kind = words[0]
        if kind == "compose":
            verbs = ("ls", "config", "stop", "up")
            kind = "compose " + next(w for w in words if w in verbs)
            if kind == "compose up" and words[-1] != "scheduler":
                kind = "compose up all"
        elif kind == "image":
            kind = "size" if "{{.Size}}" in words else "digests"
        elif kind == "exec":
            kind = "offsite" if "psql" in words else "sources"
        elif ".Config.Env" in argv[3]:
            kind = "debug" if "DEBUG_LOGGING" in argv[3] else "env"
        elif ".State.Health" in argv[3]:
            kind = "health"
        elif ".State.StartedAt" in argv[3]:
            kind = "started"
        does = {
            "ps": self.ps,
            "health": self.healthy,
            "started": self.since,
            "run": self.version,
            "compose up all": self.up_all,
            "inspect": self.inspect,
            "env": self.environment,
            "debug": self.environment,
            "offsite": self.asked,
            "sources": lambda words: assert_sources(words),
            "compose ls": lambda words: json.dumps(self.projects),
            "compose config": lambda words: SERVICES,
            "compose stop": self.stop,
            "compose up": self.up,
            "rm": self.remove,
            "create": self.create,
            "cp": self.copied,
            "info": lambda words: f"{self.driver} {DATA}\n",
            "size": lambda words: f"{self.images[words[-1]].size}\n",
            "digests": self.digests,
            "pull": self.pull,
        }[kind]
        return self.act(kind, lambda: does(words), call)

    def ps(self, words):
        """The ID of a service's container, if it runs or all are asked
        for."""
        assert f"label=com.docker.compose.project={PROJECT}" in words
        assert "label=com.docker.compose.oneoff=False" in words
        (service,) = [w.split("=")[-1] for w in words if ".service=" in w]
        there = set(self.running) | (self.exited if "--all" in words else set())
        there |= {"caddy"} if self.caddy else set()
        # Docker's restart loop counts as running, but not for its status.
        if "status=running" not in words:
            there |= self.restarting
        return f"{identity(service)}\n" if service in there else ""

    def listed(self):
        """The project's one-off containers, Compose's and those the host
        half names itself alike."""
        return "".join(f"{found}\n" for found in self.one_offs)

    def healthy(self, words):
        """A running container's health."""
        (found,) = [s for s in self.running if identity(s) == words[-1]]
        return f"{self.health.get(found, 'healthy')}\n"

    def since(self, words):
        """When a running container started: long ago, unless a call here
        started it."""
        (found,) = [s for s in self.running if identity(s) == words[-1]]
        return self.began.get(found, "2023-01-01T00:00:00.123456789Z") + "\n"

    def version(self, words):
        """What an image says it is, run in the one-off."""
        assert words[-1] == "--version" and option(words, "--network") == "none"
        assert self.one_off is None and words[-2] in self.images
        self.one_off = option(words, "--name")
        return f"pk-stewardship {self.versions[words[-2]]}\n"

    def up_all(self, words):
        """Start every stopped service in the container it had."""
        assert "--no-recreate" in words and option(words, "-f") == COMPOSE
        self.running |= self.down
        self.down = {}
        if "scheduler" in self.exited:
            self.exited.discard("scheduler")
            self.running["scheduler"] = self.running["web"]
            self.began["scheduler"] = self.now()

    def now(self):
        """The host's time, as Docker writes one."""
        return timestamp(self.host.now())[:-1] + ".123456789Z"

    def inspect(self, words):
        """The image a container was created from."""
        found = [image for s, image in self.running.items() if identity(s) == words[-1]]
        return f"{found[0]}\n"

    def environment(self, words):
        """What the format names of a container's environment."""
        (found,) = [e for s, e in self.env.items() if identity(s) == words[-1]] or [{}]
        return "".join(f"{k}={v}\n" for k, v in found.items() if f'"{k}"' in words[2])

    def asked(self, words):
        """Whether off-site copies are set up, as psql answers it."""
        assert identity("postgres") in words and "ON_ERROR_STOP=1" in words
        assert "stewardship_backup_destination_v1()" in words[-1]
        return self.offsite

    def stop(self, words):
        """Stop the scheduler; its container stays."""
        self.had = self.running.pop("scheduler", self.had)
        self.exited.add("scheduler")

    def up(self, words):
        """Start the scheduler, in a new container unless told to keep the
        one it has: the new one has nothing of what the old was given."""
        assert words[-1] == "scheduler" and "--wait" in words
        assert option(words, "-f") == COMPOSE
        if "--no-recreate" not in words:
            self.env.pop("scheduler", None)
        self.exited.discard("scheduler")
        if "scheduler" not in self.running:
            self.began["scheduler"] = self.now()
        # Of web's image; without web, the one it has or had.
        had = self.running.get("scheduler", self.had)
        self.running["scheduler"] = self.running.get("web") or had

    def remove(self, words):
        """Remove the one-off; one that is not there is an error."""
        if self.one_off != words[-1]:
            return Outcome(1, b"Error response from daemon: No such container\n")
        self.one_off = None
        return words[-1]

    def create(self, words):
        """Make the one-off, never started."""
        assert self.one_off is None and option(words, "--pull") == "never"
        self.made_from = self.images[words[-1]]
        self.one_off = option(words, "--name")
        return "f" * 64

    def copied(self, words):
        """Copy one file out of the one-off."""
        name, _, path = words[1].partition(":")
        assert name == self.one_off and self.one_off
        file = path if path in self.made_from.files else (ROOT / path).name
        if file not in self.made_from.files:
            return Outcome(
                1,
                f"Error response from daemon: Could not find the file {path}".encode(),
            )
        self.host.place(words[2], self.made_from.files[file], fresh=True)
        return ""

    def digests(self, words):
        """An image's names by digest."""
        if words[-1] not in self.images:
            return Outcome(1, b"Error: No such image\n")
        return "".join(f"{name}\n" for name in self.images[words[-1]].digests)

    def pull(self, words):
        """Fetch an image from the registry."""
        self.images[words[-1]] = self.registry[words[-1]]


def assert_sources(words):
    """The scheduler's own check of its database logins says nothing."""
    assert words[1] == identity("scheduler") and words[3] == "database-sources"
    assert words[-1] == str(APP / "config" / "services" / "scheduler.yaml")


class DockerHost(StewardshipHost):
    """Stewardship's fake host with ``FakeDocker`` (``docker``) and the
    hooks' own check of every call."""

    def __init__(self, uid=0, call_check=docker.check):
        super().__init__(uid, call_check)
        self.docker = found = FakeDocker(self)
        self.programs |= {
            str(paths.DOCKER): found.docker,
            str(paths.BASH): found.bash,
            str(paths.JQ): found.jq,
            str(paths.FIND): found.find,
            str(paths.SYSTEMCTL): found.systemctl,
        }
