"""Home's counts of Ministries with no leader (#3801) and of new leaders without
a user (#4064) are the tabs' own.

Under the real web database role: ``home_leader_counts`` repeats, for its
counts, the conditions of the one leaders definition, so each case here holds it
to the Ministries that Leaders by Ministry marks "No leader in ParishSoft".
The review of changed leader roles counts with the same query, and is held to
the definition itself, before and after the change is applied.
"""

from datetime import timedelta
from html import unescape
from time import monotonic
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection
from django.db.models import Max
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from parishkit.stewardship.accounts import campaign_views
from parishkit.stewardship.accounts import ministries_without_leader as counting
from parishkit.stewardship.accounts.admin_dashboard import summary
from parishkit.stewardship.accounts.campaign_preview import leader_effect
from parishkit.stewardship.accounts.leader_import import read_leaders
from parishkit.stewardship.accounts.ministries_without_leader import (
    home_leader_counts,
    leader_role_effect,
    roles_nobody_holds,
)
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.request_models import ConfigurationChangeRequest
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.audit.models import AuditEvent, OperationalLog
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.source.snapshot_models import SourceCurrent
from parishkit.stewardship.source.version_models import SourceContact, SourceRoster

from ..policy_factory import user
from .auth_builders import signed_in
from .campaign_builders import change
from .leader_builders import leader, with_leaders
from .response_builders import response_source
from .test_campaign_views_postgresql import apply, fields
from .test_campaign_views_postgresql import url as settings_url
from .test_leader_import_postgresql import leaders_source, live_key
from .test_parish_views_postgresql import token
from .test_source_families_postgresql import (
    publish,
    source_singletons,  # noqa: F401
)
from .user_builders import add_rules, convert, post, web

pytestmark = pytest.mark.django_db(transaction=True)

TAB = "/admin/parish/ministries/?tab=by-ministry"
NOBODY = "No leader in ParishSoft"


def signed(store, leaders):
    """The draft campaign with Choir (4) and Ministry 9, and these leaders.

    Choir always has the response fixture's own Chairperson.
    """
    convert(store)
    leaders_source(store, leaders)
    browser, login = signed_in()
    assert login.status_code == 302
    return browser


def opened(**values):
    """The current campaign's settings, as an open campaign's."""
    settings = Campaign.objects.get().active_configuration.values
    return SimpleNamespace(
        state="active",
        active_configuration=SimpleNamespace(values=settings | values),
    )


def both(campaign, now=None):
    """Home's two counts under the web login: one query, after turning JIT off.

    In autocommit, as here, Django also logs the BEGIN and COMMIT it adds.
    """
    with web(), CaptureQueriesContext(connection) as queries:
        found = home_leader_counts(campaign, now or timezone.now())
    statements = [query["sql"] for query in queries]
    data = [sql for sql in statements if sql not in {"BEGIN", "COMMIT"}]
    assert len(data) == 2 and data[0] == "SET LOCAL jit = off"
    return found


def counted(campaign):
    """How many Ministries have no leader."""
    return both(campaign).leaderless


def shown(browser):
    """How many Ministries the tab marks as having no leader."""
    with web():
        response = browser.get(TAB)
    assert response.status_code == 200, response.content
    body = response.content.decode()
    return body[body.index('id="ministry-tabs-panel-by-ministry"') :].count(NOBODY)


@pytest.mark.parametrize(
    ("leaders", "expected"),
    [
        ([leader("ann@example.org", 9)], 0),
        ([leader("ann@example.org", 9, family="parishioner")], 0),
        # A leader nobody can email is still a leader on the tab.
        ([leader("not an address", 9)], 0),
        ([leader("ann@example.org", 9, role="Member")], 1),
        ([leader("ann@example.org", 9, ended=True)], 1),
        ([leader("ann@example.org", 9, status="Inactive")], 1),
        ([leader("ann@example.org", 9, family="inactive")], 1),
        # One who leads a Ministry outside the campaign does not count here.
        ([leader("ann@example.org", 9, role="Member"), leader("b@example.org", 5)], 1),
    ],
    ids=[
        "leader",
        "parishioner",
        "no email",
        "other role",
        "role ended",
        "inactive Member",
        "inactive Family",
        "other Ministry",
    ],
)
def test_the_count_is_the_tabs(auth_service, google, leaders, expected):
    """Exactly the rows that say "No leader in ParishSoft"."""
    browser = signed(auth_service.store, leaders)
    assert counted(opened()) == expected
    assert shown(browser) == expected


