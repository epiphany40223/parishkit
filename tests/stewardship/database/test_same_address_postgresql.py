"""A home address typed another way is the same address (#4361, migration 0301).

A refresh fails whole when the check's guard refuses a Confirmed, so Python's
comparison and SQL's must agree on every address: they are asked for the same key
of many. The rest are real steps: submits and marks on the web login, refreshes on
the worker login, whose guard compares for itself. For rows of the release before,
its guard and its comparison are put back.
"""

import json
import random
import re
from contextlib import contextmanager
from pathlib import Path

import pytest
from django.db import DatabaseError, connection, transaction

from parishkit.stewardship.campaigns.work_locks import work_transaction
from parishkit.stewardship.pipeline import Stage
from parishkit.stewardship.responses import home_address, refresh_checks
from parishkit.stewardship.responses.home_address import (
    READINGS,
    SAME_WORDS,
    address_key,
    answer_key,
    place_key,
)
from parishkit.stewardship.responses.merge import KnownValue
from parishkit.stewardship.responses.models import ProposedChange, Submission
from parishkit.stewardship.source.families import PreparedPromotion
from parishkit.stewardship.source.models import SourceCurrent
from parishkit.stewardship.workflows.models import RefreshCheck

from ..test_home_address import OTHER, SAME
from .earlier_guards import definition_before
from .response_builders import answers_for
from .role_grants import web_login
from .test_census_pipeline_review_postgresql import decide, mark
from .test_census_review_postgresql import fresh
from .test_home_address_prefill_postgresql import (
    ABROAD,
    CANADA,
    DRAWN,
    choose,
    home,
    homes,
    moved_to,
    refresh,
    visit,
)
from .test_member_requests_postgresql import revisit, send
from .test_published_refresh_postgresql import quick
from .test_refresh_checks_postgresql import (
    census_row,
    checks,
    started,  # noqa: F401 (a fixture)
)

# Without the start row, a refresh records no Unchanged.
pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.usefixtures("started"),
]

GUARD = "stewardship_refresh_check_guard_v1"
PLACE = "stewardship_refresh_address_place_v1"
HOLDS = "stewardship_refresh_address_holds_v1"
FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0301_same_address.sql"
).read_text(encoding="utf-8")
# The Family's answer, as the form sends it, and ParishSoft's fields once Staff
# typed it their own way.
ANSWER = DRAWN | {"line1": "9 Elm Street", "line2": "Apt 4", "city": "St. Town"}
TYPED = {
    "primaryAddress1": "9 Elm St., #4",
    "primaryAddress2": "",
    "primaryCity": "Saint Town",
}


# --- One rule in two languages ------------------------------------------------


def asked(function, *values):
    """A function's answer for JSON values and booleans."""
    marks = ",".join("%s" if type(one) is bool else "%s::jsonb" for one in values)
    sent = [one if type(one) is bool else json.dumps(one) for one in values]
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT public.{function}({marks})", sent)
        return cursor.fetchone()[0]


def agree(value):
    """Both languages read ``value`` as the same place."""
    key = place_key(value)
    found = asked(PLACE, value)
    if key is None:
        assert found is None
        return
    names = ("street", "city", "region", "postal_code", "country")
    assert json.loads(found) == dict(zip(names, key, strict=True)), value


def generated(count):
    """Addresses made of the words and characters that matter, and odd ones."""
    pick = random.Random(4361)
    words = " ".join(SAME_WORDS).split()
    words += ["Oak", "O'Brien", "José", "Jose\u0301", "Łódź", "Straße", "İzmir", "ςσ"]
    words += ["4", "4B", "12", "1/2", "1.5", "1,200", "12-4", "#4", "4.", ".4", "Apt.4"]
    words += ["P.O.", "N.E.", "St..4", "#", "##", ".", ",", "..", "\\1", "Suite", "%s"]
    gaps = [" "] * 8 + ["", ",", ", ", ".", ". ", "  ", "\t", "\n", "\r\n", "\x0b"]
    gaps += ["\x1c", "\x1f", "\x85", "\u00a0", "\u1680", "\u180e", "\u2003", "\u200b"]
    gaps += ["\u2028", "\u2029", "\u202f", "\u205f", "\u3000", "\ufeff"]

    def text(most):
        """Some words in some case, with some space around and between."""
        found = pick.choice(["", "", " ", "\u00a0"])
        for _ in range(pick.randint(0, most)):
            word = pick.choice(words)
            found += pick.choice([word, word.upper(), word.title()]) + pick.choice(gaps)
        return found

    for _ in range(count):
        yield {
            "line1": text(6),
            "line2": text(3),
            "city": text(3),
            "region": pick.choice(["KY", "ky", "ON", "Ontario", ""]),
            "postal_code": pick.choice(["40202", "40202-1234", "M5V 2T6", ""]),
            "country": pick.choice(["", "US", "CA"]),
        }


