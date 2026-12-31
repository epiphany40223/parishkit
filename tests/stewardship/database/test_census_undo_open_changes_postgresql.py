"""One open change for each field of a Member, whatever the order (#3295).

Staff mark a change of a Member's field Entered by hand, the Family reports the
Member moved or deceased, and Staff undo the mark: the change is open again on
a response that the Family's last one no longer follows. Its next answer for the
field must take that change's place, as it does when nobody reported a move
(review-pipeline spec, "One open change for each field"). Every step is a real
one (``household_reports``).
"""

import os
import random
import re
from contextlib import nullcontext

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.reports.hub_census import read_hub_census
from parishkit.stewardship.reports.response_dashboard import counted_now
from parishkit.stewardship.responses.effective import CLOSED_EXECUTIONS
from parishkit.stewardship.responses.models import ProposedChange, Submission

from ..census_factory import address
from .census_decisions import fresh
from .earlier_guards import DERIVED_BEFORE_0308, definition_before
from .household_reports import MEMBER, Household, died, here, moved
from .task_logins import task_login
from .test_census_worklist_page_postgresql import staff_browser
from .test_removed_value_refresh_postgresql import FROZEN
from .test_review_wizard_members_postgresql import position
from .test_review_wizard_postgresql import location, start
from .test_review_wizard_sections_postgresql import page, section
from .test_reviewed_form_postgresql import drawn_before_the_release

pytestmark = pytest.mark.django_db(transaction=True)

# From 10: without the fix each of these four finds the fault.
SEEDS = range(10, 10 + int(os.environ.get("PARISHKIT_UNDO_WALKS", "4")))
STEPS = 30
# The field, its ParishSoft name and the value ParishSoft has at the start.
FIELD, SOURCE, HELD = "prefix", "salutation", "Mr."
BOTH = pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
REPORTS = pytest.mark.parametrize("gone", [moved, died()], ids=["moved", "died"])


def begin(harness, *, live=True):
    """Family 1 with ParishSoft's value of Member 5's field."""
    return Household(harness, values={SOURCE: HELD}).begin(live=live)


def gives(value):
    """The Member still lives here, and the field's answer is ``value``."""

    def give(form, answers):
        here(form, answers)
        answers["members"][MEMBER][FIELD] = value

    return give


def drawn(form):
    """The field's value on a form."""
    member = next(row for row in form["members"] if row["id"] == MEMBER)
    return next(row["value"] for row in member["fields"] if row["name"] == FIELD)


def box(form, name):
    """A field's value on a form, and whether it is marked as changed."""
    if name == FIELD:
        fields = next(row for row in form["members"] if row["id"] == MEMBER)["fields"]
    else:
        fields = form["household"]["fields"]
    found = next(row for row in fields if row["name"] == name)
    return found["value"], found["changed"]


def stored(name):
    """The answer for the field that the Family's last response holds."""
    answers = Submission.objects.order_by("-family_version").first().answers
    return (answers["members"][MEMBER] if name == FIELD else answers["family"])[name]


def street(line):
    """``address(line1=line)`` as ParishSoft has it."""
    return {
        "primaryAddress1": line,
        "primaryCity": "Louisville",
        "primaryState": "KY",
        "primaryPostalCode": "40223",
    }


def undo(home):
    """Staff take their mark on the field's newest change back."""
    home.decide(FIELD, "back_to_review", note="Not typed yet")


def open_changes():
    """Every open change, by the field of the person it is for."""
    found = {}
    for row in ProposedChange.objects.exclude(execution__in=CLOSED_EXECUTIONS):
        found.setdefault((row.entity_kind, row.entity_key, row.field), []).append(row)
    return found


@BOTH
@REPORTS
def test_a_new_answer_replaces_the_change_staff_reopened(response_service, live, gone):
    """The steps of the issue: entered, reported gone, undone, another answer."""
    home = begin(response_service, live=live)
    home.answer(gives("Dr."))
    home.enter(FIELD)
    home.answer(gone)
    undo(home)
    home.answer(gives("Prof."))
    first, last = home.changes(FIELD)
    assert (first.execution, first.superseded_by_id) == ("superseded", last.pk)
    assert (last.submitted_value, last.execution) == ("Prof.", "pending")


