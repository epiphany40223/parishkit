"""Migrate the PostgreSQL test database once per CI job and clone it (#2534).

Each packed ``stewardship-postgresql-shard`` job runs several partitions at
once, each against its own PostgreSQL cluster. Every partition's pytest
session used to create and migrate its own empty test database, which cost
84 to 156 s per partition in CI (#2526). Almost all of that is Django
rebuilding its migration state in Python, not SQL, so the job now migrates
once and gives every partition an exact copy:

* ``provide`` (called by ``quality_ci.run_job``) starts a template cluster,
  runs ``build`` in a child process to create and migrate the test database
  exactly as pytest-django does, stops the cluster cleanly, and starts each
  partition's cluster on a byte-for-byte copy of its data directory.
* ``build`` labels the migrated database with a digest of every input the
  migration can read (``migration_digest``): the whole ``parishkit`` package
  (frozen SQL, Django migration modules, the schema baseline, models,
  settings) and every installed distribution's version.
* Each partition's session first waits, after collection and before any
  test, for the job to write its ready file (``wait_for_clusters``, through
  the database conftest's ``pytest_collection_finish``), so no test of the
  partition, database fixture or not, runs before its cluster is up.
* The session (``keep_database``, through the database conftest's
  ``django_db_keepdb``) then keeps that database only when its label
  equals the digest of the tree it runs, and clears the label first, so a
  database is reused once and only while untouched. Anything else (no label,
  another digest, any error) falls back to pytest-django's normal path,
  which drops the database and migrates from scratch.

A physical copy, not ``pg_dump``/``pg_restore``: a restored database
deparses some CHECK constraints and trigger conditions differently, drops
explicit owner ACLs and loses dropped-column slots, so its catalog no longer
matches ``schema-baseline.json``. ``CREATE DATABASE ... TEMPLATE`` would be
exact, but partitions never share a cluster (SQL roles are cluster-wide). A
cluster copied from a clean shutdown is identical to the template's.

If the template cannot be built, is not stopped cleanly, misses its
deadline (``TEMPLATE_SECONDS``), or a copy cannot start, that partition's
cluster starts empty instead, as the workflow's service containers did, and
its session migrates normally. Only a cluster that cannot start at all fails
the job.

Every container and the template volume carry this job's run id in their
names and a label (``run_id``), so two runs on one host never remove each
other's clusters.
"""

import hashlib
import importlib.metadata
import os
import random
import secrets
import subprocess
import sys
import time
from pathlib import Path

import parishkit

from . import quality_process

# The disposable test cluster, identical to the services the workflow
# declared before #2534. Services start before any step, so they named
# Google's Docker Hub mirror directly (#892); the digest pins the same bytes
# as runtime_topology.POSTGRES_IMAGE (test_build pins the two together).
IMAGE = (
    "mirror.gcr.io/library/postgres:18.7-trixie@sha256:"
    "c699303802144847d238196173655dbbecf7a96aeca1565f2b02eb671a1f0b6b"
)
ENVIRONMENT = {
    "POSTGRES_USER": "stewardship_tests",
    "POSTGRES_DB": "stewardship_tests",
    "POSTGRES_PASSWORD": "disposable-test-only",
    # Keep errors/details, not multi-megabyte rejected payload statements.
    "POSTGRES_INITDB_ARGS": "--set=log_min_error_statement=panic",
}
DATA = "/var/lib/postgresql"
# Each partition's cluster lives in memory, bounded as before.
TMPFS = f"{DATA}:rw,size=2g"
# Where a copying container sees the template's stopped data directory.
TEMPLATE_MOUNT = "/template"
# The copy runs as root before the image's own entrypoint, which keeps the
# existing data directory (it initializes only an empty one) and drops to
# the postgres user. cp -a keeps ownership and the 0700 modes PostgreSQL
# requires.
COPY_THEN_START = (
    f"cp -a {TEMPLATE_MOUNT}/. {DATA}/ && exec docker-entrypoint.sh postgres"
)
# Every container and volume name starts with this and the job's run id
# (``run_id``), and carries the run id in this label, so a job removes only
# its own clusters, never another run's on the same host.
PREFIX = "pk-ci-postgres"
LABEL = "org.parishkit.ci-run"
# The template cluster's host port: below the slots' ports and, like them,
# below Linux's ephemeral range (#2085).
TEMPLATE_PORT = 25431
# The session's settings module, and the label a migrated template carries.
SETTINGS = "parishkit.stewardship.settings.database_test"
MARKER = "parishkit-migrated-template:"
# Set by ``quality_ci.run_job`` for its partitions: a file that appears once
# every partition's cluster is up, template copy or not.
READY_ENV = "PARISHKIT_TEST_DATABASE_READY"

