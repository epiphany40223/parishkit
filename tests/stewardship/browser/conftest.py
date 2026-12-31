"""Serve actual shared templates/assets locally; never contact a real provider."""

import os
import time
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from threading import Thread
from types import MappingProxyType, SimpleNamespace
from uuid import UUID, uuid4

import pytest
from django import forms
from django.contrib.staticfiles import finders
from django.template import engines
from django.template.loader import render_to_string
from django.urls import reverse
from PIL import Image

from parishkit.stewardship.accounts import campaign_wizard, setup_help
from parishkit.stewardship.accounts import setup_mail_views as mail_views
from parishkit.stewardship.accounts import (
    setup_notification_views as notification_views,
)
from parishkit.stewardship.accounts.assisted_entry import FormFamily
from parishkit.stewardship.accounts.backup_key import KeyStatus, page_context
from parishkit.stewardship.accounts.branding_views import LogoUploadForm, logo_frames
from parishkit.stewardship.accounts.campaign_create_views import any_zone
from parishkit.stewardship.accounts.campaign_family_test_views import FamilyTestForm
from parishkit.stewardship.accounts.campaign_forms import (
    CampaignForm,
    CampaignSettingsForm,
    suggest_periods,
)
from parishkit.stewardship.accounts.campaign_mail_views import CampaignMailForm
from parishkit.stewardship.accounts.content_forms import ContentForm
from parishkit.stewardship.accounts.integration_credentials import (
    CredentialSummary,
)
from parishkit.stewardship.accounts.integration_forms import (
    InlineCredentialForm,
    IntegrationForm,
)
from parishkit.stewardship.accounts.ministry_views import (
    CATALOG_SORTING,
    TABS_ID,
    ministry_tabs,
)
from parishkit.stewardship.accounts.parish_views import ParishForm
from parishkit.stewardship.accounts.presence import PRESENCE_SORTING
from parishkit.stewardship.accounts.schedule_forms import (
    Schedules,
    ScheduleWindow,
    schedule_order,
)
from parishkit.stewardship.accounts.schedule_table import attach
from parishkit.stewardship.accounts.setup_branding_views import SetupLogoForm
from parishkit.stewardship.accounts.setup_confirmation_views import (
    SetupConfirmationForm,
)
from parishkit.stewardship.accounts.setup_credential_views import (
    SetupCredentialForm,
    _lookup_context,
    lookup_failure,
)
from parishkit.stewardship.accounts.setup_forms import FORMS
from parishkit.stewardship.accounts.setup_lookups import LookupStatus, Organization
from parishkit.stewardship.accounts.setup_mail_views import SetupMailForm
from parishkit.stewardship.accounts.setup_notification_views import (
    SetupNotificationForm,
)
from parishkit.stewardship.accounts.setup_slack_step import SetupSlackStepForm
from parishkit.stewardship.accounts.setup_staging import SetupElsewhere
from parishkit.stewardship.accounts.setup_views import check_page
from parishkit.stewardship.accounts.setup_wizard import BY_KEY as SETUP_STEPS
from parishkit.stewardship.accounts.setup_wizard import build as setup_wizard
from parishkit.stewardship.accounts.share_forms import (
    ShareOptions,
    default_share_options,
)
from parishkit.stewardship.campaigns.domain import Percentage
from parishkit.stewardship.help import rendering
from parishkit.stewardship.jobs.delivery_metadata import mode_split
from parishkit.stewardship.jobs.views import EVENT_SORTING, TASK_SORTING
from parishkit.stewardship.reports.chart_assets import VENDORED
from parishkit.stewardship.source.data_age import Connection
from parishkit.stewardship.source.families_lost import FamiliesLost
from parishkit.stewardship.source.refresh_status import FullRefreshStatus
from parishkit.stewardship.static_assets import shipped_bytes
from parishkit.stewardship.web.contracts import PageWindow
from parishkit.stewardship.web.security import CSP, CSP_BLOB_IMAGES
from parishkit.stewardship.web.tables import paginate, window_table
from parishkit.stewardship.web.time_entry_fields import (
    FlexibleTimeListField,
    TimeEntryInput,
)

from ..campaign_factory import campaign, financial, schedule
from ..content_factory import content
from ..schedule_rows import data_for
from ..setup_samples import wizard as final_wizard
from .admin_error_components import components as admin_error_components
from .artwork_components import POSTS as ARTWORK_POSTS
from .artwork_components import components as artwork_components
from .automation_components import POSTS as AUTOMATION_POSTS
from .automation_components import SLOW_GETS as AUTOMATION_SLOW_GETS
from .automation_components import canonical
from .automation_components import components as automation_components
from .background_components import components as background_components
from .backup_test_components import components as backup_test_components
from .backup_test_components import posts as backup_test_posts
from .branding_components import POSTS as BRANDING_POSTS
from .branding_components import components as branding_components
from .campaign_create_components import POSTS as CAMPAIGN_CREATE_POSTS
from .campaign_create_components import components as campaign_create_components
from .campaign_create_components import families_page as campaign_families_page
from .campaign_settings_components import POSTS as CAMPAIGN_SETTINGS_POSTS
from .campaign_settings_components import components as campaign_settings_components
from .campaign_setup_upload_components import POSTS as CAMPAIGN_SETUP_POSTS
from .campaign_setup_upload_components import components as campaign_setup_components
from .campaign_test_components import components as campaign_test_components
from .campaign_test_components import posts as campaign_test_posts
from .campaign_work_components import components as campaign_work_components
from .census_components import components as census_components
from .chart_components import components as chart_components
from .comparison_components import components as comparison_components
from .content_catalog_components import POSTS as CONTENT_CATALOG_POSTS
from .content_catalog_components import components as content_catalog_components
from .content_page_components import components as content_page_components
from .content_review_components import POSTS as CONTENT_REVIEW_POSTS
from .content_review_components import components as content_review_components
from .data_to_fix_components import components as data_to_fix_components
from .delivery_components import HELP_PAGES as DELIVERY_HELP_PAGES
from .delivery_components import POSTS as DELIVERY_POSTS
from .delivery_components import components as delivery_components
from .digest_components import components as digest_components
from .directory_components import components as directory_components
from .directory_components import open_form_posts
from .family_error_components import components as family_error_components
from .family_test_components import components as family_test_components
from .family_test_components import posts as family_test_posts
from .financial_components import components as financial_components
from .find_family_components import POSTS as FIND_FAMILY_POSTS
from .find_family_components import components as find_family_components
from .finish_campaign_components import components as finish_campaign_components
from .followup_components import POSTS as FOLLOWUP_POSTS
from .followup_components import components as followup_components
from .go_live_components import action_answer as go_live_action
from .go_live_components import components as go_live_components
from .go_live_families_components import components as go_live_families_components
from .held_emails_components import components as held_emails_components
from .help_components import components as help_components
from .home_overview_components import components as home_overview_components
from .home_start_components import components as home_start_components
from .home_steps_components import components as home_steps_components
from .hosted_file_components import IMAGE_TOKEN
from .hosted_file_components import POSTS as HOSTED_FILE_POSTS
from .hosted_file_components import components as hosted_file_components
from .in_place_commands_components import GONE as IN_PLACE_GONE
from .in_place_commands_components import components as in_place_commands_components
from .in_place_commands_components import posts as in_place_commands_posts
from .in_place_components import FORM as IN_PLACE_FORM
from .in_place_components import POSTS as IN_PLACE_POSTS
from .in_place_components import SLOW as IN_PLACE_SLOW
from .in_place_components import components as in_place_components
from .information_components import POSTS as INFORMATION_POSTS
from .information_components import components as information_components
from .integration_dialog_components import POSTS as INTEGRATION_DIALOG_POSTS
from .integration_dialog_components import (
    components as integration_dialog_components,
)
from .integration_gate_components import (
    components as integration_gate_components,
)
from .integration_page_components import components as integration_page_components
from .limitations_components import components as limitations_components
from .live_status_components import POSTS as LIVE_STATUS_POSTS
from .live_status_components import components as live_status_components
from .log_components import components as log_components
from .memberships_to_renew_components import (
    components as memberships_to_renew_components,
)
from .menu_components import components as menu_components
from .ministry_leaders_components import components as ministry_leaders_components
from .not_found_components import components as not_found_components
from .notice_components import components as notice_components
from .option_page_components import components as option_page_components
from .page_help_components import components as page_help_components
from .palette_components import components as palette_components
from .past_campaign_components import POSTS as PAST_CAMPAIGN_POSTS
from .past_campaign_components import components as past_campaign_components
from .pause_components import components as pause_components
from .pledges_components import components as pledges_components
from .public_pages_components import components as public_pages_components
from .publication_components import POSTS as PUBLICATION_POSTS
from .publication_components import components as publication_components
from .question_answers_components import components as question_answers_components
from .refresh_schedule_components import components as refresh_schedule_components
from .refusal_components import components as refusal_components
from .reminder_workgroup_components import POSTS as WORKGROUP_POSTS
from .reminder_workgroup_components import components as workgroup_components
from .repeat_dates_components import repeat_dates_answer
from .report_components import SLOW_GETS as REPORT_SLOW_GETS
from .report_components import components as report_components
from .report_email_copy_components import components as report_email_copy_components
from .report_email_editor_components import components as report_editor_components
from .report_emails_components import components as report_email_components
from .report_pages_components import components as report_pages_components
from .response_dashboard_components import components as dashboard_components
from .restore_review_components import components as restore_review_components
from .review_wizard_components import components as review_wizard_components
from .review_work_components import components as review_work_components
from .review_worklist_components import components as review_worklist_components
from .schedule_list_components import POSTS as SCHEDULE_LIST_POSTS
from .schedule_list_components import components as schedule_list_components
from .security_components import POSTS as SECURITY_POSTS
from .security_components import components as security_components
from .send_history_components import components as send_history_components
from .send_progress_components import components as send_progress_components
from .settings_components import POSTS as SETTINGS_POSTS
from .settings_components import components as settings_components
from .settings_components import share_preview_words
from .setup_back_path_components import components as setup_back_path_components
from .setup_backup_components import POSTS as SETUP_BACKUP_POSTS
from .setup_backup_components import components as setup_backup_components
from .setup_check_components import components as setup_check_components
from .setup_check_components import posts as setup_check_posts
from .setup_help_components import components as setup_help_components
from .setup_live_components import POSTS as SETUP_LIVE_POSTS
from .setup_live_components import components as setup_live_components
from .setup_order_components import POSTS as SETUP_ORDER_POSTS
from .setup_order_components import REDIRECTS as SETUP_ORDER_REDIRECTS
from .setup_order_components import components as setup_order_components
from .setup_signout_components import components as setup_signout_components
from .shell_components import components as shell_components
from .sign_in_components import components as sign_in_components
from .signed_in_components import POSTS as SIGNED_IN_POSTS
from .signed_in_components import components as signed_in_components
from .source_form_components import components as source_form_components
from .stepper_components import POSTS as STEPPER_POSTS
from .stepper_components import components as stepper_components
from .system_health_components import components as system_health_components
from .tabs_components import components as tabs_components
from .timeline_components import components as timeline_components
from .updates_components import POSTS as UPDATES_POSTS
from .updates_components import components as updates_components
from .upload_defaults_components import components as upload_defaults_components
from .upload_defaults_components import posts as upload_defaults_posts
from .user_components import POSTS as USER_POSTS
from .user_components import components as user_components
from .user_timeline_components import components as user_timeline_components
from .weekly_components import components as weekly_components