@REPORTS
def test_the_form_shows_the_reopened_change_again(response_service, gone):
    """After "still lives here" the form has the Family's own answer, so leaving
    it keeps the change and its decision, and setting it back withdraws it. The
    value may have been typed, so Staff are told (#3281)."""
    home = begin(response_service)
    home.answer(gives("Dr."))
    home.enter(FIELD)
    home.answer(gone)
    undo(home)
    form = home.open()
    assert drawn(form) == "Dr."
    [change] = home.changes(FIELD)
    home.send(form, here)
    assert fresh(change).version == change.version
    assert (fresh(change).decision, fresh(change).execution) == ("approved", "pending")
    form = home.open()
    assert drawn(form) == "Dr."
    home.send(form, gives(HELD))
    first, last = home.changes(FIELD)
    assert (first.pk, first.superseded_by_id) == (change.pk, last.pk)
    assert home.notes()[FIELD][1].startswith(
        "Withdrawn by the Family after it was entered: Dr."
    )


def left_after_the_undo(gone):
    """The Family had its form open while Staff undid the mark, and left the
    field at ParishSoft's value."""

    def steps(home):
        home.answer(gives("Dr."))
        home.enter(FIELD)
        home.answer(gone)
        form = home.open()
        undo(home)
        home.send(form, here)

    return steps


def confirmed(give, name, *, before, then):
    """A refresh confirmed the entry (``before``), ParishSoft then changed
    (``then``), the Family left that value, and Staff undid the mark."""

    def steps(home):
        home.answer(give)
        home.enter(name)
        home.refresh(**before)
        home.refresh(**then)
        home.answer()
        home.decide(name, "back_to_review", note="Not typed yet")

    return steps


def ignored(home):
    """Staff ignored the change, the Family left the ParishSoft value its form
    then showed, and Staff changed their mind."""
    home.answer(gives("Dr."))
    home.decide(FIELD, "ignore")
    home.answer()
    home.decide(FIELD, "back_to_review")


def household(name, value):
    """The Family's own answer for one of its fields."""

    def give(form, answers):
        answers["family"][name] = value

    return give


# How an older change comes to be open under another last answer of the Family's:
# the field, the steps, and the answer that replaces the change.
OLDER = {
    "left, moved": (FIELD, left_after_the_undo(moved), gives("Prof.")),
    "left, died": (FIELD, left_after_the_undo(died()), gives("Prof.")),
    "confirmed": (
        FIELD,
        confirmed(
            gives("Dr."),
            FIELD,
            before={"values": {SOURCE: "Dr."}},
            then={"values": {SOURCE: "Rev."}},
        ),
        gives("Dr."),
    ),
    "ignored": (FIELD, ignored, gives("Dr.")),
    "opt-out": (
        "email_opt_out",
        confirmed(
            household("email_opt_out", True),
            "email_opt_out",
            before={"family": {"sendNoMail": True}},
            then={"family": {"sendNoMail": False}},
        ),
        household("email_opt_out", True),
    ),
    "home address": (
        "home_address",
        confirmed(
            household("home_address", address(line1="9 Census Way")),
            "home_address",
            before={"family": street("9 Census Way")},
            then={"family": street("7 Later Street")},
        ),
        household("home_address", address(line1="5 Third Road")),
    ),
}


@pytest.mark.parametrize("case", OLDER)
def test_the_familys_last_answer_wins(response_service, case):
    """The form shows the Family's last answer, not an older change that Staff
    reopened, so leaving the form never sends the older one again (#3295). The
    change stays with Staff, and another answer replaces it."""
    name, steps, other = OLDER[case]
    home = begin(response_service)
    home.refresh(family={"sendNoMail": False})
    steps(home)
    [change] = home.changes(name)
    assert change.execution == "pending"
    last = stored(name)
    assert last != change.submitted_value
    for _ in range(2):
        form = home.open()
        assert box(form, name) == (last, False)
        home.send(form)
        assert stored(name) == last
        assert fresh(change).version == change.version
    home.answer(other)
    first, newest = home.changes(name)
    assert (first.pk, first.superseded_by_id) == (change.pk, newest.pk)


