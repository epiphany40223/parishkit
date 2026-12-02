"""The migrated template is current, used once, and never trusted blindly (#2534)."""

import shutil
import subprocess
from pathlib import Path

import pytest

import parishkit
from parishkit.stewardship import quality_ci as ci
from parishkit.stewardship import quality_template as qt

ROOT = Path(__file__).resolve().parents[2]
# The package actually imported, wherever the suite runs.
PACKAGE = Path(parishkit.__file__).resolve().parent
DIGEST = "a" * 64


def migration_directories(package):
    """Every directory a fresh migrate reads migrations or frozen SQL from."""
    return sorted(
        path.relative_to(package)
        for path in package.rglob("migrations")
        if path.is_dir() and "__pycache__" not in path.parts
    ) + [Path("stewardship/schema")]


def test_the_digest_covers_every_file_django_and_the_migrations_read():
    """Every migration module Django loads, every frozen SQL file, the schema
    baseline and the settings are digest inputs: the inputs are the whole
    package but its bytecode caches."""
    from django.db.migrations.loader import MigrationLoader

    inputs = set(qt.digest_inputs(PACKAGE))
    every = {
        path
        for path in PACKAGE.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    assert inputs == every
    loader = MigrationLoader(None, ignore_no_migrations=True)
    modules = {
        Path(type(migration).__module__.replace(".", "/") + ".py")
        for (app, _), migration in loader.disk_migrations.items()
        if app.startswith("stewardship_")
    }
    assert len(modules) > 200
    assert {PACKAGE.parent / module for module in modules} <= inputs
    schema = PACKAGE / "stewardship/schema"
    sql = set(schema.glob("*.sql")) | set(schema.glob("migrations/*.sql"))
    assert schema / "functions.sql" in sql and len(sql) > 200
    assert sql <= inputs
    assert PACKAGE / "stewardship/settings/database_test.py" in inputs


@pytest.fixture
def package(tmp_path):
    """A copy of the package's migration directories and a few other inputs."""
    copy = tmp_path / "parishkit"
    for directory in migration_directories(PACKAGE):
        shutil.copytree(
            PACKAGE / directory,
            copy / directory,
            ignore=shutil.ignore_patterns("__pycache__"),
            dirs_exist_ok=True,
        )
    (copy / "stewardship/settings").mkdir(parents=True)
    (copy / "stewardship/settings/base.py").write_text("DEBUG = False\n")
    return copy


def test_adding_a_file_to_any_migrations_directory_changes_the_digest(package):
    """A new migration, frozen SQL file or helper anywhere changes the key."""
    before = qt.migration_digest(package, distributions=[])
    directories = migration_directories(PACKAGE)
    assert len(directories) >= 10
    for directory in directories:
        added = package / directory / "9999_new.py"
        added.write_text("# new\n")
        assert qt.migration_digest(package, distributions=[]) != before, directory
        added.unlink()
    assert qt.migration_digest(package, distributions=[]) == before


def test_any_edit_rename_or_dependency_change_changes_the_digest(package):
    """Content, names and installed versions are all part of the key;
    bytecode caches are not."""
    before = qt.migration_digest(package, distributions=[("django", "5.2.17")])
    functions = package / "stewardship/schema/functions.sql"
    original = functions.read_bytes()
    functions.write_bytes(original + b"\n")
    assert qt.migration_digest(package, distributions=[("django", "5.2.17")]) != before
    functions.write_bytes(original)
    settings = package / "stewardship/settings/base.py"
    settings.rename(settings.with_name("base2.py"))
    assert qt.migration_digest(package, distributions=[("django", "5.2.17")]) != before
    settings.with_name("base2.py").rename(settings)
    assert qt.migration_digest(package, distributions=[("django", "5.2.18")]) != before
    cache = package / "stewardship/__pycache__"
    cache.mkdir()
    (cache / "x.cpython-312.pyc").write_bytes(b"\0")
    assert qt.migration_digest(package, distributions=[("django", "5.2.17")]) == before


def test_the_default_digest_is_the_imported_package_and_installed_versions():
    """Without arguments the digest describes the code that actually runs."""
    import importlib.metadata

    versions = [
        (str(dist.metadata["Name"]).lower(), str(dist.version))
        for dist in importlib.metadata.distributions()
    ]
    assert qt.migration_digest() == qt.migration_digest(PACKAGE, versions)


class Connection:
    """A fake maintenance connection holding one database label."""

    def __init__(self, marker, present=True, fail=False):
        self.marker, self.present, self.fail = marker, present, fail
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, parameters=None):
        """Answer the label query; record anything else."""
        if self.fail:
            raise OSError("connection refused")
        if isinstance(query, str) and query.startswith("SELECT shobj_description"):
            assert parameters == ["test_stewardship_tests"]
            self.statements.append("read")
            return self
        self.statements.append("write")
        self.marker = None
        return self

    def fetchone(self):
        """The label row, or none when the database is absent."""
        return (self.marker,) if self.present else None