def test_python_and_sql_read_every_address_alike():
    """The samples, by hand and by the hundred, and no address at all."""
    for pair in (*SAME.values(), *OTHER.values()):
        for value in pair:
            agree(value)
    for value in generated(600):
        agree(value)
    agree(None)
    agree(dict.fromkeys(DRAWN, ""))


def respelled(value):
    """``value`` with each word of its first line in the list's other spelling."""
    others = {line.split()[0]: line.split()[1] for line in SAME_WORDS}
    words = value["line1"].casefold().split(" ")
    line = " ".join(others.get(READINGS.get(word), word) for word in words)
    return value | {"line1": line}


def test_python_and_sql_choose_the_same_comparison():
    """With a known and an unknown old value, a respelled one among them."""
    pick = random.Random(301)
    samples = [value for pair in (*SAME.values(), *OTHER.values()) for value in pair]
    triples = [(one, two, one) for one, two in (*SAME.values(), *OTHER.values())]
    triples += [(two, two, one) for one, two in SAME.values()]
    triples += [tuple(pick.choices([*samples, None], k=3)) for _ in range(300)]
    for value in generated(60):
        other = respelled(value)
        suffix = value | {"postal_code": "40202-9999"}
        triples += [(value, other, value), (other, value, None), (other, suffix, value)]
    answers = set()
    for observed, carried, old in triples:
        for known in (True, False):
            baseline = KnownValue(known, old if known else None)
            key = answer_key(baseline, carried)
            expected = key(observed) == key(carried)
            found = asked(HOLDS, observed, carried, known, old)
            assert found is expected, (observed, carried, baseline)
            answers.add((key is place_key, expected))
    assert len(answers) == 4


# --- The refresh --------------------------------------------------------------


@contextmanager
def before_0301(monkeypatch):
    """The refresh, and the guard of its checks, of the release before 0301."""
    with connection.cursor() as cursor:
        cursor.execute(definition_before("0301", GUARD))
    try:
        with monkeypatch.context() as earlier:
            earlier.setattr(home_address, "place_key", address_key)
            yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute(definition_before("9999", GUARD))


SPELLINGS = {
    "one line": TYPED,
    "two lines": TYPED | {"primaryAddress1": "9 ELM ST", "primaryAddress2": "Unit 4"},
    "a bare number": TYPED | {"primaryAddress1": "9 Elm St", "primaryAddress2": "4"},
    "a ZIP+4 too": TYPED | {"primaryZipPlus": "1234"},
}


@pytest.mark.parametrize("name", sorted(SPELLINGS))
def test_a_right_address_typed_another_way_is_confirmed(response_service, name):
    """The row says before the mark that ParishSoft holds it, never Conflict."""
    change, harness, staff = moved_to(response_service, ANSWER)
    decide(harness, staff, [change], "accept")
    refresh(harness, worker=True, **SPELLINGS[name])
    found = fresh(change)
    assert (found.execution, found.decision) == ("pending", "approved")
    assert census_row(harness, found)["already_held"]
    mark(harness, staff, [found])
    refresh(harness, worker=True, **SPELLINGS[name])
    assert checks(proposal=change) == ["confirmed"]
    row = census_row(harness, change)
    assert row["stage"] == Stage.CONFIRMED
    # What is stored and shown is what was typed.
    assert row["parishsoft_now"].startswith(SPELLINGS[name]["primaryAddress1"])


