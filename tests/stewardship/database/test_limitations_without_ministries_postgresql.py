"""Limitations in a campaign that doesn't ask about Ministries (#3895).

Every campaign's Welcome page has the "cannot attend Mass or prayer services"
box, and one with Financial stewardship the "cannot contribute" box, so the
page is offered there too, without anything about Members and Ministries.
Each case reads through the web login's real grants.
"""

import csv
import io
import re
from dataclasses import asdict
from uuid import uuid4

import pytest
from django.urls import reverse
from openpyxl import load_workbook

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.review_run_models import ReviewRun

from ..test_financial_answers import OPTIONS
from .auth_builders import signed_in
from .campaign_builders import change, close_campaign
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    respond,
    start,
)
from .role_grants import web_login
from .task_logins import task_login
from .test_financial_source_postgresql import financial_source
from .test_finish_campaign_postgresql import checked_counts, rows, view
from .test_information_followup_postgresql import search
from .test_ministry_exports_postgresql import leader
from .test_pledge_refresh_postgresql import refresh as pledge_refresh
from .test_report_workspace_postgresql import read
from .test_review_wizard_postgresql import START, location
from .test_review_wizard_postgresql import start as start_run

pytestmark = pytest.mark.django_db(transaction=True)

URL = "/admin/reports/limitations/"


def get(browser, url):
    """One page as the web login serves it, as text."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = read(browser, url)
    assert response.status_code == 200, (url, body)
    return body.decode()


@pytest.fixture
def answered(response_service):
    """A live campaign with the census and Financial stewardship only, whose
    one Family ticked both boxes. ParishSoft holds a pledge, so the financial
    answer differs and waits for review."""
    harness = response_service
    financial_source(
        harness, modules=["census", "financial"], options=map(asdict, OPTIONS)
    )
    harness = activate_response_service(harness)
    pledge_refresh(harness, "300.00")
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["cannot_attend"] = True
        answers["financial"] = {
            "annual_pledge": "",
            "frequency": "",
            "shares": {},
            "cannot_give": True,
        }
        submission = respond(harness, form, answers)
    assert submission.answers["cannot_attend"] is True
    assert submission.answers["financial"]["cannot_give"] is True
    return harness, submission


def turn_off_ministries(harness):
    """Leave Ministries out of the draft campaign, as Campaign settings does."""
    store = harness.service.store
    values = {"modules": ["census"], "ministry_duids": []}
    receipt = change(
        store,
        store.active(),
        uuid4(),
        [
            {
                "operation": "update",
                "section": "campaigns",
                "id": str(harness.campaign.pk),
                "values": values,
            }
        ],
    )
    assert receipt.state == "applied"


def badge(html):
    """The menu's number beside Limitations, or None without one."""
    entry = html.split(f'href="{URL}"')[1].split("</a>")[0]
    found = re.search(r'class="nav-todo"[^>]*>([\d,]+)', entry)
    return found and int(found[1])


def test_the_page_lists_and_counts_the_familys_answers(answered, google):
    """The menu's link and number and the page agree, and nothing on the page
    is about Members and Ministries."""
    browser, _ = signed_in()
    page = get(browser, URL)
    assert badge(page) == 2 == badge(get(browser, "/admin/"))
    assert ">To review (2)</option>" in page
    assert "Cannot attend Mass or prayer services" in page
    assert "Cannot contribute financially" in page
    main = page.split("<h1")[1]
    assert "Cannot participate" not in main and "Member DUID" not in main
    assert 'value="cannot_attend"' in main and "Export this list" in main


def test_staff_decide_it_on_the_page_and_the_familys_tab(answered, google):
    """Staff without the Family pledges designation count the one answer they
    may open, accept it, and see it on the Family's Additional tab."""
    harness, submission = answered
    browser, *_ = leader(harness, google, roles=("staff",))
    assert badge(get(browser, URL)) == 1
    duid = FamilyCampaign.objects.get(pk=submission.family_id).family_duid
    tab = reverse("admin:timeline", args=[submission.family_id]) + "?tab=other"
    drawn = get(browser, tab).split('id="hub-other-content"')[1]
    assert "Cannot attend Mass or prayer services" in drawn
    assert 'data-row-action="accept"' in drawn
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(
            browser,
            URL,
            {
                "decide": "accept",
                "item": f"f{duid}",
                "version": "0",
                "request_key": str(uuid4()),
                "note": "",
            },
        )
    assert response.status_code == 200
    assert (
        f"The answer of Family DUID {duid} accepted. Now at To handle.".encode() in body
    )
    assert b">To handle (1)</option>" in body


def test_the_files_hold_one_table(answered, google):
    """CSV and XLSX hold the Families' table and no Members' one."""
    browser, _ = signed_in()
    export = reverse("admin:limitations_export")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        _, body = search(browser, export, {"format": "csv", "timezone": "UTC"})
        _, book = search(browser, export, {"format": "xlsx", "timezone": "UTC"})
        response, _ = search(browser, export, {"format": "pdf", "timezone": "UTC"})
    assert response.status_code == 200
    table = list(csv.reader(io.StringIO(body.decode("utf-8-sig"))))
    limitation = table[0].index("Limitation")
    assert table[0][0] == "Family" and [row[limitation] for row in table[1:]] == [
        "Cannot attend Mass or prayer services",
        "Cannot contribute financially",
    ]
    assert load_workbook(io.BytesIO(book)).sheetnames == [
        "Families",
        "Report information",
    ]


def test_review_one_at_a_time_has_both_answers(answered, google):
    """The Limitations run holds both; the Pledges run leaves its one out. The
    start page's Show has no choice about Ministries, as the list's."""
    _, submission = answered
    duid = FamilyCampaign.objects.get(pk=submission.family_id).family_duid
    browser, _ = signed_in()
    page = get(browser, START)
    assert "Families that cannot attend Mass" in page
    assert "Cannot participate in Ministries" not in page
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, _ = start_run(browser, stream="limitations")
        assert response.status_code == 303
        run = ReviewRun.objects.get(pk=location(response)[1]["run"])
        assert [sorted(subject["items"]) for subject in run.subjects] == [
            [f"f{duid}", f"pledge-{submission.pk}"]
        ]
        response, body = start_run(browser, stream="pledges")
    assert response.status_code == 200
    assert b"Nothing matches these filters." in body


def test_finish_the_campaign_counts_it(answered, google):
    """Each count is its linked page's: the pledge is on both pages."""
    harness, _ = answered
    close_campaign(harness.campaign, uuid4())
    browser, _ = signed_in()
    found = rows(view(browser))
    assert checked_counts(browser, found) == 3
    assert dict(found["review"].links.values())["Limitations: To review"] == 2


def test_a_member_who_answered_before_ministries_were_turned_off(
    response_service, google
):
    """A draft's Testing answers outlast the change: the Member's is neither
    listed nor counted once the campaign doesn't ask, and the Family's is."""
    harness = response_service
    form = start(harness)
    answers = answers_for(form)
    answers["cannot_attend"] = True
    answers["service"] = {
        "members": {"3": {"cannot_serve": True, "talents": {}}},
        "proposed_members": {},
    }
    answers["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
    with web_login():
        respond(harness, form, answers)
    browser, _ = signed_in()
    page = get(browser, URL)
    assert badge(page) == 2 and ">To review (2)</option>" in page
    turn_off_ministries(harness)
    page = get(browser, URL)
    assert badge(page) == 1 and ">To review (1)</option>" in page
    assert "Cannot attend Mass or prayer services" in page
    assert "Cannot participate" not in page.split("<h1")[1]
