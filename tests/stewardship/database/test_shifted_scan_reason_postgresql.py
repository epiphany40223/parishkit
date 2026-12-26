"""A shifted ParishSoft read's check and collection are logged (#2911, 0222).

``stewardship_safe_context_v1`` admits ``shift`` and ``collection`` in the
failure context, each a closed word list and only with ``shifted_scan``,
and ``record_kind`` with ``record``, the record a dangling reference names,
only with that check and always together. These tests prove SQL holds the
same words as Python and refuses others, and that the file's closing DO
block refuses the definition it replaces (0221's), rights it should not
have and changed grants.
"""

import json
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.audit.schemas import (
    SHIFT_CHECKS,
    SOURCE_COLLECTIONS,
    ContextKind,
    sanitize,
)
from parishkit.stewardship.source.canonical import RECORD_KINDS

from .earlier_guards import CONTEXT_BEFORE_0272

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0222_shifted_scan_reason.sql").read_text(encoding="utf-8")
SNAPSHOT_START = FROZEN.index("SELECT set_config('stewardship.migration_0222_acl'")
# The file's grants snapshot and its closing DO block, run together, on the whole
# body of the audit check, which 0272 (#3904) split.
SNAPSHOT = (
    CONTEXT_BEFORE_0272
    + FROZEN[SNAPSHOT_START : FROZEN.index(";\n", SNAPSHOT_START) + 1]
)
CHECK = FROZEN[FROZEN.index("DO $check$") :]


def safe(schema, context):
    """What SQL's context check answers for ``context`` under ``schema``."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT public.stewardship_safe_context_v1(%s, %s::jsonb)",
            [schema, json.dumps(context)],
        )
        return cursor.fetchone()[0]


def body(name):
    """A frozen file's ``stewardship_safe_context_v1`` statement, whole."""
    text = (MIGRATIONS / name).read_text(encoding="utf-8")
    start = text.index("CREATE OR REPLACE FUNCTION public.stewardship_safe_context_v1(")
    return text[start : text.index("END $_$;", start) + len("END $_$;")]


def test_sql_admits_every_closed_word_with_a_shifted_read():
    """Each check and each collection Python may log, SQL admits (#2911)."""
    for check in SHIFT_CHECKS:
        assert safe("failure", {"failure": "shifted_scan", "shift": check}), check
    for collection in SOURCE_COLLECTIONS:
        assert safe("failure", {"failure": "shifted_scan", "collection": collection}), (
            collection
        )
    assert safe(
        "failure",
        {
            "failure": "shifted_scan",
            "shift": "total_changed",
            "collection": "contributions",
            "attempt": 2,
            "attempt_limit": 5,
            "retry_seconds": 60,
            "outcome": "retry",
            "task_id": "00000000-0000-4000-8000-000000002911",
            "version": 3,
        },
    )


def dangling(**values):
    """A dangling reference's failure context with its record."""
    return {
        "failure": "shifted_scan",
        "shift": "dangling_reference",
        "collection": "contributions",
        "record_kind": "contribution",
        "record": 48213,
    } | values


def test_sql_admits_every_record_kind_with_a_dangling_reference():
    """Each record kind and the full ID range Python may log, SQL admits, as
    Python's allow-list does (#2911)."""
    for kind in RECORD_KINDS:
        for record in (1, 2**63 - 1):
            context = dangling(record_kind=kind, record=record)
            assert safe("failure", context), context
            assert sanitize(ContextKind.FAILURE, context) == context


@pytest.mark.parametrize(
    "context",
    [
        # Only with the dangling_reference check.
        dangling(shift="total_changed"),
        {"failure": "shifted_scan", "record_kind": "member", "record": 1},
        {"failure": "provider_timeout", "record_kind": "member", "record": 1},
        # Always together.
        {"failure": "shifted_scan", "shift": "dangling_reference", "record": 1},
        {
            "failure": "shifted_scan",
            "shift": "dangling_reference",
            "record_kind": "member",
        },
        # A closed kind and a positive whole number, never a name.
        dangling(record_kind="gift"),
        dangling(record_kind="Member"),
        dangling(record=0),
        dangling(record=2**63),
        dangling(record=1.5),
        dangling(record="48213"),
        dangling(record=True),
    ],
)
def test_sql_and_python_refuse_a_record_outside_a_dangling_reference(context):
    """Both allow-lists refuse the same records (#2911)."""
    assert safe("failure", context) is False
    with pytest.raises(ValueError):
        sanitize(ContextKind.FAILURE, context)


