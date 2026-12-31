"""Memberships to renew under the real web login (#3361).

Member 3 is in Choir (Ministry 4) with an end date. The Family keeps it
(Continue stores nothing), so the page lists it To renew; a refresh with a
later end date moves it to Renewed, and a later answer, checked against the
renewed data, does not undo that: the end date to beat is the first
answer's. A leave goes by what holds after review (#4029): decided, it has no
row; Ignored or moved elsewhere, it is To renew. A membership ParishSoft no
longer sends stays To renew. In Testing mode the page reads
the rehearsal's answers alone, and once the rehearsal ends the live ones. A
Ministry leader is refused the page and its download. The downloads read on
the restricted web login, and the audit names the count and the snapshot,
never a name.
"""

import csv
import io
import re
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from html import unescape
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from openpyxl import load_workbook

from parishkit.stewardship.accounts import family_maintenance
from parishkit.stewardship.accounts.finish_campaign import read_renewals
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.models import FamilyCampaign
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.ministry_followup_exports import export_body
from parishkit.stewardship.reports.ministry_worklist import WorklistQuery
from parishkit.stewardship.responses import submission
from parishkit.stewardship.source.data_age import last_full_started_at
from parishkit.stewardship.source.models import SourceCurrent
from parishkit.stewardship.source.snapshot_names import current_data_time
from parishkit.stewardship.web.dates import parish_zone
from parishkit.stewardship.workflows.models import MinistryRequest

from ..campaign_factory import financial
from ..policy_factory import address
from .auth_builders import signed_in
from .campaign_builders import change
from .household_reports import DECEASED, MOVED, Household, died, moved
from .leader_builders import grant_role, with_leaders
from .response_builders import (
    activate_response_service,
    answers_for,
    configure,
    load_form,
    login,
    ministry_source,
    respond,
)
from .role_grants import web_login
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_export_views_postgresql import restricted_download_pool
from .test_hub_actions_postgresql import tab
from .test_information_followup_postgresql import search
from .test_ministry_reports_postgresql import LEADERS, actor
from .test_ministry_review_postgresql import decide, drawn_at
from .test_refresh_checks_postgresql import checks
from .test_report_workspace_postgresql import read as get

pytestmark = pytest.mark.django_db(transaction=True)

ROUTE = "/admin/reports/memberships-to-renew/"
EXPORT = ROUTE + "exports/"
CSV = {"status": "to_renew", "ministry": "", "format": "csv", "timezone": "UTC"}


def refresh(
    harness,
    end,
    *,
    lapsed=False,
    pantry=False,
    as_of=None,
    leaders=None,
    also=None,
    **member,
):
    """Promote the Ministry fixture with Member 3's Choir end date ``end``.

    With ``pantry`` the Member is in Food pantry (9) too, to the same date.
    ``lapsed`` drops that membership, as ParishSoft does once its end date
    has passed; ``as_of`` is the refresh's own day, which the snapshot then
    records; ``leaders`` are the Ministry leaders it lists (``with_leaders``);
    ``also`` is the end date of a second membership in Food pantry;
    ``member`` changes Member 3's ParishSoft record.
    """
    data = ministry_source()
    data.ministry_type_memberships[4]["membership"][0]["endDate"] = end
    if pantry:
        data.ministry_type_memberships[9] = deepcopy(data.ministry_type_memberships[4])
    if also:
        [first] = data.ministry_type_memberships[9]["membership"]
        second = first | {"startDate": "2026-02-01", "endDate": also}
        data.ministry_type_memberships[9]["membership"].append(second)
    if lapsed:
        data.ministry_type_memberships[4]["membership"] = []
    data.members[3].update(member)
    if leaders:
        data = with_leaders(data, leaders)
    snapshot, claim = prepare(data, as_of=as_of)
    return promote(snapshot, claim, harness.campaign, harness.rings)


def keep(harness, *, join=(), leave=(), unable=False):
    """The Family answers from a fresh sign-in: Member 3 keeps Choir unless
    ``leave``; ``unable`` also checks "Cannot participate", for which the page
    sends every leave. Returns the stored response."""
    client, response = login(harness.code)
    assert response.status_code == 302
    harness = replace(harness, client=client, request=response.wsgi_request)
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["ministries"]["members"]["3"] = {
            "join": list(join),
            "leave": list(leave),
        }
        if unable:
            answers["service"] = {
                "members": {"3": {"cannot_serve": True}},
                "proposed_members": {},
            }
        if financial := answers.get("financial"):
            financial |= {"annual_pledge": "100", "frequency": "annual"}
        return respond(harness, form, answers)


def commitment_period(harness):
    """Give the campaign a commitment period, from 2055-01-01."""
    store, campaign = harness.service.store, str(harness.campaign.pk)
    values = {
        "modules": ["census", "financial", "ministry"],
        "financial": financial(fund_duids=[9], comparison_fund_duids=[9]),
    }
    patch = {"operation": "update", "section": "campaigns", "id": campaign}
    result = change(store, store.active(), uuid4(), [patch | {"values": values}])
    assert result.state == "applied"
    harness.campaign.refresh_from_db()


