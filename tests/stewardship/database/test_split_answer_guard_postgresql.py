"""The guard of a Family's saved answers in parts acts as it did whole (#3904, 0277).

Real Submits reach the point where the response is stored. There, under the web
login and in a savepoint that is undone, the guard as 0256 left it and then the
one 0277 installs judge the same rows: the valid response, and that response
forged behind the Python checks, at least once for each refusal of the old
guard. Both must store the same row or refuse with the same code and message.
The last tests run the file over the old guard and its closing check on wrong
states.

The functions judged are the ones 0277 made, so a later change to a part breaks
nothing here. The responses are today's: when every form gets a new kind of
answer, which 0277's list refuses, ``judge`` must leave it out of the rows.
"""

import re
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import date
from uuid import UUID

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.responses.models import Submission

from ..census_factory import address, member
from ..test_financial_answers import CHECK, OPTIONS
from .auth_builders import signed_in
from .earlier_guards import (
    SUBMISSION,
    SUBMISSION_BEFORE_0277,
    SUBMISSION_PARTS,
    definition_before,
)
from .response_builders import activate_response_service, response_source
from .role_grants import schema_owner, web_login
from .test_financial_source_postgresql import financial_source
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_nameless_new_member_postgresql import listed
from .test_open_form_postgresql import after_close, open_form, redeem
from .test_response_submission_postgresql import form_and_answers, submit
from .test_stale_submit_postgresql import Device

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (SCHEMA_FILES / "migrations/0277_split_answer_guard.sql").read_text("utf-8")
CHECK_BLOCK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index("SELECT set_config('stewardship.migration_0277_acl'")
ACL = FROZEN[START : FROZEN.index(";\n\n", START) + 1]
NEW = "\n".join(
    definition_before("0277~", name) for name in (SUBMISSION, *SUBMISSION_PARTS)
)

OTHER_ID = UUID("0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d")
ADDED = "5a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"
GONE = object()

ADMISSION = "Submission provenance or admission is unavailable"
AGGREGATE = "Submission aggregate or sequence is invalid"
HOUSEHOLD = "Submission household aggregate is invalid"
ACTIVE = "Submission must include the current active household"
IDENTITY = "Proposed Member requires canonical local identity"
DECEASED = "Deceased request has unexpected fields"
DEATH = "Death date must respect recorded birth and parish day"
FIELDS = "Submission member fields are incomplete"
BLANK = "Member nullable field has no supported blank source"
TEXT = "Member text field is not normalized or complete"
MAILING = "Submission mailing choice requires matching addresses"
IMMUTABLE = "Submission history is immutable"
UNORDERED = "Submission requires ordered admission"
NO_FINANCIAL = "Disabled financial module must omit its answers"
NO_CENSUS = "Disabled census must not contain editable answers"
NO_MEMBER_CENSUS = "Disabled Member census must be empty"

ACCEPTED = "accepted"
HUNDRED = (
    "proposed_members",
    "ministries.proposed_members",
    "service.proposed_members",
)


def hundred(part):
    """The new Member's entry in ``part`` of the valid row, for a hundred people."""
    group, _, name = part.partition(".")

    def entries(row):
        """The part, with an entry for each."""
        place = row["answers"][group]
        entry = (place[name] if name else place)[ADDED]
        return {str(UUID(int=number)): entry for number in range(1, 101)}

    return entries


