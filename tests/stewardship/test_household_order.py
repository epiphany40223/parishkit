"""The one order that lists a Family's Members (#3259).

``parishsoft.household_order`` is the rule and ``source.household`` places
the Family itself and the Members it added around it. The order is only for
showing: the Family form's projection and its digests never follow it.
"""

from dataclasses import replace
from datetime import date, datetime

from parishkit.parishsoft import (
    CHILD_MEMBER_TYPES,
    HEAD_MEMBER_TYPES,
    get_family_heads,
    household_order,
)
from parishkit.stewardship.responses.inputs import census_inputs
from parishkit.stewardship.responses.ministry import MinistryInputs, MinistryOption
from parishkit.stewardship.source.household import FAMILY_PLACE, entity_order

from .test_response_inputs import inputs  # noqa: F401


def person(duid, kind=None, born=None, **values):
    """One Member record, as far as the order reads it."""
    return {"memberDUID": duid, "memberType": kind, "birthdate": born} | values


def ordered(*people):
    """The DUIDs of ``people`` in household order, whatever order they came in."""
    found = [each["memberDUID"] for each in sorted(people, key=household_order)]
    back = sorted(reversed(people), key=household_order)
    assert [each["memberDUID"] for each in back] == found
    return found


def test_heads_then_other_adults_then_children_oldest_first():
    """A child whose record is older than the parents' is still last."""
    assert ordered(
        person(1, "Child", "2015-06-01"),
        person(2, "Daughter", "2009-06-01"),
        person(3, "Son"),
        person(4, "Young Adult", "2004-01-01"),
        person(5, "Wife"),
        person(6, "Adult", "1950-01-01"),
        person(7, "Husband"),
        person(8, "Head"),
    ) == [8, 7, 5, 4, 6, 2, 1, 3]


def test_equal_members_are_in_duid_order():
    """Two heads of one type, adults whatever their ages, twins, and children
    without a birth date, which follow the dated ones."""
    assert ordered(person(9, "Head"), person(3, "Head")) == [3, 9]
    assert ordered(
        person(12, "Adult", "1950-01-01"), person(7, "Other", "1990-01-01")
    ) == [7, 12]
    assert ordered(
        person(30, "Child", "2015-06-01"),
        person(20, "Son", "2015-06-01"),
        person(11, "Child"),
        person(10, "Child", ""),
    ) == [20, 30, 10, 11]


def test_a_family_without_heads_or_of_children_only():
    """No head: adults, then children. Children only: oldest first."""
    assert ordered(person(1, "Child", "2015-01-01"), person(2, "Adult")) == [2, 1]
    assert ordered(
        person(1, "Child", "2015-01-01"), person(2, "Child", "2011-01-01")
    ) == [2, 1]


def test_types_are_compared_exactly_as_the_head_rule_compares_them():
    """memberType is free text. A type the head rule does not count as a head
    is not listed as one either: it, a blank and a missing type are adults'."""
    odd = [person(1, "head"), person(2, "Wife "), person(3, "child"), person(4)]
    del odd[3]["memberType"]
    assert ordered(*odd, person(9, "Head"), person(5, "Child")) == [9, 1, 2, 3, 4, 5]
    for kind in (*HEAD_MEMBER_TYPES, *CHILD_MEMBER_TYPES, "head", "Wife ", None):
        head = bool(get_family_heads({"py members": [person(1, kind)]}))
        assert (household_order(person(1, kind))[0] == 0) is head


def test_a_type_or_birth_date_that_is_not_text_counts_as_missing():
    """Such a record sorts and never fails; a date, as the shared loader
    gives it, sorts as its text does."""
    assert ordered(
        person(1, ["Head"]), person(2, {"Wife": 1}), person(3, 7), person(9, "Wife")
    ) == [9, 1, 2, 3]
    assert ordered(
        person(1, "Child", 20010203),
        person(2, "Child", False),
        person(3, "Child", "2015-01-01"),
        person(4, "Child", date(2011, 1, 1)),
        person(5, "Child", datetime(2009, 1, 1)),
    ) == [5, 4, 3, 1, 2]


def test_the_family_comes_first_and_added_members_last():
    """Added Members keep the order of their local ids, the order added."""
    subjects = [
        ("proposed_member", "019c0000-0000-7000-8000-000000000002"),
        ("member", "4", "Child", "2015-01-01"),
        ("proposed_member", "019b0000-0000-7000-8000-000000000001"),
        ("member", 12, "Head", None),
        ("family", ""),
        # A Member ParishSoft no longer holds has no type: another adult.
        ("member", "7"),
    ]
    found = sorted(subjects, key=lambda subject: entity_order(*subject))
    assert [str(subject[1])[:4] for subject in found] == [
        "",
        "12",
        "7",
        "4",
        "019b",
        "019c",
    ]
    assert entity_order("family", "") == entity_order("cannot_give", "") == FAMILY_PLACE


def test_the_form_shows_household_order_but_its_projection_keeps_duid_order(
    inputs,  # noqa: F811
):
    """The order shown is no dependency: no digest, stored answer or SQL
    check sees it, so it needs no new projection version."""
    adult = inputs["members"][0]
    inputs["members"] = [
        adult | person(12, "Head", firstName="Hal"),
        adult | person(10, "Child", "2015-01-01", firstName="Cy"),
        adult | person(11, "Wife", firstName="Wanda"),
        adult | person(9, "Head", active=False),
    ]
    inputs["contacts"] = {}
    built = census_inputs(**inputs)
    assert built.shown_duids == (12, 11, 10)
    assert built.member_duids == (10, 11, 12)
    identities = [field.identity for field in built.fields if field.entity == "member"]
    assert identities == sorted(identities)
    shuffled = replace(built, shown_duids=(10, 11, 12))
    assert shuffled.projection_digest == built.projection_digest


def test_a_ministry_only_form_still_orders_children_by_age(inputs):  # noqa: F811
    """Without census the form reads no birth date, so it sends none, but
    the order still uses the record's."""
    adult = inputs["members"][0]
    inputs["members"] = [
        adult | person(10, "Child", "2015-01-01"),
        adult | person(11, "Child", "2011-01-01"),
        adult | person(12, "Child"),
    ]
    inputs["contacts"] = {}
    inputs["configuration"] |= {"modules": ["ministry"], "ministry_duids": [4]}
    inputs["ministries"] = MinistryInputs(
        (MinistryOption(4, "Choir"),), ((10, ()), (11, ()), (12, ()))
    )
    built = census_inputs(**inputs)
    assert built.shown_duids == (11, 10, 12)
    assert not any(field.field == "birth_date" for field in built.fields)
