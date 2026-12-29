"""Stewardship's runtime root, its deployment YAML, the one-offs of its image
and the two credential files (tier L, #3668, #3674). What the hook puts
outside the root is ``test_install_server``'s, on the same ``Site``.

``Site`` is a server on the fake host, with a fake Docker whose one-offs do
in small steps what the image's own commands do, and refuse what those
refuse, in their words, and a fake systemd and firewall. A stop can come at
any operation on a file and before any of those steps. That the real image
and system take these calls is for a real server to show.
"""

import json
import re
from pathlib import Path

import pytest
import yaml
from hosttools.fakefs import PowerCut
from hosttools.fakehost import FakeHost
from hosttools.fakeprogram import Outcome, ended

from parishkit.hosttools import hooks, install, names
from parishkit.hosttools.durable import leftover_of
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.questions import Answer
from parishkit.stewardship import backup_sealing, runtime_paths
from parishkit.stewardship.host import (
    docker,
    install_host,
    install_setup,
    paths,
)
from parishkit.stewardship.host.install_questions import (
    ADMINISTRATOR,
    BACKUP_KEY,
    CLIENT,
    NAME,
    RUNBOOK,
    Client,
    asked,
)

REPOSITORY = Path(__file__).resolve().parents[3]
YAMLS = REPOSITORY / "tests/stewardship/fixtures/installer-deployment-yaml.json"
D = str(paths.DOCKER)
IMAGE, OTHER = (f"{docker.release.REPOSITORY}@sha256:{c * 64}" for c in "ab")
SITE = "stewardship.example.org"
UUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
ROOT, YAML = paths.RUNTIME_ROOT, paths.DEPLOYMENT_YAML
BEGUN, DONE = install_host.MARKERS
FIELDS = {"project": install_host.PROJECT, "root": str(ROOT), "yaml": str(YAML)}
OURS = {"mode": 0o600, "uid": 10001, "gid": 10001}
# Made-up answers. The hook does not look at a key's form: the questions and
# the image's own check do.
KEY = b"-----BEGIN PUBLIC KEY-----\nbm90LWEta2V5\n-----END PUBLIC KEY-----\n"
SECRET = "not-a-real-client-secret"


def client(secret=SECRET):
    """The answer that a client file with ``secret`` gives."""
    fields = {"client_id": "123456789012-abc.apps.googleusercontent.com"}
    document = json.dumps({**fields, "client_secret": secret}) + "\n"
    return Client(fields["client_id"], document.encode())


GOOGLE_FILE, KEY_FILE = (
    ROOT / "credentials" / target / "credential"
    for target in ("google_oauth", "backup_data")
)
# What the image says when it refuses, with status 2 (``cli``).
REFUSED = {
    "provision-runtime": "ERROR: runtime provisioning refused or interrupted; use "
    "empty owner-only targets or resume the exact original inputs",
    "collect-static": "ERROR: static collection refused or failed; use a fresh "
    "process and an empty owner-only destination",
}
# The runbooks' commands, without ``--rm`` and with a name, and no pull.
ISOLATED = (
    *(D, "run", "--init", "--pull", "never", "--network", "none"),
    *("--user", "10001:10001", "--read-only", "--cap-drop", "ALL"),
    *("--security-opt", "no-new-privileges:true"),
    *("--tmpfs", "/tmp:rw,nosuid,nodev,noexec,mode=1777"),
    *("--name", "parishkit-stewardship-update"),
)
NEXT = "/opt/parishkit/cache/static.next"
PROVISION = (
    *(*ISOLATED, "--mount", "type=bind,source=/opt/parishkit,target=/opt/parishkit"),
    "--mount",
    "type=bind,source=/etc/parishkit/stewardship-deployment.yaml,"
    "target=/run/operator.yaml,readonly",
    *(IMAGE, "provision-runtime", "--config", "/run/operator.yaml", "--image", IMAGE),
)
COLLECT = (
    *(*ISOLATED, "--mount", f"type=bind,source={NEXT},target={NEXT}"),
    *(IMAGE, "collect-static", "--destination", NEXT),
)
CHECK = (
    *(*ISOLATED, "--mount"),
    "type=bind,source=/run/parishkit-stewardship-update/stewardship-backup.pub,"
    "target=/key/stewardship-backup.pub,readonly",
    *(IMAGE, "backup-key-check", "--public-key", "/key/stewardship-backup.pub"),
)
REMOVE = (D, "rm", "--force", "parishkit-stewardship-update")
SYSTEMCTL, IPTABLES = str(paths.SYSTEMCTL), str(paths.IPTABLES)
# The firewall's INPUT rules on a server with ufw.
UFW = "-A INPUT -j ufw-before-input"


