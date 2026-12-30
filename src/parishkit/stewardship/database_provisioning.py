"""Explicit operator-only initial SQL provisioning, never online authority repair.

The dedicated profile receives individual database password files but no provider
credentials, keyrings, YAML write target, application data or Docker socket.
Database/cluster identity is bound before mutations. Existing unrelated roles
and populated application databases are refused rather than adopted or reset.
"""

import hashlib
import logging
import re
from pathlib import Path
from uuid import UUID

import psycopg
from psycopg import sql

from parishkit.config import ConfigError

from .accounts.key_files import read_private
from .deployment import ServiceRole
from .inspect_login import (
    INSPECT_CONNECTIONS,
    INSPECT_LOGIN,
    ensure_inspect_login,
    grant_inspect,
)
from .runtime_identities import database_identities
from .runtime_paths import RuntimeLayout


def _password(path):
    """Keep raw credentials solely in memory and individual private files."""
    value = read_private(path).removesuffix(b"\n")
    if not value or any(byte <= 32 or byte >= 127 for byte in value):
        raise ConfigError("A database provisioning password file is invalid.")
    return value


def role_limit(configuration, role):
    """Bound each role so background/stream work cannot spend interactive reserves.

    The limits themselves are ``RuntimeBudget.login_limit``, so the budget's
    own total adds up exactly what provisioning sets (#2333).
    """
    return configuration.runtime_budget.login_limit(role)


# The stable codes in the two connection-capacity refusals (#2333). Operator
# commands print a ConfigError's reviewed sentence whole, code included.
CONNECTION_BUDGET_EXCEEDED = "connection_budget_exceeded"
UNLIMITED_LOGIN = "unlimited_login"
# The refusal sentences, shared with the upgrade check's SQL
# (``upgrade_check.capacity_cause``), so the scripted upgrade can refuse
# the same cause in its step 1, before anything stops.
UNLIMITED_REFUSAL = (
    "A database login other than the operator has no connection limit "
    f"({UNLIMITED_LOGIN}); give it one before database-grants."
)
BUDGET_REFUSAL = (
    "The database logins' connection limits add up to {total}, but the "
    "server's max_connections {maximum} leaves room for {room} beside its "
    "{reserved} reserved slots and the operator's {operator} "
    f"({CONNECTION_BUDGET_EXCEEDED}); raise max_connections or lower a "
    "login's limit before database-grants."
)


def expected_limits(configuration):
    """Every foundation login's connection limit for this release, by login name."""
    limits = {
        login: role_limit(configuration, role)
        for _, login, role, _ in database_identities()
    }
    limits[INSPECT_LOGIN] = INSPECT_CONNECTIONS
    return limits


def require_cluster_capacity(cursor, configuration):
    """Refuse connection limits the live server cannot honour, before any change.

    Every non-superuser login in the cluster counts (#2333): this
    deployment's logins at the limits this release sets, whatever the
    catalog holds now, and any other login at its own limit. A
    non-superuser login without a limit (-1) could take every ordinary slot,
    so one is refused outright. The sum must fit outside the
    superuser-reserved slots, and the operator's ``operator_connections``
    must fit on top of it (``RuntimeBudget``), so a service at its limit can
    always connect and the operator can still connect in an incident.
    """
    budget = configuration.runtime_budget
    expected = expected_limits(configuration)
    cursor.execute(
        "SELECT current_setting('max_connections')::int, "
        "current_setting('superuser_reserved_connections')::int + "
        "current_setting('reserved_connections')::int"
    )
    maximum, reserved = cursor.fetchone()
    cursor.execute(
        "SELECT rolname,rolconnlimit FROM pg_roles WHERE rolcanlogin AND NOT rolsuper"
    )
    limits = dict(cursor.fetchall())
    if any(limit < 0 for limit in limits.values()):
        raise ConfigError(UNLIMITED_REFUSAL)
    total = sum(expected.values()) + sum(
        limit for name, limit in limits.items() if name not in expected
    )
    operator = budget.operator_connections
    room = min(maximum - reserved, maximum - operator)
    if total > room:
        # Only non-sensitive integers, so the operator can size the fix.
        raise ConfigError(
            BUDGET_REFUSAL.format(
                total=total,
                maximum=maximum,
                room=room,
                reserved=reserved,
                operator=operator,
            )
        )


