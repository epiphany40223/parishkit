"""The migrated template is current, used once, and never trusted blindly (#2534)."""

import contextlib
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from functools import partial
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

    @contextlib.contextmanager
    def transaction(self):
        """Record the transaction around the claim."""
        self.statements.append("begin")
        yield
        self.statements.append("commit")

    def execute(self, query, parameters=None):
        """Answer the label query; record anything else."""
        if self.fail:
            raise OSError("connection refused")
        if isinstance(query, str) and query.startswith("SELECT pg_advisory_xact_lock"):
            assert parameters == [qt.CLAIM_LOCK]
            self.statements.append("lock")
            return self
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
    """The session keeps the copy and clears its label before using it, in
    one transaction under an advisory lock, so no two sessions take one copy."""
    connection = Connection(qt.MARKER + DIGEST)
    reason = qt.claim(SETTINGS, DIGEST, opener=lambda settings: connection)
    assert reason == f"kept the migrated template {DIGEST[:12]}"
    assert connection.statements == ["begin", "lock", "read", "write", "commit"]
    assert connection.marker is None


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


def test_a_provisioned_session_keeps_only_a_claimed_copy(tmp_path, monkeypatch):
    """Inside a job the session keeps the database only when it claims it."""
    environ = {qt.READY_ENV: str(tmp_path / "ready")}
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


def test_a_session_waits_for_the_clusters_only_inside_a_provisioned_job(tmp_path):
    """Outside ``quality_ci job`` nothing waits; inside it the session waits
    for the ready file and says so in the job log, once, both ways."""
    said, waited = [], []

    def wait(path):
        """Record the wait; the file appears."""
        waited.append(path)
        path.write_text("ready\n")

    qt.wait_for_clusters(said.append, environ={}, wait=wait)
    assert said == waited == []
    ready = tmp_path / "ready"
    qt.wait_for_clusters(said.append, environ={qt.READY_ENV: str(ready)}, wait=wait)
    assert waited == [ready]
    assert said[0] == "waiting for this job's PostgreSQL clusters"
    assert said[1].startswith("PostgreSQL clusters ready after ")
    said.clear()
    qt.wait_for_clusters(said.append, environ={qt.READY_ENV: str(ready)}, wait=wait)
    assert said == [] and waited == [ready]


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


def test_every_test_of_a_partition_waits_after_collection(tmp_path):
    """The database conftest holds the whole session, after collection and
    before the first test, until the ready file appears; a test that uses no
    database fixture (here the startup-wait tests, which connect directly)
    can never run before its cluster exists. Collection is never held."""
    ready = tmp_path / "ready"
    environment = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PYTEST_", "COV_CORE_", "COVERAGE_"))
        and key != "DJANGO_SETTINGS_MODULE"
    }
    environment[qt.READY_ENV] = str(ready)
    # A pipe is block-buffered; the job's relay gets each line at once too.
    environment["PYTHONUNBUFFERED"] = "1"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            f"--ds={qt.SETTINGS}",
            "--collect-only",
            "-q",
            "tests/stewardship/database/test_startup_wait_postgresql.py",
        ],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    lines = queue.Queue()

    def pump():
        """Queue the session's output lines; an empty string marks the end."""
        for line in process.stdout:
            lines.put(line)
        lines.put("")

    threading.Thread(target=pump, daemon=True).start()
    seen = []
    try:
        # Bounded: a session that never says it waits fails, it never hangs.
        while "waiting for this job's PostgreSQL clusters" not in "".join(seen):
            line = lines.get(timeout=180)
            assert line, "".join(seen)
            seen.append(line)
        # Held after collecting, before listing (or running) any test.
        assert not any("::test_" in line for line in seen), "".join(seen)
        assert process.poll() is None
        ready.write_text("ready\n")
        process.wait(timeout=60)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    rest = []
    while (line := lines.get(timeout=10)) != "":
        rest.append(line)
    rest = "".join(rest)
    assert process.returncode == 0, "".join(seen) + rest
    assert "Test database: PostgreSQL clusters ready after" in rest
    assert (
        "test_startup_wait_postgresql.py::test_a_ready_server_is_used_at_once" in rest
    )


