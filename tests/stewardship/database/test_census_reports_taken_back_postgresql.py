"""A report about a Member taken back after Staff entered it (#3292; 0245).

A Family reports that a Member moved or died, gives a death date, or adds a New
Member. Staff enter it in ParishSoft, and the Family then takes it back: its
form says nothing about it any more. That is a change To review beside the
entered one, so that the next refresh never confirms the report. Every step is
a real one (``household_reports``).
"""

import re
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.reports.census_changes import HEADINGS, export_rows
from parishkit.stewardship.reports.hub_actions import census_subject, census_worklist
from parishkit.stewardship.reports.hub_census import read_hub_census
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.reports.timeline_reviews import read_reviews
from parishkit.stewardship.responses import proposals
from parishkit.stewardship.responses.census_resolution import (
    member_correctable,
    member_id,
)
from parishkit.stewardship.responses.effective import effective_household
from parishkit.stewardship.responses.models import ProposedChange, Submission

from .auth_builders import signed_in
from .earlier_guards import DERIVED_BEFORE_0308, definition_before
from .household_reports import (
    ADDED,
    DATE,
    DAY,
    DECEASED,
    MEMBER,
    MOVED,
    NEW,
    OTHER_DAY,
    Household,
    add_person,
    died,
    here,
    moved,
    remove_person,
)
from .response_builders import answers_for, load_form, post
from .role_grants import web_login
from .task_logins import task_login
from .test_census_review_postgresql import fresh
from .test_open_form_postgresql import open_form, redeem
from .test_refresh_checks_postgresql import checks
from .test_review_work_postgresql import principal_of
from .test_reviewed_form_postgresql import drawn_before_the_release

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0245_census_reports_taken_back.sql"
).read_text(encoding="utf-8")
READING = "stewardship_census_report_taken_back_v1"
GUARD = "stewardship_response_derived_guard_v1"
COMPLETE = "stewardship_submission_effects_v1"
ENTERED = "Withdrawn by the Family after it was entered."
CHECK = "Check ParishSoft and correct it if needed."


def note(value):
    """The line of the change that takes back an entered ``value``."""
    return f"{ENTERED.removesuffix('.')}: {value}. {CHECK}"


YES = note("Yes")
REMOVED = "New Member (removed by the Family)"
NOT_DECEASED = "Deceased (taken back by the Family)"
DAY_READ = date.fromisoformat(DAY)
# Each report: what the Family says, the fields it makes a change of, and
# ParishSoft once Staff have entered it.
REPORTS = {
    "moved": (moved, (MOVED,), {"status": "Inactive"}),
    "died": (died(), (DECEASED,), {"status": "Deceased"}),
    "died, with a date": (
        died(DAY),
        (DECEASED, DATE),
        {"status": "Deceased", "died": DAY_READ},
    ),
}
BACK = {MOVED: (False, "Yes"), DECEASED: (False, "Yes"), DATE: (None, DAY)}


# --- A Member moved or died ---------------------------------------------------


@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
@pytest.mark.parametrize("name", REPORTS)
def test_a_report_taken_back_is_never_confirmed(response_service, name, live):
    """The whole path: Staff see both changes, no refresh confirms the entered
    report, and Staff put ParishSoft right and have that confirmed."""
    says, fields, parishsoft = REPORTS[name]
    home = Household(response_service).begin(live=live)
    home.answer(says)
    home.enter(*fields)
    first = {field: home.last(field) for field in fields}
    assert home.notes() == {field: [""] for field in fields}
    home.answer(here)
    for field in fields:
        value, entered = BACK[field]
        back, row = home.last(field), home.row(home.last(field))
        assert back.pk != first[field].pk and back.submitted_value == value
        assert (back.decision, back.execution, back.handling) == (
            "unreviewed",
            "pending",
            "manual",
        )
        assert (row["stage"], row["entry_note"]) == (Stage.TO_REVIEW, note(entered))
        # Nobody has read ParishSoft since, so nothing is said of its value.
        assert not row["now_in_question"] and not row["already_held"]
        assert row["parishsoft_now"] == ""
        earlier = home.row(first[field])
        assert (earlier["stage"], earlier["entry_note"]) == (
            Stage.ENTERED_BY_HAND,
            ENTERED,
        )
    # The Family's next form has the Member as living here, and leaving it alone
    # adds nothing.
    assert home.drawn() is None
    home.answer()
    assert all(len(home.changes(field)) == 2 for field in fields)

    home.refresh(**parishsoft)
    for field in fields:
        assert checks(proposal=first[field]) == []
        row = home.row(home.last(field))
        assert (row["stage"], row["entry_note"]) == (
            Stage.TO_REVIEW,
            note(BACK[field][1]),
        )
        assert row["now_in_question"] and not row["already_held"]
        assert row["parishsoft_now"] == BACK[field][1]
    # The Member is not on the form now: the Family can say nothing of them, and
    # a response leaves the change as it is.
    assert MEMBER not in [row["id"] for row in home.open()["members"]]
    home.answer()
    assert all(fresh(home.last(field)).execution == "pending" for field in fields)

    home.enter(*fields)
    assert all(home.row(home.last(field))["entry_note"] == "" for field in fields)
    home.refresh(status="Active", died=None)
    for field in fields:
        assert checks(proposal=home.last(field)) == ["confirmed"]
        assert home.row(home.last(field))["stage"] == Stage.CONFIRMED
    assert home.drawn() is None
    home.answer()
    assert all(len(home.changes(field)) == 2 for field in fields)


