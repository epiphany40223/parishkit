"""Home as a busy Administrator's overview dashboard (#1673).

``PATH`` is an Administrator's Home on an active Production campaign with
every module on: two System health problems, failed background tasks,
automation notices to acknowledge, a Family participation row, every
campaign-end list with its count and the updates line. The fold test reads
it at 1366 x 768, with the sidebar, and at 390 px.
"""

from datetime import date, timedelta
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts import admin_context, admin_navigation
from parishkit.stewardship.accounts.admin_dashboard import campaign_facts, family_tiles
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.campaigns.domain import Percentage
from parishkit.stewardship.jobs.delivery_metadata import mode_split
from parishkit.stewardship.update_status import Trouble, Updates

PATH = "/home-overview"
# The same Home when updates are not in order, or not set up (#3553).
UPDATE_FAILED_PATH = "/home-update-failed"
UPDATE_HELD_PATH = "/home-update-held"
UPDATE_STALE_PATH = "/home-update-stale"
UPDATE_STOPPED_PATH = "/home-update-stopped"
# The updater's policy has checks turned off (#3641).
UPDATES_OFF_PATH = "/home-updates-off"
UPDATES_MISSING_PATH = "/home-updates-missing"
UPDATES_UNREADABLE_PATH = "/home-updates-unreadable"
# The same Home with two campaign Ministries nobody leads (#3801).
LEADERLESS_PATH = "/home-leaderless"
# The same again with campaign Ministries gone from ParishSoft (#3885): a
# fourth line of Needs attention, its number at its widest, and the panel.
MISSING_PATH = "/home-missing-ministries"
CAMPAIGN = SimpleNamespace(
    pk=UUID(int=1673),
    state="active",
    delivery_paused=False,
    ever_active=True,
    structural_locked=True,
    active_configuration=SimpleNamespace(
        name="Stewardship 2027",
        start_date=date(2026, 9, 1),
        end_date=date(2026, 10, 31),
        timezone="America/New_York",
        values={"modules": ["financial", "ministry", "census"]},
    ),
)
# Home's Family participation counts, as admin_dashboard.summary reads them.
FAMILIES = {
    "active": 1084,
    "eligible": 1031,
    "participation": Percentage(412, 1031),
    "responded": 418,
    "eligible_responded": 412,
    "recent": 12,
}
# The menu's open counts, as the chrome reads them.
COUNTS = {
    "census_changes": 4,
    # Ministry requests' To enter by hand count (R39 finding 2).
    "ministry_entry": 12,
    "information_queue": 3,
    "ministry_report": 5,
}


def updates_states(now):
    """Each address, and what the updater's status file says there (#3553)."""
    checked, updated = now - timedelta(hours=5), now - timedelta(days=12)
    old = now - timedelta(days=4)
    failed = Trouble("failed", checked, "1.62.0", "health")
    held, stale = Trouble("held"), Trouble("stale", old)
    stopped = Trouble("stopped", checked)
    return {
        PATH: Updates("known", None, checked, updated, True),
        LEADERLESS_PATH: Updates("known", None, checked, updated, True),
        MISSING_PATH: Updates("known", None, checked, updated, True),
        UPDATE_FAILED_PATH: Updates("known", None, checked, checked, False, failed),
        UPDATE_HELD_PATH: Updates("known", None, checked, checked, False, held),
        UPDATE_STALE_PATH: Updates("known", None, old, updated, True, stale),
        UPDATE_STOPPED_PATH: Updates("known", None, checked, updated, True, stopped),
        UPDATES_OFF_PATH: Updates("known", None, checked, updated, True, allowed=None),
        UPDATES_MISSING_PATH: Updates("missing"),
        UPDATES_UNREADABLE_PATH: Updates("unreadable", trouble=Trouble("unreadable")),
    }


def missing_ministries(now):
    """``ministry_catalog.catalog_notice`` with twelve Ministries gone."""
    return {
        "missing": [
            {"duid": duid, "name": f"Hospitality team {duid}"} for duid in range(1, 13)
        ],
        "refreshes": [
            {
                "promoted_at": now - timedelta(days=1),
                "added": [{"duid": 40, "name": "Lectors", "in_campaign": False}],
                "removed": [{"duid": 41, "name": "Ushers", "in_campaign": False}],
                "renamed": [],
                "more": {"added": 0, "removed": 2, "renamed": 0},
            }
        ],
        "campaign_id": CAMPAIGN.pk,
    }


def components(context, admin):
    """The overview pages, rendered by the real Home template and menu code."""
    from parishkit.stewardship.source.refresh_status import FullRefreshStatus
    from parishkit.stewardship.system_health import Problem, Subject

    now = context["server_now"]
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
        # Both modes have emails that may not have arrived, so the Sent mail
        # card carries its second, Testing link (#1576) in the fold test.
        "delivery_unknown": mode_split({"production": 2, "testing": 1}, "production"),
        "testing": False,
        "entries": {item.name: item for item in items},
    }
    failed = now - timedelta(hours=2)
    dashboard = {
        "campaign": CAMPAIGN,
        "campaign_facts": campaign_facts(CAMPAIGN, now),
        "refreshed_at": now - timedelta(hours=3),
        "full_refresh": FullRefreshStatus(
            now - timedelta(days=1),
            failed,
            False,
            failed_task_id=UUID(int=7),
            data_as_of=now - timedelta(hours=3),
            next_full_at=now + timedelta(hours=14),
        ),
        "can_view_task": True,
        "can_refresh": True,
        "refresh_key": "component-key",
        "health_problems": (
            Problem("sender_halted", (Subject("mail-dispatch", "mail"),), now),
            Problem("source_failed", at=failed),
        ),
        "health_severity": "error",
        "next_mail": {"kind": "reminder", "due_at": now + timedelta(days=2)},
        "families": FAMILIES,
        "family_tiles": family_tiles(FAMILIES, recent=FAMILIES["recent"]),
        "failed_tasks": 3,
        "automation_pending": 2,
        "installed": "1.61.0",
    }
    return {
        path: (
            "text/html",
            render_to_string(
                "stewardship/home.html",
                context
                | {
                    "admin_chrome": chrome,
                    "principal": actor,
                    "configuration": configuration,
                    "dashboard": dashboard
                    | {
                        "updates": updates,
                        "leaderless": 2
                        if path in {LEADERLESS_PATH, MISSING_PATH}
                        else 0,
                        "ministry_catalog": missing_ministries(now)
                        if path == MISSING_PATH
                        else None,
                    },
                },
            ),
        )
        for path, updates in updates_states(now).items()
    }
