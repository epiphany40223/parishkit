"""A Member's primary spoken language may be blank (#3258; migration 0240).

Through the real HTTP owner under the web login, so both the Python check and
the SQL submission guard are asked: a language parish records lack stays
blank without a proposed change, a Member the Family adds may leave it blank,
and clearing a recorded one asks Staff, as any other optional field does.
"""

import re
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.responses import baselines, inputs, presentation
from parishkit.stewardship.responses.models import (
    FamilyFormBaseline,
    ProposedChange,
    Submission,
)

from ..census_factory import member
from .earlier_guards import SUBMISSION, SUBMISSION_BEFORE_0277, definition_before
from .response_builders import answers_for, load_form, post, response_source
from .role_grants import web_login
from .source_builders import prepare, promote
from .test_member_census_postgresql import field
from .test_member_requests_postgresql import revisit, send
from .test_response_submission_postgresql import form_and_answers, submit

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = Path(__file__).resolve().parents[3] / (
    "src/parishkit/stewardship/schema/migrations"
)
OPTIONAL = (MIGRATIONS / "0240_optional_language.sql").read_text(encoding="utf-8")
GUARD = re.compile(
    r"^CREATE OR REPLACE FUNCTION public\.stewardship_submission_guard_v1\(\)"
    r".*?^\$\$;",
    re.M | re.S,
)
# The guard as 0239's schema has it: 0231 (#3143) is the last to replace it.
OLDER = GUARD.search(
    (MIGRATIONS / "0231_testing_before_start.sql").read_text(encoding="utf-8")
)[0]
NEWER = GUARD.search(OPTIONAL)[0]
# The guard as the schema has it now.
CURRENT = definition_before("9999", SUBMISSION)
MISSING = object()


def without_language(harness, value=MISSING):
    """Promote parish records whose Member's language is ``value`` or absent."""
    data = response_source()
    if value is MISSING:
        del data.members[3]["language"]
    else:
        data.members[3]["language"] = value
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)


@pytest.mark.parametrize("recorded", [MISSING, None, ""], ids=["absent", "null", ""])
def test_a_language_parish_records_lack_may_stay_blank(live_response_service, recorded):
    """The untouched form submits, proposes nothing, and does so again."""
    harness = live_response_service
    without_language(harness, recorded)
    with web_login():
        form = load_form(harness)
        shown = field(form, "language")
        assert shown["value"] == "" and not shown["required"]
        send(harness, form, answers_for(form))
        form = revisit(harness)
        assert field(form, "language")["value"] == ""
        assert not field(form, "language")["changed"]
        send(harness, form, answers_for(form))
    stored = [
        row.answers["members"]["3"]["language"] for row in Submission.objects.all()
    ]
    assert stored == [None if recorded is MISSING else recorded] * 2
    assert not ProposedChange.objects.exists()


def test_a_member_the_family_adds_may_have_no_language(live_response_service):
    """The whole New Member goes to Staff with the language left blank."""
    harness, added = live_response_service, str(uuid4())
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        answers["proposed_members"][added] = member(first_name="New", language="")
        send(harness, form, answers)
        assert answers_for(revisit(harness)) == answers
    proposal = ProposedChange.objects.get()
    assert (proposal.entity_key, proposal.field) == (added, "new_member")
    assert proposal.submitted_value["language"] is None
    assert proposal.execution == "pending"


def test_clearing_a_recorded_language_asks_staff(live_response_service):
    """As for a nickname: a By hand change, since the API cannot clear one."""
    harness = live_response_service
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        assert answers["members"]["3"]["language"] == "English"
        answers["members"]["3"]["language"] = ""
        send(harness, form, answers)
    proposal = ProposedChange.objects.get()
    assert (proposal.field, proposal.baseline_value, proposal.submitted_value) == (
        "language",
        "English",
        "",
    )
    assert (proposal.handling, proposal.decision) == ("manual", "unreviewed")