@pytest.mark.parametrize("name", REPORTS)
def test_ignoring_it_keeps_the_entry(response_service, name):
    """Staff decide that the report stands; the Family's form then has the Member
    as ParishSoft does, and no later response asks again."""
    says, fields, _ = REPORTS[name]
    home = Household(response_service).begin()
    home.answer(says)
    home.enter(*fields)
    home.answer(here)
    keeps = {
        MOVED: "no longer in the household, that stays.",
        DECEASED: "as deceased, that stays.",
        DATE: f"{DAY}, it stays there.",
    }
    for field in fields:
        assert home.row(home.last(field))["ignore_note"].endswith(keeps[field])
        home.decide(field, "ignore")
        row = home.row(home.last(field))
        assert (row["stage"], CHECK in row["entry_note"]) == (Stage.IGNORED, False)
    home.answer()
    for field in fields:
        assert len(home.changes(field)) == 2
        assert fresh(home.last(field)).decision == "ignored"


@pytest.mark.parametrize("name", REPORTS)
def test_a_refresh_that_reads_the_member_as_before(response_service, name):
    """Staff marked it but ParishSoft still has the Member as the Family says."""
    says, fields, _ = REPORTS[name]
    home = Household(response_service).begin()
    home.answer(says)
    home.enter(*fields)
    home.answer(here)
    home.refresh()
    for field in fields:
        row = home.row(home.last(field))
        assert row["already_held"] and CHECK not in row["entry_note"]


@pytest.mark.parametrize("name", REPORTS)
def test_a_refresh_begun_before_the_answer_proves_nothing(response_service, name):
    """It may have read ParishSoft before Staff entered the report."""
    says, fields, _ = REPORTS[name]
    home = Household(response_service).begin()
    home.answer(says)
    started = home.read()
    home.enter(*fields)
    home.answer(here)
    home.finish(started)
    for field in fields:
        row = home.row(home.last(field))
        assert not row["already_held"] and row["parishsoft_now"] == ""
        assert row["entry_note"] == note(BACK[field][1])


@pytest.mark.parametrize("decision", [None, "accept", "ignore"])
@pytest.mark.parametrize("name", REPORTS)
def test_a_report_never_entered_is_withdrawn_as_before(
    response_service, name, decision
):
    """No change, no note: there is nothing in ParishSoft to put right."""
    says, fields, _ = REPORTS[name]
    home = Household(response_service).begin()
    home.answer(says)
    for field in fields if decision else ():
        home.decide(field, decision)
    home.answer(here)
    assert home.notes() == {field: [""] for field in fields}
    expected = "pending" if decision == "ignore" else "cancelled"
    assert {home.last(field).execution for field in fields} == {expected}


@pytest.mark.parametrize("then", ["left open", "ignored"])
@pytest.mark.parametrize("name", REPORTS)
def test_an_undone_mark(response_service, name, then):
    """Staff may have typed it before they undid the mark, so it counts. But a
    report they then ignored was not on the form, so the Family takes nothing
    back by leaving it out."""
    says, fields, _ = REPORTS[name]
    home = Household(response_service).begin()
    home.answer(says)
    home.enter(*fields)
    for field in fields:
        home.decide(field, "back_to_review", note="Not typed yet")
        if then == "ignored":
            home.decide(field, "back_to_review")
            home.decide(field, "ignore")
    home.answer(here)
    for field in fields:
        if then == "ignored":
            assert home.notes()[field] == [""]
            assert fresh(home.last(field)).decision == "ignored"
        else:
            assert home.notes()[field] == [ENTERED, note(BACK[field][1])]
            assert home.changes(field)[0].superseded_by_id == home.last(field).pk


@pytest.mark.parametrize("name", REPORTS)
def test_a_changed_mind_is_followed_each_time(response_service, name):
    """Reported again, it is an ordinary change; taken back again, another note."""
    says, fields, _ = REPORTS[name]
    home = Household(response_service).begin()
    home.answer(says)
    home.enter(*fields)
    for _ in range(2):
        home.answer(here)
        home.answer(says)
    home.answer(here)
    for field in fields:
        marks = note(BACK[field][1])
        assert len(home.changes(field)) == 6
        assert home.notes()[field][-1] == marks
        assert [row.execution for row in home.changes(field)] == [
            "resolved_external",
            *["superseded"] * 4,
            "pending",
        ]


