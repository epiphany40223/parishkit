"""A Family that puts its own pledge back over a reviewer's Edit is heard (#4371).

The reviewed form shows the Edit. Sent back as shown, the Edit stays; the Family's
first answer typed again is a change, as any other pledge is, and reopens it (review
pipeline spec, "Shown items"). Frozen file 0302 replaces the two selections that say
so. The forms, submits, decisions and refreshes here are the real ones.
"""

import re
from decimal import Decimal
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.reports.pledge_models import PledgeOpenCheck
from parishkit.stewardship.reports.pledge_review_views import (
    CHANGED,
    CHANGED_ENTERED,
    changed_words,
)

from .auth_builders import unguarded
from .earlier_guards import definition_before
from .plan_work import analyze_all, nested_plans, rows_visited
from .response_builders import answers_for, respond
from .role_grants import web_login
from .test_financial_report_postgresql import report
from .test_ministry_responses_postgresql import revisit
from .test_pledge_refresh_postgresql import refresh, row
from .test_pledge_review_postgresql import admin, decide, state
from .test_reviewed_form_postgresql import again
from .test_submission_upcoming_pledge_postgresql import answered, stage_row
from .test_testing_pledges_postgresql import answer
from .test_testing_review_streams_postgresql import (
    EARLIER,
    EDIT,
    SEED,
    SEEDED,
    act,
    items,
)
from .test_testing_review_streams_postgresql import rehearsal as rehearsal  # fixture

pytestmark = pytest.mark.django_db(transaction=True)

STATES = "stewardship_pledge_review_states_v2"
STAGES = "stewardship_pledge_stages_v2"
FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0302_pledge_put_back.sql"
).read_text(encoding="utf-8")
CORRECTED = {"value_amount": "130", "value_frequency": "monthly"}
NOTHING = {"annual_pledge": "0", "frequency": "", "shares": {}, "cannot_give": True}


def sends(pledge):
    """A change that answers with ``pledge``, whatever the form showed."""

    def apply(answers):
        answers["financial"] = pledge

    return apply


def words(harness, response):
    """The pledge's stage, and what its row and files say of the change."""
    found = row(harness, response)
    return found["placement"].stage, changed_words(found)


def edited(response_service, first=None, value=CORRECTED, *, marked=False):
    """A live pledge that Staff edited, and marked Entered if ``marked``."""
    harness, submission = answered(response_service, **(first or {}))
    decide(harness, admin(), "edit", [submission], **value)
    if marked:
        decide(harness, admin(), "entered_by_hand", [submission])
    return harness, submission


@pytest.mark.parametrize("marked", [False, True], ids=["edited", "entered"])
@pytest.mark.parametrize(
    "first, value",
    [
        ({}, CORRECTED),
        (NOTHING, CORRECTED),
        ({}, {"value_amount": "0", "value_frequency": ""}),
    ],
    ids=["amount", "cannot contribute", "taken out"],
)
def test_the_first_answer_over_an_edit_reopens(response_service, first, value, marked):
    """To review until somebody decides; that decision then stays in force, and the
    words about an amount already entered stay through the Accept (#4358)."""
    harness, submission = edited(response_service, first, value, marked=marked)
    said = CHANGED_ENTERED if marked else CHANGED
    own = submission.answers["financial"]
    if not own["cannot_give"]:  # Else the form asks for a share method first.
        _, kept = again(harness)
        assert state(harness, kept).in_force
    _, back = again(harness, sends(own))
    assert back.annual_pledge == submission.annual_pledge
    assert not state(harness, back).in_force
    assert words(harness, back) == (Stage.TO_REVIEW, said)
    # The totals, which read the same selection, count the Family's pledge.
    total = report(harness)["summary"]["annual_total"]
    assert Decimal(total.canonical) == submission.annual_pledge
    # The next form shows the Family's own pledge, and leaving it changes nothing.
    form, same = again(harness)
    assert form["financial"]["answers"]["annual_pledge"] == own["annual_pledge"]
    assert words(harness, same) == (Stage.TO_REVIEW, said)
    decide(harness, admin(), "accept", [same])
    accepted = (Stage.TO_ENTER_BY_HAND, CHANGED_ENTERED if marked else "")
    assert state(harness, same).in_force
    assert words(harness, same) == accepted
    _, last = again(harness)
    assert words(harness, last) == accepted


