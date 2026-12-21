"""Each card's answer, kept for the Family's later visit (#3319, #3376).

The submit stores how each card was answered, All correct (``ok``) or Change
details (``edit``), beside the response (migration 0247), and the next form
starts with those answers. All correct does not carry over once the facts it
confirmed changed. The HTTP requests run on the restricted web login.
"""

from pathlib import Path
from uuid import uuid4

import pytest
from django.db import DatabaseError, IntegrityError, connection, transaction

from parishkit.stewardship.responses import card_answers
from parishkit.stewardship.responses.inputs import FormInputsUnavailable
from parishkit.stewardship.responses.models import ProposedChange, Submission

from ..census_factory import address
from .response_builders import (
    activate_response_service,
    answers_for,
    configure,
    load_form,
    ministry_source,
    post,
    start,
)
from .role_grants import web_login
from .source_builders import prepare, promote
from .test_ministry_responses_postgresql import revisit

pytestmark = pytest.mark.django_db(transaction=True)

FROZEN = (
    Path(__file__).resolve().parents[3]
    / "src/parishkit/stewardship/schema/migrations/0247_card_answers.sql"
)
NONE = {"members": {}, "ministries": {}}
BOTH = {"members": {"3": "ok"}, "ministries": {"3": "ok"}}


def send(harness, form, answers, **cards):
    """Submit ``answers``; ``card_answers`` is in the request only when given."""
    with web_login():
        return post(
            harness.client,
            "/family/submit",
            {"baseline": form["baseline"], "answers": answers} | cards,
        )


def submit(harness, form, change=None, **cards):
    """An accepted response with the form's own answers, then ``change``d."""
    answers = answers_for(form)
    if change:
        change(answers)
    result = send(harness, form, answers, **cards)
    assert result.status_code == 200, result.content
    return Submission.objects.order_by("-family_version").first()


def carried(harness):
    """The card answers the Family's next form starts with."""
    with web_login():
        return revisit(harness)["card_answers"]


def refresh(harness, *, roster=None, family=None, **member):
    """Promote a source where Member 3's record has ``member``'s values and
    the Ministries in ``roster`` (its one current Ministry, 4, when None), and
    Family 1's the values of ``family``."""
    data = ministry_source()
    data.members[3].update(member)
    data.families[1].update(family or {})
    if roster is not None:
        (membership,) = data.ministry_type_memberships[4]["membership"]
        for ministry in (4, 9):
            data.ministry_type_memberships[ministry]["membership"] = (
                [dict(membership)] if ministry in roster else []
            )
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)


@pytest.mark.parametrize("live", [False, True])
def test_the_answers_are_stored_and_start_the_next_form(response_service, live):
    """Stored exactly, outside the answers, and drawn at the next visit, in a
    rehearsal as in Production."""
    harness = response_service
    form = start(harness)
    assert form["card_answers"] == NONE
    if live:
        harness = activate_response_service(harness)
        form = load_form(harness)
    cards = {"members": {"3": "ok"}, "ministries": {"3": "edit"}, "household": "ok"}
    response = submit(harness, form, card_answers=cards)
    assert response.card_answers == cards
    assert "card_answers" not in response.answers
    assert carried(harness) == cards


def test_a_form_that_sends_none_is_accepted(response_service):
    """A form open across the upgrade stores NULL; a missing card is accepted."""
    harness = response_service
    assert submit(harness, start(harness)).card_answers is None
    assert carried(harness) == NONE
    form = load_form(harness)
    assert submit(harness, form, card_answers=NONE).card_answers == NONE
    assert carried(harness) == NONE


FORGED_CARDS = [
    None,
    [],
    "ok",
    {},
    {"members": {}},
    NONE | {"family": {}},
    NONE | {"members": ["3"]},
    NONE | {"members": None},
    NONE | {"members": {"3": "yes"}},
    NONE | {"members": {"3": ""}},
    NONE | {"members": {"3": None}},
    NONE | {"members": {"3": ["ok"]}},
    NONE | {"members": {"3": {"ok": 1}}},
    NONE | {"members": {"999": "ok"}},
    NONE | {"ministries": {"999": "ok"}},
    NONE | {"household": None},
    NONE | {"household": {"3": "ok"}},
]


