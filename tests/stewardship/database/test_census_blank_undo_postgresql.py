"""Undoing the Edit of a removed value drops the Reviewer's value (#4376).

Edit takes no blank and no Unknown, so nothing else could clear the value there
and Accept would take it again. Every step runs through the services on the
restricted web login, under the review guard and its deferred effect check.
"""

from uuid import uuid4

import pytest

from parishkit.stewardship.accounts.policy import Principal
from parishkit.stewardship.audit.models import AuditEvent
from parishkit.stewardship.pipeline import Stage

from .census_decisions import decide, fresh
from .test_census_conflict_postgresql import conflicted
from .test_census_taken_back_postgresql import THIRD, begin
from .test_hub_census_postgresql import hub
from .test_removed_value_refresh_postgresql import BIRTH, SOURCES, MemberCase
from .test_timeline_reviews_postgresql import reviews

pytestmark = pytest.mark.django_db(transaction=True)

EDITS = {
    "prefix": "Dr.",
    "email": "other@example.org",
    "mobile_phone": "(502) 555-0104",
    "birth_date": "1961-01-01",
}


def removed(harness, field, *, live=True):
    """The Family removes ``field``'s value (a birth date is Unknown): the case
    and its change To review."""
    unknown = field == "birth_date"
    _, old, third = BIRTH if unknown else SOURCES[field]
    case = MemberCase(harness, field, old, "", third)
    begin(harness, case, live=live)
    return case, case.answer("unknown" if unknown else "")


def act(case, change, action, **options):
    """Staff's ``action`` on the change as it is now; the change after it."""
    decide(case.harness, case.staff, [fresh(change)], action, **options)
    return fresh(change)


def kept(change):
    """The change's decision and whether it holds a Reviewer's value."""
    return change.decision, change.admin_value_set


@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
@pytest.mark.parametrize("field", EDITS)
def test_an_undone_edit_of_a_removed_value_accepts_the_removal(
    response_service, field, live
):
    """The undo takes the value off the row, which keeps the undo's note, and
    Accept then accepts the removal. The Edit's own row keeps the value, and
    each row has its audit event."""
    case, change = removed(response_service, field, live=live)
    change = act(case, change, "edit", value=EDITS[field])
    assert kept(change) == ("approved", True)
    value = change.admin_value
    key = uuid4()
    undone = act(case, change, "back_to_review", note="Slip", key=key)
    assert kept(undone) == ("unreviewed", False) and undone.admin_value is None
    assert undone.version == change.version + 2
    row = case.row(change)
    assert (row["stage"], row["edited"], row["note"]) == (Stage.TO_REVIEW, "", "Slip")
    # The same post again finds its first row and changes nothing.
    decide(case.harness, case.staff, [change], "back_to_review", note="Slip", key=key)
    assert fresh(change).version == undone.version
    stored = list(change.reviews.order_by("expected_version"))
    assert [(r.decision, r.admin_value) for r in stored] == [
        ("approved", value),
        ("unreviewed", value),
        ("unreviewed", None),
    ]
    assert (
        AuditEvent.objects.filter(
            event_type="census_change_updated", subject_id__in=[r.pk for r in stored]
        ).count()
        == 3
    )
    accepted = act(case, change, "accept")
    assert kept(accepted) == ("approved", False)
    assert case.row(change)["edited"] == ""


def test_the_timeline_and_the_hub_after_the_undo(response_service):
    """The Family hub shows no Reviewer's value, and the Timeline names the one
    removed to a reader of Census changes alone."""
    case, change = removed(response_service, "mobile_phone")
    family = change.submission.family_id
    act(case, change, "edit", value=EDITS["mobile_phone"])
    act(case, change, "back_to_review", note="Slip")
    census, _ = hub(case.harness, family)
    (row,) = [row for member in census.members for row in member.changed]
    assert (row.label, row.answer, row.reviewer) == ("Mobile phone", "", "")
    staff = Principal(case.staff, frozenset({"staff"}), frozenset())
    lines, _ = reviews(case.harness.campaign.pk, family, staff)
    assert [what for what, _ in lines] == [
        "Accepted (edited)",
        "Back to review",
        "Edit cleared",
    ]
    assert lines[1][1].endswith("; note: Slip")
    assert "; Reviewer's value removed: " in lines[2][1]
    assert "555-0104" in lines[2][1] and "Slip" not in lines[2][1]
    lines, _ = reviews(case.harness.campaign.pk, family)
    assert not any("555-0104" in detail for _, detail in lines)


def test_a_bulk_undo_drops_only_a_blank_answers_value(response_service):
    """In one bulk Back to review, a removed value's Edit is dropped and another
    change's is kept, as every other undo keeps it."""
    case, change = removed(response_service, "mobile_phone")
    case.field = "nickname"
    named = case.answer("Bobby")
    act(case, change, "edit", value=EDITS["mobile_phone"])
    act(case, named, "edit", value="Robert")
    both = [fresh(change), fresh(named)]
    key = uuid4()
    for _ in range(2):
        decide(case.harness, case.staff, both, "back_to_review", key=key)
        assert kept(fresh(change)) == ("unreviewed", False)
        assert kept(fresh(named)) == ("unreviewed", True)
    assert (change.reviews.count(), named.reviews.count()) == (3, 2)


def test_an_undone_edit_over_a_conflict_is_a_conflict_again(response_service):
    """An Edit accepted over a Conflict: its undo restores the Conflict, without
    the value, and Accept then accepts the removal."""
    case, change = removed(response_service, "prefix")
    change = conflicted(change, "Rev.")
    act(case, change, "edit", value=EDITS["prefix"])
    undone = act(case, change, "back_to_review")
    assert (undone.execution, *kept(undone)) == ("conflict", "unreviewed", False)
    accepted = act(case, change, "accept")
    assert (accepted.execution, *kept(accepted)) == ("pending", "approved", False)


def test_a_removed_address_is_accepted_after_an_undone_edit(response_service):
    """The Family's own row, whose value is an address of its parts."""
    case = begin(response_service, "address removed")
    change = case.answer(None)
    assert change.submitted_value is None
    assert kept(act(case, change, "edit", value=THIRD)) == ("approved", True)
    assert kept(act(case, change, "back_to_review")) == ("unreviewed", False)
    assert kept(act(case, change, "accept")) == ("approved", False)


def test_a_value_the_family_left_as_shown_is_dropped_too(response_service):
    """The Family saw the Reviewer's value on its form and left it: that is no
    answer of its own, so the removal is still what it asked for."""
    case, change = removed(response_service, "prefix")
    act(case, change, "edit", value=EDITS["prefix"])
    assert case.leave()["value"] == EDITS["prefix"]
    assert [row.pk for row in case.changes()] == [change.pk]
    assert kept(act(case, change, "back_to_review")) == ("unreviewed", False)
    assert kept(act(case, change, "accept")) == ("approved", False)


def test_an_undone_ignore_keeps_the_value(response_service):
    """Only an undone Edit drops the value. Where an undone Ignore left it,
    Accept, its undo and Accept again reach the Family's answer, as the row says."""
    case, change = removed(response_service, "prefix")
    act(case, change, "edit", value=EDITS["prefix"])
    act(case, change, "ignore")
    assert kept(act(case, change, "back_to_review")) == ("unreviewed", True)
    assert kept(act(case, change, "accept")) == ("approved", True)
    assert kept(act(case, change, "back_to_review")) == ("unreviewed", False)
    assert kept(act(case, change, "accept")) == ("approved", False)
