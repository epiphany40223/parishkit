"""A value cleared in ParishSoft before its change is marked is no Conflict (#3327).

A Family clears a field, Staff clear it in ParishSoft, and a refresh reads it
before anyone marks the change. The change asks for an empty text and ParishSoft
gives null or a blank: one value to the refresh, to the Family's form and to the
database (review pipeline spec, "Refresh checks"). Every step is a real one:
submits and decisions on the web login, refreshes on the worker login.
"""

import re
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.responses import merge, reconciliation
from parishkit.stewardship.responses.comparison import canonical_value

from .census_decisions import decide, fresh
from .earlier_guards import DERIVED_BEFORE_0308, definition_before
from .test_census_taken_back_postgresql import HELD, begin
from .test_published_refresh_postgresql import published
from .test_refresh_checks_postgresql import checks
from .test_removed_value_refresh_postgresql import SOURCES, MemberCase
from .test_reviewed_form_postgresql import again, drawn_before_the_release

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0252_removed_value_conflict.sql"
).read_text(encoding="utf-8")
EFFECTS = "stewardship_submission_effects_v1"
GUARD = "stewardship_response_derived_guard_v1"
EACH = pytest.mark.parametrize("field", SOURCES)
READ = pytest.mark.parametrize("read", [None, ""], ids=["null", "blank"])


def cleared(harness, field, *, live=True):
    """The Family clears ``field``; the case and its change To review."""
    case = MemberCase(harness, field, SOURCES[field][1], "", SOURCES[field][2])
    begin(harness, case, live=live)
    change = case.answer("")
    assert (change.submitted_value, change.execution) == ("", "pending")
    return case, change


def step(case, change, action, **options):
    """One decision of Staff's on ``change``."""
    decide(case.harness, case.staff, [fresh(change)], action, **options)


def left(case):
    """The Family signs in and submits its form as drawn. The field's value on
    it, and whether it is marked as changed or as awaiting review."""
    form, _ = again(case.harness)
    member = next(row for row in form["members"] if row["id"] == "3")
    drawn = next(row for row in member["fields"] if row["name"] == case.field)
    return drawn["value"], drawn["changed"], drawn["conflict"]


def kept(case, change):
    """The blank field is not marked, and leaving the form changes nothing."""
    before = fresh(change)
    assert left(case) == ("", False, False)
    after = fresh(change)
    assert (after.version, after.decision, after.execution) == (
        before.version,
        before.decision,
        before.execution,
    )
    assert [row.pk for row in case.changes()] == [change.pk]


@READ
@EACH
def test_a_value_cleared_before_the_mark(response_service, field, read):
    """Read at To review: never a Conflict, through Accept, the mark, Confirmed
    and the undo of that, and the Family's unchanged submits keep it."""
    case, change = cleared(response_service, field)
    case.refresh(read)
    row = case.row(change)
    assert (row["stage"], fresh(change).execution) == (Stage.TO_REVIEW, "pending")
    assert HELD in str(row)
    kept(case, change)
    step(case, change, "accept")
    kept(case, change)
    assert case.row(change)["stage"] == Stage.TO_ENTER_BY_HAND
    case.enter(change)
    kept(case, change)
    case.refresh(read)
    assert case.row(change)["stage"] == Stage.CONFIRMED
    step(case, change, "back_to_review", note="Not typed yet")
    case.refresh("" if read is None else None)
    assert case.row(change)["stage"] == Stage.TO_ENTER_BY_HAND
    kept(case, change)


@READ
@pytest.mark.parametrize("live", [True, False], ids=["live", "testing"])
def test_an_accepted_removal_stays_accepted(response_service, live, read):
    """Read after Staff accepted it: it is still To enter by hand."""
    case, change = cleared(response_service, "nickname", live=live)
    step(case, change, "accept")
    case.refresh(read)
    assert case.row(change)["stage"] == Stage.TO_ENTER_BY_HAND
    kept(case, change)


