"""Giving no current Family holds, stored with each snapshot (#2922, 0223).

The ``unattributed`` collection is staged, validated and promoted like the
Family pledges and contributions; its SQL guards, its relationship check and
the frozen file's DO block are checked here. Compaction and setup disposal
reach it through ``ENTITY_MODELS`` and are covered by their own suites.
"""

import re
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.source.canonical import (
    InvalidSourcePayload,
    canonical_payload,
)
from parishkit.stewardship.source.leases import release_source
from parishkit.stewardship.source.snapshots import reconstruct_snapshot
from parishkit.stewardship.source.version_models import (
    SnapshotUnattributed,
    SourceUnattributed,
)

from .source_builders import source_corpus
from .test_source_snapshots_postgresql import (  # noqa: F401
    prepared,
    publish,
    source_singletons,
)

pytestmark = pytest.mark.django_db(transaction=True)

ROOT = Path(__file__).resolve().parents[3]
MIGRATIONS = ROOT / "src/parishkit/stewardship/schema/migrations"
FROZEN = MIGRATIONS / "0223_unattributed_giving.sql"
EARLIER_EVIDENCE = FROZEN.with_name("0044_corpus_evidence_from_snapshot.sql")


def gift(amount, *, kind="contribution", reason="anonymous", day="2026-03-01"):
    """One unattributed payload in the synthetic corpus's fund."""
    return {
        "kind": kind,
        "fund_key": "4",
        "amount": amount,
        "effective_date": day,
        "reason": reason,
    }


def corpus_with(**records):
    """The synthetic corpus with these unattributed records instead of its own."""
    corpus = source_corpus()
    corpus["unattributed"] = records
    return corpus


def test_unattributed_giving_is_staged_promoted_and_read_back():
    """It promotes with the snapshot, counted and digested with the rest."""
    corpus = corpus_with(
        **{
            "contribution:7": gift("10.00"),
            "contribution:8": gift("2.50", reason="unlisted"),
            "pledge:9": gift("120.00", kind="pledge", day="2026-01-01"),
        }
    )
    snapshot, claim = prepared(corpus)
    assert snapshot.counts["unattributed"] == 3
    publish(snapshot, claim)
    assert reconstruct_snapshot()["unattributed"] == corpus["unattributed"]


def test_an_unchanged_record_reuses_its_payload_version():
    """Content addressing holds for the new collection too."""
    first, claim = prepared()
    publish(first, claim)
    release_source(claim)
    second, claim = prepared()
    assert SourceUnattributed.objects.count() == 1
    assert SnapshotUnattributed.objects.filter(snapshot=second).count() == 1
    assert first.content_digest == second.content_digest


def test_a_record_naming_a_fund_outside_the_snapshot_is_refused():
    """Its fund must be one of the snapshot's funds, like any giving's."""
    corpus = corpus_with(**{"contribution:7": {**gift("1.00"), "fund_key": "5"}})
    with pytest.raises(InvalidSourcePayload, match="unresolved relationship"):
        prepared(corpus)


def insert_payload(cursor, payload, **columns):
    """Insert one payload version by hand, its columns overridden by ``columns``."""
    canonical, digest = canonical_payload(payload)
    values = {
        "fund_key": payload["fund_key"],
        "kind": payload["kind"],
        "reason": payload["reason"],
        **columns,
    }
    cursor.execute(
        "INSERT INTO stewardship_source_unattributed (id,correlation_id,"
        "organization_id,source_key,digest,canonical,fund_key,kind,reason) "
        "VALUES (%s,%s,100,'contribution:1',%s,%s,%s,%s,%s)",
        [
            uuid4(),
            uuid4(),
            digest,
            canonical,
            values["fund_key"],
            values["kind"],
            values["reason"],
        ],
    )


