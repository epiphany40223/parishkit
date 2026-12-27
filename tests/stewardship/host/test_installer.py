"""Stewardship's installer whole, from its entry point to its last line
(tier L, #3685).

``Whole`` is one server on the fake host that every part's own fake works on,
each in the hooks of its part: ``test_install_host``'s checks of the server,
``test_install_docker``'s apt and Docker, ``fakedocker``'s images, and the
sites of ``test_install_setup``, ``test_install_start`` and
``test_install_end``. What one hook leaves is what the next one finds. The
shared run, the package layer and every hook are the real ones, and each call
goes through the installer's own check. The parts' tests stop each operation;
here a run is stopped where one part hands over to the next. That the real
programs take these calls is for a container and a real server to show.
"""

import dataclasses
import hashlib
import io
import json
import re
import signal
import sys

import pytest
from cryptography.hazmat.primitives.asymmetric import mlkem
from hosttools import fakecosign
from hosttools.fakecurl import scripted
from hosttools.fakefs import PowerCut, Tokens
from hosttools.fakeprogram import Outcome, ended
from hosttools.test_platforms import supported
from hosttools.test_supervise import Fake

from parishkit.hosttools import (
    cosign,
    distro,
    install,
    install_steps,
    layout,
    locks,
    platforms,
    selfupdate,
)
from parishkit.hosttools.durable import leftover_of
from parishkit.hosttools.supervise import Call, Supervisor
from parishkit.stewardship.host import (
    docker,
    install_docker,
    install_end,
    install_host,
    install_server,
    install_setup,
    installer,
    needs,
    paths,
    programs,
    release,
    update,
)

from . import (
    fakedocker,
    test_install_docker,
    test_install_end,
    test_install_host,
    test_install_questions,
    test_install_setup,
    test_install_start,
    test_update,
)
from .stewardshiphost import StewardshipHost

VERSION, TAG = "1.90.0", "stewardship-v1.90.0"
IMAGE, UUID = test_install_start.IMAGE, test_install_start.UUID
SITE, ADMIN = test_install_questions.SITE, "first@example.org"
FILE = "/root/parishkit-stewardship-install"
GIVEN, CLIENT, KEY = "/root/answers.json", "/root/client.json", "/root/backup.pub"
ANSWERS = ("--yes", "--answers", GIVEN)
PAGE = f"https://{SITE}{paths.SIGN_IN}"
CLOSED = [f"https://{SITE}{path}" for path in paths.INNER]
DOWN = scripted(code=b"503")
UPDATER, ZIPAPP = selfupdate.installed_path("stewardship"), b"PK the updater"
TIMER = "parishkit-stewardship-update.timer"
STEPS = range(install_steps.FIRST, install_steps.LAST + 1)
D, OURS = str(paths.DOCKER), test_install_start.OURS
# What the made-up release's record names, as Docker is asked for it: the
# images of the site's own Compose file.
SERVICES = test_install_start.compose()["services"]
RECORD = json.loads(
    test_update.record(
        VERSION,
        stewardship_image=IMAGE,
        updater={
            **{"path": str(paths.IMAGE_UPDATER), "release": TAG, "handoffs": [1]},
            "sha256": hashlib.sha256(ZIPAPP).hexdigest(),
        },
        **{f"{n}_image": SERVICES[n]["image"] for n in ("postgres", "valkey", "caddy")},
    )
)
IMAGES = (IMAGE, *(RECORD[name] for name in release.PRODUCT.paired))


class Server(StewardshipHost):
    """The fake host with the installer's check of every call; the run is
    killed just before the call of number ``killed_at``."""

    killed_at = None

    def __init__(self, uid=0, call_check=installer.check):
        super().__init__(uid, call_check)

    def run(self, call):
        if len(self.calls) == self.killed_at:
            self.kill()
        return super().run(call)

    def kill(self):
        """The run ends here, with none of its own cleaning up."""
        self.cut = True
        raise PowerCut("killed")


class SetUp(test_install_setup.Site):
    """``test_install_setup``'s site, whose provisioning also makes what the
    first start needs of the runtime root, as the image's does."""

    def provision(self, argv):
        assert argv[-1] == IMAGE
        root = paths.RUNTIME_ROOT
        compose = json.dumps(test_install_start.compose()).encode()
        for _ in super().provision(argv):
            if self.host.stat(root / "config/deployment"):
                for name in ("config/services", "run", "run/persistent"):
                    self.host.plant_dir(root / name, 0o700, 10001, 10001)
                self.host.plant_dir(paths.DATABASE_DATA, 0o700, 10001, 10001)
                self.host.plant(test_install_start.COMPOSE, compose, **OURS)
            yield


