"""The Family form's email opt-out starts from ParishSoft (#3273; migration 0243).

Through the real HTTP owner under the restricted web login, so Python's
reading of the Family's ``sendNoMail`` flag and SQL's independent one are both
asked at every submit: what the form draws, a Family that leaves it or changes
it either way, the refresh, and answers from before the change.
"""

import json
import re
from pathlib import Path

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.responses.census import source_opt_out
from parishkit.stewardship.responses.inputs import PROJECTION_VERSION
from parishkit.stewardship.responses.merge import KnownValue
from parishkit.stewardship.responses.models import (
    FamilyFormBaseline,
    ProposedChange,
    Submission,
)

from .earlier_guards import definition_before
from .response_builders import answers_for, load_form, post
from .role_grants import web_login
from .test_census_pipeline_review_postgresql import decide, mark
from .test_census_refresh_sources_postgresql import answered, opt_out
from .test_census_review_postgresql import fresh
from .test_home_address_prefill_postgresql import MIGRATIONS, answer, refresh
from .test_member_requests_postgresql import revisit, send
from .test_refresh_checks_postgresql import census_row, checks
from .test_response_submission_postgresql import form_and_answers, submit
from .test_reviewed_form_postgresql import household_field

pytestmark = pytest.mark.django_db(transaction=True)

SOURCE = "stewardship_response_household_source_v1"
PREFILL = (Path(MIGRATIONS) / "0243_email_opt_out_prefill.sql").read_text(
    encoding="utf-8"
)
WORDS = {True: "Yes", False: "No"}


def box(form):
    """The form's opt-out: its value, and whether it is available, marked
    changed and in conflict."""
    field = household_field(form, "email_opt_out")
    return tuple(field[name] for name in ("value", "available", "changed", "conflict"))


def setting(value):
    """A change of the Family's opt-out answer to ``value``."""

    def change(family):
        """The Family ticks or unticks the box."""
        family["email_opt_out"] = value

    return change


# --- The form ----------------------------------------------------------------


@pytest.mark.parametrize("flag", [True, False])
def test_a_family_that_leaves_the_box_proposes_nothing(live_response_service, flag):
    """The box starts as ParishSoft's flag; sending it back, twice, makes no
    change."""
    harness = live_response_service
    refresh(harness, sendNoMail=flag)
    for _ in range(2):
        with web_login():
            form = (
                revisit(harness) if Submission.objects.exists() else load_form(harness)
            )
            assert box(form) == (flag, True, False, False)
            send(harness, form, answers_for(form))
    assert not ProposedChange.objects.exists()
    sent = [row.answers["family"]["email_opt_out"] for row in Submission.objects.all()]
    assert sent == [flag, flag]


@pytest.mark.parametrize("record", [{}, {"sendNoMail": None}], ids=["none", "null"])
def test_a_record_without_the_flag_is_not_available(live_response_service, record):
    """It is no answer, never a No: left alone it makes no change, and ticked
    it is a change with no old value."""
    harness = live_response_service
    refresh(harness, **record)
    form = answer(harness)
    assert box(form) == (None, False, False, False)
    assert not ProposedChange.objects.exists()
    with web_login():
        form = revisit(harness)
        answers = answers_for(form)
        answers["family"]["email_opt_out"] = True
        send(harness, form, answers)
    change = ProposedChange.objects.get()
    assert (change.baseline_available, change.current_available) == (False, False)
    row = census_row(harness, change)
    assert (row["baseline"], row["parishsoft_read"]) == ("", False)