def reconcile_limits(cursor, configuration, marker):
    """Set each existing foundation login's connection limit to this release's.

    The one change database-grants makes to an existing login (#2333): a
    login whose every other attribute matches provisioning (``_check_role``
    at its current limit, so any other difference is still refused, never
    repaired) gets ``ALTER ROLE ... CONNECTION LIMIT``. A missing login is
    left to the caller: the uploader's creation, or the grants loop's
    refusal. Lowering a limit ends no open session; a service started
    later checks the new limit (``runtime_database.require_role_capacity``).
    The inspection login's limit is fixed, so ``ensure_inspect_login``
    checks it. Returns the number of logins changed.
    """
    require_cluster_capacity(cursor, configuration)
    changed = 0
    for _, login, role, _ in database_identities():
        limit = role_limit(configuration, role)
        cursor.execute("SELECT rolconnlimit FROM pg_roles WHERE rolname=%s", [login])
        row = cursor.fetchone()
        if row is None or row[0] == limit:
            continue
        _check_role(
            cursor,
            login,
            marker,
            row[0],
            reader=role is ServiceRole.BACKUP_WORKER,
            exempt=migration_exemption(role),
        )
        cursor.execute(
            sql.SQL("ALTER ROLE {} CONNECTION LIMIT {}").format(
                sql.Identifier(login), sql.Literal(limit)
            )
        )
        changed += 1
    return changed


def _admit_operator(cursor, configuration, marker, *, initial, after_restore=None):
    """A role name alone cannot authorize takeover of a database or cluster roles.

    On a configured database a change needs a backup recorded within the
    window (``backup.require_recent_backup``). ``after_restore`` (a set
    name, ``database-grants --after-restore``) replaces that one rule, and
    only when the database is that set freshly loaded by ``pk-restore``
    (``require_restore_loaded``); the evidence is checked whether or not the
    database is configured, so the option is refused in any other state.
    """
    cursor.execute(
        "SELECT current_user,session_user,rolsuper,current_database() "
        "FROM pg_roles WHERE rolname=current_user"
    )
    if cursor.fetchone() != (
        "pk_stewardship_operator",
        "pk_stewardship_operator",
        True,
        configuration.postgres.name,
    ):
        raise ConfigError("Database provisioning requires its operator login.")
    cursor.execute(
        "SELECT shobj_description(oid,'pg_database') FROM pg_database "
        "WHERE datname=current_database()"
    )
    existing = cursor.fetchone()[0]
    if existing != marker and not (initial and existing is None):
        raise ConfigError("Database belongs to another provisioning identity.")
    if existing is None:
        cursor.execute(
            "SELECT EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n "
            "ON n.oid=c.relnamespace WHERE n.nspname !~ '^pg_' "
            "AND n.nspname<>'information_schema')"
        )
        if cursor.fetchone()[0]:
            raise ConfigError("Only an empty database may receive initial ownership.")
    if after_restore is not None:
        require_restore_loaded(cursor, after_restore)
    cursor.execute("SELECT to_regclass('public.stewardship_system_configuration')")
    if cursor.fetchone()[0] is not None:
        cursor.execute(
            "SELECT EXISTS(SELECT 1 FROM public.stewardship_system_configuration)"
        )
        if cursor.fetchone()[0]:
            from .backup import require_recent_backup

            if after_restore is None:
                # A configured deployment changes only behind a recent
                # verified backup: the v1 reduction of the deferred upgrade
                # admission.
                require_recent_backup(cursor)
            else:
                # The restored set is the backup: logged, since this is the
                # one path past the rule (operations, "Restore admission").
                from .observability import Event, FailureKind, emit

                emit(
                    Event.STARTUP_VALIDATED,
                    level=logging.WARNING,
                    failure_kind=FailureKind.BACKUP_WAIVED_AFTER_RESTORE,
                )