def test_the_campaigns_own_leader_roles_decide(auth_service, google):
    """With Member as the one leader role Ministry 9 is led and Choir, whose
    Chairperson leads by default, is not; names compare as SQL compares."""
    signed(auth_service.store, [leader("ann@example.org", 9, role="Member")])
    assert counted(opened(ministry_leader_roles=["  MEMBER "], ministry_duids=[9])) == 0
    assert counted(opened(ministry_leader_roles=["  MEMBER "], ministry_duids=[4])) == 1


def test_a_ministry_gone_from_parishsoft_is_not_counted(auth_service, google):
    """The tab does not list it; Home's Ministry changes notice names it."""
    browser = signed(auth_service.store, [leader("ann@example.org", 9, role="Member")])
    assert counted(opened()) == 1
    publish(with_leaders(response_source(), []))
    assert counted(opened()) == 0
    assert shown(browser) == 0


def test_home_says_so_in_a_draft(auth_service, google):
    """While the parish can still enter leaders before it goes live (#4227).
    Drawing it lists no leader, so it writes no such audit event."""
    browser = signed(auth_service.store, [leader("ann@example.org", 9, role="Member")])
    assert Campaign.objects.get().state == "draft"
    with web():
        home = browser.get("/admin/").content.decode()
    assert f'<a href="{TAB}">Ministries with no leader</a></dt><dd>1</dd>' in home
    assert not AuditEvent.objects.filter(event_type="ministry_leaders_listed").exists()


def listed(browser):
    """How many addresses Leaders to add lists, but for the fixture's own
    Chairperson of Choir, who is a new leader in every case here."""
    with web():
        rows = read_leaders(live_key(browser)).rows
    assert "valid@example.org" in {row["email"] for row in rows}
    return len(rows) - 1


@pytest.mark.parametrize(
    ("leaders", "people", "rows"),
    [
        ([leader("ann@example.org", 9)], 1, 1),
        # The parish's own domain decides nothing: any address can be a user.
        ([leader("ann@elsewhere.test", 9)], 1, 1),
        ([leader("ann@example.org;ann@elsewhere.test", 9)], 1, 2),
        # Already a user, whose second address the tab lists for good.
        ([leader("helper@example.org", 9)], 0, 0),
        ([leader("helper@example.org;helper@elsewhere.test", 9)], 0, 1),
        ([leader("two@example.org", 9), leader("Two@example.org", 4)], 2, 1),
        ([leader("not an address", 9)], 0, 0),
        ([leader("ann@example.org", 9, role="Member")], 0, 0),
        ([leader("ann@example.org", 9, ended=True)], 0, 0),
        ([leader("ann@example.org", 9, status="Inactive")], 0, 0),
        ([leader("ann@example.org", 9, family="inactive")], 0, 0),
        ([leader("ann@example.org", 5)], 0, 0),
    ],
    ids=[
        "one",
        "outside the domain",
        "two addresses",
        "user",
        "a user's second address",
        "one address for two",
        "no address",
        "other role",
        "role ended",
        "inactive Member",
        "inactive Family",
        "other Ministry",
    ],
)
def test_new_leaders_are_the_people_on_leaders_to_add(
    auth_service, google, leaders, people, rows
):
    """The tab's own list, counted as people who can't sign in (#4064): a second
    address is no second person, and a user's is nobody. A week on, none is new."""
    convert(auth_service.store)
    add_rules(auth_service.store, user("helper@example.org", "ministry_leader"))
    leaders_source(auth_service.store, leaders)
    browser, login = signed_in()
    assert login.status_code == 302
    assert both(opened()).new_leaders == people + 1
    assert listed(browser) == rows
    later = timezone.now() + timedelta(days=7, hours=1)
    assert both(opened(), later).new_leaders == 0