def test_a_forged_answer_is_refused(response_service):
    """Refused as other malformed input is: no response, no server error, and
    the Family may submit again, here from the form every forgery was sent with."""
    harness = response_service
    form = start(harness)
    for cards in FORGED_CARDS:
        result = send(harness, form, answers_for(form), card_answers=cards)
        assert result.status_code == 422, (cards, result.content)
        assert result.json()["error"] == "validation", cards
        assert not Submission.objects.exists(), cards
    assert submit(harness, form, card_answers=BOTH).card_answers == BOTH


@pytest.mark.parametrize("group", ["members", "ministries"])
@pytest.mark.parametrize("who", ["moved", "proposed"])
def test_a_member_without_a_card_has_no_answer(response_service, group, who):
    """A Member who moved out, or one being added, has no card to answer."""
    harness = response_service
    form = start(harness)
    answers = answers_for(form)
    key = "3"
    if who == "moved":
        answers["members"]["3"] = {"moved_household": True, "confirmed": True}
        del answers["ministries"]["members"]["3"]
    else:
        key = str(uuid4())
        answers["proposed_members"][key] = answers["members"]["3"] | {
            "first_name": "New"
        }
        answers["ministries"]["proposed_members"][key] = {"join": []}
    forged = NONE | {group: {key: "ok"}}
    assert send(harness, form, answers, card_answers=forged).status_code == 422
    assert not Submission.objects.exists()
    assert send(harness, form, answers, card_answers=NONE).status_code == 200
    assert carried(harness) == NONE


def test_a_move_made_since_leaves_no_answer(response_service):
    """The answers of a Member who then moved out are not drawn."""
    harness = response_service
    submit(harness, start(harness), card_answers=BOTH)

    def moves(answers):
        answers["members"]["3"] = {"moved_household": True, "confirmed": True}
        answers["ministries"]["members"].pop("3", None)

    with web_login():
        form = revisit(harness)
    submit(harness, form, moves, card_answers=NONE)
    assert carried(harness) == NONE


@pytest.mark.parametrize("answer", ["ok", "edit"])
def test_a_parishsoft_change_asks_all_correct_again(response_service, answer):
    """All correct confirmed other details; Change details always carries over."""
    harness = response_service
    cards = {"members": {"3": answer}, "ministries": {"3": "ok"}}
    submit(harness, start(harness), card_answers=cards)
    refresh(harness, nickName="Changed")
    kept = {} if answer == "ok" else {"3": "edit"}
    assert carried(harness) == {"members": kept, "ministries": {"3": "ok"}}


def test_the_familys_own_change_is_no_change_once_in_parishsoft(response_service):
    """ParishSoft then holds what the Family entered, as it writes it."""
    harness = response_service

    def changes(answers):
        answers["members"]["3"] |= {
            "first_name": "Requested",
            "email": "two@example.org, one@example.org",
            "mobile_phone": "(502) 555-0100",
            "birth_date": "unknown",
        }

    response = submit(harness, start(harness), changes, card_answers=BOTH)
    assert ProposedChange.objects.filter(submission=response).exists()
    assert carried(harness) == BOTH
    refresh(
        harness,
        firstName="Requested",
        emailAddress="Two@example.org;one@example.org",
        mobilePhone="502-555-0100",
    )
    assert carried(harness) == BOTH
    # ParishSoft's other value for a field the Family changed is not drawn: the
    # card still shows what the Family submitted.
    refresh(harness, firstName="Third")
    assert carried(harness) == BOTH
    # A value the Family left alone is another matter.
    refresh(harness, firstName="Requested", nickName="Another")
    assert carried(harness) == {"members": {}, "ministries": {"3": "ok"}}


