"""The memberships that end and aren't on Memberships to renew, on real data (#4462).

Families 1 (Member 3) and 4 (Member 5) are in the campaign, which asks about
Choir (4) and Food pantry (9) but not about Garden (12), and whose commitment
period is 2055. After every step the list and the file together must be exactly
the memberships of the current ParishSoft data that end before its last day, and
the page, the file and Finish the campaign must give one number.
"""

import csv
import io
import json
import re
from datetime import UTC, datetime
from html import unescape
from time import monotonic

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from parishkit.stewardship.accounts import family_maintenance
from parishkit.stewardship.accounts.finish_campaign import read_renewals
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.source.models import SourceCurrent
from parishkit.stewardship.source.version_models import SnapshotRoster
from parishkit.stewardship.web.pdf_deadline import TOO_LONG
from parishkit.stewardship.workflows.models import MinistryRequest

from . import response_builders
from .household_reports import MOVED, Household, moved
from .plan_work import analyze_all
from .response_builders import activate_response_service, configure, ministry_source
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_export_views_postgresql import restricted_download_pool
from .test_information_followup_postgresql import search
from .test_ministry_reports_postgresql import actor
from .test_ministry_review_postgresql import decide
from .test_refresh_checks_postgresql import checks
from .test_renewals_postgresql import (
    CSV,
    EXPORT,
    ROUTE,
    Reviewed,
    commitment_period,
    keep,
    refresh,
    staff_browser,
)
from .test_report_workspace_postgresql import read as get

pytestmark = pytest.mark.django_db(transaction=True)

EARLY, COVERED = "2055-06-30", "2055-12-31"
WHY = "Why it isn't on the list"
NOT_ANSWERED = "The Family hasn't answered about Ministries"
NOT_ASKED = "The campaign doesn't ask about this Ministry"
NOT_SHOWN = "It wasn't on the form that the Family answered"
LEAVING = "The Member is leaving the Ministry"
OUTSIDE = "The Member isn't active, or the Family isn't in the campaign"
REPORTED = "The Family reported the Member as moved or deceased"


@pytest.fixture
def two_families(monkeypatch):
    """Every load has Family 4 with Member 5 too."""
    original = response_builders.response_source

    def source():
        """The response corpus plus a copy of Family 1's household."""
        data = original()
        data.families[4] = data.families[1] | {
            "familyDUID": 4,
            "familyID": 14,
            "lastName": "Second",
            "eMailAddress": "second@example.org",
        }
        data.members[5] = data.members[3] | {
            "memberDUID": 5,
            "familyDUID": 4,
            "lastName": "Second",
            "emailAddress": "second@example.org",
        }
        return data

    monkeypatch.setattr(response_builders, "response_source", source)


def member_of(member, end):
    """One membership as ParishSoft sends it."""
    return {
        "memberId": member,
        "ministryRoleId": 2,
        "ministryRoleName": "Chairperson",
        "startDate": "2026-01-01",
        "endDate": end,
    }


def load(harness, ends, **member):
    """Promote a snapshot with these memberships, by (Member, Ministry), and
    ``member``'s changes to Member 5's record."""
    data = ministry_source()
    data.ministry_types[12] = {"id": 12, "name": "Garden"}
    for ministry in (4, 9, 12):
        data.ministry_type_memberships[ministry] = {
            "membership": [
                member_of(who, end)
                for (who, where), end in ends.items()
                if where == ministry
            ]
        }
    data.members[5].update(member)
    snapshot, claim = prepare(data)
    return promote(snapshot, claim, harness.campaign, harness.rings)


def lines(browser, values):
    """The rows of one of the page's CSV files."""
    response, body = search(browser, EXPORT, values)
    assert response.status_code == 200, body
    return list(csv.DictReader(io.StringIO(body.decode("utf-8-sig"))))


class Lists:
    """The page's two files, checked against ParishSoft's whole data."""

    def __init__(self, harness, browser, settings):
        self.harness, self.browser, self.settings = harness, browser, settings

    def why(self):
        """Why each membership of the file has no row, by (Member, Ministry name)."""
        self.settings.STEWARDSHIP_DOWNLOAD_POOL = None
        with restricted_download_pool(self.settings):
            listed = lines(self.browser, CSV | {"status": "all"})
            others = lines(self.browser, CSV | {"list": "unlisted"})
        keys = [(int(row["Member DUID"]), row["Ministry"]) for row in listed]
        found = {(int(row["Member DUID"]), row["Ministry"]): row for row in others}
        assert len(found) == len(others) and not set(keys) & set(found)
        # Read apart from the code under test: the roster rows, by their dates.
        names = {"4": "Choir", "9": "Food pantry", "12": "Garden"}
        roster = [
            json.loads(canonical)
            for canonical in SnapshotRoster.objects.filter(
                snapshot_id=SourceCurrent.objects.get().snapshot_id
            ).values_list("payload__canonical", flat=True)
        ]
        ending = {
            (int(row["member_key"]), names[row["ministry_key"]])
            for row in roster
            if row["endDate"] and row["endDate"] < COVERED
        }
        assert (set(keys) & ending) | set(found) == ending
        self.counted(len(found))
        return {key: row[WHY] for key, row in found.items()}

    def counted(self, count):
        """The page and Finish the campaign give the file's number."""
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            response, body = get(self.browser, ROUTE)
            finish = read_renewals(self.harness.campaign, datetime.now(UTC))
        assert response.status_code == 200
        line = re.search(
            r'<p id="renewals-others"[^>]*>(.*?)</p>', body.decode(), re.S
        )[1]
        words = "Memberships not on this list that end before December 31, 2055:"
        assert f"{words} <strong>{count}</strong>" in unescape(line)
        assert ("#other-memberships" in line) == bool(count)
        assert finish["others"]["count"] == count
        assert finish["others"]["before"].isoformat() == COVERED