HELPER = "helper@example.org"


@pytest.mark.parametrize(
    ("before", "after", "new"),
    [
        ([], leader("ann@example.org", 9), 1),
        (leader("ann@example.org", 9), leader("ann@example.org", 4, 9), 0),
        (leader("ann@example.org", 9), leader("other@example.org", 9), 0),
        (leader("not an address", 9), leader("ann@example.org", 9), 1),
        # Edited, not new; but a role that wasn't current before is.
        (
            leader("ann@example.org", 9),
            leader("ann@example.org", 9, until="2090-01-01"),
            0,
        ),
        (leader("ann@example.org", 9, ended=True), leader("ann@example.org", 9), 1),
        # A user whose address changes in ParishSoft leads nothing any more.
        (leader(HELPER, 9), leader("moved@example.org", 9), 1),
        (leader(HELPER, 9), leader(f"{HELPER};more@example.org", 9), 0),
    ],
    ids=[
        "new leader",
        "one more Ministry",
        "left out, another address",
        "first usable address",
        "end date set",
        "role begins",
        "a user's address changed",
        "a user's second address",
    ],
)
def test_only_who_comes_with_a_later_refresh_is_new(
    auth_service, google, before, after, new
):
    """A week after the first data, one more refresh. The tab lists one address in
    every case, so the data must tell who is new from who was left out."""
    convert(auth_service.store)
    add_rules(auth_service.store, user(HELPER, "ministry_leader"))
    leaders_source(auth_service.store, [before] if before else [])
    browser, login = signed_in()
    assert login.status_code == 302
    stored = [
        model.objects.aggregate(last=Max("created_at"))["last"]
        for model in (SourceRoster, SourceContact)
    ]
    week_on = max(stored) + timedelta(days=7, microseconds=1)
    assert both(opened(), week_on).new_leaders == 0
    publish(with_leaders(response_source(), [after]))
    assert both(opened(), week_on).new_leaders == new
    assert listed(browser) == 1


def test_home_tells_an_administrator_until_they_are_users(auth_service, google):
    """In a draft too, by the page itself, which lists no leader and so writes no
    such audit event. Staff can't import, so nothing is read for them."""
    store = auth_service.store
    browser = signed(store, [leader("ann@example.org", 9)])

    def line(browser):
        """Home's line on new leaders, or None."""
        with web():
            home = browser.get("/admin/").content.decode()
        _, found, rest = home.partition("data-home-new-leaders>")
        return unescape(rest[: rest.index("</li>")]) if found else None

    assert line(browser) == (
        "2 new Ministry leaders in ParishSoft can't sign in yet. "
        '<a href="/admin/users/?tab=leaders">See Leaders to add</a>'
    )
    assert not AuditEvent.objects.filter(event_type="user_leaders_listed").exists()
    staff = Principal(uuid4(), frozenset({"staff"}))
    configuration = SystemConfiguration.objects.get()
    assert "new_leaders" not in summary(staff, configuration, timezone.now())
    # As an import does, though not by its review.
    add_rules(
        store,
        *(
            user(email, "ministry_leader")
            for email in ("ann@example.org", "valid@example.org")
        ),
    )
    browser, login = signed_in()
    assert login.status_code == 302
    assert line(browser) is None


def test_home_says_nothing_of_leaders_without_a_campaign(
    auth_service,
    google,
    source_singletons,  # noqa: F811
):
    """ParishSoft has a leader, but no campaign asks about Ministries."""
    convert(auth_service.store)
    publish(with_leaders(response_source(), [leader("ann@example.org", 9)]))
    browser, login = signed_in()
    assert login.status_code == 302
    with web():
        home = browser.get("/admin/")
    assert home.status_code == 200
    assert b"data-home-new-leaders" not in home.content
    assert home_leader_counts(None, timezone.now()) == (0, 0)


