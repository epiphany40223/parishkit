"""Closed Ministry choices use campaign selection and Family-scoped source evidence."""

from copy import deepcopy
from uuid import uuid4

import pytest

from parishkit.stewardship.responses.effective import HouseholdComposition
from parishkit.stewardship.responses.ministry import (
    InvalidMinistryAnswers,
    InvalidMinistrySource,
    ministry_inputs,
    other_household,
    validate_ministry_answers,
)


def inputs(**overrides):
    """One current Ministry, one join option and one unselected catalog row."""
    values = {
        "catalog": [
            {"id": 4, "name": "Choir", "catalog_present": True, "active": False},
            {"id": 9, "name": "Food pantry", "catalog_present": True},
            {"id": 10, "name": "Hidden", "catalog_present": True},
        ],
        "roster": [
            {"member_key": "3", "ministry_key": "4", "current": True},
            {"member_key": "3", "ministry_key": "10", "current": True},
        ],
        "member_duids": (3,),
        # 10 is in the catalog but not selected; 20 is selected but absent.
        "selected_duids": [4, 9, 20],
        # Every role counts, as for a campaign that never chose (#3369).
        "inactive_roles": frozenset(),
    }
    return ministry_inputs(**(values | overrides))


def answer():
    """A complete untouched existing-Member Ministry answer."""
    return {"members": {"3": {"join": [], "leave": []}}, "proposed_members": {}}


def validate(value, projection=None, *, terminal=(), proposed=()):
    """Exercise the pure owner with already validated census identity sets."""
    return validate_ministry_answers(
        value,
        inputs() if projection is None else projection,
        terminal_members=frozenset(terminal),
        proposed_members=frozenset(proposed),
    )


def test_a_member_is_in_a_ministry_by_a_role_that_counts():
    """One current membership whose role counts is enough; else they're not in it."""

    def current(*roles, inactive):
        """Member 3's Ministries with these Choir roles."""
        roster = [
            {
                "member_key": "3",
                "ministry_key": "4",
                "current": True,
                "ministryRoleName": role,
            }
            for role in roles
        ]
        projection = inputs(roster=roster, inactive_roles=frozenset(inactive))
        return projection.memberships

    assert current("Inactive", inactive=()) == ((3, (4,)),)
    assert current("Inactive", inactive={"inactive"}) == ((3, ()),)
    assert current("Inactive", "Member", inactive={"inactive"}) == ((3, (4,)),)
    assert current(None, " ", inactive={None}) == ((3, ()),)


def test_visibility_intersects_catalog_and_campaign_selection():
    """Upstream activity flags are ignored; only catalog and selection count.

    There is no local inactive override any more (#1267), so a catalog
    Ministry the campaign selects is offered even if ParishSoft calls it
    inactive."""
    projection = inputs()
    assert [(option.duid, option.name) for option in projection.options] == [
        (4, "Choir"),
        (9, "Food pantry"),
    ]
    assert projection.memberships == ((3, (4,)),)
    assert inputs(selected_duids=[9]).memberships == ((3, ()),)
    assert inputs(selected_duids=[]).options == ()


def test_roles_reduce_to_current_membership_and_labels_have_stable_order():
    """Multiple roles and equal casefolded names have deterministic results."""
    projection = inputs(
        catalog=[
            {"id": 4, "name": "choir", "catalog_present": True},
            {"id": 9, "name": " Choir ", "catalog_present": True},
        ],
        roster=[
            {"member_key": "3", "ministry_key": "4", "current": True},
            {"member_key": "3", "ministry_key": "4", "current": True},
            {"member_key": "3", "ministry_key": "9", "current": False},
        ],
    )
    assert [option.duid for option in projection.options] == [4, 9]
    assert projection.memberships == ((3, (4,)),)
    assert projection.comparison() == (((4, "choir"), (9, "Choir")), ((3, (4,)),))


def test_hidden_unrepresentable_labels_do_not_invalidate_visible_projection():
    """Irrelevant hidden content cannot block or leak through the visible form."""
    projection = inputs(
        catalog=[
            {"id": 4, "name": "Choir", "catalog_present": True},
            {"id": 10, "name": {"private": "not displayed"}, "catalog_present": True},
        ]
    )
    assert [option.duid for option in projection.options] == [4]


@pytest.mark.parametrize(
    "override",
    [
        {"catalog": None},
        {"catalog": [{"id": True, "name": "Choir", "catalog_present": True}]},
        {"catalog": [{"id": 4, "name": "Choir", "catalog_present": False}]},
        {"member_duids": (True,)},
        {"member_duids": (3, 3)},
        {"selected_duids": [4, 4]},
        {"selected_duids": [True]},
        {"roster": [{"member_key": "03", "ministry_key": "4", "current": True}]},
        {"roster": [{"member_key": "8", "ministry_key": "4", "current": True}]},
        {"roster": [{"member_key": "3", "ministry_key": "4", "current": 1}]},
        {"roster": [{"member_key": "3", "ministry_key": "0", "current": True}]},
        {"roster": [{"member_key": "3", "ministry_key": "４", "current": True}]},
    ],
)
def test_malformed_or_foreign_source_is_rejected_without_values(override):
    """Source failures carry neither raw values nor foreign identifiers."""
    with pytest.raises(InvalidMinistrySource) as error:
        inputs(**override)
    assert str(error.value) == "The Ministry form inputs are unavailable."


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("", "Ministry 4"),
        (None, "Ministry 4"),
        ("x" * 513, "x" * 511 + "\u2026"),
        ("bad\x00label", "badlabel"),
        ("two\nlines", "two lines"),
    ],
)
def test_unusable_visible_name_is_repaired_not_an_outage(name, shown):
    """One odd catalog name still offers that Ministry under a safe label (#341)."""
    catalog = [{"id": 4, "name": name, "catalog_present": True}]
    projection = inputs(catalog=catalog, roster=[])
    assert [(option.duid, option.name) for option in projection.options] == [(4, shown)]