@pytest.fixture
def lists(two_families, response_service, google, settings):
    """The live campaign before any answer, with a membership of each kind."""
    ends = {
        (3, 4): EARLY,
        (3, 12): EARLY,
        (5, 4): EARLY,
        # Neither of these ends too early.
        (5, 9): COVERED,
        (5, 12): None,
    }
    harness = response_service
    harness.snapshot = load(harness, ends)
    configure(harness)
    commitment_period(harness)
    harness = activate_response_service(harness)
    made = Lists(harness, staff_browser(harness, google), settings)
    made.ends = ends
    return made


def test_the_list_and_the_file_are_all_that_ends(lists):
    """As a Family answers, a refresh adds a membership, the Family answers
    again and asks to leave, and a Member becomes inactive: each membership
    changes sides, and none is in both or in neither."""
    harness, ends = lists.harness, lists.ends
    waiting = {(3, "Garden"): NOT_ASKED, (5, "Choir"): NOT_ANSWERED}
    assert lists.why() == waiting | {(3, "Choir"): NOT_ANSWERED}
    keep(harness)
    assert lists.why() == waiting
    # Staff enter another membership after the answer.
    ends |= {(3, 9): EARLY}
    load(harness, ends)
    assert lists.why() == waiting | {(3, "Food pantry"): NOT_SHOWN}
    keep(harness)
    assert lists.why() == waiting
    # Asked to leave it waits on the list; accepted, it is in the file.
    keep(harness, leave=[9])
    assert lists.why() == waiting
    staff = actor(harness, {"staff"}, ())
    decide(harness, staff, "accept", MinistryRequest.objects.get(action="leave"))
    assert lists.why() == waiting | {(3, "Food pantry"): LEAVING}
    load(harness, ends, memberStatus="Inactive")
    assert lists.why() == waiting | {
        (3, "Food pantry"): LEAVING,
        (5, "Choir"): OUTSIDE,
    }
    # Every one renewed for the whole period or ended.
    load(harness, {(3, 4): COVERED, (5, 4): COVERED})
    assert lists.why() == {}


def test_the_file_has_the_rows_details_and_its_own_audit(lists):
    """What a row says, that no filter narrows it, and that the event counts the
    file's rows; another value of ``list`` is refused."""
    lists.settings.STEWARDSHIP_DOWNLOAD_POOL = None
    keep(lists.harness)
    with restricted_download_pool(lists.settings):
        rows = lines(lists.browser, CSV | {"list": "unlisted", "ministry": "4"})
        for wrong in ("", "every"):
            response, _ = search(lists.browser, EXPORT, CSV | {"list": wrong})
            assert response.status_code == 400, wrong
        for kind, mark in (("xlsx", b"PK"), ("pdf", b"%PDF")):
            values = CSV | {"list": "unlisted", "format": kind}
            response, body = search(lists.browser, EXPORT, values)
            assert response.status_code == 200 and body.startswith(mark)
            assert "memberships-not-listed" in response["Content-Disposition"]
    first, second = rows
    assert first["Family"].startswith("Example") and first["Member DUID"] == "3"
    assert (first["Ministry"], first["Role"]) == ("Garden", "Chairperson")
    assert first["Start date in ParishSoft"] == "2026-01-01"
    assert first["End date in ParishSoft"] == EARLY
    assert second["Family DUID"] == "4" and second["Member"].startswith("Second")
    events = AuditEvent.objects.filter(event_type="memberships_to_renew_exported")
    contexts = [event.auditcontext.context for event in events]
    assert [context["count"] for context in contexts if "count" in context] == [2] * 3


def reasons(browser, settings):
    """Each row of the file: its Family DUID and Ministry, and why."""
    settings.STEWARDSHIP_DOWNLOAD_POOL = None
    with restricted_download_pool(settings):
        rows = lines(browser, CSV | {"list": "unlisted"})
    return {(row["Family DUID"], row["Ministry"]): row[WHY] for row in rows}


