"""One exact-generation document loader shared by interactive and export readers."""

from dataclasses import replace

from parishkit.stewardship.campaigns.models import CampaignConfiguration
from parishkit.stewardship.source.snapshot_models import SourceSnapshot
from parishkit.stewardship.source.snapshot_names import refresh_starts

from .inputs import DAY_FIELDS
from .participation import ParticipationDay, ParticipationDocument


def participation_document(
    facts, *, parish_name, browser_timezone, requested_at, summary=None
):
    """Detach one complete series while the caller retains its pin or read guard.

    Read only required source metadata, not its validation/cursor payload. The
    selected generation's configuration, not today's configuration, describes
    its name, timezone, enabled financial series and date interval.
    ``summary`` is the export's captured Response dashboard Summary
    (``participation_summary.ParticipationSummary``, #1557), or None.
    """
    projection = CampaignConfiguration.objects.get(pk=facts.timezone_configuration_id)
    source_as_of = SourceSnapshot.objects.values_list("promoted_at", flat=True).get(
        pk=facts.source_id
    )
    return ParticipationDocument(
        campaign_id=facts.campaign_id,
        fact_set_id=facts.pk,
        parish_name=parish_name,
        campaign_name=projection.name,
        population_scope=facts.population_scope,
        campaign_timezone=projection.timezone,
        browser_timezone=browser_timezone,
        source_generation=facts.source_generation,
        source_as_of=source_as_of,
        submission_watermark=facts.submission_watermark,
        requested_at=requested_at,
        first_date=facts.first_date,
        last_date=facts.last_date,
        financial_enabled=projection.values.get("financial") is not None,
        days=tuple(
            ParticipationDay(**row)
            for row in facts.days.order_by("local_date").values(*sorted(DAY_FIELDS))
        ),
        summary=summary,
        end_date=projection.end_date,
    )


def with_refresh_starts(document):
    """``document`` for an export's file, which says "Source as of" (#4248).

    One query for all its days. The stored figures keep the promotion times
    that they were counted by.
    """
    generations = {day.source_generation for day in document.days}
    return replace(
        document,
        refresh_starts=refresh_starts(
            generations - {None} | {document.source_generation}
        ),
    )
