"""Home's count of memberships that end before the campaign does (#4152) is what
Families lose from their form.

Under the real web database role, on real refreshed data. Each case is held to the
rule the form's data is made with, ``ministry_membership_is_current``, day by day
through the campaign; and the two nearest dates, the last day and the day after it,
to the form itself. When Home asks at all is in ``test_memberships_ending``, and
its words are in ``test_home_page``.
"""

import re
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from time import monotonic
from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from parishkit.parishsoft import ministry_membership_is_current
from parishkit.stewardship.accounts import memberships_ending
from parishkit.stewardship.accounts.memberships_ending import ending_memberships
from parishkit.stewardship.campaigns.active_roles import inactive_keys, role_counts
from parishkit.stewardship.campaigns.boundaries import apply_due_boundaries
from parishkit.stewardship.campaigns.schedule_models import ScheduleDefinition

from .auth_builders import signed_in
from .campaign_builders import admit_test_work, campaign_clock, change, claimed_task
from .plan_work import analyze_all, assert_linear_plan, statement_limit
from .response_builders import (
    activate_response_service,
    configure,
    load_form,
    ministry_source,
    revisit,
    schedule_production,
)
from .source_builders import prepare, promote
from .user_builders import web

pytestmark = pytest.mark.django_db(transaction=True)

# campaign_factory's campaign: open from October 1 through October 31, 2054.
OPENS, LAST = date(2054, 10, 1), date(2054, 10, 31)
AFTER = LAST + timedelta(days=1)
NOW = datetime(2054, 10, 1, 16, tzinfo=UTC)
MARK = "data-home-memberships-ending"
ABSENT = object()
# ParishSoft tells two roles of one Member apart by their number.
ROLE_IDS = {"Member": 7, "Usher": 8, "Retired": 9}


def held(ends=None, *, starts="2020-01-01", role="Member", member=3):
    """One role of a Member: by default the fixture's, of campaign Family 1.
    ``ABSENT`` leaves the role's name out."""
    row = {
        "memberId": member,
        "ministryRoleId": ROLE_IDS.get(role, 10),
        "ministryRoleName": role,
        "startDate": starts,
        "endDate": None if ends is None else str(ends),
    }
    if role is ABSENT:
        del row["ministryRoleName"]
    return row


def refresh(harness, choir=(), pantry=(), *, data=None, as_of=OPENS):
    """A full refresh made on ``as_of`` with exactly these roles in Choir (4) and
    Food pantry (9)."""
    data = ministry_source() if data is None else data
    data.ministry_type_memberships[4]["membership"] = list(choir)
    data.ministry_type_memberships[9]["membership"] = list(pantry)
    snapshot, claim = prepare(data, as_of=as_of)
    harness.snapshot = promote(snapshot, claim, harness.campaign, harness.rings)


def live(harness, *choir):
    """A live campaign that asks about both Ministries, with these Choir roles."""
    refresh(harness, choir)
    configure(harness)
    return activate_response_service(harness)


def asked(campaign):
    """What Home would say, under the web login, in one query."""
    # Home has read the campaign's settings by then; here they load on first use.
    assert campaign.active_configuration.end_date == LAST
    with web(), CaptureQueriesContext(connection) as queries:
        found = ending_memberships(campaign, NOW)
    assert len(queries) == 1
    return found


def lost(rows, inactive):
    """Whether the form shows the Member there on the first day but not on every
    later day of the campaign, by the rule the form's data is made with."""
    days = [OPENS + timedelta(days=n) for n in range((LAST - OPENS).days + 1)]
    shown = [
        any(
            ministry_membership_is_current(row, today=day)
            and role_counts(row, inactive)
            for row in rows
        )
        for day in days
    ]
    return shown[0] and not all(shown)