@pytest.mark.parametrize(
    "wrong",
    [
        {"primaryAddress1": "9 Elm St., #5"},
        {"primaryAddress1": "94 Elm St"},
        {"primaryAddress1": "9 Elm Ave #4"},
        {"primaryPostalCode": "40001"},
    ],
)
def test_another_place_is_never_confirmed(response_service, wrong):
    """One figure off is another home."""
    change, harness, staff = moved_to(response_service, ANSWER)
    mark(harness, staff, [change])
    refresh(harness, worker=True, **TYPED | wrong)
    assert checks(proposal=change) == ["unchanged"]


@pytest.mark.parametrize("update", ["full", "quick"])
def test_an_entry_not_seen_for_its_spelling_is_confirmed_by_itself(
    response_service,
    monkeypatch,
    update,
):
    """Not seen under the release before; the first refresh after the upgrade, with
    the same data and nothing done by anybody, confirms it."""
    change, harness, staff = moved_to(response_service, ANSWER)
    mark(harness, staff, [change])
    with before_0301(monkeypatch):
        refresh(harness, worker=True, **TYPED)
        refresh(harness, worker=True, **TYPED)
        assert checks(proposal=change) == ["unchanged", "unchanged"]
        assert census_row(harness, change)["not_seen"]
    if update == "full":
        refresh(harness, worker=True, **TYPED)
    else:
        # ``quick``'s Family has ZIP code and state of its own.
        there = {"primaryState": "KY", "primaryPostalCode": "40000"}
        quick(harness, worker=True, family=TYPED | there)
    assert checks(proposal=change) == ["unchanged", "unchanged", "confirmed"]
    row = census_row(harness, change)
    assert row["stage"] == Stage.CONFIRMED and not row["not_seen"]


def test_a_quick_update_with_the_same_data_is_not_skipped(
    response_service, monkeypatch
):
    """A quick update that finds nothing new skips its promotion only when no check
    is owed: the entry's Confirmed is."""
    change, harness, staff = moved_to(response_service, ANSWER)
    mark(harness, staff, [change])
    with before_0301(monkeypatch):
        refresh(harness, worker=True, **TYPED)
    snapshot = SourceCurrent.objects.get(singleton=True).snapshot
    corpus = PreparedPromotion.of(snapshot).corpus
    with work_transaction():
        assert not refresh_checks.refresh_checks_current(
            snapshot, corpus, campaign_id=harness.campaign.pk
        )


def test_a_conflict_over_a_spelling_ends_by_itself(response_service, monkeypatch):
    """An open change that the release before made a Conflict leaves it at the next
    refresh, with ParishSoft's value the same; one over another place stays."""
    change, harness, staff = moved_to(response_service, ANSWER)
    decide(harness, staff, [change], "accept")
    with before_0301(monkeypatch):
        refresh(harness, worker=True, **TYPED)
        assert fresh(change).execution == "conflict"
    refresh(harness, worker=True, **TYPED)
    found = fresh(change)
    assert (found.execution, found.decision) == ("pending", "approved")
    assert census_row(harness, found)["stage"] == Stage.TO_ENTER_BY_HAND
    # Settled: the next refresh writes nothing.
    refresh(harness, worker=True, **TYPED)
    assert fresh(change).version == found.version
    refresh(harness, worker=True, **TYPED | {"primaryAddress1": "9 Elm St #5"})
    wrong = fresh(change)
    assert wrong.execution == "conflict"
    refresh(harness, worker=True, **TYPED | {"primaryAddress1": "9 Elm St #5"})
    assert fresh(change).version == wrong.version


def test_the_old_address_respelled_is_no_conflict(response_service):
    """Somebody tidied ParishSoft's old address while the change waits."""
    change, harness, staff = moved_to(response_service, ANSWER)
    decide(harness, staff, [change], "accept")
    refresh(harness, worker=True, primaryAddress1="1 Example St.")
    found = fresh(change)
    assert (found.execution, found.decision) == ("pending", "approved")
    assert not census_row(harness, found)["already_held"]


