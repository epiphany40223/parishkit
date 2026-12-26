"""The parish's own questions (#1063, migration 0279) in SQL, through the installer and
in real Submits.

``test_family_design_postgresql.py`` has the rest of the form's design. Only a campaign
in Testing can change its questions, so an answer to a question that changed since, and
an open form from before such a change, come from there.
"""

from dataclasses import replace
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from psycopg.types.json import Json

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.family_authentication import lookup
from parishkit.stewardship.accounts.request_patch import build_candidate
from parishkit.stewardship.audit.models import AuditContext
from parishkit.stewardship.campaigns import admission, configuration
from parishkit.stewardship.campaigns.credential_models import FamilyCampaign
from parishkit.stewardship.campaigns.family_questions import KEY
from parishkit.stewardship.campaigns.rehearsals import (
    cleanup_rehearsal,
    invalidate_rehearsal,
)
from parishkit.stewardship.local.seed_web import FamilyActor, FamilyWebDriver
from parishkit.stewardship.responses import answers as answers_module
from parishkit.stewardship.responses import submission
from parishkit.stewardship.responses.models import FamilyFormBaseline, Submission

from .. import campaign_factory
from ..family_pages_cases import (
    ANSWERS,
    ONE,
    QUESTION_CHANGES,
    THREE,
    WRONG,
    asked,
    choice,
    design,
    tick,
    written,
)
from .auth_builders import signed_in
from .campaign_builders import change
from .earlier_guards import definition_before
from .response_builders import activate_response_service, answers_for, load_form
from .role_grants import web_login
from .test_family_design_postgresql import follows, unlike
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_open_form_postgresql import open_form, redeem
from .test_own_pages_postgresql import pages_patch
from .test_response_cleanup_postgresql import no_receipt_response  # noqa: F401
from .test_stale_submit_postgresql import Device

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (SCHEMA_FILES / "migrations/0279_family_questions.sql").read_text("utf-8")
CHECK_BLOCK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index("SELECT set_config('stewardship.migration_0279_acl'")
ACL = FROZEN[START : FROZEN.index(", true);", START) + 8]
REPLACED = ("stewardship_family_design_v1", "stewardship_answer_sections_guard_v1")
ROW = "public.stewardship_submission,public.stewardship_campaign_configuration"
CREATED = {
    "stewardship_family_words_v1": "jsonb,integer,boolean",
    "stewardship_family_ids_v1": "jsonb,jsonb,jsonb,jsonb",
    "stewardship_family_questions_change_v1": "jsonb,jsonb",
    "stewardship_family_page_shown_v1": "jsonb,text",
    "stewardship_question_answers_guard_v1": ROW,
}
WORDS, IDS, CHANGE, SHOWN, GUARD = (
    f"public.{name}({arguments})" for name, arguments in CREATED.items()
)
DESIGN = f"public.{REPLACED[0]}(jsonb,jsonb)"
SECRET = "Our own secret"


def test_sql_allows_exactly_the_changes_python_does():
    """The list of ``test_family_questions.py``. Questions that stay are never checked,
    whatever else changes; nor is a campaign without any."""
    wrong = []
    for before, after, others, allowed in QUESTION_CHANGES:
        plain = campaign_factory.campaign(**others)["values"]
        old, new = (
            plain | ({} if value is None else {KEY: value}) for value in (before, after)
        )
        answers = {follows(old, new)}
        if before is None:
            answers.add(follows(None, new))
        if answers != {allowed}:
            wrong.append((before, after, others, answers))
        assert follows(new, new | {"name": "Renamed", "end_date": "x"}) is True
    assert not wrong
    # The key with a null isn't the form of a campaign without questions.
    plain = campaign_factory.campaign()["values"]
    assert follows(plain, plain | {KEY: None}) is False


def test_sql_keeps_the_page_of_a_question():
    """Its module, its setting or its own page can't go while it is there."""
    base = campaign_factory.campaign()["values"]
    for page, on, gone in (
        ("census", {}, {"modules": ["ministry"]}),
        ("additional", {}, {"additional_information": False}),
        ("own_1", {"family_pages": ONE}, {"family_pages": design(last=1)}),
    ):
        plain = base | on
        assert follows(plain, plain | gone) is True, page
        before = plain | {KEY: asked(tick(1, page))}
        assert follows(before, before | gone) is False, page
        assert follows(before, before | gone | {KEY: asked(last=1)}) is True, page