@pytest.mark.parametrize("old", [True, False])
def test_a_change_either_way_asks_staff_and_shows_the_old_value(
    live_response_service, old
):
    """Ticking or unticking is the same By hand change as before, now with
    ParishSoft's value beside it; set back, it is withdrawn."""
    harness = live_response_service
    refresh(harness, sendNoMail=old)
    answer(harness, setting(not old))
    change = ProposedChange.objects.get()
    assert (change.field, change.handling, change.execution, change.decision) == (
        "email_opt_out",
        "manual",
        "pending",
        "unreviewed",
    )
    assert change.submitted_value is (not old)
    assert change.baseline_value is change.current_value is old
    row = census_row(harness, change)
    assert row["baseline"] == row["parishsoft_now"] == WORDS[old]
    assert row["family_answer"] == WORDS[not old] and not row["already_held"]
    with web_login():
        form = revisit(harness)
        assert box(form) == (not old, True, True, False)
        answers = answers_for(form)
        answers["family"]["email_opt_out"] = old
        send(harness, form, answers)
    assert ProposedChange.objects.get().execution == "cancelled"


def test_an_unknown_answer_is_refused_once_parishsoft_has_one(live_response_service):
    """The form cannot send "no answer" over a known flag."""
    harness = live_response_service
    refresh(harness, sendNoMail=True)
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["family"]["email_opt_out"] = None
        refused = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
    assert refused.status_code == 422
    assert set(refused.json()["fields"]) == {"family.email_opt_out"}


# --- Review and refreshes ----------------------------------------------------


def test_an_ignored_change_shows_parishsofts_and_stays_ignored(response_service):
    """The form shows ParishSoft's value, unmarked; left so it stays Ignored,
    and ticked again it is a new change To review."""
    harness, staff, rows = answered(response_service, opt_out)
    decide(harness, staff, [rows["email_opt_out"]], "ignore")
    with web_login():
        form = revisit(harness)
        assert box(form) == (False, True, False, False)
        send(harness, form, answers_for(form))
    assert fresh(rows["email_opt_out"]).decision == "ignored"
    with web_login():
        form = revisit(harness)
        answers = answers_for(form)
        answers["family"]["email_opt_out"] = True
        send(harness, form, answers)
    old, new = ProposedChange.objects.order_by("created_at")
    assert (old.execution, old.superseded_by_id) == ("superseded", new.pk)
    assert (new.decision, new.execution, new.baseline_value) == (
        "unreviewed",
        "pending",
        False,
    )


def test_a_refresh_reconciles_an_open_change(response_service):
    """The same flag: nothing. At the answer: the change keeps its stage and
    approval, and its row says ParishSoft already holds it. No flag, or an
    inactive Family: left alone. Back at the old value: never a Conflict."""
    harness, staff, rows = answered(response_service, opt_out)
    decide(harness, staff, [rows["email_opt_out"]], "accept")
    before = fresh(rows["email_opt_out"])

    def after(**family):
        """The change after one refresh by the restricted worker login."""
        refresh(harness, worker=True, **family)
        return fresh(before)

    assert after(sendNoMail=False).version == before.version
    for flag, held in ((True, True), (False, False), (True, True)):
        found = after(sendNoMail=flag)
        assert (found.execution, found.decision) == ("pending", "approved")
        assert (found.current_value, found.baseline_value) == (flag, False)
        row = census_row(harness, found)
        assert (row["stage"], row["already_held"]) == (Stage.TO_ENTER_BY_HAND, held)
    assert after().version == found.version
    assert after(famGroupID=8, sendNoMail=False).version == found.version
    mark(harness, staff, [found])
    refresh(harness, worker=True, sendNoMail=True)
    assert checks(proposal=found) == ["confirmed"]
    with web_login():
        form = revisit(harness)
    assert box(form) == (True, True, False, False)


@pytest.mark.parametrize("edited", [False, True])
def test_a_flag_changed_while_the_form_is_open_is_put_onto_it(
    live_response_service, edited
):
    """As for any other field (#3371): the Submit is accepted. A box left as
    the page showed it takes ParishSoft's new flag, so it proposes nothing; a
    box the Family changed is their answer."""
    harness = live_response_service
    refresh(harness, sendNoMail=False)
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
    if edited:
        answers["family"]["email_opt_out"] = True
    refresh(harness, sendNoMail=True)
    with web_login():
        stale = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
        assert stale.status_code == 200, stale.content
    assert Submission.objects.get().answers["family"]["email_opt_out"] is True
    assert not ProposedChange.objects.exists()


