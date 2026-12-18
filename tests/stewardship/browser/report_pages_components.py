"""The last Parish data pages on the converted base (#3072, A6 slice 4).

Past campaigns, a latest-data export's page and the four worklists' refusal
pages, in the states ``test_report_pages_converted.py`` reads. Past
campaigns' own states are ``past_campaign_components``'; here only the one
it cannot serve by GET: the page as the view answers a file too large to
review (400), its file field marked. The latest-data export (exact_ui.py,
``report-exact.html``) waits behind a named task, has failed with Retry
until a time, is ready, and is locked by other campaign work, Retry and
Cancel then unavailable. Each refusal page is its view's own answer (the
module's ``_error``), drawn without the request as the view draws it, at
each status it gives: an outage (503) and a bad request (400); the
Additional information page also with an item to reload and for a reused
export form (409). Every figure and name is invented.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.jobs.queue_wait import QueueWait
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
# A latest-data export's page in each state (exact_ui.py).
EXACT_WAITING = "/report-exact-waiting"
EXACT_FAILED = "/report-exact-failed"
EXACT_READY = "/report-exact-ready"
EXACT_LOCKED = "/report-exact-locked"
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
    now = datetime(2054, 10, 12, 14, 5, tzinfo=UTC)
    job = SimpleNamespace(
        pk=UUID(int=3073),
        format="xlsx",
        population_scope="current",
        through_date=now.date(),
        timezone_configuration=SimpleNamespace(timezone="America/New_York"),
        browser_timezone="America/Los_Angeles",
        created_at=now,
    )

    def exact(status, **values):
        """The latest-data export's page with ``status`` and ``values``."""
        page = {
            "admin_chrome": admin,
            "job": job,
            "status": status,
            "source": {"generation": 3, "promoted_at": now - timedelta(hours=2)},
            "mutable": True,
            "retry_key": UUID(int=3074),
            "can_cancel": False,
            "report_url": "/participation?scope=current",
        }
        html = render_to_string(
            "stewardship/report-exact.html", context | page | values
        )
        return "text/html", html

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
        EXACT_WAITING: exact(
            {"state": "queued"},
            can_cancel=True,
            wait=QueueWait(
                now - timedelta(minutes=3),
                "3 minutes",
                "the ParishSoft update",
                now - timedelta(minutes=4),
            ),
        ),
        EXACT_FAILED: exact(
            {"state": "failed", "expires_at": (now + timedelta(days=1)).isoformat()}
        ),
        EXACT_READY: exact({"state": "succeeded", "export_id": UUID(int=3075)}),
        EXACT_LOCKED: exact(
            {"state": "failed", "expires_at": (now + timedelta(days=1)).isoformat()},
            mutable=False,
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
