"""A census answer taken back after Staff entered it (#3281; migration 0244).

A Family answers, Staff type the answer into ParishSoft and mark it Entered by
hand, and before a refresh reads it the Family sets the field back to the value
ParishSoft still shows. That answer is a change To review beside the entered
one, so that the next refresh never confirms the value the Family took back.
Every step is a real one: forms and submits on the restricted web login,
decisions through the review service and refreshes on the worker login.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.reports.census_changes import (
    ROWS,
    addition_rows,
    census_rows,
    export_rows,
    link_additions,
)
from parishkit.stewardship.reports.census_worklist import worklist_rows
from parishkit.stewardship.reports.hub_actions import census_worklist
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.reports.timeline_reviews import read_reviews
from parishkit.stewardship.responses import proposals
from parishkit.stewardship.responses.models import (
    CensusAddition,
    ProposedChange,
    Submission,
)
from parishkit.stewardship.responses.publication import (
    MEMBER_CONTACT_FIELDS,
    Outcome,
    plan_entity,
)

from ..census_factory import address
from ..policy_factory import address as rule
from .campaign_builders import change
from .earlier_guards import definition_before
from .response_builders import (
    activate_response_service,
    answers_for,
    ministry_source,
    post,
    respond,
    start,
)
from .role_grants import web_login
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_census_add_page_postgresql import worklist
from .test_census_additions_postgresql import add
from .test_census_pipeline_review_postgresql import decide, mark
from .test_census_review_postgresql import fresh
from .test_ministry_responses_postgresql import revisit
from .test_policy_postgresql import user
from .test_publication_plans_postgresql import confirm, forge, owner, plan, writing
from .test_publication_worker_postgresql import FakeGateway, run
from .test_refresh_checks_postgresql import checks
from .test_review_work_postgresql import principal_of
from .test_reviewed_form_postgresql import (
    again,
    drawn_before_the_release,
    household_field,
    member_field,
)

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = (
    Path(__file__).resolve().parents[3] / "src/parishkit/stewardship/schema/migrations"
)
FROZEN = (MIGRATIONS / "0244_census_taken_back.sql").read_text(encoding="utf-8")
GUARD = "stewardship_response_derived_guard_v1"
READING = "stewardship_census_entry_taken_back_v1"
HELD = "ParishSoft already holds this value."
CHANGE = "Check ParishSoft and correct it if needed."
OLD, NEW, THIRD = (address(line1=f"{n} Elm St", postal_code="40000") for n in (1, 2, 3))
# Each field with ParishSoft's value and the Family's, in each direction, and a
# third value where one can be typed.
CASES = {
    "prefix changed": ("prefix", "Mr.", "Dr.", "Rev."),
    "prefix removed": ("prefix", "Mr.", None, "Rev."),
    "address changed": ("home_address", OLD, NEW, THIRD),
    "address given": ("home_address", None, NEW, THIRD),
    "address removed": ("home_address", OLD, None, THIRD),
    "opted out": ("email_opt_out", False, True, None),
    "opted in": ("email_opt_out", True, False, None),
}
ONE_EACH = ("prefix changed", "address changed", "opted out")
# Member 3's fields used here, by their ParishSoft name. An update run writes a
# nickname; a prefix is entered by hand.
MEMBER_FIELDS = {"prefix": "salutation", "nickname": "nickName"}


@dataclass
class Case:
    """One field of Family 1 (or its Member 3) and the steps taken on it."""

    harness: object
    field: str
    old: object
    new: object
    third: object
    staff: object = None

    @property
    def member(self):
        """Whether the field is Member 3's."""
        return self.field in MEMBER_FIELDS

    def refresh(self, value):
        """A full refresh, on the worker login, that reads ``value``."""
        self.finish(self.read(value))

    def read(self, value):
        """Start a full refresh that has read ``value``; give it to ``finish``."""
        data = ministry_source()
        if self.member:
            data.members[3][MEMBER_FIELDS[self.field]] = value
        elif self.field == "email_opt_out":
            data.families[1]["sendNoMail"] = value
        else:
            for name in [name for name in data.families[1] if "primary" in name]:
                del data.families[1][name]
            parts = value or {}
            data.families[1].update(
                primaryAddress1=parts.get("line1"),
                primaryCity=parts.get("city"),
                primaryState=parts.get("region"),
                primaryPostalCode=parts.get("postal_code"),
            )
        return prepare(data)

    def finish(self, started):
        """Promote what ``read`` started."""
        with task_login(ServiceRole.WORKER, exact=True):
            promote(*started, self.harness.campaign, self.harness.rings)

    def answering(self, value):
        """A change of the form's answers that gives the field ``value``."""

        def give(answers):
            if self.member:
                answers["members"]["3"][self.field] = value or ""
            else:
                blank = address(**dict.fromkeys(OLD, ""))
                answers["family"][self.field] = (
                    blank if value is None and self.field == "home_address" else value
                )

        return give

    def answer(self, value):
        """The Family signs in and submits ``value``; its newest change."""
        again(self.harness, self.answering(value))
        return self.changes()[-1]

    def leave(self):
        """The Family signs in and submits the form as drawn; the field drawn."""
        form, _ = again(self.harness)
        return self.drawn(form)

    def drawn(self, form):
        """The field of a form payload."""
        read = member_field if self.member else household_field
        return read(form, self.field)

    def changes(self):
        """The field's changes, oldest first."""
        return list(
            ProposedChange.objects.filter(field=self.field).order_by(
                "submission__family_version"
            )
        )

    def rows(self):
        """Census changes' rows of the field, by change id, as web reads them."""
        campaign = self.harness.campaign.pk
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            scope = counted_now(campaign)
            found = census_rows(campaign, scope=scope)
            added = addition_rows(campaign, scope=scope)
        link_additions(found, added)
        return {
            row["id"]: row
            for row in worklist_rows(found + added)
            if row["field"] == self.field
        }

    def row(self, proposal):
        """One change's row."""
        return self.rows()[str(proposal.pk)]

    def enter(self, proposal):
        """Staff accept ``proposal`` and mark it Entered by hand."""
        mark(self.harness, self.staff, [proposal])