class Docker:
    """Fake docker CLI: records commands; fails those matching ``failing``.

    ``outputs`` maps a command's first word to what ``output`` returns
    (a stopped template's exit code "0" and no listed containers by
    default). With ``now``, every command takes its whole limit.
    """

    def __init__(self, *failing, outputs=None, now=None):
        self.failing = failing
        self.outputs = {"container": "0"} | (outputs or {})
        self.now = now
        self.commands = []

    def __call__(self, *arguments, timeout=qt.DOCKER_SECONDS, show=False):
        self.commands.append(arguments)
        if self.now is not None:
            self.now[0] += timeout
        return not any(word in " ".join(arguments) for word in self.failing)

    def output(self, *arguments, timeout=qt.DOCKER_SECONDS):
        """Answer ``inspect`` with the exit code and ``ls`` with the ids."""
        if not self(*arguments, timeout=timeout):
            return None
        if arguments[:2] == ("container", "ls"):
            return self.outputs.get("ls", "")
        return self.outputs["container"]


RUN = "4242-2-1"


def clusters(docker, *, build=True, ready=True, now=None):
    """A Clusters with fake docker, migrate and readiness steps.

    With ``now`` (a one-item list), the clock reads it, and the migrate and
    every readiness wait take their whole limits. Waits between pulls are
    recorded in ``waits`` (and move ``now``), never slept.
    """
    built, waits = [], []

    def pause(seconds):
        """Record a wait between pulls instead of sleeping."""
        waits.append(seconds)
        if now is not None:
            now[0] += seconds

    def run_build(port, valkey, timeout):
        """Record the template migrate."""
        built.append((port, valkey))
        if now is not None:
            now[0] += timeout
        if isinstance(build, Exception):
            raise build
        return build

    def up(port, settings, timeout):
        """Answer readiness, taking the whole limit when timed."""
        if now is not None:
            now[0] += timeout
        return ready

    result = qt.Clusters(
        ROOT,
        RUN,
        docker=docker,
        output=docker.output,
        build=run_build,
        ready=up,
        clock=(lambda: now[0]) if now is not None else time.monotonic,
        pause=pause,
    )
    result.built, result.waits = built, waits
    return result


TEMPLATE = f"pk-ci-postgres-{RUN}-template"
SLOTS = [(f"pk-ci-postgres-{RUN}-1", 25432), (f"pk-ci-postgres-{RUN}-2", 25433)]


def runs(docker):
    """The ``docker run`` commands, by container name."""
    return {
        next(a for a in command if a.startswith("--name="))[7:]: command
        for command in docker.commands
        if command[0] == "run"
    }


def test_every_partition_gets_an_in_memory_copy_of_a_fresh_template():
    """The template is rebuilt from an empty volume every job, migrated once,
    stopped cleanly, and copied into each partition's tmpfs cluster; every
    container and the volume carry this run's id and label."""
    docker = Docker()
    provider = clusters(docker)
    assert [provider.name(slot) for slot in (1, 2)] == [name for name, _ in SLOTS]
    assert provider.provide(SLOTS, 26379, DIGEST, check=lambda *a: True) == {
        25432: "template",
        25433: "template",
    }
    assert provider.built == [(qt.TEMPLATE_PORT, 26379)]
    commands = [" ".join(command) for command in docker.commands]
    order = [
        commands.index(f"volume rm --force {TEMPLATE}"),
        commands.index(f"volume create --label={qt.LABEL}={RUN} {TEMPLATE}"),
        commands.index(
            next(c for c in commands if c.startswith("run") and TEMPLATE in c)
        ),
        commands.index(f"stop --time=60 {TEMPLATE}"),
        commands.index(
            f"container inspect --format={{{{.State.ExitCode}}}} {TEMPLATE}"
        ),
        commands.index(f"rm --force --volumes {TEMPLATE}"),
    ]
    assert order == sorted(order)
    # A usable template's log is not printed.
    assert not any(command.startswith("logs") for command in commands)
    started = runs(docker)
    template = started[TEMPLATE]
    assert f"--volume={TEMPLATE}:/var/lib/postgresql" in template
    assert f"--publish={qt.TEMPLATE_PORT}:5432" in template
    assert f"--label={qt.LABEL}={RUN}" in template
    assert template[-1] == qt.IMAGE
    for name, port in SLOTS:
        command = started[name]
        assert f"--publish={port}:5432" in command
        assert f"--label={qt.LABEL}={RUN}" in command
        assert "--tmpfs=/var/lib/postgresql:rw,size=2g" in command
        assert f"--volume={TEMPLATE}:/template:ro" in command
        assert command[-4:] == ("--entrypoint=sh", qt.IMAGE, "-c", qt.COPY_THEN_START)
        for key, value in qt.ENVIRONMENT.items():
            assert f"--env={key}={value}" in command


