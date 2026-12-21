"""The release's schema fingerprint and upgrade proof (#3496; host-tooling
spec, HT-R-045): tools/ci/release_fingerprint.py, with every program it starts
replaced by a stand-in.

The real run, on real images, is test_release_fingerprint_container.py;
release.yml's use of it is in test_release_image.py.
"""

import importlib.util
import json
import re
import shlex
import signal
import subprocess
from ipaddress import ip_network
from pathlib import Path

import pytest
import yaml

from parishkit.stewardship.deployment import DeploymentProfile, load_deployment
from parishkit.stewardship.runtime_network import RuntimeNetwork
from parishkit.stewardship.runtime_provisioning import provisioning_plan

from . import test_release_fingerprint_container as container

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "ci_release_fingerprint", ROOT / "tools" / "ci" / "release_fingerprint.py"
)
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)

PACKAGE = "ghcr.io/epiphany40223/parishkit/stewardship@sha256:"
NEW, OLD = PACKAGE + "a" * 64, PACKAGE + "b" * 64
LOCAL = "parishkit-stewardship:development"
TAG = "stewardship-v1.52.0"
SIGNER = "https://github.com/epiphany40223/parishkit/.github/workflows/release.yml"
ISSUER = "https://token.actions.githubusercontent.com"


class Programs:
    """Stands in for subprocess.run: records each command, and answers it.

    ``answers`` maps a piece of a command to (exit status, output), or to an
    exception to raise; the first that matches counts.
    """

    def __init__(self, **answers):
        """Start with the answers a whole, equal run needs."""
        self.commands = []
        self.record = {"stewardship_image": OLD}
        self.answers = {
            "--expected": (0, "schema=equal\n"),
            "schema-fingerprint": (0, "the fingerprint\n"),
            "{{.Mountpoint}}": (0, "/volumes/x\n"),
            "{{.Id}}": (0, f"sha256:{'c' * 64}\n"),
            "ps -aq": (0, "one two\n"),
        } | answers

    def __call__(self, command, **_):
        """Answer one command as subprocess.run would."""
        line = " ".join(command)
        self.commands.append(line)
        if command[0] == "curl":
            path = Path(command[command.index("-o") + 1])
            path.write_text(json.dumps(self.record))
        if "--entrypoint cat" in line:
            # The topology: what the last render was given as its image.
            rendered = [c for c in self.commands if " --image " in c][-1]
            image = re.search(r" --image (\S+)", rendered).group(1)
            return subprocess.CompletedProcess(
                command, 0, f'{{"image": "{image}"}}', ""
            )
        for piece, answer in self.answers.items():
            if piece in line:
                if isinstance(answer, BaseException):
                    raise answer
                return subprocess.CompletedProcess(command, *answer, "")
        return subprocess.CompletedProcess(command, 0, "", "")

    def of(self, site):
        """One install's commands, in order."""
        return [line for line in self.commands if site in line]


@pytest.fixture
def start(tmp_path, monkeypatch):
    """Run the tool against stand-ins: (exit status, programs, the file)."""
    monkeypatch.setenv("SIGNER", SIGNER)
    monkeypatch.setenv("OIDC_ISSUER", ISSUER)
    out = tmp_path / "schema-fingerprint.json"

    def run(programs, *, image=NEW, previous=("--previous-tag", TAG)):
        programs.sleeps = []
        monkeypatch.setattr(tool.time, "sleep", programs.sleeps.append)
        monkeypatch.setattr(tool.subprocess, "run", programs)
        status = tool.main(["--image", image, "--out", str(out), *previous])
        return status, programs, out

    return run