def also(ministry, role, member=900):
    """One more current role of a leader: ``leader_builders`` gives each just one."""
    return ministry, {
        "memberId": member,
        "ministryRoleId": 8,
        "ministryRoleName": role,
        "startDate": "2020-01-01",
        "endDate": None,
    }


def prepared(store, leaders, extra=()):
    """``signed``, with these further roles in the current data."""
    browser = signed(store, leaders)
    source = with_leaders(response_source(), leaders)
    for ministry, membership in extra:
        source.ministry_types.setdefault(
            ministry, {"id": ministry, "name": f"Ministry {ministry}"}
        )
        source.ministry_type_memberships.setdefault(ministry, {"membership": []})
        source.ministry_type_memberships[ministry]["membership"].append(membership)
    publish(source)
    return browser


def update(store, campaign, values):
    """Apply these campaign settings through the real installer."""
    patch = {
        "operation": "update",
        "section": "campaigns",
        "id": str(campaign.pk),
        "values": values,
    }
    assert change(store, store.active(), uuid4(), [patch]).state == "applied"


def led(campaign):
    """The definition's own (Member, Ministry) pairs for the applied campaign."""
    applied = campaign.active_configuration
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT DISTINCT member_duid, ministry_duid "
            "FROM public.stewardship_ministry_leaders_at_v1(%s, %s, "
            "(SELECT snapshot_id FROM public.stewardship_source_current))",
            [applied.configuration_id, campaign.pk],
        )
        return set(cursor.fetchall())


def told(before, after):
    """The numbers of people, from two sets of the definition's pairs."""
    lost, gained = before - after, after - before
    left = {member for member, _ in after}
    losing = {member for member, _ in lost}
    return {
        "losing": len(losing),
        "losing_all": len(losing - left),
        "gaining": len({member for member, _ in gained}),
    }


ANN = "ann@example.org"
BEN = "ben@example.org"


@pytest.mark.parametrize(
    ("leaders", "extra", "roles", "people", "unled"),
    [
        ([leader(ANN, 9)], [], ["Chairperson", "Staff", "Usher"], (0, 0, 0), (0, 0)),
        (
            [leader(ANN, 9, role="Usher"), leader(BEN, 9)],
            [],
            ["Chairperson", "Staff", "Usher"],
            (0, 0, 1),
            (0, 0),
        ),
        (
            [leader(ANN, 9, role="Usher")],
            [],
            ["Chairperson", "Usher"],
            (0, 0, 1),
            (1, 0),
        ),
        (
            [leader(ANN, 9), leader(BEN, 9, role="Chairperson")],
            [],
            ["Chairperson"],
            (1, 1, 0),
            (0, 0),
        ),
        ([leader(ANN, 9)], [], ["Chairperson"], (1, 1, 0), (0, 1)),
        (
            [leader(ANN, 9)],
            [also(4, "Chairperson")],
            ["Chairperson"],
            (1, 0, 0),
            (0, 1),
        ),
        (
            [leader(ANN, 9)],
            [also(4, "Usher")],
            ["Chairperson", "Usher"],
            (1, 0, 1),
            (0, 1),
        ),
        # One Ministry lost and two gained is still a loss. Ministry 5 had no
        # leader before.
        (
            [leader(ANN, 9)],
            [also(4, "Usher"), also(5, "Usher")],
            ["Chairperson", "Usher"],
            (1, 0, 1),
            (1, 1),
        ),
        # Ann leads through another role as well: she keeps the Ministry.
        (
            [leader(ANN, 9)],
            [also(9, "Chairperson")],
            ["Chairperson"],
            (0, 0, 0),
            (0, 0),
        ),
        # Nobody who leads now, nor later, by an ended role or as inactive.
        (
            [leader(ANN, 9, ended=True), leader(BEN, 9, status="Inactive")],
            [],
            ["Chairperson"],
            (0, 0, 0),
            (1, 1),
        ),
    ],
    ids=[
        "no change",
        "gain",
        "gain fills a gap",
        "loss",
        "last leader lost",
        "one of two lost",
        "exchange",
        "one lost, two gained",
        "another role as well",
        "never led",
    ],
)
def test_the_review_counts_what_the_change_then_does(
    auth_service, google, leaders, extra, roles, people, unled
):
    """The numbers under review are the leaders definition's own, compared
    before the change and after it is applied; one query under the web login."""
    store = auth_service.store
    prepared(store, leaders, extra)
    campaign = Campaign.objects.get()
    if any(ministry == 5 for ministry, _ in extra):
        # A third Ministry, for the case that needs one.
        update(store, campaign, {"ministry_duids": [4, 5, 9]})
        campaign.refresh_from_db()
    values = campaign.active_configuration.values
    before = led(campaign)
    with web(), CaptureQueriesContext(connection) as queries:
        found = leader_role_effect(values, values | {"ministry_leader_roles": roles})
    assert sum("jsonb" in query["sql"] for query in queries) == 1
    assert (found.losing, found.losing_all, found.gaining) == people
    assert (found.unled_before, found.unled_after) == unled
    update(store, campaign, {"ministry_leader_roles": roles})
    campaign.refresh_from_db()
    after = led(campaign)
    assert tuple(told(before, after).values()) == people
    ministries = set(values["ministry_duids"])
    assert unled == tuple(
        len(ministries - {ministry for _, ministry in pairs})
        for pairs in (before, after)
    )