class Said(io.StringIO):
    """The terminal, on which ``watch`` sees each text first."""

    def __init__(self, watch):
        super().__init__()
        self.watch = watch

    def write(self, text):
        self.watch(text)
        return super().write(text)


class Whole:
    """See the module. ``hook`` is the hook that runs, None between them, and
    ``hooks`` those that ran, each with its inputs. ``stop`` is where the next
    run is stopped: the number of the step that is about to begin, and
    ``signal`` or ``killed``; ``ends`` gives another end for a call, by a word
    of it."""

    def __init__(self):
        host = supported(Server(), {}, ())
        # Each part's fake makes its own server; from here on all have this one.
        self.checks = test_install_host.Server(None)
        self.engine = test_install_docker.Server(host=host)
        self.images = fakedocker.FakeDocker(host)
        self.site, self.runs = SetUp(), test_install_start.Site()
        self.last = test_install_end.Site()
        self.last.used = self.last.offsite = "f"
        self.images.registry = {
            image: fakedocker.Image(digests=(re.sub(r":[\w.-]+@", "@", image),))
            for image in IMAGES
        }
        self.images.registry[IMAGE].files[str(paths.IMAGE_UPDATER)] = ZIPAPP
        for directory in (
            *("/run", "/var", "/var/lib", "/opt", "/etc/cron.d", "/etc/docker"),
            *("/usr/local/lib", UPDATER.parent, layout.UNIT_DIR, "/root"),
            layout.APT_SOURCES_DIR,
        ):
            host.plant_dir(directory)
        host.plant_dir("/var/log", mode=0o775, gid=102)
        host.plant("/etc/crontab", b"17 * * * * root run-parts\n")
        host.plant(paths.GROUPS, b"root:x:0:\n", mode=0o644)
        host.plant(FILE, b"PK the installer")
        # What Ubuntu always has; the rest comes with the packages.
        for program in (paths.SS, paths.IP, paths.TIMEOUT, paths.FLOCK):
            host.plant(program, mode=0o755)
        self.fake, self.timer = Fake(), {"UnitFileState": "disabled"}
        self.timer["ActiveState"] = "inactive"
        self.hook, self.hooks, self.stop, self.ends = None, [], None, {}
        self.asked = set()  # Each call of a hook, with the hook.
        self.page, self.nginx, self.reload_fails = scripted(), False, False
        self.gnutimeout = False  # Whether the packages bring one.
        self.give(test_install_questions.WEB)
        host.plant(KEY, test_install_questions.KEY)
        self.boot(host)

    def give(self, client):
        """The answers' file, which never changes with what the server has
        already, and the client's file it names. The two texts are saved in
        lowercase."""
        self.host = getattr(self, "host", None) or self.engine.host
        self.host.plant(CLIENT, json.dumps(client).encode())
        answers = {
            test_install_questions.NAME: SITE.title(),
            test_install_questions.ADMINISTRATOR: ADMIN.title(),
            test_install_questions.CLIENT: {"file": CLIENT},
            test_install_questions.BACKUP_KEY: {"file": KEY},
        }
        fields = {"format": 1, "answers": answers}
        self.host.plant(GIVEN, json.dumps(fields).encode())

    def boot(self, host):
        """Go on with ``host``, whose programs a kill does not keep."""
        kept = self.engine.host.programs
        for part in (self.site, self.runs):
            part.boot(host)
        for part in (self.checks, self.engine, self.images, self.last, self):
            part.host = host
        ours = (
            *(paths.DOCKER, layout.SYSTEMCTL, layout.APT_GET, layout.DPKG_QUERY),
            *(paths.GETCONF, paths.DETECT_VIRT, paths.SS, paths.IP, paths.GETENT),
            *(paths.IPTABLES, paths.TIMEOUT, paths.GNU_TIMEOUT, paths.JQ, layout.UFW),
            paths.INSTALL,
        )
        own = ("/usr/bin/curl", str(paths.COSIGN))
        host.programs |= {name: kept[name] for name in kept if name not in own}
        host.programs |= {str(program): self.program for program in ours}
        # The install ID is made of the second and the third.
        number = UUID.replace("-", "")
        host.token = Tokens("0" * 16, number[:16], number[16:])
        test_update.publish(host, VERSION, data=json.dumps(RECORD).encode())
        kinds, own = (fakecosign.SIGNATURE, *fakecosign.TYPES), release.SIGNED_BY
        who = (own.identity(VERSION), cosign.OIDC_ISSUER)
        host.cosign.signed = {IMAGE: {(kind, *who) for kind in kinds}}
        denied = dict.fromkeys(CLOSED, test_install_end.DENIED)
        binary = scripted(body=fakecosign.BINARY)
        host.curl.defaults |= {test_update.COSIGN_URL: binary, **denied}

    # The programs.

    def program(self, argv, call):
        """A call, answered by the fake of the part whose hook runs."""
        # The hooks of one part share its table; getent is asked as the
        # answers are, after ``questions`` has returned.
        hook = "questions" if argv[0] == str(paths.GETENT) else self.hook
        hook = {"running_release": "host_checks", "handoff": "health"}.get(hook, hook)
        self.asked.add((hook, tuple(argv)))
        if self.reload_fails and self.hook is None and argv[1:] == ("daemon-reload",):
            return ended(FAILED, call)
        for word, outcome in self.ends.items():
            if word in " ".join(argv):
                return ended(outcome, call)
        if hook == "questions":
            return test_install_questions.Getent()(call)
        part = {
            "host_checks": self.checks.program,
            "running_release": self.checks.program,
            "runtime": self.docker_part,
            "fetch": self.images.docker,
            "setup": self.set_up,
            "first_start": self.starting,
            "health": self.ending,
            "handoff": self.ending,
        }.get(self.hook, self.shared)
        return part(argv, call)

    def docker_part(self, argv, call):
        """``runtime``'s, which the shared run's own checks of Docker ask too."""
        found = {
            D: self.engine.docker,
            str(layout.SYSTEMCTL): self.engine.systemctl,
            str(layout.APT_GET): self.engine.apt,
        }
        return found.get(argv[0], self.engine.dpkg)(argv, call)

    def set_up(self, argv, call):
        """``setup``'s: Docker's, systemd's, the firewall's or ``install``'s."""
        if argv[0] == D and "--mount" in argv:
            assert IMAGE in self.images.images, "nothing may be pulled here"
        found = {
            D: self.site.docker,
            str(paths.IPTABLES): self.site.iptables,
            str(paths.INSTALL): self.site.install,
        }
        return found.get(argv[0], self.site.systemctl)(argv, call)

    def starting(self, argv, call):
        """``first_start``'s, none of which pulls an image."""
        if "up" in argv:
            wanted = {one["image"] for one in SERVICES.values()}
            assert wanted <= self.images.images.keys(), "an image was not fetched"
        return self.runs.docker(argv, call)

    def ending(self, argv, call):
        """``health``'s and ``handoff``'s: jq's or Docker's."""
        return (self.last.docker if argv[0] == D else self.last.jq)(argv, call)

    def shared(self, argv, call):
        """What the shared run asks itself, between the hooks."""
        name, words = argv[0], argv[1:]
        if name == str(layout.APT_GET):
            self.engine.there |= set(distro.change(argv))
            for each in needs.PROGRAMS:
                if each.package in self.engine.there:
                    self.host.plant(each.path, mode=0o755)
            if self.gnutimeout:
                self.host.plant(paths.GNU_TIMEOUT, mode=0o755)
            return ended(Outcome(0), call)
        if name == str(layout.DPKG_QUERY):
            return self.engine.dpkg(argv, call)
        if name == str(layout.SYSTEMCTL) and words[0] in ("show", "enable"):
            assert words[-1] == TIMER
            if words[0] == "enable":
                self.timer = {"UnitFileState": "enabled", "ActiveState": "active"}
            said = "".join(f"{key}={value}\n" for key, value in self.timer.items())
            return ended(Outcome(0, said.encode()), call)
        if name in (D, str(layout.SYSTEMCTL)) and words != ("daemon-reload",):
            return self.docker_part(argv, call)
        said = {
            (str(paths.IPTABLES), "--version"): b"iptables v1.8.10 (nf_tables)\n",
            (str(paths.TIMEOUT), "--version"): b"timeout (GNU coreutils) 9.4\n",
            programs.GNU_TIMEOUT_CALL: b"timeout (GNU coreutils) 9.7\n",
            (str(layout.SYSTEMCTL), "daemon-reload"): b"",
            (str(layout.UFW), "status"): b"Status: active\n",
            (str(layout.UFW), "allow", distro.UFW_PORTS): b"",
        }[tuple(argv)]
        return ended(Outcome(0, said), call)

    # The hooks.

    def watched(self, name, function):
        """The hook ``name``, before which its part's fake is told what the
        parts before it left."""

        def hook(context, *inputs):
            self.hooks.append((name, *inputs))
            self.meet()
            self.hook = name
            try:
                return function(context, *inputs)
            finally:
                self.hook = None
                self.left(name)

        return hook

    def meet(self):
        """One server: what one part's fake holds, in the others' words."""
        checks, there = self.checks, self.runs.containers
        checks.docker = "active" if self.engine.starts["active"] else "inactive"
        if self.host.stat(paths.DOCKER) is None:
            checks.docker = None
        checks.containers = []
        for name, one in there.items():
            image = one.get("settings", {}).get("image", IMAGE)
            checks.add_ours(name, image, one["runs"])
        checks.listening = test_install_host.socket("0.0.0.0", 22, "sshd")
        if self.nginx:
            checks.listening += test_install_host.socket("*", "80", "nginx")
        if there.get("caddy", {}).get("runs"):
            for port in install_host.WEB_PORTS:
                checks.listening += test_install_host.socket("*", port, "docker-proxy")
        tables = "t\n" if self.runs.database.get("tables") else "f\n"
        checks.answers = {"migrated": tables, "in use": f"{self.last.used}\n"}
        self.last.states = {
            name: ("running", "healthy", 0) if one["runs"] else ("exited", "", 1)
            for name, one in there.items()
        }

    def left(self, name):
        """Every one-off has the same name, so one that is left is in the way
        of any part's."""
        there = {
            "fetch": self.images.one_off is not None,
            "setup": self.site.container,
            "first_start": self.runs.one_off,
        }.get(name)
        if there is not None:
            self.site.container = self.runs.one_off = there
            self.images.one_off = docker.ONE_OFF if there else None

    # Running it.

    def said_now(self, text):
        """Something is about to be said: where a step begins, the run may be
        stopped."""
        if self.stop is None or not text.startswith(f"Step {self.stop[0]} of "):
            return
        (_, how), self.stop = self.stop, None
        if how == "killed":
            self.host.kill()
        self.fake.handler(signal.SIGINT)

    def run(self, *arguments, typed=False):
        """Run the installer from its entry point, with ``ANSWERS`` if nothing
        else is given and none are ``typed``; return its exit status,
        ``killed`` for a run that was."""
        arguments = arguments or (() if typed else ANSWERS)
        self.hooks, self.host.curl.defaults[PAGE] = [], self.page
        supervisor = Supervisor(self.fake, None, held=(str(paths.COSIGN),))

        def machine(check, held):
            assert check is installer.check and held == (str(paths.COSIGN),)
            return self.host, supervisor

        watched = {n: self.watched(n, f) for n, f in installer.INSTALL.hooks.items()}
        product = dataclasses.replace(installer.INSTALL, hooks=watched)
        out, errors = Said(self.said_now), io.StringIO()
        with pytest.MonkeyPatch.context() as patched, test_update.pinned():
            patched.setattr(installer, "INSTALL", product)
            patched.setattr(install.entry, "start", lambda: None)
            patched.setattr(install.entry, "machine", machine)
            patched.setattr(sys, "argv", [FILE, *arguments])
            patched.setattr(sys, "stdout", out)
            patched.setattr(sys, "stderr", errors)
            try:
                status = installer.main(VERSION)
            except PowerCut:
                status = "killed"
        self.said, self.wrong = out.getvalue(), errors.getvalue()
        assert test_install_questions.SECRET not in self.said + self.wrong
        if status == "killed":
            self.boot(self.host.killed())
        assert not self.host._handles and not any(self.host.locks.values())
        return status

    def names(self):
        """The hooks that ran, in order."""
        return [name for name, *_ in self.hooks]

    def json(self, path):
        """A JSON file of the server's, or None."""
        found = self.host.read(path)
        return None if found is None else json.loads(found)

    def tree(self, *but):
        """Everything on the disk by path, but the log, the locks and ``but``;
        a file without its number."""
        found = {}
        apart = {paths.LOG_DIR, *but, layout.SERVER_LOCK}
        apart |= {paths.LAYOUT.locks.intent, paths.LAYOUT.locks.deployment}

        def walk(path, shape):
            if path in apart:
                return
            kind, *rest = shape
            if kind == "dir":
                *rest, inside = rest
                for name, below in inside:
                    walk(path / name, below)
            found[str(path)] = (kind, *(rest[:4] if kind == "file" else rest))

        walk(layout.ROOT, self.host.snapshot())
        return found

    def settled(self):
        """All that a finished install leaves, but what an atomic write cut
        short left beside its file, and a static tree moved aside."""
        files = {
            path: shape
            for path, shape in self.tree().items()
            if leftover_of(path.split("/")[-1]) is None
            and "static.unfinished-" not in path
        }
        made = {k: {**v, "made": 0} for k, v in self.runs.containers.items()}
        rules = (self.site.unit, self.site.enabled, self.site.rules)
        docker = (self.images.images, self.runs.database, self.site.container)
        return files, made, rules, docker, self.engine.there, self.timer

    def held(self):
        """The held calls that were made, in order, as their programs."""
        return [locks.program(call) for call in self.host.calls if call.locks]


