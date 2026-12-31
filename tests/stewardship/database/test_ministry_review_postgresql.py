"""Ministry requests on the review worklist, under the real web role (#1684).

Accept, Ignore, Edit, Back to review, Entered by hand and Add go through
``workflows.review`` (the page's decision service) and migration 0131's
guards; the worklist reads them back through the follow-up selection, whose
scope now follows an edited request's Ministry. A Family that asks again for
a decided request gets no second request.
"""

import re
from html import unescape
from urllib.parse import parse_qsl
from uuid import uuid4

import pytest
from django.db import DatabaseError, transaction
from django.urls import reverse

from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Action, Decision, Stage
from parishkit.stewardship.reports.ministry_worklist import (
    WorklistQuery,
    read_rows,
    worklist_context,
)
from parishkit.stewardship.web.review_worklist import (
    TYPED_TWICE,
    StaleDecision,
    WorklistDecision,
)
from parishkit.stewardship.workflows import followup
from parishkit.stewardship.workflows.models import (
    MinistryRequest,
    MinistryRosterEntry,
    MinistryWorkflowRevision,
)
from parishkit.stewardship.workflows.review import (
    DecisionRefusal,
    MinistryDecisions,
)

from .response_builders import answers_for, respond
from .task_logins import task_login
from .test_information_followup_postgresql import search
from .test_ministry_exports_postgresql import leader
from .test_ministry_reports_postgresql import actor, setup
from .test_ministry_responses_postgresql import revisit
from .test_report_workspace_postgresql import read as get

pytestmark = pytest.mark.django_db(transaction=True)


def requests():
    """Member 3's current requests: join Food pantry (9), leave Ministry 4."""
    rows = MinistryRequest.objects.exclude(state__in=["superseded", "cancelled"])
    return rows.get(ministry_duid=9, action="join"), rows.get(
        ministry_duid=4, action="leave"
    )


