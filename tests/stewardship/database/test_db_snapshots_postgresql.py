"""The per-test database snapshot helper copies exactly and fails safe (#2742).

These use a few throwaway ``auth_group`` rows, not the campaign fixtures:
they check the helper itself. Each test makes its own ``Snapshots`` and
sweeps it afterwards, so no snapshot outlives the test that made it.
"""

import json
import types
from contextlib import contextmanager
from uuid import uuid4

import psycopg
import pytest
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from psycopg import sql

from . import snapshots as snapshot_module
from . import test_setup_preparation_postgresql as setup_inputs
from .dated_setup import dated_setup, dated_variant
from .role_grants import grant_runtime
from .schema_leak_guard import catalog_digest
from .snapshots import LIVE_ROLES, PREFIX, SWITCH_ENV, TTL_ENV, Pin, Snapshots
from .test_configuration_service_postgresql import (  # noqa: F401
    ROLE,
    config_role,
)

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def snapshots(tmp_path):
    """Make ``Snapshots`` that record their lines; sweep them all afterwards."""
    made = []

    def make(**options):
        """One ``Snapshots`` whose lines go to its ``said`` list."""
        said = []
        made.append(Snapshots(said.append, tmp_path / "snapshots", **options))
        made[-1].said = said
        return made[-1]

    yield make
    for each in made:
        each.sweep()


def state():
    """The throwaway rows and their sequence, as the test database has them."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT id, name FROM auth_group ORDER BY id")
        rows = cursor.fetchall()
        cursor.execute("SELECT last_value, is_called FROM auth_group_id_seq")
        return rows, cursor.fetchone()


def snapshot_databases(*owners):
    """The snapshot databases of ``owners`` (helpers or bare tags).

    Filtered by tag, so snapshots that other tests in the same session
    hold (converted fixtures keep theirs alive) never count.
    """
    tags = [getattr(owner, "tag", owner) for owner in owners]
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT datname FROM pg_database WHERE starts_with(datname, %s)",
            [PREFIX],
        )
        names = {row[0] for row in cursor.fetchall()}
    return {name for name in names if name.removeprefix(PREFIX).split("_")[0] in tags}


def run(statements, role=None):
    """Run SQL templates naming ``{database}`` and ``{role}`` as identifiers."""
    names = {
        "database": sql.Identifier(connection.settings_dict["NAME"]),
        "role": sql.Identifier(role or "nobody"),
    }
    with connection.cursor() as cursor:
        for statement in statements:
            cursor.execute(sql.SQL(statement).format(**names))


@pytest.fixture
def probe_role():
    """A throwaway NOLOGIN role no fixture registers; dropped afterwards."""
    role = f"pk_snapshot_probe_{uuid4().hex[:8]}"
    run(["CREATE ROLE {role}"], role)
    yield role
    run(["DROP OWNED BY {role}", "DROP ROLE {role}"], role)


@contextmanager
def blocking_session(monkeypatch):
    """A second session on the test database, with a short settle wait.

    The short wait applies only while the session is open: its backend
    exits a moment after it closes, and a later copy must wait for that.
    """
    with monkeypatch.context() as patch:
        patch.setattr(snapshot_module, "SETTLE_SECONDS", 0.1)
        with other_session():
            yield


def connections_to(database):
    """How many sessions are connected to ``database``."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = %s", [database]
        )
        return cursor.fetchone()[0]


def other_session():
    """A second, plain psycopg session on the test database."""
    settings = connection.settings_dict
    return psycopg.connect(
        host=settings["HOST"],
        port=settings["PORT"],
        dbname=settings["NAME"],
        user=settings["USER"],
        password=settings["PASSWORD"],
    )