def guarded(questions, *answers):
    """What the guard says of a response with this section, or without: None, or the
    message, which never holds an answer."""
    response = {"answers": {"questions": answers[0]} if answers else {}}
    values = {} if questions is None else {KEY: questions}
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(
                "SELECT public.stewardship_question_answers_guard_v1("
                "jsonb_populate_record(NULL::public.stewardship_submission,%s::jsonb),"
                "jsonb_populate_record("
                "NULL::public.stewardship_campaign_configuration,%s::jsonb))",
                [Json(response), Json({"values": values})],
            )
    except DatabaseError as error:
        assert error.__cause__.sqlstate == "23514"
        return str(error).splitlines()[0]
    return None


NOT_TAKEN = "Submission has an answer that its question does not take"
LACKS = "Submission lacks the answer to a mandatory question"
NOT_ASKED = "Submission answers questions that are not asked"
NOT_HELD = "Submission must hold its answers to the questions"


def test_sql_takes_exactly_the_answers_python_stores():
    """The list of ``test_family_questions.py``. What Python stores as no answer, or
    refuses, is refused here as it was sent."""
    wrong = []
    for question, given, stored in ANSWERS:
        value = given if stored is WRONG or stored is None else stored
        expected = NOT_TAKEN if value is given and stored in (WRONG, None) else None
        if guarded(asked(question), {"5": value}) != expected:
            wrong.append((question["kind"], given))
    assert not wrong


@pytest.mark.parametrize(
    ("questions", "answers", "message"),
    [
        (None, (), None),
        (asked(last=3), (), None),
        (None, ({},), NOT_ASKED),
        (None, (None,), NOT_ASKED),
        (asked(last=3), ({},), NOT_ASKED),
        (asked(tick(1)), ({},), None),
        (asked(tick(1)), (), NOT_HELD),
        (asked(tick(1)), (None,), NOT_HELD),
        (asked(tick(1)), ([],), NOT_HELD),
        (asked(tick(1)), ({"2": True},), NOT_TAKEN),
        (asked(tick(1)), ({"01": True},), NOT_TAKEN),
        (asked(tick(1)), ({"": SECRET},), NOT_TAKEN),
        (THREE, ({"2": 1, "3": "x"},), None),
        (THREE, ({"2": 1},), LACKS),
        (THREE, ({"1": True, "3": "x"},), LACKS),
    ],
)
def test_the_section_as_a_whole(questions, answers, message):
    """There exactly when the campaign asks, by known IDs, with what is mandatory."""
    assert guarded(questions, *answers) == message


