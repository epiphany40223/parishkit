"""A value Staff removed in ParishSoft is confirmed, not called wrong (#3293).

A Family clears a field, Staff clear it in ParishSoft and mark the change
Entered by hand. The change asks for an empty text and the refresh reads no
value (null), or an empty text: both are the removed value. Every step is a
real one (``test_census_taken_back_postgresql.Case``): submits and decisions
on the web login, refreshes on the worker login, whose checks the guard reads
for itself. A gender, which gets no check (#3717), is tested here too.
"""

import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction
from django.db.models import Q

from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.responses import refresh_checks
from parishkit.stewardship.responses.comparison import (
    canonical_value,
    phone_record,
    value_key,
)
from parishkit.stewardship.responses.models import Submission

from .census_decisions import decide, fresh
from .earlier_guards import definition_before
from .response_builders import ministry_source
from .source_builders import prepare
from .test_census_taken_back_postgresql import CASES, HELD, Case, begin, noted
from .test_refresh_checks_postgresql import (
    checks,
    started,  # noqa: F401 (a fixture)
)

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0249_census_check_and_undo.sql"
).read_text(encoding="utf-8")
GUARD = "stewardship_refresh_check_guard_v1"
# Every Member field a Family can clear, by its ParishSoft name, with the value
# ParishSoft has and another one. The required fields (first and last name,
# birth date, gender) cannot be cleared.
SOURCES = {
    "prefix": ("salutation", "Mr.", "Dr."),
    "middle_name": ("middleName", "Ann", "Anne"),
    "suffix": ("suffix", "Jr.", "Sr."),
    "nickname": ("nickName", "Bob", "Rob"),
    "maiden_name": ("maidenName", "Smith", "Smythe"),
    "email": ("emailAddress", "old@example.org", "other@example.org"),
    "home_phone": ("homePhone", "502-555-0101", "502-555-0102"),
    "mobile_phone": ("mobilePhone", "502-555-0103", "502-555-0104"),
    "work_phone": ("workPhone", "502-555-0105", "502-555-0106"),
    "marital_status": ("maritalStatus", "Married", "Widowed"),
    "language": ("language", "English", "Spanish"),
}
# The same for a birth date, whose removed value is "unknown", stored as null.
BIRTH = ("birthdate", date(1960, 1, 1), date(1961, 1, 1))
# A gender, which ParishSoft gives as a code.
GENDER = ("sex", "M", "U")


@dataclass
class MemberCase(Case):
    """``Case`` for any of Member 3's fields in ``SOURCES``."""

    member = True

    def read(self, value):
        """Start a full refresh that has read ``value``."""
        data = ministry_source()
        source = (SOURCES | {"birth_date": BIRTH, "gender": GENDER})[self.field][0]
        data.members[3][source] = value
        return prepare(data)


def cleared(harness, field, *, live=True):
    """The Family clears ``field`` and Staff mark it; the case and its change."""
    case = MemberCase(harness, field, SOURCES[field][1], "", SOURCES[field][2])
    begin(harness, case, live=live)
    change = case.answer("")
    assert change.submitted_value == ""
    case.enter(change)
    return case, change


@pytest.mark.parametrize("read", [None, ""], ids=["null", "blank"])
@pytest.mark.parametrize("field", SOURCES)
def test_a_removed_value_is_confirmed(response_service, field, read):
    """ParishSoft gives no value, as null or as a blank: the entry was right."""
    case, change = cleared(response_service, field)
    case.refresh(read)
    assert checks(proposal=change) == ["confirmed"]
    assert case.row(change)["stage"] == Stage.CONFIRMED