@pytest.mark.parametrize("name", REPORTS)
def test_a_report_made_and_dropped_after_staff_put_it_right(response_service, name):
    """The last thing Staff entered is the Member as before, so a new report
    nobody entered is withdrawn with no note."""
    says, fields, _ = REPORTS[name]
    home = Household(response_service).begin()
    home.answer(says)
    home.enter(*fields)
    home.answer(here)
    home.enter(*fields)
    home.answer(says)
    home.answer(here)
    for field in fields:
        assert len(home.changes(field)) == 3
        assert home.last(field).execution == "cancelled"


@pytest.mark.parametrize("name", REPORTS)
def test_a_report_a_refresh_read_is_settled(response_service, name):
    """Confirmed, then put back in ParishSoft by Staff: the Family's form has the
    Member again, and leaving it alone takes nothing back."""
    says, fields, parishsoft = REPORTS[name]
    home = Household(response_service).begin()
    home.answer(says)
    home.enter(*fields)
    home.refresh(**parishsoft)
    assert all(checks(proposal=home.last(field)) == ["confirmed"] for field in fields)
    home.answer()
    home.refresh(status="Active", died=None)
    assert home.drawn() is None
    home.answer(here)
    assert home.notes() == {field: [""] for field in fields}


@pytest.mark.parametrize("name", ["moved", "died"])
def test_a_report_read_then_undone_is_settled(response_service, name):
    """A refresh read the report before Staff undid its mark, and has read the
    Member as before since: the form shows the report again, but ParishSoft has
    nothing left of it."""
    says, (field,), parishsoft = REPORTS[name]
    home = Household(response_service).begin()
    home.answer(says)
    home.enter(field)
    home.refresh(**parishsoft)
    assert checks(proposal=home.last(field)) == ["confirmed"]
    home.decide(field, "back_to_review", note="Entered for the wrong person")
    home.refresh(status="Active")
    assert home.drawn()[field] is True
    home.answer(here)
    assert home.notes() == {field: [""]}
    assert home.last(field).execution == "cancelled"


@pytest.mark.parametrize("name", REPORTS)
def test_an_entry_marked_while_the_form_is_open(response_service, name):
    """The form showed the report, whatever Staff did to it since."""
    says, fields, _ = REPORTS[name]
    home = Household(response_service).begin()
    home.answer(says)
    form = home.open()
    home.enter(*fields)
    home.send(form, here)
    assert all(home.notes()[field][-1] == note(BACK[field][1]) for field in fields)