def test_restore_gives_identical_rows_schema_and_files(snapshots, tmp_path):
    """A restore brings back the frozen rows, sequence, catalog and files."""
    built = tmp_path / "built"
    (built / "store").mkdir(parents=True)
    (built / "store" / "version").write_text("frozen")
    Group.objects.create(name="first")
    Group.objects.create(name="second")
    # The row the cache fill below needs, which an earlier test's flush may
    # have removed, so the restore starts from the snapshot's row counts.
    ContentType.objects.get_for_model(Group)
    frozen, digest = state(), catalog_digest(connection)
    helper = snapshots()

    snapshot = helper.freeze("rows", recipe={"ids": [1, 2]}, files=built)

    assert snapshot is not None and snapshot.recipe == {"ids": [1, 2]}
    assert connections_to(snapshot.database) == 0
    assert state() == frozen  # the building test continues on its own rows
    Group.objects.filter(name="first").delete()
    Group.objects.create(name="third")
    later = tmp_path / "later"
    assert state() != frozen
    ContentType.objects.get_for_model(Group)  # fills the per-process cache

    assert helper.restore("rows", files=later) is snapshot
    assert state() == frozen
    assert catalog_digest(connection) == digest
    assert (later / "store" / "version").read_text() == "frozen"
    assert connections_to(snapshot.database) == 0
    assert ContentType.objects._cache == {}
    assert [line.split(" in ")[0] for line in helper.said] == [
        "snapshot rows: built",
        "snapshot rows: restored",
    ]


def test_another_backend_forces_a_normal_build(snapshots, monkeypatch):
    """A session left on the test database blocks freezing and restoring."""
    Group.objects.create(name="first")
    helper = snapshots()
    with blocking_session(monkeypatch):
        assert helper.freeze("rows") is None
        assert "other connection(s)" in helper.said[-1]
        assert snapshot_databases(helper) == set()
    assert helper.freeze("rows") is not None
    # Same row counts, so only the other session stands in the way.
    Group.objects.filter(name="first").update(name="renamed")
    changed = state()
    with blocking_session(monkeypatch):
        assert helper.restore("rows") is None
        assert "building normally: 1 other connection(s)" in helper.said[-1]
        assert state() == changed  # the test database was left alone
    recipe, how = helper.prepare("rows", lambda: pytest.fail("rebuilt"))
    assert how == "restored" and state() != changed


def next_test(environ, name):
    """Act as the next test: its own node ID and the throwaway rows flushed."""
    Group.objects.all().delete()
    environ["PYTEST_CURRENT_TEST"] = f"{name} (setup)"


def test_an_aged_snapshot_is_rebuilt(snapshots):
    """Past the age limit a snapshot is dropped and the state built again."""
    now = [100.0]
    environ = {TTL_ENV: "60"}
    helper = snapshots(environ=environ, clock=lambda: now[0])
    builds = []

    def build():
        """Add one row and count the build."""
        builds.append(Group.objects.create(name=f"build-{len(builds)}").pk)
        return len(builds)

    next_test(environ, "first")
    assert helper.prepare("rows", build) == (1, "built")
    now[0] += 60
    next_test(environ, "second")
    assert helper.prepare("rows", build) == (1, "restored")
    now[0] += 1
    next_test(environ, "third")
    assert helper.prepare("rows", build) == (2, "built")
    assert "older than 60s (61s); rebuilding" in helper.said[-2]
    assert helper.snapshots["rows"].created == now[0]
    assert snapshot_databases(helper) == {helper.name("rows")}


