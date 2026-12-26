"""A cancelled end-date change's author is an action context key (#2919, 0225).

``stewardship_safe_context_v1`` admits ``author_id`` in the action context,
a lower-case UUID as every ``_id`` key, and nowhere else. These tests prove
SQL accepts what Python's allow-list records and refuses what it refuses,
and that the file's closing DO block refuses the definition it replaces
(0222's), a body that admits the key loosely, rights it should not have and
changed grants.
"""

import json
from pathlib import Path
from uuid import UUID

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.audit.schemas import ContextKind, sanitize

from .earlier_guards import CONTEXT_BEFORE_0272, definition_before

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0225_cancel_event_author.sql").read_text(encoding="utf-8")
SNAPSHOT_START = FROZEN.index("SELECT set_config('stewardship.migration_0225_acl'")
# The file's grants snapshot and its closing DO block, run together, on the whole
# body of the audit check, which 0272 (#3904) split.
SNAPSHOT = (
    CONTEXT_BEFORE_0272
    + FROZEN[SNAPSHOT_START : FROZEN.index(";\n", SNAPSHOT_START) + 1]
)
CHECK = FROZEN[FROZEN.index("DO $check$") :]
AUTHOR = UUID("0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")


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


def test_sql_admits_the_author_python_records():
    """What ``sanitize`` records for a cancellation, SQL admits (#2919)."""
    recorded = sanitize(ContextKind.ACTION, {"author_id": AUTHOR})
    assert recorded == {"author_id": str(AUTHOR)}
    assert safe("action", recorded)
    assert safe("action", recorded | {"outcome": "succeeded"})


@pytest.mark.parametrize(
    "value",
    [
        "author",
        str(AUTHOR).upper(),
        AUTHOR.hex,
        f"{{{AUTHOR}}}",
        2919,
        [str(AUTHOR)],
        None,
        True,
    ],
)
def test_sql_refuses_an_author_that_is_not_a_uuid(value):
    """Only the canonical text of a UUID, as Python records it (#2919)."""
    assert safe("action", {"author_id": value}) is False


@pytest.mark.parametrize(
    ("schema", "context"),
    [
        ("source", {"snapshot_id": str(AUTHOR), "author_id": str(AUTHOR)}),
        ("failure", {"failure": "admin_command", "author_id": str(AUTHOR)}),
        ("task", {"author_id": str(AUTHOR)}),
        ("timeout", {"count": 1, "author_id": str(AUTHOR)}),
        ("email", {"recipient_count": 1, "author_id": str(AUTHOR)}),
        (
            "refusal",
            {"route": "admin:home", "reason": "denied", "author_id": str(AUTHOR)},
        ),
    ],
)
def test_the_author_belongs_to_the_action_schema_only(schema, context):
    """Another schema refuses it as an unknown key, as Python does."""
    assert safe(schema, context) is False
    kind = ContextKind(schema)
    with pytest.raises(ValueError):
        sanitize(kind, context)


def test_the_do_block_passes_installed_and_refuses_each_missing_part():
    """Installed it passes; 0222's body, definer rights, a changed volatility
    or search_path, or a grant change fail."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(SNAPSHOT)
        cursor.execute(CHECK)
        transaction.set_rollback(True)
    for change in (
        body("0222_shifted_scan_reason.sql"),
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
        "SECURITY DEFINER",
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) VOLATILE",
        "ALTER FUNCTION public.stewardship_safe_context_v1(text,jsonb) "
        "RESET search_path",
    ):
        with (
            pytest.raises(DatabaseError, match="Migration 0225"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(SNAPSHOT)
            cursor.execute(change)
            cursor.execute(CHECK)
    with (
        pytest.raises(DatabaseError, match="Migration 0225: .* grants"),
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
    ("old", "new"),
    [
        # The key admitted in every schema, not the action schema alone: a
        # body whose action list keeps the phrases the first check reads.
        (
            "ELSE NULL END;",
            "ELSE NULL END;\n    allowed=allowed||ARRAY['author_id'];",
        ),
        # Any string admitted for an identifier key.
        (
            "OR text_value!~'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
            "[0-9a-f]{12}$' THEN",
            "OR false THEN",
        ),
        # Upper-case identifiers admitted.
        (
            "text_value!~'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
            "[0-9a-f]{12}$'",
            "text_value!~*'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-"
            "[0-9a-f]{12}$'",
        ),
        # The key moved out of the action schema's list.
        ("            'author_id',\n", ""),
        # The key also listed in another schema: the body names it twice,
        # and that schema's probe admits it.
        (
            "WHEN 'task' THEN ARRAY['task_id',",
            "WHEN 'task' THEN ARRAY['author_id','task_id',",
        ),
        (
            "WHEN 'timeout' THEN ARRAY['task_id',",
            "WHEN 'timeout' THEN ARRAY['author_id','task_id',",
        ),
        (
            "WHEN 'boundary' THEN ARRAY['occurrence_id',",
            "WHEN 'boundary' THEN ARRAY['author_id','occurrence_id',",
        ),
        # The key admitted in every schema without being named: only the
        # per-schema probes see it.
        (
            "IF NOT key=ANY(allowed) THEN RETURN false; END IF;",
            "IF NOT key=ANY(allowed) AND key NOT LIKE 'author%' THEN "
            "RETURN false; END IF;",
        ),
    ],
)
def test_the_do_block_refuses_a_body_that_loosens_the_author(old, new):
    """Each rule the key relies on has a DO block probe that fails without
    it, including the key admitted in any schema but the action one
    (#2919)."""
    original = body("0225_cancel_event_author.sql")
    assert original.count(old) == 1, old
    with (
        pytest.raises(DatabaseError, match="Migration 0225: "),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(SNAPSHOT)
        cursor.execute(original.replace(old, new))
        cursor.execute(CHECK)


def test_the_installed_body_keeps_the_author_rule():
    """The migrated database runs the newest file's body of the action kind's
    check, which 0272 (#3904) made and which keeps this one's author rule."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT prosrc FROM pg_proc WHERE oid="
            "to_regprocedure('public.stewardship_context_action_v1(jsonb)')"
        )
        installed = cursor.fetchone()[0]
    statement = definition_before("9999", "stewardship_context_action_v1")
    assert installed == statement[statement.index("AS $_$") + 6 : -len("$_$;")]
    assert "            'author_id',\n" in installed
