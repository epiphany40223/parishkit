"""Synthetic Family hub census, stream and worklist values for tests."""

import re
from dataclasses import replace
from datetime import date
from uuid import UUID

from django.urls import reverse

from parishkit.stewardship.reports.census_changes import (
    EVERY_STAGE,
    CensusQuery,
    select,
)
from parishkit.stewardship.reports.census_worklist import worklist_page
from parishkit.stewardship.reports.hub_actions import attach, census_subject
from parishkit.stewardship.reports.hub_census import shape as shape_hub
from parishkit.stewardship.reports.money import MoneyAmount
from parishkit.stewardship.responses.member_census import MEMBER_FIELDS
from parishkit.stewardship.web.tables import paginate

from .census_factory import row, shape


def hub_shape(*args, updates_on=True, **options):
    """``hub_census.shape``, for a site whose ParishSoft update is on.

    A test about a site with it off (#3713) says so.
    """
    return shape_hub(*args, updates_on=updates_on, **options)


HOME = {
    "line1": "1 Old Road",
    "line2": "",
    "city": "Town",
    "region": "IN",
    "postal_code": "",
    "country": "US",
}


NEW_HOME = HOME | {"line1": "9 Census Way"}


UNKNOWN = object()


def member(first, last, **values):
    """A current Member's complete ordinary census answer."""
    answer = {field.name: "" for field in MEMBER_FIELDS}
    return answer | {"first_name": first, "last_name": last} | values


def change(kind, key, field, submitted, baseline=UNKNOWN, **state):
    """One change row in force, unreviewed and pending unless ``state`` says."""
    row = {
        "entity_kind": kind,
        "entity_key": key,
        "field": field,
        "baseline_available": baseline is not UNKNOWN,
        "baseline_value": None if baseline is UNKNOWN else baseline,
        "submitted_value": submitted,
        "admin_value_set": False,
        "admin_value": None,
        "handling": "manual",
        "decision": "unreviewed",
        "execution": "pending",
    }
    return row | state


ANSWERS = {
    "family": {
        "home_address": NEW_HOME,
        "mailing_address": None,
        "email_opt_out": False,
    },
    "members": {
        "3": member("Requested", "Adams", email="ann@example.org"),
        "12": member("Bo", "Adams"),
        "4": {"moved_household": True, "confirmed": True},
        "5": {"deceased_status": True, "death_date": "2026-09-01", "confirmed": True},
    },
    "proposed_members": {
        "6f1c1b6e-0000-4000-8000-000000000001": member("Zed", "Adams"),
        "6f1c1b6e-0000-4000-8000-000000000002": member("Cy", "Adams"),
    },
}


NAMES = {
    "3": ["Ann", "Adams"],
    "4": ["Dee", "Adams"],
    "5": ["Eve", "Adams"],
    "7": ["Gus", "Adams"],
    "12": ["Bo", "Adams"],
}


ROWS = [
    change("family", "1234", "home_address", NEW_HOME, HOME),
    # Accepted with the reviewer's own value; the API can write it.
    change(
        "member",
        "3",
        "first_name",
        "Requested",
        "Ann",
        handling="api",
        decision="approved",
        admin_value_set=True,
        admin_value="Anne",
    ),
    # An older answer this response replaced: history, not a change.
    change("member", "12", "nickname", "B", "", execution="superseded"),
    change(
        "member", "4", "moved_household", True, False, execution="resolved_external"
    ),
    change("member", "5", "deceased_status", True, False),
    change("member", "5", "death_date", "2026-09-01"),
    # A request an earlier response kept for a Member ParishSoft no longer
    # lists in this Family.
    change(
        "member", "7", "moved_household", True, False, execution="resolved_upstream"
    ),
    change(
        "proposed_member",
        "6f1c1b6e-0000-4000-8000-000000000001",
        "new_member",
        ANSWERS["proposed_members"]["6f1c1b6e-0000-4000-8000-000000000001"],
    ),
]


ADDED = "6f1c1b6e-0000-4000-8000-000000000001"


ITEM = UUID("00000000-0000-4000-8000-0000000000aa")


def request(ministry, action="join", state="new", outcome=None, **flags):
    """One ``MINISTRY_REQUESTS`` row, open and unticked unless told."""
    return {
        "ministry": ministry,
        "action": action,
        "state": state,
        "outcome": outcome,
        "resolved": flags.get("resolved", False),
        "entered": flags.get("entered", False),
    }


NAMES_BY_DUID = {4: "Ushers", 9: "Adult Choir", 11: "Altar Servers", 12: "Lectors"}


REQUESTS = [
    request(9),
    request(4, "leave", "resolved", "declined"),
    request(11, state="resolved", outcome="joined"),
    request(12, state="resolved", outcome="joined", entered=True),
    # Superseded or cancelled: history, never shown.
    request(13, state="cancelled"),
]


def shaped_pledge(**values):
    """One Financial stewardship row as ``financial.shape_result`` words it."""
    row = {
        "annual": MoneyAmount(120000),
        "installment": MoneyAmount(10000),
        "frequency": "monthly",
        "frequency_label": "Monthly",
        "cannot_give": False,
        "shares": [
            {"label": "Online giving", "short": "Online", "text": ""},
            {"label": "Other", "short": "Other", "text": "Stock gift"},
        ],
        "source_pledge": MoneyAmount(100000),
        "source_contributions": MoneyAmount(90000),
    }
    return row | values


