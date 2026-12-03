"""The Ministries page's Leaders tabs (#2418), from the real templates and helpers.

The browser checks need no database. ``PAGE`` is the Ministries page on its
Catalog tab (the default); ``PAGE?tab=leaders`` and ``PAGE?tab=by-ministry``
draw only that tab's panel, as the view does, so choosing a tab fetches its
panel in place. ``LEADERS`` are the leader rows the view would join from the
definer and the users: a leader of every Ministry in ``MANY`` with a long
address (the table scrolls in its own box at phone width), a Ministry
leader user who signed in, a Staff user who never did, a leader who is not
a user, a Ministry leader user who leads nothing, and a leader with no
usable email (``NO_EMAIL``) who leads Choir and, alone, Parish council.
The Leaders table's Member heading, sorted the other way, is served at its
own address (``SORTED``).
"""

from datetime import UTC, datetime
from unittest import mock
from uuid import UUID

from django.template.loader import render_to_string

from parishkit.stewardship.accounts import ministry_leaders
from parishkit.stewardship.accounts.ministry_views import (
    BY_MINISTRY_PREFIX,
    CATALOG_SORTING,
    LEADERS_PREFIX,
    TABS_ID,
    ministry_tabs,
)
from parishkit.stewardship.web.tables import paginate

PAGE = "/ministries-leaders"
MANY = [
    "Altar servers",
    "Bereavement ministry",
    "Choir",
    "Eucharistic ministers",
    "Food pantry",
    "Greeters",
    "Hospitality",
    "Lectors",
    "Prayer shawl ministry",
    "Ushers",
]
NAMES = dict(enumerate(MANY, start=1)) | {98: "Parish council"}
SIGNED_IN = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)


def _user(number, email, role, name, last_login=None):
    """One ``user_reads.user_list`` row."""
    return {
        "id": str(UUID(int=number)),
        "email": email,
        "name": name,
        "role": role,
        "last_login": last_login,
        "identities": [],
    }


LISTED = [
    {
        "email": "a.very.long.leader.address@parish-example.org",
        "name": "Garcia-Lopez, Anastasia",
        "member_duid": 1234567,
        "ministries": list(range(1, len(MANY) + 1)),
    },
    {
        "email": "bo@example.org",
        "name": "Brown, Bo",
        "member_duid": 901,
        "ministries": [3],
    },
    {
        "email": "staff@example.org",
        "name": "Staff, Sam",
        "member_duid": 902,
        "ministries": [5, 3],
    },
]
USERS = [
    _user(1, "bo@example.org", "ministry_leader", "Bo B.", SIGNED_IN),
    _user(2, "staff@example.org", "staff", "Sam"),
    _user(3, "idle@example.org", "ministry_leader", "Idle Ida"),
]
# ``LeaderList.no_email``: a leader Member with no usable email address.
NO_EMAIL = [{"name": "White, Grace", "member_duid": 905, "ministries": [3, 98]}]
# Their ``user_reads.policy_identities`` rows: Bo's signed in, Sam's never.
IDENTITIES = [
    {"email": "bo@example.org", "disabled": False, "last_login": SIGNED_IN},
    {"email": "staff@example.org", "disabled": False, "last_login": None},
]


def leaders():
    """The Leaders tab's rows, with the fixture's Ministry names."""
    with mock.patch.object(
        ministry_leaders,
        "ministry_names",
        lambda duids: {duid: NAMES[duid] for duid in duids},
    ):
        return ministry_leaders.leader_rows(LISTED, USERS, IDENTITIES, NO_EMAIL)


def leaders_table(parameters):
    """The Leaders tab's table under ``parameters``."""
    return paginate(
        leaders(),
        parameters,
        prefix=LEADERS_PREFIX,
        carry=(("tab", "leaders"),),
        sorting=ministry_leaders.LEADER_SORTING,
    )


def coverage_table():
    """The Leaders by Ministry tab's table: every Ministry plus Youth group.

    Youth group has no leader in ParishSoft; Parish council's one leader
    has no usable email.
    """
    ministries = [{"duid": duid, "name": name} for duid, name in NAMES.items()]
    ministries.append({"duid": 99, "name": "Youth group"})
    return paginate(
        ministry_leaders.ministry_rows(ministries, leaders()),
        {},
        prefix=BY_MINISTRY_PREFIX,
        carry=(("tab", "by-ministry"),),
        sorting=ministry_leaders.MINISTRY_SORTING,
    )


# The Leaders table sorted by Member the other way: its heading's address.
SORTED = f"{PAGE}?{leaders_table({}).heading_query('name')}"


def components(context, admin):
    """The page on each tab, and the Leaders table re-sorted."""

    def render(parameters, extra):
        """The page for ``parameters`` with its chosen tab's context."""
        page = {
            "tabs": ministry_tabs(PAGE, parameters),
            "tabs_id": TABS_ID,
            "admin_chrome": admin,
        }
        return (
            "text/html",
            render_to_string("stewardship/ministries.html", context | page | extra),
        )

    catalog = {
        "table": paginate(
            [{"duid": 1, "name": "Choir", "included": True}],
            {},
            carry=(("q", ""),),
            sorting=CATALOG_SORTING,
        ),
        "query": "",
    }
    with_leaders = {"leaders": leaders_table({}), "not_users": 1, "no_email": 1}
    return {
        PAGE: render({}, catalog),
        f"{PAGE}?tab=catalog": render({"tab": "catalog"}, catalog),
        f"{PAGE}?tab=leaders": render({"tab": "leaders"}, with_leaders),
        f"{PAGE}?tab=by-ministry": render(
            {"tab": "by-ministry"}, {"coverage": coverage_table()}
        ),
        SORTED: render(
            {"tab": "leaders"},
            {
                "leaders": leaders_table({"leaders_sort": "-name"}),
                "not_users": 1,
                "no_email": 1,
            },
        ),
    }
