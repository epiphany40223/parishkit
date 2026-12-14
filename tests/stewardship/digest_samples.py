"""A synthetic daily digest, response funnel and dashboard context for tests."""

from dataclasses import replace
from types import SimpleNamespace
from uuid import UUID

from parishkit.stewardship.reports.chart_specs import participation_chart
from parishkit.stewardship.reports.daily_digest import DailyDigestDocument
from parishkit.stewardship.reports.digest_presentation import (
    participation_table_context,
)
from parishkit.stewardship.reports.money import MoneyAmount
from parishkit.stewardship.reports.participation import SCOPE_CHOICE_LABEL, SCOPE_LABELS
from parishkit.stewardship.reports.response_dashboard import funnel_panels
from parishkit.stewardship.reports.statistics import (
    CampaignStatistics,
    PopulationStatistics,
)
from parishkit.stewardship.reports.unattributed_giving import UnattributedTotal
from parishkit.stewardship.reports.workspace import ReportQuery
from parishkit.stewardship.reports.workspace_views import (
    daily_table,
    scope_links,
    statistics_panel,
)

from .participation_samples import document as participation
from .response_samples import metrics


def document():
    """Different historical/current totals expose accidental population mixing."""
    chart = participation()
    chart = replace(chart, browser_timezone=chart.campaign_timezone)
    statistics = CampaignStatistics(
        campaign_id=chart.campaign_id,
        configuration_id=UUID(int=3),
        observed_at=chart.requested_at,
        source_id=UUID(int=4),
        source_generation=chart.source_generation,
        source_as_of=chart.source_as_of,
        submission_watermark=chart.submission_watermark,
        active=PopulationStatistics(1000, 2345, 900, 800, 2, MoneyAmount(223456)),
        financial_enabled=True,
        financial=None,
        giving=None,
        comparison_pledge_all=MoneyAmount(100000),
        # The line beside it (#2922): anonymous pledges and pledges naming a
        # Family or Member the data does not list.
        comparison_unattributed=UnattributedTotal(
            {"anonymous": 120000, "unlisted": 30050},
            {"anonymous": 3, "unlisted": 1},
        ),
        # The historical cohort's own figures (#2324): every Family ever in
        # the campaign, so they differ from the current ones.
        cohort=PopulationStatistics(1010, 2350, 905, 805, 3, MoneyAmount(233456)),
    )
    return DailyDigestDocument(UUID(int=5), chart, statistics, (chart.last_date,))


def funnel_metrics():
    """A funnel as response_metrics returns it, without the rows behind it."""
    from datetime import UTC, datetime

    from parishkit.stewardship.reports.response_metrics import (
        LINK_FOLLOWED_NOTE,
        ResponseMetrics,
        ResponseScope,
        Stage,
    )

    counts = (
        ("invited", 1000),
        ("link_followed", 640),
        ("form_opened", 512),
        ("progressed", 480),
        ("submitted", 401),
    )
    return ResponseMetrics(
        scope=ResponseScope(UUID(int=1)),
        as_of=datetime(2026, 11, 3, 5, tzinfo=UTC),
        timezone="America/New_York",
        grain="hour",
        families=(),
        stages=tuple(
            Stage(key, count, LINK_FOLLOWED_NOTE if key == "link_followed" else "")
            for key, count in counts
        ),
        skipped_responded=12,
        submitted_uninvited=3,
        submitted_again=7,
        activity=(),
        sends=(),
    )


def page_context(query=None, funnel=..., *, testing=False, value=None, read=True):
    """The context the view gives the template, from synthetic values.

    ``funnel`` is the mode's metrics (None: the rehearsal ended while the
    page was read; by default the chart tests' metrics). ``testing`` is a
    site in Testing mode with a rehearsal (#2324), whose export form names
    the rehearsal instead of a stored calculation (#3151). With ``read``
    False the statistics and the daily chart could not be read: the funnel
    alone, for the caller to say why.
    """
    query = query or ReportQuery()
    value = value or document()
    chart = value.participation
    campaign = SimpleNamespace(
        pk=chart.campaign_id,
        active_configuration=SimpleNamespace(
            name=chart.campaign_name, values=SimpleNamespace(modules=["financial"])
        ),
        state="active",
    )
    context = {
        "campaign": campaign,
        "query": query,
        "testing": testing,
        "rehearsal": UUID(int=11) if testing else None,
        "metrics": None,
        "scope_choice_label": SCOPE_CHOICE_LABEL,
        "scope_labels": SCOPE_LABELS,
        "scope_label": SCOPE_LABELS[query.scope],
    }
    funnel = metrics() if funnel is ... else funnel
    if funnel is not None:
        context |= funnel_panels(funnel)
    if not read:
        return context
    presented = participation_table_context(chart)
    return context | {
        **presented,
        "scope_links": scope_links(query),
        "selection": SimpleNamespace(updating=False, expected=True),
        "statistics": value.statistics,
        **statistics_panel(value.statistics, query.scope),
        "export_key": UUID(int=10),
        "export_allowed": True,
        "row_count": len(chart.days),
        **daily_table(chart, presented, query),
        "daily_chart": participation_chart(chart),
    }
