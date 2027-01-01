"""A gender is compared as a word, from the Submit to the refresh (#3717).

ParishSoft gives a gender as a code (F), a change holds the word (Female) and an
answer left as drawn holds the code. Every step is a real one
(``test_census_taken_back_postgresql.Case``): submits and decisions on the web
login, refreshes on the worker login, whose guards compare for themselves.
Migration 0268's functions are put back to 0249's for rows of an earlier release.
"""

import re
from contextlib import contextmanager
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.models import Q

from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.responses import comparison, refresh_checks
from parishkit.stewardship.responses.models import Submission

from .census_decisions import decide, fresh
from .earlier_guards import DERIVED_BEFORE_0308, definition_before
from .test_census_add_page_postgresql import worklist
from .test_census_additions_postgresql import add
from .test_census_taken_back_postgresql import HELD, begin, noted
from .test_refresh_checks_postgresql import (
    checks,
    started,  # noqa: F401 (a fixture)
)
from .test_removed_value_refresh_postgresql import GENDER, SOURCES, MemberCase

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("started"),
]

FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0268_gender_as_word.sql"
).read_text(encoding="utf-8")
KEY = "stewardship_refresh_value_key_v1"
READING = "stewardship_census_entry_taken_back_v1"
# A gender, and a field that ParishSoft gives as a change holds it: the first must
# behave as the second. Each with the Family's value, ParishSoft's old one and
# ParishSoft's reading of the first.
ALIKE = pytest.mark.parametrize(
    ("field", "new", "old", "read"),
    [("gender", "Female", "M", "F"), ("nickname", "Bobby", "Bob", "Bobby")],
    ids=["gender", "nickname"],
)


def case_of(harness, field="gender", old="M", new="Female"):
    """A case of ``field``, whose third value ParishSoft reads as another one."""
    third = GENDER[2] if field == "gender" else SOURCES[field][2]
    case = MemberCase(harness, field, old, new, third)
    begin(harness, case)
    return case


def entered_gender(harness):
    """Staff mark the Family's Female, where ParishSoft had M; case and change."""
    case = case_of(harness)
    change = case.answer("Female")
    case.enter(change)
    return case, change


def stored(change):
    """Member 3's gender in the newest response of ``change``'s Family."""
    responses = Submission.objects.filter(family=change.submission.family)
    return responses.latest("family_version").answers["members"]["3"]["gender"]


def unmarked(drawn):
    """Whether the form draws the field with neither mark."""
    return not (drawn["changed"] or drawn["conflict"])


@contextmanager
def before_0268(monkeypatch):
    """The comparison, and with it the refresh, of the releases before 0268: a
    code and its word are two values, and a gender gets no check."""
    with connection.cursor() as cursor:
        for name in (KEY, READING):
            cursor.execute(definition_before("0268", name))
    try:
        with monkeypatch.context() as earlier:
            earlier.setattr(comparison, "gender_word", lambda value: value)
            earlier.setattr(
                refresh_checks, "CHECKED", refresh_checks.CHECKED & ~Q(field="gender")
            )
            yield earlier
    finally:
        with transaction.atomic(), connection.cursor() as cursor:
            for name in (KEY, READING):
                cursor.execute(definition_before("9999", name))


# --- The refresh's check ------------------------------------------------------


@pytest.mark.parametrize("read", ["F", "f", " F ", "Female", "FEMALE"])
def test_a_right_gender_is_confirmed(response_service, read):
    """In every form that ParishSoft can give it."""
    case, change = entered_gender(response_service)
    case.refresh(read)
    assert checks(proposal=change) == ["confirmed"]
    row = case.row(change)
    assert row["stage"] == Stage.CONFIRMED and row["parishsoft_now"]


def test_a_gender_not_typed_yet_is_not_seen_after_enough_refreshes(response_service):
    """ParishSoft still at the value it had at the mark."""
    case, change = entered_gender(response_service)
    for _ in range(2):
        case.refresh("M")
    row = case.row(change)
    assert row["stage"] == Stage.ENTERED_BY_HAND and row["not_seen"]
    assert checks(proposal=change) == ["unchanged", "unchanged"]
    case.refresh("F")
    assert case.row(change)["stage"] == Stage.CONFIRMED


def test_a_wrong_gender_is_entered_incorrectly_until_corrected(response_service):
    """Marked again without a correction, it is judged against the wrong value."""
    case, change = entered_gender(response_service)
    case.refresh("U")
    row = case.row(change)
    assert row["stage"] == Stage.ENTERED_INCORRECTLY
    assert row["parishsoft_now"] == "U"
    decide(case.harness, case.staff, [fresh(change)], "entered_by_hand")
    case.refresh("u")
    assert case.row(change)["stage"] == Stage.ENTERED_BY_HAND
    case.refresh("F")
    assert case.row(change)["stage"] == Stage.CONFIRMED