class Site:
    """See the module. ``stop`` is the step of a call before which the run is
    killed, and ``steps`` counts them, ``docker_steps`` Docker's alone;
    ``container`` is the one-off that is there; ``ends`` gives another end
    for a command. ``unit`` is what systemd last read, ``enabled`` whether it
    starts it with the server, and ``rules`` the firewall's."""

    def __init__(self):
        self.boot(FakeHost())
        for directory in ("/opt", "/etc", paths.INPUT_DROP.parent):
            self.host.plant_dir(directory)
        # The run makes the first, and saving the answers the second.
        for directory in (paths.WORK_DIR, paths.STATE_DIR):
            self.host.plant_dir(directory, 0o700)
        self.stop, self.steps, self.container = None, 0, False
        self.docker_steps = 0
        self.ends, self.notes, self.runs = {}, [], 0
        self.seen = []  # The Google client's file at the time of each note.
        self.state = {"install_id": UUID}
        self.unit, self.enabled, self.rules = None, False, [UFW]

    def boot(self, host):
        """Go on with ``host``, whose programs a kill does not keep."""
        self.host = host
        self.host.programs[D] = self.docker
        self.host.programs[SYSTEMCTL] = self.systemctl
        self.host.programs[IPTABLES] = self.iptables
        self.host.programs[str(paths.INSTALL)] = self.install

    def called(self, argv, call):
        """A call as the lock holder takes it: exact, with nothing added."""
        assert install_setup.holds(argv), argv
        assert not call.env and 0 < call.limit <= 600
        self.step()
        return self.ends.get(argv)

    def systemctl(self, argv, call):
        """systemd, which runs the unit as it last read it."""
        outcome = self.called(argv, call)
        if outcome is None and argv[1] == "daemon-reload":
            self.unit = (self.host.read(paths.INPUT_DROP) or b"").decode()
        elif outcome is None:
            assert argv[2:] == ("stewardship-offline-input-drop.service",)
            if argv[1] == "enable":
                self.enabled = True
            else:
                for kind, *rule in re.findall(
                    r"iptables -w 5 -([DI]) INPUT (?:1 )?(.*)", self.unit
                ):
                    self.change(kind, f"-A INPUT {rule[0]}")
                    self.step()
        return ended(outcome or Outcome(0), call)

    def change(self, kind, rule):
        """``iptables``' ``-D``, of the first such rule, or ``-I`` at 1."""
        if kind == "I":
            self.rules.insert(0, rule)
        elif rule in self.rules:
            self.rules.remove(rule)

    def iptables(self, argv, call):
        """The INPUT chain as ``iptables -S`` lists it."""
        listed = "\n".join(["-P INPUT ACCEPT", *self.rules, ""])
        return ended(self.called(argv, call) or Outcome(0, listed.encode()), call)

    def install(self, argv, call):
        """``install -d`` of a directory that is there: its owner, group and
        mode, and nothing in it. As GNU's, it keeps a set-user-ID or
        set-group-ID bit unless the mode has five digits."""
        outcome = self.called(argv, call)
        if outcome is None:
            node = self.host._lookup(argv[-1])
            node.uid, node.gid = int(argv[3]), int(argv[5])
            self.step()
            kept = node.mode & 0o6000 if len(argv[7]) < 5 else 0
            node.mode = int(argv[7], 8) | kept
        return ended(outcome or Outcome(0), call)

    def docker(self, argv, call):
        """Docker's calls, each only as the lock holder takes it."""
        before = self.steps
        try:
            return self.dockers(argv, call)
        finally:
            self.docker_steps += self.steps - before

    def dockers(self, argv, call):
        """``docker``, uncounted."""
        self.called(argv, call)
        if argv == REMOVE:
            self.container = False
            return ended(Outcome(0), call)
        if self.container:
            return ended(Outcome(125, b"Conflict. The container name is in use"), call)
        self.container = True
        command = argv[argv.index("--mount") :]
        runs = {
            "backup-key-check": self.check_key,
            "provision-runtime": self.provision,
            "collect-static": self.collect,
        }
        name = next(each for each in runs if each in command)
        outcome = self.ends.get(name)
        for _ in runs[name](argv):
            self.step()
            if outcome is not None:
                return ended(outcome, call)
        return ended(self.outcome, call)

    def step(self):
        """One moment of a one-off, at which the run may be killed. The
        container then goes on, or not: it is there until it is removed."""
        self.steps += 1
        if self.steps - 1 == self.stop:
            raise PowerCut("killed inside a one-off")

    def refuse(self, command):
        self.outcome = Outcome(2, REFUSED[command].encode())

    def check_key(self, argv):
        """``backup-key-check``, which reads the copy as the images' user."""
        self.outcome = Outcome(0, b'{"recipient_fingerprint": "0123456789abcdef"}\n')
        assert self.host.read(paths.KEY_GIVEN).startswith(b"-----BEGIN PUBLIC KEY")
        assert self.host.stat(paths.KEY_GIVEN) == ("file", 0o644, 0, 0)
        yield

    def provision(self, argv):
        """``runtime_provisioning.provision_runtime``, a step at a time."""
        self.outcome = Outcome(0, b'{"runtime_storage_provisioned": true}\n')
        given = yaml.safe_load(self.host.read(YAML))
        assert self.host.stat(YAML) == ("file", 0o644, 0, 0)
        assert self.host.stat(ROOT) == ("dir", 0o700, 10001, 10001)
        intent = json.dumps(
            {
                "version": 1,
                "deployment": {"deployment": given["deployment"]},
                "image": argv[-1],
            }
        ).encode()
        yield
        begun = self.host.read(ROOT / BEGUN)
        if self.host.read(ROOT / DONE) is not None or (
            self.host.names(ROOT) if begun is None else not intent.startswith(begun)
        ):
            self.refuse("provision-runtime")
            return
        for part in (b"", intent):
            self.host.plant(ROOT / BEGUN, part, **OURS)
            yield
        for name in (
            *("cache", "cache/static", "config", "config/deployment", "credentials"),
            *("credentials/google_oauth", "credentials/backup_data"),
        ):
            self.host.plant_dir(ROOT / name, 0o700, 10001, 10001)
            yield
        self.host.plant(ROOT / "config/web.yaml", intent, **OURS)
        yield
        self.host.plant(ROOT / DONE, intent, **OURS)
        yield

    def collect(self, argv):
        """``static_assets.collect_static``, a step at a time."""
        self.outcome = Outcome(0, b'{"static_assets_collected": true}\n')
        assert self.host.stat(NEXT) == ("dir", 0o700, 10001, 10001)
        yield
        if self.host.names(NEXT):
            self.refuse("collect-static")
            return
        self.host.place(ROOT / "cache/static.next/a.js", b"a", **OURS)
        yield
        self.host.place_dir(ROOT / "cache/static.next/css", 0o700, 10001, 10001)
        yield
        self.host.place(ROOT / "cache/static.next/css/b.css", b"b", **OURS)
        yield

    def context(self, image=IMAGE):
        """What the installer gives the hook, in a run of its own."""
        self.runs += 1
        return hooks.Context(
            run_id=f"run-{self.runs}",
            running=None,
            target=hooks.Release("stewardship-v1.30.0", "1.30.0", image),
            state=dict(self.state),
            record=None,
            run=self.host.run,
            report=None,
            note=self.note,
            store=self.host.durable(),
            clock=self.host.now,
        )

    def note(self, text):
        """The run tells ``text``."""
        self.notes.append(text)
        self.seen.append(self.host.read(GOOGLE_FILE))

    def run(self, name=SITE, image=IMAGE, key=KEY, google=SECRET):
        """Run the hook as the installer does; what it returns, or
        ``killed``. With no ``key`` or no ``google``, the client's secret,
        the file in place is kept."""
        context = self.context(image)
        answers = {
            NAME: Answer(name, name),
            ADMINISTRATOR: Answer("a@b.org", "a"),
            BACKUP_KEY: Answer(key, "a key"),
            CLIENT: Answer(google and client(google), "a client"),
        }
        try:
            return install_setup.setup(context, answers)
        except PowerCut:
            self.boot(self.host.killed())
            self.stop = None
            return "killed"
        finally:
            assert not self.host._handles

    def again(self):
        """Run it with nothing given: each file is there."""
        return self.run(key=None, google=None)

    def failure(self, **inputs):
        """Why the hook failed, with nothing changed on the disk; the files
        in place are kept unless ``inputs`` gives one."""
        before = self.host.snapshot()
        with pytest.raises(HookFailed) as failed:
            self.run(**{"key": None, "google": None, **inputs})
        assert self.host.snapshot() == before
        text = str(failed.value)
        assert text.isprintable() and len(text) <= install.REASON
        assert text.endswith(".") is bool(failed.value.advice)
        return text

    def tree(self):
        """Everything on the disk, by path, but what a stop may leave beside
        it: an atomic write's leftover, unless it is a credential's, and a
        half-made tree moved aside. And what systemd and the firewall have."""
        found = {"system": (self.unit, self.enabled, tuple(self.rules))}

        def walk(path, shape):
            aside = path.name.startswith("static.unfinished-")
            if aside or leftover_of(path.name) not in (None, "credential"):
                return
            kind, *rest = shape
            if kind == "dir":
                *rest, inside = rest
                for name, child in inside:
                    walk(path / name, child)
            found[str(path)] = (kind, *rest[:4])

        walk(ROOT.parent.parent, self.host.snapshot())
        return found

    def commands(self):
        """The calls of Docker that were made, but for the removals."""
        made = [call.argv for call in self.host.calls]
        return [argv for argv in made if argv[0] == D and argv != REMOVE]