@pytest.mark.parametrize(
    "payload,columns,message",
    [
        # The payload guard checks each column against the payload.
        (gift("1.00"), {"kind": "pledge"}, "differs from its payload"),
        (gift("1.00"), {"reason": "unlisted"}, "differs from its payload"),
        (gift("1.00"), {"fund_key": "9"}, "differs from its payload"),
        # The closing checks refuse a value outside the vocabulary.
        ({**gift("1.00"), "kind": "gift"}, {}, "source_unattributed_kind"),
        ({**gift("1.00"), "reason": "lost"}, {}, "source_unattributed_reason"),
    ],
)
def test_sql_refuses_a_record_whose_columns_or_values_are_wrong(
    payload, columns, message
):
    """Raw writes cannot store a record the loader could not."""
    with (
        pytest.raises(IntegrityError, match=message),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        insert_payload(cursor, payload, **columns)


def test_stored_records_are_immutable_outside_compaction():
    """Neither the payload nor its membership changes or goes once promoted."""
    snapshot, claim = prepared()
    publish(snapshot, claim)
    for statement in (
        "UPDATE stewardship_source_unattributed SET reason='unlisted'",
        "DELETE FROM stewardship_source_unattributed",
        "UPDATE stewardship_snapshot_unattributed SET source_key='x'",
        "DELETE FROM stewardship_snapshot_unattributed",
    ):
        with (
            pytest.raises(DatabaseError),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            cursor.execute(statement)
    assert SnapshotUnattributed.objects.count() == 1


def function(text, name):
    """``name``'s CREATE OR REPLACE FUNCTION statement in a frozen file.

    It ends at the dollar quote its body opened with (``$$`` or ``$_$``),
    followed by ";".
    """
    start = text.index(f"CREATE OR REPLACE FUNCTION public.{name}(")
    quote = re.compile(r"\bAS\s+(\$\w*\$)").search(text, start)[1] + ";"
    return text[start : text.index(quote, start) + len(quote)]


def earlier_body(name):
    """``name``'s definition before 0223: 0044's evidence, else the old list."""
    if name == "stewardship_source_corpus_evidence":
        return function(EARLIER_EVIDENCE.read_text(encoding="utf-8"), name)
    current = function(FROZEN.read_text(encoding="utf-8"), name)
    if name == "stewardship_source_membership_guard":
        branch = current.index("    WHEN 'stewardship_source_unattributed' THEN")
        return current[:branch] + current[current.index("    ELSE", branch) :]
    return current.replace(",'unattributed') THEN", ") THEN")


@pytest.mark.parametrize(
    "change",
    [
        *(
            ("function", name)
            for name in (
                "stewardship_source_membership_guard",
                "stewardship_source_corpus_evidence",
                "stewardship_setup_disposable_payload_v1",
            )
        ),
        (
            "statement",
            "DROP TRIGGER source_unattributed_payload "
            "ON stewardship_source_unattributed",
        ),
        (
            "statement",
            "DROP TRIGGER snapshot_unattributed_membership "
            "ON stewardship_snapshot_unattributed",
        ),
        (
            "statement",
            "ALTER TABLE stewardship_source_unattributed "
            "DROP CONSTRAINT source_unattributed_reason",
        ),
        ("statement", "GRANT SELECT ON stewardship_source_unattributed TO PUBLIC"),
        ("statement", "DROP TABLE stewardship_snapshot_unattributed"),
    ],
)
def test_the_migration_check_refuses_what_it_did_not_install(change):
    """The DO block passes the installed schema and refuses each earlier
    definition, a missing guard or check, a PUBLIC grant and a missing table."""
    text = FROZEN.read_text(encoding="utf-8")
    check = text[text.index("DO $check$") : text.index("$check$;") + len("$check$;")]
    kind, value = change
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(check)
        with pytest.raises(DatabaseError, match="Migration 0223"), transaction.atomic():
            cursor.execute(earlier_body(value) if kind == "function" else value)
            cursor.execute(check)
        cursor.execute(check)
        transaction.set_rollback(True)


def test_the_frozen_file_runs_again_whole():
    """The users-swap tests run it again once its tables are dropped, and
    again over them: both leave the same installed schema."""
    text = FROZEN.read_text(encoding="utf-8")
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(text)
        cursor.execute(
            "DROP TABLE stewardship_snapshot_unattributed, "
            "stewardship_source_unattributed"
        )
        cursor.execute(text)
        transaction.set_rollback(True)