# What the forged row changes: a column, or a place in the answers (a function
# makes the value from the valid row). Too many new Members and a missing
# confirmation come with a later fault too, for the order. Every message
# is the guard's own, but for those a section's earlier function says.
FORGED = [
    (ADMISSION, {"actor_id": OTHER_ID}),
    (ADMISSION, {"baseline_id": OTHER_ID}),
    (ADMISSION, {"family_id": OTHER_ID}),
    (ADMISSION, {"campaign_id": OTHER_ID}),
    (ADMISSION, {"configuration_id": OTHER_ID}),
    (ADMISSION, {"prior_submission_id": OTHER_ID}),
    (ADMISSION, {"reviewed_source_id": OTHER_ID}),
    (ADMISSION, {"validation_source_id": OTHER_ID}),
    (ADMISSION, {"rehearsal_epoch_id": OTHER_ID}),
    (ADMISSION, {"mode": "test"}),
    (ADMISSION, {"form_schema": "family-response-v2"}),
    (AGGREGATE, {"family_version": 99}),
    (AGGREGATE, {"campaign_sequence": 99}),
    (AGGREGATE, {"answers": []}),
    (AGGREGATE, {"answers": "text"}),
    *(
        (AGGREGATE, {f"answers.{key}": GONE})
        for key in ("schema", "family", "members", "proposed_members", "ministries")
    ),
    *(
        (AGGREGATE, {f"answers.{key}": GONE})
        for key in ("additional_information", "cannot_attend", "service")
    ),
    (AGGREGATE, {"answers.questions": {}}),
    (AGGREGATE, {"answers.cannot_attend": "yes"}),
    (AGGREGATE, {"answers.schema": "family-response-v2"}),
    (AGGREGATE, {"answers.family": []}),
    (AGGREGATE, {"answers.members": []}),
    (AGGREGATE, {"answers.proposed_members": []}),
    (AGGREGATE, {"answers.additional_information": 1}),
    (AGGREGATE, {"answers.additional_information": "x" * 5001}),
    ("Financial answer structure is invalid", {"answers.financial": GONE}),
    ("Financial annual pledge or frequency is invalid", {"annual_pledge": 5}),
    ("Financial share method is required", {"answers.financial.shares": {}}),
    (HOUSEHOLD, {"answers.family.home_address": GONE}),
    (HOUSEHOLD, {"answers.family.nickname": "x"}),
    (HOUSEHOLD, {"answers.family.mailing_same_as_home": None}),
    (None, {"answers.family.home_address": {"line1": 5}}),
    (None, {"answers.family.mailing_address": {"line1": 5}}),
    (None, {"answers.family.email_opt_out": "yes"}),
    (ACTIVE, {"answers.members.3": GONE}),
    (ACTIVE, {"answers.members.99": {}}),
    (
        "Too many proposed household Members",
        {"answers.proposed_members": {str(UUID(int=n)): {} for n in range(101)}},
    ),
    (ACCEPTED, {f"answers.{part}": hundred(part) for part in HUNDRED}),
    (IDENTITY, {"answers.proposed_members.somebody": {}}),
    (IDENTITY, {f"answers.proposed_members.{UUID(int=0)}": {}}),
    (
        "Terminal Member requires explicit confirmation",
        {"answers.members.4.confirmed": False, "answers.members.4.nickname": "x"},
    ),
    (
        "Moved household request has unexpected fields",
        {"answers.members.3": {"moved_household": True, "confirmed": True, "to": "x"}},
    ),
    (DECEASED, {"answers.members.4.nickname": "x"}),
    (DECEASED, {"answers.members.4.death_date": GONE}),
    (DECEASED, {"answers.members.4.deceased_status": 1}),
    (DEATH, {"answers.members.4.death_date": "2999-01-01"}),
    (DEATH, {"answers.members.4.death_date": "1900-01-01"}),
    (FIELDS, {"answers.members.3": []}),
    (FIELDS, {"answers.members.3.nickname": GONE}),
    (FIELDS, {"answers.members.3.shoe_size": "9"}),
    (FIELDS, {f"answers.proposed_members.{ADDED}.nickname": GONE}),
    (
        "Member birth date cannot be in the future",
        {"answers.members.3.birth_date": "2999-01-01"},
    ),
    (BLANK, {"answers.members.3.first_name": None}),
    (BLANK, {"answers.members.3.middle_name": None}),
    (BLANK, {f"answers.proposed_members.{ADDED}.gender": None}),
    (TEXT, {"answers.members.3.first_name": ""}),
    (TEXT, {"answers.members.3.first_name": " Ann"}),
    (TEXT, {"answers.members.3.nickname": "x" * 101}),
    (TEXT, {"answers.members.3.nickname": "a\u0085b"}),
    (TEXT, {f"answers.proposed_members.{ADDED}.last_name": ""}),
    ("Member gender choice is invalid", {"answers.members.3.gender": "Other"}),
    (
        "Member marital choice is invalid",
        {"answers.members.3.marital_status": "Engaged"},
    ),
    (
        "Member new phone must have an international comparison number",
        {"answers.members.3.work_phone": {"display": "555", "normalized": None}},
    ),
    ("Ministry aggregate must be complete", {"answers.ministries": {}}),
    ("Service answers must be complete", {"answers.service": {}}),
    (
        MAILING,
        {
            "answers.family.mailing_same_as_home": True,
            "answers.family.mailing_address": address(line1="Elsewhere"),
        },
    ),
    (
        MAILING,
        {
            "answers.family.mailing_same_as_home": True,
            "answers.family.home_address": None,
            "answers.family.mailing_address": None,
        },
    ),
]
# One fault of each step, in the guard's order: with every later one beside it,
# the first is the one that is named.
IN_ORDER = [
    (ADMISSION, {"actor_id": OTHER_ID}),
    (AGGREGATE, {"campaign_sequence": 99}),
    (AGGREGATE, {"answers.cannot_attend": "yes"}),
    ("Financial annual pledge or frequency is invalid", {"annual_pledge": 5}),
    (HOUSEHOLD, {"answers.family.nickname": "x"}),
    (ACTIVE, {"answers.members.99": {}}),
    (TEXT, {"answers.members.3.first_name": ""}),
    ("Ministry aggregate must be complete", {"answers.ministries": {}}),
    ("Service answers must be complete", {"answers.service": {}}),
    (
        MAILING,
        {
            "answers.family.mailing_same_as_home": True,
            "answers.family.mailing_address": address(line1="Elsewhere"),
        },
    ),
]
# On a form without the census, the pledge or the Ministries.
WITHOUT_CENSUS = [
    (NO_CENSUS, {"answers.family.email_opt_out": True}),
    (NO_CENSUS, {f"answers.proposed_members.{ADDED}": {}}),
    (NO_MEMBER_CENSUS, {"answers.members.3.first_name": "Ann"}),
    (ACTIVE, {"answers.members.3": GONE}),
    ("Disabled Ministry answers must be empty", {"answers.ministries.members": {}}),
    (
        "Disabled Ministry service answers must be empty",
        {"answers.service.members": {}},
    ),
]
WITHOUT_PLEDGE = [
    (NO_FINANCIAL, {"answers.financial": {}}),
    (ADMISSION, {"annual_pledge": 5}),
]