@pytest.mark.parametrize(
    ("name", "give", "held", "entered"),
    [
        ("email_opt_out", household("email_opt_out", True), False, "Yes"),
        (FIELD, gives("Dr."), HELD, "Dr."),
    ],
    ids=["opt-out", "member"],
)
def test_the_last_answer_wins_once_staff_enter_the_older_one(
    response_service, name, give, held, entered
):
    """Staff undo an Ignore, accept the older answer and enter it: the form still
    shows the Family's last answer. Leaving it keeps that, and tells Staff that
    they entered a value the Family no longer wants."""
    home = begin(response_service)
    home.refresh(family={"sendNoMail": False})
    home.answer(give)
    home.decide(name, "ignore")
    home.answer()
    assert stored(name) == held
    home.decide(name, "back_to_review")
    home.enter(name)
    form = home.open()
    assert box(form, name) == (held, False)
    home.send(form)
    assert stored(name) == held
    older, newest = home.changes(name)
    assert older.execution == "resolved_external"
    assert (newest.submitted_value, newest.execution) == (held, "pending")
    assert home.notes()[name][1].startswith(
        f"Withdrawn by the Family after it was entered: {entered}"
    )


def test_a_reviewers_value_the_family_left_is_not_another_answer(response_service):
    """The form showed Staff's value and the Family left it: the change is still
    the Family's item, so the next form shows what Staff give it now."""
    home = begin(response_service)
    home.answer(gives("Dr."))
    home.decide(FIELD, "edit", value="Sr.")
    home.answer()
    assert stored(FIELD) == "Sr."
    home.decide(FIELD, "back_to_review")
    home.decide(FIELD, "edit", value="Jr.")
    assert box(home.open(), FIELD) == ("Jr.", True)


@pytest.mark.parametrize("answer", [here, gives("Prof.")], ids=["left", "another"])
def test_a_confirmed_change_undone_while_the_form_is_open(response_service, answer):
    """The Family's last response gave the change's own answer, so the database
    wants the change closed: leaving the form withdraws it, with no note, and the
    submit is accepted."""
    home = begin(response_service)
    home.answer(gives("Dr."))
    home.enter(FIELD)
    home.refresh(values={SOURCE: "Dr."})
    form = home.open()
    undo(home)
    home.send(form, answer)
    changes = home.changes(FIELD)
    closed = "cancelled" if answer is here else "superseded"
    assert (changes[0].execution, len(changes)) == (closed, 1 + (answer is not here))
    assert home.notes()[FIELD][0] == ""


def test_a_form_open_while_staff_undo_the_mark(response_service):
    """The form shows ParishSoft's value, and the Family types another one: the
    change it never showed still gives way, and the submit is accepted."""
    home = begin(response_service)
    home.answer(gives("Dr."))
    home.enter(FIELD)
    home.answer(moved)
    form = home.open()
    undo(home)
    home.send(form, gives("Prof."))
    first, last = home.changes(FIELD)
    assert (first.execution, first.superseded_by_id) == ("superseded", last.pk)


@pytest.mark.usefixtures("earlier_submits")
@pytest.mark.parametrize("value", ["Dr.", "Prof."])
def test_a_form_drawn_before_the_reviewed_form(response_service, value):
    """The earlier rule: the same answer carries the decision to its successor,
    another one starts again, and either takes the reopened change's place."""
    home = begin(response_service)
    home.answer(gives("Dr."))
    home.enter(FIELD)
    home.answer(moved)
    undo(home)
    with drawn_before_the_release():
        home.answer(gives(value))
    first, last = home.changes(FIELD)
    assert first.superseded_by_id == last.pk
    kept = "approved" if value == "Dr." else "unreviewed"
    assert (last.submitted_value, last.decision) == (value, kept)