def installed():
    """A server that the whole first install was run on."""
    site = Whole()
    assert site.run() == 0, site.said + site.wrong
    site.host.calls.clear()
    return site


@pytest.fixture(scope="module")
def whole():
    """What an uninterrupted first install leaves."""
    return installed().settled()


# From the first run to a repair.


ORDER = [
    *("host_checks", "questions", "runtime", "fetch", "setup", "first_start"),
    *("health", "page", "handoff"),
]


def test_a_first_install_goes_through_every_part_to_its_end():
    site = Whole()
    site.host.plant(layout.UFW, mode=0o755)
    assert site.run() == 0, site.said + site.wrong
    assert site.names() == ORDER and site.wrong == ""
    assert site.hooks[0] == ("host_checks", "new")
    record = {**RECORD, "release": TAG}
    fields = ("release", "version", "stewardship_image", *release.PRODUCT.paired)
    assert site.json(paths.FILES.state) == {
        **{name: record[name] for name in fields},
        **{"install_id": UUID, "project": install_host.PROJECT},
        **{"root": "/opt/parishkit", "yaml": str(paths.DEPLOYMENT_YAML)},
        "updater": {"release": TAG, "sha256": record["updater"]["sha256"]},
    }
    saved = site.json(paths.FILES.answers)
    assert "install" not in saved
    client = saved["answers"][test_install_questions.CLIENT]["file"]
    assert client == str(paths.RUNTIME_ROOT / "credentials/google_oauth/credential")
    # What updates it from here on: the updater, its units, turned on.
    assert site.host.read(UPDATER) == ZIPAPP
    for name, text in update.UNITS.items():
        assert site.host.read(layout.UNIT_DIR / name) == text.encode()
    assert site.timer == {"UnitFileState": "enabled", "ActiveState": "active"}
    assert site.host.stat(paths.WORK_DIR) is None
    running = {name for name, one in site.runs.containers.items() if one["runs"]}
    assert running == set(test_install_start.ONLINE)
    assert (str(layout.UFW), "allow", distro.UFW_PORTS) in site.held()
    assert "Nothing was changed" not in site.said.partition("Step 6 of")[2]
    assert f"Stewardship {TAG} is installed.\n" in site.said
    # Its own log, not the updater's.
    assert b'"product": "stewardship"' in site.host.read(paths.INSTALL_LOG)
    assert site.host.stat(paths.UPDATE_LOG) is None


