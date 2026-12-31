"""Home's Next steps, signed in for real (ADM-12.21, NAV-18).

Home is the Administrator's (#1726): Staff and Ministry leaders sign in to
My review work instead, which ``test_review_work_postgresql`` and
``test_my_ministries_postgresql`` cover. The steps follow the viewer's own
menu: each is a link only while the menu offers its page and otherwise names
the menu's reason. Since #1673 each step is a link card and the 24-hour
response count is a Responses tile, riding on Home's Family participation
statement; the test email's revision is read only on a Testing draft.
"""

import json
import re
from datetime import timedelta
from html import unescape
from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship import update_status
from parishkit.stewardship.accounts.admin_dashboard import summary
from parishkit.stewardship.accounts.content_models import ContentVersion
from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.accounts.policy_models import PortalUser
from parishkit.stewardship.accounts.runtime_models import SystemConfiguration
from parishkit.stewardship.accounts.sessions import database_now
from parishkit.stewardship.campaigns.models import Campaign
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.version import VERSION

from ..content_factory import content
from .auth_builders import signed_in
from .campaign_builders import add_draft, change, close_campaign
from .task_logins import task_login
from .test_ministry_exports_postgresql import leader
from .test_ministry_reports_postgresql import actor, setup
from .test_report_workspace_postgresql import read
from .test_schedule_entry_postgresql import definition
from .test_schedule_entry_postgresql import setup as draft_with_schedules

pytestmark = pytest.mark.django_db(transaction=True)


def panel(body):
    """The Next steps panel's HTML, or None when Home shows none."""
    found = re.search(rb"<section[^>]*data-next-steps.*?</section>", body, re.S)
    return found[0].decode() if found else None


def steps(html):
    """Each step card's text as read, without tags or extra spaces, in order."""
    return [
        " ".join(unescape(re.sub(r"<[^>]+>", " ", item)).split())
        for item in re.findall(r"<li [^>]*data-link-card>(.*?)</li>", html, re.S)
    ]


def recent_tile(body):
    """The Responses panel's past-24-hours value (#1673), or None."""
    found = re.search(
        rb'data-stat="recent"><span class="stat-label">[^<]*</span> '
        rb'<span class="stat-value">([^<]*)</span>',
        body,
    )
    return found[1].decode() if found else None


def test_testing_draft_offers_the_setup_next_steps(auth_service, google):
    """A Testing draft's Next steps, each linking the Administrator's menu
    entry; the test email opens the initial invitation."""
    store = auth_service.store
    add_draft(store, store.active(), uuid4())
    # The initial invitation's email, which Preview and test email opens.
    owner = str(Campaign.objects.get().pk)
    invitation = content(owner, kind="email", slot="initial")
    patch = [{"operation": "add", "section": "content", **invitation}]
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    browser, response = signed_in()
    assert response.status_code == 302
    body = browser.get("/admin/").content
    html = panel(body)
    assert steps(html) == [
        # The Campaign setup stepper's way back in (#1404): the draft has no
        # Families yet, so Load ParishSoft data, step 2 (PR 5), is the first
        # step not done.
        "Continue campaign setup: Load ParishSoft data",
        "Campaign settings",
        "Pages and emails",
        "Dates and mail schedules",
        "Preview and test email",
        "Go live",
    ]
    assert ContentVersion.objects.filter(record_id=invitation["id"]).exists()
    assert f'href="/admin/campaign/content/test/{invitation["id"]}/"' in html
    assert 'href="/admin/campaign/settings/"' in html
    # The response count is a tile, not a Today line (#1673).
    assert "Families responded" not in html and "Today:" not in html
    assert recent_tile(body) == "0"
    # The panel comes right after Getting started (#2757), and Review work,
    # which this draft draws too, after both (#2994).
    before = body[: body.index(b"data-next-steps")]
    assert re.findall(rb"<section[^>]*>", before)[-1] == (
        b'<section class="panel home-start" aria-labelledby="getting-started-heading"'
        b" data-getting-started>"
    )
    assert b"data-review-work" in body
    assert body.index(b"data-review-work") > body.index(b"data-next-steps")