def begin(harness, name, *, live=True):
    """Set up ``CASES[name]``, or the ``Case`` given: ParishSoft's value read, a
    Staff member and, when ``live``, the campaign active; otherwise its Testing
    rehearsal."""
    case = name if isinstance(name, Case) else Case(harness, *CASES[name])
    start(harness)
    case.refresh(case.old)
    if live:
        case.harness = activate_response_service(harness)
    admin = user("admin@example.org")
    store = case.harness.service.store
    item = {"operation": "add", "section": "login_rules"}
    change(
        store,
        store.active(),
        admin.pk,
        [item | rule("staff@example.org", ("staff",))],
    )
    case.staff = user("staff@example.org").pk
    return case


def words(value):
    """The entered value as a note names it."""
    if value is None:
        return "(blank)"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return value if isinstance(value, str) else None


def noted(row, case, *, then=CHANGE):
    """Whether a change's row says which entered value the Family took back,
    and ``then`` what to do: change it in ParishSoft, or nothing (``HELD``)."""
    start, _, value = row["stage_note"].partition(": ")
    expected = words(case.new) or "2 Elm St, "
    return (
        start == "Withdrawn by the Family after it was entered"
        and value.startswith(expected)
        and value.endswith(then or expected.removesuffix(".") + ".")
        and value.count("ParishSoft") == bool(then)
    )


# --- The Family takes an entered answer back ---------------------------------


@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
@pytest.mark.parametrize("name", CASES)
def test_the_answer_is_a_change_to_review_and_the_entry_is_never_confirmed(
    response_service, name, live
):
    """The whole path: both rows say so, a refresh that reads the entered value
    confirms nothing, and Staff put the old value back and have it confirmed."""
    case = begin(response_service, name, live=live)
    first = case.answer(case.new)
    case.enter(first)
    assert case.row(first)["stage_note"] == ""
    back = case.answer(case.old)
    entered = fresh(first)
    assert back.pk != first.pk and entered.execution == "resolved_external"
    assert (back.decision, back.execution, back.handling) == (
        "unreviewed",
        "pending",
        "manual",
    )
    row = case.row(back)
    assert row["stage"] == Stage.TO_REVIEW and noted(row, case)
    assert not row["now_in_question"]
    earlier = case.row(first)
    assert earlier["stage"] == Stage.ENTERED_BY_HAND
    assert earlier["stage_note"] == "Withdrawn by the Family after it was entered."

    case.refresh(case.new)
    assert checks(proposal=first) == []
    assert case.row(first)["stage"] == Stage.ENTERED_BY_HAND
    back = fresh(back)
    assert (back.execution, back.decision) == ("pending", "unreviewed")
    row = case.row(back)
    assert row["stage"] == Stage.TO_REVIEW and noted(row, case)
    assert row["now_in_question"]
    assert row["parishsoft_now"] != row["family_answer"]
    # The Family still sees its own answer, and leaving it changes nothing.
    drawn = case.leave()
    assert drawn["changed"] and not drawn["conflict"]
    assert len(case.changes()) == 2

    decide(case.harness, case.staff, [back], "accept")
    row = case.row(back)
    assert row["stage"] == Stage.TO_ENTER_BY_HAND and noted(row, case)
    case.enter(back)
    assert case.row(back)["stage_note"] == ""
    case.refresh(case.old)
    assert checks(proposal=back) == ["confirmed"]
    assert case.row(back)["stage"] == Stage.CONFIRMED
    drawn = case.leave()
    assert not drawn["changed"]
    assert len(case.changes()) == 2


def test_a_member_field_that_had_no_value(response_service):
    """A blank is stored as null where ParishSoft has no value and as an empty
    text where it has one. They are one value (#3327), so the same blank sent
    again after the refresh keeps the change, as any answer left as drawn."""
    case = Case(response_service, "prefix", None, "Dr.", "Rev.")
    begin(response_service, case)
    first = case.answer("Dr.")
    case.enter(first)
    back = case.answer(None)
    assert noted(case.row(back), case)
    case.leave()
    assert len(case.changes()) == 2
    case.refresh("Dr.")
    assert checks(proposal=first) == []
    drawn = case.leave()
    assert (drawn["value"], drawn["changed"], drawn["conflict"]) == ("", True, False)
    assert [row.pk for row in case.changes()] == [first.pk, back.pk]
    assert fresh(back).execution == "pending"
    row = case.row(back)
    assert row["stage"] == Stage.TO_REVIEW and noted(row, case)
    case.enter(back)
    case.refresh(None)
    assert checks(proposal=back) == ["confirmed"]


@pytest.mark.parametrize("name", ONE_EACH)
def test_a_refresh_that_reads_the_old_value_says_parishsoft_holds_it(
    response_service, name
):
    """Nobody typed the value, or it was put back: the row stays To review
    (strict phase order) and now says there is nothing to type."""
    case = begin(response_service, name)
    first = case.answer(case.new)
    case.enter(first)
    back = case.answer(case.old)
    case.refresh(case.old)
    row = case.row(back)
    assert row["stage"] == Stage.TO_REVIEW and noted(row, case, then=HELD)
    assert checks(proposal=first) == []