# The default Ministry leader roles a new campaign starts with (#922).
LEADER_ROLES = ["Chairperson", "Staff"]
NOW = datetime(2026, 9, 10, 12, tzinfo=UTC)
# Whose form an Open form session's notice names (#4352), by fixture page.
FORM_FAMILIES = {
    "named": FormFamily(12345, name="Example, Ann and Bo", envelope=1207),
    "online": FormFamily(
        12345,
        name="Example, Ann and Bo",
        envelope=1207,
        submitted_at=NOW - timedelta(days=3),
    ),
    # A long name without a break, and no envelope number.
    "staff": FormFamily(
        12345,
        name="Example-Montgomery-Featherstonehaugh / Exampleton, Ann / Bo",
        submitted_at=NOW - timedelta(days=3),
        by_staff=True,
    ),
}
# Whose session the ordinary Admin component pages are drawn for (#4061).
PAGE_USER = "00000000-0000-4000-8000-000000004061"
# A scheduled full refresh two hours past due, with none running (#510).
LATE_REFRESH = FullRefreshStatus(
    NOW - timedelta(hours=4),
    None,
    False,
    full_started_at=NOW - timedelta(hours=4, minutes=7),
    data_as_of=NOW - timedelta(hours=4, minutes=7),
    connection=Connection("working", NOW - timedelta(minutes=5)),
    overdue_at=NOW - timedelta(hours=2),
    out_of_date=True,
    late_minutes=120,
)
# One running task shared by the background page's work summary and table.
BACKGROUND_TASK = {
    "id": str(uuid4()),
    "type": "source_refresh",
    "name": "ParishSoft data refresh",
    "state": "running",
    "heartbeat_at": NOW.isoformat(),
    "created_at": NOW.isoformat(),
    "progress": {
        "phase": "fetching",
        "current": 1000,
        "total": 3000,
        "display": Percentage(1000, 3000),
    },
}
# One history row of the background-task page, and its shared-table model.
HISTORY_EVENT = {
    "version": 2,
    "at": NOW.isoformat(),
    "action": "progress",
    "state": "running",
    "progress": {
        "phase": "fetching",
        "current": 1000,
        "total": 4000,
        "display": Percentage(1000, 4000),
    },
}


# The one lookup every organization lookup page answers (#1554), so a
# test can check the form's posted lookup.
LOOKUP_ID = UUID("00000000-0000-4000-8000-000000001554")


def shipped(asset, path=None):
    """Static file ``asset`` as collect-static ships it, as text (#3109).

    Read from ``path``, or found as collectstatic would, then passed through
    ``shipped_bytes`` (whole-line comments blanked), so every browser test
    runs the bytes a phone gets, not the commented source.
    """
    path = path or finders.find(asset)
    assert path is not None, f"Required component asset is missing: {asset}"
    return shipped_bytes(asset, Path(path).read_bytes()).decode()


def lookup_page(organizations, *, state="ready", error=None):
    """The ParishSoft connection page's context for one lookup (#1554).

    ``organizations`` are (ID, name, holds Families) triples, as the page
    lists them (only while ``ready``); ``error`` is a ``failed`` lookup's
    code, shown at the key field as the view shows it.
    """
    lookup = LookupStatus(
        LOOKUP_ID,
        state,
        error,
        tuple(Organization(*item) for item in organizations),
        1,
    )
    form = lookup_failure(SetupCredentialForm("parishsoft"), lookup)
    return {"form": form} | _lookup_context(None, lookup)


def _history(events):
    """The sorted, counted history table task_page builds for these events."""
    return window_table(
        PageWindow(1, 20),
        events,
        False,
        total=(len(events), False),
        sorting=EVENT_SORTING,
        sort=EVENT_SORTING.default,
    )


# The passive status fragments the setup status pages poll (#1354); a test
# answers them with a route.
# The fixture pages whose real views ask for blob: images (their file
# fields preview the chosen image): setup's Parish logos and Parish logos.
BLOB_IMAGE_PAGES = ("/setup-branding", "/branding-settings", "/admin/parish/logos/")
SETUP_MAIL_STATUS = "/admin/setup/mail-test/status?format=status"
SETUP_SLACK_STATUS = "/admin/setup/slack-test/status?format=status"
SETUP_FINISHING_STATUS = "/admin/setup/finishing?format=status"


def finishing_context(**status):
    """The "Finishing setup" page context, built by the real step mapping."""
    from parishkit.stewardship.accounts.setup_finishing import finishing

    now = datetime.now(UTC)
    status = {
        "attempt": SimpleNamespace(state="frozen", attempt_id=uuid4()),
        "failure_code": "",
        "confirmed_at": now - timedelta(minutes=4),
        "authenticated_at": now - timedelta(minutes=1),
        "server_now": now,
        "targets": ["parishsoft", "google_workspace"],
        "source": None,
    } | status
    return status | finishing(status) | {"status_url": SETUP_FINISHING_STATUS}


@pytest.fixture(scope="session", autouse=True)
def browser_opt_in():
    """Skip before any browser, HTTP-server or npm-asset fixture is evaluated.

    Session-scoped like ``component_responses``: pytest sets up wider-scoped
    fixtures first, so a module-scoped opt-in would only skip after the
    session build had already run (#2021).
    """
    if os.environ.get("PARISHKIT_RUN_BROWSER_TESTS") != "1":
        pytest.skip("Browser component tests require PARISHKIT_RUN_BROWSER_TESTS=1.")


@pytest.fixture(scope="session", autouse=True)
def no_reviewer_name_reads():
    """The component pages have no database: their census and Limitations
    reviewers keep the addresses the rows carry (#2259), as the unit tests
    have them. The Timeline's actor pages give their ``Actor``s directly."""
    from unittest import mock

    from parishkit.stewardship.reports import census_worklist, limitation_worklist

    def none(addresses):
        """No address is a current user."""
        return {}

    with (
        mock.patch.object(census_worklist, "address_actors", none),
        mock.patch.object(limitation_worklist, "address_actors", none),
    ):
        yield


@pytest.fixture(scope="session")
def browser_processes():
    """Cache expensive startup, preserving fresh WebKit drivers and browsers."""
    from playwright.sync_api import sync_playwright

    from .process_pool import BrowserProcesses

    processes = BrowserProcesses(sync_playwright)
    try:
        yield processes
    finally:
        processes.close()


@pytest.fixture
def browser_engine(request):
    """Only opt-in tests request the session pool; baseline needs no Playwright."""
    processes = request.getfixturevalue("browser_processes")
    with processes.acquire(request.param) as browser:
        yield browser


@pytest.fixture
def page(browser_engine):
    """Each scenario has isolated browser state and an explicit non-parish zone."""
    context = browser_engine.new_context(
        timezone_id="America/Los_Angeles", reduced_motion="reduce"
    )
    page = context.new_page()
    yield page
    context.close()


class TimeListForm(forms.Form):
    """A list of times (#631), as a page with a time list field draws it.

    No Admin page lists times since the refresh schedule editor (#632), but
    the shared time entry still reads lists; this test-only form keeps its
    browser checks on a real field.
    """

    times = FlexibleTimeListField(
        label="Times",
        initial=["02:00"],
        required=False,
        max_length=256,
        blank=["02:00"],
        max_times=8,
        widget=TimeEntryInput(attrs={"placeholder": "2am, 14:00"}),
    )


def refused_refresh_times():
    """The time list posted with a time the server refused."""
    form = TimeListForm({"times": "02:00, 25:00"})
    assert not form.is_valid()
    return form


def invalid_schedule_data(emails):
    """A posted blank row the server refused: an invitation dated after the
    campaign (October 2054)."""
    return {
        "schedules-TOTAL_FORMS": "1",
        "schedules-INITIAL_FORMS": "0",
        "schedules-0-kind": "initial",
        "schedules-0-date": "2054-11-15",
        "schedules-0-time": "09:00:00",
        "schedules-0-template_version": emails[0]["id"],
    }


def refused_time_data(emails):
    """A posted new invitation whose send time cannot be read."""
    return {
        "schedules-TOTAL_FORMS": "1",
        "schedules-INITIAL_FORMS": "0",
        "schedules-0-kind": "initial",
        "schedules-0-date": "2054-10-01",
        "schedules-0-time": "25:00",
        "schedules-0-template_version": emails[0]["id"],
    }


# Between the fixture campaign's initial invitation (October 1, 2054) and
# its reminders, so the table shows a past send next to upcoming ones.
SCHEDULE_TABLE_NOW = datetime(2054, 10, 5, 12, tzinfo=UTC)


def schedule_page(
    owner,
    previous,
    *,
    templates=(),
    summary=None,
    data=None,
    now=SCHEDULE_TABLE_NOW,
    test_mail=True,
):
    """Dates and mail schedules as its view renders it, table rows included.

    ``summary`` stands in for the work counts by schedule ID that the view
    reads from the database (schedule_preview.work_summary). With ``data``
    the formset is bound and validated, as after a refused preview.
    ``test_mail`` false is a live campaign, which admits no test mail (#923).
    Send times are the browser's (#558); a bound post was typed in the
    campaign's own zone, so its values read as they always have.
    """
    schedules = Schedules(
        data,
        previous=previous,
        templates=list(templates),
        campaign_id=owner["id"],
        campaign=owner["values"],
        prefix="schedules",
        email_links=True,
        test_mail=test_mail,
        browser_times=True,
        zone="" if data is None else owner["values"]["timezone"],
        now=now,
    )
    if data is not None:
        schedules.is_valid()
    return {
        "campaign": {"pk": owner["id"], "active_configuration": owner["values"]},
        "window": ScheduleWindow(
            previous=owner["values"], editable=True, prefix="window"
        ),
        "schedules": schedules,
        "schedule_rows": attach(schedules, owner["values"], summary or {}, now),
        "base_digest": "a" * 64,
        "editable": True,
    }


def table_schedules(owner, emails):
    """A sent invitation and two upcoming reminders.

    They are listed out of sending order, and each sends a real saved email
    of its type, so every editor's email list holds its saved choice.
    """
    by_kind = {row["values"]["slot"]: row for row in emails}

    def saved(kind, **values):
        """A saved schedule of ``kind`` that sends that type's email."""
        email = by_kind[kind]
        return schedule(
            owner["id"],
            kind=kind,
            template_version=email["id"],
            subject=email["values"]["subject"],
            **values,
        )

    return [
        saved("reminder", date="2054-10-20"),
        saved("initial"),
        saved("reminder", date="2054-10-10"),
    ]


# The date-change review shows and takes send times in the browser's zone
# (#558), as its view draws it: browser mode, at a fixed current instant.
REVIEW_BROWSER_TIMES = {
    "browser_times": True,
    "now": datetime(2054, 9, 1, 12, tzinfo=UTC),
}


# The /schedule-dates-dst page's campaign, saved schedules and emails, for
# its browser test to post back through the same formset (#558).
REVIEW_DST = {}


def review_dst_schedules(owner, emails):
    """An invitation and two reminders either side of London's DST change.

    London leaves summer time on October 25, 2054, a week before New York,
    so the 9:00 AM New York reminders show as 14:00 on the 24th and 13:00 on
    the 26th in a London browser.
    """
    by_kind = {row["values"]["slot"]: row for row in emails}

    def saved(kind, **values):
        """A saved schedule of ``kind`` that sends that type's email."""
        email = by_kind[kind]
        return schedule(
            owner["id"],
            kind=kind,
            template_version=email["id"],
            subject=email["values"]["subject"],
            **values,
        )

    return [
        saved("initial"),
        saved("reminder", date="2054-10-24"),
        saved("reminder", date="2054-10-26"),
    ]


def refused_table_data(rows):
    """The table page's post with Reminder 2 moved outside the campaign."""
    data = data_for(sorted(rows, key=schedule_order))
    data["schedules-2-date"] = "2054-11-15"
    return data


