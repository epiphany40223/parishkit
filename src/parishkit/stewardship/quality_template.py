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
* Each partition's session (``keep_database``, through the database
  conftest's ``django_db_keepdb``) keeps that database only when its label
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

If the template cannot be built or a copy cannot start, that partition's
cluster starts empty instead, as the workflow's service containers did, and
its session migrates normally. Only a cluster that cannot start at all fails
the job.
"""

import hashlib
import importlib.metadata
import os
import subprocess
import sys
import time
from pathlib import Path

import parishkit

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
# Container and volume names are fixed: a CI job owns its runner, and
# ``provide`` removes any leftover of the same name before it starts.
PREFIX = "pk-ci-postgres"
TEMPLATE = f"{PREFIX}-template"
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
# about 34 s locally (#2526) and is bounded well above CI's slower runners;
# a cluster normally accepts connections within seconds of starting. A
# partition waits for every cluster, so its wait covers the whole of
# ``provide`` with margin, inside the 30-minute shard deadline.
PULL_ATTEMPTS = 3
PULL_SECONDS = 3 * 60
DOCKER_SECONDS = 2 * 60
BUILD_SECONDS = 10 * 60
START_SECONDS = 2 * 60
READY_WAIT_SECONDS = 25 * 60
POLL_SECONDS = 0.5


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


def claim(settings_dict, digest, opener=connect):
    """Take the migrated template if it carries ``digest``; return why or None.

    On a match the label is cleared before the session uses the database,
    so no later session can mistake it for an untouched copy. Any other
    label, no database, or any error returns None, and the session migrates
    as usual: a stale or unknown database is never kept.
    """
    name = test_database(settings_dict)
    try:
        with opener(settings_dict) as connection:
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


def keep_database(reuse_db, settings_dict, environ=None, digest=migration_digest):
    """Decide pytest-django's ``keepdb`` for this session; say why.

    Returns ``(keep, reason)``. Outside a CI job that provisioned clusters
    (no ``READY_ENV``), this is exactly pytest-django's own choice, the
    ``--reuse-db`` option. Inside one, the session first waits for its
    cluster, then keeps the database only if ``claim`` takes it.
    """
    environ = os.environ if environ is None else environ
    ready = environ.get(READY_ENV)
    if ready:
        wait_ready(Path(ready))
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


def docker(*arguments, timeout=DOCKER_SECONDS, show=False):
    """Run one docker command; return whether it succeeded, logging why not.

    A command killed at its limit logs what was stopped, the limit and the
    elapsed time. With ``show``, its output goes to the job log as is.
    """
    started = time.monotonic()
    try:
        result = subprocess.run(
            ["docker", *arguments],
            capture_output=not show,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        log(
            f"killed 'docker {arguments[0]}' after "
            f"{time.monotonic() - started:.0f}s (limit {timeout}s)"
        )
        return False
    except OSError as error:
        log(f"cannot run docker ({error})")
        return False
    if result.returncode:
        detail = "" if show else f": {result.stderr[-2000:].strip()}"
        log(f"'docker {arguments[0]}' exited {result.returncode}{detail}")
    return result.returncode == 0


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
                f"(limit {timeout}s)"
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
        result = subprocess.run(
            [sys.executable, "-m", "parishkit.stewardship.quality_template", "build"],
            cwd=root,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        log(
            f"killed the template migrate after {time.monotonic() - started:.0f}s "
            f"(limit {timeout}s)"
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


def run_arguments(name, port):
    """``docker run`` options every cluster here shares."""
    environment = [f"--env={key}={value}" for key, value in ENVIRONMENT.items()]
    return ["run", "--detach", f"--name={name}", *environment, f"--publish={port}:5432"]


class Clusters:
    """Start this job's PostgreSQL clusters; each step is replaceable in tests.

    ``docker``, ``build`` (``run_build``'s signature without ``root``) and
    ``ready`` (``server_up``'s) do the work; the defaults are the real ones.
    """

    def __init__(self, root, docker=docker, build=None, ready=server_up):
        """Bind the steps; ``build`` defaults to ``run_build`` in ``root``."""
        self.docker = docker
        self.build = build or (lambda port, valkey: run_build(root, port, valkey))
        self.ready = ready
        self.settings = postgres_settings()

    def remove(self, *names):
        """Remove containers (and their anonymous volumes) left by any run."""
        for name in names:
            self.docker("rm", "--force", "--volumes", name)

    def pull(self):
        """Pull the image, retrying a transient failure."""
        for attempt in range(1, PULL_ATTEMPTS + 1):
            if self.docker("pull", "--quiet", IMAGE, timeout=PULL_SECONDS):
                return True
            log(f"pull attempt {attempt} of {PULL_ATTEMPTS} failed")
        return False

    def template(self, valkey_port):
        """Build the migrated template volume; return whether it is usable.

        The template cluster keeps its data in a named volume, so it
        survives the clean stop that makes it safe to copy.
        """
        self.remove(TEMPLATE)
        self.docker("volume", "rm", "--force", TEMPLATE)
        if not self.docker("volume", "create", TEMPLATE):
            return False
        arguments = run_arguments(TEMPLATE, TEMPLATE_PORT)
        if not self.docker(*arguments, f"--volume={TEMPLATE}:{DATA}", IMAGE):
            return False
        try:
            if not self.ready(TEMPLATE_PORT, self.settings):
                return False
            started = time.monotonic()
            if not self.build(TEMPLATE_PORT, valkey_port):
                log("the template migrate failed")
                return False
            log(f"template migrated in {time.monotonic() - started:.1f}s")
            # The image stops PostgreSQL with SIGINT, a fast shutdown that
            # writes a final checkpoint; only then is the data copyable.
            return self.docker("stop", "--time=60", TEMPLATE, timeout=90)
        finally:
            self.remove(TEMPLATE)

    def start(self, name, port, *, copy):
        """Start one partition's cluster, from the template copy or empty."""
        self.remove(name)
        arguments = [*run_arguments(name, port), f"--tmpfs={TMPFS}"]
        if copy:
            arguments += [
                f"--volume={TEMPLATE}:{TEMPLATE_MOUNT}:ro",
                "--entrypoint=sh",
                IMAGE,
                "-c",
                COPY_THEN_START,
            ]
        else:
            arguments.append(IMAGE)
        return self.docker(*arguments) and self.ready(port, self.settings)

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

        Returns ``{port: "template" | "empty"}``. A copy that does not start,
        or does not hold the labelled template (``check``, ``copied`` by
        default), is replaced by an empty cluster. Raises RuntimeError only
        when an empty cluster cannot start either.
        """
        check = check or self.copied
        try:
            usable = self.pull() and self.template(valkey_port)
        except Exception as error:  # noqa: BLE001 - any failure migrates instead
            log(f"the template failed ({type(error).__name__}: {error})")
            usable = False
        if not usable:
            log("no template; every partition migrates its own database")
        result = {}
        for name, port in slots:
            if usable and self.start(name, port, copy=True) and check(port, digest):
                result[port] = "template"
                continue
            if usable:
                log(f"the copy on port {port} is unusable; starting it empty")
            if not self.start(name, port, copy=False):
                raise RuntimeError(f"PostgreSQL for port {port} did not start")
            result[port] = "empty"
        return result

    def finish(self, slots, failed=()):
        """Print failed partitions' cluster logs, then remove every cluster.

        The workflow's service containers printed their logs when the job
        ended; this keeps that diagnostic for the partitions that failed.
        """
        for name, port in slots:
            if port in failed:
                log(f"last lines of the PostgreSQL log for port {port}:")
                self.docker("logs", "--tail=200", name, show=True)
        self.remove(*(name for name, _ in slots))
        self.docker("volume", "rm", "--force", TEMPLATE)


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