@pytest.mark.parametrize("name", ["prefix changed", "address changed"])
def test_a_refresh_that_reads_a_third_value_keeps_the_row_to_review(
    response_service, name
):
    """Neither the entered value nor the answer: Staff see it and decide."""
    case = begin(response_service, name)
    case.enter(case.answer(case.new))
    back = case.answer(case.old)
    case.refresh(case.third)
    row = case.row(back)
    assert row["stage"] == Stage.TO_REVIEW and noted(row, case)
    assert row["now_in_question"] and row["parishsoft_now"]


@pytest.mark.parametrize("name", ["prefix changed", "address changed"])
def test_a_mistyped_entry_the_family_then_agrees_with(response_service, name):
    """Entered incorrectly asks Staff to correct ParishSoft. A Family that
    answers with ParishSoft's value instead must not be overruled."""
    case = begin(response_service, name)
    first = case.answer(case.new)
    case.enter(first)
    case.refresh(case.third)
    if case.member:
        assert case.row(first)["stage"] == Stage.ENTERED_INCORRECTLY
    back = case.answer(case.third)
    assert back.pk != first.pk
    assert case.row(first)["stage"] == Stage.ENTERED_BY_HAND
    assert noted(case.row(back), case)


# --- The Family changes its mind again ---------------------------------------


@pytest.mark.parametrize("name", ONE_EACH)
def test_a_changed_mind_is_followed_each_time(response_service, name):
    """Back to the entered value, then to the old one again, all before a
    refresh: each answer replaces the last, and none is lost."""
    case = begin(response_service, name)
    first = case.answer(case.new)
    case.enter(first)
    second = case.answer(case.old)
    third = case.answer(case.new)
    assert fresh(second).superseded_by_id == third.pk
    assert case.row(third)["stage_note"] == ""
    fourth = case.answer(case.old)
    assert fresh(third).superseded_by_id == fourth.pk
    assert noted(case.row(fourth), case)
    assert [row.submission.family_version for row in case.changes()] == [1, 2, 3, 4]
    case.answer(case.new)
    case.refresh(case.new)
    assert HELD in case.row(case.changes()[-1])["stage_note"]


@pytest.mark.parametrize("name", ONE_EACH)
def test_the_same_answer_again_makes_no_second_change(response_service, name):
    """Submitted again before and after a decision and a refresh, the change
    keeps its stage and version."""
    case = begin(response_service, name)
    case.enter(case.answer(case.new))
    back = case.answer(case.old)
    for step in (None, "accept", "refresh"):
        if step == "accept":
            decide(case.harness, case.staff, [fresh(back)], "accept")
        elif step:
            case.refresh(case.new)
        before = fresh(back)
        case.answer(case.old)
        case.leave()
        assert len(case.changes()) == 2
        assert (fresh(back).version, fresh(back).decision) == (
            before.version,
            before.decision,
        )


@pytest.mark.parametrize("name", ONE_EACH)
def test_ignoring_the_answer_keeps_the_entry(response_service, name):
    """Staff decide that the entered value stands: the form then shows
    ParishSoft's value, and a submit that leaves it makes nothing."""
    case = begin(response_service, name)
    case.enter(case.answer(case.new))
    back = case.answer(case.old)
    decide(case.harness, case.staff, [back], "ignore")
    row = case.row(back)
    assert "after it was entered: " in row["stage_note"]
    assert CHANGE not in row["stage_note"] and not row["now_matches"]
    case.leave()
    case.refresh(case.new)
    assert not case.leave()["changed"]
    assert len(case.changes()) == 2
    assert fresh(back).decision == "ignored"


@pytest.mark.parametrize("name", ONE_EACH)
def test_an_undone_mark_still_counts(response_service, name):
    """Back to review undoes the mark in the portal only: the value may have
    been typed, so taking it back still reaches Staff."""
    case = begin(response_service, name)
    first = case.answer(case.new)
    case.enter(first)
    decide(case.harness, case.staff, [fresh(first)], "back_to_review", note="Wrong row")
    back = case.answer(case.old)
    assert fresh(first).superseded_by_id == back.pk
    assert noted(case.row(back), case)


def test_the_note_names_the_value_staff_entered(response_service):
    """An Edit's value is what was typed, even edited again after an undo."""
    case = begin(response_service, "prefix changed")
    first = case.answer("Dr.")
    decide(case.harness, case.staff, [first], "edit", value="Prof.")
    case.enter(fresh(first))
    decide(case.harness, case.staff, [fresh(first)], "back_to_review", note="Redo")
    decide(case.harness, case.staff, [fresh(first)], "back_to_review")
    decide(case.harness, case.staff, [fresh(first)], "edit", value="Sr.")
    back = case.answer("Mr.")
    assert case.row(back)["stage_note"].endswith(f"entered: Prof. {CHANGE}")


def test_an_automatic_field_is_put_back_by_hand(response_service):
    """Removing a nickname is By hand, as the API cannot clear one. Setting it
    back would be Automatic, but an update run writes only over the value the
    Family saw, which the entry replaced."""
    case = begin(response_service, "opted out")
    data = ministry_source()
    data.members[3]["nickName"] = "Bob"
    snapshot, claim = prepare(data)
    promote(snapshot, claim, case.harness.campaign, case.harness.rings)

    def nickname(value):
        """Submit Member 3's nickname as ``value``; its newest change."""
        again(
            case.harness, lambda answers: answers["members"]["3"].update(nickname=value)
        )
        return ProposedChange.objects.filter(field="nickname").latest("created_at")

    removed = nickname("")
    case.enter(removed)
    back = nickname("Bob")
    assert back.pk != removed.pk
    assert (removed.handling, back.handling) == ("manual", "manual")
    decide(case.harness, case.staff, [back], "accept")
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        rows = {row["id"]: row for row in census_rows(case.harness.campaign.pk)}
    row = rows[str(back.pk)]
    assert row["stage"] == Stage.TO_ENTER_BY_HAND
    assert row["entry_note"].endswith(f"entered: (blank). {CHANGE}")


