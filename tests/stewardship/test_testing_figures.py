"""A Testing report email's figures and how its snapshot keeps them (#3151).

The calculation and the reads run on PostgreSQL in
``database/test_testing_report_emails_postgresql.py``; this covers the parts
that need no database: whose responses a scope reads, the kept days' round
trip, and a Testing email drawing its funnel.
"""

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from parishkit.stewardship.reports.participation import ParticipationDay
from parishkit.stewardship.reports.report_blocks.compiler import (
    capture_report,
    compile_report,
)
from parishkit.stewardship.reports.report_document import ReportDocument
from parishkit.stewardship.reports.report_email_capture import answers_scope
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.reports.testing_figures import kept_days, kept_document

from .response_samples import metrics

CAMPAIGN, EPOCH = UUID(int=1), UUID(int=2)
TESTING = ResponseScope(CAMPAIGN, "testing", EPOCH)
PROMOTED = datetime(2026, 10, 5, 12, tzinfo=UTC)
PROJECTION = SimpleNamespace(
    name="Annual campaign",
    timezone="America/New_York",
    values={"financial": {}},
    end_date=date(2026, 10, 31),
)


def test_a_scope_reads_one_rehearsals_responses_or_the_live_ones():
    """Production's filter is the one it always had; a Testing scope names its
    rehearsal, never every Testing response. A preparation's scope is its own
    mode and rehearsal."""
    assert ResponseScope(CAMPAIGN).answers == {"mode": "live"}
    assert TESTING.answers == {"mode": "test", "rehearsal_epoch_id": EPOCH}
    row = SimpleNamespace(
        campaign_id=CAMPAIGN, mode="testing", rehearsal_epoch_id=EPOCH
    )
    assert answers_scope(row) == TESTING


def days():
    """Two campaign days: one with a pledge total, one whose total is unknown."""
    first = ParticipationDay(
        date(2026, 10, 6), 1, 1, 5, 3, PROMOTED, True, True, Decimal("1234.50")
    )
    return first, replace(
        first,
        local_date=date(2026, 10, 7),
        cumulative_responses=2,
        pledge_available=False,
        pledge_total=None,
    )


def test_kept_days_give_the_saved_copy_the_same_figures():
    """The days survive the snapshot's JSON exactly, and the document they
    make names the rehearsal, since there is no fact generation."""
    source = SimpleNamespace(days=days())
    kept = json.loads(json.dumps(kept_days(source)))
    document = kept_document(
        kept, TESTING, PROJECTION, watermark=7, parish_name="Parish", at=PROMOTED
    )
    assert document.days == days()
    assert (document.first_date, document.last_date) == (
        date(2026, 10, 6),
        date(2026, 10, 7),
    )
    assert document.fact_set_id == EPOCH and document.financial_enabled
    with pytest.raises(ValueError, match="unknown fields"):
        kept_document(
            [{**kept[0], "name": "x"}],
            TESTING,
            PROJECTION,
            watermark=7,
            parish_name="Parish",
            at=PROMOTED,
        )


def test_a_testing_email_draws_its_funnel():
    """A Testing report's funnel is drawn and kept as a Production one's is,
    with no note in its place; its entry also says whose answers it counted."""
    blocks = [{"block": "response_funnel", "version": 1, "options": {}}]
    document = ReportDocument(
        send_id=uuid4(),
        name="Weekly report",
        as_of="send_time",
        as_of_at=PROMOTED,
        campaign_timezone="America/New_York",
        mode="testing",
        funnel=metrics(),
    )
    production = replace(document, mode="production")
    (kept,), (live,) = (capture_report(item, blocks) for item in (document, production))
    assert "answers" not in live and kept == live | {"answers": "testing"}
    drawn, live = (
        compile_report(
            item,
            ["response_funnel"],
            public_origin="https://parish.example",
            copy_path=item.report_path,
        )
        for item in (document, production)
    )
    assert "Response funnel" in drawn.html and "Submitted" in drawn.text
    assert (drawn.html, drawn.text) == (live.html, live.text)
    assert "leave out the response funnel" not in drawn.html + drawn.text