def require_restore_loaded(cursor, set_name):
    """Refuse unless the database is ``set_name`` as ``pk-restore`` just loaded it.

    The evidence ``pk-restore``'s own ``set_loaded`` trusts: the public
    schema's comment is exactly ``pk-restore:SET:<manifest SHA-256>``, which
    step 6's load writes last in its transaction, and no backup run row
    started at or after the set's start (a fresh load holds none, while the
    comment alone survives into later backups and restores). On top of that,
    the restore review of that set must not have been released: a
    ``restore_release`` runtime transition with that ``backup_at`` means the
    site was reopened and has taken live writes since, which a failing
    backup schedule would otherwise leave waived for good. The review's
    own records are the evidence (``restore-begin`` writes the
    ``restore_begin`` row with the set's time, and releasing writes
    ``restore_release`` with the same time), so a ``pk-restore --from 7``
    while the review is still open keeps working. ``set_name`` must be a
    set's name, ``YYYYMMDDTHHMMSSZ``, naming a real UTC time. A missing run
    or transition table refuses too, whether or not the database is
    configured: every set has both.
    """
    from datetime import UTC, datetime

    from .backup import SET_NAME

    try:
        if type(set_name) is not str or SET_NAME.fullmatch(set_name) is None:
            raise ValueError
        start = datetime.strptime(set_name, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
    except ValueError:
        raise ConfigError("--after-restore must be a backup set's name.") from None
    cursor.execute(
        "SELECT coalesce(obj_description('public'::regnamespace,'pg_namespace'),'')"
    )
    marker = re.compile("pk-restore:" + re.escape(set_name) + ":[0-9a-f]{64}")
    if marker.fullmatch(cursor.fetchone()[0]) is None:
        raise ConfigError(
            "--after-restore needs the database pk-restore just loaded from that set."
        )
    cursor.execute(
        "SELECT to_regclass('public.stewardship_backup_run') IS NOT NULL "
        "AND to_regclass('public.stewardship_runtime_transition') IS NOT NULL"
    )
    if not cursor.fetchone()[0]:
        raise ConfigError("--after-restore needs the restored set's backup records.")
    cursor.execute(
        "SELECT EXISTS(SELECT 1 FROM public.stewardship_backup_run "
        "WHERE started_at>=%s),"
        "EXISTS(SELECT 1 FROM public.stewardship_runtime_transition "
        "WHERE action='restore_release' AND backup_at=%s)",
        [start, start],
    )
    later, released = cursor.fetchone()
    if later:
        raise ConfigError(
            "--after-restore is refused: a backup ran on this database after the "
            "restore."
        )
    if released:
        raise ConfigError(
            "--after-restore is refused: the restore review of that set was "
            "released, so the site has run since."
        )


def _admit_reader(cursor, login, tables, columns, tolerated=None):
    """The backup login reads everything by membership and writes only its rows.

    `pg_read_all_data` makes every table readable, so the ordinary grant
    comparison cannot apply; instead the membership must be present and no
    privilege other than SELECT may exist beyond the registry: its table
    grants, or for a column write, its column grants (the request columns
    request mode settles, ADM-13 PR 3, and its run row's columns, #235).
    ``tolerated`` (table -> privileges) adds the table grants a pending
    closure migration revokes (``runtime_grants.pending_table_revokes``):
    each is admitted as a table grant, and so for each of its columns.
    """
    tables = _with_tolerated_tables(tables, tolerated)
    cursor.execute("SELECT pg_has_role(%s,'pg_read_all_data','MEMBER')", [login])
    if cursor.fetchone() != (True,):
        raise ConfigError("The backup login lacks its read-all membership.")
    cursor.execute(
        "SELECT n.nspname,c.relname,p FROM pg_class c "
        "JOIN pg_namespace n ON n.oid=c.relnamespace "
        "CROSS JOIN unnest(ARRAY['INSERT','UPDATE','DELETE',"
        "'TRUNCATE','REFERENCES','TRIGGER']) p "
        "WHERE n.nspname !~ '^pg_' AND n.nspname<>'information_schema' "
        "AND c.relkind IN('r','p','v','m','f') "
        "AND has_table_privilege(%s,c.oid,p)",
        [login],
    )
    for schema, table, privilege in cursor.fetchall():
        if schema != "public" or privilege not in tables.get(table, set()):
            raise ConfigError("Existing SQL grants exceed initial provisioning intent.")
    # Column-level writes beyond the table or column grants are refused the
    # same way; column reads come with the membership and need no listing.
    cursor.execute(
        "SELECT n.nspname,c.relname,a.attname,p FROM pg_class c "
        "JOIN pg_namespace n ON n.oid=c.relnamespace "
        "JOIN pg_attribute a ON a.attrelid=c.oid "
        "CROSS JOIN unnest(ARRAY['INSERT','UPDATE','REFERENCES']) p "
        "WHERE n.nspname !~ '^pg_' AND n.nspname<>'information_schema' "
        "AND c.relkind IN('r','p','v','m','f') AND a.attnum>0 AND NOT a.attisdropped "
        "AND has_column_privilege(%s,c.oid,a.attnum,p)",
        [login],
    )
    for schema, table, column, privilege in cursor.fetchall():
        if schema != "public" or (
            privilege not in tables.get(table, set())
            and column not in columns.get(table, {}).get(privilege, set())
        ):
            raise ConfigError("Existing SQL grants exceed initial provisioning intent.")


# The backup login's only membership, as pg_auth_members reports it.
READER_MEMBERSHIP = "pg_read_all_data:true:false"

# Authority a runtime login could gain or lend outside its declared grants,
# after cluster drift (#389 L7): each a boolean over the login's ``pg_roles``
# row ``r``, true when the drift is present, keyed by what a refusal names.
# Provisioning creates each login as the superuser operator, so it is never a
# role's member (PostgreSQL 16 gives a CREATEROLE creator one) and owns
# nothing. Every login's own admission refuses these
# (``credential_database._identity``, ``backup_commands``), and the upgrade
# check refuses them too, so an upgrade stops before its services would.
# Provisioning (``_check_role``) and migrate's identity query refuse them
# through ``isolation_drift``, so the migration login, which has no runtime
# admission of its own, is checked before it runs a migration.
# The migration login owns the schema, so only the ownership check
# (``OWNERSHIP``) is waived for it; a member of the schema owner would hold
# every table, policy and guard, so reverse membership still applies.
# - Reverse membership: another role that is a member of the login inherits
#   or can SET ROLE to its grants.
# - Ownership: an owner holds every privilege on what it owns and can grant
#   it. pg_shdepend's owner rows cover every kind of object (functions,
#   types, schemas, sequences, servers, default privileges, databases),
#   not only the relations the grant check sees. There is deliberately no
#   dbid filter: login names are cluster-wide, so ownership in another
#   database of the cluster, or of a shared object (dbid 0), is drift too.
#   Do not narrow it to current_database().
# - Foreign data: USAGE on a wrapper or server lets the login reach outside
#   the database. Wrappers and servers belong to one database, and a login
#   may connect only to this one, so this database is the one to check.
# - Parameter privileges (PostgreSQL 15+, #845): SET or ALTER SYSTEM on a
#   superuser-only parameter. SET on session_replication_role alone would
#   let the login skip every ordinary trigger, the row guards among them,
#   without any table grant changing. pg_parameter_acl is cluster-wide and
#   readable by every login. A grant counts when it names the login, PUBLIC
#   (grantee 0) or any role the login is a member of: the backup login's
#   pg_read_all_data membership is the one a login may have, and MEMBER
#   ignores INHERIT and SET so a SET ROLE-only path counts too. The CASE
#   keeps pg_has_role off OID 0 whatever order PostgreSQL evaluates in.
#   Each row's ACL also lists the granting superuser, never a login.
OWNERSHIP = "the login owns an object"
ISOLATION_DRIFT = {
    "another role is a member of the login": (
        "EXISTS(SELECT 1 FROM pg_auth_members WHERE roleid=r.oid)"
    ),
    OWNERSHIP: (
        "EXISTS(SELECT 1 FROM pg_shdepend WHERE refclassid='pg_authid'::regclass "
        "AND refobjid=r.oid AND deptype='o')"
    ),
    "the login has foreign-data USAGE": (
        "(EXISTS(SELECT 1 FROM pg_foreign_data_wrapper w "
        "WHERE has_foreign_data_wrapper_privilege(r.oid,w.oid,'USAGE')) "
        "OR EXISTS(SELECT 1 FROM pg_foreign_server s "
        "WHERE has_server_privilege(r.oid,s.oid,'USAGE')))"
    ),
    "the login has a parameter privilege": (
        "EXISTS(SELECT 1 FROM pg_parameter_acl a, aclexplode(a.paracl) x "
        "WHERE CASE WHEN x.grantee=0 THEN true "
        "ELSE pg_has_role(r.oid,x.grantee,'MEMBER') END)"
    ),
}


def isolation_drift(exempt=frozenset()):
    """One SQL boolean over a ``pg_roles r`` row, true when any drift is present.

    It ORs every ``ISOLATION_DRIFT`` check whose name is not in ``exempt``.
    The migration login passes ``{OWNERSHIP}``; every other login none.
    """
    checks = (check for name, check in ISOLATION_DRIFT.items() if name not in exempt)
    return f"({' OR '.join(checks)})"


# A routine's signature as admission names it: ``name(argument types)``.
SIGNATURE = "p.proname||'('||oidvectortypes(p.proargtypes)||')'"
# The sequence privileges the backup login must not hold. Its
# pg_read_all_data membership gives SELECT on every sequence by design.
BACKUP_SEQUENCES = "USAGE,UPDATE"
# Those that no other login may hold.
SEQUENCES = "USAGE,SELECT,UPDATE"


def temporary_authority(role):
    """SQL boolean: the login may create temporary objects, which none may.

    ``role`` is a SQL expression, as in ``excess_authority_checks``.
    ``database-roles`` takes the right from PUBLIC and gives it to no login.
    """
    return f"has_database_privilege({role},current_database(),'TEMP')"


def functions_held(role, functions):
    """SQL count: how many of the public definer ``functions`` a login may EXECUTE.

    ``role`` and ``functions`` are SQL expressions as in
    ``excess_authority_checks``, which finds what is held beyond them. One
    definition serves admission and the upgrade check (#4345).
    """
    return (
        "(SELECT count(*) FROM pg_proc p JOIN pg_namespace n "
        "ON n.oid=p.pronamespace WHERE n.nspname='public' AND p.prosecdef "
        f"AND {SIGNATURE}=ANY({functions}) "
        f"AND has_function_privilege({role},p.oid,'EXECUTE'))"
    )


def excess_authority_checks(role, functions, sequences):
    """Authority no declared grant gives a login, each a boolean true when present.

    Keyed by what a refusal names. All three arguments are SQL expressions:
    ``role`` is the login (``current_user`` at admission, a quoted name in
    the upgrade check), ``functions`` a text array of the public definer
    signatures it may EXECUTE, ``sequences`` the sequence privileges it must
    not hold. Admission passes ``%s`` bind placeholders for the last two.
    One definition serves admission and the upgrade check, so they cannot
    disagree.
    """
    return {
        "EXECUTE on a definer routine": (
            "EXISTS(SELECT 1 FROM pg_proc p JOIN pg_namespace n "
            "ON n.oid=p.pronamespace WHERE n.nspname !~ '^pg_' "
            "AND n.nspname<>'information_schema' AND p.prosecdef "
            f"AND NOT (n.nspname='public' AND {SIGNATURE}=ANY({functions})) "
            f"AND has_function_privilege({role},p.oid,'EXECUTE'))"
        ),
        # The CASE keeps has_sequence_privilege off every non-sequence:
        # PostgreSQL may evaluate the WHERE terms in any order, and the
        # function raises on, for example, a TOAST table.
        "a sequence privilege": (
            "EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n "
            "ON n.oid=c.relnamespace WHERE n.nspname !~ '^pg_' "
            "AND n.nspname<>'information_schema' AND c.relkind='S' "
            "AND CASE WHEN c.relkind='S' "
            f"THEN has_sequence_privilege({role},c.oid,{sequences}) END)"
        ),
        "CREATE on a schema": (
            "EXISTS(SELECT 1 FROM pg_namespace n WHERE n.nspname !~ '^pg_' "
            "AND n.nspname<>'information_schema' "
            f"AND has_schema_privilege({role},n.oid,'CREATE'))"
        ),
        "CREATE on the database": (
            f"has_database_privilege({role},current_database(),'CREATE')"
        ),
    }


def _check_role(cursor, name, marker, limit, *, reader=False, exempt=frozenset()):
    """Idempotent retry never adopts, repairs or silently changes an existing role.

    No foundation login is a member of any role or bypasses row-level
    security, except the backup login, whose one membership is exactly
    pg_read_all_data with inheritance and without admin option and which
    bypasses row-level security for pg_dump; anything else is a foreign role.
    An existing role must also show no ``ISOLATION_DRIFT`` outside
    ``exempt`` (the migration login's ``OWNERSHIP``), as the upgrade check
    requires.
    """
    cursor.execute(
        "SELECT shobj_description(oid,'pg_authid'),rolsuper,rolbypassrls,rolcreatedb,"
        "rolcreaterole,rolreplication,rolinherit,rolcanlogin,rolconnlimit,"
        "(SELECT string_agg(m.rolname||':'||am.inherit_option::text||':'"
        "||am.admin_option::text,',' ORDER BY m.rolname) FROM pg_auth_members am "
        "JOIN pg_roles m ON m.oid=am.roleid WHERE am.member=r.oid),"
        f"{isolation_drift(exempt)} "
        "FROM pg_roles r WHERE rolname=%s",
        (name,),
    )
    row = cursor.fetchone()
    if row is not None and row != (
        marker,
        False,
        reader,
        False,
        False,
        False,
        False,
        True,
        limit,
        READER_MEMBERSHIP if reader else None,
        False,
    ):
        raise ConfigError("Existing database role differs from initial provisioning.")
    return row is not None


def migration_exemption(role):
    """The ``ISOLATION_DRIFT`` names waived for ``role``: ownership for migration."""
    return frozenset({OWNERSHIP}) if role is ServiceRole.MIGRATION else frozenset()


def _connection(configuration, name, password):
    """Never construct a password-bearing URL or return libpq error messages."""
    from .runtime_database import require_internal_database

    require_internal_database(configuration)
    db = configuration.postgres
    return psycopg.connect(
        host=db.host,
        port=db.port,
        dbname=db.name,
        user=name,
        password=password.decode("ascii"),
        connect_timeout=db.connect_timeout,
        sslmode="disable",
    )


def _create_login(database, cursor, configuration, marker, login, role, password):
    """Create one runtime login exactly as provisioning does, from its password.

    The SCRAM verifier is computed locally, so the plaintext never becomes
    SQL text. ``pg_dump`` runs with row security off, which PostgreSQL
    refuses for a login subject to a forced policy, so the backup login
    bypasses row-level security, and nothing else does.
    """
    identifier = sql.Identifier(login)
    verifier = database.pgconn.encrypt_password(
        password, login.encode("ascii"), b"scram-sha-256"
    ).decode("ascii")
    cursor.execute(
        sql.SQL(
            "CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER {} "
            "NOCREATEDB NOCREATEROLE NOREPLICATION "
            "CONNECTION LIMIT {} PASSWORD {}"
        ).format(
            identifier,
            sql.SQL(
                "BYPASSRLS" if role is ServiceRole.BACKUP_WORKER else "NOBYPASSRLS"
            ),
            sql.Literal(role_limit(configuration, role)),
            sql.Literal(verifier),
        )
    )
    cursor.execute(
        sql.SQL("COMMENT ON ROLE {} IS {}").format(identifier, sql.Literal(marker))
    )


def _open_login(cursor, configuration, login, role):
    """The database CONNECT, schema USAGE and search_path every login gets.

    The backup login also gets its one membership, pg_read_all_data with
    inheritance (the login is NOINHERIT, so the membership itself must carry
    it, PostgreSQL 16+).
    """
    identifier = sql.Identifier(login)
    cursor.execute(
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            sql.Identifier(configuration.postgres.name), identifier
        )
    )
    cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(identifier))
    cursor.execute(
        sql.SQL("ALTER ROLE {} SET search_path = {}").format(
            identifier,
            sql.SQL(
                "public, pg_catalog"
                if role is ServiceRole.MIGRATION
                else "pg_catalog, public"
            ),
        )
    )
    if role is ServiceRole.BACKUP_WORKER:
        cursor.execute(
            sql.SQL("GRANT pg_read_all_data TO {} WITH INHERIT TRUE").format(identifier)
        )


