"""The table of Stewardship's Docker calls (tier L).

Each call is pinned here as it is run on a host: a change to the table is
a change to this list. ``holds``, which the lock holder asks, accepts
those and nothing else.
"""

import pytest

from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Call
from parishkit.stewardship import deployment
from parishkit.stewardship.host import docker, paths, programs, release

from .test_release import load

OWN = f"{release.REPOSITORY}@sha256:{'a' * 64}"
NEXT = f"{release.REPOSITORY}@sha256:{'b' * 64}"
POSTGRES = "postgres:18.1@sha256:" + "c" * 64
CONTAINER = "d" * 64
UUID = "0f5e3c1a-1111-4222-8333-123456789abc"
D, WORK = "/usr/bin/docker", "/run/parishkit-stewardship-update"
COMPOSE = {"compose": "/srv/app/compose.json", "project": "parish"}
COMPOSED = (D, "compose", "-f", "/srv/app/compose.json", "-p", "parish")
IN_IMAGE = "/usr/local/share/parishkit-stewardship/host"
LABEL = "label=com.docker.compose"

PINNED = {
    "find": (
        {"project": "parish", "service": "web"},
        (
            *(D, "ps", "--quiet", "--no-trunc"),
            *("--filter", f"{LABEL}.project=parish"),
            *("--filter", f"{LABEL}.service=web"),
            *("--filter", f"{LABEL}.oneoff=False"),
        ),
    ),
    "find all": (
        {"project": "parish", "service": "worker"},
        (
            *(D, "ps", "--all", "--quiet", "--no-trunc"),
            *("--filter", f"{LABEL}.project=parish"),
            *("--filter", f"{LABEL}.service=worker"),
            *("--filter", f"{LABEL}.oneoff=False"),
        ),
    ),
    "fallbacks": (
        {"container": CONTAINER},
        (
            *(D, "inspect", "--format"),
            "{{range .Config.Env}}{{if or "
            '(eq (index (split . "=") 0) "PARISHKIT_STEWARDSHIP_FAMILY_MAIL_TRANSPORT")'
            ' (eq (index (split . "=") 0) "PARISHKIT_STEWARDSHIP_MAIL_CONSUMERS")'
            "}}{{println .}}{{end}}{{end}}",
            CONTAINER,
        ),
    ),
    "services": (COMPOSE, (*COMPOSED, "config", "--services")),
    "image of": (
        {"container": CONTAINER},
        (D, "inspect", "--format", "{{.Config.Image}}", CONTAINER),
    ),
    "projects": ({}, (D, "compose", "ls", "--all", "--format", "json")),
    "settings": (
        {"root": "/srv/app"},
        (
            *("/usr/bin/jq", "-er", ".deployment | .postgres.name, .paths.backups"),
            "/srv/app/config/services/web.yaml",
        ),
    ),
    "stop": (COMPOSE, (*COMPOSED, "stop", "scheduler")),
    "start": (
        COMPOSE,
        (
            *(*COMPOSED, "up", "--detach", "--wait", "--wait-timeout", "900"),
            *("--no-recreate", "--no-deps", "--pull", "never", "scheduler"),
        ),
    ),
    "remove": ({}, (D, "rm", "--force", "parishkit-stewardship-update")),
    "create": (
        {"image": OWN},
        (
            *(D, "create", "--pull", "never", "--network", "none"),
            *("--name", "parishkit-stewardship-update", OWN),
        ),
    ),
    "copy": (
        {"whose": "target", "file": "stewardship-upgrade-host.sh"},
        (
            *(D, "cp"),
            f"parishkit-stewardship-update:{IN_IMAGE}/stewardship-upgrade-host.sh",
            f"{WORK}/target-stewardship-upgrade-host.sh",
        ),
    ),
    # The target's updater, from where its record names it (#3582).
    "copy updater": (
        {"zipapp": f"{IN_IMAGE}/parishkit-stewardship-update"},
        (
            *(D, "cp"),
            f"parishkit-stewardship-update:{IN_IMAGE}/parishkit-stewardship-update",
            f"{WORK}/target-parishkit-stewardship-update",
        ),
    ),
    "render": (
        {"root": "/srv/app", "yaml": "/srv/d.yaml", "uuid": UUID, "image": OWN},
        (
            *("/usr/bin/bash", "-c", 'exec "${@:2}" >"$1"', "bash"),
            f"{WORK}/upgrade-check.sql",
            *(D, "run", "--init", "--pull", "never", "--network", "none"),
            *("--user", "10001:10001", "--read-only", "--cap-drop", "ALL"),
            *("--security-opt", "no-new-privileges:true"),
            *("--tmpfs", "/tmp:rw,nosuid,nodev,noexec,mode=1777"),
            *("--name", "parishkit-stewardship-update"),
            *("--mount", "type=bind,source=/srv/app,target=/srv/app,readonly"),
            "--mount",
            "type=bind,source=/srv/d.yaml,target=/run/operator.yaml,readonly",
            *(OWN, "upgrade-check", "--config", "/run/operator.yaml"),
            *("--confirm-deployment", UUID),
        ),
    ),
    "query": (
        {"sql": "running-predeploy.sql", "container": CONTAINER, "database": "db"},
        (
            *("/usr/bin/bash", "-c", 'exec "${@:2}" <"$1"', "bash"),
            f"{WORK}/running-predeploy.sql",
            *(D, "exec", "--interactive", "--env"),
            "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=100s",
            *(CONTAINER, "psql", "-X", "-q", "-At", "-U", "pk_stewardship_operator"),
            *("-d", "db", "-v", "ON_ERROR_STOP=1", "-v", "tz=UTC", "-f", "-"),
        ),
    ),
    "prune": (
        {"image": OWN, "other": NEXT},
        (
            *("/usr/bin/bash", f"{WORK}/running-stewardship-prune-images.sh"),
            *("--keep", "2", "--protect", OWN, "--protect", NEXT),
            "--keep-build-cache",
        ),
    ),
    "storage": ({}, (D, "info", "--format", "{{.Driver}} {{.DockerRootDir}}")),
    "size": ({"image": OWN}, (D, "image", "inspect", "--format", "{{.Size}}", OWN)),
    "backup files": (
        {"backups": "/srv/app/backups"},
        (
            *("/usr/bin/find", "/srv/app/backups", "-mindepth", "2"),
            *("-maxdepth", "2", "-type", "f", "-printf", "%P %s\\n"),
        ),
    ),
    "digests": (
        {"pinned": POSTGRES},
        (
            *(D, "image", "inspect", "--format"),
            *("{{range .RepoDigests}}{{println .}}{{end}}", POSTGRES),
        ),
    ),
    "pull": ({"pinned": POSTGRES}, (D, "pull", "--quiet", POSTGRES)),
}