def test_every_refusal_of_the_old_guard_is_asked_about():
    """Each message of the guard before 0277 has a forged case below."""
    known = set(re.findall(r"RAISE EXCEPTION '([^']*)'", SUBMISSION_BEFORE_0277))
    assert len(known) == 23
    cases = (*FORGED, *WITHOUT_CENSUS, *WITHOUT_PLEDGE)
    assert known <= {message for message, _ in cases} | {IMMUTABLE, UNORDERED}


def forged(row, changes):
    """A copy of ``row``, an attribute dictionary, with ``changes`` made."""
    valid, row = row, deepcopy(row)
    for place, value in changes.items():
        *parents, name = place.split(".")
        target = row
        for parent in parents:
            target = target[parent]
        if value is GONE:
            del target[name]
        else:
            target[name] = value(valid) if callable(value) else value
    return row


def said(act):
    """The refusal of ``act``, as its code and message, or what it returns; undone."""
    try:
        with transaction.atomic():
            result = act()
            transaction.set_rollback(True)
            return result
    except DatabaseError as error:
        return error.__cause__.sqlstate, error.__cause__.diag.message_primary


def inserted(row):
    """Store ``row``, and return it as the database has it."""
    Submission(**row).save()
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT (to_jsonb(s) - 'created_at')::text "
            "FROM public.stewardship_submission s WHERE id=%s",
            [row["id"]],
        )
        return cursor.fetchone()[0]


def judged(*acts):
    """What each act comes to, which must be the same under both guards; the web
    login's own guard is back afterwards."""
    answers = []
    with transaction.atomic():
        for functions in (SUBMISSION_BEFORE_0277, NEW):
            with schema_owner(), connection.cursor() as cursor:
                cursor.execute(functions)
            answers.append([said(act) for act in acts])
        transaction.set_rollback(True)
    before, now = answers
    assert now == before
    return now


@pytest.fixture
def stored(monkeypatch):
    """Judges every response at the moment it is stored: list the forged cases in
    ``cases`` first. ``rows`` has the attributes of each valid one."""

    class Stored:
        """The cases for the next Submit, and the rows so far."""

        cases = ()
        rows = []

    create = Submission.objects.create

    def judge(**values):
        """Compare the valid row and the forged ones, then store it as ever."""
        built = Submission(**values)
        row = {
            field.attname: getattr(built, field.attname)
            for field in Submission._meta.concrete_fields
        }
        wrong = [forged(row, changes) for _, changes in Stored.cases]
        valid, *refusals = judged(
            *((lambda one=one: inserted(one)) for one in (row, *wrong))
        )
        assert isinstance(valid, str), valid
        for (message, changes), refusal in zip(Stored.cases, refusals, strict=True):
            if message == ACCEPTED:
                assert isinstance(refusal, str), refusal
                continue
            assert isinstance(refusal, tuple), changes
            assert message in (None, refusal[1]), changes
            assert message is None or refusal[0] == "23514"
        Stored.rows.append(row)
        return create(**values)

    monkeypatch.setattr(Submission.objects, "create", judge)
    return Stored