def test_an_edit_back_to_the_old_value_leaves_nothing_to_take_back(response_service):
    """Staff entered ParishSoft's own value over the Family's, while the
    Family's form still showed its answer."""
    case = begin(response_service, "prefix changed")
    first = case.answer("Dr.")
    with web_login():
        form = revisit(case.harness)
    decide(case.harness, case.staff, [first], "edit", value="Mr.")
    case.enter(fresh(first))
    answers = answers_for(form)
    case.answering("Mr.")(answers)
    with web_login():
        respond(case.harness, form, answers)
    assert len(case.changes()) == 1


# --- What an update run wrote, and what a refresh really read ----------------


def nickname_case(harness):
    """Member 3's nickname, which an update run writes: "Bob" in ParishSoft."""
    return begin(harness, Case(harness, "nickname", "Bob", "Rob", "Robin"))


def update(case, proposal, *, step="run"):
    """Accept ``proposal`` and have an update run take it to ``step``.

    ``run`` writes it to ParishSoft, ``queued`` stops just before the write,
    ``confirmed`` before it is queued, and ``already`` is a preflight that finds
    ParishSoft holding it.
    """
    decide(case.harness, case.staff, [fresh(proposal)], "accept")
    row = fresh(proposal)
    admin = user("admin@example.org").pk
    if step == "already":
        found = writing(row, outcome=Outcome.ALREADY_IN_PARISHSOFT)
        plan(admin, [row], [found])
        return
    record = dict.fromkeys(MEMBER_CONTACT_FIELDS) | {
        "firstName": "Member",
        "lastName": "Example",
        "nickName": case.old,
    }
    planned = plan(
        admin, [row], [plan_entity(row.entity_kind, row.entity_key, [row], record)]
    )
    confirm(case.harness, admin, planned, forge(admin))
    if step == "confirmed":
        return
    if step == "queued":
        owner(
            "UPDATE stewardship_proposed_change SET execution='queued',"
            " version=version+1 WHERE id=%s",
            [row.pk],
        )
        return
    state = SimpleNamespace(plan=planned, gateway=FakeGateway({"3": record}))
    assert run(state).published == 1
    owner("UPDATE stewardship_source_lease SET external_deadline=NULL")


@pytest.mark.parametrize("reopened", [False, True], ids=["updated", "reopened"])
@pytest.mark.parametrize("step", ["run", "already"])
def test_a_value_an_update_run_wrote_counts_as_entered(
    response_service, step, reopened
):
    """Back to review writes nothing to ParishSoft, so the value is still there."""
    case = nickname_case(response_service)
    first = case.answer("Rob")
    update(case, first, step=step)
    assert fresh(first).execution == "published"
    if reopened:
        decide(case.harness, case.staff, [fresh(first)], "back_to_review", note="No")
        assert fresh(first).execution == "pending"
    back = case.answer("Bob")
    assert back.pk != first.pk and back.handling == "manual"
    assert noted(case.row(back), case)
    case.refresh("Rob")
    assert noted(case.row(back), case)


def test_a_change_being_written_at_the_submit_counts_as_entered(response_service):
    """The run leaves the replaced change alone, so nobody else would say that
    its write landed. The reading stays the same once the change is closed."""
    case = nickname_case(response_service)
    first = case.answer("Rob")
    update(case, first, step="queued")
    second = case.answer("Bob")
    assert fresh(first).superseded_by_id == second.pk
    assert noted(case.row(second), case)
    case.answer("Robin")
    fourth = case.answer("Bob")
    assert fresh(fourth).handling == "manual" and noted(case.row(fourth), case)


def test_a_change_queued_then_answered_twice_still_counts(response_service):
    """A third answer closed the queued change, and its write may still land."""
    case = nickname_case(response_service)
    first = case.answer("Rob")
    update(case, first, step="queued")
    case.answer("Robin")
    back = case.answer("Bob")
    assert noted(case.row(back), case)


@pytest.mark.parametrize("step", ["back_to_review", "refresh"])
def test_a_confirmed_change_that_was_never_queued_was_not_entered(
    response_service, step
):
    """The run stopped before it queued the change, and the next step on it was
    Staff's or a refresh's. Nothing was written, so nothing is taken back."""
    case = nickname_case(response_service)
    first = case.answer("Rob")
    update(case, first, step="confirmed")
    stored = "Bobby" if step == "refresh" else "Bob"
    if step == "refresh":
        case.refresh(stored)
    else:
        decide(case.harness, case.staff, [fresh(first)], step)
    case.answer(stored)
    case.leave()
    assert case.changes() == [first]
    assert (fresh(first).execution, fresh(first).version) == ("cancelled", 4)


@pytest.mark.parametrize("value", ["Rob", "Bob", "Robin"])
def test_a_refresh_after_the_update_settles_it(response_service, value):
    """Whatever it read, ParishSoft's stored value is newer than the write."""
    case = nickname_case(response_service)
    first = case.answer("Rob")
    update(case, first)
    case.refresh(value)
    assert checks(proposal=first) == ["confirmed" if value == "Rob" else "conflict"]
    case.refresh("Bob")
    count = len(case.changes())
    case.answer("Bob")
    assert len(case.changes()) == count