def done():
    """A site that the whole hook was run on."""
    site = Site()
    assert site.run() == FIELDS
    site.host.calls.clear()
    return site


WHOLE = Site()
WHOLE.run()
STOPS = [("a file", at) for at in range(len(WHOLE.host.operations))]
STOPS += [("a one-off", at) for at in range(WHOLE.steps)]


# The first run, and one that goes on.


def test_a_first_run_makes_the_root_the_yaml_and_what_the_image_fills():
    site = Site()
    assert site.run() == FIELDS
    assert site.host.stat(ROOT) == ("dir", 0o700, 10001, 10001)
    assert site.host.stat(YAML) == ("file", 0o644, 0, 0)
    assert site.host.stat(YAML.parent) == ("dir", 0o755, 0, 0)
    assert (
        site.host.read(YAML)
        .decode()
        .endswith(
            f"""\
# Deployment UUID: {UUID}
deployment:
  schema_version: 1
  profile: "production"
  public_origin: "https://{SITE}"
  trusted_proxy_hops: 1
  paths:
    root: "/opt/parishkit"
"""
        )
    )
    assert site.commands() == [CHECK, PROVISION, COLLECT]
    limits = [call.limit for call in site.host.calls if "--mount" in call.argv]
    assert limits == [600, 600, 600]
    assert site.host.names(ROOT / "cache") == ["static"]
    assert site.host.read(ROOT / "cache/static/css/b.css") == b"b"
    assert not site.container and site.notes == []
    assert site.host.names(paths.WORK_DIR) == []
    # All of it is on the disk, whatever a power cut now takes.
    for host in site.host.reboots():
        assert host.stat(ROOT) == ("dir", 0o700, 10001, 10001)
        assert host.read(ROOT / "cache/static/css/b.css") == b"b"
        for file, data in ((KEY_FILE, KEY), (GOOGLE_FILE, client().document)):
            assert host.read(file) == data
            assert host.stat(file) == ("file", 0o600, 10001, 10001)


@pytest.mark.parametrize(("where", "at"), STOPS)
def test_a_run_killed_at_any_moment_is_finished_by_the_next(where, at):
    site = Site()
    if where == "a file":
        site.host.cut_at = at
    else:
        site.stop = at
    assert site.run() == "killed"
    assert site.run() == FIELDS
    assert site.tree() == WHOLE.tree()
    # And nothing is left for a third to do.
    site.host.calls.clear()
    assert site.again() == FIELDS
    assert site.tree() == WHOLE.tree() and site.commands() == []


def test_a_half_made_static_tree_is_kept_aside():
    site = Site()
    site.stop = WHOLE.docker_steps - 2  # Its last file is there, but not its end.
    assert site.run() == "killed"
    assert site.run() == FIELDS
    aside = ROOT / "cache/static.unfinished-run-2"
    assert site.host.read(aside / "a.js") == b"a"
    (note,) = site.notes
    assert f"Those files are now in {aside}. Nothing uses them" in note


