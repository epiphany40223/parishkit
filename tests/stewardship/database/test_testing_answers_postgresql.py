"""Testing answers count while the site is in Testing mode (#3151, #3150 slice 1).

The campaign is the response-metrics ``funnel`` fixture: a Testing campaign
whose corpus Family (DUID 1) answers through its rehearsal credential. While
the site is in Testing mode with that rehearsal, the answers that count are
the rehearsal's: the Family hub shows them to Staff as to an Administrator,
with a notice above the tabs and no row action, and Home counts them. Each
read is of one scope, so the live scope of the same Family shows nothing.
After go-live, which deletes the rehearsal's records, the hub shows nothing
from Testing, and a hub page drawn before it refuses its in-place reads
rather than draw Production records under its Testing notice. While an
earlier rehearsal's Testing records wait for cleanup, every read takes only
the active rehearsal's. Every page is read over HTTP as the restricted web
login.
"""

import re
from dataclasses import asdict, replace
from uuid import uuid4

import pytest
from django.db import transaction
from django.urls import reverse

from parishkit.stewardship.accounts.admin_dashboard import summary
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.campaigns.rehearsals import (
    invalidate_rehearsal,
    release_rehearsal_gate,
)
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
from ..test_financial_answers import OPTIONS
from .auth_builders import signed_in
from .campaign_builders import change, complete_empty_catchup
from .credential_builders import rehearse
from .response_builders import activate_response_service, load_form, login
from .role_grants import web_login
from .task_logins import task_login
from .test_financial_report_postgresql import pledge
from .test_financial_source_postgresql import financial_source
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

    # Staff see the rehearsal's records on every tab, under the notice. This
    # Family changed nothing, so no tab has a row to act on; the actions on a
    # Testing change or request are test_testing_review_actions' own test
    # (test_the_hub_decides_testing_items). (The Administrator signs in
    # first, for the Production view after go-live.)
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
    # The Financial tab's Testing read goes through the report's scoped
    # selection, which a campaign without Financial stewardship (whose hub has
    # no such tab) does not read, as in Production.
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_id
    )
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        transaction.atomic(),
    ):
        financial = read_hub_financial(campaign, 1, parish_name="P", scope=scope)
    assert financial == HubFinancial(available=False)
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


# The answers a hub page was drawn with, from its head (drawn_answers).
DRAWN = re.compile(rb'<meta name="parishkit-answers" content="([^"]+)">')


def in_place(token, **headers):
    """An in-place read's headers, as ui-v1.js sends them, by WSGI name."""
    return {
        "HTTP_X_REQUESTED_WITH": "fetch",
        "HTTP_X_PARISHKIT_ANSWERS": token.decode(),
        **headers,
    }