SETTINGS = qt.postgres_settings()


def test_a_matching_label_is_claimed_and_cleared():
    """The session keeps the copy and clears its label before using it."""
    connection = Connection(qt.MARKER + DIGEST)
    reason = qt.claim(SETTINGS, DIGEST, opener=lambda settings: connection)
    assert reason == f"kept the migrated template {DIGEST[:12]}"
    assert connection.statements == ["read", "write"] and connection.marker is None


@pytest.mark.parametrize(
    "connection",
    [
        Connection(qt.MARKER + "b" * 64),
        Connection(None),
        Connection(DIGEST),
        Connection(None, present=False),
        Connection(qt.MARKER + DIGEST, fail=True),
    ],
    ids=["other digest", "no label", "bare digest", "no database", "error"],
)
def test_anything_but_a_matching_label_migrates(connection):
    """A stale, unlabelled, absent or unreadable database is never kept."""
    assert qt.claim(SETTINGS, DIGEST, opener=lambda settings: connection) is None
    assert "write" not in connection.statements


def test_a_failed_connection_is_logged_and_migrates(capsys):
    """An error never keeps a database; the job log says why."""

    def refuse(settings):
        """Fail as an unreachable cluster would."""
        raise OSError("refused")

    assert qt.claim(SETTINGS, DIGEST, opener=refuse) is None
    assert "cannot check the template (OSError); migrating" in capsys.readouterr().err


def test_sessions_outside_a_provisioned_job_keep_pytest_djangos_choice():
    """Without the ready file, keepdb is exactly --reuse-db: no wait, no claim."""

    def never():
        """A digest must not even be computed."""
        raise AssertionError

    assert qt.keep_database(False, SETTINGS, environ={}, digest=never) == (False, None)
    assert qt.keep_database(True, SETTINGS, environ={}, digest=never) == (True, None)


def test_a_provisioned_session_waits_then_claims(tmp_path, monkeypatch):
    """Inside a job the session waits for its cluster and keeps only a claim."""
    ready = tmp_path / "ready"
    ready.write_text("ready\n")
    environ = {qt.READY_ENV: str(ready)}
    claims = []

    def claim(settings_dict, digest):
        """Record the claim; succeed only for the current digest."""
        claims.append(digest)
        return "kept" if digest == DIGEST else None

    monkeypatch.setattr(qt, "claim", claim)
    assert qt.keep_database(False, SETTINGS, environ, lambda: DIGEST) == (True, "kept")
    assert qt.keep_database(False, SETTINGS, environ, lambda: "c" * 64) == (
        False,
        "no current migrated template; migrating from scratch",
    )
    assert claims == [DIGEST, "c" * 64]


def test_waiting_for_the_clusters_gives_up_naming_limit_and_elapsed(tmp_path):
    """A job that never releases its sessions fails them with a clear reason."""
    now = [0.0]
    with pytest.raises(RuntimeError) as raised:
        qt.wait_ready(
            tmp_path / "never",
            timeout=10,
            clock=lambda: now[0],
            pause=lambda seconds: now.__setitem__(0, now[0] + seconds),
        )
    assert "after 10s (limit 10s)" in str(raised.value)


class Docker:
    """Fake docker CLI: records commands; fails those matching ``failing``."""

    def __init__(self, *failing):
        self.failing = failing
        self.commands = []

    def __call__(self, *arguments, timeout=None, show=False):
        self.commands.append(arguments)
        return not any(word in " ".join(arguments) for word in self.failing)


def clusters(docker, *, build=True, ready=True):
    """A Clusters with fake docker, migrate and readiness steps."""
    built = []

    def run_build(port, valkey):
        """Record the template migrate."""
        built.append((port, valkey))
        if isinstance(build, Exception):
            raise build
        return build

    result = qt.Clusters(ROOT, docker=docker, build=run_build, ready=lambda *a: ready)
    result.built = built
    return result


SLOTS = [("pk-ci-postgres-1", 25432), ("pk-ci-postgres-2", 25433)]


def runs(docker):
    """The ``docker run`` commands, by container name."""
    return {
        next(a for a in command if a.startswith("--name="))[7:]: command
        for command in docker.commands
        if command[0] == "run"
    }


