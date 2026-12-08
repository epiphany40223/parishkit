"""The key fixture's web login for commands run over it (#2780, #2779).

Moved from the retired ``test_admin_integration_keys_cli_postgresql.py``;
``test_admin_generic_keys_postgresql`` runs ``pk-admin post`` on it.
"""

from contextlib import contextmanager

from django.db import connection
from django.db.backends.signals import connection_created

from ..role_grants import grant_runtime


@contextmanager
def existing_web_login(service, **_options):
    """The web login the key fixture's ``isolated_roles`` already created.

    The command runner creates its own exact ``pk_stewardship_web`` role, which the
    page's key fixture already owns (and drops, with everything granted to
    it, when the test ends), so the commands run as that role instead, with
    the web's full runtime grants, as ``task_login`` gives its own.

    These grants are a superset of production's web login: ``isolated_roles``
    also grants the role what the credential tests need (for example the
    setup install table and the fresh-principal function). The commands'
    own queries read only what the web login holds, so this is not an
    exact-grant check; the page's code runs on the same role either way.
    """
    from parishkit.stewardship.deployment import ServiceRole
    from parishkit.stewardship.runtime_grants import (
        admit_columns,
        runtime_functions,
        runtime_grants,
    )

    assert service == ServiceRole.WEB
    tables, columns = runtime_grants(service)

    def restrict(sender, connection, **kwargs):
        """Keep every new connection on the web login."""
        with connection.cursor() as cursor:
            cursor.execute('SET SESSION AUTHORIZATION "pk_stewardship_web"')

    with connection.cursor() as cursor:
        grant_runtime(
            cursor, "pk_stewardship_web", tables, columns, runtime_functions(service)
        )
        cursor.execute('SET SESSION AUTHORIZATION "pk_stewardship_web"')
    connection_created.connect(restrict, weak=False)
    try:
        admit_columns(connection, tables, columns)
        yield
    finally:
        connection_created.disconnect(restrict)
        with connection.cursor() as cursor:
            cursor.execute("RESET SESSION AUTHORIZATION")
