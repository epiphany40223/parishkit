"""The Family form's home address starts from ParishSoft (#3257; migration 0242).

Through the real HTTP owner under the restricted web login, so Python's
reading of ParishSoft's primary address and SQL's independent one are both
asked at every submit: what the form draws, a Family that leaves it, edits it
or completes a partial one, the refresh, and answers from before the change.
"""

import json
import random
import re
from pathlib import Path

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.deployment import ServiceRole
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.responses.census import (
    _us_region_keys,
    form_address,
    source_address,
)
from parishkit.stewardship.responses.comparison import ValueKind, canonical_value
from parishkit.stewardship.responses.inputs import PROJECTION_VERSION
from parishkit.stewardship.responses.models import (
    FamilyFormBaseline,
    ProposedChange,
    Submission,
)

from ..census_factory import address
from ..test_home_address import ADDRESSES
from .earlier_guards import definition_before
from .response_builders import answers_for, load_form, post, response_source
from .role_grants import web_login
from .source_builders import prepare, promote
from .task_logins import task_login
from .test_census_pipeline_review_postgresql import decide, mark
from .test_census_refresh_sources_postgresql import answered
from .test_census_review_postgresql import fresh
from .test_member_requests_postgresql import revisit, send
from .test_refresh_checks_postgresql import census_row, checks
from .test_response_submission_postgresql import form_and_answers, submit

pytestmark = pytest.mark.django_db(transaction=True)

MIGRATIONS = Path(__file__).resolve().parents[3] / (
    "src/parishkit/stewardship/schema/migrations"
)
PREFILL = (MIGRATIONS / "0242_home_address_prefill.sql").read_text(encoding="utf-8")
HOME = ("primaryAddress1", "primaryAddress2", "primaryAddress3", "primaryCity")
HOME += ("primaryState", "primaryPostalCode", "primaryZipPlus")
# The sample's address as the form draws it.
DRAWN = address(line1="1 Example Street", city="Town", postal_code="40000")


def refresh(harness, record=None, *, worker=False, **family):
    """Promote ParishSoft with Family 1's whole primary address ``record``."""
    data = response_source()
    if record is not None:
        for name in HOME:
            data.families[1].pop(name, None)
        data.families[1].update(record)
    data.families[1].update(family)
    if family.get("famGroupID") == 8:
        data.family_groups[8] = "Inactive"
    snapshot, claim = prepare(data)
    if not worker:
        return promote(snapshot, claim, harness.campaign, harness.rings)
    with task_login(ServiceRole.WORKER, exact=True):
        return promote(snapshot, claim, harness.campaign, harness.rings)


def home(form):
    """The form's home address field."""
    return next(
        field
        for field in form["household"]["fields"]
        if field["name"] == "home_address"
    )


def answer(harness, change=None):
    """The Family opens the form, makes ``change`` to its answers and sends it."""
    with web_login():
        form = load_form(harness)
        answers = answers_for(form)
        if change is not None:
            change(answers["family"])
        send(harness, form, answers)
    return form


def moved(family):
    """The Family edits only its street line."""
    family["home_address"]["line1"] = "9 Elm Street"


# --- What ParishSoft's address reads as, in Python and in SQL ----------------


def sql(function, *values):
    """One of the migration's functions on JSON or text arguments."""
    marks = ",".join(["%s"] * len(values))
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {function}({marks})::text", values)
        (found,) = cursor.fetchone()
    return None if found is None else json.loads(found)


def agree(fields):
    """Both readings of ``fields``, and their comparison keys, are the same.

    The drawn address always compares as ParishSoft's own, so a Family that
    leaves it never makes a change.
    """
    found = source_address(fields)
    assert sql("stewardship_response_source_address_v1", json.dumps(fields)) == found, (
        fields
    )
    if found is None:
        return
    for value in (found, form_address(found)):
        key = sql(
            "stewardship_response_comparison_v1", "home_address", json.dumps(value)
        )
        assert key == dict(canonical_value(ValueKind.ADDRESS, value)), value
        assert key == dict(canonical_value(ValueKind.ADDRESS, found)), value


@pytest.mark.parametrize("name", sorted(ADDRESSES))
def test_sql_and_python_read_the_same_address(name):
    """Every sample of ``test_home_address`` reads alike in both."""
    agree(ADDRESSES[name][0])