def answered(harness, *, end="2099-12-31", pantry=False, commitment=False, **choices):
    """The Family's live response: Member 3 keeps Choir, until ``end``, and Food
    pantry with ``pantry``, unless ``choices`` (``keep``) say otherwise. With
    ``commitment`` the campaign has a commitment period, from 2055-01-01."""
    harness.snapshot = refresh(harness, end, pantry=pantry)
    configure(harness)
    if commitment:
        commitment_period(harness)
    harness = activate_response_service(harness)
    submission = keep(harness, **choices)
    return harness, FamilyCampaign.objects.get(pk=submission.family_id).family_duid


def staff_browser(harness, google, email="staff@example.org"):
    """A signed-in Staff member's browser."""
    grant_role(harness.service.store, email, "staff")
    google[0]["email"] = email
    browser, login = signed_in()
    assert login.status_code == 302
    return browser


def rows_of(body):
    """The page's table body, as text."""
    return body.decode().split("<tbody>")[1].split("</tbody>")[0]


def test_a_kept_membership_is_to_renew_then_renewed(response_service, google):
    """Continue lists the membership To renew; a later end date renews it."""
    harness, duid = answered(response_service)
    browser = staff_browser(harness, google)
    response, body = get(browser, ROUTE)
    page = body.decode()
    assert response.status_code == 200 and response["Cache-Control"] == "no-store"
    assert "<h1>Memberships to renew</h1>" in page
    assert ">To renew (1)</option>" in page and ">Renewed (0)</option>" in page
    row = rows_of(body)
    assert f">{duid}<" in row and ">3<" in row and "Choir" in row
    assert "Chairperson" in row and "To renew</span>" in row
    # The Family's name opens its Timeline (#1570).
    assert '<th scope="row"><a href="/admin/reports/families/' in row
    # Staff enter a later end date in ParishSoft; a refresh brings it in.
    refresh(harness, "2100-12-31")
    _, body = get(browser, ROUTE)
    assert b">To renew (0)</option>" in body and b">Renewed (1)</option>" in body
    assert b"Nothing to renew" in body
    _, body = get(browser, ROUTE + "?status=renewed&ministry=4")
    assert "Renewed</span>" in rows_of(body)
    # Closed choices only: anything else is the page's 400.
    for bad in ("?status=lapsed", "?ministry=x", "?search=Smith", "?sort=roles"):
        assert get(browser, ROUTE + bad)[0].status_code == 400, bad
    events = AuditEvent.objects.filter(event_type="memberships_to_renew_viewed")
    contexts = [event.auditcontext.context for event in events]
    snapshot = str(SourceCurrent.objects.get().snapshot_id)
    assert contexts and all("count" in context for context in contexts)
    [chosen] = [context for context in contexts if "ministry_duid" in context]
    assert chosen["ministry_duid"] == 4 and chosen["snapshot_id"] == snapshot
    assert chosen["count"] == 1


def test_a_later_answer_keeps_the_renewal(response_service, google):
    """Answer, renew, answer again: still Renewed, one row, the Member named
    as the latest answer's snapshot has them. The two answers were checked
    against two snapshots, both read. A third answer that asks to leave
    changes nothing until that is decided (#4029)."""
    harness, _duid = answered(response_service)
    browser = staff_browser(harness, google)
    refresh(harness, "2100-12-31", firstName="Renamed")
    keep(harness)
    _, body = get(browser, ROUTE + "?status=all")
    assert b">Renewed (1)</option>" in body and b">Every status (1)</option>" in body
    row = rows_of(body)
    assert "Example, Renamed" in row and "Renewed</span>" in row
    keep(harness, leave=[4])
    _, body = get(browser, ROUTE + "?status=all")
    assert b">Renewed (1)</option>" in body and b">Every status (1)</option>" in body
    leave = MinistryRequest.objects.get(ministry_duid=4, action="leave")
    decide(harness, actor(harness, {"staff"}, ()), "accept", leave)
    _, body = get(browser, ROUTE + "?status=all")
    assert b">Every status (0)</option>" in body


class Reviewed:
    """A Family's answer under review, and what the report then lists."""

    def __init__(self, harness, google, **choices):
        self.harness, _duid = answered(harness, **choices)
        self.staff = actor(self.harness, {"staff"}, ())
        self.browser = staff_browser(self.harness, google)

    @classmethod
    def over(cls, harness, google):
        """The same reading of a harness that has its answers already."""
        self = cls.__new__(cls)
        self.harness = harness
        self.browser = staff_browser(harness, google, "reader@example.org")
        return self

    def leave(self, ministry=4):
        """The request to leave ``ministry`` that nobody withdrew."""
        return MinistryRequest.objects.exclude(
            state__in=["cancelled", "superseded"]
        ).get(ministry_duid=ministry, action="leave")

    def decide(self, action, ministry=4, **fields):
        """One decision of Ministry requests on the leave of ``ministry``."""
        fields = {name: [value] for name, value in fields.items()}
        decide(self.harness, self.staff, action, self.leave(ministry), fields=fields)

    def leave_and_confirm(self, end="2099-12-31", **parishsoft):
        """Accept the leave of Choir, enter it and have a refresh, for which
        ParishSoft holds ``end`` and ``parishsoft``, Confirm it."""
        request = self.leave()
        self.decide("accept")
        self.decide("entered_by_hand")
        refresh(self.harness, end, **parishsoft)
        assert checks(request=request) == ["confirmed"]
        return request

    def add_leave(self, ministry=4):
        """Staff add a leave the Family did not ask for, which starts accepted."""
        fields = {
            "value_member": ["3"],
            "value_ministry": [str(ministry)],
            "value_action": ["leave"],
        }
        decide(self.harness, self.staff, "add", fields=fields)

    def listed(self, member="3"):
        """Each Ministry's Status listed for ``member``, the only one with rows.
        Finish the campaign's counts are the page's own."""
        _, body = get(self.browser, ROUTE + "?status=all")
        found = {}
        for row in re.findall(r"<tr>.*?</tr>", rows_of(body), re.S):
            if status := re.search(r"</svg>([^<]+)</span>", row):
                assert f">{member}</td>" in row
                name = "Choir" if "<td>Choir</td>" in row else "Food pantry"
                assert f"<td>{name}</td>" in row and name not in found
                found[name] = status[1]
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            finish = read_renewals(self.harness.campaign, datetime.now(UTC))
        counted, words = finish["count"], list(found.values())
        assert counted == words.count("To renew")
        assert finish["undecided"] == words.count("Leave to review")
        assert f">To renew ({counted})</option>".encode() in body
        return found


