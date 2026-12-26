"""A Member ParishSoft listed without a name while the form was open (#3472).

The page could not ask for what ParishSoft does not have, so its Submit is
accepted and the Member is stored as ParishSoft has them. Frozen file 0256 lets
the submission guard allow exactly that: the tests here put each other blank past
the Python checks, and the database refuses it.
"""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.reports.response_metrics import ResponseScope
from parishkit.stewardship.reports.timelines import read_timeline
from parishkit.stewardship.responses import submission
from parishkit.stewardship.responses.baselines import issue_baseline
from parishkit.stewardship.responses.models import ProposedChange, Submission
from parishkit.stewardship.source.source_status import NAME_NOT_RECORDED
from parishkit.stewardship.workflows.models import MinistryRequest

from ..census_factory import member
from .earlier_guards import SUBMISSION_BEFORE_0277, definition_before
from .response_builders import activate_response_service
from .role_grants import web_login
from .source_builders import prepare, promote
from .test_hide_gone_members_postgresql import SCHEMA_FILES, definition
from .test_hub_census_postgresql import hub
from .test_response_submission_postgresql import form_and_answers, submit
from .test_stale_submit_postgresql import Device, changes, lines, two_members

pytestmark = pytest.mark.django_db(transaction=True)

NEW = "4"
SOURCE = {"first_name": "firstName", "last_name": "lastName", "gender": "sex"}
NAMELESS = {"last_name": ""}


def listed(harness, **values):
    """A refresh: ParishSoft has Second Example (DUID 4) as well, with ``values``:
    the name or gender by the form's names, anything else by ParishSoft's own."""
    data = two_members()
    data.members[4].update(
        {SOURCE.get(name, name): one for name, one in values.items()}
    )
    promote(*prepare(data), harness.campaign, harness.rings)


def drawn(form):
    """What the form shows for that Member, by field."""
    (person,) = (one for one in form["members"] if one["id"] == NEW)
    return {field["name"]: field for field in person["fields"]}


@pytest.mark.parametrize(
    ("blank", "before", "live"),
    [
        ({"first_name": None}, None, True),
        ({"last_name": " "}, None, True),
        ({"gender": None}, None, True),
        ({"gender": ""}, None, True),
        (dict.fromkeys(SOURCE), None, True),
        (dict.fromkeys(SOURCE, ""), None, True),
        # ParishSoft had the person, but not in this household.
        (NAMELESS, {"memberStatus": "Inactive"}, True),
        (NAMELESS, {"familyDUID": 2}, True),
        (NAMELESS, None, False),
    ],
    ids=str,
)
def test_the_submit_is_accepted(response_service, blank, before, live):
    """The Member is stored as ParishSoft has them (spaces alone are blank), with
    nothing To review, and the next form asks for what is missing. ``before`` is
    what ParishSoft had for them when the form was opened, if anything; not
    ``live`` is the Testing rehearsal."""
    harness = response_service
    if live:
        harness = activate_response_service(harness)
    if before:
        listed(harness, **before)
    device = Device.open(harness)
    assert list(device.answers["members"]) == ["3"]
    listed(harness, **blank)
    device.answers["additional_information"] = "Please call"
    row, _ = device.submit()
    stored = row.answers["members"][NEW]
    assert {name: stored[name] for name in blank} == {
        name: value and value.strip() for name, value in blank.items()
    }
    assert stored["nickname"] == row.answers["members"]["3"]["nickname"]
    assert row.answers["additional_information"] == "Please call"
    assert lines(device) == []
    assert changes() == []
    assert not MinistryRequest.objects.exists()

    later = Device.open(harness)
    fields = drawn(later.form)
    assert all(fields[name]["value"] == "" for name in blank)
    assert all(fields[name]["required"] for name in blank)
    refused = later.post()
    assert refused.status_code == 422
    assert set(refused.json()["fields"]) == {f"members.{NEW}.{name}" for name in blank}
    typed = {"first_name": "Ann", "last_name": "Typed", "gender": "Female"}
    later.answers["members"][NEW].update({name: typed[name] for name in blank})
    later.submit()
    assert sorted(changes()) == sorted((name, typed[name], "pending") for name in blank)