@pytest.mark.parametrize("read", [None, "X", "Fem"])
def test_an_unknown_gender_never_matches_and_never_fails(response_service, read):
    """No value or another code is not Female: Staff are told, before they mark the
    change and after it, and the same value again is nothing new."""
    case = case_of(response_service)
    change = case.answer("Female")
    case.refresh(read)
    assert case.row(change)["stage"] == Stage.CONFLICT
    case.refresh("M")
    assert case.row(change)["stage"] == Stage.TO_REVIEW
    case.enter(change)
    for _ in range(2):
        case.refresh(read)
    assert checks(proposal=change) == ["entered_incorrectly"]
    assert case.row(change)["parishsoft_now"] == (read or "")
    # Now the value that an answer is given against.
    male = case.answer("Male")
    for value, stage in [("F", Stage.CONFLICT), (read, Stage.TO_REVIEW)]:
        case.refresh(value)
        assert case.row(male)["stage"] == stage


# --- Before the mark ----------------------------------------------------------


@ALIKE
def test_a_value_typed_before_the_mark_is_no_conflict(
    response_service, field, new, old, read
):
    """ParishSoft holds it, so the change keeps its stage and the row says so."""
    case = case_of(response_service, field, old, new)
    change = case.answer(new)
    case.refresh(read)
    row = case.row(change)
    assert row["stage"] == Stage.TO_REVIEW and row["already_held"]
    assert unmarked(case.leave())
    assert case.changes() == [change] and fresh(change).execution == "pending"
    case.enter(change)
    case.refresh(read)
    assert case.row(change)["stage"] == Stage.CONFIRMED


def test_a_third_gender_is_still_a_conflict(response_service):
    """As the other value of any other field is."""
    case = case_of(response_service)
    change = case.answer("Female")
    case.refresh("U")
    assert case.row(change)["stage"] == Stage.CONFLICT
    assert case.leave()["conflict"]


@ALIKE
def test_a_value_typed_and_not_marked_makes_no_second_change(
    response_service, field, new, old, read
):
    """The first value is entered and read. The Family then goes back to the old
    one, and somebody types that without marking it. The form shows it, and leaving
    it as drawn changes nothing."""
    case = case_of(response_service, field, old, new)
    first = case.answer(new)
    case.enter(first)
    case.refresh(read)
    back = case.answer("Male" if field == "gender" else old)
    case.refresh(old)
    version = fresh(back).version
    drawn = case.leave()
    assert drawn["value"] == ("Male" if field == "gender" else old)
    assert unmarked(drawn)
    assert case.changes() == [first, back]
    assert (fresh(back).execution, fresh(back).version) == ("pending", version)
    assert case.row(back)["already_held"]


@ALIKE
def test_an_undone_mark_whose_value_parishsoft_holds_keeps_the_change(
    response_service, field, new, old, read
):
    """Staff undid the mark, and a refresh reads the value. The form left as drawn
    neither withdraws the open change nor makes another."""
    case = case_of(response_service, field, old, new)
    change = case.answer(new)
    case.enter(change)
    decide(case.harness, case.staff, [fresh(change)], "back_to_review", note="Wrong")
    case.refresh(read)
    drawn = case.leave()
    assert drawn["value"] == new and unmarked(drawn)
    assert case.changes() == [change] and fresh(change).execution == "pending"


# --- The Family submits again -------------------------------------------------


def test_a_family_that_leaves_an_entered_gender_takes_nothing_back(response_service):
    """Its answer is stored as ParishSoft's F and the change says Female: a second
    Submit makes no change. A new mind is an ordinary change, and the old value
    again, once that one is entered and read, is another."""
    case, change = entered_gender(response_service)
    case.refresh("F")
    drawn = case.leave()
    assert drawn["value"] == "Female" and stored(change) == "F"
    assert unmarked(drawn) and case.changes() == [change]
    row = case.row(change)
    assert row["stage"] == Stage.CONFIRMED and row["stage_note"] == ""
    male = case.answer("Male")
    assert (male.submitted_value, male.execution) == ("Male", "pending")
    case.enter(male)
    case.refresh("M")
    case.leave()
    assert case.changes() == [change, male]
    assert case.answer("Female").submitted_value == "Female"
    assert len(case.changes()) == 3


@ALIKE
def test_an_entry_the_parish_corrects_later_is_not_withdrawn(
    response_service, field, new, old, read
):
    """The entry is read, the Family submits again, and the parish then corrects
    ParishSoft. A Family that leaves the form as drawn takes nothing back."""
    case = case_of(response_service, field, old, new)
    change = case.answer(new)
    case.enter(change)
    case.refresh(read)
    case.leave()
    case.refresh(old)
    case.leave()
    assert case.changes() == [change]
    assert "Withdrawn" not in case.row(change)["stage_note"]