# --- Answers and forms from before the change --------------------------------


@pytest.fixture
def before_the_change(monkeypatch):
    """0242's schema and the projection of its release; calling it upgrades."""
    from parishkit.stewardship.responses import baselines, inputs, validation

    with connection.cursor() as cursor:
        cursor.execute(definition_before("0243", SOURCE))
    monkeypatch.setattr(inputs, "source_opt_out", lambda _: KnownValue(False))
    for module in (baselines, inputs, validation):
        monkeypatch.setattr(module, "PROJECTION_VERSION", "family-inputs-v11")
    done = []

    def upgrade():
        """Install 0243 itself, then run this release's code."""
        done.append(True)
        monkeypatch.undo()
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(PREFILL)

    yield upgrade
    if not done:
        upgrade()


@pytest.mark.parametrize("decision", ["none", "accept", "entered"])
def test_an_earlier_answer_keeps_its_baseline_and_is_no_conflict(
    response_service, before_the_change, decision
):
    """An opt-out ticked before the upgrade keeps "not available" as its old
    value, its stage and its approval. Neither its row nor the form calls
    ParishSoft's other value a Conflict, and the Family resubmits it."""
    harness, staff, rows = answered(response_service, opt_out)
    change = rows["email_opt_out"]
    assert not change.baseline_available and not change.current_available
    if decision == "accept":
        decide(harness, staff, [change], "accept")
    elif decision == "entered":
        mark(harness, staff, [change])
    stored = Submission.objects.values().get()
    decided = fresh(change)
    before_the_change()
    assert Submission.objects.values().get() == stored
    for _ in range(2):
        with web_login():
            form = revisit(harness)
            assert box(form) == (True, True, True, False)
            send(harness, form, answers_for(form))
        refresh(harness, worker=True, sendNoMail=False)
    found = ProposedChange.objects.get()
    assert (found.baseline_available, found.baseline_value) == (False, None)
    assert (found.execution, found.decision) == (decided.execution, decided.decision)
    if decision != "entered":
        assert found.current_value is False
        row = census_row(harness, found)
        assert (row["baseline"], row["parishsoft_now"]) == ("", "No")
    refresh(harness, worker=True, sendNoMail=True)
    if decision == "entered":
        assert checks(proposal=found)[-1] == "confirmed"
    else:
        assert census_row(harness, fresh(found))["already_held"]
    with web_login():
        assert box(revisit(harness)) == (True, True, False, False)


def test_an_earlier_form_left_alone_takes_parishsofts_value(
    live_response_service, before_the_change
):
    """A response that gave no answer, because the form had none to show, is
    no change once the form shows ParishSoft's."""
    harness = live_response_service
    refresh(harness, sendNoMail=True)
    form = answer(harness)
    assert box(form) == (None, False, False, False)
    before_the_change()
    with web_login():
        form = revisit(harness)
        assert box(form) == (True, True, False, False)
        send(harness, form, answers_for(form))
    assert not ProposedChange.objects.exists()


