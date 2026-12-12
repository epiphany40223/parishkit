"""The exact restricted database login a service's task runs as, for tests."""

from contextlib import contextmanager
from functools import partial
from uuid import uuid4

from django.db import connection
from django.db.backends.signals import connection_created
from psycopg import sql

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.runtime_grants import (
    admit_columns,
    runtime_functions,
    runtime_grants,
)

from .role_grants import grant_runtime


@contextmanager
def task_login(service, *, reconnect=False, exact=True, name=None):
    """Create a fresh fixture role; exact-name probes never adopt existing roles.

    SQL binds task claims and transitions to the provisioned login names
    (stewardship_task_type_login_v1), so the exact name is the default. A
    random name (exact=False) models an unrecognized login. The "download"
    stream login writes no tasks and keeps its random name unless ``name``
    gives the login's name (code that tells logins apart by name needs it).
    """
    name = name or (
        ("pk_stewardship_" + service.value.replace("-", "_"))
        if exact and isinstance(service, ServiceRole)
        else "test_background_" + uuid4().hex
    )
    role = sql.Identifier(name)
    with connection.cursor() as cursor:
        cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT").format(role))

    def restrict_connection(sender, connection, **kwargs):
        """Keep provider socket closure and renewal threads on the same test role."""
        with connection.cursor() as cursor:
            cursor.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(role))

    try:
        tables, columns = runtime_grants(service)
        with connection.cursor() as cursor:
            grant_runtime(cursor, name, tables, columns, runtime_functions(service))
            cursor.execute(sql.SQL("SET SESSION AUTHORIZATION {}").format(role))
        if reconnect:
            connection_created.connect(restrict_connection, weak=False)
        admit_columns(connection, tables, columns)
        yield
    finally:
        connection_created.disconnect(restrict_connection)
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
            cursor.execute(sql.SQL("DROP OWNED BY {}").format(role))
            cursor.execute(sql.SQL("DROP ROLE {}").format(role))


# Error middleware can close its SQL connection; the replacement must retain
# the actual web role instead of silently reconnecting as the fixture owner.
web_login = partial(task_login, ServiceRole.WEB, exact=True, reconnect=True)