def test_sql_and_python_agree_on_every_region_name_and_odd_text():
    """Each name and code the table has, in mixed case and with periods, and
    a few hundred random mixtures of the characters that matter."""
    for key in _us_region_keys():
        agree(
            {
                "primaryAddress1": "1 Main St",
                "primaryState": f" {key.title()}.",
                "primaryPostalCode": "402021234",
            }
        )
    pick = random.Random(3257)
    letters = (
        list("aAzZ09 -.,#&'\"\\{}[]")
        + [chr(code) for code in (1, 9, 10, 11, 13, 27, 28, 31, 127, 133, 160)]
        + list("ßſıİéσς́̈́   ​  　﻿😀")
        + ["KY", "Kentucky", "40202", "1234", "0000", "x" * 99]
    )
    for _ in range(400):
        agree(
            {
                name: pick.choice(
                    [None, "".join(pick.choices(letters, k=pick.randrange(6)))]
                )
                for name in HOME
                if pick.random() < 0.9
            }
        )


# --- The form ----------------------------------------------------------------


def test_a_family_that_leaves_its_address_proposes_nothing(live_response_service):
    """The form draws ParishSoft's address, with United States; sending it
    back, twice, makes no change, and the mailing address stays blank."""
    harness = live_response_service
    with web_login():
        form = load_form(harness)
        found = home(form)
        assert found["value"] == DRAWN
        assert (found["available"], found["changed"], found["incomplete"]) == (
            True,
            False,
            False,
        )
        mailing = form["household"]["fields"][1]
        assert (mailing["name"], mailing["available"]) == ("mailing_address", False)
        send(harness, form, answers_for(form))
        form = revisit(harness)
        assert home(form)["value"] == DRAWN and not home(form)["changed"]
        send(harness, form, answers_for(form))
    assert not ProposedChange.objects.exists()
    assert Submission.objects.count() == 2


@pytest.mark.parametrize("name", [n for n, row in ADDRESSES.items() if row[2]])
def test_an_untidy_address_left_alone_proposes_nothing(live_response_service, name):
    """Capitals, spaces, ZIP+4 and a state's name are no change by the Family."""
    record, _, _ = ADDRESSES[name]
    refresh(live_response_service, record)
    answer(live_response_service)
    assert not ProposedChange.objects.exists()


def test_an_address_retyped_in_other_capitals_is_no_change(live_response_service):
    """The server compares without case, and so does the form."""

    def shout(family):
        """The same address, typed in capitals."""
        family["home_address"] |= {"line1": "1 EXAMPLE STREET", "city": "TOWN"}

    answer(live_response_service, shout)
    assert not ProposedChange.objects.exists()


def test_an_edit_asks_staff_and_shows_them_the_old_address(live_response_service):
    """An edit is the same By hand change as before, now with ParishSoft's
    address beside it, which names no country since ParishSoft gives none."""
    harness = live_response_service
    answer(harness, moved)
    change = ProposedChange.objects.get()
    old = DRAWN | {"country": ""}
    assert (change.field, change.handling, change.execution, change.decision) == (
        "home_address",
        "manual",
        "pending",
        "unreviewed",
    )
    assert change.submitted_value == DRAWN | {"line1": "9 Elm Street"}
    assert change.baseline_value == change.current_value == old
    row = census_row(harness, change)
    assert (
        row["baseline"]
        == row["parishsoft_now"]
        == ("1 Example Street, Town, KY, 40000")
    )
    assert row["family_answer"] == "9 Elm Street, Town, KY, 40000, US"
    assert row["parishsoft_read"] and not row["already_held"]


def test_the_same_mailing_address_works_with_the_drawn_home(live_response_service):
    """ "Same as home" proposes only the mailing address, as ever."""

    def same(family):
        """The Family ticks the box and leaves its home address."""
        family["mailing_address"] = dict(family["home_address"])
        family["mailing_same_as_home"] = True

    harness = live_response_service
    answer(harness, same)
    change = ProposedChange.objects.get()
    assert (change.field, change.baseline_available) == ("mailing_address", False)
    with web_login():
        form = revisit(harness)
    assert form["household"]["mailing_same_as_home"] is True
    assert census_row(harness, change)["parishsoft_read"] is False