def test_both_installs_are_made_by_their_own_images_and_compared(start, capsys):
    """The new image makes the file from a fresh install; the previous one
    installs itself; the new one upgrades it, reads it and compares."""
    status, programs, out = start(Programs())
    assert status == 0
    assert out.read_text() == "the fingerprint\n"
    assert out.stat().st_mode & 0o004, "the image's user reads it through a mount"
    fresh, upgraded = programs.of("schema-fresh"), programs.of("schema-upgraded")
    assert not any(OLD in line for line in fresh)
    # Never both at once: they have the same networks.
    assert programs.commands.index(upgraded[0]) > programs.commands.index(fresh[-1])
    provision, retarget = (
        next(n for n, line in enumerate(upgraded) if command in line)
        for command in (f"{OLD} provision-runtime", f"{NEW} retarget-image")
    )
    old, new = upgraded[provision:retarget], upgraded[retarget:]
    assert not any(NEW in line for line in old)
    assert not any(OLD in line for line in new)
    for part in (old, new):
        steps = [
            next(n for n, line in enumerate(part) if line.endswith(step))
            for step in (" pull postgres", " --wait postgres", " -T migration")
        ]
        steps.append(
            next(n for n, line in enumerate(part) if "database-grants --config" in line)
        )
        assert steps == sorted(steps)
    roles = next(n for n, line in enumerate(old) if " database-roles " in line)
    assert roles < next(n for n, line in enumerate(old) if line.endswith(" migration"))
    (comparison,) = (line for line in programs.commands if "--expected" in line)
    assert f"--volume {out}:/run/schema-fingerprint.json:ro migration" in comparison
    assert comparison.endswith("--expected /run/schema-fingerprint.json")
    assert "equals a fresh install" in capsys.readouterr().out


# The host half's one-offs that act on a site's own configuration.
NEEDS_A_SITE = {
    *("base-migration", "base-grants", "users-preview", "users-upgrade"),
    "reports-upgrade",
}


def host_step_4(host):
    """The commands of the host half's step 4 that need no site, read from its
    text in the order of the calls: psql's, and each one-off's service and
    arguments. Each call of its ``grants`` counts as the one-off it makes."""
    step = host[
        host.index('step "4. Migration"') : host.index("4. Migration: not repeated")
    ]
    step = re.sub(r"^\s*#.*\n", "", step, flags=re.M)
    step = re.sub(r"\s*\\\n\s*", " ", step).replace(" 2>&1", "")
    body = re.compile(r"^ *grants\(\) \{\n *oneoff (.*)\n *\}\n", re.M)
    (grants,) = body.findall(step)
    step = body.sub("", step)
    # A call where a command may stand, up to what ends it outside quotes.
    calls = re.findall(
        r"(?:(?:^|[;&|!(]|\bthen|\belse|\bdo|\bif)\s*(oneoff|grants)|exec -T postgres) "
        r"((?:\"[^\"]*\"|[^;&|<>)\"\n])*)",
        step,
        re.M,
    )
    assert step.count("oneoff") == sum(program == "oneoff" for program, _ in calls)
    commands = []
    for program, arguments in calls:
        words = shlex.split(arguments)
        if program == "grants":
            words = shlex.split(grants.replace("$1", *words))
        if not program:
            commands.append(words)
        elif words[2] not in NEEDS_A_SITE:  # LIMIT WHAT NAME SERVICE [ARGS...]
            commands.append(words[3:])
    return commands


def test_the_upgrade_runs_the_host_halfs_commands(start):
    """Exactly the commands of the host half's step 4 that change the schema or
    the grants run here, as they run there and in that order. One that is
    added, dropped, repeated or moved there fails this test until the tool
    does the same, or it is named as one that needs a site."""
    host = (ROOT / "tools/stewardship-upgrade-host.sh").read_text()
    _, programs, _ = start(Programs())
    site = programs.of("schema-upgraded")
    first = next(n for n, line in enumerate(site) if f"{NEW} retarget-image" in line)
    (retarget,) = re.findall(r'"\$image" (retarget-image --config \S+ --image)', host)
    # The YAML has another place in the volume.
    yaml_there = f"{tool.MOUNT}/deployment.yaml"
    assert retarget.replace("/run/operator.yaml", yaml_there) in site[first]
    ran = [
        re.sub(r"(?<=--confirm-deployment )\S+", "$uuid", line.split(separator)[1])
        for line in site[first:]
        for separator in (" exec -T postgres ", " run --rm -T ")
        if separator in line and "schema-fingerprint" not in line
    ]
    there = [" ".join(words) for words in host_step_4(host)]
    there = [line.replace("$services", tool.SERVICES) for line in there]
    there = [line.replace("$database", "stewardship") for line in there]
    # Step 3 ends with the reload of the source rules.
    reload = ran.pop(0)
    assert reload == there[0].partition(" -c ")[0] + " -c SELECT pg_reload_conf()"
    assert '-c "SELECT pg_reload_conf()"' in host
    assert ran == there
    assert len(there) == 4
    # The same isolation as the host half's offline commands.
    isolated = re.search(r"^isolated=\((.*?)\)$", host, re.M | re.S).group(1)
    assert " ".join(isolated.split()) == " ".join(tool.ISOLATED)


