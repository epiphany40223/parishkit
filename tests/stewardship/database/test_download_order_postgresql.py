"""Each worklist's file lists its rows in the order of its page (#4033).

Census changes, Limitations and Pledges, read by the restricted web login: the
file must equal the page's pages read one after the other, with the default
sort and with one the reader chose. Two of the four Families have the same
name, their names sort another way than their DUIDs, and one of them has a
change that the parish added. Each download posts what the page's own form
holds, so the form is tested too. The files that people call from also have
each Family's own phones and emails (#4386).
"""

import csv
import html
import io
import re
from dataclasses import asdict
from datetime import UTC, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import connection, transaction
from django.urls import reverse
from openpyxl import load_workbook

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.models import Campaign, CampaignConfiguration
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports import (
    census_changes,
    ministry_followup_exports,
    pledge_review_views,
)
from parishkit.stewardship.reports.export_models import ExportRequest
from parishkit.stewardship.reports.export_tasks import load_document
from parishkit.stewardship.reports.information import InformationQuery
from parishkit.stewardship.reports.limitations import (
    ANSWERS,
    FAMILY_HEADINGS,
    MEMBER_HEADINGS,
)
from parishkit.stewardship.responses.models import CensusAddition
from parishkit.stewardship.web.review_worklist import LATE

from ..spreadsheet_rows import assert_same_rows
from ..test_financial_answers import CHECK, OPTIONS
from .auth_builders import signed_in, unguarded
from .campaign_builders import campaign_clock, close_campaign
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    respond,
    response_source,
)
from .role_grants import web_login
from .task_logins import task_login
from .test_census_additions_postgresql import add
from .test_financial_report_postgresql import family_session
from .test_financial_source_postgresql import financial_source
from .test_information_followup_postgresql import search
from .test_open_form_postgresql import open_form, redeem
from .test_pledge_review_postgresql import admin

pytestmark = pytest.mark.django_db(transaction=True)

# Each Family's DUID with its only Member's: by name Ádams, Example, Same, Same.
MEMBERS = {1: 3, 2: 21, 5: 51, 6: 61}
NAMES = {2: "Same", 5: "Ádams", 6: "Same"}
BY_NAME = [5, 1, 2, 6]
# What each Member changes: enough rows, with the added one, for two pages.
CHANGED = (
    "prefix",
    "first_name",
    "middle_name",
    "suffix",
    "nickname",
    "maiden_name",
    "language",
)


@pytest.fixture
def browser(response_service, google):
    """An Administrator's browser on a campaign that four Families answered."""
    harness = response_service
    # Copies of the fixture's own household, which the form accepts as it is.
    sample = response_source()
    people = {
        MEMBERS[duid]: sample.members[3]
        | {
            "memberDUID": MEMBERS[duid],
            "familyDUID": duid,
            "firstName": "Ann",
            "lastName": name,
            "emailAddress": f"m{duid}@example.org",
        }
        for duid, name in NAMES.items()
    }
    financial_source(
        harness,
        modules=["census", "ministry", "financial"],
        selected=(4,),
        options=map(asdict, OPTIONS),
        extra_families={
            duid: sample.families[1]
            | {
                "familyDUID": duid,
                "familyID": 10 + duid,
                "lastName": name,
                "eMailAddress": f"f{duid}@example.org",
            }
            for duid, name in NAMES.items()
        },
        extra_members=people,
    )
    harness = activate_response_service(harness)
    with web_login():
        for duid in (6, 1, 5, 2):
            family = family_session(harness, duid)
            form = load_form(family)
            answers = answers_for(form)
            member = str(MEMBERS[duid])
            for field in CHANGED:
                answers["members"][member][field] = f"New {field} {duid}"
            answers["cannot_attend"] = True
            answers["additional_information"] = f"Request {duid}"
            answers["service"] = {
                "members": {member: {"cannot_serve": True}},
                "proposed_members": {},
            }
            answers["ministries"]["members"][member] = {
                "join": [],
                "leave": [4] if duid == 1 else [],
            }
            # The two Families of one name have a third answer in Limitations.
            answers["financial"] = (
                dict(annual_pledge="", frequency="", shares={}, cannot_give=True)
                if NAMES.get(duid) == "Same"
                else dict(annual_pledge="120", frequency="monthly", shares={CHECK: ""})
            )
            respond(family, form, answers)
    client, login = signed_in()
    assert login.status_code == 302
    add(
        harness,
        admin(),
        harness.campaign.pk,
        {
            "value_field": ["marital_status"],
            "value_family": ["2"],
            "value_member": [str(MEMBERS[2])],
            "value_marital_status": ["Widowed"],
            "value_in_place_of": [""],
        },
    )
    return client


