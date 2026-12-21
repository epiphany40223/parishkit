"""An upgraded database ends in the same catalog as a fresh install (#487).

Production runs the previous release and reaches each new release through
forward migrations, while CI, the local environment and a restore-drill host
install the current tree from scratch. The two paths must agree. This test
builds a database with the previous release's tree (the nearest release tag
before HEAD, ``stewardship-v*`` or the older ``v*`` (#2203), exported with
``git archive`` and migrated in a subprocess so none of the current tree is
imported), migrates it with the
current tree, and compares every catalog object the schema inventory
fingerprints, the applied-migration list and the seed rows with a fresh
install of the current tree in a third database. Any difference fails with
the two definitions side by side. Both databases are named after the
pytest-django test database and dropped afterwards; the session database
itself is not used, because earlier tests toggle triggers and grants in it.

What this does not catch:

- An error present on both paths: the baseline plus every migration *is* the
  fresh install, so a wrong definition shared by both passes. The baseline
  fingerprint and the function-text test cover that side.
- Behaviour on real data. Only the seed rows exist before the upgrade; every
  business table is guarded by audit-context triggers, so a representative
  load belongs to the operator's backup-and-upgrade rehearsal, not here.
- Objects the inventory does not read: types, extensions, comments and
  anything outside ``public.stewardship_*``.
- Upgrades from any release but the previous one and the floor.

A second test does the same from the floor (``UPGRADE_FLOOR`` in
tools/release_tags.py; host-tooling spec, HT-R-015, #3517), the oldest
release every release record says a host may upgrade from. When the floor is
the previous release, which the first test already covers, it passes at
once: database runs refuse a skip (--require-no-skips).
"""

import importlib.util
import io
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import psycopg
import pytest
from django.db import connection

from parishkit.stewardship.schema_inventory import QUERIES, definitions
from parishkit.stewardship.schema_read import read_objects

ROOT = Path(__file__).resolve().parents[3]
# The release tag naming rule, shared with the release tools (#2203).
_TAGS_SPEC = importlib.util.spec_from_file_location(
    "release_tags", ROOT / "tools" / "release_tags.py"
)
release_tags = importlib.util.module_from_spec(_TAGS_SPEC)
_TAGS_SPEC.loader.exec_module(release_tags)
SEED = ROOT / "src/parishkit/stewardship/schema/seed.sql"
MIGRATE_TIMEOUT = 300
# Seed values generated at insert time differ between any two databases.
GENERATED_VALUES = {"gen_random_uuid()", "CURRENT_TIMESTAMP"}
# The subprocess settings import the disposable profile from whichever tree
# PYTHONPATH names, prove that is the tree the test meant, and retarget the
# database name; everything else (loopback host, test port, test user) stays.
SETTINGS = '''\
"""Disposable test profile aimed at an upgrade-parity database (generated)."""

import os
from pathlib import Path

import parishkit.stewardship
from parishkit.stewardship.settings.database_test import *  # noqa: F401,F403

_loaded = Path(parishkit.stewardship.__file__).resolve()
_source = os.environ["UPGRADE_PARITY_SOURCE"]
if not _loaded.is_relative_to(_source):
    raise RuntimeError(f"imported parishkit from {_loaded}, not {_source}")
DATABASES["default"]["NAME"] = os.environ["UPGRADE_PARITY_DATABASE"]
'''


