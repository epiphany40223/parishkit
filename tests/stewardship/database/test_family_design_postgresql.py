"""The switches of the form's three "cannot" boxes (#1063, migration 0278) in SQL,
through the installer and in real Submits.

Only a campaign in Testing can change them, so an earlier Yes and an open form with a
ticked box come from there.
"""

from dataclasses import asdict
from itertools import product
from uuid import uuid4

import pytest
from django.db import DatabaseError, connection, transaction
from psycopg.types.json import Json

from parishkit.config import ConfigError
from parishkit.stewardship.accounts.family_authentication import lookup
from parishkit.stewardship.accounts.request_patch import build_candidate
from parishkit.stewardship.campaigns import admission, configuration
from parishkit.stewardship.campaigns.family_pages import BOXES, QUESTIONS
from parishkit.stewardship.local.seed_web import FamilyActor, FamilyWebDriver
from parishkit.stewardship.responses import submission
from parishkit.stewardship.responses.models import FamilyFormBaseline, Submission

from .. import campaign_factory
from ..family_pages_cases import (
    ATTEND,
    DESIGNS,
    GIVE,
    ONE,
    SERVE,
    asked,
    boxes,
    design,
    written,
)
from ..test_financial_answers import OPTIONS
from .campaign_builders import change
from .earlier_guards import definition_before, put_back_0279
from .response_builders import activate_response_service, answers_for
from .role_grants import web_login
from .test_financial_source_postgresql import financial_source
from .test_hide_gone_members_postgresql import SCHEMA_FILES
from .test_ministry_submit_postgresql import Home
from .test_own_pages_postgresql import pages_patch
from .test_stale_submit_postgresql import EDIT, OK, Device, pledge

pytestmark = pytest.mark.django_db(transaction=True)

MEMBER, CHOIR, PANTRY = "3", 4, 9
FROZEN = (SCHEMA_FILES / "migrations/0278_family_box_switches.sql").read_text("utf-8")
CHECK_BLOCK = FROZEN[FROZEN.index("DO $check$") :]
START = FROZEN.index("SELECT set_config('stewardship.migration_0278_acl'")
ACL = FROZEN[START : FROZEN.index(", true);", START) + 8]
REPLACED = ("stewardship_campaign_pointer_v1", "stewardship_answer_sections_guard_v1")
CREATED = ("stewardship_family_design_v1", "stewardship_box_answers_guard_v1")
DESIGN = f"public.{CREATED[0]}(jsonb,jsonb)"
GUARD = (
    f"public.{CREATED[1]}(public.stewardship_submission,"
    "public.stewardship_campaign_configuration)"
)
POINTER = f"public.{REPLACED[0]}()"


def follows(before, after):
    """SQL's answer to one change of a campaign's values; None is no campaign."""
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT public.{CREATED[0]}(%s::jsonb, %s::jsonb)",
            [None if value is None else Json(value) for value in (before, after)],
        )
        return cursor.fetchone()[0]


def test_sql_allows_exactly_the_designs_python_does():
    """The list of ``test_family_boxes.py``, for a new campaign and a changed one. A
    design that stays is never checked, whatever else changes. Each is asked again
    beside a question of the parish's, which must not end the check early."""
    wrong = []
    question = {QUESTIONS: asked(written(1))}
    for (value, others, allowed), more in product(DESIGNS, ({}, question)):
        before = campaign_factory.campaign(**others)["values"] | more
        after = before | {BOXES: value}
        answers = {follows(before, after), follows(None, after)}
        if answers != {allowed}:
            wrong.append((value, others, more, answers))
        assert follows(after, after) is True
        assert follows(after, after | {"name": "Renamed", "end_date": "x"}) is True
        assert follows(after, before) is True
    assert not wrong


def test_sql_checks_the_box_when_its_page_goes():
    """The module, the setting or the own page of its page, with the box itself left."""
    base = campaign_factory.campaign()["values"]
    for page, on, gone in (
        ("census", {}, {"modules": ["ministry"]}),
        ("additional", {}, {"additional_information": False}),
        ("own_1", {"family_pages": ONE}, {"family_pages": design(last=1)}),
    ):
        plain = base | on
        assert follows(plain, plain | gone) is True, page
        before = plain | {BOXES: boxes(page=page)}
        assert follows(before, before | gone) is False, page
        # A box that is off holds no page.
        before = plain | {BOXES: boxes(ATTEND, page=page)}
        assert follows(before, before | gone) is True, page
    # The rule of the pages holds as ever, also without the value.
    assert follows(base | {"family_pages": ONE}, base) is False