@pytest.mark.parametrize("field", SOURCES)
def test_a_value_not_removed_is_not_confirmed(response_service, field):
    """The old value means that nobody typed it, another one that somebody typed
    it wrongly, and Staff are told so. Correcting it confirms the change."""
    case, change = cleared(response_service, field)
    case.refresh(case.old)
    assert checks(proposal=change) == []
    assert case.row(change)["stage"] == Stage.ENTERED_BY_HAND
    case.refresh(case.third)
    assert checks(proposal=change) == ["entered_incorrectly"]
    assert case.row(change)["stage"] == Stage.ENTERED_INCORRECTLY
    case.refresh(None)
    assert checks(proposal=change) == ["entered_incorrectly", "confirmed"]


def entered_gender(harness):
    """Staff mark the Family's Female, where ParishSoft had M; case and change."""
    case = MemberCase(harness, "gender", GENDER[1], "Female", GENDER[2])
    begin(harness, case)
    change = case.answer("Female")
    case.enter(change)
    return case, change


def stored(change):
    """Member 3's gender in the newest response of ``change``'s Family."""
    responses = Submission.objects.filter(family=change.submission.family)
    return responses.latest("family_version").answers["members"]["3"]["gender"]


@pytest.mark.usefixtures("started")
@pytest.mark.parametrize("read", ["F", "M"], ids=["typed", "not typed"])
def test_an_entered_gender_is_never_checked(response_service, read):
    """The guard compares ParishSoft's code with our word, so it would call a
    right entry wrong (#3717). The refresh goes through with no check, and the
    change stays at Entered by hand, never Not seen."""
    case, change = entered_gender(response_service)
    for _ in range(3):
        case.refresh(read)
    assert checks(proposal=change) == []
    row = case.row(change)
    assert row["stage"] == Stage.ENTERED_BY_HAND and not row["not_seen"]
    # The value stored at the mark is not ParishSoft's now.
    assert not row["parishsoft_read"] and row["parishsoft_now"] == ""


@pytest.mark.usefixtures("started")
def test_a_family_that_leaves_an_entered_gender_takes_nothing_back(response_service):
    """Its answer is ParishSoft's F and the change says Female: one gender, so a
    second Submit makes no change (#3717). A new mind is an ordinary change, and
    the old value again, once that one is entered and read, is another."""
    case, change = entered_gender(response_service)
    case.refresh("F")
    drawn = case.leave()
    assert drawn["value"] == "Female" and stored(change) == "F"
    # ParishSoft holds the answer, so nothing awaits the parish.
    assert not (drawn["changed"] or drawn["conflict"])
    assert case.changes() == [change]
    row = case.row(change)
    assert row["stage"] == Stage.ENTERED_BY_HAND and row["stage_note"] == ""
    male = case.answer("Male")
    assert (male.submitted_value, male.execution) == ("Male", "pending")
    case.enter(male)
    case.refresh("M")
    case.leave()
    assert case.changes() == [change, male]
    assert case.answer("Female").submitted_value == "Female"
    assert len(case.changes()) == 3


@pytest.mark.usefixtures("started")
@pytest.mark.parametrize("undone", [False, True], ids=["entered", "undone"])
def test_an_entered_gender_set_back_is_taken_back(response_service, undone):
    """Set back to ParishSoft's M before a refresh reads the entered Female, it
    still reaches Staff, also when they undid the mark (#3717)."""
    case, change = entered_gender(response_service)
    if undone:
        decide(
            case.harness, case.staff, [fresh(change)], "back_to_review", note="Wrong"
        )
    back = case.answer("Male")
    assert back.pk != change.pk and back.submitted_value == "M"
    assert noted(case.row(back), case)


@pytest.mark.usefixtures("started")
def test_a_mistyped_gender_the_family_then_agrees_with_is_taken_back(response_service):
    """A refresh reads U for the entered Female, and the Family says Unspecified:
    another gender, so it reaches Staff (#3717). Only a refresh that started after
    the answer says that ParishSoft already holds it."""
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