PARTIAL = {
    "no ZIP": {"primaryPostalCode": None},
    "no street": {"primaryAddress1": ""},
    "no state": {"primaryState": " "},
    "foreign": {
        "primaryCity": "Toronto",
        "primaryState": "Ontario",
        "primaryPostalCode": "M5V 2T6",
    },
    "too long": {"primaryAddress1": "x" * 201},
    "street only": {
        "primaryCity": None,
        "primaryState": None,
        "primaryPostalCode": None,
    },
    "a control character": {"primaryAddress1": "1 Main\x1fSt", "primaryState": "??"},
}


@pytest.mark.parametrize("name", sorted(PARTIAL))
def test_an_unusable_address_never_locks_a_family_out(live_response_service, name):
    """The form opens with what can be used; sent as drawn it names the parts
    to complete, on the page that has them, and completed it is accepted."""
    harness = live_response_service
    sample = response_source().families[1]
    record = {key: sample[key] for key in HOME if key in sample} | PARTIAL[name]
    refresh(harness, record)
    with web_login():
        form = load_form(harness)
        found = home(form)
        assert found["available"] and found["incomplete"]
        assert any(found["value"].values())
        refused = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers_for(form)},
        )
        assert refused.status_code == 422
        assert {field.rsplit(".", 1)[0] for field in refused.json()["fields"]} == {
            "family.home_address"
        }
        answers = answers_for(form)
        answers["family"]["home_address"] = address()
        send(harness, form, answers)
    change = ProposedChange.objects.get()
    assert change.baseline_value == source_address(record)
    assert change.baseline_value["country"] == ""


@pytest.mark.parametrize("record", [{}, {name: None for name in HOME}])
def test_a_family_without_an_address_types_one(live_response_service, record):
    """No address record is "not available"; a blank one is a known blank."""
    harness = live_response_service
    refresh(harness, record)
    form = answer(harness)
    assert home(form)["value"] == dict.fromkeys(DRAWN, "")
    assert home(form)["available"] is bool(record)
    assert not home(form)["incomplete"]
    assert not ProposedChange.objects.exists()
    with web_login():
        form = revisit(harness)
        answers = answers_for(form)
        answers["family"]["home_address"] = address()
        send(harness, form, answers)
    change = ProposedChange.objects.get()
    assert (change.baseline_available, change.baseline_value) == (bool(record), None)


# --- Refreshes ---------------------------------------------------------------


def test_an_address_changed_while_the_form_is_open_is_reviewed(live_response_service):
    """A refresh that changes the address returns the fresh form, as for any
    other field; one that only respells it does not."""
    harness = live_response_service
    with web_login():
        form = load_form(harness)
    refresh(harness, primaryCity=" TOWN ", primaryState="Kentucky")
    with web_login():
        send(harness, form, answers_for(form))
        form = revisit(harness)
        answers = answers_for(form)
        moved(answers["family"])
    refresh(harness, primaryAddress1="4 Oak Avenue")
    with web_login():
        stale = post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers},
        )
        assert stale.status_code == 409
        assert stale.json()["error"] == "review_required"
        fresh = stale.json()["form"]
        assert home(fresh)["value"]["line1"] == "4 Oak Avenue"
        send(harness, fresh, answers)
    change = ProposedChange.objects.get()
    assert change.baseline_value["line1"] == "4 Oak Avenue"


def test_a_refresh_reconciles_an_open_address_change(live_response_service):
    """ParishSoft respelled: nothing. At a third value: a Conflict. At the
    answer: no Conflict, and its row says ParishSoft already holds it. An
    inactive Family's, or no address record: the change is left alone."""
    harness = live_response_service
    answer(harness, moved)
    before = ProposedChange.objects.get()

    def after(record=None, **family):
        """The change after one refresh by the restricted worker login."""
        refresh(harness, record, worker=True, **family)
        return ProposedChange.objects.get()

    assert after(primaryState="Ky.", primaryCity="town").version == before.version
    found = after(primaryAddress1="4 Oak Avenue")
    assert (found.execution, found.current_value["line1"]) == (
        "conflict",
        "4 Oak Avenue",
    )
    assert found.baseline_value == before.baseline_value
    assert after({}).version == found.version
    assert after(famGroupID=8, primaryAddress1="5 Ash").version == found.version
    found = after(primaryAddress1="9 ELM STREET")
    assert found.execution == "pending"
    assert census_row(harness, found)["already_held"]
    with web_login():
        form = revisit(harness)
        assert not home(form)["changed"]
        send(harness, form, answers_for(form))
    assert ProposedChange.objects.get().execution == "pending"


