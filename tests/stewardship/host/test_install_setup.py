"""Stewardship's runtime root, its deployment YAML and the two one-offs that
fill the root (tier L, #3668).

``Site`` is a server on the fake host, with a fake Docker whose two one-offs
do in small steps what the image's own commands do, and refuse what those
refuse, in their words. A stop can come at any operation on a file and
before any of those steps. That the real image takes these calls is for a
real server to show.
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
from parishkit.stewardship import runtime_paths
from parishkit.stewardship.host import docker, install_host, install_setup, paths
from parishkit.stewardship.host.install_questions import ADMINISTRATOR, NAME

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
# What the image says when it refuses, with status 2 (``cli``).
REFUSED = {
    "provision-runtime": "ERROR: runtime provisioning refused or interrupted; use "
    "empty owner-only targets or resume the exact original inputs",
    "collect-static": "ERROR: static collection refused or failed; use a fresh "
    "process and an empty owner-only destination",
}
# The runbook's two commands, without ``--rm`` and with a name, and no pull.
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
REMOVE = (D, "rm", "--force", "parishkit-stewardship-update")


class Site:
    """See the module. ``stop`` is the one-offs' step before which the run
    is killed, and ``steps`` counts them; ``container`` is the one-off that
    is there; ``ends`` gives another end for a command."""

    def __init__(self):
        self.boot(FakeHost())
        for directory in ("/opt", "/etc"):
            self.host.plant_dir(directory)
        self.stop, self.steps, self.container = None, 0, False
        self.ends, self.notes, self.runs = {}, [], 0
        self.state = {"install_id": UUID}

    def boot(self, host):
        """Go on with ``host``, whose programs a kill does not keep."""
        self.host = host
        self.host.programs[D] = self.docker

    def docker(self, argv, call):
        """Docker's three calls, each only as the lock holder takes it."""
        assert install_setup.holds(argv), argv
        assert not call.env and 0 < call.limit <= 600
        self.step()
        if argv == REMOVE:
            self.container = False
            return ended(Outcome(0), call)
        if self.container:
            return ended(Outcome(125, b"Conflict. The container name is in use"), call)
        self.container = True
        command = argv[argv.index("--mount") :]
        name = next(each for each in REFUSED if each in command)
        outcome = self.ends.get(name)
        for _ in self.provision(argv) if "provision" in name else self.collect():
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
        for name in ("cache", "cache/static", "config", "config/deployment"):
            self.host.plant_dir(ROOT / name, 0o700, 10001, 10001)
            yield
        self.host.plant(ROOT / "config/web.yaml", intent, **OURS)
        yield
        self.host.plant(ROOT / DONE, intent, **OURS)
        yield

    def collect(self):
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
            note=self.notes.append,
            store=self.host.durable(),
            clock=self.host.now,
        )

    def run(self, name=SITE, image=IMAGE):
        """Run the hook as the installer does; what it returns, or
        ``killed``."""
        context = self.context(image)
        answers = {NAME: Answer(name, name), ADMINISTRATOR: Answer("a@b.org", "a")}
        try:
            return install_setup.setup(context, answers)
        except PowerCut:
            self.boot(self.host.killed())
            self.stop = None
            return "killed"
        finally:
            assert not self.host._handles

    def failure(self, **inputs):
        """Why the hook failed, with nothing changed on the disk."""
        before = self.host.snapshot()
        with pytest.raises(HookFailed) as failed:
            self.run(**inputs)
        assert self.host.snapshot() == before
        text = str(failed.value)
        assert text.isprintable() and len(text) <= install.REASON
        assert not text.endswith(".")
        return text

    def tree(self):
        """Everything on the disk, by path, but what a stop may leave beside
        it: an atomic write's leftover, and a half-made tree moved aside."""
        found = {}

        def walk(path, shape):
            aside = path.name.startswith("static.unfinished-")
            if aside or leftover_of(path.name) is not None:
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
        """The calls that were made, but for the removals."""
        return [call.argv for call in self.host.calls if call.argv != REMOVE]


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
    assert site.commands() == [PROVISION, COLLECT]
    assert site.host.names(ROOT / "cache") == ["static"]
    assert site.host.read(ROOT / "cache/static/css/b.css") == b"b"
    assert not site.container and site.notes == []
    # All of it is on the disk, whatever a power cut now takes.
    for host in site.host.reboots():
        assert host.stat(ROOT) == ("dir", 0o700, 10001, 10001)
        assert host.read(ROOT / "cache/static/css/b.css") == b"b"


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
    assert site.run() == FIELDS
    assert site.tree() == WHOLE.tree() and site.commands() == []


def test_a_half_made_static_tree_is_kept_aside():
    site = Site()
    site.stop = WHOLE.steps - 2  # Its last file is there, but not its end.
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
    site.stop = 1  # Provisioning's own first moment.
    assert site.run() == "killed"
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
        # Our own line, but now of another setting.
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
        (IN_ROOT, IN_ROOT + '    credentials: "/srv/c"\n'),
    ):
        site = with_yaml(begun, old, new)
        if repair:
            site.state |= {**FIELDS, "release": "stewardship-v1.30.0"}
        was = site.host.read(YAML)
        assert site.run() == FIELDS
        assert site.host.read(YAML) == was
        told = "deployment.bulk_family_send, deployment.operational_alerts."
        told = "deployment.paths.credentials." if "/srv/c" in new else told
        assert site.notes == [
            f"{YAML} has settings that this installer did not write. They are kept: "
            f"{told}"
        ]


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


# A repair.


def test_a_repair_looks_at_the_yaml_and_changes_nothing():
    site = done()
    site.state |= {**FIELDS, "release": "stewardship-v1.30.0"}
    before = site.host.snapshot()
    assert site.run(image=OTHER) == FIELDS
    assert site.host.snapshot() == before and site.host.calls == []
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
    # Caddy serves the tree from where it is put.
    golden = REPOSITORY / "tests/stewardship/fixtures/production-compose.golden.json"
    caddy = json.loads(golden.read_text())["services"]["caddy"]
    static = str(ROOT / "cache" / install_setup.STATIC)
    assert static in [each["source"] for each in caddy["volumes"]]
    script = (REPOSITORY / "tools/stewardship-upgrade-host.sh").read_text()
    assert f'static_src="$root{paths.STATIC_NEXT_AT}"' in script


def test_the_hook_is_the_installers():
    assert install.HOOKS[install_setup.setup.__name__].changes
