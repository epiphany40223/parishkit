"""The runbook's way back from a release that added only a right (#4342).

The release before refuses a right that it does not know. After the runbook's
``REVOKE`` its upgrade check must find every login's rights as it expects. The
other parts of that check (migrations, login attributes, limits) are not
touched by a ``REVOKE``; test_database_provisioning_container.py proves them.
"""

from copy import deepcopy

import pytest
from django.db import connection

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.runtime_grants import runtime_functions, runtime_grants
from parishkit.stewardship.runtime_identities import database_identities
from parishkit.stewardship.upgrade_check import grants_held, no_excess

from ..rights_only_release import COLUMN, LOGIN, REVOKE, TABLE
from .role_grants import grant_runtime

pytestmark = pytest.mark.django_db


def present_rights():
    """What this release gives each login: whether it is the backup's reader,
    its table and column rights, and its functions."""
    return {
        login: (
            role is ServiceRole.BACKUP_WORKER,
            *runtime_grants(role, target=target),
            runtime_functions(role, target=target),
        )
        for _, login, role, target in database_identities()
        if role is not ServiceRole.MIGRATION  # It owns the schema.
    }


def rights_before(present):
    """The same without the added right: v1.61.0's, until a later change adds
    another right, and from then on those of a release without this one. If
    this right is ever widened or retired, take another as the runbook's
    example, or delete this test with it."""
    rights = deepcopy(present)
    rights[LOGIN][2][TABLE]["SELECT"].remove(COLUMN)
    return rights


def grant(cursor, rights):
    """Give every login its rights, as ``database-grants`` does."""
    for login, (_, tables, columns, functions) in rights.items():
        grant_runtime(cursor, login, tables, columns, functions)


def refused(cursor, rights):
    """The logins whose rights an upgrade check that expects ``rights`` refuses."""
    result = []
    for login, (reader, tables, columns, _) in rights.items():
        cursor.execute(
            f"SELECT {grants_held(login, tables, columns)} "
            f"AND {no_excess(login, tables, columns, reader=reader)}"
        )
        if cursor.fetchone() != (True,):
            result.append(login)
    return result


def test_the_runbooks_revoke_lets_the_release_before_run_again():
    """It takes back exactly the added right, and a repeated update gives it
    again. The logins go with the test's transaction."""
    present = present_rights()
    before = rights_before(present)
    with connection.cursor() as cursor:
        for login, (reader, *_) in present.items():
            cursor.execute(f"CREATE ROLE {login} LOGIN NOINHERIT")
            if reader:
                cursor.execute(f"GRANT pg_read_all_data TO {login} WITH INHERIT TRUE")
        grant(cursor, present)
        assert refused(cursor, present) == []
        assert refused(cursor, before) == [LOGIN]

        cursor.execute(REVOKE)
        assert refused(cursor, before) == []
        assert refused(cursor, present) == [LOGIN]

        grant(cursor, present)
        assert refused(cursor, present) == []
