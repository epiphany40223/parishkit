"""Home's compact Getting started panel in each campaign state (#3028).

``STATES`` maps each campaign state to its Home: an Administrator's, with
the real Home template and menu code, on the busy overview's campaign in
that state. ``"none"`` is Home with no current campaign, and ``"purging"``
a state in no certain part of the campaign year. ``PARTS`` names the part
each state's compact row marks, None where it names the three instead.
"""

from types import SimpleNamespace
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts.admin_dashboard import campaign_facts
from parishkit.stewardship.accounts.policy import Principal

from .home_overview_components import CAMPAIGN
from .review_work_components import chrome

PARTS = {
    "draft": "before",
    "scheduled": "before",
    "active": "during",
    "closed": "after",
    "archived": "after",
    "purging": None,
    "none": None,
}
STATES = {state: f"/home-start-{state}" for state in PARTS}
# The draft's Home with new Ministry leaders who aren't users yet (#4064).
DRAFT_LEADERS_PATH = "/home-start-draft-leaders"


def components(context, admin):
    """Each state's Home, by ``STATES``' paths."""
    actor = Principal(UUID(int=1), frozenset({"administrator"}))
    pages = {}
    for state, path in [*STATES.items(), ("draft", DRAFT_LEADERS_PATH)]:
        campaign = (
            None
            if state == "none"
            else SimpleNamespace(
                **vars(CAMPAIGN) | {"state": state, "ever_active": state != "draft"}
            )
        )
        configuration, home_chrome = chrome(admin, actor, {}, campaign=campaign)
        dashboard = {"refreshed_at": context["server_now"]}
        if path == DRAFT_LEADERS_PATH:
            dashboard["new_leaders"] = 71
        if campaign is not None:
            dashboard |= {
                "campaign": campaign,
                "campaign_facts": campaign_facts(campaign, context["server_now"]),
            }
        pages[path] = (
            "text/html",
            render_to_string(
                "stewardship/home.html",
                context
                | {
                    "admin_chrome": home_chrome,
                    "principal": actor,
                    "configuration": configuration,
                    "dashboard": dashboard,
                },
            ),
        )
    return pages