@pytest.mark.parametrize(
    ("typed", "decision"),
    [(TYPED, "approved"), ({"primaryAddress1": "1 Example St."}, "unreviewed")],
    ids=["the answer", "the old address"],
)
def test_an_approval_given_over_a_conflict(response_service, typed, decision):
    """ParishSoft then gets the answer, which keeps the approval, or its old address
    back, which asks for another; each in a spelling of its own. A step the guard
    refused would fail the whole refresh."""
    change, harness, staff = moved_to(response_service, ANSWER)
    refresh(harness, worker=True, primaryAddress1="4 Pine Ave")
    assert fresh(change).execution == "conflict"
    decide(harness, staff, [fresh(change)], "accept")
    refresh(harness, worker=True, **typed)
    found = fresh(change)
    assert (found.execution, found.decision) == ("pending", decision)


@pytest.mark.parametrize("stage", ["entered", "confirmed"])
def test_a_family_abroad_gives_its_country_once(response_service, stage):
    """ParishSoft has its address in Staff's spelling and cannot hold the country:
    the form keeps the Family's own, asks for nothing, and leaving it makes no
    change, which the database's check of each response admits."""
    change, harness, staff = moved_to(response_service, CANADA)
    mark(harness, staff, [change])
    typed = ABROAD | {"primaryAddress1": "9 Elm St."}
    if stage == "confirmed":
        refresh(harness, typed, worker=True)
        assert checks(proposal=change) == ["confirmed"]
    for _ in range(2):
        drawn = visit(harness)
        assert drawn["value"] == CANADA and not drawn["incomplete"]
        assert not drawn["conflict"]
        assert drawn["changed"] is (stage == "entered")
    assert len(homes()) == 1
    # Another country is a new answer, To review.
    visit(harness, choose("GB"))
    _, new = homes()
    assert (new.decision, new.execution) == ("unreviewed", "pending")


def test_a_familys_own_change_of_spelling_is_reviewed_and_checked_exactly(
    response_service,
):
    """ "Street" to "St": To review as ever, and only that spelling confirms it,
    not the address ParishSoft had all along."""
    respelled = DRAWN | {"line1": "1 Example St"}
    change, harness, staff = moved_to(response_service, respelled)
    assert (change.execution, change.decision) == ("pending", "unreviewed")
    row = census_row(harness, change)
    assert row["stage"] == Stage.TO_REVIEW and not row["already_held"]
    mark(harness, staff, [change])
    refresh(harness, worker=True)
    refresh(harness, worker=True)
    assert checks(proposal=change) == ["unchanged", "unchanged"]
    assert census_row(harness, change)["not_seen"]
    refresh(harness, worker=True, primaryAddress1="1 EXAMPLE ST")
    assert checks(proposal=change)[-1] == "confirmed"


# --- In the middle of an update -----------------------------------------------


def test_the_release_before_still_refreshes(response_service, monkeypatch):
    """Its worker calls the spelling Unchanged, which the new guard admits: a check
    that is refused would fail the whole refresh. This release then confirms."""
    change, harness, staff = moved_to(response_service, ANSWER)
    mark(harness, staff, [change])
    with monkeypatch.context() as earlier:
        earlier.setattr(home_address, "place_key", address_key)
        refresh(harness, worker=True, **TYPED)
    assert checks(proposal=change) == ["unchanged"]
    refresh(harness, worker=True, **TYPED)
    assert checks(proposal=change) == ["unchanged", "confirmed"]


@pytest.mark.parametrize(
    ("outcome", "typed"),
    [
        # Another home, the exact address, and neither value of an address.
        ("confirmed", TYPED | {"primaryAddress1": "9 Elm St #5"}),
        ("unchanged", TYPED | {"primaryAddress1": "9 Elm Street"}),
        ("entered_incorrectly", TYPED),
    ],
)
def test_the_guard_refuses_a_wrong_answer(
    response_service, monkeypatch, outcome, typed
):
    """The guard compares for itself."""
    if outcome == "unchanged":
        typed = typed | {"primaryAddress2": "Apt 4", "primaryCity": "St. Town"}
    change, harness, staff = moved_to(response_service, ANSWER)
    mark(harness, staff, [change])
    change = fresh(change)
    real = refresh_checks._checks

    def forged(*args, **kwargs):
        """What the refresh found, with another outcome."""
        for check in real(*args, **kwargs):
            check.outcome = outcome
            yield check

    monkeypatch.setattr(refresh_checks, "_checks", forged)
    with pytest.raises(DatabaseError, match="differs from its evidence"):
        refresh(harness, worker=True, **typed)
    assert not RefreshCheck.objects.exists()