@pytest.mark.parametrize(
    "docker,build",
    [
        (Docker("pull"), True),
        (Docker("volume create"), True),
        (Docker("stop"), True),
        (Docker(outputs={"container": "137"}), True),
        (Docker(outputs={"container": "1"}), True),
        (Docker("inspect"), True),
        (Docker(), False),
        (Docker(), RuntimeError("bug")),
    ],
    ids=[
        "pull",
        "volume",
        "stop",
        "killed",
        "unclean",
        "inspect",
        "migrate",
        "exception",
    ],
)
def test_a_failed_template_leaves_every_partition_to_migrate(docker, build, capsys):
    """Without a usable template every cluster starts empty, as the service
    containers did, and its session migrates from scratch. A template that
    docker had to kill, or that did not exit cleanly, is never copied."""
    provider = clusters(docker, build=build)
    result = provider.provide(SLOTS, 26379, DIGEST, check=lambda *a: True)
    assert result == {25432: "empty", 25433: "empty"}
    for name, _ in SLOTS:
        assert "--entrypoint=sh" not in runs(docker)[name]
    err = capsys.readouterr().err
    assert "no template; every partition migrates" in err
    if "pull" in docker.failing:
        pulls = sum(command[0] == "pull" for command in docker.commands)
        assert pulls == qt.PULL_ATTEMPTS == 4
        assert "pull attempt 4 of 4 failed (see above)\n" in err
    if docker.outputs["container"] == "137":
        assert f"the template cluster {TEMPLATE} did not shut down cleanly " in err
        assert "(killed) after" in err and "(limit 60s for a clean shutdown)" in err


@pytest.mark.parametrize("docker", [Docker("stop"), Docker()], ids=["stop", "migrate"])
def test_an_unusable_template_prints_its_log_before_removal(docker, capsys):
    """Whenever a started template is not usable, its last log lines reach the
    job log before the container is removed."""
    provider = clusters(docker, build="stop" in docker.failing)
    provider.provide(SLOTS, 26379, DIGEST, check=lambda *a: True)
    commands = [" ".join(command) for command in docker.commands]
    logs = commands.index(f"logs --tail=200 {TEMPLATE}")
    assert logs < commands.index(f"rm --force --volumes {TEMPLATE}")
    assert f"last lines of the template cluster's log ({TEMPLATE})" in (
        capsys.readouterr().err
    )


def test_an_unusable_copy_is_removed_and_started_empty(capsys):
    """A copy that does not start, or lacks the label, is replaced."""
    docker = Docker()
    provider = clusters(docker)
    result = provider.provide(SLOTS, 26379, DIGEST, check=lambda port, d: port != 25433)
    assert result == {25432: "template", 25433: "empty"}
    assert "the copy on port 25433 is unusable" in capsys.readouterr().err
    commands = [" ".join(command) for command in docker.commands]
    removed = commands.index(f"rm --force --volumes {SLOTS[1][0]}")
    restarted = [
        index
        for index, command in enumerate(commands)
        if command.startswith(f"run --detach --name={SLOTS[1][0]} ")
    ]
    assert len(restarted) == 2 and restarted[0] < removed < restarted[1]


def test_a_cluster_that_cannot_start_even_empty_fails():
    """Only when the fallback fails too does provisioning fail, loudly."""
    provider = clusters(Docker("--tmpfs"), build=False)
    with pytest.raises(RuntimeError, match="port 25432 did not start$"):
        provider.provide(SLOTS, 26379, DIGEST)