@pytest.mark.usefixtures("started")
def test_an_undone_gender_that_parishsoft_holds_is_withdrawn(response_service):
    """Staff undid the mark, but a refresh reads F. The form left as drawn says F
    too, so the open change is withdrawn and no other replaces it (#3717)."""
    case, change = entered_gender(response_service)
    decide(case.harness, case.staff, [fresh(change)], "back_to_review", note="Wrong")
    case.refresh("F")
    drawn = case.leave()
    assert drawn["value"] == "Female" and stored(change) == "F"
    assert not (drawn["changed"] or drawn["conflict"])
    assert case.changes() == [change]
    assert fresh(change).execution == "cancelled"
    assert fresh(change).superseded_by_id is None


@pytest.mark.usefixtures("started")
def test_a_gender_an_earlier_release_called_wrong_is_marked_again(
    response_service, monkeypatch
):
    """Its check stays, so the row does too, until Staff mark it Entered by hand
    again: no later refresh calls it wrong (#3717)."""
    case, change = entered_gender(response_service)
    with monkeypatch.context() as earlier:
        earlier.setattr(
            refresh_checks, "CHECKED", Q(entity_kind="member", field="gender")
        )
        case.refresh("F")
    case.refresh("F")
    assert checks(proposal=change) == ["entered_incorrectly"]
    assert case.row(change)["stage"] == Stage.ENTERED_INCORRECTLY
    decide(case.harness, case.staff, [fresh(change)], "entered_by_hand")
    case.refresh("F")
    assert checks(proposal=change) == ["entered_incorrectly"]
    assert case.row(change)["stage"] == Stage.ENTERED_BY_HAND


@pytest.mark.usefixtures("started")
@pytest.mark.parametrize(
    ("field", "answer", "read"),
    [
        ("nickname", "Bobby", "Bobby"),
        ("birth_date", "1962-03-04", date(1962, 3, 4)),
        ("language", "French", "French"),
        ("email", "new@example.org", "new@example.org"),
        ("mobile_phone", "502-555-0109", "502-555-0109"),
    ],
)
def test_an_automatic_change_entered_by_hand_is_checked(
    response_service, field, answer, read
):
    """While the site's ParishSoft update is off, Staff accept and mark an
    Automatic change (#3713), and the refresh reads it as any other: Not seen
    while the old value stands, Entered incorrectly, then Confirmed."""
    _, old, third = (SOURCES | {"birth_date": BIRTH})[field]
    case = MemberCase(response_service, field, old, answer, third)
    begin(response_service, case)
    change = case.answer(answer)
    assert change.handling == "api"
    decide(case.harness, case.staff, [change], "accept")
    assert case.row(change)["stage"] == Stage.TO_ENTER_BY_HAND
    case.enter(change)
    case.refresh(old)
    case.refresh(old)
    row = case.row(change)
    assert row["stage"] == Stage.ENTERED_BY_HAND and row["not_seen"]
    case.refresh(third)
    assert case.row(change)["stage"] == Stage.ENTERED_INCORRECTLY
    case.refresh(read)
    assert case.row(change)["stage"] == Stage.CONFIRMED
    assert checks(proposal=change) == [
        "unchanged",
        "unchanged",
        "entered_incorrectly",
        "confirmed",
    ]


def test_a_testing_answer_is_confirmed(response_service):
    """The current Testing rehearsal's answers are checked in the same way."""
    case, change = cleared(response_service, "prefix", live=False)
    case.refresh(None)
    assert checks(proposal=change) == ["confirmed"]


def test_a_birth_date_and_a_home_address_removed_are_confirmed(response_service):
    """Both store a removed value as null, and already were."""
    case = MemberCase(response_service, "birth_date", BIRTH[1], "unknown", BIRTH[2])
    begin(response_service, case)
    change = case.answer("unknown")
    case.enter(change)
    case.refresh(None)
    assert (change.submitted_value, checks(proposal=change)) == (None, ["confirmed"])
    home = Case(case.harness, *CASES["address removed"], staff=case.staff)
    home.refresh(home.old)
    change = home.answer(None)
    home.enter(change)
    home.refresh(None)
    assert checks(proposal=change) == ["confirmed"]


