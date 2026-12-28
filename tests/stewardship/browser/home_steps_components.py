"""Home's Next steps panel with the real menu code (ADM-12.21, NAV-18).

``PATH`` is an Administrator's Home on an active Production campaign with
the Ministry module off, so Ministry follow-up is greyed out with the menu's
reason, Additional information carries an open count and two emails may not
have arrived. ``PHONE_PATH`` is the same page; the test reads it at 320 px.
``CLOSED_PATH`` is an Administrator's Home on a closed campaign with the
Ministry module and the census (#1590): Finish the campaign, Memberships to
renew, the campaign-end lists, each with its count, then what else is left (#527).
``CLOSED_PAUSED_PATH`` is the same campaign closed while mail was paused. Home
is only the Administrator's (#1726); Staff and Ministry leaders sign in to My
review work (``review_work_components``).
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts import admin_context, admin_navigation
from parishkit.stewardship.accounts.admin_dashboard import family_tiles
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.campaigns.domain import Percentage
from parishkit.stewardship.jobs.delivery_metadata import mode_split

PATH = "/home-next-steps"
# Home's Family participation counts, as admin_dashboard.summary reads them.
FAMILIES = {
    "active": 410,
    "eligible": 400,
    "participation": Percentage(150, 400),
    "responded": 160,
    "eligible_responded": 150,
    "recent": 12,
}
CAMPAIGN = SimpleNamespace(
    pk=UUID(int=1522),
    state="active",
    delivery_paused=False,
    ever_active=True,
    structural_locked=True,
    active_configuration=SimpleNamespace(
        name="Stewardship 2027",
        ends_at=datetime(2154, 11, 10, tzinfo=UTC),
        start_date=None,
        end_date=None,
        timezone="America/New_York",
        values={"modules": ["financial"]},
    ),
)
COUNTS = {"information_queue": 3}
CLOSED_PATH = "/home-next-steps-closed"
CLOSED_PAUSED_PATH = "/home-next-steps-closed-paused"
CLOSED = SimpleNamespace(
    **(
        vars(CAMPAIGN)
        | {
            "state": "closed",
            "active_configuration": SimpleNamespace(
                **(
                    vars(CAMPAIGN.active_configuration)
                    | {"values": {"modules": ["financial", "ministry", "census"]}}
                )
            ),
        }
    )
)
CLOSED_COUNTS = {
    "census_changes": 4,
    "ministry_entry": 5,
    "information_queue": 3,
    "ministry_report": 2,
}
# Emails that may not have arrived: two in Production, one in Testing.
UNKNOWN = mode_split({"production": 2, "testing": 1}, "production")


def components(context, admin):
    """Home as the index view renders it for an Administrator, with Next steps."""
    actor = Principal(UUID(int=1), frozenset({"administrator"}))
    configuration = SimpleNamespace(mode="production")
    # ParishSoft data is present, so the menu runs no query (it would need a DB).
    items = admin_context._navigation_items(
        actor, True, CAMPAIGN, configuration, parishsoft_data=True
    )
    sections, _breadcrumbs = admin_navigation.build(
        SimpleNamespace(
            url_name="index", namespace=admin_navigation.NAMESPACE, kwargs={}
        ),
        items,
    )
    admin_context.attach_counts(sections, COUNTS)
    chrome = admin | {
        "sections": sections,
        "breadcrumbs": [],
        "delivery_unknown": UNKNOWN,
    }
    html = render_to_string(
        "stewardship/home.html",
        context
        | {
            "admin_chrome": chrome,
            "principal": actor,
            "configuration": configuration,
            "dashboard": {
                "campaign": CAMPAIGN,
                "refreshed_at": None,
                "families": FAMILIES,
                "family_tiles": family_tiles(FAMILIES, recent=FAMILIES["recent"]),
            },
        },
    )
    return (
        {PATH: ("text/html", html)}
        | health_components(context, admin, chrome, actor, configuration)
        | {
            CLOSED_PATH: closed_home(context, admin, CLOSED),
            CLOSED_PAUSED_PATH: closed_home(
                context,
                admin,
                SimpleNamespace(**vars(CLOSED) | {"delivery_paused": True}),
            ),
        }
    )


def closed_home(context, admin, campaign):
    """An Administrator's Home on the closed ``campaign`` (#1590).

    The menu is the real one, with the counts the chrome would read,
    Ministry requests' To enter by hand count among them (R39 finding 2).
    """
    configuration = SimpleNamespace(mode="production")
    actor = Principal(UUID(int=2), frozenset({"administrator"}))
    items = admin_context._navigation_items(
        actor, True, campaign, configuration, parishsoft_data=True
    )
    sections, _breadcrumbs = admin_navigation.build(
        SimpleNamespace(
            url_name="index", namespace=admin_navigation.NAMESPACE, kwargs={}
        ),
        items,
    )
    admin_context.attach_counts(sections, CLOSED_COUNTS)
    chrome = admin | {"sections": sections, "breadcrumbs": []}
    html = render_to_string(
        "stewardship/home.html",
        context
        | {
            "admin_chrome": chrome,
            "principal": actor,
            "configuration": configuration,
            "dashboard": {"campaign": campaign, "refreshed_at": None},
        },
    )
    return ("text/html", html)


# Home with System health problems and a critical-problems banner (#1214):
# an error and two warnings, counted in one line since #1673, and a banner
# group whose problem is current.
HEALTH_PATH = "/home-health"
# Home with the shared kinds of #1214's slice 1: an unknown No-reminders
# WorkGroup while Reminders are scheduled, a backup key that cannot be
# checked, a requested backup never picked up, and (Production) off-site
# copies not set up; Home counts them in one line since #1673.
SHARED_PATH = "/home-health-shared"
# Home whose one problem is the newest Slack alert, which failed (#3457): its
# task is also the one that failed in the past 24 hours.
SLACK_PATH = "/home-health-slack"


def health_components(context, admin, chrome, actor, configuration):
    """Home as an Administrator sees it while System health lists problems."""
    from datetime import timedelta

    from parishkit.stewardship.audit.critical_events import summary
    from parishkit.stewardship.source.refresh_status import FullRefreshStatus
    from parishkit.stewardship.system_health import Problem, Subject

    now = context["server_now"]
    failed = now - timedelta(hours=2)
    problems = (
        Problem("sender_halted", (Subject("mail-dispatch", "mail"),), now),
        Problem("source_failed", at=failed),
        Problem("backup_offsite_failed", at=now - timedelta(hours=5)),
    )
    banner = chrome | {
        "critical_count": 2,
        "critical_limit": 500,
        "critical_shown": "shown",
        "critical_events": summary({"source_destructive_change": 1, "task_failed": 1}),
    }
    html = render_to_string(
        "stewardship/home.html",
        context
        | {
            "admin_chrome": banner,
            "principal": actor,
            "configuration": configuration,
            "dashboard": {
                "campaign": CAMPAIGN,
                "refreshed_at": None,
                "full_refresh": FullRefreshStatus(
                    now - timedelta(days=1), failed, False, failed_task_id=UUID(int=7)
                ),
                "can_view_task": True,
                "can_refresh": True,
                "refresh_key": "component-key",
                "health_problems": problems,
                "health_severity": "error",
            },
        },
    )
    shared = (
        Problem(
            "workgroup_missing",
            workgroup="Do not remind",
            detail="reminders_scheduled",
        ),
        Problem(
            "backup_request_failed",
            at=now - timedelta(hours=1),
            detail="not_picked_up",
        ),
        Problem("offsite_missing"),
    )
    shared_html = render_to_string(
        "stewardship/home.html",
        context
        | {
            "admin_chrome": chrome,
            "principal": actor,
            "configuration": configuration,
            "dashboard": {
                "campaign": CAMPAIGN,
                "refreshed_at": None,
                "health_problems": shared,
                "health_severity": "error",
                # An unreadable backup key keeps System health from
                # opening, so Home states it instead of counting it.
                "health_lines": (Problem("backup_key_unchecked"),),
                "offsite_unset": True,
            },
        },
    )
    slack_html = render_to_string(
        "stewardship/home.html",
        context
        | {
            "admin_chrome": chrome,
            "principal": actor,
            "configuration": configuration,
            "dashboard": {
                "campaign": CAMPAIGN,
                "refreshed_at": None,
                "health_problems": (
                    Problem(
                        "slack_alert_failed",
                        at=now - timedelta(minutes=25),
                        task_id=str(UUID(int=3457)),
                    ),
                ),
                "failed_tasks": 1,
            },
        },
    )
    return {
        HEALTH_PATH: ("text/html", html),
        SHARED_PATH: ("text/html", shared_html),
        SLACK_PATH: ("text/html", slack_html),
    }