def test_a_leave_goes_by_its_decision(response_service, google, settings):
    """Still to review it says so; Ignored, the membership is to renew, on the
    page and in the download; accepted or entered, it has no row; undone, it
    waits again (#4029)."""
    settings.STEWARDSHIP_DOWNLOAD_POOL = None
    home = Reviewed(response_service, google, pantry=True, leave=[4])
    waits = {"Choir": "Leave to review", "Food pantry": "To renew"}
    assert home.listed() == waits
    home.decide("ignore")
    assert home.listed() == {"Choir": "To renew", "Food pantry": "To renew"}
    with restricted_download_pool(settings):
        _, body = search(home.browser, EXPORT, CSV)
    assert b",3,Choir,To renew," in body
    home.decide("back_to_review")
    assert home.listed() == waits
    home.decide("accept")
    assert home.listed() == {"Food pantry": "To renew"}
    home.decide("entered_by_hand")
    assert home.listed() == {"Food pantry": "To renew"}


def test_a_leave_edited_into_another_ministry(response_service, google):
    """The Ministry first named is kept and the one it was moved to is not, also
    once the Family sends the reviewed form as drawn."""
    home = Reviewed(response_service, google, pantry=True, leave=[4])
    home.decide("edit", value="9")
    assert home.listed() == {"Choir": "To renew"}
    keep(home.harness, leave=[9])
    assert home.listed() == {"Choir": "To renew"}


def test_an_edit_taken_back_after_the_family_saw_it(response_service, google):
    """The Family's answer still says that it leaves Food pantry, which it only
    left as Staff had edited it. No request is about it, so somebody must say:
    adding a leave there and ignoring it lists it To renew."""
    home = Reviewed(response_service, google, pantry=True, leave=[4])
    home.decide("edit", value="9")
    keep(home.harness, leave=[9])
    home.decide("back_to_review")
    waits = {"Choir": "Leave to review", "Food pantry": "Leave to review"}
    assert home.listed() == waits
    home.decide("ignore")
    assert home.listed() == {"Choir": "To renew", "Food pantry": "Leave to review"}
    home.add_leave(9)
    assert home.listed() == {"Choir": "To renew"}
    home.decide("back_to_review", 9)
    home.decide("ignore", 9)
    assert home.listed() == {"Choir": "To renew", "Food pantry": "To renew"}


def test_a_leave_with_no_request(response_service, google, monkeypatch):
    """Its Ministry changes were refused (#3307): nobody decided it."""
    monkeypatch.setattr(submission, "change_ministry_requests", lambda *_: None)
    home = Reviewed(response_service, google, leave=[4])
    assert not MinistryRequest.objects.exists()
    assert home.listed() == {"Choir": "Leave to review"}


def test_a_member_who_came_back_after_a_confirmed_leave(response_service, google):
    """Gone from the roster they have no row. Back in it, the Family's word
    decides: none yet, it continues, or it asks again, which Staff turn down."""
    home = Reviewed(response_service, google, leave=[4])
    old = home.leave_and_confirm(lapsed=True)
    assert home.listed() == {}
    refresh(home.harness, "2099-12-31")
    assert home.listed() == {"Choir": "Leave to review"}
    keep(home.harness)
    assert home.listed() == {"Choir": "To renew"}
    keep(home.harness, leave=[4])
    new = MinistryRequest.objects.exclude(pk=old.pk).get(state="new")
    assert home.listed() == {"Choir": "Leave to review"}
    decide(home.harness, home.staff, "ignore", new)
    assert home.listed() == {"Choir": "To renew"}
    # Not renewed in time, it is still to renew.
    refresh(home.harness, "2099-12-31", lapsed=True)
    assert home.listed() == {"Choir": "To renew"}