@pytest.mark.parametrize("nothing", [(None, ""), ("", None)], ids=["null", "blank"])
def test_a_value_given_where_there_was_none_is_not_called_wrong(
    response_service, nothing
):
    """ParishSoft had no value at the mark and has none still, stored the other
    way: nobody typed it yet, and nobody typed it wrongly."""
    case = MemberCase(response_service, "prefix", nothing[0], "Dr.", "Rev.")
    begin(response_service, case)
    change = case.answer("Dr.")
    case.enter(change)
    case.refresh(nothing[1])
    assert checks(proposal=change) == []
    assert case.row(change)["stage"] == Stage.ENTERED_BY_HAND


def test_a_change_already_called_wrong_is_confirmed_by_the_next_refresh(
    response_service, monkeypatch
):
    """The state before migration 0249: the check says Entered incorrectly.
    Nothing is rewritten; the next refresh, with nothing new in ParishSoft,
    adds a Confirmed one."""
    case, change = cleared(response_service, "prefix")
    new = re.search(
        rf"^CREATE OR REPLACE FUNCTION public\.{GUARD}\(.*?^END \$\$;",
        FROZEN,
        re.M | re.S,
    )[0]
    with connection.cursor() as cursor:
        cursor.execute(definition_before("0249", GUARD))
    try:
        with monkeypatch.context() as before:
            before.setattr(refresh_checks, "value_key", canonical_value)
            case.refresh(None)
    finally:
        with connection.cursor() as cursor:
            cursor.execute(new)
    assert case.row(change)["stage"] == Stage.ENTERED_INCORRECTLY
    case.refresh(None)
    assert checks(proposal=change) == ["entered_incorrectly", "confirmed"]
    assert case.row(change)["stage"] == Stage.CONFIRMED


def test_the_two_readings_of_a_value_agree(db):
    """``value_key`` and its SQL twin call the same pairs of values one."""
    texts = [None, "", "  ", "Dr.", " dr. ", "DR."]
    phones = [None, "", *map(phone_record, (" ", "502-555-0101", "+1 5025550101"))]
    for name, definition in refresh_checks.DEFINITIONS.items():
        kind = definition.kind.value
        values = {
            "phone": phones,
            "date": [None, "2000-01-02", "2000-01-03"],
            "boolean": [None, True, False],
        }.get(kind, texts)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT stewardship_refresh_value_key_v1(%s, given::jsonb)"
                " FROM unnest(%s::text[]) WITH ORDINALITY g(given, place)"
                " ORDER BY place",
                [name, [json.dumps(value) for value in values]],
            )
            stored = [key for (key,) in cursor.fetchall()]
        keys = [value_key(definition.kind, value) for value in values]
        for left in range(len(values)):
            for right in range(len(values)):
                pair = (name, values[left], values[right])
                assert (stored[left] == stored[right]) == (keys[left] == keys[right]), (
                    pair
                )


@pytest.mark.parametrize("stale", ["guard", "key", "definer"])
def test_the_migrations_check_refuses_a_stale_refresh_check(stale):
    """0249's DO block passes on the installed schema, and fails over the earlier
    guard, a key that reads a blank as a value, or a guard with other rights."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?^\$check\$;", FROZEN, re.M | re.S)[0]
    broken = {
        "guard": definition_before("0249", GUARD),
        "key": "CREATE OR REPLACE FUNCTION public.stewardship_refresh_value_key_v1("
        "input_field text, input_value jsonb) RETURNS text LANGUAGE sql IMMUTABLE"
        " SET search_path TO pg_catalog, public, pg_temp AS $$"
        " SELECT public.stewardship_response_comparison_v1(input_field,input_value) $$",
        "definer": f"ALTER FUNCTION public.{GUARD}() SECURITY DEFINER",
    }
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(broken[stale])
        with (
            pytest.raises(DatabaseError, match="Migration 0249"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