def test_a_rate_limited_pull_waits_longer_before_each_retry(capsys, monkeypatch):
    """A failed pull is retried after a growing, spread wait that the log
    names, and a later success still provides the template (#2570)."""

    class Limited(Docker):
        """Fails every pull but the last allowed attempt."""

        def __call__(self, *arguments, **options):
            """Run the command; a pull succeeds only on the last attempt."""
            done = super().__call__(*arguments, **options)
            pulls = sum(command[0] == "pull" for command in self.commands)
            return done and (arguments[0] != "pull" or pulls == qt.PULL_ATTEMPTS)

    bounds = []

    def uniform(low, high):
        """Record the spread's bounds and take its upper one."""
        bounds.append((low, high))
        return high

    monkeypatch.setattr(qt.random, "uniform", uniform)
    provider = clusters(Limited())
    result = provider.provide(SLOTS, 26379, DIGEST, check=lambda *a: True)
    assert set(result.values()) == {"template"}
    assert bounds == [(0.75, 1.25)] * 3
    assert provider.waits == [6.25, 18.75, 50]
    err = capsys.readouterr().err
    for attempt, wait in enumerate(provider.waits, start=1):
        assert (
            f"pull attempt {attempt} of 4 failed (see above); retrying in {wait:.0f}s"
        ) in err


def test_a_pull_never_waits_past_the_template_deadline(capsys, monkeypatch):
    """A wait that would pass the deadline ends the pull, saying so, and the
    clusters start empty (#2570)."""
    monkeypatch.setattr(qt, "PULL_JITTER", 0)
    now = [0.0]
    docker = Docker("pull", now=now)
    # Two pulls and the first wait leave 10 s, less than the second wait.
    monkeypatch.setattr(qt, "PULL_SECONDS", (qt.TEMPLATE_SECONDS - 5 - 10) / 2)
    provider = clusters(docker, now=now)
    provider.deadline = qt.TEMPLATE_SECONDS
    with pytest.raises(qt.Late, match="a 15s wait would pass .*360s, 350s elapsed"):
        provider.pull()
    assert provider.waits == [5] and now[0] < provider.deadline
    now[0] = 0.0
    result = provider.provide(SLOTS, 26379, DIGEST)
    assert set(result.values()) == {"empty"}
    err = capsys.readouterr().err
    assert "dropped the template: pull attempt 2 of 4 failed (see above); a 15s" in err


@pytest.mark.parametrize(
    "failing,ready,expected",
    [
        (("pull", "--tmpfs"), True, "port 25432 did not start after the image pull"),
        # A container that ran had its image, whatever the pulls did.
        (("pull", SLOTS[1][0]), True, "port 25433 did not start$"),
        (("pull",), False, "port 25432 did not start$"),
    ],
    ids=["no image", "second slot", "not ready"],
)
def test_a_cluster_that_cannot_start_blames_the_pull_only_without_an_image(
    failing, ready, expected
):
    """The port's error names a failed pull only when no container has run
    since, so the image may really be missing (#2570)."""
    provider = clusters(Docker(*failing), ready=ready)
    with pytest.raises(RuntimeError, match=expected):
        provider.provide(SLOTS, 26379, DIGEST)


def test_a_slow_template_is_dropped_at_its_deadline(capsys):
    """Past ``TEMPLATE_SECONDS`` the template is abandoned, with what, the
    limit and the elapsed time logged, and the clusters start empty."""
    now = [0.0]
    docker = Docker()

    def slow(port, valkey, timeout):
        """A migrate that uses up the whole template deadline."""
        now[0] += qt.TEMPLATE_SECONDS
        return True

    provider = clusters(docker)
    provider.build, provider.clock = slow, lambda: now[0]
    result = provider.provide(SLOTS, 26379, DIGEST, check=lambda *a: True)
    assert result == {25432: "empty", 25433: "empty"}
    err = capsys.readouterr().err
    assert (
        f"dropped the template: out of time before the template stop after "
        f"{qt.TEMPLATE_SECONDS}s (limit {qt.TEMPLATE_SECONDS}s)"
    ) in err
    assert not any(command[0] == "stop" for command in docker.commands)
    assert f"logs --tail=200 {TEMPLATE}" in [" ".join(c) for c in docker.commands]