def decide(
    harness, principal, action, *targets, note="", fields=None, key=None, seen=None
):
    """Record one worklist decision through the page's service as web; every
    target seen at stage ``seen``, or, without one, as from a page drawn
    before its rows sent their stage (#3752)."""
    decision = WorklistDecision(
        Action(action),
        {str(target.pk): target.version for target in targets},
        note,
        key or uuid4(),
        bulk=len(targets) > 1,
        fields=fields or {},
        seen={str(target.pk): seen for target in targets} if seen else {},
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        service = MinistryDecisions(
            harness.service.store,
            harness.campaign.pk,
            namer=lambda request_id: f"request {request_id}",
        )
        notice = service.decide(principal, decision)
    for target in targets:
        target.refresh_from_db()
    return notice


def withdraw_leave(harness):
    """The Family answers again asking only to join Food pantry, which
    withdraws the leave of Ministry 4; returns the request to join."""
    form = revisit(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"] = {"join": [9], "leave": []}
    respond(harness, form, answers)
    current = MinistryRequest.objects.exclude(state__in=["superseded", "cancelled"])
    assert not current.filter(ministry_duid=4).exists()
    return current.get(ministry_duid=9)


def test_a_bulk_mark_names_the_row_someone_marked_first(response_service):
    """A bulk Entered by hand over a request already marked is stale and
    its notice names that request (as a Member no longer in ParishSoft
    does); nothing of the batch is recorded."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    join, leave = requests()
    decide(harness, staff, "accept", join)
    decide(harness, staff, "accept", leave)
    decide(harness, staff, "entered_by_hand", leave)
    with pytest.raises(StaleDecision) as raised:
        decide(harness, staff, "entered_by_hand", join, leave)
    assert raised.value.name == f"request {leave.pk}"
    assert raised.value.because is TYPED_TWICE
    assert (raised.value.count, raised.value.left) == (1, True)
    assert not MinistryRosterEntry.objects.filter(request=join).exists()


def view(harness, principal, **values):
    """The worklist's rows for ``principal``, every stage, by request id."""
    query = WorklistQuery.parse({"stage": "all"} | values)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        result = read_rows(harness.campaign.pk, query, principal)
    return {row["id"]: row for row in result["rows"]}


def test_accept_ignore_and_back_to_review(response_service):
    """Staff decide in one step and undo it; reopening an ignored one takes
    an optional note (#1889), and undoing Entered by hand, which keeps the
    Accept, needs one (#1840)."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    join, leave = requests()
    notice = decide(harness, staff, "accept", join, note="Called them")
    assert notice == f"request {join.pk} accepted. Now at To enter by hand."
    assert (join.state, join.outcome, join.version) == ("resolved", "joined", 2)
    revision = MinistryWorkflowRevision.objects.get(request=join, expected_version=1)
    assert revision.decision_note == "Called them"
    decide(harness, staff, "ignore", leave)
    assert (leave.state, leave.outcome) == ("resolved", "declined")
    rows = view(harness, staff)
    assert rows[str(join.pk)]["placement"].stage is Stage.TO_ENTER_BY_HAND
    assert rows[str(leave.pk)]["placement"].stage is Stage.IGNORED
    assert rows[str(leave.pk)]["decision_label"] == "Ignored: Stayed in the Ministry"
    # Reopening the ignored request takes an optional note (#1889).
    decide(harness, staff, "back_to_review", leave)
    assert (leave.state, leave.outcome) == ("in_progress", None)
    assert leave.resolved_at is None
    decide(harness, staff, "ignore", leave)
    decide(harness, staff, "back_to_review", leave, note="Asked again by phone")
    assert (leave.state, leave.outcome) == ("in_progress", None)
    revision = MinistryWorkflowRevision.objects.filter(request=leave).latest(
        "expected_version"
    )
    assert revision.decision_note == "Asked again by phone"
    # Entered by hand ticks the accepted join; Back to review undoes the
    # tick, with a note, back to To enter by hand.
    decide(harness, staff, "entered_by_hand", join)
    assert MinistryRosterEntry.objects.get(request=join).entered
    assert view(harness, staff)[str(join.pk)]["placement"].stage is (
        Stage.ENTERED_BY_HAND
    )
    with pytest.raises(ValueError, match="needs a note"):
        decide(harness, staff, "back_to_review", join)
    decide(harness, staff, "back_to_review", join, note="Not typed yet")
    assert (join.state, join.outcome) == ("resolved", "joined")
    assert view(harness, staff)[str(join.pk)]["placement"].stage is (
        Stage.TO_ENTER_BY_HAND
    )
    # A decision on a version someone else moved is stale; nothing is written.
    stale = MinistryRequest.objects.get(pk=leave.pk)
    stale.version = 1
    with pytest.raises(StaleDecision):
        decide(harness, staff, "accept", stale)
    # Accept, two Ignores, two reopenings and the undo of Entered by hand.
    assert MinistryWorkflowRevision.objects.count() == 6


def test_a_leader_s_accept_names_no_stage(response_service):
    """A leader's list shows an accepted request as Accepted, never To enter by
    hand, which is Staff's work (#4460); an Ignore leaves nothing to do."""
    harness = setup(response_service)
    lead = actor(harness, {"ministry_leader"}, (9,))
    join, leave = requests()
    assert decide(harness, lead, "accept", join) == f"request {join.pk} accepted."
    staff = actor(harness, {"staff"}, ())
    assert decide(harness, staff, "ignore", leave) == f"request {leave.pk} ignored."


def test_bulk_decisions_are_all_or_none(response_service):
    """A bulk Accept records one revision a request and one bulk event; a
    stale row refuses the whole batch."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    join, leave = requests()
    stale = MinistryRequest.objects.get(pk=leave.pk)
    stale.version = 7
    with pytest.raises(StaleDecision):
        decide(harness, staff, "accept", join, stale)
    assert MinistryWorkflowRevision.objects.count() == 0
    key = uuid4()
    assert decide(harness, staff, "accept", join, leave, key=key) == (
        "2 requests accepted. Now at To enter by hand."
    )
    assert (join.outcome, leave.outcome) == ("joined", "leave_confirmed")
    assert (
        AuditEvent.objects.filter(event_type="ministry_followup_bulk_applied").count()
        == 1
    )
    # The same post again replays: nothing more is written.
    join.version, leave.version = 1, 1
    decide(harness, staff, "accept", join, leave, key=key)
    assert MinistryWorkflowRevision.objects.count() == 2


def test_a_bulk_decision_loads_its_reader_once_and_refuses_any_out_of_scope(
    response_service, monkeypatch
):
    """The same loads for two Ministries as for one (#4236); a leader of one of
    them is refused both, whichever it is, and nothing is recorded."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    leaders = [actor(harness, {"ministry_leader"}, (duid,)) for duid in (9, 4)]
    join, leave = requests()
    for principal in leaders:
        with pytest.raises(PermissionError):
            decide(harness, principal, "accept", join, leave)
    assert MinistryWorkflowRevision.objects.count() == 0
    loads, real = [], followup.current_principal

    def counted(store, actor_id):
        """Note each reload of the reader for the Ministries' check."""
        loads.append(actor_id)
        return real(store, actor_id)

    monkeypatch.setattr(followup, "current_principal", counted)
    decide(harness, staff, "accept", join, leave)
    assert loads == [staff.identity]
    # One at a time, its undo too.
    decide(harness, staff, "back_to_review", join)
    assert loads == [staff.identity] * 2
    assert (join.state, leave.outcome) == ("in_progress", "leave_confirmed")


def test_edit_moves_the_request_into_another_leaders_scope(response_service):
    """Staff edit a join into Ministry 4: its leaders now see and decide it;
    the Food pantry leader no longer sees it (#2331)."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    pantry = actor(harness, {"ministry_leader"}, (9,))
    fours = actor(harness, {"ministry_leader"}, (4,))
    join, _leave = requests()
    with pytest.raises(ValueError):
        decide(harness, staff, "edit", join, fields={"value": ["9"]})
    with pytest.raises(ValueError):
        decide(harness, staff, "edit", join, fields={"value": ["77"]})
    # Member 3 still has a current request about Ministry 4 (the leave), so
    # a second one carrying it forward is refused, in Python and in SQL.
    with pytest.raises(DecisionRefusal) as refused:
        decide(harness, staff, "edit", join, fields={"value": ["4"]})
    assert refused.value.code == "edit_exists"
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="not valid for this request"),
        work_transaction(),
    ):
        MinistryWorkflowRevision.objects.create(
            request=join,
            actor_id=staff.identity,
            request_key=uuid4(),
            expected_version=join.version,
            state="resolved",
            outcome="joined",
            reviewed_ministry_duid=4,
        )
    join = withdraw_leave(harness)
    drawn, edit_key, four = join.version, uuid4(), {"value": ["4"]}
    notice = decide(harness, staff, "edit", join, fields=four, key=edit_key)
    assert (join.state, join.outcome, join.reviewed_ministry_duid) == (
        "resolved",
        "joined",
        4,
    )
    edited = view(harness, fours)[str(join.pk)]
    assert edited["placement"].decision is Decision.ACCEPTED_EDITED
    assert edited["stage"] == "accepted"
    assert edited["stage_label"] == "Accepted (edited)"
    # It belongs to Ministry 4 alone now, its Ministry in force (#2331).
    assert str(join.pk) not in view(harness, pantry)
    # The edited request still holds Food pantry, so no second request
    # about it can be added (Back to review would return it there).
    added = {
        "value_member": ["3"],
        "value_ministry": ["9"],
        "value_action": ["join"],
        "value_in_place_of": [""],
    }
    with pytest.raises(DecisionRefusal) as refused:
        decide(harness, staff, "add", fields=added)
    assert refused.value.code == "add_exists"
    # The Food pantry leader may no longer decide it; Ministry 4's may.
    with pytest.raises(PermissionError):
        decide(harness, pantry, "back_to_review", join)
    key = uuid4()
    first = decide(harness, fours, "back_to_review", join, key=key)
    assert (join.state, join.reviewed_ministry_duid) == ("in_progress", None)
    assert str(join.pk) not in view(harness, fours)
    # Back with Food pantry, the request is outside the Ministry 4 leader's
    # scope; their retry of the same post is a replay, not a denial, and a
    # second, outdated post from them is stale.
    count = MinistryWorkflowRevision.objects.count()
    join.version -= 1
    assert decide(harness, fours, "back_to_review", join, key=key) == first
    # The same key with another decision or note never reads as saved (#3841).
    join.version -= 1
    for action, note in (("accept", ""), ("ignore", ""), ("back_to_review", "No")):
        with pytest.raises(ValueError, match="already bound"):
            decide(harness, fours, action, join, note=note, key=key)
    with pytest.raises(StaleDecision):
        decide(harness, fours, "accept", join)
    # On the request's current version, it is simply not theirs any more.
    join.refresh_from_db()
    with pytest.raises(PermissionError):
        decide(harness, fours, "accept", join)
    # The Edit repeated, though the request is no longer edited, gets its first
    # notice; its key with another Ministry or decision is refused (#3841).
    join.version = drawn
    again = decide(harness, staff, "edit", join, fields=four, key=edit_key)
    assert again == notice
    join.version = drawn
    for action, fields in (("edit", {"value": ["9"]}), ("accept", {})):
        with pytest.raises(ValueError, match="already bound"):
            decide(harness, staff, action, join, fields=fields, key=edit_key)
    assert MinistryWorkflowRevision.objects.count() == count


def test_a_leader_edits_only_into_a_ministry_they_lead(response_service):
    """A leader of Food pantry alone cannot move a request to Ministry 4; one
    who leads both can, and the SQL guard refuses the same shortcut."""
    harness = setup(response_service)
    pantry = actor(harness, {"ministry_leader"}, (9,))
    both = actor(harness, {"ministry_leader"}, (4, 9))
    join, _leave = requests()
    with pytest.raises(PermissionError):
        decide(harness, pantry, "edit", join, fields={"value": ["4"]})
    assert MinistryWorkflowRevision.objects.count() == 0
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="not valid for this request"),
        work_transaction(),
    ):
        MinistryWorkflowRevision.objects.create(
            request=join,
            actor_id=pantry.identity,
            request_key=uuid4(),
            expected_version=join.version,
            state="resolved",
            outcome="joined",
            reviewed_ministry_duid=4,
        )
    join = withdraw_leave(harness)
    decide(harness, both, "edit", join, fields={"value": ["4"]})
    assert join.reviewed_ministry_duid == 4
    # Ministry requests' To enter by hand row names the Ministry to enter:
    # the edited one.
    from parishkit.stewardship.reports.ministry_contacts import current_ministry
    from parishkit.stewardship.reports.ministry_worklist import WorklistQuery, read_rows

    staff = actor(harness, {"staff"}, ())
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        rows = read_rows(harness.campaign.pk, WorklistQuery(), staff)["rows"]
    (row,) = [found for found in rows if found["id"] == str(join.pk)]
    assert row["stage"] == "to_enter_by_hand"
    assert (current_ministry(row), row["reviewed_ministry_name"]) == (4, "Choir")


def test_replays_and_a_family_answer_after_back_to_review(response_service):
    """Posting the same Back to review again replays it; a request sent back to
    review is open again, and the Family's next answer leaves it as it is."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    join, leave = requests()
    decide(harness, staff, "accept", join)
    key = uuid4()
    decide(harness, staff, "back_to_review", join, key=key)
    assert join.state == "in_progress"
    count = MinistryWorkflowRevision.objects.count()
    join.version -= 1
    decide(harness, staff, "back_to_review", join, key=key)
    assert MinistryWorkflowRevision.objects.count() == count
    kept = withdraw_leave(harness)
    assert (kept.pk, kept.state) == (join.pk, "in_progress")
    # A leader never inserts a parish-added request, even straight in SQL.
    pantry = actor(harness, {"ministry_leader"}, (9,))
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="parish adds needs Staff"),
        work_transaction(),
    ):
        MinistryRequest.objects.create(
            submission=kept.submission,
            entity_kind="member",
            entity_key="3",
            ministry_duid=4,
            action="join",
            state="new",
            actor_id=pantry.identity,
            parish_added=True,
        )


def test_the_sql_guard_refuses_unpaired_reopens(response_service):
    """Directly, the revision guard admits a reopen with no note of an
    ignored request (#1889) and refuses a withdrawal of a Family's
    request."""

    class Admitted(Exception):
        """Rolls back a write the guard admitted."""

    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    join, _leave = requests()
    decide(harness, staff, "ignore", join)
    base = dict(
        request=join,
        actor_id=staff.identity,
        request_key=uuid4(),
        expected_version=join.version,
    )
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        # The guard is a BEFORE INSERT trigger, so the row is admitted once
        # create returns; raising then rolls it back unrecorded.
        with pytest.raises(Admitted), work_transaction():
            MinistryWorkflowRevision.objects.create(
                **(base | dict(state="in_progress", decision_note=""))
            )
            raise Admitted
        with (
            pytest.raises(DatabaseError, match="not valid for this request"),
            work_transaction(),
        ):
            MinistryWorkflowRevision.objects.create(
                **(base | dict(state="cancelled", decision_note="Withdraw it"))
            )


def test_staff_add_a_request_in_place_of_an_ignored_one(response_service):
    """Add puts an accepted request on the Family's latest response, named in
    place of the ignored one; a replay writes nothing more, a second Add is
    refused, and Back to review returns it to To review (#2173)."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    pantry = actor(harness, {"ministry_leader"}, (9,))
    join, leave = requests()
    decide(harness, staff, "ignore", join)
    fields = {
        "value_member": ["3"],
        "value_ministry": ["4"],
        "value_action": ["join"],
        "value_in_place_of": [str(join.pk)],
    }
    # Member 3 still has a current request for Ministry 4 (the leave).
    with pytest.raises(DecisionRefusal) as refused:
        decide(harness, staff, "add", fields=fields)
    assert refused.value.code == "add_exists"
    for wrong, code in (("999999", "add_no_response"), ("abc", "add_member")):
        with pytest.raises(DecisionRefusal) as refused:
            decide(harness, staff, "add", fields=fields | {"value_member": [wrong]})
        assert refused.value.code == code
    with pytest.raises(PermissionError):
        decide(harness, pantry, "add", fields=fields)
    # The Family answers again without the leave, which withdraws it.
    form = revisit(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"] = {"join": [], "leave": []}
    latest = respond(harness, form, answers)
    leave.refresh_from_db()
    assert leave.state == "cancelled"
    # Only an ignored request of the same Member can be replaced, never
    # one the Family withdrew.
    with pytest.raises(DecisionRefusal) as refused:
        decide(
            harness,
            staff,
            "add",
            fields=fields | {"value_in_place_of": [str(leave.pk)]},
        )
    assert refused.value.code == "add_in_place_of"
    key = uuid4()
    assert decide(harness, staff, "add", fields=fields, key=key).endswith(" added.")
    added = MinistryRequest.objects.get(parish_added=True)
    assert (added.submission_id, added.entity_key, added.ministry_duid) == (
        latest.pk,
        "3",
        4,
    )
    assert (added.state, added.outcome, added.added_in_place_of_id) == (
        "resolved",
        "joined",
        join.pk,
    )
    assert added.actor_id == staff.identity
    row = view(harness, staff)[str(added.pk)]
    assert row["placement"].stage is Stage.TO_ENTER_BY_HAND
    assert row["placement"].decision is Decision.ADDED
    # A replay writes nothing more; another Add is refused.
    count = MinistryRequest.objects.count()
    assert decide(harness, staff, "add", fields=fields, key=key).endswith(
        "was already added."
    )
    with pytest.raises(DecisionRefusal) as refused:
        decide(harness, staff, "add", fields=fields)
    assert refused.value.code == "add_exists"
    assert MinistryRequest.objects.count() == count
    # Back to review returns an added request to To review, still listed
    # with the parish's value (#2173); the same post replays.
    key = uuid4()
    decide(harness, staff, "back_to_review", added, key=key)
    assert (added.state, added.outcome) == ("in_progress", None)
    row = drawn_at(harness, staff, "all")[str(added.pk)]
    assert row["placement"].stage is Stage.TO_REVIEW
    assert row["family_answer"] == ""
    assert row["reviewer_value"].startswith("Join ")
    added.version -= 1
    decide(harness, staff, "back_to_review", added, key=key)
    added.refresh_from_db()
    assert added.state == "in_progress"
    # Still current, so it cannot be added a second time.
    with pytest.raises(DecisionRefusal) as refused:
        decide(harness, staff, "add", fields=fields)
    assert refused.value.code == "add_exists"


def added_request(harness, staff):
    """Member 3's leave of Ministry 4 (the Member is in it), added by
    ``staff`` and accepted.

    The Family first answers again without its own leave of Ministry 4,
    which withdraws it, so the Member has no current request for that
    Ministry.
    """
    form = revisit(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"] = {"join": [9], "leave": []}
    respond(harness, form, answers)
    fields = {
        "value_member": ["3"],
        "value_ministry": ["4"],
        "value_action": ["leave"],
    }
    decide(harness, staff, "add", fields=fields)
    return MinistryRequest.objects.get(parish_added=True)


def test_ignore_drops_an_added_request_and_is_reversible(response_service):
    """Staff drop an added request with Ignore once it is back To review: it
    is Ignored, keeps the parish's value, and choosing Ignore again (Back to
    review) returns it to To review, as for a Family's request (#2173)."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    added = added_request(harness, staff)
    decide(harness, staff, "back_to_review", added)
    decide(harness, staff, "ignore", added)
    assert (added.state, added.outcome) == ("resolved", "declined")
    row = drawn_at(harness, staff, "all")[str(added.pk)]
    assert row["placement"].stage is Stage.IGNORED
    assert row["family_answer"] == ""
    assert row["reviewer_value"].startswith("Leave ")
    decide(harness, staff, "back_to_review", added)
    assert (added.state, added.outcome) == ("in_progress", None)
    assert view(harness, staff)[str(added.pk)]["placement"].stage is Stage.TO_REVIEW
    # Accepted again, it reads Added by the parish once more.
    decide(harness, staff, "accept", added)
    assert view(harness, staff)[str(added.pk)]["placement"].decision is Decision.ADDED
    # No revision withdraws an added request, even straight in SQL.
    with (
        task_login(ServiceRole.WEB, exact=True, reconnect=True),
        pytest.raises(DatabaseError, match="not valid for this request"),
        work_transaction(),
    ):
        MinistryWorkflowRevision.objects.create(
            request=added,
            actor_id=staff.identity,
            request_key=uuid4(),
            expected_version=added.version,
            state="cancelled",
            decision_note="Withdraw it",
        )