def installed(cursor):
    """The four functions: text, owner and grants."""
    cursor.execute(
        "SELECT pg_get_functiondef(oid), proowner, proacl::text FROM pg_proc "
        "WHERE proname=ANY(%s) ORDER BY oid::regprocedure::text",
        [[*REPLACED, *CREATED]],
    )
    return cursor.fetchall()


def test_an_upgraded_site_ends_as_the_file_says():
    """The whole file runs over the guards as they were before it."""
    with transaction.atomic(), connection.cursor() as cursor:
        put_back_0279(cursor)
        expected = installed(cursor)
        assert len(expected) == 4
        for name in REPLACED:
            cursor.execute(definition_before("0278", name))
        for function in (DESIGN, GUARD):
            cursor.execute(f"DROP FUNCTION {function}")
        cursor.execute(FROZEN)
        assert installed(cursor) == expected
        transaction.set_rollback(True)


NOT_WRITTEN = "are not installed as written"
NOT_KEPT = "lost or changed its owner"
NOT_FOR_ALL = "not every login may run"
NOT_THE_TRIGGER = "a guard is not the trigger"
REFUSED = {
    "older pointer": (definition_before("0278", REPLACED[0]), NOT_WRITTEN),
    "older sections": (definition_before("0278", REPLACED[1]), NOT_WRITTEN),
    "definer": (f"ALTER FUNCTION {DESIGN} SECURITY DEFINER", NOT_WRITTEN),
    "volatile": (f"ALTER FUNCTION {DESIGN} VOLATILE", NOT_WRITTEN),
    "strict": (f"ALTER FUNCTION {DESIGN} STRICT", NOT_WRITTEN),
    "path": (f"ALTER FUNCTION {GUARD} SET search_path TO public", NOT_WRITTEN),
    "gone": (f"DROP FUNCTION {GUARD}", NOT_WRITTEN),
    "a second one": (
        f"CREATE FUNCTION public.{CREATED[1]}(uuid) RETURNS int"
        " LANGUAGE sql AS 'SELECT 1'",
        NOT_WRITTEN,
    ),
    "grant": (f"GRANT EXECUTE ON FUNCTION {POINTER} TO other_1063", NOT_KEPT),
    "owner": (f"ALTER FUNCTION {POINTER} OWNER TO other_1063", NOT_KEPT),
    "new one's owner": (f"ALTER FUNCTION {DESIGN} OWNER TO other_1063", NOT_FOR_ALL),
    "new one's grants": (
        f"REVOKE EXECUTE ON FUNCTION {GUARD} FROM PUBLIC",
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
        put_back_0279(cursor)
        cursor.execute("CREATE ROLE other_1063")
        cursor.execute(ACL)
        cursor.execute(CHECK_BLOCK)
        cursor.execute(statement)
        with (
            pytest.raises(DatabaseError, match=f"Migration 0278: .*{message}"),
            transaction.atomic(),
        ):
            cursor.execute(CHECK_BLOCK)
        transaction.set_rollback(True)


def boxes_patch(harness, value, **others):
    """The change that gives the campaign this ``family_boxes``, None for none."""
    return [
        {
            "operation": "update",
            "section": "campaigns",
            "id": str(harness.campaign.pk),
            "values": {BOXES: value} | others,
        }
    ]


def install(harness, value, **others):
    """Apply it through the real installer."""
    store = harness.service.store
    result = change(
        store, store.active(), uuid4(), boxes_patch(harness, value, **others)
    )
    assert result.state == "applied"
    harness.campaign.refresh_from_db()


def unlike(before, after):
    """The names of what two forms say differently, but for each one's own marks."""
    return {
        key
        for key in before.keys() | after.keys()
        if key != "baseline" and before.get(key) != after.get(key)
    }


def install_texts(harness, value, pages=ONE, **texts):
    """Give the campaign this ``family_boxes``, these pages and these page texts."""
    patch = pages_patch(harness, pages, **texts)
    patch[-1]["values"][BOXES] = value
    store = harness.service.store
    assert change(store, store.active(), uuid4(), patch).state == "applied"
    harness.campaign.refresh_from_db()


def everything(harness):
    """The census, the Ministries and the pledge."""
    financial_source(
        harness,
        modules=["census", "financial", "ministry"],
        selected=(CHOIR,),
        options=map(asdict, OPTIONS),
    )


def test_a_design_that_goes_leaves_the_form_as_it_was(response_service):
    """The form without the value, with it and without it again, and its digest: a
    parish that sets nothing keeps its form."""
    harness = response_service
    everything(harness)

    def opened():
        """A new form and its definition."""
        form = Device.open(harness).form
        return form, FamilyFormBaseline.objects.get(pk=form["baseline"])

    before, plain = opened()
    assert not {"boxes_off", "attend_page", "page_order"} & before.keys()
    install(harness, boxes(ATTEND, GIVE, SERVE))
    off, row = opened()
    assert unlike(before, off) == {"boxes_off"}
    assert off["boxes_off"] == [ATTEND, GIVE, SERVE]
    assert row.definition_digest != plain.definition_digest
    install(harness, boxes(GIVE, page="financial"))
    moved, _ = opened()
    assert unlike(before, moved) == {"boxes_off", "attend_page", "page_order"}
    assert (moved["boxes_off"], moved["attend_page"]) == ([GIVE], "financial")
    assert moved["page_order"] == ["people", "financial", "closing", "additional"]
    # Off, the box is on no page, so the form names none.
    install(harness, boxes(ATTEND, page="financial"))
    assert unlike(before, opened()[0]) == {"boxes_off"}
    install(harness, None)
    again, row = opened()
    assert BOXES not in harness.campaign.active_configuration.values
    assert unlike(before, again) == set()
    assert row.definition_digest == plain.definition_digest


def test_the_box_is_cut_out_of_the_text_of_its_page(response_service):
    """On Closing and on an own page, as on Welcome; a box that is off too."""
    harness = response_service
    token, words = "<p>{{ part.mass }}</p>", "<p>Words</p>"
    cut = ["<p>Words</p>", "mass", "<p>Words</p>"]
    install_texts(
        harness,
        boxes(page="closing"),
        own_1=words,
        closing=words + token + words,
    )
    form = Device.open(harness).form
    assert (form["content"]["closing"], form["attend_page"]) == (cut, "closing")
    install_texts(
        harness, boxes(page="own_1"), own_1=words + token + words, closing=words
    )
    form = Device.open(harness).form
    assert (form["content"]["own_1"], form["attend_page"]) == (cut, "own_1")
    install(harness, boxes(ATTEND, page="own_1"))
    form = Device.open(harness).form
    assert form["content"]["own_1"] == cut and "attend_page" not in form


def test_a_closing_page_without_words_leaves_the_box_on_welcome(response_service):
    """Its one placeholder has no value here, so the form has no such page."""
    install_texts(
        response_service,
        boxes(page="closing"),
        own_1="<p>Words</p>",
        closing="<p>{{ part.mass }}</p><p>{{ family_code }}</p>",
    )
    form = Device.open(response_service).form
    assert "closing" not in form["content"]
    assert "attend_page" not in form and "boxes_off" not in form


def test_the_seeder_answers_only_the_boxes_that_are_on(response_service):
    """Its timeline says Yes to two; the real Submit takes what the form asks."""
    harness = response_service
    everything(harness)
    install(harness, boxes(ATTEND, SERVE))
    family = lookup(harness.service, code=harness.code)[0]
    driver = FamilyWebDriver(harness.service, harness.campaign)
    driver.actors[family] = FamilyActor(family, harness.code)
    answers = {ATTEND: True, SERVE: True, "pledge": 100}
    with web_login():
        driver.session(family, {})
        driver.submission(family, {"answers": answers})
    row = Submission.objects.get()
    assert row.answers[ATTEND] is False
    assert not any(one[SERVE] for one in row.answers["service"]["members"].values())


def tick(box):
    """A change that says Yes to one box as the form does."""

    def apply(answers):
        """The box, with all it causes."""
        if box == ATTEND:
            answers[ATTEND] = True
        elif box == GIVE:
            answers["financial"] = {
                "annual_pledge": "0.00",
                "frequency": "",
                "shares": {},
                GIVE: True,
            }
        else:
            answers["service"] = {
                "members": {MEMBER: {SERVE: True}},
                "proposed_members": {},
            }
            answers["ministries"]["members"][MEMBER] = {"join": [], "leave": [CHOIR]}

    return apply


@pytest.mark.parametrize("box", [ATTEND, GIVE, SERVE])
def test_a_yes_to_a_box_switched_off_meanwhile_is_asked_again(response_service, box):
    """The page shows the current form, without the box, and nothing is saved; then
    the Family's answers to that form are."""
    harness = response_service
    everything(harness)
    device = Device.open(harness)
    device.answers["financial"] = pledge("100.00")
    tick(box)(device.answers)
    install(harness, boxes(box))
    refused = device.post()
    assert (refused.status_code, refused.json()["error"]) == (409, "review_required")
    assert not Submission.objects.exists()
    device.form = refused.json()["form"]
    assert device.form["boxes_off"] == [box]
    device.answers = answers_for(device.form) | {"financial": pledge("100.00")}
    row, _ = device.submit()
    assert row.answers["financial"] == pledge("100.00")
    assert row.answers[ATTEND] is False
    assert row.answers["service"]["members"][MEMBER][SERVE] is False
    assert row.answers["ministries"]["members"][MEMBER] == {"join": [], "leave": []}


def test_a_no_to_a_box_switched_off_meanwhile_is_accepted(response_service):
    """An open form that ticks none of them goes through."""
    everything(response_service)
    device = Device.open(response_service)
    device.answers["financial"] = pledge("100.00")
    install(response_service, boxes(ATTEND, GIVE, SERVE))
    row, _ = device.submit()
    assert row.answers["financial"] == pledge("100.00")


@pytest.mark.parametrize("box", [ATTEND, GIVE, SERVE])
def test_python_and_the_database_each_refuse_a_yes(response_service, monkeypatch, box):
    """A forged answer to the current form; then the database's guard alone."""
    harness = response_service
    everything(harness)
    install(harness, boxes(box))
    device = Device.open(harness)
    device.answers["financial"] = pledge("100.00")
    tick(box)(device.answers)
    refused = device.post()
    assert refused.status_code == 422, refused.content
    assert not Submission.objects.exists()
    monkeypatch.setattr(submission, "boxes_off", lambda _: frozenset())
    with pytest.raises(DatabaseError, match="answers a box that is switched off"):
        device.post()
    assert not Submission.objects.exists()


def test_an_earlier_yes_is_not_drawn_and_takes_no_answer_along(response_service):
    """Each box: "cannot attend" is No, and the pledge is asked for again."""
    harness = response_service
    everything(harness)
    device = Device.open(harness)
    for box in (ATTEND, GIVE):
        tick(box)(device.answers)
    row, _ = device.submit()
    assert row.annual_pledge == 0
    form = Device.open(harness).form
    assert form[ATTEND] is True and form["financial"]["answers"][GIVE] is True
    install(harness, boxes(ATTEND, GIVE))
    device = Device.open(harness)
    assert device.form[ATTEND] is False
    assert device.form["financial"]["answers"] == {
        "annual_pledge": "",
        "frequency": "",
        "shares": {},
        GIVE: False,
    }
    # Nothing given is no answer; $0 is one.
    assert device.post().status_code == 422
    device.answers["financial"] = pledge("0.00", "", ())
    row, _ = device.submit()
    assert row.answers["financial"][GIVE] is False


def test_an_earlier_cannot_participate_takes_its_stops_back(response_service):
    """With the box off, the Member's Ministries are drawn as going on. The next Submit
    withdraws the stops the box asked for, a second one changes nothing, and a stop
    that the Family chooses itself then is a request of its own."""
    home = Home(response_service, live=False)
    home.refresh({MEMBER: [PANTRY]})
    Device.open(home.harness).submit(
        card_answers={"members": {MEMBER: OK}, "ministries": {MEMBER: EDIT}}
    )
    first = Device.open(home.harness)
    assert first.form["card_answers"]["ministries"] == {MEMBER: EDIT}
    current = first.form["ministries"]["members"][MEMBER]["current"]
    assert current == [CHOIR, PANTRY]
    tick(SERVE)(first.answers)
    first.answers["ministries"]["members"][MEMBER] = {"join": [], "leave": current}
    # The box hides the Ministry card, so the page sends no answer for it.
    first.submit(card_answers={"members": {MEMBER: OK}, "ministries": {}})
    assert home.states(MEMBER) == [(CHOIR, "new"), (PANTRY, "new")]

    install(home.harness, boxes(SERVE))
    device = Device.open(home.harness)
    assert device.form["ministries"]["members"][MEMBER]["leave"] == []
    assert device.form["service"]["members"][MEMBER] == {SERVE: False}
    # Its card is unanswered, so Next asks.
    assert device.form["card_answers"]["ministries"] == {}
    # The Family stops one itself: that request stays, and the other goes.
    device.answers["ministries"]["members"][MEMBER]["leave"] = [CHOIR]
    device.submit()
    assert home.states(MEMBER) == [(CHOIR, "new"), (PANTRY, "cancelled")]
    again = Device.open(home.harness)
    assert again.form["ministries"]["members"][MEMBER]["leave"] == [CHOIR]
    row, _ = again.submit()
    assert row.answers["ministries"]["members"][MEMBER]["leave"] == [CHOIR]
    assert home.states(MEMBER) == [(CHOIR, "new"), (PANTRY, "cancelled")]


def test_a_live_campaign_keeps_its_boxes(response_service, monkeypatch):
    """Python refuses a change, and so does the database alone; another change goes
    through beside a design that stays."""
    harness = response_service
    install(harness, boxes(GIVE))
    activate_response_service(harness)
    harness.campaign.refresh_from_db()
    assert harness.campaign.structural_locked
    install(harness, boxes(GIVE), family_pages=None)
    base = harness.service.store.active()
    made = build_candidate(
        base, boxes_patch(harness, boxes(SERVE)), candidate_id=uuid4()
    )
    with pytest.raises(ConfigError, match="structural settings are locked"):
        admission.validate_installation(made.candidate.document())
    monkeypatch.setattr(admission, "validate_installation", lambda *a, **k: None)
    with pytest.raises(DatabaseError, match="Live structural settings are locked"):
        install(harness, boxes(SERVE))


def test_a_live_campaign_deletes_the_page_of_a_box_that_is_off(response_service):
    """The value stays as it was, since it is locked; the page goes with its text. A
    box that is on keeps its page."""
    harness = response_service
    off = boxes(ATTEND, page="own_1")
    install_texts(harness, off, own_1="<p>Words</p><p>{{ part.mass }}</p>")
    activate_response_service(harness)
    harness.campaign.refresh_from_db()
    assert harness.campaign.structural_locked
    store = harness.service.store
    gone = pages_patch(harness, design(last=1), own_1=None)
    assert change(store, store.active(), uuid4(), gone).state == "applied"
    harness.campaign.refresh_from_db()
    assert harness.campaign.active_configuration.values[BOXES] == off
    assert "attend_page" not in Device.open(harness).form


def test_a_live_campaign_keeps_the_page_of_a_box_that_is_on(
    response_service, monkeypatch
):
    """Refused by Python, and by the database alone."""
    harness = response_service
    install_texts(harness, boxes(page="own_1"), own_1="<p>Words</p>")
    activate_response_service(harness)
    harness.campaign.refresh_from_db()
    store = harness.service.store
    gone = pages_patch(harness, design(last=1), own_1=None)
    with pytest.raises(ConfigError):
        build_candidate(store.active(), gone, candidate_id=uuid4())
    monkeypatch.setattr(configuration, "validate_boxes", lambda _: None)
    with pytest.raises(DatabaseError, match="Invalid Family form design"):
        change(store, store.active(), uuid4(), gone)
