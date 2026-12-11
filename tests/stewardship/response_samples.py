"""Synthetic response funnel rows and metrics for the report tests."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from parishkit.stewardship.jobs.send_history import SendKey
from parishkit.stewardship.reports.response_metrics import (
    FamilyResponse,
    ResponseMetrics,
    ResponseScope,
    SendMarker,
    activity_series,
    stage_counts,
)

# 2026-10-03 10:00 New York (EDT), the launch morning.
START = datetime(2026, 10, 3, 14, tzinfo=UTC)


def family(duid, *stages, invited=True, skipped=False, submissions=None):
    """A Family that reached ``stages`` (prefixes of the funnel after invited).

    Each later stage is one minute after the one before it; ``submissions``
    defaults to one when the Family submitted.
    """
    reached = {}
    at = START + timedelta(minutes=duid)
    for stage in ("link_at", "form_at", "progress_at", "submitted_at"):
        reached[stage] = at if stage[:-3] in stages else None
        at += timedelta(minutes=1)
    submitted = reached["submitted_at"] is not None
    return FamilyResponse(
        family_id=uuid4(),
        family_duid=duid,
        invited_at=START if invited else None,
        skipped_responded=skipped,
        submissions=(1 if submitted else 0) if submissions is None else submissions,
        **reached,
    )


ROWS = (
    family(1, "link", "form", "progress", "submitted", submissions=2),
    family(2, "link", "form", "progress", "submitted"),
    family(3, "link"),
    family(4, "link", "form"),
    family(5, "link", "form", "submitted", invited=False, skipped=True),
    family(6, invited=False),
)


NEW_YORK = "America/New_York"


def metrics(families=ROWS, *, grain="hour", sends=True):
    """Synthetic metrics over the response-metrics test rows."""
    scope = ResponseScope(uuid4())
    return ResponseMetrics(
        scope=scope,
        as_of=START + timedelta(days=1),
        timezone=NEW_YORK,
        grain=grain,
        families=families,
        stages=stage_counts(families),
        skipped_responded=0,
        submitted_uninvited=0,
        submitted_again=1,
        activity=activity_series(families, ZoneInfo(NEW_YORK), grain),
        sends=(
            (
                SendMarker(
                    SendKey(uuid4(), uuid4(), "production", 1),
                    "initial",
                    "Invitation",
                    START - timedelta(minutes=5),
                    len(families),
                    START - timedelta(minutes=4),
                    START,
                ),
                SendMarker(
                    SendKey(uuid4(), uuid4(), "production", 1),
                    "reminder",
                    "Reminder 1",
                    START + timedelta(hours=20),
                    0,
                    None,
                    None,
                ),
            )
            if sends
            else ()
        ),
    )