def test_a_late_drafts_next_mailing_is_its_invitation(auth_service, google):
    """From the invitation's time to the campaign's end, going live sends it at
    once, so Home names it and never the reminder after it (#4455), with no
    query more than before."""
    store = auth_service.store
    campaign, _ = draft_with_schedules(store)
    signed_in()
    initial, reminder = (
        definition(kind).current_revision.due_at for kind in ("initial", "reminder")
    )
    ends_at = campaign.active_configuration.ends_at
    assert initial < reminder < ends_at
    principal = Principal(PortalUser.objects.get().pk, frozenset({"administrator"}))

    def home(moment):
        """Home's next mailing at ``moment``, and its number of statements."""
        configuration = SystemConfiguration.objects.select_related(
            "active_configuration"
        ).get()
        configuration.current_campaign = campaign
        with CaptureQueriesContext(connection) as queries:
            found = summary(principal, configuration, moment)["next_mail"]
        return found, len(queries)

    second = timedelta(seconds=1)
    home(initial - second)  # Fill per-process caches first.
    ahead, before = home(initial - second)
    assert ahead == {"kind": "initial", "due_at": initial, "held": None}
    due = {"kind": "initial", "due_at": initial, "held": "go_live"}
    for moment in (initial, reminder - second, reminder, ends_at - second):
        assert home(moment) == (due, before)
    # A campaign that is over can't go live any more.
    assert home(ends_at)[0] is None
    # A live campaign's sends whose time has passed are never named again.
    campaign.state = "active"
    assert home(initial)[0] == {"kind": "reminder", "due_at": reminder, "held": None}
    # With its schedules removed, nothing is planned and nothing is said.
    campaign.state = "draft"
    removed = [
        {
            "operation": "remove",
            "section": "schedules",
            "id": str(definition(kind).pk),
        }
        for kind in ("initial", "reminder")
    ]
    assert change(store, store.active(), uuid4(), removed).state == "applied"
    assert home(initial)[0] is None


def test_no_current_campaign_shows_no_next_steps(auth_service, google):
    """With no campaign, Home's campaign panel says what to do instead."""
    browser, response = signed_in()
    assert response.status_code == 302
    body = browser.get("/admin/").content
    assert panel(body) is None
    assert b"No campaign yet" in body or b"no current campaign" in body


@pytest.mark.parametrize("role", ["administrator", "staff", "ministry_leader"])
def test_only_administrators_see_the_updates(
    response_service, google, monkeypatch, tmp_path, role
):
    """Home reads the updater's file (#3553) and says its installed version,
    its last check and a failed update; Staff and Ministry leaders, who sign
    in to My review work, are told none of it."""
    checked = database_now().strftime("%Y-%m-%dT%H:%M:%SZ")
    failed = {"release": "stewardship-v99.1.0", "time": checked, "step": "health"}
    report = {
        "format": 1,
        "held_for_person": False,
        "failed": failed,
        "last_check": {"time": checked, "result": "none"},
    }
    path = tmp_path / "update-status.json"
    path.write_text(json.dumps(report))
    monkeypatch.setattr(update_status, "FILE", path)
    harness = setup(response_service)
    browser, _, _, _ = leader(harness, google, roles=(role,))
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, "/admin/")
    assert response.status_code == 200
    if role == "administrator":
        assert b'data-home-updates="known"' in body
        assert f"<dd>{VERSION}</dd>".encode() in body
        assert b'data-home-update-trouble="failed"' in body
        assert b"The update to version 99.1.0 failed" in body
    else:
        assert b"<h1>My review work</h1>" in body
        assert b"data-home-update" not in body and b"99.1.0" not in body


def test_active_campaign_steps_and_counts(response_service, google):
    """On an active campaign, an Administrator's step cards carry the open
    counts and a Responses tile counts the Families who responded in the
    past 24 hours."""
    harness = setup(response_service)
    browser, _, _, _ = leader(harness, google, roles=("administrator",))
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, "/admin/")
    assert response.status_code == 200
    html = panel(body)
    listed = steps(html)
    # Each card's name, before its stages or its count (#2331).
    assert [re.sub(r" (\d|To review).*", "", step) for step in listed] == [
        "Census changes",
        "Ministry requests to enter by hand",
        "Additional information",
        "Ministry requests",
        "Mail queue",
        "Sent mail",
    ]
    # No request is resolved yet, so nothing waits to be entered (#1590).
    assert "Ministry requests to enter by hand 0" in listed
    # The follow-up requests the harness made are To review in the queue.
    assert "Ministry requests To review 2" in listed
    assert 'href="/admin/mail/sent/"' in html
    since = database_now() - timedelta(hours=24)
    recent = (
        Submission.objects.filter(
            campaign=harness.campaign, mode="live", submitted_at__gte=since
        )
        .values("family")
        .distinct()
        .count()
    )
    assert recent >= 1
    assert recent_tile(body) == str(recent)
    assert "Today:" not in html


def names(body):
    """Each Next steps card's name, before its stages or its count (#2331)."""
    return [re.sub(r" (\d|To review).*", "", step) for step in steps(panel(body))]


CLOSED_STEPS = [
    "Finish the campaign",
    "Memberships to renew",
    "Census changes",
    "Ministry requests to enter by hand",
    "Additional information",
    "Ministry requests",
    "Sent mail",
    "Report emails",
]