def test_an_upgrade_from_0239_admits_a_blank_and_keeps_earlier_answers(
    live_response_service,
):
    """0239's guard refuses a blank language; 0240 runs over it, and a Family
    whose answer was stored before then revisits and submits again."""
    harness = live_response_service
    with connection.cursor() as cursor:
        cursor.execute(OLDER)
    try:
        owned, blank = form_and_answers(harness)
        blank["members"]["3"]["language"] = ""
        with web_login(), pytest.raises(IntegrityError, match="not normalized or"):
            submit(harness, owned, blank)
        with web_login():
            form = load_form(harness)
            answers = answers_for(form)
            answers["members"]["3"]["language"] = "French"
            send(harness, form, answers)
        earlier = Submission.objects.values().get()
    finally:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(OPTIONAL)
            cursor.execute(CURRENT)
    assert Submission.objects.values().get() == earlier
    with web_login():
        form = revisit(harness)
        assert field(form, "language")["value"] == "French"
        send(harness, form, answers_for(form))
        form = revisit(harness)
        answers = answers_for(form)
        answers["members"]["3"]["language"] = ""
        send(harness, form, answers)
    assert [
        row.answers["members"]["3"]["language"]
        for row in Submission.objects.order_by("family_version")
    ] == ["French", "French", ""]


def test_a_form_opened_before_the_upgrade_is_replaced_and_then_submits(
    live_response_service, monkeypatch
):
    """The earlier release's form required a language, which its stored
    digests cover. Its submission, and any retry of one already under way, is
    refused with ``reload_required``, so the tab fetches a fresh form and
    sends the same answers against that."""
    harness = live_response_service
    earlier = tuple(
        replace(one, required=True) if one.name == "language" else one
        for one in inputs.MEMBER_FIELDS
    )
    with web_login():
        with monkeypatch.context() as release:
            release.setattr(inputs, "MEMBER_FIELDS", earlier)
            release.setattr(presentation, "MEMBER_FIELDS", earlier)
            release.setattr(inputs, "PROJECTION_VERSION", "family-inputs-v9")
            release.setattr(baselines, "PROJECTION_VERSION", "family-inputs-v9")
            old = load_form(harness)
        assert field(old, "language")["required"]
        answers = answers_for(old)
        answers["members"]["3"].update(first_name="Edited", language="")
        for _ in range(2):
            refused = post(
                harness.client,
                "/family/submit",
                {"baseline": old["baseline"], "answers": answers},
            )
            assert (refused.status_code, refused.json()) == (
                409,
                {"error": "reload_required"},
            )
        assert not Submission.objects.exists()
        fresh = load_form(harness)
        assert not field(fresh, "language")["required"]
        send(harness, fresh, answers)
    stored = Submission.objects.get().answers["members"]["3"]
    assert (stored["first_name"], stored["language"]) == ("Edited", "")
    states = dict(FamilyFormBaseline.objects.values_list("pk", "state"))
    # The old form stayed open beside the fresh one (two tabs, #3371) until the
    # accepted Submit ended the session.
    assert sorted(states.values()) == ["cancelled", "submitted"]


NULL_LIST = "IF field_name IN ('first_name','last_name','gender')"
BLANK_LIST = "(field_name IN ('first_name','last_name','gender') AND display_value='')"


@pytest.mark.parametrize(
    "stale",
    [
        OLDER,
        NEWER.replace(NULL_LIST, NULL_LIST.replace("gender'", "gender','language'")),
        NEWER.replace(BLANK_LIST, BLANK_LIST.replace("gender'", "gender','language'")),
        NEWER.replace(BLANK_LIST, "false"),
        NEWER.replace("LANGUAGE plpgsql", "LANGUAGE plpgsql SECURITY DEFINER", 1),
        NEWER.replace("pg_catalog, public, pg_temp", "public", 1),
    ],
    ids=["0231", "null-list", "blank-list", "no-required", "definer", "search-path"],
)
def test_the_migrations_check_refuses_a_stale_guard(stale):
    """0240's DO block passes on the guard before 0277 split it, and fails over 0239's
    guard, one with only half the rule, or one that changed its rights."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", OPTIONAL, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?^\$check\$;", OPTIONAL, re.M | re.S)[0]
    assert stale != NEWER
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(SUBMISSION_BEFORE_0277)
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(stale)
        with (
            pytest.raises(DatabaseError, match="Migration 0240"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