# Time limits. A pull normally takes seconds; the template's migrate took
# about 34 s locally (#2526); other docker commands take about a second; a
# cluster normally accepts connections within seconds of starting.
PULL_SECONDS = 3 * 60
# The waits between pull attempts (so one more attempt than waits): the mirror
# can briefly answer HTTP 429 when many shards pull at once (#2570). Each wait
# is spread by this share either way, so the shards do not retry together.
PULL_WAITS = (5, 15, 40)
PULL_ATTEMPTS = len(PULL_WAITS) + 1
PULL_JITTER = 0.25
DOCKER_SECONDS = 60
BUILD_SECONDS = 5 * 60
START_SECONDS = 2 * 60
# The template cluster's grace for a clean shutdown before docker kills it.
STOP_SECONDS = 60
# The whole template path (pull and its waits, start, migrate, clean stop and
# every copy's start) must finish within this, or the job drops the template
# and starts the remaining clusters empty: an empty cluster's migrate costs a
# partition a minute or two, a stuck template the whole job. Every step's
# limit is cut to what remains of it.
TEMPLATE_SECONDS = 6 * 60
# What the steps can overrun their limits by in all: each readiness poll's
# last connect timeout and pause, and each copy's label check.
SLACK_SECONDS = 60
# A partition's wait for every cluster (``wait_for_clusters``). It must
# exceed ``worst_case_seconds`` for a job's partitions, so a slow but
# working ``provide`` is never cut off, and stay below quality_ci's
# SHARD_TIMEOUT and the shard job's timeout-minutes, so a stuck one fails
# with this reason first. test_quality_template pins that order.
READY_WAIT_SECONDS = 25 * 60
POLL_SECONDS = 0.5


def worst_case_seconds(clusters):
    """The longest ``Clusters.provide`` can take for ``clusters`` clusters.

    The template path is cut off at ``TEMPLATE_SECONDS`` (plus slack); then
    the template's log and removal, and for each cluster the removal of a
    failed copy, an empty start and its readiness wait, each at its limit.
    """
    after_template = 2 * DOCKER_SECONDS
    per_cluster = 2 * DOCKER_SECONDS + START_SECONDS
    return TEMPLATE_SECONDS + SLACK_SECONDS + after_template + clusters * per_cluster


def run_id(job, environ=None):
    """A name part unique to this job's run, for its containers and volume.

    In GitHub Actions: the workflow run, the job's matrix number and the
    attempt. Elsewhere (a local ``quality_ci job``): a random token.
    """
    environ = os.environ if environ is None else environ
    run = environ.get("GITHUB_RUN_ID")
    if run:
        return f"{run}-{job}-{environ.get('GITHUB_RUN_ATTEMPT', '1')}"
    return f"local-{job}-{secrets.token_hex(4)}"


def log(message):
    """Write one line to the job log at once."""
    print(f"[database template] {message}", file=sys.stderr, flush=True)


def digest_inputs(package):
    """Every file under ``package`` that a migration can read, sorted.

    That is the whole package, not a list of migration directories: a
    migration imports models, fields and helpers from across it, reads
    frozen SQL and the schema baseline, and runs under its settings. Only
    bytecode caches are left out.
    """
    return sorted(
        path
        for path in package.rglob("*")
        if path.is_file() and "__pycache__" not in path.relative_to(package).parts
    )