def _ensure_uploader(database, cursor, configuration, marker):
    """Create the off-site uploader's login when absent, else check its password.

    The first login an existing deployment gains with a password (#235): the
    expand upgrade's ``database-grants`` creates it here, before the
    per-identity loop that refuses a missing role, from the password file
    ``retarget-image`` created. An existing one is checked against the
    stored verifier (``uploader_password``), since the source rules refuse
    the uploader from this profile's network, so connecting as it cannot
    prove the password. A missing or mismatched file refuses before any
    grant. A login that differs from provisioning is refused by the loop's
    ``_check_role``, never repaired.
    """
    from .uploader_password import (
        UPLOADER_IDENTITY,
        require_matching_password,
        uploader_password,
    )

    login = next(
        entry[1] for entry in database_identities() if entry[0] == UPLOADER_IDENTITY
    )
    password = uploader_password(configuration)
    cursor.execute("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=%s)", [login])
    if cursor.fetchone()[0]:
        require_matching_password(cursor, login, password)
        return
    role = ServiceRole.BACKUP_UPLOADER
    _create_login(database, cursor, configuration, marker, login, role, password)
    _open_login(cursor, configuration, login, role)


def _require_existing_passwords(cursor, passwords):
    """Refuse unless each existing login's file could still sign it in.

    ``passwords`` maps login names to their files' passwords. Each is compared
    with the stored verifier, never by connecting as the login: the source
    rules accept only the operator from this profile's network. A connection
    would also have shown a login past its VALID UNTIL, which ``_check_role``
    does not read, so that is refused here.
    """
    from .uploader_password import require_matching_password

    for login, password in passwords.items():
        require_matching_password(cursor, login, password)
    cursor.execute(
        "SELECT count(*) FROM pg_roles WHERE rolname=ANY(%s) "
        "AND rolvaliduntil<=clock_timestamp()",
        [list(passwords)],
    )
    if cursor.fetchone()[0]:
        raise ConfigError("An existing database login is past its VALID UNTIL.")