def test_an_edit_made_again_on_the_new_answer_stays(response_service):
    """The response that put the pledge back doesn't end a decision made on it.
    A guard against going too far: it held before 0302 as well."""
    harness, submission = edited(response_service)
    _, back = again(harness, sends(submission.answers["financial"]))
    decide(harness, admin(), "edit", [back], **CORRECTED)
    assert words(harness, back) == (Stage.TO_ENTER_BY_HAND, "")


@pytest.mark.parametrize("meanwhile", ["mark", "edit", "ignore", "accept"])
def test_staff_decide_while_the_family_has_the_edit_open(response_service, meanwhile):
    """The Family undoes the value it saw, so the later mark, Edit or Ignore of the
    pledge ends too. An Accept of the same answer is what the Family asks for (a
    guard: it stood before 0302 as well)."""
    harness, submission = edited(response_service)
    with web_login():
        form = revisit(harness)
    if meanwhile == "mark":
        decide(harness, admin(), "entered_by_hand", [submission])
    else:
        decide(harness, admin(), "back_to_review", [submission])
        value = {"value_amount": "140", "value_frequency": "monthly"}
        fields = value if meanwhile == "edit" else {}
        decide(harness, admin(), meanwhile, [submission], **fields)
    answers = answers_for(form)
    assert answers["financial"]["annual_pledge"] == "130.00"
    sends(submission.answers["financial"])(answers)
    with web_login():
        back = respond(harness, form, answers)
    accepted = meanwhile == "accept"
    assert state(harness, back).in_force is accepted
    stage = Stage.TO_ENTER_BY_HAND if accepted else Stage.TO_REVIEW
    assert words(harness, back)[0] is stage


def test_a_page_from_before_the_edit_keeps_it(response_service):
    """Its Family saw no Edit, and later Staff's own Accept isn't its change. (With a
    refresh of its giving or another device in between: test_stale_submit.)"""
    harness, submission = answered(response_service)
    with web_login():
        form = revisit(harness)
    decide(harness, admin(), "edit", [submission], **CORRECTED)
    decide(harness, admin(), "entered_by_hand", [submission])
    with web_login():
        same = respond(harness, form, answers_for(form))
    assert same.annual_pledge == submission.annual_pledge
    (entry,) = [e for e in same.shown_items if e["stream"] == "financial"]
    assert entry["shown"] == "family"
    assert state(harness, same).in_force
    decide(harness, admin(), "back_to_review", [same], note="Not typed yet")
    decide(harness, admin(), "back_to_review", [same])
    decide(harness, admin(), "accept", [same])
    assert words(harness, same)[1] == ""


def test_back_to_the_first_answer_by_way_of_another(response_service):
    """The marked Edit may be in ParishSoft, though both answers are the same."""
    harness, submission = edited(response_service, marked=True)
    own = submission.answers["financial"]
    again(harness, sends(own | {"annual_pledge": "99.00"}))
    _, back = again(harness, sends(own))
    decide(harness, admin(), "accept", [back])
    assert words(harness, back) == (Stage.TO_ENTER_BY_HAND, CHANGED_ENTERED)


def test_the_amount_staff_typed_is_no_conflict(response_service):
    """ParishSoft holds the Edit when the Family puts its own back: the next refresh
    finds what was there at that submit, not a change by somebody else."""
    harness, submission = edited(response_service, marked=True)
    refresh(harness, "130.00")
    assert row(harness, submission)["placement"].stage is Stage.CONFIRMED
    _, back = again(harness, sends(submission.answers["financial"]))
    assert stage_row(harness, back)[3] == 130
    refresh(harness, "130.00")
    assert not PledgeOpenCheck.objects.filter(outcome="conflict").exists()
    assert words(harness, back) == (Stage.TO_REVIEW, CHANGED_ENTERED)