# Each way ParishSoft holds an address Staff typed correctly and still reads
# apart from the Family's answer: the answer, ParishSoft's fields once typed,
# whether its row says ParishSoft already holds it, and the checks its mark
# gets. The last Family's primary address is its mailing one.
TYPED = {
    "a ZIP+4 of ParishSoft's own": (
        DRAWN | {"line1": "9 Elm Street"},
        {"primaryAddress1": "9 ELM STREET", "primaryZipPlus": "1234"},
        True,
        ["confirmed"],
    ),
    "another country": (
        address(
            line1="9 Elm Street",
            city="Toronto",
            region="Ontario",
            postal_code="M5V 2T6",
            country="CA",
        ),
        {
            "primaryAddress1": "9 Elm Street",
            "primaryCity": "Toronto",
            "primaryState": "Ontario",
            "primaryPostalCode": "M5V 2T6",
        },
        True,
        ["confirmed"],
    ),
    "the mailing address": (
        DRAWN | {"line1": "9 Elm Street"},
        {"primaryAddress1": "PO Box 99", "primaryZipPlus": "1234"},
        False,
        [],
    ),
}


def moved_to(harness, answer):
    """A Family asks for home address ``answer`` and a mailing PO box; its
    home address change, the harness and a Staff member."""

    def edit(answers):
        """The Family types both addresses."""
        answers["family"]["home_address"] = dict(answer)
        answers["family"]["mailing_address"] = DRAWN | {"line1": "PO Box 99"}

    harness, staff, rows = answered(harness, edit)
    return rows["home_address"], harness, staff


@pytest.mark.parametrize("over_conflict", [False, True], ids=["plain", "conflict"])
@pytest.mark.parametrize("name", sorted(TYPED))
def test_an_address_typed_before_its_mark_is_never_a_conflict(
    response_service, name, over_conflict
):
    """A refresh between Staff typing an accepted address and marking it
    compares as the check after the mark does: the change stays To enter by
    hand, also when it was accepted over an earlier Conflict, and the Family
    is not told that it awaits the parish."""
    answer, record, held, expected = TYPED[name]
    change, harness, staff = moved_to(response_service, answer)
    if over_conflict:
        refresh(harness, worker=True, primaryAddress1="4 Oak Avenue")
        assert fresh(change).execution == "conflict"
    decide(harness, staff, [fresh(change)], "accept")
    refresh(harness, worker=True, **record)
    found = fresh(change)
    assert (found.execution, found.decision) == ("pending", "approved")
    assert found.current_value["line1"] == record["primaryAddress1"]
    row = census_row(harness, found)
    assert (row["stage"], row["already_held"]) == (Stage.TO_ENTER_BY_HAND, held)
    with web_login():
        form = revisit(harness)
        assert home(form)["value"] == answer
        assert (home(form)["conflict"], home(form)["changed"]) == (False, not held)
        send(harness, form, answers_for(form))
    assert ProposedChange.objects.filter(field="home_address").count() == 1
    mark(harness, staff, [found])
    refresh(harness, worker=True, **record)
    assert checks(proposal=change) == expected


@pytest.mark.parametrize("name", sorted(TYPED))
def test_an_address_typed_wrong_is_a_conflict(response_service, name):
    """Any other difference still is: here the right address on the wrong
    street, which is neither of the Family's answers."""
    answer, record, _, _ = TYPED[name]
    change, harness, staff = moved_to(response_service, answer)
    decide(harness, staff, [change], "accept")
    refresh(harness, worker=True, **record | {"primaryAddress1": "90 Elm Street"})
    found = fresh(change)
    assert found.execution == "conflict"
    assert not census_row(harness, found)["already_held"]
    with web_login():
        assert home(revisit(harness))["conflict"]


def test_a_zip_plus_four_the_old_address_gains_is_no_conflict(response_service):
    """ParishSoft completing the old ZIP code did not change the address. A
    Family that asked only for a ZIP+4 is answered only by that one."""
    answer = DRAWN | {"postal_code": "40000-1234"}
    change, harness, _staff = moved_to(response_service, answer)
    for four, held in (("9999", False), ("1234", True)):
        refresh(harness, worker=True, primaryZipPlus=four)
        assert fresh(change).execution == "pending"
        assert census_row(harness, fresh(change))["already_held"] is held