def previous_release():
    """Name the nearest release tag before HEAD, or fail clearly.

    It starts at HEAD's first parent, so a full run of a release commit
    itself, which Release Please has tagged (#3241), still compares a real
    upgrade from the release before it. ``--tags`` counts Release Please's
    lightweight tags beside the annotated ones up to v1.48.0. It matches both
    release tag prefixes, so the older ``v*`` tags still count after the
    switch to ``stewardship-v*``. It skips a release that was never published
    (``UNPUBLISHED_TAGS``, #3339), which no site upgrades from. A shallow
    checkout cannot walk back to the tag, so CI's database shards check out
    the full history.
    """
    tags = subprocess.run(
        ["git", "tag", "--list"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    if unknown := set(release_tags.UNPUBLISHED_TAGS).difference(tags):
        pytest.fail(
            f"UNPUBLISHED_TAGS in tools/release_tags.py names {sorted(unknown)}, "
            "which this checkout has no tag for: correct the entry, remove it if "
            "the tag was deleted, or fetch the tags"
        )
    result = subprocess.run(
        [
            "git",
            "describe",
            "--tags",
            "--abbrev=0",
            *(f"--match={glob}" for glob in release_tags.GLOBS),
            *(f"--exclude={tag}" for tag in release_tags.UNPUBLISHED_TAGS),
            "HEAD^",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode or not result.stdout.strip():
        pytest.fail(
            "No previous release tag is reachable from HEAD^; the upgrade-parity "
            "test needs a stewardship-v* or v* tag in the checkout's "
            "history (a shallow clone must fetch tags and enough depth to reach "
            "one): "
            f"{result.stderr.strip()}"
        )
    return result.stdout.strip()


def export_release(tag, directory):
    """Extract the tag's ``src`` tree into a directory and return that tree."""
    archive = subprocess.run(
        ["git", "archive", "--format=tar", tag, "src"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    )
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(directory, filter="data")
    return directory / "src"


def run_in_tree(source, settings_directory, database, what, arguments, limit):
    """Run Python against one database with one source tree, or fail the test.

    The tree goes first on PYTHONPATH so it shadows any installed copy of the
    package, and the generated settings module refuses to run if it did not.
    ``arguments`` follow the interpreter (a ``-m`` module or a script and its
    arguments). The run is killed after ``limit`` seconds, and the failure
    names ``what`` was killed, the limit and the elapsed time.
    """
    environment = dict(os.environ)
    environment["PYTHONPATH"] = os.pathsep.join([str(settings_directory), str(source)])
    environment["DJANGO_SETTINGS_MODULE"] = "upgrade_parity_settings"
    environment["UPGRADE_PARITY_SOURCE"] = str(source)
    environment["UPGRADE_PARITY_DATABASE"] = database
    started = time.monotonic()
    try:
        result = subprocess.run(
            [sys.executable, *arguments],
            cwd=settings_directory,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
            timeout=limit,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(
            f"{what} was killed after exceeding its {limit}s limit "
            f"(elapsed {time.monotonic() - started:.0f}s)"
        )
    if result.returncode:
        pytest.fail(
            f"{what} failed (exit {result.returncode}):\n{result.stdout}{result.stderr}"
        )


def migrate(source, settings_directory, database, label, target=()):
    """Run Django's ``migrate`` from one source tree against one database.

    ``target`` is an optional ``(app, name)`` to migrate to instead of every
    leaf. See ``run_in_tree`` for how the tree is chosen and bounded.
    """
    run_in_tree(
        source,
        settings_directory,
        database,
        f"migrate with the {label} tree against {database}",
        ["-m", "django", "migrate", *target, "--noinput", "-v", "0"],
        MIGRATE_TIMEOUT,
    )


def database_parameters(name):
    """Connection keywords for one database on the disposable test cluster."""
    live = connection.settings_dict
    return {
        "host": live["HOST"],
        "port": live["PORT"],
        "user": live["USER"],
        "password": live["PASSWORD"],
        "dbname": name,
        "connect_timeout": 5,
    }


def drop_database(maintenance, name):
    """Drop a parity database, disconnecting any session still attached."""
    maintenance.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def applied_migrations(connection):
    """The ``(app, name)`` pairs Django recorded as applied."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT app, name FROM django_migrations")
        return set(cursor.fetchall())


def seed_columns():
    """Map each seeded table to the seed columns whose values are literal.

    ``seed.sql`` is one ``INSERT INTO public.table (columns) VALUES (values)``
    per sentinel row; columns whose value is generated at insert time are
    skipped, every other column's value must survive the upgrade unchanged.
    """
    tables = {}
    text = SEED.read_text()
    pattern = r"^INSERT INTO public\.(\w+) \(([^)]*)\) VALUES \((.*)\);$"
    for table, columns, values in re.findall(pattern, text, re.M):
        # Splitting on ", " is only right while no quoted value contains one.
        assert not re.search(r"'[^']*,[^']*'", values), f"{table}: quoted comma"
        assert table not in tables, f"{table}: one sentinel row per table"
        tables[table] = [
            column
            for column, value in zip(
                columns.split(", "), values.split(", "), strict=True
            )
            if value not in GENERATED_VALUES
        ]
    # Every INSERT must have matched, so a reformatted statement cannot
    # silently drop its table from the comparison.
    assert len(tables) == len(re.findall(r"^INSERT INTO", text, re.M)) > 0
    return tables


def seed_rows(connection):
    """The literal seed values of every sentinel row, per table, in key order."""
    rows = {}
    with connection.cursor() as cursor:
        for table, columns in seed_columns().items():
            names = ", ".join(columns)
            cursor.execute(f"SELECT {names} FROM {table} ORDER BY {names}")
            rows[table] = cursor.fetchall()
    return rows


def describe_differences(upgraded, fresh):
    """List every object that exists on one side only or differs between them."""
    lines = []
    for kind in QUERIES:
        for name in sorted(upgraded[kind].keys() - fresh[kind].keys()):
            lines.append(f"{kind}: only after upgrade: {name}")
        for name in sorted(fresh[kind].keys() - upgraded[kind].keys()):
            lines.append(f"{kind}: only in fresh install: {name}")
        for name in sorted(upgraded[kind].keys() & fresh[kind].keys()):
            if upgraded[kind][name] != fresh[kind][name]:
                lines.append(
                    f"{kind}: differs: {name}\n"
                    f"  upgraded: {upgraded[kind][name]}\n"
                    f"  fresh:    {fresh[kind][name]}"
                )
    return lines


def floor_release(previous):
    """The floor's release tag, or fail clearly when it cannot be one.

    The floor must be a release this checkout has, that was published,
    and never newer than previous, the release before HEAD: the record of
    the next release names it as the oldest a host may upgrade from
    (release_record.py refuses the same at release time).
    """
    floor = release_tags.UPGRADE_FLOOR
    tag = release_tags.tag_for(floor)
    if release_tags.tag_version(tag) is None:
        pytest.fail(f"UPGRADE_FLOOR in tools/release_tags.py, {floor!r}, is no version")
    if tag in release_tags.UNPUBLISHED_TAGS:
        pytest.fail(
            f"UPGRADE_FLOOR in tools/release_tags.py, {floor}, was never published "
            "(UNPUBLISHED_TAGS): no host runs it"
        )
    if release_tags.tag_version(tag) > release_tags.tag_version(previous):
        pytest.fail(
            f"UPGRADE_FLOOR in tools/release_tags.py, {floor}, is newer than "
            f"{previous}, the release before HEAD: it must be no newer"
        )
    tags = subprocess.run(
        ["git", "tag", "--list", tag],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    if tags != [tag]:
        pytest.fail(
            f"this checkout has no tag {tag} for UPGRADE_FLOOR in "
            "tools/release_tags.py: correct the floor, or fetch the tags"
        )
    return tag


def assert_upgrade_matches_fresh_install(tag, tmp_path):
    """The release tag's tree, then the current tree's migrations, ends in
    the same catalog, migrations and seed rows as a fresh install of the
    current tree; any difference fails with both definitions."""
    previous = export_release(tag, tmp_path / "previous")
    current = ROOT / "src"
    settings_directory = tmp_path / "settings"
    settings_directory.mkdir()
    (settings_directory / "upgrade_parity_settings.py").write_text(SETTINGS)
    test_database = connection.settings_dict["NAME"]
    upgraded_name = f"{test_database}_upgraded"
    fresh_name = f"{test_database}_fresh"
    with psycopg.connect(
        **database_parameters(test_database), autocommit=True
    ) as maintenance:
        try:
            for name in (upgraded_name, fresh_name):
                drop_database(maintenance, name)
                maintenance.execute(f'CREATE DATABASE "{name}"')
            migrate(previous, settings_directory, upgraded_name, tag)
            migrate(current, settings_directory, upgraded_name, "current")
            migrate(current, settings_directory, fresh_name, "current")
            with (
                psycopg.connect(**database_parameters(upgraded_name)) as upgraded,
                psycopg.connect(**database_parameters(fresh_name)) as fresh,
            ):
                assert applied_migrations(upgraded) == applied_migrations(fresh)
                differences = describe_differences(
                    definitions(upgraded), definitions(fresh)
                )
                assert not differences, (
                    f"database upgraded from {tag} differs from a fresh install:\n"
                    + "\n".join(differences)
                )
                assert read_objects(upgraded) == read_objects(fresh)
                assert seed_rows(upgraded) == seed_rows(fresh)
        finally:
            for name in (upgraded_name, fresh_name):
                drop_database(maintenance, name)


@pytest.mark.django_db
def test_previous_release_upgraded_matches_fresh_install(tmp_path):
    """Previous release, then the current tree's migrations, equals a fresh install."""
    assert_upgrade_matches_fresh_install(previous_release(), tmp_path)


@pytest.mark.django_db
def test_the_floor_upgraded_matches_fresh_install(tmp_path):
    """The floor, then the current tree's migrations, equals a fresh install.

    Every release record names the floor as the oldest release a host may
    upgrade from unattended (HT-R-015, #3517), so the upgrade from it is
    tested as the previous release's is. When the floor is the previous
    release, the test above already ran this very upgrade, and this one
    passes without running it again. It never skips: CI's database runs
    turn a skip into a failure (--require-no-skips), and the floor is the
    previous release whenever it has just been raised.
    """
    previous = previous_release()
    tag = floor_release(previous)
    if release_tags.tag_version(tag) != release_tags.tag_version(previous):
        assert_upgrade_matches_fresh_install(tag, tmp_path)


def test_a_run_over_its_limit_is_killed_and_named_with_its_limit_and_time(tmp_path):
    """A ``run_in_tree`` kill fails naming the run, its limit and its elapsed time.

    The users swap's closure test bounds its whole ``migrate_steps`` run this
    way (#2501), so a slow run must say what was killed and when, not only
    that the test failed.
    """
    (tmp_path / "nap.py").write_text("import time\ntime.sleep(60)\n")
    with pytest.raises(
        pytest.fail.Exception,
        match=r"^the nap was killed after exceeding its 1s limit \(elapsed [0-9]+s\)$",
    ):
        run_in_tree(ROOT / "src", tmp_path, "unused", "the nap", ["nap.py"], 1)
