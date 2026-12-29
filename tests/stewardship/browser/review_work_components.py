"""My review work with the real menu code (#1690).

``PATH`` is a designated Staff member's (#3018) landing page on an active
campaign without the financial module, so Pledges is greyed out with the
menu's reason,
with counts on every other stream (two in the thousands, to check a wide
count: Census To review, and Entered incorrectly, the stage name with the
longest word, #3418): the menu's read by stage (``MENU_STAGES``) and My
review work's own (``COUNTS``), one Ministry request flagged Not seen in
ParishSoft.
``UNDESIGNATED_PATH`` is the same page for Staff without the Family pledges
designation, which has no Pledges panel at all (#3018).
``LEADER_PATH`` is a Ministry leader's two steps (#2405), with two
Ministries, one long-named, and 3 requests To review;
``LEADER_EMPTY_PATH`` the same with nothing To review,
``LEADER_LIMIT_PATH`` the same with a Step 1 file too large for a PDF,
``LEADER_TESTING_PATH`` the same in Testing, whose answers can't be
reviewed one at a time yet (#3151),
``LEADER_BEFORE_PATH`` and ``STAFF_BEFORE_PATH`` a leader's and Staff's page
the day before a live campaign opens (#4227), and
``LEADER_GREYED_PATH`` a campaign without Ministries, whose menu greys
both of the leader's pages out. A leader's menu badge for Review in bulk is
the cards' count, as on a real page. ``HOME_PATH`` is an Administrator's Home
with its Review work panel, and ``HOME_LATER_PATH`` the same Home after
someone else accepted one census change, what its check is answered with.
``HOME_GREYED_PATH`` is that Home while the menu greys Review one at a time
out, its pane showing the menu's reason (#2804).
"""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts import admin_context, admin_navigation, review_work
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.pipeline import Stream

PATH, LEADER_PATH, HOME_PATH = (
    "/review-work",
    "/review-work-leader",
    "/review-work-home",
)
LEADER_EMPTY_PATH = "/review-work-leader-empty"
LEADER_GREYED_PATH = "/review-work-leader-greyed"
LEADER_LIMIT_PATH = "/review-work-leader-limit"
LEADER_TESTING_PATH = "/review-work-leader-testing"
LEADER_BEFORE_PATH = "/review-work-leader-before"
STAFF_BEFORE_PATH = "/review-work-staff-before"
# The Staff page after someone else accepted one census change (#2174): its
# To review card counts one fewer, what the page's check is answered with.
LATER_PATH = "/review-work-later"
# Staff without the Family pledges designation (#3018).
UNDESIGNATED_PATH = "/review-work-undesignated"
HOME_LATER_PATH = "/review-work-home-later"
HOME_GREYED_PATH = "/review-work-home-greyed"
# The menu's reason while it greys Review one at a time out.
GREYED_REASON = "No stream is offered to you in this campaign."
CAMPAIGN = SimpleNamespace(
    pk=UUID(int=1690),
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
        values={"modules": ["ministry", "census"]},
    ),
)
MENU_STAGES = {
    "census_changes": {"to_review": 1234, "conflict": 2, "ready_to_update": 5},
    "ministry_report": {"to_review": 8, "to_enter_by_hand": 3},
    "limitations_report": {"to_review": 4},
    "information_queue": {"to_review": 6, "to_handle": 1},
}
COUNTS = {
    Stream.CENSUS: {"entered_incorrectly": 1234},
    Stream.MINISTRY: {"not_seen": 1},
    Stream.CANNOT_PARTICIPATE: {},
    Stream.FINANCIAL: {},
    Stream.ADDITIONAL_INFORMATION: {},
    "leader": None,
}
LEADER = {
    "total": 3,
    "ministries": [
        {
            "duid": 12,
            "name": "Extraordinary Ministers of Holy Communion",
            "in_campaign": True,
        },
        {"duid": 9, "name": "Food pantry", "in_campaign": True},
    ],
}
# The same leader with nothing To review.
LEADER_EMPTY = LEADER | {"total": 0}
# A live campaign the day before it opens (#4227), and that day.
OPENS_ON = date(2027, 1, 5)
BEFORE = SimpleNamespace(
    **vars(CAMPAIGN)
    | {
        "state": "scheduled",
        "active_configuration": SimpleNamespace(
            **vars(CAMPAIGN.active_configuration)
            | {"start_date": OPENS_ON, "end_date": date(2027, 2, 5)}
        ),
    }
)
# A campaign that asks about no Ministry: the menu greys a leader's pages.
NO_MINISTRIES = SimpleNamespace(
    **vars(CAMPAIGN)
    | {
        "active_configuration": SimpleNamespace(
            **vars(CAMPAIGN.active_configuration) | {"values": {"modules": ["census"]}}
        )
    }
)