@pytest.mark.parametrize("command", REFUSED)
@pytest.mark.parametrize(
    "outcome", [Outcome(2, b"ERROR: refused"), Outcome(timed_out=True)]
)
def test_a_one_off_that_fails_stops_the_run_and_the_next_goes_on(command, outcome):
    site = Site()
    site.ends[command] = outcome
    with pytest.raises(HookFailed) as failed:
        site.run()
    assert f"Do not empty or remove {ROOT}, even if" in str(failed.value)
    assert not site.container
    site.ends.clear()
    assert site.run() == FIELDS
    assert site.tree() == WHOLE.tree()


# The runtime root.


@pytest.mark.parametrize("shape", [(0o755, 0, 0), (0o700, 0, 0), (0o755, 10001, 10001)])
def test_an_empty_root_of_another_owner_or_mode_is_made_ours(shape):
    site = Site()
    site.host.plant_dir(ROOT, *shape)
    assert site.run() == FIELDS
    assert site.tree() == WHOLE.tree()


def busy(host):
    """An empty root of root's that cannot be removed: a disk of its own."""
    host.plant_dir(ROOT)
    host.fs_rmdir_at = lambda at, name: (_ for _ in ()).throw(OSError(16, "busy"))


COMMANDS = (
    'Run these two commands: "sudo chown 10001:10001 /opt/parishkit" and '
    '"sudo chmod 700 /opt/parishkit"'
)


@pytest.mark.parametrize(
    ("plant", "words"),
    [
        (lambda host: host.plant(ROOT / "config/x"), "it holds config, which this"),
        (
            lambda host: (
                host.plant_dir(ROOT, 0o700, 10001, 10001),
                host.plant(ROOT / "x"),
            ),
            "it holds x, which this",
        ),
        (lambda host: host.plant(ROOT / BEGUN), f"Remove nothing. {COMMANDS}"),
        (busy, COMMANDS),
        (lambda host: host.plant_link(ROOT, "/srv"), "is a link or a file"),
        (lambda host: host.plant(ROOT), "is a link or a file"),
        (lambda host: host.plant_link("/opt", "/srv"), "/opt is a link"),
        (lambda host: host.plant_dir("/opt").__setattr__("uid", 7), "user 7, not root"),
    ],
)
def test_any_other_root_is_refused_and_left_alone(plant, words):
    site = Site()
    plant(site.host)
    assert words in site.failure()
    assert site.commands() == []


# The YAML.


def test_the_public_name_may_change_until_provisioning_has_begun():
    site = Site()
    site.stop = 1  # Provisioning's own first moment, with no key to check.
    assert site.again() == "killed"
    assert site.host.names(ROOT) == []
    assert site.run(name="other.example.org") == FIELDS
    assert b'"https://other.example.org"' in site.host.read(YAML)
    found = site.failure()
    assert '"https://other.example.org"' in found and f'"https://{SITE}"' in found


def with_yaml(begun, old="", new="", mode=0o644):
    """A site whose provisioning has ``begun`` or not, and whose YAML says
    ``new`` for ``old``."""
    site = done() if begun else Site()
    if not begun:
        site.host.plant_dir(ROOT, 0o700, 10001, 10001)
    text = WHOLE.host.read(YAML).decode()
    assert old in text
    site.host.plant(YAML, text.replace(old, new, 1).encode(), mode=mode)
    return site


HOPS, PATHS = "  trusted_proxy_hops: 1\n", "  paths:\n"
IN_ROOT = '    root: "/opt/parishkit"\n'


@pytest.mark.parametrize(
    ("old", "new", "words"),
    [
        (UUID, "1" + UUID[1:], f'has "# Deployment UUID: 1{UUID[1:]}" for the depl'),
        (f"# Deployment UUID: {UUID}\n", "", "has nothing for the deployment UUID"),
        (
            '"/opt/parishkit"',
            '"/srv/other"',
            'has "root: "/srv/other"" for deployment.paths.root, where this '
            'installation has "root: "/opt/parishkit"". Put only that right',
        ),
        (HOPS, "", "has nothing for deployment.trusted_proxy_hops, where"),
        # One of ours again, before or after our own.
        (
            HOPS,
            HOPS + "  trusted_proxy_hops: 2\n",
            '1" and "trusted_proxy_hops: 2" for',
        ),
        (
            HOPS,
            "  trusted_proxy_hops: 2\n" + HOPS,
            '2" and "trusted_proxy_hops: 1" for',
        ),
        (IN_ROOT, IN_ROOT + "deployment:\n", 'has "deployment:" and "deployment:" for'),
        # Our own line, but now of another setting, which moves nothing here.
        (IN_ROOT, "  other:\n" + IN_ROOT, "has nothing for deployment.paths.root"),
    ],
)
@pytest.mark.parametrize("begun", [False, True])
def test_a_yaml_without_exactly_one_of_each_line_of_ours_is_refused(
    begun, old, new, words
):
    found = with_yaml(begun, old, new).failure()
    assert words in found and "keep every other line" in found


@pytest.mark.parametrize(
    "new",
    [
        # Each hides, or could hide, a line of ours from who reads only lines.
        "  other: |\n    text\n",
        "  other: >-\n    text\n",
        '  other: "two\n    lines"\n',
        "  other: two\n    lines\n",
        "  other: {a: 1}\n",
        "  other: [a,\n    b]\n",
        '  other: "\\x41"\n',
        "  <<: *other\n",
        "  other: &name\n",
        '  "trusted_proxy_hops": 2\n',
        "  ? trusted_proxy_hops\n  : 2\n",
        "\tother: 1\n",
        "---\n",
    ],
)
def test_a_yaml_that_only_a_parser_could_judge_is_refused(new):
    found = with_yaml(True, HOPS, HOPS + new).failure()
    assert "in a way that this installer cannot check: line " in found


