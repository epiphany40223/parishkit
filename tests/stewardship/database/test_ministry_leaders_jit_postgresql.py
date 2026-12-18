"""The current Ministry leaders are read with JIT off (#3373, migration 0254).

``stewardship_ministry_leaders_v1`` reads the current leaders through the two
single-row tables ``stewardship_system_configuration`` and
``stewardship_source_current``. While those two have no statistics (as on a
new installation; they change rarely, so autovacuum may not analyze them for a
long time), the planner's estimate for its one query
passes the JIT threshold and the inline and optimize thresholds too, so each
call compiled it: 60 to 70 ms on every Admin request (through the leader
scope), on a user's Timeline (through the address leader scope) and in every
other caller. Migration 0254 sets ``jit=off`` on the function, as the report
functions have it (#277), and changes nothing else.

These tests check the setting, that the answers are the same either way,
that with JIT on at PostgreSQL's default thresholds and those two tables
without statistics no statement inside either scope is compiled (and with
the setting taken away, one is), and that the migration's closing check
refuses each state but the one it installs.
"""

import json
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole

from ..policy_factory import address
from .leader_builders import promote_leaders
from .response_builders import configure
from .task_logins import task_login
from .test_ministry_leaders_postgresql import rules, source
from .test_policy_postgresql import user

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0254_leaders_no_jit.sql"
)
LEADERS = "public.stewardship_ministry_leaders_v1()"
SCOPE = "public.stewardship_ministry_leader_scope_v1"
ADDRESS_SCOPE = "public.stewardship_address_leader_scope_v1"
# The two single-row tables whose missing statistics made the leader query's
# estimate pass every JIT threshold (#3373).
SINGLETONS = ("stewardship_system_configuration", "stewardship_source_current")
# PostgreSQL's default JIT settings, as on an installed server; the test
# databases turn JIT off (#3367), so the plan check sets these itself.
DEFAULT_JIT = (
    ("jit", "on"),
    ("jit_above_cost", "100000"),
    ("jit_inline_above_cost", "500000"),
    ("jit_optimize_above_cost", "500000"),
)
# Marks the test's own top-level call, which the session's JIT setting
# governs, apart from the statements the read runs inside the functions.
OUTER = "/* outer call, #3373 */"
EXPECTED = {
    "lead@example.org": [9],
    "both@example.org": [4, 9],
    "adminlead@example.org": [4],
    # A rule but no ParishSoft role leads nothing; so does no rule.
    "ruleonly@example.org": [],
    "norule@example.org": [],
}


def reset_jit(cursor):
    """Take the leader definition's own jit setting away, as before 0254."""
    cursor.execute(f"ALTER FUNCTION {LEADERS} RESET jit")


def set_local(cursor, settings):
    """Set each (name, value) for the rest of this transaction only."""
    for name, value in settings:
        cursor.execute("SELECT set_config(%s, %s, true)", [name, value])


def clear_statistics(cursor):
    """Take the two singletons' statistics away, table and columns, as an
    ANALYZE never ran on them (in the caller's transaction)."""
    for table in SINGLETONS:
        cursor.execute("SELECT pg_clear_relation_stats('public', %s)", [table])
        cursor.execute(
            "SELECT pg_clear_attribute_stats('public', %s, attname, false) "
            "FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 "
            "AND NOT attisdropped",
            [table, f"public.{table}"],
        )


@pytest.fixture
def users(response_service):
    """The five users of ``EXPECTED``, by email: leaders of one Ministry and
    of two, an Administrator who leads one, a ruled user ParishSoft lists
    nowhere and a user with no rule."""
    harness = response_service
    promote_leaders(
        harness,
        source(),
        {
            "lead@example.org": [9],
            "both@example.org": [4, 9],
            "adminlead@example.org": [4],
        },
    )
    configure(harness, selected=(4, 9))
    rules(
        harness,
        address("lead@example.org", roles=("ministry_leader",)),
        address("both@example.org", roles=("ministry_leader",)),
        address("adminlead@example.org", roles=("administrator",)),
        address("ruleonly@example.org", roles=("ministry_leader",)),
    )
    return {email: user(email).pk for email in EXPECTED}