@READ
@EACH
def test_an_undone_confirmation_is_no_conflict(response_service, field, read):
    """Marked first, as #3293 has it, then confirmed and undone: ParishSoft's
    null is first read for the open change by the refresh after that."""
    case, change = cleared(response_service, field)
    case.enter(change)
    case.refresh(read)
    assert checks(proposal=change) == ["confirmed"]
    step(case, change, "back_to_review", note="Not typed yet")
    case.refresh(read)
    assert case.row(change)["stage"] == Stage.TO_ENTER_BY_HAND
    kept(case, change)


@EACH
def test_another_value_is_still_a_conflict(response_service, field):
    """A value neither the Family nor ParishSoft had is, at each refresh that
    reads it, and the form still marks the field."""
    case, change = cleared(response_service, field)
    step(case, change, "accept")
    for _ in range(2):
        case.refresh(case.third)
        assert case.row(change)["stage"] == Stage.CONFLICT
    assert left(case) == ("", True, True)
    assert fresh(change).execution == "conflict"
    case.refresh(None)
    assert case.row(change)["stage"] == Stage.TO_ENTER_BY_HAND


@READ
def test_a_removal_accepted_over_a_conflict_is_kept(response_service, read):
    """Staff accept it over another value (#528) and then clear that one: nothing
    is left to disagree about, so the accept stands."""
    case, change = cleared(response_service, "nickname")
    case.refresh(case.third)
    step(case, change, "accept")
    case.refresh(read)
    assert case.row(change)["stage"] == Stage.TO_ENTER_BY_HAND
    kept(case, change)


@pytest.mark.parametrize("nothing", [(None, ""), ("", None)], ids=["null", "blank"])
def test_no_value_stored_the_other_way_is_no_conflict(response_service, nothing):
    """ParishSoft had no value and has none still: the Family's is wanted."""
    case = MemberCase(response_service, "prefix", nothing[0], "Dr.", "Rev.")
    begin(response_service, case)
    change = case.answer("Dr.")
    step(case, change, "accept")
    case.refresh(nothing[1])
    assert case.row(change)["stage"] == Stage.TO_ENTER_BY_HAND
    assert left(case) == ("Dr.", True, False)
    # Taking it back leaves ParishSoft as it is, so there is nothing to do.
    case.answer("")
    assert fresh(change).execution == "cancelled"
    assert len(case.changes()) == 1


@pytest.fixture
def earlier(monkeypatch):
    """A refresh as it was before #3327: a blank and a null are two values."""

    def refresh(case, value):
        with monkeypatch.context() as before:
            before.setattr(merge, "value_key", canonical_value)
            before.setattr(reconciliation, "value_key", canonical_value)
            case.refresh(value)

    return refresh


@pytest.mark.parametrize("accepted", [False, True], ids=["to-review", "accepted"])
def test_an_earlier_conflict_ends_at_the_next_refresh(
    response_service, earlier, accepted
):
    """Nothing new in ParishSoft is needed, and the decision is in force again."""
    case, change = cleared(response_service, "nickname")
    if accepted:
        step(case, change, "accept")
    earlier(case, None)
    assert case.row(change)["stage"] == Stage.CONFLICT
    kept(case, change)
    case.refresh(None)
    stage = Stage.TO_ENTER_BY_HAND if accepted else Stage.TO_REVIEW
    assert case.row(change)["stage"] == stage
    version = fresh(change).version
    case.refresh(None)
    assert fresh(change).version == version


def test_an_earlier_conflict_over_no_value_ends_too(response_service, earlier):
    """The Family gave a value where ParishSoft had a blank, then a null."""
    case = MemberCase(response_service, "prefix", "", "Dr.", "Rev.")
    begin(response_service, case)
    change = case.answer("Dr.")
    earlier(case, None)
    assert case.row(change)["stage"] == Stage.CONFLICT
    case.refresh(None)
    assert case.row(change)["stage"] == Stage.TO_REVIEW


def undone(case, change, *reads):
    """An update run writes the accepted ``change`` and somebody undoes it in
    ParishSoft: it is a Conflict at each refresh that gives one of ``reads``."""
    change = published(case.harness, case.staff, fresh(change))
    for read in reads:
        case.refresh(read)
        assert case.row(change)["stage"] == Stage.CONFLICT
        assert case.row(change)["refresh_conflict"] is True
        # The first refresh moved it, and no later one touched it.
        assert fresh(change).version == change.version + 1
    assert checks(proposal=change) == ["conflict"]