ADDED = """\
  bulk_family_send: true
  operational_alerts:
    recipients:
    - first@example.org
    - name: second@example.org  # a comment
      root: "/x"
    hours: [1, 2]
  # A comment that is not in the first column.
"""


@pytest.mark.parametrize(
    ("begun", "repair"), [(False, False), (True, False), (True, True)]
)
def test_settings_that_somebody_added_are_kept_and_told(begun, repair):
    for old, new in (
        (PATHS, ADDED + PATHS),
        (IN_ROOT, IN_ROOT + ADDED),
    ):
        site = with_yaml(begun, old, new)
        if repair:
            site.state |= {**FIELDS, "release": "stewardship-v1.30.0"}
        was = site.host.read(YAML)
        assert site.run() == FIELDS
        assert site.host.read(YAML) == was
        assert site.notes == [
            f"{YAML} has settings that this installer did not write. They are kept: "
            "deployment.bulk_family_send, deployment.operational_alerts."
        ]


@pytest.mark.parametrize("begun", [False, True])
@pytest.mark.parametrize(
    ("old", "new", "name"),
    [
        (IN_ROOT, '    credentials: "/srv/c"\n', "deployment.paths.credentials"),
        (IN_ROOT, "    config: /opt/parishkit/c\n", "deployment.paths.config"),
        (
            HOPS,
            "  secrets:\n    google_oauth: /srv/g/credential\n",
            "deployment.secrets, deployment.secrets.google_oauth",
        ),
        (
            HOPS,
            "  runtime_network:\n    offline: 10.1.2.0/24\n",
            "deployment.runtime_network.offline",
        ),
        *(
            (
                HOPS,
                f"  {service}:\n    host: db\n    {setting}: /srv/p\n",
                f"deployment.{service}.{setting}",
            )
            for service, setting in (
                ("postgres", "password_file"),
                ("postgres", "download_password_file"),
                ("valkey", "password_file"),
            )
        ),
        *(
            (
                HOPS,
                f"  {service}:\n    password_files:\n      web: /srv/p\n",
                f"deployment.{service}.password_files, "
                f"deployment.{service}.password_files.web",
            )
            for service in ("postgres", "valkey")
        ),
    ],
)
def test_until_the_site_is_installed_a_setting_that_is_a_path_is_refused(
    begun, old, new, name
):
    """Before provisioning begins too: it would go on only with the same
    settings from then on."""
    site = with_yaml(begun, old, old + new)
    found = site.failure()
    assert f"{YAML} contains {name}. This installer works only with" in found
    assert "change nothing and ask for help. If it has not, remove that" in found
    assert site.commands() == []


def test_no_setting_that_is_a_path_is_missing_from_the_list():
    """The site's parser reads each path from one of these: the groups
    ``paths`` and ``secrets``, the passwords' files, and three settings. A
    new one must be added to ``MOVING`` too."""
    text = (REPOSITORY / "src/parishkit/stewardship/deployment.py").read_text()
    read = re.findall(
        r"(?<!def )\bselect_path\((?:(?!\.get\().)*?(\w+)\.get\((.*?)\)", text, re.S
    )
    assert {f"{group} {name}" for group, name in read if name != "name"} == {
        *('path_config "root"', 'path_config "authority"'),
        *('path_config "persistent_root"', 'postgres "password_file"'),
        *('postgres "download_password_file"', 'valkey "password_file"'),
    }
    assert {group for group, name in read if name == "name"} == {
        *("path_config", "secret_config", "password_files", "valkey_files"),
    }


@pytest.mark.parametrize(
    ("old", "new", "name"),
    [
        (IN_ROOT, "    credentials: /srv/c\n", "deployment.paths.credentials"),
        *(
            (HOPS, f"  secrets:\n    {name}: /srv/c\n", f"deployment.secrets.{name}")
            for name in ("google_oauth", "backup_data")
        ),
        (
            HOPS,
            "  runtime_network:\n    offline: 10.1.2.0/24\n",
            "deployment.runtime_network.offline",
        ),
    ],
)
def test_a_repair_refuses_a_setting_that_moves_what_it_places(old, new, name):
    site = with_yaml(True, old, old + new)
    site.state |= {**FIELDS, "release": "stewardship-v1.30.0"}
    assert f"{YAML} contains {name}. This installer works only" in site.failure()


@pytest.mark.parametrize(
    ("old", "new", "name"),
    [
        (IN_ROOT, "    backups: /srv/backups\n", "deployment.paths.backups"),
        (IN_ROOT, "    logs: /opt/parishkit/logs\n", "deployment.paths.logs"),
        (HOPS, "  secrets:\n    slack: /srv/s\n", "deployment.secrets"),
        (HOPS, "  postgres:\n    password_file: /srv/p\n", "deployment.postgres"),
    ],
)
def test_a_repair_keeps_and_tells_a_setting_that_moves_something_else(old, new, name):
    site = with_yaml(True, old, old + new)
    site.state |= {**FIELDS, "release": "stewardship-v1.30.0"}
    was = site.host.snapshot()
    assert site.again() == FIELDS
    assert site.host.snapshot() == was
    assert site.notes == [
        f"{YAML} has settings that this installer did not write. They are kept: {name}."
    ]


def test_the_networks_other_ranges_may_be_set():
    network = "  runtime_network:\n    backend: 172.29.241.0/24\n"
    site = with_yaml(True, HOPS, HOPS + network)
    assert site.run() == FIELDS
    assert "They are kept: deployment.runtime_network." in site.notes[0]


def test_a_comment_or_a_blank_line_is_not_told():
    site = with_yaml(True, HOPS, f"\n# mine\n  # mine: too\n{HOPS}")
    assert site.run() == FIELDS
    assert site.notes == [] and b"  # mine: too" in site.host.read(YAML)