def page_rows(browser, route, sort):
    """Every page's rows as plain text, one page after the other, with the
    fields that the page's download form posts."""
    rows, number, pages = [], 1, 1
    while number <= pages:
        view = {"stage": "all", "size": "25", "page": str(number)} | sort
        response, body = search(browser, reverse(route), view)
        assert response.status_code == 200
        page = body.decode()
        table = re.search(r"<tbody[^>]*>(.*?)</tbody>", page, re.S).group(1)
        for row in re.findall(r"<tr.*?</tr>", table, re.S):
            text = html.unescape(re.sub(r"<[^>]+>", " ", row))
            rows.append(" ".join(text.split()))
        pages = 2 if len(rows) == 25 else pages
        number += 1
    form = re.search(r'<form id="table-export".*?</form>', page, re.S).group()
    fields = dict(
        re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form)
    )
    fields.pop("csrfmiddlewaretoken", None)
    return rows, fields | {"timezone": "UTC"}


def file_rows(browser, route, fields):
    """The CSV's rows under each heading row, which the XLSX has too."""
    response, body = search(browser, reverse(route), fields | {"format": "csv"})
    assert response.status_code == 200
    tables = [[]]
    for line in csv.reader(io.StringIO(body.decode("utf-8-sig"))):
        tables[-1].append(line) if line else tables.append([])
    response, body = search(browser, reverse(route), fields | {"format": "xlsx"})
    assert response.status_code == 200
    sheets = load_workbook(io.BytesIO(body)).worksheets
    for table, sheet in zip(tables, sheets, strict=False):
        assert_same_rows(sheet, table, UTC)
    return [table[1:] for table in tables]


def family_of(row):
    """The Family DUID of a page's row."""
    return re.search(r"Family DUID (\d+)", row).group(1)


def assert_contact(headings, line):
    """A file's row has its own Family's contact: the record's, then the head's."""
    duid, phones, emails = (
        line[headings.index(name)] for name in ("Family DUID", "Phones", "Emails")
    )
    record, head = ("family", "valid") if duid == "1" else (f"f{duid}", f"m{duid}")
    assert "+1 (202) 555-0123" in phones, line
    assert emails.startswith(f"Family record: {record}@example.org\n"), line
    assert emails.endswith(f": {head}@example.org"), line


def old_tab(fields):
    """What a page drawn before #4033 posts: no sort."""
    return {name: value for name, value in fields.items() if name != "sort"}


