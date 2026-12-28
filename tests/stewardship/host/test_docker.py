"""The table of Stewardship's Docker calls (tier L).

Each call is pinned here as it is run on a host: a change to the table is
a change to this list. ``holds``, which the lock holder asks, accepts
those and nothing else.
"""

import re

import pytest

from parishkit.hosttools import timer
from parishkit.hosttools.hooks import HookFailed
from parishkit.hosttools.supervise import Call
from parishkit.stewardship import deployment
from parishkit.stewardship.host import docker, paths, programs, release

from .test_release import ROOT, load

PROJECT = "parish"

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
ONE_OFFS = (
    '"$1" ps --quiet --no-trunc --filter "label=com.docker.compose.project=$2" '
    '--filter label=com.docker.compose.oneoff=True && "$1" ps --quiet --no-trunc '
    '--filter "name=^.?$2-(upgrade|rollback)-[0-9]{8}T[0-9]{6}Z-"'
)

FACTS = "/run/parishkit-stewardship-notice.json"
TELL = ("update-notice", "--config", "/srv/app/config/services/mail-dispatch.yaml")
PINNED = {
    "awake": ({}, ("/usr/bin/systemctl", "is-active", "docker.service")),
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
    "find running": (
        {"project": "parish", "service": "mail-dispatch"},
        (
            *(D, "ps", "--quiet", "--no-trunc", "--filter", "status=running"),
            *("--filter", f"{LABEL}.project=parish"),
            *("--filter", f"{LABEL}.service=mail-dispatch"),
            *("--filter", f"{LABEL}.oneoff=False"),
        ),
    ),
    # Compose's one-offs by label, and the host half's own by name, its
    # plain ``docker run`` ones too (#3577).
    "one-offs": (
        {"project": "parish"},
        ("/usr/bin/bash", "-c", ONE_OFFS, *("bash", D, "parish")),
    ),
    "wait": (
        {"project": "parish"},
        (
            "/usr/bin/bash",
            "-c",
            f'while found=$({ONE_OFFS}) || exit 1; [ -n "$found" ]; do sleep 10; done',
            *("bash", D, "parish"),
        ),
    ),
    "health of": (
        {"container": CONTAINER},
        (
            *(D, "inspect", "--format"),
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
            CONTAINER,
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
    "debug": (
        {"container": CONTAINER},
        (
            *(D, "inspect", "--format"),
            "{{range .Config.Env}}{{if or "
            '(eq (index (split . "=") 0) "PARISHKIT_DEBUG_LOGGING")'
            "}}{{println .}}{{end}}{{end}}",
            CONTAINER,
        ),
    ),
    "services": (COMPOSE, (*COMPOSED, "config", "--services")),
    "started": (
        {"container": CONTAINER},
        (D, "inspect", "--format", "{{.State.StartedAt}}", CONTAINER),
    ),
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
    "origin": (
        {"root": "/srv/app"},
        (
            *("/usr/bin/jq", "-er", ".deployment.public_origin"),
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
    "start new": (
        COMPOSE,
        (
            *(*COMPOSED, "up", "--detach", "--wait", "--wait-timeout", "900"),
            *("--no-deps", "--pull", "never", "scheduler"),
        ),
    ),
    "start all": (
        COMPOSE,
        (
            *(*COMPOSED, "up", "--detach", "--wait", "--wait-timeout", "900"),
            *("--no-recreate", "--pull", "never"),
        ),
    ),
    "sources": (
        {"container": CONTAINER, "root": "/srv/app"},
        (
            *(D, "exec", CONTAINER, "pk-stewardship", "database-sources"),
            *("--config", "/srv/app/config/services/scheduler.yaml"),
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
    "version": (
        {"image": OWN},
        (
            *(D, "run", "--init", "--pull", "never", "--network", "none"),
            *("--user", "10001:10001", "--read-only", "--cap-drop", "ALL"),
            *("--security-opt", "no-new-privileges:true"),
            *("--tmpfs", "/tmp:rw,nosuid,nodev,noexec,mode=1777"),
            *("--name", "parishkit-stewardship-update", OWN, "--version"),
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
    "offsite": (
        {"container": CONTAINER, "database": "db"},
        (
            *(D, "exec", "--env"),
            "PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=100s",
            *(CONTAINER, "psql", "-X", "-q", "-At", "-U", "pk_stewardship_operator"),
            *("-d", "db", "-v", "ON_ERROR_STOP=1", "-c"),
            "SELECT backup_target IS NOT NULL AND delegated_email IS NOT NULL "
            "FROM public.stewardship_backup_destination_v1()",
        ),
    ),
    "uploader": (
        {},
        (
            *("/usr/bin/bash", "-c"),
            'eval "$(sed -n "\\%^# BEGIN host crontab collection%,'
            '\\%^# END host crontab collection%p" "$1")" && uploader_cron_lines',
            *("bash", f"{WORK}/running-stewardship-upgrade-host.sh"),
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
    "host half": (
        {
            **{"image": NEXT, "root": "/srv/app", "project": "parish"},
            **{"yaml": "/srv/d.yaml", "uuid": UUID, "schema": "1"},
        },
        (
            *("/usr/bin/bash", f"{WORK}/target-stewardship-upgrade-host.sh", "-"),
            *(NEXT, "/srv/app", "parish", "/srv/d.yaml", UUID, "1", "upgrade"),
        ),
    ),
    # Going back to the release before (P-7).
    "host back": (
        {
            **{"image": NEXT, "root": "/srv/app", "project": "parish"},
            **{"yaml": "/srv/d.yaml", "uuid": UUID},
        },
        (
            *("/usr/bin/bash", f"{WORK}/target-stewardship-upgrade-host.sh", "-"),
            *(NEXT, "/srv/app", "parish", "/srv/d.yaml", UUID, "0", "rollback"),
        ),
    ),
    # Its last checks alone (#3664).
    "host checks": (
        {
            **{"image": NEXT, "root": "/srv/app", "project": "parish"},
            **{"yaml": "/srv/d.yaml", "uuid": UUID, "schema": "1"},
        },
        (
            *("/usr/bin/bash", f"{WORK}/target-stewardship-upgrade-host.sh", "-"),
            *(NEXT, "/srv/app", "parish", "/srv/d.yaml", UUID, "1", "check"),
        ),
    ),
    "credentials": (
        {"root": "/srv/app"},
        ("/usr/bin/jq", "-er", ".deployment.paths.credentials", TELL[-1]),
    ),
    # The live schema (#3591): at most 8 MiB, by a one-off with a name.
    "schema": (
        COMPOSE | {"root": "/srv/app"},
        (
            *("/usr/bin/bash", "-c", 'ulimit -f 8192 && exec "${@:2}" >"$1"'),
            *("bash", "/run/parishkit-stewardship-update/live-schema.json"),
            *(*COMPOSED[:4], "-f"),
            "/run/parishkit-stewardship-update/schema-service.json",
            *("-p", "parish", "run", "--name", "parishkit-stewardship-update"),
            *("--rm", "--no-deps", "-T", "migration", "schema-fingerprint"),
            *("--config", "/srv/app/config/services/migration.yaml"),
        ),
    ),
    # HT-R-026's notice (#3590): the facts by a file, never in the arguments.
    "tell": (
        COMPOSE | {"root": "/srv/app"},
        (
            *("/usr/bin/bash", "-c", 'exec "${@:2}" <"$1"', "bash", FACTS),
            *(*COMPOSED[:4], "-f", "/run/parishkit-stewardship-notice-service.json"),
            *("-p", "parish", "run", "--rm", "--no-deps", "-T", "mail-dispatch"),
            *TELL,
        ),
    ),
    "tell inside": (
        {"container": CONTAINER, "root": "/srv/app"},
        (
            *("/usr/bin/bash", "-c", 'exec "${@:2}" <"$1"', "bash", FACTS),
            *(D, "exec", "--interactive", CONTAINER, "pk-stewardship", *TELL),
        ),
    ),
}
# What goes with the host half's call; the clean-up is given the first alone
# (#3828), and no other call any.
ENV = (
    ("PARISHKIT_UPDATE_RUN_ID", "run-1"),
    ("PARISHKIT_UPDATE_PROGRESS_FILE", "/x"),
)
GIVEN = {
    **dict.fromkeys(
        ("host half", "host back", "host checks"), {"env": ENV, "silent": True}
    ),
    "prune": {"env": ENV[:1]},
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


def test_the_one_off_names_waited_for_are_the_host_halfs_own():
    # #3577, HT-R-047's "When to read it": the host half's plain
    # ``docker run`` containers (the retarget, the static files) carry no
    # Compose label, so they are found by the names it gives them.
    script = (ROOT / "tools" / "stewardship-upgrade-host.sh").read_text()
    prefix = 'oneoff_prefix="$project-$mode-$(date -u +%Y%m%dT%H%M%SZ)-$$"'
    assert script.count(prefix) == 1
    assert "upgrade) step" in script and "rollback) step" in script
    # Every container it names is named after that prefix.
    named = re.findall(r"--name (\S+)", script)
    assert named and set(named) == {'"$oneoff_name"'}
    given = set(re.findall(r"oneoff_name=(\S+)", script)) - {'""'}
    assert given and all(each.startswith("$oneoff_prefix-") for each in given)
    (expression,) = re.findall(r'name=(\S+)"', docker.ONE_OFFS)
    found = re.compile(expression.replace("$2", PROJECT))
    for name in (
        f"/{PROJECT}-upgrade-20261220T031500Z-4242-retarget",
        f"{PROJECT}-rollback-20261220T031500Z-17-collect-static",
        f"{PROJECT}-upgrade-20261220T031500Z-4242-backup",
    ):
        assert found.search(name), name
    for name in (
        f"/{PROJECT}-web-1",
        f"{PROJECT}-backup-worker-run-0123abcd",
        docker.ONE_OFF,
        "other-upgrade-20261220T031500Z-1-x",
    ):
        assert not found.search(name), name


@pytest.mark.parametrize("name", PINNED)
def test_each_call_is_exactly_this_and_is_one_the_holder_accepts(name):
    fields, expected = PINNED[name]
    assert docker.argv(name, **fields) == expected
    assert docker.holds(expected)
    ours = GIVEN.get(name, {})
    docker.check(Call("x", expected, 5, 1, **ours))
    # Neither without what goes with it, nor with anything else.
    others = ({"env": ENV[:1]}, {"silent": True}, {"env": ENV}, {})
    for other in (other for other in others if other != ours):
        with pytest.raises(programs.Unsafe, match="not as the updater makes"):
            docker.check(Call("x", expected, 5, 1, **other))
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
        # The host half as a rollback that may migrate, and as the running
        # release's copy.
        (*PINNED["host half"][1][:-1], "rollback"),
        (D, *PINNED["host half"][1][1:]),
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


def test_no_call_but_the_host_half_may_be_silent():
    # A call outside the table, which programs.check alone would let run,
    # loses no output either (HT-R-047, #3549).
    argv = (str(paths.CURL), "-s", "https://example.org")
    docker.check(Call("x", argv, 5, 1))
    with pytest.raises(programs.Unsafe, match="not as the updater makes"):
        docker.check(Call("x", argv, 5, 1, silent=True))


@pytest.mark.parametrize(
    "given",
    [
        {},
        {"env": (("TZ", "UTC"),)},
        {"silent": True},
        {"program_fd": 9},
        {"locks": (3,)},
    ],
)
def test_the_timers_questions_of_systemd_pass_only_as_they_are(given):
    # #3574: the update policy asks systemd two things, and a timer's run
    # whether Docker runs, each whole, with nothing else given; any other
    # form is refused like any call. #3584: so do the units' two calls.
    unit = ("/usr/bin/systemctl", "is-active", "docker.service")
    service = "parishkit-stewardship-update.service"
    limits = ("/usr/bin/systemctl", "show", "--property=TimeoutStopUSec")
    units = {(*limits, "--property=KillMode", service)}
    units.add(("/usr/bin/systemctl", "daemon-reload"))
    more = docker.ASKED - timer.CALLS
    assert more == {unit, *units}
    for argv in sorted(docker.ASKED):
        call = Call("x", argv, 5, 1, **given)
        if not given:
            docker.check(call)
            continue
        # A lock holder's call names no holder here: refused all the same.
        with pytest.raises((programs.Unsafe, ValueError)):
            docker.check(call)
    start = ("/usr/bin/systemctl", "start", "docker.service")
    for argv in ((*min(timer.CALLS), "--more"), (*unit, "--more"), start):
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
