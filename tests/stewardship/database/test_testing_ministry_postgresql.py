"""Ministry requests list Testing answers, read-only (#3151).

While the site is in Testing mode with an active rehearsal, Ministry requests
and each request's follow-up page list that rehearsal's requests to Staff,
Administrators and, for their own Ministries, Ministry leaders, under the
shared Testing answers notice, with By Ministry's counts and each Member's
contacts but no row action, bulk action, Add or export; a follow-up save and a
download sent anyway are refused. A Ministry leader sees only the contact
details the Member publishes (a Testing request is no one's consent), and
their My review work's download is unavailable. Production reads what it read
before (the earlier tests of the page, unedited, and the scoped selections'
equality with their originals, ``test_testing_ministry_reads_postgresql.py``). While an
earlier rehearsal's records wait for cleanup, Census changes and Ministry
requests read only the active one's. Pages are read over HTTP as the
restricted web login.
"""

import re
from dataclasses import replace
from uuid import uuid4

import pytest
from django.urls import reverse

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.rehearsals import (
    invalidate_rehearsal,
    release_rehearsal_gate,
)
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.ministries import MinistryQuery, ministry_page
from parishkit.stewardship.reports.ministry_contacts import (
    request_contacts,
    row_contacts,
)
from parishkit.stewardship.reports.ministry_followup import (
    FollowupQuery,
    followup_page,
)
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.responses.models import Submission
from parishkit.stewardship.workflows.models import (
    MinistryRequest,
    MinistryRosterEntry,
    MinistryWorkflowRevision,
)

from ..census_factory import member
from .auth_builders import signed_in
from .campaign_builders import complete_empty_catchup
from .credential_builders import rehearse
from .response_builders import (
    activate_response_service,
    answers_for,
    load_form,
    login,
    ministry_source,
    respond,
    start,
)
from .role_grants import web_login
from .source_builders import promote
from .task_logins import task_login
from .test_export_views_postgresql import post
from .test_information_followup_postgresql import search
from .test_ministry_exports_postgresql import leader
from .test_ministry_reports_postgresql import actor
from .test_ministry_reports_postgresql import prepare as with_leaders
from .test_report_workspace_postgresql import read as get
from .test_testing_census_postgresql import (
    ACTIONS,
    DRAWN,
    NO_EXPORT,
    bulk_form,
    census,
    decide_form,
    in_place,
    web,
)

pytestmark = pytest.mark.django_db(transaction=True)


# Member 3's unpublished email and published phone, the Family's address, and
# the email the Family enters for a Member it adds on the form.
EMAIL = "valid@example.org"
PHONE = b"(202) 555-0123"
ADDRESS = "1 Example Street"
PROPOSED = "proposed@example.org"
# Why a leader sees fewer details than on a live request.
UNPUBLISHED = b"published aren't shown in Testing."