def granted():
    """Every privilege ``ROLE`` holds in the test database, by object."""
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT c.relname, a.attname, e.privilege_type
              FROM pg_class c
              JOIN pg_attribute a ON a.attrelid = c.oid
             CROSS JOIN LATERAL aclexplode(a.attacl) e
             WHERE a.attacl IS NOT NULL AND e.grantee = %s::regrole
            UNION ALL
            SELECT c.relname, NULL, e.privilege_type
              FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) e
             WHERE e.grantee = %s::regrole
            UNION ALL
            SELECT p.oid::regprocedure::text, NULL, e.privilege_type
              FROM pg_proc p CROSS JOIN LATERAL aclexplode(p.proacl) e
             WHERE e.grantee = %s::regrole
            ORDER BY 1, 2, 3
            """,
            [ROLE, ROLE, ROLE],
        )
        return cursor.fetchall()


def test_restore_grants_the_tests_own_fresh_role(snapshots, config_role):  # noqa: F811
    """The snapshot holds no grants; a restore grants the current role again.

    Between freeze and restore the role is dropped and created again, as
    the next test's ``config_role`` would, so the restore must grant the new
    role (a new OID) and leave no grant to a role that no longer exists.
    """
    assert ROLE in LIVE_ROLES.grants
    before = granted()
    assert before
    helper = snapshots()
    snapshot = helper.freeze("roles")
    assert snapshot is not None
    assert granted() == before  # the building test keeps its grants
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_shdepend d JOIN pg_database b ON b.oid = d.dbid "
            "WHERE b.datname = %s AND d.refobjid = %s::regrole",
            [snapshot.database, ROLE],
        )
        assert cursor.fetchone()[0] == 0
        # DROP ROLE would fail if the snapshot still held a grant to it.
        cursor.execute(f'DROP OWNED BY "{ROLE}"')
        cursor.execute(f'DROP ROLE "{ROLE}"')
        cursor.execute(f'CREATE ROLE "{ROLE}" LOGIN NOINHERIT')
        grant_runtime(cursor, ROLE, *LIVE_ROLES.grants[ROLE])

    assert helper.restore("roles") is snapshot
    assert granted() == before
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) e "
            "WHERE e.grantee <> 0 AND NOT EXISTS "
            "(SELECT 1 FROM pg_roles r WHERE r.oid = e.grantee)"
        )
        assert cursor.fetchone()[0] == 0


def test_freeze_failing_after_the_revoke_grants_the_role_back(
    snapshots,
    config_role,  # noqa: F811
    monkeypatch,
):
    """The copy fails after the grants were revoked; the building test keeps them."""
    before = granted()
    helper = snapshots()
    with blocking_session(monkeypatch):
        assert helper.freeze("roles") is None
    assert "other connection(s)" in helper.said[-1]
    assert granted() == before
    assert snapshot_databases(helper) == set()


def access_lists():
    """Every stored access list in public that does not name ``ROLE``.

    A NULL list (the built-in default) is kept as None, so a REVOKE that
    stores the default explicitly shows up as a difference.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            """
            WITH lists (object, acl) AS (
              SELECT c.oid::regclass::text, c.relacl FROM pg_class c
               WHERE c.relnamespace = 'public'::regnamespace
              UNION ALL
              SELECT a.attrelid::regclass::text || '.' || a.attname, a.attacl
                FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid
               WHERE c.relnamespace = 'public'::regnamespace AND a.attnum > 0
              UNION ALL
              SELECT p.oid::regprocedure::text, p.proacl FROM pg_proc p
               WHERE p.pronamespace = 'public'::regnamespace
            )
            SELECT object, acl::text FROM lists
             WHERE acl IS NULL OR NOT EXISTS (
                   SELECT 1 FROM aclexplode(acl) e WHERE e.grantee = %s::regrole)
             ORDER BY 1
            """,
            [ROLE],
        )
        return cursor.fetchall()


def test_freezing_leaves_every_other_access_list_alone(
    snapshots,
    config_role,  # noqa: F811
    monkeypatch,
):
    """Freezing revokes only the role's own grants, built or fallen back (#2831).

    A REVOKE on an object whose access list is NULL stores the default
    explicitly. Once every function had one, a frozen migration file run
    again (test_users_swap_postgresql) made a twin with a NULL list, and its
    closing check, which compares the two, refused it.
    """
    before = access_lists()
    report = "stewardship_information_report_v1(uuid,jsonb,integer,uuid,integer)"
    assert (report, None) in before
    helper = snapshots()
    assert helper.freeze("roles") is not None
    assert access_lists() == before
    with blocking_session(monkeypatch):
        assert helper.freeze("again") is None
    assert access_lists() == before


def test_unrecorded_grants_force_a_normal_build(snapshots, config_role):  # noqa: F811
    """A grant the registry does not record would be lost, so no snapshot.

    The dry run is rolled back, so the role keeps the extra grant.
    """
    run(["GRANT SELECT ON auth_group TO {role}"], ROLE)
    before = granted()
    helper = snapshots()
    assert helper.freeze("roles") is None
    assert helper.said[-1].endswith(f"re-granting changes the grants of {ROLE}")
    assert granted() == before
    assert snapshot_databases(helper) == set()