@pytest.mark.parametrize("new", ["  mail_consumers: 1\n", "# mine\n", ""])
def test_a_changed_name_is_written_only_over_what_this_installer_wrote(new):
    site = with_yaml(False, HOPS, new + (HOPS if new else ""))
    assert f'"https://{SITE}"' in site.failure(name="other.example.org")


def test_a_yaml_that_the_sites_user_cannot_read_is_refused():
    found = with_yaml(True, mode=0o640).failure()
    assert f'Run "sudo chmod 0644 {YAML}"' in found


def test_the_yaml_is_not_written_into_another_users_directory():
    site = Site()
    site.host.plant_dir(ROOT, 0o700, 10001, 10001)
    site.host.plant_dir(YAML.parent, 0o755, 7, 7)
    assert "user 7, not root" in site.failure()


def test_a_yaml_that_others_may_change_is_refused():
    """What else is refused so is ``records.whole``'s."""
    found = with_yaml(True, mode=0o666).failure()
    assert "cannot be used: users other than root may change it" in found
    assert "do not remove it" in found


def test_the_yaml_is_the_one_the_sites_own_parser_is_tested_with():
    """The site's parser loads the database's driver, which no host test may:
    ``test_installer_deployment_yaml.py`` gives it these."""
    cases = json.loads(YAMLS.read_text())
    assert len(cases) == 3
    for at, (name, text) in enumerate(cases.items()):
        assert names.public(name)
        site = Site()
        root = str(ROOT) if at == 0 else "/srv/0x1f/1e3/-.a_b"
        fields = {**FIELDS, "root": root}
        assert docker.valid("root", root, "the root") == root
        install_setup.deployment_yaml(site.context(), fields, name, begun=False)
        assert site.host.read(YAML).decode() == text


# Provisioning's record.


@pytest.mark.parametrize(
    ("change", "words"),
    [
        (
            lambda record: record.update(image=OTHER),
            f"Its record says {OTHER}, and this installer has {IMAGE}.",
        ),
        (
            lambda record: record["deployment"]["deployment"].update(
                public_origin="https://x.org"
            ),
            f"Its record says https://x.org, and this installer has https://{SITE}.",
        ),
        (
            lambda record: record["deployment"]["deployment"]["paths"].update(
                root="/x"
            ),
            f"Its record says /x, and this installer has {ROOT}.",
        ),
        (lambda record: record.pop("deployment"), "Its record cannot be read"),
    ],
)
def test_a_root_prepared_for_another_site_or_image_is_refused(change, words):
    site = done()
    record = json.loads(site.host.read(ROOT / DONE))
    change(record)
    site.host.plant(ROOT / DONE, json.dumps(record).encode(), **OURS)
    found = site.failure()
    assert "was prepared for another site or release" in found and words in found
    site.host.plant(ROOT / DONE, b"{", **OURS)
    assert "Its record cannot be read" in site.failure()
    assert site.commands() == []


def test_a_first_install_changes_nothing_of_a_site_that_is_set_up():
    # #3681: its installation was not recorded, so this is no repair.
    site = done()
    record = b'{"state": "materialized"}'
    site.host.plant(paths.BOOTSTRAPPED, record, **OURS)
    site.host.plant_dir(paths.DATABASE_DATA / "18", 0o700, 10001, 10001)
    before = site.host.snapshot()
    assert site.again() == FIELDS
    assert site.host.snapshot() == before
    assert site.commands() == [] and site.notes == []
    assert "was prepared for another site or release" in site.failure(image=OTHER)
    assert site.commands() == []


# The credential files.

ANOTHER = KEY.replace(b"bm90", b"b3Ro")


def installed():
    """``done``'s site, recorded as installed: what runs now is a repair."""
    site = done()
    site.state |= {**FIELDS, "release": "stewardship-v1.30.0"}
    return site


def test_the_secret_is_in_no_call_note_or_message():
    """Of a first run, a replacement, and a failure at each operation on a
    file of the last."""
    site = done()
    assert site.run(google="another-made-up-secret") == FIELDS
    said = [repr(call) for call in site.host.calls] + site.notes
    for at in range(len(WHOLE.host.operations)):
        site = Site()
        site.host.failures[at] = OSError(28, "No space left on device")
        try:
            site.run()
        except Exception as error:  # Of any kind: the run tells each.
            said += [repr(error), str(error)]
        said += [repr(call) for call in site.host.calls] + site.notes
    text = "\n".join(said)
    assert "No space left on device" in text
    assert SECRET not in text and "another-made-up-secret" not in text


def test_the_reader_takes_the_client_as_it_is_placed():
    from parishkit.stewardship.deployment import DeploymentProfile
    from parishkit.stewardship.runtime_web import parse_google_client

    raw = WHOLE.host.read(GOOGLE_FILE)
    found = parse_google_client(raw, profile=DeploymentProfile.PRODUCTION)
    assert found["client_secret"] == SECRET


@pytest.mark.parametrize(
    ("outcome", "words"),
    [
        (
            Outcome(
                2,
                b'{"event": "startup_rejected"}\nERROR: '
                + backup_sealing.KEY_REFUSALS["key_several"].encode(),
            ),
            "Copy stewardship-backup.pub again from the computer where the pair was "
            "made, and give that file. If this happens again, make a new pair as "
            f'"Making the pair" in {RUNBOOK} says',
        ),
        (Outcome(timed_out=True), "it did not finish within its limit"),
        (Outcome(125, b"docker: no such image"), "docker: no such image"),
    ],
)
def test_a_key_that_the_image_refuses_leaves_nothing_behind(outcome, words):
    for site in (Site(), installed()):
        site.ends["backup-key-check"] = outcome
        found = site.failure(key=KEY)
        assert words in found
        # The image's words are for a page on which a key is pasted.
        assert "Paste" not in found
        assert site.commands() == [CHECK] and not site.container