def test_a_leader_with_no_usable_email_counts(auth_service, google):
    """The one place where the numbers differ from the definition, which lists
    only who can be emailed: ParishSoft has a leader, as on Leaders by Ministry."""
    signed(auth_service.store, [leader("not an address", 9)])
    campaign = Campaign.objects.get()
    values = campaign.active_configuration.values
    assert 9 not in {ministry for _, ministry in led(campaign)}
    with web():
        found = leader_role_effect(
            values, values | {"ministry_leader_roles": ["Chairperson"]}
        )
    assert (found.losing, found.losing_all, found.gaining) == (1, 1, 0)
    assert (found.unled_before, found.unled_after) == (0, 1)


def test_each_side_counts_its_own_ministries(auth_service, google):
    """A draft's Ministries reviewed with its roles count as reviewed, and a
    campaign that did not ask about Ministries had no leaders."""
    signed(auth_service.store, [leader(ANN, 9)])
    values = Campaign.objects.get().active_configuration.values
    with web():
        dropped = leader_role_effect(values, values | {"ministry_duids": [4]})
        started = leader_role_effect(values | {"modules": ["census"]}, values)
    assert (dropped.losing, dropped.losing_all, dropped.unled_after) == (1, 1, 0)
    assert (started.losing, started.gaining, started.unled_after) == (0, 2, 0)


def reviewing(browser, store, campaign, *roles, **more):
    """Campaign settings' answer to these leader roles, under the web login."""
    with web():
        return post(
            browser,
            settings_url(campaign),
            fields(store, campaign, ministry_leader_roles=list(roles)) | more,
        )


def test_the_review_says_it_and_records_nothing(auth_service, google):
    """The review of a draft that has the default roles: the words and the time
    of the data, and no name, request or audit event."""
    store = auth_service.store
    browser = signed(store, [leader(ANN, 9)])
    campaign = Campaign.objects.get()
    requests = ConfigurationChangeRequest.objects.count()
    events = AuditEvent.objects.count()
    response = reviewing(browser, store, campaign, "Chairperson")
    assert response.status_code == 200, response.content
    text = unescape(response.content.decode())
    assert "1 person will no longer lead any Ministry. 1 of this campaign's" in text
    assert "Ministries will have no leader (now 0). ParishSoft data as of" in text
    # When the data's refresh started, not when it ended (#4248).
    source = SourceCurrent.objects.select_related("snapshot").get().snapshot
    assert source.started_at.isoformat() in text
    assert source.promoted_at.isoformat() not in text
    assert "notice-warning" not in text
    assert ANN not in text and "Leader Example" not in text
    assert ConfigurationChangeRequest.objects.count() == requests
    assert AuditEvent.objects.count() == events


# Two counts that never answer: one the database refuses, one past its limit.
BROKEN = {"failing": "SELECT 1/0", "too slow": "SELECT pg_sleep(60)"}


