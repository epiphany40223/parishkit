"""Synthetic financial configuration/coverage fixtures; no provider credentials."""

from datetime import date, timedelta
from uuid import UUID

CAMPAIGN = UUID("11111111-1111-4111-8111-111111111111")


def configuration():
    """One upcoming period and an explicitly different comparison fund mapping."""
    return {
        "name": "Synthetic campaign",
        "year_label": None,
        "timezone": "America/New_York",
        "start_date": "2054-10-01",
        "end_date": "2054-10-31",
        "modules": ["financial"],
        "ministry_duids": [],
        "financial": {
            "start": "2055-01-01",
            "end": "2055-12-31",
            "comparison_start": "2026-01-01",
            "comparison_end": "2026-12-31",
            "fund_duids": [4],
            "comparison_fund_duids": [9],
            "overlap_confirmed": False,
        },
        "share_options": [],
        "content_versions": {},
        "additional_information": False,
    }


def cursor(definition, *, read=None):
    """A full giving observation retained through a later Family-only delta.

    ``read`` is the day the giving was read (ISO), October 15, 2026 when None;
    the delta is a day later.
    """
    digest = definition.window.digest
    read = read or "2026-10-15"
    later = (date.fromisoformat(read) + timedelta(days=1)).isoformat()
    return {
        "schema": "source-refresh-v1",
        "window_digest": digest,
        "full_snapshot_id": "22222222-2222-4222-8222-222222222222",
        "full_started_at": f"{read}T04:00:00+00:00",
        "watermark": f"{later}T04:00:00+00:00",
        "load": {
            "schema": "source-load-v1",
            "window_digest": digest,
            "as_of_date": later,
            "giving_as_of_date": read,
        },
    }


def record(amount="1.00", **changes):
    """Only Family-level canonical giving fields, not raw provider transactions."""
    return {
        "schema_version": 1,
        "family_key": "1",
        "fund_key": "9",
        "amount": amount,
        "effective_date": "2026-10-01",
        **changes,
    }