# Database state a copy would lose or must not carry: (apply, undo, the
# reason's text). ``{role}`` is an unregistered probe role.
STATE_CHANGES = {
    "access list": (
        ["REVOKE TEMPORARY ON DATABASE {database} FROM PUBLIC"],
        ["GRANT TEMPORARY ON DATABASE {database} TO PUBLIC"],
        "access list is not the default",
    ),
    "database setting": (
        ["ALTER DATABASE {database} SET work_mem = '8MB'"],
        ["ALTER DATABASE {database} RESET work_mem"],
        "SET settings",
    ),
    "role setting in the database": (
        ["ALTER ROLE {role} IN DATABASE {database} SET work_mem = '8MB'"],
        ["ALTER ROLE {role} IN DATABASE {database} RESET work_mem"],
        "SET settings",
    ),
    "connection limit": (
        ["ALTER DATABASE {database} CONNECTION LIMIT 50"],
        ["ALTER DATABASE {database} CONNECTION LIMIT -1"],
        "has a connection limit",
    ),
    "comment": (
        ["COMMENT ON DATABASE {database} IS 'probe'"],
        ["COMMENT ON DATABASE {database} IS NULL"],
        "has a comment",
    ),
    "default privileges": (
        ["ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO PUBLIC"],
        ["ALTER DEFAULT PRIVILEGES REVOKE SELECT ON TABLES FROM PUBLIC"],
        "has default privileges",
    ),
    "a grant to a role": (
        ["GRANT SELECT ON auth_group TO {role}"],
        ["REVOKE SELECT ON auth_group FROM {role}"],
        "other role(s) in the database: ",
    ),
    "a role's database grant": (
        ["GRANT CONNECT ON DATABASE {database} TO {role}"],
        ["REVOKE CONNECT ON DATABASE {database} FROM {role}"],
        "other role(s) in the database: ",
    ),
    "a table a role owns": (
        [
            "CREATE TABLE snapshot_probe (id int)",
            "ALTER TABLE snapshot_probe OWNER TO {role}",
        ],
        ["DROP TABLE snapshot_probe"],
        "other role(s) in the database: ",
    ),
    "a policy for a role": (
        ["CREATE POLICY snapshot_probe ON auth_group TO {role} USING (true)"],
        ["DROP POLICY snapshot_probe ON auth_group"],
        "other role(s) in the database: ",
    ),
}


@pytest.mark.parametrize("change", sorted(STATE_CHANGES))
def test_database_state_a_copy_cannot_carry_forces_a_normal_build(
    snapshots, probe_role, change
):
    """Freezing and restoring both refuse it, and leave the test database alone."""
    apply, undo, reason = STATE_CHANGES[change]
    Group.objects.create(name="first")
    helper = snapshots()
    assert helper.freeze("rows") is not None  # the plain database freezes
    run(apply, probe_role)
    try:
        Group.objects.create(name="second")
        changed = state()
        assert helper.freeze("again") is None
        assert reason in helper.said[-1]
        assert helper.restore("rows") is None
        assert reason in helper.said[-1]
        assert state() == changed
    finally:
        run(undo, probe_role)
    assert snapshot_databases(helper) == {helper.name("rows")}


def test_a_default_access_list_granted_back_still_freezes(snapshots):
    """REVOKE ALL FROM PUBLIC, then the defaults granted back, is no difference."""
    run(
        [
            "REVOKE ALL ON DATABASE {database} FROM PUBLIC",
            "GRANT CONNECT, TEMPORARY ON DATABASE {database} TO PUBLIC",
        ]
    )
    helper = snapshots()
    assert helper.freeze("rows") is not None
    assert helper.restore("rows") is not None


def test_a_changed_session_identity_forces_a_normal_build(snapshots, probe_role):
    """Closing connections would drop SET ROLE silently, so no snapshot."""
    helper = snapshots()
    assert helper.freeze("rows") is not None
    run(["SET ROLE {role}"], probe_role)
    try:
        assert helper.freeze("again") is None
        assert "the session runs as" in helper.said[-1]
        assert helper.restore("rows") is None
        assert f"/{probe_role!r}, not" in helper.said[-1]
    finally:
        run(["RESET ROLE"])


def test_restored_files_replace_and_must_match(snapshots, tmp_path):
    """A restore needs an empty target and agreement on whether there are files."""
    built = tmp_path / "built"
    built.mkdir()
    (built / "kept").write_text("built")
    helper = snapshots()
    assert helper.freeze("files", files=built) is not None
    assert helper.freeze("bare") is not None
    stale = tmp_path / "stale"
    stale.mkdir()
    (stale / "old").write_text("left over")

    assert helper.restore("files") is None
    assert helper.said[-1].endswith("the snapshot has files and this test has none")
    assert helper.restore("bare", files=tmp_path / "new") is None
    assert helper.said[-1].endswith("this test has files and the snapshot has none")
    assert helper.restore("files", files=stale) is None
    assert helper.said[-1].endswith(f"{stale} is not empty")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert helper.restore("files", files=empty) is not None
    assert [path.name for path in empty.iterdir()] == ["kept"]