def test_a_confirmed_change_reopened_after_parishsoft_moved_on(response_service):
    """No report at all: a refresh confirmed the entry, ParishSoft's value then
    changed, the Family left that one, and Staff undid the mark. The next answer
    takes its place all the same."""
    home = begin(response_service)
    home.answer(gives("Dr."))
    home.enter(FIELD)
    home.refresh(values={SOURCE: "Dr."})
    home.refresh(values={SOURCE: "Rev."})
    home.answer()
    assert len(home.changes(FIELD)) == 1
    undo(home)
    home.answer(gives("Prof."))
    first, last = home.changes(FIELD)
    assert first.superseded_by_id == last.pk


@BOTH
@pytest.mark.parametrize("last", ["moved", "here"])
def test_the_hub_and_the_wizard_show_a_reopened_change(
    response_service, google, live, last
):
    """Both list it as Census changes does, with no further response: after a
    report, and after a form drawn before the undo."""
    home = begin(response_service, live=live)
    home.answer(gives("Dr."))
    home.enter(FIELD)
    home.answer(moved)
    form = home.open()
    undo(home)
    if last == "here":
        home.send(form, here)
    [change] = home.changes(FIELD)
    assert on_the_hub(home)[str(change.pk)] == "To enter by hand"
    home.decide(FIELD, "back_to_review")
    assert on_the_hub(home)[str(change.pk)] == "To review"
    browser = staff_browser(google)
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        fields = {"mode": "advanced", "stage": "to_review"}
        run = location(start(browser, **fields)[0])[1]["run"]
        markup = page(browser, run, position(run, "member", MEMBER))
    assert f'<tr id="review-member-census-row-{change.pk}"' in section(markup)
    assert "is no longer listed" not in markup


def staff_steps(home):
    """What Staff can do now with the field's newest change."""
    changes = home.changes(FIELD)
    row = changes[-1] if changes else None
    if row is None or row.execution in {"cancelled", "superseded", "conflict"}:
        return []
    if row.execution == "resolved_external":
        return ["undo", "undo"]
    if row.decision == "ignored":
        return ["back"]
    if row.decision == "approved":
        return ["enter", "enter", "back"]
    return ["enter"] * 6 + ["ignore", "edit"]


def take(home, step):
    """One of ``staff_steps``."""
    if step == "enter":
        home.enter(FIELD)
    elif step == "undo":
        undo(home)
    elif step == "edit":
        home.decide(FIELD, "edit", value="Sr.")
    else:
        home.decide(FIELD, "ignore" if step == "ignore" else "back_to_review")


def on_the_hub(home):
    """The ids of the changes the Family hub's census tabs show, with stages."""
    campaign, family = home.harness.campaign.pk, Submission.objects.first().family_id
    with task_login(ServiceRole.WEB, exact=True, reconnect=True):
        scope = counted_now(campaign)
        hub = read_hub_census(campaign, family, census=True, scope=scope)
    return {
        row.item_id: row.stage_label
        for tab in (hub.family, *hub.members)
        for row in tab.changed
    }


def check_open(home):
    """At most one open change for each field, and it is the newest. The Family
    hub lists each. One whose answer ParishSoft holds, or that it has no value
    for as the Family asked, is no Conflict (#3327)."""
    shown = on_the_hub(home) if open_changes() else {}
    for identity, rows in open_changes().items():
        assert len(rows) == 1, identity
        changes = home.changes(identity[2])
        newest = [row for row in changes if row.entity_key == identity[1]][-1]
        assert rows[0].pk == newest.pk, identity
        assert str(newest.pk) in shown, identity
        if newest.execution == "conflict" and newest.field == FIELD:
            carried = (
                newest.admin_value if newest.admin_value_set else newest.submitted_value
            )
            assert (carried or "") != (newest.current_value or ""), identity