def test_an_edit_sent_back_twice_keeps_the_first_amount(response_service):
    """Left as shown, it begins no new answer: a Conflict found while the form was
    open stays. Read where the Edit has no amount of its own to compare with."""
    harness, submission = answered(response_service, covered=False)
    decide(harness, admin(), "edit", [submission], **CORRECTED)
    refresh(harness)
    again(harness)
    with web_login():
        form = revisit(harness)
    refresh(harness, "500.00")
    with web_login():
        last = respond(harness, form, answers_for(form))
    assert (last.annual_pledge, last.upcoming_pledge) == (130, 500)
    found = stage_row(harness, last)
    assert (found[0], found[3]) == ("conflict", 0)


def test_a_testing_pledge_put_back_reopens(rehearsal):  # noqa: F811
    """In a rehearsal as live."""
    act(rehearsal, "pledge", "edit", "to_enter_by_hand", **EDIT)
    back = answer(rehearsal.harness, "2,222.00", "Please call us")
    assert back.annual_pledge == rehearsal.sent.annual_pledge
    assert items(rehearsal)["pledge"][2] == "to_review"


# --- The frozen file ----------------------------------------------------------

DECIDED_EARLIER = """
UPDATE stewardship_pledge_review r
SET submission_id = md5('earlier' || (f.family_duid - 900000))::uuid,
    action = 'ignore', decision = 'ignored'
FROM stewardship_family_campaign f
WHERE f.id = r.family_id AND f.family_duid > 900000
"""


def test_the_selections_stay_one_look_up_per_family(response_service):
    """Over 1,000 Families that each put a pledge back, both visit the rows of each
    Family alone, about as many as the selections before 0302."""
    harness, submission = edited(response_service)
    _, back = again(harness, sends(submission.answers["financial"]))
    seeded = {"n": SEEDED, "family": back.family_id, "response": back.pk}
    with unguarded(), connection.cursor() as cursor:
        cursor.execute(SEED, seeded)
        cursor.execute(EARLIER, seeded)
        cursor.execute(DECIDED_EARLIER)
    analyze_all()
    campaign = [harness.campaign.pk]

    def read(name):
        """How many decisions are in force, and the rows the read visits."""
        selection = f"FROM {name}(%s,'live',NULL,NULL)"
        plans = nested_plans(f"SELECT count(*) {selection}", campaign)
        with connection.cursor() as cursor:
            cursor.execute(
                f"SELECT count(*) FILTER (WHERE in_force) {selection}", campaign
            )
            return cursor.fetchone()[0], sum(map(rows_visited, plans))

    def install(number):
        """Both selections as they were before the file ``number``."""
        with connection.cursor() as cursor:
            for name in (STATES, STAGES):
                cursor.execute(definition_before(number, name))

    now = {name: read(name) for name in (STATES, STAGES)}
    try:
        install("0302")
        before = {name: read(name) for name in (STATES, STAGES)}
    finally:
        install("9999")
    print("in force and rows visited, before and now:", before, now)
    for name in (STATES, STAGES):
        # Three in five of the seeded Families have a decision, and the first one.
        assert (before[name][0], now[name][0]) == (SEEDED * 3 // 5 + 1, 0)
        assert now[name][1] <= before[name][1] + 20 * SEEDED
        assert now[name][1] <= 100 * SEEDED


ARGUMENTS = "(uuid,text,uuid,uuid)"
STALE = {
    "the earlier states": (definition_before("0302", STATES), "not installed"),
    "the earlier stages": (definition_before("0302", STAGES), "not installed"),
    "other rights": (
        f"ALTER FUNCTION public.{STATES}{ARGUMENTS} SECURITY DEFINER",
        "not installed",
    ),
    "with JIT": (
        f"ALTER FUNCTION public.{STAGES}{ARGUMENTS} RESET jit",
        "not installed",
    ),
    "another grant": (
        f"REVOKE EXECUTE ON FUNCTION public.{STATES}{ARGUMENTS} FROM PUBLIC",
        "lost or changed its owner",
    ),
}


@pytest.mark.parametrize("stale", STALE)
def test_the_closing_check_refuses_a_stale_install(stale):
    """The file installs over the earlier bodies and keeps their rights; its check
    then refuses each other state."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    check = FROZEN[FROZEN.index("DO $check$") :]
    statement, message = STALE[stale]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(definition_before("0302", STATES))
        cursor.execute(definition_before("0302", STAGES))
        cursor.execute(FROZEN)
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0302: .*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