def test_every_partition_gets_an_in_memory_copy_of_a_fresh_template():
    """The template is rebuilt from an empty volume every job, migrated once,
    stopped cleanly, and copied into each partition's tmpfs cluster."""
    docker = Docker()
    provider = clusters(docker)
    assert provider.provide(SLOTS, 26379, DIGEST, check=lambda *a: True) == {
        25432: "template",
        25433: "template",
    }
    assert provider.built == [(qt.TEMPLATE_PORT, 26379)]
    commands = [" ".join(command) for command in docker.commands]
    order = [
        commands.index(f"volume rm --force {qt.TEMPLATE}"),
        commands.index(f"volume create {qt.TEMPLATE}"),
        commands.index(
            next(c for c in commands if c.startswith("run") and qt.TEMPLATE in c)
        ),
        commands.index(f"stop --time=60 {qt.TEMPLATE}"),
    ]
    assert order == sorted(order)
    started = runs(docker)
    template = started[qt.TEMPLATE]
    assert f"--volume={qt.TEMPLATE}:/var/lib/postgresql" in template
    assert f"--publish={qt.TEMPLATE_PORT}:5432" in template
    assert template[-1] == qt.IMAGE
    for name, port in SLOTS:
        command = started[name]
        assert f"--publish={port}:5432" in command
        assert "--tmpfs=/var/lib/postgresql:rw,size=2g" in command
        assert f"--volume={qt.TEMPLATE}:/template:ro" in command
        assert command[-4:] == ("--entrypoint=sh", qt.IMAGE, "-c", qt.COPY_THEN_START)
        for key, value in qt.ENVIRONMENT.items():
            assert f"--env={key}={value}" in command


@pytest.mark.parametrize(
    "docker,build",
    [
        (Docker("pull"), True),
        (Docker("volume create"), True),
        (Docker("stop"), True),
        (Docker(), False),
        (Docker(), RuntimeError("bug")),
    ],
    ids=["pull", "volume", "stop", "migrate", "exception"],
)
def test_a_failed_template_leaves_every_partition_to_migrate(docker, build, capsys):
    """Without a usable template every cluster starts empty, as the service
    containers did, and its session migrates from scratch."""
    provider = clusters(docker, build=build)
    result = provider.provide(SLOTS, 26379, DIGEST, check=lambda *a: True)
    assert result == {25432: "empty", 25433: "empty"}
    for name, _ in SLOTS:
        assert "--entrypoint=sh" not in runs(docker)[name]
    assert "no template; every partition migrates" in capsys.readouterr().err
    if "pull" in docker.failing:
        assert sum(command[0] == "pull" for command in docker.commands) == 3


def test_an_unusable_copy_starts_that_cluster_empty(capsys):
    """A copy that does not start, or lacks the label, is replaced."""
    docker = Docker()
    provider = clusters(docker)
    result = provider.provide(SLOTS, 26379, DIGEST, check=lambda port, d: port != 25433)
    assert result == {25432: "template", 25433: "empty"}
    assert "the copy on port 25433 is unusable" in capsys.readouterr().err


def test_a_cluster_that_cannot_start_even_empty_fails():
    """Only when the fallback fails too does provisioning fail, loudly."""
    provider = clusters(Docker("--tmpfs"), build=False)
    with pytest.raises(RuntimeError, match="port 25432 did not start"):
        provider.provide(SLOTS, 26379, DIGEST)


def test_finish_prints_failed_logs_and_removes_everything():
    """Failed partitions' cluster logs reach the job log; all is removed."""
    docker = Docker()
    clusters(docker).finish(SLOTS, failed={25433})
    assert docker.commands == [
        ("logs", "--tail=200", "pk-ci-postgres-2"),
        ("rm", "--force", "--volumes", "pk-ci-postgres-1"),
        ("rm", "--force", "--volumes", "pk-ci-postgres-2"),
        ("volume", "rm", "--force", qt.TEMPLATE),
    ]


def test_the_clusters_match_the_slots_the_partitions_use():
    """Cluster names, ports and image pins agree with the rest of CI."""
    from parishkit.stewardship.runtime_topology import POSTGRES_IMAGE

    assert qt.IMAGE == "mirror.gcr.io/library/" + POSTGRES_IMAGE
    ports = [
        int(ci.slot_ports(slot)["PARISHKIT_TEST_POSTGRES_PORT"]) for slot in range(3)
    ]
    assert qt.TEMPLATE_PORT not in ports and 1024 <= qt.TEMPLATE_PORT < 32768
    assert qt.ENVIRONMENT["POSTGRES_PASSWORD"] == "disposable-test-only"
    settings = qt.postgres_settings()
    assert settings["TEST"]["NAME"] == "test_stewardship_tests"