@pytest.mark.parametrize("undone", [False, True], ids=["entered", "undone"])
def test_an_entered_gender_set_back_is_taken_back(response_service, undone):
    """Set back to ParishSoft's M before a refresh reads the entered Female, it
    still reaches Staff, also when they undid the mark."""
    case, change = entered_gender(response_service)
    if undone:
        decide(
            case.harness, case.staff, [fresh(change)], "back_to_review", note="Wrong"
        )
    back = case.answer("Male")
    assert back.pk != change.pk and back.submitted_value == "M"
    assert noted(case.row(back), case)
    # An Edit to the Family's own gender is a plain Accept, though one is a code.
    decide(case.harness, case.staff, [back], "edit", value="Male")
    assert (fresh(back).decision, fresh(back).admin_value_set) == ("approved", False)
    case.enter(back)
    case.refresh("M")
    assert case.row(back)["stage"] == Stage.CONFIRMED


def test_a_mistyped_gender_the_family_then_agrees_with_is_taken_back(response_service):
    """A refresh reads U for the entered Female, and the Family says Unspecified:
    another gender, so it reaches Staff. Only a refresh that started after the
    answer says that ParishSoft already holds it."""
    case, change = entered_gender(response_service)
    case.refresh(case.third)
    # Left as drawn, the Family's Female stands, and is marked: ParishSoft has U.
    drawn = case.leave()
    assert drawn["value"] == stored(change) == "Female" and drawn["conflict"]
    assert case.changes() == [change]
    back = case.answer("Unspecified")
    assert back.pk != change.pk and back.submitted_value == "U"
    assert noted(case.row(back), case)
    case.refresh(case.third)
    assert noted(case.row(back), case, then=HELD)


# --- A gender the parish added ------------------------------------------------


@ALIKE
@pytest.mark.parametrize("entered", [False, True], ids=["open", "entered"])
def test_a_value_the_parish_added_and_typed_is_left_as_drawn(
    response_service, field, new, old, read, entered
):
    """Somebody types it before the mark or after it, and a refresh reads it. A
    Family that leaves the form as drawn makes no change, before and after."""
    case = case_of(response_service, field, old, new)
    case.leave()
    campaign = case.harness.campaign.pk
    added, _ = add(
        case.harness,
        case.staff,
        campaign,
        {
            "value_field": [field],
            "value_family": ["1"],
            "value_member": ["3"],
            f"value_{field}": [new],
            "value_in_place_of": [""],
        },
    )
    drawn = case.leave()
    assert (drawn["value"], drawn["added"], drawn["changed"]) == (new, True, True)
    if entered:
        mark = {f"add-{added.pk}": 1}
        worklist(case.harness, case.staff, campaign, "entered_by_hand", mark)
    case.refresh(read)
    drawn = case.leave()
    assert drawn["value"] == new and unmarked(drawn)
    case.leave()
    assert case.changes() == []
    other = case.answer("Male" if field == "gender" else old)
    assert case.changes() == [other] and other.execution == "pending"


# --- Rows of the releases before ----------------------------------------------


@pytest.mark.parametrize(
    ("read", "stage"),
    [
        ("F", Stage.CONFIRMED),
        ("U", Stage.ENTERED_INCORRECTLY),
        ("X", Stage.ENTERED_INCORRECTLY),
        ("M", Stage.ENTERED_BY_HAND),
    ],
)
def test_an_entry_never_checked_is_checked_by_the_next_refresh(
    response_service, monkeypatch, read, stage
):
    """Nothing new in ParishSoft is needed."""
    case, change = entered_gender(response_service)
    with before_0268(monkeypatch):
        case.refresh(read)
    assert checks(proposal=change) == []
    case.refresh(read)
    assert case.row(change)["stage"] == stage


def test_an_entry_an_earlier_release_called_wrong_is_confirmed(
    response_service, monkeypatch
):
    """Its check stays, and the next refresh adds a Confirmed one."""
    case, change = entered_gender(response_service)
    with before_0268(monkeypatch) as earlier:
        earlier.setattr(
            refresh_checks, "CHECKED", Q(entity_kind="member", field="gender")
        )
        case.refresh("F")
    assert case.row(change)["stage"] == Stage.ENTERED_INCORRECTLY
    case.refresh("F")
    assert checks(proposal=change) == ["entered_incorrectly", "confirmed"]
    assert case.row(change)["stage"] == Stage.CONFIRMED