def test_a_refresh_between_the_form_and_the_submit(response_service):
    """ParishSoft no longer lists the Member as the submit comes: it is accepted
    without them, says so, and their report stays as it was (#3371)."""
    home = Household(response_service).begin()
    home.answer(moved)
    home.enter(MOVED)
    form = home.open()
    home.refresh(status="Inactive")
    with web_login():
        answers = answers_for(form)
        here(form, answers)
        reply = post(
            home.harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
    assert reply.status_code == 200, reply.content
    (line,) = reply.json()["notes"]
    assert "is no longer listed in this household" in line
    latest = Submission.objects.order_by("-family_version").first()
    assert MEMBER not in latest.answers["members"]
    assert len(home.changes(MOVED)) == 1


def test_a_form_staff_filled_in_for_the_family(response_service, google):
    """Open form submits as the Family does, so it takes a report back too."""
    home = Household(response_service).begin()
    home.answer(died())
    home.enter(DECEASED)
    browser, _ = signed_in()
    _, secret = open_form(browser, home.last(DECEASED).submission.family_id)
    assert redeem(browser, secret).status_code == 302
    home.harness.client = browser
    with web_login():
        form = load_form(home.harness)
    response = home.send(form, here)
    assert response.entered_by_id is not None
    assert home.notes() == {DECEASED: [ENTERED, YES]}


# --- One report in place of another --------------------------------------------


def test_moved_then_died(response_service):
    """The death is the Family's report now. It does not say that the Member
    still lives here, so the move has no note; the form shows the death, and
    leaving it alone keeps it."""
    home = Household(response_service).begin()
    home.answer(moved)
    home.enter(MOVED)
    home.answer(died(DAY))
    assert home.notes() == {MOVED: [""], DECEASED: [""], DATE: [""]}
    assert home.drawn() == {
        "deceased_status": True,
        "death_date": DAY,
        "confirmed": True,
    }
    home.answer()
    assert home.last(DECEASED).execution == home.last(DATE).execution == "pending"
    # "Still lives here" then takes the move back too.
    home.enter(DECEASED)
    home.answer(here)
    assert home.notes() == {MOVED: [ENTERED, YES], DECEASED: [ENTERED, YES], DATE: [""]}
    assert home.last(DATE).execution == "cancelled"


@pytest.mark.parametrize("stage", ["open", "accepted", "ignored", "entered"])
def test_a_move_taken_back_then_died(response_service, stage):
    """Nobody is asked to bring back a Member who has died: the change that took
    the move back is withdrawn, also once Staff accepted it. What Staff ignored or
    entered stays. "Still lives here" then takes the move back again, unless Staff
    settled it."""
    home = Household(response_service).begin()
    home.answer(moved)
    home.enter(MOVED)
    home.answer(here)
    if stage == "entered":
        home.enter(MOVED)
    elif stage != "open":
        home.decide(MOVED, "accept" if stage == "accepted" else "ignore")
    back = home.last(MOVED)
    home.answer(died())
    settled = stage in ("ignored", "entered")
    row = fresh(back)
    if settled:
        assert row.execution == ("pending" if stage == "ignored" else back.execution)
        assert row.decision == back.decision
    else:
        assert row.execution == "cancelled"
        assert home.row(back)["stage"] == Stage.HISTORY
    assert CHECK not in home.notes()[MOVED][-1]
    assert home.drawn()["deceased_status"] is True
    home.answer()
    assert len(home.changes(MOVED)) == 2 and len(home.changes(DECEASED)) == 1
    home.answer(here)
    assert len(home.changes(MOVED)) == (2 if settled else 3)
    if not settled:
        assert home.notes()[MOVED][-1] == YES


def test_the_death_is_then_ignored(response_service):
    """A known limit: nothing asks Staff to undo the move any more, but the entered
    move still says that the Family withdrew it."""
    home = Household(response_service).begin()
    home.answer(moved)
    home.enter(MOVED)
    home.answer(here)
    home.answer(died())
    home.decide(DECEASED, "ignore")
    assert home.drawn() is None
    home.answer()
    assert home.notes()[MOVED][0] == ENTERED
    assert len(home.changes(MOVED)) == 2


@pytest.mark.usefixtures("earlier_submits")
def test_an_earlier_rules_form_withdraws_the_move_too(response_service):
    """A form drawn before the reviewed form gives the same."""
    home = Household(response_service).begin()
    home.answer(moved)
    home.enter(MOVED)
    home.answer(here)
    with drawn_before_the_release():
        home.answer(died())
    assert home.last(MOVED).execution == "cancelled"
    assert home.last(DECEASED).execution == "pending"


def test_a_move_whose_mark_was_undone_then_died(response_service):
    """The death closes the open move. "Still lives here" then takes back both,
    since Staff may have typed the move."""
    home = Household(response_service).begin()
    home.answer(moved)
    home.enter(MOVED)
    home.decide(MOVED, "back_to_review", note="Wrong person")
    home.answer(died())
    assert home.last(MOVED).execution == "cancelled"
    home.answer(here)
    assert home.notes()[MOVED] == [ENTERED, YES]
    assert home.last(DECEASED).execution == "cancelled"


def test_a_move_staff_ignored_then_died(response_service):
    """Staff decided against the move, so "still lives here" says nothing of it."""
    home = Household(response_service).begin()
    home.answer(moved)
    home.enter(MOVED)
    home.decide(MOVED, "back_to_review", note="Wrong person")
    home.decide(MOVED, "back_to_review")
    home.decide(MOVED, "ignore")
    home.answer(died())
    home.answer(here)
    assert home.notes()[MOVED] == [""]
    assert fresh(home.last(MOVED)).decision == "ignored"


def test_died_then_moved(response_service):
    """The Member is alive after all, so the death is taken back; the move is an
    ordinary report."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DECEASED, DATE)
    home.answer(moved)
    assert home.notes() == {
        DECEASED: [ENTERED, YES],
        DATE: [ENTERED, note(DAY)],
        MOVED: [""],
    }
    assert home.drawn() == {"moved_household": True, "confirmed": True}
    home.answer()
    home.enter(MOVED)
    home.answer(here)
    assert home.notes()[MOVED] == [ENTERED, YES]
    assert len(home.changes(DECEASED)) == len(home.changes(DATE)) == 2


# --- A death date --------------------------------------------------------------


@pytest.mark.parametrize("dated", [True, False], ids=["blank", "no such field"])
def test_a_date_removed_while_the_death_stands(response_service, dated):
    """Only the date is taken back. The form keeps it blank, also once a refresh
    reads the entered date, and every later submit is taken."""
    home = Household(response_service, dated=dated).begin()
    home.answer(died(DAY))
    home.enter(DECEASED, DATE)
    home.answer(died())
    assert home.notes() == {DECEASED: [""], DATE: [ENTERED, note(DAY)]}
    blank = {"deceased_status": True, "death_date": "", "confirmed": True}
    assert home.drawn() == blank
    home.answer()
    home.dated = True
    home.refresh(died=DAY_READ)
    row = home.row(home.last(DATE))
    assert row["parishsoft_now"] == DAY and row["entry_note"] == note(DAY)
    assert home.drawn() == blank
    home.decide(DATE, "accept")
    home.answer()
    assert len(home.changes(DATE)) == 2
    row = fresh(home.last(DATE))
    assert (row.execution, row.decision) == ("pending", "approved")
    # ParishSoft holds the date, so giving it again withdraws the removal.
    home.answer(died(DAY))
    assert home.last(DATE).execution == "cancelled"
    home.answer(here)
    assert home.notes()[DATE] == [ENTERED, "", note(DAY)]
    assert home.notes()[DECEASED] == [ENTERED, YES]


def test_an_ignored_removal_of_a_date_stays_ignored(response_service):
    """Staff keep the date, so the form shows it again. Neither leaving it nor
    blanking it once more asks Staff again."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DATE)
    home.answer(died())
    home.decide(DATE, "ignore")
    home.refresh(died=DAY_READ)
    assert home.drawn()["death_date"] == DAY
    for answer in (None, died(), here):
        home.answer(answer)
        assert len(home.changes(DATE)) == 2
        row = fresh(home.last(DATE))
        assert (row.execution, row.decision) == ("pending", "ignored")


@pytest.mark.parametrize("drawn", ["before", "after"], ids="form drawn {}".format)
@pytest.mark.parametrize("says", [died(), here], ids=["date only", "all"])
@pytest.mark.parametrize("read", [False, True], ids=["unread", "read"])
def test_staffs_edit_of_a_removed_date_stays(response_service, says, read, drawn):
    """Staff gave the change another date. A form left as it was drawn, before or
    after, says nothing about that, with the death standing or taken back too."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DECEASED, DATE)
    if read:
        home.refresh(died=DAY_READ)
    home.answer(says)
    form = home.open()
    home.decide(DATE, "edit", value=OTHER_DAY)
    home.send(form if drawn == "before" else home.open())
    for _ in range(2):
        assert len(home.changes(DATE)) == 2
        edited = fresh(home.last(DATE))
        assert (edited.execution, edited.decision) == ("pending", "approved")
        assert edited.admin_value == OTHER_DAY
        home.answer()


def test_staffs_edit_stays_when_an_open_form_takes_the_death_back(response_service):
    """The form showed the death with no date, so the Family takes back only the
    death: the Edit made meanwhile is Staff's to look at, beside that."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DECEASED, DATE)
    home.answer(died())
    form = home.open()
    home.decide(DATE, "edit", value=OTHER_DAY)
    home.send(form, here)
    assert home.notes()[DECEASED] == [ENTERED, YES]
    assert len(home.changes(DATE)) == 2
    assert fresh(home.last(DATE)).decision == "approved"


def test_an_edit_sent_back_to_review_stays(response_service):
    """The form shows the Family's own blank date then, and leaving it alone keeps
    the reviewer's date for Staff to decide."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DECEASED, DATE)
    home.answer(died())
    home.decide(DATE, "edit", value=OTHER_DAY)
    home.decide(DATE, "back_to_review")
    assert home.drawn()["death_date"] == ""
    home.answer()
    assert len(home.changes(DATE)) == 2
    assert fresh(home.last(DATE)).execution == "pending"


def test_the_family_can_still_take_back_staffs_date(response_service):
    """The form showed it, and the Family removes it, alone or with the death. Its
    note then names the date Staff entered."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DECEASED, DATE)
    home.answer(died())
    home.decide(DATE, "edit", value=OTHER_DAY)
    assert home.drawn()["death_date"] == OTHER_DAY
    home.answer(died())
    assert home.notes()[DATE] == [ENTERED, "", note(DAY)]
    home.decide(DATE, "edit", value=OTHER_DAY)
    home.answer(here)
    assert home.notes()[DATE] == [ENTERED, "", "", note(DAY)]
    assert home.notes()[DECEASED][-1] == YES
    # An Edit a refresh has read is ParishSoft's date, which the form shows.
    home.answer(died())
    home.decide(DATE, "edit", value=OTHER_DAY)
    home.enter(DATE)
    home.refresh(died=date.fromisoformat(OTHER_DAY))
    assert checks(proposal=home.last(DATE)) == ["confirmed"]
    assert home.drawn()["death_date"] == OTHER_DAY
    home.answer(died())
    assert home.notes()[DATE][-1] == note(OTHER_DAY)


def test_a_date_corrected_then_taken_back(response_service):
    """Another date is an ordinary change. The note names the date Staff entered."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DECEASED, DATE)
    home.answer(died(OTHER_DAY))
    assert home.notes()[DATE] == ["", ""]
    home.answer(here)
    assert home.notes()[DATE] == [ENTERED, "", note(DAY)]
    assert home.changes(DATE)[1].superseded_by_id == home.last(DATE).pk


@pytest.mark.parametrize("says", [died(), here], ids=["date only", "all"])
def test_a_date_a_refresh_already_confirmed(response_service, says):
    """ParishSoft keeps a Member with a date of death on the form while nobody
    has marked them deceased. A Family that takes back the date it can still see
    must reach Staff, though a refresh read it."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DATE)
    home.refresh(died=DAY_READ)
    assert checks(proposal=home.last(DATE)) == ["confirmed"]
    assert home.drawn()["death_date"] == DAY
    home.answer(says)
    back = home.last(DATE)
    row = home.row(back)
    assert (back.baseline_value, back.submitted_value) == (DAY, None)
    assert (row["stage"], row["entry_note"]) == (Stage.TO_REVIEW, note(DAY))
    home.answer()
    assert len(home.changes(DATE)) == 2
    home.enter(DATE)
    home.refresh(died=None)
    assert checks(proposal=back) == ["confirmed"]


@pytest.mark.parametrize("entered", [False, True], ids=["never entered", "entered"])
def test_a_date_blanked_over_one_staff_ignored(response_service, entered):
    """The form then shows ParishSoft's own date. Blanking that one is taken, and
    reaches Staff when they had entered a date for the Family."""
    home = Household(response_service, died=date.fromisoformat(OTHER_DAY)).begin()
    home.answer(died(DAY))
    if entered:
        home.enter(DATE)
        home.decide(DATE, "back_to_review", note="Not typed yet")
        home.decide(DATE, "back_to_review")
    home.decide(DATE, "ignore")
    assert home.drawn()["death_date"] == OTHER_DAY
    home.answer()
    assert fresh(home.last(DATE)).decision == "ignored"
    home.answer(died())
    if entered:
        assert home.notes()[DATE] == [ENTERED, note(DAY)]
    else:
        assert home.notes()[DATE] == [""]
        assert home.last(DATE).execution == "cancelled"


def test_an_open_date_goes_with_the_death(response_service):
    """Staff entered only the death. A date still To review is withdrawn, not
    left there for somebody to accept."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DECEASED)
    home.answer(here)
    assert home.notes() == {DECEASED: [ENTERED, YES], DATE: [""]}
    assert home.last(DATE).execution == "cancelled"


def test_a_date_the_form_could_not_show(response_service):
    """Staff entered the date but ignored the death, so the form has the Member
    as living, with no date to take back."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DATE)
    home.decide(DECEASED, "ignore")
    assert home.drawn() is None
    home.answer(here)
    assert home.notes() == {DECEASED: [""], DATE: [""]}


# --- A New Member --------------------------------------------------------------


def removed_on_an_open_form(home):
    """The Family's form still shows the New Member when Staff enter them, and
    the Family removes them there."""
    home.answer(add_person)
    form = home.open()
    home.enter(NEW, member=ADDED)
    home.send(form, remove_person)
    return home.changes(NEW)


@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
def test_a_new_member_removed_after_staff_added_them(response_service, live):
    """The person stays in ParishSoft until Staff remove them, so the change is
    marked without a DUID and no refresh confirms it, listed or not."""
    home = Household(response_service).begin(live=live)
    first, back = removed_on_an_open_form(home)
    row = home.row(back)
    assert (row["stage"], row["entry_note"]) == (
        Stage.TO_REVIEW,
        note("Added Example"),
    )
    assert "New Member: Added Example" in str(row["who"])
    assert row["family_answer"] == "Removed by the Family"
    assert row["ignore_note"] == (
        "If ParishSoft still lists this person, they stay there."
    )
    assert row["entered_template"] is None and row["remark"] is None
    assert home.notes() == {NEW: [ENTERED, note("Added Example")]}
    assert home.open()["proposed_members"] == []
    home.answer()
    home.refresh(listed=True)
    assert checks(proposal=first) == []
    assert not home.row(back)["now_in_question"]
    home.answer()
    assert len(home.changes(NEW)) == 2 and fresh(back).execution == "pending"
    with pytest.raises(ValueError, match="Only a New Member"):
        member_id(fresh(back), str(ADDED))
    home.enter(NEW)
    assert home.row(back)["remark"] is None
    home.refresh(listed=True)
    home.refresh(listed=False)
    assert checks(proposal=back) == []
    assert home.row(back)["stage"] == Stage.ENTERED_BY_HAND
    home.answer()
    assert len(home.changes(NEW)) == 2


def test_a_new_member_taken_back_is_nobody(response_service):
    """Nobody to count in the household once census is off, to draw on a form by
    the earlier rule, or to give another Member DUID, whatever a page sends."""
    home = Household(response_service).begin()
    _, back = removed_on_an_open_form(home)
    response = Submission.objects.order_by("-family_version").first()
    with work_transaction():
        assert effective_household((3, 5), response).member_count == 2
    with drawn_before_the_release():
        assert home.open()["proposed_members"] == []
    home.enter(NEW)
    back = ProposedChange.objects.select_related("submission").get(pk=back.pk)
    assert back.execution == "resolved_external"
    assert member_correctable(back) is False


def test_a_removed_new_member_is_one_tab(response_service):
    """Staff added them, so a refresh that lists them adds no tab that says they
    joined after the Family answered. Once Staff remove them, none is left."""
    home = Household(response_service).begin()
    _, back = removed_on_an_open_form(home)

    def marks():
        """The hub's Member tabs, by mark and name."""
        campaign = home.harness.campaign.pk
        with task_login(ServiceRole.WEB, exact=True, reconnect=True):
            hub = read_hub_census(
                campaign,
                back.submission.family_id,
                census=True,
                scope=counted_now(campaign),
            )
        return [(tab.mark, tab.label) for tab in hub.members if "Added" in tab.label]

    assert marks() == [("removed", "Example, Added")]
    home.refresh(listed=True)
    assert marks() == [("removed", "Example, Added")]
    home.enter(NEW)
    assert marks() == [("removed", "Example, Added")]
    home.refresh(listed=False)
    assert marks() == [("removed", "Example, Added")]


def test_a_form_drawn_after_the_entry_takes_nothing_back(response_service):
    """It no longer shows the New Member, whom the next refresh lists, so the
    Family cannot have removed them there."""
    home = Household(response_service).begin()
    home.answer(add_person)
    home.enter(NEW, member=ADDED)
    assert home.open()["proposed_members"] == []
    for _ in range(2):
        home.answer()
    assert home.notes() == {NEW: [""]}
    home.refresh(listed=True)
    assert checks(proposal=home.last(NEW)) == ["confirmed"]


def test_a_new_member_whose_mark_was_undone(response_service):
    """Staff may have added them, so a removal is a change to review."""
    home = Household(response_service).begin()
    home.answer(add_person)
    home.enter(NEW, member=ADDED)
    home.decide(NEW, "back_to_review", note="Wrong DUID")
    home.answer(remove_person)
    assert home.notes() == {NEW: [ENTERED, note("Added Example")]}


@pytest.mark.parametrize("decision", [None, "accept", "ignore"])
def test_a_new_member_never_entered(response_service, decision):
    """Removed, they are withdrawn as before."""
    home = Household(response_service).begin()
    home.answer(add_person)
    if decision:
        home.decide(NEW, decision)
    home.answer(remove_person)
    assert home.notes() == {NEW: [""]}


def test_a_new_member_edited_on_an_open_form_then_removed(response_service):
    """An edit is an ordinary change, which the form goes on showing. Removed
    from there, the note is about the person Staff added."""
    home = Household(response_service).begin()
    home.answer(add_person)
    form = home.open()
    home.enter(NEW, member=ADDED)

    def rename(_, answers):
        """Another first name for the New Member."""
        (person,) = answers["proposed_members"].values()
        person["first_name"] = "Renamed"

    home.send(form, rename)
    assert home.notes() == {NEW: ["", ""]}
    assert len(home.open()["proposed_members"]) == 1
    home.answer(remove_person)
    assert home.notes() == {NEW: [ENTERED, "", note("Added Example")]}


# --- Where Staff see it ---------------------------------------------------------


@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
@pytest.mark.parametrize("kind", ["died", "new"])
def test_the_downloads_the_hub_and_the_timeline_say_so(response_service, kind, live):
    """The Stage column of a download, the Family hub's tab, which the review
    wizard draws too, and the Timeline, none of whose lines reads as the report
    given or entered again."""
    home = Household(response_service).begin(live=live)
    if kind == "new":
        field, value, key = NEW, "Added Example", ("proposed_member", None)
        entered = f"{ENTERED} ParishSoft Member DUID 77."
        removed_on_an_open_form(home)
    else:
        field, value, key = DECEASED, "Yes", ("member", MEMBER)
        entered = ENTERED
        home.answer(died())
        home.enter(DECEASED)
        home.answer(here)
    first, back = home.changes(field)
    key = (key[0], back.entity_key)
    lines = export_rows({"rows": list(home.rows().values())}, ZoneInfo("UTC"))
    assert sorted(
        (line[HEADINGS.index("Stage")], line[HEADINGS.index("ParishSoft now")])
        for line in lines
    ) == [
        (f"Entered by hand. Accepted. {entered}", ""),
        (f"To review. {note(value)}", ""),
    ]
    campaign, family = home.harness.campaign.pk, first.submission.family_id
    principal = principal_of(home.harness, home.staff)

    def timeline():
        """The Family's review and request lines, as (what happened, details)."""
        scope = counted_now(campaign)
        values = {"response_mode": scope.response_mode}
        values |= {"family": family, "campaign": campaign}
        values |= {"epoch": scope.rehearsal_epoch_id}
        return [
            [(str(what), str(detail)) for _, what, detail in lines]
            for lines in read_reviews(values, principal)
        ]

    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        scope = counted_now(campaign)
        work = census_worklist(
            campaign, family, principal, prefix="hub", writable=True, scope=scope
        )
        census = read_hub_census(campaign, family, census=True, scope=scope)
    (tab,) = [item for item in census.members if item.entity == key]
    tab = census_subject(tab, work)
    shown = tab.addition if kind == "new" else tab.changed[0]
    assert (shown.item_id, shown.note) == (str(back.pk), note(value))
    assert shown.label == (REMOVED if kind == "new" else NOT_DECEASED)
    who = ": Added Example" if kind == "new" else " for Second Example"
    duid = f" (Family DUID {shown.item['family_duid']})"
    assert shown.item["name"] == shown.label + who + duid
    assert tab.label == ("Example, Added" if kind == "new" else "Example, Second")
    assert tab.mark == ("removed" if kind == "new" else "")
    given, taken_back = (
        ("New Member: Example, Added", f"{REMOVED}: Example, Added")
        if kind == "new"
        else ("Deceased for Example, Second", f"{NOT_DECEASED} for Example, Second")
    )
    home.enter(field)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        steps, asked = timeline()
    assert sorted(detail for _, detail in asked) == sorted([given, taken_back])
    assert [(what, detail.split("; by ")[0]) for what, detail in steps] == [
        (what, item)
        for item in (given, taken_back)
        for what in ("Accepted", "Entered by hand")
    ]


# --- The guards and the file's own check -----------------------------------------


def test_a_submit_never_depends_on_it(response_service, monkeypatch):
    """The database admits the change and does not require it."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DECEASED, DATE)
    monkeypatch.setattr(proposals, "reports_taken_back", lambda *_: [])
    home.answer(here)
    assert len(home.changes(DECEASED)) == len(home.changes(DATE)) == 1


@pytest.mark.parametrize(
    "steps,forged,match",
    [
        ("entered", {"handling": "api"}, "immutable response"),
        ("entered", {"submitted_value": None}, "immutable response"),
        ("accepted", {}, "no admitted response owner|immutable response"),
        ("died instead", {}, "no admitted response owner|immutable response"),
    ],
)
def test_sql_admits_only_a_real_one(
    response_service, monkeypatch, steps, forged, match
):
    """The database reads the entry itself."""
    home = Household(response_service).begin()
    home.answer(moved)
    if steps == "accepted":
        home.decide(MOVED, "accept")
    else:
        home.enter(MOVED)
    count = ProposedChange.objects.count()
    create = ProposedChange.objects.create

    def forging(**row):
        """Store the move's change as ``forged``."""
        if row["field"] == MOVED:
            row |= forged
        return create(**row)

    monkeypatch.setattr(
        proposals, "reports_taken_back", lambda *_: [("member", MEMBER, MOVED)]
    )
    monkeypatch.setattr(ProposedChange.objects, "create", forging)
    with pytest.raises(IntegrityError, match=match):
        home.answer(died() if steps == "died instead" else here)
    assert ProposedChange.objects.count() == count


@pytest.mark.usefixtures("earlier_submits")
def test_a_form_drawn_by_the_earlier_rule(response_service):
    """Such a form did not show an entered report, so leaving it out says
    nothing; a change that took one back stays as it is."""
    home = Household(response_service).begin()
    home.answer(moved)
    home.enter(MOVED)
    with drawn_before_the_release():
        home.answer(here)
        assert home.notes() == {MOVED: [""]}
    home.answer(here)
    assert home.notes() == {MOVED: [ENTERED, YES]}
    with drawn_before_the_release():
        home.answer()
    assert fresh(home.last(MOVED)).execution == "pending"
    assert len(home.changes(MOVED)) == 2


def reading(response, entity, key, field):
    """The rows the SQL reading gives for a response."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT * FROM {READING}(%s,%s,%s,%s)", [response.pk, entity, key, field]
        )
        return cursor.fetchall()


def test_the_reading_is_for_these_reports_alone(response_service):
    """Not for another field, entity or Member, nor for a response with no such
    Member."""
    home = Household(response_service).begin()
    home.answer(died(DAY))
    home.enter(DECEASED, DATE)
    home.answer(here)
    response = Submission.objects.order_by("-family_version").first()
    assert len(reading(response, "member", MEMBER, DECEASED)) == 1
    for asked in (
        ("member", MEMBER, "prefix"),
        ("member", MEMBER, NEW),
        ("member", MEMBER, MOVED),
        ("member", "3", DECEASED),
        ("member", "9", DECEASED),
        ("proposed_member", MEMBER, NEW),
        ("family", "1", "email_opt_out"),
    ):
        assert reading(response, *asked) == [], asked


@pytest.mark.parametrize(
    "stale", ["guard", "complete", "definer", "rights", "reading", "stepped"]
)
def test_the_migrations_check_refuses_a_stale_schema(stale):
    """0245's DO block passes on the guard before 0308, and fails over either
    earlier guard, a function that changed its rights, or a reading that takes
    any refresh's check for one made since the mark."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?^\$check\$;", FROZEN, re.M | re.S)[0]
    function = f"public.{READING}(uuid,text,text,text)"
    body = re.search(
        rf"^CREATE FUNCTION public\.{READING}\(.*?^\$\$;", FROZEN, re.M | re.S
    )[0].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
    broken = SimpleNamespace(
        guard=definition_before("0245", GUARD),
        complete=definition_before("0245", COMPLETE),
        definer=f"ALTER FUNCTION public.{COMPLETE}() SECURITY DEFINER",
        rights=f"ALTER FUNCTION {function} SECURITY DEFINER",
        reading=f"DROP FUNCTION {function}",
        stepped=body.replace("k.item_version>entered.stepped", "true"),
    )
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(DERIVED_BEFORE_0308)
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(getattr(broken, stale))
        with (
            pytest.raises(DatabaseError, match="Migration 0245"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