def test_parishsoft_gets_the_name_later(live_response_service):
    """The blank was never the Family's answer: the next form shows the name, and
    leaving it alone proposes nothing."""
    harness = live_response_service
    device = Device.open(harness)
    listed(harness, **dict.fromkeys(SOURCE))
    device.submit()
    listed(harness)
    later = Device.open(harness)
    assert drawn(later.form)["first_name"]["value"] == "Second"
    later.submit()
    assert changes() == []


@pytest.mark.parametrize("blank", [NAMELESS, dict.fromkeys(SOURCE)], ids=str)
def test_staff_can_read_the_response(live_response_service, blank):
    """The Family's page names the Member by what there is, or says that
    ParishSoft has no name, and its Timeline reads as ever."""
    harness = live_response_service
    device = Device.open(harness)
    listed(harness, **blank)
    row, _ = device.submit()
    census, _ = hub(harness, row.family_id)
    labels = {person.entity[1]: str(person.label) for person in census.members}
    assert labels[NEW] == ("Second" if "first_name" not in blank else NAME_NOT_RECORDED)
    scope = ResponseScope(harness.campaign.pk, "production", None)
    with transaction.atomic():
        read_timeline(scope, row.family_id, full=True, reviews=True)


# --- What the database refuses, whatever the application says ------------------


def current(harness):
    """The form as it is now, which lists the nameless Member."""
    listed(harness, **NAMELESS)
    return form_and_answers(harness)


def shown_before(harness):
    """Out of date, but its page did show the nameless Member."""
    form = current(harness)
    listed(harness, **NAMELESS, nickName="Newer")
    return form


def recorded(harness):
    """Its page did not show the Member, and ParishSoft does have the name."""
    form = form_and_answers(harness)
    listed(harness)
    return form


def one_missing(harness):
    """Its page did not show the Member, and ParishSoft lacks only the last name."""
    form = form_and_answers(harness)
    listed(harness, **NAMELESS)
    return form


def opened_again(harness):
    """The session's earlier form did not show the Member; this one does."""
    form_and_answers(harness)
    return current(harness)


def put_on_before(harness):
    """As a Submit does, in a transaction of its own: the form issued in place of
    the open one takes its time, but it is not this Submit that replaced it."""
    form, answers = form_and_answers(harness)
    listed(harness, **NAMELESS)
    opened = SimpleNamespace(baseline=form.baseline, reviewed=form.inputs)
    fresh = issue_baseline(
        harness.request, harness.service, replacing=opened, sent=answers
    )
    assert fresh.baseline.created_at == form.baseline.created_at
    answers["members"][NEW] = dict(answers["members"]["3"])
    return fresh, answers


def proposed(harness):
    """A New Member the Family adds, on a page ParishSoft then outdates."""
    form, answers = form_and_answers(harness)
    answers["proposed_members"][str(uuid4())] = member(first_name="Added")
    listed(harness)
    return form, answers


@pytest.mark.parametrize(
    ("case", "field", "value"),
    [
        (current, "last_name", ""),
        (current, "last_name", None),
        (shown_before, "last_name", ""),
        (recorded, "last_name", ""),
        (one_missing, "first_name", ""),
        (opened_again, "last_name", ""),
        (put_on_before, "last_name", ""),
        (proposed, "last_name", ""),
    ],
)
def test_the_database_refuses_every_other_blank(
    live_response_service, monkeypatch, case, field, value
):
    """Each Submit is valid until ``field`` is blanked behind the Python checks, as
    a fault of the application would do."""
    harness = live_response_service
    validate = submission.validate_answers
    forge = False

    def blanked(*args, **options):
        """The validated answers, with ``field`` then taken away."""
        answers = validate(*args, **options)
        group = "proposed_members" if case is proposed else "members"
        for key, person in answers[group].items():
            if forge and (group == "proposed_members" or key == NEW):
                person[field] = value
        return answers

    monkeypatch.setattr(submission, "validate_answers", blanked)
    form, answers = case(harness)
    if NEW in answers["members"]:
        answers["members"][NEW]["last_name"] = "Typed"
    forge = True
    refusal = pytest.raises(
        IntegrityError, match="not normalized or|no supported blank"
    )
    with web_login(), refusal:
        submit(harness, form, answers)
    assert not Submission.objects.exists()
    assert not ProposedChange.objects.exists()
    # The same Submit without the fault is accepted.
    forge = False
    with web_login():
        assert submit(harness, form, answers).submission is not None


# --- The migration -------------------------------------------------------------