def every_part(harness):
    """A form with the census, the Ministries and the pledge, for two Members."""
    second = response_source().members[3] | {"memberDUID": 4, "firstName": "Second"}
    financial_source(
        harness,
        modules=["census", "financial", "ministry"],
        selected=(4,),
        options=map(asdict, OPTIONS),
        extra_members={4: second},
    )
    return harness


def answer_everything(device):
    """Member 4 died, somebody is added, and the Family pledges and writes."""
    answers = device.answers
    answers["members"]["4"] = {
        "deceased_status": True,
        "confirmed": True,
        "death_date": "2020-01-01",
    }
    del answers["ministries"]["members"]["4"]
    answers["proposed_members"][ADDED] = member(first_name="Added")
    answers["ministries"]["proposed_members"][ADDED] = {"join": [4]}
    answers["financial"] = {
        "annual_pledge": "100.00",
        "frequency": "monthly",
        "shares": {CHECK: ""},
        "cannot_give": False,
    }
    answers["family"]["home_address"] = address()
    answers["additional_information"] = "Please call"


def test_a_production_response_and_its_forgeries(response_service, stored):
    """Every part of the form, a first and a second Submit; each refusal of the
    guard but those below, and which comes first."""
    harness = activate_response_service(every_part(response_service))
    device = Device.open(harness)
    answer_everything(device)
    faults = [
        (
            message,
            {place: value for _, one in IN_ORDER[at:] for place, value in one.items()},
        )
        for at, (message, _) in enumerate(IN_ORDER)
    ]
    stored.cases = [*FORGED, *faults]
    row, _ = device.submit()
    assert row.mode == "live" and row.annual_pledge == 100
    stored.cases = [(ADMISSION, {"prior_submission_id": None})]
    again = Device.open(harness)
    again.answers["members"]["3"]["first_name"] = "Changed"
    again.submit()
    assert [one["family_version"] for one in stored.rows] == [1, 2]

    # Nobody may change or delete it, or store one outside the ordered lock.
    def run(statement):
        """An act that runs ``statement`` on the stored response."""
        return lambda: connection.cursor().execute(statement, [row.pk])

    table = "public.stewardship_submission"
    assert judged(
        run(f"UPDATE {table} SET family_version=3 WHERE id=%s"),
        run(f"DELETE FROM {table} WHERE id=%s"),
        lambda: inserted(stored.rows[1] | {"id": OTHER_ID}),
    ) == [("23514", IMMUTABLE), ("23514", IMMUTABLE), ("23514", UNORDERED)]


@pytest.mark.parametrize(
    ("modules", "cases"),
    [(["financial"], WITHOUT_CENSUS), (["census"], WITHOUT_PLEDGE)],
    ids=["no census", "no pledge"],
)
def test_a_testing_response_with_a_part_off(response_service, stored, modules, cases):
    """A form without that part, in Testing."""
    financial = "financial" in modules
    if financial:
        financial_source(response_service, modules=modules)
    device = Device.open(response_service)
    if financial:
        device.answers["financial"] |= {"annual_pledge": "0.00"}
    stored.cases = cases
    row, _ = device.submit()
    assert row.mode == "test"
    assert ("financial" in row.answers) is financial
    assert bool(row.answers["family"]) is not financial


def test_a_member_who_moved(live_response_service, stored):
    """Someone else must be left to answer for."""
    listed(live_response_service)
    device = Device.open(live_response_service)
    moved = {"moved_household": True, "confirmed": True}
    device.answers["members"]["4"] = moved
    row, _ = device.submit()
    assert row.answers["members"]["4"] == moved


@pytest.mark.parametrize("live", [True, False])
def test_a_member_listed_without_a_name(response_service, stored, live):
    """Accepted when ParishSoft listed them while the form was open (#3472): this
    rule needs the session of the submitted form."""
    harness = response_service
    if live:
        harness = activate_response_service(harness)
    device = Device.open(harness)
    listed(harness, last_name="", gender=None)
    stored.cases = [(TEXT, {"answers.members.4.first_name": ""})]
    row, _ = device.submit()
    assert row.answers["members"]["4"]["last_name"] == ""


