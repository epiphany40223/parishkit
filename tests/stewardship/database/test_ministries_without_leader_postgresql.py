"""Home's count of Ministries with no leader is the tab's own (#3801).

Under the real web database role: ``ministries_without_leader`` repeats, for a
count, the conditions of the one leaders definition, so each case here holds it
to the Ministries that Leaders by Ministry marks "No leader in ParishSoft".
"""

from types import SimpleNamespace

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.accounts import ministries_without_leader as counting
from parishkit.stewardship.accounts.ministries_without_leader import (
    ministries_without_leader,
)
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.models import Campaign

from .auth_builders import signed_in
from .leader_builders import leader, with_leaders
from .response_builders import response_source
from .test_leader_import_postgresql import leaders_source
from .test_source_families_postgresql import (
    publish,
    source_singletons,  # noqa: F401
)
from .user_builders import convert, web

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


def counted(campaign):
    """The count under the web login: one query, after turning JIT off.

    In autocommit, as here, Django also logs the BEGIN and COMMIT it adds.
    """
    with web(), CaptureQueriesContext(connection) as queries:
        found = ministries_without_leader(campaign)
    statements = [query["sql"] for query in queries]
    data = [sql for sql in statements if sql not in {"BEGIN", "COMMIT"}]
    assert len(data) == 2 and data[0] == "SET LOCAL jit = off"
    return found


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


def test_home_says_so_only_once_the_campaign_is_scheduled(
    auth_service, google, monkeypatch
):
    """A draft's Home has no such fact. With the state admitted, an Administrator's
    has it, and drawing it lists no leader, so it writes no such audit event."""
    browser = signed(auth_service.store, [leader("ann@example.org", 9, role="Member")])
    with web():
        assert b"data-home-leaderless" not in browser.get("/admin/").content
    monkeypatch.setattr(counting, "STATES", frozenset({"draft"}))
    with web():
        home = browser.get("/admin/").content.decode()
    assert f'<a href="{TAB}">Ministries with no leader</a></dt><dd>1</dd>' in home
    assert not AuditEvent.objects.filter(event_type="ministry_leaders_listed").exists()