def rehearsed_requests(harness, *, added=None, **member_fields):
    """The corpus Family's Testing response asks Member 3 to join Food pantry
    (9) and leave Ministry 4, as ``setup`` does, but in the rehearsal, and
    corrects that Member's first name. ``added`` is the id of a Member the
    Family adds who asks to join Food pantry too; ``member_fields`` and a
    ``primaryPublishAddress`` override ParishSoft's."""
    start(harness)
    data = ministry_source()
    if "primaryPublishAddress" in member_fields:
        data.families[1]["primaryPublishAddress"] = member_fields.pop(
            "primaryPublishAddress"
        )
    data.members[3].update(member_fields)
    snapshot, claim = with_leaders(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    form = load_form(harness)
    answers = answers_for(form)
    answers["members"]["3"]["first_name"] = "First"
    answers["ministries"]["members"]["3"] = {"join": [9], "leave": [4]}
    if added:
        answers["proposed_members"][added] = member(
            first_name="New", last_name="Person", email=PROPOSED
        )
        answers["ministries"]["proposed_members"][added] = {"join": [9]}
    submission = respond(harness, form, answers)
    assert submission.mode == "test" and submission.rehearsal_epoch_id
    requests = MinistryRequest.objects.filter(submission=submission)
    of_member = requests.filter(entity_kind="member")
    return harness, of_member.get(ministry_duid=9), of_member.get(ministry_duid=4)


def followups(harness, principal, scope):
    """The follow-up selection's request ids for ``principal`` in ``scope``."""
    query = FollowupQuery(state="any", history="all")
    rows = web(
        lambda: followup_page(
            harness.campaign.pk, query, principal, whole=True, scope=scope
        )
    )["rows"]
    return {row["id"] for row in rows}


def follow_row(request, kind="member"):
    """``request`` as the follow-up row the contact reads take."""
    return {
        "id": str(request.pk),
        "ministry_duid": request.ministry_duid,
        "action": request.action,
        "member_duid": int(request.entity_key) if kind == "member" else None,
        "proposed_id": None if kind == "member" else request.entity_key,
    }


@pytest.mark.parametrize("published", [False, True])
def test_a_leader_sees_only_published_contact_details_in_testing(
    response_service, published
):
    """A Testing request is no one's consent (#3151): staff may enter one for
    a real Family. So a Ministry leader sees on it only what the Member
    publishes in ParishSoft, in every contact read (the list's, and the
    request page's report and packet), the Family's address included, and
    nothing of a Member the Family added, who has no publish flags. Staff and
    Administrators see what they see on a live request."""
    added = str(uuid4())
    harness, join, leave = rehearsed_requests(
        response_service,
        added=added,
        family_PublishEMail=published,
        family_PublishPhone=published,
        primaryPublishAddress=published,
    )
    campaign_id = harness.campaign.pk
    scope = counted_now(campaign_id)
    new = MinistryRequest.objects.get(entity_key=added)
    rows = [follow_row(join), follow_row(new, "proposed_member")]
    leaving = [follow_row(leave)]

    def read(ministry, rows, *roles):
        """The list's and the page's contact details, by request id."""
        reader = actor(harness, roles or ("ministry_leader",), ministry)
        return web(
            lambda: (
                row_contacts(campaign_id, reader, rows, scope),
                request_contacts(campaign_id, reader, rows, scope),
            )
        )

    for found in (*read((9,), rows), *read((4,), leaving)):
        for key, value in found.items():
            if key == str(new.pk) or not published:
                assert value["email_visibility"] == "not_published"
                assert value["phone_visibility"] == "not_published"
                assert not value["emails"] and not value["phones"]
            else:
                assert value["emails"] == [EMAIL] and value["phones"]
    listed, details = read((9,), rows)
    assert set(listed) == set(details) == {row["id"] for row in rows}
    for value in details.values():
        assert (ADDRESS in value["address_lines"]) is published
        assert bool(value["address_lines"]) is published
        assert value["kind"] == "join"
    assert set(read((4,), leaving)[0]) == {str(leave.pk)}

    for role in ("staff", "administrator"):
        for found in read((), rows, role):
            assert found[str(join.pk)]["emails"] == [EMAIL]
            assert found[str(join.pk)]["phones"]
            assert found[str(new.pk)]["emails"] == [PROPOSED]
        assert found[str(join.pk)]["address_lines"][0] == ADDRESS
        for found in read((), leaving, role):
            assert found[str(leave.pk)]["emails"] == [EMAIL]


def step_one(body):
    """How many of My review work's Step 1 download buttons are unavailable."""
    form = re.search(rb'<form id="leader-export".*?</form>', body, re.S).group()
    assert form.count(b'name="format"') == 2
    return len(re.findall(rb"<button[^>]*\sdisabled\b", form))


def by_ministry(body):
    """By Ministry's Food pantry row, its tags stripped."""
    section = body[body.index(b'id="by-ministry"') :]
    (row,) = re.findall(rb"<tr><th[^>]*>Food pantry.*?</tr>", section, re.S)
    return re.sub(rb"\s+", b" ", re.sub(rb"<[^>]+>", b" ", row)).decode().split()


def test_ministry_requests_list_the_rehearsals_requests_read_only(
    response_service, google
):
    """In Testing, Staff and Administrators see the rehearsal's requests on
    Ministry requests and their follow-up pages, with By Ministry's counts
    and each Member's contacts, read-only; a leader sees only their own
    Ministry's; a follow-up save and a download sent anyway are refused."""
    harness, join, leave = rehearsed_requests(response_service)
    campaign_id = harness.campaign.pk
    scope = counted_now(campaign_id)
    assert scope.mode == "testing"
    live = ResponseScope(campaign_id)
    staff = actor(harness, ("staff",), ())
    pantry = actor(harness, ("ministry_leader",), (9,))
    fours = actor(harness, ("ministry_leader",), (4,))

    # The selection reads one scope, in each reader's own Ministries.
    assert followups(harness, staff, scope) == {str(join.pk), str(leave.pk)}
    assert followups(harness, staff, live) == set()
    assert followups(harness, pantry, scope) == {str(join.pk)}
    assert followups(harness, fours, scope) == {str(leave.pk)}
    # By Ministry counts them, and the Member's contacts are read.
    summaries = web(
        lambda: ministry_page(
            campaign_id, MinistryQuery(), staff, every=True, scope=scope
        )
    )["summaries"]
    assert {row["duid"]: row["joining"] for row in summaries}[9] == 1
    summaries = web(
        lambda: ministry_page(campaign_id, MinistryQuery(), staff, every=True)
    )["summaries"]
    assert {row["duid"]: row["joining"] for row in summaries}[9] == 0
    rows = [
        {
            "id": str(join.pk),
            "ministry_duid": 9,
            "action": "join",
            "member_duid": 3,
            "proposed_id": None,
        }
    ]
    assert web(lambda: row_contacts(campaign_id, staff, rows, scope))
    assert web(lambda: row_contacts(campaign_id, staff, rows)) == {}
    details = web(lambda: request_contacts(campaign_id, staff, rows, scope))
    assert details[str(join.pk)]["kind"] == "join"
    assert web(lambda: request_contacts(campaign_id, staff, rows)) == {}

    route = reverse("admin:ministry_report")
    detail = reverse("admin:ministry_followup_item", args=[join.pk])
    update = reverse("admin:ministry_followup_update", args=[join.pk])
    admin, login_ = signed_in()
    assert login_.status_code == 302
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(admin, route, {"stage": "all"})
        assert response.status_code == 200 and b"data-testing-answers" in body
        assert str(join.pk).encode() in body and str(leave.pk).encode() in body
        assert not [marker for marker in ACTIONS if marker in body]
        assert NO_EXPORT in body
        assert b'aria-describedby="followup-export-testing"' in body
        # By Ministry counts the join (and no leave), and the Member cell
        # lists the Member's own contact details.
        assert by_ministry(body)[:5] == ["Food", "pantry", "1", "0", "1"]
        assert EMAIL.encode() in body and PHONE in body
        assert UNPUBLISHED not in body
        # The request's page: read-only, the notice naming why.
        response, body = get(admin, detail)
        assert response.status_code == 200 and b"data-testing-answers" in body
        assert b"<fieldset disabled><legend>Follow-up</legend>" in body
        save = re.search(rb'<button[^>]*id="followup-save"[^>]*>', body).group()
        assert b" disabled" in save and b"followup-locked" in save
        assert EMAIL.encode() in body and PHONE in body
        assert ADDRESS.encode() in body and UNPUBLISHED not in body
        # A save and a download sent anyway are refused.
        form = {
            "expected_version": str(join.version),
            "request_key": str(uuid4()),
            "state": "in_progress",
            "outcome": "",
            "notes": "Called",
            "contact_channel": "",
            "contact_date": "",
            "contact_time": "",
            "contact_zone": "UTC",
            "contact_notes": "",
        }
        assert post(admin, update, form).status_code == 403
        # So is every decision of the worklist, and the roster tick.
        posts = [
            decide_form(join, "accept"),
            decide_form(join, "edit", value="4"),
            decide_form(join, "ignore"),
            decide_form(join, "entered_by_hand"),
            decide_form(join, "back_to_review", note="Again"),
            bulk_form(join, "accept"),
            bulk_form(join, "ignore"),
        ]
        statuses = [search(admin, route, form)[0].status_code for form in posts]
        tick = {"sequence": "0", "entered": "yes", "request_key": str(uuid4())}
        roster = reverse("admin:ministry_followup_roster", args=[join.pk])
        statuses.append(post(admin, roster, tick).status_code)
        assert statuses == [403] * 8
        response, body = search(
            admin,
            reverse("admin:ministry_followup_export"),
            {"format": "csv", "browser_timezone": "UTC", "stage": "all"},
        )
        assert response.status_code == 409 and NO_EXPORT in body
    assert not MinistryWorkflowRevision.objects.exists()
    assert not MinistryRosterEntry.objects.exists()
    join.refresh_from_db()
    assert join.state == "new"

    # Food pantry's leader sees its Testing join, not Ministry 4's leave.
    browser, _head, _rule, _ = leader(harness, google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = search(browser, route, {"stage": "all"})
        assert response.status_code == 200 and b"data-testing-answers" in body
        assert str(join.pk).encode() in body and str(leave.pk).encode() not in body
        assert not [marker for marker in ACTIONS if marker in body]
        # Only what the Member publishes, with the line saying so once.
        assert EMAIL.encode() not in body and PHONE in body
        assert b"Not published" in body and body.count(UNPUBLISHED) == 1
        response, body = get(browser, detail)
        assert response.status_code == 200
        assert EMAIL.encode() not in body and PHONE in body
        assert b"<dt>Email</dt><dd>Not published</dd>" in body
        assert body.count(UNPUBLISHED) == 1
        # My review work's Step 1 is that refused download: unavailable,
        # with the same line under it.
        response, body = get(browser, reverse("admin:index"))
        assert response.status_code == 200
        assert step_one(body) == 2 and NO_EXPORT in body
        assert b'id="leader-export-testing"' in body
        leave_page = reverse("admin:ministry_followup_item", args=[leave.pk])
        assert get(browser, leave_page)[0].status_code == 403
        _, body = search(browser, route, {"stage": "all"})
    testing = DRAWN.search(body).group(1)

    # Go-live deletes the rehearsal's requests: the list and the request's
    # page drawn with them refuse their in-place reads before anything is
    # read or audited, and a new load draws Production.
    harness = activate_response_service(harness)
    complete_empty_catchup(harness.campaign, uuid4())
    assert counted_now(campaign_id) == live
    viewed = AuditEvent.objects.filter(event_type="ministry_followup_viewed")
    before = viewed.count()
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        for response, body in (
            search(browser, route, {"stage": "all"}, **in_place(testing)),
            get(browser, detail + "?page=1", **in_place(testing)),
        ):
            assert response.status_code == 410 and b"Reload the page" in body
        assert viewed.count() == before
        response, body = search(browser, route, {"stage": "all"})
    assert response.status_code == 200 and b"data-testing-answers" not in body
    assert NO_EXPORT not in body and str(join.pk).encode() not in body
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(browser, reverse("admin:index"))
    assert response.status_code == 200
    assert step_one(body) == 0 and NO_EXPORT not in body


def test_only_the_active_rehearsal_is_listed_while_an_earlier_one_waits(
    response_service,
):
    """Two rehearsals' records at once (a cancelled go-live, whose earlier
    rehearsal waits for cleanup): both pages read only the active one's."""
    harness, join, leave = rehearsed_requests(response_service)
    campaign_id = harness.campaign.pk
    first = counted_now(campaign_id).rehearsal_epoch_id
    staff = actor(harness, ("staff",), ())
    # The earlier rehearsal has rows of both kinds, read while it is active.
    (change,) = census(harness, staff, counted_now(campaign_id))
    assert "First" in change["family_answer"]
    assert followups(harness, staff, counted_now(campaign_id)) == {
        str(join.pk),
        str(leave.pk),
    }
    invalidate_rehearsal(campaign_id=campaign_id, admit=lambda *args: True)
    release_rehearsal_gate(campaign_id=campaign_id, admit=lambda *args: True)
    rehearse(harness.campaign)
    scope = counted_now(campaign_id)
    assert scope.rehearsal_epoch_id not in (None, first)
    assert Submission.objects.filter(rehearsal_epoch_id=first).exists()
    assert census(harness, staff, scope) == []
    assert followups(harness, staff, scope) == set()

    # The new rehearsal's own response: only its rows are read.
    client, response = login(harness.code)
    harness = replace(harness, client=client, request=response.wsgi_request)
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["members"]["3"]["first_name"] = "Second"
        answers["ministries"]["members"]["3"] = {"join": [9], "leave": []}
        second = respond(harness, form, answers)
    assert second.rehearsal_epoch_id == scope.rehearsal_epoch_id
    rows = census(harness, staff, scope)
    assert [row["label"] for row in rows] == ["First name"]
    assert "Second" in rows[0]["family_answer"]
    (latest,) = MinistryRequest.objects.filter(submission=second)
    assert followups(harness, staff, scope) == {str(latest.pk)}
    assert str(join.pk) not in followups(harness, staff, scope)
