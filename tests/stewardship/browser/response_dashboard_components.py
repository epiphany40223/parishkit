"""The Response dashboard as its view renders it, from synthetic values (#477, #1537).

The page is the real template with the Admin chrome, shaped as the view
shapes it (``digest_samples.page_context``) from the
response-metrics test rows plus one Family that follows its link three hours
later, and the digest test document's statistics and daily chart. Its real
address and the addresses its choices lead to are served by
``report_components``.
"""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.template.loader import render_to_string

from parishkit.stewardship.help import rendering
from parishkit.stewardship.reports.response_metrics import (
    activity_series,
    stage_counts,
)
from parishkit.stewardship.reports.workspace import ReportQuery
from parishkit.stewardship.web.dates import using

from ..digest_samples import page_context
from ..response_samples import NEW_YORK, ROWS, START, metrics

# Batch 3 of #3196: the page drawn with its Help control.
HELP_PAGE = "/page-help/response-dashboard"


def dashboard_metrics():
    """The test metrics with one more link follow (6 for 5 invited)."""
    later = replace(
        ROWS[2], family_id=uuid4(), family_duid=9, link_at=START + timedelta(hours=3)
    )
    rows = (*ROWS, later)
    return replace(
        metrics(),
        families=rows,
        stages=stage_counts(rows),
        activity=activity_series(rows, ZoneInfo(NEW_YORK), "hour"),
    )


def components(context, admin):
    """The Production page, the Testing views and a campaign with nothing yet."""
    # Drawn in the test browser's zone, so report-v1.js has no zone to
    # apply and the page stays at its fixture address.
    # Under Including Families that left, the population the test
    # workbook's Summary was captured for (the page's default is In this
    # campaign today, #2324).
    query = ReportQuery(timezone="America/Los_Angeles", scope="historical")
    # (metrics, a site in Testing mode with a rehearsal, #2324).
    pages = {
        "/response-dashboard": (dashboard_metrics(), False),
        # Testing mode: a rehearsal that ended while the page was read, and
        # one under way.
        "/response-dashboard-testing": (None, True),
        "/response-dashboard-rehearsal": (dashboard_metrics(), True),
        # A campaign with nothing invited or followed yet.
        "/response-dashboard-empty": (metrics(families=(), sends=False), False),
    }
    # Batch 3 of #3196: the page drawn with its Help control.
    pages[HELP_PAGE] = pages["/response-dashboard"]
    helped = admin | {"page_help": rendering.topic_url("response-dashboard")}
    responses = {}
    with using("us_long"):
        for path, (value, testing) in pages.items():
            # An ended rehearsal's page could read nothing at all.
            shaped = page_context(query, value, testing=testing, read=bool(value))
            if value is None:
                shaped |= {"participation_unavailable": True}
            chrome = helped if path == HELP_PAGE else admin
            responses[path] = (
                "text/html",
                render_to_string(
                    "stewardship/response-dashboard.html",
                    context | {"admin_chrome": chrome} | shaped,
                ),
            )
    return responses