def test_a_date_correction_brings_back_a_confirmed_leave(
    response_service, google, settings
):
    """The parish's new end date also lands on the membership Staff ended: that is
    no renewal, on the page, in the counts and in the download, until the Family
    says that the Member continues (#4156)."""
    settings.STEWARDSHIP_DOWNLOAD_POOL = None
    home = Reviewed(response_service, google, pantry=True, leave=[4])
    home.leave_and_confirm(lapsed=True, pantry=True)
    assert home.listed() == {"Food pantry": "To renew"}
    waits = {"Choir": "Leave to review", "Food pantry": "Renewed"}
    for end in ("2100-12-31", None):
        refresh(home.harness, end, pantry=True)
        assert home.listed() == waits
    with restricted_download_pool(settings):
        _, body = search(home.browser, EXPORT, CSV | {"status": "leave_to_review"})
    assert b",3,Choir,Leave to review," in body and b"Food pantry" not in body
    keep(home.harness)
    assert home.listed() == {"Choir": "Renewed", "Food pantry": "Renewed"}


def test_a_confirmed_leave_back_without_an_end_date(response_service, google):
    """The same for a membership that never had an end date (#4156)."""
    home = Reviewed(response_service, google, end=None, leave=[4])
    assert home.listed() == {"Choir": "No end date"}
    home.leave_and_confirm(None, lapsed=True)
    assert home.listed() == {}
    refresh(home.harness, None)
    assert home.listed() == {"Choir": "Leave to review"}
    keep(home.harness)
    assert home.listed() == {"Choir": "No end date"}


def test_a_leave_confirmed_on_its_last_day_is_not_back(response_service, google):
    """ParishSoft still sends the membership on the day it ends, when a refresh
    already Confirms the leave: nobody brought it back (#4156)."""
    home = Reviewed(response_service, google, end=None, leave=[4])
    day = date(2026, 9, 11)
    home.leave_and_confirm(day.isoformat(), as_of=day)
    assert home.listed() == {}


def test_a_member_who_left_and_joined_again_stays_renewed(response_service, google):
    """The leave is Confirmed, then the Family's later join is too: its request
    says why the Member is back (#4156)."""
    home = Reviewed(response_service, google, leave=[4])
    home.leave_and_confirm(lapsed=True)
    keep(home.harness, join=[4])
    join = MinistryRequest.objects.get(action="join")
    for action in ("accept", "entered_by_hand"):
        join.refresh_from_db()
        decide(home.harness, home.staff, action, join)
    refresh(home.harness, "2100-12-31")
    assert checks(request=join) == ["confirmed"]
    # The latest answer's form did not show the Ministry, and the join says why
    # the Member is in it (#4159); the next form shows it.
    assert home.listed() == {}
    keep(home.harness)
    assert home.listed() == {"Choir": "Renewed"}


def test_a_leave_that_came_back_after_the_family_answered_again(
    response_service, google, settings
):
    """The Family's second form no longer had the Ministry, so its answer says
    nothing of it: the membership waits all the same once ParishSoft has it again,
    in the counts and the download too, and follows its request (#4159)."""
    settings.STEWARDSHIP_DOWNLOAD_POOL = None
    home = Reviewed(response_service, google, pantry=True, leave=[4])
    leave = home.leave_and_confirm(lapsed=True, pantry=True)
    keep(home.harness)
    assert home.listed() == {"Food pantry": "To renew"}
    refresh(home.harness, "2100-12-31", pantry=True)
    assert home.listed() == {"Choir": "Leave to review", "Food pantry": "Renewed"}
    with restricted_download_pool(settings):
        _, body = search(home.browser, EXPORT, CSV | {"status": "leave_to_review"})
    assert b",3,Choir,Leave to review," in body and b"Food pantry" not in body
    # Staff ask the Family, which stays after all: undone, sent back, ignored.
    for action in ("back_to_review", "back_to_review", "ignore"):
        leave.refresh_from_db()
        decide(home.harness, home.staff, action, leave, note="Asked the Family")
        if action == "ignore":
            assert home.listed() == {"Choir": "Renewed", "Food pantry": "Renewed"}
    refresh(home.harness, "2099-12-31", pantry=True)
    assert home.listed() == {"Choir": "To renew", "Food pantry": "To renew"}
    # Not renewed in time, it is still to renew: Staff said that the Member stays.
    refresh(home.harness, "2099-12-31", pantry=True, lapsed=True)
    assert home.listed() == {"Choir": "To renew", "Food pantry": "To renew"}


@pytest.mark.parametrize("action, value", [("ignore", None), ("edit", "9")])
def test_a_join_staff_turned_away_explains_no_return(
    response_service, google, action, value
):
    """While the Family's join waits, it says why the Member is in the Ministry
    again. Ignored, or edited into another one, it no longer does (#4159)."""
    home = Reviewed(response_service, google, leave=[4])
    home.leave_and_confirm(lapsed=True)
    keep(home.harness, join=[4])
    refresh(home.harness, "2100-12-31")
    assert home.listed() == {}
    join = MinistryRequest.objects.get(action="join")
    fields = {"value": [value]} if value else {}
    decide(home.harness, home.staff, action, join, fields=fields)
    assert home.listed() == {"Choir": "Leave to review"}


def test_a_later_answer_explains_a_leave_that_came_back(response_service, google):
    """The third form has the Ministry again, and the Family keeps it (#4159)."""
    home = Reviewed(response_service, google, end=None, leave=[4])
    home.leave_and_confirm(None, lapsed=True)
    keep(home.harness)
    assert home.listed() == {}
    refresh(home.harness, None)
    assert home.listed() == {"Choir": "Leave to review"}
    keep(home.harness)
    assert home.listed() == {"Choir": "No end date"}


