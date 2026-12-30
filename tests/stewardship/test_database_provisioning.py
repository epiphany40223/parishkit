"""Fast operator refusal/SQL-shape tests complement real isolated PostgreSQL runs."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from parishkit.config import ConfigError
from parishkit.stewardship import database_provisioning as provisioning
from parishkit.stewardship import uploader_password
from parishkit.stewardship.accounts.key_files import write_private
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.runtime_grants import (
    CLOSURE_COLUMNS,
    CLOSURE_FUNCTIONS,
    CLOSURE_REVOKES,
    CLOSURE_TABLES,
    DISPATCH_TOKEN_FUNCTION,
    LEADERS_WITHOUT_USER_FUNCTION,
    MEMBER_NAMES_FOR_FUNCTION,
    PUBLICATION_WORKER_TABLES,
    TESTING_CREDENTIALS,
    login_name,
    pending_revokes,
    runtime_grants,
)
from parishkit.stewardship.runtime_identities import database_identities

from .test_runtime_topology import configuration_at

# Every migration the users swap's closure registries wait for, as applied.
CLOSURE_APPLIED = {
    *CLOSURE_FUNCTIONS.values(),
    *CLOSURE_TABLES.values(),
    *CLOSURE_COLUMNS.values(),
}
# Migrations that create both a granted routine and a granted table (#806's
# 0077, #530's 0078), or a granted table and a granted column of a table the
# base already has (0183, #2201): their table waits with their routines and
# columns, so a test cannot apply one registry's entry without the other's.
BOTH = set(CLOSURE_TABLES.values()) & (
    set(CLOSURE_FUNCTIONS.values()) | set(CLOSURE_COLUMNS.values())
)
# The login that gets each closure column: web, except who entered a Family's
# answers (0065), which the worker reads (#4326).
COLUMN_READERS = {
    ("stewardship_submission", "entered_by_id"): "pk_stewardship_worker",
}
# The login that writes each closure table: web (the large-change
# acceptances, 0080, since System health's button, ADM-13 PR 5b), except the
# address follow-ups (0077), which mail dispatch updates, and a refused
# change's example Families (0085, ADM-13 PR 5c), which the worker records,
# and the publication plans and outcomes (0087, #528), which the worker
# writes.
TABLE_WRITERS = {
    "stewardship_outbox_address_retry": "pk_stewardship_mail_dispatch",
    "stewardship_update_notice": "pk_stewardship_mail_dispatch",
    "stewardship_source_drop_example": "pk_stewardship_worker",
    **dict.fromkeys(PUBLICATION_WORKER_TABLES, "pk_stewardship_worker"),
    # Point-in-time exports' discard record (0109, #1398). No login writes
    # it (only its owner-run functions do); this names the role whose grant
    # on it, SELECT for fact compaction, the check below looks for.
    "stewardship_export_discard": "pk_stewardship_worker",
}


def names_closure_object(statement, migrations):
    """Whether a grant names a routine or table one of ``migrations`` creates."""
    return any(
        f in statement for f, key in CLOSURE_FUNCTIONS.items() if key in migrations
    ) or any(
        f'"{table}"' in statement
        for table, key in CLOSURE_TABLES.items()
        if key in migrations
    )


class Cursor:
    """Retain generated SQL and provide only the reviewed metadata result sequence."""

    def __init__(self, rows=()):
        self.rows, self.statements = iter(rows), []

    def execute(self, statement, parameters=None):
        """Psycopg composables are rendered without a connection or private inputs."""
        self.statements.append(
            statement if isinstance(statement, str) else statement.as_string()
        )

    def fetchone(self):
        """Unexpected metadata reads fail instead of returning permissive defaults."""
        return next(self.rows)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Database:
    """Mock SQL generation here; Docker tests verify real transaction behavior."""

    def __init__(self, cursor):
        self.statement_cursor = cursor
        self.pgconn = SimpleNamespace(encrypt_password=lambda *args: b"SCRAM-SYNTHETIC")

    def cursor(self):
        return self.statement_cursor

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


@pytest.mark.parametrize(
    "value", [b"valid-password", b"bad space", b"bad\t", b"\xff", b""]
)
def test_operator_password_validation_is_bounded_and_private(tmp_path, value):
    """Whitespace and non-ASCII input cannot become SQL connection metadata."""
    path = tmp_path / "password"
    if value and value != b"\xff":
        write_private(path, value)
    else:
        path.write_bytes(value)
        path.chmod(0o600)
    if value == b"valid-password":
        assert provisioning._password(path) == value
    else:
        with pytest.raises((ConfigError, ValueError)):
            provisioning._password(path)


@pytest.mark.parametrize(
    "existing",
    [None, "matching", "foreign", "member", "reader", "reader-admin", "drift"],
)
def test_existing_role_must_match_every_restricted_attribute(existing):
    """An existing role is never adopted merely because its name is expected.

    Ordinary logins belong to no role; the backup login belongs to exactly
    pg_read_all_data with inheritance and without admin option. A role that
    shows isolation drift is refused whatever else matches.
    """
    membership = {
        "member": "some_role:true:false",
        "reader": provisioning.READER_MEMBERSHIP,
        "reader-admin": "pg_read_all_data:true:true",
    }.get(existing)
    row = (
        None
        if existing is None
        else (
            "foreign" if existing == "foreign" else "marker",
            False,
            # The reader rows bypass row-level security, as pg_dump needs.
            existing in {"reader", "reader-admin"},
            False,
            False,
            False,
            False,
            True,
            16,
            membership,
            existing == "drift",
        )
    )
    for reader in (False, True):
        cursor = Cursor([row])
        # A plain login matches without membership; the backup login only with
        # exactly its reader membership; everything else is foreign.
        accepted = existing is None or existing == ("reader" if reader else "matching")
        if accepted:
            assert provisioning._check_role(
                cursor, "web", "marker", 16, reader=reader
            ) is (existing is not None)
        else:
            with pytest.raises(ConfigError):
                provisioning._check_role(cursor, "web", "marker", 16, reader=reader)


def test_isolation_drift_waives_only_the_named_checks():
    """Provisioning and migrate check every drift; migration skips ownership only.

    The rendered boolean ORs each ``ISOLATION_DRIFT`` check that is not
    exempt, and only the migration role is exempt from anything.
    """
    drift = provisioning.ISOLATION_DRIFT
    every = provisioning.isolation_drift()
    owner = provisioning.isolation_drift(
        provisioning.migration_exemption(ServiceRole.MIGRATION)
    )
    for name, check in drift.items():
        assert check in every
        assert (check in owner) is (name != provisioning.OWNERSHIP)
    for role in ServiceRole:
        expected = {provisioning.OWNERSHIP} if role is ServiceRole.MIGRATION else set()
        assert provisioning.migration_exemption(role) == expected


def test_check_role_renders_the_drift_column_with_its_exemption():
    """The role query carries the drift column, minus the exempt checks."""
    owner = provisioning.ISOLATION_DRIFT[provisioning.OWNERSHIP]
    for exempt in (frozenset(), frozenset({provisioning.OWNERSHIP})):
        cursor = Cursor([None])
        provisioning._check_role(cursor, "web", "marker", 16, exempt=exempt)
        query = cursor.statements[0]
        assert provisioning.isolation_drift(exempt) in query
        assert (owner in query) is not bool(exempt)


@pytest.mark.parametrize(
    "identity, marker, populated, configured, backup, allowed",
    [
        ("operator", None, False, False, None, True),
        ("operator", "matching", False, False, None, True),
        ("other", None, False, False, None, False),
        ("operator", "foreign", False, False, None, False),
        ("operator", None, True, False, None, False),
        # A configured database changes only behind a recent recorded backup:
        # no backup table, a stale backup and a recent one.
        ("operator", "matching", False, True, "absent", False),
        ("operator", "matching", False, True, "stale", False),
        ("operator", "matching", False, True, "recent", True),
    ],
)
def test_initial_operator_database_admission_refuses_ownership_or_data_mismatch(
    tmp_path, identity, marker, populated, configured, backup, allowed
):
    """Only an empty, exactly bound or recently backed-up database is admitted."""
    configuration = configuration_at(tmp_path)
    rows = [
        (
            "pk_stewardship_operator" if identity == "operator" else "other",
            "pk_stewardship_operator",
            True,
            configuration.postgres.name,
        ),
        (marker,),
    ]
    if marker is None:
        rows.append((populated,))
    rows.append(("stewardship_system_configuration" if configured else None,))
    if configured:
        rows.append((True,))
        rows.append(("stewardship_backup_run" if backup != "absent" else None,))
        if backup != "absent":
            rows.append((backup == "recent",))
    cursor = Cursor(rows)
    if allowed:
        provisioning._admit_operator(cursor, configuration, "matching", initial=True)
    else:
        with pytest.raises(ConfigError):
            provisioning._admit_operator(
                cursor, configuration, "matching", initial=True
            )


@pytest.mark.parametrize("existing", [False, True])
def test_role_creation_preflights_all_identities_and_never_emits_plaintext(
    tmp_path, monkeypatch, existing
):
    """Retry verifies every password; first creation emits only a SCRAM verifier."""
    configuration = configuration_at(tmp_path)
    # The one read is the count of existing logins past their VALID UNTIL.
    cursor, admissions, connections = Cursor([(0,)]), [], []
    monkeypatch.setattr(provisioning, "_password", lambda path: b"private-password")
    monkeypatch.setattr(provisioning, "_admit_operator", lambda *args, **kwargs: None)

    def role_check(*args, reader=False, exempt=frozenset()):
        """No mutation may precede completion of every role preflight."""
        assert not cursor.statements
        assert reader is (args[1] == "pk_stewardship_backup_worker")
        # Only the schema owner is waived, and only from the ownership check.
        migration = args[1] == "pk_stewardship_migration"
        assert exempt == ({provisioning.OWNERSHIP} if migration else set())
        admissions.append(args[1])
        return existing

    def connect(config, user, password):
        """Record who connects."""
        connections.append(user)
        return Database(cursor)

    monkeypatch.setattr(provisioning, "_check_role", role_check)
    monkeypatch.setattr(provisioning, "_connection", connect)
    # The capacity check reads the live server; it has its own tests.
    monkeypatch.setattr(
        provisioning, "require_cluster_capacity", lambda *args: capacity.append(1)
    )
    capacity = []
    verified = []
    monkeypatch.setattr(
        uploader_password,
        "require_matching_password",
        lambda cursor, login, password: verified.append((login, password)),
    )
    inspected = []
    monkeypatch.setattr(
        provisioning, "ensure_inspect_login", lambda *args: inspected.append(args)
    )
    deployment = uuid4()
    assert provisioning.provision_roles(configuration, deployment)[
        "database_roles_provisioned"
    ]
    assert len(admissions) == len(database_identities())
    assert capacity == [1]
    # The inspection login (#2148) is ensured on the same operator cursor.
    assert inspected == [
        (cursor, f"parishkit-stewardship:{deployment}", configuration.postgres.name)
    ]
    sql = "\n".join(cursor.statements)
    assert "private-password" not in sql
    assert ("CREATE ROLE" in sql) is (not existing)
    assert ("SCRAM-SYNTHETIC" in sql) is (not existing)
    assert "ALTER PASSWORD" not in sql
    # The source rules accept only the operator from this network (#3682), so
    # nothing connects as an existing login: each file is checked against the
    # stored verifier.
    assert connections == ["pk_stewardship_operator"]
    assert verified == (
        [(login, b"private-password") for _, login, _, _ in database_identities()]
        if existing
        else []
    )


@pytest.mark.parametrize("refused", ["migration", "web", "backup-uploader", "expired"])
def test_a_repeat_refuses_an_unusable_login_before_any_change(
    tmp_path, monkeypatch, refused
):
    """A file that differs from its verifier, or an expired login, changes nothing.

    The verifiers are libpq's own, and the refusal shows neither the file nor
    a verifier.
    """
    libpq = provisioning.psycopg.pq.PGconn.connect_start(b"host=/nonexistent dbname=x")
    rows, stored = [], []
    for name, login, _, _ in database_identities():
        password = b"another-password" if name == refused else b"private-password"
        stored.append(
            libpq.encrypt_password(password, login.encode(), b"scram-sha-256").decode()
        )
        rows.append((stored[-1],))
    libpq.finish()
    cursor = Cursor([*rows, (int(refused == "expired"),)])
    monkeypatch.setattr(provisioning, "_password", lambda path: b"private-password")
    monkeypatch.setattr(provisioning, "_admit_operator", lambda *args, **kwargs: None)
    monkeypatch.setattr(provisioning, "_check_role", lambda *args, **kwargs: True)
    monkeypatch.setattr(provisioning, "_connection", lambda *args: Database(cursor))
    monkeypatch.setattr(provisioning, "require_cluster_capacity", lambda *args: None)
    with pytest.raises(ConfigError) as error:
        provisioning.provision_roles(configuration_at(tmp_path), uuid4())
    message = str(error.value)
    login = "pk_stewardship_" + refused.replace("-", "_")
    assert ("VALID UNTIL" if refused == "expired" else login) in message
    assert ("lost-file recovery" in message) is (refused == "backup-uploader")
    assert not any(text in message for text in ("-password", *stored))
    assert all(statement.startswith("SELECT ") for statement in cursor.statements)


def grant_statements(tmp_path, monkeypatch, applied):
    """Run provision_grants on a fake cursor; its configuration and GRANTs.

    ``applied`` is the ``(app, name)`` rows the cursor answers for
    ``django_migrations``.
    """
    configuration = configuration_at(tmp_path)
    cursor = Cursor()
    cursor.fetchall = lambda: list(applied)
    monkeypatch.setattr(provisioning, "_password", lambda path: b"private-password")
    monkeypatch.setattr(provisioning, "_admit_operator", lambda *args, **kwargs: None)
    monkeypatch.setattr(provisioning, "_check_role", lambda *args, **kwargs: True)
    monkeypatch.setattr(provisioning, "_connection", lambda *args: Database(cursor))
    monkeypatch.setattr(provisioning, "_admit_existing_grants", lambda *args: None)
    monkeypatch.setattr(provisioning, "_admit_reader", lambda *args: None)
    monkeypatch.setattr(provisioning, "_admit_writer_guard", lambda *args: None)
    # The inspection login's own SQL is covered by test_inspect_login.py.
    monkeypatch.setattr(provisioning, "ensure_inspect_login", lambda *args: None)
    monkeypatch.setattr(provisioning, "grant_inspect", lambda *args: None)
    # The uploader's creation and password check have their own tests.
    monkeypatch.setattr(provisioning, "_ensure_uploader", lambda *args: None)
    monkeypatch.setattr(provisioning, "reconcile_limits", lambda *args: 0)
    assert provisioning.provision_grants(configuration, uuid4())[
        "database_grants_provisioned"
    ]
    assert cursor.statements[0] == "SELECT app,name FROM public.django_migrations"
    return configuration, cursor.statements[1:]


def test_grant_provisioning_uses_only_explicit_table_and_column_registry(
    tmp_path, monkeypatch
):
    """Schema ownership is not translated into runtime ALL or wildcard grants."""
    configuration, statements = grant_statements(tmp_path, monkeypatch, CLOSURE_APPLIED)
    assert statements
    assert all(statement.startswith("GRANT ") for statement in statements)
    assert all(
        "ALL" not in statement and "private-password" not in statement
        for statement in statements
    )
    monkeypatch.setattr(provisioning, "_check_role", lambda *args, **kwargs: False)
    with pytest.raises(ConfigError, match="before grants"):
        provisioning.provision_grants(configuration, uuid4())


@pytest.mark.parametrize("applied", [False, True])
def test_grants_wait_for_the_users_swap_closures_functions(
    tmp_path, monkeypatch, applied
):
    """On the users upgrade's base, a routine the swap's closure adds waits.

    Its creating migration is pending there (#952), so naming it would fail;
    once the migration is recorded, the same grants include it.
    """
    _, statements = grant_statements(
        tmp_path, monkeypatch, CLOSURE_FUNCTIONS.values() if applied else ()
    )
    for function in (
        MEMBER_NAMES_FOR_FUNCTION,
        LEADERS_WITHOUT_USER_FUNCTION,
        DISPATCH_TOKEN_FUNCTION,
    ):
        named = [s for s in statements if function in s]
        assert len(named) == (1 if applied else 0), function
    # Everything else is granted either way. A routine may go to several
    # logins (#1034's recorder to two), so the statements that wait are
    # those naming one, not one per routine.
    full = grant_statements(tmp_path, monkeypatch, CLOSURE_FUNCTIONS.values())[1]
    closure = [
        s
        for s in full
        if any(f in s for f in CLOSURE_FUNCTIONS) or names_closure_object(s, BOTH)
    ]
    assert len(closure) >= len(CLOSURE_FUNCTIONS)
    assert len(statements) == len(full) - (0 if applied else len(closure))


def test_grants_wait_for_the_users_swap_closures_tables(tmp_path, monkeypatch):
    """On the users upgrade's base, a table the swap's closure adds waits.

    The base lacks the table (its migration is pending, #1018's archives),
    so naming it would fail; with the migration recorded, web gets its table
    and column grants, and nothing else changes.
    """
    others = {*CLOSURE_FUNCTIONS.values(), *CLOSURE_COLUMNS.values()} - BOTH
    _, waiting = grant_statements(tmp_path, monkeypatch, others)
    _, granted = grant_statements(tmp_path, monkeypatch, CLOSURE_APPLIED)
    for table in CLOSURE_TABLES:
        writer = TABLE_WRITERS.get(table, "pk_stewardship_web")
        assert not [s for s in waiting if f'"{table}"' in s], table
        assert [s for s in granted if f'"{table}" TO "{writer}"' in s], table
    # A table that also gains a closure column (0183's readiness record)
    # is granted by one statement whose column list differs between the
    # two runs, so that table's statements are compared apart.
    shared = {t for (t, _), m in CLOSURE_COLUMNS.items() if m in BOTH}

    def stable(statements):
        """The statements that do not name a table with a closure column."""
        return {s for s in statements if not any(f'"{t}"' in s for t in shared)}

    assert stable(waiting) < stable(granted)
    # Those shared columns still wait for their migration, while the table's
    # other columns are granted either way.
    for (table, column), migration in CLOSURE_COLUMNS.items():
        if migration in BOTH:
            assert not [s for s in waiting if f'"{column}"' in s and f'"{table}"' in s]
            assert [s for s in waiting if f'"{table}" TO ' in s]
            assert [s for s in granted if f'"{column}"' in s and f'"{table}"' in s]
    assert all(
        names_closure_object(s, set(CLOSURE_TABLES.values()))
        or any(f'"{t}"' in s for t in shared)
        for s in set(granted) - set(waiting)
    )


def test_grants_wait_for_the_users_swap_closures_columns(tmp_path, monkeypatch):
    """On the users upgrade's base, a column the swap's closure adds waits.

    The base has the table but not the column (its migration is pending,
    #1018's digest comparison), so naming it would fail; the table's other
    column grants still go ahead, and with the migration recorded the same
    grant names the column too.
    """
    others = {*CLOSURE_FUNCTIONS.values(), *CLOSURE_TABLES.values()}
    _, waiting = grant_statements(tmp_path, monkeypatch, others)
    _, granted = grant_statements(tmp_path, monkeypatch, CLOSURE_APPLIED)
    assert len(waiting) == len(granted)
    for (table, column), migration in CLOSURE_COLUMNS.items():
        if migration in BOTH:
            # Also creates a table, which is applied above, so its column is
            # granted too; the tables test covers this migration.
            continue
        if migration in CLOSURE_FUNCTIONS.values():
            # Also creates a granted routine (0185, #2202), which is applied
            # above, so its column is granted too, as with a table.
            continue
        reader = COLUMN_READERS.get((table, column), "pk_stewardship_web")
        to_reader = f'"{table}" TO "{reader}"'
        assert not [s for s in waiting if f'"{column}"' in s and f'"{table}"' in s]
        assert [s for s in waiting if to_reader in s]
        assert [s for s in granted if f'"{column}"' in s and to_reader in s]


@pytest.mark.parametrize("applied", [False, True])
def test_grants_tolerate_a_closure_revoke_only_until_it_applies(
    tmp_path, monkeypatch, applied
):
    """Mail dispatch's old ciphertext reads are admitted only on the base.

    On the users upgrade's base, migration 0073 (#389 L1) has not revoked
    them yet, so database-grants admits exactly those columns as held; once
    0073 is recorded they are excess again. Either way no GRANT names them.
    """
    admitted = {}
    applied_rows = set(CLOSURE_FUNCTIONS.values()) if applied else set()
    monkeypatch.setattr(
        provisioning,
        "_admit_existing_grants",
        lambda cursor, login, tables, columns, tolerated: admitted.__setitem__(
            login, columns
        ),
    )
    configuration = configuration_at(tmp_path)
    cursor = Cursor()
    cursor.fetchall = lambda: list(applied_rows)
    monkeypatch.setattr(provisioning, "_password", lambda path: b"private-password")
    monkeypatch.setattr(provisioning, "_admit_operator", lambda *args, **kwargs: None)
    monkeypatch.setattr(provisioning, "_check_role", lambda *args, **kwargs: True)
    monkeypatch.setattr(provisioning, "_connection", lambda *args: Database(cursor))
    monkeypatch.setattr(provisioning, "_admit_reader", lambda *args: None)
    monkeypatch.setattr(provisioning, "_admit_writer_guard", lambda *args: None)
    monkeypatch.setattr(provisioning, "ensure_inspect_login", lambda *args: None)
    monkeypatch.setattr(provisioning, "grant_inspect", lambda *args: None)
    monkeypatch.setattr(provisioning, "_ensure_uploader", lambda *args: None)
    monkeypatch.setattr(provisioning, "reconcile_limits", lambda *args: 0)
    provisioning.provision_grants(configuration, uuid4())
    mail = admitted[login_name(ServiceRole.MAIL_DISPATCH)]
    assert ("ciphertext" in mail["stewardship_family_token"]["SELECT"]) is not applied
    assert (
        "token_ciphertext" in mail["stewardship_rehearsal_credential"]["SELECT"]
    ) is not applied
    for login, columns in admitted.items():
        if login != login_name(ServiceRole.MAIL_DISPATCH):
            token = columns.get("stewardship_family_token", {})
            assert "ciphertext" not in token.get("SELECT", set()), login
    mail_grants = [
        statement
        for statement in cursor.statements
        if statement.endswith(f'"{login_name(ServiceRole.MAIL_DISPATCH)}"')
    ]
    # Mail dispatch still reads the token metadata, so the check below sees
    # its token GRANT and would see a ciphertext column in it.
    assert any(
        "stewardship_family_token" in statement and '"digest"' in statement
        for statement in mail_grants
    )
    for table, column in (
        ("stewardship_family_token", '"ciphertext"'),
        ("stewardship_rehearsal_credential", '"token_ciphertext"'),
    ):
        assert not any(
            table in statement and column in statement for statement in mail_grants
        )


def test_pending_revokes_name_only_their_role_and_pending_migration():
    """Tolerance follows the revoking migration's row, for its role only."""
    migration, dropped = CLOSURE_REVOKES
    assert dropped == TESTING_CREDENTIALS
    assert pending_revokes(ServiceRole.MAIL_DISPATCH, {dropped}) == {
        "stewardship_family_token": {"SELECT": {"ciphertext"}},
        "stewardship_rehearsal_credential": {"SELECT": {"token_ciphertext"}},
    }
    assert pending_revokes(ServiceRole.MAIL_DISPATCH, {migration, dropped}) == {}
    assert pending_revokes(ServiceRole.WORKER, {dropped}) == {}
    # The rehearsal credentials' tables (#205), until 0215 drops them.
    held = pending_revokes(ServiceRole.MAIL_DISPATCH, {migration})
    assert held == {
        "stewardship_rehearsal_credential": {
            "SELECT": {"id", "family_id", "epoch_id", "token_digest"}
        }
    }
    assert pending_revokes(ServiceRole.SCHEDULER, set()) == {}
    # The revoking migration is the one that adds the replacement definer.
    assert CLOSURE_FUNCTIONS[DISPATCH_TOKEN_FUNCTION] == migration


def test_pending_table_revokes_tolerate_the_backup_logins_old_inserts():
    """0195 (#235): the backup's two table INSERTs, until 0195 is applied."""
    from parishkit.stewardship.runtime_grants import (
        BACKUP_RUN_INSERT_COLUMNS,
        CLOSURE_TABLE_REVOKES,
        DROP_EXACT_EXPORTS,
        pending_table_revokes,
        runtime_grants,
    )

    migration, dropped, exact = CLOSURE_TABLE_REVOKES
    assert migration == ("stewardship_jobs", "0042_backup_uploader_contract")
    assert dropped == TESTING_CREDENTIALS
    assert pending_table_revokes(ServiceRole.BACKUP_WORKER, set()) == {
        "stewardship_backup_run": {"INSERT"},
        "stewardship_backup_upload": {"INSERT"},
    }
    assert pending_table_revokes(ServiceRole.BACKUP_WORKER, {migration}) == {}
    # The dropped rehearsal tables (#205): web read them and the worker wrote
    # them, until 0215 drops them.
    assert set(pending_table_revokes(ServiceRole.WEB, {exact})) == {
        "stewardship_rehearsal_credential",
        "stewardship_rehearsal_code_mac",
        "stewardship_rehearsal_reservation",
    }
    assert pending_table_revokes(ServiceRole.WEB, {dropped, exact}) == {}
    assert (
        "INSERT"
        in pending_table_revokes(ServiceRole.WORKER, set())[
            "stewardship_rehearsal_reservation"
        ]
    )
    assert pending_table_revokes(ServiceRole.WORKER, {dropped, exact}) == {}
    # The latest-data export's tables (#3902), until 0271 drops them, and the
    # worker's right to create an export, until 0271 revokes it.
    tables = {f"stewardship_exact_export_{n}" for n in ("request", "cancel")} | {
        "stewardship_exact_export_resolution"
    }
    assert exact == DROP_EXACT_EXPORTS
    scheduler = pending_table_revokes(ServiceRole.SCHEDULER, {dropped})
    assert scheduler == dict.fromkeys(tables, {"SELECT"})
    assert set(pending_table_revokes(ServiceRole.WEB, {dropped})) == tables
    worker = pending_table_revokes(ServiceRole.WORKER, {dropped})
    assert set(worker) == tables | {"stewardship_export_request"}
    assert worker["stewardship_export_request"] == {"INSERT"}
    assert pending_table_revokes(ServiceRole.SCHEDULER, {exact}) == {}
    # What the registry declares instead: no INSERT on either table, and the
    # run row's INSERT on every column but completed_at.
    tables, columns = runtime_grants(ServiceRole.BACKUP_WORKER)
    assert "INSERT" not in tables["stewardship_backup_run"]
    assert "INSERT" not in tables["stewardship_backup_upload"]
    assert columns["stewardship_backup_run"] == {
        "INSERT": set(BACKUP_RUN_INSERT_COLUMNS)
    }
    assert "completed_at" not in BACKUP_RUN_INSERT_COLUMNS


CONTRACT_TABLES = {
    "stewardship_backup_run": {"SELECT"},
    "stewardship_backup_upload": {"SELECT"},
}
CONTRACT_COLUMNS = {"stewardship_backup_run": {"INSERT": {"id", "started_at"}}}


@pytest.mark.parametrize(
    ("tolerated", "privileges", "columns", "accepted"),
    [
        # Before 0195: the old table INSERTs, on the table and every column.
        (
            {
                "stewardship_backup_run": {"INSERT"},
                "stewardship_backup_upload": {"INSERT"},
            },
            [
                ("public", "stewardship_backup_run", "INSERT"),
                ("public", "stewardship_backup_upload", "INSERT"),
            ],
            [
                ("public", "stewardship_backup_run", "completed_at", "INSERT"),
                ("public", "stewardship_backup_upload", "state", "INSERT"),
            ],
            True,
        ),
        # After 0195 nothing is tolerated: the same grants are excess.
        (
            {},
            [("public", "stewardship_backup_upload", "INSERT")],
            [],
            False,
        ),
        (
            {},
            [],
            [("public", "stewardship_backup_run", "completed_at", "INSERT")],
            False,
        ),
        # The declared column grant passes with nothing tolerated.
        ({}, [], [("public", "stewardship_backup_run", "started_at", "INSERT")], True),
        # Tolerance is for its own tables and privileges only.
        (
            {"stewardship_backup_run": {"INSERT"}},
            [("public", "stewardship_backup_run", "UPDATE")],
            [],
            False,
        ),
        (
            {"stewardship_backup_run": {"INSERT"}},
            [("public", "stewardship_backup_request", "INSERT")],
            [],
            False,
        ),
    ],
)
def test_reader_admission_tolerates_only_the_pending_table_revokes(
    tolerated, privileges, columns, accepted
):
    """The backup login's two old INSERTs pass only while 0195 is pending (#235)."""
    cursor = Cursor([(True,)])
    sweeps = iter([privileges, columns])
    cursor.fetchall = lambda: next(sweeps)
    login = "pk_stewardship_backup_worker"
    admit = provisioning._admit_reader
    if accepted:
        admit(cursor, login, CONTRACT_TABLES, CONTRACT_COLUMNS, tolerated)
    else:
        with pytest.raises(ConfigError):
            admit(cursor, login, CONTRACT_TABLES, CONTRACT_COLUMNS, tolerated)


@pytest.mark.parametrize("installed", ["current", "older", "missing"])
def test_grants_wait_for_the_operational_log_writer_guard(installed):
    """Timeout-only log writers get INSERT only once this release's guard exists."""
    row = {
        "current": (provisioning._writer_guard_digest(),),
        "older": ("0" * 32,),
        "missing": None,
    }[installed]
    cursor = Cursor([row])
    if installed == "current":
        provisioning._admit_writer_guard(cursor)
    else:
        with pytest.raises(ConfigError, match="writer guard"):
            provisioning._admit_writer_guard(cursor)
    assert "stewardship_operational_log_writer_v1" in cursor.statements[0]


@pytest.mark.parametrize(
    "membership, privileges, columns, accepted",
    [
        ((True,), [], [], True),
        ((False,), [], [], False),
        ((True,), [("public", "stewardship_backup_run", "INSERT")], [], True),
        ((True,), [("public", "stewardship_campaign", "INSERT")], [], False),
        ((True,), [("public", "stewardship_backup_run", "UPDATE")], [], False),
        ((True,), [("other", "stewardship_backup_run", "INSERT")], [], False),
        # A column-level write beyond the registry is refused the same way.
        ((True,), [], [("public", "stewardship_campaign", "name", "UPDATE")], False),
        ((True,), [], [("public", "stewardship_backup_run", "id", "INSERT")], True),
        # Its column grants admit exactly those column writes (request mode).
        (
            (True,),
            [],
            [("public", "stewardship_backup_request", "state", "UPDATE")],
            True,
        ),
        (
            (True,),
            [],
            [("public", "stewardship_backup_request", "actor_id", "UPDATE")],
            False,
        ),
        (
            (True,),
            [],
            [("public", "stewardship_backup_request", "state", "INSERT")],
            False,
        ),
    ],
)
def test_reader_admission_requires_membership_and_only_its_writes(
    membership, privileges, columns, accepted
):
    """The read-all member may hold no write beyond its own record."""
    cursor = Cursor([membership])
    sweeps = iter([privileges, columns])
    cursor.fetchall = lambda: next(sweeps)
    tables = {"stewardship_backup_run": {"SELECT", "INSERT"}}
    granted = {"stewardship_backup_request": {"UPDATE": {"state", "held_at"}}}
    login = "pk_stewardship_backup_worker"
    if accepted:
        provisioning._admit_reader(cursor, login, tables, granted)
    else:
        with pytest.raises(ConfigError):
            provisioning._admit_reader(cursor, login, tables, granted)


def test_operator_connection_uses_separate_password_argument(tmp_path, monkeypatch):
    """Never interpolate a credential into a connection URL or SQL statement."""
    configuration = configuration_at(tmp_path)
    captured = []
    monkeypatch.setattr(
        provisioning.psycopg, "connect", lambda **kwargs: captured.append(kwargs)
    )
    provisioning._connection(configuration, "operator", b"private-password")
    assert captured[0]["password"] == "private-password"
    assert captured[0]["dbname"] == configuration.postgres.name
    for operation in (provisioning.provision_roles, provisioning.provision_grants):
        with pytest.raises(ConfigError, match="UUID"):
            operation(configuration, "invalid")
    configuration = replace(configuration, service_role=ServiceRole.MIGRATION)
    # Django plus the timeout log (#2333).
    assert provisioning.role_limit(configuration, ServiceRole.MIGRATION) == 2


@pytest.mark.parametrize(
    "rows",
    [
        [[("public", "table", "SELECT")], []],
        [[("public", "table", "UPDATE")], []],
        [[], [("public", "metadata", "private", "SELECT")]],
        [[], [("public", "metadata", "id", "SELECT")]],
    ],
)
def test_grant_provisioning_refuses_excess_table_and_column_authority(rows):
    """A narrowed registry cannot leave old broad grants silently accepted."""
    cursor = Cursor()
    results = iter(rows)
    cursor.fetchall = lambda: next(results)
    if rows in (
        [[("public", "table", "SELECT")], []],
        [[], [("public", "metadata", "id", "SELECT")]],
    ):
        provisioning._admit_existing_grants(
            cursor, "web", {"table": {"SELECT"}}, {"metadata": {"SELECT": {"id"}}}
        )
    else:
        with pytest.raises(ConfigError, match="exceed"):
            provisioning._admit_existing_grants(
                cursor, "web", {"table": {"SELECT"}}, {"metadata": {"SELECT": {"id"}}}
            )


@pytest.mark.parametrize(
    ("role", "held"),
    [
        # What an installed v1.35.0 site's login already holds on the table.
        (ServiceRole.WORKER, ("SELECT", "INSERT")),
        (ServiceRole.SCHEDULER, ()),
        (ServiceRole.MAIL_DISPATCH, ()),
        # And after this release's database-grants step, run again.
        (ServiceRole.SCHEDULER, ("SELECT",)),
        (ServiceRole.MAIL_DISPATCH, ("SELECT",)),
    ],
)
def test_grant_provisioning_admits_an_installed_sites_schedule_selection(role, held):
    """The upgrade's database-grants step admits what each login that plans
    already holds on the schedule selections (#2563): the worker's INSERT
    (setup completion) stays declared beside its SELECT."""
    tables, columns = runtime_grants(role)
    table = "stewardship_schedule_selection"
    cursor = Cursor()
    # has_column_privilege also reports a whole-table privilege per column.
    results = iter(
        [
            [("public", table, privilege) for privilege in held],
            [
                ("public", table, column, privilege)
                for column in ("id", "version")
                for privilege in held
            ],
        ]
    )
    cursor.fetchall = lambda: next(results)
    provisioning._admit_existing_grants(cursor, login_name(role), tables, columns)
    assert next(results, None) is None


SET = "20261020T020000Z"
MARKER = "pk-restore:" + SET + ":" + "ab" * 32


def restore_rows(
    configuration, comment, table=True, later=False, configured=True, released=False
):
    """The fake cursor's answers for ``_admit_operator(after_restore=SET)``."""
    rows = [
        ("pk_stewardship_operator", "pk_stewardship_operator", True, "stewardship"),
        ("matching",),
        (comment,),
        (table,),
    ]
    if table:
        rows.append((later, released))
    rows.append(("stewardship_system_configuration" if configured else None,))
    if configured:
        rows.append((True,))
    return rows


def test_after_restore_admits_the_loaded_set_without_a_recent_backup(
    tmp_path, monkeypatch, caplog
):
    """The set's load evidence replaces the 24-hour rule, and is logged.

    No recent-backup query runs, and one WARNING names the category.
    """
    from parishkit.stewardship import backup

    configuration = configuration_at(tmp_path)
    monkeypatch.setattr(
        backup,
        "require_recent_backup",
        lambda cursor: pytest.fail("the recent-backup rule must not run"),
    )
    cursor = Cursor(restore_rows(configuration, MARKER))
    with caplog.at_level("WARNING"):
        provisioning._admit_operator(
            cursor, configuration, "matching", initial=False, after_restore=SET
        )
    (record,) = [r for r in caplog.records if r.levelname == "WARNING"]
    assert record.getMessage() == "startup_validated"
    assert "upgrade_backup_waived_after_restore" in repr(record.__dict__)
    queries = "\n".join(cursor.statements)
    assert "obj_description('public'::regnamespace,'pg_namespace')" in queries
    assert "started_at>=%s" in queries
    assert "action='restore_release' AND backup_at=%s" in queries
    assert "completed_at" not in queries


@pytest.mark.parametrize(
    "case",
    [
        "another set",
        "no marker",
        "another digest form",
        "a later backup",
        "a released review",
        "no run table",
        "not a set name",
        "not a real time",
    ],
)
def test_after_restore_refuses_every_other_state(tmp_path, monkeypatch, case):
    """Only the exact marker, no later run row and no released review.

    It never weakens anything else.
    """
    from parishkit.stewardship import backup

    configuration = configuration_at(tmp_path)
    monkeypatch.setattr(
        backup, "require_recent_backup", lambda cursor: pytest.fail("not reached")
    )
    name, comment, table, later, released = SET, MARKER, True, False, False
    if case == "another set":
        comment = "pk-restore:20261019T020000Z:" + "ab" * 32
    elif case == "no marker":
        comment = ""
    elif case == "another digest form":
        comment = "pk-restore:" + SET + ":" + "AB" * 32
    elif case == "a later backup":
        later = True
    elif case == "a released review":
        released = True
    elif case == "no run table":
        table = False
    elif case == "not a set name":
        name = "2026-10-20T02:00:00Z"
    else:
        name = "20261340T020000Z"
    cursor = Cursor(
        restore_rows(
            configuration, comment, table=table, later=later, released=released
        )
    )
    with pytest.raises(ConfigError, match="--after-restore"):
        provisioning._admit_operator(
            cursor, configuration, "matching", initial=False, after_restore=name
        )
    assert not any("GRANT" in statement for statement in cursor.statements)


def test_a_set_name_with_non_ascii_digits_is_not_a_set_name():
    """Arabic-Indic digits match \\d and strptime, but not a set's name."""
    from parishkit.stewardship.backup import SET_NAME

    name = "".join(chr(0x0660 + int(c)) if c.isdigit() else c for c in SET)
    assert SET_NAME.fullmatch(SET)
    assert SET_NAME.fullmatch(name) is None
    with pytest.raises(ConfigError, match="must be a backup set's name"):
        provisioning.require_restore_loaded(Cursor([]), name)


def test_without_after_restore_a_restored_database_still_needs_a_recent_backup(
    tmp_path,
):
    """Ordinary grants never read the restore marker and keep the 24-hour rule."""
    configuration = configuration_at(tmp_path)
    rows = [
        ("pk_stewardship_operator", "pk_stewardship_operator", True, "stewardship"),
        ("matching",),
        ("stewardship_system_configuration",),
        (True,),
        ("stewardship_backup_run",),
        (False,),
    ]
    cursor = Cursor(rows)
    with pytest.raises(ConfigError, match="a backup recorded within 24 hours"):
        provisioning._admit_operator(cursor, configuration, "matching", initial=False)
    assert not any("pg_namespace')" in statement for statement in cursor.statements)


def test_grants_pass_after_restore_through_and_report_it(tmp_path, monkeypatch):
    """The command's result names the set it was admitted for."""
    seen = {}
    configuration = configuration_at(tmp_path)
    cursor = Cursor()
    cursor.fetchall = lambda: []
    monkeypatch.setattr(provisioning, "_password", lambda path: b"private-password")
    monkeypatch.setattr(
        provisioning,
        "_admit_operator",
        lambda *args, **kwargs: seen.update(kwargs),
    )
    monkeypatch.setattr(provisioning, "_check_role", lambda *args, **kwargs: True)
    monkeypatch.setattr(provisioning, "_connection", lambda *args: Database(cursor))
    for name in ("_admit_existing_grants", "_admit_reader", "_admit_writer_guard"):
        monkeypatch.setattr(provisioning, name, lambda *args: None)
    monkeypatch.setattr(provisioning, "ensure_inspect_login", lambda *args: None)
    monkeypatch.setattr(provisioning, "grant_inspect", lambda *args: None)
    monkeypatch.setattr(provisioning, "_ensure_uploader", lambda *args: None)
    monkeypatch.setattr(provisioning, "reconcile_limits", lambda *args: 0)
    assert provisioning.provision_grants(configuration, uuid4(), after_restore=SET) == {
        "database_grants_provisioned": True,
        "after_restore": SET,
    }
    assert seen == {"initial": False, "after_restore": SET}
    assert provisioning.provision_grants(configuration, uuid4()) == {
        "database_grants_provisioned": True
    }
    assert seen == {"initial": False, "after_restore": None}


class CapacityCursor(Cursor):
    """Answers the capacity check's two reads: the server, then the logins."""

    def __init__(self, server, logins):
        super().__init__([server])
        self.logins = logins

    def fetchall(self):
        return list(self.logins)


def own_logins(configuration):
    """This deployment's logins at this release's limits, as pg_roles lists them."""
    return list(provisioning.expected_limits(configuration).items())


@pytest.mark.parametrize(
    "server,extra,error",
    [
        # #2333's defaults: 92 of 97 ordinary slots, 100 with the operator's 8.
        ((100, 3), [], None),
        ((100, 3), [("pk_foreign", 0)], None),
        ((100, 3), [("pk_foreign", 1)], "connection_budget_exceeded"),
        ((99, 3), [], "connection_budget_exceeded"),
        ((100, 9), [], "connection_budget_exceeded"),
        ((200, 3), [("pk_foreign", -1)], "unlimited_login"),
    ],
)
def test_cluster_capacity_counts_every_login_against_the_server(
    tmp_path, server, extra, error
):
    """The limits must fit the live server's slots, foreign logins included."""
    configuration = configuration_at(tmp_path)
    cursor = CapacityCursor(server, own_logins(configuration) + extra)
    if error is None:
        provisioning.require_cluster_capacity(cursor, configuration)
    else:
        with pytest.raises(ConfigError, match=rf"\({error}\)"):
            provisioning.require_cluster_capacity(cursor, configuration)
    assert "max_connections" in cursor.statements[0]
    assert "NOT rolsuper" in cursor.statements[1]


def test_the_budget_refusal_names_its_numbers(tmp_path):
    """The operator can size the fix from the message alone (#2333)."""
    configuration = configuration_at(tmp_path)
    cursor = CapacityCursor((99, 3), own_logins(configuration))
    with pytest.raises(ConfigError) as refused:
        provisioning.require_cluster_capacity(cursor, configuration)
    assert str(refused.value) == (
        "The database logins' connection limits add up to 92, but the server's "
        "max_connections 99 leaves room for 91 beside its 3 reserved slots and "
        "the operator's 8 (connection_budget_exceeded); raise max_connections or "
        "lower a login's limit before database-grants."
    )


def test_capacity_counts_this_releases_limits_not_the_catalogs(tmp_path):
    """A login still at an earlier release's limit counts at the new one.

    database-grants is about to set it, so v1.28.0's 44 for the web login
    must not refuse a server the new limits fit.
    """
    configuration = configuration_at(tmp_path)
    logins = dict(own_logins(configuration))
    logins[login_name(ServiceRole.WEB)] = 44
    logins["pk_stewardship_migration"] = 8
    cursor = CapacityCursor((100, 3), logins.items())
    provisioning.require_cluster_capacity(cursor, configuration)


def test_reconcile_alters_only_mismatched_limits(tmp_path, monkeypatch):
    """One ALTER per login whose limit differs, after checking its other attributes."""
    configuration = configuration_at(tmp_path)
    checked = []
    monkeypatch.setattr(provisioning, "require_cluster_capacity", lambda *args: None)
    monkeypatch.setattr(
        provisioning,
        "_check_role",
        lambda cursor, login, marker, limit, **kwargs: checked.append(
            (login, limit, kwargs)
        ),
    )
    current = {
        login: (44 if login == login_name(ServiceRole.WEB) else limit)
        for login, limit in provisioning.expected_limits(configuration).items()
    }
    current[login_name(ServiceRole.BACKUP_UPLOADER)] = None  # Not created yet.
    rows = [
        None if current[login] is None else (current[login],)
        for _, login, _, _ in database_identities()
    ]
    cursor = Cursor(rows)
    assert provisioning.reconcile_limits(cursor, configuration, "marker") == 1
    web = login_name(ServiceRole.WEB)
    assert checked == [(web, 44, {"reader": False, "exempt": frozenset()})]
    assert [s for s in cursor.statements if s.startswith("ALTER")] == [
        f'ALTER ROLE "{web}" CONNECTION LIMIT 32'
    ]


def test_limits_only_grants_nothing(tmp_path, monkeypatch):
    """--limits-only stops after the limits: no guard, uploader or grant."""
    configuration = configuration_at(tmp_path)
    cursor = Cursor()
    monkeypatch.setattr(provisioning, "_password", lambda path: b"private-password")
    monkeypatch.setattr(provisioning, "_admit_operator", lambda *args, **kwargs: None)
    monkeypatch.setattr(provisioning, "_connection", lambda *args: Database(cursor))
    monkeypatch.setattr(provisioning, "reconcile_limits", lambda *args: 3)
    for name in ("_admit_writer_guard", "_ensure_uploader", "ensure_inspect_login"):
        monkeypatch.setattr(provisioning, name, Mock(side_effect=AssertionError))
    assert provisioning.provision_grants(configuration, uuid4(), limits_only=True) == {
        "connection_limits_changed": 3
    }
    assert cursor.statements == []