@pytest.mark.parametrize("action", ["ignore", "edit"])
def test_a_staff_decision_against_the_family_asks_again(response_service, action):
    """An Ignored change draws ParishSoft's value, and an edited one the
    reviewer's, not the one confirmed: a Member's and the household's."""
    from .test_census_pipeline_review_postgresql import decide, prepared

    harness, _, staff, rows = prepared(response_service)
    with web_login():
        form = revisit(harness)
    cards = BOTH | {"household": "ok"}
    submit(harness, form, card_answers=cards)
    assert carried(harness) == cards
    for field, card, edited in (
        ("first_name", "members", "Corrected"),
        ("home_address", "household", address(line1="9 Census Way", line2="Apt 2")),
    ):
        value = edited if action == "edit" else None
        decide(harness, staff, [rows[field]], action, value=value)
        del cards[card]
        assert carried(harness) == {"members": {}} | cards


@pytest.mark.parametrize("answer", ["ok", "edit"])
def test_another_ministry_asks_all_correct_again(response_service, answer):
    """ParishSoft put the Member in a Ministry the card did not list."""
    harness = response_service
    cards = {"members": {"3": "ok"}, "ministries": {"3": answer}}
    submit(harness, start(harness), card_answers=cards)
    refresh(harness, roster=(4, 9))
    kept = {} if answer == "ok" else {"3": "edit"}
    assert carried(harness) == {"members": {"3": "ok"}, "ministries": kept}


def test_the_familys_own_ministry_choices_are_no_change(response_service):
    """A join and a stop, pending or made in ParishSoft, leave All correct."""
    harness = response_service

    def chooses(answers):
        answers["ministries"]["members"]["3"] = {"join": [9], "leave": [4]}

    submit(harness, start(harness), chooses, card_answers=BOTH)
    assert carried(harness) == BOTH
    refresh(harness, roster=(9,))
    assert carried(harness) == BOTH
    refresh(harness, roster=(4, 9))
    assert carried(harness) == BOTH
    refresh(harness, roster=())
    assert carried(harness) == BOTH


@pytest.mark.parametrize("roster", [(4,), (), (4, 9)])
def test_a_member_who_cannot_participate_is_asked_about_new_ministries_only(
    response_service, roster
):
    """A response sent before #3459 may hold a Ministry answer beside "cannot
    participate". The form stopped every current Ministry by itself, so Staff
    ignoring a stop changes nothing on the card; a Ministry it did not list does."""
    from .test_reviewed_form_postgresql import (
        current_requests,
        decide_request,
        ministry_setup,
    )

    harness, staff = ministry_setup(response_service)

    def cannot(answers):
        answers["ministries"]["members"]["3"] = {"join": [], "leave": [4]}
        answers["service"] = {
            "members": {"3": {"cannot_serve": True}},
            "proposed_members": {},
        }

    with web_login():
        form = revisit(harness)
    submit(harness, form, cannot, card_answers=BOTH)
    assert carried(harness) == BOTH
    decide_request(harness, staff, "ignore", current_requests()[4, "leave"])
    with web_login():
        form = revisit(harness)
    assert form["ministries"]["members"]["3"]["leave"] == []
    assert form["card_answers"] == BOTH
    refresh(harness, roster=roster)
    kept = {} if 9 in roster else {"3": "ok"}
    assert carried(harness) == {"members": {"3": "ok"}, "ministries": kept}


def test_a_ministry_renamed_is_no_change(response_service):
    """The Member is in the same Ministry, whatever it is called now."""
    harness = response_service
    submit(harness, start(harness), card_answers=BOTH)
    data = ministry_source()
    data.ministry_types[4] = data.ministry_types[4] | {"name": "Renamed"}
    snapshot, claim = prepare(data)
    promote(snapshot, claim, harness.campaign, harness.rings)
    assert carried(harness) == BOTH


def test_a_ministry_the_campaign_adds_is_a_change(response_service):
    """The Member was in it all along, but the card did not list it."""
    harness = response_service
    start(harness)
    configure(harness, selected=(9,))
    form = load_form(harness)
    assert form["ministries"]["members"]["3"]["current"] == []
    submit(harness, form, card_answers=BOTH)
    assert carried(harness) == BOTH
    configure(harness, selected=(4, 9))
    assert carried(harness) == {"members": {"3": "ok"}, "ministries": {}}


