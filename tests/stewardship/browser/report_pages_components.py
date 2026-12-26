"""The last Parish data pages on the converted base (#3072, A6 slice 4).

Past campaigns and the four worklists' refusal pages, in the states
``test_report_pages_converted.py`` reads. Past campaigns' own states are
``past_campaign_components``'; here only the one it cannot serve by GET: the
page as the view answers a file too large to review (400), its file field
marked. Each refusal page is its view's own answer (the module's
``_error``), drawn without the request as the view draws it, at
each status it gives: an outage (503) and a bad request (400); the
Additional information page also with an item to reload and for a reused
export form (409). Every figure and name is invented.
"""

from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.reports import (
    census_change_views,
    information_views,
    limitation_views,
    pledge_review_views,
)
from parishkit.stewardship.reports import past_campaign_views as past_views

from . import past_campaign_components as past

CAMPAIGN = UUID(int=3072)
# Past campaigns as the view answers a file too large to review.
PAST_TOO_LARGE = f"{past.PAGE}-file-too-large"
# Each refusal page: path -> (its heading, the level of its one notice).
REFUSALS = {
    "/census-changes-error-503": ("Census changes unavailable", "warning"),
    "/census-changes-error-400": ("Census changes unavailable", "danger"),
    "/pledges-error-503": ("Pledges unavailable", "warning"),
    "/pledges-error-400": ("Pledges unavailable", "danger"),
    "/limitations-report-error-503": ("Limitations unavailable", "warning"),
    "/limitations-report-error-400": ("Limitations unavailable", "danger"),
    "/information-error-503": ("Information request unavailable", "warning"),
    "/information-error-400-item": ("Information request unavailable", "danger"),
    "/information-error-409-bound": ("Information request unavailable", "danger"),
}


def answer(response):
    """A view's refusal page, as it answers."""
    return "text/html", response.content.decode()


def components(context, admin):
    """The pages above, by path."""
    final, partial = past.archive(2026), past.archive(2025, final=False)
    too_large = past.context_for([final, partial]) | {
        "admin_chrome": admin,
        "file_error": past_views.TOO_LARGE,
        "errors": [{"field_id": "archive-file", "message": past_views.TOO_LARGE}],
    }
    return {
        PAST_TOO_LARGE: (
            "text/html",
            render_to_string("stewardship/past-campaigns.html", context | too_large),
        ),
        "/census-changes-error-503": answer(
            census_change_views._error(CAMPAIGN, status=503)
        ),
        "/census-changes-error-400": answer(
            census_change_views._error(CAMPAIGN, status=400)
        ),
        "/pledges-error-503": answer(pledge_review_views._error(status=503)),
        "/pledges-error-400": answer(pledge_review_views._error(status=400)),
        "/limitations-report-error-503": answer(
            limitation_views._error(CAMPAIGN, status=503)
        ),
        "/limitations-report-error-400": answer(
            limitation_views._error(CAMPAIGN, status=400)
        ),
        "/information-error-503": answer(
            information_views._error(CAMPAIGN, status=503)
        ),
        "/information-error-400-item": answer(
            information_views._error(CAMPAIGN, item_id=UUID(int=3076), status=400)
        ),
        "/information-error-409-bound": answer(
            information_views._error(CAMPAIGN, status=409, bound=True)
        ),
    }
