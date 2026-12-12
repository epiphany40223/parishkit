"""A synthetic participation chart document for the report tests."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from parishkit.stewardship.reports.participation import (
    ParticipationDay,
    ParticipationDocument,
)


def document():
    """Fixed identities and a DST weekend make accidental clock/zone changes visible."""
    source = datetime(2026, 11, 2, 5, tzinfo=UTC)
    return ParticipationDocument(
        campaign_id=UUID(int=1),
        fact_set_id=UUID(int=2),
        parish_name="Example Parish",
        campaign_name="Annual stewardship",
        population_scope="historical",
        campaign_timezone="America/New_York",
        browser_timezone="America/Los_Angeles",
        source_generation=3,
        source_as_of=source,
        submission_watermark=1001,
        requested_at=source,
        first_date=date(2026, 10, 31),
        last_date=date(2026, 11, 2),
        financial_enabled=True,
        days=tuple(
            ParticipationDay(
                local_date=date(2026, 10, 31) + timedelta(days=index),
                first_responses=1,
                cumulative_responses=index + 1,
                cohort_denominator=1234,
                source_generation=index + 1,
                source_as_of=source - timedelta(days=2 - index),
                population_available=True,
                pledge_available=True,
                pledge_total=Decimal(f"{index + 1}234.56"),
            )
            for index in range(3)
        ),
    )