@pytest.mark.parametrize("field", MEMBER_FIELDS)
def test_a_removed_value_read_back_as_blank_is_settled(response_service, field):
    """The Family removed the value (an empty text) and a refresh read none
    (null). The form left as drawn takes nothing back, then or once ParishSoft
    has the old value again."""
    case = begin(response_service, Case(response_service, field, "Mr.", None, "Sr."))
    first = case.answer(None)
    assert first.submitted_value == ""
    case.enter(first)
    for value in (None, "Mr."):
        case.refresh(value)
        case.leave()
        assert case.changes() == [first]
        assert "Withdrawn" not in case.row(first)["stage_note"]


@pytest.mark.parametrize("name", ONE_EACH)
def test_a_refresh_that_started_before_the_answer_proves_nothing(
    response_service, name
):
    """It read ParishSoft before the entry and ends after the answer: the row
    must not say that there is nothing to type. The next one may."""
    case = begin(response_service, name)
    first = case.answer(case.new)
    early = case.read(case.old)
    case.enter(first)
    back = case.answer(case.old)
    case.finish(early)
    row = case.row(back)
    assert noted(row, case) and not row["now_in_question"]
    assert not row["parishsoft_read"] and row["parishsoft_now"] == ""
    case.refresh(case.old)
    assert noted(case.row(back), case, then=HELD)


@pytest.mark.parametrize("name", ONE_EACH)
def test_a_refresh_that_started_before_the_answer_shows_the_entered_value(
    response_service, name
):
    """It read the value after the entry, so the row shows it."""
    case = begin(response_service, name)
    case.enter(case.answer(case.new))
    early = case.read(case.new)
    back = case.answer(case.old)
    case.finish(early)
    row = case.row(back)
    assert noted(row, case) and row["now_in_question"] and row["parishsoft_now"]


def test_an_edited_one_can_become_a_conflict(response_service):
    """The entered value was expected over the Family's answer, but not over a
    reviewer's value, which must be accepted again."""
    case = begin(response_service, "prefix changed")
    case.enter(case.answer("Dr."))
    back = case.answer("Mr.")
    decide(case.harness, case.staff, [back], "edit", value="Prof.")
    assert case.row(back)["stage"] == Stage.TO_ENTER_BY_HAND
    case.refresh("Dr.")
    row = case.row(back)
    assert row["stage"] == Stage.CONFLICT and noted(row, case)


# --- A Member the Family said had moved or died -------------------------------

GONE = {
    "moved": {"moved_household": True, "confirmed": True},
    "died": {"deceased_status": True, "confirmed": True, "death_date": ""},
}


def gone_and_back(case, request):
    """The Family says Member 3 is gone, then on its next form that the Member
    still lives here, leaving the fields the form then shows."""

    def leaves(answers):
        """The request alone: no other field and no Ministry choice."""
        answers["members"]["3"] = GONE[request]
        del answers["ministries"]["members"]["3"]

    again(case.harness, leaves)
    with web_login():
        form = revisit(case.harness)
        (entry,) = [row for row in form["members"] if row["id"] == "3"]
        assert entry["request"]
        entry["request"] = None
        respond(case.harness, form, answers_for(form))


@pytest.mark.parametrize("request_made", GONE)
def test_a_member_said_to_be_gone_and_back_takes_nothing_back(
    response_service, request_made
):
    """The response in between gave no answer for the field, so the form shows
    ParishSoft's old value, which the Family never chose: left alone, then or
    on a later form, the entry stands and the refresh confirms it."""
    case = begin(response_service, "prefix changed")
    first = case.answer("Dr.")
    case.enter(first)
    gone_and_back(case, request_made)
    assert case.changes() == [first]
    assert case.row(first)["stage_note"] == ""
    case.leave()
    assert case.changes() == [first]
    case.refresh("Dr.")
    assert checks(proposal=first) == ["confirmed"]


def test_a_real_change_of_mind_after_that_still_counts(response_service):
    """Once the Family has chosen another value, going back is its choice too."""
    case = begin(response_service, "prefix changed")
    case.enter(case.answer("Dr."))
    gone_and_back(case, "moved")
    case.answer("Rev.")
    back = case.answer("Mr.")
    assert noted(case.row(back), case)


@pytest.mark.parametrize("accepted", [False, True], ids=["undecided", "accepted"])
@pytest.mark.parametrize("value", ["Mr.", "Rev."])
@pytest.mark.parametrize("request_made", GONE)
def test_a_withdrawal_survives_the_member_being_gone_and_back(
    response_service, request_made, value, accepted
):
    """The response that says the Member is gone closes the change that took the
    entry back, so the Family's next one makes it again."""
    case = begin(response_service, "prefix changed")
    first = case.answer("Dr.")
    case.enter(first)
    back = case.answer(value)
    if accepted:
        decide(case.harness, case.staff, [back], "accept")
    gone_and_back(case, request_made)
    assert fresh(back).execution == "cancelled"
    again_back = case.changes()[-1]
    assert again_back.pk not in (first.pk, back.pk)
    case.refresh("Dr.")
    row = case.row(again_back)
    assert (row["stage"], row["family_answer"]) == (Stage.TO_REVIEW, "Mr.")
    assert noted(row, case)
    assert case.leave()["value"] == "Mr."
    assert len(case.changes()) == 3