def provision_roles(configuration, deployment_id):
    """Create all foundation roles atomically before migrations, with matching retry."""
    if not isinstance(deployment_id, UUID):
        raise ConfigError("Database provisioning requires a deployment UUID.")
    marker = "parishkit-stewardship:" + str(deployment_id)
    layout = RuntimeLayout(configuration)
    identities = database_identities()
    passwords = {
        name: _password(layout.database_password(name)) for name, _, _, _ in identities
    }
    operator = _password(configuration.postgres.password_file)
    with (
        _connection(configuration, "pk_stewardship_operator", operator) as database,
        database.cursor() as cursor,
    ):
        _admit_operator(cursor, configuration, marker, initial=True)
        require_cluster_capacity(cursor, configuration)
        # Preflight every identity before the first role/password mutation.
        existing = {
            name: _check_role(
                cursor,
                login,
                marker,
                role_limit(configuration, role),
                reader=role is ServiceRole.BACKUP_WORKER,
                exempt=migration_exemption(role),
            )
            for name, login, role, _ in identities
        }
        # Verify matching supplied passwords; never ALTER PASSWORD.
        _require_existing_passwords(
            cursor,
            {
                login: passwords[name]
                for name, login, _, _ in identities
                if existing[name]
            },
        )
        cursor.execute(
            sql.SQL("COMMENT ON DATABASE {} IS {}").format(
                sql.Identifier(configuration.postgres.name), sql.Literal(marker)
            )
        )
        cursor.execute(
            sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(
                sql.Identifier(configuration.postgres.name)
            )
        )
        cursor.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        for name, login, role, _ in identities:
            if not existing[name]:
                _create_login(
                    database,
                    cursor,
                    configuration,
                    marker,
                    login,
                    role,
                    passwords[name],
                )
            _open_login(cursor, configuration, login, role)
        # The System logs search's trigram indexes (#765, migration file
        # 0117) need pg_trgm. Creating an extension needs CREATE on the
        # database, which no service login holds (revoked above), so the
        # operator installs it here; the migration then only notices it.
        cursor.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public")
        # The SELECT-only inspection login (#2148), which has no password
        # file. It must exist before a pk-restore load, whose dump carries
        # its grants; database-grants grants it once the tables exist.
        ensure_inspect_login(cursor, marker, configuration.postgres.name)
        # Migration owns only the application schema, not the database/roles.
        cursor.execute("ALTER SCHEMA public OWNER TO pk_stewardship_migration")
    return {"database_roles_provisioned": True}