def test_more_leaves_cost_no_more_statements(response_service, google, monkeypatch):
    """The page runs as many statements for one leave that came back as for
    several, in two Ministries and with a history (#4159)."""
    # Cached for seconds per process: its expiry would add an unrelated read.
    monkeypatch.setattr(family_maintenance, "CACHE_SECONDS", 3600)
    home = Reviewed(response_service, google, pantry=True, leave=[4])
    home.leave_and_confirm(lapsed=True, pantry=True)
    keep(home.harness)
    refresh(home.harness, "2100-12-31", pantry=True)

    def cost():
        """How many statements one view of the page runs."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            CaptureQueriesContext(connection) as queries,
        ):
            response, _ = get(home.browser, ROUTE + "?status=all")
        assert response.status_code == 200
        return len(queries)

    cost()  # Fill per-process caches first.
    before = cost()
    assert before and list(home.listed().values()).count("Leave to review") == 1
    keep(home.harness, leave=[4, 9])
    asked = list(MinistryRequest.objects.filter(state="new", action="leave"))
    assert len(asked) == 2
    for request in asked:
        for action in ("accept", "entered_by_hand"):
            request.refresh_from_db()
            decide(home.harness, home.staff, action, request)
    refresh(home.harness, None, lapsed=True)
    assert [checks(request=request) for request in asked] == [["confirmed"]] * 2
    keep(home.harness)
    refresh(home.harness, "2100-12-31", pantry=True)
    assert set(home.listed().values()) == {"Leave to review"}
    assert len(home.listed()) == 2 and cost() == before


def test_a_date_correction_after_an_answer_that_said_nothing(response_service, google):
    """Confirmed ahead of its end date, the membership is still on the form when
    the Family answers again. Leaving it alone there is no wish to stay, so the
    correction that extends it is for Staff to look at (#4156)."""
    home = Reviewed(response_service, google, leave=[4], commitment=True)
    home.leave_and_confirm("2054-12-31")
    keep(home.harness)
    refresh(home.harness, "2100-12-31")
    assert home.listed() == {"Choir": "Leave to review"}


def test_a_leave_confirmed_before_its_end_date(response_service, google):
    """Staff end the membership the day before the commitment period. A refresh
    Confirms that at once, while the Family's form shows the membership until
    then: a new answer that leaves it alone is no wish to stay."""
    home = Reviewed(response_service, google, leave=[4], commitment=True)
    home.leave_and_confirm("2054-12-31")
    assert home.listed() == {}
    keep(home.harness)
    assert home.listed() == {}


def test_the_page_and_ministry_requests_agree_on_a_family_that_continues(
    response_service, google
):
    """Where the request's row says "Family chose to continue", the membership
    waits, and Finish the campaign counts it."""
    home = Reviewed(response_service, google, leave=[4])
    home.decide("accept")
    home.decide("entered_by_hand")
    keep(home.harness)
    row = drawn_at(home.harness, home.staff, "all")[str(home.leave().pk)]
    assert "Family chose to continue" in row["decision_label"]
    assert home.listed() == {"Choir": "Leave to review"}


@pytest.mark.parametrize("commitment", [True, False])
def test_a_confirmed_join_says_when_it_ends(response_service, google, commitment):
    """Typed with an end date inside the commitment period, it is Confirmed for
    good (#4459). Its row and Staff's file say the date, and that it is too early
    while it is; without a period no date is. A leader's say nothing."""
    home = Reviewed(response_service, google, join=[9], commitment=commitment)
    join = MinistryRequest.objects.get(ministry_duid=9, action="join")
    decide(home.harness, home.staff, "accept", join)
    decide(home.harness, home.staff, "entered_by_hand", join)
    leader = actor(home.harness, {"ministry_leader"}, (9,))

    def said(who, end, **more):
        """What the row and the file's Stage cell say after a refresh to ``end``."""
        refresh(home.harness, end, pantry=True, leaders=LEADERS, **more)
        assert checks(request=join) == ["confirmed"]
        row = drawn_at(home.harness, who, "confirmed")[str(join.pk)]
        query = WorklistQuery.parse({"stage": "confirmed"})
        place = (home.harness.campaign.pk, query, who, "csv", ZoneInfo("UTC"), {})
        with web_login(), transaction.atomic():
            body = export_body(*place).decode("utf-8-sig")
        [line] = csv.DictReader(io.StringIO(body))
        return str(row["decision_label"]), line["Stage"]

    early = ", before the commitment period does" if commitment else ""
    for end, day, words in (
        ("2055-06-30", "Jun 30, 2055", early),
        ("2055-12-31", "Dec 31, 2055", ""),
    ):
        for text in said(home.staff, end):
            assert f"Ends on {day} in ParishSoft{words}." in text
    for text in (*said(home.staff, None), *said(leader, "2055-06-30")):
        assert "Ends on" not in text
    # Two memberships in the Ministry: the one that ends last is the end.
    for text in said(home.staff, "2055-06-30", also="2055-12-31"):
        assert "Ends on Dec 31, 2055 in ParishSoft." in text
        assert "Jun 30" not in text
    # The Family's page says it after the outcome.
    panel = tab(home.browser, join.submission.family_id, "member-1")
    said_there = "Joined the Ministry. Ends on Dec 31, 2055 in ParishSoft."
    assert said_there in unescape(panel)


def test_a_leave_the_parish_added(response_service, google):
    """It ends the membership. The Family can't withdraw it: when it chooses to
    continue, that is for Staff to decide, and an Ignore keeps it."""
    home = Reviewed(response_service, google)
    assert home.listed() == {"Choir": "To renew"}
    home.add_leave()
    assert home.listed() == {}
    keep(home.harness)
    assert home.listed() == {"Choir": "Leave to review"}
    # Accepting it again would settle it, but here every answer is given at the
    # campaign's fixed time and a decision at the real one (test_renewals.py).
    home.decide("back_to_review")
    assert home.listed() == {"Choir": "Leave to review"}
    home.decide("ignore")
    assert home.listed() == {"Choir": "To renew"}


def test_a_later_answer_after_a_decision(response_service, google):
    """A leave asked again after an Ignore waits for its own decision; one the
    Family takes back, open or accepted, leaves the membership to renew."""
    home = Reviewed(response_service, google, leave=[4])
    home.decide("ignore")
    keep(home.harness)
    assert home.listed() == {"Choir": "To renew"}
    keep(home.harness, leave=[4])
    assert home.listed() == {"Choir": "Leave to review"}
    keep(home.harness)
    assert home.listed() == {"Choir": "To renew"}
    keep(home.harness, leave=[4])
    home.decide("accept")
    assert home.listed() == {}
    keep(home.harness)
    assert home.listed() == {"Choir": "To renew"}


def test_cannot_participate_turned_down(response_service, google):
    """It asks to leave every Ministry. Turned down, they are to renew, also
    when a later answer leaves the box checked and sends the leaves again."""
    home = Reviewed(response_service, google, pantry=True, leave=[4, 9], unable=True)
    assert set(home.listed().values()) == {"Leave to review"}
    home.decide("ignore")
    home.decide("ignore", 9)
    kept = {"Choir": "To renew", "Food pantry": "To renew"}
    assert home.listed() == kept
    keep(home.harness, leave=[4, 9], unable=True)
    assert home.listed() == kept


def test_a_member_who_left_the_parish(response_service, google):
    """Nothing to renew, whatever became of the leave."""
    home = Reviewed(response_service, google, leave=[4])
    refresh(home.harness, "2099-12-31", memberStatus="Inactive")
    assert home.listed() == {"Choir": "Member gone"}
    refresh(home.harness, "2099-12-31")
    home.decide("ignore")
    assert home.listed() == {"Choir": "To renew"}
    refresh(home.harness, "2099-12-31", memberStatus="Inactive")
    assert home.listed() == {"Choir": "Member gone"}


@pytest.mark.parametrize("says, field", [(moved, MOVED), (died(), DECEASED)])
def test_a_member_reported_as_gone(response_service, google, says, field):
    """Their memberships wait for the decision, are to renew once Staff ignore
    the report, and have no row once Staff accept it (#4035). Ignored, they stay
    to renew after they ended, whatever the next answer is (#4263)."""
    home = Household(response_service, choir="2099-12-31").begin()
    page = Reviewed.over(home.harness, google)
    home.answer(says)
    waits, renew = {"Choir": "Leave to review"}, {"Choir": "To renew"}
    assert page.listed("5") == waits
    home.decide(field, "ignore")
    assert page.listed("5") == renew
    # Ended, and the Family's next answer has the Member again.
    home.refresh(choir="2000-01-01")
    assert page.listed("5") == renew
    home.answer()
    assert page.listed("5") == renew
    # Entered again as it was: the next form shows it, and the Family keeps it.
    home.refresh(choir="2099-12-31")
    home.answer()
    assert page.listed("5") == renew
    home.answer(says)
    assert page.listed("5") == waits
    home.enter(field)
    assert page.listed("5") == {}
    # A refresh Confirms it; then ParishSoft has the Member in the Family again.
    home.refresh(status="Inactive" if field == MOVED else "Deceased")
    assert page.listed("5") == {}
    home.refresh(status="Active")
    assert page.listed("5") == waits


def test_a_request_to_join_a_ministry_the_member_is_in(response_service, google):
    """The join takes nothing away from a membership ParishSoft lists since."""
    home = Reviewed(response_service, google, join=[9])
    refresh(home.harness, "2099-12-31", pantry=True)
    assert home.listed() == {"Choir": "To renew"}
    keep(home.harness)
    assert home.listed() == {"Choir": "To renew", "Food pantry": "To renew"}


def test_a_join_entered_before_the_next_answer_needs_no_renewal(
    response_service, google
):
    """Staff enter the join to the end of the commitment period (2055) or later,
    and the Family answers again: only the older membership is To renew."""
    home = Reviewed(response_service, google, join=[9], commitment=True)
    refresh(home.harness, "2099-12-31", pantry=True)
    keep(home.harness)
    assert home.listed() == {"Choir": "To renew", "Food pantry": "Renewed"}


def test_a_lapsed_membership_stays_to_renew(response_service, google):
    """ParishSoft stops sending a membership past its end date; its row
    stays To renew and its End date cell says so."""
    harness, _duid = answered(response_service)
    browser = staff_browser(harness, google)
    refresh(harness, "2099-12-31", lapsed=True)
    _, body = get(browser, ROUTE)
    assert b">To renew (1)</option>" in body
    assert "Not in ParishSoft" in rows_of(body)


def test_a_wish_stays_after_a_later_answer(response_service, google, settings):
    """The membership ends unrenewed, and the office enters another answer, twice:
    the row stays, on the page, in the counts and in the download, until it is
    renewed; ended again, it is to renew again (#4263)."""
    settings.STEWARDSHIP_DOWNLOAD_POOL = None
    home = Reviewed(response_service, google)
    refresh(home.harness, "2099-12-31", lapsed=True)
    assert home.listed() == {"Choir": "To renew"}
    for _ in range(2):
        keep(home.harness)
        assert home.listed() == {"Choir": "To renew"}
    with restricted_download_pool(settings):
        _, body = search(home.browser, EXPORT, CSV)
    assert b",3,Choir,To renew,Chairperson,Not in ParishSoft," in body
    refresh(home.harness, "2100-12-31")
    assert home.listed() == {"Choir": "Renewed"}
    refresh(home.harness, "2100-12-31", lapsed=True)
    assert home.listed() == {"Choir": "To renew"}
    refresh(home.harness, "2100-12-31", lapsed=True, memberStatus="Inactive")
    assert home.listed() == {"Choir": "Member gone"}


def test_a_later_answer_that_showed_the_ministry_decides(response_service, google):
    """Kept again, or left, before it ended: the next form says nothing (#4263)."""
    home = Reviewed(response_service, google, pantry=True, leave=[9])
    keep(home.harness, leave=[4])
    refresh(home.harness, "2099-12-31", lapsed=True)
    keep(home.harness)
    # The second answer kept Food pantry, whose leave it took back.
    waits = {"Choir": "Leave to review", "Food pantry": "To renew"}
    assert home.listed() == waits
    home.decide("ignore")
    assert home.listed() == {"Choir": "To renew", "Food pantry": "To renew"}
    home.decide("back_to_review")
    assert home.listed() == waits
    home.decide("accept")
    assert home.listed() == {"Food pantry": "To renew"}


def test_a_family_that_asks_to_join_again_after_the_end(response_service, google):
    """Ministry requests has it then, also once Staff ignored it: that settled
    the Family's newest wish (#4263)."""
    home = Reviewed(response_service, google)
    refresh(home.harness, "2099-12-31", lapsed=True)
    keep(home.harness, join=[4])
    assert home.listed() == {}
    join = MinistryRequest.objects.get(action="join")
    decide(home.harness, home.staff, "ignore", join)
    assert home.listed() == {}


def test_a_membership_ended_on_purpose_is_cleared_with_a_leave(
    response_service, google
):
    """As the help says: add a leave and mark it Entered by hand. The row goes and
    stays away, also after a refresh and another answer (#4263)."""
    home = Reviewed(response_service, google)
    refresh(home.harness, "2099-12-31", lapsed=True)
    keep(home.harness)
    assert home.listed() == {"Choir": "To renew"}
    home.add_leave()
    home.decide("entered_by_hand")
    assert home.listed() == {}
    refresh(home.harness, "2099-12-31", lapsed=True)
    keep(home.harness)
    assert home.listed() == {}


def test_a_family_that_takes_its_new_join_back(response_service, google):
    """Whether it still wants the Ministry is for Staff to decide, with a leave
    they add: ignored, the Member stays; accepted, there is no row (#4263)."""
    home = Reviewed(response_service, google)
    refresh(home.harness, "2099-12-31", lapsed=True)
    keep(home.harness, join=[4])
    keep(home.harness)
    assert MinistryRequest.objects.get(action="join").state == "cancelled"
    assert home.listed() == {"Choir": "Leave to review"}
    home.add_leave()
    assert home.listed() == {}
    home.decide("back_to_review")
    home.decide("ignore")
    assert home.listed() == {"Choir": "To renew"}


def test_a_member_who_cannot_participate_any_more(response_service, google):
    """Said once the membership had ended, no leave could be sent with it
    (#4263)."""
    home = Reviewed(response_service, google)
    refresh(home.harness, "2099-12-31", lapsed=True)
    keep(home.harness, unable=True)
    assert not MinistryRequest.objects.exists()
    assert home.listed() == {"Choir": "Leave to review"}
    home.add_leave()
    assert home.listed() == {}


def test_a_testing_wish_never_counts_for_the_live_campaign(response_service, google):
    """The rehearsal kept Choir, which ended before the first live answer (#4263)."""
    harness = response_service
    harness.snapshot = refresh(harness, "2099-12-31")
    configure(harness)
    assert keep(harness).mode == "test"
    refresh(harness, "2099-12-31", lapsed=True)
    keep(harness)
    browser = staff_browser(harness, google)
    _, body = get(browser, ROUTE)
    assert b">To renew (1)</option>" in body
    harness = activate_response_service(harness)
    assert keep(harness).mode == "live"
    browser, login = signed_in()
    assert login.status_code == 302
    _, body = get(browser, ROUTE + "?status=all")
    assert b">Every status (0)</option>" in body


def test_earlier_wishes_cost_no_more_statements(response_service, google, monkeypatch):
    """The page runs as many statements for wishes of earlier answers as for those
    of the latest one (#4236, #4263)."""
    monkeypatch.setattr(family_maintenance, "CACHE_SECONDS", 3600)
    home = Reviewed(response_service, google, pantry=True)
    refresh(home.harness, "2100-12-31", pantry=True)
    keep(home.harness)

    def cost():
        """How many statements one view of the page runs."""
        with (
            task_login(ServiceRole.WEB, exact=True, reconnect=True),
            CaptureQueriesContext(connection) as queries,
        ):
            response, _ = get(home.browser, ROUTE + "?status=all")
        assert response.status_code == 200
        return len(queries)

    cost()  # Fill per-process caches first.
    before = cost()
    refresh(home.harness, "2100-12-31")  # Food pantry has ended.
    keep(home.harness)
    refresh(home.harness, "2100-12-31", lapsed=True)
    keep(home.harness)
    assert home.listed() == {"Choir": "To renew", "Food pantry": "To renew"}
    assert cost() == before


def test_testing_reads_the_rehearsals_answers_alone(response_service, google):
    """While the rehearsal is open the page lists its answer under the
    Testing notice; once it ends, the live one. A rehearsal answer given
    before the parish moved every end date shows the membership Renewed; a
    live answer given after it does not, since its end date to beat is the
    moved one (review P2-1)."""
    harness = response_service
    harness.snapshot = refresh(harness, "2099-12-31")
    configure(harness)
    rehearsed = keep(harness)
    assert rehearsed.mode == "test" and rehearsed.rehearsal_epoch_id
    browser = staff_browser(harness, google)
    refresh(harness, "2100-02-28")
    _, body = get(browser, ROUTE)
    assert b"data-testing-answers" in body
    assert b">To renew (0)</option>" in body and b">Renewed (1)</option>" in body
    harness = activate_response_service(harness)
    live = keep(harness)
    assert live.mode == "live"
    browser, login = signed_in()
    assert login.status_code == 302
    _, body = get(browser, ROUTE)
    assert b"data-testing-answers" not in body
    assert b">To renew (1)</option>" in body and b">Renewed (0)</option>" in body


def test_a_ministry_leader_is_refused_the_page_and_download(response_service, google):
    """The rows span every Ministry: no Ministry leader may read them, on
    the page or in a file, and nothing is audited as read."""
    harness, _duid = answered(response_service)
    store = harness.service.store
    rule = address("leader@example.org", roles=("ministry_leader",))
    result = change(
        store,
        store.active(),
        uuid4(),
        [{"operation": "add", "section": "login_rules", **rule}],
    )
    assert result.state == "applied"
    google[0].update(email="leader@example.org", sub="leader-subject")
    browser, login = signed_in()
    assert login.status_code == 302
    assert get(browser, ROUTE)[0].status_code == 403
    response, body = search(browser, EXPORT, CSV)
    assert response.status_code == 403 and b"Family DUID" not in body
    assert not AuditEvent.objects.filter(
        event_type__startswith="memberships_to_renew"
    ).exists()


def test_downloads_carry_the_rows(response_service, google, settings):
    """CSV, XLSX and PDF hold the filtered rows, read on the web login."""
    settings.STEWARDSHIP_DOWNLOAD_POOL = None  # restricted_download_pool sets it
    harness, duid = answered(response_service)
    browser = staff_browser(harness, google)
    _, page = get(browser, ROUTE)
    read_at = last_full_started_at()
    current = SourceCurrent.objects.select_related("snapshot").get().snapshot
    assert read_at == current.started_at == current_data_time() < current.promoted_at
    [shown] = re.findall(rb'ParishSoft data as of <time datetime="([^"]+)"', page)
    assert datetime.fromisoformat(shown.decode()) == read_at
    with restricted_download_pool(settings):
        response, body = search(browser, EXPORT, CSV)
        assert response.status_code == 200
        assert (
            'filename="stewardship-memberships-to-renew-'
            in (response["Content-Disposition"])
        )
        lines = body.decode("utf-8-sig").splitlines()
        assert lines[0] == (
            "Family,ParishSoft status,Family DUID,Member,Member DUID,Ministry,"
            "Status,Role,End date in ParishSoft,Answered"
        )
        assert f",{duid},".encode() in body
        assert b",3,Choir,To renew,Chairperson,2099-12-31," in body
        form = {key: value for key, value in CSV.items() if key != "timezone"}
        response, body = search(browser, EXPORT, form | {"format": "xlsx"})
        book = load_workbook(io.BytesIO(body))
        assert book.sheetnames == ["Memberships to renew", "Report information"]
        information = book["Report information"].iter_rows(values_only=True)
        said = dict(information)["ParishSoft data as of"]
        # The page, its files and Home give one time: the refresh's start.
        # This form names no zone, so the file is in the parish's.
        said = said.replace(tzinfo=ZoneInfo(parish_zone()))
        assert abs(said - read_at) < timedelta(seconds=1)
        response, body = search(browser, EXPORT, form | {"format": "pdf"})
        assert response["Content-Type"] == "application/pdf"
        assert body.startswith(b"%PDF-")
        assert search(browser, EXPORT, form | {"format": "png"})[0].status_code == 400
        assert search(browser, EXPORT, form | {"status": "x"})[0].status_code == 400
    exported = AuditEvent.objects.filter(event_type="memberships_to_renew_exported")
    assert exported.count() == 3