@pytest.mark.parametrize("name", ["timeout", "gnutimeout"])
def test_the_timeout_asked_is_the_updaters(name):
    """#3699: GNU's other name where a server has it, here from a package,
    so it is there only after the run began; else ``timeout``, as before."""
    site = Whole()
    site.gnutimeout = name == "gnutimeout"
    assert site.run() == 0, site.said + site.wrong
    asked = [argv for _, argv in site.asked if "timeout" in argv[0]]
    assert asked == [(f"/usr/bin/{name}", "--version")]


def test_a_volunteer_types_the_answers(whole):
    site = Whole()
    site.host.answers = [SITE, ADMIN, CLIENT, KEY, "y"]
    assert site.run(typed=True) == 0, site.said + site.wrong
    assert len(site.host.asked) == 5 and site.settled() == whole
    assert "Stewardship will use:\n- Public name: " in site.said


@pytest.mark.parametrize("arguments", [("--yes",), ANSWERS])
def test_a_repair_right_after_it_changes_nothing(arguments):
    """Also when it is the very same command (HT-R-013)."""
    site = installed()
    before = site.settled()
    made = {name: one["made"] for name, one in site.runs.containers.items()}
    assert site.run(*arguments) == 0, site.said + site.wrong
    assert site.names() == ["running_release", *ORDER]
    assert site.hooks[1] == ("host_checks", "repair")
    assert site.settled() == before
    assert {n: one["made"] for n, one in site.runs.containers.items()} == made
    assert f"Stewardship {TAG} is repaired.\n" in site.said
    # Nothing is installed or pulled again, nor a command of the image run.
    for argv in site.held():
        assert not {"install", "update", "pull", "run"} & set(argv[1:5]), argv