def test_the_old_address_back_takes_an_approval_over_a_conflict(response_service):
    """A change of the country alone, which ParishSoft cannot hold: its old
    address back is also the answer by the refresh check's comparison, but
    the census guard then keeps no approval given over a Conflict. The
    refresh succeeds and the change goes back To review."""
    change, harness, staff = moved_to(response_service, DRAWN | {"country": "CA"})
    refresh(harness, worker=True, primaryAddress1="4 Oak Avenue")
    assert fresh(change).execution == "conflict"
    decide(harness, staff, [fresh(change)], "accept")
    refresh(harness, worker=True)
    found = fresh(change)
    assert (found.execution, found.decision) == ("pending", "unreviewed")
    assert census_row(harness, found)["already_held"]


# --- Answers and forms from before the change --------------------------------


def older(name):
    """``name``'s body as 0241's schema has it."""
    files = {
        "stewardship_response_household_source_v1": OLD_SOURCE,
        "stewardship_submission_effects_v1": "0238_testing_review_streams.sql",
        "stewardship_refresh_census_source_v1": "0138_published_refresh_conflicts.sql",
    }
    found = files[name]
    if not found.endswith(".sql"):
        return found
    text = (MIGRATIONS / found).read_text(encoding="utf-8")
    return re.search(
        rf"^CREATE OR REPLACE FUNCTION public\.{name}\(.*?^\$\$;", text, re.M | re.S
    )[0]


OLD_SOURCE = """
CREATE OR REPLACE FUNCTION public.stewardship_response_household_source_v1(
    input_snapshot uuid, input_family uuid, input_key text, input_field text)
    RETURNS jsonb LANGUAGE sql STABLE
    SET search_path TO pg_catalog, public, pg_temp
AS $$
    SELECT jsonb_build_object('available',false,'value',NULL)
    FROM public.stewardship_snapshot_family membership
    JOIN public.stewardship_family_campaign family
      ON membership.source_key=family.family_duid::text
    WHERE membership.snapshot_id=stewardship_response_household_source_v1.input_snapshot
      AND family.id=stewardship_response_household_source_v1.input_family
      AND family.family_duid::text=stewardship_response_household_source_v1.input_key
      AND stewardship_response_household_source_v1.input_field IN (
        'home_address','mailing_address','email_opt_out')
$$;"""


@pytest.fixture
def before_the_change(monkeypatch):
    """0241's schema and the projection of its release; calling it upgrades."""
    from parishkit.stewardship.responses import baselines, inputs, validation
    from parishkit.stewardship.responses.merge import KnownValue

    names = (
        "stewardship_response_household_source_v1",
        "stewardship_submission_effects_v1",
        "stewardship_refresh_census_source_v1",
    )
    with connection.cursor() as cursor:
        for name in names:
            cursor.execute(older(name))
        cursor.execute(
            "DROP FUNCTION public.stewardship_response_source_address_v1(jsonb)"
        )
    monkeypatch.setattr(inputs, "family_field_value", lambda *_: KnownValue(False))
    for module in (baselines, inputs, validation):
        monkeypatch.setattr(module, "PROJECTION_VERSION", "family-inputs-v10")
    done = []

    def upgrade():
        """Install 0242 itself and 0243 (#3273), which replaces its household
        source, then the newest body of each function a later file replaces
        again, and run this release's code."""
        done.append(True)
        monkeypatch.undo()
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(PREFILL)
            cursor.execute(
                (MIGRATIONS / "0243_email_opt_out_prefill.sql").read_text(
                    encoding="utf-8"
                )
            )
            for name in names:
                cursor.execute(definition_before("9999", name))

    yield upgrade
    if not done:
        upgrade()


def test_an_earlier_answer_keeps_its_baseline_and_resubmits(
    live_response_service, before_the_change
):
    """An address typed before the upgrade keeps "not available" as its old
    value, is never made a Conflict by ParishSoft's now being read, and stays
    the Family's answer until the Family edits it."""
    harness = live_response_service
    with web_login():
        form = load_form(harness)
        assert not home(form)["available"]
        answers = answers_for(form)
        answers["family"]["home_address"] = address()
        send(harness, form, answers)
    stored = Submission.objects.values().get()
    before_the_change()
    assert Submission.objects.values().get() == stored
    with web_login():
        form = revisit(harness)
        assert home(form)["value"] == address()
        assert home(form)["changed"] and not home(form)["conflict"]
        send(harness, form, answers_for(form))
    refresh(harness, primaryCity="Other Town", worker=True)
    change = ProposedChange.objects.get()
    assert (change.baseline_available, change.baseline_value) == (False, None)
    assert (change.execution, change.current_value["city"]) == ("pending", "Other Town")
    with web_login():
        form = revisit(harness)
        answers = answers_for(form)
        moved(answers["family"])
        send(harness, form, answers)
    old, new = ProposedChange.objects.order_by("created_at")
    assert (old.execution, old.superseded_by_id) == ("superseded", new.pk)
    assert (new.execution, new.baseline_value["city"]) == ("pending", "Other Town")


