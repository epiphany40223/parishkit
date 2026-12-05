"""The per-test database snapshot helper copies exactly and fails safe (#2742).

These use a few throwaway ``auth_group`` rows, not the campaign fixtures:
they check the helper itself. Each test makes its own ``Snapshots`` and
sweeps it afterwards, so no snapshot outlives the test that made it.
"""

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
    Group.objects.create(name="second")
    changed = state()
    with blocking_session(monkeypatch):
        assert helper.restore("rows") is None
        assert "building normally: 1 other connection(s)" in helper.said[-1]
        assert state() == changed  # the test database was left alone
    recipe, how = helper.prepare("rows", lambda: pytest.fail("rebuilt"))
    assert how == "restored" and state() != changed


def test_an_aged_snapshot_is_rebuilt(snapshots):
    """Past the age limit a snapshot is dropped and the state built again."""
    now = [100.0]
    helper = snapshots(environ={TTL_ENV: "60"}, clock=lambda: now[0])
    builds = []

    def build():
        """Add one row and count the build."""
        builds.append(Group.objects.create(name=f"build-{len(builds)}").pk)
        return len(builds)

    assert helper.prepare("rows", build) == (1, "built")
    now[0] += 60
    assert helper.prepare("rows", build) == (1, "restored")
    now[0] += 1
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
    Group.objects.create(name="second")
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