def test_a_restored_recipe_is_a_private_copy(snapshots):
    """Neither the building test nor a restoring one can change the snapshot's."""
    helper = snapshots()
    recipe, how = helper.prepare("rows", lambda: {"ids": [1]})
    assert how == "built"
    recipe["ids"].append(2)
    restored, how = helper.prepare("rows", lambda: pytest.fail("rebuilt"))
    assert (restored, how) == ({"ids": [1]}, "restored")
    restored["ids"].append(3)
    assert helper.prepare("rows", lambda: pytest.fail("rebuilt"))[0] == {"ids": [1]}


class DropInterrupter:
    """A maintenance connection that opens a session just before the drop.

    ``_quiet`` has already passed by then, so this is the race in which
    another backend reaches the test database between the check and the
    ``DROP DATABASE``.
    """

    def __init__(self, inner, database, held):
        """Wrap ``inner``; ``held`` collects the sessions opened."""
        self.inner = inner
        self.drop = sql.SQL("DROP DATABASE {}").format(sql.Identifier(database))
        self.held = held

    def __enter__(self):
        """Enter the wrapped connection, returning this wrapper."""
        self.inner.__enter__()
        return self

    def __exit__(self, *exc):
        """Leave the wrapped connection."""
        return self.inner.__exit__(*exc)

    def execute(self, statement, *args):
        """Run ``statement``, first opening a session if it drops the test database."""
        if statement == self.drop:
            self.held.append(other_session())
        return self.inner.execute(statement, *args)


def test_a_failed_drop_keeps_the_test_database_and_drops_the_spare(
    snapshots, monkeypatch
):
    """A session arriving after the check makes the drop fail, safely.

    PostgreSQL waits up to 5 s for the session before refusing the drop.
    """
    Group.objects.create(name="first")
    helper = snapshots()
    assert helper.freeze("rows") is not None
    Group.objects.filter(name="first").update(name="renamed")
    changed = state()
    held = []
    real = helper._maintenance
    database = connection.settings_dict["NAME"]
    monkeypatch.setattr(
        helper, "_maintenance", lambda: DropInterrupter(real(), database, held)
    )
    try:
        assert helper.restore("rows") is None
    finally:
        for session in held:
            session.close()
    assert len(held) == 1
    assert "being accessed by other users" in helper.said[-1]
    assert state() == changed
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_database WHERE datname = %s",
            [f"{PREFIX}{helper.tag}_spare"],
        )
        assert cursor.fetchone()[0] == 0


def test_the_off_switch_always_builds(snapshots):
    """``PARISHKIT_DB_SNAPSHOTS=0`` builds every time and makes no snapshot."""
    helper = snapshots(environ={SWITCH_ENV: "0"})
    builds = []
    for _ in range(2):
        assert helper.prepare("rows", lambda: builds.append(1) or len(builds))[1] == (
            "built"
        )
    assert builds == [1, 1]
    assert helper.freeze("rows") is None
    assert snapshot_databases(helper) == set() and helper.said == []


def test_a_patched_input_builds_without_a_snapshot(snapshots, monkeypatch):
    """A wrapper that patched a pinned build input bypasses the key."""
    inputs = types.SimpleNamespace(first_campaign=object())
    pin = Pin(inputs, "first_campaign", inputs.first_campaign)
    helper = snapshots()
    assert helper.prepare("rows", lambda: "plain", pins=[pin]) == ("plain", "built")
    monkeypatch.setattr(inputs, "first_campaign", object())
    assert helper.prepare("rows", lambda: "patched", pins=[pin]) == (
        "patched",
        "built",
    )
    assert helper.said[-1] == "snapshot rows: building, first_campaign patched"
    monkeypatch.undo()
    assert helper.prepare("rows", lambda: "again", pins=[pin]) == (
        "plain",
        "restored",
    )