def test_a_difference_is_named_and_stops_the_release(start, capsys):
    """The objects, then one line that says the version is spent."""
    report = "missing indexes a_b expected=1 live=-\nschema=different count=1\n"
    status, programs, _ = start(Programs(**{"--expected": (3, report)}))
    assert status == 1
    output = capsys.readouterr().out
    assert "missing indexes a_b" in output
    (error,) = (line for line in output.splitlines() if "::error::" in line)
    assert error.startswith("::error::Never publish this release")
    assert f"from {TAG} " in error and "schema=different count=1" in error
    assert "Its version is spent" in error and "re-run" not in error
    assert programs.commands[-1].endswith("pk-release-schema-upgraded")


RE_RUN = "Unless the output above shows a fault of the release itself, re-run"
OWN = "::error::A release's own command refused or failed: "


@pytest.mark.parametrize(
    ("answers", "said", "advice"),
    [
        # A release's own command, which a re-run mostly repeats.
        ({"-T migration": (2, "why")}, "-T migration failed (exit 2) after", OWN),
        ({"database-grants --config": (1, "excess")}, "database-grants", OWN),
        ({"--limits-only": (1, "too few")}, "database-grants failed", OWN),
        ({"retarget-image": (1, "")}, "retarget-image failed (exit 1)", OWN),
        ({"--expected": (2, "refused")}, "failed (exit 2)", OWN),
        # The status alone is not enough (the schema guide).
        ({"--expected": (0, "")}, "did not say whether the schemas are equal", OWN),
        ({"--expected": (3, "")}, "did not say whether the schemas are equal", OWN),
        (
            {"--expected": (0, "schema=different count=1")},
            "did not say whether the schemas are equal",
            OWN,
        ),
        # Anything else.
        (
            {"-T migration": subprocess.TimeoutExpired("x", 600, b"half", None)},
            "-T migration was stopped at its limit of 600 s after",
            RE_RUN,
        ),
        ({"--wait postgres": (1, "")}, "--wait postgres failed (exit 1)", RE_RUN),
        ({"cosign verify ": (1, "no signature")}, "cosign verify", RE_RUN),
        ({"docker pull": OSError("no docker")}, "no docker", RE_RUN),
    ],
)
def test_any_other_failure_stops_it_too(start, capsys, answers, said, advice):
    """It says what failed, with the limit and the time, and whether a re-run
    can help; what was started is removed."""
    status, programs, _ = start(Programs(**answers))
    assert status == 1
    output = capsys.readouterr().out
    (error,) = (line for line in output.splitlines() if "::error::" in line)
    assert said in error and advice in error
    assert "Never publish" not in error
    for site in ("pk-release-schema-fresh", "pk-release-schema-upgraded"):
        if made := programs.of(site):
            assert made[-1] == f"docker volume rm --force {site}"
            assert "docker rm -fv one two" in programs.commands


@pytest.mark.parametrize("stuck", ["docker rm -fv", " down ", "volume rm"])
def test_what_cannot_be_removed_costs_no_release(start, capsys, stuck):
    """The runner is thrown away. Every other step is still tried."""
    status, programs, _ = start(Programs(**{stuck: (1, "in use")}))
    assert status == 0
    for site in ("pk-release-schema-fresh", "pk-release-schema-upgraded"):
        commands = "\n".join(programs.commands)
        assert f"ps -aq --filter label=com.docker.compose.project={site}" in commands
        assert f"{site}.json down --volumes --remove-orphans" in commands
        assert f"docker volume rm --force {site}" in commands
    assert "::warning::pk-release-schema-fresh is not wholly removed" in (
        capsys.readouterr().out
    )