def test_an_earlier_answer_staff_entered_no_longer_awaits_them(
    response_service, before_the_change
):
    """Accepted and typed into ParishSoft after the upgrade, it reads as the
    Family's update, not as awaiting the parish, until the refresh confirms
    it; then the form shows ParishSoft's."""
    answer = DRAWN | {"line1": "9 Elm Street"}
    change, harness, staff = moved_to(response_service, answer)
    assert not change.baseline_available
    before_the_change()
    mark(harness, staff, [change])
    for _ in range(2):
        with web_login():
            form = revisit(harness)
        assert home(form)["value"] == answer
        assert home(form)["changed"] and not home(form)["conflict"]
        refresh(harness, worker=True)
    refresh(harness, worker=True, primaryAddress1="9 Elm Street")
    assert checks(proposal=change)[-1] == "confirmed"
    with web_login():
        form = revisit(harness)
    assert home(form)["value"] == answer and not home(form)["changed"]


def test_a_form_open_across_the_upgrade_is_reloaded_and_submits(
    live_response_service, before_the_change
):
    """Its Submit is refused with ``reload_required``, never an error page;
    the fresh form takes the same edits (the page keeps them, as
    ``test_family_response.py`` shows)."""
    harness = live_response_service
    with web_login():
        form = load_form(harness)
    answers = answers_for(form)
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
        fresh = load_form(harness)
        merged = answers_for(fresh)
        merged["members"]["3"]["first_name"] = "Edited before"
        send(harness, fresh, merged)
    assert ProposedChange.objects.get().submitted_value == "Edited before"
    assert (
        FamilyFormBaseline.objects.get(pk=fresh["baseline"]).projection_version
        == PROJECTION_VERSION
    )


# --- The guards and the file's own check -------------------------------------


@pytest.mark.parametrize(
    "forged",
    [
        {"baseline_value": address(), "current_value": address()},
        {"baseline_value": DRAWN, "current_value": DRAWN},
        {
            "baseline_available": False,
            "baseline_value": None,
            "current_available": False,
            "current_value": None,
        },
    ],
    ids=["another address", "an invented country", "unavailable"],
)
def test_sql_refuses_an_old_value_that_is_not_parishsofts(
    live_response_service, monkeypatch, forged
):
    """The database reads ParishSoft's address itself: no other old value is
    stored, not even the same address with a country ParishSoft never gave."""
    form, answers = form_and_answers(live_response_service)
    moved(answers["family"])
    create = ProposedChange.objects.create
    monkeypatch.setattr(
        ProposedChange.objects, "create", lambda **row: create(**(row | forged))
    )
    with web_login(), pytest.raises(IntegrityError, match="validation source"):
        submit(live_response_service, form, answers)
    assert not ProposedChange.objects.exists()


@pytest.mark.parametrize(
    "name",
    [
        "stewardship_response_household_source_v1",
        "stewardship_submission_effects_v1",
        "stewardship_refresh_census_source_v1",
        "comparison",
        "definer",
        "search path",
    ],
)
def test_the_migrations_check_refuses_a_stale_function(name):
    """0242's DO block passes on the installed schema, and fails over each
    older body or one that changed its rights."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", PREFILL, re.M | re.S)[0]
    check = re.search(r"^DO \$check\$.*?^\$check\$;", PREFILL, re.M | re.S)[0]
    compare = re.search(
        r"^CREATE OR REPLACE FUNCTION public\.stewardship_response_comparison_v1\("
        r".*?^\$\$;",
        PREFILL,
        re.M | re.S,
    )[0]
    stale = {
        "comparison": compare.replace('{"country":"us"}', "{}"),
        "definer": "ALTER FUNCTION public.stewardship_submission_effects_v1()"
        " SECURITY DEFINER",
        "search path": compare.replace("pg_catalog, public, pg_temp", "public", 1),
    }
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(stale.get(name) or older(name))
        with (
            pytest.raises(DatabaseError, match="Migration 0242"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