def test_sweeps_drop_this_sessions_and_leftover_snapshots(snapshots):
    """Session end drops its own snapshots; session start drops leftovers."""
    mine, other = snapshots(), snapshots()
    mine.freeze("rows")
    other.freeze("rows")
    # What an interrupted session leaves: copied from a snapshot, because the
    # test database has this test's own session on it.
    with connection.cursor() as cursor:
        cursor.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(f"{PREFIX}deadbeef_left"),
                sql.Identifier(mine.name("rows")),
            )
        )
    owners = (mine, other, "deadbeef")
    assert snapshot_databases(*owners) == {
        mine.name("rows"),
        other.name("rows"),
        f"{PREFIX}deadbeef_left",
    }
    mine.sweep()
    assert snapshot_databases(*owners) == {
        other.name("rows"),
        f"{PREFIX}deadbeef_left",
    }
    snapshots().sweep(leftovers=True)  # spares the live ``other``
    assert snapshot_databases(*owners) == {other.name("rows")}


def test_rows_committed_before_a_restore_force_a_normal_build(snapshots):
    """A restore neither drops the test's own rows nor adds the builder's."""
    environ = {}
    helper = snapshots(environ=environ)
    builds = []

    def build():
        """Add one row and count the build."""
        builds.append(Group.objects.create(name=f"build-{len(builds)}").pk)
        return len(builds)

    next_test(environ, "builder")
    assert helper.prepare("rows", build) == (1, "built")
    # This test commits a row before asking: a restore would drop it.
    next_test(environ, "own row")
    Group.objects.create(name="mine")
    assert helper.prepare("rows", build) == (2, "built")
    assert helper.said[-2].endswith(
        "rows differ from the snapshot's start (public.auth_group: 0 -> 1)"
    )
    assert Group.objects.filter(name="mine").exists()
    # That build started from the row; a test without it must not get it.
    next_test(environ, "no row")
    assert helper.prepare("rows", build) == (3, "built")
    assert "(public.auth_group: 1 -> 0)" in helper.said[-2]
    assert not Group.objects.filter(name="mine").exists()
    next_test(environ, "same start")
    assert helper.prepare("rows", build) == (3, "restored")


def test_a_level_frozen_over_a_restore_keeps_the_tests_start(snapshots):
    """A chained level built on a restored one records where the test began."""
    environ = {}
    helper = snapshots(environ=environ)
    next_test(environ, "builder")
    assert helper.prepare("low", lambda: Group.objects.create(name="low").pk)[1] == (
        "built"
    )
    next_test(environ, "chain")
    assert helper.restore("high") is None  # nothing yet; records the start
    assert helper.restore("low") is not None
    Group.objects.create(name="high")
    high = helper.freeze("high")
    assert high is not None and high.baseline == helper.snapshots["low"].baseline
    next_test(environ, "restorer")
    assert helper.restore("high") is high
    assert sorted(Group.objects.values_list("name", flat=True)) == ["high", "low"]