def migration_digest(package=None, distributions=None):
    """Digest every input a fresh migrate depends on.

    ``package`` defaults to the ``parishkit`` package actually imported, so
    the digest describes the code that runs. ``distributions`` defaults to
    every installed distribution's name and version, which covers Django's
    and the other installed apps' own migrations.
    """
    package = Path(parishkit.__file__).resolve().parent if package is None else package
    if distributions is None:
        distributions = (
            (str(dist.metadata["Name"]).lower(), str(dist.version))
            for dist in importlib.metadata.distributions()
        )
    digest = hashlib.sha256(b"parishkit-migration-inputs-v1\0")
    digest.update(f"{SETTINGS}\0".encode())
    for path in digest_inputs(package):
        relative = path.relative_to(package).as_posix()
        digest.update(relative.encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    for name, version in sorted(set(distributions)):
        digest.update(f"dist\0{name}\0{version}\0".encode())
    return digest.hexdigest()


def connect(settings_dict, *, port=None, timeout=5):
    """Open an autocommit connection to the cluster's maintenance database."""
    import psycopg

    return psycopg.connect(
        host=settings_dict["HOST"],
        port=int(port or settings_dict["PORT"]),
        dbname=settings_dict["NAME"],
        user=settings_dict["USER"],
        password=settings_dict["PASSWORD"],
        connect_timeout=timeout,
        autocommit=True,
    )


def test_database(settings_dict):
    """The name Django gives the test database for these settings."""
    return settings_dict["TEST"]["NAME"]


def read_marker(connection, name):
    """The label on database ``name``, or None when it has none or is absent."""
    row = connection.execute(
        "SELECT shobj_description(oid, 'pg_database') FROM pg_database "
        "WHERE datname = %s",
        [name],
    ).fetchone()
    return row[0] if row else None


def write_marker(connection, name, text):
    """Set (or, with None, clear) the label on database ``name``."""
    from psycopg import sql

    connection.execute(
        sql.SQL("COMMENT ON DATABASE {} IS {}").format(
            sql.Identifier(name), sql.Literal(text)
        )
    )


# The advisory lock ``claim`` holds while it reads and clears a label.
CLAIM_LOCK = 2534


def claim(settings_dict, digest, opener=connect):
    """Take the migrated template if it carries ``digest``; return why or None.

    On a match the label is cleared before the session uses the database,
    so no later session can mistake it for an untouched copy. The read and
    the clear are one transaction under an advisory lock (COMMENT is
    transactional), so two sessions can never both take one copy. Any other
    label, no database, or any error returns None, and the session migrates
    as usual: a stale or unknown database is never kept.
    """
    name = test_database(settings_dict)
    try:
        with opener(settings_dict) as connection, connection.transaction():
            connection.execute("SELECT pg_advisory_xact_lock(%s)", [CLAIM_LOCK])
            found = read_marker(connection, name)
            if found != MARKER + digest:
                return None
            write_marker(connection, name, None)
    except Exception as error:  # noqa: BLE001 - every failure migrates instead
        log(f"cannot check the template ({type(error).__name__}); migrating")
        return None
    return f"kept the migrated template {digest[:12]}"


def wait_ready(path, timeout=READY_WAIT_SECONDS, clock=time.monotonic, pause=None):
    """Wait until ``path`` exists, or fail naming the limit and elapsed time."""
    pause = time.sleep if pause is None else pause
    started = clock()
    while not path.exists():
        elapsed = clock() - started
        if elapsed >= timeout:
            raise RuntimeError(
                f"Gave up waiting for this job's PostgreSQL clusters after "
                f"{elapsed:.0f}s (limit {timeout}s): {path} never appeared"
            )
        pause(POLL_SECONDS)


def wait_for_clusters(say, environ=None, wait=wait_ready):
    """In a provisioned CI job, hold the session until its clusters are up.

    Called once collection is done and before any test runs (the database
    conftest's ``pytest_collection_finish``), so every test of the
    partition waits, whatever fixtures it uses, and the wait is outside
    every test's stack-dump timer. ``say`` reports progress to the job log.
    Without ``READY_ENV`` (any run but ``quality_ci job``) it does nothing.
    """
    environ = os.environ if environ is None else environ
    ready = environ.get(READY_ENV)
    if not ready or Path(ready).exists():
        return
    say("waiting for this job's PostgreSQL clusters")
    started = time.monotonic()
    wait(Path(ready))
    say(f"PostgreSQL clusters ready after {time.monotonic() - started:.0f}s")


def keep_database(reuse_db, settings_dict, environ=None, digest=migration_digest):
    """Decide pytest-django's ``keepdb`` for this session; say why.

    Returns ``(keep, reason)``. Outside a CI job that provisioned clusters
    (no ``READY_ENV``), this is exactly pytest-django's own choice, the
    ``--reuse-db`` option. Inside one, the session has already waited for
    its cluster (``wait_for_clusters``) and keeps the database only if
    ``claim`` takes it.
    """
    environ = os.environ if environ is None else environ
    ready = environ.get(READY_ENV)
    if reuse_db or not ready:
        return reuse_db, None
    reason = claim(settings_dict, digest())
    if reason is None:
        return False, "no current migrated template; migrating from scratch"
    return True, reason


def build():
    """Create and migrate the test database as a pytest session would; label it.

    Runs in a child process with the database test settings, pointed at the
    template cluster. ``setup_databases`` is the call pytest-django's
    ``django_db_setup`` makes (with ``keepdb`` off), so the migrated database
    is the one a session would have built itself.
    """
    import django

    django.setup()
    from django.conf import settings
    from django.db import connections
    from django.test.utils import setup_databases, setup_test_environment

    if settings.SETTINGS_MODULE != SETTINGS:
        raise RuntimeError(f"build needs {SETTINGS}")
    original = dict(settings.DATABASES["default"])
    digest = migration_digest()
    setup_test_environment()
    setup_databases(
        verbosity=1, interactive=False, aliases={"default"}, serialized_aliases=set()
    )
    connections.close_all()
    with connect(original) as connection:
        write_marker(connection, test_database(original), MARKER + digest)
    log(f"migrated {test_database(original)}; digest {digest[:12]}")


def run_docker(arguments, timeout, show):
    """Run one docker command; return its result, or None, logging why.

    A command stopped at its limit logs the whole command (so the cluster it
    concerned), the limit and the elapsed time. A failure logs the command
    and its error. With ``show``, its output goes to the job log as is.
    """
    command = " ".join(["docker", *arguments])
    started = time.monotonic()
    try:
        # TERM, a grace, then KILL to the command's own group (#2671 I4).
        result = quality_process.run(
            ["docker", *arguments],
            capture_output=not show,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        log(
            f"stopped '{command}' after {time.monotonic() - started:.0f}s "
            f"(limit {timeout:.0f}s)"
        )
        return None
    except OSError as error:
        log(f"cannot run docker ({error})")
        return None
    if result.returncode:
        detail = "" if show else f": {result.stderr[-2000:].strip()}"
        log(f"'{command}' exited {result.returncode}{detail}")
        return None
    return result


def docker(*arguments, timeout=DOCKER_SECONDS, show=False):
    """Run one docker command; return whether it succeeded (see run_docker)."""
    return run_docker(arguments, timeout, show) is not None


def docker_output(*arguments, timeout=DOCKER_SECONDS):
    """Run one docker command; return its stripped output, or None on failure."""
    result = run_docker(arguments, timeout, show=False)
    return None if result is None else result.stdout.strip()


def server_up(port, settings_dict, timeout=START_SECONDS, clock=time.monotonic):
    """Wait until a cluster accepts connections on ``port``; log a timeout.

    The image's first start runs initdb with networking off, so a TCP
    connection succeeds only once the final server is up.
    """
    started = clock()
    while True:
        try:
            with connect(settings_dict, port=port, timeout=2):
                return True
        except Exception:  # noqa: BLE001 - not up yet; retried until the limit
            pass
        elapsed = clock() - started
        if elapsed >= timeout:
            log(
                f"PostgreSQL on port {port} not ready after {elapsed:.0f}s "
                f"(limit {timeout:.0f}s)"
            )
            return False
        time.sleep(POLL_SECONDS)


def run_build(root, port, valkey_port, timeout=BUILD_SECONDS):
    """Run ``build`` in a child against the template cluster; return success."""
    from .quality_ci import environment

    env = environment()
    env |= {
        "DJANGO_SETTINGS_MODULE": SETTINGS,
        "PARISHKIT_TEST_POSTGRES_PORT": str(port),
        "PARISHKIT_TEST_VALKEY_PORT": str(valkey_port),
    }
    started = time.monotonic()
    try:
        result = quality_process.run(
            [sys.executable, "-m", "parishkit.stewardship.quality_template", "build"],
            cwd=root,
            env=env,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        log(
            f"stopped the template migrate after "
            f"{time.monotonic() - started:.0f}s (limit {timeout:.0f}s)"
        )
        return False
    return result.returncode == 0


def postgres_settings():
    """The connection settings every cluster here shares, but for its port."""
    return {
        "HOST": "127.0.0.1",
        "PORT": TEMPLATE_PORT,
        "NAME": ENVIRONMENT["POSTGRES_DB"],
        "USER": ENVIRONMENT["POSTGRES_USER"],
        "PASSWORD": ENVIRONMENT["POSTGRES_PASSWORD"],
        "TEST": {"NAME": "test_" + ENVIRONMENT["POSTGRES_DB"]},
    }


def run_arguments(name, port, run):
    """``docker run`` options every cluster here shares, labelled with ``run``."""
    environment = [f"--env={key}={value}" for key, value in ENVIRONMENT.items()]
    return [
        "run",
        "--detach",
        f"--name={name}",
        f"--label={LABEL}={run}",
        *environment,
        f"--publish={port}:5432",
    ]


class Late(Exception):
    """The template path ran out of its ``TEMPLATE_SECONDS``."""


class Clusters:
    """Start this job's PostgreSQL clusters; each step is replaceable in tests.

    ``docker`` and ``output`` (``docker``'s and ``docker_output``'s
    signatures), ``build`` (``run_build``'s without ``root``), ``ready``
    (``server_up``'s), ``clock`` and ``pause`` (the wait between pulls) do
    the work; the defaults are the real ones. ``run`` (``run_id``) is in
    every name and label this job uses.
    """

    def __init__(
        self,
        root,
        run,
        docker=docker,
        output=docker_output,
        build=None,
        ready=server_up,
        clock=time.monotonic,
        pause=time.sleep,
    ):
        """Bind the steps; ``build`` defaults to ``run_build`` in ``root``."""
        self.docker, self.output, self.ready, self.clock = docker, output, ready, clock
        self.pause = pause
        self.build = build or (
            lambda port, valkey, timeout: run_build(root, port, valkey, timeout)
        )
        self.run = run
        # The template's container and its volume share this name.
        self.template_name = f"{PREFIX}-{run}-template"
        self.settings = postgres_settings()
        self.deadline = None
        # Whether the image is known to be here (pulled, or run), so that
        # ``provide``'s error blames a failed pull only when it is the cause.
        self.have_image = False

    def name(self, slot):
        """The container name of the cluster for slot ``slot`` (from one)."""
        return f"{PREFIX}-{self.run}-{slot}"

    def limit(self, seconds, step):
        """``seconds``, cut to what remains of the template's deadline.

        Raises Late, naming ``step``, the elapsed time and the limit, once
        nothing remains.
        """
        left = self.deadline - self.clock()
        if left <= 0:
            raise Late(
                f"out of time before {step} after {TEMPLATE_SECONDS - left:.0f}s "
                f"(limit {TEMPLATE_SECONDS}s)"
            )
        return min(seconds, left)

    def remove(self, *names):
        """Remove this run's containers (and their anonymous volumes) by name."""
        if names:
            self.docker("rm", "--force", "--volumes", *names)

    def pull(self):
        """Pull the image, retrying a transient failure after a growing wait.

        ``docker`` has already logged why an attempt failed. A wait that
        would reach the template's deadline raises Late instead.
        """
        for attempt, wait in enumerate((*PULL_WAITS, None), start=1):
            timeout = self.limit(PULL_SECONDS, "the image pull")
            if self.docker("pull", "--quiet", IMAGE, timeout=timeout):
                self.have_image = True
                return True
            failed = f"pull attempt {attempt} of {PULL_ATTEMPTS} failed (see above)"
            if wait is None:
                log(failed)
                return False
            wait *= random.uniform(1 - PULL_JITTER, 1 + PULL_JITTER)
            left = self.deadline - self.clock()
            if wait >= left:
                raise Late(
                    f"{failed}; a {wait:.0f}s wait would pass the template's limit "
                    f"({TEMPLATE_SECONDS}s, {TEMPLATE_SECONDS - left:.0f}s elapsed)"
                )
            log(f"{failed}; retrying in {wait:.0f}s")
            self.pause(wait)

    def template(self, valkey_port):
        """Build the migrated template volume; return whether it is usable.

        The template cluster keeps its data in a named volume, so it
        survives the clean stop that makes it safe to copy. Whenever the
        template is not usable, its log ends up in the job log before the
        container is removed.
        """
        name = self.template_name
        step = "the template start"
        self.docker(
            "volume", "rm", "--force", name, timeout=self.limit(DOCKER_SECONDS, step)
        )
        created = self.docker(
            "volume",
            "create",
            f"--label={LABEL}={self.run}",
            name,
            timeout=self.limit(DOCKER_SECONDS, step),
        )
        if not created:
            return False
        arguments = [*run_arguments(name, TEMPLATE_PORT, self.run)]
        arguments += [f"--volume={name}:{DATA}", IMAGE]
        started = self.docker(*arguments, timeout=self.limit(DOCKER_SECONDS, step))
        usable = False
        try:
            usable = started and self.migrate(valkey_port)
            return usable
        finally:
            # A ``docker run`` that failed or was killed may still have
            # created the container, so it is removed either way.
            if not usable:
                log(f"last lines of the template cluster's log ({name}):")
                self.docker("logs", "--tail=200", name, show=True)
            self.remove(name)

    def migrate(self, valkey_port):
        """Migrate the running template cluster, then stop it cleanly."""
        step = "the template start"
        if not self.ready(
            TEMPLATE_PORT, self.settings, timeout=self.limit(START_SECONDS, step)
        ):
            return False
        started = self.clock()
        timeout = self.limit(BUILD_SECONDS, "the template migrate")
        if not self.build(TEMPLATE_PORT, valkey_port, timeout=timeout):
            log("the template migrate failed")
            return False
        log(f"template migrated in {self.clock() - started:.1f}s")
        return self.stop()

    def stop(self):
        """Stop the template cluster; return whether PostgreSQL shut down cleanly.

        The image stops PostgreSQL with SIGINT, a fast shutdown that writes
        a final checkpoint; only then is the data directory copyable.
        ``docker stop`` exits 0 even when it had to kill the cluster after
        its grace, so the container's own exit code decides: after
        ``docker stop``'s SIGINT, exit 0 means the fast shutdown completed.
        (An immediate shutdown by SIGQUIT also exits 0 without a clean
        checkpoint, but nothing here sends one.) A killed (137) or otherwise
        failed cluster is logged with its grace and elapsed time, and never
        copied.
        """
        name = self.template_name
        timeout = self.limit(STOP_SECONDS + 30, "the template stop")
        grace = max(1, int(timeout) - 30)
        started = self.clock()
        stopped = self.docker("stop", f"--time={grace}", name, timeout=timeout)
        code = self.output(
            "container",
            "inspect",
            "--format={{.State.ExitCode}}",
            name,
            timeout=self.limit(DOCKER_SECONDS, "the template stop"),
        )
        if stopped and code == "0":
            return True
        how = "killed" if code == "137" else f"exit code {code}"
        log(
            f"the template cluster {name} did not shut down cleanly ({how}) "
            f"after {self.clock() - started:.0f}s (limit {grace}s for a clean "
            "shutdown); not copying it"
        )
        return False

    def start(self, name, port, *, copy):
        """Start one partition's cluster, from the template copy or empty.

        A copy is part of the template path, so its limits are cut to the
        template's deadline (``limit``); an empty start has its own.
        """

        def cut(seconds):
            """The step's limit: cut to the deadline only for a copy."""
            return self.limit(seconds, f"the copy on port {port}") if copy else seconds

        arguments = [*run_arguments(name, port, self.run), f"--tmpfs={TMPFS}"]
        if copy:
            arguments += [
                f"--volume={self.template_name}:{TEMPLATE_MOUNT}:ro",
                "--entrypoint=sh",
                IMAGE,
                "-c",
                COPY_THEN_START,
            ]
        else:
            arguments.append(IMAGE)
        if not self.docker(*arguments, timeout=cut(DOCKER_SECONDS)):
            return False
        # ``docker run`` pulls a missing image itself.
        self.have_image = True
        return self.ready(port, self.settings, timeout=cut(START_SECONDS))

    def copied(self, port, digest):
        """Whether the cluster on ``port`` holds the labelled template."""
        try:
            with connect(self.settings, port=port) as connection:
                found = read_marker(connection, test_database(self.settings))
        except Exception as error:  # noqa: BLE001 - treated as no template
            log(f"cannot read the copy on port {port} ({type(error).__name__})")
            return False
        return found == MARKER + digest

    def provide(self, slots, valkey_port, digest, check=None):
        """Start one cluster per ``(name, port)`` in ``slots``; return how.

        Returns ``{port: "template" | "empty"}``. The template path (pull,
        migrate, clean stop and every copy) has ``TEMPLATE_SECONDS`` in all;
        past that, or on any failure, the template is dropped. A copy that
        does not start, or does not hold the labelled template (``check``,
        ``copied`` by default), is removed and replaced by an empty
        cluster. Raises RuntimeError only when an empty cluster cannot start
        either. ``worst_case_seconds`` bounds the whole call.
        """
        check = check or self.copied
        self.deadline = self.clock() + TEMPLATE_SECONDS
        usable = False
        try:
            usable = self.pull() and self.template(valkey_port)
        except Late as late:
            log(f"dropped the template: {late}")
        except Exception as error:  # noqa: BLE001 - any failure migrates instead
            log(f"the template failed ({type(error).__name__}: {error})")
        if not usable:
            log("no template; every partition migrates its own database")
        result = {}
        for name, port in slots:
            if usable:
                try:
                    if self.start(name, port, copy=True) and check(port, digest):
                        result[port] = "template"
                        continue
                    log(f"the copy on port {port} is unusable; starting it empty")
                except Late as late:
                    log(f"dropped the template: {late}; starting the rest empty")
                    usable = False
                self.remove(name)
            if not self.start(name, port, copy=False):
                cause = "" if self.have_image else " after the image pull failed"
                raise RuntimeError(f"PostgreSQL for port {port} did not start{cause}")
            result[port] = "empty"
        return result

    def finish(self, slots, failed=()):
        """Print failed partitions' cluster logs, then remove this run's clusters.

        The workflow's service containers printed their logs when the job
        ended; this keeps that diagnostic for the partitions that failed.
        Only containers labelled with this run are removed (by name if
        listing them fails), never another run's on the same host.
        """
        for name, port in slots:
            if port in failed:
                log(f"last lines of the PostgreSQL log for port {port} ({name}):")
                self.docker("logs", "--tail=200", name, show=True)
        found = self.output(
            "container", "ls", "--all", "--quiet", f"--filter=label={LABEL}={self.run}"
        )
        if found is None:
            names = [name for name, _ in slots] + [self.template_name]
        else:
            names = found.split()
        self.remove(*names)
        self.docker("volume", "rm", "--force", self.template_name)


def main(argv=None):
    """``build``: migrate and label the template (``Clusters.template``'s child)."""
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["build"]:
        print("usage: python -m parishkit.stewardship.quality_template build")
        return 2
    build()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