def test_a_repair_with_a_new_google_client_makes_web_read_it():
    site = installed()
    new = {**test_install_questions.TWO, "client_secret": "another-made-up-secret"}
    site.give({"web": {**test_install_questions.WEB["web"], **new}})
    assert site.run() == 0, site.said + site.wrong
    assert b"another-made-up" in site.host.read(test_install_start.CLIENT)
    assert site.runs.containers["web"]["file"] == site.host.read(
        test_install_start.CLIENT
    )
    made = {name: one["made"] for name, one in site.runs.containers.items()}
    assert made.pop("web") == 2 and set(made.values()) == {1}


def test_a_repair_takes_no_other_backup_key():
    site = installed()
    # Another file of the same key is no other key.
    lines = test_install_questions.KEY.replace(b"\n", b"\r\n")
    site.host.plant(KEY, lines)
    before = site.settled()
    assert site.run() == 0 and site.settled() == before
    # The one in place counts, not the one that was given first.
    at = paths.RUNTIME_ROOT / "credentials/backup_data/credential"
    other = mlkem.MLKEM1024PrivateKey.generate()
    site.host.plant(at, test_install_questions.public_pem(other), **OURS)
    before = site.tree()
    assert site.run() == 1
    assert "once Stewardship is installed, its backup key is changed" in site.said
    assert "Nothing was changed." in site.said and site.tree() == before


