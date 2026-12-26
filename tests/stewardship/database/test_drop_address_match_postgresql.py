"""The verified-address match schema is dropped (#2387, frozen migration 0206).

Sign-in through another verified address (#2343) was removed before
Production turned it on, and 0206 drops what 0200, 0203 and 0204 made for
it. These tests prove that the installed schema has none of it, that the
file installs over exactly those three files' state (each run again in a
rolled-back transaction, as an upgraded database still has them), that its
closing DO block refuses that earlier state, and that it refuses to run,
losing nothing, while any trace of a match exists.
"""

from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction

from .earlier_guards import CONTEXT_BEFORE_0272

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0206_drop_address_match.sql").read_text(encoding="utf-8")
SNAPSHOT_START = FROZEN.index("SELECT set_config('stewardship.migration_0206_acl'")
# The file's grants snapshot and its closing DO block, run together, on the whole
# body of the audit check, which 0272 (#3904) split.
SNAPSHOT = (
    CONTEXT_BEFORE_0272
    + FROZEN[SNAPSHOT_START : FROZEN.index(";\n", SNAPSHOT_START) + 1]
)
CHECK = FROZEN[FROZEN.index("DO $check$") :]
EARLIER = (
    "0200_address_match.sql",
    "0203_address_check_context.sql",
    "0204_grant_match.sql",
)


def scalar(cursor, sql, params=()):
    """One value from the test's own (superuser) connection."""
    cursor.execute(sql, params)
    return cursor.fetchone()[0]


def install_earlier(cursor):
    """Run 0200, 0203 and 0204 again: the state an upgraded database has.

    Each still installs on a database without its objects (the users-swap
    closure tests rely on the same), so this is the schema 0206 meets.
    """
    for name in EARLIER:
        cursor.execute((MIGRATIONS / name).read_text(encoding="utf-8"))


def portal_user(cursor, *, email, sign_in_email):
    """Insert a portal user as the schema owner, whom the insert guard admits."""
    user = uuid4()
    cursor.execute(
        "INSERT INTO stewardship_portal_user (id, correlation_id, version, "
        "google_subject, email, sign_in_email, verified_at, disabled) "
        "VALUES (%s, %s, 1, %s, %s, %s, statement_timestamp(), false)",
        [user, uuid4(), str(uuid4()), email, sign_in_email],
    )
    return user


def a_match(cursor):
    """A standing match row, as the owner may write one unchecked."""
    user = portal_user(
        cursor, email="person@personal.example", sign_in_email="person@personal.example"
    )
    cursor.execute(
        "INSERT INTO stewardship_address_match (id, correlation_id, version, email, "
        "user_record_id, sign_in_email, matched_at, confirmed_at, portal_user_id) "
        "VALUES (%s, %s, 1, 'staff@example.org', %s, 'person@personal.example', "
        "statement_timestamp(), statement_timestamp(), %s)",
        [uuid4(), uuid4(), uuid4(), user],
    )


def an_account_acting_as_another_address(cursor):
    """An account whose email is not its sign-in address."""
    portal_user(
        cursor, email="staff@example.org", sign_in_email="person@personal.example"
    )


def a_recorded_check(cursor):
    """An audit event whose action context records a verified-address check."""
    event, correlation = uuid4(), uuid4()
    cursor.execute(
        "INSERT INTO stewardship_audit_event (id, correlation_id, event_type) "
        "VALUES (%s, %s, 'admin_address_checked')",
        [event, correlation],
    )
    cursor.execute(
        "INSERT INTO stewardship_audit_context (id, correlation_id, actor_kind, "
        "schema, context, event_id) VALUES (%s, %s, 'system', 'action', "
        """'{"address_check": "declined"}'::jsonb, %s)""",
        [uuid4(), correlation, event],
    )