def test_record_keys_belong_to_the_failure_schema_only():
    """Another schema refuses them as unknown keys."""
    assert safe("source", {"record_kind": "member", "record": 1}) is False
    assert safe("timeout", {"record": 1}) is False


@pytest.mark.parametrize(
    "schema, context",
    [
        ("failure", {"failure": "shifted_scan", "shift": "total_moved"}),
        ("failure", {"failure": "shifted_scan", "shift": "Total_Changed"}),
        ("failure", {"failure": "shifted_scan", "collection": "gifts"}),
        ("failure", {"failure": "shifted_scan", "shift": ["total_changed"]}),
        ("failure", {"failure": "shifted_scan", "collection": 3}),
        ("failure", {"failure": "provider_timeout", "shift": "total_changed"}),
        ("failure", {"failure": "provider_status", "collection": "members"}),
        ("failure", {"shift": "total_changed"}),
        ("source", {"shift": "total_changed"}),
        ("timeout", {"collection": "members"}),
        ("refusal", {"route": "admin:home", "reason": "denied", "shift": "x"}),
    ],
)
def test_sql_refuses_other_words_and_other_failures(schema, context):
    """SQL holds the same closed sets as Python, with shifted_scan only."""
    assert safe(schema, context) is False


def test_the_do_block_passes_installed_and_refuses_each_missing_part():
    """Installed it passes; 0221's body, definer rights or a grant change fail."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(SNAPSHOT)
        cursor.execute(CHECK)
        transaction.set_rollback(True)
    for change in (
        body("0221_backup_dump_timeout.sql"),
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
        "SECURITY DEFINER",
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) VOLATILE",
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
        "RESET search_path",
    ):
        with (
            pytest.raises(DatabaseError, match="Migration 0222"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(SNAPSHOT)
            cursor.execute(change)
            cursor.execute(CHECK)
    with (
        pytest.raises(DatabaseError, match="Migration 0222: .* grants"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(SNAPSHOT)
        cursor.execute(
            "REVOKE ALL ON FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
            "FROM PUBLIC"
        )
        cursor.execute(CHECK)


def test_the_do_blocks_value_checks_refuse_a_body_that_admits_any_word():
    """A body with the keys in place but no closed lists still fails: the DO
    block's own negatives catch it (the old 0221 body has no keys at all)."""
    # Each list admits one word too many, with the phrases the first
    # check keys on left in place.
    loose = (
        body("0222_shifted_scan_reason.sql")
        .replace(
            "NOT IN ('repeated_identity',", "NOT IN ('total_moved','repeated_identity',"
        )
        .replace(
            "NOT IN ('families','members',", "NOT IN ('gifts','families','members',"
        )
        .replace(
            "NOT IN ('contribution','pledge',",
            "NOT IN ('gift','contribution','pledge',",
        )
    )
    with (
        pytest.raises(DatabaseError, match="Migration 0222: .* as declared"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(SNAPSHOT)
        cursor.execute(loose)
        cursor.execute(CHECK)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        # The record admitted with any check, not only a dangling reference.
        (
            "AND (payload->>'shift' IS DISTINCT FROM 'dangling_reference'\n"
            "            OR NOT",
            "AND (false\n            OR NOT",
        ),
        # The record admitted without its kind.
        (
            "OR NOT payload OPERATOR(pg_catalog.?&) "
            "ARRAY['record_kind','record']) THEN",
            "OR false) THEN",
        ),
        # Any record kind admitted.
        (
            "NOT IN ('contribution','pledge','member',",
            "NOT IN ('gift','contribution','pledge','member',",
        ),
        # A zero or negative ID admitted.
        (
            "NOT BETWEEN 1 AND 9223372036854775807",
            "NOT BETWEEN 0 AND 9223372036854775807",
        ),
    ],
)
def test_the_do_block_refuses_a_body_that_loosens_the_record_rules(old, new):
    """Each record rule has a DO block probe that fails without it (#2911)."""
    original = body("0222_shifted_scan_reason.sql")
    assert original.count(old) == 1, old
    with (
        pytest.raises(DatabaseError, match="Migration 0222: "),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(SNAPSHOT)
        cursor.execute(original.replace(old, new))
        cursor.execute(CHECK)