def provision_grants(
    configuration, deployment_id, *, after_restore=None, limits_only=False
):
    """Grant only the explicit foundation registry after its migrations exist.

    Every existing login's connection limit is reconciled first
    (``reconcile_limits``). ``limits_only`` (``database-grants
    --limits-only``) stops there: the upgrade runs it before the migration,
    whose login checks its own limit at startup (#2333), so it touches no
    grant and needs no migrated table.

    ``after_restore`` is ``pk-restore`` step 7's set name: it replaces the
    recent-backup rule with that set's restore-load evidence and nothing else
    (``_admit_operator``). The off-site uploader's login is created, or its
    password checked, before the per-identity loop (``_ensure_uploader``).

    On the users upgrade's base (#952), the swap and what depends on it are
    still pending, so a definer routine, a table or a column one of those
    migrations adds is not granted yet (``pending_functions``,
    ``pending_tables``, ``pending_columns``); the grants after the full
    migration add it. A column grant one of those migrations revokes is
    still held there, so it is tolerated, never granted, until then
    (``pending_revokes``), as is a table grant one of them revokes or, with
    its table, drops (``pending_table_revokes``).
    """
    from .runtime_grants import (
        pending_columns,
        pending_functions,
        pending_revokes,
        pending_table_revokes,
        pending_tables,
        runtime_functions,
        runtime_grants,
    )

    if not isinstance(deployment_id, UUID):
        raise ConfigError("Database provisioning requires a deployment UUID.")
    marker = "parishkit-stewardship:" + str(deployment_id)
    with (
        _connection(
            configuration,
            "pk_stewardship_operator",
            _password(configuration.postgres.password_file),
        ) as database,
        database.cursor() as cursor,
    ):
        _admit_operator(
            cursor, configuration, marker, initial=False, after_restore=after_restore
        )
        changed = reconcile_limits(cursor, configuration, marker)
        if limits_only:
            return {"connection_limits_changed": changed}
        _admit_writer_guard(cursor)
        _ensure_uploader(database, cursor, configuration, marker)
        cursor.execute("SELECT app,name FROM public.django_migrations")
        applied = set(cursor.fetchall())
        pending, absent = pending_functions(applied), pending_tables(applied)
        gaps = pending_columns(applied)
        for _, login, role, target in database_identities():
            if not _check_role(
                cursor,
                login,
                marker,
                role_limit(configuration, role),
                reader=role is ServiceRole.BACKUP_WORKER,
                exempt=migration_exemption(role),
            ):
                raise ConfigError("Database roles must be provisioned before grants.")
            if role is ServiceRole.MIGRATION:
                continue
            tables, columns = runtime_grants(role, target=target)
            # A table the base lacks gets its grants after the full migration.
            tables = {
                name: value for name, value in tables.items() if name not in absent
            }
            # So does a column the base lacks on a table it has; a privilege
            # left with no column is not granted at all.
            columns = {
                name: {
                    privilege: kept
                    for privilege, names in value.items()
                    if (kept := {c for c in names if (name, c) not in gaps})
                }
                for name, value in columns.items()
                if name not in absent
            }
            if role is ServiceRole.BACKUP_WORKER:
                _admit_reader(
                    cursor,
                    login,
                    tables,
                    columns,
                    pending_table_revokes(role, applied),
                )
            else:
                _admit_existing_grants(
                    cursor,
                    login,
                    tables,
                    _with_tolerated(columns, pending_revokes(role, applied)),
                    pending_table_revokes(role, applied),
                )
            for table, privileges in tables.items():
                cursor.execute(
                    sql.SQL("GRANT {} ON public.{} TO {}").format(
                        sql.SQL(", ").join(
                            sql.SQL(value) for value in sorted(privileges)
                        ),
                        sql.Identifier(table),
                        sql.Identifier(login),
                    )
                )
            for table, privileges in columns.items():
                for privilege, names in privileges.items():
                    cursor.execute(
                        sql.SQL("GRANT {} ({}) ON public.{} TO {}").format(
                            sql.SQL(privilege),
                            sql.SQL(", ").join(
                                sql.Identifier(name) for name in sorted(names)
                            ),
                            sql.Identifier(table),
                            sql.Identifier(login),
                        )
                    )
            # Signatures are fixed registry constants, never caller input.
            for function in sorted(runtime_functions(role, target=target) - pending):
                cursor.execute(
                    sql.SQL("GRANT EXECUTE ON FUNCTION public.{} TO {}").format(
                        sql.SQL(function), sql.Identifier(login)
                    )
                )
        # The inspection login (#2148): created here when an existing
        # deployment does not have it yet, then SELECT on everything but
        # credential material, decided from the catalog just migrated.
        ensure_inspect_login(cursor, marker, configuration.postgres.name)
        grant_inspect(cursor)
    result = {"database_grants_provisioned": True}
    if after_restore is not None:
        result["after_restore"] = after_restore
    return result


