"""The runbook's way back from a release that added only a right (#4342).

The release before refuses a right that it does not know. After the runbook's
``REVOKE`` its upgrade check must find every login's rights as it expects. The
other parts of that check (migrations, login attributes, limits) are not
touched by a ``REVOKE``; test_database_provisioning_container.py proves them.
"""

from contextlib import contextmanager
from copy import deepcopy

import pytest
from django.db import connection

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.credential_database import (
    admit_grants,
    excess_authority,
)
from parishkit.stewardship.database_provisioning import (
    BACKUP_SEQUENCES,
    temporary_authority,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.runtime_database import require_no_temporary_authority
from parishkit.stewardship.runtime_grants import runtime_functions, runtime_grants
from parishkit.stewardship.runtime_identities import database_identities
from parishkit.stewardship.upgrade_check import (
    authority_exact,
    login_present,
    no_excess,
    rights_checks,
)

from ..rights_only_release import (
    COLUMN,
    FUNCTION,
    FUNCTION_HELD,
    FUNCTION_LOGIN,
    FUNCTION_REVOKE,
    LOGIN,
    REVOKE,
    TABLE,
)
from .role_grants import grant_runtime
from .test_users_swap_postgresql import provisioned_logins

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


def rights_before_function(present):
    """The same without the right to run the runbook's example function."""
    rights = deepcopy(present)
    *others, functions = rights[FUNCTION_LOGIN]
    rights[FUNCTION_LOGIN] = (*others, frozenset(functions) - {FUNCTION})
    assert rights != present
    return rights


def grant(cursor, rights):
    """Give every login its rights, as ``database-grants`` does."""
    for login, (_, tables, columns, functions) in rights.items():
        grant_runtime(cursor, login, tables, columns, functions)


def close_database(cursor):
    """Take PUBLIC's rights on the database, as ``database-roles`` does; the
    test's rollback gives them back."""
    name = connection.ops.quote_name(connection.settings_dict["NAME"])
    cursor.execute(f"REVOKE ALL ON DATABASE {name} FROM PUBLIC")
    return name


def refused(cursor, rights):
    """The logins whose rights an upgrade check that expects ``rights`` refuses."""
    result = []
    for login, (reader, tables, columns, functions) in rights.items():
        checks = rights_checks(login, tables, columns, functions, reader=reader)
        cursor.execute("SELECT " + " AND ".join(f"({check})" for check in checks))
        if cursor.fetchone() != (True,):
            result.append(login)
    return result


@pytest.mark.parametrize(
    ("without", "holder", "revoke"),
    [
        (rights_before, LOGIN, REVOKE),
        (rights_before_function, FUNCTION_LOGIN, FUNCTION_REVOKE),
    ],
    ids=["column", "function"],
)
def test_the_runbooks_revoke_lets_the_release_before_run_again(without, holder, revoke):
    """It takes back exactly the added right, of a column or of a function
    (#4403), and the next update gives it again. The logins go with the test's
    transaction."""
    present = present_rights()
    before = without(present)

    def runs_function():
        """The runbook's question whether the function's right is still held."""
        cursor.execute(FUNCTION_HELD)
        return cursor.fetchone()[0]

    with connection.cursor() as cursor:
        close_database(cursor)
        for login, (reader, *_) in present.items():
            cursor.execute(f"CREATE ROLE {login} LOGIN NOINHERIT")
            if reader:
                cursor.execute(f"GRANT pg_read_all_data TO {login} WITH INHERIT TRUE")
        grant(cursor, present)
        assert refused(cursor, present) == []
        assert refused(cursor, before) == [holder]
        assert runs_function() is True

        cursor.execute(revoke)
        assert refused(cursor, before) == []
        assert refused(cursor, present) == [holder]
        assert runs_function() is (revoke != FUNCTION_REVOKE)

        grant(cursor, present)
        assert refused(cursor, present) == []
        assert runs_function() is True


# These logins' own admission only permits its functions: it must work before
# a newer feature's rights are given (runtime_database.admit_offline_database).
OFFLINE = {"pk_stewardship_bootstrap", "pk_stewardship_admin_recovery"}


@contextmanager
def signed_in(cursor, login):
    """Run as ``login``, as its service does when it starts."""
    cursor.execute(f"SET SESSION AUTHORIZATION {login}")
    try:
        yield
    finally:
        cursor.execute("RESET SESSION AUTHORIZATION")


def starts(cursor, login, rights):
    """Whether the login's own admission takes its rights.

    With the arguments that its service passes; the services' own functions
    also ask for things that a test database does not have.
    """
    reader, tables, columns, functions = rights
    allowed = {table: set(names) for table, names in tables.items()}
    for table, names in columns.items():
        allowed.setdefault(table, set()).update(names)
    given = "optional_functions" if login in OFFLINE else "functions"
    with signed_in(cursor, login):
        try:
            if not reader:
                admit_grants(allowed, **{given: functions})
            elif excess_authority(cursor, sequences=BACKUP_SEQUENCES):
                return False
            require_no_temporary_authority()
        except ConfigError as refusal:
            # A table must not be the reason, or this proves nothing.
            reasons = ("function", "definer", "sequence", "temporary")
            assert any(reason in str(refusal) for reason in reasons), refusal
            return False
    return True


def wrong_authority(cursor, present):
    """The logins that the upgrade check refuses for more than table rights."""
    checks = []
    for login, (reader, tables, columns, functions) in present.items():
        exact = (
            no_excess(login, tables, columns, reader=True)
            if reader
            else authority_exact(login, functions)
        )
        checks.append(f"({exact} AND NOT {temporary_authority(f"'{login}'")})")
    cursor.execute("SELECT " + ",".join(checks))
    answers = cursor.fetchone()
    return [login for login, good in zip(present, answers, strict=True) if not good]


def test_the_check_and_every_start_agree(monkeypatch):
    """#4345, on the rights that ``database-grants`` itself gives.

    As given, the check refuses no login and every login's admission takes
    them. One function too many, a sequence and TEMP refuse both, for each
    login. One function too few refuses both, but for the offline logins'
    admission. A function that runs with its caller's rights is no reason
    for either.
    """
    present = present_rights()
    known = set().union(*(functions for *_, functions in present.values()))
    with provisioned_logins(monkeypatch) as grants, connection.cursor() as cursor:
        database = close_database(cursor)
        grants()
        assert refused(cursor, present) == []

        cursor.execute(
            "CREATE FUNCTION public.pk_plain() RETURNS integer LANGUAGE sql AS "
            "'SELECT 1'"
        )
        cursor.execute("CREATE SEQUENCE public.pk_sequence")
        for login, rights in present.items():
            functions = rights[-1]
            cursor.execute(f"GRANT EXECUTE ON FUNCTION public.pk_plain() TO {login}")
            assert starts(cursor, login, rights), login

            for more in (
                f"EXECUTE ON FUNCTION public.{min(known - functions)}",
                "USAGE ON SEQUENCE public.pk_sequence",
                f"TEMP ON DATABASE {database}",
            ):
                cursor.execute(f"GRANT {more} TO {login}")
                assert wrong_authority(cursor, present) == [login], more
                assert not starts(cursor, login, rights), (login, more)
                cursor.execute(f"REVOKE {more} FROM {login}")

            if functions:
                fewer = f"EXECUTE ON FUNCTION public.{min(functions)}"
                cursor.execute(f"REVOKE {fewer} FROM {login}")
                assert wrong_authority(cursor, present) == [login]
                assert starts(cursor, login, rights) is (login in OFFLINE), login
                cursor.execute(f"GRANT {fewer} TO {login}")
        assert wrong_authority(cursor, present) == []

        # PUBLIC's right is every login's: a definer function is created so.
        cursor.execute("ALTER FUNCTION public.pk_plain() SECURITY DEFINER")
        assert wrong_authority(cursor, present) == list(present)
        cursor.execute("DROP FUNCTION public.pk_plain()")
        assert refused(cursor, present) == []

        # A login that the site does not have yet answers f, not an error.
        absent = "pk_stewardship_absent"
        check = login_present(absent, [authority_exact(absent, known)])
        cursor.execute(f"SELECT {check}")
        assert cursor.fetchone() == (False,)