@pytest.mark.parametrize("request_made", GONE)
def test_a_third_value_read_after_that_takes_nothing_back(
    response_service, request_made
):
    """The form's two ParishSoft values differ, but the Family chose neither."""
    case = begin(response_service, "prefix changed")
    first = case.answer("Dr.")
    case.enter(first)
    gone_and_back(case, request_made)
    case.refresh("Miss")
    for _ in range(2):
        case.leave()
        assert case.changes() == [first]
    assert case.row(first)["stage_note"] == ""


def test_the_entered_value_chosen_again_before_that_stands(response_service):
    """The Family's latest change is what counts, not any since the entry."""
    case = begin(response_service, "prefix changed")
    case.enter(case.answer("Dr."))
    case.answer("Rev.")
    case.answer("Dr.")
    gone_and_back(case, "moved")
    case.leave()
    assert len(case.changes()) == 3


def test_an_ignored_withdrawal_stays_ignored_after_that(response_service):
    """Staff decided that the entered value stands; a move and back is no news."""
    case = begin(response_service, "prefix changed")
    case.enter(case.answer("Dr."))
    back = case.answer("Mr.")
    decide(case.harness, case.staff, [back], "ignore")
    gone_and_back(case, "moved")
    case.leave()
    assert len(case.changes()) == 2
    assert fresh(back).decision == "ignored"


# --- Nothing else changes ----------------------------------------------------


@pytest.mark.parametrize("decision", [None, "accept", "ignore"])
@pytest.mark.parametrize("name", ONE_EACH)
def test_a_change_never_entered_is_withdrawn_as_before(
    response_service, name, decision
):
    """To review and Accepted are withdrawn with no row and no note. Ignored
    stays Ignored."""
    case = begin(response_service, name)
    first = case.answer(case.new)
    if decision:
        decide(case.harness, case.staff, [first], decision)
    case.answer(case.old)
    assert len(case.changes()) == 1
    expected = "pending" if decision == "ignore" else "cancelled"
    assert fresh(first).execution == expected
    assert case.row(first)["stage_note"] == ""


@pytest.mark.parametrize("name", ONE_EACH)
def test_a_confirmed_entry_changed_back_in_parishsoft_is_nothing(
    response_service, name
):
    """A refresh has read the entered value, so ParishSoft's later value is
    news: the Family that leaves the form alone withdraws nothing."""
    case = begin(response_service, name)
    first = case.answer(case.new)
    case.enter(first)
    case.refresh(case.new)
    assert checks(proposal=first) == ["confirmed"]
    case.refresh(case.old)
    assert not case.leave()["changed"]
    assert len(case.changes()) == 1
    assert case.row(first)["stage_note"] == ""


def test_an_entry_a_refresh_read_for_a_later_answer_is_settled(response_service):
    """The entered change was replaced, so no check confirmed it, but the
    refresh stored its value on a later change. ParishSoft's old value is news
    after that, so setting the field back is an ordinary withdrawal."""
    case = begin(response_service, "prefix changed")
    case.enter(case.answer("Dr."))
    case.answer("Rev.")
    case.refresh("Dr.")
    last = case.answer("Fr.")
    case.refresh("Mr.")
    case.answer("Mr.")
    assert len(case.changes()) == 3
    assert fresh(last).execution == "cancelled"


def test_other_fields_and_families_are_left_alone(response_service):
    """Only the field taken back makes a change; the Family's other answers,
    equal to ParishSoft's too, make none."""
    case = begin(response_service, "opted out")
    case.enter(case.answer(True))
    case.answer(False)
    assert ProposedChange.objects.exclude(field="email_opt_out").count() == 0


# --- Forms, refreshes and submits that cross ----------------------------------


@pytest.mark.parametrize("name", ONE_EACH)
def test_an_entry_marked_while_the_form_is_open(response_service, name):
    """The form was drawn before Staff marked the change."""
    case = begin(response_service, name)
    first = case.answer(case.new)
    with web_login():
        form = revisit(case.harness)
    case.enter(first)
    answers = answers_for(form)
    case.answering(case.old)(answers)
    with web_login():
        respond(case.harness, form, answers)
    assert noted(case.row(case.changes()[-1]), case)