def check_answer(home, answer, older):
    """The Family's last ``answer`` for the field won: an open change says it
    (or Staff ignored it), and one ParishSoft does not hold has its change.
    ``older`` is the field's newest change before a form left as drawn: if it is
    open with another value, the form did not show it, and it stays as it was for
    Staff to decide ("One open change for each field")."""
    rows = home.changes(FIELD)
    newest = rows[-1] if rows else None
    # A removed value is a blank or null.
    says = newest and {newest.submitted_value or "", newest.admin_value}
    if newest and newest.execution in {"pending", "conflict"}:
        left = older and (newest.pk, newest.version) == (older.pk, older.version)
        assert left or newest.decision == "ignored" or answer in says
    if answer != (home.values[SOURCE] or ""):
        assert newest.execution not in {"cancelled", "superseded"}
        assert answer in says


@pytest.mark.usefixtures("earlier_submits")
@pytest.mark.parametrize("cleared", [False, True], ids=["values", "cleared"])
@pytest.mark.parametrize("seed", SEEDS)
def test_any_order_of_steps_leaves_one_open_change(response_service, seed, cleared):
    """Answers, marks, undos, a move or a death, taking it back and refreshes, in
    any order, also while a form is open. Every submit is accepted. ``cleared``
    walks also remove the value, which ParishSoft then has as a blank or null.
    ``PARISHKIT_UNDO_WALKS`` runs more of them."""
    chance = random.Random(seed)
    home, steps = begin(response_service, live=bool(seed % 2)), []
    values = ["Dr.", "" if cleared else "Prof.", HELD]
    try:
        for _ in range(STEPS):
            # Staff and the Family mostly take turns, so that a mark follows an
            # answer, and an undo a report.
            weights = (8, 2, 1) if steps and steps[-1][0] == "staff" else (2, 8, 1)
            move = chance.choices(("family", "staff", "refresh"), weights)[0]
            if move == "refresh":
                status = chance.choice(["Active"] * 7 + ["Inactive"])
                read = chance.choice(values) or chance.choice(["", None])
                home.refresh(status=status, values={SOURCE: read})
                steps.append(("refresh", home.status, home.values[SOURCE]))
            elif move == "staff":
                if choices := staff_steps(home):
                    steps.append(("staff", chance.choice(choices)))
                    take(home, steps[-1][1])
            else:
                # Seldom, a form drawn before the reviewed form shipped.
                early = chance.random() < 0.1
                with drawn_before_the_release() if early else nullcontext():
                    form = home.open()
                if not any(row["id"] == MEMBER for row in form["members"]):
                    steps.append(("family", "not on the form"))
                    home.send(form)
                    check_open(home)
                    continue
                shown = drawn(form)
                between = None
                if chance.random() < 0.3 and (choices := staff_steps(home)):
                    between = chance.choice(choices)
                    take(home, between)
                changes = home.changes(FIELD)
                entered = changes and changes[-1].execution == "resolved_external"
                story = chance.choice(
                    ["moved", "died"] * (4 if entered else 1) + ["here", *values] * 2
                )
                steps.append(("family", story, shown, between, early))
                if story in ("moved", "died"):
                    home.send(form, moved if story == "moved" else died())
                else:
                    answer = shown if story == "here" else story
                    home.send(form, gives(answer))
                    older = changes[-1] if changes and answer == shown else None
                    if answer != shown or between is None:
                        check_answer(home, answer, older)
            check_open(home)
    except BaseException:
        print(*steps, sep="\n")
        raise


@pytest.mark.parametrize(
    "stale",
    ["stewardship_response_derived_guard_v1", "stewardship_census_entry_taken_back_v1"],
)
def test_the_migrations_check_refuses_an_earlier_census_function(stale):
    """0249's DO block passes on the guard before 0308 and fails over either
    function as it was before."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?^\$check\$;", FROZEN, re.M | re.S)[0]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(DERIVED_BEFORE_0308)
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(definition_before("0249", stale))
        with (
            pytest.raises(DatabaseError, match="Migration 0249"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