@pytest.mark.parametrize("role", ["administrator", "staff", "ministry_leader"])
def test_closed_campaign_lists_what_is_left(
    response_service, google, monkeypatch, role
):
    """After the close an Administrator's Home lists what is left (#527), and
    the added cards cost no query; Staff and Ministry leaders keep My review
    work, with none of them."""
    from parishkit.stewardship.accounts import family_maintenance, home_steps

    # Cached for seconds per process: its expiry would add an unrelated read.
    monkeypatch.setattr(family_maintenance, "CACHE_SECONDS", 3600)
    harness = setup(response_service)
    browser, _, _, _ = leader(harness, google, roles=(role,))
    close_campaign(harness.campaign, uuid4())

    def view():
        """Home's body, and how many statements it ran on the web login."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            CaptureQueriesContext(connection) as queries,
        ):
            response, body = read(browser, "/admin/")
        assert response.status_code == 200
        return body, len(queries)

    view()  # Fill per-process caches first.
    body, cost = view()
    if role != "administrator":
        assert b"<h1>My review work</h1>" in body and panel(body) is None
        return
    assert names(body) == CLOSED_STEPS
    assert 'href="/admin/reports/memberships-to-renew/"' in panel(body)
    assert b"data-home-extend" not in body
    monkeypatch.setitem(home_steps.STEPS, "closed", ("finish_campaign",))
    fewer, before = view()
    assert names(fewer) == CLOSED_STEPS[:1]
    assert cost == before


def test_the_last_week_costs_home_no_query(response_service):
    """The last week's line (#527) comes from the campaign's own dates and the
    snapshot's clock: Home reads as much in that week as the week before."""
    harness = setup(response_service)
    principal = actor(harness, ("administrator",), ())
    configuration = SystemConfiguration.objects.select_related(
        "active_configuration"
    ).get()
    configuration.current_campaign = harness.campaign
    ends_at = harness.campaign.active_configuration.ends_at

    def home(moment):
        """Home's facts at ``moment``, and its number of statements."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            CaptureQueriesContext(connection) as queries,
        ):
            found = summary(principal, configuration, moment)
        return found["campaign_facts"], len(queries)

    home(ends_at - timedelta(days=8))  # Fill per-process caches first.
    earlier, before = home(ends_at - timedelta(days=8))
    facts, cost = home(ends_at - timedelta(hours=1))
    assert "extend_until" not in earlier
    assert facts["extend_until"] == harness.campaign.active_configuration.end_date
    assert cost == before


def test_campaign_families_with_a_response_leave_out_a_family_that_left(
    response_service,
):
    """Home's "Campaign Families responded" tile (#1673) and its 24-hour tile
    (#4311) count only campaign Families: a Family that left the campaign (no
    longer eligible, and here inactive too) keeps its response in the
    all-Families count but leaves both."""
    from django.db.models import F

    from parishkit.stewardship.campaigns.credential_models import FamilyCampaign

    harness = setup(response_service)
    principal = actor(harness, ("administrator",), ())
    configuration = SystemConfiguration.objects.select_related(
        "active_configuration"
    ).get()
    configuration.current_campaign = harness.campaign
    rows = FamilyCampaign.objects.filter(campaign=harness.campaign)
    answered = rows.filter(portal_eligible=True, first_live_submission_id__isnull=False)
    before = answered.count()
    assert before >= 1
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        home = summary(principal, configuration, database_now())
    # Every answer is from the past 24 hours, so the one that leaves counted.
    assert home["families"]["recent"] == before
    rows.filter(pk=answered.values("pk")[:1]).update(
        active=False, portal_eligible=False, version=F("version") + 1
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        home = summary(principal, configuration, database_now())
    families = home["families"]
    assert families["eligible_responded"] == families["recent"] == before - 1
    # The Family that left keeps its response.
    assert (
        rows.filter(first_live_submission_id__isnull=False).count()
        == families["eligible_responded"] + 1
    )
    shown = {tile.key: tile.text for tile in home["family_tiles"]}
    assert shown["responded"] == shown["recent"] == str(before - 1)


def test_home_and_go_live_count_the_rules_families_as_the_dashboard_does(
    live_response_service,
):
    """Home's Campaign Families tiles and Go live's Family counts are the
    Families the campaign's rule selects (#2331): a Family active in
    ParishSoft but registered elsewhere is a campaign row (``active``) the
    rule does not choose, so neither counts it, and both equal the Response
    dashboard's Families and the directory's default count."""
    from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
    from parishkit.stewardship.reports.statistics import calculate_statistics
    from parishkit.stewardship.reports.statistics_selection import (
        capture_statistics,
    )

    from .response_builders import response_source
    from .source_builders import prepare, promote
    from .test_directories_postgresql import page
    from .test_weekly_observation_postgresql import respond

    harness = live_response_service
    data = response_source()
    # Family 90 is active in ParishSoft but registered elsewhere, so the
    # campaign's (legacy) rule does not select it.
    data.families[90] = data.families[1] | {
        "familyDUID": 90,
        "familyID": 190,
        "registeredOrganizationID": 999,
    }
    data.members[1090] = data.members[3] | {"memberDUID": 1090, "familyDUID": 90}
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    rows = FamilyCampaign.objects.filter(campaign=harness.campaign)
    outside = rows.get(family_duid=90)
    # Registered elsewhere, so the rule leaves out a Family whose email
    # address would otherwise be sendable.
    assert data.members[1090]["emailAddress"] == "valid@example.org"
    assert not outside.email_eligible
    assert_mail_plan_leaves_out(rows, outside, harness.campaign.pk)
    respond(harness, "Thank you.")
    assert outside.active and not outside.portal_eligible
    assert (
        rows.filter(active=True).count()
        == rows.filter(portal_eligible=True).count() + 1
    )

    principal = actor(harness, ("administrator",), ())
    configuration = SystemConfiguration.objects.select_related(
        "active_configuration"
    ).get()
    configuration.current_campaign = harness.campaign
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        home = summary(principal, configuration, database_now())
        dashboard = calculate_statistics(capture_statistics(harness.campaign.pk))
    families = home["families"]
    tiles = {tile.key: tile for tile in home["family_tiles"]}
    assert families["eligible"] == dashboard.active.families == 1
    assert page(harness)["active_total"] == dashboard.active.families
    assert tiles["active"].text == str(dashboard.active.families)
    assert families["eligible_responded"] == dashboard.active.responses == 1
    assert tiles["responded"].text == str(dashboard.active.responses)
    assert (
        tiles["responded"]
        .details[0]
        .startswith(f"out of {dashboard.active.families} (")
    )

    # Go live's Check and Confirm Production counts.
    impact = go_live_impact(harness.campaign.pk)
    assert impact.families == rows.count()
    assert impact.active == dashboard.active.families
    assert impact.email_eligible == dashboard.active.eligible_email
    assert impact.no_eligible_email == (
        dashboard.active.families - dashboard.active.eligible_email
    )


def go_live_impact(campaign_pk, cutoff=None):
    """Return the go-live preview's Family impact counts for one campaign.

    ``cutoff`` defaults to the campaign's start, as Go live's Check uses.
    """
    from parishkit.stewardship.campaigns.readiness_families import family_impact
    from parishkit.stewardship.campaigns.work_locks import work_transaction

    campaign = Campaign.objects.select_related("active_configuration").get(
        pk=campaign_pk
    )
    with task_login(ServiceRole.WEB), work_transaction():
        return family_impact(
            campaign, cutoff=cutoff or campaign.active_configuration.starts_at
        ).counts


def assert_mail_plan_leaves_out(rows, outside, campaign_pk):
    """Check the real planner and the go-live preview both leave ``outside`` out.

    ``outside`` is active in ParishSoft, not chosen by the rule, and has a
    valid email address; the Family the rule does choose is the same in
    ParishSoft except for where it is registered. #2331 moved the preview
    from the row's ``active`` to ``portal_eligible``, while the planner
    still sends to ``active`` rows with an eligible email. At the
    invitation's due time the preview counts one message, and the real
    planner (``plan_family``, which reads ``active``) selects the chosen
    Family's invitation and plans nothing for ``outside``: the same mail
    before and after the change.
    """
    from parishkit.stewardship.campaigns.family_schedule_planning import plan_family
    from parishkit.stewardship.campaigns.schedule_models import (
        ScheduleDefinition,
        ScheduleOccurrence,
    )
    from parishkit.stewardship.jobs.scheduler import scheduler_session

    from .campaign_builders import campaign_clock, complete_empty_catchup

    due = (
        ScheduleDefinition.objects.select_related("current_revision")
        .get(campaign_id=campaign_pk, kind="initial")
        .current_revision.due_at
    )
    impact = go_live_impact(campaign_pk, cutoff=due)
    # Activation's catch-up holds planning until it is done.
    complete_empty_catchup(Campaign.objects.get(pk=campaign_pk), uuid4())
    chosen = rows.get(portal_eligible=True)
    with campaign_clock(due), scheduler_session() as guard:
        plans = {
            row.pk: plan_family(guard, family_id=row.pk, worker_id=uuid4())
            for row in rows.filter(pk__in=(chosen.pk, outside.pk))
        }
    assert plans[chosen.pk].selected is not None
    assert (plans[outside.pk].selected, plans[outside.pk].created) == (None, 0)
    assert not ScheduleOccurrence.objects.filter(target=f"family:{outside.pk}").exists()
    assert impact.messages == 1
    assert (impact.active, impact.email_eligible, impact.deliverable) == (1, 1, 1)