@pytest.mark.parametrize(
    "nothing,reads",
    [
        (None, ("", "")),
        (None, ("", None)),
        ("", (None, None)),
        ("", (None, "")),
    ],
)
def test_an_undone_update_stays_a_conflict(response_service, settings, nothing, reads):
    """ParishSoft has no value again, stored the other way than before the
    update. That Conflict is a real one: only a review ends it, and Back to
    review after that puts it back, for the next refresh too."""
    settings.STEWARDSHIP_PARISHSOFT_PUBLICATION = True
    case = MemberCase(response_service, "nickname", nothing, "Dr.", "Rev.")
    begin(response_service, case)
    change = case.answer("Dr.")
    undone(case, change, *reads)
    step(case, change, "accept")
    case.refresh(reads[0])
    assert case.row(change)["stage"] == Stage.READY_TO_UPDATE
    step(case, change, "back_to_review", note="Ask the Family")
    case.refresh(reads[0])
    assert case.row(change)["stage"] == Stage.CONFLICT
    # Another value moves it on from that refresh, as any Conflict.
    case.refresh(case.third)
    assert case.row(change)["stage"] == Stage.CONFLICT
    case.refresh(reads[0])
    assert case.row(change)["stage"] == Stage.TO_REVIEW


def test_an_earlier_conflict_updated_and_then_undone_stays_one(
    response_service, earlier
):
    """The same change was once a Conflict only over a blank. Staff accepted it
    over that, and the undo of its update is a Conflict of its own."""
    case = MemberCase(response_service, "nickname", "", "Dr.", "Rev.")
    begin(response_service, case)
    change = case.answer("Dr.")
    earlier(case, None)
    assert case.row(change)["stage"] == Stage.CONFLICT
    undone(case, change, None, None)


@pytest.mark.usefixtures("earlier_submits")
def test_a_form_drawn_before_the_reviewed_form_keeps_it(response_service):
    """The earlier rule judges the same: the blank field keeps the change."""
    case, change = cleared(response_service, "nickname")
    step(case, change, "accept")
    case.refresh(None)
    with drawn_before_the_release():
        kept(case, change)


@pytest.mark.usefixtures("earlier_submits")
@pytest.mark.parametrize("nothing", [(None, ""), ("", None)], ids=["null", "blank"])
def test_the_census_guard_finds_no_conflict_either(response_service, nothing):
    """By the earlier rule the same answer again makes a successor with the old
    baseline. The guard judges for itself whether that is a Conflict with what
    ParishSoft has now."""
    case = MemberCase(response_service, "prefix", nothing[0], "Dr.", "Rev.")
    begin(response_service, case)
    first = case.answer("Dr.")
    step(case, first, "accept")
    case.refresh(nothing[1])
    with drawn_before_the_release():
        last = case.answer("Dr.")
    assert fresh(first).superseded_by_id == last.pk
    assert (last.decision, last.execution) == ("approved", "pending")
    assert last.baseline_value == nothing[0]


@pytest.mark.parametrize("stale", [EFFECTS, GUARD, "key", "definer"])
def test_the_migrations_check_refuses_a_stale_function(stale):
    """0252's DO block passes on the guard before 0308, and fails over either
    function as it was, a key that reads a blank as a value, or other rights."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?^\$check\$;", FROZEN, re.M | re.S)[0]
    broken = {
        "key": "CREATE OR REPLACE FUNCTION public.stewardship_refresh_value_key_v1("
        "input_field text, input_value jsonb) RETURNS text LANGUAGE sql IMMUTABLE"
        " SET search_path TO pg_catalog, public, pg_temp AS $$"
        " SELECT public.stewardship_response_comparison_v1(input_field,input_value) $$",
        "definer": f"ALTER FUNCTION public.{GUARD}() SECURITY DEFINER",
    }
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(DERIVED_BEFORE_0308)
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(broken.get(stale) or definition_before("0252", stale))
        with (
            pytest.raises(DatabaseError, match="Migration 0252"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