def test_an_open_hub_never_mixes_testing_and_production(request, google):
    """A hub drawn with Testing answers refuses its in-place reads once they
    no longer count (#3151 review): after go-live, the Additional tab's
    panel and the Timeline table's 60-second re-read are answered 410
    (which the page script ends by loading the page again, or by stopping
    and asking for a reload) and read nothing, so no Production record is
    drawn under the Testing notice. Nothing is audited for them. A load of
    the page draws Production, under a new name."""
    harness, _epoch = request.getfixturevalue("funnel")
    open_form(harness)
    respond(harness)
    campaign_id = harness.campaign.pk
    family = FamilyCampaign.objects.get(campaign_id=campaign_id, family_duid=1)
    page = reverse("admin:timeline", args=[family.pk])
    admin, login_ = signed_in()
    assert login_.status_code == 302

    # The page names the answers it is drawn with; its in-place reads with
    # that name are answered while they still count.
    response, body = as_web(admin, page)
    assert response.status_code == 200 and b"data-testing-answers" in body
    testing = DRAWN.search(body).group(1)
    response, body = as_web(admin, page + "?tab=other", **in_place(testing))
    assert response.status_code == 200 and b'id="hub-other-heading"' in body

    # Go-live deletes the rehearsal's records and gives the Family a
    # Production timeline.
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    assert counted_now(campaign_id) == ResponseScope(campaign_id)
    viewed = AuditEvent.objects.filter(event_type="family_timeline_viewed").count()

    # A tab panel fetched when first chosen, and the table's re-read (a
    # passive read with the digest of the lines it drew): both refused,
    # neither drawing the Production view nor recorded.
    refused = [
        as_web(admin, page + "?tab=other", **in_place(testing)),
        as_web(admin, page + "?tab=family", **in_place(testing)),
        as_web(
            admin,
            page,
            **in_place(
                testing,
                HTTP_X_PARISHKIT_READ="passive",
                HTTP_X_PARISHKIT_SEEN="0" * 32,
            ),
        ),
    ]
    for response, body in refused:
        assert response.status_code == 410
        assert b"Reload the page" in body
        assert b"hub-other-heading" not in body and b"has not submitted" not in body
        assert b"<table" not in body
    viewed_after = AuditEvent.objects.filter(event_type="family_timeline_viewed")
    assert viewed_after.count() == viewed

    # Loaded again, the page draws Production, with no notice and a new
    # name, and its own in-place reads are answered.
    response, body = as_web(admin, page)
    assert response.status_code == 200 and b"data-testing-answers" not in body
    production = DRAWN.search(body).group(1)
    assert production != testing
    response, body = as_web(admin, page + "?tab=family", **in_place(production))
    assert response.status_code == 200
    assert b"has not submitted census answers yet" in body


def test_only_the_active_rehearsal_counts_while_an_earlier_one_waits(
    response_service, google
):
    """Two rehearsals' Testing records at once (#3151 review): a cancelled
    go-live releases the gate, a new rehearsal starts, and the earlier one's
    records wait for their cleanup in batches. The hub's census, Additional
    and Testing pledge reads and Home's counts take only the active
    rehearsal's: none before it has a response, then its own."""
    harness = response_service
    financial_source(
        harness, modules=["census", "financial"], options=map(asdict, OPTIONS)
    )
    campaign_id = harness.campaign.pk
    with web_login():
        earlier = pledge(harness, load_form(harness), annual_pledge="1,111.00")
    family = FamilyCampaign.objects.get(pk=earlier.family_id)
    first = counted_now(campaign_id).rehearsal_epoch_id
    assert first == earlier.rehearsal_epoch_id

    # Go-live starts, then is cancelled before the cleanup: a new rehearsal.
    invalidate_rehearsal(campaign_id=campaign_id, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=campaign_id, admit=lambda *args: True)
    rehearse(harness.campaign)
    scope = counted_now(campaign_id)
    assert scope.mode == "testing" and scope.rehearsal_epoch_id not in (None, first)
    assert Submission.objects.filter(rehearsal_epoch_id=first).exists()
    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_id
    )

    def financial():
        """The Financial tab's Testing read, as the web login runs it."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            transaction.atomic(),
        ):
            return read_hub_financial(
                campaign, family.family_duid, parish_name="P", scope=scope
            )

    # The new rehearsal has no response yet: nothing of the earlier one's.
    census, other, timeline = reads(campaign_id, family, scope)
    assert census.family is None and other.subject is None
    assert financial().pledge is None
    families, _tiles = home(harness)
    assert families["eligible_responded"] == 0 and families["recent"] == 0

    # Its own response is the one read, never the earlier one's pledge.
    client, response = login(harness.code)
    harness = replace(harness, client=client, request=response.wsgi_request)
    with web_login():
        pledge(harness, load_form(harness), annual_pledge="2,222.00")
    census, other, timeline = reads(campaign_id, family, scope)
    assert census.family is not None and other.subject is not None
    rows = {row.label.split(" (")[0]: row for row in financial().pledge.rows}
    assert rows["Annual pledge"].answer == "$2,222.00"
    families, _tiles = home(harness)
    assert families["eligible_responded"] == 1 and families["recent"] == 1