def test_a_repair_is_refused_while_another_release_runs():
    # What runs is asked of Docker, and only once the product is installed.
    site = installed()
    site.runs.containers["web"]["settings"] = {"image": test_install_start.OTHER}
    before = site.tree()
    assert site.run("--yes") == 1 and site.names() == ["running_release"]
    assert site.tree() == before
    assert "--record-running" in site.said


# What changes nothing.


@pytest.mark.parametrize("make", [Whole, installed])
def test_the_check_of_the_host_writes_nothing_at_all(make):
    site = make()
    before = site.host.snapshot()
    assert site.run("--check-host") == 0, site.said
    assert site.host.snapshot() == before and not site.held()
    assert "Every check of the system passed. Nothing was changed." in site.said
    # What Stewardship needs is looked at on a new server alone.
    new = make is Whole
    assert site.names() == ["host_checks"] * new
    assert ("This server can be used for Stewardship. Nothing" in site.said) is new
    assert ("needs of this server was not checked" in site.said) is not new
    site.nginx = True
    assert site.run("--check-host") == int(new)
    assert ("TCP port 80 is in use by nginx" in site.said) is new
    assert site.host.snapshot() == before
    site.host.architecture = "aarch64"
    assert site.run("--check-host") == 1
    assert site.host.snapshot() == before
    assert "Use an x86_64 host" in site.said


def test_the_help_and_a_usage_mistake():
    site = Whole()
    before = site.host.snapshot()
    assert site.run("--help") == 0
    for word in (TAG, "--yes", "--answers FILE", "--check-host"):
        assert word in site.said
    assert site.said.startswith("usage: parishkit-stewardship-install ")
    assert site.run("--now") == install.USAGE_STATUS and "usage: " in site.wrong
    assert site.host.snapshot() == before and not site.host.calls


def test_the_file_it_runs_from_is_named_as_python_was_given_it(tmp_path):
    """So that the shared run sees a link at it, and refuses it."""
    file, link, seen = tmp_path / "file", tmp_path / "link", []
    file.touch()
    link.symlink_to(file)
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(install, "main", lambda *given: seen.extend(given))
        patched.setattr(sys, "argv", [str(link), "--yes"])
        installer.main(VERSION)
    launcher = ("/usr/bin/python3", "-IS", str(link))
    assert seen == [installer.INSTALL, TAG, ["--yes"], launcher, installer.check]


# A run that stops, and the next.


@pytest.mark.parametrize("how", ["signal", "killed"])
@pytest.mark.parametrize("step", STEPS)
def test_a_run_stopped_as_a_step_begins_is_finished_by_the_next(whole, step, how):
    site = Whole()
    site.stop = (step, how)
    assert site.run() == ("killed" if how == "killed" else 130)
    assert site.stop is None
    # A signal does not cut a file's write short: it is met once that step,
    # which only writes, is done.
    done = step if how == "signal" and step in (6, 13) else step - 1
    recorded = site.json(paths.FILES.state) is not None
    assert recorded is (done >= 13)
    assert site.run() == 0, site.said + site.wrong
    kind = "repair" if recorded else "unfinished" if done >= 6 else "new"
    assert ("host_checks", kind) in site.hooks
    assert site.settled() == whole


