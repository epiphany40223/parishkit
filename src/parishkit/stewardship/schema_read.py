"""Fingerprint the live database's schema, and compare it with a file (#3467).

``pk-stewardship schema-fingerprint --config FILE`` prints the fingerprint of
the database the configuration names. With ``--expected FILE`` it prints what
differs from that file instead: one line for each object that is missing,
extra or changed, then ``schema=equal`` or ``schema=different count=N``.

It only reads. One read-only transaction reads PostgreSQL's catalogs, which
every login may read, and the names of the applied migrations, which every
runtime login may read, so no login needed a new grant. PostgreSQL prints a
definition from the catalog as it is at that moment, not from the
transaction's snapshot, so nothing may be changing the schema meanwhile. It
takes no startup lease and starts no Django, so it runs at any stage of an
upgrade. Its output holds object names and digests: no data, no definitions
and no secrets.
"""

import logging
import sys
import time
from pathlib import Path

import psycopg

from parishkit import schema_fingerprint
from parishkit.config import ConfigError

from .deployment import load_deployment
from .observability import Event, configure_logging, emit, emit_failure
from .runtime_database import database_settings
from .schema_inventory import digest, inventory
from .version import VERSION

PRODUCT = "stewardship"
ENGINE = "postgresql"
# The whole read takes about a second; PostgreSQL ends a transaction that
# passes this limit, whatever it is doing.
READ_SECONDS = 120
# The reviewed name of that limit in the timeout line (observability).
TIMEOUT = "transaction_timeout"
# A fingerprint is about a megabyte; anything far larger is not one.
MAX_FILE_BYTES = 16 * 1024 * 1024
# Exit codes, as restore-compare's: equal, refused, different.
EQUAL, REFUSED, DIFFERENT = 0, 2, 3
# What PostgreSQL prints a definition with: a schema it can leave out, a
# timestamp's zone, an interval's style. A database or a login may set its
# own, so the reader sets them all.
PRINTING = {
    "search_path": "public",
    "quote_all_identifiers": "off",
    "TimeZone": "UTC",
    "DateStyle": "ISO, MDY",
    "IntervalStyle": "postgres",
    "extra_float_digits": "1",
    "bytea_output": "hex",
}
# Set for the server, a database or a login, this parameter switches off
# triggers and foreign keys in sessions that look the same here.
TRIGGERS_OFF = """
    SELECT current_setting('session_replication_role') <> 'origin' OR EXISTS (
        SELECT 1 FROM pg_db_role_setting, unnest(setconfig) AS stored
        WHERE lower(stored) LIKE 'session_replication_role=%'
          AND lower(stored) <> 'session_replication_role=origin')
"""
MIGRATIONS = (
    "SELECT app || '.' || name FROM public.django_migrations GROUP BY 1 ORDER BY 1"
)


class SchemaReadRefused(ConfigError):
    """The schema was not read or not compared, for a fixed reason."""


def read_objects(connection):
    """Every object's digest, and the applied migrations by name alone.

    The migrations are added here, not in ``inventory``, so the recorded
    baseline does not change with every migration.
    """
    with connection.cursor() as cursor:
        for name, value in PRINTING.items():
            cursor.execute("SELECT set_config(%s, %s, true)", [name, value])
    objects = inventory(connection)
    with connection.cursor() as cursor:
        cursor.execute(MIGRATIONS)
        objects["migrations"] = {name: digest("[]") for (name,) in cursor.fetchall()}
    return objects


def live_fingerprint(settings, *, seconds=READ_SECONDS):
    """Read the database ``settings`` names (``database_settings``' mapping)."""
    started = time.monotonic()
    try:
        with psycopg.connect(
            host=settings["HOST"],
            port=settings["PORT"],
            dbname=settings["NAME"],
            user=settings["USER"],
            password=settings["PASSWORD"],
            application_name="pk-stewardship schema-fingerprint",
            **settings["OPTIONS"],
        ) as connection:
            connection.read_only = True
            connection.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            connection.execute(
                "SELECT set_config('transaction_timeout', %s, true)", [f"{seconds}s"]
            )
            if connection.execute(TRIGGERS_OFF).fetchone()[0]:
                raise SchemaReadRefused(
                    "A stored session_replication_role switches triggers off."
                )
            version = connection.info.server_version
            objects = read_objects(connection)
    except psycopg.errors.TransactionTimeout:
        emit(
            Event.TASK_TIMED_OUT,
            level=logging.WARNING,
            timeout=TIMEOUT,
            limit_seconds=int(seconds),
            elapsed_seconds=int(time.monotonic() - started),
        )
        raise SchemaReadRefused("Reading the schema took too long.") from None
    return schema_fingerprint.build(
        product=PRODUCT,
        release=VERSION,
        engine=ENGINE,
        engine_version=f"{version // 10000}.{version % 10000}",
        objects=objects,
    )


def read_expected(path):
    """The fingerprint file to compare with, read before any connection."""
    try:
        with Path(path).open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
        if len(data) > MAX_FILE_BYTES:
            raise SchemaReadRefused("The expected fingerprint is too large.")
        return schema_fingerprint.parse(data.decode("utf-8"))
    except (OSError, UnicodeError):
        raise SchemaReadRefused("The expected fingerprint is unreadable.") from None
    except schema_fingerprint.FingerprintInvalid as error:
        raise SchemaReadRefused(str(error)) from None


def execute_schema_fingerprint(args):
    """Print the fingerprint (exit 0), or the comparison (0 equal, 3 different).

    Exits 2 with a fixed reason when nothing was read or compared; the
    process log names only the reviewed failure category.
    """
    configure_logging()
    try:
        if args.config is None:
            raise SchemaReadRefused("An explicit configuration is required.")
        expected = None if args.expected is None else read_expected(args.expected)
        live = live_fingerprint(database_settings(load_deployment(args.config)))
        differences = (
            None if expected is None else schema_fingerprint.compare(expected, live)
        )
    except Exception as error:
        emit_failure(error, event=Event.TASK_FAILED)
        reason = (
            str(error).rstrip(".")
            if type(error) in (SchemaReadRefused, schema_fingerprint.FingerprintInvalid)
            else "the configuration or the database could not be used"
        )
        print(f"ERROR: schema fingerprint refused: {reason}", file=sys.stderr)
        return REFUSED
    if differences is None:
        sys.stdout.write(schema_fingerprint.render(live))
        return EQUAL
    for difference in differences:
        print(difference.line())
    if differences:
        print(f"schema=different count={len(differences)}")
        return DIFFERENT
    print("schema=equal")
    return EQUAL