def test_every_container_of_an_install_can_be_found(start):
    """Compose labels its own; plain Docker's get the same label, as one whose
    client was stopped at a limit goes on running."""
    _, programs, _ = start(Programs())
    plain = [line for line in programs.commands if line.startswith("docker run ")]
    assert plain
    for line in plain:
        (site,) = re.findall(r"source=([^,]+),", line)
        assert f" --label com.docker.compose.project={site} " in line


@pytest.mark.parametrize("site", ["fresh", "upgraded"])
def test_another_runs_install_is_left_alone(start, capsys, site):
    """A second run with the same name must not remove the first one's."""
    name = f"pk-release-schema-{site}"
    status, programs, _ = start(Programs(**{"volume ls": (0, f"other\n{name}\n")}))
    assert status == 1
    assert f"the volume {name} exists: another run is using it" in (
        capsys.readouterr().out
    )
    assert not programs.of(name)


def test_a_signal_ends_it_by_way_of_the_clean_up(start, monkeypatch, capfd):
    """128 plus the signal; a second one doesn't cut the clean-up short
    (PS-R-016). No signal is sent here: the handler is called."""
    handlers = {}
    monkeypatch.setattr(tool.signal, "signal", handlers.__setitem__)
    with pytest.raises(SystemExit) as ended:
        tool.stop(signal.SIGTERM, None)
    assert ended.value.code == 143
    assert "Stopped by SIGTERM" in capfd.readouterr().err
    assert set(handlers) == {signal.SIGHUP, signal.SIGINT, signal.SIGTERM}
    assert all(handler(15, None) is None for handler in handlers.values())
    programs = Programs(**{"-T migration": ended.value})
    with pytest.raises(SystemExit):
        start(programs)
    assert programs.commands[-1] == "docker volume rm --force pk-release-schema-fresh"


@pytest.mark.parametrize(
    "read",
    [
        *("curl ", "cosign verify-blob-attestation", "cosign verify "),
        *("docker pull ", "pull postgres"),
    ],
)
def test_a_registry_or_github_gets_three_tries(start, read):
    """An outage of a moment must not cost a release its night."""
    status, programs, _ = start(Programs(**{read: (1, "429")}))
    assert status == 1
    tries = [line for line in programs.commands if read in line]
    assert len(tries) == 3 and len(set(tries)) == 1
    assert programs.sleeps == [10, 10]


def test_nothing_else_is_tried_again(start):
    """A migration that failed may have done a part of its work."""
    _, programs, _ = start(Programs(**{"-T migration": (1, "")}))
    assert len([c for c in programs.commands if c.endswith("-T migration")]) == 1
    assert not programs.sleeps


def test_the_previous_image_is_its_own_releases_verified(start):
    """Its record first, then the image that names, each for the exact
    identity of that release's tag; nothing of it runs before that."""
    _, programs, _ = start(Programs())
    downloads = [line.split()[-1] for line in programs.commands[:2]]
    page = "https://github.com/epiphany40223/parishkit/releases/download"
    assert downloads == [
        f"{page}/{TAG}/release.json",
        f"{page}/{TAG}/release.json.sigstore.json",
    ]
    who = (
        f"--certificate-identity {SIGNER}@refs/tags/{TAG} "
        f"--certificate-oidc-issuer {ISSUER}"
    )
    blob, image = programs.commands[2:4]
    assert blob.startswith("cosign verify-blob-attestation --bundle ")
    assert f"--type https://slsa.dev/provenance/v1 {who} " in blob
    assert image == f"cosign verify {who} {OLD}"


@pytest.mark.parametrize(
    ("change", "used"),
    [
        # A later slice's field must not stop the release after it.
        ({"upgrade": {"schema_change": True}}, True),
        ({"stewardship_image": "ghcr.io/other/stewardship@sha256:" + "a" * 64}, False),
        ({"stewardship_image": None}, False),
    ],
)
def test_the_previous_image_is_the_releases_own_by_digest(start, change, used):
    """Any other is refused before Docker is given it."""
    programs = Programs()
    programs.record |= change
    status, programs, _ = start(programs)
    assert status == (0 if used else 1)
    assert any(line.startswith("docker") for line in programs.commands) == used