# Member 3's roles in Choir, and the end date Home names, or None for no line.
MIDDLE = date(2054, 10, 15)
CASES = {
    "none": ([], None),
    "no end date": ([held()], None),
    "in the campaign": ([held(MIDDLE)], MIDDLE),
    "no start date": ([held(MIDDLE, starts=None)], MIDDLE),
    "on the last day": ([held(LAST)], LAST),
    "the day after": ([held(AFTER)], None),
    "ended before": ([held("2054-09-01")], None),
    "a role that doesn't count": ([held(MIDDLE, role="Retired")], None),
    "its name in capitals": ([held(MIDDLE, role=" RETIRED ")], None),
    "no role name": ([held(MIDDLE, role=None)], None),
    "the role name left out": ([held(MIDDLE, role=ABSENT)], None),
    "two roles, both ending": ([held(MIDDLE), held(LAST, role="Usher")], LAST),
    "two roles, one goes on": ([held(MIDDLE), held(role="Usher")], None),
    "the one that goes on doesn't count": (
        [held(MIDDLE), held(role="Retired")],
        MIDDLE,
    ),
    "renewed from the same day": ([held(MIDDLE), held(starts=str(MIDDLE))], None),
    "renewed twice": (
        [
            held(MIDDLE),
            held("2054-10-20", starts=str(MIDDLE)),
            held(starts="2054-10-20"),
        ],
        None,
    ),
    "renewed for too short": (
        [held(MIDDLE), held("2054-10-20", starts=str(MIDDLE))],
        date(2054, 10, 20),
    ),
    "a role that ends before it starts": (
        [held(MIDDLE), held(MIDDLE, starts="2054-10-20")],
        MIDDLE,
    ),
    "renewed only later": ([held(MIDDLE), held(starts="2054-10-20")], MIDDLE),
    "an undated role helps nothing": (
        [held(MIDDLE), held(starts=None, role="Usher")],
        MIDDLE,
    ),
}


def test_a_membership_counts_when_the_form_loses_it(response_service):
    """Every case by itself, under a campaign where neither Retired
    nor a role without a name counts."""
    harness = response_service
    refresh(harness)
    configure(harness)
    store = harness.service.store
    patch = {
        "operation": "update",
        "section": "campaigns",
        "id": str(harness.campaign.pk),
        "values": {"ministry_inactive_roles": ["Retired", None]},
    }
    assert change(store, store.active(), uuid4(), [patch]).state == "applied"
    harness = activate_response_service(harness)
    inactive = inactive_keys({"ministry_inactive_roles": ["Retired", None]})
    for name, (rows, first) in CASES.items():
        assert lost(rows, inactive) is (first is not None), name
        refresh(harness, rows)
        found = asked(harness.campaign)
        assert (found and (found.count, found.first)) == (
            None if first is None else (1, first)
        ), name


@pytest.mark.parametrize(("ends", "stays"), [(LAST, False), (AFTER, True)])
def test_the_form_itself_agrees_at_the_last_day(response_service, ends, stays):
    """A refresh on the last day takes a membership that ends that day off the
    form, while Families can still answer; one that ends the day after stays."""
    harness = live(response_service, held(ends))
    before = load_form(harness)["ministries"]["members"]["3"]["current"]
    assert before == [4]
    assert (asked(harness.campaign) is None) is stays
    refresh(harness, [held(ends)], as_of=LAST)
    after = revisit(harness)["ministries"]["members"]["3"]["current"]
    assert (after == [4]) is stays
    # Once it has ended there is no line about it: it is no longer current.
    assert asked(harness.campaign) is None


def test_only_what_the_campaigns_families_see_counts(response_service):
    """Both of a Member's Ministries count, and the earlier date is named; a
    Ministry the campaign leaves out, an inactive Member and the Member of a
    Family outside the campaign don't."""
    data = ministry_source()
    data.members[4] = data.members[3] | {"memberDUID": 4, "memberStatus": "Inactive"}
    data.families[2]["registeredOrganizationID"] = 6
    data.members[5] = data.members[3] | {"memberDUID": 5, "familyDUID": 2}
    earlier = date(2054, 10, 10)
    others = [held("2054-10-02", member=member) for member in (4, 5)]
    harness = response_service
    refresh(harness, [held(MIDDLE), *others], [held(earlier)], data=data)
    configure(harness)
    harness = activate_response_service(harness)
    found = asked(harness.campaign)
    assert (found.count, found.first) == (2, earlier)
    configure(harness, selected=(4,))
    found = asked(harness.campaign)
    assert (found.count, found.first) == (1, MIDDLE)