METADATA = {
    "comparison_start": "2026-01-01",
    "comparison_end": "2026-12-31",
    "giving_through": date(2026, 9, 30),
}


SERVICE = {
    "members": {"3": {"cannot_serve": True}, "12": {"cannot_serve": False}},
    "proposed_members": {ADDED: {"cannot_serve": True}},
}


def other(**values):
    """One ``OTHER`` row: cannot attend, the service answers, no item."""
    row = {
        "cannot_attend": False,
        "service": SERVICE,
        "item": None,
        "text": None,
        "disposition": None,
        "follow_up_needed": None,
        "followed_up": None,
    }
    return row | values


STAFF = frozenset({"staff"})


# The hub's Family tab's change (the home address) and the first Member's,
# with the ids their census worklist items carry.
HOME_ID = "11111111-0000-4000-8000-000000000001"


def hub_rows():
    """``test_hub_census``'s change rows, each with an item id."""
    found = []
    for index, change in enumerate(ROWS, 1):
        found.append(change | {"id": f"11111111-0000-4000-8000-{index:012d}"})
    return found


def census_worklist(*items, roles=STAFF, mutable=True, prefix="hub-family-census"):
    """The census worklist a hub tab reads: ``items`` as Census changes shapes
    them, every stage, unpaged, posting to Census changes. An item's
    ``shaped`` values are set after shaping (``withdraws``: the open
    addition an Accept withdraws, as ``census_changes`` links it)."""
    query = CensusQuery(stage=EVERY_STAGE)
    rows = []
    for item in items:
        item = dict(item)
        after = item.pop("shaped", {})
        rows.append(shape(row(**item)) | after)
    result = select(rows, query, administrator=False)
    result["roles"] = roles
    result["replacements"] = {}
    worklist, _table = worklist_page(
        result,
        query,
        paginate(result["rows"], {"size": "all"}),
        "/admin/reports/census/",
        mutable=mutable,
        prefix=prefix,
    )
    worklist.answer_page = False
    return worklist


def family_tab(worklist):
    """The hub's census with the Family tab given ``worklist``'s actions."""
    census = hub_shape(ANSWERS, NAMES, hub_rows())
    return census.__class__(
        census_subject(census.family, worklist), census.members, census.census
    )


PLEDGE_ID = UUID("22222222-0000-4000-8000-000000000002")


def pledge_tab(fresh=False, wide=False):
    """The Financial tab with Pledges' worklist for one pledge: an edited one
    To enter by hand, or with ``fresh`` one To review.

    With ``wide`` every amount is $99,999.99 (#2258): the Family's answer,
    ParishSoft's Baseline and, when edited, the Reviewer's value, so the
    browser can check each stays on one line."""
    from decimal import Decimal

    from parishkit.stewardship.reports import pledge_review_views as views
    from parishkit.stewardship.reports.hub_actions import (
        items_of,
        reviewed_rows,
        shown,
    )
    from parishkit.stewardship.reports.hub_streams import financial_tab
    from parishkit.stewardship.reports.money import MoneyAmount

    from .pledge_samples import item, pledge_row, review

    money = {}
    found = None
    if wide:
        money = {"annual": MoneyAmount(9999999)}
        found = item(
            "to_enter_by_hand",
            review("accepted_edited", amount=Decimal("99999.99"), frequency="monthly"),
        )
    source = pledge_row(item() if fresh else found, **money)
    # One pledge in both states, so a redraw from one to the other finds
    # the same row (the browser's focus-return test).
    source = pledge_row(replace(source["item"], submission_id=PLEDGE_ID), **money)
    worklist = views.page_context(
        [source],
        views.EVERY,
        {"paging": {}, "search": ""},
        STAFF,
        mutable=True,
        notice=None,
        prefix="hub-financial-pledges",
    )["worklist"]
    worklist.answer_page = False
    if wide:
        # The longest amount inside text: "Monthly ($8,333.33 each)".
        money |= {
            "source_pledge": MoneyAmount(9999999),
            "installment": MoneyAmount(833333),
        }
    tab = financial_tab(shaped_pledge(id=source["id"], **money), METADATA)
    addition = attach(tab.pledge.addition, items_of(worklist))
    return tab.__class__(
        tab.pledge.__class__(
            tab.pledge.key,
            tab.pledge.label,
            reviewed_rows(tab.pledge.rows, addition.item),
            addition=addition,
            actions=shown(worklist, (addition,)),
        ),
        contributions=tab.contributions,
        years=tab.years,
        through=tab.through,
    )


# The review streams' own pages (each address is a prefix: Pledges sits
# under Financial stewardship, a request's page under Additional
# information's queue). The hub's panels once ended with a sentence linking
# one of them; since #3180 no panel links any of them.
STREAM_PAGES = (
    "admin:census_changes",
    "admin:ministry_report",
    "admin:financial_report",
    "admin:pledges_to_enter",
    "admin:limitations_report",
    "admin:information_queue",
)


def stream_page_links(html):
    """The links in ``html`` to a review stream's page or one of its items,
    whatever their words, so a reworded sentence still counts."""
    pages = tuple(reverse(name) for name in STREAM_PAGES)
    # (?<![\w-]) so a data-href (or any *-href) attribute is not read as
    # the link's own href.
    hrefs = re.findall(r"<a\b[^>]*(?<![\w-])href=[\"']([^\"']*)", html)
    return [href for href in hrefs if href.startswith(pages)]
