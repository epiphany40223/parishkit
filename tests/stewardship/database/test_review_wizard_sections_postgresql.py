"""The review wizard's Family pages over HTTP (#2123 slice 2).

Each page draws the Family hub's section for its stream through the shared
section components: only the run's matched items, each at its live stage,
with the filtered-out line and the stream page's own row actions, whose
dialogs post to the stream page and redraw the page's region from its own
address. A subject the reader's scoped read no longer lists is not named.
"""

import re
from unittest import mock
from uuid import uuid4

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from parishkit.stewardship.accounts import family_maintenance
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.review_run_models import ReviewRun

from ..census_factory import address
from .response_builders import answers_for, respond
from .role_grants import web_login
from .task_logins import task_login
from .test_census_pipeline_review_postgresql import decide, prepared, state
from .test_census_worklist_page_postgresql import ROUTE, staff_browser
from .test_hub_actions_postgresql import dialog_fields, icon
from .test_information_followup_postgresql import search
from .test_ministry_responses_postgresql import revisit
from .test_report_workspace_postgresql import read
from .test_review_wizard_postgresql import (
    FAMILY_LABEL,
    MEMBER_LABEL,
    NAME,
    START,
    location,
    start,
)

pytestmark = pytest.mark.django_db(transaction=True)


def page(browser, run, position=1):
    """GET one run page; its markup."""
    response, body = read(browser, f"{START}{position}/?run={run}")
    assert response.status_code == 200
    return body.decode()


def statements(browser, run, position=1):
    """GET one run page on the web login: its markup and its statement count.

    The Admin chrome reads the Family portal switch, which each process
    caches for a few seconds of wall-clock time. A counted view that landed
    just after the cache expired read it once more: on a slower process,
    such as a CI partition, every time (#2246: 76 vs 75, as #1965 found for
    the Timeline). So the switch is read uncounted first, from this test's
    database, and held for the measurement, as the Home count does.
    """
    with (
        mock.patch.object(family_maintenance, "CACHE_SECONDS", 3600),
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
    ):
        family_maintenance.current_state(cached=False)
        with CaptureQueriesContext(connection) as queries:
            markup = page(browser, run, position)
    return markup, len(queries)


def section(markup):
    """The page's section region, up to the link sentence after it."""
    return markup.split('id="review-section"')[1].split('data-review-nav="bottom"')[0]


def heading(markup):
    """The page's heading: "Family: ..." on a Family page, "Member: ..." on a
    Member page (#2397)."""
    return re.search(r"data-review-heading>(.*?)</h1>", markup, re.S)[1]


def second_line(markup):
    """The line under the heading: a Member's "Family: ..." line, empty on a
    Family page."""
    return re.search(r"data-review-family>(.*?)</p>", markup, re.S)[1]