def test_a_backup_key_is_never_replaced_by_another():
    for site in (done(), installed()):
        found = site.failure(key=ANOTHER)
        assert f"already has another backup public key ({KEY_FILE}) than" in found
        assert site.host.read(KEY_FILE) == KEY


def test_the_same_backup_key_with_other_line_ends_is_not_another():
    for given in (KEY.replace(b"\n", b"\r\n"), KEY.rstrip()):
        site = done()
        assert site.run(key=given) == FIELDS
        assert site.host.read(KEY_FILE) == KEY and site.notes == []


@pytest.mark.parametrize("make", [done, installed])
def test_another_google_client_replaces_the_one_there_after_saying_so(make):
    site = make()
    assert site.run(google="another-made-up-secret") == FIELDS
    assert site.host.read(GOOGLE_FILE) == client("another-made-up-secret").document
    assert site.host.stat(GOOGLE_FILE) == ("file", 0o600, 10001, 10001)
    assert site.seen == [client().document]
    assert site.notes == [
        "You gave another file for the Google sign-in client than the one this "
        f"server has ({GOOGLE_FILE}). Yours now replaces it."
    ]


@pytest.mark.parametrize("file", [KEY_FILE, GOOGLE_FILE])
def test_a_credential_of_another_owner_or_mode_is_put_right(file):
    for wrong in ({"mode": 0o644}, {"mode": 0o4600}, {"uid": 0}, {"gid": 0}):
        site = installed()
        site.host.plant(file, site.host.read(file), **{**OURS, **wrong})
        assert site.again() == FIELDS
        assert site.tree() == WHOLE.tree()


@pytest.mark.parametrize("file", [KEY_FILE, GOOGLE_FILE])
def test_a_credential_that_is_right_is_not_written_again(file):
    site = installed()
    inode = site.host.durable().lstat(file).st_ino
    assert site.run() == FIELDS
    assert site.host.durable().lstat(file).st_ino == inode


@pytest.mark.parametrize("file", [KEY_FILE, GOOGLE_FILE])
def test_a_credential_with_another_name_must_be_given(file):
    """It may be a file of root's that somebody linked there. The site
    refuses one with two names, so the one given is a file of its own."""
    site = installed()
    site.host.fs_link(file, ROOT / "other")
    assert "has a second name on this server" in site.failure()
    assert site.run() == FIELDS
    assert site.host.durable().lstat(file).st_nlink == 1
    assert site.host.stat(file) == ("file", 0o600, 10001, 10001)


@pytest.mark.parametrize("file", [KEY_FILE, GOOGLE_FILE])
@pytest.mark.parametrize("there", [None, b""])
def test_a_credential_that_is_missing_must_be_given(file, there):
    site = installed()
    site.host.durable().remove(file)
    if there is not None:
        site.host.plant(file, there, **OURS)
    found = site.failure()
    assert f"is missing on this server ({file} is not there, or is empty)" in found
    # So the installer asks for it, and only for it.
    lacking = {KEY_FILE: BACKUP_KEY, GOOGLE_FILE: CLIENT}[file]
    placed = install_setup.in_place(site.host.durable())
    assert placed == {BACKUP_KEY, CLIENT} - {lacking}
    saved = {"answers": {NAME: SITE, ADMINISTRATOR: "a@b.org"}}
    questions = asked(saved, True, placed, ROOT, None)
    (question,) = [each for each in questions if each.id == lacking]
    assert question.in_place is None and question.fixed is None
    assert site.run() == FIELDS
    assert site.tree() == WHOLE.tree() and site.notes == []


@pytest.mark.parametrize(
    ("spoil", "words"),
    [
        (lambda host: host.plant_link(GOOGLE_FILE, "/etc/shadow"), "symbolic links"),
        (lambda host: host.plant_link(GOOGLE_FILE.parent, "/etc"), "symbolic links"),
        (lambda host: host.plant(GOOGLE_FILE, b"x" * 65537, **OURS), "too much"),
        (lambda host: host.plant_link("/opt", "/srv"), "/opt is a link"),
    ],
)
def test_a_place_that_cannot_be_trusted_is_refused(spoil, words):
    site = installed()
    spoil(site.host)
    found = site.failure()
    assert words in found and "do not delete or create anything in it" in found


# A repair.


def test_a_repair_with_nothing_given_changes_nothing():
    site = installed()
    before = site.host.snapshot()
    assert site.again() == FIELDS
    assert site.host.snapshot() == before and site.commands() == []
    assert site.notes == [] and site.tree() == WHOLE.tree()
    assert f'"https://{SITE}"' in site.failure(name="other.example.org")
    site.host.durable().remove(YAML)
    assert f"{YAML} is missing, and" in site.failure()
    # A site's own place is where state.json says (P-13).
    site.state["yaml"] = "/srv/site.yaml"
    site.host.plant("/srv/site.yaml", WHOLE.host.read(YAML), mode=0o644)
    assert site.run() == {**FIELDS, "yaml": "/srv/site.yaml"}


# What the questions may still change.


def test_the_answers_are_settled_one_after_the_other():
    site = Site()
    assert install_setup.settled(site.host.durable()) == set()
    site.host.plant(ROOT / BEGUN, b"", **OURS)
    assert install_setup.settled(site.host.durable()) == {NAME}
    site.host.plant(ROOT / "config/deployment/bootstrap.json", b"{}", **OURS)
    assert install_setup.settled(site.host.durable()) == {NAME, ADMINISTRATOR}


# What the calls are, and whose facts these are.


@pytest.mark.parametrize(
    "argv",
    [
        (*PROVISION[:-1], OTHER),
        tuple(each.replace("target=/opt/parishkit", "target=/etc") for each in COLLECT),
        ("/usr/bin/bash", "-c", " ".join(COLLECT)),
    ],
)
def test_the_lock_holder_takes_no_other_call(argv):
    assert all(map(install_setup.holds, (PROVISION, COLLECT, REMOVE)))
    assert not install_setup.holds(argv)