def test_a_member_who_asked_to_join_again_is_not_leaving(
    response_service, google, settings
):
    """The leave was Confirmed, then the Family joined again and Staff entered
    that with an early end date: the Family's newest wish is to be in."""
    home = Reviewed(response_service, google, commitment=True, leave=[4])
    home.leave_and_confirm(lapsed=True)
    keep(home.harness, join=[4])
    join = MinistryRequest.objects.get(action="join")
    for action in ("accept", "entered_by_hand"):
        join.refresh_from_db()
        decide(home.harness, home.staff, action, join)
    refresh(home.harness, EARLY)
    assert home.listed() == {}
    assert reasons(home.browser, settings) == {("1", "Choir"): NOT_SHOWN}


def test_a_report_speaks_only_for_the_family_that_made_it(
    two_families, response_service, google, settings
):
    """Staff accept that the Member moved. While ParishSoft has them in Family 1
    that is the reason; in Family 4, which hasn't answered, it no longer is."""
    home = Household(response_service, choir="2027-01-31").begin()
    page = Reviewed.over(home.harness, google)
    home.answer(moved)
    home.enter(MOVED)
    assert reasons(page.browser, settings) == {("1", "Choir"): REPORTED}
    home.refresh(values={"familyDUID": 4})
    assert reasons(page.browser, settings) == {("4", "Choir"): NOT_ANSWERED}


def test_a_leave_the_parish_added_for_a_membership_no_form_showed(
    response_service, google, settings
):
    """It is the reason while it holds: accepted, entered, and Confirmed by an
    end date before the period. Back in ParishSoft for the period, nobody knows
    that the Member leaves."""
    home = Reviewed(response_service, google, commitment=True)
    row = ("1", "Food pantry")
    refresh(home.harness, EARLY, pantry=True)
    assert reasons(home.browser, settings) == {row: NOT_SHOWN}
    home.add_leave(9)
    assert reasons(home.browser, settings) == {row: LEAVING}
    home.decide("entered_by_hand", 9)
    refresh(home.harness, "2054-12-31", pantry=True)
    assert checks(request=home.leave(9)) == ["confirmed"]
    assert reasons(home.browser, settings) == {row: LEAVING}
    refresh(home.harness, EARLY, pantry=True)
    assert reasons(home.browser, settings) == {row: NOT_SHOWN}


# As many Families and memberships as a large parish has.
FAMILIES, MEMBERSHIPS = 900, 3000
SECONDS = 10


def fill(data):
    """Add the Families, two Members in each, and memberships that all end."""
    for index in range(FAMILIES):
        family = 10_000 + index
        data.families[family] = data.families[2] | {
            "familyDUID": family,
            "lastName": f"Many {index:04d}",
        }
        for place in (0, 1):
            member = 20_000 + 2 * index + place
            data.members[member] = {
                "memberDUID": member,
                "familyDUID": family,
                "firstName": "Member",
                "lastName": f"Many {index:04d}",
                "memberStatus": "Active",
            }
    pairs = [
        (member, ministry)
        for ministry in (4, 9)
        for member in range(20_000, 20_000 + 2 * FAMILIES)
    ][:MEMBERSHIPS]
    for member, ministry in pairs:
        data.ministry_type_memberships[ministry]["membership"].append(
            member_of(member, EARLY)
        )
    return data


def test_a_large_parish_costs_no_more_statements(lists, monkeypatch):
    """The page runs as many statements for 3,000 memberships as for two, and it
    and the CSV answer in good time. Drawing the PDF takes about as
    long as the list's own, tens of seconds, and is held to the site's own deadline
    (``web/pdf_deadline.py``), not to this one."""
    # Cached for seconds per process: its expiry would add an unrelated read.
    monkeypatch.setattr(family_maintenance, "CACHE_SECONDS", 3600)
    keep(lists.harness)
    lists.settings.STEWARDSHIP_DOWNLOAD_POOL = None

    def page():
        """The statements of one view of the page, and its line."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            CaptureQueriesContext(connection) as queries,
        ):
            response, body = get(lists.browser, ROUTE)
        assert response.status_code == 200
        return len(queries), body

    page()  # Fill per-process caches first.
    before, body = page()
    assert b"December 31, 2055: <strong>2</strong>" in body
    data = ministry_source()
    data.ministry_types[12] = {"id": 12, "name": "Garden"}
    data.ministry_type_memberships[12] = {"membership": []}
    data.ministry_type_memberships[4]["membership"][0]["endDate"] = EARLY
    snapshot, claim = prepare(fill(data))
    promote(snapshot, claim, lists.harness.campaign, lists.harness.rings)
    analyze_all()
    started = monotonic()
    after, body = page()
    assert f"December 31, 2055: <strong>{MEMBERSHIPS:,}</strong>".encode() in body
    assert after == before
    with restricted_download_pool(lists.settings):
        rows = lines(lists.browser, CSV | {"list": "unlisted"})
        # Far above what these take, and below what a statement a row would.
        assert monotonic() - started < SECONDS
        response, body = search(
            lists.browser, EXPORT, CSV | {"list": "unlisted", "format": "pdf"}
        )
    assert len(rows) == MEMBERSHIPS
    # A slow machine can't draw so many pages in time, and the site says so (#4490).
    if response.status_code == 400:
        assert str(TOO_LONG).encode() in body
    else:
        assert response.status_code == 200 and body.startswith(b"%PDF")