def test_a_run_killed_before_any_call_is_finished_by_the_next(whole):
    """Also between a part's calls, where another part then finds what is
    left."""
    whole_run = Whole()
    assert whole_run.run() == 0
    numbers = range(len(whole_run.host.calls))
    assert len(numbers) > 60
    for number in numbers:
        site = Whole()
        site.host.killed_at = number
        assert site.run() == "killed"
        assert site.run() == 0, (number, site.said)
        assert site.settled() == whole, number


FAILED = Outcome(1, b"it went wrong\n")
REFUSALS = {
    # The step, what fails, and words of what is said.
    "packages": (7, {"install -y": FAILED}, "apt-get"),
    "runtime": (7, {"enable --now docker": FAILED}, "Docker did not start"),
    "fetch": (8, {"pull --quiet": FAILED}, "could not be fetched"),
    "setup": (9, {"provision-runtime": FAILED}, "could not be set up"),
    "first_start": (10, {"--phase import": FAILED}, "could not be started"),
    "health": (11, {"pk-stewardship health": FAILED}, "is not healthy"),
    "the updater": (12, {}, "read the units again failed"),
    "the timer": (14, {f"--now {TIMER}": FAILED}, "update timer on failed"),
}


@pytest.mark.parametrize("name", REFUSALS)
def test_a_refusal_of_each_phase_leaves_what_the_next_run_goes_on_from(whole, name):
    step, ends, words = REFUSALS[name]
    site = Whole()
    site.ends, site.reload_fails = ends, name == "the updater"
    assert site.run() == install.STOPPED_STATUS
    assert words in site.said and f"stopped at step {step} of 15" in site.said
    assert "othing was changed" not in site.said.partition("Step 6 of")[2]
    assert "un the installer again" in site.said
    # Not installed, and no update runs, until it is recorded; what a first
    # install began is known by its mark.
    recorded = step > 13
    assert (site.json(paths.FILES.state) is not None) is recorded
    assert ("install" in site.json(paths.FILES.answers)) is not recorded
    assert site.timer["ActiveState"] == "inactive"
    assert site.host.stat(paths.WORK_DIR) is None
    site.ends, site.reload_fails = {}, False
    assert site.run() == 0, site.said + site.wrong
    assert site.settled() == whole


def test_a_server_that_will_not_do_is_refused_with_nothing_changed():
    site = Whole()
    site.nginx = True
    before = site.tree()
    assert site.run() == 1 and site.names() == ["host_checks"]
    assert "TCP port 80 is in use by nginx" in site.said
    assert "Nothing was changed." in site.said and site.tree() == before


def test_a_site_that_does_not_open_is_not_recorded(whole):
    site = Whole()
    site.page = DOWN
    assert site.run() == install.STOPPED_STATUS
    assert site.names()[-1] == "page" and site.json(paths.FILES.state) is None
    site.page = scripted(60, said=b"curl: (60) no certificate\n", code=b"000")
    assert site.run() == install.STOPPED_STATUS
    assert install_end.PAGE_ADVICE in site.said
    site.page = scripted()
    assert site.run() == 0 and site.settled() == whole


def test_an_unfinished_install_keeps_the_name_it_used(whole):
    """``setup`` begins the site with the name, so a later run may not change
    it (``install_setup.settled``); before that it may."""
    for step, status in ((9, 0), (10, 1)):
        site = Whole()
        site.stop = (step, "killed")
        site.run()
        given = json.loads(site.host.read(GIVEN))
        given["answers"][test_install_questions.NAME] = "other.example.org"
        site.host.plant(GIVEN, json.dumps(given).encode())
        site.host.curl.defaults |= {
            f"https://other.example.org{path}": answer
            for path, answer in (
                (paths.SIGN_IN, scripted()),
                *((path, test_install_end.DENIED) for path in paths.INNER),
            )
        }
        assert site.run() == status, site.said
        if status:
            assert "cannot be changed" in site.said and "setup" not in site.names()


# The declaration and its table.


def test_the_declaration_is_whole():
    assert install.defects(installer.INSTALL) == []
    assert installer.INSTALL.tool == "parishkit-stewardship-install"
    # One lock, one cosign and one place in /run with the updater.
    ours = dataclasses.replace(installer.LAYOUT, log=paths.UPDATE_LOG)
    assert dataclasses.replace(ours, log_label="update log") == paths.LAYOUT
    assert update.UNITS is docker.UNITS is installer.INSTALL.units
    # Docker comes from its own source alone.
    packages = installer.INSTALL.packages["debian"]
    assert not any("docker" in each for each in packages)
    assert {"cron", "ca-certificates"} <= set(packages)
    # Each program that an update needs comes with one package or another.
    for each in needs.PROGRAMS:
        named = each.package in packages or each.path == paths.DOCKER
        assert named, each.package