@pytest.mark.parametrize("accepted", [False, True], ids=["to-review", "accepted"])
def test_a_false_conflict_ends_at_the_next_refresh(
    response_service, monkeypatch, accepted
):
    """The decision is in force again, and no later refresh touches the change."""
    case = case_of(response_service)
    change = case.answer("Female")
    if accepted:
        decide(case.harness, case.staff, [change], "accept")
    with before_0268(monkeypatch):
        case.refresh("F")
        assert case.row(change)["stage"] == Stage.CONFLICT
    case.refresh("F")
    stage = Stage.TO_ENTER_BY_HAND if accepted else Stage.TO_REVIEW
    assert case.row(change)["stage"] == stage
    version = fresh(change).version
    case.refresh("F")
    assert fresh(change).version == version


def test_a_needless_withdrawn_row_stays_harmless(response_service, monkeypatch):
    """An earlier release took an answer stored as F for a withdrawn Female. The row
    no longer says so, but that ParishSoft holds the value; refreshes and Submits go
    through, and Staff can ignore it."""
    case, change = entered_gender(response_service)
    with before_0268(monkeypatch):
        case.refresh("F")
        case.leave()
    first, needless = case.changes()
    assert first == change and needless.submitted_value == "F"
    case.refresh("F")
    row = case.row(needless)
    assert (row["stage"], row["stage_note"]) == (Stage.TO_REVIEW, HELD)
    case.leave()
    assert len(case.changes()) == 2
    decide(case.harness, case.staff, [fresh(needless)], "ignore")
    case.refresh("F")
    case.refresh("M")
    assert len(case.changes()) == 2


@pytest.mark.parametrize("read", ["F", None, "X"])
def test_a_refresh_goes_through_over_every_earlier_row(
    response_service, monkeypatch, read
):
    """Every state an earlier release can leave, one after the other on one Member,
    with a refresh in each. None fails, and none writes twice for one value."""
    case = case_of(response_service)
    with before_0268(monkeypatch):
        change = case.answer("Female")
        case.refresh("F")
    case.refresh(read)
    with before_0268(monkeypatch):
        if case.row(change)["stage"] == Stage.CONFLICT:
            decide(case.harness, case.staff, [fresh(change)], "accept")
        case.enter(change)
        case.refresh("F")
        case.leave()
    case.refresh(read)
    with before_0268(monkeypatch):
        case.answer("Male")
        case.refresh("M")
        case.leave()
    case.refresh(read)
    before = [(fresh(row).version, fresh(row).execution) for row in case.changes()]
    case.refresh(read)
    assert before == [
        (fresh(row).version, fresh(row).execution) for row in case.changes()
    ]
    assert case.rows()


# --- The migration ------------------------------------------------------------


def parts():
    """The file's record of the functions' rights, and its closing check."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    return record, re.search(r"^DO \$check\$.*?^\$check\$;", FROZEN, re.M | re.S)[0]


def test_the_file_installs_over_the_functions_before_it():
    """And its check passes, with their owners, grants and rights as they were."""
    rights = (
        "SELECT p.proname, p.proowner, p.proacl::text, p.proconfig::text,"
        " p.prosecdef, p.provolatile FROM pg_proc p"
        " WHERE p.proname = ANY(%s) ORDER BY 1"
    )
    with transaction.atomic(), connection.cursor() as cursor:
        for name in (KEY, READING):
            cursor.execute(definition_before("0268", name))
        cursor.execute(DERIVED_BEFORE_0308)
        cursor.execute(rights, [[KEY, READING]])
        before = cursor.fetchall()
        cursor.execute(f"SELECT {KEY}('gender','\"F\"')")
        assert cursor.fetchone() == ("F",) and len(before) == 2
        cursor.execute(FROZEN)
        cursor.execute(rights, [[KEY, READING]])
        assert cursor.fetchall() == before
        cursor.execute(f"SELECT {KEY}('gender','\"F\"')")
        assert cursor.fetchone() == ("Female",)
        transaction.set_rollback(True)


def test_the_file_changes_only_how_a_value_taken_back_is_compared():
    """The reading is 0249's with one name for another, seven times."""
    old = definition_before("0268", READING)
    new = definition_before("0269", READING)
    assert old.count("stewardship_response_comparison_v1(") == 7
    assert new == old.replace("stewardship_response_comparison_v1(", f"{KEY}(")


@pytest.mark.parametrize("stale", [KEY, READING, "guard", "every field", "definer"])
def test_the_migrations_check_refuses_a_stale_function(stale):
    """It passes on the guard before 0308, and fails over either function as it was,
    a guard that compares otherwise, a code read in another field and other rights."""
    record, check = parts()
    broken = {
        "guard": definition_before("0249", "stewardship_refresh_check_guard_v1"),
        "every field": definition_before("0269", KEY).replace(
            "input_field='gender' AND ", ""
        ),
        "definer": f"ALTER FUNCTION public.{KEY}(text,jsonb) SECURITY DEFINER",
    }
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(DERIVED_BEFORE_0308)
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(broken.get(stale) or definition_before("0268", stale))
        with (
            pytest.raises(DatabaseError, match="Migration 0268"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