def test_every_call_is_pinned_here():
    assert set(PINNED) == set(docker.CALLS)


def test_the_names_kept_here_are_their_sources():
    image = load("host_release_files", "tools/ci/release_host_files.py")
    assert paths.IMAGE_FILES.parent == paths.IMAGE_SHARE == image.DIRECTORY
    assert {paths.IMAGE_FILES / name for name in docker.HOST_FILES} == {
        image.DIRECTORY / "host" / name.rpartition("/")[2] for name in image.HOST_FILES
    }
    assert docker.FALLBACKS == (
        deployment.FAMILY_MAIL_TRANSPORT_VARIABLE,
        deployment.MAIL_CONSUMERS_VARIABLE,
    )


@pytest.mark.parametrize("name", PINNED)
def test_each_call_is_exactly_this_and_is_one_the_holder_accepts(name):
    fields, expected = PINNED[name]
    assert docker.argv(name, **fields) == expected
    assert docker.holds(expected)
    docker.check(Call("x", expected, 5, 1))
    # Anything more, or anything less, is another call.
    assert not docker.holds((*expected, "--force"))
    assert not docker.holds(expected[:-1])


@pytest.mark.parametrize(
    "argv",
    [
        (D, "system", "prune", "--force"),
        (D, "builder", "prune", "--force"),
        (D, "pull", "--quiet", "postgres:18.1"),
        (D, "rm", "--force", "another"),
        ("/usr/bin/bash", "-c", "reboot"),
        # Two values where one name is given twice.
        tuple(
            part.replace("target=/srv/app", "target=/etc")
            for part in PINNED["render"][1]
        ),
        # The clean-up without the option that spares the build cache.
        PINNED["prune"][1][:-1],
        # The updater copied from outside the product's share, or to
        # anywhere but its one place in the working directory.
        (
            D,
            "cp",
            "parishkit-stewardship-update:/etc/shadow",
            PINNED["copy updater"][1][3],
        ),
        (
            *PINNED["copy updater"][1][:3],
            "/usr/local/sbin/parishkit-stewardship-update",
        ),
    ],
)
def test_any_other_call_is_refused(argv):
    assert not docker.holds(argv)
    with pytest.raises(programs.Unsafe):
        docker.check(Call("x", argv, 5, 1))


def test_no_call_of_the_table_runs_through_a_held_descriptor():
    with pytest.raises(programs.Unsafe, match="held descriptor"):
        docker.check(Call("x", PINNED["projects"][1], 5, 1, program_fd=9))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("root", "/srv/../etc"),
        ("root", "/srv/app,target=/etc"),
        ("root", "srv/app"),
        ("root", None),
        ("yaml", "/srv/a b.yaml"),
        ("project", "--all"),
        ("image", "ghcr.io/other/image@sha256:" + "a" * 64),
        ("image", f"{release.REPOSITORY}:1.60.0"),
        ("pinned", "postgres:18.1"),
        ("container", "web"),
        ("uuid", "not-one"),
        ("database", "db host=elsewhere"),
        ("zipapp", "/usr/local/share/parishkit-stewardship"),
        ("zipapp", "/usr/local/share/parishkit-stewardship/../../sbin/x"),
        ("zipapp", "/usr/local/share/parishkit-stewardship-x/y"),
        ("zipapp", "/usr/local/sbin/parishkit-stewardship-update"),
    ],
)
def test_a_value_of_another_form_is_refused_before_any_call(field, value):
    with pytest.raises(HookFailed, match="not in a form the updater can use"):
        docker.valid(field, value, "it")


@pytest.mark.parametrize("path", ["/srv/app", "/srv/.hidden/a..b", "/a/...x"])
def test_a_plain_path_is_accepted(path):
    assert docker.valid("root", path, "it") == path