def runbook(command):
    """The runbook's words for ``command``, with this site's values."""
    text = (REPOSITORY / "docs/guides/stewardship-deployment-runbook.md").read_text()
    blocks = re.findall(r"```text\n(docker run .*?)```", text, re.DOTALL)
    (words,) = [each.split() for each in blocks if f"IMAGE {command} " in each]
    values = {
        "/path/to/deployment.yaml": str(YAML),
        "RUNTIME_ROOT/cache/static": NEXT,
        "RUNTIME_ROOT": str(ROOT),
    }
    found = [word for word in words if word != "\\"]
    for old, new in values.items():
        found = [word.replace(old, new) for word in found]
    return [IMAGE if word == "IMAGE" else word for word in found]


@pytest.mark.parametrize("argv", [PROVISION, COLLECT])
def test_the_one_offs_are_the_runbooks_commands(argv):
    ours = [each for each in argv if each not in ("--pull", "never")]
    at = ours.index("--name")
    ours[at : at + 2] = []
    theirs = runbook(argv[-5 if argv is PROVISION else -3])
    theirs.remove("--rm")
    theirs[0] = D
    assert sorted(ours) == sorted(theirs)
    assert ours[ours.index(IMAGE) :] == theirs[theirs.index(IMAGE) :]


def test_the_runbook_gives_the_host_half_its_arguments_in_order():
    """Both rollbacks on the server itself, against the script's Usage line and
    the variables it reads its arguments into (#4254)."""
    script = (REPOSITORY / "tools/stewardship-upgrade-host.sh").read_text()
    (usage,) = re.findall(r"^# Usage: \S+ (.*) \[local BUILD\]$", script, re.MULTILINE)
    given = {
        "REPO": "IMAGE",
        "IMAGE": "IMAGE@sha256:PREVIOUS_DIGEST",
        "ROOT": str(ROOT),
        "PROJECT": "PROJECT",
        "YAML": str(YAML),
        "UUID": "UUID",
        "SCHEMA_CHANGE": "0",
        "MODE": "rollback",
    }
    assert usage.split() == list(given)
    text = (REPOSITORY / "docs/guides/stewardship-deployment-runbook.md").read_text()
    commands = re.findall(r"bash upgrade-host\.sh ((?:.*\\\n)+.*)\n", text)
    assert len(commands) == 2
    for command in commands:
        assert command.replace("\\\n", " ").split() == list(given.values())


def test_the_keys_check_is_the_runbooks_command():
    """But that it mounts the one file, and has the other one-offs' user."""
    text = (REPOSITORY / "docs/guides/stewardship-backup-runbook.md").read_text()
    (found,) = re.findall(r"docker run ([^`]*? backup-key-check [^\n]*)\n", text)
    options, command = re.sub(r"\\\n", " ", found).split(" IMAGE ")
    ours = " ".join(CHECK).split(f" {IMAGE} ")
    assert ours[1] == command
    for option in re.findall(r"--[a-z-]+(?: [^-\s]\S*)?", options):
        if option.split()[0] not in ("--rm", "--user", "--mount"):
            assert f" {option} " in ours[0]


def test_the_facts_kept_here_are_their_owners():
    """The owner's modules load the database's driver, which no host test
    may, so their text is read."""

    def source(name):
        return (REPOSITORY / "src/parishkit/stewardship" / name).read_text()

    ids = (runtime_paths.APPLICATION_UID, runtime_paths.APPLICATION_GID)
    assert ids == install_setup.OWNER
    provisioning = source("runtime_provisioning.py")
    assert "MAX_DOCUMENT = 1024 * 1024\n" in provisioning
    assert install_setup.MARKER_LIMIT == 1024 * 1024
    assert "_retain(completed, intent)" in provisioning
    assert '"deployment": deployment_document(configuration' in provisioning
    assert 'path = layout.deployment_directory / "bootstrap.json"' in source(
        "bootstrap.py"
    )
    assert 'paths["config"] / "deployment"' in source("runtime_paths.py")
    assert paths.BOOTSTRAPPED == ROOT / "config/deployment/bootstrap.json"
    # The words of the image's refusals, as its command writes them.
    cli = re.sub(r'"\s+"', "", source("cli.py"))
    assert all(f'"{text}"' in cli for text in REFUSED.values())
    # What a refused key's reason begins with, on its own line.
    assert f'return f"{install_setup.REFUSAL}{{error}}"' in source("backup_commands.py")
    # Where the site looks for a credential, and how it demands it.
    layout = source("runtime_paths.py")
    assert 'self.configuration.paths["credentials"] / target' in layout
    assert f'directory / "{install_setup.CREDENTIAL}"' in layout
    names = source("deployment.py")
    for name in (install_setup.GOOGLE, install_setup.BACKUP):
        assert f'        "{name}",\n' in names
    reader = source("accounts/key_files.py")
    assert f"S_IMODE(metadata.st_mode) != 0o{install_setup.SECRET:o}" in reader
    assert "metadata.st_nlink != 1" in reader
    # Caddy serves the tree from where it is put.
    golden = REPOSITORY / "tests/stewardship/fixtures/production-compose.golden.json"
    caddy = json.loads(golden.read_text())["services"]["caddy"]
    static = str(ROOT / "cache" / install_setup.STATIC)
    assert static in [each["source"] for each in caddy["volumes"]]
    script = (REPOSITORY / "tools/stewardship-upgrade-host.sh").read_text()
    assert f'static_src="$root{paths.STATIC_NEXT_AT}"' in script


def test_the_hook_is_the_installers():
    assert install.HOOKS[install_setup.setup.__name__].changes