def test_the_leaders_run_with_jit_off_and_keep_their_attributes():
    """0254 added jit=off after the fixed search path and changed nothing else."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT proconfig, prosecdef, provolatile, "
            "has_function_privilege('public', oid, 'EXECUTE') "
            "FROM pg_proc WHERE oid=to_regprocedure(%s)",
            [LEADERS],
        )
        assert cursor.fetchone() == (
            ["search_path=pg_catalog, public, pg_temp", "jit=off"],
            True,
            "s",
            False,
        )


def answers(users):
    """Each user's leader scope and address leader scope, read by the web
    login, by email; the Administrator who leads one Ministry reads the
    address scope."""
    actor = users["adminlead@example.org"]
    found = {}
    with task_login(ServiceRole.WEB), connection.cursor() as cursor:
        for email, pk in users.items():
            cursor.execute(
                f"SELECT {SCOPE}(%s)::text, {ADDRESS_SCOPE}(%s, %s)::text",
                [pk, email, actor],
            )
            found[email] = tuple(json.loads(value) for value in cursor.fetchone())
    return found


def test_the_five_users_get_the_same_answers_without_jit(users):
    """The setting changes no answer, for a leader, an Administrator or anyone.

    Both scopes are read as installed and again, in a transaction that rolls
    back, with the setting taken away; both reads ask for JIT at any cost,
    so the second one compiles the leader query.
    """
    expected = {email: (scope, scope) for email, scope in EXPECTED.items()}
    any_cost = (("jit", "on"), ("jit_above_cost", "0"))
    with transaction.atomic(), connection.cursor() as cursor:
        set_local(cursor, any_cost)
        assert answers(users) == expected
        transaction.set_rollback(True)
    with transaction.atomic(), connection.cursor() as cursor:
        reset_jit(cursor)
        set_local(cursor, any_cost)
        assert answers(users) == expected
        transaction.set_rollback(True)


def nested_plans(statement, params, *, reset):
    """The plans of the statements one read runs inside the functions.

    auto_explain reports every statement's plan, nested ones too, as JSON
    notices; a plan JIT compiled carries a "JIT" entry. It needs a superuser
    (LOAD), so this runs as the owner on a new backend, as a request does,
    which is closed afterwards so nothing loaded or set follows the next
    test. In a transaction that rolls back, the two singletons' statistics
    are cleared, JIT is on at the default thresholds and, with ``reset``,
    the leader definition's setting is taken away. The test's own top-level
    call (``OUTER``) is left out: the session setting governs it.
    """
    connection.close()
    notices = []
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            connection.connection.add_notice_handler(
                lambda notice: notices.append(notice.message_primary)
            )
            cursor.execute("LOAD 'auto_explain'")
            set_local(
                cursor,
                (
                    ("auto_explain.log_min_duration", "0"),
                    ("auto_explain.log_nested_statements", "on"),
                    ("auto_explain.log_format", "json"),
                    ("client_min_messages", "log"),
                    *DEFAULT_JIT,
                ),
            )
            clear_statistics(cursor)
            if reset:
                reset_jit(cursor)
            # Only the read's own plans: not those of the settings.
            notices.clear()
            cursor.execute(f"SELECT {OUTER} {statement}", params)
            transaction.set_rollback(True)
    finally:
        connection.close()
    plans = [
        json.loads(text.split("plan:", 1)[1]) for text in notices if "plan:" in text
    ]
    return [plan for plan in plans if OUTER not in plan["Query Text"]]


def test_no_statement_of_either_scope_is_compiled(users):
    """With JIT on as installed, neither scope's statements compile.

    The leader scope (every Admin request) and the address leader scope (a
    user's Timeline) are read as a leader's on a new backend, with the two
    singletons lacking statistics. Without the leader definition's setting,
    the same reads compile its query, so the check is not vacuous.
    """
    lead = "lead@example.org"
    for statement, params in (
        (f"{SCOPE}(%s)", [users[lead]]),
        (f"{ADDRESS_SCOPE}(%s, %s)", [lead, users["adminlead@example.org"]]),
    ):
        installed = nested_plans(statement, params, reset=False)
        assert installed, f"auto_explain reported no statement inside {statement}"
        assert not [plan["Query Text"] for plan in installed if "JIT" in plan]
        compiled = [
            plan["Query Text"]
            for plan in nested_plans(statement, params, reset=True)
            if "JIT" in plan
        ]
        assert compiled, statement
        assert all("stewardship_ministry_leaders_at_v1(" in text for text in compiled)


def changed_body():
    """0070's definition of the leaders with jit=off, its body one space longer.

    Every attribute 0254's check reads matches but the body, so only the
    body's digest can refuse it.
    """
    text = (FROZEN.parent / "0070_ministry_leader_changes.sql").read_text(
        encoding="utf-8"
    )
    start = text.index(f"CREATE OR REPLACE FUNCTION {LEADERS}")
    end = text.index("$$;", start)
    statement = text[start:end] + " $$;"
    header = "SET search_path TO pg_catalog, public, pg_temp\n"
    assert header in statement
    return statement.replace(header, header + "    SET jit TO off\n", 1)


def test_the_do_block_passes_installed_and_refuses_each_other_state():
    """0254's closing block passes as installed and refuses every other state.

    The state before it (no jit setting), JIT on, and the attributes the
    setting must leave alone: rights, volatility, PUBLIC's EXECUTE, the
    search path and the body. Each runs in a transaction that rolls back.
    """
    text = FROZEN.read_text(encoding="utf-8")
    block = text[text.index("DO $check$") :]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(block)
        transaction.set_rollback(True)
    for statement in (
        f"ALTER FUNCTION {LEADERS} RESET jit",
        f"ALTER FUNCTION {LEADERS} SET jit TO on",
        f"ALTER FUNCTION {LEADERS} SECURITY INVOKER",
        f"ALTER FUNCTION {LEADERS} VOLATILE",
        f"GRANT EXECUTE ON FUNCTION {LEADERS} TO PUBLIC",
        f"ALTER FUNCTION {LEADERS} SET search_path TO public, pg_catalog",
        changed_body(),
    ):
        with (
            pytest.raises(DatabaseError, match="Migration 0254"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(statement)
            cursor.execute(block)
    # The migration's own statement turns the setting on where it is missing.
    with transaction.atomic(), connection.cursor() as cursor:
        reset_jit(cursor)
        cursor.execute(text)
        transaction.set_rollback(True)