def test_each_hooks_limit_is_longer_than_its_calls_together():
    short = docker.QUERY + docker.GRACE
    limits = installer.INSTALL.limits
    pulls = len(IMAGES) * (docker.LIMITS["pull"] + docker.GRACE + 2 * short)
    # The container of ``fetch`` is removed twice, made, and copied from.
    assert limits["fetch"] >= pulls + 4 * short
    one_offs = 3 * (install_setup.LIMIT + docker.GRACE + 2 * short)
    assert limits["setup"] >= one_offs + len(install_server.CALLS) * short


def test_the_table_has_every_call_the_parts_make_and_no_other():
    """Each hook's calls against its own part of the table, both ways, but for
    the shared modules' calls."""
    asked = set()

    def ran(site, *arguments, status=0):
        assert site.run(*arguments) == status, site.said + site.wrong
        asked.update(site.asked)

    site = Whole()
    ran(site)
    site.last.used = "t"  # The setup wizard is finished: its last questions.
    ran(site, "--yes")
    new = {**test_install_questions.WEB["web"], "client_secret": "b-c"}
    site.give({"web": new})
    # As Docker makes the update policy's directory and its parent.
    site.host.plant_dir(paths.POLICY_DIR.parent).mode = 0o755
    policy = site.host.plant_dir(paths.POLICY_DIR)
    policy.uid = policy.gid = 0
    ran(site)
    site = Whole()  # One that has Docker already, and is stopped late.
    site.engine.add(install_docker.PACKAGES)
    site.stop = (12, "signal")
    ran(site, status=130)
    ran(site)
    table = {**installer.CHANGES, **installer.LOOKS}
    missing = {
        (hook, argv)
        for hook, argv in asked
        if hook is not None
        and not docker.holds(argv, patterns=map(docker.pattern, table[hook]))
        and not (distro.asks(argv) or distro.change(argv) is not None)
    }
    # Docker's version, which the platform checks' own code asks.
    assert missing == {("host_checks", (D, *needs.DOCKER.version))}
    unmade = [
        (hook, call)
        for hook, calls in table.items()
        for call in calls
        if not any(
            docker.holds(argv, patterns=(docker.pattern(call),))
            for each, argv in asked
            if each == hook
        )
    ]
    assert unmade == []


def unheld(*argv, **more):
    """A call that is not held."""
    return Call("asking", tuple(map(str, argv)), 10, 5.0, **more)


APT = distro.apt_call("update", 600)


def held(call):
    """``call`` as the run makes a held one."""
    argv = ("/usr/bin/python3", "-IS", FILE, locks.HOLD, "it", "10", "5", *call.argv)
    return dataclasses.replace(call, argv=argv, locks=(7, 8))


@pytest.mark.parametrize(
    "call",
    [
        # A change that is not held, and a lookup that is.
        APT,
        unheld(D, "pull", "--quiet", IMAGE),
        unheld(layout.SYSTEMCTL, "restart", paths.INPUT_DROP.name),
        held(unheld(paths.SS, "-Hltnp")),
        # Nobody's call.
        *(unheld(D, "ps"), held(unheld(D, "system", "prune"))),
        *(unheld("/usr/bin/bash", "-c", "true"), held(unheld("/usr/bin/bash"))),
        held(distro.apt_call("install", 600, ("nginx",))),
        unheld("/usr/bin/curl", "https://example.org/"),
        unheld(paths.GETENT, "ahostsv4", "--service"),
        # The updater's, of an address that it needs.
        unheld(*min(platforms.calls(needs.NEEDS) - installer.SHARED)),
        # A variable more, or less, or output that is lost.
        unheld(paths.SS, "-Hltnp", env=(("A", "b"),)),
        held(dataclasses.replace(APT, env=())),
        unheld(paths.SS, "-Hltnp", silent=True),
        # Another program through the descriptor that is cosign's.
        unheld(paths.SS, "-Hltnp", program_fd=9),
    ],
    ids=lambda call: " ".join(call.argv[-3:]),
)
def test_a_call_that_is_not_the_installers_is_refused(call):
    with pytest.raises(programs.Unsafe):
        installer.check(call)