def shown(browser):
    """Home's line, as read, or None; and how often Home asked for it."""
    with web(), CaptureQueriesContext(connection) as queries:
        response = browser.get("/admin/")
    assert response.status_code == 200
    page = response.content.decode()
    line = re.search(rf"<li [^>]*{MARK}>(.*?)</li>", page, re.S)
    words = line and " ".join(re.sub(r"<[^>]+>", " ", line[1]).split())
    return words, sum("range_agg" in query["sql"] for query in queries)


def close(campaign):
    """Close ``campaign`` at its end, as the boundary task does."""
    actor = uuid4()
    run = claimed_task("campaign_boundary", campaign.pk, actor)
    apply_due_boundaries(
        campaign_id=campaign.pk,
        task_id=run.run_id,
        fence=run.fence,
        actor_id=actor,
        correlation_id=uuid4(),
        admit=admit_test_work,
    )
    campaign.refresh_from_db()
    assert campaign.state == "closed"


WORDS = (
    "Warning 1 Ministry membership ends too early, on October 15, 2054. See what to do"
)


def test_home_says_so_while_the_campaign_is_live(response_service, google):
    """Neither in a draft far from its start nor after the close, which cost no
    query; while it is live, one query and the line, until a refresh brings a
    later date."""
    harness = response_service
    refresh(harness, [held(MIDDLE)])
    configure(harness)
    browser, login = signed_in()
    assert login.status_code == 302
    assert shown(browser) == (None, 0)
    harness = activate_response_service(harness)
    assert shown(browser) == (WORDS, 1)
    refresh(harness, [held(AFTER)])
    assert shown(browser) == (None, 1)
    refresh(harness, [held(MIDDLE)])
    with campaign_clock(harness.campaign.active_configuration.ends_at):
        close(harness.campaign)
        assert shown(browser) == (None, 0)


def test_home_says_so_before_the_campaign_starts(response_service, google):
    """A campaign that went live before its start waits as scheduled."""
    harness = response_service
    refresh(harness, [held(MIDDLE)])
    configure(harness)
    browser, login = signed_in()
    assert login.status_code == 302
    early = harness.campaign.active_configuration.starts_at - timedelta(days=1)
    with campaign_clock(early):
        schedule_production(harness.campaign)
        assert shown(browser) == (WORDS, 1)


def test_home_says_so_in_a_draft_near_its_start(response_service, google, monkeypatch):
    """A Testing draft has the line of a live campaign, for one query (#4170). Home
    reads the server's clock, decades before this campaign, so the days a draft
    counts are stretched up to today."""
    harness = response_service
    refresh(harness, [held(MIDDLE)])
    configure(harness)
    browser, login = signed_in()
    assert login.status_code == 302
    ahead = (OPENS - datetime.now(UTC).date()).days
    monkeypatch.setattr(memberships_ending, "DRAFT_DAYS", ahead - 2)
    assert shown(browser) == (None, 0)
    monkeypatch.setattr(memberships_ending, "DRAFT_DAYS", ahead + 2)
    assert shown(browser) == (WORDS, 1)


def after_new_year(harness):
    """Move the draft to January 5 to February 7, 2055, its invitation too."""
    configure(harness)
    store = harness.service.store
    dates = {"start_date": "2055-01-05", "end_date": "2055-02-07"}
    patches = [
        {"operation": "update", "section": section, "id": str(key), "values": values}
        for section, key, values in (
            ("campaigns", harness.campaign.pk, dates),
            ("schedules", ScheduleDefinition.objects.get().pk, {"date": "2055-01-05"}),
        )
    ]
    assert change(store, store.active(), uuid4(), patches).state == "applied"
    harness.campaign.refresh_from_db()
    assert harness.campaign.state == "draft"


def on(harness, day):
    """The count and first date at noon in New York on ``day``, or None."""
    noon = datetime(day.year, day.month, day.day, 17, tzinfo=UTC)
    with web():
        return ending_memberships(harness.campaign, noon)