def backend_pid():
    """The Django connection's server process, to see whether it reconnected."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


# Session state that closing Django's connections would drop: (apply, undo,
# the reason's text).
SESSION_CHANGES = {
    "setting": (
        ["SELECT set_config('plan_cache_mode', 'force_generic_plan', false)"],
        # Set back to the default, as sql_plan_mode does: no difference.
        ["SELECT set_config('plan_cache_mode', 'auto', false)"],
        "changed settings: plan_cache_mode",
    ),
    "advisory lock": (
        ["SELECT pg_advisory_lock(2742)"],
        ["SELECT pg_advisory_unlock(2742)"],
        "holds advisory locks",
    ),
    "temporary table": (
        ["CREATE TEMPORARY TABLE snapshot_probe (id int)"],
        ["DROP TABLE snapshot_probe"],
        "has temporary tables",
    ),
    "listen": (["LISTEN snapshot_probe"], ["UNLISTEN *"], "listening on a channel"),
}


@pytest.mark.parametrize("change", sorted(SESSION_CHANGES))
def test_session_state_a_reconnect_drops_forces_a_normal_build(snapshots, change):
    """Freezing and restoring both refuse it and keep the session open."""
    apply, undo, reason = SESSION_CHANGES[change]
    helper = snapshots()
    assert helper.freeze("rows") is not None
    run(apply)
    try:
        pid = backend_pid()
        assert helper.freeze("again") is None
        assert reason in helper.said[-1]
        assert helper.restore("rows") is None
        assert reason in helper.said[-1]
        assert backend_pid() == pid
    finally:
        run(undo)
    assert helper.restore("rows") is not None


@pytest.mark.parametrize("value", ["0", "-5", "nan", "inf", "1201", "ten"])
def test_a_bad_age_limit_is_refused(value):
    """The age limit is a finite number of seconds above 0, at most 1200."""
    with pytest.raises(ValueError, match=TTL_ENV):
        Snapshots(print, environ={TTL_ENV: value})


def test_maintenance_calls_have_limits(snapshots):
    """Every copy, drop and rename runs under statement and lock timeouts."""
    with snapshots()._maintenance() as maintenance:
        assert maintenance.execute("SHOW statement_timeout").fetchone() == ("2min",)
        assert maintenance.execute("SHOW lock_timeout").fetchone() == ("30s",)


def test_a_level_restores_over_its_parent_in_one_test(snapshots):
    """Restoring the lower level, then the upper one, gives both levels' rows.

    The upper level was built on the lower one, so it restores over that
    same snapshot, but not once the test has committed rows on top of it.
    """
    environ = {}
    helper = snapshots(environ=environ)

    def level(name):
        """Prepare the level ``name``, building it as one row."""
        return helper.prepare(name, lambda: Group.objects.create(name=name).pk)[1]

    next_test(environ, "builder")
    assert (level("low"), level("high")) == ("built", "built")
    assert helper.snapshots["high"].parent == ("low", helper.snapshots["low"].created)
    next_test(environ, "chain")
    assert (level("low"), level("high")) == ("restored", "restored")
    assert sorted(Group.objects.values_list("name", flat=True)) == ["high", "low"]
    next_test(environ, "changed")
    assert level("low") == "restored"
    Group.objects.create(name="extra")
    assert level("high") == "built"
    assert "rows differ from the snapshot's start" in helper.said[-2]


def test_freeze_and_restore_record_their_use_for_the_test_map(
    snapshots, tmp_path, request
):
    """Each freeze and restore names its key and test phase (#2742).

    The test map credits the files of the building phase and the builder's
    earlier phases to every test that restored the snapshot; a fallback
    build is not a use and records nothing.
    """
    usage = tmp_path / snapshot_module.SNAPSHOT_USE
    helper = snapshots(usage=usage)
    Group.objects.create(name="first")
    helper.freeze("rows")
    helper.restore("rows")
    helper.restore("missing")
    # A fallback decided by a pre-swap check (here the files rule) is no use.
    assert helper.restore("rows", files=tmp_path / "files") is None
    assert helper.said[-1].startswith("snapshot rows: building normally:")
    context = f"{request.node.nodeid}|run"
    assert [json.loads(line) for line in usage.read_text().splitlines()] == [
        {"key": "rows", "context": context, "built": True},
        {"key": "rows", "context": context, "built": False},
    ]


@pytest.mark.parametrize(
    "current,context",
    [
        ("tests/a.py::t[x (y)] (setup)", "tests/a.py::t[x (y)]|setup"),
        ("tests/a.py::t (call)", "tests/a.py::t|run"),
        # Unknown to the map, which then runs the whole group.
        (None, "|"),
    ],
)
def test_current_context_names_pytest_covs_context(current, context):
    """A phase maps to the context name pytest-cov records coverage under."""
    environ = {} if current is None else {"PYTEST_CURRENT_TEST": current}
    assert snapshot_module.current_context(environ) == context


class Options:
    """A pytest config stand-in answering ``getoption`` from a dict."""

    def __init__(self, **options):
        """Keep the options, named as pytest stores them."""
        self.options = options

    def getoption(self, name, default=None):
        """One option's value, or ``default``."""
        return self.options.get(name.lstrip("-").replace("-", "_"), default)


def test_usage_file_records_only_into_the_runners_file(tmp_path):
    """Only a CI partition records, into the file the runner created.

    A missing file or a baseline part (whose receipts share the directory)
    refuses loudly instead of recording where the map never looks.
    """
    evidence = tmp_path / "tests.json"
    assert snapshot_module.usage_file(Options()) is None
    with pytest.raises(RuntimeError, match="the CI runner creates it"):
        snapshot_module.usage_file(Options(ci_evidence=str(evidence)))
    (tmp_path / snapshot_module.SNAPSHOT_USE).touch()
    assert snapshot_module.usage_file(Options(ci_evidence=str(evidence))) == (
        tmp_path / snapshot_module.SNAPSHOT_USE
    )
    baseline = Options(ci_evidence=str(tmp_path / "baseline-1.json"), ci_baseline="1/4")
    with pytest.raises(RuntimeError, match="baseline run never uses"):
        snapshot_module.usage_file(baseline)


def test_restore_empties_the_caches_keyed_by_database_ids(snapshots):
    """Every copy repeats the snapshot's IDs, so no ID-keyed cache survives."""
    import importlib

    caches = [
        getattr(importlib.import_module(module), attribute)
        for module, attribute in snapshot_module.ID_CACHES
    ]
    helper = snapshots()
    helper.freeze("rows")
    for cache in caches:
        cache["left by an earlier test"] = object()

    assert helper.restore("rows") is not None
    assert all(len(cache) == 0 for cache in caches)


def test_applied_and_earlier_patches_name_what_changed(monkeypatch, settings):
    """Changes are named once each; only the autouse patches are not earlier."""
    target = types.ModuleType("probe_module")
    target.value = 1
    since, _ = snapshot_module.applied_patches(monkeypatch, settings)
    monkeypatch.setattr(target, "value", 2)
    monkeypatch.setattr(target, "value", 3)
    monkeypatch.setenv("PARISHKIT_PROBE", "1")
    settings.STEWARDSHIP_PUBLIC_ORIGIN = "http://example.org"

    _, changes = snapshot_module.applied_patches(monkeypatch, settings, since)

    assert changes == [
        "[PARISHKIT_PROBE]",
        "probe_module.value",
        "settings.STEWARDSHIP_PUBLIC_ORIGIN='http://example.org'",
    ]
    assert snapshot_module.earlier_patches(monkeypatch, settings) == changes


def test_the_definition_key_names_each_fixtures_definition():
    """A module that defines its own version of a fixture gets its own key."""

    def first():
        """One definition."""

    def second():
        """Another module's definition of the same name."""

    def request_with(func):
        """A fixture request whose ``setup_service`` resolves to ``func``."""
        manager = types.SimpleNamespace(
            getfixturedefs=lambda name, node: [types.SimpleNamespace(func=func)]
        )
        return types.SimpleNamespace(_fixturemanager=manager, node=None)

    names = ("setup_service",)
    key = snapshot_module.definition_key("ready_cleanup", request_with(first), names)
    assert key.startswith("ready_cleanup@")
    assert key == snapshot_module.definition_key(
        "ready_cleanup", request_with(first), names
    )
    assert key != snapshot_module.definition_key(
        "ready_cleanup", request_with(second), names
    )


@pytest.mark.parametrize(
    ("current", "expected"),
    [("t.py::a (setup)", True), ("t.py::a (call)", False), (None, False)],
)
def test_only_a_setup_phase_freezes_chained_levels(snapshots, current, expected):
    """Chained fixtures freeze in setup only: a build in a test body would
    credit that whole body to every test that restores it."""
    environ = {} if current is None else {"PYTEST_CURRENT_TEST": current}
    assert snapshots(environ=environ).in_setup() is expected


def test_a_chain_replays_every_level_up_to_the_restored_one():
    """The levels below and at the restored one replay; those above build."""
    state = snapshot_module.Chain(wanted=["confirmed", "ready_links", "ready_cleanup"])
    assert not any(state.replays(level) for level in state.wanted)
    state.restored = "ready_links"
    assert [state.replays(level) for level in state.wanted] == [False, True, True]
    state.restored = "confirmed"
    assert all(state.replays(level) for level in state.wanted)


def test_only_a_snapshotted_dated_setup_names_a_key(monkeypatch):
    """The originals and dated_setup's own wrappers at +2 days name a key;
    another offset, a foreign patch or dates over a patch build normally."""
    assert dated_variant() == ("", None)
    with monkeypatch.context() as patch:
        start = dated_setup(patch, 2)
        assert dated_variant() == (f" start={start.isoformat()}", None)
        dated_setup(patch, 2)
        assert dated_variant() == (
            None,
            "dated over a patched first_campaign or schedule",
        )
    with monkeypatch.context() as patch:
        dated_setup(patch, -2)
        assert dated_variant() == (None, "a start -2 days away is not snapshotted")
    with monkeypatch.context() as patch:
        patch.setattr(setup_inputs, "schedule", lambda *args, **kwargs: None)
        assert dated_variant() == (None, "first_campaign or schedule patched")
    assert dated_variant() == ("", None)