def test_it_can_be_tried_on_an_image_that_was_only_built(start):
    """It is recorded under its own ID, as Production admits only a digest of
    the release's package, and run by its name; nothing is verified."""
    _, programs, _ = start(Programs(), image=LOCAL, previous=("--previous-image", OLD))
    stand_in = f"{PACKAGE}{'c' * 64}"
    rendered = [line for line in programs.commands if " --image " in line]
    assert [re.search(r" --image (\S+)", line).group(1) for line in rendered] == [
        stand_in,
        OLD,
        stand_in,
    ]
    assert f"{LOCAL} retarget-image" in rendered[-1]
    assert not any(line.startswith(("cosign", "curl")) for line in programs.commands)
    assert f"docker pull --quiet {OLD}" in programs.commands
    assert f"docker pull --quiet {LOCAL}" not in programs.commands


def test_the_topology_runs_the_image_itself(tmp_path, monkeypatch):
    """The stand-in never reaches Docker Compose."""
    monkeypatch.setattr(tool.subprocess, "run", Programs())
    site = tool.Site("site", tmp_path)
    site.render(LOCAL, "retarget-image", "compose.json")
    assert json.loads(site.topology.read_text()) == {"image": LOCAL}


def test_the_deployment_is_one_that_a_site_could_have():
    """The loader and provision-runtime take it, as Production, and write the
    documents that the tool names; its networks overlap neither a runtime's
    defaults nor the pools Docker gives networks from."""
    configuration = load_deployment(
        document=yaml.safe_load(tool.DEPLOYMENT), environ={}
    )
    assert configuration.profile is DeploymentProfile.PRODUCTION
    documents = provisioning_plan(configuration, image=NEW)[3]
    assert {str(path) for path in documents} >= {
        f"{tool.SERVICES}/{name}"
        for name in (
            *("compose-initial.json", "compose.json"),
            *("migration.yaml", "database-provision.yaml"),
        )
    }
    own, default = configuration.runtime_network, RuntimeNetwork()
    for mine in (own.backend, own.proxy, own.offline):
        for other in (
            *(default.backend, default.proxy, default.offline),
            *("172.16.0.0/12", "192.168.0.0/16"),
        ):
            assert not ip_network(mine).overlaps(ip_network(other)), (mine, other)


@pytest.mark.parametrize(
    ("answers", "withdrawn", "used"),
    [
        ({}, (), "1.53.0"),
        # Its tag is there, its publication isn't yet.
        ({"1.53.0": (0, "404")}, (), "1.52.0"),
        # Its record can still be downloaded, as a withdrawn release's can.
        ({}, ("stewardship-v1.53.0",), "1.52.0"),
        # An outage says nothing about the release.
        ({"1.53.0": (0, "503")}, (), None),
        ({"1.53.0": (28, "000")}, (), None),
        ({"1.53.0": (18, "200")}, (), None),
        ({"releases": (0, "404")}, (), None),
    ],
)
def test_a_pull_request_starts_from_the_releases_own_predecessor(
    tmp_path, monkeypatch, answers, withdrawn, used
):
    """The container test's choice: check-tag's list of releases, and the one
    before only when GitHub says that a release isn't there."""
    changelog = tmp_path / "changelog.md"
    changelog.write_text("## [1.53.0](x) (y)\n\n## [1.52.0](x) (y)\n")
    monkeypatch.setattr(container, "CHANGELOG", changelog)
    monkeypatch.setattr(container.release_tags, "UNPUBLISHED_TAGS", withdrawn)
    programs = Programs(**answers, curl=(0, "200"))
    monkeypatch.setattr(container.subprocess, "run", programs)
    if used is None:
        with pytest.raises(pytest.fail.Exception, match="published"):
            container.last_published(tmp_path)
        assert len(programs.commands) == (2 if "releases" in answers else 1)
    else:
        assert container.last_published(tmp_path) == OLD
        assert f"/stewardship-v{used}/" in programs.commands[-1]
