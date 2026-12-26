"""The audit records' check in parts answers as it did whole (#3904, frozen 0272).

The check as 0265 left it is installed under a second name, in a transaction
that is rolled back, and both answer the same questions: each kind of record,
each key and a pool of values that holds every quoted word of either text. A
rule is then taken out of the parts, one at a time, to prove that the
comparison names it. The last tests run the file on the function it replaces
and its closing check on wrong states.

Every test first puts back the functions as 0272 made them, and the kinds and
keys are the old text's, so a later change to a part breaks nothing here.
"""

import json
import re
from itertools import product

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.config import ConfigError
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.runtime_grants import runtime_grants

from .earlier_guards import (
    CONTEXT,
    CONTEXT_BEFORE_0272,
    CONTEXT_PARTS,
    definition_before,
)
from .role_grants import target_login
from .task_logins import task_login
from .test_hide_gone_members_postgresql import SCHEMA_FILES

pytestmark = pytest.mark.django_db

FROZEN = (SCHEMA_FILES / "migrations/0272_split_audit_check.sql").read_text("utf-8")
CHECK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index("SELECT set_config('stewardship.migration_0272_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
OLD = "stewardship_before_0272_context"
NOW = {name: definition_before("0272~", name) for name in (CONTEXT, *CONTEXT_PARTS)}
OLD_TEXT = CONTEXT_BEFORE_0272.replace(CONTEXT, OLD, 1)


def quoted(sql):
    """Every quoted word of ``sql``, its comments aside."""
    return set(re.findall(r"'([^'\n]*)'", re.sub(r"^\s*--.*$", "", sql, flags=re.M)))


UUID = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
MEMBER = {"family_duid": 1, "member_duid": 2, "field": "email"}
BOUNDARY = {
    "occurrence_id": UUID,
    "kind": "start",
    "intended_unix_microseconds": 1,
    "actual_unix_microseconds": 2,
    "lag_microseconds": 1,
    "before_state": "scheduled",
    "after_state": "active",
}
SUBMIT = {
    "route": "family:submit",
    "failure_kind": "unexpected_failure",
    "error_class": "ValueError",
    "sqlstate": "23514",
    "family_duid": 1,
    "mode": "testing",
}
# Contexts that each key is set in, one value at a time: the ones whose other
# keys let it through. A kind not named here needs none.
BASES = {
    "member_source": [MEMBER],
    "boundary": [BOUNDARY],
    "family_submit": [SUBMIT],
    "failure": [
        {},
        {"command": "get"},
        {"failure": "shifted_scan"},
        {
            "failure": "shifted_scan",
            "shift": "dangling_reference",
            "record_kind": "member",
            "record": 1,
        },
    ],
    "refusal": [
        {"route": "admin:index", "reason": "denied"},
        {"command": "get", "reason": "unclassified"},
        {"command": "get", "reason": "unexpected_fields"},
    ],
}
# Each kind's keys, as the old text lists them, and every word of either text,
# so that a key only one of them knows is asked about too.
KINDS = {
    kind: quoted(keys)
    for kind, keys in re.findall(
        r"WHEN '(\w+)' THEN ARRAY\[(.*?)\]", CONTEXT_BEFORE_0272, re.S
    )
}
WORDS = quoted(OLD_TEXT + "".join(NOW.values()))
KEYS = sorted(WORDS | {"name", "address_check"})
# Values at and past every limit, of every JSON type, and what must stay out.
NUMBERS = [
    *(-1, 0, 1, 1.5, 99, 100, 399, 400, 403, 404, 409, 410, 422, 599, 600),
    *(9999, 10000, 2**31 - 1, 2**31, 10**10 - 1, 10**10, 2**63 - 1, 2**63, 10**19),
]
TEXTS = [
    *("", "a", "A", "é", "1", "true", "GET", "PUT", "a_b", "a-b", "a--b", "a:b", "a.b"),
    *("a b", "a b c d", "a b c d e", "a\n", "a" * 64, "a" * 65, "x" * 200, "x" * 201),
    *("x" * 500, "x" * 501, "-", "<lambda>", "django.db.Error", "America/New_York"),
    *(UUID, UUID.upper(), UUID.replace("-", ""), UUID + "0", "0" * 63, "0" * 64),
    *("0" * 65, "F" * 64, "23514", "2351", "235144", "jane@example.org", "Jane Doe"),
    *("family:submit", "family:submit:ministry", "family:submit:other", "/family?x=1"),
]
ARRAYS = [
    *([], [1], [1, 2], [2, 1], [1, 1], [0], [1.5], ["1"], [None], [[1]], [True]),
    *([2**31 - 1], [2**31], [10**10], ["a"], ["a", "B"], ["a b"], ["a:b-c_d"]),
    *(["a"] * 10, ["a"] * 11, ["a" * 64], ["a" * 65], [{}]),
]
OTHERS = [None, True, False, {}, {"a": 1}]
FEW = [*NUMBERS, *ARRAYS, *OTHERS, *TEXTS, "active"]
VALUES = [*FEW, *sorted(WORDS - set(TEXTS))]

ANSWERS = f"""
    WITH answered AS MATERIALIZED (
        SELECT kind, named, context,
               public.{OLD}(kind, context) AS before,
               public.{CONTEXT}(kind, context) AS now
        FROM (SOURCE) AS asked
    )
    SELECT count(*), count(*) FILTER (WHERE before),
           array_agg(DISTINCT kind||'.'||named) FILTER (WHERE before),
           (array_agg(concat_ws(' ', kind, named, left(context::text, 300),
                                'was', before, 'is', now))
            FILTER (WHERE now IS DISTINCT FROM before OR now IS NULL))[1:20]
    FROM answered
"""
# One key at a time: every base of a kind, every key given, every value given.
ONE_KEY = """
    SELECT b.kind, k.named, b.base||jsonb_build_object(k.named, v.value) AS context
    FROM jsonb_to_recordset(%s::jsonb) AS b(kind text, base jsonb, keys jsonb)
    CROSS JOIN LATERAL jsonb_array_elements_text(b.keys) AS k(named)
    CROSS JOIN jsonb_array_elements(%s::jsonb) AS v(value)
"""
WHOLE = """
    SELECT w.kind, '(whole)' AS named, w.context
    FROM jsonb_to_recordset(%s::jsonb) AS w(kind text, context jsonb)
"""


def answers(cursor, source, *parameters):
    """How many were asked, how many the old check accepts, the pairs it
    accepts, and the first answers that differ (or are NULL)."""
    cursor.execute(
        ANSWERS.replace("SOURCE", source),
        [json.dumps(parameter) for parameter in parameters],
    )
    asked, accepted, pairs, different = cursor.fetchone()
    return asked, accepted, set(pairs or ()), different or []


def bases(own, only=None):
    """The rows of ONE_KEY: each kind's own keys (or all others), or ``only``
    those among them."""
    rows = []
    for kind, fields in KINDS.items():
        keys = [
            key
            for key in KEYS
            if (key in fields) is own and (only is None or key in only)
        ]
        rows += [
            {"kind": kind, "base": base, "keys": keys} for base in BASES.get(kind, [{}])
        ]
    return rows


def choices(**options):
    """Every context with one of each key's options; ``...`` leaves it out."""
    return [
        {
            key: value
            for key, value in zip(options, values, strict=True)
            if value is not ...
        }
        for values in product(*options.values())
    ]


def wholes():
    """Contexts for the rules between keys: which are required, which exclude
    each other and which come only with another key's value."""
    rows = {
        kind: choices(**{key: (value, ...) for key, value in full.items()})
        for kind, full in (
            ("member_source", MEMBER),
            ("boundary", BOUNDARY),
            ("family_submit", SUBMIT),
        )
    }
    rows["refusal"] = choices(
        reason=("denied", "unclassified", "unexpected_fields", ...),
        route=("admin:index", ...),
        command=("get", "whoami", ...),
        page=("index", ...),
        exception_class=("value-error", ...),
        unexpected_count=(1, ...),
    )
    rows["failure"] = choices(
        failure=("shifted_scan", "admin_command", ...),
        command=("get", "whoami", ...),
        page=("index", ...),
        shift=("dangling_reference", "total_changed", ...),
        collection=("members", ...),
        record_kind=("member", ...),
        record=(1, ...),
    )
    return [
        {"kind": kind, "context": context}
        for kind, contexts in rows.items()
        for context in contexts
    ]


@pytest.fixture
def cursor():
    """A cursor on 0272's functions, whatever a later migration made of them,
    with the old check beside them; the test's transaction is rolled back."""
    with connection.cursor() as opened:
        opened.execute("SET LOCAL statement_timeout = '60s'")
        for text in NOW.values():
            opened.execute(text)
        # A part that a later migration added, which 0272's check would refuse.
        opened.execute(
            "SELECT oid::regprocedure::text FROM pg_proc WHERE proname <> ALL(%s) "
            "AND proname LIKE 'stewardship\\_context\\_%%' "
            "AND pronamespace = 'public'::regnamespace",
            [list(NOW)],
        )
        for (later,) in opened.fetchall():
            opened.execute(f"DROP FUNCTION {later}")
        opened.execute(OLD_TEXT)
        yield opened


def test_every_key_of_every_kind_is_judged_as_before(cursor):
    """The same answer for each key and value, and never NULL, which a CHECK
    would accept. Each key has a value the check accepts, so none is refused
    throughout for another reason."""
    asked, accepted, pairs, different = answers(cursor, ONE_KEY, bases(True), VALUES)
    assert different == []
    assert pairs == {f"{kind}.{key}" for kind, keys in KINDS.items() for key in keys}
    assert len(KINDS) == 16 and asked > 80_000 and 0 < accepted < asked
    # A key of another kind, or of none, is refused whatever it holds.
    few = [1, "a", "GET", UUID, True, [1], None]
    asked, accepted, _, different = answers(cursor, ONE_KEY, bases(False), few)
    assert different == [] and asked > 10_000 and accepted == 0


def test_the_rules_between_keys_are_judged_as_before(cursor):
    """Required keys, and keys that come only with another's value."""
    asked, accepted, _, different = answers(cursor, WHOLE, wholes())
    assert different == [] and 0 < accepted < asked
    # What is no object, or no kind.
    odd = [
        {"kind": kind, "context": context}
        for kind in (*KINDS, "other", "Action", "action ", "", None)
        for context in ({}, [], [1], "a", 1, True, {"outcome": "failed"})
    ]
    asked, accepted, _, different = answers(cursor, WHOLE, odd)
    assert different == [] and 0 < accepted < asked
    cursor.execute(
        f"SELECT kind FROM unnest(%s::text[]) kind CROSS JOIN "
        f"(VALUES (NULL::jsonb), ('null'::jsonb)) AS missing(context) "
        f"WHERE public.{CONTEXT}(kind, context) IS DISTINCT FROM false "
        f"OR public.{OLD}(kind, context) IS DISTINCT FROM false",
        [[*KINDS, "other", None]],
    )
    assert cursor.fetchall() == []


def rules():
    """Each rule in each function: the function, the line with its condition,
    and the keys it names (none for a rule between keys)."""
    found = []
    for name, text in NOW.items():
        for match in re.finditer(r"^ *(?:ELS)?IF (key[ =].*) THEN$", text, re.M):
            keys = set(re.findall(r"'(\w+)'", match[1]))
            ending = re.search(r"LIKE '%\\(_\w+)'", match[1])
            if ending:
                keys = {key for key in KEYS if key.endswith(ending[1])}
            found.append((name, match.span(1), keys))
        for match in re.finditer(
            r"^    IF ((?:(?!^    IF ).)*?) THEN\n        RETURN false;",
            text,
            re.M | re.S,
        ):
            found.append((name, match.span(1), set()))
        for match in re.finditer(r"^    IF (.*\?&\) .*) THEN RETURN", text, re.M):
            found.append((name, match.span(1), set()))
    return found


def test_the_comparison_names_each_rule_taken_out(cursor):
    """Without any one of them, some answer differs, and it is shown with its
    kind, key and value."""
    found = rules()
    assert len(found) == 56
    assert {name for name, _, _ in found} == set(NOW)
    for name, (start, end), keys in found:
        text = NOW[name]
        assert keys or "payload" in text[start:end]
        with transaction.atomic():
            cursor.execute(text[:start] + "false" + text[end:])
            different = (
                answers(cursor, ONE_KEY, bases(True, keys), FEW)
                if keys
                else answers(cursor, WHOLE, wholes())
            )[3]
            transaction.set_rollback(True)
        assert different, (name, text[start:end])
        assert all(line.split()[1] in keys | {"(whole)"} for line in different)


def writers():
    """Every login that may write a row that either constraint checks, with one
    credential installer for all of them."""
    found = [target_login()]
    for role in set(ServiceRole) - {ServiceRole.CREDENTIAL_INSTALLER}:
        try:
            tables, _ = runtime_grants(role)
        except ConfigError:
            continue  # An operator's identity, without runtime grants.
        if any(
            "INSERT" in tables.get(table, ())
            for table in ("stewardship_audit_context", "stewardship_operational_log")
        ):
            found.append(task_login(role))
    return found


def test_every_login_that_writes_a_row_runs_every_part(cursor):
    """A CHECK runs with the writer's rights, and no part is a definer."""
    # One accepted context for each kind, from the file's own closing check.
    samples = CHECK[CHECK.index("(VALUES") : CHECK.index("AS sample(kind, context)")]
    logins = writers()
    assert len(logins) >= 8
    for login in logins:
        with login:
            cursor.execute(
                f"SELECT count(*), bool_and(public.{CONTEXT}(kind, context)) "
                f"FROM {samples} AS sample(kind, context)"
            )
            assert cursor.fetchone() == (len(KINDS), True)


def test_a_row_costs_one_call_for_each_key_and_two_more(cursor):
    """The work for a CHECK: the check, the kind's own part and one call for
    each key whose rule several kinds share; a key's own rule costs none."""
    context = {"outcome": "succeeded", "count": 3, "page": 1, "snapshot_id": UUID}
    own = {"report_mode": "testing", "report_filter": "all", "search_used": False}
    calls = (
        "SELECT coalesce(sum(calls), 0) FROM pg_stat_xact_user_functions "
        "WHERE funcname = ANY(%s)"
    )
    cursor.execute("SET LOCAL track_functions = 'all'")
    cursor.execute(calls, [list(NOW)])
    before = cursor.fetchone()[0]
    cursor.execute(
        f"SELECT public.{CONTEXT}('action', %s::jsonb)", [json.dumps(context | own)]
    )
    assert cursor.fetchone()[0] is True
    cursor.execute(calls, [list(NOW)])
    assert cursor.fetchone()[0] - before == 2 + len(context)


def installed(cursor):
    """The six functions, whole, with owner and grants, and both constraints."""
    cursor.execute(
        "SELECT oid::regprocedure::text, pg_get_functiondef(oid), "
        "proowner::regrole::text, proacl::text FROM pg_proc WHERE proname = ANY(%s) "
        "UNION ALL SELECT conname, pg_get_constraintdef(oid), convalidated::text, "
        "oid::text FROM pg_constraint WHERE conname IN "
        "('audit_context_schema_safe', 'operational_context_safe') ORDER BY 1",
        [list(NOW)],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_a_fresh_install(cursor):
    """On the check before it, the whole file installs what an empty database's
    migrations did, and locks neither table, so it checks no row again."""
    fresh = installed(cursor)
    assert len(fresh) == 8
    cursor.execute(CONTEXT_BEFORE_0272)
    for name in CONTEXT_PARTS:
        cursor.execute(f"DROP FUNCTION public.{name}")
    cursor.execute(FROZEN)
    assert installed(cursor) == fresh
    cursor.execute(
        "SELECT relation::regclass::text, mode FROM pg_locks "
        "WHERE pid=pg_backend_pid() AND relation IN "
        "('public.stewardship_audit_context'::regclass, "
        "'public.stewardship_operational_log'::regclass) "
        "AND mode <> 'AccessShareLock'"
    )
    assert cursor.fetchall() == []


ACTION = "public.stewardship_context_action_v1(jsonb)"
WRITTEN = "not installed as written"


@pytest.mark.parametrize(
    ("statement", "message"),
    [
        (CONTEXT_BEFORE_0272, WRITTEN),
        (f"DROP FUNCTION {ACTION}", WRITTEN),
        (f"ALTER FUNCTION {ACTION} SECURITY DEFINER", WRITTEN),
        (f"ALTER FUNCTION {ACTION} VOLATILE", WRITTEN),
        (f"ALTER FUNCTION {ACTION} RESET search_path", WRITTEN),
        (
            NOW["stewardship_context_value_v1"].replace(
                "'started',", "'began','started',"
            ),
            WRITTEN,
        ),
        (
            f"REVOKE EXECUTE ON FUNCTION public.{CONTEXT}(text,jsonb) FROM PUBLIC",
            "changed",
        ),
        (f"REVOKE EXECUTE ON FUNCTION {ACTION} FROM PUBLIC", "not every login"),
        (
            "CREATE ROLE pk_s3904_probe NOLOGIN; "
            f"ALTER FUNCTION {ACTION} OWNER TO pk_s3904_probe",
            "not every login",
        ),
        (
            "ALTER TABLE public.stewardship_operational_log "
            "DROP CONSTRAINT operational_context_safe; "
            "ALTER TABLE public.stewardship_operational_log "
            "ADD CONSTRAINT operational_context_safe CHECK "
            f"(public.{CONTEXT}(schema::text, context)) NOT VALID",
            "constraint",
        ),
    ],
    ids=[
        "the-whole-check",
        "a-missing-part",
        "a-definer",
        "a-volatile-part",
        "a-part-without-its-path",
        "a-looser-part",
        "a-check-closed-to-public",
        "a-part-closed-to-public",
        "a-part-of-another-owner",
        "a-constraint-not-validated",
    ],
)
def test_the_closing_check_refuses(cursor, statement, message):
    """It passes on what the file installs, and refuses each other state."""
    cursor.execute(ACL)
    cursor.execute(CHECK)
    cursor.execute(statement)
    with (
        pytest.raises(DatabaseError, match=f"Migration 0272.*{message}"),
        transaction.atomic(),
    ):
        cursor.execute(CHECK)