@pytest.fixture(scope="session")
def component_responses():
    """Every offline component page and POST answer, built once per session.

    Returns ``(responses, posts)``: GET path -> (media type, body), and POST
    path -> (status, location, body[, media type]). Building them renders
    every component page, which took about 5 s locally and 12-16 s in CI;
    when this was module-scoped, every browser test module paid that again
    (#2021). Nothing here reads the clock except the Finishing setup pages'
    relative times, and no test changes these maps or the module-level
    state the builders fill (``REVIEW_DST``, the components' ``POSTS``), so
    one build serves every module.
    """
    mail_campaign = campaign()
    mail = schedule(mail_campaign["id"])
    financial_campaign = campaign(modules=["financial"], financial=financial())
    # One saved email of every schedulable type, so each mail type's row can
    # offer (only) its own emails.
    mail_emails = [
        content(mail_campaign["id"], kind="email", slot=kind, subject=f"{kind} mail")
        for kind in ("initial", "reminder")
    ]
    table_rows = table_schedules(mail_campaign, mail_emails)
    REVIEW_DST.update(
        owner=mail_campaign,
        templates=mail_emails,
        previous=review_dst_schedules(mail_campaign, mail_emails),
    )
    context = {
        "server_now": NOW,
        "deadline": NOW + timedelta(hours=1),
        "absolute_deadline": NOW + timedelta(hours=4),
        # The Family form's "call the parish office" (#3317).
        "parish_phone": "+12025550100",
        "csrf_token": "a" * 64,
    }
    admin = {
        "admin": True,
        "parish_name": "Sample Parish",
        "home_url": "/home",
        "home_current": False,
        "sections": [
            {
                "key": "parish",
                "label": "Parish data",
                "current": True,
                "items": [
                    {
                        "url": "/parish-settings",
                        "label": "Parish settings",
                        "current": None,
                    },
                    {
                        "url": "/ministries",
                        "label": "Ministries",
                        "current": "page",
                    },
                ],
            },
        ],
        "breadcrumbs": [
            {"label": "Home", "url": "/home"},
            {"label": "Parish data", "url": "/parish-settings"},
            {"label": "Ministries", "url": None},
        ],
        "testing": True,
        "testing_recipient": "testing@example.org",
        "background": {"total": 1, "running": 1},
        # The person at the sidebar's foot, as every signed-in page has it
        # (#2663).
        "account": {"name": "Example, Morgan", "initial": "E", "role": "Administrator"},
        "user": PAGE_USER,
        "server_now": NOW,
        "idle_deadline": NOW + timedelta(hours=1),
        "absolute_deadline": NOW + timedelta(hours=12),
    }
    ministry = {
        "duid": 12345,
        "name": "Community outreach",
        "included": True,
    }

    # The Ministries page on its Catalog tab, the default (#2418).
    catalog_tab = {"tabs": ministry_tabs("/ministries", {}), "tabs_id": TABS_ID}

    def ministries_table(parameters, search="", more=0):
        """The two-row Ministry catalog table under the given sort/page choice,
        narrowed to the names containing ``search`` (a filter, #484). ``more``
        Ministries named between the two make it too long for one page
        (#3147)."""
        rows = [ministry, ministry | {"duid": 12346, "name": "Lectors"}]
        rows += [
            ministry | {"duid": 20000 + number, "name": f"Greeters {number:02}"}
            for number in range(1, more + 1)
        ]
        return paginate(
            [row for row in rows if search in row["name"]],
            parameters,
            carry=(("q", search),),
            sorting=CATALOG_SORTING,
        )

    def background_table(window, has_next):
        """One page of the background-task table, 51 tasks in all."""
        return window_table(
            window,
            [BACKGROUND_TASK],
            has_next,
            total=(51, False),
            sorting=TASK_SORTING,
            sort=TASK_SORTING.default,
        )

    background = {
        "work": {
            "counts": {"active": 1, "queued": 0, "retry_wait": 0, "abandoned": 0},
            "tasks": [BACKGROUND_TASK],
        },
        "states": ("nonterminal", "all", "succeeded", "failed"),
        "selected_state": "nonterminal",
    }
    branding_asset = {"pk": uuid4(), "label": "large", "width": 1024, "height": 512}
    setup_draft = {
        "status": {"attempt_id": uuid4(), "state": "collecting", "version": 2},
        "sections": {},
        "idle_at": NOW + timedelta(minutes=30),
        "absolute_at": NOW + timedelta(hours=12),
        "watchdog_at": None,
        "source_checked": False,
    }
    # A stepper with done, current, open and blocked steps for axe/layout checks.
    wizard = setup_wizard(
        SimpleNamespace(
            status=SimpleNamespace(state="collecting", attempt_id=uuid4(), version=2),
            sections={
                "mail": {
                    "delegated_email": "stewardship@example.org",
                    "sender": "stewardship@example.org",
                    "reply_to": "office@example.org",
                }
            },
            # No check yet, so Check parish data is not done (#2201): the
            # stepper reads whether a current parish data check exists.
            source_checked=False,
        ),
        "testing",
    )
    responses = {
        # Admin chrome immediately polls this endpoint, including on report pages.
        # Failure-specific tests can still replace it with an explicit route.
        reverse("admin:presence_count") + "?format=count": (
            "application/json",
            '{"count":0}',
        ),
        "/login": ("text/html", render_to_string("stewardship/login.html", context)),
        "/family-login": (
            "text/html",
            render_to_string("stewardship/family-login.html", context),
        ),
        "/family": ("text/html", render_to_string("stewardship/family.html", context)),
        "/family-testing": (
            "text/html",
            render_to_string("stewardship/family.html", context | {"testing": True}),
        ),
        # The form in a session Open form started (#3096).
        "/family-assisted": (
            "text/html",
            render_to_string("stewardship/family.html", context | {"assisted": True}),
        ),
        # The same, as the real view names the Family, before and after it has
        # answered (#4352).
        **{
            f"/family-assisted-{key}": (
                "text/html",
                render_to_string(
                    "stewardship/family.html",
                    context | {"assisted": True, "form_family": family},
                ),
            )
            for key, family in FORM_FAMILIES.items()
        },
        "/family-assisted-testing": (
            "text/html",
            render_to_string(
                "stewardship/family.html", context | {"assisted": True, "testing": True}
            ),
        ),
        # The error summary (ui-v1.js) on a classic page; the Family sign-in
        # page, which once carried it, needs no script (#2633).
        "/errors": (
            "text/html",
            engines["django"]
            .from_string(
                "{% extends 'stewardship/base.html' %}{% block content %}<form>"
                '<label for="family-code">Family code</label>'
                '<input id="family-code" name="code"></form>{% endblock %}'
            )
            .render(
                {
                    **context,
                    "errors": [
                        {"field_id": "family-code", "message": "Check the Family code."}
                    ],
                }
            ),
        ),
    }
    for path, template, extra in (
        (
            "/branding-settings",
            "branding-settings",
            {
                "form": LogoUploadForm(initial={"base_digest": "a" * 64}),
                "logos": logo_frames([SimpleNamespace(**branding_asset)]),
                "page_url": "/branding-settings",
                "refresh_url": "/branding-settings",
            },
        ),
        (
            "/integrations",
            "integrations",
            {
                "integrations": [
                    {
                        "target": "parishsoft",
                        "label": "ParishSoft",
                        "configured": True,
                        "state": "configured",
                        "state_label": "Configured",
                    }
                ]
            },
        ),
        (
            "/integration-settings",
            "integration-settings",
            {
                "target": "parishsoft",
                "label": "ParishSoft",
                "summary": CredentialSummary(
                    "failed",
                    NOW,
                    "ParishSoft did not accept the new API key.",
                    uuid4(),
                ),
                "credential": InlineCredentialForm(
                    "parishsoft", initial={"intent": "synthetic-intent"}
                ),
                "full_refresh": FullRefreshStatus(NOW, NOW, True),
                "form": IntegrationForm(
                    "parishsoft",
                    initial={"organization_id": 12345, "base_digest": "a" * 64},
                ),
            },
        ),
        (
            # A list of times on a settings form (#631), as drawn, and re-shown
            # with the server's refusal: the error is cleared on the first edit.
            "/time-list",
            "integration-settings",
            {
                "target": "google_workspace",
                "label": "Times",
                "form": TimeListForm(),
            },
        ),
        (
            "/time-list-error",
            "integration-settings",
            {
                "target": "google_workspace",
                "label": "Times",
                "form": refused_refresh_times(),
            },
        ),
        (
            # Data age (#510): a scheduled full refresh two hours late, none
            # running, so the notice carries the run button.
            "/integration-settings-late",
            "integration-settings",
            {
                "target": "parishsoft",
                "label": "ParishSoft",
                "summary": None,
                "credential": None,
                "full_refresh": LATE_REFRESH,
                "refresh_key": uuid4(),
                "form": IntegrationForm(
                    "parishsoft",
                    initial={"organization_id": 12345, "base_digest": "a" * 64},
                ),
            },
        ),
        (
            "/home-data-age",
            "home",
            {
                "configuration": SimpleNamespace(mode="production"),
                "dashboard": {
                    "campaign": None,
                    "full_refresh": FullRefreshStatus(
                        NOW,
                        None,
                        False,
                        full_started_at=NOW - timedelta(hours=4),
                        data_as_of=NOW - timedelta(hours=1),
                        connection=Connection("working", NOW),
                    ),
                    "can_refresh": True,
                    "refresh_key": uuid4(),
                },
            },
        ),
        (
            "/backup-key",
            "backup-key",
            {
                "label": "Backup encryption key",
                "page_url": "/admin/system/integrations/backup_key/",
                "current": KeyStatus("installed", "0123456789abcdef", backup_at=NOW),
                "key_error": "This is not one whole public key.",
                **page_context(),
            },
        ),
        (
            "/backup-key-proof",
            "backup-key",
            {
                "label": "Backup encryption key",
                "page_url": "/admin/system/integrations/backup_key/",
                "current": KeyStatus("configured", "0123456789abcdef"),
                "new_fingerprint": "fedcba9876543210",
                # A real challenge line is one unbroken 2,092-character word.
                "challenge": "A" * 2092,
                "intent": "synthetic-intent",
                "code_error": "That code does not match.",
                **page_context("A" * 2092),
            },
        ),
        (
            "/schedule-settings",
            "schedule-reconcile",
            schedule_page(mail_campaign, [mail], now=datetime(2054, 9, 1, tzinfo=UTC)),
        ),
        (
            # The date-change review with reminders either side of London's
            # DST change, shown in the browser's zone (#558).
            "/schedule-dates-dst",
            "schedule-reconcile",
            schedule_page(
                mail_campaign,
                REVIEW_DST["previous"],
                templates=mail_emails,
                now=REVIEW_BROWSER_TIMES["now"],
            ),
        ),
        (
            # The scheduled emails table (#448): a sent invitation and two
            # upcoming reminders, out of order.
            "/schedule-table",
            "schedule-reconcile",
            schedule_page(
                mail_campaign,
                table_rows,
                templates=mail_emails,
                summary={table_rows[1]["id"]: {"delivered": 1031, "failed": 2}},
            ),
        ),
        (
            # The same page for a live campaign whose delivery runs: no test
            # email can be sent, so no test link is offered (#923).
            "/schedule-table-live",
            "schedule-reconcile",
            schedule_page(
                mail_campaign,
                table_rows,
                templates=mail_emails,
                summary={table_rows[1]["id"]: {"delivered": 1031, "failed": 2}},
                test_mail=False,
            ),
        ),
        (
            # The same page after a refused preview: Reminder 2's date is
            # outside the campaign, so its editor starts open with the error.
            "/schedule-table-error",
            "schedule-reconcile",
            schedule_page(
                mail_campaign,
                table_rows,
                templates=mail_emails,
                summary={table_rows[1]["id"]: {"delivered": 1031, "failed": 2}},
                data=refused_table_data(table_rows),
            ),
        ),
        # The campaign dates locked: one line of notice with a field tip (#227).
        (
            "/schedule-settings-locked",
            "schedule-reconcile",
            {
                "campaign": {
                    "pk": mail_campaign["id"],
                    "active_configuration": mail_campaign["values"],
                },
                "window": ScheduleWindow(
                    previous=mail_campaign["values"], editable=False, prefix="window"
                ),
                "schedules": Schedules(
                    previous=[mail],
                    templates=[],
                    campaign_id=mail_campaign["id"],
                    campaign=mail_campaign["values"],
                    prefix="schedules",
                    **REVIEW_BROWSER_TIMES,
                ),
                "base_digest": "a" * 64,
                "editable": False,
            },
        ),
        (
            "/content-settings",
            "content-settings",
            {
                "campaign": {
                    "pk": uuid4(),
                    "active_configuration": {"name": "Sample campaign"},
                },
                "label": "Confirmation email",
                "visual": "<p>Hello Sample Family</p>",
                "placeholders": ["family_name", "parish_name"],
                # An email keeps the plain-text panel (#259) for component checks.
                "form": ContentForm(
                    kind="email",
                    slot="confirmation",
                    initial={
                        "base_digest": "a" * 64,
                        "subject": "Received",
                        "html": "<p>Hello Sample Family</p>",
                        "text": "Hello Sample Family",
                        "generate_text": True,
                    },
                ),
            },
        ),
        (
            # Preview changes waiting for a change, as the view draws it (#1330).
            "/content-settings-gated",
            "content-settings",
            {
                "campaign": {
                    "pk": uuid4(),
                    "active_configuration": {"name": "Sample campaign"},
                },
                "label": "Confirmation email",
                "visual": "<p>Hello Sample Family</p>",
                "placeholders": ["family_name", "parish_name"],
                "change_gate": True,
                "form": ContentForm(
                    kind="email",
                    slot="confirmation",
                    initial={
                        "base_digest": "a" * 64,
                        "subject": "Received",
                        "html": "<p>Hello Sample Family</p>",
                        "text": "Hello Sample Family",
                        "generate_text": True,
                    },
                ),
            },
        ),
        # A web-only page in the campaign content editor: no plain-text panel
        # (#259).
        (
            "/content-settings-page",
            "content-settings",
            {
                "campaign": {
                    "pk": uuid4(),
                    "active_configuration": {"name": "Sample campaign"},
                },
                "label": "Family welcome",
                "visual": "<p>Hello Sample Family</p>",
                "placeholders": ["family_name", "parish_name"],
                "form": ContentForm(
                    kind="page",
                    slot="welcome",
                    initial={
                        "base_digest": "a" * 64,
                        "html": "<p>Hello Sample Family</p>",
                        "text": "Hello Sample Family",
                        "generate_text": True,
                    },
                ),
            },
        ),
        # Check parish data before any check (#2201).
        (
            "/setup-source",
            "setup-source",
            {"draft": setup_draft} | check_page(None, "St. Example Parish (1234)"),
        ),
        (
            "/setup-slack-test",
            "setup-notification",
            {
                "draft": setup_draft,
                "status_url": SETUP_SLACK_STATUS,
                "empty": notification_views.EMPTY,
                "channel_id": "CFIXTURE",
                "pending": True,
                "unknown": False,
                "form": SetupNotificationForm(
                    initial={
                        "test_token": "synthetic-preview",
                        "request_key": uuid4(),
                    }
                ),
                "items": [
                    {
                        "id": "synthetic-delivery",
                        "state": "queued",
                        "label": "Awaiting Slack installer",
                        "created_at": NOW.isoformat(),
                        "current": True,
                    }
                ],
            },
        ),
        (
            "/setup-mail-test",
            "setup-mail",
            {
                "draft": setup_draft,
                "status_url": SETUP_MAIL_STATUS,
                "empty": mail_views.EMPTY,
                "testing_recipient": "testing@example.org",
                "pending": True,
                "unknown": False,
                "form": SetupMailForm(
                    initial={
                        "test_token": "synthetic-preview",
                        "request_key": uuid4(),
                        "slot": "initial",
                    }
                ),
                "items": [
                    {
                        "id": "synthetic-delivery",
                        "state": "queued",
                        "label": "Still sending (queued)",
                        "created_at": NOW.isoformat(),
                        "current": True,
                    }
                ],
            },
        ),
        (
            "/setup-mail-test-step",
            "setup-mail",
            {
                "draft": setup_draft,
                "status_url": SETUP_MAIL_STATUS,
                "empty": mail_views.EMPTY,
                "wizard": final_wizard("mail_test"),
                "tested": False,
                "testing_recipient": "testing@example.org",
                "pending": True,
                "unknown": False,
                "form": SetupMailForm(
                    initial={
                        "test_token": "synthetic-preview",
                        "request_key": uuid4(),
                        "slot": "initial",
                    }
                ),
                "items": [
                    {
                        "id": "synthetic-delivery",
                        "state": "queued",
                        "label": "Still sending (queued)",
                        "created_at": NOW.isoformat(),
                        "current": True,
                    }
                ],
            },
        ),
        (
            "/setup-mail-test-done",
            "setup-mail",
            {
                "draft": setup_draft,
                "status_url": SETUP_MAIL_STATUS,
                "empty": mail_views.EMPTY,
                "wizard": final_wizard("mail_test", tests=frozenset({"mail_test"})),
                "tested": True,
                "testing_recipient": "testing@example.org",
                "pending": False,
                "unknown": False,
                "form": SetupMailForm(
                    initial={
                        "test_token": "synthetic-preview",
                        "request_key": uuid4(),
                        "slot": "initial",
                    }
                ),
                "items": [
                    {
                        "id": "synthetic-delivery",
                        "state": "accepted",
                        "label": "Delivered",
                        "created_at": NOW.isoformat(),
                        "current": True,
                    }
                ],
            },
        ),
        (
            "/campaign-mail",
            "campaign-mail",
            {
                "campaign": {
                    "pk": mail_campaign["id"],
                    "active_configuration": mail_campaign["values"],
                },
                "form": CampaignMailForm(
                    initial={"preview_token": "synthetic-preview"}
                ),
                "sample": {
                    "subject": "[TEST] Sample invitation",
                    "html": "<p>Hello Sample Family.</p>",
                    "text": "Hello Sample Family.",
                },
                "testing_recipient": "testing@example.org",
                "pending": False,
                "unknown": False,
                "items": [
                    {
                        "id": uuid4(),
                        "state": "accepted",
                        "label": "Delivered",
                        "created_at": NOW,
                        "current": True,
                    }
                ],
            },
        ),
        (
            "/campaign-mail-unknown",
            "campaign-mail",
            {
                "campaign": {
                    "pk": mail_campaign["id"],
                    "active_configuration": mail_campaign["values"],
                },
                "form": CampaignMailForm(
                    initial={"preview_token": "synthetic-preview"}
                ),
                "sample": {
                    "subject": "[TEST] Sample invitation",
                    "html": "<p>Hello Sample Family.</p>",
                    "text": "Hello Sample Family.",
                },
                "testing_recipient": "testing@example.org",
                "pending": False,
                "unknown": True,
                "items": [
                    {
                        "id": uuid4(),
                        "state": "delivery_unknown",
                        "label": "Not sure it arrived",
                        "created_at": NOW,
                        "current": False,
                    }
                ],
            },
        ),
        (
            "/campaign-mail-pending",
            "campaign-mail",
            {
                "campaign": {
                    "pk": mail_campaign["id"],
                    "active_configuration": mail_campaign["values"],
                },
                "form": CampaignMailForm(
                    initial={"preview_token": "synthetic-preview"}
                ),
                "sample": {
                    "subject": "[TEST] Sample invitation",
                    "html": "<p>Hello Sample Family.</p>",
                    "text": "Hello Sample Family.",
                },
                "testing_recipient": "testing@example.org",
                "pending": True,
                "unknown": False,
                "items": [
                    {
                        "id": uuid4(),
                        "state": "queued",
                        "label": "Still sending",
                        "created_at": NOW,
                        "current": True,
                    }
                ],
            },
        ),
        (
            "/setup-confirmation",
            "setup-confirmation",
            {
                "draft": setup_draft,
                "form": SetupConfirmationForm(
                    initial={"preview_token": "synthetic-preview"}
                ),
                "candidate_digest": "a" * 64,
            },
        ),
        (
            "/setup-confirmation-unready",
            "setup-confirmation",
            {
                "draft": setup_draft,
                "form": SetupConfirmationForm(
                    initial={"preview_token": "synthetic-preview"}
                ),
                "candidate_digest": "a" * 64,
                "readiness_problem": "The reviewed email test must be accepted.",
            },
        ),
        (
            "/setup-finalization",
            "setup-cancel",
            finishing_context(
                checkpoint="yaml_activated",
                prepared=True,
                credentials=[
                    {
                        "target": "parishsoft",
                        "request_id": uuid4(),
                        "request__state": "awaiting_ack",
                        "request__cleanup_reason": "",
                        "request__updated_at": datetime.now(UTC) - timedelta(minutes=1),
                        "consumers": 2,
                        "acknowledged": 2,
                    }
                ],
                source={
                    "id": uuid4(),
                    "state": "running",
                    "phase": "loading",
                    "progress": Percentage(1234, 5678),
                },
            ),
        ),
        (
            "/setup-installation",
            "setup-cancel",
            finishing_context(checkpoint="validating", prepared=False, credentials=[]),
        ),
        (
            # A credential the provider rejected says what to check (#456 L2).
            "/setup-credential-rejected",
            "setup-cancel",
            finishing_context(
                checkpoint="staged",
                prepared=False,
                credentials=[
                    {
                        "target": "parishsoft",
                        "request_id": uuid4(),
                        "request__state": "failed",
                        "request__cleanup_reason": "",
                        "request__updated_at": datetime.now(UTC) - timedelta(minutes=1),
                        "consumers": 2,
                        "acknowledged": 0,
                    }
                ],
            ),
        ),
        # The schedule editor (Dates and mail schedules), as its view draws
        # it: the saved schedules' table, their editors and a blank row.
        (
            "/schedule-editor",
            "schedule-reconcile",
            schedule_page(mail_campaign, [mail], now=datetime(2054, 9, 1, tzinfo=UTC)),
        ),
        (
            # Saved emails of every mail type: the blank row shows only the
            # fields and emails of the mail type chosen in it.
            "/schedule-editor-mail",
            "schedule-reconcile",
            schedule_page(
                mail_campaign,
                [
                    schedule(
                        mail_campaign["id"],
                        template_version=mail_emails[0]["id"],
                        subject="initial mail",
                    )
                ],
                templates=mail_emails,
                now=datetime(2054, 9, 1, tzinfo=UTC),
            ),
        ),
        (
            # The owner's mistake posted without the page script: a new
            # initial invitation after the campaign. The error stays visible.
            "/schedule-editor-error",
            "schedule-reconcile",
            schedule_page(
                mail_campaign,
                [],
                templates=mail_emails,
                data=invalid_schedule_data(mail_emails),
                now=datetime(2054, 9, 1, tzinfo=UTC),
            ),
        ),
        (
            # A send time the server refused (#631): its error clears on edit.
            "/schedule-editor-time-error",
            "schedule-reconcile",
            schedule_page(
                mail_campaign,
                [],
                templates=mail_emails,
                data=refused_time_data(mail_emails),
                now=datetime(2054, 9, 1, tzinfo=UTC),
            ),
        ),
        (
            # A schedule saved with seconds before #631 keeps them unchanged.
            "/schedule-editor-kept",
            "schedule-reconcile",
            schedule_page(
                mail_campaign,
                [
                    schedule(
                        mail_campaign["id"],
                        time="09:00:37",
                        template_version=mail_emails[0]["id"],
                        subject="initial mail",
                    )
                ],
                templates=mail_emails,
                now=datetime(2054, 9, 1, tzinfo=UTC),
            ),
        ),
        (
            # A financial campaign: its window may end in its fixed
            # commitment period (#3256).
            "/schedule-editor-financial",
            "schedule-reconcile",
            schedule_page(financial_campaign, [], now=datetime(2054, 9, 1, tzinfo=UTC))
            | {"templates_url": "/admin/campaign/content/"},
        ),
        (
            "/content-history",
            "content-history",
            {
                "campaign": {
                    "pk": uuid4(),
                    "state": "archived",
                    "active_configuration": {"name": "Prior campaign"},
                },
                "version": {"pk": uuid4()},
                "entries": [
                    {"id": uuid4(), "label": "Family welcome", "subject": None}
                ],
                "selected": True,
                "chosen": {
                    "entry": {"label": "Family welcome", "earlier": 0},
                    "current": True,
                },
                "sample": {
                    "html": "<p>Hello Sample Family</p>",
                    "text": "Hello Sample Family",
                    "subject": None,
                },
            },
        ),
        (
            "/home",
            "home",
            {"configuration": {"mode": "testing"}, "admin_chrome": admin},
        ),
        (
            # A key change holds later settings changes (#456 M4).
            "/home-key-change",
            "home",
            {
                "configuration": {"mode": "testing"},
                "admin_chrome": admin
                | {
                    "key_changes": [
                        {"label": "ParishSoft", "url": "/integration-settings"},
                        {"label": "Slack notifications", "url": "/integrations"},
                    ]
                },
            },
        ),
        (
            # A fuller sidebar than the shared fixture's single section, so the
            # group headings, dividers and indented link groups are checked
            # together.
            "/admin-navigation",
            "home",
            {
                "configuration": {"mode": "testing"},
                "admin_chrome": admin
                | {
                    "sections": [
                        {
                            "key": "campaign",
                            "label": "Campaign setup",
                            "current": False,
                            "items": [
                                {
                                    "url": "/campaign-settings",
                                    "label": "Campaign settings",
                                    "current": None,
                                },
                                {
                                    "url": "/schedules",
                                    "label": "Dates and mail schedules",
                                    "current": None,
                                },
                            ],
                        },
                        *admin["sections"],
                        {
                            "key": "system",
                            "label": "System",
                            "current": False,
                            "items": [
                                {
                                    "url": "/background",
                                    "label": "Background work",
                                    "current": None,
                                },
                            ],
                        },
                    ]
                },
            },
        ),
        (
            "/setup",
            "setup",
            {
                "draft": setup_draft,
                "wizard": wizard,
            },
        ),
        # The overview before setup starts (its checklist and Start setup),
        # and once an attempt has expired: no draft, so no step bar (#3075).
        ("/setup-before-start", "setup", {"draft": None, "wizard": None}),
        # The same while another sign-in holds setup, and while that setup is
        # finishing (#3778).
        (
            "/setup-elsewhere",
            "setup",
            {
                "draft": None,
                "wizard": None,
                "elsewhere": SetupElsewhere(NOW, NOW + timedelta(hours=1)),
            },
        ),
        (
            "/setup-elsewhere-finishing",
            "setup",
            {
                "draft": None,
                "wizard": None,
                "elsewhere": SetupElsewhere(
                    NOW, NOW + timedelta(hours=1), finishing=True
                ),
            },
        ),
        (
            "/setup-expired",
            "setup",
            {"draft": None, "wizard": None, "expired": True},
        ),
        (
            "/setup-branding",
            "setup-branding",
            {
                "draft": setup_draft,
                "wizard": wizard,
                "form": SetupLogoForm(),
                "assets": [],
            },
        ),
        (
            # The setup logo step once a logo is saved: its preview box.
            "/setup-branding-saved",
            "setup-branding",
            {
                "draft": setup_draft,
                "form": SetupLogoForm(),
                "assets": [branding_asset],
                "stored": branding_asset,
            },
        ),
        (
            "/setup-credential",
            "setup-credential",
            {
                "draft": setup_draft,
                "wizard": wizard,
                "form": SetupCredentialForm("parishsoft"),
                "label": "ParishSoft",
                "step_label": "ParishSoft connection",
                "saved": True,
            },
        ),
        # The Slack token's step, whose key rule the shared case table runs
        # through every engine (#1577).
        (
            "/setup-credential-slack",
            "setup-credential",
            {
                "draft": setup_draft,
                "form": SetupCredentialForm("slack"),
                "target": "slack",
                "label": "Slack",
                "step_label": "Slack bot token",
                "saved": False,
            },
        ),
        # A current ParishSoft key may be kept (#563); its organization is
        # named, not a field (#1554).
        (
            "/setup-credential-kept",
            "setup-credential",
            {
                "draft": setup_draft,
                "form": SetupCredentialForm("parishsoft", saved=True),
                "target": "parishsoft",
                "label": "ParishSoft",
                "step_label": "ParishSoft connection",
                "saved": True,
                "current": True,
                "organization": 4321,
                "organization_label": "St. Example Parish (4321)",
            },
        ),
        # The key's organization lookup (#1554): several organizations to
        # choose from, one greyed and one unknown, and a long list with its
        # filter box; the wait, one organization to confirm, and a failure
        # at the key field, which the wait's re-read swaps in.
        *(
            (
                path,
                "setup-credential",
                {
                    "draft": setup_draft,
                    "target": "parishsoft",
                    "label": "ParishSoft",
                    "step_label": "ParishSoft connection",
                    "saved": False,
                    **lookup_page(organizations, **lookup),
                },
            )
            for path, organizations, lookup in (
                (
                    "/setup-organization-choice",
                    [
                        (7, "St. Example Parish", True),
                        (8, "Diocesan School", False),
                        (9, "Mission Chapel", None),
                    ],
                    {},
                ),
                (
                    "/setup-organization-filter",
                    [(n, f"Parish {n:02d}", True) for n in range(1, 23)],
                    {},
                ),
                ("/setup-organization-wait", [], {"state": "queued"}),
                ("/setup-organization-one", [(7, "St. Example Parish", True)], {}),
                (
                    "/setup-organization-failed",
                    [],
                    {"state": "failed", "error": "parishsoft_key_refused"},
                ),
            )
        ),
        # Two chosen Families over the allowance: Send is unavailable with
        # its reason (#563, UI-R-013).
        (
            "/family-tests-check",
            "campaign-mail-families",
            {
                "campaign": SimpleNamespace(
                    active_configuration=SimpleNamespace(name="Annual census")
                ),
                "subject": "Welcome",
                "testing_recipient": "testing@example.org",
                "epoch_ready": True,
                "links_ready": True,
                "limit": 10,
                "available": 1,
                "form": FamilyTestForm(),
                "families": [
                    {
                        "name": name,
                        "called": name,
                        "duid": duid,
                        "eligible": True,
                        "label": "Ready",
                        "remove": f"Remove {name}",
                    }
                    for name, duid in (("Sample Family", 1234), ("Other", 5678))
                ],
                "confirm": True,
                "sendable": False,
                "unavailable": "Only 1 more Family test may be requested now.",
                "refresh_url": "/family-tests-check",
            },
        ),
        # A step whose earlier step is not done: Save is unavailable (#563).
        (
            "/setup-credential-blocked",
            "setup-credential",
            {
                "draft": setup_draft,
                "wizard": wizard,
                "form": SetupCredentialForm("google_workspace"),
                "target": "google_workspace",
                "label": "Google Workspace",
                "step_label": "Google Workspace connection",
                "prerequisite": (
                    "Not available yet: Save the outgoing email settings first.",
                    "/admin/setup/mail",
                ),
            },
        ),
        # Create the campaign offering its periods' suggested starts (#3256),
        # as the server does on a day that suggests 2027 and on one that
        # suggests 2028 (#4171).
        *(
            (
                path,
                "campaign-create",
                {
                    "admin_chrome": admin
                    | {"campaign_wizard": campaign_wizard.creation()},
                    "form": suggest_periods(
                        CampaignForm(previous={}, funds=[("9", "Offertory")]), today
                    ),
                },
            )
            for path, today in (
                ("/campaign-create-suggested", date(2026, 12, 28)),
                ("/campaign-create-suggested-autumn", date(2027, 9, 15)),
            )
        ),
        # Create the campaign (#142) with a real parish's long Ministry list,
        # step 1 of the campaign wizard (#1404 PR 3).
        (
            "/campaign-create-long",
            "campaign-create",
            {
                "admin_chrome": admin | {"campaign_wizard": campaign_wizard.creation()},
                "form": any_zone(
                    CampaignSettingsForm(
                        initial={
                            "timezone": "America/New_York",
                            "ministry_leader_roles": LEADER_ROLES,
                            "base_digest": "a" * 64,
                        },
                        previous={},
                        leader_choices=[(role, role) for role in LEADER_ROLES],
                        leader_roles=LEADER_ROLES,
                        # A real parish has hundreds of Ministries, some long-named.
                        ministries=[
                            ("1", "Music ministry"),
                            (
                                "2",
                                "Parish Pastoral Council and Finance Council Joint "
                                "Subcommittee on Buildings, Grounds and Parking",
                            ),
                            *(
                                (str(number), f"Ministry {number}")
                                for number in range(3, 214)
                            ),
                        ],
                        funds=[("9", "Offertory")],
                    )
                ),
            },
        ),
        (
            "/source-refresh",
            "source-refresh",
            {
                "full_refresh": FullRefreshStatus(
                    NOW,
                    None,
                    False,
                    full_started_at=NOW - timedelta(minutes=7),
                    data_as_of=NOW - timedelta(minutes=7),
                    connection=Connection("working", NOW),
                ),
                "pending": {"running": False, "waiting": False},
                "request_key": uuid4(),
            },
        ),
        (
            "/source-refresh-running",
            "source-refresh",
            {
                "full_refresh": FullRefreshStatus(
                    None, None, True, connection=Connection("unknown")
                ),
                "pending": {"running": True, "waiting": False},
                "request_key": uuid4(),
            },
        ),
        (
            # Accepted refreshes left many fewer Families in the campaign (#4052).
            "/source-refresh-families-lost",
            "source-refresh",
            {
                "full_refresh": FullRefreshStatus(
                    NOW,
                    None,
                    False,
                    full_started_at=NOW - timedelta(minutes=7),
                    data_as_of=NOW - timedelta(minutes=7),
                    connection=Connection("working", NOW),
                ),
                "families_lost": FamiliesLost(1500, 1380, NOW),
                "pending": {"running": False, "waiting": False},
                "request_key": uuid4(),
            },
        ),
        (
            # Data age and connection (#510): the data is as of the last full
            # refresh (every refresh is full since #1147), the 10:00-style
            # full refresh is late, and ParishSoft is failing.
            "/source-refresh-late",
            "source-refresh",
            {
                "full_refresh": FullRefreshStatus(
                    NOW - timedelta(hours=3),
                    None,
                    False,
                    full_started_at=NOW - timedelta(hours=3, minutes=7),
                    data_as_of=NOW - timedelta(hours=3, minutes=7),
                    connection=Connection("failing", NOW - timedelta(minutes=30)),
                    overdue_at=NOW - timedelta(minutes=45),
                    out_of_date=True,
                    late_minutes=45,
                ),
                "pending": {"running": False, "waiting": False},
                "request_key": uuid4(),
            },
        ),
        (
            "/availability",
            "availability",
            {"setup": True, "admin": True, "status": 503},
        ),
        ("/family-maintenance", "family-maintenance", {"message": "Back by 3 PM."}),
        # What / and every rejected emailed link or code show after close (#1793).
        (
            "/family-ended",
            "family-unavailable",
            {
                "availability_message": "2055 Stewardship Renewal has ended.",
                "availability_content": "<p>Thank you for taking part.</p>",
                "availability_ended": True,
            },
        ),
        # Before the campaign opens (#2633): the same page, with Check again.
        (
            "/family-not-yet",
            "family-unavailable",
            {
                "availability_message": (
                    "2055 Stewardship Renewal opens on January 5, 2055."
                ),
                "availability_ended": False,
                "availability_opens": True,
            },
        ),
        # Open form refused on the Family side (#529).
        ("/family-assist-refused", "family-assist-refused", {}),
        ("/denied", "denied", {"retry_path": "/admin/login"}),
        # A Google-verified account with no Admin access (#2116).
        (
            "/denied-admin",
            "denied",
            {
                "retry_path": "/admin/login",
                "admin": True,
                "kind": "no_access",
                "account": "outsider@example.net",
                "csrf_token": "synthetic-csrf-token",
            },
        ),
        # A Google sign-in that didn't finish, and an Admin rate limit (#2116).
        (
            "/denied-admin-unfinished",
            "denied",
            {"retry_path": "/admin/login", "admin": True, "kind": "unfinished"},
        ),
        (
            "/denied-admin-limited",
            "denied",
            {"retry_path": "/admin/login", "admin": True, "kind": "rate_limited"},
        ),
        # The default Admin refusal (a report view, for a reader without a
        # current session; a signed-in one gets the error page, #2165).
        (
            "/denied-admin-default",
            "denied",
            {"retry_path": "/admin/login", "admin": True},
        ),
        ("/denied-code", "family-denied", {"retry_path": "/", "kind": "code"}),
        ("/denied-link", "family-denied", {"retry_path": "/", "kind": "link"}),
        # An emailed link refused for a few seconds (#3802): the button opens
        # the address the page is at.
        (
            "/denied-busy-link",
            "family-denied",
            {"retry_path": "/denied-busy-link", "kind": "busy_link"},
        ),
        # A code from a network that sent too many wrong ones (#3753).
        (
            "/denied-wrong-codes",
            "family-denied",
            {
                "retry_path": "/",
                "kind": "wrong_codes",
                "call_office": True,
                "office_phone": "+12025550100",
            },
        ),
        # An outage that a typed code met (#4293), with every line it can have.
        (
            "/denied-unchecked",
            "family-denied",
            {
                "retry_path": "/",
                "kind": "unchecked",
                "links_work": True,
                "call_office": True,
                "office_phone": "+12025550100",
            },
        ),
        # The same for an opened link, which is opened again.
        (
            "/denied-unchecked-link",
            "family-denied",
            {
                "retry_path": "/",
                "kind": "unchecked_link",
                "call_office": True,
                "office_phone": "+12025550100",
            },
        ),
        (
            "/denied-unavailable",
            "family-denied",
            {"retry_path": "/", "kind": "unavailable"},
        ),
        # Open form's hand-off throttled or unavailable (#3114): the same
        # page, with the refused page's way back to the Admin portal.
        (
            "/denied-assisted",
            "family-denied",
            {"retry_path": "/", "kind": "unavailable", "admin_return": True},
        ),
    ):
        responses[path] = (
            "text/html",
            render_to_string(f"stewardship/{template}.html", {**context, **extra}),
        )
    # The wizard's Parish step after a refused Next (#592): a website with a
    # query, a rule only the server checks, marked at its field.
    responses["/setup-parish-invalid"] = (
        "text/html",
        render_to_string(
            "stewardship/setup-step.html",
            context
            | {
                "draft": setup_draft,
                "wizard": wizard,
                "form": FORMS["parish"](
                    data={
                        "name": "Sample Parish",
                        "website": "https://example.org/?campaign=1",
                        "timezone": "America/New_York",
                        "phone": "+12125551234",
                    }
                ),
                "step": "parish",
                "step_label": SETUP_STEPS["parish"].label,
            },
        ),
    )
    for step, form_type in FORMS.items():
        if step == "branding":
            continue
        responses["/setup-" + step] = (
            "text/html",
            render_to_string(
                "stewardship/setup-step.html",
                context
                | {
                    "draft": setup_draft,
                    "wizard": wizard,
                    # The Slack step's page form also takes the bot token
                    # (#1578).
                    "form": SetupSlackStepForm() if step == "slack" else form_type(),
                    "step": step,
                    "step_label": SETUP_STEPS[step].label,
                },
            ),
        )
    for path, template, extra in (
        (
            "/export-cleanup-conflict",
            "export-cleanup-error",
            {"task_id": uuid4(), "conflict": True},
        ),
        (
            "/export-cleanup-invalid",
            "export-cleanup-error",
            {"task_id": uuid4(), "conflict": False},
        ),
        (
            "/export-cleanup-stale",
            "background-task",
            {
                "task": {
                    "id": uuid4(),
                    "type": "report_export_cleanup",
                    "state": "failed",
                    "created_at": NOW.isoformat(),
                    "attempt": 5,
                    "retry_sequence": 0,
                    "progress": {"phase": "queued", "current": 0, "total": 0},
                },
                "work": {"events": [], "latest_run_id": str(uuid4())},
                "history": _history([]),
            },
        ),
        (
            "/export-cleanup-task",
            "background-task",
            {
                "task": {
                    "id": uuid4(),
                    "type": "report_export_cleanup",
                    "state": "failed",
                    "created_at": NOW.isoformat(),
                    "attempt": 5,
                    "retry_sequence": 0,
                    "progress": {"phase": "queued", "current": 0, "total": 0},
                },
                "work": {"events": []},
                "history": _history([]),
                "export_cleanup_retry_key": str(uuid4()),
            },
        ),
        (
            "/background-task",
            "background-task",
            {
                # What task_page adds for a refresh run (jobs/task_wording.py).
                "is_refresh": True,
                "refresh_label": "Full refresh",
                "phase_text": "Downloading from ParishSoft",
                # The run's stage boxes (#1579), as _task_read builds them.
                "stages": campaign_wizard.task_stages(
                    {"state": "running", "progress": {"phase": "fetching"}}
                ),
                "retry_text": "An earlier attempt stopped unexpectedly (for "
                "example, the server restarted), so this work started again "
                "automatically.",
                "task": {
                    "id": uuid4(),
                    "type": "source_refresh",
                    "state": "running",
                    "active": True,
                    "created_at": NOW.isoformat(),
                    "attempt": 1,
                    "retry_sequence": 0,
                    "progress": {
                        "phase": "fetching",
                        "current": 1000,
                        "total": 4000,
                        "display": Percentage(1000, 4000),
                    },
                },
                "work": {"events": [HISTORY_EVENT]},
                "history": _history([HISTORY_EVENT]),
            },
        ),
        (
            "/presence",
            "presence",
            {
                "presence": {
                    "count": 1,
                    "as_of": NOW,
                    "sessions": [
                        {
                            "name": "Sample Family",
                            "duid": 12345,
                            "started_at": NOW,
                            "last_activity_at": NOW,
                            "presence_at": NOW,
                            "section": "welcome",
                        }
                    ],
                },
                "table": window_table(
                    PageWindow(1, 50),
                    [
                        {
                            "name": "Sample Family",
                            "duid": 12345,
                            "started_at": NOW,
                            "last_activity_at": NOW,
                            "presence_at": NOW,
                            "section": "welcome",
                        }
                    ],
                    False,
                    total=(1, False),
                    sorting=PRESENCE_SORTING,
                    sort="-heartbeat",
                ),
            },
        ),
        (
            "/share-settings",
            "share-settings",
            {
                "page_url": "/share-settings",
                "refresh_url": "/share-settings",
                "campaign": {
                    "pk": uuid4(),
                    "active_configuration": {"name": "Sample campaign"},
                },
                "base_digest": "a" * 64,
                "formset": ShareOptions(
                    prefix="options", previous=default_share_options()
                ),
                "preview_words": share_preview_words(),
            },
        ),
        (
            "/campaign-settings",
            "campaign-settings",
            {
                # The current Testing draft: New campaign is retired, so the
                # page always edits an existing campaign (rule 10).
                "campaign": {
                    "pk": uuid4(),
                    "state": "draft",
                    "active_configuration": {"name": "Sample campaign"},
                },
                "editable": True,
                "open": True,
                "page_url": "/campaign-settings",
                "refresh_url": "/campaign-settings",
                # The Admin view adds the shared field help the same way.
                "form": setup_help.apply(
                    CampaignForm(
                        initial={
                            "name": "Sample campaign",
                            "timezone": "America/New_York",
                            "start_date": "2026-10-01",
                            "end_date": "2026-10-31",
                            "census": True,
                            "base_digest": "a" * 64,
                        },
                        ministries=[("4", "Community outreach")],
                        funds=[("9", "Offertory")],
                    ),
                    setup_help.ADMIN_CAMPAIGN,
                    replace=True,
                ),
            },
        ),
        # Campaign settings saved with no module ticked, so the page opens
        # both unchanged and incomplete: Review waits for both gates (#921).
        (
            "/campaign-settings-no-module",
            "campaign-settings",
            {
                "campaign": {
                    "pk": uuid4(),
                    "state": "draft",
                    "active_configuration": {"name": "Sample campaign"},
                },
                "editable": True,
                "open": True,
                "page_url": "/campaign-settings-no-module",
                "refresh_url": "/campaign-settings-no-module",
                "form": setup_help.apply(
                    CampaignForm(
                        initial={
                            "name": "Sample campaign",
                            "timezone": "America/New_York",
                            "start_date": "2026-10-01",
                            "end_date": "2026-10-31",
                            "base_digest": "a" * 64,
                        },
                        ministries=[("4", "Community outreach")],
                        funds=[("9", "Offertory")],
                    ),
                    setup_help.ADMIN_CAMPAIGN,
                    replace=True,
                ),
            },
        ),
        # Create the campaign (#142): the first campaign's form, Campaign
        # settings' own, on step 1 of the campaign wizard (#1404 PR 3).
        (
            "/campaign-create",
            "campaign-create",
            {
                "admin_chrome": admin | {"campaign_wizard": campaign_wizard.creation()},
                "form": any_zone(
                    setup_help.apply(
                        CampaignSettingsForm(
                            initial={
                                "timezone": "America/New_York",
                                "census": True,
                                "additional_information": True,
                                "ministry_leader_roles": LEADER_ROLES,
                                "base_digest": "a" * 64,
                            },
                            previous={},
                            ministries=[("4", "Community outreach"), ("5", "Choir")],
                            funds=[("9", "Offertory")],
                            leader_choices=[(role, role) for role in LEADER_ROLES],
                            leader_roles=LEADER_ROLES,
                        ),
                        setup_help.ADMIN_CAMPAIGN,
                        replace=True,
                    )
                ),
            },
        ),
        # Create the campaign drawn again after a refused Review (#1330): the
        # bound form keeps its posted zone, unmarked for the browser's.
        (
            "/campaign-create-refused",
            "campaign-create",
            {
                "form": any_zone(
                    CampaignForm(
                        {
                            "timezone": "America/New_York",
                            "name": "",
                            "census": "on",
                            "base_digest": "a" * 64,
                        },
                        previous={},
                        ministries=[("4", "Community outreach"), ("5", "Choir")],
                        funds=[("9", "Offertory")],
                    )
                ),
            },
        ),
        (
            "/ministries",
            "ministries",
            catalog_tab | {"table": ministries_table({}), "query": ""},
        ),
        (
            "/parish-settings",
            "parish-settings",
            {
                "page_url": "/parish-settings",
                "refresh_url": "/parish-settings",
                "configuration": {
                    "mode": "testing",
                    "testing_recipient": "testing@example.org",
                },
                "form": ParishForm(
                    initial={
                        "name": "Sample Parish",
                        "website": "https://example.org",
                        "timezone": "America/New_York",
                        "phone": "+12125551234",
                        "base_digest": "a" * 64,
                    }
                ),
            },
        ),
        # The same page after a refused save (#592): Django marks the blank
        # name (a rule the browser can check too) and the plain-http giving
        # address (a rule only the server checks) at their fields.
        (
            "/parish-settings-invalid",
            "parish-settings",
            {
                "page_url": "/parish-settings",
                "refresh_url": "/parish-settings",
                "configuration": {
                    "mode": "testing",
                    "testing_recipient": "testing@example.org",
                },
                "form": ParishForm(
                    data={
                        "name": "",
                        "website": "https://example.org",
                        "timezone": "America/New_York",
                        "phone": "+12125551234",
                        "online_giving_url": "http://giving.example.org",
                        "base_digest": "a" * 64,
                    }
                ),
            },
        ),
        (
            "/configuration-request",
            "configuration-request",
            {
                "receipt": {"state": "staged", "request_id": uuid4()},
                # The last step of a change confirmed on Parish settings.
                "admin_chrome": admin
                | {
                    "breadcrumbs": [
                        {"label": "Home", "url": "/home"},
                        {"label": "Parish data", "url": "/parish-settings"},
                        {"label": "Parish settings", "url": "/parish-settings"},
                        {"label": "Change status", "url": None},
                    ],
                    "flow_steps": [
                        {"label": "Make changes", "state": "done"},
                        {"label": "Review", "state": "done"},
                        {"label": "Apply", "state": "current"},
                    ],
                    "back": {"label": "Parish settings", "url": "/parish-settings"},
                },
            },
        ),
        (
            "/background",
            "background",
            background | {"table": background_table(PageWindow(1, 50), True)},
        ),
        # The pages the shared tables' own controls lead to, at the exact
        # query strings those controls carry (#478): the Ministry table
        # sorted by name the other way, and a longer one, so it has paging
        # controls (#3147), at 25 rows per page (the navigator's own form,
        # then each direction of the Ministry heading); and page 2 of the
        # background tasks.
        (
            "/ministries?" + ministries_table({}).heading_query("name"),
            "ministries",
            catalog_tab | {"table": ministries_table({"sort": "-name"}), "query": ""},
        ),
        *(
            (
                "/ministries-long" + query,
                "ministries",
                catalog_tab | {"table": ministries_table(chosen, more=58), "query": ""},
            )
            for query, chosen in (
                ("", {}),
                ("?" + ministries_table({"size": "25"}).query(1), {"size": "25"}),
                (
                    "?" + ministries_table({"size": "25"}).heading_query("name"),
                    {"size": "25", "sort": "-name"},
                ),
                (
                    "?"
                    + ministries_table({"size": "25", "sort": "-name"}).heading_query(
                        "name"
                    ),
                    {"size": "25", "sort": "name"},
                ),
            )
        ),
        # The Ministry filter form's own GET query (#484): a search that keeps
        # one Ministry and one that matches none.
        *(
            (
                f"/ministries?q={search}&size=50&sort=name",
                "ministries",
                catalog_tab
                | {
                    "table": ministries_table({}, search),
                    "query": search,
                },
            )
            for search in ("Lectors", "Nothing")
        ),
        (
            "/background?" + background_table(PageWindow(1, 50), True).next_query,
            "background",
            background | {"table": background_table(PageWindow(2, 50), False)},
        ),
    ):
        responses[path] = (
            "text/html",
            render_to_string(
                f"stewardship/{template}.html",
                context | {"admin_chrome": admin} | extra,
            ),
        )
    for path, template, extra in delivery_components(NOW):
        chrome = admin | {
            "delivery_unknown": mode_split({"production": 1}, "production")
        }
        shown = {path: chrome}
        # A page drawn again with its Help control (#3196).
        if path in DELIVERY_HELP_PAGES:
            address, *topic = DELIVERY_HELP_PAGES[path]
            shown[address] = chrome | {"page_help": rendering.topic_url(*topic)}
        for address, page_chrome in shown.items():
            responses[address] = (
                "text/html",
                render_to_string(
                    f"stewardship/{template}.html",
                    context | {"admin_chrome": page_chrome} | extra,
                ),
            )
    responses.update(digest_components(context, admin))
    responses.update(report_components(context, admin))
    responses.update(report_email_components(context, admin))
    responses.update(report_editor_components(context, admin))
    responses.update(report_email_copy_components(context, admin))
    responses.update(information_components(context, admin))
    responses.update(log_components(context, admin))
    # Family portal availability while open (#563), and drawn again with its
    # Help control, which opens the family-portal topic (#3196).
    for path, chrome in (
        ("/family-portal", admin),
        (
            "/page-help/family-portal",
            admin | {"page_help": rendering.topic_url("family-portal")},
        ),
    ):
        responses[path] = (
            "text/html",
            render_to_string(
                "stewardship/family-portal-maintenance.html",
                context
                | {
                    "admin_chrome": chrome,
                    "state": SimpleNamespace(
                        closed=False, message="", since=None, actor_id=None
                    ),
                    "message_limit": 500,
                },
            ),
        )
    # The same page once closed, which Close redraws from (#3788).
    responses["/family-portal-closed"] = (
        "text/html",
        render_to_string(
            "stewardship/family-portal-maintenance.html",
            context
            | {
                "admin_chrome": admin,
                "state": SimpleNamespace(
                    closed=True,
                    message="",
                    since=datetime(2026, 10, 5, 12, tzinfo=UTC),
                    actor_id=None,
                ),
            },
        ),
    )
    responses.update(directory_components(context, admin))
    responses.update(followup_components(context, admin))
    responses.update(source_form_components(context, admin))
    responses.update(memberships_to_renew_components(context, admin))
    responses.update(question_answers_components(context, admin))
    responses.update(data_to_fix_components(context, admin))
    responses.update(finish_campaign_components(context, admin))
    responses.update(go_live_families_components(context, admin))
    responses.update(review_worklist_components(context, admin))
    responses.update(pledges_components(context, admin))
    responses.update(financial_components(context, admin))
    responses.update(weekly_components(context, admin))
    responses.update(chart_components(context, admin))
    responses.update(dashboard_components(context, admin))
    responses.update(timeline_components(context, admin))
    responses.update(tabs_components(context, admin))
    responses.update(ministry_leaders_components(context, admin))
    responses.update(find_family_components(context, admin))
    responses.update(user_components(context, admin))
    responses.update(user_timeline_components(context, admin))
    responses.update(security_components(context, admin))
    responses.update(not_found_components(context, admin))
    responses.update(family_error_components(context, admin))
    responses.update(refusal_components(context, admin))
    responses.update(public_pages_components(context, admin))
    responses.update(go_live_components(context, admin))
    responses.update(pause_components(context, admin))
    responses.update(integration_gate_components(context, admin))
    responses.update(send_progress_components(context, admin))
    responses.update(send_history_components(context, admin))
    responses.update(background_components(context, admin))
    responses.update(system_health_components(context, admin))
    responses.update(updates_components(context, admin))
    responses.update(restore_review_components(context, admin))
    responses.update(held_emails_components(context, admin))
    responses.update(hosted_file_components(context, admin))
    responses.update(artwork_components(context, admin))
    responses.update(option_page_components(context, admin))
    responses.update(branding_components(context, admin))
    responses.update(limitations_components(context, admin))
    responses.update(census_components(context, admin))
    responses.update(publication_components(context, admin))
    responses.update(comparison_components(context, admin))
    responses.update(past_campaign_components(context, admin))
    responses.update(report_pages_components(context, admin))
    responses.update(workgroup_components(context, admin))
    responses.update(schedule_list_components(context, admin))
    responses.update(content_catalog_components(context, admin))
    responses.update(content_review_components(context, admin))
    responses.update(content_page_components(context, admin))
    responses.update(in_place_components(context, admin))
    responses.update(live_status_components(context, admin))
    responses.update(
        setup_live_components(context, admin, NOW, SETUP_MAIL_STATUS, setup_draft)
    )
    responses.update(setup_back_path_components(context, admin, NOW))
    responses.update(
        setup_signout_components(
            context,
            admin,
            setup_draft,
            finishing_context(
                checkpoint="validating",
                prepared=False,
                credentials=[],
            ),
        )
    )
    responses.update(
        setup_help_components(
            context,
            admin,
            setup_draft,
            finishing_context(checkpoint="validating", prepared=False, credentials=[]),
        )
    )
    responses.update(setup_check_components(context, admin, NOW))
    responses.update(in_place_commands_components(context, admin))
    responses.update(campaign_test_components(context, admin))
    responses.update(
        setup_order_components(context, admin, NOW, SETUP_MAIL_STATUS, setup_draft)
    )
    responses.update(setup_backup_components(context, admin, setup_draft))
    responses.update(backup_test_components(context, admin))
    responses.update(family_test_components(context, admin))
    responses.update(upload_defaults_components(context, admin))
    responses.update(settings_components(context, admin))
    responses.update(palette_components(context, admin))
    responses.update(campaign_settings_components(context, admin))
    responses.update(campaign_work_components(context, admin))
    responses.update(campaign_create_components(context, admin))
    responses.update(campaign_setup_components(context, admin))
    responses.update(campaign_families_page(context, admin))
    responses.update(menu_components(context, admin))
    responses.update(shell_components(context, admin))
    responses.update(review_work_components(context, admin))
    responses.update(review_wizard_components(context, admin))
    responses.update(home_steps_components(context, admin))
    responses.update(home_overview_components(context, admin))
    responses.update(home_start_components(context, admin))
    responses.update(automation_components(context, admin))
    responses.update(signed_in_components(context, admin))
    responses.update(sign_in_components(context, admin))
    responses.update(admin_error_components(context, admin))
    responses.update(help_components(context, admin))
    responses.update(page_help_components(context, admin))
    responses.update(stepper_components(context, admin))
    responses.update(refresh_schedule_components(context, admin, NOW))
    responses.update(integration_dialog_components(context, admin, NOW))
    responses.update(integration_page_components(context, admin, NOW))
    responses.update(notice_components(context, admin, NOW))
    # The in-place form page's POST answers (#519, #562): refusals answer
    # with the page the view would render (400 with the summary in the
    # region, 200 with it outside, or a 400 denial page without the region),
    # and "plain" answers 200 with a page that lacks the form's region,
    # without a redirect.
    posts = (
        IN_PLACE_POSTS
        | DELIVERY_POSTS
        | in_place_commands_posts(context, admin)
        | setup_check_posts()
        | campaign_test_posts(context, admin)
        | backup_test_posts(context, admin)
        | AUTOMATION_POSTS
        | SIGNED_IN_POSTS
        | FOLLOWUP_POSTS
        | PUBLICATION_POSTS
        | INFORMATION_POSTS
        | FIND_FAMILY_POSTS
        | SECURITY_POSTS
        | LIVE_STATUS_POSTS
        | SETUP_LIVE_POSTS
        | SETTINGS_POSTS
        | INTEGRATION_DIALOG_POSTS
        | STEPPER_POSTS
        | SETUP_ORDER_POSTS
        | SETUP_BACKUP_POSTS
        | CAMPAIGN_SETTINGS_POSTS
        | CAMPAIGN_CREATE_POSTS
        | SCHEDULE_LIST_POSTS
        | HOSTED_FILE_POSTS
        | UPDATES_POSTS
        | USER_POSTS
        | WORKGROUP_POSTS
        | ARTWORK_POSTS
        | BRANDING_POSTS
        | CONTENT_CATALOG_POSTS
        | CONTENT_REVIEW_POSTS
        | open_form_posts(context, admin)
        | family_test_posts(context, admin)
        | upload_defaults_posts()
        | PAST_CAMPAIGN_POSTS
        | CAMPAIGN_SETUP_POSTS
        | {
            f"{IN_PLACE_FORM}/refuse": (400, None, responses["/in-place-refused"][1]),
            f"{IN_PLACE_FORM}/invalid": (200, None, responses["/in-place-invalid"][1]),
            f"{IN_PLACE_FORM}/denied": (400, None, responses["/in-place-denied"][1]),
            f"{IN_PLACE_FORM}/plain": (200, None, responses["/in-place-plain"][1]),
        }
    )
    for filename, kind in (
        ("ui-v1.css", "text/css"),
        ("ui-v1.js", "application/javascript"),
        ("admin-gate-v1.js", "application/javascript"),
        ("admin-menu-v1.js", "application/javascript"),
        ("admin-menu-state-v1.js", "application/javascript"),
        ("remember-open-v1.js", "application/javascript"),
        ("home-start-v1.js", "application/javascript"),
        ("find-family-v1.js", "application/javascript"),
        ("date-format-v1.js", "application/javascript"),
        ("family-v1.js", "application/javascript"),
        ("family-support-v1.js", "application/javascript"),
        ("family-session-v1.js", "application/javascript"),
        ("family-assisted-v1.js", "application/javascript"),
        ("family-login-v1.js", "application/javascript"),
        ("digest-v1.js", "application/javascript"),
        ("updates-v1.js", "application/javascript"),
        ("report-v1.js", "application/javascript"),
        ("users-v2.js", "application/javascript"),
        ("report-email-editor-v1.js", "application/javascript"),
        ("content-editor-v1.js", "application/javascript"),
        ("image-dialog-v1.js", "application/javascript"),
        ("link-dialog-v1.js", "application/javascript"),
        ("content-editor-v1.css", "text/css"),
        ("phone-v1.js", "application/javascript"),
        ("live-status-v1.js", "application/javascript"),
        ("system-health-v1.js", "application/javascript"),
        ("refresh-schedule-v1.js", "application/javascript"),
        ("campaign-families-v1.js", "application/javascript"),
        ("campaign-start-v1.js", "application/javascript"),
        ("calendar-v1.js", "application/javascript"),
        ("session-v1.js", "application/javascript"),
        ("local-sign-in-v1.js", "application/javascript"),
        ("sign-in-refused-v1.js", "application/javascript"),
        ("open-form-v1.js", "application/javascript"),
        ("open-form-ask-v1.js", "application/javascript"),
        ("session-v1.css", "text/css"),
        ("help-centre-v1.js", "application/javascript"),
        ("share-options-v1.js", "application/javascript"),
        ("page-order-v1.js", "application/javascript"),
        ("question-editor-v1.js", "application/javascript"),
        ("share-preview-v1.js", "application/javascript"),
        ("chart-v1.js", "application/javascript"),
        ("chart-v1.css", "text/css"),
    ):
        asset = f"stewardship/{filename}"
        responses[f"/static/{asset}"] = (kind, shipped(asset))
    # Every revamp sheet (stewardship-*.css: the Admin bases' own, the shared
    # partials' and each converted group's page sheet, #2420), by name, so a
    # group that converts adds no line here.
    sheets = Path(finders.find("stewardship/stewardship-admin.css")).parent
    # The form parts' pictures (#1063), by name too.
    for path in sorted(sheets.glob("form-parts/*.svg")):
        responses[f"/static/stewardship/form-parts/{path.name}"] = (
            "image/svg+xml",
            shipped(f"stewardship/form-parts/{path.name}", path),
        )
    # The palettes' own (#3012) are beside them.
    for path in sorted(
        (*sheets.glob("stewardship-*.css"), *sheets.glob("palettes/*.css"))
    ):
        asset = f"stewardship/{path.relative_to(sheets).as_posix()}"
        responses[f"/static/{asset}"] = ("text/css", shipped(asset, path))
    # The shared family layer (#2615), its shell (#2627) and its toggletip,
    # which every page with a tip runs (#2728).
    for filename, kind in (
        ("parishkit.css", "text/css"),
        ("fallback-light.css", "text/css"),
        ("comfortable.css", "text/css"),
        ("shell.css", "text/css"),
        ("shell.js", "application/javascript"),
        # The collapsible menu groups (UI-R-008), which the sidebar opts into.
        ("nav-groups.css", "text/css"),
        ("nav-groups.js", "application/javascript"),
        ("theme.js", "application/javascript"),
        ("icons.svg", "image/svg+xml"),
        ("toggletip.css", "text/css"),
        ("toggletip.js", "application/javascript"),
        # The pinned row actions (#3277), which every Admin page loads.
        ("pinned-actions.css", "text/css"),
        ("pinned-actions.js", "application/javascript"),
        # The tab row's end-fade mark (#3423), which every Admin page loads.
        ("tabs.js", "application/javascript"),
        # The shared help panel, which an Admin page with a Help control
        # loads (#3196).
        ("help.css", "text/css"),
        ("help.js", "application/javascript"),
        # Drag to reorder, which Share options loads (#2995, UI-R-019).
        ("reorder.css", "text/css"),
        ("reorder.js", "application/javascript"),
    ):
        asset = f"parishkit/{filename}"
        responses[f"/static/{asset}"] = (kind, shipped(asset))
    # The chart engine's vendored bundles (#477), served as the page loads them.
    for asset in VENDORED:
        responses[f"/static/{asset.static_name}"] = (
            "application/javascript",
            shipped(asset.static_name, asset.path),
        )

    logo = BytesIO()
    Image.new("RGB", (1024, 512), "blue").save(logo, format="PNG")
    for prefix in (
        "/branding/",
        "/admin/parish/logos/assets/",
        "/admin/setup/branding/assets/",
    ):
        responses[f"{prefix}{branding_asset['pk']}.png"] = (
            "image/png",
            logo.getvalue(),
        )
    # Where Open form's hand-off lands (#529): the Family portal.
    responses["/family/"] = (
        "text/html",
        "<!doctype html><html lang=en><title>Family form</title><h1>Family form</h1>",
    )
    # A hosted image (#346) served from the same origin, like /files/<token>.
    responses[f"/files/{IMAGE_TOKEN}"] = ("image/png", logo.getvalue())
    # Every fixture page with a change-gated form (#921, #1330), so the
    # change gate's guard (test_editor_gates.py) checks each one's hidden
    # fields, including fixtures added later.
    responses["/change-gate-index"] = (
        "text/plain",
        "\n".join(
            sorted(
                path
                for path, (kind, body) in responses.items()
                if kind == "text/html"
                and isinstance(body, str)
                and "data-require-change=" in body
            )
        ),
    )

    # Read-only views: every module shares these maps now, so a test or
    # handler that tried to change one would fail instead of leaking the
    # change into later modules.
    return MappingProxyType(responses), MappingProxyType(posts)