@pytest.mark.parametrize("flag", [True, False])
def test_a_form_open_across_the_upgrade_is_reloaded_and_submits(
    live_response_service, before_the_change, flag
):
    """Its Submit is refused with ``reload_required``, never an error page;
    the fresh form takes the same edits, made again (#3371)."""
    harness = live_response_service
    refresh(harness, sendNoMail=flag)
    with web_login():
        form = load_form(harness)
    answers = answers_for(form)
    answers["family"]["email_opt_out"] = True
    answers["members"]["3"]["first_name"] = "Edited before"
    before_the_change()
    with web_login():
        refused = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
        assert refused.status_code == 409
        assert refused.json() == {"error": "reload_required"}
        assert not Submission.objects.exists()
        renewed = load_form(harness)
        assert box(renewed) == (flag, True, False, False)
        merged = answers_for(renewed)
        merged["family"]["email_opt_out"] = True
        merged["members"]["3"]["first_name"] = "Edited before"
        send(harness, renewed, merged)
    # Ticked where ParishSoft already says so, the box is no change.
    changes = {row.field: row.baseline_value for row in ProposedChange.objects.all()}
    assert changes.pop("first_name") == "Member"
    assert changes == ({} if flag else {"email_opt_out": False})
    assert (
        FamilyFormBaseline.objects.get(pk=renewed["baseline"]).projection_version
        == PROJECTION_VERSION
    )


# --- The guards, SQL's reading and the file's own check ----------------------


@pytest.mark.parametrize(
    "forged",
    [
        {"baseline_value": True, "current_value": True},
        {
            "baseline_available": False,
            "baseline_value": None,
            "current_available": False,
            "current_value": None,
        },
    ],
    ids=["another value", "unavailable"],
)
def test_sql_refuses_an_old_value_that_is_not_parishsofts(
    live_response_service, monkeypatch, forged
):
    """The database reads the flag itself: no other old value is stored."""
    refresh(live_response_service, sendNoMail=False)
    form, answers = form_and_answers(live_response_service)
    answers["family"]["email_opt_out"] = True
    create = ProposedChange.objects.create
    monkeypatch.setattr(
        ProposedChange.objects, "create", lambda **row: create(**(row | forged))
    )
    with web_login(), pytest.raises(IntegrityError, match="validation source"):
        submit(live_response_service, form, answers)
    assert not ProposedChange.objects.exists()


def test_sql_requires_the_change_a_family_made(live_response_service, monkeypatch):
    """A response that changed the box with no change row is refused."""
    from parishkit.stewardship.responses import submission

    refresh(live_response_service, sendNoMail=True)
    form, answers = form_and_answers(live_response_service)
    answers["family"]["email_opt_out"] = False
    monkeypatch.setattr(submission, "derive_proposals", lambda *_: [])
    with web_login(), pytest.raises(IntegrityError, match="atomic derived work"):
        submit(live_response_service, form, answers)
    assert not Submission.objects.exists()


@pytest.mark.parametrize(
    "record", [{"sendNoMail": True}, {"sendNoMail": False}, {"sendNoMail": None}, {}]
)
def test_sql_and_python_read_the_same_flag(response_service, record):
    """The form's reading, the refresh checks' and Python's are one."""
    harness, _staff, rows = answered(response_service, opt_out)
    snapshot = refresh(harness, **record)
    family = rows["email_opt_out"].submission.family_id
    expected = source_opt_out(record)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT {SOURCE}(%s,%s,'1','email_opt_out')::text,"
            " stewardship_refresh_census_source_v1("
            "%s,%s,'family','1','email_opt_out')::text",
            [snapshot.pk, family] * 2,
        )
        form, check = (value and json.loads(value) for value in cursor.fetchone())
    assert form == {"available": expected.available, "value": expected.value}
    assert check == (form if expected.available else None)


@pytest.mark.parametrize("case", ["earlier", "definer", "search path"])
def test_the_migrations_check_refuses_a_stale_function(case):
    """0243's DO block passes on the installed schema, and fails over 0242's
    body or one that changed its rights or settings."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", PREFILL, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?^\$check\$;", PREFILL, re.M | re.S)[0]
    name = f"public.{SOURCE}(uuid,uuid,text,text)"
    stale = {
        "earlier": definition_before("0243", SOURCE),
        "definer": f"ALTER FUNCTION {name} SECURITY DEFINER",
        "search path": f"ALTER FUNCTION {name} SET search_path TO public",
    }
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(stale[case])
        with (
            pytest.raises(DatabaseError, match="Migration 0243"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