def test_a_draft_after_new_year_counts_those_that_end_with_the_year(
    response_service,
):
    """A campaign from January 5 to February 7: a membership that ends on December
    31 is counted in December, from 30 days before the start. The refresh of that
    day takes it away, and nothing can count it when the campaign goes live."""
    harness = response_service
    ends = date(2054, 12, 31)
    refresh(harness, [held(ends)], as_of=date(2054, 12, 1))
    after_new_year(harness)
    assert on(harness, date(2054, 12, 5)) is None
    assert on(harness, date(2054, 12, 6)) == (1, ends)
    assert on(harness, date(2054, 12, 30)) == (1, ends)
    refresh(harness, [held(ends)], as_of=ends)
    assert on(harness, ends) is None


# After a role that ends on December 31, the next one's start and end, and the date
# Home names, for a campaign from January 5 to February 7.
YEAR_END = date(2054, 12, 31)
RENEWED = {
    "for the year": ("2055-01-01", "2055-12-31", None),
    "without an end": ("2055-01-01", None, None),
    "until January": ("2055-01-01", "2055-01-31", date(2055, 1, 31)),
    "until the last day": ("2055-01-01", "2055-02-07", date(2055, 2, 7)),
    "until the day after": ("2055-01-01", "2055-02-08", None),
    "over before the start": ("2055-01-01", "2055-01-05", YEAR_END),
    "from the first day": ("2055-01-05", None, None),
    "from the second day": ("2055-01-06", None, YEAR_END),
    "from January 10": ("2055-01-10", None, YEAR_END),
}


def test_a_gap_before_the_start_loses_nothing(response_service):
    """Nobody answers yet, so only a gap that reaches the first day counts, or a
    renewal that itself ends too early, with its own date (#4170). Each case is
    held to the form's rule on every day of the campaign; scheduled is the same."""
    harness = response_service
    today = date(2054, 12, 10)
    refresh(harness, as_of=today)
    after_new_year(harness)
    days = [date(2055, 1, 5) + timedelta(days=n) for n in range(34)]
    for name, (starts, ends, first) in RENEWED.items():
        rows = [held(YEAR_END), held(ends, starts=starts)]
        whole = all(
            any(ministry_membership_is_current(row, today=day) for row in rows)
            for day in days
        )
        assert whole is (first is None), name
        refresh(harness, rows, as_of=today)
        assert on(harness, today) == (first and (1, first)), name
    starts, ends, _first = RENEWED["for the year"]
    with campaign_clock(datetime(2054, 12, 10, 17, tzinfo=UTC)):
        schedule_production(harness.campaign)
        assert on(harness, today) == (1, YEAR_END)
        refresh(harness, [held(YEAR_END), held(ends, starts=starts)], as_of=today)
        assert on(harness, today) is None


FAMILIES, SIZE = 400, 5


def test_several_thousand_memberships_are_one_quick_pass(response_service):
    """4,000 memberships of 2,000 Members, half of them renewed after a gap before
    the start, for too short: the plan visits each of the 6,000 roles a fixed number
    of times."""
    data = ministry_source()
    choir, pantry = [], []
    for number in range(FAMILIES):
        family = 1000 + number
        data.families[family] = deepcopy(data.families[1]) | {
            "familyDUID": family,
            "familyID": family,
        }
        for place in range(SIZE):
            member = 10_000 + number * SIZE + place
            data.members[member] = data.members[3] | {
                "memberDUID": member,
                "familyDUID": family,
                "memberType": "Child" if place else "Head",
            }
            choir.append(held("2054-09-20", member=member))
            choir.append(held(LAST, starts="2054-09-21", member=member))
            pantry.append(held(AFTER, member=member))
    harness = response_service
    refresh(harness, choir, pantry, data=data, as_of=date(2054, 9, 1))
    configure(harness)
    harness = activate_response_service(harness)
    analyze_all()
    with web(), statement_limit(10), CaptureQueriesContext(connection) as queries:
        started = monotonic()
        found = ending_memberships(harness.campaign, NOW)
        took = monotonic() - started
    assert (found.count, found.first) == (FAMILIES * SIZE, LAST)
    memberships = len(choir) + len(pantry)
    (statement,) = [query["sql"] for query in queries if "range_agg" in query["sql"]]
    visited = assert_linear_plan(statement, None, memberships, per_row=20)
    print(f"{memberships} memberships: {took * 1000:.0f} ms, {visited:.0f} rows")
