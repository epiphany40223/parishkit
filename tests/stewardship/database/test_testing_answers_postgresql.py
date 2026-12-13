"""Testing answers count while the site is in Testing mode (#3151, #3150 slice 1).

The campaign is the response-metrics ``funnel`` fixture: a Testing campaign
whose corpus Family (DUID 1) answers through its rehearsal credential. While
the site is in Testing mode with that rehearsal, the answers that count are
the rehearsal's: the Family hub shows them to Staff as to an Administrator,
with a notice above the tabs and no row action, and Home counts them. Each
read is of one scope, so the live scope of the same Family shows nothing.
After go-live, which deletes the rehearsal's records, the hub shows nothing
from Testing. Every page is read over HTTP as the restricted web login.
"""

from uuid import uuid4

import pytest
from django.db import transaction
from django.urls import reverse

from parishkit.stewardship.accounts.admin_dashboard import summary
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.hub_census import read_hub_census
from parishkit.stewardship.reports.hub_streams import (
    HubFinancial,
    read_hub_financial,
    read_hub_other,
)
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.reports.timelines import read_timeline
from parishkit.stewardship.responses.models import Submission

from ..policy_factory import address
from .auth_builders import signed_in
from .campaign_builders import change, complete_empty_catchup
from .response_builders import activate_response_service
from .task_logins import task_login
from .test_ministry_reports_postgresql import actor
from .test_response_metrics_postgresql import (  # noqa: F401 (the fixture)
    funnel,
    open_form,
    respond,
)
from .test_timelines_postgresql import as_web, lines

pytestmark = pytest.mark.django_db(transaction=True)


def staff_browser(auth_service, google):
    """A signed-in Staff member's browser, without the pledges designation."""
    store = auth_service.store
    staff = address("staff@example.org", roles=("staff",))
    patch = [{"operation": "add", "section": "login_rules", **staff}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    google[0].update(email="staff@example.org", sub="synthetic-staff")
    browser, login = signed_in()
    assert login.status_code == 302
    return browser


def home(harness):
    """Home's response figures for an Administrator, as the web login reads them."""
    configuration = SystemConfiguration.objects.select_related(
        "active_configuration"
    ).get()
    configuration.current_campaign = harness.campaign
    principal = actor(harness, ("administrator",), ())
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        result = summary(principal, configuration, database_now())
    return result["families"], {tile.key: tile for tile in result["family_tiles"]}


def reads(campaign_id, family, scope):
    """The hub's census, last tab and timeline reads of one scope."""
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        transaction.atomic(),
    ):
        census = read_hub_census(campaign_id, family.pk, census=True, scope=scope)
        other = read_hub_other(
            campaign_id,
            family.pk,
            census.members,
            ministry=False,
            information=True,
            scope=scope,
        )
        timeline = read_timeline(scope, family.pk, full=True)
    return census, other, timeline


def test_staff_see_the_rehearsals_answers_until_go_live(request, auth_service, google):
    """Testing answers in the hub and on Home while they count; none after."""
    harness, epoch = request.getfixturevalue("funnel")
    assert SystemConfiguration.objects.get().mode == "testing"
    open_form(harness)
    respond(harness)
    campaign_id = harness.campaign.pk
    family = FamilyCampaign.objects.get(campaign_id=campaign_id, family_duid=1)
    page = reverse("admin:timeline", args=[family.pk])

    # The shared rule picks the rehearsal (#3151).
    scope = counted_now(campaign_id)
    assert scope == ResponseScope(campaign_id, "testing", epoch)

    # Staff see the rehearsal's records on every tab, under the notice, and
    # no tab offers a row action on them. (The Administrator signs in first,
    # for the Production view after go-live.)
    admin, login = signed_in()
    assert login.status_code == 302
    browser = staff_browser(auth_service, google)
    response, body = as_web(browser, page)
    assert response.status_code == 200
    assert b"data-testing-answers" in body
    assert "Submitted a response" in lines(body)
    response, body = as_web(browser, page + "?tab=family")
    assert response.status_code == 200 and b"data-testing-answers" in body
    assert b'id="hub-family-content"' in body
    assert b"has not submitted census answers yet" not in body
    response, body = as_web(browser, page + "?tab=other")
    assert response.status_code == 200
    assert b'id="hub-other-heading"' in body
    assert b"has not submitted a response yet" not in body
    for tab in ("", "?tab=family", "?tab=member-1", "?tab=other"):
        _, body = as_web(browser, page + tab)
        assert b'class="table-actions"' not in body, tab
        assert b"data-live-item=" not in body, tab

    # One scope per read: the live scope of the same Family holds nothing,
    # so a page reading either never mixes the two.
    census, other, timeline = reads(campaign_id, family, scope)
    assert census.family is not None and other.subject is not None
    assert timeline.summary.count == 1
    # The Financial tab's Testing read (the campaign asks no financial
    # questions, so the Family's Testing response has no pledge to show).
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_id
    )
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        transaction.atomic(),
    ):
        financial = read_hub_financial(campaign, 1, parish_name="P", scope=scope)
    assert financial == HubFinancial()
    census, other, timeline = reads(campaign_id, family, ResponseScope(campaign_id))
    assert census.family is None and other.subject is None
    assert timeline.summary.count == 0
    assert {item.mark for item in census.members} == {"unsubmitted"}

    # Home counts the rehearsal's responses in both tiles, saying so.
    families, tiles = home(harness)
    assert families["eligible_responded"] == 1 and families["recent"] == 1
    note = "Testing responses, while in Testing mode"
    assert note in tiles["responded"].details and note in tiles["recent"].details

    # Go-live deletes the rehearsal's records; Production shows nothing of
    # them, with no notice.
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    assert not Submission.objects.filter(campaign_id=campaign_id, mode="test").exists()
    assert counted_now(campaign_id) == ResponseScope(campaign_id)
    _, body = as_web(admin, page)
    assert b"data-testing-answers" not in body
    assert "Submitted a response" not in lines(body)
    _, body = as_web(admin, page + "?tab=family")
    assert b"has not submitted census answers yet" in body
    families, tiles = home(harness)
    assert families["eligible_responded"] == 0 and families["recent"] == 0
    assert note not in tiles["responded"].details