def test_the_installed_schema_has_no_match_left():
    """No table, function, trigger or column of the feature is installed."""
    with connection.cursor() as cursor:
        assert (
            scalar(cursor, "SELECT to_regclass('public.stewardship_address_match')")
            is None
        )
        for function in (
            "stewardship_address_match_guard_v1()",
            "stewardship_address_match_mutable_v1()",
            "stewardship_address_in_use_v1(text,uuid)",
            "stewardship_grant_match_v1()",
        ):
            assert (
                scalar(cursor, "SELECT to_regprocedure(%s)", [f"public.{function}"])
                is None
            )
        cursor.execute(
            "SELECT attrelid::regclass::text, attname, attnotnull FROM pg_attribute "
            "WHERE attrelid IN ('public.stewardship_policy_security_event'::regclass, "
            "'public.stewardship_portal_user'::regclass) AND attnum>0 "
            "AND NOT attisdropped"
        )
        columns = {
            (table, name): required for table, name, required in cursor.fetchall()
        }
    assert columns[("stewardship_policy_security_event", "activation_id")] is True
    for table, name in (
        ("stewardship_policy_security_event", "address_match_id"),
        ("stewardship_policy_security_event", "account_email"),
        ("stewardship_policy_security_event", "replaced_account_email"),
        ("stewardship_policy_security_event", "replaced_login_at"),
        ("stewardship_portal_user", "sign_in_email"),
    ):
        assert (table, name) not in columns


@pytest.mark.parametrize(
    "context",
    [
        '{"address_check": "declined"}',
        '{"match_id": "0b4a4f6e-3c55-4c5e-9d0e-7f1b2a3c4d5e"}',
    ],
)
def test_the_audit_context_refuses_the_retired_keys(context):
    """SQL no longer admits the check's outcome word or the match's ID."""
    with connection.cursor() as cursor:
        assert (
            scalar(
                cursor,
                "SELECT public.stewardship_safe_context_v1('action', %s::jsonb)",
                [context],
            )
            is False
        )


def test_the_do_block_passes_installed_and_refuses_the_earlier_state():
    """Installed it passes; with 0200, 0203 and 0204 back it refuses."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(SNAPSHOT)
        cursor.execute(CHECK)
        transaction.set_rollback(True)
    with (
        pytest.raises(DatabaseError, match="Migration 0206: the verified-address"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        install_earlier(cursor)
        cursor.execute(SNAPSHOT)
        cursor.execute(CHECK)
    with (
        pytest.raises(DatabaseError, match="Migration 0206: .* grants"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(SNAPSHOT)
        cursor.execute(
            "REVOKE ALL ON FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
            "FROM PUBLIC"
        )
        cursor.execute(CHECK)


@pytest.mark.parametrize(
    "change",
    [
        "ALTER FUNCTION public.stewardship_portal_user_mutable_v1() SECURITY DEFINER",
        "ALTER FUNCTION public.stewardship_portal_user_insert_v1() RESET search_path",
        "ALTER FUNCTION public.stewardship_security_content_v2(uuid,text,uuid) "
        "VOLATILE",
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) VOLATILE",
    ],
)
def test_the_do_block_refuses_a_replaced_function_with_other_rights(change):
    """Each replaced function stays a pinned invoker of its volatility."""
    with (
        pytest.raises(DatabaseError, match="Migration 0206: a replaced function"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(SNAPSHOT)
        cursor.execute(change)
        cursor.execute(CHECK)


def test_the_file_installs_over_the_earlier_state():
    """Run whole on 0200, 0203 and 0204's state, it drops all of it."""
    with transaction.atomic(), connection.cursor() as cursor:
        install_earlier(cursor)
        assert scalar(cursor, "SELECT to_regclass('public.stewardship_address_match')")
        cursor.execute(FROZEN)
        assert (
            scalar(cursor, "SELECT to_regclass('public.stewardship_address_match')")
            is None
        )
        assert (
            scalar(
                cursor,
                "SELECT count(*) FROM pg_attribute WHERE attrelid="
                "'public.stewardship_portal_user'::regclass "
                "AND attname='sign_in_email' AND NOT attisdropped",
            )
            == 0
        )
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    "trace",
    [a_match, an_account_acting_as_another_address, a_recorded_check],
    ids=["match", "acting-as", "audit-context"],
)
def test_the_file_refuses_while_a_trace_of_a_match_exists(trace):
    """Nothing is dropped while a match, its account or its audit remains."""
    with (
        pytest.raises(
            DatabaseError,
            match="Migration 0206: .* this release cannot .*Nothing was changed",
        ),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        install_earlier(cursor)
        trace(cursor)
        cursor.execute(FROZEN)