def _with_tolerated(columns, tolerated):
    """A copy of ``columns`` that also admits the ``tolerated`` column grants."""
    admitted = {
        table: {privilege: set(names) for privilege, names in privileges.items()}
        for table, privileges in columns.items()
    }
    for table, privileges in tolerated.items():
        for privilege, names in privileges.items():
            admitted.setdefault(table, {}).setdefault(privilege, set()).update(names)
    return admitted


def _with_tolerated_tables(tables, tolerated):
    """A copy of ``tables`` that also admits the ``tolerated`` table grants."""
    tolerated = tolerated or {}
    return {
        table: set(tables.get(table, ())) | set(tolerated.get(table, ()))
        for table in set(tables) | set(tolerated)
    }


def _writer_guard_digest():
    """The md5 of the writer guard's body as this release's schema defines it."""
    text = (Path(__file__).with_name("schema") / "functions.sql").read_text()
    body = re.search(
        r"^CREATE FUNCTION public\.stewardship_operational_log_writer_v1\(\)"
        r".*?AS \$\$(.*?)\$\$;$",
        text,
        re.S | re.M,
    )
    if body is None:
        raise ConfigError("The schema's operational log writer guard is missing.")
    return hashlib.md5(body.group(1).encode()).hexdigest()


def _admit_writer_guard(cursor):
    """Refuse grants until this release's operational log writer guard is installed.

    The mail-dispatch and backup logins may insert into the operational log
    only because stewardship_operational_log_writer_v1 limits them to timeout
    entries (#293); without it their INSERT grant could forge any event. The
    trigger must call exactly this release's function body, so an older,
    weaker guard cannot pass either.
    """
    cursor.execute(
        "SELECT md5(p.prosrc) FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid "
        "WHERE t.tgname='stewardship_operational_log_writer_v1' "
        "AND t.tgrelid='public.stewardship_operational_log'::regclass "
        "AND t.tgenabled='O' AND t.tgtype=7 "
        "AND t.tgfoid='public.stewardship_operational_log_writer_v1()'::regprocedure"
    )
    row = cursor.fetchone()
    if row is None or row[0] != _writer_guard_digest():
        raise ConfigError(
            "Install the schema's operational log writer guard before grants."
        )