def test_open_form_after_the_campaign(live_response_service, stored, google):
    """Staff enter a late response for the Family (#2294)."""
    harness = live_response_service
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    with after_close(harness):
        admin, _ = signed_in()
        _, secret = open_form(admin, family.pk)
        redeemed = redeem(admin, secret)
        staff = replace(harness, client=admin, request=redeemed.wsgi_request)
        form, answers = form_and_answers(staff)
        stored.cases = [(ADMISSION, {"actor_id": OTHER_ID})]
        with web_login():
            late = submit(staff, form, answers).submission
    assert late.entered_by_id is not None
    assert late.submitted_on > date(2054, 10, 31)


# --- The migration -------------------------------------------------------------

PART_TYPES = (
    "(public.stewardship_submission,public.stewardship_campaign_configuration,uuid)"
)
SECTIONS, MEMBERS = (f"public.{name}{PART_TYPES}" for name in SUBMISSION_PARTS)
GUARD = f"public.{SUBMISSION}()"
NOT_WRITTEN = ": the three functions of the answers' guard are not installed"
NOT_KEPT = " changed the submission guard's grants, owner or settings"
NOT_FOR_ALL = ": not every login may run stewardship_"
NOT_THE_TRIGGER = ": the submission guard is not the trigger"
TRIGGER = "ALTER TABLE public.stewardship_submission {} TRIGGER"


def installed(cursor):
    """The three functions: text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner, proacl::text FROM pg_proc "
        "WHERE proname=ANY(%s) ORDER BY oid::regprocedure::text",
        [[SUBMISSION, *SUBMISSION_PARTS]],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_the_file_says():
    """The whole file runs over 0256's guard, twice alike."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(NEW)
        expected = installed(cursor)
        assert len(expected) == 3
        cursor.execute(SUBMISSION_BEFORE_0277)
        for part in (SECTIONS, MEMBERS):
            cursor.execute(f"DROP FUNCTION {part}")
        cursor.execute(FROZEN)
        assert installed(cursor) == expected
        transaction.set_rollback(True)


def without(text):
    """The three functions with ``text`` taken out of them."""
    assert NEW.count(text) == 1
    return NEW.replace(text, "")


REFUSED = {
    "whole guard": (SUBMISSION_BEFORE_0277, NOT_WRITTEN),
    "a rule out": (
        without("OR jsonb_typeof(response.answers->'members') <> 'object'"),
        NOT_WRITTEN,
    ),
    "a call out": (
        without(
            "PERFORM public.stewardship_household_answers_guard_v1("
            "response,campaign,form_session);"
        ),
        NOT_WRITTEN,
    ),
    "definer": (f"ALTER FUNCTION {MEMBERS} SECURITY DEFINER", NOT_WRITTEN),
    "stable": (f"ALTER FUNCTION {SECTIONS} STABLE", NOT_WRITTEN),
    "path": (f"ALTER FUNCTION {MEMBERS} SET search_path TO public", NOT_WRITTEN),
    "part gone": (f"DROP FUNCTION {MEMBERS}", NOT_WRITTEN),
    "second definition": (
        f"CREATE FUNCTION public.{SUBMISSION_PARTS[0]}(uuid) RETURNS int"
        " LANGUAGE sql AS 'SELECT 1'",
        NOT_WRITTEN,
    ),
    "grant": (f"GRANT EXECUTE ON FUNCTION {GUARD} TO other_3904", NOT_KEPT),
    "owner": (f"ALTER FUNCTION {GUARD} OWNER TO other_3904", NOT_KEPT),
    "part's owner": (f"ALTER FUNCTION {MEMBERS} OWNER TO other_3904", NOT_FOR_ALL),
    "part's grants": (
        f"REVOKE EXECUTE ON FUNCTION {SECTIONS} FROM PUBLIC",
        NOT_FOR_ALL,
    ),
    "trigger off": (
        f"{TRIGGER.format('DISABLE')} stewardship_submission_guard",
        NOT_THE_TRIGGER,
    ),
    "trigger on one column": (
        "CREATE OR REPLACE TRIGGER stewardship_submission_guard"
        " BEFORE INSERT OR DELETE OR UPDATE OF mode"
        f" ON public.stewardship_submission FOR EACH ROW EXECUTE FUNCTION {GUARD}",
        NOT_THE_TRIGGER,
    ),
    "trigger on insert only": (
        "CREATE OR REPLACE TRIGGER stewardship_submission_guard BEFORE INSERT"
        f" ON public.stewardship_submission FOR EACH ROW EXECUTE FUNCTION {GUARD}",
        NOT_THE_TRIGGER,
    ),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """The check passes on 0277's functions, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE ROLE other_3904")
        cursor.execute(NEW)
        cursor.execute(ACL)
        cursor.execute(CHECK_BLOCK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0277{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK_BLOCK)
        transaction.set_rollback(True)