def test_complete_choices_allow_join_and_leave_without_roster_mutation():
    """Validation returns normalized intent without changing source or input."""
    value = answer()
    value["members"]["3"] = {"join": [9], "leave": [4]}
    before = deepcopy(value)
    assert validate(value) == before
    assert value == before and inputs().memberships == ((3, (4,)),)


@pytest.mark.parametrize(
    "choice", [[4], [10], [20], [9, 9], [True], ["9"], [[9]], None, {}]
)
def test_join_rejects_current_hidden_duplicate_and_malformed_choices(choice):
    """Only exact offered nonmember Ministry identities can request a join."""
    value = answer()
    value["members"]["3"]["join"] = choice
    with pytest.raises(InvalidMinistryAnswers) as error:
        validate(value)
    assert set(error.value.fields) == {"ministries.members.3.join"}


def test_leave_requires_current_participation():
    """A forged leave cannot target a Ministry outside the current roster."""
    value = answer()
    value["members"]["3"]["leave"] = [9]
    with pytest.raises(InvalidMinistryAnswers) as error:
        validate(value)
    assert set(error.value.fields) == {"ministries.members.3.leave"}


def test_proposed_members_can_only_join_and_terminal_members_have_no_controls():
    """Local identities never claim roster history; terminal controls are absent."""
    identifier = str(uuid4())
    value = {"members": {}, "proposed_members": {identifier: {"join": [9, 4]}}}
    normalized = validate(value, terminal=["3"], proposed=[identifier])
    assert normalized["proposed_members"][identifier]["join"] == [4, 9]
    with pytest.raises(InvalidMinistryAnswers):
        validate(answer(), terminal=["3"])
    value["proposed_members"][identifier]["leave"] = []
    with pytest.raises(InvalidMinistryAnswers):
        validate(value, terminal=["3"], proposed=[identifier])


@pytest.mark.parametrize(
    "mutation", ["foreign_member", "missing_member", "foreign_uuid", "extra_field"]
)
def test_complete_identity_shape_is_closed_and_errors_do_not_echo_forged_keys(mutation):
    """Reject unknown or omitted identities without reflecting attacker text."""
    value = answer()
    if mutation == "foreign_member":
        value["members"]["private-forged-identity"] = {"join": [], "leave": []}
    elif mutation == "missing_member":
        value["members"].clear()
    elif mutation == "foreign_uuid":
        value["proposed_members"]["private-forged-identity"] = {"join": []}
    else:
        value["members"]["3"]["private-forged-identity"] = True
    with pytest.raises(InvalidMinistryAnswers) as error:
        validate(value)
    assert "private-forged-identity" not in str(error.value.fields)


@pytest.mark.parametrize(
    ("sent", "gone", "other"),
    [
        (["3", "5"], [], False),
        (["3"], ["5"], False),
        (["3", "5"], ["5"], True),  # the mark was undone while the form was open
        (["3"], [], True),  # the report was marked Entered meanwhile
        # No report explains these, so they are refused as ever.
        (["5"], [], False),
        ([], ["5"], False),
        (["3", "5", "6"], [], False),
    ],
)
def test_a_form_drawn_with_another_household_is_told_apart(sent, gone, other):
    """By the Members it sends choices for; only Member 5 was ever reported (#3336)."""
    payload = {"ministries": answer() | {"members": dict.fromkeys(sent, {})}}
    household = HouseholdComposition(2, frozenset(gone), frozenset({"5"}))
    assert other_household(payload, inputs(member_duids=(3, 5)), household) is other


@pytest.mark.parametrize(
    "payload", [None, [], {}, {"ministries": []}, {"ministries": {"members": ["3"]}}]
)
def test_malformed_choices_are_left_to_validation(payload):
    """They are refused as ever, and never answered with a fresh form."""
    household = HouseholdComposition(0, frozenset({"3"}), frozenset({"3"}))
    assert other_household(payload, inputs(), household) is False
    assert other_household(payload, None, household) is False


def test_disabled_ministry_module_rejects_all_answers_except_empty_object():
    """An unenabled module has no writable request surface."""
    assert (
        validate_ministry_answers(
            {}, None, terminal_members=frozenset(), proposed_members=frozenset()
        )
        == {}
    )
    for value in (answer(), [], None):
        with pytest.raises(InvalidMinistryAnswers):
            validate_ministry_answers(
                value, None, terminal_members=frozenset(), proposed_members=frozenset()
            )