NAME = "stewardship_submission_guard_v1"
SIGNATURE = f"public.{NAME}()"
MIGRATION = (SCHEMA_FILES / "migrations/0256_nameless_new_member.sql").read_text(
    encoding="utf-8"
)
BODY = definition(MIGRATION, NAME)
EARLIER = definition_before("0256", NAME)
# The guard as it is now: 0277 (#3904) split it.
CURRENT = definition_before("9999", NAME)
CHECK = MIGRATION[MIGRATION.index("DO $check$") :]
_START = MIGRATION.index("SELECT set_config('stewardship.migration_0256_acl'")
ACL = MIGRATION[_START : MIGRATION.index(", true);", _START) + len(", true);")]
NOT_INSTALLED = ": the submission guard is not installed as declared"
NOT_THE_TRIGGER = ": the submission guard is not the trigger"
NOT_KEPT = " changed the submission guard's grants, owner or settings"


def installed(cursor):
    """Every definition of the guard: its whole text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner::regrole::text, proacl::text "
        "FROM pg_proc WHERE proname=%s",
        [NAME],
    )
    return cursor.fetchall()


def test_the_whole_file_installs_over_0240s_guard():
    """It leaves its own guard, with the owner and grants of the one before. Today's
    schema has the guard 0277 split, so the schema baseline covers a real install."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(SUBMISSION_BEFORE_0277)
        expected = installed(cursor)
        assert len(expected) == 1 and BODY.split("$$")[1] in expected[0][0]
        cursor.execute(EARLIER)
        assert installed(cursor) != expected
        cursor.execute(MIGRATION)
        assert installed(cursor) == expected
        transaction.set_rollback(True)


def test_a_response_from_before_the_upgrade(live_response_service):
    """0240's guard refuses the Submit and stores nothing. After the upgrade the
    same one is accepted, and the response stored before it is not touched."""
    harness = live_response_service
    Device.open(harness).submit()
    earlier = Submission.objects.values().get()
    with web_login():
        form, answers = form_and_answers(harness)
    listed(harness, **dict.fromkeys(SOURCE))
    with connection.cursor() as cursor:
        cursor.execute(EARLIER)
    try:
        with web_login(), pytest.raises(IntegrityError, match="no supported blank"):
            submit(harness, form, answers)
    finally:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(MIGRATION)
            cursor.execute(CURRENT)
    assert Submission.objects.values().get() == earlier
    with web_login():
        row = submit(harness, form, answers).submission
    assert {row.answers["members"][NEW][name] for name in SOURCE} == {None}
    assert Submission.objects.values().get(family_version=1) == earlier


REFUSED = {
    "0240 body": (EARLIER, NOT_INSTALLED),
    "definer": (f"ALTER FUNCTION {SIGNATURE} SECURITY DEFINER", NOT_INSTALLED),
    "stable": (f"ALTER FUNCTION {SIGNATURE} STABLE", NOT_INSTALLED),
    "path": (f"ALTER FUNCTION {SIGNATURE} SET search_path TO public", NOT_INSTALLED),
    "gone": (f"ALTER FUNCTION {SIGNATURE} RENAME TO stewardship_other", NOT_INSTALLED),
    "trigger": (
        "ALTER TABLE public.stewardship_submission"
        " DISABLE TRIGGER stewardship_submission_guard",
        NOT_THE_TRIGGER,
    ),
    "grant": (f"GRANT EXECUTE ON FUNCTION {SIGNATURE} TO other_3472", NOT_KEPT),
    "revoke": (f"REVOKE EXECUTE ON FUNCTION {SIGNATURE} FROM PUBLIC", NOT_KEPT),
    "owner": (f"ALTER FUNCTION {SIGNATURE} OWNER TO other_3472", NOT_KEPT),
    "second definition": (
        f"CREATE FUNCTION public.{NAME}(uuid) RETURNS int LANGUAGE sql AS 'SELECT 1'",
        NOT_KEPT,
    ),
}


@pytest.mark.parametrize("change", REFUSED)
def test_the_closing_check_refuses(change):
    """The check passes as 0256 left it, and refuses each other state."""
    statement, message = REFUSED[change]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("CREATE ROLE other_3472")
        cursor.execute(SUBMISSION_BEFORE_0277)
        cursor.execute(ACL)
        cursor.execute(CHECK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0256{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK)
        transaction.set_rollback(True)