@pytest.mark.parametrize("sql", BROKEN.values(), ids=BROKEN)
def test_a_count_that_fails_leaves_a_review_that_can_be_applied(
    auth_service, google, monkeypatch, sql
):
    """The review says it couldn't count, soon, and its signed preview applies.
    A stopped count leaves its durable entry, with the limit and no name."""
    store = auth_service.store
    browser = signed(store, [leader(ANN, 9)])
    campaign = Campaign.objects.get()
    monkeypatch.setattr(counting, "EFFECT_SQL", sql)
    started = monotonic()
    review = reviewing(browser, store, campaign, "Chairperson")
    assert monotonic() - started < 30
    assert review.status_code == 200, review.content
    text = unescape(review.content.decode())
    assert "Who gains or loses Ministries couldn't be counted." in text
    assert "ParishSoft data as of" not in text
    stopped = OperationalLog.objects.filter(event="task_timed_out")
    assert [entry.context["what"] for entry in stopped] == (
        ["statement_timeout"] if "sleep" in sql else []
    )
    assert all(entry.context["limit_seconds"] == 2 for entry in stopped)
    with web():
        accepted = post(
            browser,
            settings_url(campaign),
            {"action": "confirm", "preview": token(review)},
        )
    apply(store, accepted)
    campaign.refresh_from_db()
    assert campaign.active_configuration.values["ministry_leader_roles"] == [
        "Chairperson"
    ]


@pytest.mark.parametrize("sql", [None, *BROKEN.values()], ids=["counted", *BROKEN])
def test_the_time_limit_ends_with_the_count(auth_service, google, monkeypatch, sql):
    """Counted or not, the review's transaction goes on, with its own limits."""
    signed(auth_service.store, [leader(ANN, 9)])
    values = Campaign.objects.get().active_configuration.values
    if sql is not None:
        monkeypatch.setattr(counting, "EFFECT_SQL", sql)

    def limits():
        """The transaction's time limit and JIT setting."""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT current_setting('statement_timeout'), current_setting('jit')"
            )
            return cursor.fetchone()

    with web(), work_transaction():
        with connection.cursor() as cursor:
            # Neither is what the count sets for itself.
            cursor.execute("SET LOCAL statement_timeout = '41s'")
            cursor.execute("SET LOCAL jit = on")
        found = leader_effect(values, values)
        assert limits() == ("41s", "on")
    assert (found["as_of"] is None) is (sql is not None)


def test_a_direct_save_in_the_wizard_counts_nothing(auth_service, google, monkeypatch):
    """Nobody would read the numbers, so they can't delay or fail the save."""
    store = auth_service.store
    browser = signed(store, [leader(ANN, 9)])
    campaign = Campaign.objects.get()
    asked = []
    monkeypatch.setattr(campaign_views, "leader_effect", lambda *v: asked.append(v))
    saved = reviewing(
        browser,
        store,
        campaign,
        "Chairperson",
        action="save",
        request_key=str(uuid4()),
    )
    apply(store, saved)
    assert asked == []


def test_before_any_parishsoft_data_there_is_nothing_to_count(auth_service, google):
    """No row, not a failure, while no data has been loaded."""
    values = {"modules": ["ministry"], "ministry_duids": [9]}
    with web():
        assert leader_role_effect(values, values) is None


def test_the_leader_roles_nobody_holds(auth_service, google):
    """Leaders to add's question (#3891): the default roles come from SQL, one
    leader of one Ministry is enough, and the campaign's own roles decide."""
    signed(auth_service.store, [leader("ann@example.org", 9, role="Member")])
    with web():
        # Choir has its Chairperson.
        assert roles_nobody_holds(opened()) is None
        assert roles_nobody_holds(opened(ministry_duids=[9])) == [
            "Chairperson",
            "Staff",
        ]
        assert roles_nobody_holds(
            opened(ministry_leader_roles=["Coordinator"], ministry_duids=[4, 9])
        ) == ["Coordinator"]
        assert roles_nobody_holds(opened(ministry_leader_roles=["Member"])) is None