def test_records_that_cannot_be_read_ask_again(response_service, monkeypatch):
    """When the earlier Ministries cannot be rebuilt, the question is asked."""
    harness = response_service
    submit(harness, start(harness), card_answers=BOTH)

    def unavailable(*args, **kwargs):
        raise FormInputsUnavailable

    monkeypatch.setattr(card_answers, "load_ministry_inputs", unavailable)
    assert carried(harness) == {"members": {"3": "ok"}, "ministries": {}}


def test_a_response_without_census_keeps_the_last_census_answers(response_service):
    """The details come from the last census response, and so does its answer."""
    harness = response_service
    submit(harness, start(harness), card_answers=BOTH | {"household": "ok"})
    configure(harness, census=False)
    with web_login():
        form = revisit(harness)
    assert form["card_answers"] == {"members": {}, "ministries": {"3": "ok"}}
    cards = {"members": {}, "ministries": {"3": "edit"}}
    submit(harness, form, card_answers=cards)
    configure(harness)
    assert carried(harness) == {
        "members": {"3": "ok"},
        "ministries": {"3": "edit"},
        "household": "ok",
    }


def test_a_new_rehearsal_starts_unanswered(response_service):
    """Another Testing epoch's answers never pre-populate a form."""
    from .test_member_request_authority_postgresql import restart_rehearsal

    harness = response_service
    submit(harness, start(harness), card_answers=BOTH)
    restart_rehearsal(harness)
    assert carried(harness) == NONE


def test_answers_staff_entered_start_the_familys_next_form(
    live_response_service, google
):
    """Open form stores the answers as the Family's own form does."""
    from .test_open_form_opener_postgresql import staff_opened
    from .test_open_form_postgresql import as_web

    harness = live_response_service
    _, browser, session = staff_opened(harness, google)
    form = as_web(post, browser, "/family/form", {}).json()["form"]
    cards = {"members": {"3": "ok"}, "ministries": {}}
    result = as_web(
        post,
        browser,
        "/family/submit",
        {
            "baseline": form["baseline"],
            "answers": answers_for(form),
            "card_answers": cards,
        },
    )
    assert result.status_code == 200, result.content
    assert Submission.objects.get().entered_by_id == session.assisted_by_id
    assert carried(harness) == cards


def test_the_database_keeps_null_or_an_object(response_service):
    """The column's check refuses any other JSON."""
    harness = response_service
    submit(harness, start(harness), card_answers=BOTH)
    for value in ("[]", "null", '"ok"'):
        with (
            pytest.raises(IntegrityError, match="submission_card_answers_shape"),
            transaction.atomic(),
            connection.cursor() as cursor,
        ):
            # Only the check is under test, not the guard that refuses updates.
            cursor.execute("SET LOCAL session_replication_role = replica")
            cursor.execute(
                "UPDATE stewardship_submission SET card_answers=%s::jsonb", [value]
            )


def test_the_migration_refuses_to_commit_unless_installed(response_service):
    """Its closing check fails without the column or its check, and over a
    stored row that is not NULL; the file installs both on the old table."""
    harness = response_service
    text = FROZEN.read_text(encoding="utf-8")
    check = text[text.index("DO $check$") :]
    submit(harness, start(harness))
    drop = "ALTER TABLE stewardship_submission DROP "
    broken = {
        drop + "COLUMN card_answers": "card_answers is not installed",
        drop + "CONSTRAINT submission_card_answers_shape": "shape is not installed",
    }
    for statement, message in broken.items():
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute(check)
            cursor.execute(statement)
            with (
                pytest.raises(DatabaseError, match=f"Migration 0247.*{message}"),
                transaction.atomic(),
            ):
                cursor.execute(check)
            if "COLUMN" in statement:
                # It installs whole on the old table and changes no stored row.
                stored = (
                    "SELECT to_jsonb(s) - 'card_answers' FROM stewardship_submission s"
                )
                cursor.execute(stored)
                rows = cursor.fetchall()
                cursor.execute(text)
                cursor.execute(stored)
                assert cursor.fetchall() == rows
            transaction.set_rollback(True)
    with web_login():
        form = revisit(harness)
    submit(harness, form, card_answers=BOTH)
    with (
        pytest.raises(DatabaseError, match="must have no card answers"),
        transaction.atomic(),
        connection.cursor() as cursor,
    ):
        cursor.execute(check)