def installed(cursor):
    """The seven functions: text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner, proacl::text FROM pg_proc "
        "WHERE proname=ANY(%s) ORDER BY oid::regprocedure::text",
        [[*REPLACED, *CREATED]],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_the_file_says():
    """The whole file runs over the functions as they were before it."""
    with transaction.atomic(), connection.cursor() as cursor:
        expected = installed(cursor)
        assert len(expected) == 7
        for name in REPLACED:
            cursor.execute(definition_before("0279", name))
        for function in (WORDS, IDS, CHANGE, SHOWN, GUARD):
            cursor.execute(f"DROP FUNCTION {function}")
        cursor.execute(FROZEN)
        assert installed(cursor) == expected
        transaction.set_rollback(True)


NOT_WRITTEN = "are not installed as written"
NOT_KEPT = "lost or changed its owner"
NOT_FOR_ALL = "not every login may run"
NOT_THE_TRIGGER = "a guard is not the trigger"
REFUSED = {
    "older design": (definition_before("0279", REPLACED[0]), NOT_WRITTEN),
    "older sections": (definition_before("0279", REPLACED[1]), NOT_WRITTEN),
    "definer": (f"ALTER FUNCTION {GUARD} SECURITY DEFINER", NOT_WRITTEN),
    "volatile": (f"ALTER FUNCTION {CHANGE} VOLATILE", NOT_WRITTEN),
    "strict": (f"ALTER FUNCTION {WORDS} STRICT", NOT_WRITTEN),
    "path": (f"ALTER FUNCTION {IDS} SET search_path TO public", NOT_WRITTEN),
    "gone": (f"DROP FUNCTION {SHOWN}", NOT_WRITTEN),
    "a second one": (
        "CREATE FUNCTION public.stewardship_family_ids_v1(uuid) RETURNS int"
        " LANGUAGE sql AS 'SELECT 1'",
        NOT_WRITTEN,
    ),
    "grant": (f"GRANT EXECUTE ON FUNCTION {DESIGN} TO other_1063", NOT_KEPT),
    "owner": (f"ALTER FUNCTION {DESIGN} OWNER TO other_1063", NOT_KEPT),
    **{
        f"{name} owner": (
            f"ALTER FUNCTION public.{name}({arguments}) OWNER TO other_1063",
            NOT_FOR_ALL,
        )
        for name, arguments in CREATED.items()
    },
    "new one's grants": (
        f"REVOKE EXECUTE ON FUNCTION {WORDS} FROM PUBLIC",
        NOT_FOR_ALL,
    ),
    "pointer trigger off": (
        "ALTER TABLE public.stewardship_system_configuration"
        " DISABLE TRIGGER stewardship_campaign_pointer_v1",
        NOT_THE_TRIGGER,
    ),
    "response trigger off": (
        "ALTER TABLE public.stewardship_submission"
        " DISABLE TRIGGER stewardship_submission_guard",
        NOT_THE_TRIGGER,
    ),
}


@pytest.mark.parametrize("damage", REFUSED)
def test_the_closing_check_refuses(damage):
    """The check passes on what the file installed, and refuses each other state."""
    statement, message = REFUSED[damage]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE ROLE other_1063")
        cursor.execute(ACL)
        cursor.execute(CHECK_BLOCK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0279: .*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK_BLOCK)
        transaction.set_rollback(True)


def questions_patch(harness, value, pages=None, **texts):
    """The change that gives the campaign these questions, pages and page texts."""
    patch = pages_patch(harness, pages, **texts)
    patch[-1]["values"][KEY] = value
    return patch


def install(harness, value, pages=None, **texts):
    """Apply it through the real installer."""
    store = harness.service.store
    patch = questions_patch(harness, value, pages, **texts)
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    harness.campaign.refresh_from_db()


def test_questions_that_go_leave_the_form_as_it_was(response_service):
    """The form and its digest without the value, with it, and with no question left; a
    response then has no new key: a parish that asks nothing keeps all it had."""
    harness = response_service

    def opened():
        """A new form and its definition."""
        form = Device.open(harness).form
        return form, FamilyFormBaseline.objects.get(pk=form["baseline"])

    before, plain = opened()
    assert "questions" not in before
    row, _ = Device.open(harness).submit()
    keys = row.answers.keys()
    assert "questions" not in keys
    before, plain = opened()
    install(harness, THREE)
    form, asks = opened()
    assert unlike(before, form) == {"questions", "page_order"}
    assert [one["id"] for one in form["questions"]] == [1, 2, 3]
    assert asks.definition_digest != plain.definition_digest
    install(harness, asked(last=3))
    again, none = opened()
    assert unlike(before, again) == set()
    assert none.definition_digest == plain.definition_digest
    row, _ = Device.open(harness).submit()
    assert row.answers.keys() == keys


def test_a_question_is_cut_out_of_the_text_of_its_page(response_service):
    """On a page with a part of the system's, and on Closing without words of its own
    now, whose question is asked on Welcome."""
    words = "<p>Words</p>"
    install(
        response_service,
        asked(tick(1, "census"), tick(2, "closing")),
        census=words + "<p>{{ part.question_1 }}</p><p>{{ part.system }}</p>",
        closing="<p>{{ family_code }}</p><p>{{ part.question_2 }}</p>",
    )
    form = Device.open(response_service).form
    assert form["content"]["census"] == [words, "question_1", "", "system", ""]
    assert "closing" not in form["content"]
    assert [one["page"] for one in form["questions"]] == ["census", "welcome"]


GIVEN = {"1": True, "2": 2, "3": SECRET}


def answered(harness, given):
    """A Submit with these answers from a new form."""
    device = Device.open(harness)
    device.answers["questions"] = given
    return device.submit()[0]


def test_the_answers_are_stored_and_drawn_again(response_service, caplog):
    """A second Submit replaces them as a whole. No audit entry or log holds a text."""
    harness = response_service
    install(harness, THREE)
    row = answered(harness, GIVEN | {"3": f"  {SECRET} "})
    assert row.answers["questions"] == GIVEN
    device = Device.open(harness)
    drawn = device.form["questions"]
    assert {str(one["id"]): one["answer"] for one in drawn} == GIVEN
    row = answered(harness, {"1": False, "2": 1, "3": "Another"})
    assert row.answers["questions"] == {"2": 1, "3": "Another"}
    device.answers["questions"] = {"2": 1, "3": SECRET + "x" * 500}
    refused = device.post()
    assert refused.status_code == 422
    assert refused.json()["fields"].keys() == {"questions.3"}
    assert SECRET not in refused.content.decode()
    assert SECRET not in caplog.text
    contexts = AuditContext.objects.values_list("context", flat=True)
    assert SECRET not in str(list(contexts))


def test_a_question_that_changed_starts_without_what_it_lost(response_service):
    """A reworded one keeps its answer, a removed choice is none, and a removed
    question has none. What is stored stays as it was."""
    harness = response_service
    install(harness, THREE)
    row = answered(harness, GIVEN)
    install(
        harness,
        asked(choice(2, 1, 3, mandatory=True), written(3, words="Who?"), last=3),
    )
    device = Device.open(harness)
    how, who = device.form["questions"]
    assert "answer" not in how and who["answer"] == SECRET
    row.refresh_from_db()
    assert row.answers["questions"] == GIVEN
    # The mandatory one is asked again.
    device.answers["questions"] = {"3": SECRET}
    refused = device.post()
    assert refused.json()["fields"] == {"questions.2": "Choose an answer."}
    device.answers["questions"] = {"2": 3}
    assert device.submit()[0].answers["questions"] == {"2": 3}


def test_an_open_form_loses_only_what_the_parish_took_away(response_service):
    """The rest is saved, with a line for each."""
    harness = response_service
    install(harness, asked(tick(1), choice(2), written(3)))
    device = Device.open(harness)
    device.answers["questions"] = GIVEN
    install(harness, asked(choice(2, 1, 3), written(3), written(4)))
    row, reply = device.submit()
    assert row.answers["questions"] == {"3": SECRET}
    assert len(reply["notes"]) == 2
    assert SECRET not in str(reply)


def test_an_open_form_from_before_the_last_question_went(response_service):
    """Its Submit holds no section any more."""
    harness = response_service
    install(harness, asked(tick(1)))
    device = Device.open(harness)
    device.answers["questions"] = {"1": True}
    install(harness, asked(last=1))
    row, reply = device.submit()
    assert "questions" not in row.answers and len(reply["notes"]) == 1


@pytest.mark.parametrize(
    ("before", "given", "after"),
    [
        (None, None, asked(written(1, mandatory=True))),
        (asked(tick(1)), {"1": True}, asked(tick(1), choice(2, mandatory=True))),
        (asked(written(1)), {}, asked(written(1, mandatory=True))),
        (
            asked(choice(1, mandatory=True)),
            {"1": 2},
            asked(choice(1, 1, 3, mandatory=True)),
        ),
    ],
    ids=["first question", "another one", "mandatory now", "choice gone"],
)
def test_an_open_form_that_lacks_a_mandatory_answer_is_shown_again(
    response_service, before, given, after
):
    """Nothing is saved and no field is named; the current form's Submit is then
    accepted."""
    harness = response_service
    if before:
        install(harness, before)
    device = Device.open(harness)
    if before:
        device.answers["questions"] = given
    install(harness, after)
    refused = device.post()
    assert (refused.status_code, refused.json()["error"]) == (409, "review_required")
    assert "fields" not in refused.json()
    assert not Submission.objects.exists()
    device.form = refused.json()["form"]
    device.answers = answers_for(device.form)
    last = str(after["questions"][-1]["id"])
    device.answers["questions"] = {
        last: 1 if after["questions"][-1]["kind"] == "choice" else "Yes"
    }
    assert last in device.submit()[0].answers["questions"]


def test_a_question_that_another_device_answered_stays(response_service):
    """The open page never asked it, so it is no answer to it."""
    harness = response_service
    install(harness, asked(written(1)))
    older = Device.open(harness)
    older.answers["questions"] = {"1": "Older"}
    install(harness, asked(written(1), choice(2, mandatory=True)))
    answered(harness, {"1": "Newer", "2": 2})
    row, _ = older.submit()
    assert row.answers["questions"] == {"1": "Older", "2": 2}


@pytest.mark.parametrize(
    ("value", "given", "message"),
    [
        (None, {}, NOT_ASKED),
        (THREE, {"1": 1, "2": 1, "3": "x"}, NOT_TAKEN),
        (THREE, {"2": 9, "3": "x"}, NOT_TAKEN),
        (THREE, {"2": 1, "3": " "}, NOT_TAKEN),
        (THREE, {"2": 1, "3": SECRET * 50}, NOT_TAKEN),
        (THREE, {"2": 1, "3": "x", "4": SECRET}, NOT_TAKEN),
        (THREE, {"1": True}, LACKS),
        (THREE, [], NOT_HELD),
    ],
)
def test_the_database_refuses_what_python_would_have(
    response_service, monkeypatch, value, given, message
):
    """Each reaches the trigger as the web login's insert, and its refusal doesn't
    repeat an answer."""
    harness = response_service
    if value:
        install(harness, value)
    device = Device.open(harness)
    monkeypatch.setattr(submission, "questions", lambda _: [tick(1)])
    monkeypatch.setattr(
        answers_module, "validate_question_answers", lambda *_: (given, {})
    )
    with pytest.raises(DatabaseError, match=message) as caught:
        device.post()
    assert SECRET not in str(caught.value)
    assert not Submission.objects.exists()


def live_question(harness):
    """A live campaign with a question on its own page; returns that value."""
    value = asked(tick(1, "own_1"))
    install(harness, value, ONE, own_1="<p>Words</p>")
    activate_response_service(harness)
    harness.campaign.refresh_from_db()
    assert harness.campaign.structural_locked
    return value


def test_a_live_campaign_keeps_its_questions(response_service, monkeypatch):
    """Refused by Python, and by the database alone. The page's words may change, and
    the question may move within them."""
    harness = response_service
    value = live_question(harness)
    install(harness, value, ONE, own_1="<p>{{ part.question_1 }}</p><p>New</p>")
    store = harness.service.store
    more = questions_patch(harness, asked(tick(1, "own_1"), tick(2)), ONE)
    made = build_candidate(store.active(), more, candidate_id=uuid4())
    with pytest.raises(ConfigError, match="structural settings are locked"):
        admission.validate_installation(made.candidate.document())
    monkeypatch.setattr(admission, "validate_installation", lambda *a, **k: None)
    with pytest.raises(DatabaseError, match="Live structural settings are locked"):
        change(store, store.active(), uuid4(), more)


def test_a_live_campaign_keeps_the_page_of_a_question(response_service, monkeypatch):
    """Refused by Python, and by the database alone."""
    harness = response_service
    live_question(harness)
    store = harness.service.store
    gone = pages_patch(harness, design(last=1), own_1=None)
    with pytest.raises(ConfigError):
        build_candidate(store.active(), gone, candidate_id=uuid4())
    monkeypatch.setattr(configuration, "validate_questions", lambda _: None)
    with pytest.raises(DatabaseError, match="Invalid Family form design"):
        change(store, store.active(), uuid4(), gone)


def test_an_id_is_never_given_again(response_service, monkeypatch):
    """Through the installer: Python refuses, and the database alone."""
    harness = response_service
    install(harness, THREE)
    store = harness.service.store
    wrong = questions_patch(harness, asked(tick(1), last=2))
    with pytest.raises(ConfigError):
        build_candidate(store.active(), wrong, candidate_id=uuid4())
    monkeypatch.setattr(configuration, "keeps_question_ids", lambda *_: True)
    made = build_candidate(store.active(), wrong, candidate_id=uuid4())
    with pytest.raises(ConfigError, match="question's ID cannot be used again"):
        admission.validate_installation(made.candidate.document())
    monkeypatch.setattr(admission, "validate_installation", lambda *a, **k: None)
    with pytest.raises(DatabaseError, match="Invalid Family form design"):
        change(store, store.active(), uuid4(), wrong)


def test_staff_answer_the_mandatory_questions_too(response_service, google):
    """Open form's Submit in a live campaign, for the Family."""
    harness = response_service
    install(harness, THREE)
    activate_response_service(harness)
    family = FamilyCampaign.objects.get(campaign=harness.campaign, family_duid=1)
    browser, _ = signed_in()
    redeemed = redeem(browser, open_form(browser, family.pk)[1])
    staff = replace(harness, client=browser, request=redeemed.wsgi_request)
    with web_login():
        form = load_form(staff)
    device = Device(staff, form, answers_for(form))
    refused = device.post()
    assert refused.status_code == 422
    assert refused.json()["fields"] == {
        "questions.2": "Choose an answer.",
        "questions.3": "Write an answer.",
    }
    device.answers["questions"] = GIVEN
    row, _ = device.submit()
    assert row.answers["questions"] == GIVEN and row.entered_by_id


def test_go_live_deletes_the_testing_answers(no_receipt_response):  # noqa: F811
    """With the response that holds them, as go-live's own cleanup does."""
    harness = no_receipt_response
    install(harness, THREE)
    answered(harness, GIVEN)
    epoch = invalidate_rehearsal(
        campaign_id=harness.campaign.pk, admit=lambda *args: True
    )
    while cleanup_rehearsal(epoch, batch_size=10):
        pass
    assert not Submission.objects.exists()


def test_the_seeder_answers_what_is_mandatory(response_service):
    """Its timeline knows no question."""
    harness = response_service
    install(harness, THREE)
    family = lookup(harness.service, code=harness.code)[0]
    driver = FamilyWebDriver(harness.service, harness.campaign)
    driver.actors[family] = FamilyActor(family, harness.code)
    with web_login():
        driver.session(family, {})
        driver.submission(family, {"answers": {}})
    row = Submission.objects.get()
    assert row.answers["questions"] == {"2": 1, "3": "Sample answer"}