def test_the_family_never_withdraws_or_replaces_an_added_request(response_service):
    """An added request back To review that the Family unticks stays To
    review, with the row saying so; an Ignored one the Family chooses again
    stays Ignored, under History, and the Family's new request is listed
    (#2173, #2180)."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    added = added_request(harness, staff)
    decide(harness, staff, "back_to_review", added)
    form = revisit(harness)
    answers = answers_for(form)
    assert 4 in answers["ministries"]["members"]["3"]["leave"]
    answers["ministries"]["members"]["3"]["leave"].remove(4)
    respond(harness, form, answers)
    added.refresh_from_db()
    assert added.state == "in_progress"
    row = drawn_at(harness, staff, "all")[str(added.pk)]
    assert row["placement"].stage is Stage.TO_REVIEW
    assert "Family chose to continue" in row["decision_label"]
    # Ignored, it is shown as the roster has it; chosen again, the Family
    # makes a request of its own.
    decide(harness, staff, "ignore", added)
    form = revisit(harness)
    answers = answers_for(form)
    assert 4 not in answers["ministries"]["members"]["3"]["leave"]
    answers["ministries"]["members"]["3"]["leave"].append(4)
    respond(harness, form, answers)
    added.refresh_from_db()
    assert (added.state, added.outcome) == ("resolved", "declined")
    family = MinistryRequest.objects.get(
        ministry_duid=4, action="leave", parish_added=False, state="new"
    )
    # The Family's request, the latest for the Member and Ministry, is the
    # one the stages list; the Ignored one is listed under History (#2180).
    rows = drawn_at(harness, staff, "all")
    assert str(added.pk) not in rows
    assert rows[str(family.pk)]["placement"].stage is Stage.TO_REVIEW
    past = drawn_at(harness, staff, "history")[str(added.pk)]
    assert past["decision_label"] == "Replaced by a later response"
    assert not past["icons"]


# A response stored before the reviewed Family form (#1705), when ticking a
# decided join again made no request.
@pytest.mark.usefixtures("earlier_rule")
def test_family_asked_again_is_still_told(response_service, monkeypatch):
    """The decided request keeps its decision and its row says when they asked."""
    from parishkit.stewardship.responses import submission

    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    join, _leave = requests()
    monkeypatch.setattr(submission, "change_ministry_requests", lambda *_: None)
    decide(harness, staff, "ignore", join)
    before = MinistryRequest.objects.count()
    form = revisit(harness)
    answers = answers_for(form)
    answers["ministries"]["members"]["3"] = {"join": [9], "leave": []}
    respond(harness, form, answers)
    assert MinistryRequest.objects.filter(ministry_duid=9).count() == 1
    assert MinistryRequest.objects.count() == before
    join.refresh_from_db()
    assert (join.state, join.outcome) == ("resolved", "declined")
    query = WorklistQuery.parse({"stage": "ignored"})
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        result = read_rows(harness.campaign.pk, query, staff)
        context = worklist_context(
            harness.campaign.pk,
            query,
            staff,
            result,
            token="",
            mutable=True,
            action="/admin/reports/ministries/",
        )
    (row,) = [r for r in context["worklist"].rows if r["id"] == str(join.pk)]
    assert "Family asked again" in row["decision_label"]


def test_the_page_records_a_decision_in_place(response_service, google):
    """The worklist page posts a decision to itself and answers with the page
    redrawn, its notice saying what was recorded."""
    harness = setup(response_service)
    browser, head, _, _ = leader(harness, google)
    join, leave = requests()
    route = reverse("admin:ministry_report")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        response, body = get(browser, route)
        assert response.status_code == 200
        assert b"Ministry requests to review" in body
        assert f'id="requests-row-{join.pk}"'.encode() in body
        assert str(leave.pk).encode() not in body
        assert b"Follow-up progress" not in body
        assert b'name="decide" value="add"' not in body
        # The button's own fields, whatever their order, posted as drawn: the
        # stage its reader saw is one of them (#3752).
        row = body.decode().split(f'id="requests-row-{join.pk}"')[1]
        button = re.search(
            r'<button[^>]*data-row-action="accept"[^>]*>', row.split("</tr>")[0]
        )[0]
        drawn = dict(
            parse_qsl(unescape(re.search(r'data-confirm-with="([^"]+)"', button)[1]))
        )
        assert (drawn["decide"], drawn["version"]) == ("accept", "1")
        assert drawn["seen_stage"] == "to_review"
        response, body = search(
            browser,
            route,
            {
                "stage": "to_review",
                "search": "",
                "ministry": "",
                "kind": "any",
                "members": "current",
                "page": "1",
                "size": "50",
                "sort": "newest",
                "item": str(join.pk),
                "note": "",
            }
            | drawn,
        )
    assert response.status_code == 200
    assert b"accepted." in body
    join.refresh_from_db()
    assert (join.state, join.outcome) == ("resolved", "joined")
    assert MinistryWorkflowRevision.objects.get(request=join).actor_id == head


def test_history_lists_past_requests_in_each_readers_scope(response_service):
    """Stage History (#2180) lists the superseded and cancelled requests,
    read-only; a leader's only for the Ministries that leader leads. Every
    stage leaves them out."""
    harness = setup(response_service)
    staff = actor(harness, {"staff"}, ())
    pantry = actor(harness, {"ministry_leader"}, (9,))
    join, leave = requests()
    # The join is ignored; the Family answers again choosing it once more,
    # which replaces it with a new request (superseded), and without the
    # leave of Ministry 4, which withdraws it (cancelled).
    decide(harness, staff, "ignore", join)
    successor = withdraw_leave(harness)
    join.refresh_from_db()
    leave.refresh_from_db()
    assert (join.state, leave.state) == ("superseded", "cancelled")
    staff_rows = drawn_at(harness, staff, "history")
    assert set(staff_rows) == {str(join.pk), str(leave.pk)}
    assert staff_rows[str(join.pk)]["decision_label"] == "Replaced by Family"
    assert staff_rows[str(leave.pk)]["decision_label"] == "Withdrawn by Family"
    assert all(not row["icons"] for row in staff_rows.values())
    assert set(drawn_at(harness, pantry, "history")) == {str(join.pk)}
    every = drawn_at(harness, staff, "all")
    assert str(successor.pk) in every
    assert not {str(join.pk), str(leave.pk)} & set(every)
    choices = dict(stage_choices_of(harness, staff))
    assert choices["history"] == "History (2)"
    assert dict(stage_choices_of(harness, pantry))["history"] == "History (1)"


def drawn_at(harness, principal, stage):
    """The worklist page's drawn rows at ``stage`` for ``principal``, by id."""
    return {
        row["id"]: row for row in context_at(harness, principal, stage)["worklist"].rows
    }


def stage_choices_of(harness, principal):
    """The Stage filter's (value, label) choices ``principal`` is offered."""
    return context_at(harness, principal, "to_review")["worklist"].stage_choices


def context_at(harness, principal, stage):
    """The worklist page's context at ``stage`` for ``principal``."""
    query = WorklistQuery.parse({"stage": stage})
    with task_login(ServiceRole.WEB, exact=True, reconnect=True), transaction.atomic():
        result = read_rows(harness.campaign.pk, query, principal)
        return worklist_context(
            harness.campaign.pk,
            query,
            principal,
            result,
            token="",
            mutable=True,
            action="/admin/reports/ministries/",
        )