def test_no_workflow_step_caches_or_restores_a_database():
    """The template is migrated from an empty cluster in every job, never
    restored from an earlier run, so the migrations run from scratch each
    time (#2534)."""
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    steps = jobs["stewardship-postgresql-shard"]["steps"]
    assert not any("cache" in step.get("uses", "") for step in steps)
    # The variable only quality_ci job sets: no other job reuses a database.
    assert qt.READY_ENV not in (ROOT / ".github/workflows/ci.yml").read_text()


@pytest.mark.parametrize(
    "outcome,expected,message",
    [
        (0, True, ""),
        (1, False, "'docker pull' exited 1: denied"),
        (subprocess.TimeoutExpired(["docker"], 5), False, "(limit 5s)"),
        (OSError("missing"), False, "cannot run docker (missing)"),
    ],
    ids=["ok", "status", "timeout", "absent"],
)
def test_docker_commands_report_failures_and_kills(
    monkeypatch, capsys, outcome, expected, message
):
    """A failed or killed docker command is logged with its reason, limit
    and elapsed time; it never raises into the job."""

    def run(command, **options):
        """Stand in for subprocess.run."""
        assert command[:2] == ["docker", "pull"]
        if isinstance(outcome, Exception):
            raise outcome
        return subprocess.CompletedProcess(command, outcome, "", "denied")

    monkeypatch.setattr(qt.subprocess, "run", run)
    assert qt.docker("pull", "x", timeout=5) is expected
    assert message in capsys.readouterr().err


def test_a_cluster_is_ready_once_it_accepts_a_connection(monkeypatch, capsys):
    """Readiness polls connections; a cluster that never answers is logged
    with its limit and elapsed time."""
    attempts = []

    class Answer:
        """A connection that opens on the third attempt."""

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def opener(settings, *, port, timeout):
        """Refuse twice, then connect."""
        attempts.append(port)
        if len(attempts) < 3:
            raise OSError("refused")
        return Answer()

    monkeypatch.setattr(qt, "connect", opener)
    monkeypatch.setattr(qt.time, "sleep", lambda seconds: None)
    assert qt.server_up(25432, SETTINGS)
    assert attempts == [25432] * 3
    now = [0.0]

    def clock():
        """Advance one minute per reading."""
        now[0] += 60
        return now[0]

    monkeypatch.setattr(qt, "connect", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    assert not qt.server_up(25432, SETTINGS, timeout=120, clock=clock)
    assert "not ready after 120s (limit 120s)" in capsys.readouterr().err


def test_the_template_migrate_runs_in_a_child_with_its_own_limit(monkeypatch, capsys):
    """The migrate child gets the database settings and template port; a
    kill at its limit is logged and leaves every partition to migrate."""
    calls = []

    def run(command, **options):
        """Record the child; time out the second time."""
        calls.append((command, options))
        if len(calls) == 2:
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(qt.subprocess, "run", run)
    assert qt.run_build(ROOT, qt.TEMPLATE_PORT, 26379)
    command, options = calls[0]
    assert command[1:] == ["-m", "parishkit.stewardship.quality_template", "build"]
    assert options["env"]["DJANGO_SETTINGS_MODULE"] == qt.SETTINGS
    assert options["env"]["PARISHKIT_TEST_POSTGRES_PORT"] == str(qt.TEMPLATE_PORT)
    assert options["env"]["PARISHKIT_TEST_VALKEY_PORT"] == "26379"
    assert options["timeout"] == qt.BUILD_SECONDS
    assert not any(name.startswith("PYTEST_") for name in options["env"])
    assert not qt.run_build(ROOT, qt.TEMPLATE_PORT, 26379)
    assert f"(limit {qt.BUILD_SECONDS}s)" in capsys.readouterr().err


def test_a_copy_counts_only_with_the_current_label(monkeypatch):
    """The job checks each copy's label before handing it to a partition."""
    labels = iter([qt.MARKER + DIGEST, qt.MARKER + "b" * 64])
    monkeypatch.setattr(qt, "connect", lambda settings, port: Connection(next(labels)))
    provider = clusters(Docker())
    assert provider.copied(25432, DIGEST)
    assert not provider.copied(25432, DIGEST)
    monkeypatch.setattr(
        qt, "connect", lambda settings, port: Connection(None, fail=True)
    )
    assert not provider.copied(25432, DIGEST)


def test_the_command_line_only_builds():
    """``python -m ...quality_template`` takes exactly one operation."""
    assert qt.main([]) == 2
    assert qt.main(["build", "extra"]) == 2