def _admit_existing_grants(cursor, login, tables, columns, tolerated=None):
    """Refuse superseded grants rather than silently succeeding with excess access.

    Initial provisioning is additive, not an authority-repair command. An operator
    must investigate unexpected grants; no broad REVOKE mutates unrelated state.
    ``tolerated`` (table -> privileges) adds the table grants a pending
    closure migration removes (``runtime_grants.pending_table_revokes``).
    """
    tables = _with_tolerated_tables(tables, tolerated)
    cursor.execute(
        "SELECT n.nspname,c.relname,p FROM pg_class c "
        "JOIN pg_namespace n ON n.oid=c.relnamespace "
        "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE',"
        "'TRUNCATE','REFERENCES','TRIGGER']) p "
        "WHERE n.nspname !~ '^pg_' AND n.nspname<>'information_schema' "
        "AND c.relkind IN('r','p','v','m','f') "
        "AND has_table_privilege(%s,c.oid,p)",
        [login],
    )
    for schema, table, privilege in cursor.fetchall():
        if schema != "public" or privilege not in tables.get(table, set()):
            raise ConfigError("Existing SQL grants exceed initial provisioning intent.")
    cursor.execute(
        "SELECT n.nspname,c.relname,a.attname,p FROM pg_class c "
        "JOIN pg_namespace n ON n.oid=c.relnamespace "
        "JOIN pg_attribute a ON a.attrelid=c.oid "
        "CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p "
        "WHERE n.nspname !~ '^pg_' AND n.nspname<>'information_schema' "
        "AND c.relkind IN('r','p','v','m','f') AND a.attnum>0 AND NOT a.attisdropped "
        "AND has_column_privilege(%s,c.oid,a.attnum,p)",
        [login],
    )
    for schema, table, column, privilege in cursor.fetchall():
        if schema != "public" or (
            privilege not in tables.get(table, set())
            and column not in columns.get(table, {}).get(privilege, set())
        ):
            raise ConfigError(
                "Existing SQL column grants exceed initial provisioning intent."
            )