@pytest.mark.parametrize("upgraded", [False, True], ids=["same release", "upgraded"])
def test_a_form_open_while_the_entry_is_confirmed_is_accepted(
    response_service, monkeypatch, upgraded
):
    """The form was drawn with the Family's spelling, by this release or the one
    before; ParishSoft's then confirms it. Sending the form back is accepted and
    asks Staff for nothing."""
    change, harness, staff = moved_to(response_service, ANSWER)
    mark(harness, staff, [change])
    if upgraded:
        with before_0301(monkeypatch):
            refresh(harness, worker=True, **TYPED)
            with web_login():
                form = revisit(harness)
    else:
        with web_login():
            form = revisit(harness)
    assert home(form)["value"] == ANSWER
    refresh(harness, worker=True, **TYPED)
    assert checks(proposal=change)[-1] == "confirmed"
    with web_login():
        send(harness, form, answers_for(form))
        drawn = home(revisit(harness))
    assert ProposedChange.objects.filter(field="home_address").count() == 1
    assert Submission.objects.count() == 2
    assert (drawn["changed"], drawn["conflict"]) == (False, False)
    assert drawn["value"]["line1"] == TYPED["primaryAddress1"]


# --- The frozen file ----------------------------------------------------------

CREATED = {
    "stewardship_refresh_address_words_v1": "text",
    PLACE: "jsonb",
    HOLDS: "jsonb,jsonb,boolean,jsonb",
}


def test_the_file_installs_over_the_earlier_guard_and_keeps_its_rights():
    """Run whole on a database that has the state before it."""
    rights = (
        "SELECT p.proowner, p.proacl::text, p.proconfig, p.prosecdef, p.provolatile"
        " FROM pg_proc p WHERE p.proname=%s"
    )
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(definition_before("0301", GUARD))
        for name, arguments in CREATED.items():
            cursor.execute(f"DROP FUNCTION public.{name}({arguments})")
        cursor.execute(rights, [GUARD])
        before = cursor.fetchall()
        cursor.execute(FROZEN)
        cursor.execute(rights, [GUARD])
        assert cursor.fetchall() == before and len(before) == 1
        transaction.set_rollback(True)


STALE = {
    "the earlier guard": (definition_before("0301", GUARD), "guard is not installed"),
    "a guard with other rights": (
        f"ALTER FUNCTION public.{GUARD}() SECURITY DEFINER",
        "lost or changed its owner",
    ),
    "a trigger turned off": (
        "ALTER TABLE public.stewardship_refresh_check"
        " DISABLE TRIGGER stewardship_refresh_check_guard",
        "guard is not installed",
    ),
    "a comparison with other rights": (
        f"ALTER FUNCTION public.{HOLDS}({CREATED[HOLDS]}) SECURITY DEFINER",
        "comparison of a home address",
    ),
    "another list of words": (
        definition_before("0302", "stewardship_refresh_address_words_v1").replace(
            "('st street saint')", "('st street')"
        ),
        "comparison of a home address",
    ),
    "another exact key": (
        "CREATE OR REPLACE FUNCTION public.stewardship_refresh_address_key_v1("
        "input_value jsonb) RETURNS text LANGUAGE sql IMMUTABLE"
        " AS 'SELECT NULL::text'",
        "gives a wrong answer",
    ),
    "no comparison": (
        f"DROP FUNCTION public.{PLACE}(jsonb)",
        "comparison of a home address",
    ),
}


@pytest.mark.parametrize("stale", STALE)
def test_the_closing_check_refuses_a_stale_install(stale):
    """It passes on what the file installs and refuses each other state."""
    record = re.search(r"^SELECT set_config\(.*?\), true\);", FROZEN, re.M | re.S)[0]
    check = FROZEN[FROZEN.index("DO $check$") :]
    statement, message = STALE[stale]
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(definition_before("0302", GUARD))
        cursor.execute(record)
        cursor.execute(check)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0301: .*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(check)
        transaction.set_rollback(True)
