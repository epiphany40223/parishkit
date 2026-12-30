"""Home as a busy Administrator's overview dashboard (#1673).

``PATH`` is an Administrator's Home on an active Production campaign with
every module on: two System health problems, failed background tasks,
automation notices to acknowledge, a Family participation row, every
campaign-end list with its count and the updates line. The fold test reads
it at 1366 x 768, with the sidebar, and at 390 px.
"""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts import admin_context, admin_navigation
from parishkit.stewardship.accounts.admin_dashboard import campaign_facts, family_tiles
from parishkit.stewardship.accounts.memberships_ending import EndingMemberships
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.update_settings_form import USUAL
from parishkit.stewardship.campaigns.domain import Percentage
from parishkit.stewardship.jobs.delivery_metadata import mode_split
from parishkit.stewardship.update_notes import Choice, NewVersion, settings_fault
from parishkit.stewardship.update_policy import DAMAGED, Found
from parishkit.stewardship.update_status import InUse, Trouble, Updates

PATH = "/home-overview"
# The same Home when updates are not in order, or not set up (#3553).
UPDATE_FAILED_PATH = "/home-update-failed"
UPDATE_HELD_PATH = "/home-update-held"
UPDATE_STALE_PATH = "/home-update-stale"
UPDATE_STOPPED_PATH = "/home-update-stopped"
# The updater's policy has checks turned off (#3641).
UPDATES_OFF_PATH = "/home-updates-off"
# Updates on hold for the campaign, or waiting for off-site copies (#4014), and
# settings the updater cannot use (#3214): it goes by its good copy, or by none.
UPDATES_HOLD_PATH = "/home-updates-hold"
UPDATES_OFFSITE_PATH = "/home-updates-offsite"
UPDATES_SETTINGS_PATH = "/home-updates-settings"
UPDATES_BARRED_PATH = "/home-updates-barred"
UPDATES_MISSING_PATH = "/home-updates-missing"
UPDATES_UNREADABLE_PATH = "/home-updates-unreadable"
# The same Home with two campaign Ministries nobody leads (#3801).
LEADERLESS_PATH = "/home-leaderless"
# The same again with campaign Ministries gone from ParishSoft (#3885): a
# fourth line of Needs attention, its number at its widest, and the panel.
MISSING_PATH = "/home-missing-ministries"
# The same with a stopped invitation instead (#4051): its longest words, as a
# fourth line. The reminder's has one Family left.
STOPPED_PATH = "/home-stopped-invitation"
STOPPED_REMINDER_PATH = "/home-stopped-reminder"
# The same with new Ministry leaders who aren't users yet (#4064).
NEW_LEADERS_PATH = "/home-new-leaders"
# The same with Ministry memberships that end before the campaign does (#4152),
# at the line's longest.
MEMBERSHIPS_ENDING_PATH = "/home-memberships-ending"
# A Testing draft's Home without and with that line (#4170), and with it in the
# last three days, when it also says that the campaign isn't live.
DRAFT_PATH = "/home-overview-draft"
DRAFT_ENDING_PATH = "/home-overview-draft-ending"
DRAFT_LATE_PATH = "/home-overview-draft-late"
# A busy Home in the campaign's last week (#527), and once it has closed.
LAST_WEEK_PATH = "/home-overview-last-week"
CLOSED_OVERVIEW_PATH = "/home-overview-closed"
CAMPAIGN = SimpleNamespace(
    pk=UUID(int=1673),
    state="active",
    delivery_paused=False,
    ever_active=True,
    structural_locked=True,
    active_configuration=SimpleNamespace(
        name="Stewardship 2027",
        ends_at=datetime(2154, 11, 10, tzinfo=UTC),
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


def unusable(read_at, *, copy, ready):
    """The real ``Fault`` of a damaged file (#4058), beside a good ``copy`` or
    none; ``ready`` is whether a save can replace it."""
    in_use = InUse("last good copy" if copy else "default", USUAL, read_at)
    report = Updates("known", in_use=in_use)
    return settings_fault(report, Found(DAMAGED, "mark"), ready)


def updates_states(now):
    """Each address, and what the updater's status file says there (#3553)."""
    checked, updated = now - timedelta(hours=5), now - timedelta(days=12)
    old = now - timedelta(days=4)
    failed = Trouble("failed", checked, "1.62.0", "health")
    held, stale = Trouble("held"), Trouble("stale", old)
    stopped = Trouble("stopped", checked)
    unused = unusable(checked, copy=True, ready=True)
    barred = unusable(checked, copy=False, ready=False)
    return {
        PATH: Updates("known", None, checked, updated, True),
        LEADERLESS_PATH: Updates("known", None, checked, updated, True),
        MISSING_PATH: Updates("known", None, checked, updated, True),
        UPDATE_FAILED_PATH: Updates("known", None, checked, checked, False, failed),
        UPDATE_HELD_PATH: Updates("known", None, checked, checked, False, held),
        UPDATE_STALE_PATH: Updates("known", None, old, updated, True, stale),
        UPDATE_STOPPED_PATH: Updates("known", None, checked, updated, True, stopped),
        UPDATES_OFF_PATH: Updates("known", None, checked, updated, True, allowed=None),
        UPDATES_HOLD_PATH: Updates("known", None, checked, updated, True),
        UPDATES_OFFSITE_PATH: Updates("known", None, checked, updated, True, stopped),
        UPDATES_SETTINGS_PATH: Updates("known", None, checked, updated, True, unused),
        UPDATES_BARRED_PATH: Updates("known", None, checked, updated, True, barred),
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


def draft_homes(context, admin, dashboard):
    """A busy Testing draft's Home (#4170), 20 days before its start or two.

    As the index view draws it: the Testing banner, the draft's own menu, Continue
    campaign setup first in Next steps, Testing's words under the response
    tiles, and Ministries that have no leader yet."""
    now = context["server_now"]
    actor = Principal(UUID(int=1), frozenset({"administrator"}))
    configuration = SimpleNamespace(mode="testing")

    def home(days, **changes):
        """One Home, ``days`` before the start."""
        start = now.date() + timedelta(days=days)
        settings = vars(CAMPAIGN.active_configuration) | {
            "start_date": start,
            "end_date": start + timedelta(days=33),
        }
        draft = SimpleNamespace(
            **vars(CAMPAIGN)
            | {
                "state": "draft",
                "ever_active": False,
                "structural_locked": False,
                "active_configuration": SimpleNamespace(**settings),
            }
        )
        items = admin_context._navigation_items(
            actor, True, draft, configuration, parishsoft_data=True
        )
        sections, _breadcrumbs = admin_navigation.build(
            SimpleNamespace(
                url_name="index", namespace=admin_navigation.NAMESPACE, kwargs={}
            ),
            items,
        )
        admin_context.attach_counts(sections, COUNTS)
        return (
            "text/html",
            render_to_string(
                "stewardship/home.html",
                context
                | {
                    "admin_chrome": admin
                    | {
                        "sections": sections,
                        "breadcrumbs": [],
                        "entries": {item.name: item for item in items},
                    },
                    "principal": actor,
                    "configuration": configuration,
                    "dashboard": dashboard
                    | {
                        "campaign": draft,
                        "campaign_facts": campaign_facts(draft, now),
                        "next_mail": {
                            "kind": "initial",
                            "due_at": now + timedelta(days=days),
                        },
                        "family_tiles": family_tiles(
                            FAMILIES, recent=FAMILIES["recent"], testing=True
                        ),
                        "setup_next": SimpleNamespace(
                            key="mail_test",
                            label="Preview and test email",
                            url="/admin/campaign/content/1/test/",
                        ),
                        "test_email": UUID(int=9),
                        # No Ministry has its leader yet (#4227).
                        "leaderless": 71,
                    }
                    | changes,
                },
            ),
        )

    ending = {"memberships_ending": EndingMemberships(1972, date(2026, 9, 30))}
    return {
        DRAFT_PATH: home(20),
        DRAFT_ENDING_PATH: home(20, **ending),
        # Without the failed tasks: four lines, as many as share a row.
        DRAFT_LATE_PATH: home(2, failed_tasks=0, **ending),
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
        # With a failed email among them, the line at its longest (#4415).
        "failed_tasks": 3,
        "failed_emails": True,
        "automation_pending": 2,
        "installed": "1.61.0",
    }

    def home(updates, shell=chrome, **changes):
        """One Home, with ``changes`` to the dashboard's values."""
        return (
            "text/html",
            render_to_string(
                "stewardship/home.html",
                context
                | {
                    "admin_chrome": shell,
                    "principal": actor,
                    "configuration": configuration,
                    "dashboard": dashboard | {"updates": updates} | changes,
                },
            ),
        )

    states = updates_states(now)
    leaderless = {"leaderless": 2}
    missing = leaderless | {"ministry_catalog": missing_ministries(now)}
    new = NewVersion("ready", "1.62.0", now - timedelta(days=3))
    hold = {"update_choice": Choice("held", now - timedelta(minutes=10))}
    hold["new_version"] = new
    changes = {LEADERLESS_PATH: leaderless, MISSING_PATH: missing}
    changes[UPDATES_HOLD_PATH] = hold
    # The longest words, where the server installs updates by itself.
    young = NewVersion("young", "1.63.0", now + timedelta(days=2))
    changes[UPDATE_FAILED_PATH] = {"new_version": young}
    changes[UPDATES_OFFSITE_PATH] = {
        "update_choice": Choice("offsite", now),
        "new_version": new._replace(kind="found"),
    }
    invitation = SimpleNamespace(kind="initial", families=1031)
    reminder = SimpleNamespace(kind="reminder", families=1)
    # The last week's date is the longest an American style writes; a closed
    # campaign has no days left and no next mailing.
    last_week = {"days_left": 6, "extend_until": date(2026, 9, 16)}
    closed = SimpleNamespace(**vars(CAMPAIGN) | {"state": "closed"})
    # Testing email is long settled by then, so Sent mail has its one count: at
    # four cards to a row its second link would take a line of its own.
    settled = chrome | {"delivery_unknown": mode_split({"production": 2}, "production")}
    drafts = draft_homes(context, admin, dashboard | {"updates": states[PATH]})
    return (
        {
            path: home(updates, **changes.get(path, {}))
            for path, updates in states.items()
        }
        | drafts
        | {
            STOPPED_PATH: home(states[PATH], stopped_send=invitation, **leaderless),
            STOPPED_REMINDER_PATH: home(states[PATH], stopped_send=reminder),
            NEW_LEADERS_PATH: home(states[PATH], new_leaders=71, **leaderless),
            MEMBERSHIPS_ENDING_PATH: home(
                states[PATH],
                memberships_ending=EndingMemberships(1972, date(2026, 9, 30)),
                **leaderless,
            ),
            LAST_WEEK_PATH: home(states[PATH], campaign_facts=last_week, **missing),
            CLOSED_OVERVIEW_PATH: home(
                states[PATH],
                settled,
                campaign=closed,
                campaign_facts={},
                next_mail=None,
                **leaderless,
            ),
        }
    )