@pytest.fixture(scope="session")
def component_origin(component_responses):
    """An exact response allowlist avoids exposing source files through the server.

    One server for the whole session: the handler only reads the maps and
    module-level path sets, and keeps no state between requests (#2021).
    """
    responses, posts = component_responses

    class Handler(BaseHTTPRequestHandler):
        """Suppress raw request logging; unknown routes are intentionally empty."""

        def do_GET(self):
            """Serve only exact pre-rendered component fixtures with actual CSP.

            A path not served exactly is tried with its query's pairs
            sorted (``automation_components.canonical``), so a page may send
            its state in any order. Automation access's race tests (#621)
            and the participation report's zone race test (#519) get some
            answers after a pause, and ``setup_order_components.REDIRECTS``
            answer with a redirect.
            """
            path = self.path if self.path in responses else canonical(self.path)
            if path == "/admin/session/status":
                # Every Admin page may ask (#4061). It says nothing here, so
                # the page keeps its own deadlines, and is no failed request.
                self.send_response(204)
                self.end_headers()
                return
            if path in SETUP_ORDER_REDIRECTS:
                # A page address the real view redirects (#1505); Playwright
                # cannot fulfil a redirect from a route on every engine.
                self.send_response(302)
                self.send_header("Location", SETUP_ORDER_REDIRECTS[path])
                self.end_headers()
                return
            if path in AUTOMATION_SLOW_GETS | REPORT_SLOW_GETS:
                time.sleep(1.5)
            kind, body = responses.get(path, ("text/plain", ""))
            # An ended export's status page answers 410 Gone (#1398).
            status = 410 if path in IN_PLACE_GONE else 200
            self.send_response(status if path in responses else 404)
            self.send_header(
                "Content-Type",
                kind if kind == "image/png" else kind + "; charset=utf-8",
            )
            # Setup's Parish logos and Parish logos preview the chosen file
            # as a blob: image, so their responses ask for that policy as
            # the real views do (#2270, #2279).
            self.send_header(
                "Content-Security-Policy",
                CSP_BLOB_IMAGES if path.startswith(BLOB_IMAGE_PAGES) else CSP,
            )
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else body.encode())

        def log_message(self, *args):
            """Fixture HTTP traffic must not generate private request diagnostics."""

        def do_POST(self):
            """Fixtures never issue external redirects, even to synthetic identities.

            One path answers as an expired session does, with a redirect to
            the sign-in page, so the in-place table tests (#478) can see a
            real redirect, which Playwright cannot fulfil from a route on
            every engine. The in-place form page's paths (#519) answer as
            ``in_place_components.POSTS`` lists, and the two follow-up Save
            forms' update paths as ``followup_components.POSTS`` and
            ``information_components.POSTS`` list.
            """
            # Read the body before answering: closing the connection with
            # an unread request body can reset it before the answer arrives.
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            # Go live's Check step posts every action to its own address,
            # answered by the posted action (#1585).
            answer = go_live_action(self.path, body, responses)
            if answer is not None:
                status, location, page = answer
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Security-Policy", CSP)
                self.end_headers()
                self.wfile.write(page.encode())
                return
            # The repeat rules' date list (#2092), drawn as the view draws it.
            listed = repeat_dates_answer(
                self.path, body, self.headers.get("Content-Type") or ""
            )
            if listed is not None:
                self.send_response(listed[0])
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Security-Policy", CSP)
                self.end_headers()
                self.wfile.write(listed[1].encode())
                return
            if self.path == "/redirect-to-login":
                self.send_response(303)
                self.send_header("Location", "/login")
                self.end_headers()
                return
            if self.path in posts:
                # An answer may name its media type (a typed error's JSON,
                # which a script's fetch gets from the real views); a page
                # is HTML.
                status, location, body, *kind = posts[self.path]
                if self.path in IN_PLACE_SLOW:
                    time.sleep(1.5)
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                media = kind[0] if kind else "text/html"
                self.send_header("Content-Type", f"{media}; charset=utf-8")
                self.send_header("Content-Security-Policy", CSP)
                self.end_headers()
                self.wfile.write(body.encode())
                return
            self.send_response(405)
            self.end_headers()

    class Server(ThreadingHTTPServer):
        """A listen backlog deep enough for a page's parallel asset requests.

        Each HTTP/1.0 response closes its connection, so a page opens one
        connection per asset at once. With the default backlog of 5 the
        kernel reset the overflow now and then (net::ERR_CONNECTION_RESET), a
        script such as a report's never ran, and tests that
        depend on it failed intermittently.
        """

        request_queue_size = 128

    server = Server(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# Every axe.run skips axe's stylesheet preload. The preload reads an
# @import's address as written and resolves it against the page, not the
# sheet that imports it, so on a page whose sheet imports another (the
# classic Admin pages' bridge did, #2662, until #3076; no sheet does now)
# it fetches addresses that answer 404, and it injects an inline <style>
# that the CSP refuses: errors the tests' error checks would blame on the
# page. Two axe rules use the
# preload: css-orientation-lock (the CSSOM) and no-autoplay-audio (media).
# The first is experimental, so it never runs under the tests' tags, and the
# app has no audio or video, so turning the preload off loses no rule the
# suite runs.
#
# Every axe.run also leaves out of target-size each control under 24 px
# that straddles the shell's sticky top bar (below 60rem; UI conventions,
# "The shell", #2952). With a box showing a sliver under 3 px below the
# bar, or lying under the bar with its top above the window, axe's
# target-offset measures from what the bar leaves uncovered (even the part
# above the window, which nobody can see or tap; elementsFromPoint finds
# nothing covering it there) to the bar's menu button and reports it
# within 24 px. axe skips that pair for a fixed bar (findNearbyElms pairs
# fixed only with fixed), not a sticky one, and WCAG's Understanding of
# 2.5.8 exempts a target while content obscures it after a user
# interaction (here, scrolling under the bar). When such a control is
# showing, the scan runs every other rule the caller chose as usual, then
# target-size alone with those controls in axe's exclude context, and
# merges the two results. Nothing scrolls, moves the pointer or changes
# focus, so a tip, toggletip or panel the test opened stays as it was. A
# page with no sticky bar, or nothing across it, is scanned once, as it
# stands. axe.runPlain scans every control, the straddling ones too, for
# the test that pins the finding (test_axe_sticky_bar.py). No caller passes
# a callback: the wrappers refuse one.
AXE_WRAPPER = """
;(() => {
  const run = axe.run.bind(axe);
  const TARGET = "target-size";
  const TYPES = ["violations", "passes", "incomplete", "inapplicable"];
  const noCallback = (args) => {
    if (args.length > 2 || typeof args[1] === "function") {
      throw new TypeError("axe.run takes (context, options) here; await it");
    }
  };
  axe.runPlain = (...args) => {
    noCallback(args);
    const [context = document, options = {}] = args;
    return run(context, {preload: false, ...options});
  };
  // Every control under 24 px across the sticky bar's lower edge or the
  // window's top; none while the bar is not sticky or not shown.
  const straddling = () => {
    const bar = document.querySelector(".topbar");
    if (!bar || getComputedStyle(bar).position !== "sticky"
        || !bar.getClientRects().length) return [];
    const edge = bar.getBoundingClientRect().bottom;
    const across = (box, line) => box.top < line && box.bottom > line;
    return [...document.querySelectorAll("a[href], button, input, select,"
        + " textarea, summary, [tabindex]:not([tabindex='-1'])")]
      .filter((node) => {
        const box = node.getBoundingClientRect();
        return !bar.contains(node) && node.getClientRects().length
          && (box.width < 24 || box.height < 24)
          && (across(box, edge) || across(box, 0));
      });
  };
  // The caller's context with these nodes excluded too. A context object
  // has include or exclude; anything else is what to include.
  const excluding = (context, nodes) => {
    const spec = context && typeof context === "object"
      && ("include" in context || "exclude" in context)
      ? context : {include: context};
    const list = (value) => value == null ? []
      : typeof value !== "string" && typeof value[Symbol.iterator] === "function"
        ? [...value] : [value];
    return {...spec, include: spec.include ?? document,
      exclude: [...list(spec.exclude), ...nodes]};
  };
  // The caller's options narrowed to target-size alone (only true) or to
  // every rule but it (only false), or null if that leaves nothing. A
  // runOnly list of rules names them outright; over tags or the default
  // set, the rules option switches rules off.
  const narrowed = (options, only) => {
    const {runOnly} = options;
    if (runOnly && /^rules?$/.test(runOnly.type)) {
      const values = runOnly.values.filter((id) => (id === TARGET) === only);
      return values.length ? {...options, runOnly: {...runOnly, values}} : null;
    }
    const rules = {...options.rules};
    for (const {ruleId} of axe.getRules()) {
      if ((ruleId === TARGET) !== only) {
        rules[ruleId] = {...rules[ruleId], enabled: false};
      }
    }
    return {...options, rules};
  };
  axe.run = async (...args) => {
    noCallback(args);
    const [context = document, options = {}] = args;
    const nodes = straddling();
    if (!nodes.length) return axe.runPlain(context, options);
    const rest = narrowed(options, false);
    const target = narrowed(options, true);
    const first = rest && await axe.runPlain(context, rest);
    const second = target && await axe.runPlain(excluding(context, nodes), target);
    if (!first || !second) return first || second;
    for (const type of TYPES) first[type] = [...first[type], ...second[type]];
    return first;
  };
})();
"""


@pytest.fixture(scope="module")
def axe_source():
    """Pinned test-only accessibility scanner, not a browser-delivered
    dependency, with its stylesheet preload off and target-size leaving out
    controls straddling the sticky top bar (AXE_WRAPPER)."""
    path = Path(__file__).parent / "node_modules/axe-core/axe.min.js"
    assert path.is_file(), "Run npm ci --prefix tests/stewardship/browser."
    return path.read_text() + AXE_WRAPPER
