"""Install exact application fixture grants with fewer SQL setup round trips."""

from collections import defaultdict
from contextlib import contextmanager

from django.db import connection, transaction
from django.db.backends.signals import connection_created
from psycopg import sql

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.runtime_grants import runtime_functions, runtime_grants


def grant_runtime(cursor, role_name, tables, columns, functions=()):
    """Group identical table grants, never merge or widen column privileges.

    ``functions`` are the definer routine signatures from runtime_functions()
    that the login may EXECUTE, as database-grants provisions them.

    Call only as the disposable schema owner, before switching session identity.
    Each caller still creates and destroys its own role, runs real admission and
    owns reconnection handling. A short transaction installs the complete grant
    set before another connection can use it; no application work runs inside.
    Every statement is sent in one message (#3367): the web's login needs about
    a hundred, and the largest modules make several logins in every test.
    """
    role = sql.Identifier(role_name)
    groups = defaultdict(list)
    for table, privileges in tables.items():
        groups[tuple(sorted(privileges))].append(table)
    statements = [sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role)]
    for privileges, names in sorted(groups.items()):
        statements.append(
            sql.SQL("GRANT {} ON {} TO {}").format(
                sql.SQL(", ").join(sql.SQL(value) for value in privileges),
                sql.SQL(", ").join(
                    sql.Identifier("public", name) for name in sorted(names)
                ),
                role,
            )
        )
    for table, privileges in sorted(columns.items()):
        clauses = [
            sql.SQL("{} ({})").format(
                sql.SQL(privilege),
                sql.SQL(", ").join(sql.Identifier(name) for name in sorted(names)),
            )
            for privilege, names in sorted(privileges.items())
        ]
        statements.append(
            sql.SQL("GRANT {} ON {} TO {}").format(
                sql.SQL(", ").join(clauses), sql.Identifier("public", table), role
            )
        )
    for function in sorted(functions):
        statements.append(
            sql.SQL("GRANT EXECUTE ON FUNCTION public.{} TO {}").format(
                sql.SQL(function), role
            )
        )
    with transaction.atomic(using=cursor.db.alias):
        cursor.execute(sql.SQL(";\n").join(statements))


@contextmanager
def schema_owner():
    """Run fixture writes as the test's owner, then return to the login.

    Fixtures that seed rows a service login may not write (an operational log
    entry outside that login's allow-list, #389 L2) drop the session's
    restricted identity only around the seed, so the code under test still
    runs as the real login.
    """
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute("SELECT current_user")
        (login,) = cursor.fetchone()
        restricted = login.startswith("pk_stewardship_")
        if restricted:
            cursor.execute("RESET SESSION AUTHORIZATION")
    try:
        yield
    finally:
        if restricted:
            with connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL("SET SESSION AUTHORIZATION {}").format(
                        sql.Identifier(login)
                    )
                )


def seed_user(**fields):
    """Create one PortalUser fixture as the schema owner.

    The PortalUser insert guard (#389, migration 0030) admits only the web
    login's sign-in shape: an enabled, version-1 row verified inside the
    inserting transaction. Fixtures model other states (disabled users,
    identities that never signed in) and some run inside a web-login block,
    so they are seeded as the owner, with the database's own clock.
    """
    from parishkit.stewardship.accounts.policy_models import PortalUser
    from parishkit.stewardship.accounts.sessions import database_now

    with schema_owner(), transaction.atomic():
        return PortalUser.objects.create(**({"verified_at": database_now()} | fields))


@contextmanager
def web_login():
    """Create a disposable exact login, never impersonate through inherited roles."""
    role = "pk_stewardship_web"
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", [role])
        assert cursor.fetchone() is None
        cursor.execute(f'CREATE ROLE "{role}" LOGIN NOINHERIT')
    try:
        with connection.cursor() as cursor:
            tables, columns = runtime_grants(ServiceRole.WEB)
            grant_runtime(
                cursor, role, tables, columns, runtime_functions(ServiceRole.WEB)
            )
            cursor.execute(f'SET SESSION AUTHORIZATION "{role}"')
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute(f'DROP OWNED BY "{role}"')
            cursor.execute(f'DROP ROLE "{role}"')


@contextmanager
def target_login(target="parishsoft", *, reconnect=False):
    """Use the exact provisioned target grants, not a broad test-table bypass."""
    assert target in {"parishsoft", "slack", "google_workspace"}
    role = "pk_stewardship_credential_" + target
    with connection.cursor() as cursor:
        cursor.execute(f'CREATE ROLE "{role}" LOGIN NOINHERIT')

    def restrict_connection(sender, connection, **kwargs):
        """Reconnects after private IO retain the same restricted fixture identity."""
        with connection.cursor() as cursor:
            cursor.execute(f'SET SESSION AUTHORIZATION "{role}"')

    try:
        tables, columns = runtime_grants(
            ServiceRole.CREDENTIAL_INSTALLER, target=target
        )
        with connection.cursor() as cursor:
            grant_runtime(
                cursor,
                role,
                tables,
                columns,
                runtime_functions(ServiceRole.CREDENTIAL_INSTALLER, target=target),
            )
            cursor.execute(f'SET SESSION AUTHORIZATION "{role}"')
        if reconnect:
            connection_created.connect(restrict_connection, weak=False)
        yield
    finally:
        connection_created.disconnect(restrict_connection)
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute(f'DROP OWNED BY "{role}"')
            cursor.execute(f'DROP ROLE "{role}"')