@pytest.mark.parametrize(
    "docker,build,check",
    [
        (Docker, True, True),
        (Docker, True, False),
        (Docker, False, True),
        (partial(Docker, "pull"), True, True),
        (partial(Docker, "entrypoint"), True, True),
    ],
    ids=["copies", "unusable copies", "migrate fails", "pull fails", "copy fails"],
)
def test_provide_never_outlasts_its_worst_case(docker, build, check):
    """With every docker command, readiness wait and migrate taking its whole
    limit, ``provide`` still ends within ``worst_case_seconds``."""
    now = [0.0]
    count = ci.PARTITIONS_PER_JOB
    slots = [(f"c{slot}", 25432 + slot) for slot in range(count)]

    def label(port, digest):
        """A label check that takes a connect timeout."""
        now[0] += 5
        return check

    provider = clusters(docker(now=now), build=build, now=now)
    provider.provide(slots, 26379, DIGEST, check=label)
    assert now[0] <= qt.worst_case_seconds(count)


def test_the_time_budgets_nest():
    """A working ``provide`` always ends before a partition stops waiting for
    it, and a partition gives up waiting (naming why) before its own shard
    deadline or the job's timeout-minutes can end it."""
    import yaml

    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]
    job_seconds = jobs["stewardship-postgresql-shard"]["timeout-minutes"] * 60
    worst = qt.worst_case_seconds(ci.PARTITIONS_PER_JOB)
    assert worst < qt.READY_WAIT_SECONDS < ci.SHARD_TIMEOUT < job_seconds
    # The job's wait for its partitions leaves room for a carrier to split the
    # baseline before its children start (#3334), and ends before the job.
    assert ci.BASELINE_COLLECTION_SECONDS + ci.SHARD_TIMEOUT < ci.JOB_WAIT_SECONDS
    assert job_seconds > ci.JOB_WAIT_SECONDS
    # The template path itself is bounded well inside that.
    assert qt.BUILD_SECONDS < qt.TEMPLATE_SECONDS < worst


def test_finish_prints_failed_logs_and_removes_only_this_runs_clusters():
    """Failed partitions' cluster logs reach the job log; only containers
    labelled with this run are removed, then its template volume."""
    docker = Docker(outputs={"ls": "abc123\ndef456"})
    clusters(docker).finish(SLOTS, failed={25433})
    assert docker.commands == [
        ("logs", "--tail=200", SLOTS[1][0]),
        ("container", "ls", "--all", "--quiet", f"--filter=label={qt.LABEL}={RUN}"),
        ("rm", "--force", "--volumes", "abc123", "def456"),
        ("volume", "rm", "--force", TEMPLATE),
    ]


def test_finish_removes_this_runs_names_when_listing_fails():
    """If docker cannot list the run's containers, its own names still go."""
    docker = Docker("--all")
    clusters(docker).finish(SLOTS)
    assert ("rm", "--force", "--volumes", *(n for n, _ in SLOTS), TEMPLATE) in (
        docker.commands
    )


def test_each_run_has_its_own_names():
    """GitHub runs are named by run, job and attempt; local runs get a random
    token, so two runs on one host never share a container or volume."""
    environ = {"GITHUB_RUN_ID": "99", "GITHUB_RUN_ATTEMPT": "2"}
    assert qt.run_id(3, environ) == "99-3-2"
    assert qt.run_id(3, {"GITHUB_RUN_ID": "99"}) == "99-3-1"
    local = {qt.run_id(3, {}) for _ in range(5)}
    assert len(local) == 5 and all(name.startswith("local-3-") for name in local)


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
        (1, False, "'docker pull x' exited 1: denied"),
        (
            subprocess.TimeoutExpired(["docker"], 5),
            False,
            "stopped 'docker pull x' after 0s (limit 5s)",
        ),
        (OSError("missing"), False, "cannot run docker (missing)"),
    ],
    ids=["ok", "status", "timeout", "absent"],
)
def test_docker_commands_report_failures_and_kills(
    monkeypatch, capsys, outcome, expected, message
):
    """A failed or killed docker command is logged with the whole command
    (so the cluster it concerned), its reason, limit and elapsed time; it
    never raises into the job."""

    def run(command, **options):
        """Stand in for quality_process.run; no process starts."""
        assert command[:2] == ["docker", "pull"]
        if isinstance(outcome, Exception):
            raise outcome
        return subprocess.CompletedProcess(command, outcome, "", "denied")

    monkeypatch.setattr(qt.quality_process, "run", run)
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

    monkeypatch.setattr(qt.quality_process, "run", run)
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