def test_census_changes(browser):
    """Over two pages, the change the parish added among its Family's own."""
    at = census_changes.HEADINGS.index
    duid, what, answer, edited = map(
        at, ("Family DUID", "What changed", "Family's answer", "Reviewer's value")
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for sort in ({}, {"sort": "-family"}, {"sort": "what"}, {"sort": "-submitted"}):
            shown, fields = page_rows(browser, "admin:census_changes", sort)
            (table,) = file_rows(browser, "admin:census_changes_export", fields)
            assert len(shown) == len(table) == len(MEMBERS) * len(CHANGED) + 1
            for row, line in zip(shown, table, strict=True):
                assert family_of(row) == line[duid], sort
                # What changed, then the parish's value or the Family's.
                assert line[what] in row, sort
                assert (line[edited] or line[answer]) in row, sort
        (old,) = file_rows(browser, "admin:census_changes_export", old_tab(fields))
        response, _ = search(
            browser, reverse("admin:census_changes_export"), fields | {"sort": "id"}
        )
        assert response.status_code == 400
    assert [int(line[duid]) for line in old] == [
        family for family in BY_NAME for _ in range(len(CHANGED) + (family == 2))
    ]
    assert [line[duid] for line in old if line[edited] == "Widowed"] == ["2"]


def test_limitations(browser):
    """Each of the file's two tables lists its rows as the page's one table
    does, a Family's two answers together."""
    of_member = MEMBER_HEADINGS.index("Family DUID")
    duid, limitation = map(FAMILY_HEADINGS.index, ("Family DUID", "Limitation"))
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for sort in ({}, {"sort": "-family"}, {"sort": "-member_duid"}):
            shown, fields = page_rows(browser, "admin:limitations_report", sort)
            members, families = file_rows(browser, "admin:limitations_export", fields)
            # A Member's answer has words of its own; each row names its Family.
            given = [row for row in shown if ANSWERS["member"] in row]
            others = [row for row in shown if ANSWERS["member"] not in row]
            assert [family_of(row) for row in given] == [
                line[of_member] for line in members
            ]
            assert len(given) == len(MEMBERS) and len(others) == len(MEMBERS) + 2
            for row, line in zip(others, families, strict=True):
                assert family_of(row) == line[duid] and line[limitation] in row, sort
                assert_contact(FAMILY_HEADINGS, line)
            for line in members:
                assert_contact(MEMBER_HEADINGS, line)
        _, old = file_rows(browser, "admin:limitations_export", old_tab(fields))
    assert [int(line[duid]) for line in old] == [5, 1, 2, 2, 6, 6]


def test_late_answers(browser):
    """Each file says Late of the answers that its page marks Late, and of no
    other (#4329): two Families', which Staff enter once more after the close.
    ``file_rows`` checks that the XLSX's Submitted cells stay dates. A change
    that the parish added after the close is no answer: neither marks it
    (#4343). Additional information's file is made by the worker's own login,
    twice alike."""
    campaign = Campaign.objects.select_related("active_configuration").get()
    late = f"{LATE}."
    lists = (
        ("admin:census_changes", census_changes.HEADINGS),
        ("admin:limitations_report", None),
        ("admin:pledges_to_enter", pledge_review_views.HEADINGS),
        ("admin:ministry_report", ministry_followup_exports.HEADINGS),
    )

    def stages(route, headings, shown, tables):
        """Each page row's and each file row's Late, for one list."""
        if headings is None:
            given = [row for row in shown if ANSWERS["member"] in row]
            others = [row for row in shown if ANSWERS["member"] not in row]
            members, families = tables
            pairs = [
                (given, members, MEMBER_HEADINGS),
                (others, families, FAMILY_HEADINGS),
            ]
        else:
            pairs = [(shown, tables[0], headings)]
        found = []
        for rows, table, columns in pairs:
            at = columns.index("Stage")
            for row, line in zip(rows, table, strict=True):
                assert (str(LATE) in row) == line[at].endswith(late), (route, line)
                found.append(line[at].endswith(late))
        return found

    def read():
        """What each list's page and file say now."""
        found = {}
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            for route, headings in lists:
                export = {
                    "admin:limitations_report": "admin:limitations_export",
                    "admin:ministry_report": "admin:ministry_followup_export",
                }
                shown, fields = page_rows(browser, route, {})
                tables = file_rows(
                    browser, export.get(route, f"{route}_export"), fields
                )
                found[route] = stages(route, headings, shown, tables)
        return found

    assert not any(any(marks) for marks in read().values())
    close_campaign(campaign, uuid4())
    ends_at = campaign.active_configuration.ends_at
    # SQL dates an addition by the real clock, which the test's doesn't move.
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(
            f"UPDATE {CensusAddition._meta.db_table} SET created_at=%s",
            [ends_at + timedelta(days=1)],
        )
        assert cursor.rowcount == 1
    with campaign_clock(ends_at + timedelta(days=3)):
        family = FamilyCampaign.objects.get(campaign=campaign, family_duid=5)
        _, secret = open_form(browser, family.pk)
        assert redeem(browser, secret).status_code == 302
        staff = SimpleNamespace(client=browser)
        with web_login():
            form = load_form(staff)
            answers = answers_for(form)
            answers["members"][str(MEMBERS[5])]["first_name"] = "Later"
            answers["additional_information"] = "Later request"
            # ``answers_for`` leaves these two of the form's answers out.
            answers["cannot_attend"] = True
            answers["service"] = {
                "members": {str(MEMBERS[5]): {"cannot_serve": True}},
                "proposed_members": {},
            }
            respond(staff, form, answers)
        # That Member can't join a Ministry: another Family's asks to.
        family = FamilyCampaign.objects.get(campaign=campaign, family_duid=6)
        _, secret = open_form(browser, family.pk)
        assert redeem(browser, secret).status_code == 302
        with web_login():
            form = load_form(staff)
            answers = answers_for(form)
            answers["cannot_attend"] = True
            answers["ministries"]["members"][str(MEMBERS[6])] = {
                "join": [4],
                "leave": [],
            }
            respond(staff, form, answers)
        for route, marks in read().items():
            assert any(marks) and not all(marks), route
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            shown, _ = page_rows(browser, "admin:census_changes", {})
        # ``read`` found the file to say the same as this row.
        (added,) = [row for row in shown if "Widowed" in row]
        assert str(LATE) not in added

        fields = InformationQuery().form_values() | {
            "format": "xlsx",
            "browser_timezone": "UTC",
            "request_key": str(uuid4()),
        }
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            response, _ = search(browser, reverse("admin:information_export"), fields)
            assert response.status_code == 302, response.content
        request = ExportRequest.objects.get(report="additional_information")
        # The end is the request's own configuration's.
        assert CampaignConfiguration.objects.filter(
            configuration_id=request.configuration_id, ends_at=ends_at
        ).exists()
        with (
            task_login(ServiceRole.WORKER, exact=True, reconnect=True),
            transaction.atomic(),
        ):
            document = load_document(request)
            assert load_document(request).rows == document.rows
    duid, stage = map(document.headings.index, ("Family DUID", "Stage"))
    assert {row[duid]: row[stage] for row in document.rows} == {
        str(family): f"To review. {late}" if family == 5 else "To review"
        for family in BY_NAME
    }
    # Read by the worker's own login, from the data that the capture was of.
    for row in document.rows:
        assert_contact(document.headings, row)
    assert "Phones and emails as of" not in dict(document.metadata)


def test_the_commitment_period(browser):
    """Both files that people type from name it, as the configuration has it
    (#4334); the CSV is the table alone."""
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for route in (
            "admin:ministry_followup_export",
            "admin:pledges_to_enter_export",
        ):
            files = {}
            for fmt in ("csv", "xlsx", "pdf"):
                fields = {"stage": "all", "format": fmt, "timezone": "UTC"}
                response, files[fmt] = search(browser, reverse(route), fields)
                assert response.status_code == 200, (route, fmt)
            book = load_workbook(io.BytesIO(files["xlsx"]))
            details = book["Report information"].iter_rows(values_only=True)
            assert dict(details)["Commitment period"] == (
                "January 1, 2055 – December 31, 2055"
            )
            assert "Commitment period" not in files["csv"].decode()


def test_pledges(browser):
    """The Families of one name by DUID, whichever way the name sorts."""
    duid = pledge_review_views.HEADINGS.index("Family DUID")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for sort in ({}, {"sort": "-family"}, {"sort": "-duid"}):
            shown, fields = page_rows(browser, "admin:pledges_to_enter", sort)
            (table,) = file_rows(browser, "admin:pledges_to_enter_export", fields)
            assert len(shown) == len(MEMBERS)
            assert [family_of(row) for row in shown] == [line[duid] for line in table]
        (old,) = file_rows(browser, "admin:pledges_to_enter_export", old_tab(fields))
    assert [int(line[duid]) for line in old] == BY_NAME