def chrome(admin, actor, menu_counts, stages=None, campaign=CAMPAIGN):
    """The chrome the context processor would build for ``actor``, its menu
    read by stage ``stages`` (``MENU_STAGES`` by default), on ``campaign``
    (``CAMPAIGN`` by default)."""
    stages = MENU_STAGES if stages is None else stages
    configuration = SimpleNamespace(mode="production")
    # ParishSoft data is present, so the menu runs no query (it would need a DB).
    items = admin_context._navigation_items(
        actor,
        "administrator" in actor.roles,
        campaign,
        configuration,
        parishsoft_data=True,
    )
    sections, _breadcrumbs = admin_navigation.build(
        SimpleNamespace(
            url_name="index", namespace=admin_navigation.NAMESPACE, kwargs={}
        ),
        items,
    )
    for section in sections:
        for entry in section["items"]:
            entry["count"] = menu_counts.get(entry["name"]) if entry["url"] else None
            entry["stages"] = stages.get(entry["name"]) if entry["url"] else None
            entry["count_words"] = admin_context.count_words(entry["name"])
    # Staff and leaders see My review work as Review work's first entry, as
    # the context processor draws it (R39 finding 4).
    lands = review_work.lands_here(actor)
    home_in_review = lands and admin_context._home_in_review(
        sections, review_work.home_label(actor), True
    )
    return configuration, admin | {
        "admin": "administrator" in actor.roles,
        "home_label": review_work.home_label(actor),
        "home_current": True,
        "home_in_review": home_in_review,
        "sections": sections,
        "entries": {item.name: item for item in items},
        "breadcrumbs": [],
    }


def bulk_badge(counts):
    """The menu's Ministry requests count for a page's ``counts``.

    A leader's is their requests To review, the cards' count, as the real
    menu's and ``my_ministries``' reads agree (#2405); Staff's is 8.
    """
    if "leader" not in counts:
        return 8
    mine = counts["leader"]
    return None if mine is None else mine["total"]


def components(context, admin):
    """The landing page for Staff and a leader, and an Administrator's Home."""
    pages = {}
    later = MENU_STAGES | {
        "census_changes": MENU_STAGES["census_changes"] | {"to_review": 1233}
    }
    leader = ({"ministry_leader"}, frozenset({9, 12}), False)
    # Staff holding the Family pledges designation (#3018) see every stream,
    # as Staff did before it; ``undesignated`` is Staff without it.
    staff = ({"staff"}, frozenset(), True)
    undesignated = ({"staff"}, frozenset(), False)
    for path, (roles, scope, pledges), counts, stages, campaign, pdf_limit in (
        (PATH, staff, COUNTS, None, CAMPAIGN, None),
        (UNDESIGNATED_PATH, undesignated, COUNTS, None, CAMPAIGN, None),
        (LEADER_PATH, leader, {"leader": LEADER}, None, CAMPAIGN, None),
        (LEADER_EMPTY_PATH, leader, {"leader": LEADER_EMPTY}, None, CAMPAIGN, None),
        (LEADER_LIMIT_PATH, leader, {"leader": LEADER}, None, CAMPAIGN, 1000),
        (LEADER_TESTING_PATH, leader, {"leader": LEADER}, None, CAMPAIGN, None),
        (LEADER_GREYED_PATH, leader, {"leader": None}, None, NO_MINISTRIES, None),
        (LATER_PATH, staff, COUNTS, later, CAMPAIGN, None),
        (LEADER_BEFORE_PATH, leader, {"leader": LEADER_EMPTY}, None, BEFORE, None),
        (STAFF_BEFORE_PATH, staff, COUNTS, None, BEFORE, None),
    ):
        actor = Principal(UUID(int=1690), frozenset(roles), scope, pledges=pledges)
        configuration, page_chrome = chrome(
            admin, actor, {"ministry_report": bulk_badge(counts)}, stages, campaign
        )
        pages[path] = (
            "text/html",
            render_to_string(
                "stewardship/my-review-work.html",
                context
                | {
                    "admin_chrome": page_chrome,
                    "principal": actor,
                    "configuration": configuration,
                    "review": {
                        "campaign": campaign,
                        "counts": counts,
                        "pdf_limit": pdf_limit,
                        "testing": path == LEADER_TESTING_PATH,
                        "opens_on": OPENS_ON if campaign is BEFORE else None,
                    },
                },
            ),
        )
    actor = Principal(UUID(int=1), frozenset({"administrator"}))
    greyed = SimpleNamespace(
        label="Review one at a time", url=None, reason=GREYED_REASON
    )
    for path, stages, wizard in (
        (HOME_PATH, None, None),
        (HOME_LATER_PATH, later, None),
        (HOME_GREYED_PATH, None, greyed),
    ):
        configuration, home_chrome = chrome(
            admin, actor, {"ministry_report": 8}, stages
        )
        if wizard:
            entries = home_chrome["entries"] | {"review_wizard": wizard}
            home_chrome = home_chrome | {"entries": entries}
        pages[path] = (
            "text/html",
            render_to_string(
                "stewardship/home.html",
                context
                | {
                    "admin_chrome": home_chrome,
                    "principal": actor,
                    "configuration": configuration,
                    "dashboard": {
                        "campaign": CAMPAIGN,
                        "refreshed_at": None,
                        "review": {"campaign": CAMPAIGN, "counts": COUNTS},
                    },
                },
            ),
        )
    return pages
