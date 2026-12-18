"""Admin refusals at their levels (#3100), for the browser tests.

Each error page is its view's own answer (the module's ``_error``), drawn
as the view draws it: without the request, so a classic page stands bare in
the classic base and a converted one in the converted base. The Admin
portal's typed error page is the browser-error middleware's answer to a
person opening an Admin address; the portal's page while a restore is
reviewed is the access gate's answer. Integration settings, a classic
page, shows a failed full ParishSoft reload, a late full refresh, and one
held during a Family send; Refresh from ParishSoft, a converted page, the
held one too. The fixture server answers every path with 200; the
statuses are test_refusal_levels.py's.
"""

from datetime import timedelta
from uuid import UUID

from django.template.loader import render_to_string
from django.test import RequestFactory

from parishkit.stewardship.accounts import access_gate
from parishkit.stewardship.accounts.integration_forms import IntegrationForm
from parishkit.stewardship.reports import (
    census_change_views,
    comparison_export_views,
    export_ui,
    financial_views,
    information_views,
    pledge_review_views,
)
from parishkit.stewardship.source.data_age import Connection
from parishkit.stewardship.source.refresh_status import FullRefreshStatus
from parishkit.stewardship.web import error_pages
from parishkit.stewardship.web.contracts import (
    ErrorCode,
    FieldError,
    validation_response,
)

CAMPAIGN = UUID(int=3100)
PAGE = {"HTTP_ACCEPT": "text/html", "HTTP_SEC_FETCH_MODE": "navigate"}
# Fixture path -> (the page's heading, the level its notice is drawn at,
# whether the page is classic).
PAGES = {
    "/refusal-census-503": ("Census changes unavailable", "warning", False),
    "/refusal-census-400": ("Census changes unavailable", "danger", False),
    "/refusal-pledges-503": ("Pledges unavailable", "warning", False),
    "/refusal-information-bound": ("Information request unavailable", "danger", False),
    # The Admin error and availability pages, converted since #3076.
    "/refusal-admin-503": ("Temporarily unavailable", "warning", False),
    "/refusal-admin-400": ("Check your entries", "danger", False),
    "/refusal-financial-503": ("Financial stewardship unavailable", "warning", False),
    "/refusal-financial-400": ("Financial stewardship unavailable", "danger", False),
    "/refusal-comparison-409": (
        "Campaign comparison download unavailable",
        "danger",
        False,
    ),
    "/refusal-export-busy": ("Export action unavailable", "warning", False),
    "/refusal-availability-maintenance": (
        "The site is being restored",
        "warning",
        False,
    ),
    # Outside the mapping: a prerequisite's warning, drawn the same way.
    "/refusal-setup-unavailable": ("This setup page is not available", "warning", True),
}
INTEGRATION = "/refusal-integration-reload-failed"
# A full refresh past its due time: late (a warning) on Integration
# settings, and held during a Family send (information) there and on
# Refresh from ParishSoft, a converted page.
INTEGRATION_LATE = "/refusal-integration-late"
INTEGRATION_HELD = "/refusal-integration-held"
REFRESH_HELD = "/refusal-source-refresh-held"


def admin_error(code, status):
    """The Admin portal's typed error page, as the middleware answers it."""
    request = RequestFactory().get("/admin/files", **PAGE)
    original = validation_response([FieldError(code)], status=status)
    response = error_pages.BrowserErrorMiddleware(lambda _: original)(request)
    assert response.status_code == status
    return response.content.decode()


def answer(response, status):
    """A view's refusal, checked to carry ``status``."""
    assert response.status_code == status
    return response.content.decode()


def components(context, admin):
    """Each refusal page, and Integration settings with a failed reload."""
    now = context["server_now"]
    export_request = RequestFactory().post("/admin/reports/exports/", **PAGE)
    pages = {
        "/refusal-census-503": answer(
            census_change_views._error(CAMPAIGN, status=503), 503
        ),
        "/refusal-census-400": answer(
            census_change_views._error(CAMPAIGN, status=400), 400
        ),
        "/refusal-pledges-503": answer(pledge_review_views._error(status=503), 503),
        "/refusal-information-bound": answer(
            information_views._error(CAMPAIGN, status=409, bound=True), 409
        ),
        "/refusal-admin-503": admin_error(ErrorCode.UNAVAILABLE, 503),
        "/refusal-admin-400": admin_error(ErrorCode.INVALID, 400),
        "/refusal-financial-503": answer(
            financial_views._error(CAMPAIGN, status=503), 503
        ),
        "/refusal-financial-400": answer(
            financial_views._error(CAMPAIGN, status=400), 400
        ),
        "/refusal-comparison-409": answer(
            comparison_export_views._error(status=409), 409
        ),
        "/refusal-export-busy": answer(
            export_ui._error(
                export_request, request_id=CAMPAIGN, status=503, busy=True
            ),
            503,
        ),
        "/refusal-availability-maintenance": answer(
            access_gate.status_page(
                RequestFactory().get("/admin/", **PAGE), kind="maintenance", admin=True
            ),
            503,
        ),
        # Bare, as the error pages above: no page-wide notices.
        "/refusal-setup-unavailable": render_to_string(
            "stewardship/setup-unavailable.html",
            {"message": "Setup is temporarily unavailable. Try again in a moment."},
        ),
        # ParishSoft's settings, signed in, after a full reload failed: the
        # failure notice with its Run a full refresh now button.
        INTEGRATION: integration(
            context,
            admin,
            FullRefreshStatus(
                now - timedelta(hours=26),
                now - timedelta(hours=2),
                False,
                UUID(int=3102),
                full_started_at=now - timedelta(hours=26, minutes=7),
                data_as_of=now - timedelta(hours=26, minutes=7),
                connection=Connection("working", now),
                next_full_at=now + timedelta(hours=6),
            ),
        ),
        INTEGRATION_LATE: integration(context, admin, overdue(now)),
        INTEGRATION_HELD: integration(context, admin, overdue(now, held=True)),
        REFRESH_HELD: render_to_string(
            "stewardship/source-refresh.html",
            context
            | {"admin_chrome": admin}
            | {
                "full_refresh": overdue(now, held=True),
                "pending": {"running": False, "waiting": False},
                "request_key": UUID(int=3103),
                "lateness_minutes": 30,
            },
        ),
    }
    return {path: ("text/html", body) for path, body in pages.items()}


def overdue(now, *, held=False):
    """A full refresh due two hours ago: late, or held while a Family send
    runs (until an hour from now)."""
    return FullRefreshStatus(
        now - timedelta(hours=4),
        None,
        False,
        full_started_at=now - timedelta(hours=4, minutes=7),
        data_as_of=now - timedelta(hours=4, minutes=7),
        connection=Connection("working", now),
        overdue_at=now - timedelta(hours=2),
        out_of_date=True,
        late_minutes=120,
        held_for_send=held,
        resume_at=now + timedelta(hours=1) if held else None,
    )


def integration(context, admin, full_refresh):
    """ParishSoft's settings page, signed in, with ``full_refresh``."""
    return render_to_string(
        "stewardship/integration-settings.html",
        context
        | {"admin_chrome": admin}
        | {
            "target": "parishsoft",
            "label": "ParishSoft",
            "summary": None,
            "credential": None,
            "form": IntegrationForm(
                "parishsoft",
                initial={"organization_id": 12345, "base_digest": "a" * 64},
            ),
            "refresh_key": UUID(int=3101),
            "full_refresh": full_refresh,
        },
    )