def test_a_census_family_page_shows_its_matched_changes(response_service, google):
    """A run at To enter by hand draws the Family page's accepted email
    opt-out only, with one filtered-out line for the home address still To
    review. Its pressed Accept, from the page's dialog, posts to Census
    changes and undoes the decision (the toggle buttons, #2131); the page
    drawn again shows it To review, and the same post at its old version is
    refused as on Census changes."""
    harness, _, staff, rows = prepared(response_service)
    home, opt_out = rows["home_address"], rows["email_opt_out"]
    decide(harness, staff, [opt_out], "accept")
    browser = staff_browser(google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, _ = start(
            browser, mode="advanced", stage="to_enter_by_hand", kind="contact"
        )
        assert response.status_code == 303
        run = location(response)[1]["run"]
        assert ReviewRun.objects.get(pk=run).subjects[0]["items"] == [str(opt_out.pk)]
        markup = page(browser, run)
        drawn = section(markup)
        row_id = f"review-family-census-row-{opt_out.pk}"
        assert f'<tr id="{row_id}"' in drawn
        assert str(home.pk) not in drawn
        assert 'id="review-family-changed-caption"' in drawn
        # The Family changed both household fields the form asks for, so none
        # is left for Show unchanged (``test_review_sections`` has one that is).
        assert "Show unchanged" not in drawn
        assert (
            '<p class="help" data-review-filtered-out>1 more in this stream for '
            "this Family is filtered out.</p>"
        ) in drawn
        # The region redraws from the page's own address.
        assert f'data-refresh-url="{START}1/?run={run}"' in markup
        assert heading(markup).startswith(FAMILY_LABEL)
        assert "(DUID " in heading(markup)
        assert second_line(markup) == ""
        action, fields = dialog_fields(drawn, "review-family-census-decide")
        assert action == ROUTE
        row = drawn.split(f'id="{row_id}"')[1].split("</tr>")[0]
        assert 'aria-pressed="true"' in row
        chosen = fields | icon(drawn, row_id, "accept") | {"note": ""}
        assert chosen["decide"] == "back_to_review"
        response, _ = search(browser, action, chosen)
        assert response.status_code == 200
        assert state(opt_out)[:2] == ("unreviewed", "pending")
        # Live on load: the page shows the stage now in force, not the run's.
        drawn = section(page(browser, run))
        row = drawn.split(f'id="{row_id}"')[1].split("</tr>")[0]
        assert 'aria-pressed="true"' not in row
        assert '<span class="status-word">To review</span>' in row
        # A decision over a version someone else changed is refused as on
        # Census changes, and records nothing (a new request: the same key
        # would replay the first answer).
        chosen["request_key"] = str(uuid4())
        response, body = search(browser, action, chosen)
        assert response.status_code == 200
        assert b"not recorded, changed by someone else." in body
        assert state(opt_out)[:2] == ("unreviewed", "pending")
    # The page's statements: the sign-in and page checks every Admin page
    # makes, then the section's reads (the hub's census read, Census
    # changes' read narrowed to the Family, one replacement lookup, the
    # reviewers' Names for the decided rows, #2259), the heading's names and
    # the view's audit, and the signed-in person's Name at the sidebar's
    # foot (#2663). Pinned, so a change is seen.
    assert statements(browser, run)[1] == 78


def test_a_replaced_change_is_shown_by_its_replacement(response_service, google):
    """The Family answers again with another home address after the run
    started: the page shows the new change, which superseded the stored one."""
    harness, _, _, rows = prepared(response_service)
    browser = staff_browser(google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        run = location(start(browser, mode="advanced", stage="all")[0])
    with web_login():
        form = revisit(harness)
        answers = answers_for(form)
        answers["members"]["3"]["first_name"] = "Requested"
        answers["family"]["home_address"] = address(line1="12 Other Way")
        respond(harness, form, answers)
    from parishkit.stewardship.responses.models import ProposedChange

    old = rows["home_address"]
    new = ProposedChange.objects.get(field="home_address", superseded_by=None)
    assert new.pk != old.pk
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        drawn = section(page(browser, run[1]["run"]))
    assert f"review-family-census-row-{new.pk}" in drawn
    assert str(old.pk) not in drawn and "12 Other Way" in drawn


def test_information_and_limitations_family_pages(response_service, google):
    """Additional information's page draws the Family's item with its queue's
    actions; the Limitations Family page draws Cannot attend Mass with
    Limitations' actions and no Member's answer."""
    from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
    from parishkit.stewardship.responses.models import AdditionalInformationItem

    from .response_builders import activate_response_service
    from .response_builders import start as started
    from .test_ministry_exports_postgresql import leader
    from .test_review_work_postgresql import submit

    harness = response_service
    started(harness)
    harness = activate_response_service(harness)
    submission = submit(harness)
    duid = FamilyCampaign.objects.get(pk=submission.family_id).family_duid
    item = AdditionalInformationItem.objects.get(submission_id=submission.pk)
    browser, *_ = leader(harness, google, roles=("staff",))
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        run = location(start(browser, stream="information")[0])[1]["run"]
        drawn = section(page(browser, run))
        assert f'<tr id="hub-other-information-row-{item.pk}"' in drawn
        assert "Please call about the parish picnic." in drawn
        assert "Cannot attend" not in drawn and "filtered out" not in drawn
        action, _fields = dialog_fields(drawn, "hub-other-information-decide")
        assert action == reverse("admin:information_queue")
        run = location(start(browser, stream="limitations")[0])[1]["run"]
        drawn = section(page(browser, run))
        assert f'<tr id="hub-other-limitations-row-f{duid}"' in drawn
        assert "Cannot attend Mass or prayer services" in drawn
        assert "Cannot participate" not in drawn and "picnic" not in drawn
        action, _fields = dialog_fields(drawn, "hub-other-limitations-decide")
        assert action == reverse("admin:limitations_report")


def test_a_pledges_page_shows_the_current_pledge(response_service, google):
    """The Pledges page draws the Family's pledge with Pledges' actions; after
    the Family answers again it draws the new pledge in its place."""
    from .test_pledge_review_postgresql import again, pledged
    from .test_pledge_review_postgresql import staff_browser as pledge_staff

    harness, submission = pledged(response_service)
    browser, _ = pledge_staff(harness, google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        run = location(start(browser, stream="pledges")[0])[1]["run"]
        drawn = section(page(browser, run))
    assert f'<tr id="hub-financial-pledges-row-{submission.pk}"' in drawn
    assert 'id="review-pledge-caption"' in drawn and "$1,234.50" in drawn
    # Pinned as on the census page: here Pledges' read and the hub's
    # Financial read (and the sidebar's account read, #2663). One more read
    # (of stewardship_content_version) under the users list that the Staff
    # user's Family pledges designation needs (#3018).
    assert statements(browser, run)[1] == 82
    action, _fields = dialog_fields(
        drawn, f"hub-financial-pledges-edit-{submission.pk}"
    )
    assert action == reverse("admin:pledges_to_enter")
    replaced = again(harness, annual_pledge="2,000")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        drawn = section(page(browser, run))
    assert f'<tr id="hub-financial-pledges-row-{replaced.pk}"' in drawn
    assert "$2,000.00" in drawn and str(submission.pk) not in drawn


@pytest.mark.parametrize(
    ("roles", "shown"),
    [
        (("ministry_leader",), False),
        (("staff",), True),
        (("staff", "ministry_leader"), True),
        (("administrator",), True),
    ],
)
def test_only_a_leader_is_not_shown_the_envelope_number(
    response_service, google, roles, shown
):
    """The Family line of a request's page names the Family's envelope number for
    Staff and Administrators, also when they lead its Ministry, and never for a
    Ministry leader only, who still gets the Family's name and DUID (#4060)."""
    from .response_builders import ministry_source
    from .source_builders import promote
    from .test_ministry_exports_postgresql import leader
    from .test_ministry_reports_postgresql import prepare, setup

    harness = setup(response_service)
    data = ministry_source()
    for family in data.families.values():
        family["envelopeNumber"] = 31245
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    # leader@example.org leads Ministry 9 in ParishSoft, whatever their roles.
    browser, *_ = leader(harness, google, roles=roles)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        run = location(start(browser, stream="ministry")[0])[1]["run"]
        markup = page(browser, run)
    line = second_line(markup)
    assert line.startswith(FAMILY_LABEL) and "(DUID " in line
    assert (", envelope 31245)" in line) is shown
    assert ("31245" in markup) is shown


def test_a_leader_who_loses_the_ministry_sees_no_name(response_service, google):
    """A leader's run page names its Member while they lead the request's
    Ministry; once ParishSoft no longer lists them as its leader (they still
    lead another), the page names no one and says the Member is no longer
    listed, with Previous and Next kept."""
    from .response_builders import ministry_source
    from .source_builders import promote
    from .test_ministry_exports_postgresql import leader
    from .test_ministry_reports_postgresql import LEADERS, prepare, setup

    harness = setup(response_service)  # A join for Ministry 9, a leave for 4.
    browser, *_ = leader(harness, google)  # The leader of Ministry 9.
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        run = location(start(browser, stream="ministry")[0])[1]["run"]
        markup = page(browser, run)
    member = heading(markup).strip()
    family = second_line(markup)
    assert "data-review-unlisted" not in markup and member
    # A leader's header names the Member, then the Family, in plain text
    # (no Timeline).
    assert member.startswith(MEMBER_LABEL) and "<a " not in member
    assert family.startswith(FAMILY_LABEL) and "<a " not in family
    # ParishSoft now lists them as Ministry 4's leader only.
    snapshot, claim = prepare(ministry_source(), LEADERS | {"leader@example.org": [4]})
    promote(snapshot, claim, harness.campaign, harness.rings)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        markup = page(browser, run)
    assert "This Member is no longer listed for this stream." in markup
    assert heading(markup) == NAME + "No longer listed</span>"
    assert member not in markup and family not in markup
    assert second_line(markup) == ""
    assert markup.count('data-review-move="finish"') == 2


def test_a_limitations_family_page_draws_cannot_contribute(response_service, google):
    """A Family that cannot contribute financially: a Limitations run's
    Family page draws the answer by the pledge section, with Pledges' own
    actions, for Staff, who may see pledges. A Pledges run leaves that
    Family out, while the Pledges table still lists it (R52 Part W2)."""
    from dataclasses import asdict

    from ..test_financial_answers import OPTIONS
    from .response_builders import activate_response_service, load_form
    from .test_financial_report_postgresql import pledge
    from .test_financial_source_postgresql import financial_source
    from .test_pledge_refresh_postgresql import refresh
    from .test_pledge_review_postgresql import staff_browser as pledge_staff

    harness = response_service
    financial_source(
        harness, modules=["financial", "ministry"], options=map(asdict, OPTIONS)
    )
    harness = activate_response_service(harness)
    # ParishSoft holds a pledge, so the answer differs from it (To review).
    refresh(harness, "300.00")
    with web_login():
        submission = pledge(
            harness,
            load_form(harness),
            annual_pledge="",
            frequency="",
            shares={},
            cannot_give=True,
        )
    browser, _ = pledge_staff(harness, google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, _ = start(browser, stream="limitations")
        assert response.status_code == 303
        run = location(response)[1]["run"]
        assert ReviewRun.objects.get(pk=run).subjects[0]["items"] == [
            f"pledge-{submission.pk}"
        ]
        drawn = section(page(browser, run))
    assert f'<tr id="hub-financial-pledges-row-{submission.pk}"' in drawn
    assert "Cannot contribute financially" in drawn
    assert 'id="review-pledge-caption"' in drawn
    assert "Cannot attend Mass" not in drawn and "filtered out" not in drawn
    action, _fields = dialog_fields(drawn, "hub-financial-pledges-decide")
    assert action == reverse("admin:pledges_to_enter")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        # The start page says where those Families are.
        _response, body = read(browser, START)
        assert b"Families who answered Cannot contribute are in Limitations." in body
        # The Pledges run has nothing to show, at Waiting and at every stage.
        for fields in ({}, {"mode": "advanced", "stage": "all"}):
            response, body = start(browser, stream="pledges", **fields)
            assert response.status_code == 200, fields
            assert b"Nothing matches these filters." in body, fields
        assert not ReviewRun.objects.filter(stream="pledges").exists()
        # The Pledges table keeps listing the Family.
        response, body = read(browser, reverse("admin:pledges_to_enter"))
    assert response.status_code == 200
    assert f'name="item" value="{submission.pk}:'.encode() in body