@pytest.mark.parametrize("name", ONE_EACH)
def test_a_refresh_before_the_submit_makes_it_an_ordinary_change(
    response_service, name
):
    """The refresh wins the race: the submit is refused, and on the fresh form
    the old value differs from ParishSoft's."""
    case = begin(response_service, name)
    first = case.answer(case.new)
    case.enter(first)
    with web_login():
        form = revisit(case.harness)
    answers = answers_for(form)
    case.answering(case.old)(answers)
    case.refresh(case.new)
    assert checks(proposal=first) == ["confirmed"]
    with web_login():
        stale = post(
            case.harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
        assert stale.status_code == 409
        renewed = stale.json()["form"]
        answers = answers_for(renewed)
        case.answering(case.old)(answers)
        respond(case.harness, renewed, answers)
    back = case.changes()[-1]
    assert (back.baseline_value, back.execution) == (back.current_value, "pending")
    assert back.pk != first.pk and case.row(back)["stage_note"] == ""


@pytest.mark.usefixtures("earlier_submits")
@pytest.mark.parametrize("name", ONE_EACH)
def test_a_form_drawn_by_the_earlier_rule_does_the_same(response_service, name):
    """A form drawn before the reviewed form compares with the Family's last
    answer, and repeating this one still makes no second change."""
    case = begin(response_service, name)
    first = case.answer(case.new)
    case.enter(first)
    with drawn_before_the_release():
        back = case.answer(case.old)
        assert back.pk != first.pk and noted(case.row(back), case)
        case.answer(case.old)
        assert len(case.changes()) == 2
        case.answer(case.new)
        assert len(case.changes()) == 3


def unrecorded(monkeypatch):
    """Submit as the release before 0244 did: the answer makes no change."""
    monkeypatch.setattr(proposals, "entries_taken_back", lambda *_: frozenset())


@pytest.mark.parametrize("name", ONE_EACH)
def test_an_answer_from_before_the_upgrade_is_recorded_at_the_next_submit(
    response_service, monkeypatch, name
):
    """Taken back before the upgrade, it left no record. If no refresh has
    passed, the Family's next submit makes the change."""
    case = begin(response_service, name)
    first = case.answer(case.new)
    case.enter(first)
    with monkeypatch.context() as before:
        unrecorded(before)
        case.answer(case.old)
    assert case.changes() == [first]
    case.leave()
    back = case.changes()[-1]
    assert back.pk != first.pk and noted(case.row(back), case)


# --- A change the parish added ------------------------------------------------


def added(case, value):
    """Staff add ``value`` for Member 3's prefix and mark it entered."""
    fields = {"value_field": ["prefix"], "value_family": ["1"], "value_member": ["3"]}
    fields |= {"value_prefix": [value], "value_in_place_of": [""]}
    addition, _ = add(case.harness, case.staff, case.harness.campaign.pk, fields)
    worklist(
        case.harness,
        case.staff,
        case.harness.campaign.pk,
        "entered_by_hand",
        {f"add-{addition.pk}": 1},
    )
    return addition


@pytest.mark.parametrize("detour", [False, True], ids=["at once", "after another"])
def test_a_change_the_parish_added_is_turned_down(response_service, detour):
    """Never withdrawn by the Family: the rows say it turned the parish's entry
    down, at once or after answering something else first."""
    case = begin(response_service, "prefix changed")
    case.leave()
    addition = added(case, "Dr.")
    if detour:
        case.answer("Rev.")
    back = case.answer("Mr.")
    assert back.handling == "manual"
    rows = case.rows()
    note = "Turned down by the Family after it was entered"
    assert rows[str(back.pk)]["stage_note"] == f"{note}: Dr. {CHANGE}"
    assert rows[f"add-{addition.pk}"]["stage_note"] == f"{note}."
    case.refresh("Dr.")
    assert case.leave()["value"] == "Mr."
    assert rows[str(back.pk)]["stage"] == Stage.TO_REVIEW


def test_an_addition_not_entered_yet_says_nothing_new(response_service):
    """ParishSoft still has its own value, as #2008 left it."""
    case = begin(response_service, "prefix changed")
    case.leave()
    addition = added(case, "Dr.")
    worklist(
        case.harness,
        case.staff,
        case.harness.campaign.pk,
        "back_to_review",
        {f"add-{addition.pk}": 2},
        note="Not typed",
    )
    back = case.answer("Mr.")
    assert case.row(back)["stage_note"] == HELD
    assert CensusAddition.objects.count() == 1


# --- Where the row is listed --------------------------------------------------


@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
def test_the_downloads_the_hub_and_the_timeline_say_so(response_service, live):
    """The Stage column of a download, the Family hub's tab and the Timeline's
    request line, which never shows the value."""
    case = begin(response_service, "opted out", live=live)
    first = case.answer(True)
    case.enter(first)
    back = case.answer(False)
    rows = list(case.rows().values())
    lines = export_rows({"rows": rows}, ZoneInfo("UTC"))
    # ParishSoft now is blank on both: no refresh has read it since the entry.
    assert sorted((line[11], line[7]) for line in lines) == [
        ("Entered by hand. Withdrawn by the Family after it was entered.", ""),
        (f"To review. Withdrawn by the Family after it was entered: Yes. {CHANGE}", ""),
    ]
    case.refresh(True)
    lines = export_rows({"rows": [case.row(back)]}, ZoneInfo("UTC"))
    assert [line[7] for line in lines] == ["Yes"]
    campaign, family = case.harness.campaign.pk, first.submission.family_id
    principal = principal_of(case.harness, case.staff)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        scope = counted_now(campaign)
        items = census_worklist(
            campaign, family, principal, prefix="hub", writable=True, scope=scope
        ).rows
        _, asked = read_reviews(
            {
                "family": family,
                "campaign": campaign,
                "response_mode": scope.response_mode,
                "epoch": scope.rehearsal_epoch_id,
            },
            principal,
        )
    assert any(item["id"] == str(back.pk) and item["entry_note"] for item in items)
    # Both responses were sent at the test clock's one instant.
    details = sorted(str(detail) for _, _, detail in asked)
    label = "Opt out of regular parish emails for the Family"
    assert details == [
        label,
        f"{label}; Withdrawn by the Family after it was entered",
    ]


# --- The guard and the file's own check ----------------------------------------


@pytest.mark.parametrize(
    "case_name,forged,match",
    [
        ("entered", {"handling": "api"}, "immutable response"),
        ("accepted", {}, "Unchanged values"),
        ("never asked", {}, "Unchanged values"),
    ],
)
def test_sql_admits_only_a_real_one(
    response_service, monkeypatch, case_name, forged, match
):
    """The database reads the entry itself: no change is stored for an answer
    that takes nothing back, nor one an update run could write."""
    case = begin(response_service, "prefix changed")
    if case_name != "never asked":
        first = case.answer("Dr.")
        if case_name == "entered":
            case.enter(first)
        else:
            decide(case.harness, case.staff, [first], "accept")
    else:
        case.leave()
    count = ProposedChange.objects.count()
    create = ProposedChange.objects.create

    def forging(**row):
        """Store the prefix's change as ``forged`` (By hand unless it says)."""
        if row["field"] == "prefix":
            row |= {"handling": "manual"} | forged
        return create(**row)

    monkeypatch.setattr(
        proposals, "entries_taken_back", lambda *_: {("member", "3", "prefix")}
    )
    monkeypatch.setattr(ProposedChange.objects, "create", forging)
    with pytest.raises(IntegrityError, match=match):
        case.answer("Mr.")
    assert ProposedChange.objects.count() == count


def test_the_reading_never_names_a_request_or_a_new_member(response_service):
    """Those have no answer that takes them back, so nothing is announced."""
    case = begin(response_service, "opted out")
    case.enter(case.answer(True))
    response = Submission.objects.get()
    with connection.cursor() as cursor:
        for entity, key, field in (
            ("member", "3", "moved_household"),
            ("member", "3", "deceased_status"),
            ("member", "3", "death_date"),
            ("proposed_member", "3", "new_member"),
            ("family", "1", "email_opt_out"),
        ):
            cursor.execute(
                f"SELECT count(*) FROM {READING}(%s,%s,%s,%s)",
                [response.pk, entity, key, field],
            )
            assert cursor.fetchone() == (0,), field


def reading(response, field="prefix"):
    """The rows the SQL reading gives for a response's answer for ``field``."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT * FROM {READING}(%s,'member','3',%s)", [response.pk, field]
        )
        return cursor.fetchall()


@pytest.mark.parametrize(
    "column,value",
    [
        ("family_id", uuid4()),
        ("campaign_id", uuid4()),
        ("mode", "live"),
        ("rehearsal_epoch_id", uuid4()),
        ("rehearsal_epoch_id", None),
    ],
)
def test_the_reading_stays_within_its_own_answers(response_service, column, value):
    """An entry of another Family, campaign, mode or rehearsal, forged by moving
    the first response there, is never the one an answer takes back."""
    case = begin(response_service, "prefix changed", live=False)
    first = case.answer("Dr.")
    case.enter(first)
    back = case.answer("Mr.").submission
    assert len(reading(back)) == 1
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        # The moved row is not a possible one, so its own checks go first.
        cursor.execute(
            "SELECT conname FROM pg_constraint WHERE contype='c'"
            " AND conrelid='stewardship_submission'::regclass"
        )
        for (name,) in cursor.fetchall():
            cursor.execute(
                f'ALTER TABLE stewardship_submission DROP CONSTRAINT "{name}"'
            )
        cursor.execute(
            f"UPDATE stewardship_submission SET {column}=%s WHERE id=%s",
            [value, first.submission_id],
        )
        assert reading(back) == []
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    "live,moved,values",
    [
        (True, "family_id=%s", [uuid4()]),
        (False, "created_at=created_at-interval '400 days'", []),
    ],
    ids=["family", "rehearsal"],
)
def test_a_parish_addition_counts_only_for_its_own_answers(
    response_service, live, moved, values
):
    """An addition for another Family, or from before the rehearsal, is not one."""
    case = begin(response_service, "prefix changed", live=live)
    case.leave()
    addition = added(case, "Dr.")
    back = case.answer("Mr.").submission
    assert len(reading(back)) == 1
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SET LOCAL session_replication_role = replica")
        cursor.execute(
            f"UPDATE stewardship_census_addition SET {moved} WHERE id=%s",
            [*values, addition.pk],
        )
        assert reading(back) == []
        transaction.set_rollback(True)


def test_only_a_change_that_can_have_the_note_is_read(response_service):
    """``ROWS`` calls the SQL reading only for a change whose answer was
    ParishSoft's value, however many others there are."""
    case = begin(response_service, "prefix changed")
    case.enter(case.answer("Dr."))
    values = ["", "live", None, case.harness.campaign.pk, None, None]

    def scans():
        """The plan lines of the page's read that call the function."""
        with connection.cursor() as cursor:
            cursor.execute(f"EXPLAIN (ANALYZE, TIMING OFF) {ROWS}", values)
            return [line for (line,) in cursor.fetchall() if READING in line]

    (scan,) = scans()
    assert "never executed" in scan
    case.answer("Mr.")
    (scan,) = scans()
    assert "loops=1)" in scan


@pytest.mark.parametrize(
    "stale", ["guard", "definer", "rights", "reading", "chosen", "queued"]
)
def test_the_migrations_check_refuses_a_stale_schema(stale):
    """0244's DO block passes on the installed schema, and fails over 0238's
    guard, a function that changed its rights, or a reading without its test of
    the Family's choice or of a change really queued."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?^\$check\$;", FROZEN, re.M | re.S)[0]
    reading = f"public.{READING}(uuid,text,text,text)"
    body = re.search(
        rf"^CREATE FUNCTION public\.{READING}\(.*?^\$\$;", FROZEN, re.M | re.S
    )[0].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
    chosen = "chosen.value IS DISTINCT FROM typed.value"
    queued = "newer.generation>known.generation"
    assert chosen in body and queued in body
    broken = {
        "chosen": body.replace(chosen, "true"),
        "queued": body.replace(queued, "false"),
        "guard": definition_before("0244", GUARD),
        "definer": f"ALTER FUNCTION public.{GUARD}() SECURITY DEFINER",
        "rights": f"ALTER FUNCTION {reading} SECURITY DEFINER",
        "reading": f"DROP FUNCTION {reading}",
    }
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(broken[stale])
        with (
            pytest.raises(DatabaseError, match="Migration 0244"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
